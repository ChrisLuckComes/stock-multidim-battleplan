#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""放量长上影：射击之星 vs 仙人指路 —— L006 的可复现回测（2026-12-01）。

背景
----
老罗 2026-12-01 对富瀚微 300613 当日 K 线（开 82.90 / 高 97.77 / 低 82.77 / 收 88.98，
成交 36.03 亿、换手 18.12%、VWAP 90.47）判定「主力做突破图形实则派发」并要求规避、
要求固化规则。本脚本把「主力意图」换成可证伪口径，只问统计事实：

  ① 这种 K 线之后 1/3/5/10/20 日的收益分布、胜率、最大回撤，与全样本基准差多少；
  ② 分层之后，哪一类子样本是正期望（= 仙人指路 / 试盘），哪一类是派发。

事件条件（全部日线可算，与 `top_judgment` 字段同源）
-----------------------------------------------------
  A 振幅 ≥ 12%
  B 上影 ≥ 5%（(H − max(O,C)) / C）
  C 收盘落在当日区间下半部（(C − L)/(H − L) ≤ 0.45）  ← 等价于 top_judgment 的 body_r/upper_r 组合
  D 量比 ≥ 1.2（v / MA20(v)）
  E 当日收红（C ≥ prevC，即「做成突破的样子」）
  F 非涨跌停 / 一字（0 ≤ chg ≤ 19% 且 H > L）

数据：`data/screener.db`（前复权，5004 只，2023-07-12 起）。

跑法
----
    python research/bt_up_shadow_2026-12-01.py            # 全量（≈40~90s）
    python research/bt_up_shadow_2026-12-01.py --json out_cn/_star_shot.json

结论（写进 `references/trade-lessons.md` L006，改阈值会同时推翻该条）
--------------------------------------------------------------------
  · 位置分层几乎没有区分度（低位 31.2% / 中位 29.5% / 高位 33.6% 胜率）；
  · 唯一次日确认：T+1 收盘 > 事件日收盘 ⇒ T+5 +1.21%/胜率 54.5%；
    T+1 收盘 ≤ 事件日收盘 ⇒ T+5 −7.29%/胜率 23.1%；
  · 前 20 日涨幅 ≥10% 是加劣项（T+20 −9.70% vs −6.22%）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics as st
import sys
from collections import defaultdict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
DB = os.path.join(_ROOT, "data", "screener.db")

HORIZONS = (1, 3, 5, 10, 20)
# 事件阈值（L006 口径，改这里必须同步 trade-lessons.md L006）
AMP_MIN = 12.0
UP_SHADOW_MIN = 5.0
CLOSE_POS_MAX = 0.45
RVOL_MIN = 1.2
CHG_MAX = 19.0
WARMUP = 60          # 前置 bar（ATR14 + MA20量 + 250日位置）


def _dist(vals):
    if not vals:
        return None
    s = sorted(vals)
    return {"n": len(vals),
            "med": round(st.median(vals), 2),
            "mean": round(sum(vals) / len(vals), 2),
            "win": round(sum(1 for x in vals if x > 0) / len(vals) * 100, 1),
            "p25": round(s[int(len(s) * 0.25)], 2),
            "p75": round(s[int(len(s) * 0.75)], 2),
            "p10": round(s[int(len(s) * 0.10)], 2)}


def load(limit=None):
    if not os.path.isfile(DB):
        sys.exit("缺 data/screener.db（先跑 screener 落库）")
    con = sqlite3.connect(DB)
    try:
        rows = con.execute(
            "select code,d,o,h,l,c,v from bars order by code,d").fetchall()
    finally:
        con.close()
    g = defaultdict(list)
    for code, d, o, h, l, c, v in rows:
        g[code].append((d, float(o), float(h), float(l), float(c), float(v)))
    if limit:
        g = dict(list(g.items())[:limit])
    return g


