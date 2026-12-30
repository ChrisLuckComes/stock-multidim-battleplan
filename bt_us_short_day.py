#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bt_us_short_day.py —— 美股裸K做空 · 单日分钟级回放回测

为什么要有它
------------
`us_short.py` 重构为裸K结构位（2026-10-09）后，判据只有「逻辑自洽」和老罗
1055 那笔的**单样本**。单样本不是证据。本脚本把「标的 × 当日分钟序列」跑成
可复核的回放，回答一个具体问题：**今天这几只用裸K做空到底能不能成**。

避免自我欺骗的五条硬约束
------------------------
1. **无未来函数** —— setup 只用「截至上一交易日收盘」的日线
   （`rule123.bars_from_us` 实测最后一根 = T-1，已核验；若发现含当日未收盘
   根则自动剔除）。结构位/ATR/止损/目标**全部在开盘前固定**，盘中不再改动。
2. **锚 = 昨收，不用实时价** —— us_short.py 的 anchor=spot 是盘中实时口径；
   回测若也用 spot 等于拿今天的价去定今天的结构，属未来函数。
3. **同根先判止损**（悲观）—— 止损与目标在同一分钟内同时触及，按止损计。
4. **两档出场并列报** —— 「T1 全平」与「T1 半平 + 剩仓 T2/保本止损」都给，
   不挑好看的那个报。
5. **分钟序列是单值（Nasdaq /chart 每分钟一个价）**，不是 OHLC。触及判定
   等价于「分钟收盘价触及」，误差 <1 分钟波动；方向上是**保守偏中性**的
   （真实 OHLC 会更早触损也更容易触标，两侧抵消）。

用法：
    python bt_us_short_day.py                       # 默认 MU SNDK SKHY SOXX
    python bt_us_short_day.py --symbols MU SOXX
    python bt_us_short_day.py --session regular     # 只回放 09:30 后（默认含盘前）
    python bt_us_short_day.py --detail MU           # 打印关键节点明细
    python bt_us_short_day.py --actual MU 1055      # 对照老罗实际那笔（盘前1055空）
    python bt_us_short_day.py --daily-compare       # 多日日线对照：单点 vs 入场区
    python bt_us_short_day.py --stop-compare        # 紧止损 vs 0.30×ATR，1% 固定风险曲线
    python bt_us_short_day.py --intraday-flat       # 不隔夜：当日收盘平 + 15m 睡觉前平
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
_GATES = os.path.join(HERE, "gates")
if _GATES not in sys.path:
    sys.path.insert(0, _GATES)

import rule123 as R                                  # noqa: E402
from levels import NOISE_ATR, levels_from_bars             # noqa: E402
from us_short import (STRUCT_STOP_ATR, ZONE_ATR, load_reverse_etf,   # noqa: E402
                      plan_levels, rr_ratio, conservative_zone_fill,
                      point_rebound_fill, zone_stop, short_hang_rr_ok)

OUT_DIR = os.path.join(HERE, "out_us")
DEFAULT_SYMBOLS = ["MU", "SNDK", "SKHY", "SOXX"]

# 时段（美东）：盘前 04:00–09:30，正常 09:30–16:00
REGULAR_OPEN_MIN = 9 * 60 + 30
REGULAR_CLOSE_MIN = 16 * 60


# ─────────────────────────── 数据层 ───────────────────────────
def _parse_et(txt):
    """"4:00 AM ET" / "11:27 AM ET" → 当日分钟数。解析失败返回 None。"""
    try:
        body = txt.replace(" ET", "").strip()
        hhmm, ap = body.split(" ")
        h, m = hhmm.split(":")
        h, m = int(h), int(m)
        if ap.upper() == "PM" and h != 12:
            h += 12
        if ap.upper() == "AM" and h == 12:
            h = 0
        return h * 60 + m
    except Exception:
        return None


def intraday_series(sym):
    """当日分钟序列 → [(minute_of_day, price)]，按时间升序。

    走 Nasdaq /chart（含盘前 04:00 起）。assetclass 自动探测（stocks/etf），
    与 rule123 同一缓存，避免 ETF（SOXX/SOXS…）取空。
    """
    s = sym.upper()
    for ac in R._assetclass_order(s):
        try:
            j = R.fetch_json_nasdaq(
                f"https://api.nasdaq.com/api/quote/{s}/chart?assetclass={ac}")
        except Exception:
            continue
        rows = ((j or {}).get("data") or {}).get("chart") or []
        if not rows:
            continue
        R._US_AC_CACHE[s] = ac
        out = []
        for r in rows:
            t = _parse_et((r.get("z") or {}).get("dateTime", ""))
            y = r.get("y")
            if t is None or y is None:
                continue
            out.append((t, float(y)))
        out.sort(key=lambda x: x[0])
        return out
    return []


def extended_bounds(sym):
    """盘前 / 盘后 consolidated 高低（Nasdaq /extended-trading）。

    ⚑ 为什么必须单独取：Nasdaq `/chart` 只从 **04:00 AM ET** 起，
      **夜盘（前日 20:00 ~ 当日 04:00）完全不在序列里**。只用它判「这个价
      给到过吗」会系统性漏掉夜盘成交（2026-10-09 老罗指出 SNDK 1650 / SKHY 175
      「夜盘有给」，正是本函数的用武之地）。
    ⚑ 口径：consolidated 含多交易所，高点可略高于 /chart 的单值序列。
    """
    s = sym.upper()
    out = {}
    for mt in ("pre", "post"):
        try:
            j = R.fetch_json_nasdaq(
                f"https://api.nasdaq.com/api/quote/{s}/extended-trading"
                f"?assetclass=stocks&markettype={mt}")
        except Exception:
            continue
        rows = (((j or {}).get("data") or {}).get("infoTable") or {}).get("rows") or []
        if not rows:
            continue
        r = rows[0]

        def _num(v):
            try:
                return float(str(v).replace("$", "").replace(",", "").split(" ")[0])
            except Exception:
                return None
        out[f"{mt}_high"] = _num(r.get("highPrice"))
        out[f"{mt}_low"] = _num(r.get("lowPrice"))
        out[f"{mt}_raw"] = r.get("highPrice")
    return out


def touch_check(sym, level, series=None):
    """某价位当日是否给到过（综合 /chart 序列 + 盘前 + 盘后边界）。"""
    seq = series if series is not None else intraday_series(sym)
    ext = extended_bounds(sym)
    src = []
    if seq:
        src.append(("盘中序列", max(p for _m, p in seq), min(p for _m, p in seq)))
    if ext.get("pre_high"):
        src.append(("盘前", ext["pre_high"], ext["pre_low"]))
    if ext.get("post_high"):
        src.append(("盘后(昨日)", ext["post_high"], ext["post_low"]))
    hi = max(h for _n, h, _l in src) if src else None
    lo = min(l for _n, _h, l in src) if src else None
    return {"level": level, "high": hi, "low": lo, "touched": hi is not None and hi >= level,
            "gap": (level - hi) if hi is not None else None, "src": src, "ext": ext}


def daily_bars_t1(sym):
    """日线（严格截至上一交易日）→ bars。若末根是当日未收盘则剔除。"""
    bars, _spot, _meta = R.bars_from_us(sym)
    if not bars:
        raise RuntimeError("日线为空")
    # 保险：只剔除「晚于最后已完成交易日」的根（即当日未收盘那根）。
    # ⚑ 判定必须用 > 而不是 >= —— 用 >= 会把已完成的最近一根也删掉，
    #   实测把基准从 10-08 退到 10-07，结构位整体失真（2026-10-09 踩过）。
    try:
        from bars_source import last_completed_session
        last_done = str(last_completed_session("us"))
        while bars and str(bars[-1]["d"]) > last_done:
            bars = bars[:-1]
    except Exception:
        pass
    return bars


# ─────────────────────── 开盘前固定 setup ───────────────────────
def build_setup(sym, stop_atr=STRUCT_STOP_ATR):
    """用「截至昨收」的日线算结构位。全部在开盘前定死，盘中不再改。"""
    bars = daily_bars_t1(sym)
    lv = levels_from_bars(bars)
    ref = lv["last_close"]                       # ★ 锚 = 昨收（不用今天实时价）
    pl = plan_levels(bars, ref, stop_atr, lv=lv)
    rebound = pl.get("rebound", pl["s_broken"])

    return {
        "sym": sym.upper(), "ref": ref, "atr": pl["atr"],
        "last_date": lv["last_date"], "ma20": lv["ma20"], "rsi14": lv.get("rsi14"),
        "prev_low": lv["prev_low"], "prev_high": lv["prev_high"],
        "t1": pl["t1"], "t2": pl["t2"], "s_broken": rebound, "r1": pl["r1"],
        "broken": pl["broken"],
        "stop_lvl": rebound,
        "stop": rebound + stop_atr * pl["atr"],
        "zone_low": pl.get("zone_low"), "zone_high": pl.get("zone_high", rebound),
        "zone_valid": bool(pl.get("zone_valid")),
        "n_lows": len(pl["lows"]), "n_highs": len(pl["highs"]),
    }


