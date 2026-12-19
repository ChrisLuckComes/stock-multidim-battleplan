#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股样本复核低切战法（2026-12-19）。

与 bt_low_cheat.py 共用同一组 plan_A/A2/B2/C/D 口径，只是数据源换成东财美股
（data/scratch/us_lowcheat_bars.json，59 只纳斯达克大盘股，600 根日线）。
RS 基准无指数历史 ⇒ 用样本等权净值曲线代替（相对强弱代理）。

用法：
  python research/bt_low_cheat_us.py --fetch          # 重新取数
  python research/bt_low_cheat_us.py                  # 跑回测
"""
import argparse
import json
import os
import statistics
import sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "research"))
sys.path.insert(0, os.path.join(ROOT, "gates"))

import bt_low_cheat as LC  # noqa: E402

BARS_FILE = os.path.join(ROOT, "scratch", "us_lowcheat_bars.json")
UNIVERSE = ("EME MTZ PWR FIX ROK ETN EMR HON CAT DE URI AON AIG CB PH GL TT JCI "
            "LII WCN RSG WM PAYX ADP V MA ACN IBM ORCL CRM ADBE NXPI TXN AVGO AMD "
            "MU LRCX KLAC AMAT ASML TSM NVDA MSFT GOOGL META AMZN AAPL COST WMT "
            "HD LOW NKE SBUX MCD KO PEP PG CL UNH LLY JNJ ABBV MRK PFE XOM CVX "
            "COP SLB BA LMT RTX GE HII NOC GD").split()


def fetch():
    import rule123 as R
    out = {}
    for s in UNIVERSE:
        try:
            b, _, _ = R.bars_from_em_us(s, klt=101, lmt=600)
            if b and len(b) >= 200:
                out[s] = b
        except Exception:
            pass
    os.makedirs(os.path.dirname(BARS_FILE), exist_ok=True)
    with open(BARS_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("fetched", len(out), "tickers ->", BARS_FILE)


def equal_weight_index(bars_map):
    """样本等权净值：每日各票收益均值累乘，作为 RS 代理。"""
    by_date = defaultdict(list)
    for bars in bars_map.values():
        for i in range(1, len(bars)):
            r = bars[i]["c"] / bars[i - 1]["c"] - 1
            if abs(r) < 0.5:            # 排除拆股/数据异常
                by_date[bars[i]["d"]].append(r)
    out, nav = {}, 1.0
    for d in sorted(by_date):
        nav *= (1 + sum(by_date[d]) / len(by_date[d]))
        out[d] = nav
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    args = ap.parse_args()
    if args.fetch or not os.path.exists(BARS_FILE):
        fetch()
    bars_map = json.load(open(BARS_FILE, encoding="utf-8"))
    idx = equal_weight_index(bars_map)
    print("tickers", len(bars_map), "index days", len(idx))

    res = {k: [] for k in ("A", "A2", "B2", "C", "D")}
    n_sig = 0
    for code, bars in bars_map.items():
        for t in range(90, len(bars) - LC.HORIZON - 2):
            s = LC._setup(bars, t, idx)
            if not s:
                continue
            n_sig += 1
            for k, fn in (("A", LC.plan_A), ("A2", LC.plan_A2),
                          ("B2", LC.plan_B2), ("C", LC.plan_C),
                          ("D", LC.plan_D)):
                o = fn(bars, s)
                if o:
                    o["code"] = code
                    o.pop("exit", None)
                    res[k].append(o)

    out = {"market": "US", "n_tickers": len(bars_map), "n_signals": n_sig,
           "horizon": LC.HORIZON, "rs_baseline": "equal_weight_sample",
           "A_active_low_cheat_deepstop": LC._stats(res["A"]),
           "A2_active_low_cheat_tightstop": LC._stats(res["A2"]),
           "B2_pullback_to_ma10": LC._stats(res["B2"]),
           "C_classic_breakout": LC._stats(res["C"]),
           "D_passive_limit": LC._stats(res["D"]),
           "trigger_rate": {k: round(len(res[k]) / n_sig * 100, 1) if n_sig else 0
                            for k in ("A", "A2", "B2", "C", "D")}}
    path = os.path.join(ROOT, "scratch", "bt_low_cheat_us.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("->", path)


if __name__ == "__main__":
    main()
