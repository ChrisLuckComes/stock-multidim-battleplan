#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股做空旁证：UTAD / 失败突破 Anchored VWAP / 9-21EMA 与缺口汇合。

不改既有可挂口径（T1 RR>=1.5，或反抽接近 1.5，或 RR>=0.80 且到 T1>=3%）。
短空波段标签只在 UTAD 检出时打出；汇合字段完整保留，仅作诊断参考。
3 日收盘平仓优先，硬止损始终生效。仅适用于见顶后下跌段，不在主升浪逆势使用。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import rule123 as R  # noqa: E402
from gates.anchored_vwap import (  # noqa: E402
    anchored_vwap, atr_proxy, bar_touched, last_swing, near_level,
    unfilled_gaps,
)

EXTEND_LOOKBACK = 20
EXTEND_MIN_RET = 0.12
FAIL_LOOKBACK = 8
EMA_FAST = 9
EMA_SLOW = 21
SHORT_WATCH_EXCLUDE = frozenset({"SPCX"})


def _closes(bars):
    return [float(b["c"]) for b in bars]


def detect_utad(bars):
    """延伸上涨后上冲前高再收回 = UTAD / failed breakout。"""
    out = {
        "detected": False,
        "peak_index": None,
        "peak_price": None,
        "peak_date": None,
        "prior_high": None,
        "extended": False,
        "extend_ret": None,
        "failed": False,
        "reason": "bars_short",
    }
    if not bars or len(bars) < EXTEND_LOOKBACK + 3:
        return out
    n = len(bars)
    window_start = max(0, n - FAIL_LOOKBACK)
    # 前高：失败窗口之前的摆动高 / 区间高
    prior = bars[:window_start]
    if len(prior) < 5:
        out["reason"] = "prior_short"
        return out
    sw_i, sw_px = last_swing(prior, kind="high", left=3, right=3)
    prior_high = float(sw_px) if sw_px is not None else max(float(b["h"]) for b in prior)
    out["prior_high"] = prior_high

    peak_i = None
    peak_px = None
    for i in range(window_start, n):
        h = float(bars[i]["h"])
        if h > prior_high and (peak_px is None or h >= peak_px):
            peak_i = i
            peak_px = h
    if peak_i is None:
        out["reason"] = "no_break_of_prior_high"
        return out

    base_i = max(0, peak_i - EXTEND_LOOKBACK)
    base_c = float(bars[base_i]["c"])
    peak_c_ref = float(bars[peak_i]["c"])
    ext_ret = (peak_px / base_c - 1.0) if base_c > 0 else None
    extended = bool(ext_ret is not None and ext_ret >= EXTEND_MIN_RET)
    # 失败：峰值之后（含当日）收盘回到前高下方
    failed = False
    fail_i = None
    for i in range(peak_i, n):
        if float(bars[i]["c"]) < prior_high:
            failed = True
            fail_i = i
            break
    out.update({
        "peak_index": peak_i,
        "peak_price": peak_px,
        "peak_date": bars[peak_i].get("d"),
        "extended": extended,
        "extend_ret": ext_ret,
        "failed": failed,
        "fail_index": fail_i,
        "peak_close": peak_c_ref,
    })
    if extended and failed:
        out["detected"] = True
        out["reason"] = "utad_failed_high"
    elif failed and not extended:
        out["reason"] = "failed_high_without_extension"
    elif extended and not failed:
        out["reason"] = "breakout_still_holding"
    else:
        out["reason"] = "no_utad"
    return out


