# -*- coding: utf-8 -*-
"""放量长上影：射击之星 vs 仙人指路 的可证伪区分条件。

在 1256 个「放量长上影」事件上做分层，看哪一类子样本后续是正期望
（即「仙人指路 / 试盘」），哪一类是派发。
分层变量：
  ① 250 日位置 pos250（<40 / 40~70 / ≥70）
  ② 事件前 20 日涨幅 pre20（<10% / ≥10%）
  ③ 次日确认 t1ok（T+1 收盘 > 事件日收盘 = 收回上影一半以上）
  ④ 上影 / ATR14 倍数
"""
import io
import os
import statistics as st
import sqlite3
import sys
from collections import defaultdict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "data", "screener.db")


def med(v):
    return round(st.median(v), 2) if v else None


def win(v):
    return round(sum(1 for x in v if x > 0) / len(v) * 100, 1) if v else None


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


def main():
    g = load()
    buckets = defaultdict(lambda: {"r5": [], "r20": [], "mdd5": []})

    def add(key, r5, r20, mdd5):
        b = buckets[key]
        b["r5"].append(r5)
        b["r20"].append(r20)
        b["mdd5"].append(mdd5)

    n = 0
    for code, bars in g.items():
        closes = [b[4] for b in bars]
        vols = [b[5] for b in bars]
        m = len(bars)
        for i in range(60, m - 21):
            pc = closes[i - 1]
            if pc <= 0:
                continue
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
            n += 1
            # ATR14
            trs = []
            for k in range(i - 13, i + 1):
                hi, lo, pcc = bars[k][2], bars[k][3], closes[k - 1]
                trs.append(max(hi - lo, abs(hi - pcc), abs(lo - pcc)))
            atr = sum(trs) / len(trs)
            atr_pct = atr / c * 100
            # 250 日位置
            seg = bars[max(0, i - 249):i + 1]
            lo250 = min(x[3] for x in seg)
            hi250 = max(x[2] for x in seg)
            p250 = (c - lo250) / (hi250 - lo250) * 100 if hi250 > lo250 else 50
            pre20 = (c / closes[i - 20] - 1) * 100
            t1ok = closes[i + 1] > c if i + 1 < m else False
            r5 = (closes[i + 5] / c - 1) * 100 if i + 5 < m else None
            r20 = (closes[i + 20] / c - 1) * 100 if i + 20 < m else None
            mdd5 = (min(x[3] for x in bars[i + 1:i + 6]) / c - 1) * 100 if i + 5 < m else None
            if None in (r5, r20, mdd5):
                continue
            pos_k = "低位<40" if p250 < 40 else ("中位40-70" if p250 < 70 else "高位≥70")
            pre_k = "前20日<10%" if pre20 < 10 else "前20日≥10%"
            t1_k = "次日收回" if t1ok else "次日未收回"
            sh_k = "上影<1ATR" if up_sh < atr_pct else "上影≥1ATR"
            for k in (("ALL",), (pos_k,), (pre_k,), (t1_k,), (sh_k,),
                      (pos_k, t1_k), (pos_k, pre_k)):
                add(k, r5, r20, mdd5)
    print("事件数:", n)
    print()
    print("%-26s %-6s %8s %8s %8s %8s %8s" %
          ("分组", "n", "T+5中位", "T+5胜率", "5日最低", "T+20中位", "T+20胜率"))
    order = ["ALL", "低位<40", "中位40-70", "高位≥70",
             "前20日<10%", "前20日≥10%", "次日收回", "次日未收回",
             "上影<1ATR", "上影≥1ATR"]
    for k in order:
        b = buckets.get((k,))
        if not b:
            continue
        print("%-26s %-6d %+8.2f %8.1f %+8.2f %+8.2f %8.1f" %
              (k, len(b["r5"]), med(b["r5"]), win(b["r5"]), med(b["mdd5"]),
               med(b["r20"]), win(b["r20"])))
    print()
    print("交叉（位置 × 次日确认）：")
    for p in ("低位<40", "中位40-70", "高位≥70"):
        for t in ("次日收回", "次日未收回"):
            b = buckets.get((p, t))
            if not b:
                continue
            print("  %-10s %-10s n=%-5d T+5 %+7.2f%% (%4.1f%%)  5日最低 %+7.2f%%  T+20 %+7.2f%% (%4.1f%%)" %
                  (p, t, len(b["r5"]), med(b["r5"]), win(b["r5"]),
                   med(b["mdd5"]), med(b["r20"]), win(b["r20"])))
    print()
    print("交叉（位置 × 前20日涨幅）：")
    for p in ("低位<40", "中位40-70", "高位≥70"):
        for q in ("前20日<10%", "前20日≥10%"):
            b = buckets.get((p, q))
            if not b:
                continue
            print("  %-10s %-10s n=%-5d T+5 %+7.2f%% (%4.1f%%)  5日最低 %+7.2f%%  T+20 %+7.2f%% (%4.1f%%)" %
                  (p, q, len(b["r5"]), med(b["r5"]), win(b["r5"]),
                   med(b["mdd5"]), med(b["r20"]), win(b["r20"])))


if __name__ == "__main__":
    main()
