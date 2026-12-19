#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VCP 低切买区战法选股 —— 在指定股票池里筛「最近出现买点」的票。

口径与 gates/vcp_pullback.detect 完全一致（同一判据、无前视）：
  对每个 pivot 日 t 跑 detect，取 hit=True 的记录；
  ★ 只认**最近**买点（买点日 j 距今 ≤ RECENT_N 交易日），且现价仍在买区附近
    （现价 ≤ 买区上沿×1.05，避免已涨飞），才进结果——否则是过期信号。

股票池：scratch/pools.json（网络安全/机器人/创新药/588710成分，由外部构建）。
数据源：data/screener.db 前复权日线 + sh000001 指数（RS 基准）。

★ 破位票必须剔除：现价 ≤ 止损 = 买点后已破位，机会作废（不是当前机会）。

用法：
  python research/screen_vcp_buyzone.py --out scratch/vcp_screen.json
  python research/screen_vcp_buyzone.py --recent 15 --max-above 1.08
"""
import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "gates"))

from gates import vcp_pullback as VP  # noqa: E402

DB = os.path.join(ROOT, "data", "screener.db")
POOLS = os.path.join(ROOT, "scratch", "pools.json")


def load_bars(con, code):
    rows = con.execute(
        "select d,o,h,l,c,v from bars where code=? order by d", (code,)).fetchall()
    return [dict(d=r[0], o=r[1], h=r[2], l=r[3], c=r[4], v=r[5]) for r in rows]


def load_index(con):
    return [dict(d=d, c=c) for d, c in con.execute(
        "select d,c from bars where code='sh000001' order by d")]


def stock_asof(con):
    """个股最新交易日（指数缓存可能滞后，asof 以个股为准）。"""
    return con.execute(
        "select max(d) from bars where length(code)=6 and code not like 'sh%' "
        "and code not like 'sz%'").fetchone()[0] or ""


def latest_hit(bars, idx, recent_n, max_above):
    """返回 (最近有效买点 dict 或 None, 最远进展原因 str)。"""
    n = len(bars)
    if n < 95:
        return None, "样本不足（<95 根）"
    best = None
    # 判据推进深度：note 越靠后 = 形态走得越远（用于未命中原因，不是末根重跑）
    depth = ("前置回撤", "波动未逐级收缩", "均线未粘合", "量能未收缩", "RS 弱于宽基",
             "无 pocket pivot", "pivot 日远离 MA10", "突破后无回踩窗口", "突破后 10 根内未回踩")
    furthest = (-1, "未触发形态")
    # t 是 pivot 日；必须给 detect 留足未来 bar（t+2<n）
    for t in range(90, n - 2):
        r = VP.detect(bars, idx_bars=idx, t=t)
        if not r.get("hit"):
            note = r.get("note", "")
            lvl = max((i for i, k in enumerate(depth) if k in note), default=-1)
            if lvl > furthest[0]:
                furthest = (lvl, note)
            continue
        j = r["pullback_i"]
        age = n - 1 - j                       # 买点距今交易日数
        if age < 0 or age > recent_n:
            continue
        last_c = bars[-1]["c"]
        if last_c > r["buy_zone_hi"] * max_above:
            continue                          # 已涨飞，信号过期
        if last_c <= r["stop"]:
            continue                          # ★ 已跌破止损 = 买点后破位，机会作废
        cand = dict(r)
        cand["age_days"] = age
        cand["last_close"] = round(last_c, 3)
        cand["above_zone_pct"] = round((last_c / r["buy_zone_hi"] - 1) * 100, 2)
        cand["status"] = ("买区内" if r["buy_zone_lo"] <= last_c <= r["buy_zone_hi"]
                          else "低于买区(止损上方)" if last_c < r["buy_zone_lo"]
                          else "上沿上方未超阈值")
        # 取最近买点（age 最小）；同 age 取挂单价更低（成本更优）
        if best is None or (age, cand["entry"]) < (best["age_days"], best["entry"]):
            best = cand
    return best, furthest[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pools", default=POOLS)
    ap.add_argument("--out", default="scratch/vcp_screen.json")
    ap.add_argument("--recent", type=int, default=10, help="买点距今≤N交易日")
    ap.add_argument("--max-above", type=float, default=1.05, help="现价≤买区上沿×该值")
    args = ap.parse_args()

    pools = json.load(open(args.pools, encoding="utf-8"))
    con = sqlite3.connect(DB)
    idx = load_index(con)
    asof = stock_asof(con)
    hits, misses = [], defaultdict(list)
    seen = set()
    for pool, members in pools.items():
        for code, name in members.items():
            if code in seen:
                continue
            seen.add(code)
            bars = load_bars(con, code)
            r, note = latest_hit(bars, idx, args.recent, args.max_above)
            if r:
                row = dict(pool=pool, code=code, name=name or r.get("name", ""), **r)
                hits.append(row)
            else:
                misses[pool].append(dict(code=code, name=name, note=note))
    con.close()

    out = {
        "asof": asof,
        "index_asof": idx[-1]["d"] if idx else "",
        "criteria": {"recent_days": args.recent, "max_above_zone": args.max_above,
                     "exclude_below_stop": True,
                     "buy_zone": "MA10 ≤ entry ≤ MA5×1.01, 挂中值",
                     "stop": "回踩低点−0.5ATR 且 ≥1.0ATR"},
        "pool_sizes": {p: len(m) for p, m in pools.items()},
        "n_hits": len(hits),
        "hits": sorted(hits, key=lambda x: (x["age_days"], -x["unit_r"] if "unit_r" in x else 0)),
        "misses": dict(misses),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print("数据截至 %s ｜ 股票池 %s ｜ 命中 %d / 去重 %d" %
          (out["asof"], out["pool_sizes"], len(hits), len(seen)))
    for h in out["hits"]:
        print("  [%s] %s %s 买区 %.2f–%.2f 挂 %.2f 止损 %.2f 风险 %.2f%% 距买点 %d日 现价 %.2f [%s]" %
              (h["pool"], h["code"], h["name"], h["buy_zone_lo"], h["buy_zone_hi"],
               h["entry"], h["stop"], h["risk_pct"], h["age_days"], h["last_close"], h["status"]))
    print("->", args.out)


if __name__ == "__main__":
    main()
