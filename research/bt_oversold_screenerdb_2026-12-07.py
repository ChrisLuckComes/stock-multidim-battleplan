"""S2/S3 超跌反弹回测 — 全市场 screener.db（前复权，2023-07 至今）

数据源：data/screener.db（5026只，173万根bar，末根2026-12-07）。
按用户三张图：
  S2 恐慌冰点：全市场MA5上方占比<20%；个股距20日高点回撤15-30%、MA20乖离-5~-20%、
               RSI14 25-40、当日不创新低。
  S3 筑底修复：广度从<20%回升至20-50%；个股收复MA5/MA10、RPS50>=60（用20日收益近似）。
对照：全样本基准、广度>50%、S2各条件逐条放宽的消融。
"""
import sqlite3
import statistics as st
from collections import defaultdict

DB = 'data/screener.db'
MIN_DATE = '2023-07-12'


def load():
    c = sqlite3.connect(DB)
    rows = c.execute('select code,d,o,h,l,c from bars order by code,d').fetchall()
    by_code = defaultdict(list)
    for code, d, o, h, l, cl in rows:
        by_code[code].append((d, o, h, l, cl))
    c.close()
    return by_code


def main():
    uni = load()
    print(f'股票 {len(uni)} 只')

    # 全市场每日 MA5 上方占比
    breadth = {}
    for code, bars in uni.items():
        closes = [b[4] for b in bars]
        for i in range(5, len(bars)):
            d = bars[i][0]
            m5 = sum(closes[i-4:i+1])/5
            if d not in breadth:
                breadth[d] = [0, 0]
            breadth[d][1] += 1
            if closes[i] > m5:
                breadth[d][0] += 1
    br_pct = {d: a/t*100 for d, (a, t) in breadth.items() if t > 100}
    dates = sorted(br_pct)
    print(f'广度日期 {dates[0]} ~ {dates[-1]}，{len(dates)} 天')

    # RSI14
    def rsi(cl, i):
        if i < 14:
            return None
        g = l_ = 0
        for k in range(i-13, i+1):
            ch = cl[k] - cl[k-1]
            g += max(ch, 0)
            l_ += max(-ch, 0)
        if l_ == 0:
            return 100.0
        return 100 - 100/(1 + (g/14)/(l_/14))

    groups = defaultdict(list)
    for code, bars in uni.items():
        cl = [b[4] for b in bars]
        for i in range(25, len(bars)-10):
            d, o, h, l, c = bars[i]
            if d not in br_pct:
                continue
            br = br_pct[d]
            m20 = sum(cl[i-19:i+1])/20
            if m20 <= 0:
                continue
            bias20 = (c/m20 - 1)*100
            hi20 = max(b[2] for b in bars[i-20:i])
            dd = (c/hi20 - 1)*100
            r = rsi(cl, i)
            if r is None:
                continue
            m5 = sum(cl[i-4:i+1])/5
            m10 = sum(cl[i-9:i+1])/10
            ret20 = (c/cl[i-20]-1)*100 if i >= 20 else 0

            base = {
                'code': code, 'date': d, 'br': br, 'dd': dd, 'bias': bias20,
                'rsi': r, 'recover5': c > m5, 'recover10': c > m10,
                'rps50': ret20, 'lowbreak': l < bars[i-1][3],
                'd1': (bars[i+1][4]/c-1)*100,
                'd5': (bars[i+5][4]/c-1)*100,
                'd10': (bars[i+10][4]/c-1)*100,
            }
            groups['ALL'].append(base)

            cond_oversold = (-30 <= dd <= -15 and -20 <= bias20 <= -5
                             and 25 <= r <= 40 and not base['lowbreak'])
            if cond_oversold:
                if br < 20:
                    groups['S2_panic'].append(base)
                elif br < 50:
                    groups['S3_repair'].append(base)
                else:
                    groups['S2_highbr'].append(base)
            # S3 个股条件：超跌 + 收复MA5/MA10 + 20日收益前段（RPS近似）
            if br < 50 and base['recover5'] and base['recover10'] and ret20 >= 0:
                groups['S3_stock_only'].append(base)
            # 消融：只看回撤不看RSI
            if -30 <= dd <= -15 and br < 20:
                groups['S2_dd_only'].append(base)
            # 消融：RSI极低
            if 25 <= r <= 30 and br < 20:
                groups['S2_rsi25_30'].append(base)
            if 35 <= r <= 40 and br < 20:
                groups['S2_rsi35_40'].append(base)

    def show(tag, rows):
        if not rows:
            print(f'\n=== {tag}: 无样本 ===')
            return
        print(f'\n=== {tag}  n={len(rows)} ===')
        for k, label in [('d1', '次日'), ('d5', '后5日'), ('d10', '后10日')]:
            v = [r[k] for r in rows]
            ups = sum(1 for x in v if x > 0)
            print(f'  {label}: 均值 {st.mean(v):+.3f}%  中位 {st.median(v):+.3f}%  '
                  f'胜率 {ups/len(v)*100:.1f}%  '
                  f'最好{max(v):+.1f}% 最差{min(v):+.1f}%')

    for tag in ['ALL', 'S2_panic', 'S3_repair', 'S2_highbr', 'S3_stock_only',
                'S2_dd_only', 'S2_rsi25_30', 'S2_rsi35_40']:
        show(tag, groups[tag])

    # 最近那波超跌反弹：找广度最低点及之后20日
    print('\n=== 近一年广度极值 ===')
    recent = [(d, v) for d, v in br_pct.items() if d >= '2025-12-01']
    for d, v in sorted(recent, key=lambda x: x[1])[:10]:
        print(f'  {d} 广度 {v:.1f}%')
    print('--- 最高 ---')
    for d, v in sorted(recent, key=lambda x: -x[1])[:5]:
        print(f'  {d} 广度 {v:.1f}%')

    # 按广度分档的全样本次日表现（不分个股条件）
    print('\n=== 按大盘广度分档（全市场所有个股） ===')
    for lo, hi in [(0,10),(10,20),(20,30),(30,50),(50,70),(70,100)]:
        v = [r for r in groups['ALL'] if lo <= r['br'] < hi]
        if not v:
            continue
        d1 = [r['d1'] for r in v]
        d5 = [r['d5'] for r in v]
        print(f'  广度{lo}-{hi}%: n={len(v)} 次日 {st.mean(d1):+.3f}% '
              f'胜率{sum(1 for x in d1 if x>0)/len(d1)*100:.1f}% | '
              f'后5日 {st.mean(d5):+.3f}% 胜率{sum(1 for x in d5 if x>0)/len(d5)*100:.1f}%')


if __name__ == '__main__':
    main()
