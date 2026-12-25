# -*- coding: utf-8 -*-
"""周线底部 + 量先于价观察扫描回归。

覆盖：long_base/vcp、IPO 短历史、深底 2x 量能闸、第二段整理、
量先于价正例 vs 放量下跌反例、爆量缺口、周线收盘突破、
盘中刺破不算突破、突破周过大 wait_pullback。
不联网。
"""
import datetime as dt
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.weekly_base import detect, detect_volume_before_price, resample_weekly


def _monday(d0, week_i):
    return d0 + dt.timedelta(days=7 * week_i)


def _daily_from_weeks(weeks, start=dt.date(2024, 1, 1)):
    """每周 5 根日线，周五收完。weeks 元素为 (o,h,l,c,v)。"""
    bars = []
    for i, item in enumerate(weeks):
        o, h, l, c = item[:4]
        v = item[4] if len(item) > 4 else 1_000_000.0
        monday = _monday(start, i)
        closes = [o, (o + c) / 2.0, c, c, c]
        opens = [o, closes[0], closes[1], closes[2], closes[3]]
        daily_v = v / 5.0
        for k in range(5):
            d = monday + dt.timedelta(days=k)
            ck = closes[k]
            ok = opens[k]
            hk = max(ok, ck, h if k == 2 else max(ok, ck))
            lk = min(ok, ck, l if k == 1 else min(ok, ck))
            bars.append({
                "d": d.isoformat(),
                "o": round(ok, 4), "h": round(max(hk, ok, ck), 4),
                "l": round(min(lk, ok, ck), 4), "c": round(ck, 4),
                "v": daily_v,
            })
    return bars


def _flat_week(px, v=1_000_000.0, span=0.02):
    o = px
    c = px
    return (o, px * (1.0 + span), px * (1.0 - span), c, v)


def _pad(n, px=80.0, v=1_000_000.0):
    weeks = []
    p = px
    for i in range(n):
        p = px * (1.0 + 0.002 * ((i % 3) - 1))
        weeks.append(_flat_week(p, v=v, span=0.015))
    return weeks


def _base_weeks(n=16, high=100.0, low=82.0, last_close=93.0,
                v_early=1_200_000.0, v_late=700_000.0, contract=True):
    """构造深度约 (high-low)/high 的安静底部，收盘靠近上沿。"""
    weeks = []
    for i in range(n):
        frac = i / float(max(1, n - 1))
        if contract:
            span_hi = high - (high - last_close) * 0.15 * frac
            span_lo = low + (last_close - low) * 0.35 * frac
        else:
            span_hi = high
            span_lo = low
        # 中轴缓慢抬向 last_close
        mid = low + (last_close - low) * (0.35 + 0.65 * frac)
        o = mid
        c = mid + (last_close - mid) * 0.3
        h = min(high, max(span_hi, o, c) )
        l = max(low, min(span_lo, o, c))
        # 保证第一周打到 high/low，钉住深度
        if i == 0:
            h, l = high, low
            o, c = (high + low) / 2.0, (high + low) / 2.0 + 1.0
        if i == n - 1:
            c = last_close
            o = last_close - 0.4
            h = min(high, max(h, c, o) + 0.3)
            l = max(low, min(l, o, c) - 0.3)
        vol = v_late if i >= n - 4 else v_early
        weeks.append((o, h, l, c, vol))
    return weeks


ASOF = dt.date(2026, 12, 25)


def test_resample_reuses_weekly_bars():
    weeks = _pad(12, px=50.0)
    bars = _daily_from_weeks(weeks)
    got = resample_weekly(bars)
    assert len(got) == 12
    assert abs(got[-1]["c"] - weeks[-1][3]) < 1e-6


def test_long_base_vcp_approaching_pivot():
    weeks = _pad(20, px=78.0) + _base_weeks(
        16, high=100.0, low=82.0, last_close=93.0, contract=True)
    res = detect(_daily_from_weeks(weeks), as_of=ASOF, code="TEST")
    assert res["ok"] is True
    assert res["hit"] is True
    assert res["role"] == "watch_filter"
    assert res["candidate_only"] is True
    assert res["buy_order"] is None
    assert "long_base" in res["tags"]
    assert "vcp" in res["tags"]
    assert res["stage"] == "approaching_pivot"
    assert res["pivot"] >= 99.0
    assert 14.0 <= res["depth_pct"] <= 24.5
    assert res["entry_mode"] in ("watch", "wait_pullback")


