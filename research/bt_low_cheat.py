#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""低切（Low Cheat）提前入场 vs 经典突破位 —— 三组对照回测（2026-12-19）。

验证老罗的命题：「量化时代经典突破位成共识、易被反向狙击 ⇒ 提前在均线附近
拿先手更重要」。这是可证伪命题，本脚本用同一批 VCP 信号、同一 t+20 终点结算，
对照三组买点的收益 / 被扫率 / 赔率：

  A 主动低切（Minervini 真义）：pocket pivot 当日收盘买入（价在 MA10 附近），
                  ★ pivot 本身即吸筹确认，不是挂单等回踩。止损 = 最近 15 根低点
                  −0.5×ATR，强制 entry−stop ≥1.0×ATR。
  B 突破后回踩：t 之后首次收盘破窄区上沿，随后 10 根内回踩至上沿附近（±2%）买；
                 止损 = 回踩段最低 −0.5×ATR（同样 ≥1.0×ATR）。
  C 经典突破位：t 之后首次上破窄区上沿+0.05×ATR 即 buy-stop 触发买（共识买点）；
                 止损 = 上沿 −0.5×ATR（≥1.0×ATR）。
  D 被动挂单（对照）：t+1 限价挂 MA10 附近等回踩——验证仓库「接回踩负期望」结论。

★ 三组必须来自**同一批信号**，否则「等到了才买」天然带幸存者偏差。
★ 未触发 = 没买到，记 miss 并计入触发率；不参与收益均值（不能当 0 收益）。
★ 止损一律盘中触及即出场（保守口径），三组一致；往返成本 0.20%。
★ 无前视：信号只用 bars[:t+1]，成交从 t+1 起。

数据：data/screener.db（前复权个股 + sh000001 指数历史，2024-11 起）。

用法：
  python research/bt_low_cheat.py --stocks 200 --out scratch/bt_low_cheat_smoke.json
  python research/bt_low_cheat.py --out scratch/bt_low_cheat.json