def scan(g):
    """返回 (事件收益 dict, 分层 dict, 基准 dict, 事件数)。"""
    ev = {h: [] for h in HORIZONS}
    ev_mdd = {h: [] for h in HORIZONS}
    base = {h: [] for h in HORIZONS}
    buckets = defaultdict(lambda: {"r5": [], "r20": [], "mdd5": []})
    n = 0
    for _code, bars in g.items():
        closes = [b[4] for b in bars]
        vols = [b[5] for b in bars]
        m = len(bars)
        for i in range(WARMUP, m - max(HORIZONS)):
            pc = closes[i - 1]
            if pc <= 0:
                continue
            for h in HORIZONS:
                if i + h < m:
                    base[h].append((closes[i + h] / pc - 1) * 100)
            d, o, h_, l_, c, v = bars[i]
            rng = h_ - l_
            if rng <= 0:
                continue
            chg = (c / pc - 1) * 100
            amp = rng / pc * 100
            up_sh = (h_ - max(o, c)) / c * 100
            pos = (c - l_) / rng
            v20 = sum(vols[i - 20:i]) / 20
            rvol = v / v20 if v20 else 0
            if not (amp >= AMP_MIN and up_sh >= UP_SHADOW_MIN
                    and pos <= CLOSE_POS_MAX and rvol >= RVOL_MIN
                    and 0 <= chg <= CHG_MAX):
                continue
            n += 1
            # ATR14（真实波幅，含前收）
            trs = []
            for k in range(i - 13, i + 1):
                hi, lo, pcc = bars[k][2], bars[k][3], closes[k - 1]
                trs.append(max(hi - lo, abs(hi - pcc), abs(lo - pcc)))
            atr_pct = (sum(trs) / len(trs)) / c * 100
            seg = bars[max(0, i - 249):i + 1]
            lo250 = min(x[3] for x in seg)
            hi250 = max(x[2] for x in seg)
            p250 = (c - lo250) / (hi250 - lo250) * 100 if hi250 > lo250 else 50.0
            pre20 = (c / closes[i - 20] - 1) * 100
            t1ok = closes[i + 1] > c
            for h in HORIZONS:
                if i + h < m:
                    ev[h].append((closes[i + h] / c - 1) * 100)
                    ev_mdd[h].append(
                        (min(x[3] for x in bars[i + 1:i + h + 1]) / c - 1) * 100)
            r5 = (closes[i + 5] / c - 1) * 100
            r20 = (closes[i + 20] / c - 1) * 100
            mdd5 = (min(x[3] for x in bars[i + 1:i + 6]) / c - 1) * 100
            pos_k = "低位<40" if p250 < 40 else ("中位40-70" if p250 < 70 else "高位≥70")
            pre_k = "前20日<10%" if pre20 < 10 else "前20日≥10%"
            t1_k = "次日收回" if t1ok else "次日未收回"
            sh_k = "上影<1ATR" if up_sh < atr_pct else "上影≥1ATR"
            keys = [("ALL",), (pos_k,), (pre_k,), (t1_k,), (sh_k,),
                    (pos_k, t1_k), (pos_k, pre_k)]
            for k in keys:
                b = buckets[k]
                b["r5"].append(r5)
                b["r20"].append(r20)
                b["mdd5"].append(mdd5)
    return ev, ev_mdd, base, buckets, n