# ─────────────────────────── 回放 ───────────────────────────
def _fmt_min(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def _slice(series, session):
    if session == "regular":
        return [(m, p) for (m, p) in series if REGULAR_OPEN_MIN <= m <= REGULAR_CLOSE_MIN]
    return series


def replay(setup, series, session="all"):
    """三档入场 × 当日回放。返回 {档名: result}。"""
    ref, atr = setup["ref"], setup["atr"]
    t1, t2 = setup["t1"], setup["t2"]
    s_broken, r1 = setup["s_broken"], setup["r1"]
    stop0 = setup["stop"]
    seq = _slice(series, session)
    if not seq:
        return {}

    out = {}
    last_m, last_px = seq[-1]
    open_px = seq[0][1]

    # ★ 止损最小距离兜底（与 us_short.py 同口径，2026-10-09）：
    #   入场价贴近止损 ⇒ RR 虚高但必被毛刺扫。结构锚不许比 0.25×ATR 更近。
    #   ⚑ 仅当结构止损本就合法(stop > entry)时兜底，否则无效档会被错判成有效。
    def _se(entry, stop_raw):
        return max(stop_raw, entry + NOISE_ATR * atr) if stop_raw > entry else stop_raw

    # ── 档 S：基线「开盘无脑空」（与策略档同风险距离，用于检验策略是否有增量）
    #    若策略档跑不赢基线，说明结构位没带来信息——只有今天单边下跌才会全赚。
    out["S_基线开盘空"] = _run(seq, 0, open_px,
                              _se(open_px, open_px + STRUCT_STOP_ATR * atr), t1, t2, "T2")

    # ── 档 A：破位延续空（昨日已破 → 开盘即空，目标 t2）
    if setup["broken"]:
        out["A_破位延续空"] = _run(seq, 0, open_px, _se(open_px, stop0), t1, t2, "T2")
    else:
        out["A_破位延续空"] = {"triggered": False, "note": "昨收未破位（在结构支撑上方），不适用"}

    # ── 档 B：反抽不过空（先在其下 → 反抽站上 → 再掉下来 = 站不上）
    #    ⚑ 语义校正：若开盘价就在该位上方，那是「从上方跌破」= 追空，不是反抽。
    #      原实现会把盘前高位直接当反抽，语义失真（MU 2026-10-09 实测入场 07:38
    #      实为破位追空）。此处显式区分，避免把追空包装成反抽。
    zlo = setup.get("zone_low")
    zhi = setup.get("zone_high") or s_broken
    zone_ok = bool(setup.get("zone_valid")) and zlo is not None and zhi is not None
    if not zone_ok:
        out["B_反抽不过空"] = {"triggered": False,
                              "note": "反抽入场区无效（可挂门槛已越过结构上沿）"}
    elif open_px > zhi:
        out["B_反抽不过空"] = {"triggered": False,
                              "note": f"开盘价 {open_px:.2f} 已在入场区上沿 {zhi:.2f} 上方 → "
                                      f"属破位追空（见 A/C/D 档），非反抽，不适用"}
    else:
        idx_b = None
        fill_b = None
        if zlo - 1e-12 <= open_px <= zhi + 1e-12:
            idx_b = 0
            fill_b = open_px
        else:
            for i, (_m, p) in enumerate(seq):
                if p + 1e-12 >= zlo:
                    idx_b = i
                    fill_b = zlo
                    break
        if idx_b is None:
            out["B_反抽不过空"] = {"triggered": False,
                                  "note": f"未进入反抽入场区 [{zlo:.2f}, {zhi:.2f}]"
                                          f"（最高 {max(p for _m, p in seq):.2f}）"}
        else:
            stop_b = zone_stop(zhi, atr, STRUCT_STOP_ATR, entry=fill_b)
            out["B_反抽不过空"] = _run(seq, idx_b, fill_b, stop_b, t1, t2, "T2")

    # ── 档 C：盘中跌破最近结构支撑空（老结构位，可能很远 → 常不触发）
    idx_c = None
    for i, (m, p) in enumerate(seq):
        if p < t1:
            idx_c = i
            break
    if idx_c is None:
        out["C_破结构支撑空"] = {"triggered": False,
                              "note": f"当日未跌破结构支撑 {t1:.2f}"
                                      f"（最低 {min(p for _m, p in seq):.2f}）"}
    else:
        out["C_破结构支撑空"] = _run(seq, idx_c, t1,
                                  _se(t1, t1 + STRUCT_STOP_ATR * atr), t2, t2, "T2")

    # ── 档 D：跌破昨低空（日内最常用「跌破平台就是空」；昨低 = 最近的可见平台）
    prev_low = setup.get("prev_low")
    if prev_low:
        idx_d = None
        for i, (m, p) in enumerate(seq):
            if p < prev_low:
                idx_d = i
                break
        if idx_d is None:
            out["D_跌破昨低空"] = {"triggered": False,
                                "note": f"当日未跌破昨低 {prev_low:.2f}"
                                        f"（最低 {min(p for _m, p in seq):.2f}）"}
        else:
            out["D_跌破昨低空"] = _run(seq, idx_d, prev_low,
                                    _se(prev_low, prev_low + STRUCT_STOP_ATR * atr),
                                    t1, t2, "T2")

    for v in out.values():
        v["day_high"] = max(p for _m, p in seq)
        v["day_low"] = min(p for _m, p in seq)
        v["last_px"] = last_px
        v["last_t"] = _fmt_min(last_m)
    return out


def _run(seq, idx, entry, stop, tgt1, tgt2, _mode):
    """从 idx 起回放：同根先判止损（悲观）。返回 dict。"""
    res = {"triggered": True, "entry": entry,
           "entry_t": _fmt_min(seq[idx][0]), "entry_idx": idx,
           "stop": stop, "t1": tgt1, "t2": tgt2}
    hit_stop = hit_t1 = hit_t2 = None
    mae = 0.0      # 最大不利偏移（相对入场，正=不利）
    mfe = 0.0      # 最大有利偏移
    for m, p in seq[idx:]:
        mae = max(mae, p - entry)
        mfe = max(mfe, entry - p)
        if p >= stop and hit_stop is None:
            hit_stop = (m, stop)
        if p <= tgt1 and hit_t1 is None:
            hit_t1 = (m, tgt1)
        if p <= tgt2 and hit_t2 is None:
            hit_t2 = (m, tgt2)
        if hit_stop:
            break                                  # 止损即结束
    last_m, last_px = seq[-1]
    res["mae_pct"] = mae / entry * 100.0
    res["mfe_pct"] = mfe / entry * 100.0
    res["day_close_px"] = last_px
    res["day_close_t"] = _fmt_min(last_m)

    # 出场口径 1：T1 全平（到 T1 就走；未到则收盘平）
    if hit_t1:
        res["exit1_px"] = tgt1
        res["exit1_t"] = _fmt_min(hit_t1[0])
        res["exit1_reason"] = "到T1全平"
    elif hit_stop:
        res["exit1_px"] = stop
        res["exit1_t"] = _fmt_min(hit_stop[0])
        res["exit1_reason"] = "止损"
    else:
        res["exit1_px"] = last_px
        res["exit1_t"] = _fmt_min(last_m)
        res["exit1_reason"] = "收盘平(睡前必平)"

    # 出场口径 2：T1 平一半，剩仓止损移到保本(entry)，奔 T2
    if hit_t1:
        half_pnl = (entry - tgt1) / entry * 100.0 * 0.5
        if hit_stop and hit_stop[0] <= hit_t1[0]:
            pass                                   # 同根先止损已在上文处理
        # 剩仓：T1 之后止损=entry（保本），之后要么到 T2，要么被保本止损扫
        rem_exit, rem_reason, rem_t = None, None, None
        if hit_t2 and (not hit_stop or hit_t2[0] < hit_stop[0]):
            rem_exit, rem_reason, rem_t = tgt2, "剩仓到T2", _fmt_min(hit_t2[0])
        else:
            # T1 之后是否回到 entry 上方（保本止损）
            for m, p in seq[idx:]:
                if m > hit_t1[0] and p >= entry:
                    rem_exit, rem_reason, rem_t = entry, "剩仓保本止损", _fmt_min(m)
                    break
            if rem_exit is None:
                rem_exit, rem_reason, rem_t = last_px, "剩仓收盘平", _fmt_min(last_m)
        rem_pnl = (entry - rem_exit) / entry * 100.0 * 0.5
        res["exit2_pnl_pct"] = half_pnl + rem_pnl
        res["exit2_reason"] = f"半平T1 + {rem_reason}"
        res["exit2_t"] = rem_t
    elif hit_stop:
        res["exit2_pnl_pct"] = (entry - stop) / entry * 100.0
        res["exit2_reason"] = "止损"
        res["exit2_t"] = _fmt_min(hit_stop[0])
    else:
        res["exit2_pnl_pct"] = (entry - last_px) / entry * 100.0
        res["exit2_reason"] = "收盘平(睡前必平)"
        res["exit2_t"] = _fmt_min(last_m)

    res["pnl1_pct"] = (entry - res["exit1_px"]) / entry * 100.0
    res["hit_t1"] = _fmt_min(hit_t1[0]) if hit_t1 else None
    res["hit_t2"] = _fmt_min(hit_t2[0]) if hit_t2 else None
    res["hit_stop"] = _fmt_min(hit_stop[0]) if hit_stop else None
    res["rr_t1"] = rr_ratio(entry, tgt1, stop)
    res["rr_t2"] = rr_ratio(entry, tgt2, stop)
    return res


def replay_actual(setup, series, session, entry_px):
    """对照：给定实际入场价（如老罗盘前 1055 空 MU），回放后续。"""
    seq = _slice(series, session)
    if not seq:
        return None
    idx = 0
    for i, (m, p) in enumerate(seq):
        if p <= entry_px:
            idx = i
            break
    return _run(seq, idx, entry_px, setup["stop"], setup["t1"], setup["t2"], "T2")


# ─────────────────────────── CLI ───────────────────────────
def main():
    ap = argparse.ArgumentParser(description="美股裸K做空单日回放回测")
    ap.add_argument("--symbols", nargs="*", default=DEFAULT_SYMBOLS)
    ap.add_argument("--session", choices=["all", "regular"], default="all",
                    help="all=含盘前(04:00起) regular=只09:30后")
    ap.add_argument("--stop-atr", type=float, default=STRUCT_STOP_ATR)
    ap.add_argument("--detail", help="打印该标的明细")
    ap.add_argument("--actual", nargs=2, metavar=("SYM", "PRICE"),
                    help="对照实际入场价，如 --actual MU 1055")
    ap.add_argument("--json", action="store_true", help="同时落 json 到 out_us/")
    ap.add_argument("--html", action="store_true", help="渲染 HTML 回测报告到 out_us/")
    ap.add_argument("--daily-compare", action="store_true",
                    help="多日日线对照：单点 rebound vs 入场区，无未来函数")
    ap.add_argument("--stop-compare", action="store_true",
                    help="紧止损对照：1%% 固定风险账户曲线 + 跳空穿越止损")
    ap.add_argument("--intraday-flat", action="store_true",
                    help="不隔夜对照：日线 hold=1 当日收盘平 + 15m 截止平仓")
    ap.add_argument("--cutoff", default="12:30",
                    help="睡觉前平仓的美东时刻，默认 12:30；可再跑 13:00")
    ap.add_argument("--start", default="2026-06-29")
    ap.add_argument("--end", default="2026-12-29")
    ap.add_argument("--replay-mu", action="store_true",
                    help="打印 MU 2026-12-17 至 2026-12-29 逐日入场区回放")
    ap.add_argument("--risk-pct", type=float, default=0.01,
                    help="固定风险账户单笔风险占权益比例（默认 0.01）")
    a = ap.parse_args()
    if a.intraday_flat:
        run_intraday_flat(a)
        return
    if a.stop_compare:
        run_stop_compare(a)
        return
    if a.daily_compare or a.replay_mu:
        run_daily_compare(a)
        return

    pairs = load_reverse_etf()
    rows = []
    for sym in [s.upper() for s in a.symbols]:
        try:
            setup = build_setup(sym, a.stop_atr)
        except Exception as e:
            print(f"[{sym}] setup 失败：{type(e).__name__}: {e}")
            continue
        series = intraday_series(sym)
        if not series:
            print(f"[{sym}] 无当日分钟数据，跳过")
            continue
        res = replay(setup, series, a.session)
        pair = pairs.get(sym, {})
        lev = pair.get("lev") or 2.0
        etf = pair.get("etf") or "?"
        rows.append((sym, setup, res, series, etf, lev))

    print("=" * 78)
    print(f"🩸 美股裸K做空 · 单日回放回测 · 基准日 {datetime.now():%Y-%m-%d} "
          f"（结构位取自 {rows[0][1]['last_date'] if rows else '?'} 收盘，无未来函数）")
    print("=" * 78)

    for sym, setup, res, series, etf, lev in rows:
        print()
        print(f"── {sym} ──")
        print(f"  昨收 {setup['ref']:.2f}({setup['last_date']})  ATR14 {setup['atr']:.2f}  "
              f"MA20 {setup['ma20']:.2f}  RSI14 {setup['rsi14']:.1f}")
        print(f"  结构位：S_broken {setup['s_broken']:.2f}  R1 {setup['r1']:.2f}  "
              f"T1(S1) {setup['t1']:.2f}  T2(S2) {setup['t2']:.2f}  "
              f"止损 {setup['stop']:.2f}  模式 {'已破位' if setup['broken'] else '未破位'}")
        lo = min(p for _m, p in series)
        hi = max(p for _m, p in series)
        print(f"  当日区间 {lo:.2f} ~ {hi:.2f}（{_fmt_min(series[0][0])}~"
              f"{_fmt_min(series[-1][0])} ET，{len(series)}根）  现价 {series[-1][1]:.2f}")
        base = res.get("S_基线开盘空", {}).get("pnl1_pct") if res.get(
            "S_基线开盘空", {}).get("triggered") else None
        for name, r in res.items():
            if not r.get("triggered"):
                print(f"    【{name}】未触发 —— {r.get('note','')}")
                continue
            p1 = r["pnl1_pct"]
            p2 = r["exit2_pnl_pct"]
            print(f"    【{name}】入场 {r['entry']:.2f} @{r['entry_t']}  "
                  f"止损 {r['stop']:.2f}  T1 {r['t1']:.2f}  RR_T1 "
                  f"{r['rr_t1']:.2f}" if r["rr_t1"] else
                  f"    【{name}】入场 {r['entry']:.2f} @{r['entry_t']}  止损 {r['stop']:.2f}  RR 无效")
            print(f"        T1 {'✓'+r['hit_t1'] if r['hit_t1'] else '✗'}  "
                  f"T2 {'✓'+r['hit_t2'] if r['hit_t2'] else '✗'}  "
                  f"止损 {'✓'+r['hit_stop'] if r['hit_stop'] else '✗'}  "
                  f"MAE {r['mae_pct']:+.2f}%  MFE {r['mfe_pct']:+.2f}%")
            print(f"        口径1(T1全平)  {r['exit1_reason']} → 正股 {p1:+.2f}%  "
                  f"{etf}({lev:g}x) {p1 * lev:+.2f}%")
            print(f"        口径2(半平+奔T2) {r['exit2_reason']} → 正股 {p2:+.2f}%  "
                  f"{etf}({lev:g}x) {p2 * lev:+.2f}%")
            verdict = "✅ 浮盈" if (p1 * lev > 0 or p2 * lev > 0) else "❌ 亏损"
            if r["hit_stop"] and not r["hit_t1"]:
                verdict = "❌ 止损出局"
            extra = ""
            if name != "S_基线开盘空" and base is not None:
                d = p1 - base
                extra = (f"  ｜ vs基线 {d:+.2f}% "
                         f"{'（跑赢）' if d > 0.05 else ('（跑输）' if d < -0.05 else '（持平）')}")
            print(f"        判定：{verdict}{extra}")

        if a.detail == sym:
            print("    ── 分钟节点明细 ──")
            marks = []
            for name, r in res.items():
                if r.get("triggered"):
                    marks.append((r["entry_t"], f"{name} 入场 {r['entry']:.2f}"))
                    for k, lbl in (("hit_t1", "T1"), ("hit_t2", "T2"), ("hit_stop", "止损")):
                        if r.get(k):
                            marks.append((r[k], f"{name} {lbl}"))
            for m, p in series[::15]:
                print(f"      {_fmt_min(m)}  {p:.2f}")
            for t, txt in sorted(marks):
                print(f"      ▸ {t}  {txt}")

    if a.actual:
        sym, px = a.actual[0].upper(), float(a.actual[1])
        for s, setup, res, series, etf, lev in rows:
            if s != sym:
                continue
            r = replay_actual(setup, series, a.session, px)
            if not r:
                continue
            print()
            print(f"── 对照：{sym} 实际入场 {px:.2f} ──")
            print(f"  止损 {r['stop']:.2f}  T1 {r['t1']:.2f}  T2 {r['t2']:.2f}")
            print(f"  T1 {'✓'+r['hit_t1'] if r['hit_t1'] else '✗'}  "
                  f"T2 {'✓'+r['hit_t2'] if r['hit_t2'] else '✗'}  "
                  f"止损 {'✓'+r['hit_stop'] if r['hit_stop'] else '✗'}  "
                  f"MAE {r['mae_pct']:+.2f}%  MFE {r['mfe_pct']:+.2f}%")
            print(f"  口径1 {r['exit1_reason']} → 正股 {r['pnl1_pct']:+.2f}%  {etf}({lev:g}x) {r['pnl1_pct']*lev:+.2f}%")
            print(f"  口径2 {r['exit2_reason']} → 正股 {r['exit2_pnl_pct']:+.2f}%  {etf}({lev:g}x) {r['exit2_pnl_pct']*lev:+.2f}%")

    print()
    print("=" * 78)
    print("⚠ 读这份回测前必须知道的三件事")
    print("=" * 78)
    print("  1. **未收盘 = 浮动，不是已实现**。当前美股仍在交易，所有「收盘平」")
    print("     都是按最新分钟价估算，尾盘可能反转。")
    print("  2. **单日 + 板块同向下跌 ≠ 策略有效**。今天存储板块整体走弱，任何")
    print("     做空姿势都赚钱；**必须看「vs 基线」那一列**——跑不赢「开盘无脑空」，")
    print("     说明结构位当天没带来增量信息。")
    print("  3. **分钟序列是单值（Nasdaq /chart 每分钟一个价，非 OHLC）**，触及判定")
    print("     用分钟价近似，误差 <1 分钟波动；同根先判止损（悲观口径）。")

    if a.json:
        payload = {s: {"setup": {k: v for k, v in st.items()},
                       "result": rs, "etf": etf, "lev": lev}
                   for s, st, rs, _ser, etf, lev in rows}
        p = dump_json(payload)
        print(f"\n💾 已落盘 {p}")

    if a.html:
        p = render_html(rows, a)
        print(f"\n📄 已渲染 {p}")


def _h(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def dump_json(payload):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, f"bt_short_{datetime.now():%Y%m%d}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
    return p


def render_html(rows, a):
    """回测结果 → 轻量 HTML 报告（自绘，不复用作战计划模板）。"""
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now()
    base_date = rows[0][1]["last_date"] if rows else "?"
    css = """
    body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
         background:#f7f8fa;color:#1a1a1a;margin:0;padding:28px;line-height:1.6}
    .wrap{max-width:1080px;margin:0 auto}
    h1{font-size:22px;margin:0 0 4px}
    .sub{color:#666;font-size:13px;margin-bottom:22px}
    .card{background:#fff;border:1px solid #e3e6ea;border-radius:10px;
          padding:18px 20px;margin-bottom:18px}
    .sym{font-size:17px;font-weight:700;margin-bottom:10px;border-left:4px solid #c0392b;
         padding-left:10px}
    .meta{font-size:12.5px;color:#555;margin-bottom:12px;
          font-family:Consolas,Menlo,monospace}
    table{width:100%;border-collapse:collapse;font-size:13px}
    th,td{border:1px solid #e3e6ea;padding:7px 9px;text-align:left}
    th{background:#f0f2f5;font-weight:600}
    td.num{text-align:right;font-family:Consolas,Menlo,monospace}
    .win{color:#c0392b;font-weight:600}   /* 涨=红（做空盈利） */
    .lose{color:#1e8449;font-weight:600}  /* 跌=绿 */
    .na{color:#999}
    .note{font-size:12.5px;color:#777;padding:4px 0}
    .warn{background:#fff8e1;border:1px solid #f0d68a;border-radius:8px;
          padding:14px 18px;font-size:13px}
    .warn b{color:#8a6d00}
    """
    parts = [f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>美股裸K做空回测 {stamp:%Y-%m-%d}</title><style>{css}</style></head><body><div class="wrap">
<h1>🩸 美股裸K做空 · 单日回放回测</h1>
<div class="sub">基准日 {stamp:%Y-%m-%d %H:%M}（北京时间） · 结构位取自 {_h(base_date)} 收盘 ·
无未来函数 · 时段 {'含盘前 04:00 起' if a.session == 'all' else '仅 09:30 后'}</div>"""]

    for sym, setup, res, series, etf, lev in rows:
        lo = min(p for _m, p in series)
        hi = max(p for _m, p in series)
        parts.append("<div class='card'>")
        parts.append(f"<div class='sym'>{_h(sym)}　<span style='font-weight:400;font-size:13px;color:#666'>"
                     f"执行腿 {_h(etf)} {lev:g}x</span></div>")
        parts.append(f"<div class='meta'>昨收 {setup['ref']:.2f}　ATR14 {setup['atr']:.2f}　"
                     f"MA20 {setup['ma20']:.2f}　RSI14 {setup['rsi14']:.1f}　"
                     f"模式 {'已破位' if setup['broken'] else '未破位'}<br>"
                     f"结构位 S_broken {setup['s_broken']:.2f}　R1 {setup['r1']:.2f}　"
                     f"T1 {setup['t1']:.2f}　T2 {setup['t2']:.2f}　昨低 {setup['prev_low']:.2f}<br>"
                     f"当日区间 {lo:.2f} ~ {hi:.2f}　现价 {series[-1][1]:.2f}</div>")
        parts.append("<table><tr><th>档位</th><th>入场</th><th>时间</th><th>止损</th>"
                     "<th>T1/T2</th><th>MAE</th><th>MFE</th>"
                     "<th>口径1 正股</th><th>ETF</th><th>vs基线</th><th>判定</th></tr>")
        base = res.get("S_基线开盘空", {}).get("pnl1_pct") if res.get(
            "S_基线开盘空", {}).get("triggered") else None
        for name, r in res.items():
            if not r.get("triggered"):
                parts.append(f"<tr><td>{_h(name)}</td><td colspan='10' class='note'>"
                             f"未触发 —— {_h(r.get('note',''))}</td></tr>")
                continue
            p1 = r["pnl1_pct"]
            e1 = p1 * lev
            cls = "win" if p1 > 0 else ("lose" if p1 < 0 else "na")
            if name == "S_基线开盘空":
                vs, vcls = "基线", "na"
            elif base is None:
                vs, vcls = "—", "na"
            else:
                d = p1 - base
                vs = f"{d:+.2f}%"
                vcls = "win" if d > 0.05 else ("lose" if d < -0.05 else "na")
            verdict = "✅ 浮盈" if p1 > 0 else ("❌ 亏损" if p1 < 0 else "持平")
            if r["hit_stop"] and not r["hit_t1"]:
                verdict = "❌ 止损"
            parts.append(
                f"<tr><td>{_h(name)}</td><td class='num'>{r['entry']:.2f}</td>"
                f"<td class='num'>{_h(r['entry_t'])}</td><td class='num'>{r['stop']:.2f}</td>"
                f"<td class='num'>{'✓' if r['hit_t1'] else '✗'} / {'✓' if r['hit_t2'] else '✗'}</td>"
                f"<td class='num'>{r['mae_pct']:+.2f}%</td>"
                f"<td class='num'>{r['mfe_pct']:+.2f}%</td>"
                f"<td class='num {cls}'>{p1:+.2f}%</td>"
                f"<td class='num {cls}'>{e1:+.2f}%</td>"
                f"<td class='num {vcls}'>{vs}</td><td>{verdict}</td></tr>")
        parts.append("</table></div>")

    parts.append("""<div class="warn"><b>⚠ 读这份回测前必须知道的三件事</b><br>
1. <b>未收盘 = 浮动，不是已实现</b>。美股仍在交易，所有「收盘平」按最新分钟价估算，尾盘可能反转。<br>
2. <b>单日 + 板块同向下跌 ≠ 策略有效</b>。今天存储板块整体走弱，任何做空姿势都赚钱；
<b>必须看「vs 基线」那一列</b>——跑不赢「开盘无脑空」，说明结构位当天没带来增量信息。<br>
3. <b>分钟序列是单值</b>（Nasdaq /chart 每分钟一个价，非 OHLC），触及判定用分钟价近似，
误差 &lt;1 分钟波动；同根先判止损（悲观口径）。</div></div></body></html>""")

    p = os.path.join(OUT_DIR, f"bt_short_{stamp:%Y%m%d}.html")
    with open(p, "w", encoding="utf-8") as f:
        f.write("".join(parts))
    return p


# ─────────────────────── 多日日线对照（单点 vs 入场区） ───────────────────────
DAILY_POOL = ["SNDK", "MU", "SKHY", "SOXX", "AMD", "ANT"]
DAILY_COST = 0.0005
DAILY_HOLD = 3
CACHE_DIR = os.path.join(HERE, "data", "cache")


def _yahoo_bars_1y(sym):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, "us_short_bt_%s_1y.json" % sym.upper())
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        bars = payload.get("bars") or []
        if bars:
            return bars
    bars, _spot = R.bars_from_yahoo(sym, range_="1y")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"symbol": sym.upper(), "bars": bars}, f)
    return bars


def _daily_exit(bars, i, stop, t1, hold=DAILY_HOLD, gap_open=False):
    """日线出场。同日先止损后目标。

    gap_open=False：触及止损按 stop 价成交（旧口径）。
    gap_open=True：持仓隔夜后若次日开盘已越过止损，按开盘价出场，不假装停在 stop。
    目标同理：隔夜跳空低开穿越 T1 时按开盘价平空。
    """
    last = min(len(bars) - 1, i + hold - 1)
    for j in range(i, last + 1):
        b = bars[j]
        if gap_open and j > i:
            o = float(b["o"])
            if o + 1e-12 >= stop:
                return o, j, "stop_gap"
            if o - 1e-12 <= t1:
                return o, j, "t1_gap"
        if b["h"] + 1e-12 >= stop:
            return stop, j, "stop"
        if b["l"] - 1e-12 <= t1:
            return t1, j, "t1"
    return bars[last]["c"], last, "time"


def _summarize_trades(trades):
    n = len(trades)
    if not n:
        return dict(fills=0, win_rate=0.0, avg_rr=0.0, avg_ret=0.0,
                    total_ret=0.0, profit_factor=0.0, max_dd=0.0)
    wins = [t for t in trades if t["ret"] > 0]
    gp = sum(t["ret"] for t in trades if t["ret"] > 0)
    gl = -sum(t["ret"] for t in trades if t["ret"] < 0)
    eq = peak = 0.0
    mdd = 0.0
    for t in trades:
        eq += t["ret"]
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    pf = (gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0)
    return dict(
        fills=n,
        win_rate=len(wins) / n,
        avg_rr=sum((t["rr"] or 0.0) for t in trades) / n,
        avg_ret=sum(t["ret"] for t in trades) / n,
        total_ret=sum(t["ret"] for t in trades),
        profit_factor=pf,
        max_dd=mdd,
    )


def run_daily_mode(bars, start, end, mode="point", k=ZONE_ATR, stop_atr=STRUCT_STOP_ATR,
                  stop_spec=None, gap_open=False, lev=2.0, hold=DAILY_HOLD):
    """无未来函数日线回放。mode=point 用单点 rebound；mode=zone 用入场区保守成交。

    入场区始终按 baseline 0.30×ATR 止损计算，避免改止损时连入场门槛一起漂。
    stop_spec 只改出场止损；None 时保持原 zone_stop / 单点口径。
    """
    trades = []
    busy_until = -1
    for i, b in enumerate(bars):
        d = str(b["d"])[:10]
        if d < start or d > end or i < 21 or i <= busy_until:
            continue
        prior = bars[:i]
        anchor = prior[-1]["c"]
        try:
            pl = plan_levels(prior, anchor, STRUCT_STOP_ATR if stop_spec else stop_atr)
        except Exception:
            continue
        t1 = pl["t1"]
        atr = pl["atr"]
        rebound = pl["rebound"]
        if mode == "point":
            stop = rebound + stop_atr * atr
            rr = rr_ratio(rebound, t1, stop)
            if not short_hang_rr_ok(rr, name="反抽阻力不过空", entry=rebound, t1=t1):
                continue
            fill = point_rebound_fill(b["o"], b["h"], rebound)
            if fill is None:
                continue
        else:
            zlo, zhi = pl.get("zone_low"), pl.get("zone_high")
            if not pl.get("zone_valid") or zlo is None or zhi is None:
                continue
            fill = conservative_zone_fill(b["o"], b["h"], zlo, zhi)
            if fill is None:
                continue
            if stop_spec is None:
                stop = zone_stop(zhi, atr, stop_atr, entry=fill)
            else:
                stop = resolve_stop(stop_spec, fill, zhi, atr)
            if stop is None or not (stop > fill > t1):
                continue
            rr = rr_ratio(fill, t1, stop)
            if not short_hang_rr_ok(rr, name="反抽阻力不过空", entry=fill, t1=t1):
                continue
        exit_px, j, why = _daily_exit(bars, i, stop, t1, hold=hold, gap_open=gap_open)
        ret_gross = (fill - exit_px) / fill
        ret = ret_gross - 2.0 * DAILY_COST
        stop_pct = (stop - fill) / fill if fill else None
        r_mult = (ret / stop_pct) if stop_pct else None
        trades.append({
            "d": d, "fill": fill, "stop": stop, "t1": t1,
            "exit": exit_px, "why": why, "ret": ret, "ret_gross": ret_gross,
            "rr": rr, "atr": atr, "stop_pct": stop_pct, "r": r_mult,
            "etf_stop_pct": (stop_pct * lev) if stop_pct is not None else None,
            "etf_ret": ret_gross * lev - 2.0 * DAILY_COST,
            "lev": lev,
            "exit_d": str(bars[j]["d"])[:10],
            "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"],
            "zone_low": pl.get("zone_low"), "zone_high": pl.get("zone_high"),
            "rebound": rebound, "anchor": anchor,
        })
        busy_until = j
    return trades


def mu_day_replay(bars, start="2026-12-17", end="2026-12-29"):
    rows = []
    for i, b in enumerate(bars):
        d = str(b["d"])[:10]
        if d < start or d > end or i < 21:
            continue
        prior = bars[:i]
        anchor = prior[-1]["c"]
        pl = plan_levels(prior, anchor, STRUCT_STOP_ATR)
        zlo, zhi = pl.get("zone_low"), pl.get("zone_high")
        fill = None
        stop = None
        outcome = "未成交"
        ret = None
        if pl.get("zone_valid") and zlo is not None and zhi is not None:
            fill = conservative_zone_fill(b["o"], b["h"], zlo, zhi)
            if fill is not None:
                stop = zone_stop(zhi, pl["atr"], STRUCT_STOP_ATR, entry=fill)
                rr = rr_ratio(fill, pl["t1"], stop)
                if stop is None or not short_hang_rr_ok(
                        rr, name="反抽阻力不过空", entry=fill, t1=pl["t1"]):
                    fill = None
                    outcome = "触及但可挂口径不足"
                else:
                    exit_px, _j, why = _daily_exit(bars, i, stop, pl["t1"])
                    ret = (fill - exit_px) / fill - 2.0 * DAILY_COST
                    outcome = "%s %.2f 收益 %+.2f%%" % (why, exit_px, ret * 100.0)
        rows.append({
            "d": d, "anchor": anchor, "zone_low": zlo, "zone_high": zhi,
            "zone_valid": bool(pl.get("zone_valid")),
            "stop": stop if stop is not None else (
                (zhi + STRUCT_STOP_ATR * pl["atr"]) if zhi is not None else None),
            "t1": pl["t1"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"],
            "filled": fill is not None, "fill": fill, "outcome": outcome, "ret": ret,
            "rebound": pl["rebound"],
        })
    return rows


def _print_summary(title, stats):
    pf = stats["profit_factor"]
    pf_s = "inf" if pf == float("inf") else "%.3f" % pf
    print("%s  成交 %d  胜率 %.1f%%  平均计划RR %.2f  平均收益 %+.2f%%  "
          "合计收益 %+.2f%%  利润因子 %s  最大回撤 %.2f%%"
          % (title, stats["fills"], stats["win_rate"] * 100.0, stats["avg_rr"],
             stats["avg_ret"] * 100.0, stats["total_ret"] * 100.0, pf_s,
             stats["max_dd"] * 100.0))


def run_daily_compare(a):
    start, end = a.start, a.end
    if a.symbols == DEFAULT_SYMBOLS:
        symbols = list(DAILY_POOL)
    else:
        symbols = [s.upper() for s in (a.symbols or DAILY_POOL)]
    print("=" * 88)
    print("美股反抽空 · 单点 vs 入场区 · %s ~ %s" % (start, end))
    print("口径：昨收锚 / 0.30×ATR 止损 / T1 / 最多 3 日 / 单边 5bp / 同日先止损")
    print("入场区宽度 %.2f×ATR；保守成交=开盘已在区内用开盘价，否则摸到下沿按 zone_low"
          % ZONE_ATR)
    print("=" * 88)
    base_all, zone_all = [], []
    mu_bars = None
    for sym in symbols:
        try:
            bars = _yahoo_bars_1y(sym)
        except Exception as e:
            print("[%s] 取数失败：%s: %s" % (sym, type(e).__name__, e))
            continue
        if sym == "MU":
            mu_bars = bars
        bt = run_daily_mode(bars, start, end, mode="point")
        zt = run_daily_mode(bars, start, end, mode="zone")
        for t in bt:
            t["sym"] = sym
        for t in zt:
            t["sym"] = sym
        base_all.extend(bt)
        zone_all.extend(zt)
        print()
        print("── %s ──" % sym)
        _print_summary("  单点", _summarize_trades(bt))
        _print_summary("  入场区", _summarize_trades(zt))
    base_all.sort(key=lambda t: (t["d"], t.get("sym") or ""))
    zone_all.sort(key=lambda t: (t["d"], t.get("sym") or ""))
    print()
    print("── 观察池合计 ──")
    _print_summary("  单点", _summarize_trades(base_all))
    _print_summary("  入场区", _summarize_trades(zone_all))
    if a.replay_mu or "MU" in symbols:
        print()
        print("── MU 逐日回放 2026-12-17 ~ 2026-12-29 ──")
        bars = mu_bars or _yahoo_bars_1y("MU")
        print("日期        昨收    区下沿   区上沿    止损     T1     开     高     低     收   成交  成交价  结果")
        def px(v):
            return "   —  " if v is None else "%7.2f" % v
        for r in mu_day_replay(bars):
            print("%s %s %s %s %s %s %s %s %s %s  %s  %s  %s"
                  % (r["d"], px(r["anchor"]), px(r["zone_low"]), px(r["zone_high"]),
                     px(r["stop"]), px(r["t1"]), px(r["o"]), px(r["h"]),
                     px(r["l"]), px(r["c"]),
                     "是" if r["filled"] else "否",
                     px(r["fill"]), r["outcome"]))


# ─────────────── 紧止损对照 + 1% 固定风险账户曲线 ───────────────
RISK_PCT_DEFAULT = 0.01
START_EQUITY = 100000.0
TINY_STRUCT_BUF = 0.0002  # 0.02%，钉在结构上沿外侧
STOP_VARIANTS = (
    {"id": "baseline_030", "label": "baseline zone_high+0.30ATR",
     "kind": "baseline", "atr": 0.30, "noise_floor": True},
    {"id": "luk_struct_000", "label": "Luk struct zone_high+0.02%",
     "kind": "struct", "atr": 0.00, "pct_buf": TINY_STRUCT_BUF, "noise_floor": False},
    {"id": "luk_struct_005", "label": "Luk struct zone_high+0.05ATR",
     "kind": "struct", "atr": 0.05, "noise_floor": False},
    {"id": "luk_struct_010", "label": "Luk struct zone_high+0.10ATR",
     "kind": "struct", "atr": 0.10, "noise_floor": False},
    {"id": "luk_struct_015", "label": "Luk struct zone_high+0.15ATR",
     "kind": "struct", "atr": 0.15, "noise_floor": False},
    {"id": "luk_entry_010", "label": "Luk entry fill+0.10ATR",
     "kind": "entry", "atr": 0.10, "noise_floor": False},
    {"id": "luk_entry_015", "label": "Luk entry fill+0.15ATR",
     "kind": "entry", "atr": 0.15, "noise_floor": False},
    {"id": "luk_entry_020", "label": "Luk entry fill+0.20ATR",
     "kind": "entry", "atr": 0.20, "noise_floor": False},
    {"id": "fixed_1pct", "label": "fixed 1.0% underlying",
     "kind": "pct", "pct": 0.010, "noise_floor": False},
    {"id": "fixed_15pct", "label": "fixed 1.5% underlying",
     "kind": "pct", "pct": 0.015, "noise_floor": False},
    {"id": "fixed_2pct", "label": "fixed 2.0% underlying",
     "kind": "pct", "pct": 0.020, "noise_floor": False},
)


def resolve_stop(spec, fill, zone_high, atr):
    """按对照档计算止损。Luk 档绕过 0.25×ATR 噪声下限，否则紧止损测不到。"""
    if spec is None or fill is None:
        return None
    kind = spec.get("kind")
    fill = float(fill)
    if kind == "baseline":
        return zone_stop(zone_high, atr, spec.get("atr", STRUCT_STOP_ATR), entry=fill)
    if kind == "struct":
        if zone_high is None or atr is None:
            return None
        buf = float(spec.get("atr") or 0.0) * float(atr)
        pct_buf = float(spec.get("pct_buf") or 0.0) * float(zone_high)
        st = float(zone_high) + max(buf, pct_buf)
        if spec.get("noise_floor"):
            st = max(st, fill + NOISE_ATR * float(atr))
        return st
    if kind == "entry":
        if atr is None:
            return None
        return fill + float(spec["atr"]) * float(atr)
    if kind == "pct":
        return fill * (1.0 + float(spec["pct"]))
    raise ValueError("unknown stop kind: %s" % kind)


def _lev_map():
    pairs = load_reverse_etf()
    out = {}
    for sym in DAILY_POOL:
        out[sym] = float((pairs.get(sym) or {}).get("lev") or 2.0)
    return out


def _trade_r(trade):
    r = trade.get("r")
    if r is not None:
        return r
    fill, stop, ret = trade.get("fill"), trade.get("stop"), trade.get("ret")
    if None in (fill, stop, ret) or fill <= 0 or stop <= fill:
        return None
    return ret / ((stop - fill) / fill)


def summarize_stop_trades(trades):
    """成交统计：胜率、R、利润因子、止损宽度、最大单笔亏损、连亏。"""
    n = len(trades)
    empty = dict(
        fills=0, win_rate=0.0, avg_r=0.0, total_r=0.0, profit_factor=0.0,
        avg_stop_pct=0.0, avg_etf_stop_pct=0.0, max_loss_r=0.0,
        max_loss_etf_pct=0.0, worst_lose_streak=0, raw_max_dd=0.0,
        gap_stops=0,
    )
    if not n:
        return empty
    rs = [_trade_r(t) or 0.0 for t in trades]
    wins = [t for t in trades if t["ret"] > 0]
    gp = sum(t["ret"] for t in trades if t["ret"] > 0)
    gl = -sum(t["ret"] for t in trades if t["ret"] < 0)
    pf = (gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0)
    eq = peak = 0.0
    mdd = 0.0
    streak = worst = 0
    max_loss_r = 0.0
    max_loss_etf = 0.0
    for t, r in zip(trades, rs):
        eq += t["ret"]
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
        if t["ret"] < 0:
            streak += 1
            worst = max(worst, streak)
        else:
            streak = 0
        max_loss_r = min(max_loss_r, r)
        etf_ret = t.get("etf_ret")
        if etf_ret is None:
            lev = float(t.get("lev") or 2.0)
            etf_ret = t.get("ret_gross", t["ret"]) * lev - 2.0 * DAILY_COST
        max_loss_etf = min(max_loss_etf, etf_ret)
    stop_pcts = [t["stop_pct"] for t in trades if t.get("stop_pct")]
    etf_stops = [t["etf_stop_pct"] for t in trades if t.get("etf_stop_pct")]
    return dict(
        fills=n,
        win_rate=len(wins) / n,
        avg_r=sum(rs) / n,
        total_r=sum(rs),
        profit_factor=pf,
        avg_stop_pct=(sum(stop_pcts) / len(stop_pcts)) if stop_pcts else 0.0,
        avg_etf_stop_pct=(sum(etf_stops) / len(etf_stops)) if etf_stops else 0.0,
        max_loss_r=max_loss_r,
        max_loss_etf_pct=max_loss_etf,
        worst_lose_streak=worst,
        raw_max_dd=mdd,
        gap_stops=sum(1 for t in trades if t.get("why") == "stop_gap"),
    )


def simulate_fixed_risk_account(trades, risk_pct=RISK_PCT_DEFAULT,
                                start_equity=START_EQUITY, capital_mode="etf",
                                lev_of=None):
    """按时间顺序走 1% 固定风险账户。

    单笔风险预算 = 当前权益 × risk_pct。
    underlying：名义本金 = min(可用现金, 预算 / 正股止损%)。
    etf：反向 ETF 占用资金 = 正股名义 / lev，上限 100% 现金；
         盈亏按 ETF 近似收益 lev×正股涨跌 − 双边成本。
    隔夜跳空穿越止损时，实际亏损可以超过 1R。
    同日先平掉 exit_d < 当日 的仓，再开新仓；当日平仓的资金当日不回流。
    """
    lev_of = lev_of or {}
    ordered = sorted(trades, key=lambda t: (t["d"], t.get("sym") or "", t.get("exit_d") or ""))
    equity = float(start_equity)
    peak = equity
    max_dd = 0.0
    cash_locked = 0.0
    open_pos = []
    curve = [{"d": None, "equity": equity, "event": "start"}]
    skipped_cash = 0

    def _mark(dd_equity):
        nonlocal peak, max_dd
        peak = max(peak, dd_equity)
        if peak > 0:
            max_dd = min(max_dd, dd_equity / peak - 1.0)

    def _close_due(asof, inclusive):
        nonlocal equity, cash_locked, open_pos
        remain = []
        for pos in open_pos:
            due = pos["exit_d"] < asof or (inclusive and pos["exit_d"] == asof)
            if not due:
                remain.append(pos)
                continue
            equity += pos["pnl"]
            cash_locked -= pos["capital"]
            _mark(equity)
            curve.append({
                "d": pos["exit_d"], "equity": equity, "event": "exit",
                "sym": pos["sym"], "pnl": pos["pnl"], "r": pos["r"],
            })
        open_pos = remain
        if cash_locked < 0:
            cash_locked = 0.0

    dates = sorted({t["d"] for t in ordered} | {t["exit_d"] for t in ordered})
    by_entry = {}
    for t in ordered:
        by_entry.setdefault(t["d"], []).append(t)

    for d in dates:
        _close_due(d, inclusive=False)
        for t in by_entry.get(d, []):
            stop_pct = t.get("stop_pct")
            if not stop_pct or stop_pct <= 0 or equity <= 0:
                skipped_cash += 1
                continue
            lev = float(t.get("lev") or lev_of.get(t.get("sym"), 2.0) or 2.0)
            budget = equity * float(risk_pct)
            free = max(0.0, equity - cash_locked)
            if capital_mode == "underlying":
                notional = budget / stop_pct
                capital = min(free, notional, equity)
                if capital <= 0:
                    skipped_cash += 1
                    continue
                pnl = capital * t["ret"]
            else:
                etf_stop = stop_pct * lev
                capital = budget / etf_stop
                capital = min(free, capital, equity)
                if capital <= 0:
                    skipped_cash += 1
                    continue
                etf_ret = t.get("etf_ret")
                if etf_ret is None:
                    etf_ret = t.get("ret_gross", t["ret"]) * lev - 2.0 * DAILY_COST
                pnl = capital * etf_ret
            cash_locked += capital
            open_pos.append({
                "sym": t.get("sym"), "exit_d": t["exit_d"], "capital": capital,
                "pnl": pnl, "r": _trade_r(t),
            })
        _close_due(d, inclusive=True)

    if open_pos:
        last_d = dates[-1] if dates else None
        _close_due(last_d or "9999-99-99", inclusive=True)

    total_ret = (equity / start_equity - 1.0) if start_equity else 0.0
    return dict(
        start_equity=start_equity,
        end_equity=equity,
        total_return=total_ret,
        max_drawdown=max_dd,
        n_trades=len(ordered),
        skipped_cash=skipped_cash,
        curve=curve,
        capital_mode=capital_mode,
        risk_pct=risk_pct,
    )


def _yahoo_bars_15m(sym):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, "us_short_bt_%s_15m.json" % sym.upper())
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        bars = payload.get("bars") or []
        if bars:
            return bars
    bars, _spot, _meta = R.bars_from_yahoo_min(sym, interval="15m", range_="60d")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"symbol": sym.upper(), "bars": bars}, f)
    return bars


def _group_15m_by_day(bars_15m):
    grouped = {}
    for b in normalize_15m_to_et(bars_15m):
        day = str(b.get("d") or "")[:10]
        if not day:
            continue
        grouped.setdefault(day, []).append(b)
    for day in grouped:
        grouped[day].sort(key=lambda x: str(x.get("d") or ""))
    return grouped


ET_TZ = ZoneInfo("America/New_York")
SH_TZ = ZoneInfo("Asia/Shanghai")
INTRADAY_HOLD = 1
SLEEP_CUTOFFS = ("12:30", "13:00")
CLOSE_CUTOFF = "16:00"
INTRADAY_STOP_IDS = (
    "baseline_030", "luk_struct_000", "luk_struct_005", "luk_struct_010",
    "luk_entry_010", "luk_entry_015", "fixed_1pct", "fixed_15pct",
)
M15_ZONE_IDS = (
    "baseline_030", "luk_struct_000", "luk_entry_010", "fixed_1pct",
)


def parse_hhmm(txt):
    hh, mm = str(txt).split(":")
    return int(hh), int(mm)


def infer_stamp_tz(bars_15m):
    """根据各日第一根 15m 的时刻判断缓存时区。"""
    firsts = {}
    for b in bars_15m or []:
        raw = str(b.get("d") or "")
        day, tm = raw[:10], raw[11:16]
        if not day or not tm:
            continue
        if day not in firsts or tm < firsts[day]:
            firsts[day] = tm
    if not firsts:
        return timezone.utc
    counts = {}
    for tm in firsts.values():
        counts[tm] = counts.get(tm, 0) + 1
    common = max(counts, key=counts.get)
    if common.startswith("09:3") or common.startswith("9:3"):
        return ET_TZ
    if common[:2] in ("21", "22"):
        return SH_TZ
    return timezone.utc


def bar_et_datetime(bar, stamp_tz=None):
    """把 15m 时间戳换成美东。"""
    raw = str(bar.get("d") or "")
    dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    tz = stamp_tz or timezone.utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(ET_TZ)


def normalize_15m_to_et(bars_15m):
    tz = infer_stamp_tz(bars_15m)
    out = []
    for b in bars_15m or []:
        nb = dict(b)
        et = bar_et_datetime(b, tz)
        nb["d"] = et.strftime("%Y-%m-%d %H:%M")
        out.append(nb)
    return out


def bar_end_et(bar):
    raw = str(bar.get("d") or "")
    dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=ET_TZ) + timedelta(minutes=15)


def bars_before_cutoff(sess, cutoff_et):
    """只保留结束时刻 <= cutoff 的 bar。12:30 截止用 12:15 那根的收盘价。"""
    hh, mm = parse_hhmm(cutoff_et)
    cutoff_mins = hh * 60 + mm
    out = []
    for bar in sess or []:
        end = bar_end_et(bar)
        if end.hour * 60 + end.minute <= cutoff_mins:
            out.append(bar)
    return out


def _exit_15m_same_day(sess, entry_k, stop, t1):
    """入场后只在当日截止前的 15m 上走；同根先止损。未触发则截止收盘平。"""
    for bar in sess[entry_k:]:
        if float(bar["h"]) + 1e-12 >= stop:
            return stop, "stop"
        if float(bar["l"]) - 1e-12 <= t1:
            return t1, "t1"
    return float(sess[-1]["c"]), "cutoff_flat"


def _try_zone_fill_bar(bar, zone_low, zone_high, first_bar):
    o, h = float(bar["o"]), float(bar["h"])
    if first_bar and o > float(zone_high) + 1e-12:
        return None, True
    fill = conservative_zone_fill(o, h, zone_low, zone_high)
    return fill, False


def run_15m_zone_mode(daily_bars, bars_15m, start, end, stop_spec, lev=2.0,
                      cutoff_et=CLOSE_CUTOFF):
    """15m 入场区成交，不隔夜。截止后不开新仓，未平则按截止 bar 收盘平。"""
    grouped = _group_15m_by_day(bars_15m)
    trades = []
    busy_until = -1
    for i, b in enumerate(daily_bars):
        d = str(b["d"])[:10]
        if d < start or d > end or i < 21 or i <= busy_until:
            continue
        sess = bars_before_cutoff(grouped.get(d) or [], cutoff_et)
        if not sess:
            continue
        prior = daily_bars[:i]
        try:
            pl = plan_levels(prior, prior[-1]["c"], STRUCT_STOP_ATR)
        except Exception:
            continue
        zlo, zhi, t1, atr = pl.get("zone_low"), pl.get("zone_high"), pl["t1"], pl["atr"]
        if not pl.get("zone_valid") or zlo is None or zhi is None:
            continue
        fill = stop = None
        entry_k = None
        skipped_gap = False
        for k, bar in enumerate(sess):
            cand, gap = _try_zone_fill_bar(bar, zlo, zhi, first_bar=(k == 0))
            if gap:
                skipped_gap = True
                break
            if cand is None:
                continue
            st = resolve_stop(stop_spec, cand, zhi, atr)
            if st is None or not (st > cand > t1):
                continue
            rr = rr_ratio(cand, t1, st)
            if not short_hang_rr_ok(rr, name="反抽阻力不过空", entry=cand, t1=t1):
                continue
            fill, stop, entry_k = cand, st, k
            break
        if skipped_gap or fill is None:
            continue
        exit_px, why = _exit_15m_same_day(sess, entry_k, stop, t1)
        ret_gross = (fill - exit_px) / fill
        ret = ret_gross - 2.0 * DAILY_COST
        stop_pct = (stop - fill) / fill
        trades.append({
            "d": d, "fill": fill, "stop": stop, "t1": t1,
            "exit": exit_px, "why": why, "ret": ret, "ret_gross": ret_gross,
            "rr": rr_ratio(fill, t1, stop), "atr": atr, "stop_pct": stop_pct,
            "r": ret / stop_pct, "etf_stop_pct": stop_pct * lev,
            "etf_ret": ret_gross * lev - 2.0 * DAILY_COST, "lev": lev,
            "exit_d": d, "zone_low": zlo, "zone_high": zhi,
            "rebound": pl["rebound"],
        })
        busy_until = i
    return trades


def _is_reject_bar(bar):
    """15m 拒绝：收阴，或收盘低于开盘方向上的冲高失败。"""
    o, h, c = float(bar["o"]), float(bar["h"]), float(bar["c"])
    if c < o - 1e-12:
        return True
    rng = h - float(bar["l"])
    if rng <= 0:
        return False
    return (h - c) / rng >= 0.5 and c <= o + 1e-12


def run_15m_reject_mode(daily_bars, bars_15m, start, end, lev=2.0, gap_open=True,
                       cutoff_et=None, hold=DAILY_HOLD):
    """入场区触及后，等 15m 拒绝K，止损=该K最高价×1.001。

    cutoff_et 给定时：截止后不再开仓，未平仓按截止 bar 收盘平，且不隔夜。
    """
    grouped = _group_15m_by_day(bars_15m)
    trades = []
    busy_until = -1
    same_day = cutoff_et is not None or hold <= 1
    for i, b in enumerate(daily_bars):
        d = str(b["d"])[:10]
        if d < start or d > end or i < 21 or i <= busy_until:
            continue
        sess = grouped.get(d) or []
        if cutoff_et:
            sess = bars_before_cutoff(sess, cutoff_et)
        if not sess:
            continue
        prior = daily_bars[:i]
        try:
            pl = plan_levels(prior, prior[-1]["c"], STRUCT_STOP_ATR)
        except Exception:
            continue
        zlo, zhi, t1, atr = pl.get("zone_low"), pl.get("zone_high"), pl["t1"], pl["atr"]
        if not pl.get("zone_valid") or zlo is None or zhi is None:
            continue
        entered = False
        fill = stop = None
        entry_k = None
        for k, bar in enumerate(sess):
            hi, lo, cl = float(bar["h"]), float(bar["l"]), float(bar["c"])
            if hi + 1e-12 >= zlo and lo - 1e-12 <= zhi:
                entered = True
            if not entered or not _is_reject_bar(bar):
                continue
            if cl > zhi + 1e-12:
                continue
            cand = cl if zlo - 1e-12 <= cl <= zhi + 1e-12 else None
            if cand is None and hi + 1e-12 >= zlo:
                cand = min(zhi, max(zlo, cl))
            if cand is None or not (t1 < cand <= zhi + 1e-12):
                continue
            st = float(bar["h"]) * 1.001
            if not (st > cand > t1):
                continue
            rr = rr_ratio(cand, t1, st)
            if not short_hang_rr_ok(rr, name="反抽阻力不过空", entry=cand, t1=t1):
                continue
            fill, stop, entry_k = cand, st, k
            break
        if fill is None:
            continue
        if same_day:
            exit_px, why = _exit_15m_same_day(sess, entry_k, stop, t1)
            exit_j = i
        else:
            exit_px, exit_j, why = _exit_after_15m(
                daily_bars, grouped, i, entry_k, stop, t1, gap_open=gap_open,
                hold=hold)
        ret_gross = (fill - exit_px) / fill
        ret = ret_gross - 2.0 * DAILY_COST
        stop_pct = (stop - fill) / fill
        trades.append({
            "d": d, "fill": fill, "stop": stop, "t1": t1,
            "exit": exit_px, "why": why, "ret": ret, "ret_gross": ret_gross,
            "rr": rr_ratio(fill, t1, stop), "atr": atr, "stop_pct": stop_pct,
            "r": ret / stop_pct, "etf_stop_pct": stop_pct * lev,
            "etf_ret": ret_gross * lev - 2.0 * DAILY_COST, "lev": lev,
            "exit_d": str(daily_bars[exit_j]["d"])[:10],
            "zone_low": zlo, "zone_high": zhi, "rebound": pl["rebound"],
        })
        busy_until = exit_j
    return trades


def _exit_after_15m(daily_bars, grouped, day_i, entry_k, stop, t1, gap_open=True,
                    hold=DAILY_HOLD):
    last = min(len(daily_bars) - 1, day_i + hold - 1)
    entry_day = str(daily_bars[day_i]["d"])[:10]
    sess = grouped.get(entry_day) or []
    for bar in sess[entry_k:]:
        if float(bar["h"]) + 1e-12 >= stop:
            return stop, day_i, "stop"
        if float(bar["l"]) - 1e-12 <= t1:
            return t1, day_i, "t1"
    for j in range(day_i + 1, last + 1):
        day = str(daily_bars[j]["d"])[:10]
        bars = grouped.get(day) or []
        if bars:
            o = float(bars[0]["o"])
            if gap_open and o + 1e-12 >= stop:
                return o, j, "stop_gap"
            if gap_open and o - 1e-12 <= t1:
                return o, j, "t1_gap"
            for bar in bars:
                if float(bar["h"]) + 1e-12 >= stop:
                    return stop, j, "stop"
                if float(bar["l"]) - 1e-12 <= t1:
                    return t1, j, "t1"
        else:
            px, jj, why = _daily_exit(daily_bars, j, stop, t1, hold=1, gap_open=gap_open)
            return px, jj, why
    return daily_bars[last]["c"], last, "time"


def _fmt_pf(pf):
    return "inf" if pf == float("inf") else "%.3f" % pf


def _print_variant_block(label, stats, acct_etf, acct_und, per_sym):
    print("%s" % label)
    print("  成交 %d  胜率 %.1f%%  平均R %+.3f  合计R %+.2f  利润因子 %s  跳空止损 %d"
          % (stats["fills"], stats["win_rate"] * 100.0, stats["avg_r"],
             stats["total_r"], _fmt_pf(stats["profit_factor"]), stats["gap_stops"]))
    print("  平均止损 正股 %.2f%% / 杠杆ETF %.2f%%  最大单笔 %.2fR / ETF %+.2f%%  最长连亏 %d"
          % (stats["avg_stop_pct"] * 100.0, stats["avg_etf_stop_pct"] * 100.0,
             stats["max_loss_r"], stats["max_loss_etf_pct"] * 100.0,
             stats["worst_lose_streak"]))
    print("  1%%风险账户(ETF资金) 收益 %+.2f%%  最大回撤 %.2f%%"
          % (acct_etf["total_return"] * 100.0, acct_etf["max_drawdown"] * 100.0))
    print("  1%%风险账户(正股名义上限) 收益 %+.2f%%  最大回撤 %.2f%%"
          % (acct_und["total_return"] * 100.0, acct_und["max_drawdown"] * 100.0))
    if per_sym:
        bits = []
        for sym, row in per_sym:
            bits.append("%s %+0.2f%%/%0.2f%% n=%d"
                        % (sym, row["total_return"] * 100.0,
                           row["max_drawdown"] * 100.0, row["n_trades"]))
        print("  分标的 ETF账户 收益/回撤: " + "  ".join(bits))


def _collect_zone_trades(bars_by_sym, start, end, spec, gap_open, lev_of,
                         hold=DAILY_HOLD):
    trades = []
    for sym, bars in bars_by_sym.items():
        zt = run_daily_mode(
            bars, start, end, mode="zone", stop_spec=spec, gap_open=gap_open,
            lev=lev_of.get(sym, 2.0), hold=hold)
        for t in zt:
            t["sym"] = sym
        trades.extend(zt)
    trades.sort(key=lambda t: (t["d"], t.get("sym") or ""))
    return trades


def run_stop_compare(a):
    start, end = a.start, a.end
    risk_pct = float(getattr(a, "risk_pct", RISK_PCT_DEFAULT) or RISK_PCT_DEFAULT)
    if a.symbols == DEFAULT_SYMBOLS:
        symbols = list(DAILY_POOL)
    else:
        symbols = [s.upper() for s in (a.symbols or DAILY_POOL)]
    lev_of = _lev_map()
    print("=" * 96)
    print("美股反抽空 · 紧止损 vs 0.30×ATR · %s ~ %s" % (start, end))
    print("口径：昨收锚 / 入场区冻结 baseline / T1 / 最多 3 日 / 单边 5bp / 同日先止损")
    print("账户：单笔风险 %.2f%% 权益；ETF 资金=正股名义/杠杆，现金上限 100%%"
          % (risk_pct * 100.0))
    print("出场并列：exact-stop（触及按 stop） vs gap-open（隔夜跳空按开盘）")
    print("=" * 96)

    bars_by_sym = {}
    for sym in symbols:
        try:
            bars_by_sym[sym] = _yahoo_bars_1y(sym)
        except Exception as e:
            print("[%s] 日线取数失败：%s: %s" % (sym, type(e).__name__, e))
    if not bars_by_sym:
        print("无日线，停止。")
        return

    report = {"start": start, "end": end, "risk_pct": risk_pct, "variants": []}
    best = None
    for gap_open, gap_name in ((False, "exact-stop"), (True, "gap-open")):
        print()
        print("════ 出场口径 %s ════" % gap_name)
        for spec in STOP_VARIANTS:
            trades = _collect_zone_trades(
                bars_by_sym, start, end, spec, gap_open, lev_of)
            stats = summarize_stop_trades(trades)
            acct_etf = simulate_fixed_risk_account(
                trades, risk_pct=risk_pct, capital_mode="etf", lev_of=lev_of)
            acct_und = simulate_fixed_risk_account(
                trades, risk_pct=risk_pct, capital_mode="underlying", lev_of=lev_of)
            per_sym = []
            for sym in symbols:
                sub = [t for t in trades if t.get("sym") == sym]
                per_sym.append((sym, simulate_fixed_risk_account(
                    sub, risk_pct=risk_pct, capital_mode="etf", lev_of=lev_of)))
            print()
            _print_variant_block(
                "── %s · %s ──" % (spec["label"], gap_name),
                stats, acct_etf, acct_und, per_sym)
            row = {
                "id": spec["id"], "label": spec["label"], "gap": gap_name,
                "stats": stats,
                "acct_etf": {k: v for k, v in acct_etf.items() if k != "curve"},
                "acct_und": {k: v for k, v in acct_und.items() if k != "curve"},
            }
            report["variants"].append(row)
            if gap_open:
                score = (
                    acct_etf["total_return"] / max(1e-9, abs(acct_etf["max_drawdown"]) or 1e-9),
                    acct_etf["total_return"],
                    acct_etf["max_drawdown"],
                )
                if best is None or score > best[0]:
                    best = (score, spec, stats, acct_etf)

    print()
    print("════ 15m 拒绝高点止损 ════")
    m15_starts = []
    m15_ends = []
    m15_trades_exact = []
    m15_trades_gap = []
    for sym, bars in bars_by_sym.items():
        try:
            m15 = _yahoo_bars_15m(sym)
        except Exception as e:
            print("[%s] 15m 取数失败：%s: %s" % (sym, type(e).__name__, e))
            continue
        if not m15:
            print("[%s] 15m 为空" % sym)
            continue
        m15_starts.append(str(m15[0]["d"])[:10])
        m15_ends.append(str(m15[-1]["d"])[:10])
        w0 = max(start, str(m15[0]["d"])[:10])
        w1 = min(end, str(m15[-1]["d"])[:10])
        print("  %s 15m 可用 %s ~ %s  (%d 根)"
              % (sym, str(m15[0]["d"]), str(m15[-1]["d"]), len(m15)))
        for gap_open, bucket in ((False, m15_trades_exact), (True, m15_trades_gap)):
            zt = run_15m_reject_mode(
                bars, m15, w0, w1, lev=lev_of.get(sym, 2.0), gap_open=gap_open)
            for t in zt:
                t["sym"] = sym
            bucket.extend(zt)
    if m15_starts:
        w0_m15, w1_m15 = min(m15_starts), max(m15_ends)
        print("15m 覆盖区间（各标的交集外沿）：%s ~ %s" % (w0_m15, w1_m15))
        print("Yahoo 15m 通常只给近 60 日，不能覆盖 2026-06-29 起的全日线窗口。")
        print("同窗口日线 baseline（gap-open）对照：")
        base_same = _collect_zone_trades(
            bars_by_sym, w0_m15, w1_m15, STOP_VARIANTS[0], True, lev_of)
        st_same = summarize_stop_trades(base_same)
        ac_same = simulate_fixed_risk_account(
            base_same, risk_pct=risk_pct, capital_mode="etf", lev_of=lev_of)
        print("  成交 %d  胜率 %.1f%%  平均R %+.3f  利润因子 %s  "
              "1%%ETF账户 %+.2f%%  回撤 %.2f%%"
              % (st_same["fills"], st_same["win_rate"] * 100.0, st_same["avg_r"],
                 _fmt_pf(st_same["profit_factor"]),
                 ac_same["total_return"] * 100.0, ac_same["max_drawdown"] * 100.0))
        report["baseline_same_15m_window"] = {
            "start": w0_m15, "end": w1_m15, "stats": st_same,
            "acct_etf": {k: v for k, v in ac_same.items() if k != "curve"},
        }
    else:
        print("15m 数据不可用，本档跳过。")
    for gap_name, bucket in (("exact-stop", m15_trades_exact), ("gap-open", m15_trades_gap)):
        bucket.sort(key=lambda t: (t["d"], t.get("sym") or ""))
        stats = summarize_stop_trades(bucket)
        acct_etf = simulate_fixed_risk_account(
            bucket, risk_pct=risk_pct, capital_mode="etf", lev_of=lev_of)
        acct_und = simulate_fixed_risk_account(
            bucket, risk_pct=risk_pct, capital_mode="underlying", lev_of=lev_of)
        print()
        _print_variant_block("── 15m rejection high+0.1%% · %s ──" % gap_name,
                             stats, acct_etf, acct_und, [])
        report["variants"].append({
            "id": "m15_reject", "label": "15m rejection high+0.1%", "gap": gap_name,
            "stats": stats,
            "acct_etf": {k: v for k, v in acct_etf.items() if k != "curve"},
            "acct_und": {k: v for k, v in acct_und.items() if k != "curve"},
            "range": [min(m15_starts), max(m15_ends)] if m15_starts else None,
        })

    mu_bars = bars_by_sym.get("MU")
    if mu_bars:
        print()
        print("── MU 逐日回放 2026-12-17 ~ 2026-12-29 ──")
        print("baseline 0.30ATR vs gap-open 下 Calmar 最高档（收益/回撤；未必回撤更小）")
        best_spec = best[1] if best else STOP_VARIANTS[0]
        print("Calmar 最高档：%s" % best_spec["label"])
        _print_mu_replay_pair(mu_bars, best_spec)

    os.makedirs(CACHE_DIR, exist_ok=True)
    outp = os.path.join(CACHE_DIR, "us_short_stop_compare_%s_%s.json" % (start, end))
    with open(outp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    print()
    print("对照结果已写入 %s" % outp)
    print("gates/us_short.py 默认 STRUCT_STOP_ATR 本次不自动改；是否改默认看 gap-open 风险调整结果。")


def _print_mu_replay_pair(bars, best_spec):
    def px(v):
        return "   —  " if v is None else "%7.2f" % v

    print("日期        口径            区下沿   区上沿    止损     T1     开     高     低     收   成交  成交价  结果")
    start, end = "2026-12-17", "2026-12-29"
    for spec, tag in ((STOP_VARIANTS[0], "baseline"), (best_spec, "best")):
        trades = run_daily_mode(
            bars, start, end, mode="zone", stop_spec=spec, gap_open=True, lev=2.0)
        by_d = {t["d"]: t for t in trades}
        for i, b in enumerate(bars):
            d = str(b["d"])[:10]
            if d < start or d > end or i < 21:
                continue
            prior = bars[:i]
            pl = plan_levels(prior, prior[-1]["c"], STRUCT_STOP_ATR)
            t = by_d.get(d)
            stop = t["stop"] if t else resolve_stop(
                spec, pl.get("zone_high") or 0.0, pl.get("zone_high"), pl["atr"])
            outcome = "未成交"
            fill = None
            if t:
                fill = t["fill"]
                outcome = "%s %.2f 收益 %+.2f%% R %+.2f" % (
                    t["why"], t["exit"], t["ret"] * 100.0, t.get("r") or 0.0)
            elif pl.get("zone_valid"):
                fill_try = conservative_zone_fill(
                    b["o"], b["h"], pl.get("zone_low"), pl.get("zone_high"))
                if fill_try is not None:
                    outcome = "触及但可挂口径不足"
            print("%s %-14s %s %s %s %s %s %s %s %s  %s  %s  %s"
                  % (d, tag, px(pl.get("zone_low")), px(pl.get("zone_high")),
                     px(stop), px(pl["t1"]), px(b["o"]), px(b["h"]),
                     px(b["l"]), px(b["c"]),
                     "是" if t else "否", px(fill), outcome))


def _spec_by_id(sid):
    for spec in STOP_VARIANTS:
        if spec["id"] == sid:
            return spec
    raise KeyError(sid)


def _print_flat_row(label, stats, acct):
    print("%s" % label)
    print("  成交 %d  胜率 %.1f%%  平均R %+.3f  利润因子 %s"
          % (stats["fills"], stats["win_rate"] * 100.0, stats["avg_r"],
             _fmt_pf(stats["profit_factor"])))
    print("  1%%ETF账户 收益 %+.2f%%  回撤 %.2f%%  最大单笔 %.2fR / ETF %+.2f%%  最长连亏 %d"
          % (acct["total_return"] * 100.0, acct["max_drawdown"] * 100.0,
             stats["max_loss_r"], stats["max_loss_etf_pct"] * 100.0,
             stats["worst_lose_streak"]))


def _eval_trades(trades, risk_pct, lev_of):
    stats = summarize_stop_trades(trades)
    acct = simulate_fixed_risk_account(
        trades, risk_pct=risk_pct, capital_mode="etf", lev_of=lev_of)
    return stats, acct


def run_intraday_flat(a):
    start, end = a.start, a.end
    risk_pct = float(getattr(a, "risk_pct", RISK_PCT_DEFAULT) or RISK_PCT_DEFAULT)
    if a.symbols == DEFAULT_SYMBOLS:
        symbols = list(DAILY_POOL)
    else:
        symbols = [s.upper() for s in (a.symbols or DAILY_POOL)]
    lev_of = _lev_map()
    print("=" * 96)
    print("美股反抽空 · 不隔夜对照 · %s ~ %s" % (start, end))
    print("规则：睡觉前平 / 当日收盘平；零隔夜跳空。同日先止损后 T1。")
    print("账户：单笔风险 %.2f%%；ETF 资金=正股名义/杠杆，现金上限 100%%"
          % (risk_pct * 100.0))
    print("=" * 96)

    bars_by_sym = {}
    m15_by_sym = {}
    for sym in symbols:
        try:
            bars_by_sym[sym] = _yahoo_bars_1y(sym)
        except Exception as e:
            print("[%s] 日线取数失败：%s: %s" % (sym, type(e).__name__, e))
            continue
        try:
            m15_by_sym[sym] = _yahoo_bars_15m(sym)
        except Exception as e:
            print("[%s] 15m 取数失败：%s: %s" % (sym, type(e).__name__, e))
    if not bars_by_sym:
        print("无日线，停止。")
        return

    report = {"start": start, "end": end, "risk_pct": risk_pct, "daily": [], "m15": []}

    print()
    print("════ 日线 hold=1 · 当日收盘平 · 无隔夜 ════")
    daily_best_tight = None
    for sid in INTRADAY_STOP_IDS:
        spec = _spec_by_id(sid)
        trades = _collect_zone_trades(
            bars_by_sym, start, end, spec, gap_open=False, lev_of=lev_of,
            hold=INTRADAY_HOLD)
        stats, acct = _eval_trades(trades, risk_pct, lev_of)
        print()
        _print_flat_row("── %s · 当日收盘平 ──" % spec["label"], stats, acct)
        report["daily"].append({
            "id": sid, "label": spec["label"], "stats": stats,
            "acct_etf": {k: v for k, v in acct.items() if k != "curve"},
        })
        if sid != "baseline_030":
            key = (acct["max_drawdown"], acct["total_return"])
            if daily_best_tight is None or key > daily_best_tight[0]:
                daily_best_tight = (key, spec, stats, acct)

    m15_starts, m15_ends = [], []
    for sym, m15 in m15_by_sym.items():
        if m15:
            m15_starts.append(str(m15[0]["d"])[:10])
            m15_ends.append(str(m15[-1]["d"])[:10])
            print("  %s 15m %s ~ %s (%d 根)"
                  % (sym, m15[0]["d"], m15[-1]["d"], len(m15)))
    if not m15_starts:
        print("15m 不可用，跳过睡觉前平。")
    else:
        w0, w1 = min(m15_starts), max(m15_ends)
        print("15m 窗口 %s ~ %s" % (w0, w1))
        cutoffs = []
        user_cut = getattr(a, "cutoff", None) or "12:30"
        for c in (user_cut, "12:30", "13:00", CLOSE_CUTOFF):
            if c not in cutoffs:
                cutoffs.append(c)
        m15_best = None
        for cutoff in cutoffs:
            tag = "当日收盘平" if cutoff == CLOSE_CUTOFF else "睡觉前平 %s ET" % cutoff
            print()
            print("════ 15m · %s · 不隔夜 ════" % tag)
            for sid in M15_ZONE_IDS:
                spec = _spec_by_id(sid)
                trades = []
                for sym, bars in bars_by_sym.items():
                    m15 = m15_by_sym.get(sym) or []
                    zt = run_15m_zone_mode(
                        bars, m15, w0, w1, spec, lev=lev_of.get(sym, 2.0),
                        cutoff_et=cutoff)
                    for t in zt:
                        t["sym"] = sym
                    trades.extend(zt)
                trades.sort(key=lambda t: (t["d"], t.get("sym") or ""))
                stats, acct = _eval_trades(trades, risk_pct, lev_of)
                print()
                _print_flat_row("── %s · %s ──" % (spec["label"], tag), stats, acct)
                report["m15"].append({
                    "id": sid, "cutoff": cutoff, "stats": stats,
                    "acct_etf": {k: v for k, v in acct.items() if k != "curve"},
                })
                if sid != "baseline_030" and cutoff != CLOSE_CUTOFF:
                    key = (acct["max_drawdown"], acct["total_return"])
                    if m15_best is None or key > m15_best[0]:
                        m15_best = (key, spec, cutoff, stats, acct)
            trades = []
            for sym, bars in bars_by_sym.items():
                m15 = m15_by_sym.get(sym) or []
                zt = run_15m_reject_mode(
                    bars, m15, w0, w1, lev=lev_of.get(sym, 2.0),
                    gap_open=False, cutoff_et=cutoff, hold=INTRADAY_HOLD)
                for t in zt:
                    t["sym"] = sym
                trades.extend(zt)
            trades.sort(key=lambda t: (t["d"], t.get("sym") or ""))
            stats, acct = _eval_trades(trades, risk_pct, lev_of)
            print()
            _print_flat_row("── 15m rejection high+0.1%% · %s ──" % tag, stats, acct)
            report["m15"].append({
                "id": "m15_reject", "cutoff": cutoff, "stats": stats,
                "acct_etf": {k: v for k, v in acct.items() if k != "curve"},
            })
            if cutoff != CLOSE_CUTOFF:
                key = (acct["max_drawdown"], acct["total_return"])
                if m15_best is None or key > m15_best[0]:
                    m15_best = (key, {"id": "m15_reject",
                                      "label": "15m rejection high+0.1%"},
                                cutoff, stats, acct)

        mu_bars = bars_by_sym.get("MU")
        mu_15 = m15_by_sym.get("MU")
        if mu_bars and mu_15:
            print()
            print("── MU 15m 睡觉前平回放 2026-12-17 ~ 2026-12-29 ──")
            if m15_best:
                spec = m15_best[1]
                cutoff = m15_best[2]
                print("紧止损回撤最优档：%s · cutoff %s ET" % (spec["label"], cutoff))
            else:
                spec = _spec_by_id("luk_struct_000")
                cutoff = "12:30"
            _print_mu_15m_replay(mu_bars, mu_15, spec, cutoff)

    os.makedirs(CACHE_DIR, exist_ok=True)
    outp = os.path.join(CACHE_DIR, "us_short_intraday_flat_%s_%s.json" % (start, end))
    with open(outp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    print()
    print("不隔夜对照已写入 %s" % outp)


def _print_mu_15m_replay(daily_bars, bars_15m, spec, cutoff):
    start, end = "2026-12-17", "2026-12-29"
    print("日期        档                 截止   成交价    止损     出场     原因         收益      R")
    base = _spec_by_id("baseline_030")
    rows = [("baseline", base)]
    if spec.get("id") != "baseline_030":
        rows.append(("tight", spec))
    for tag, sp in rows:
        if sp.get("id") == "m15_reject":
            trades = run_15m_reject_mode(
                daily_bars, bars_15m, start, end, lev=2.0, gap_open=False,
                cutoff_et=cutoff, hold=1)
        else:
            trades = run_15m_zone_mode(
                daily_bars, bars_15m, start, end, sp, lev=2.0, cutoff_et=cutoff)
        by_d = {t["d"]: t for t in trades}
        for d in sorted({str(b["d"])[:10] for b in daily_bars
                         if start <= str(b["d"])[:10] <= end}):
            t = by_d.get(d)
            if not t:
                print("%s %-16s %s     —        —        —     未成交" % (d, tag, cutoff))
                continue
            print("%s %-16s %s  %7.2f  %7.2f  %7.2f  %-10s %+7.2f%% %+6.2f"
                  % (d, tag, cutoff, t["fill"], t["stop"], t["exit"], t["why"],
                     t["ret"] * 100.0, t.get("r") or 0.0))


if __name__ == "__main__":
    main()