def test_weekly_close_breakout_not_intraday_poke():
    base = _base_weeks(16, high=100.0, low=82.0, last_close=94.0)
    # 盘中刺破：高点 103，收盘 98，仍在 pivot 下
    poke = list(base)
    poke[-1] = (96.0, 103.0, 95.0, 98.0, 1_100_000.0)
    res_poke = detect(_daily_from_weeks(_pad(18) + poke), as_of=ASOF)
    assert res_poke["hit"] is True
    assert res_poke["stage"] != "weekly_breakout"
    assert res_poke["last_close"] < res_poke["pivot"]

    brk = list(base)
    brk.append((98.0, 104.0, 97.5, 102.5, 1_800_000.0))
    res_brk = detect(_daily_from_weeks(_pad(18) + brk), as_of=ASOF)
    assert res_brk["hit"] is True
    assert res_brk["stage"] == "weekly_breakout"
    assert res_brk["last_close"] > res_brk["pivot"]
    assert res_brk["buy_order"] is None


def test_extended_breakout_week_wait_pullback():
    base = _base_weeks(16, high=100.0, low=82.0, last_close=96.0)
    # 相对前一周收盘涨超 15%
    base.append((97.0, 116.0, 96.5, 114.0, 2_200_000.0))
    res = detect(_daily_from_weeks(_pad(18) + base), as_of=ASOF)
    assert res["stage"] == "weekly_breakout"
    assert res["extended_breakout_week"] is True
    assert res["entry_mode"] == "wait_pullback"
    assert res["buy_order"] is None
    assert res["candidate_only"] is True


def test_post_breakout_pullback_holds_pivot():
    base = _base_weeks(16, high=100.0, low=82.0, last_close=95.0)
    base.append((96.0, 106.0, 95.5, 104.0, 1_900_000.0))  # 突破周 +~9%
    base.append((103.5, 104.0, 100.4, 101.2, 1_000_000.0))  # 回踩仍在 pivot 上
    res = detect(_daily_from_weeks(_pad(18) + base), as_of=ASOF)
    assert res["hit"] is True
    assert res["stage"] == "post_breakout_pullback"
    assert res["last_close"] > res["pivot"]
    assert res["last_close"] <= res["pivot"] * 1.10
    assert res["entry_mode"] == "wait_pullback"


def test_extended_run_after_breakout_is_not_pullback():
    base = _base_weeks(16, high=100.0, low=82.0, last_close=95.0)
    base.append((96.0, 106.0, 95.5, 104.0, 1_900_000.0))
    base.append((104.0, 122.0, 103.5, 120.0, 1_200_000.0))
    res = detect(_daily_from_weeks(_pad(18) + base), as_of=ASOF)
    assert res["hit"] is True
    assert res["last_close"] > res["pivot"] * 1.10
    assert res["stage"] == "weekly_breakout"


def test_volume_before_price_positive():
    pad = _pad(20, px=80.0, v=800_000.0)
    base = _base_weeks(16, high=100.0, low=82.0, last_close=93.0,
                       v_early=900_000.0, v_late=800_000.0)
    # 底部中段两根放量且收盘不跌
    b = [list(w) for w in base]
    b[4] = [90.0, 96.0, 86.0, 94.0, 3_000_000.0]
    b[8] = [92.0, 97.0, 88.0, 95.0, 2_800_000.0]
    weeks = pad + [tuple(x) for x in b]
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    assert res["hit"] is True
    assert "volume_before_price" in res["tags"]
    assert res["volume_before_price"]["hit"] is True
    clues = res["volume_before_price"]["clues"]
    assert clues


def test_high_volume_on_falling_price_excluded():
    pad = _pad(20, px=80.0, v=800_000.0)
    base = _base_weeks(16, high=100.0, low=82.0, last_close=90.0,
                       v_early=900_000.0, v_late=850_000.0, contract=False)
    b = [list(w) for w in base]
    # 放量下跌：不应记为量先于价
    b[5] = [94.0, 95.0, 84.0, 85.0, 3_500_000.0]
    b[6] = [85.0, 86.0, 82.5, 83.0, 3_200_000.0]
    weeks_w = pad + [tuple(x) for x in b]
    daily = _daily_from_weeks(weeks_w)
    weekly = resample_weekly(daily)
    vbp = detect_volume_before_price(weekly, 20, 35)
    assert "six_month_high_volume_in_base" not in vbp["clues"]
    assert vbp["distribution_weeks"]
    res = detect(daily, as_of=ASOF)
    if res.get("hit"):
        assert "volume_before_price" not in res["tags"] or (
            "six_month_high_volume_in_base"
            not in (res.get("volume_before_price") or {}).get("clues", [])
        )


