# -*- coding: utf-8 -*-
"""FTD直接上 vs 等回踩：创业板指全历史对拍"""
import json, sys, io, statistics as st
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
P = 'C:/Users/luoyu/.workbuddy/skills/stock-multidim-battleplan/out_cn/_cyb_daily.json'
b = json.load(open(P, encoding='utf-8'))
print(f"数据 {len(b)} 根 {b[0]['d']} ~ {b[-1]['d']}")

# ── 事件：3日累计涨幅>=5% 的暴力反弹 ──
# 结构高点 = 事件前60日(不含事件3日)的最高高点
# 突破日 t = 事件后20日内首个收盘站上结构高点的交易日
# A策略 = t 日收盘买，持有到 t+20 收盘
# B策略 = t 日后20日内，等收盘回踩到结构高点±3%区间(或回踩MA5)才买；
#         若无回踩 => 踏空，记 0 收益（并统计踏空率）
rows = []
for i in range(120, len(b)-45):
    r3 = (b[i]['c']/b[i-3]['c']-1)*100
    if r3 < 5: continue
    pre = b[i-60:i-3]
    sh = max(pre, key=lambda x: x['h'])
    resist = sh['h']
    t = None
    for j in range(i+1, min(i+21, len(b)-21)):
        if b[j]['c'] > resist:
            t = j
            break
    if t is None: continue
    # A: 突破日收盘买入
    a_ret = (b[t+20]['c']/b[t]['c']-1)*100
    # A 极致: 突破当日买，持有5日/10日
    a5 = (b[min(t+5,len(b)-1)]['c']/b[t]['c']-1)*100
    a10 = (b[min(t+10,len(b)-1)]['c']/b[t]['c']-1)*100
    # B: 找回踩买点
    buy = None
    for j in range(t+1, min(t+21, len(b)-21)):
        back = b[j]['c']/resist - 1
        if -0.03 <= back <= 0.03 and b[j]['c'] < b[t]['c']:
            buy = j
            break
    if buy is None:
        b_ret = None
        wait_days = None
    else:
        b_ret = (b[min(buy+20, len(b)-1)]['c']/b[buy]['c']-1)*100
        wait_days = buy - t
    rows.append(dict(d=b[i]['d'], td=b[t]['d'], r3=r3, resist=resist,
                     a=a_ret, a5=a5, a10=a10, b=b_ret, wait=wait_days,
                     brkday=b[t]['d']))

print(f"\n暴力反弹+成功突破结构高点事件 {len(rows)} 次\n")

def line(nm, v):
    v = [x for x in v if x is not None]
    if not v: return
    print(f"{nm:<26} n={len(v):3}  中位 {st.median(v):+7.2f}%  均值 {st.mean(v):+7.2f}%  "
          f"正收益 {sum(1 for r in v if r>0)}/{len(v)} = {sum(1 for r in v if r>0)/len(v)*100:.1f}%")

line('A 突破日收盘买 · 持20日', [x['a'] for x in rows])
line('A 突破日收盘买 · 持10日', [x['a10'] for x in rows])
line('A 突破日收盘买 · 持5日', [x['a5'] for x in rows])
line('B 等回踩±3%买 · 持20日', [x['b'] for x in rows])
miss = [x for x in rows if x['b'] is None]
print(f"\nB 踏空(20日内无±3%回踩): {len(miss)}/{len(rows)} = {len(miss)/len(rows)*100:.1f}%")
hit = [x for x in rows if x['b'] is not None]
if hit:
    print(f"等到回踩的平均等待 {st.mean([x['wait'] for x in hit]):.1f} 个交易日 (中位 {st.median([x['wait'] for x in hit]):.0f})")
    win = [x for x in hit if x['b'] > x['a']]
    print(f"回踩买收益 > 突破直接买: {len(win)}/{len(hit)} = {len(win)/len(hit)*100:.1f}%")
    print(f"配对差(回踩-直接) 中位 {st.median([x['b']-x['a'] for x in hit]):+.2f}%")

# ── 按"暴力反弹强度"分组：政策情绪市常见 3日>=10% ──
print("\n" + "=" * 96)
print("按暴力反弹强度分组（政策情绪市通常 3日≥10%）")
print("=" * 96)
for lo, hi, nm in [(5,10,'3日 +5~10%'), (10,15,'3日 +10~15%'), (15,999,'3日 ≥15%')]:
    g = [x for x in rows if lo <= x['r3'] < hi]
    if len(g) < 3: continue
    print(f"\n{nm}  n={len(g)}  踏空率 {sum(1 for x in g if x['b'] is None)/len(g)*100:.0f}%")
    line('  A 突破日直接买·20日', [x['a'] for x in g])
    line('  B 等回踩买·20日', [x['b'] for x in g])

# ── 按年代分组 ──
print("\n" + "=" * 96)
print("按年代分组")
print("=" * 96)
for lo, hi, nm in [(2010,2015,'2010-2014'), (2015,2019,'2015-2018'), (2019,2023,'2019-2022'), (2023,2027,'2023-2026')]:
    g = [x for x in rows if lo <= int(x['d'][:4]) < hi]
    if len(g) < 3: continue
    print(f"\n{nm}  n={len(g)}  踏空率 {sum(1 for x in g if x['b'] is None)/len(g)*100:.0f}%")
    line('  A 突破日直接买·20日', [x['a'] for x in g])
    line('  B 等回踩买·20日', [x['b'] for x in g])

# ── 近5年逐笔明细 ──
print("\n" + "=" * 96)
print("近5年明细（突破日 / A收益20日 / B收益20日 / 踏空）")
print("=" * 96)
for x in rows:
    if x['d'] < '2021-01-01': continue
    bs = '踏空' if x['b'] is None else f"{x['b']:+6.2f}% (等{x['wait']}日)"
    print(f"事件{x['d']} 反弹{x['r3']:+5.1f}% → 突破{x['td']}  A {x['a']:+6.2f}%  B {bs}")

json.dump(rows, open('C:/Users/luoyu/.workbuddy/skills/stock-multidim-battleplan/out_cn/_ftd_buy.json','w',encoding='utf-8'), ensure_ascii=False)