def short_confluence(bars, utad=None):
    utad = utad or detect_utad(bars)
    closes = _closes(bars)
    e9s = R.ema_series(closes, EMA_FAST)
    e21s = R.ema_series(closes, EMA_SLOW)
    e9, e21 = e9s[-1], e21s[-1]
    atr = atr_proxy(bars)
    last = bars[-1]
    e9_dn = False
    e21_dn = False
    if e9s[-1] is not None and e9s[-4] is not None:
        e9_dn = e9s[-1] < e9s[-4]
    if e21s[-1] is not None and e21s[-4] is not None:
        e21_dn = e21s[-1] < e21s[-4]
    levels = []
    if e9 is not None:
        levels.append({
            "name": "ema9",
            "price": float(e9),
            "declining": e9_dn,
            "hit": (bar_touched(last, e9) or near_level(last["c"], e9, atr)) and e9_dn,
        })
    if e21 is not None:
        levels.append({
            "name": "ema21",
            "price": float(e21),
            "declining": e21_dn,
            "hit": (bar_touched(last, e21) or near_level(last["c"], e21, atr)) and e21_dn,
        })
    for g in unfilled_gaps(bars):
        if g["kind"] != "gap_down":
            continue
        mid = (g["lo"] + g["hi"]) / 2.0
        levels.append({
            "name": "unfilled_gap_down",
            "price": mid,
            "hit": bar_touched(last, mid) or near_level(last["c"], mid, atr),
            "gap": g,
        })
    av = None
    if utad.get("peak_index") is not None:
        av = anchored_vwap(bars, utad["peak_index"])
        if av is not None:
            levels.append({
                "name": "avwap_failed_high",
                "price": float(av),
                "hit": bar_touched(last, av) or near_level(last["c"], av, atr),
                "anchor_index": utad["peak_index"],
            })
    hits = [lv for lv in levels if lv.get("hit")]
    return {
        "ema9": e9,
        "ema21": e21,
        "ema9_declining": e9_dn,
        "ema21_declining": e21_dn,
        "avwap_failed_high": av,
        "levels": levels,
        "hits": hits,
        "count": len(hits),
        "names": [lv["name"] for lv in hits],
    }


def cover_refs(index_bars_map=None, stock_bars=None):
    """平空参考：SOXX/QQQ 均线与前低。index_bars_map 可空，空则只给个股前低。"""
    refs = {"stock_prior_low": None, "indices": {}}
    if stock_bars and len(stock_bars) >= 6:
        refs["stock_prior_low"] = min(float(b["l"]) for b in stock_bars[-6:-1])
    for sym, bars in (index_bars_map or {}).items():
        if not bars or len(bars) < 21:
            refs["indices"][sym] = {"ok": False, "reason": "bars_short"}
            continue
        closes = _closes(bars)
        ma20 = sum(closes[-20:]) / 20.0
        ma50 = sum(closes[-50:]) / 50.0 if len(closes) >= 50 else None
        refs["indices"][sym] = {
            "ok": True,
            "close": closes[-1],
            "ma20": ma20,
            "ma50": ma50,
            "prior_low": min(float(b["l"]) for b in bars[-6:-1]),
            "below_ma20": closes[-1] < ma20,
        }
    return refs


def analyze_short_setup(bars, index_bars_map=None):
    utad = detect_utad(bars)
    conf = short_confluence(bars, utad=utad)
    # 短空标签只认 UTAD 检出；汇合 count 不再单独触发。
    tag = bool(utad.get("detected"))
    return {
        "rule": "us_utad_short",
        "utad": utad,
        "confluence": conf,
        "short_swing_days": "2-3" if tag else None,
        "hold_style": "short_swing_2_3d" if tag else None,
        "cover_into_weakness": True,
        "cover_refs": cover_refs(index_bars_map=index_bars_map, stock_bars=bars),
        "eligibility_unchanged": True,
        "note": (
            "仅 UTAD 检出触发短空标签，汇合只作诊断；"
            "不改 T1 RR 可挂口径；"
            "3 日收盘平仓优先，硬止损始终生效；"
            "仅适用于见顶后下跌段，不在主升浪逆势使用"
        ),
    }


def filter_short_watch(symbols):
    out = []
    for s in symbols or []:
        u = str(s).upper()
        if u in SHORT_WATCH_EXCLUDE:
            continue
        out.append(u)
    return out
