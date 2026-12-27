# -*- coding: utf-8 -*-
"""合成 OHLCV，离线回踩 / UTAD / 宽度测试共用。"""
from __future__ import annotations

import datetime


def _day(i, start="2026-01-02"):
    d0 = datetime.date.fromisoformat(start)
    return (d0 + datetime.timedelta(days=i)).isoformat()


def bar(i, o, h, l, c, v=1_000_000.0, start="2026-01-02"):
    return {"d": _day(i, start), "o": float(o), "h": float(h),
            "l": float(l), "c": float(c), "v": float(v)}


def trend_bars(n=60, start_px=100.0, step=0.6, vol=1_000_000.0):
    """稳步上行，便于 EMA 与摆动点成形。"""
    out = []
    px = start_px
    for i in range(n):
        o = px
        c = px + step
        h = c + 0.3
        l = o - 0.2
        out.append(bar(i, o, h, l, c, vol))
        px = c
    return out


def with_ema9_dip_reclaim(bars, dip=3.0):
    """最后两根：先砸破近端，再收回。调用方保证长度足够。"""
    out = [dict(b) for b in bars]
    prev = out[-2]
    last = out[-1]
    # 倒数第二根深跌
    prev["l"] = float(prev["c"]) - dip
    prev["c"] = float(prev["o"]) - dip * 0.4
    prev["h"] = float(prev["o"]) + 0.1
    # 末日收回
    last["o"] = prev["c"]
    last["l"] = float(last["o"]) - 0.2
    last["c"] = float(last["o"]) + 1.2
    last["h"] = float(last["c"]) + 0.2
    return out


def utad_bars():
    """延伸上涨后上冲前高再收回。失败收盘必须回到失败窗口之前的前高下方。"""
    bars = trend_bars(36, start_px=50.0, step=0.8)
    series_high = max(b["h"] for b in bars)
    i = len(bars)
    bars.append(bar(i, series_high - 0.2, series_high + 2.5, series_high - 0.4,
                    series_high + 1.8, 2_000_000))
    # 检测器用失败窗口之前的前高；收回必须跌破该前高，不能只跌破刺破高点。
    fail_close = series_high - 6.0
    bars.append(bar(i + 1, series_high + 0.4, series_high + 0.6, fail_close - 0.4,
                    fail_close, 1_800_000))
    return bars


def downtrend_bounce_bars(n=60, start_px=120.0, step=-0.45):
    """下降趋势里末日反抽站上仍在下行的 9EMA，用来钉死假回踩。"""
    bars = trend_bars(n, start_px=start_px, step=step)
    last = bars[-1]
    last["o"] = float(last["c"]) - 0.1
    last["c"] = float(last["c"]) + 0.8
    last["h"] = float(last["c"]) + 0.2
    last["l"] = float(last["o"]) - 0.3
    return bars


def bars_from_closes(closes, start="2026-01-02"):
    out = []
    for i, c in enumerate(closes):
        c = float(c)
        out.append(bar(i, c, c + 0.4, c - 0.4, c, start=start))
    return out
