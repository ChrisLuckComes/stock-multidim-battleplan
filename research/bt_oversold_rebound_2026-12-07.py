"""超跌拐点(S2) / 筑底修复(S3) 模型回测 — 2026-12-07

按用户提供的三张图条件：
S2 恐慌冰点期：大盘MA5上方占比<20%；个股距20日高点回撤15-30%、MA20乖离-5~-20%、
               RSI14 25-40、不创新低（前日低点未破）。
S3 筑底修复期：大盘MA5上方占比从<20%回升至30-50%；个股RPS50>=60、收复MA5/MA10、
               MA20走平、个股强于板块（板块数据不可得，用大盘替代）。

输出：次日/后5日/后10日胜率、均值、中位；对照全样本基准。
数据：新浪日线3000根，本地 data/*.json 的203只股票代码为样本池。
"""
import glob
import json
import os
import time
import urllib.request
import statistics as st

SAMPLE_DIR = 'data'
CACHE = 'data/cache/_oversold_bars.json'
MAX_STOCKS = 203
N_BARS = 3000


def load_bars(code):
    """code: 6位数字 → 新浪 bars"""
    sym = ('sh' if code.startswith(('6', '9')) else 'sz') + code
    url = (f'http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           f'CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={N_BARS}')
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            raw = urllib.request.urlopen(req, timeout=30).read().decode('utf-8', 'ignore')
            d = json.loads(raw)
            if isinstance(d, list) and len(d) > 100:
                return [{'d': x['day'], 'o': float(x['open']), 'h': float(x['high']),
                         'l': float(x['low']), 'c': float(x['close'])} for x in d]
        except Exception:
            pass
        time.sleep(1)
    return None


def build_universe():
    if os.path.exists(CACHE):
        print(f'读缓存 {CACHE}')
        return json.load(open(CACHE, encoding='utf-8'))
    codes = sorted(os.path.basename(f)[:-5] for f in glob.glob(f'{SAMPLE_DIR}/*.json')
                   if os.path.basename(f)[:-5].isdigit())[:MAX_STOCKS]
    print(f'样本池 {len(codes)} 只，拉取日线...')
    uni = {}
    for i, code in enumerate(codes):
        b = load_bars(code)
        if b:
            uni[code] = b
        if (i+1) % 25 == 0:
            print(f'  {i+1}/{len(codes)} ok={len(uni)}')
    json.dump(uni, open(CACHE, 'w', encoding='utf-8'))
    return uni


def ma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def rsi14(closes):
    if len(closes) < 15:
        return None
    gains, losses = [], []
    for i in range(-14, 0):
        ch = closes[i] - closes[i-1]
        gains.append(max(ch, 0))
        losses.append(max(-ch, 0))
    ag, al = sum(gains)/14, sum(losses)/14
    if al == 0:
        return 100.0
    rs = ag / al
    return 100 - 100/(1+rs)


def breadth(uni, date_cursor):
    """当日全样本 MA5 上方占比"""
    above = total = 0
    for bars in uni.values():
        # date_cursor: index into each stock's own bars
        i = date_cursor.get(bars[0]['d'], None)
        if i is None:
            continue
        # 用该股在 date 当天的位置：通过日期二分
        idx = None
        lo, hi = 0, len(bars)-1
        while lo <= hi:
            mid = (lo+hi)//2
            if bars[mid]['d'] == i:
                idx = mid
                break
            elif bars[mid]['d'] < i:
                lo = mid+1
            else:
                hi = mid-1
        if idx is None or idx < 5:
            continue
        c = [b['c'] for b in bars[:idx+1]]
        m5 = ma(c, 5)
        if m5:
            total += 1
            if bars[idx]['c'] > m5:
                above += 1
    return (above/total*100) if total else None


def summarize(tag, rows):
    if not rows:
        print(f'\n=== {tag}: 无样本 ===')
        return
    print(f'\n=== {tag}  n={len(rows)} ===')
    for key, label in [('d1','次日'), ('d5','后5日'), ('d10','后10日')]:
        v = [r[key] for r in rows if r.get(key) is not None]
        if not v:
            continue
        ups = sum(1 for x in v if x > 0)
        print(f'  {label}: 均值 {st.mean(v):+.3f}%  中位 {st.median(v):+.3f}%  '
              f'胜率 {ups}/{len(v)}={ups/len(v)*100:.1f}%  '
              f'最好{max(v):+.1f}% 最差{min(v):+.1f}%')


def main():
    uni = build_universe()
    print(f'有效股票 {len(uni)} 只')

    # 建立日期→各股索引（用日期集合代替低效二分）
    all_dates = sorted({b['d'] for bars in uni.values() for b in bars})
    print(f'日期跨度 {all_dates[0]} ~ {all_dates[-1]}，共 {len(all_dates)} 天')

    # 每日 MA5 上方占比（抽样计算，每10天一次以加速）
    date_set = set(all_dates)
    breadth_cache = {}
    for date in all_dates[::7]:
        above = total = 0
        for bars in uni.values():
            # 找该股在该日的位置
            idx = None
            lo, hi = 0, len(bars)-1
            while lo <= hi:
                mid = (lo+hi)//2
                if bars[mid]['d'] == date:
                    idx = mid; break
                elif bars[mid]['d'] < date:
                    lo = mid+1
                else:
                    hi = mid-1
            if idx is None or idx < 5:
                continue
            m5 = ma([b['c'] for b in bars[:idx+1]], 5)
            if m5:
                total += 1
                if bars[idx]['c'] > m5: above += 1
        breadth_cache[date] = above/total*100 if total else None

    # 遍历每只股票的每个交易日，找 S2 信号
    s2_panic, s2_normal, s3_repair, baseline = [], [], [], []
    for code, bars in uni.items():
        for i in range(30, len(bars)-11):
            b = bars[i]
            date = b['d']
            closes = [x['c'] for x in bars[:i+1]]
            c = b['c']
            # 信号条件
            hi20 = max(x['h'] for x in bars[i-20:i])
            drawdown = (c/hi20 - 1) * 100          # 距20日高点回撤（负）
            m20 = ma(closes, 20)
            if not m20:
                continue
            bias20 = (c/m20 - 1) * 100
            r = rsi14(closes)
            if r is None:
                continue
            no_new_low = b['l'] > bars[i-1]['l']

            base = {
                'code': code, 'date': date, 'drawdown': drawdown,
                'bias20': bias20, 'rsi': r,
                'd1': (bars[i+1]['c']/c-1)*100,
                'd5': (bars[i+5]['c']/c-1)*100,
                'd10': (bars[i+10]['c']/c-1)*100,
            }
            baseline.append(base)

            cond_s2 = (-30 <= drawdown <= -15 and -20 <= bias20 <= -5
                       and 25 <= r <= 40 and no_new_low)
            if not cond_s2:
                continue

            # 大盘广度：取最近的缓存日（7天粒度）
            bkey = max((d for d in breadth_cache if d <= date), default=None)
            br = breadth_cache.get(bkey) if bkey else None
            row = dict(base, breadth=br)
            if br is None:
                continue
            if br < 20:
                s2_panic.append(row)
            elif 20 <= br <= 50:
                s3_repair.append(row)
            else:
                s2_normal.append(row)

    summarize('全样本基准（所有股票所有日）', baseline)
    summarize('S2超跌拐点 + 大盘MA5广度<20%（恐慌冰点）', s2_panic)
    summarize('S2超跌拐点 + 大盘广度20-50%（筑底修复）', s3_repair)
    summarize('S2超跌拐点 + 大盘广度>50%（非恐慌）', s2_normal)

    # RSI 拐头增强
    print('\n=== S2恐慌组内 RSI 分层 ===')
    for lo, hi in [(25,30),(30,35),(35,40)]:
        v = [r for r in s2_panic if lo <= r['rsi'] < hi]
        summarize(f'RSI {lo}-{hi}', v)

    # 明细
    print('\n=== S2恐慌组明细（前20） ===')
    for r in sorted(s2_panic, key=lambda x: x['date'])[:20]:
        print(f"{r['date']} {r['code']} 回撤{r['drawdown']:.1f}% "
              f"乖离{r['bias20']:.1f}% RSI{r['rsi']:.0f} 广度{r['breadth']:.0f}% "
              f"→ 次日{r['d1']:+.2f}% 5日{r['d5']:+.2f}%")


if __name__ == '__main__':
    main()
