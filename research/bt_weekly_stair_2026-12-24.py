# -*- coding: utf-8 -*-
"""周线台阶历史检验与标注矛盾核对。

口径
----
- 样本：美股池 watch/pool_us.json + A 股池 watch/watch_cn.json
- 日线：fetch_bars；不足 MIN_BARS+40 的票排除并记录原因
- 矛盾核对：用截至最后一根的日线做 stage_of，检查近高点/威科夫上涨
  却被标成下跌中整理
- 历史检验：每周最后一根，只用截至当日的 bars 做 detect（无未来函数）
- 收益：该周收盘 → 之后 20 / 40 个交易日收盘
- 台阶只作标注，不改买卖闸门

跑法：
  python research/bt_weekly_stair_2026-12-24.py
  python research/bt_weekly_stair_2026-12-24.py SNDK 688018
"""
from __future__ import annotations

import json
import os
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.weekly_staircase import IMPULSE_MAX_WEEKS, detect, resample_weekly, _walk
from gates.wyckoff_stage import MIN_BARS, fetch_bars, stage_of

FWD = (20, 40)
NEED = MIN_BARS + max(FWD)
BAR_CAP = 640
CACHE_DIR = os.path.join(_ROOT, "data", "cache", "stair_bt_bars")
PHASES = (
    "rebreak",
    "impulse_up",
    "up_consolidation",
    "topping",
    "down_impulse",
    "down_consolidation",
    "down_break",
)
PHASE_CN = {
    "rebreak": "整理后再突破",
    "impulse_up": "爆发上涨",
    "impulse_mid": "爆发上涨中途",
    "up_consolidation": "上涨后整理",
    "topping": "筑顶",
    "down_impulse": "急跌",
    "down_consolidation": "急跌后整理",
    "down_break": "再破位",
}
DOWN_PHASES = ("down_impulse", "down_consolidation", "down_break")
NEAR_HIGH = -8.0


def _load_universe():
    codes = []
    seen = set()

    def add(code, market):
        c = str(code or "").strip()
        if not c or c in seen:
            return
        seen.add(c)
        codes.append((c, market))

    us_path = os.path.join(_ROOT, "watch", "pool_us.json")
    cn_path = os.path.join(_ROOT, "watch", "watch_cn.json")
    if os.path.isfile(us_path):
        us = json.load(open(us_path, encoding="utf-8"))
        for row in us.get("pool") or []:
            add(row.get("sym") or row.get("code"), "US")
    if os.path.isfile(cn_path):
        cn = json.load(open(cn_path, encoding="utf-8"))
        for row in cn.get("pool") or []:
            add(row.get("code"), "CN")
    return codes


def _cache_path(code):
    safe = "".join(ch if ch.isalnum() else "_" for ch in code)
    return os.path.join(CACHE_DIR, safe + ".json")


