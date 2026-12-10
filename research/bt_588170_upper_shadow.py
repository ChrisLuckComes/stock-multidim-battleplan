#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""588170 单标的上影线回测：这种冲高回落后，一般调整多少？

老罗 2026-12-10 问「上影线一般对应调整 5%-10%？」→ 只回测 588170 给真实分位。

口径（可执行、无未来函数）
--------------------------
1. 复权：2026-07-06 是 3:1 份额折算（前收 3.579 → 开盘 1.212），折算前价格 /3、
   成交量 *3，使前后可比；否则 -66% 跳变会污染所有百分比统计。
2. 上影线定义（对标今天 12-10：高 0.94 / 收 0.86 级别）：
     upper = high - max(open, close)
     upper_ratio = upper / close        （占收盘）
     upper_share = upper / (high - low) （占当日全幅）
   事件 = upper_ratio >= 2% 且 upper_share >= 50%；另跑敏感度（1.5%/40%、3%/60%）。
3. 前瞻：事件日**收盘**起算，后 k=1/3/5/10 根内的最大回撤 =
     min(low[t+1..t+k]) / close[t] - 1
   同时给「后 k 根收盘收益」和「是否曾 <= -5% / -10%」的命中率。
4. 对照基准 = 全样本同口径随机日的最大回撤（不是拿强势票比形态，避免 beta 混淆）。

用法：
  python research/bt_588170_upper_shadow.py