def test_ipo_short_history_not_rejected():
    # 仅 14 周，第一底
    weeks = _base_weeks(14, high=40.0, low=33.0, last_close=37.5,
                        v_early=500_000.0, v_late=420_000.0)
    res = detect(_daily_from_weeks(weeks), as_of=ASOF, code="IPOX")
    assert res["ok"] is True
    assert res["hit"] is True
    assert res["ipo"] is True
    assert "ipo_base" in res["tags"]
    # 短历史不得因样本短被拒
    assert res["history_weeks"] == 14


def test_ipo_low_breakout_volume_allowed():
    weeks = _base_weeks(12, high=40.0, low=33.2, last_close=38.0,
                        v_early=500_000.0, v_late=480_000.0)
    weeks.append((38.2, 42.0, 38.0, 41.0, 320_000.0))  # ~0.64x
    res = detect(_daily_from_weeks(weeks), as_of=ASOF, code="IPOX")
    assert res["hit"] is True
    assert "ipo_base" in res["tags"]
    assert res["stage"] == "weekly_breakout"
    assert res["buy_order"] is None


def test_deep_base_requires_2x_breakout_volume():
    pad = _pad(28, px=70.0, v=1_000_000.0)
    base = _base_weeks(18, high=100.0, low=64.0, last_close=92.0,
                       v_early=1_000_000.0, v_late=900_000.0, contract=False)
    weak = list(base) + [(93.0, 103.0, 92.0, 101.5, 1_200_000.0)]  # ~1.2x
    res_weak = detect(_daily_from_weeks(pad + weak), as_of=ASOF)
    assert res_weak["hit"] is True
    assert "deep_base" in res_weak["tags"]
    assert res_weak["position_hint"] == "half_size"
    assert res_weak["last_close"] > res_weak["pivot"]
    assert res_weak["stage"] != "approaching_pivot"
    assert res_weak["breakout_volume_ok"] is False

    strong = list(base) + [(93.0, 103.0, 92.0, 101.5, 2_400_000.0)]  # >=2x
    res_ok = detect(_daily_from_weeks(pad + strong), as_of=ASOF)
    assert "deep_base" in res_ok["tags"]
    assert res_ok["stage"] == "weekly_breakout"
    assert res_ok["breakout_volume_ok"] is True
    assert res_ok["breakout_vol_ratio"] >= 2.0
    assert res_ok["position_hint"] == "half_size"
    assert res_ok["entry_mode"] == "wait_pullback"


def test_second_leg_rest():
    weeks = _pad(16, px=40.0)
    px = weeks[-1][3]
    for _ in range(10):
        o = px
        c = px * 1.04
        weeks.append((o, c * 1.01, o * 0.99, c, 1_000_000.0))
        px = c
    # 此时约 +48%
    leg_high = px
    rest = _base_weeks(12, high=leg_high, low=leg_high * 0.84,
                       last_close=leg_high * 0.93,
                       v_early=900_000.0, v_late=700_000.0)
    res = detect(_daily_from_weeks(weeks + rest), as_of=ASOF)
    assert res["hit"] is True
    assert "second_leg_rest" in res["tags"]
    assert res["prior_leg_rally_pct"] >= 30.0


def test_volume_gap_small_size_and_stop_anchor():
    weeks = _pad(24, px=50.0, v=800_000.0)
    weeks.append((50.0, 60.0, 49.5, 59.0, 5_000_000.0))  # >=5x 且 >=15%
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    assert res["hit"] is True
    assert "volume_gap" in res["tags"]
    assert res["position_hint"] == "small_size"
    assert res["stop_anchor"] is not None
    assert res["entry_mode"] == "wait_pullback"
    assert res["buy_order"] is None
    assert res["volume_gap"]["stop_anchor"] == res["stop_anchor"]


def test_pool_us_weekly_base_flag_is_optional():
    text = open(os.path.join(_ROOT, "watch", "pool_us.py"), encoding="utf-8").read()
    assert "--weekly-base" in text
    assert "不改日线 T0" in text
    # 默认参数表仍保留原开关，避免旧调用方失效
    assert '"--json"' in text
    assert '"--save"' in text


def test_cli_default_pool_path_is_relative():
    from gates.weekly_base import DEFAULT_POOL, ROOT
    assert DEFAULT_POOL == os.path.join("watch", "pool_us.json")
    assert os.path.isfile(os.path.join(ROOT, DEFAULT_POOL))
    text = open(os.path.join(ROOT, "gates", "weekly_base.py"), encoding="utf-8").read()
    assert "/home/box" not in text
    assert "/workspace" not in text
    assert "C:\\" not in text