"""
import argparse
import json
import os
import sqlite3
import statistics
import sys
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "gates"))

ROUND_TRIP = 0.002
HORIZON = 20
ATR_N = 14
MIN_ATR_STOP = 1.0     # 止损距 ≥ 1.0×ATR（M-buypoints 铁律：紧止损假赔率）
ZONE_N = 15            # 窄幅整理窗口
SEG_N = 5              # 分三段看波动收缩
RS_N = 20              # RS 相对强度窗口
PP_N = 10              # pocket pivot 回看


def _atr(bars, i, n=ATR_N):
    if i < n:
        return None
    trs = []
    for j in range(i - n + 1, i + 1):
        h, l, pc = bars[j]["h"], bars[j]["l"], bars[j - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / n


def _sma(closes, n, i):
    if i + 1 < n:
        return None
    return sum(closes[i - n + 1:i + 1]) / n


def _setup(bars, t, idx_c):
    """t 日收盘确认的 VCP 低切结构。返回 dict 或 None（只用 t 及之前数据）。"""
    n = len(bars)
    if t < 90 or t + HORIZON + 2 >= n:
        return None
    closes = [b["c"] for b in bars]
    c = closes[t]
    atr = _atr(bars, t)
    if not atr or atr <= 0:
        return None

    # 前置强势：过去 90 根内高点距当前回撤 5~28%（强涨后的基底，不是下跌段）
    hh = max(b["h"] for b in bars[t - 90:t - ZONE_N])
    dd = (hh - c) / hh
    if not (0.04 <= dd <= 0.30):
        return None

    # 波动逐级收窄：最近 15 根分三段，振幅逐段递减（Minervini VCP 核心）
    seg = []
    for k in range(3):
        lo = t - ZONE_N + k * SEG_N
        hi = lo + SEG_N
        part = bars[lo:hi]
        amp = (max(b["h"] for b in part) - min(b["l"] for b in part)) / (
            sum(b["c"] for b in part) / len(part))
        seg.append(amp)
    if not (seg[0] > seg[1] > seg[2]):
        return None

    # 均线粘合：MA5/10/20 极差 ≤ 8% 收盘价（老罗「均线靠拢」）
    ma = [_sma(closes, p, t) for p in (5, 10, 20)]
    if any(x is None for x in ma):
        return None
    if (max(ma) - min(ma)) / c > 0.08:
        return None

    # 量能收缩：最近 10 根均量 ≤ 前 20 根均量 ×0.85
    v_recent = sum(b["v"] for b in bars[t - 10:t]) / 10.0
    v_before = sum(b["v"] for b in bars[t - 30:t - 10]) / 20.0
    if v_before <= 0 or v_recent > 0.85 * v_before:
        return None

    # RS 上行：个股 20 日收益 > 指数同期收益（指数缺该日则跳过）
    d0 = bars[t - RS_N]["d"]
    if d0 not in idx_c or bars[t]["d"] not in idx_c:
        return None
    r_stock = c / closes[t - RS_N] - 1
    r_idx = idx_c[bars[t]["d"]] / idx_c[d0] - 1
    if r_stock <= r_idx:
        return None

    # pocket pivot：★ t 日本身就是放量阳线（量≥1.5×前5日均量、收>开、贴近MA10）。
    # 这样 A 组可在 pivot 当日收盘买入且不前视（只用 bars[:t+1]）。
    v5 = sum(b["v"] for b in bars[t - 5:t]) / 5.0
    if not (v5 > 0 and bars[t]["v"] >= 1.5 * v5 and bars[t]["c"] > bars[t]["o"]):
        return None
    if abs(bars[t]["c"] - ma[1]) / c > 0.04:
        return None

    zone_lo = min(b["l"] for b in bars[t - ZONE_N:t])
    zone_hi = max(b["h"] for b in bars[t - ZONE_N:t])
    return {"t": t, "atr": atr, "ma10": ma[1], "close": c,
            "zone_lo": zone_lo, "zone_hi": zone_hi}


def _stop_from(entry, raw_stop, atr):
    """强制止损距 ≥ MIN_ATR_STOP×ATR：不足则把止损下移。"""
    if entry - raw_stop < MIN_ATR_STOP * atr:
        return round(entry - MIN_ATR_STOP * atr, 4)
    return round(raw_stop, 4)


def _outcome(bars, i_entry, entry, stop):
    """固定 t+20 终点结算，盘中触止损即出场。返回 dict。"""
    stop = round(stop, 4)
    end = min(i_entry + HORIZON, len(bars) - 1)
    stopped = False
    exit_px = None
    for j in range(i_entry + 1, end + 1):
        if bars[j]["l"] <= stop:
            stopped = True
            exit_px = stop
            break
    if not stopped:
        exit_px = bars[end]["c"]
    ret = (exit_px / entry - 1) - ROUND_TRIP
    return {"ret": ret, "stopped": stopped, "exit": exit_px, "hold": (end - i_entry)}


def plan_A(bars, s):
    """主动低切：pivot 当日（t）收盘买入——pivot 即吸筹确认，不等回踩。"""
    t, entry = s["t"], round(s["close"], 4)
    stop = _stop_from(entry, s["zone_lo"] - 0.5 * s["atr"], s["atr"])
    o = _outcome(bars, t, entry, stop)
    o.update(entry=entry, stop=stop, i=t, d=bars[t]["d"])
    return o


def plan_A2(bars, s):
    """主动低切 + 窄止损：pivot 当日低点−0.3×ATR（不是 15 根区间低点）。

    ★ 老罗口径：止损窄、盈亏比高。但受 M-buypoints 铁律约束——
      entry−stop 必须 ≥1.0×ATR，否则是噪声带内的假赔率，_stop_from 会下移补足。
    """
    t, entry = s["t"], round(s["close"], 4)
    raw = bars[t]["l"] - 0.3 * s["atr"]
    stop = _stop_from(entry, raw, s["atr"])
    o = _outcome(bars, t, entry, stop)
    o.update(entry=entry, stop=stop, i=t, d=bars[t]["d"])
    return o


def plan_D(bars, s):
    """被动挂单对照：t+1 限价挂 MA10 附近等回踩。"""
    t, entry = s["t"], round(min(s["close"], s["ma10"]), 4)
    j = t + 1
    if j >= len(bars) or bars[j]["l"] > entry:
        return None
    stop = _stop_from(entry, s["zone_lo"] - 0.5 * s["atr"], s["atr"])
    o = _outcome(bars, j, entry, stop)
    o.update(entry=entry, stop=stop, i=j, d=bars[j]["d"])
    return o


def plan_B(bars, s):
    """突破后回踩：t 后首次收盘破上沿，10 根内回踩上沿±2%。"""
    t, hi, atr = s["t"], s["zone_hi"], s["atr"]
    k = None
    for j in range(t + 1, min(t + 30, len(bars))):
        if bars[j]["c"] > hi:
            k = j
            break
    if k is None:
        return None
    for j in range(k + 1, min(k + 11, len(bars))):
        entry = round(hi * 1.01, 4)
        if bars[j]["l"] <= entry * 1.02 and bars[j]["c"] >= hi * 0.98:
            lo = min(b["l"] for b in bars[max(k, j - 3):j + 1])
            stop = _stop_from(entry, lo - 0.5 * atr, atr)
            o = _outcome(bars, j, entry, stop)
            o.update(entry=entry, stop=stop, i=j, d=bars[j]["d"])
            return o
    return None


def plan_B2(bars, s):
    """★ 最贴合老罗正文：突破窄区上沿后，回踩到 MA10 附近（±1.5%）企稳买。

    正文原话：「突破220区间后小幅回落…在前阻力位上方企稳，入场约224」
    —— 买点是回踩均线，不是 pivot 当日追、也不是机械的上沿±2%。
    """
    t, hi, atr = s["t"], s["zone_hi"], s["atr"]
    k = None
    for j in range(t + 1, min(t + 30, len(bars))):
        if bars[j]["c"] > hi:
            k = j
            break
    if k is None:
        return None
    for j in range(k + 1, min(k + 11, len(bars))):
        ma10 = _sma([b["c"] for b in bars], 10, j)
        if ma10 is None:
            continue
        entry = round(ma10, 4)
        # 回踩到均线附近：最低价触及 entry×1.015，且收盘仍站在前阻力上方
        if bars[j]["l"] <= entry * 1.015 and bars[j]["c"] >= hi * 0.98:
            lo = min(b["l"] for b in bars[max(k, j - 3):j + 1])
            stop = _stop_from(entry, lo - 0.5 * atr, atr)
            o = _outcome(bars, j, entry, stop)
            o.update(entry=entry, stop=stop, i=j, d=bars[j]["d"])
            return o
    return None


def _plan_b2_zone(bars, s, cfg):
    """★ 买区族（老罗 2026-12-19 修正：买点不钉死，MA5–MA10 附近及上方一些都可接受）。

    cfg 决定限价买区上沿；触及即成交在**上沿**（保守，不高估成本优势）：
      z10    = MA10
      zmid   = (MA5+MA10)/2
      z5     = MA5
      z5u1   = MA5×1.01
      z5u2   = MA5×1.02
    触发：low<=上沿 且 收盘仍站前阻力×0.98 上方；止损 = 回踩段低点−0.5ATR（≥1ATR）。
    """
    t, hi, atr = s["t"], s["zone_hi"], s["atr"]
    k = None
    for j in range(t + 1, min(t + 30, len(bars))):
        if bars[j]["c"] > hi:
            k = j
            break
    if k is None:
        return None
    closes = [b["c"] for b in bars]
    for j in range(k + 1, min(k + 11, len(bars))):
        m5, m10 = _sma(closes, 5, j), _sma(closes, 10, j)
        if m5 is None or m10 is None:
            continue
        upper = {"z10": m10, "zmid": (m5 + m10) / 2.0, "z5": m5,
                 "z5u1": m5 * 1.01, "z5u2": m5 * 1.02}[cfg]
        entry = round(upper, 4)
        if bars[j]["l"] <= entry and bars[j]["c"] >= hi * 0.98:
            lo = min(b["l"] for b in bars[max(k, j - 3):j + 1])
            stop = _stop_from(entry, lo - 0.5 * atr, atr)
            o = _outcome(bars, j, entry, stop)
            o.update(entry=entry, stop=stop, i=j, d=bars[j]["d"], zone_cfg=cfg)
            return o
    return None


def plan_C(bars, s):
    """经典突破位：buy-stop 上沿+0.05ATR，首次触及成交。"""
    t, hi, atr = s["t"], s["zone_hi"], s["atr"]
    trigger = round(hi + 0.05 * atr, 4)
    for j in range(t + 1, min(t + 30, len(bars))):
        if bars[j]["h"] >= trigger:
            entry = trigger
            stop = _stop_from(entry, hi - 0.5 * atr, atr)
            o = _outcome(bars, j, entry, stop)
            o.update(entry=entry, stop=stop, i=j, d=bars[j]["d"])
            return o
    return None


def _stats(rows):
    if not rows:
        return dict(n=0)
    rets = [r["ret"] for r in rows]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    # ★ 等风险口径（老罗实盘：止损宽→仓位小）：单位风险期望 = 均值% ÷ 平均单次亏损%
    #   这才是「盈亏比」的正确读法；胜率本身不是评价指标（突破成功率天然低）。
    avg_loss_pct = abs(sum(losses) / len(losses) * 100) if losses else 0
    mean_pct = sum(rets) / len(rets) * 100
    return dict(
        n=len(rows),
        mean=round(mean_pct, 3),
        unit_r=round(mean_pct / avg_loss_pct, 3) if avg_loss_pct else 0,
        median=round(statistics.median(rets) * 100, 3),
        winrate=round(len(wins) / len(rows) * 100, 1),
        stopped=round(sum(1 for r in rows if r["stopped"]) / len(rows) * 100, 1),
        pf=round((sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else float("inf"), 3),
        avg_win=round(sum(wins) / len(wins) * 100, 2) if wins else 0,
        avg_loss=round(sum(losses) / len(losses) * 100, 2) if losses else 0,
        avg_risk=round(sum((r["entry"] - r["stop"]) / r["entry"] for r in rows)
                       / len(rows) * 100, 2),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stocks", type=int, default=0, help="只跑前 N 只票（冒烟）；0=全量")
    ap.add_argument("--from-date", default="", help="只统计 d>=该日期的信号（分段稳健性）")
    ap.add_argument("--out", default="scratch/bt_low_cheat.json")
    args = ap.parse_args()

    con = sqlite3.connect(os.path.join(ROOT, "data", "screener.db"))
    idx = {}
    for d, c in con.execute("select d,c from bars where code='sh000001' order by d"):
        idx[d] = c
    codes = [r[0] for r in con.execute(
        "select code,count(*) n from bars group by code having n>=160 order by code")]
    if args.stocks:
        codes = codes[:args.stocks]

    ZONE_CFGS = ("z10", "zmid", "z5", "z5u1", "z5u2")
    res = {k: [] for k in ("A", "A2", "B", "B2", "C", "D")}
    res.update({"B2_" + z: [] for z in ZONE_CFGS})
    n_sig = 0
    for code in codes:
        bars = [dict(d=r[0], o=r[1], h=r[2], l=r[3], c=r[4], v=r[5])
                for r in con.execute(
                    "select d,o,h,l,c,v from bars where code=? order by d", (code,))]
        if len(bars) < 160:
            continue
        for t in range(90, len(bars) - HORIZON - 2):
            if args.from_date and bars[t]["d"] < args.from_date:
                continue
            s = _setup(bars, t, idx)
            if not s:
                continue
            n_sig += 1
            plans = [("A", plan_A), ("B", plan_B), ("C", plan_C),
                     ("D", plan_D), ("A2", plan_A2), ("B2", plan_B2)]
            plans += [("B2_" + z, (lambda bb, ss, zz=z: _plan_b2_zone(bb, ss, zz)))
                      for z in ZONE_CFGS]
            for k, fn in plans:
                o = fn(bars, s)
                if o:
                    o["code"] = code
                    ret_d = o.copy()
                    ret_d.pop("exit", None)
                    res[k].append(ret_d)
    con.close()

    out = {"n_signals": n_sig, "horizon": HORIZON, "cost": ROUND_TRIP,
           "min_atr_stop": MIN_ATR_STOP,
           "A_active_low_cheat_deepstop": _stats(res["A"]),
           "A2_active_low_cheat_tightstop": _stats(res["A2"]),
           "B_breakout_pullback": _stats(res["B"]),
           "B2_pullback_to_ma10": _stats(res["B2"]),
           "B2_buyzone_sensitivity": {z: _stats(res["B2_" + z]) for z in ZONE_CFGS},
           "C_classic_breakout": _stats(res["C"]),
           "D_passive_limit": _stats(res["D"]),
           "trigger_rate": {k: round(len(res[k]) / n_sig * 100, 1) if n_sig else 0
                            for k in ("A", "A2", "B", "B2", "C", "D")},
           "buyzone_trigger_rate": {z: round(len(res["B2_" + z]) / n_sig * 100, 1)
                                    if n_sig else 0 for z in ZONE_CFGS}}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print("\n->", args.out)


if __name__ == "__main__":
    main()