"""
import io
import json
import os
import sys

HERE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, HERE)
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

CACHE = os.path.join(HERE, "data", "cache", "cn_588170.json")
SPLIT_DATE = "2026-07-06"
SPLIT_RATIO = 3.0


def load_bars():
    d = json.load(open(CACHE, encoding="utf-8"))
    bars = []
    for b in d["bars"]:
        x = dict(b)
        if x["d"] < SPLIT_DATE:          # 折算前统一 /3，量 *3
            for k in ("o", "h", "l", "c"):
                x[k] = round(x[k] / SPLIT_RATIO, 6)
            x["v"] = x["v"] * SPLIT_RATIO
        bars.append(x)
    return bars


def upper_metrics(b):
    rng = b["h"] - b["l"]
    up = b["h"] - max(b["o"], b["c"])
    if b["c"] <= 0 or rng <= 0:
        return None
    return {
        "upper_ratio": up / b["c"] * 100,       # 占收盘 %
        "upper_share": up / rng * 100,          # 占全幅 %
        "chg": (b["c"] / b["o"] - 1) * 100,
        "intraday_high": (b["h"] / b["c"] - 1) * 100,  # 最高相对收盘
    }


def stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    def q(p):
        idx = p * (n - 1)
        lo, hi = int(idx), min(int(idx) + 1, n - 1)
        return s[lo] + (s[hi] - s[lo]) * (idx - lo)
    return {
        "n": n,
        "mean": sum(s) / n,
        "p10": q(0.10), "p25": q(0.25), "med": q(0.50),
        "p75": q(0.75), "p90": q(0.90),
        "hit_le5": sum(1 for v in s if v <= -5) / n * 100,
        "hit_le10": sum(1 for v in s if v <= -10) / n * 100,
    }


def fwd_path(bars, i, k):
    """事件日收盘起算，后 k 根最大回撤 / 收盘收益。"""
    if i + k >= len(bars):
        return None, None
    c0 = bars[i]["c"]
    seg = bars[i + 1:i + 1 + k]
    lo = min(b["l"] for b in seg)
    end = seg[-1]["c"]
    return (lo / c0 - 1) * 100, (end / c0 - 1) * 100


def run(bars, ur_min, us_min, k_list, min_gap=3):
    n = len(bars)
    ev = []
    last = -999
    for i in range(20, n - 1):
        m = upper_metrics(bars[i])
        if not m:
            continue
        if m["upper_ratio"] >= ur_min and m["upper_share"] >= us_min:
            if i - last < min_gap:      # 连续性去重：3 根内只取第一个
                continue
            last = i
            rec = {"d": bars[i]["d"], "ur": round(m["upper_ratio"], 2),
                   "us": round(m["upper_share"], 2),
                   "chg": round(m["chg"], 2),
                   "ih": round(m["intraday_high"], 2),
                   "c": bars[i]["c"], "lo": {}}
            ok = True
            for k in k_list:
                dd, ret = fwd_path(bars, i, k)
                if dd is None:
                    ok = False
                    break
                rec["lo"][k] = (round(dd, 2), round(ret, 2))
            if ok:
                ev.append(rec)
    return ev


def baseline(bars, k_list):
    """全样本日（排除事件去重影响）基准最大回撤。"""
    out = {k: [] for k in k_list}
    for i in range(20, len(bars) - 1):
        for k in k_list:
            dd, _ = fwd_path(bars, i, k)
            if dd is not None:
                out[k].append(dd)
    return out


def main():
    bars = load_bars()
    print(f"588170 复权后 {len(bars)} 根：{bars[0]['d']} -> {bars[-1]['d']}")
    print(f"（{SPLIT_DATE} 前价格 /3、量 *3，消除份额折算跳变）\n")
    K = [1, 3, 5, 10]
    base = baseline(bars, K)

    cases = [
        ("主口径 upper>=2% & share>=50%", 2.0, 50.0),
        ("宽松 upper>=1.5% & share>=40%", 1.5, 40.0),
        ("严格 upper>=3% & share>=60%", 3.0, 60.0),
    ]
    for label, ur, us in cases:
        ev = run(bars, ur, us, K)
        print("=" * 78)
        print(f"{label}  命中 {len(ev)} 次")
        print("=" * 78)
        if not ev:
            print("  无样本\n")
            continue
        print(f"{'日期':<12}{'上影/收':>8}{'上影/幅':>8}{'当日':>7}{'最高距收':>9}"
              f"  | " + "  ".join(f"后{k}日回撤" for k in K))
        for e in ev:
            cols = "  ".join(f"{e['lo'][k][0]:>8.1f}%" for k in K)
            print(f"{e['d']:<12}{e['ur']:>8.1f}{e['us']:>8.1f}{e['chg']:>7.1f}"
                  f"{e['ih']:>9.1f}  | {cols}")
        print()
        for k in K:
            dd = stats([e["lo"][k][0] for e in ev])
            ret = stats([e["lo"][k][1] for e in ev])
            b = stats(base[k])
            print(f"  后{k:>2}日 回撤: 中位 {dd['med']:>6.1f}%  均值 {dd['mean']:>6.1f}%"
                  f"  P25 {dd['p25']:>6.1f}%  P75 {dd['p75']:>6.1f}%"
                  f"  <=-5% {dd['hit_le5']:>5.1f}%  <=-10% {dd['hit_le10']:>5.1f}%"
                  f"  | 收盘收益中位 {ret['med']:>6.1f}%"
                  f"  | 基准回撤中位 {b['med']:>6.1f}%")
        print()

    # ---- 位置分组：验证「位置比形态重要」（深调是否集中在主跌段）----
    print("=" * 78)
    print("位置分组（主口径 upper>=2% & share>=50%）：趋势位置才是深调主因？")
    print("=" * 78)
    ev = run(bars, 2.0, 50.0, K)
    groups = {"MA20上方(上升段)": [], "MA20下方(下降段)": []}
    for e in ev:
        i = next(j for j, b in enumerate(bars) if b["d"] == e["d"])
        if i < 20:
            continue
        ma20 = sum(b["c"] for b in bars[i - 20:i]) / 20
        key = "MA20上方(上升段)" if bars[i]["c"] > ma20 else "MA20下方(下降段)"
        groups[key].append(e)
    for key, arr in groups.items():
        print(f"\n  [{key}]  n={len(arr)}")
        for k in [3, 5, 10]:
            dd = stats([x["lo"][k][0] for x in arr])
            if dd:
                dates = ", ".join(x["d"][5:] for x in arr)
                print(f"    后{k:>2}日 中位 {dd['med']:>6.1f}%  均值 {dd['mean']:>6.1f}%"
                      f"  P25 {dd['p25']:>6.1f}%  <=-10% {dd['hit_le10']:>5.1f}%")
                print(f"       样本: {dates}")
    print()


if __name__ == "__main__":
    main()