def report(ev, ev_mdd, base, buckets, n):
    L = []
    L.append("事件数: %d" % n)
    L.append("")
    L.append("%-6s %-42s %-30s" % ("T+", "事件后（放量长上影）", "全样本基准"))
    for h in HORIZONS:
        a, b = _dist(ev[h]), _dist(base[h])
        L.append("T+%-4d n=%-6d 中位%+6.2f%% 均%+6.2f%% 胜率%5.1f%% [p25%+7.2f, p75%+6.2f]"
                 % (h, a["n"], a["med"], a["mean"], a["win"], a["p25"], a["p75"]))
        L.append("      基准        中位%+6.2f%% 均%+6.2f%% 胜率%5.1f%%"
                 % (b["med"], b["mean"], b["win"]))
    L.append("")
    L.append("事件后 N 日内最低点（相对事件日收盘）：")
    for h in (5, 10, 20):
        a = _dist(ev_mdd[h])
        L.append("  T+%-4d 中位%+7.2f%%  p10(最惨 10%%)%+8.2f%%" %
                 (h, a["med"], a["p10"]))
    L.append("")
    L.append("%-26s %-6s %9s %9s %9s %9s %9s" %
             ("分层", "n", "T+5中位", "T+5胜率", "5日最低", "T+20中位", "T+20胜率"))
    for k in ("ALL", "低位<40", "中位40-70", "高位≥70",
              "前20日<10%", "前20日≥10%", "次日收回", "次日未收回",
              "上影<1ATR", "上影≥1ATR"):
        b = buckets.get((k,))
        if not b:
            continue
        L.append("%-26s %-6d %+9.2f %9.1f %+9.2f %+9.2f %9.1f" %
                 (k, len(b["r5"]), _dist(b["r5"])["med"], _dist(b["r5"])["win"],
                  _dist(b["mdd5"])["med"], _dist(b["r20"])["med"],
                  _dist(b["r20"])["win"]))
    L.append("")
    L.append("交叉（位置 × 次日确认）—— L006 的核心表：")
    for p in ("低位<40", "中位40-70", "高位≥70"):
        for t in ("次日收回", "次日未收回"):
            b = buckets.get((p, t))
            if not b:
                continue
            L.append("  %-10s %-10s n=%-5d T+5 %+7.2f%% (%4.1f%%)  5日最低 %+7.2f%%  T+20 %+7.2f%% (%4.1f%%)"
                     % (p, t, len(b["r5"]), _dist(b["r5"])["med"], _dist(b["r5"])["win"],
                        _dist(b["mdd5"])["med"], _dist(b["r20"])["med"],
                        _dist(b["r20"])["win"]))
    L.append("")
    L.append("交叉（位置 × 前20日涨幅）：")
    for p in ("低位<40", "中位40-70", "高位≥70"):
        for q in ("前20日<10%", "前20日≥10%"):
            b = buckets.get((p, q))
            if not b:
                continue
            L.append("  %-10s %-10s n=%-5d T+5 %+7.2f%% (%4.1f%%)  5日最低 %+7.2f%%  T+20 %+7.2f%% (%4.1f%%)"
                     % (p, q, len(b["r5"]), _dist(b["r5"])["med"], _dist(b["r5"])["win"],
                        _dist(b["mdd5"])["med"], _dist(b["r20"])["med"],
                        _dist(b["r20"])["win"]))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="放量长上影后走势统计（L006 可复现）")
    ap.add_argument("--json", help="另存结构化结果到该路径")
    ap.add_argument("--limit", type=int, help="只跑前 N 只（冒烟用）")
    a = ap.parse_args(argv)
    g = load(a.limit)
    ev, mdd, base, buckets, n = scan(g)
    text = report(ev, mdd, base, buckets, n)
    print(text)
    if a.json:
        payload = {"n_ev": n, "thresholds": {
            "amp_min": AMP_MIN, "up_shadow_min": UP_SHADOW_MIN,
            "close_pos_max": CLOSE_POS_MAX, "rvol_min": RVOL_MIN},
            "ev": {h: _dist(ev[h]) for h in HORIZONS},
            "base": {h: _dist(base[h]) for h in HORIZONS},
            "mdd": {h: _dist(mdd[h]) for h in (5, 10, 20)},
            "buckets": {"/".join(k): {"n": len(v["r5"]),
                                     "r5": _dist(v["r5"]),
                                     "r20": _dist(v["r20"]),
                                     "mdd5": _dist(v["mdd5"])}
                        for k, v in buckets.items()}}
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print("\n→ %s" % a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
