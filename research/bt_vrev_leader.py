# -*- coding: utf-8 -*-
"""V右侧战法：领头羊分组 × 退出参数网格 —— 验证老罗两个假设。

假设A「领头羊才适用」：信号日近60日个股涨幅 − 宽基同期涨幅 = 相对强度RS，
  取全样本 RS 前20% = 领头羊；分组看 net_r/pf/t。
假设B「移动止盈退出过早被扫」：同一批信号，换退出参数网格：
  base(2ATR/保本1R/达目标减半) vs 宽跟踪(4ATR) vs 关保本 vs 不减半全跟踪
  vs 纯持有(只初始止损) vs 长周期(60根)。

★ 优化：123 法则只滚一次收集信号，退出网格在内存里复用同一批 future bar，
  避免美股长历史票 O(n²) 重复滚动跑十几分钟。

无未来函数：信号只用 bars[:T+1]，RS 只用 T 及之前，持仓只用 T 之后。
"""
from __future__ import annotations

import glob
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
from bt_v_reversal_right import _bars_cn, _bars_us, _signal_on, _atr  # noqa: E402
from gates import wyckoff_stage as w     # noqa: E402

HORIZON = 60          # 收集未来60根，各退出方案按需切片
RS_WIN = 60           # 相对强度窗口
LEADER_Q = 0.80       # RS 前20% = 领头羊


def rs_map(code_bars):
    """date -> close 映射，用于算宽基同期涨幅。"""
    return {b["d"]: b["c"] for b in code_bars}


def collect_all(bars, bench_map):
    """一次 _signal_on 拿全部信号，补 RS 和 future。"""
    raw = _signal_on(bars, HORIZON)
    out = []
    for T, entry, stop, target, atr in raw:
        if T + HORIZON >= len(bars):
            continue
        d = bars[T]["d"][:10]
        rs = None
        if T >= RS_WIN and d in bench_map:
            pass
        # 个股近60日涨幅
        p_now, p_prev = bars[T]["c"], bars[T - RS_WIN]["c"]
        d_prev = bars[T - RS_WIN]["d"][:10]
        if p_prev > 0 and d_prev in bench_map and d in bench_map:
            b_now, b_prev = bench_map[d], bench_map[d_prev]
            if b_prev > 0:
                rs = (p_now / p_prev - 1) - (b_now / b_prev - 1)
        out.append({
            "T": T, "entry": entry, "stop": stop, "target": target,
            "atr": atr, "rs": rs, "sig_d": d,
            "future": bars[T + 1:T + 1 + HORIZON],
            "last_c": bars[T]["c"],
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


# 退出方案: (name, trail_atr, be_r, partial_t1, use_target, horizon)
SCHEMES = [
    ("base_2ATR_h20",   2.0, 1.0, 0.5, True,  20),
    ("wide_4ATR_h20",   4.0, 1.0, 0.5, True,  20),
    ("nobe_2ATR_h20",   2.0, 0.0, 0.5, True,  20),
    ("nofull_2ATR_h20", 2.0, 1.0, 0.0, True,  20),
    ("wide_nobe_nofull",4.0, 0.0, 0.0, True,  20),
    ("hold_only_stop",  0.0, 0.0, 0.0, False, 20),
    ("wide_h60",        4.0, 0.0, 0.0, False, 60),
]


def run_scheme(sig, scheme):
    name, ta, be, part, use_tgt, hz = scheme
    rec = {"entry": sig["entry"], "stop": sig["stop"],
           "t1_used": sig["target"] if use_tgt else None, "t2_used": None}
    ctx = {"last_c": sig["last_c"], "atr": sig["atr"]}
    fut = sig["future"][:hz]
    if not fut:
        return None
    if name == "hold_only_stop":
        res = BT.simulate_fixed(rec, fut, ctx)
    else:
        res = BT.simulate_trail(rec, fut, ctx, trail_atr=ta, be_r=be,
                                partial_t1=part, partial_t2=0.0)
    return res.get("r")


def main():
    result = {"schemes": [s[0] for s in SCHEMES], "rs_window": RS_WIN,
              "leader_q": LEADER_Q, "horizon_collect": HORIZON}

    all_sigs = {"cn": [], "us": []}
    # A股
    bench_cn = rs_map(w.fetch_bars("sz399006", n=1200))
    conn = sqlite3.connect(os.path.join(ROOT, "data", "screener.db"))
    codes = BBP.load_universe(conn, 300)
    print("A股 %d 只收集信号…" % len(codes), flush=True)
    for j, code in enumerate(codes):
        all_sigs["cn"] += collect_all(_bars_cn(conn, code), bench_cn)
        if (j + 1) % 100 == 0:
            print("  A股 %d/%d" % (j + 1, len(codes)), flush=True)
    conn.close()
    # 美股
    bench_us = rs_map(w.fetch_bars("QQQ", n=5000))
    paths = sorted(glob.glob(os.path.join(ROOT, "data", "cache", "us_*.json")))
    print("美股 %d 只收集信号…" % len(paths), flush=True)
    for j, p in enumerate(paths):
        code = os.path.basename(p)[3:-5].upper()
        all_sigs["us"] += collect_all(_bars_us(p), bench_us)
        if (j + 1) % 20 == 0:
            print("  美股 %d/%d" % (j + 1, len(paths)), flush=True)

    # RS 阈值（各市场独立，全样本80分位）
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
            r_all = [run_scheme(s, scheme) for s in sigs]
            r_lead = [run_scheme(lead[i], scheme) for i in range(len(lead))]
            r_rest = [run_scheme(rest[i], scheme) for i in range(len(rest))]
            row = {
                "all": stat(r_all), "leader": stat(r_lead), "rest": stat(r_rest),
            }
            result[mkt][scheme[0]] = row
            for g in ("all", "leader", "rest"):
                v = row[g]
                if v.get("n"):
                    print("  %-18s %-6s n=%-5d net=%+8.2f pf=%6.3f win=%5.1f%% t=%+.2f" %
                          (scheme[0], g, v["n"], v["net_r"], v["pf"],
                           v["win"] * 100, v["t"]), flush=True)

    txt = json.dumps(result, ensure_ascii=False, indent=2)
    out = os.path.join(ROOT, "scratch", "bt_vrev_leader.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(txt)
    print("\nwritten:", out)


if __name__ == "__main__":
    main()
