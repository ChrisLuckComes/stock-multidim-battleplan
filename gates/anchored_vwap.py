#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Anchored VWAP 与摆动点定位。纯函数，只吃日线 bars，不联网。

口径：
  typical = (H+L+C)/3
  AVWAP(anchor..t) = sum(typical*volume) / sum(volume)
  成交量全为 0 时退回 typical 均值，避免除零。
"""
from __future__ import annotations


def typical_price(bar):
    return (float(bar["h"]) + float(bar["l"]) + float(bar["c"])) / 3.0


def _vol(bar):
    try:
        v = float(bar.get("v") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return v if v > 0 else 0.0


def anchored_vwap(bars, anchor_idx, end_idx=None):
    """从 anchor_idx 含当日，算到 end_idx（默认末根）的 Anchored VWAP。"""
    if not bars:
        return None
    n = len(bars)
    if anchor_idx is None or anchor_idx < 0 or anchor_idx >= n:
        return None
    last = n - 1 if end_idx is None else int(end_idx)
    if last < anchor_idx or last >= n:
        return None
    num = 0.0
    den = 0.0
    typ_sum = 0.0
    cnt = 0
    for i in range(anchor_idx, last + 1):
        tp = typical_price(bars[i])
        vol = _vol(bars[i])
        typ_sum += tp
        cnt += 1
        if vol > 0:
            num += tp * vol
            den += vol
    if den > 0:
        return num / den
    if cnt:
        return typ_sum / cnt
    return None


def anchored_vwap_series(bars, anchor_idx):
    """从锚点起逐根给出 AVWAP，锚点之前为 None。"""
    out = [None] * len(bars)
    if not bars or anchor_idx is None or anchor_idx < 0 or anchor_idx >= len(bars):
        return out
    num = 0.0
    den = 0.0
    typ_sum = 0.0
    cnt = 0
    for i in range(anchor_idx, len(bars)):
        tp = typical_price(bars[i])
        vol = _vol(bars[i])
        typ_sum += tp
        cnt += 1
        if vol > 0:
            num += tp * vol
            den += vol
        if den > 0:
            out[i] = num / den
        elif cnt:
            out[i] = typ_sum / cnt
    return out


def swing_indices(bars, kind="high", left=3, right=3):
    """分形摆动点下标。右侧不足 right 根的点不算确认，避免用未来数据。"""
    n = len(bars)
    out = []
    if n < left + right + 1:
        return out
    for i in range(left, n - right):
        px = bars[i]["h"] if kind == "high" else bars[i]["l"]
        ok = True
        for j in range(i - left, i + right + 1):
            if j == i:
                continue
            other = bars[j]["h"] if kind == "high" else bars[j]["l"]
            if kind == "high" and other > px:
                ok = False
                break
            if kind == "low" and other < px:
                ok = False
                break
        if ok:
            out.append(i)
    return out


def last_swing(bars, kind="high", left=3, right=3):
    idxs = swing_indices(bars, kind=kind, left=left, right=right)
    if not idxs:
        return None, None
    i = idxs[-1]
    px = bars[i]["h"] if kind == "high" else bars[i]["l"]
    return i, float(px)


def atr_proxy(bars, n=14):
    if len(bars) < 2:
        return None
    trs = []
    prev_c = float(bars[0]["c"])
    for b in bars[1:]:
        h, l_, c = float(b["h"]), float(b["l"]), float(b["c"])
        tr = max(h - l_, abs(h - prev_c), abs(l_ - prev_c))
        trs.append(tr)
        prev_c = c
    if not trs:
        return None
    use = trs[-n:] if len(trs) >= n else trs
    return sum(use) / len(use)


def near_level(price, level, atr, tol_atr=0.40):
    if price is None or level is None:
        return False
    if atr and atr > 0:
        return abs(float(price) - float(level)) <= tol_atr * atr
    return abs(float(price) / float(level) - 1.0) <= 0.01


def bar_touched(bar, level):
    if level is None:
        return False
    return float(bar["l"]) <= float(level) <= float(bar["h"])


def unfilled_gaps(bars, lookback=30):
    """未回补缺口。gap_up 作支撑，gap_down 作阻力。"""
    n = len(bars)
    if n < 2:
        return []
    start = max(1, n - lookback)
    gaps = []
    for i in range(start, n):
        prev, cur = bars[i - 1], bars[i]
        if cur["l"] > prev["h"]:
            filled = False
            for b in bars[i + 1:]:
                if b["l"] <= prev["h"]:
                    filled = True
                    break
            if not filled:
                gaps.append({
                    "kind": "gap_up",
                    "lo": float(prev["h"]),
                    "hi": float(cur["l"]),
                    "index": i,
                    "date": cur.get("d"),
                })
        elif cur["h"] < prev["l"]:
            filled = False
            for b in bars[i + 1:]:
                if b["h"] >= prev["l"]:
                    filled = True
                    break
            if not filled:
                gaps.append({
                    "kind": "gap_down",
                    "lo": float(cur["h"]),
                    "hi": float(prev["l"]),
                    "index": i,
                    "date": cur.get("d"),
                })
    return gaps
