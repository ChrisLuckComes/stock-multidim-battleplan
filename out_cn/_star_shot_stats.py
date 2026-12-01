# -*- coding: utf-8 -*-
"""放量射击之星（高换手长上影、收在区间下半部）之后的走势统计。

用于验证老罗 2026-12-01 对富瀚微的判断：「放量射击之星 = 故意做突破图形实则派发，
短时间内需要调整」——把「主力意图」换成可证伪的供需口径，只问：
  这种形态之后 1/3/5/10/20 日的收益分布、胜率、最大回撤是多少，与全样本基准差多少。

数据：data/screener.db（前复权，5004 只，2023-07-12→2026-12-01）。
事件条件（日线可算）：
  A 振幅 ≥ 12%
  B 上影 ≥ 5%（(H−max(O,C))/C）
  C 收盘在当日区间下半部（(C−L)/(H−L) ≤ 0.45）
  D 量比 v/MA20(v) ≥ 1.2
  E 当日收红（C ≥ prevC，即「做成突破的样子」）
  F 非涨跌停/一字（|chg| ≤ 19% 且 H > L）
"""
import io
import json
import os
import statistics as st
import sqlite3
import sys
from collections import defaultdict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "data", "screener.db")
HORIZONS = (1, 3, 5, 10, 20)


def load():
    con = sqlite3.connect(DB)
    try:
        rows = con.execute("select code,d,o,h,l,c,v from bars order by code,d").fetchall()
    finally:
        con.close()
    g = defaultdict(list)
    for code, d, o, h, l, c, v in rows:
        g[code].append((d, float(o), float(h), float(l), float(c), float(v)))
    return g


def dist(vals):
    if not vals:
        return None
    return {"n": len(vals),
            "med": round(st.median(vals), 2),
            "mean": round(sum(vals) / len(vals), 2),
            "win": round(sum(1 for x in vals if x > 0) / len(vals) * 100, 1),
            "p25": round(sorted(vals)[int(len(vals) * 0.25)], 2),
            "p75": round(sorted(vals)[int(len(vals) * 0.75)], 2)}


def main():
    g = load()
    ev = {h: [] for h in HORIZONS}          # 事件后 T+n 收益
    ev_mdd = {h: [] for h in HORIZONS}      # 事件后 T+n 内最大回撤（最低点）
    base = {h: [] for h in HORIZONS}
    ev_hi, ev_lo = {h: [] for h in HORIZONS}, {h: [] for h in HORIZONS}
    n_ev = 0
    for code, bars in g.items():
        closes = [b[4] for b in bars]
        vols = [b[5] for b in bars]
        n = len(bars)
        for i in range(21, n - 21):
            pc = closes[i - 1]
            if pc <= 0:
                continue
            # 基准：所有交易日的 T+n 收益
            for h in HORIZONS:
                if i + h < n:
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
            vr = v / v20 if v20 else 0
            if not (amp >= 12 and up_sh >= 5 and pos <= 0.45 and vr >= 1.2
                    and chg >= 0 and chg <= 19):
                continue
            n_ev += 1
            # 250 日位置分层
            lo250, hi250 = min(l_ for _, _, _, l_, _, _ in bars[max(0, i - 249):i + 1]), \
                max(x[2] for x in bars[max(0, i - 249):i + 1])
            p250 = (c - lo250) / (hi250 - lo250) * 100 if hi250 > lo250 else 50
            for h in HORIZONS:
                if i + h < n:
                    r = (closes[i + h] / c - 1) * 100
                    mn = (min(x[3] for x in bars[i + 1:i + h + 1]) / c - 1) * 100
                    ev[h].append(r)
                    ev_mdd[h].append(mn)
                    (ev_hi if p250 >= 70 else ev_lo)[h].append(r)
    print("事件数:", n_ev, " 覆盖股票:", len(g))
    print()
    print("%-4s %-32s %-32s" % ("T+", "事件后（放量射击之星）", "全样本基准"))
    for h in HORIZONS:
        a, b = dist(ev[h]), dist(base[h])
        print("T+%-3d n=%-6d 中位%+6.2f%% 均%+6.2f%% 胜率%5.1f%% [p25 %+6.2f, p75 %+6.2f]"
              % (h, a["n"], a["med"], a["mean"], a["win"], a["p25"], a["p75"]))
        print("      基准      中位%+6.2f%% 均%+6.2f%% 胜率%5.1f%% [p25 %+6.2f, p75 %+6.2f]"
              % (b["med"], b["mean"], b["win"], b["p25"], b["p75"]))
    print()
    print("事件后 N 日内最低点（相对事件日收盘）：")
    for h in HORIZONS[2:]:
        a = dist(ev_mdd[h])
        print("  T+%-3d n=%-6d 中位%+6.2f%% 最差(中位下10分位)%+6.2f%%"
              % (h, a["n"], a["med"], sorted(ev_mdd[h])[int(len(ev_mdd[h]) * 0.1)]))
    print()
    print("按 250 日位置分层（T+5 / T+10 / T+20 中位收益）：")
    for h in (5, 10, 20):
        hi, lo = dist(ev_hi[h]), dist(ev_lo[h])
        if hi and lo:
            print("  T+%-3d 高位(≥70%%): n=%-5d 中位%+6.2f%% 胜率%5.1f%% | 低位(<70%%): n=%-5d 中位%+6.2f%% 胜率%5.1f%%"
                  % (h, hi["n"], hi["med"], hi["win"], lo["n"], lo["med"], lo["win"]))
    json.dump({"n_ev": n_ev,
               "ev": {h: dist(ev[h]) for h in HORIZONS},
               "base": {h: dist(base[h]) for h in HORIZONS},
               "mdd": {h: dist(ev_mdd[h]) for h in HORIZONS},
               "ev_hi": {h: dist(ev_hi[h]) for h in HORIZONS},
               "ev_lo": {h: dist(ev_lo[h]) for h in HORIZONS}},
              open("out_cn/_star_shot_stats.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
