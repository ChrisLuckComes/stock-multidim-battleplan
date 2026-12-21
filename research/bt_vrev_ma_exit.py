# -*- coding: utf-8 -*-
"""V右侧战法：退出判据改成「收盘跌破 MA20 / MA50」（趋势跟踪口径）。

老罗 2026-12-21 口径：移动止盈「退出过早被扫」，改用均线跌破判断——
  不设固定目标、不减仓、不保本上移，让利润奔跑，直到收盘跌破 MA20 或 MA50。
  保留初始结构止损（收盘破 st）作为硬底线，防止 MA 滞后导致单笔巨亏。

对照方案：
  - ma20_exit / ma50_exit：收盘跌破 MA 离场（新）
  - base_2ATR_h20：原移动止盈基准（复现 bt_vrev_leader 的 base）
  - wide_h60：上一轮唯一显著正期望的宽退出（对照天花板）

分组：全部 / 领头羊(RS前20%) / 其余，两市同口径。
数据源：A股 data/screener.db；美股 **也用 screener.db**（验证 us bars 落库可复用）。
⚑ 无未来函数：信号只用 bars[:T+1]，MA 用截至当根收盘，持仓只用 T 之后。

用法：
  python research/bt_vrev_ma_exit.py > scratch/bt_vrev_ma_exit.log 2>&1
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (ROOT, os.path.join(ROOT, "gates"), os.path.join(ROOT, "research")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backtest_trailing as BT          # noqa: E402
import backtest_battleplan as BBP        # noqa: E402
from bt_v_reversal_right import _bars_cn, _signal_on, _atr  # noqa: E402
from backtest_trailing import _entry_fill, _finish           # noqa: E402
from gates import wyckoff_stage as w     # noqa: E402

HORIZON = 60
RS_WIN = 60
LEADER_Q = 0.80
DB = os.path.join(ROOT, "data", "screener.db")


def _bars_db(conn, code, n=6400):
    """从 screener.db 读 OHLCV —— A股/美股统一入口。"""
    rows = conn.execute(
        "select d,o,h,l,c,v from bars where code=? order by d", (code,)).fetchall()
    rows = rows[-n:]
    return [{"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
            for d, o, h, l, c, v in rows if c and c > 0]


def simulate_ma_exit(rec, future, ctx, ma_n, hist_close):
    """收盘跌破 MA_n 离场；初始结构止损收盘破作硬底线；不设目标/减仓/保本。"""
    e = float(rec["entry"])
    stop0 = float(rec["stop"])
    if e <= stop0 or not future:
        return {"status": "invalid", "r": None}
    fi, fill = _entry_fill(rec, future, ctx["last_c"])
    if fi is None:
        return {"status": "miss", "r": 0.0, "bars": len(future)}
    if fi == -1:
        return {"status": "invalid", "r": None, "why": "gap_through_stop"}
    risk = fill - stop0
    if risk <= 0:
        return {"status": "invalid", "r": None}
    closes = list(hist_close)
    for j in range(fi):
        closes.append(float(future[j]["c"]))
    for k in range(fi, len(future)):
        bar = future[k]
        c = float(bar["c"])
        closes.append(c)
        if c < stop0:                      # 硬底线：结构止损（收盘口径）
            return _finish("stop", c, fill, risk, k, bar)
        if len(closes) >= ma_n:            # 趋势跟踪：收盘破 MA 离场
            ma = sum(closes[-ma_n:]) / ma_n
            if c < ma:
                return _finish("ma_exit", c, fill, risk, k, bar)
    return _finish("expiry", float(future[-1]["c"]), fill, risk, len(future) - 1, future[-1])


def collect(bars, bench_map):
    raw = _signal_on(bars, HORIZON)
    out = []
    hc = [b["c"] for b in bars]            # 全历史 close，供 MA 滚动
    for T, entry, stop, target, atr in raw:
        if T + HORIZON >= len(bars):
            continue
        d = bars[T]["d"][:10]
        rs = None
        if T >= RS_WIN and d in bench_map:
            p_now, p_prev = bars[T]["c"], bars[T - RS_WIN]["c"]
            d_prev = bars[T - RS_WIN]["d"][:10]
            if p_prev > 0 and d_prev in bench_map:
                b_now, b_prev = bench_map[d], bench_map[d_prev]
                if b_prev > 0:
                    rs = (p_now / p_prev - 1) - (b_now / b_prev - 1)
        out.append({
            "T": T, "entry": entry, "stop": stop, "target": target,
            "atr": atr, "rs": rs, "sig_d": d,
            "future": bars[T + 1:T + 1 + HORIZON],
            "last_c": bars[T]["c"],
            "hist_close": hc[:T + 1],      # 信号日及之前，无未来
        })
    return out


def stat(rows):
    rs = [r for r in rows if isinstance(r, (int, float)) and math.isfinite(r)]
    if not rs:
        return {"n": 0}
    wins = [x for x in rs if x > 0]; losses = [x for x in rs if x <= 0]
    net = sum(rs); gp = sum(wins); gl = -sum(losses)
    pf = gp / gl if gl > 0 else float("inf")
    avg = net / len(rs)
    var = sum((x - avg) ** 2 for x in rs) / (len(rs) - 1) if len(rs) > 1 else 0
    t = avg / (math.sqrt(var) / math.sqrt(len(rs))) if var > 0 else 0
    return {"n": len(rs), "net_r": round(net, 2), "pf": round(pf, 3),
            "win": round(len(wins) / len(rs), 4), "avg_r": round(avg, 4),
            "t": round(t, 2)}


SCHEMES = [
    ("ma20_exit",      "ma20", 20),
    ("ma50_exit",      "ma50", 50),
    ("base_2ATR_h20",  "base", 20),
    ("wide_h60",       "wide", 60),
]


def run_scheme(sig, scheme):
    name, kind, hz = scheme
    fut = sig["future"][:hz]
    if not fut:
        return None
    rec = {"entry": sig["entry"], "stop": sig["stop"],
           "t1_used": sig["target"] if kind in ("base",) else None, "t2_used": None}
    ctx = {"last_c": sig["last_c"], "atr": sig["atr"]}
    if kind == "ma20":
        return simulate_ma_exit(rec, fut, ctx, 20, sig["hist_close"]).get("r")
    if kind == "ma50":
        return simulate_ma_exit(rec, fut, ctx, 50, sig["hist_close"]).get("r")
    if kind == "wide":
        return BT.simulate_trail(rec, fut, ctx, trail_atr=4.0, be_r=0.0,
                                 partial_t1=0.0, partial_t2=0.0).get("r")
    return BT.simulate_trail(rec, fut, ctx, trail_atr=2.0, be_r=1.0,
                             partial_t1=0.5, partial_t2=0.0).get("r")


def main():
    result = {"schemes": [s[0] for s in SCHEMES], "rs_window": RS_WIN,
              "leader_q": LEADER_Q, "horizon_collect": HORIZON,
              "source": "screener.db (us bars 落库版)"}
    conn = sqlite3.connect(DB)
    all_sigs = {"cn": [], "us": []}

    bench_cn = {b["d"]: b["c"] for b in _bars_db(conn, "sz399006")}
    codes = BBP.load_universe(conn, 300)
    print("A股 %d 只收集信号…" % len(codes), flush=True)
    for j, code in enumerate(codes):
        all_sigs["cn"] += collect(_bars_db(conn, code), bench_cn)
        if (j + 1) % 100 == 0:
            print("  A股 %d/%d" % (j + 1, len(codes)), flush=True)

    bench_us = {b["d"]: b["c"] for b in _bars_db(conn, "QQQ")}
    us_codes = [r[0] for r in conn.execute(
        "select distinct code from stocks where market='us' order by code").fetchall()]
    print("美股 %d 只收集信号（db 源）…" % len(us_codes), flush=True)
    for j, code in enumerate(us_codes):
        all_sigs["us"] += collect(_bars_db(conn, code), bench_us)
        if (j + 1) % 20 == 0:
            print("  美股 %d/%d" % (j + 1, len(us_codes)), flush=True)
    conn.close()

    for mkt in ("cn", "us"):
        sigs = all_sigs[mkt]
        rsv = sorted(s["rs"] for s in sigs if s["rs"] is not None)
        thr = rsv[int(len(rsv) * LEADER_Q)] if rsv else 0.0
        lead = [s for s in sigs if s["rs"] is not None and s["rs"] >= thr]
        rest = [s for s in sigs if s["rs"] is not None and s["rs"] < thr]
        result[mkt] = {"n_signal": len(sigs), "n_rs": len(rsv),
                       "rs_threshold": round(thr, 4),
                       "n_leader": len(lead), "n_rest": len(rest)}
        print("\n=== %s 信号%d RS阈值%.4f 领头羊%d 其余%d ===" %
              (mkt.upper(), len(sigs), thr, len(lead), len(rest)), flush=True)
        for scheme in SCHEMES:
            row = {}
            for g, grp in (("all", sigs), ("leader", lead), ("rest", rest)):
                row[g] = stat([run_scheme(s, scheme) for s in grp])
            result[mkt][scheme[0]] = row
            for g in ("all", "leader", "rest"):
                v = row[g]
                if v.get("n"):
                    print("  %-14s %-6s n=%-5d net=%+8.2f pf=%6.3f win=%5.1f%% t=%+.2f" %
                          (scheme[0], g, v["n"], v["net_r"], v["pf"],
                           v["win"] * 100, v["t"]), flush=True)

    out = os.path.join(ROOT, "scratch", "bt_vrev_ma_exit.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(result, ensure_ascii=False, indent=2))
    print("\nwritten:", out)


if __name__ == "__main__":
    main()
