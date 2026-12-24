# -*- coding: utf-8 -*-
"""小样本历史检验：台阶整理后的再突破，后续是否好于爆发上涨中途。

口径
----
- 样本：命令行给定代码；默认一小篮子 A 股 + 美股（含附图例子 SNDK，只作样本之一）
- 时点：每周最后一根日线，用截至当日的 bars 做 detect（无未来函数）
- 事件：
    rebreak     = 整理后再突破当周
    impulse_mid = 爆发上涨且上一段上涨已走满 3 周
- 收益：该周收盘 → 之后 20 / 40 个交易日收盘
- 只描述样本内差异，不据此改买卖闸门

跑法：
  python research/bt_weekly_stair_2026-12-24.py
  python research/bt_weekly_stair_2026-12-24.py SNDK NVDA 688018
"""
from __future__ import annotations

import os
import statistics as st
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.weekly_staircase import detect, resample_weekly
from gates.wyckoff_stage import MIN_BARS, fetch_bars

DEFAULT_CODES = (
    "SNDK", "NVDA", "AAPL", "AMD",
    "688018", "688981", "300750", "600519",
)
FWD = (20, 40)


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


def _fwd(closes, i, n):
    if i + n >= len(closes) or not closes[i]:
        return None
    return closes[i + n] / closes[i] - 1.0


def collect(code):
    bars = fetch_bars(code, n=640)
    if len(bars) < MIN_BARS + max(FWD):
        return [], "样本不足 %d" % len(bars)
    closes = [float(b["c"]) for b in bars]
    rows = []
    for i in _week_end_indices(bars):
        if i + 1 < MIN_BARS:
            continue
        stair = detect(bars[:i + 1])
        if not stair.get("ok"):
            continue
        phase = stair.get("phase")
        kind = None
        if phase == "rebreak":
            kind = "rebreak"
        elif phase == "impulse_up" and (stair.get("last_impulse_weeks") or 0) >= 3:
            kind = "impulse_mid"
        if not kind:
            continue
        rec = {"code": code, "d": bars[i]["d"], "kind": kind}
        ok = True
        for n in FWD:
            r = _fwd(closes, i, n)
            if r is None:
                ok = False
                break
            rec["fwd%d" % n] = r
        if ok:
            rows.append(rec)
    return rows, None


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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    codes = argv or list(DEFAULT_CODES)
    all_rows = []
    print("代码  状态")
    for code in codes:
        rows, err = collect(code)
        if err:
            print("%s  跳过（%s）" % (code, err))
            continue
        print("%s  事件 %d" % (code, len(rows)))
        all_rows.extend(rows)
    print()
    print("事件合计 %d" % len(all_rows))
    print("| 买点 | n | T+20 中位 | T+20 均值 | T+20 胜率 | T+40 中位 | T+40 均值 | T+40 胜率 |")
    print("|---|---|---|---|---|---|---|---|")
    labels = (("rebreak", "整理后再突破"), ("impulse_mid", "爆发上涨中途"))
    summary = {}
    for kind, cn in labels:
        s = _summarize(all_rows, kind)
        summary[kind] = s
        def fmt(v, pct=True):
            if v is None:
                return "—"
            return ("%+.2f%%" % v) if pct else ("%.1f%%" % v)
        print("| %s | %d | %s | %s | %s | %s | %s | %s |" % (
            cn, s["n"],
            fmt(s["fwd20_median"]), fmt(s["fwd20_mean"]), fmt(s["fwd20_win"], False),
            fmt(s["fwd40_median"]), fmt(s["fwd40_mean"]), fmt(s["fwd40_win"], False)))
    a, b = summary.get("rebreak") or {}, summary.get("impulse_mid") or {}
    if a.get("n") and b.get("n") and a.get("fwd20_median") is not None and b.get("fwd20_median") is not None:
        diff = a["fwd20_median"] - b["fwd20_median"]
        print()
        print("T+20 中位差（再突破 − 爆发中途）= %+.2f pt；小样本，不改闸门。" % diff)
    else:
        print()
        print("有效事件不足，不作对比结论，不改闸门。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
