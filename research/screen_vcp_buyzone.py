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
import rule123 as R  # noqa: E402

DB = os.path.join(ROOT, "data", "screener.db")
POOLS = os.path.join(ROOT, "scratch", "pools.json")

# ★ 用户手工补充的池内漏项（老罗 2026-12-20 指出）：深信服是网络安全龙头，
#   新浪「信息安全」+ 同花顺首页未覆盖。内置于此保证筛选可复现。
USER_ADDED = {"网络安全": {"300454": "深信服"}}

VCP_LOOKBACK = 10       # 近 10 日内需出现 VCP 三段收缩（形态成立的证据，不是时效闸门）
PENDING_MAX_ABOVE = 1.08  # ★ 唯一时效口径 = 乖离率：现价距挂单价 ≤8%（老罗 2026-12-20 定）
NEAR_HIGH_TOL = 0.97    # ★ 现价 ≥ 近20日最高收盘×0.97 = 刚突破未跌回去（价格口径，非时间）
# ⚑ 老罗 2026-12-20 纠偏：「和时间无关，只和乖离率有关，刚突破没涨很多的都可以作为目标。」
#    已删除原 CHAIN_MAX_GAP(≤3日) / BREAK_MAX_AGE(≤4日) / 近5日创新高 三个时间闸门。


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


def stock_name(con, code):
    """从 stocks 表补名称（pools.json 多数成员只有 code）。"""
    try:
        r = con.execute("select name from stocks where code=?", (code,)).fetchone()
        return r[0] if r else ""
    except Exception:
        return ""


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


