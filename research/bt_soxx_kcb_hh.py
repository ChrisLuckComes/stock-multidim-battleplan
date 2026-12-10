# -*- coding: utf-8 -*-
"""回测：SOXX(费半ETF)大跌 → 次日科创50 / 华虹宏力走势是否一致。

口径（2026-12-11）：
- 大跌定义：SOXX 单日收盘跌幅 <= -threshold（主口径 3%，附 2/4/5%）。
- 时区对齐：美东 D 日收盘时 A 股 D 日已收盘，故「次日」= A 股中第一个
  d > D 的交易日（自然日严格大于，跨周末/假期自动顺延）。
- 同时对拍「同日」(A 股自然日 == D，亚洲时段先走) 做参照。
- 只统计有完整次日 bar 的事件；拆股/异常跳变(|chg|>25%)单独剔除并提示。
- 纯研究脚本，不进决策链。
"""
import argparse
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from bars_source import sina_raw  # noqa: E402

CACHE_SOXX = os.path.join(ROOT, "data", "cache", "us_SOXX.json")


def load_soxx():
    with open(CACHE_SOXX, encoding="utf-8") as f:
        d = json.load(f)
    return d["bars"]


def load_ash(prefix, code, n=1000):
    b = sina_raw(prefix, code, n=n)
    return b


def chg(cur, prev):
    return (cur / prev - 1.0) * 100.0


def build_events(soxx, thr):
    """返回 [(d, soxx_chg), ...]，跳过异常跳变。"""
    ev, anomalies = [], []
    for i in range(1, len(soxx)):
        c = chg(soxx[i]["c"], soxx[i - 1]["c"])
        if abs(c) > 25:
            anomalies.append((soxx[i]["d"], round(c, 1)))
            continue
        if c <= -thr:
            ev.append((soxx[i]["d"], c))
    return ev, anomalies


def find_day(bars, date, mode="next"):
    """mode=next: 第一个 d>date 的索引；mode=same: d==date 的索引。"""
    for i, b in enumerate(bars):
        if mode == "next" and b["d"] > date:
            return i
        if mode == "same" and b["d"] == date:
            return i
    return None


def stat(vals):
    if not vals:
        return None
    return {
        "n": len(vals),
        "mean": round(statistics.mean(vals), 2),
        "median": round(statistics.median(vals), 2),
        "down_pct": round(sum(1 for v in vals if v < 0) / len(vals) * 100, 1),
    }


def run(soxx, kcb, hh, thr):
    ev, anomalies = build_events(soxx, thr)
    rows = []
    for d, sc in ev:
        js = find_day(kcb, d, "next")
        jh = find_day(hh, d, "next")
        if js is None or js == 0:
            continue
        kcb_close = chg(kcb[js]["c"], kcb[js - 1]["c"])
        kcb_open_gap = chg(kcb[js]["o"], kcb[js - 1]["c"])
        row = {
            "soxx_d": d,
            "soxx_chg": round(sc, 2),
            "kcb_d": kcb[js]["d"],
            "kcb_close": round(kcb_close, 2),
            "kcb_gap": round(kcb_open_gap, 2),
        }
        if jh is not None and jh > 0:
            row["hh_d"] = hh[jh]["d"]
            row["hh_close"] = round(chg(hh[jh]["c"], hh[jh - 1]["c"]), 2)
            row["hh_gap"] = round(chg(hh[jh]["o"], hh[jh - 1]["c"]), 2)
        rows.append(row)

    kcb_close = [r["kcb_close"] for r in rows]
    kcb_gap = [r["kcb_gap"] for r in rows]
    hh_close = [r["hh_close"] for r in rows if "hh_close" in r]
    hh_gap = [r["hh_gap"] for r in rows if "hh_gap" in r]
    # 一致率：SOXX 大跌，次日是否也跌
    paired = [(r["kcb_close"], r.get("hh_close")) for r in rows if "hh_close" in r]
    both_down = sum(1 for k, h in paired if k < 0 and h < 0)
    kcb_down = sum(1 for k, h in paired if k < 0)
    hh_down = sum(1 for k, h in paired if h is not None and h < 0)
    return {
        "threshold": thr,
        "events_total": len(ev),
        "events_with_next": len(rows),
        "anomalies": anomalies,
        "kcb_next_close": stat(kcb_close),
        "kcb_next_gap": stat(kcb_gap),
        "hh_next_close": stat(hh_close),
        "hh_next_gap": stat(hh_gap),
        "consistency": {
            "paired_n": len(paired),
            "kcb_down_pct": round(kcb_down / len(paired) * 100, 1) if paired else None,
            "hh_down_pct": round(hh_down / len(paired) * 100, 1) if paired else None,
            "both_down_pct": round(both_down / len(paired) * 100, 1) if paired else None,
        },
        "rows": rows,
    }


def baseline(kcb, hh):
    """基准：样本期内任意交易日的次日涨跌分布（不筛 SOXX 事件），作对照组。"""
    def dist(bars):
        cl = [chg(bars[i]["c"], bars[i - 1]["c"]) for i in range(1, len(bars))]
        return stat(cl)
    return {"kcb_all_days": dist(kcb), "hh_all_days": dist(hh)}


