"""尾盘拉升 → 次日低开？全样本验证（老罗 2026-12-02「为什么拉尾盘总是次日低开杀跌」）

数据：data/screener.db bars，2023-07-12 ~ 2026-12-01，5004 只。

⚠ 口径限制（必须先说）：日线无法直接观测 14:30 那一根。这里用**收盘位置**
`posC=(c-l)/(h-l)` 作代理：
  A 收在最高   posC ≥ 0.95   —— 收盘即当日最高附近，几乎只能是尾盘拉到收盘
  B 收在次高   0.80 ≤ posC < 0.95
  C 中位收盘   0.50 ≤ posC < 0.80
  D 冲高回落   posC < 0.50   —— 尾盘被人砸下来
  E 收在最低   posC ≤ 0.15   —— 尾盘跳水
均为「当日涨幅 ≥ 3% 且未涨停」的阳线样本，剔除新股与停牌断层。

度量：gap = 次日开盘 / 今日收盘 − 1；超额 gap = gap − **同日全样本中位 gap**
（不减全池基准的话，测出来的全是「大盘次日爱低开」，跟尾盘无关）。
"""
import io
import sqlite3
import statistics as st
import sys
from collections import defaultdict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def limit_of(code):
    c = code[2:]
    if c.startswith(("30", "68")):
        return 0.20
    if c.startswith(("8", "4", "920")):
        return 0.30
    return 0.10


con = sqlite3.connect("data/screener.db")
rows = con.execute("select code,d,o,h,l,c from bars order by code,d").fetchall()
bycode = defaultdict(list)
for r in rows:
    bycode[r[0]].append(r[1:])

daygap = defaultdict(list)
obs = []
for code, seq in bycode.items():
    if len(seq) < 80:
        continue
    lim = limit_of(code)
    n = len(seq)
    for i in range(65, n - 1):
        d, o, h, l, c = seq[i]
        pc = seq[i - 1][4]
        if not pc or not c or c <= 0:
            continue
        chg = c / pc - 1
        if chg < 0.03 or chg >= lim * 0.985:
            continue  # 只要涨幅≥3%的非涨停阳线
        rng = h - l
        if rng <= 0:
            continue
        posc = (c - l) / rng
        nx = seq[i + 1]
        gap = nx[1] / c - 1
        ret1 = nx[4] / c - 1
        lo1 = nx[3] / c - 1
        daygap[d].append(gap)
        # 60 日位置（用收盘价序列，非最高最低，避免单日插针污染）
        w = [seq[j][4] for j in range(i - 59, i + 1)]
        lo60, hi60 = min(w), max(w)
        pos60 = (c - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5
        obs.append((d, gap, ret1, lo1, posc, chg, pos60, code))

med = {d: st.median(v) for d, v in daygap.items() if len(v) >= 200}

buckets = [
    ("A 收在最高 posC≥0.95", lambda o: o[4] >= 0.95),
    ("B 收在次高 0.80~0.95", lambda o: 0.80 <= o[4] < 0.95),
    ("C 中位收盘 0.50~0.80", lambda o: 0.50 <= o[4] < 0.80),
    ("D 冲高回落 <0.50", lambda o: o[4] < 0.50),
    ("E 收在最低 ≤0.15", lambda o: o[4] <= 0.15),
]


def report(title, sel):
    print("\n== %s ==" % title)
    print("%-22s %7s %8s %8s %8s %9s %8s %7s" % ("组", "N", "gap均值", "gap中位", "低开率", "超额gap", "次日全天", "胜率"))
    for name, fn in buckets:
        sub = [o for o in sel if fn(o) and o[0] in med]
        if len(sub) < 30:
            continue
        gaps = [o[1] for o in sub]
        exc = [o[1] - med[o[0]] for o in sub]
        rets = [o[2] for o in sub]
        lowopen = sum(1 for g in gaps if g < 0) / len(gaps)
        win = sum(1 for r in rets if r > 0) / len(rets)
        print("%-22s %7d %+7.2f%% %+7.2f%% %7.1f%% %+8.3f%% %+7.2f%% %6.1f%%"
              % (name, len(sub), st.mean(gaps) * 100, st.median(gaps) * 100, lowopen * 100,
                 st.mean(exc) * 100, st.mean(rets) * 100, win * 100))


report("全样本（涨幅≥3% 非涨停阳线）", obs)
report("位置高位 pos60 ≥ 0.70", [o for o in obs if o[6] >= 0.70])
report("位置低位 pos60 ≤ 0.30", [o for o in obs if o[6] <= 0.30])
report("当日涨幅 ≥ 7%（大阳）", [o for o in obs if o[5] >= 0.07])
report("当日涨幅 3%~5%（小阳）", [o for o in obs if 0.03 <= o[5] < 0.05])

# 关键对拍：A（收最高）vs D（冲高回落）在同一位置档内
print("\n== 同位置档内 A vs D 对拍（超额 gap） ==")
print("%-14s %6s %10s %6s %10s %10s" % ("pos60档", "A_N", "A超额", "D_N", "D超额", "A−D"))
for lo, hi, lab in [(0, 0.3, "低位 0~0.3"), (0.3, 0.7, "中位 0.3~0.7"), (0.7, 1.01, "高位 0.7~1")]:
    a = [o[1] - med[o[0]] for o in obs if o[4] >= 0.95 and lo <= o[6] < hi and o[0] in med]
    dd = [o[1] - med[o[0]] for o in obs if o[4] < 0.50 and lo <= o[6] < hi and o[0] in med]
    if len(a) < 30 or len(dd) < 30:
        continue
    print("%-14s %6d %+9.3f%% %6d %+9.3f%% %+9.3f%%"
          % (lab, len(a), st.mean(a) * 100, len(dd), st.mean(dd) * 100, (st.mean(a) - st.mean(dd)) * 100))