def pending_pullback(bars, idx):
    """★ 待回踩观察层（老罗 2026-12-20 补）：形态已走出、买点未到，不能 pass 掉。

    与 latest_hit 的区别：latest_hit 要求「已经回踩到买区」的既成买点；
    pending 识别「VCP 收缩 + 突破已发生 + 均线多头，但现价仍在买区上方、
    尚未回踩」的中间状态——这时不是买点，但应进观察池、给回踩挂单价，
    而不是当 miss 丢弃。无前视：全部用末根及之前数据。

    ★ 判据全部是价格关系，不含任何时间/间隔闸门（老罗 2026-12-20 定）：
      ① MA5>MA10>MA20 多头排列（趋势结构）
      ② 近 VCP_LOOKBACK 日内出现过 VCP 三段逐级收缩（形态成立证据）
      ③ 现价 ≥ 近 20 日最高收盘×NEAR_HIGH_TOL（= 突破已发生且没跌回去）
      ④ ★ 乖离率：现价 > 挂单价中值（尚未回踩到买区）且 ≤ 挂单价×PENDING_MAX_ABOVE（没涨很多）
      ⑤ 现价 > 止损（未破位）
    返回 dict 或 None。
    """
    n = len(bars)
    if n < 95:
        return None
    cl = [b["c"] for b in bars]
    m5, m10, m20 = (VP._sma(cl, p, n - 1) for p in (5, 10, 20))
    if None in (m5, m10, m20) or not (m5 > m10 > m20):
        return None
    # 近 10 日内 VCP 三段收缩
    vcp_t = None
    for t in range(max(90, n - VCP_LOOKBACK), n - 2):
        ok, seg = VP._vcp_shrink(bars, t)
        if ok:
            vcp_t = t
            break
    if vcp_t is None:
        return None
    # ★ 价格口径（非时间）：现价仍在近 20 日高点附近 = 突破已发生且没跌回去
    last_c = cl[-1]
    high20 = max(cl[n - 20:n])
    if last_c < high20 * NEAR_HIGH_TOL:
        return None
    brk_i = n - 1  # 观察锚点即末根（不再找「几日前突破」）
    entry = round((m5 + m10) / 2.0, 4)
    zone_lo, zone_hi = round(m10, 4), round(m5 * (1 + VP.BUY_ZONE_UP), 4)
    if not (entry < last_c <= entry * PENDING_MAX_ABOVE):
        return None
    atr = R.atr14(bars)
    if not atr or atr <= 0:
        return None
    lo = min(b["l"] for b in bars[n - 4:n])
    stop = round(lo - 0.5 * atr, 4)
    if entry - stop < VP.MIN_ATR_STOP * atr:
        stop = round(entry - VP.MIN_ATR_STOP * atr, 4)
    if last_c <= stop:
        return None
    return dict(
        hit=False, pending=True, status="待回踩观察（非买点）",
        note="形态已走出（VCP收缩+突破新高+均线多头），现价在买区上方，等回踩",
        vcp_d=bars[vcp_t]["d"], breakout_d=bars[brk_i]["d"],
        high20=round(high20, 3), above_high20_pct=round((last_c / high20 - 1) * 100, 2),
        breakout_i=brk_i, last_bar_d=bars[-1]["d"],
        buy_zone_lo=zone_lo, buy_zone_hi=zone_hi, entry=entry, stop=stop,
        risk_pct=round((entry - stop) / entry * 100, 2),
        last_close=round(last_c, 3),
        above_entry_pct=round((last_c / entry - 1) * 100, 2),
        ma5=round(m5, 3), ma10=round(m10, 3), ma20=round(m20, 3),
        trigger_rule="回踩至买区 %.2f–%.2f（挂单 %.2f）再评估，跌破止损 %.2f 作废" %
                     (zone_lo, zone_hi, entry, stop),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pools", default=POOLS)
    ap.add_argument("--out", default="scratch/vcp_screen.json")
    ap.add_argument("--recent", type=int, default=10, help="买点距今≤N交易日")
    ap.add_argument("--max-above", type=float, default=1.05, help="现价≤买区上沿×该值")
    args = ap.parse_args()

    pools = json.load(open(args.pools, encoding="utf-8"))
    # ★ 并入用户手工补充的漏项（不修改 scratch/pools.json 原件，保持来源可复现）
    for pool, extra in USER_ADDED.items():
        for code, name in extra.items():
            pools.setdefault(pool, {}).setdefault(code, name)
    con = sqlite3.connect(DB)
    idx = load_index(con)
    asof = stock_asof(con)
    hits, pending, misses = [], [], defaultdict(list)
    seen = set()
    for pool, members in pools.items():
        for code, name in members.items():
            if code in seen:
                continue
            seen.add(code)
            name = name or stock_name(con, code)
            bars = load_bars(con, code)
            r, note = latest_hit(bars, idx, args.recent, args.max_above)
            if r:
                row = dict(pool=pool, code=code, name=name or r.get("name", ""), **r)
                hits.append(row)
            else:
                p = pending_pullback(bars, idx)
                if p:
                    p.update(pool=pool, code=code, name=name)
                    pending.append(p)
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
        "n_pending": len(pending),
        "pending": sorted(pending, key=lambda x: x["above_entry_pct"]),
        "misses": dict(misses),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print("数据截至 %s ｜ 去重 %d ｜ 严格命中 %d ｜ 待回踩观察 %d" %
          (out["asof"], len(seen), len(hits), len(pending)))
    for h in out["hits"]:
        print("  [命中] %s %s 买区 %.2f–%.2f 挂 %.2f 止损 %.2f 距买点 %d日 [%s]" %
              (h["code"], h["name"], h["buy_zone_lo"], h["buy_zone_hi"],
               h["entry"], h["stop"], h["age_days"], h["status"]))
    for p in out["pending"]:
        print("  [待回踩] %s %s 现价 %.2f 买区 %.2f–%.2f 挂 %.2f 止损 %.2f 距挂单 +%.1f%%" %
              (p["code"], p["name"], p["last_close"], p["buy_zone_lo"], p["buy_zone_hi"],
               p["entry"], p["stop"], p["above_entry_pct"]))
    print("->", args.out)


if __name__ == "__main__":
    main()