def recover_stats(rows):
    """SOXX大跌次日：低开后盘中收复(收盘>开盘)的比例 + 收盘相对开盘的修复幅度。"""
    out = {}
    for key, dkey in [("kcb", "kcb"), ("hh", "hh")]:
        sub = [r for r in rows if dkey + "_gap" in r]
        if not sub:
            continue
        low_open = [r for r in sub if r[dkey + "_gap"] < 0]
        # 收盘相对开盘 = 收盘涨跌% - 开盘跳空%（同以前收为基数，可近似相减）
        fix = [r[dkey + "_close"] - r[dkey + "_gap"] for r in low_open]
        rec = [x for x in fix if x > 0]
        out[dkey] = {
            "low_open_n": len(low_open),
            "low_open_pct": round(len(low_open) / len(sub) * 100, 1),
            "recover_pct": round(len(rec) / len(low_open) * 100, 1) if low_open else None,
            "mean_intraday_fix": round(statistics.mean(fix), 2) if fix else None,
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--thresholds", default="2,3,4,5", help="逗号分隔的跌幅阈值(%%)，主口径3")
    ap.add_argument("--detail", action="store_true", help="打印主口径逐事件明细")
    args = ap.parse_args()

    soxx = load_soxx()
    kcb = load_ash("sh", "000688", 1000)
    hh = load_ash("sh", "688347", 1000)
    print("数据: SOXX %d根(%s->%s) | 科创50 %d根(%s->%s) | 华虹 %d根(%s->%s)" % (
        len(soxx), soxx[0]["d"], soxx[-1]["d"],
        len(kcb), kcb[0]["d"], kcb[-1]["d"],
        len(hh), hh[0]["d"], hh[-1]["d"]))

    base = baseline(kcb, hh)
    print("\n===== 基准对照（任意交易日，不筛SOXX）====")
    for key, label in [("kcb_all_days", "科创50"), ("hh_all_days", "华虹")]:
        s = base[key]
        print("  %s 日涨跌: 均值%+.2f%% 中位%+.2f%% 下跌占比%.0f%% (n=%d)" % (
            label, s["mean"], s["median"], s["down_pct"], s["n"]))

    results = {}
    for t in [float(x) for x in args.thresholds.split(",")]:
        r = run(soxx, kcb, hh, t)
        results[int(t)] = r
        print("\n===== SOXX 单日跌幅 >= -%.0f%% =====" % t)
        print("事件 %d 次（有完整次日 bar %d 次）" % (r["events_total"], r["events_with_next"]))
        for key, label in [("kcb_next_gap", "科创50次日开盘跳空"),
                           ("kcb_next_close", "科创50次日收盘涨跌"),
                           ("hh_next_gap", "华虹次日开盘跳空"),
                           ("hh_next_close", "华虹次日收盘涨跌")]:
            s = r[key]
            if s:
                print("  %s: 均值%+.2f%% 中位%+.2f%% 下跌占比%.0f%% (n=%d)" % (
                    label, s["mean"], s["median"], s["down_pct"], s["n"]))
            else:
                print("  %s: 无样本" % label)
        c = r["consistency"]
        if c["paired_n"]:
            print("  一致率(配对n=%d): 科创50跟跌%.0f%% 华虹跟跌%.0f%% 两者同跌%.0f%%" % (
                c["paired_n"], c["kcb_down_pct"], c["hh_down_pct"], c["both_down_pct"]))
        rec = recover_stats(r["rows"])
        for dkey, label in [("kcb", "科创50"), ("hh", "华虹")]:
            if dkey in rec:
                x = rec[dkey]
                print("  %s 低开后: 低开率%.0f%% 盘中收复率%.0f%% 收盘-开盘均值%+.2f%% (低开n=%d)" % (
                    label, x["low_open_pct"], x["recover_pct"], x["mean_intraday_fix"], x["low_open_n"]))
        if r["anomalies"]:
            print("  异常跳变(疑似拆股,已剔除):", r["anomalies"])
        r["recover"] = rec

    results["_baseline"] = base
    if args.detail:
        r = results.get(3) or results.get(list(results.keys())[0])
        print("\n===== 逐事件明细（阈值 -%.0f%%）====" % r["threshold"])
        print("%-12s %7s | %-12s %7s %7s | %-12s %7s %7s" % (
            "SOXX日", "跌幅", "科创次日", "收盘%", "跳空%", "华虹次日", "收盘%", "跳空%"))
        for x in r["rows"]:
            print("%-12s %+6.2f%% %12s %+7.2f %+7.2f | %-12s %s %s" % (
                x["soxx_d"], x["soxx_chg"], x["kcb_d"], x["kcb_close"], x["kcb_gap"],
                x.get("hh_d", "-"),
                ("%+.2f" % x["hh_close"]) if "hh_close" in x else "-",
                ("%+.2f" % x["hh_gap"]) if "hh_gap" in x else "-"))

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp", "soxx_kcb_hh_result.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print("\n结果已存:", out)


if __name__ == "__main__":
    main()