def load_bars(code):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = _cache_path(code)
    if os.path.isfile(path):
        try:
            bars = json.load(open(path, encoding="utf-8"))
            if isinstance(bars, list) and bars:
                return bars
        except (OSError, ValueError):
            pass
    bars = fetch_bars(code, n=640) or []
    slim = []
    for b in bars:
        if b.get("d") is None or b.get("c") is None:
            continue
        slim.append({
            "d": str(b["d"])[:10],
            "o": b.get("o"), "h": b.get("h"), "l": b.get("l"),
            "c": b.get("c"), "v": b.get("v") or 0,
        })
    if slim:
        json.dump(slim, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    return slim


def _week_end_indices(bars):
    weeks = resample_weekly(bars)
    last_of = {}
    for i, b in enumerate(bars):
        last_of[str(b["d"])[:10]] = i
    out = []
    for w in weeks:
        idx = last_of.get(str(w["d"])[:10])
        if idx is not None:
            out.append(idx)
    return out


def _years_before(as_of, years):
    y, m, d = [int(x) for x in as_of[:10].split("-")]
    return "%04d-%02d-%02d" % (y - years, m, d)


def _fwd(closes, i, n):
    if i + n >= len(closes) or not closes[i]:
        return None
    return closes[i + n] / closes[i] - 1.0


def audit_one(code, bars):
    """当前标注是否和近端走势矛盾。"""
    use = bars[-640:] if len(bars) > 640 else bars
    res = stage_of(use, code=code)
    stair = res.get("staircase") or {}
    issues = []
    for s in stair.get("steps") or []:
        if s.get("start_d") and s.get("end_d") and s["start_d"] > s["end_d"]:
            issues.append("steps日期颠倒 %s %s>%s" % (s.get("kind"), s["start_d"], s["end_d"]))
        if s.get("kind") == "down_impulse" and s.get("pct") is not None and s["pct"] < 18:
            issues.append("急跌幅度不足18% %.2f" % s["pct"])
    dd = stair.get("drawdown_from_cycle_high_pct")
    phase = stair.get("phase")
    detail = res.get("stage_detail")
    if dd is not None and dd >= NEAR_HIGH and phase in DOWN_PHASES:
        issues.append("距周线高点仅 %.1f%% 却标 %s" % (dd, stair.get("phase_cn")))
    if res.get("stage") == "markup" and (
            phase in DOWN_PHASES or detail == "下跌中整理"):
        issues.append("威科夫上涨却标下跌台阶/%s" % (detail or phase))
    if dd is not None and dd >= NEAR_HIGH and detail == "下跌中整理":
        issues.append("距高点 %.1f%% 细分仍是下跌中整理" % dd)
    steps = stair.get("steps") or []
    last = steps[-1] if steps else None
    if not last:
        issues.append("没有台阶段落")
    else:
        if last.get("kind") != phase:
            issues.append("最后一段 %s 与当前阶段 %s 不一致" % (last.get("kind"), phase))
        weeks = resample_weekly(use)
        if weeks and last.get("end_d") != weeks[-1]["d"]:
            issues.append("段落未走到最近一周 %s≠%s" % (last.get("end_d"), weeks[-1]["d"]))
    imp_end = stair.get("last_impulse_end")
    as_of = str(res.get("as_of") or use[-1]["d"])[:10]
    if not imp_end:
        issues.append("没有上一段上涨")
    elif imp_end < _years_before(as_of, 2):
        issues.append("上一段上涨停在 %s，早于约两年" % imp_end)
    weeks = resample_weekly(use)
    raw = _walk(weeks) if weeks else []
    if not raw:
        issues.append("原始段落为空")
    else:
        if raw[-1].get("kind") != phase:
            issues.append("原始最后一段 %s 与当前阶段 %s 不一致" % (raw[-1].get("kind"), phase))
        if weeks and raw[-1].get("end_d") != weeks[-1]["d"]:
            issues.append("原始段落未走到最近一周 %s≠%s" % (raw[-1].get("end_d"), weeks[-1]["d"]))
        pub = [(s.get("kind"), s.get("start_d"), s.get("end_d")) for s in steps]
        raw_tail = [(s.get("kind"), s.get("start_d"), s.get("end_d")) for s in raw[-10:]]
        if pub != raw_tail:
            issues.append("输出段落与原始推进不一致")
    for s in raw:
        if s.get("kind") == "impulse_up" and (s.get("weeks") or 0) > IMPULSE_MAX_WEEKS:
            issues.append("超长 impulse_up %s %s..%s %s周" % (
                s.get("kind"), s.get("start_d"), s.get("end_d"), s.get("weeks")))
    for prev, nxt in zip(raw, raw[1:]):
        if (prev.get("end_d") or "") > (nxt.get("start_d") or ""):
            issues.append("相邻段落日期倒退 %s %s > %s %s" % (
                prev.get("kind"), prev.get("end_d"), nxt.get("kind"), nxt.get("start_d")))
        if prev.get("end") is not None and nxt.get("start") is not None and prev["end"] > nxt["start"]:
            issues.append("相邻段落周下标倒退 %s %s > %s %s" % (
                prev.get("kind"), prev.get("end"), nxt.get("kind"), nxt.get("start")))
    return {
        "code": code,
        "as_of": res.get("as_of"),
        "stage": res.get("stage"),
        "sub_stage": res.get("sub_stage"),
        "stair_phase": phase,
        "stage_detail": detail,
        "dd": dd,
        "issues": issues,
    }


def collect_events(code, bars):
    closes = [float(b["c"]) for b in bars]
    rows = []
    for i in _week_end_indices(bars):
        if i + 1 < MIN_BARS:
            continue
        stair = detect(bars[:i + 1])
        if not stair.get("ok"):
            continue
        phase = stair.get("phase")
        kinds = []
        if phase in PHASES:
            kinds.append(phase)
        if phase == "impulse_up" and (stair.get("last_impulse_weeks") or 0) >= 3:
            kinds.append("impulse_mid")
        if not kinds:
            continue
        fwd = {}
        ok = True
        for n in FWD:
            r = _fwd(closes, i, n)
            if r is None:
                ok = False
                break
            fwd["fwd%d" % n] = r
        if not ok:
            continue
        for kind in kinds:
            rec = {"code": code, "d": bars[i]["d"], "kind": kind}
            rec.update(fwd)
            rows.append(rec)
    return rows


def _summarize(rows, kind):
    sub = [r for r in rows if r["kind"] == kind]
    item = {"n": len(sub)}
    for n in FWD:
        vals = [r["fwd%d" % n] for r in sub]
        if not vals:
            item["fwd%d_median" % n] = None
            item["fwd%d_mean" % n] = None
            item["fwd%d_win" % n] = None
            continue
        item["fwd%d_median" % n] = round(st.median(vals) * 100, 2)
        item["fwd%d_mean" % n] = round(sum(vals) / len(vals) * 100, 2)
        item["fwd%d_win" % n] = round(sum(1 for x in vals if x > 0) / len(vals) * 100, 1)
    return item


def _fmt(v, pct=True):
    if v is None:
        return "—"
    if pct:
        return "%+.2f%%" % v
    return "%.1f%%" % v


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        universe = [(c, "US" if c.isalpha() else "CN") for c in argv]
    else:
        universe = _load_universe()

    included = []
    excluded = []
    audits = []
    events = []
    print("候选 %d 只" % len(universe), flush=True)
    fetched = {}
    workers = 6
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(load_bars, code): (code, market) for code, market in universe}
        done = 0
        for fut in as_completed(futs):
            code, market = futs[fut]
            done += 1
            try:
                fetched[code] = fut.result() or []
            except Exception as e:  # noqa: BLE001
                fetched[code] = []
                print("取数失败 %s %s" % (code, e), flush=True)
            if done % 10 == 0 or done == len(universe):
                print("取数 %d/%d" % (done, len(universe)), flush=True)

    for i, (code, market) in enumerate(universe, 1):
        bars = fetched.get(code) or []
        if len(bars) > BAR_CAP:
            bars = bars[-BAR_CAP:]
        n = len(bars)
        if n < NEED:
            excluded.append({
                "code": code, "market": market, "bars": n,
                "reason": "日线不足 %d<%d" % (n, NEED),
            })
            print("[%d/%d] %s 排除 日线 %d" % (i, len(universe), code, n), flush=True)
            continue
        included.append({"code": code, "market": market, "bars": n,
                         "as_of": bars[-1]["d"]})
        audits.append(audit_one(code, bars))
        events.extend(collect_events(code, bars))
        print("[%d/%d] %s 纳入 日线 %d 截至 %s" % (
            i, len(universe), code, n, bars[-1]["d"]), flush=True)

    us_n = sum(1 for x in included if x["market"] == "US")
    cn_n = sum(1 for x in included if x["market"] == "CN")
    print()
    print("纳入 %d 只（美股 %d / A股 %d），排除 %d 只" % (
        len(included), us_n, cn_n, len(excluded)))
    if excluded:
        print("排除名单：")
        for row in excluded:
            print("  %s %s %s" % (row["code"], row["market"], row["reason"]))

    bad = [a for a in audits if a["issues"]]
    stale = [a for a in audits if any("早于约两年" in x or "没有上一段上涨" in x for x in a["issues"])]
    mismatch = [a for a in audits if any("不一致" in x or "未走到最近一周" in x for x in a["issues"])]
    inverted = [a for a in audits if any("日期颠倒" in x for x in a["issues"])]
    raw_bad = [a for a in audits if any("原始" in x for x in a["issues"])]
    long_imp = [a for a in audits if any("超长 impulse_up" in x for x in a["issues"])]
    overlap = [a for a in audits if any("倒退" in x for x in a["issues"])]
    print()
    print("标注矛盾 %d / %d" % (len(bad), len(audits)))
    print("上一段上涨停在约两年之外 %d" % len(stale))
    print("最后一段与当前阶段不一致或未走到最近一周 %d" % len(mismatch))
    print("原始段落与当前阶段不一致或未走到最近一周 %d" % len(raw_bad))
    print("段落中超长 impulse_up %d" % len(long_imp))
    print("相邻段落倒退或重叠 %d" % len(overlap))
    print("段落日期颠倒 %d" % len(inverted))
    for a in bad:
        print("  %s wy=%s stair=%s detail=%s dd=%s | %s" % (
            a["code"], a["stage"], a["stair_phase"], a["stage_detail"],
            a["dd"], "；".join(a["issues"])))

    print()
    print("事件合计 %d" % len(events))
    print("| 相位 | n | T+20 中位 | T+20 均值 | T+20 胜率 | T+40 中位 | T+40 均值 | T+40 胜率 |")
    print("|---|---|---|---|---|---|---|---|")
    summary = {}
    for kind in ("rebreak", "impulse_mid", "impulse_up", "up_consolidation",
                 "topping", "down_impulse", "down_consolidation", "down_break"):
        s = _summarize(events, kind)
        summary[kind] = s
        print("| %s | %d | %s | %s | %s | %s | %s | %s |" % (
            PHASE_CN[kind], s["n"],
            _fmt(s["fwd20_median"]), _fmt(s["fwd20_mean"]), _fmt(s["fwd20_win"], False),
            _fmt(s["fwd40_median"]), _fmt(s["fwd40_mean"]), _fmt(s["fwd40_win"], False)))

    a = summary.get("rebreak") or {}
    b = summary.get("impulse_mid") or {}
    print()
    if a.get("n") and b.get("n") and a.get("fwd20_median") is not None and b.get("fwd20_median") is not None:
        print("T+20 中位差（再突破 − 爆发中途）= %+.2f pt；只作观察，不改闸门。" % (
            a["fwd20_median"] - b["fwd20_median"]))
    else:
        print("再突破或爆发中途样本不足，不作对比结论，不改闸门。")

    out = {
        "included": included,
        "excluded": excluded,
        "audits": audits,
        "contradictions": bad,
        "summary": summary,
        "events_n": len(events),
    }
    cache_out = os.path.join(_ROOT, "data", "cache", "bt_weekly_stair_2026-12-24.json")
    os.makedirs(os.path.dirname(cache_out), exist_ok=True)
    json.dump(out, open(cache_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("明细已写 data/cache/bt_weekly_stair_2026-12-24.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
