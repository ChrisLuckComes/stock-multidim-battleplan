# -*- coding: utf-8 -*-
"""德邦科技 688035 vs 半导体封装/TIM材料同行：强度+位置+估值对比（腾讯前复权）"""
import json, urllib.request, sys, io, time
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
UA = {'User-Agent':'Mozilla/5.0'}
def g(u, enc='utf-8'):
    for _ in range(2):
        try:
            return urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20).read().decode(enc,'ignore')
        except Exception as e:
            err=e; time.sleep(0.4)
    raise err

PEERS = [
 ('688035','德邦科技','封装胶黏剂','sh688035'),
 ('688535','华海诚科','封装胶黏剂','sh688535'),
 ('300041','回天新材','封装胶黏剂','sz300041'),
 ('300684','中石科技','热管理TIM','sz300684'),
 ('301489','思泉新材','热管理TIM','sz301489'),
 ('301419','阿莱德','热管理TIM','sz301419'),
 ('300602','飞荣达','热管理TIM','sz300602'),
 ('002436','兴森科技','封装基板','sz002436'),
 ('002916','深南电路','封装基板','sz002916'),
]
TODAY='2026-12-01'
out={}
for code,nm,grp,sym in PEERS:
    try:
        u=f'https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,800,qfq'
        d=json.loads(g(u))['data'][sym]
        b=d.get('qfqday') or d.get('day') or []
        bars=[dict(d=x[0],o=float(x[1]),c=float(x[2]),h=float(x[3]),l=float(x[4]),v=float(x[5]))
              for x in b if x[0]<TODAY]
        q=g(f'https://qt.gtimg.cn/q={sym}','gbk').split('~')
        out[code]=dict(name=nm,grp=grp,bars=bars,price=float(q[3]),prev=float(q[4]),pct=float(q[32]),
                       hi=float(q[33]),lo=float(q[34]),mktcap=float(q[45]) if q[45] else 0,
                       pb=float(q[46]) if q[46] else 0,pe=float(q[39]) if q[39] else 0,
                       turn=float(q[38]) if q[38] else 0,vol=float(q[6]) if q[6] else 0)
    except Exception as e:
        print(code,nm,'ERR',repr(e))
json.dump(out,open('out_cn/_debang_peers_raw.json','w',encoding='utf-8'),ensure_ascii=False)
print('拉到',len(out),'只')
for c,v in out.items():
    bb=v['bars']
    print(c,v['name'],'bars',len(bb),bb[0]['d'] if bb else '-',bb[-1]['d'] if bb else '-',
          '现价',v['price'],'涨幅',v['pct'],'市值',v['mktcap'],'PB',v['pb'])
