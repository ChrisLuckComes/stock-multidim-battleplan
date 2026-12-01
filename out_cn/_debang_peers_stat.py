# -*- coding: utf-8 -*-
"""德邦 vs 同行：强度打分+位置闸+估值"""
import json, sys, io, statistics as st
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding='utf-8')
D=json.load(open('out_cn/_debang_peers_raw.json',encoding='utf-8'))

def ma(b,n,key='c'): return sum(x[key] for x in b[-n:])/n
def slope(b,n=5,key='c'):
    a=b[-n:]
    return (a[-1][key]/a[0][key]-1)*100

rows=[]
for code,v in D.items():
    b=v['bars']; c=v['price']; prev=v['prev']
    m5,m10,m20,m60,m200=[ma(b,n) for n in (5,10,20,60,200)]
    s20=slope(b,5)
    lo60=min(x['l'] for x in b[-60:]); hi60=max(x['h'] for x in b[-60:])
    up20=(c/b[-21]['c']-1)*100; up5=(c/b[-6]['c']-1)*100; up60=(c/b[-61]['c']-1)*100
    # 量比：今日快照量 vs 过去5日均量（单位口径必须一致，先用bar验证）
    v5=st.mean([x['v'] for x in b[-5:]])
    snap_v=v['vol']
    rows.append(dict(code=code,name=v['name'],grp=v['grp'],c=c,pct=v['pct'],
        m5=m5,m10=m10,m20=m20,m60=m60,m200=m200,s20=s20,
        dev20=(c/m20-1)*100, dev60=(c/m60-1)*100, dev200=(c/m200-1)*100,
        lo60=lo60,hi60=hi60,fromlo=(c/lo60-1)*100,fromhi=(c/hi60-1)*100,
        up20=up20,up5=up5,up60=up60,
        m5_10=m5>m10,m10_20=m10>m20,b200=c>m200,
        mktcap=v['mktcap'],pb=v['pb'],pe=v['pe'],turn=v['turn'],
        v5=v5,snap_v=snap_v))

def z(vals):
    m=st.mean(vals); sd=st.pstdev(vals) or 1
    return [(x-m)/sd for x in vals]
for key in ['s20','up20','up5']:
    zz=z([r[key] for r in rows])
    for r,zzv in zip(rows,zz): r['z_'+key]=zzv
for r in rows:
    r['sc']=(30*r['z_s20']+18*r['m10_20']+18*r['m5_10']+15*r['z_up20']+10*r['z_up5']+12*r['b200'])

print('='*150)
print('【1】强度打分（同一口径：MA20斜率30 + MA10>20 18 + MA5>10 18 + 20日涨幅15 + 5日涨幅10 + MA200上12）')
print('='*150)
print(f"{'名称':<8}{'分组':<10}{'现价':>8}{'今涨':>8}{'强度':>8}{'MA20斜率':>10}{'MA10>20':>9}{'MA5>10':>8}{'MA200上':>9}{'20日':>8}{'5日':>8}")
for r in sorted(rows,key=lambda x:-x['sc']):
    print(f"{r['name']:<8}{r['grp']:<10}{r['c']:>8.2f}{r['pct']:>+7.2f}%{r['sc']:>8.1f}{r['s20']:>+9.2f}%"
          f"{('是' if r['m10_20'] else '否'):>9}{('是' if r['m5_10'] else '否'):>8}{('是' if r['b200'] else '否'):>9}"
          f"{r['up20']:>+7.1f}%{r['up5']:>+7.1f}%")

print()
print('='*150)
print('【2】位置闸（L1: MA20乖离≥12% / 距60日低≥35%；L2: 乖离≥20% / 距低≥50%）')
print('='*150)
print(f"{'名称':<8}{'MA20乖离':>10}{'距60日低':>10}{'距60日高':>10}{'MA60乖离':>10}{'MA200乖离':>11}{'60日':>9}{'状态':>10}")
for r in sorted(rows,key=lambda x:x['name']):
    dev=r['dev20']; fr=r['fromlo']
    if dev>=20 or fr>=50: gate='L2禁开'
    elif dev>=12 or fr>=35: gate='L1禁追'
    else: gate='可'
    print(f"{r['name']:<8}{dev:>+9.1f}%{fr:>+9.1f}%{r['fromhi']:>+9.1f}%{r['dev60']:>+9.1f}%{r['dev200']:>+10.1f}%{r['up60']:>+8.1f}%{gate:>10}")

print()
print('='*150)
print('【3】估值与体量')
print('='*150)
print(f"{'名称':<8}{'市值亿':>10}{'PB':>8}{'PE':>10}{'换手%':>8}")
for r in sorted(rows,key=lambda x:x['mktcap']):
    print(f"{r['name']:<8}{r['mktcap']:>10.0f}{r['pb']:>8.2f}{r['pe']:>10.1f}{r['turn']:>8.2f}")

print()
print('='*150)
print('【4】量纲对拍（今日快照量 vs 昨日bar量）')
print('='*150)
for r in rows[:3]:
    v=D[r['code']]
    print(f"{r['name']} 昨bar量 {v['bars'][-1]['v']:.0f}  今快照量 {v['vol']:.0f} 比值 {v['vol']/v['bars'][-1]['v']:.2f}")
json.dump(rows,open('out_cn/_debang_peers_stat.json','w',encoding='utf-8'),ensure_ascii=False)
