#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S2 冰点捕获 + 超跌反弹扫描（老罗 2026-12-07 定；尾盘 14:50 执行）

⚑ 这是一个**独立战术工具**，与主仓双均线闸完全隔离：
  - 主仓 = 双均线闸 P1/P2 + 威科夫排雷（右侧趋势）
  - 本工具 = 全市场冰点日的超跌反弹短打（左侧），只在广度 < 10% 时报警
  两者互不否决，也不共享仓位口径。本工具只出清单，不下单。

回测依据（research/bt_oversold_screenerdb_2026-12-07.py + 阈值统一复测，5004只）：
  广度 < 20% 且满足个股四条件（47个信号日/4434例）⇒ 次日胜率 62.9%、
  后5日 59.5%、后10日 61.5%（基准次日 46.9%）。
  ⚑ 阈值必须 20% 不是 10%：广度<10%只有5个信号日/91例，次日胜率仅 17.6%
    （那是下跌中继不是买点）；<15%又样本不稳。20%是样本量与胜率的最佳平衡点。
  广度 20–50% 是最差区间（后5日胜率 46.1%），明确不参与。

口径（钉死，别改）：
  广度 = 全市场个股「收盘价 > MA5」占比（不是上涨家数占比；后者口径不同）
  冰点 = 广度 < 20%（阈值 10% 已被证伪，见上）
  个股四条件（同时满足）：
    ① 距20日最高价回撤 15–30%
    ② MA20 乖离 −5% ~ −20%
    ③ RSI14 在 25–40（越超跌越好：25–30 组后5日胜率 60.1% > 35–40 组 53.1%）
    ④ 当日最低价 > 前一日最低价（不创新低）
  排除：ST/退市/北交所/上市不足30日/停牌（当日无 bar）

用法：
  python screener/scr_icepoint.py              # 尾盘14:50跑，用当日bar
  python screener/scr_icepoint.py --date 2026-11-20   # 复盘指定日
  python screener/scr_icepoint.py --force       # 广度未达冰点也出清单（观察用）
  python screener/scr_icepoint.py --threshold 10     # 自定义冰点阈值（默认10）

产出（data/cache/，不入库）：
  data/cache/icepoint_<date>.json  {breadth, ice, count, candidates:[...]}
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DB = os.path.join(ROOT, 'data', 'screener.db')
CACHE_DIR = os.path.join(ROOT, 'data', 'cache')

DEFAULT_THRESHOLD = 20.0
MIN_LIST_DAYS = 30
EXCLUDE_PREFIX = ('8', '4', '9')  # 北交所8/920、老三板4、B股9


def load_bars(conn, start=None):
    sql = 'select code,d,o,h,l,c from bars'
    args = []
    if start:
        sql += ' where d >= ?'
        args.append(start)
    sql += ' order by code,d'
    by = defaultdict(list)
    for code, d, o, h, l, c in conn.execute(sql, args):
        if not re.fullmatch(r'\d{6}', code):
            continue
        if code[0] in EXCLUDE_PREFIX:
            continue
        by[code].append((d, o, h, l, c))
    return by


def stock_names(conn):
    return {r[0]: r[1] for r in conn.execute('select code,name from stocks')}


def calc_breadth(by, date):
    """全市场 收盘>MA5 占比"""
    above = total = 0
    for code, bars in by.items():
        idx = None
        for i in range(len(bars)-1, -1, -1):
            if bars[i][0] == date:
                idx = i
                break
            if bars[i][0] < date:
                break
        if idx is None or idx < 5:
            continue
        m5 = sum(b[4] for b in bars[idx-4:idx+1]) / 5
        total += 1
        if bars[idx][4] > m5:
            above += 1
    return (above / total * 100) if total else None, total


def rsi14(cl, i):
    if i < 14:
        return None
    g = l_ = 0.0
    for k in range(i-13, i+1):
        ch = cl[k] - cl[k-1]
        g += max(ch, 0)
        l_ += max(-ch, 0)
    if l_ == 0:
        return 100.0
    return 100 - 100 / (1 + (g/14)/(l_/14))


def scan(by, names, date, threshold, force):
    breadth, total = calc_breadth(by, date)
    ice = breadth is not None and breadth < threshold
    cands = []
    if ice or force:
        for code, bars in by.items():
            idx = None
            for i in range(len(bars)-1, -1, -1):
                if bars[i][0] == date:
                    idx = i
                    break
                if bars[i][0] < date:
                    break
            if idx is None or idx < MIN_LIST_DAYS:
                continue
            d, o, h, l, c = bars[idx]
            cl = [b[4] for b in bars[:idx+1]]
            m20 = sum(cl[-20:]) / 20
            if m20 <= 0:
                continue
            bias = (c/m20 - 1) * 100
            hi20 = max(b[2] for b in bars[idx-20:idx])
            dd = (c/hi20 - 1) * 100
            r = rsi14(cl, idx)
            if r is None:
                continue
            no_new_low = l > bars[idx-1][3]
            if (-30 <= dd <= -15 and -20 <= bias <= -5
                    and 25 <= r <= 40 and no_new_low):
                cands.append({
                    'code': code, 'name': names.get(code, ''),
                    'close': round(c, 3),
                    'drawdown20': round(dd, 2), 'bias20': round(bias, 2),
                    'rsi14': round(r, 1),
                    'no_new_low': no_new_low,
                    'low': round(l, 3), 'prev_low': round(bars[idx-1][3], 3),
                })
    cands.sort(key=lambda x: x['rsi14'])  # 越超跌越靠前（回测里RSI25-30组更强）
    return {
        'date': date, 'breadth': round(breadth, 2) if breadth is not None else None,
        'threshold': threshold, 'ice': ice, 'universe': total,
        'count': len(cands), 'candidates': cands,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='复盘指定日 YYYY-MM-DD，默认库内最新')
    ap.add_argument('--threshold', type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument('--force', action='store_true', help='非冰点也出清单')
    a = ap.parse_args()

    conn = sqlite3.connect(DB)
    if a.date:
        date = a.date
    else:
        date = conn.execute('select max(d) from bars').fetchone()[0]
    by = load_bars(conn)
    names = stock_names(conn)
    conn.close()

    out = scan(by, names, date, a.threshold, a.force)

    print(f'=== S2 冰点扫描 {date} ===')
    print(f'全市场 MA5 上方广度: {out["breadth"]}%  (样本 {out["universe"]} 只)')
    print(f'冰点阈值: <{a.threshold}%  →  {"★ 冰点触发" if out["ice"] else "未触发"}')
    if not out['ice'] and not a.force:
        print('\n非冰点日，不出清单。加 --force 可强行观察。')
        return

    print(f'符合条件个股: {out["count"]} 只')
    if out['candidates']:
        print(f'{"代码":<8}{"名称":<10}{"收盘":>9}{"回撤20":>9}{"乖离20":>9}{"RSI14":>8}')
        for r in out['candidates'][:60]:
            print(f'{r["code"]:<8}{r["name"]:<10}{r["close"]:>9.3f}'
                  f'{r["drawdown20"]:>9.2f}%{r["bias20"]:>8.2f}%{r["rsi14"]:>8.1f}')
        if out['count'] > 60:
            print(f'... 另有 {out["count"]-60} 只，见 JSON')

    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f'icepoint_{date}.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f'\n清单已存 {path}')


if __name__ == '__main__':
    main()
