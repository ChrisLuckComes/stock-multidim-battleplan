# -*- coding: utf-8 -*-
"""验证「第二波涨幅大于第一波」：创业板指全历史底部形态回测"""
import json, urllib.request, sys, io, datetime, statistics as st
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
UA = {'User-Agent': 'Mozilla/5.0'}
def g(u): return urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=25).read().decode('utf-8', 'ignore')

def kline(sym, floor='2010-01-01'):
    rows, end = [], datetime.date(2030, 1, 1).isoformat()
    for _ in range(15):
        u = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,{end},800,day"
        d = json.loads(g(u))['data'][sym]
        b = d.get('day') or d.get('qfqday') or []
        if not b: break
        rows = b + rows
        first = b[0][0]
        if first <= floor: break
        end = (datetime.date.fromisoformat(first) - datetime.timedelta(days=1)).isoformat()
    seen, out = set(), []
    for x in sorted(rows, key=lambda z: z[0]):
        if x[0] in seen: continue
        seen.add(x[0])
        out.append({'d': x[0], 'o': float(x[1]), 'c': float(x[2]), 'h': float(x[3]), 'l': float(x[4]), 'v': float(x[5])})
    return out

b = kline('sz399006')
TODAY = '2026-12-01'
b = [x for x in b if x['d'] < TODAY]
print(f"创业板指 {len(b)}根 {b[0]['d']} ~ {b[-1]['d']}  最新{b[-1]['c']:.2f}")
json.dump(b, open('C:/Users/luoyu/.workbuddy/skills/stock-multidim-battleplan/out_cn/_cyb_daily.json', 'w', encoding='utf-8'), ensure_ascii=False)

# ── 形态识别 ──
# 底部 i: close[i] 是过去 120 日最低，且未来 15 日涨幅 >= 8%（暴力反弹确认）
# 第一波: i -> 未来 50 日内最高 j
# 回踩: j -> 未来 40 日内最低 k, 要求 c[k] > c[i] (不破前低)
# 第二波: k -> 未来 60 日内最高 m
cands = []
for i in range(120, len(b)-90):
    w = [x['c'] for x in b[i-120:i+1]]
    if b[i]['c'] > min(w) * 1.005:
        continue
    # 未来15日内最大涨幅
    fwd15 = max(x['h'] for x in b[i+1:i+16])
    if fwd15 / b[i]['c'] - 1 < 0.08:
        continue
    j = i + 1 + max(range(50), key=lambda t: b[i+1+t]['h'])
    if j >= len(b)-1: continue
    k = j + 1 + min(range(min(40, len(b)-j-2)), key=lambda t: b[j+1+t]['l'])
    if b[k]['c'] <= b[i]['c']:
        continue
    m = k + 1 + max(range(min(60, len(b)-k-2)), key=lambda t: b[k+1+t]['h'])
    if m >= len(b)-1: continue
    w1 = (b[j]['h']/b[i]['c']-1)*100
    w2 = (b[m]['h']/b[k]['c']-1)*100
    cands.append(dict(bot=b[i]['d'], botc=b[i]['c'], p1=b[j]['d'], p1c=b[j]['h'],
                      pull=b[k]['d'], pullc=b[k]['c'], p2=b[m]['d'], p2c=b[m]['h'],
                      w1=w1, w2=w2))

# 去重：同底部区间 30 日内只留一个
dedup = []
for x in cands:
    if dedup and (datetime.date.fromisoformat(x['bot']) - datetime.date.fromisoformat(dedup[-1]['bot'])).days < 45:
        if x['w2'] > dedup[-1]['w2']:
            dedup[-1] = x
        continue
    dedup.append(x)

