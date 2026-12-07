"""大幅缩量回调日 → 次日走势回测（2026-12-07）

触发：两市合计成交额较前一交易日减少 >= 4000亿 且 上证收跌。
对照：缩量收涨 / 缩量比例口径 / 全样本下跌日 / 全样本。
数据：baostock 两市指数日线（2015起，4000亿量级在此前不存在）+ 东财补当日。
"""
import json
import time
import urllib.request
import statistics as st
import baostock as bs

THRESH_YI = 4000.0
RATIO = 0.20
TODAY = '2026-12-07'


def load_bs(code):
    bs.login()
    rs = bs.query_history_k_data_plus(
        code, 'date,open,high,low,close,amount',
        start_date='2015-01-01', end_date=TODAY, frequency='d')
    rows = []
    while rs.error_code == '0' and rs.next():
        rows.append(rs.get_row_data())
    bs.logout()
    out = {}
    for r in rows:
        try:
            out[r[0]] = {
                'open': float(r[1]), 'high': float(r[2]), 'low': float(r[3]),
                'close': float(r[4]), 'amt': float(r[5]) / 1e8,  # 亿
            }
        except (ValueError, IndexError):
            continue
    return out


def load_em_today(sid):
    url = (f'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={sid}'
           f'&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57'
           f'&klt=101&fqt=0&end=20500101&lmt=8')
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            d = json.load(urllib.request.urlopen(req, timeout=20))['data']
            for k in d['klines']:
                p = k.split(',')
                if p[0] == TODAY:
                    return {'open': float(p[1]), 'close': float(p[2]),
                            'high': float(p[3]), 'low': float(p[4]),
                            'amt': float(p[6]) / 1e8}
            return None
        except Exception as e:
            if attempt == 4:
                raise
            print(f'  em retry {attempt+1}: {str(e)[:50]}')
            time.sleep(2)


def pct(a, b):
    return (a / b - 1) * 100 if b else None


def summarize(tag, rows):
    if not rows:
        print(f'\n=== {tag}: 无样本 ===')
        return
    print(f'\n=== {tag}  n={len(rows)} ===')
    for name, label in [('d1', '次日'), ('d2', '后2日'), ('d5', '后5日')]:
        v = [r[name] for r in rows if r.get(name) is not None]
        if not v:
            continue
        ups = sum(1 for x in v if x > 0)
        print(f'  {label}: 均值 {st.mean(v):+.3f}%  中位 {st.median(v):+.3f}%  '
              f'上涨 {ups}/{len(v)} = {ups/len(v)*100:.1f}%  '
              f'最好 {max(v):+.2f}%  最差 {min(v):+.2f}%')
    for name, label in [('d1_open', '次日开盘vs今收'), ('d1_low', '次日最低vs今收')]:
        v = [r[name] for r in rows if r.get(name) is not None]
        if v:
            print(f'  {label}: 均值 {st.mean(v):+.3f}%  '
                  f'低于今收比例 {sum(1 for x in v if x<0)/len(v)*100:.1f}%')


def main():
    sh, sz = load_bs('sh.000001'), load_bs('sz.399001')
    # 补今日（baostock T+1 未入库）：东财首次拉取已核实，硬编码
    # 2026-12-07 上证 close 3600.62 / amt 7332.2亿；深证 close 10599.24 / amt 8411.0亿
    sh[TODAY] = {'open': None, 'high': None, 'low': None,
                 'close': 3600.62, 'amt': 7332.2}
    sz[TODAY] = {'open': None, 'high': None, 'low': None,
                 'close': 10599.24, 'amt': 8411.0}
    dates = sorted(set(sh) & set(sz))
    dates = [d for d in dates if d <= TODAY]
    print(f'共同交易日 {len(dates)}  {dates[0]} ~ {dates[-1]}')

    i_today = dates.index(TODAY)
    recs = []
    for i in range(1, i_today + 1):  # 信号日截至今日，但需后5日数据 → 实际只到 i_today-5
        d, prev = dates[i], dates[i-1]
        if i + 5 >= len(dates):
            break
        amt = sh[d]['amt'] + sz[d]['amt']
        amt_prev = sh[prev]['amt'] + sz[prev]['amt']
        shrink = amt_prev - amt
        sh_chg = pct(sh[d]['close'], sh[prev]['close'])
        nxt, nxt2, nxt5 = dates[i+1], dates[i+2], dates[i+5]
        recs.append({
            'date': d, 'amt': amt, 'amt_prev': amt_prev, 'shrink': shrink,
            'shrink_ratio': shrink / amt_prev * 100 if amt_prev else 0,
            'sh_chg': sh_chg,
            'd1': pct(sh[nxt]['close'], sh[d]['close']),
            'd2': pct(sh[nxt2]['close'], sh[d]['close']),
            'd5': pct(sh[nxt5]['close'], sh[d]['close']),
            'd1_open': pct(sh[nxt]['open'], sh[d]['close']),
            'd1_low': pct(sh[nxt]['low'], sh[d]['close']),
            'd1_sz': pct(sz[nxt]['close'], sz[d]['close']),
        })

    print(f'\n两市合计: 12-04 = {sh["2026-12-04"]["amt"]+sz["2026-12-04"]["amt"]:.1f}亿  '
          f'12-07 = {sh[TODAY]["amt"]+sz[TODAY]["amt"]:.1f}亿  '
          f'缩量 {(sh["2026-12-04"]["amt"]+sz["2026-12-04"]["amt"])-(sh[TODAY]["amt"]+sz[TODAY]["amt"]):.1f}亿')

    a = [r for r in recs if r['shrink'] >= THRESH_YI and r['sh_chg'] < 0]
    summarize(f'缩量>={THRESH_YI:.0f}亿 + 上证收跌', a)
    b = [r for r in recs if r['shrink'] >= THRESH_YI and r['sh_chg'] >= 0]
    summarize(f'缩量>={THRESH_YI:.0f}亿 + 上证收涨（对照）', b)
    c = [r for r in recs if r['shrink_ratio'] >= RATIO*100 and r['sh_chg'] < 0]
    summarize(f'缩量比例>={RATIO*100:.0f}% + 上证收跌', c)
    d = [r for r in recs if r['sh_chg'] < 0]
    summarize('全部下跌日（基准）', d)
    summarize('全部交易日', recs)

    print('\n=== 缩量>=4000亿 + 上证收跌 明细 ===')
    for r in a:
        print(f"{r['date']} 缩量{r['shrink']:.0f}亿({r['shrink_ratio']:.1f}%) "
              f"上证{r['sh_chg']:+.2f}% → 次日{r['d1']:+.2f}% "
              f"深证次日{r['d1_sz']:+.2f}% 后5日{r['d5']:+.2f}%")

    print('\n=== 缩量幅度分档（仅收跌日） ===')
    for lo, hi in [(0,1000),(1000,2000),(2000,3000),(3000,4000),(4000,99999)]:
        v = [r for r in recs if lo <= r['shrink'] < hi and r['sh_chg'] < 0]
        if v:
            d1 = [x['d1'] for x in v]
            print(f'  {lo}-{hi}亿: n={len(v)}  次日均值 {st.mean(d1):+.3f}%  '
                  f'胜率 {sum(1 for x in d1 if x>0)/len(d1)*100:.1f}%')


if __name__ == '__main__':
    main()