print()
print('=' * 104)
print('【1】「底部→第一波→回踩不破前低→第二波」形态（创业板指）')
print('=' * 104)
print(f"{'底部':<12}{'底点':>9}{'第一波高点':>12}{'波1':>8}{'回踩':>12}{'回踩点':>9}{'第二波高点':>12}{'波2':>8}{'波2/波1':>9}")
for x in dedup:
    print(f"{x['bot']:<12}{x['botc']:>9.1f}{x['p1']:>12}{x['w1']:>7.1f}%{x['pull']:>12}{x['pullc']:>9.1f}"
          f"{x['p2']:>12}{x['w2']:>7.1f}%{x['w2']/x['w1'] if x['w1'] else 0:>9.2f}")

ratios = [x['w2']/x['w1'] for x in dedup if x['w1'] > 0]
print()
print(f"样本 {len(ratios)} 个")
print(f"第二波涨幅 > 第一波: {sum(1 for r in ratios if r > 1)}/{len(ratios)} = {sum(1 for r in ratios if r > 1)/len(ratios)*100:.1f}%")
print(f"波2/波1 中位 {st.median(ratios):.2f}  均值 {st.mean(ratios):.2f}")
print(f"波1 中位 {st.median([x['w1'] for x in dedup]):.1f}%  波2 中位 {st.median([x['w2'] for x in dedup]):.1f}%")

# ── 阻力位测试：暴力反弹后是否突破「上一个下跌N字结构高点」 ──
print()
print('=' * 104)
print('【2】暴力反弹 vs 前下跌N字结构高点（用 3 根 3日K 近似：过去 20 日高点）')
print('=' * 104)
# 暴力反弹定义: 3日累计涨幅 >= 5%
events = []
for i in range(120, len(b)-20):
    r3 = (b[i]['c']/b[i-3]['c']-1)*100
    if r3 < 5: continue
    # 前一个下跌结构高点: i 之前 60 日内, 局部高点中的最高
    pre = b[i-60:i-3]
    sh = max(pre, key=lambda x: x['h'])
    # 后续 15 日是否突破该高点(收盘站稳)
    after = b[i+1:i+16]
    hi_after = max(x['c'] for x in after)
    brk = hi_after > sh['h']
    # 后续 20 日最大涨幅 / 回撤
    ret20 = (b[min(i+20, len(b)-1)]['c']/b[i]['c']-1)*100
    events.append(dict(d=b[i]['d'], r3=r3, resist=sh['h'], resist_d=sh['d'], brk=brk, ret20=ret20,
                       true_high=max(x['h'] for x in after)))

print(f"暴力反弹(3日≥+5%)事件 {len(events)} 次")
for brk in [True, False]:
    v = [x for x in events if x['brk'] == brk]
    if not v: continue
    print(f"  {'突破前结构高点' if brk else '未突破前结构高点'}: {len(v)}次  后20日中位 {st.median([x['ret20'] for x in v]):+.2f}%  "
          f"正收益 {sum(1 for x in v if x['ret20']>0)}/{len(v)} = {sum(1 for x in v if x['ret20']>0)/len(v)*100:.1f}%")

print()
print('=' * 104)
print('【3】当前位置（图三）')
print('=' * 104)
for n in [3, 5, 10, 20, 60, 120]:
    r = (b[-1]['c']/b[-1-n]['c']-1)*100
    print(f"  近{n:>3}日 {r:+.2f}%")
hi60 = max(x['h'] for x in b[-60:]); lo60 = min(x['l'] for x in b[-60:])
ma = lambda n: st.mean([x['c'] for x in b[-n:]])
print(f"  收{b[-1]['c']:.2f}  60日高{hi60:.2f} 低{lo60:.2f}  MA5 {ma(5):.1f} MA10 {ma(10):.1f} MA20 {ma(20):.1f} MA60 {ma(60):.1f}")
print(f"  距MA10 {(b[-1]['c']/ma(10)-1)*100:+.2f}%  距MA20 {(b[-1]['c']/ma(20)-1)*100:+.2f}%  距60日高 {(b[-1]['c']/hi60-1)*100:+.2f}%")
