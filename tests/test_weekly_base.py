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


def test_second_leg_rest_high_not_on_left():
    """第二段整理的上沿可以落在窗口前半，不必钉在最初 3 周。"""
    weeks = _pad(16, px=40.0)
    px = weeks[-1][3]
    for _ in range(10):
        o = px
        c = px * 1.04
        weeks.append((o, c * 1.01, o * 0.99, c, 1_000_000.0))
        px = c
    rest = []
    # 前 3 周尚未打到上沿，第 4 周才见到 rest high
    rest.append((px * 0.99, px * 0.995, px * 0.93, px * 0.97, 900_000.0))
    rest.append((px * 0.97, px * 0.985, px * 0.92, px * 0.95, 880_000.0))
    rest.append((px * 0.95, px * 0.980, px * 0.91, px * 0.94, 860_000.0))
    high = px * 1.03
    rest.append((px * 0.96, high, px * 0.93, px * 0.99, 840_000.0))
    for i in range(8):
        c = high * (0.93 + 0.006 * (i % 3))
        rest.append((c * 0.995, min(high * 0.995, c * 1.02), high * 0.88, c, 700_000.0))
    rest[-1] = (high * 0.94, high * 0.985, high * 0.92, high * 0.96, 680_000.0)
    res = detect(_daily_from_weeks(weeks + rest), as_of=ASOF)
    assert res["hit"] is True
    assert res["buy_order"] is None
    assert res["role"] == "watch_filter"
    assert res["pivot"] >= high * 0.97
    assert "second_leg_rest" in res["tags"]


def test_staircase_right_side_high():
    """台阶爬升：低点抬高、收盘贴近右侧上沿，仍是观察候选。"""
    weeks = _pad(18, px=20.0)
    px = 20.0
    for i in range(12):
        o = px
        if i % 3 != 2:
            c = px * 1.022
        else:
            c = px * 0.988
        h = max(o, c) * 1.010
        l = min(o, c) * 0.986
        weeks.append((o, h, l, c, 1_000_000.0 - i * 10_000.0))
        px = c
    # 末端贴上沿，深度略高于 14%
    last_h = max(w[1] for w in weeks[-12:])
    weeks[-1] = (px * 0.996, last_h, px * 0.988, last_h * 0.992, 820_000.0)
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    assert res["hit"] is True
    assert "staircase" in res["tags"]
    assert res["buy_order"] is None
    assert res["candidate_only"] is True
    assert res["last_close"] <= res["pivot"] * 1.02


def test_deep_recovery_climb_back():
    """深跌后收回：净涨幅可超过安静底 25%，末端收成平台。"""
    weeks = _pad(16, px=76.0)
    # 从低点附近起步再收回，12 周净涨幅超过安静底 25%
    path = [
        (76.0, 78.0, 73.0, 75.0),
        (75.0, 77.0, 72.0, 74.0),
        (74.0, 80.0, 73.0, 79.0),
        (79.0, 85.0, 78.0, 84.0),
        (84.0, 90.0, 83.0, 89.0),
        (89.0, 95.0, 88.0, 94.0),
        (94.0, 99.0, 93.0, 98.0),
        (98.0, 103.0, 97.0, 102.0),
        (102.0, 106.0, 101.0, 104.5),
        (104.5, 107.5, 103.5, 106.0),
        (106.0, 108.5, 105.0, 107.0),
        (107.0, 109.0, 106.0, 108.0),
    ]
    for o, h, l, c in path:
        weeks.append((o, h, l, c, 900_000.0))
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    assert res["hit"] is True
    assert "recovery_base" in res["tags"]
    assert res["buy_order"] is None
    assert res["pivot"] >= 107.0
    assert res["base_weeks"] >= 10
    assert res["depth_pct"] >= 14.0


def test_later_platform_pivot_beats_early_spike():
    """左侧冲高回撤后，pivot 取近端平台，而不是更早的孤立高点。"""
    weeks = _pad(16, px=70.0)
    weeks.append((72.0, 100.0, 71.0, 88.0, 1_400_000.0))  # 孤立冲高
    weeks.append((87.0, 90.0, 78.0, 80.0, 1_100_000.0))
    weeks.append((80.0, 82.0, 74.0, 76.0, 1_000_000.0))
    weeks.append((76.0, 79.0, 73.0, 77.0, 900_000.0))
    # 近端平台反复测试 92 一带
    plat = [
        (78.0, 91.5, 77.0, 90.0),
        (90.0, 92.0, 86.0, 88.0),
        (88.0, 91.8, 85.0, 89.5),
        (89.5, 92.0, 87.0, 90.5),
        (90.5, 91.6, 88.0, 90.8),
        (90.8, 92.0, 89.0, 91.0),
    ]
    for o, h, l, c in plat:
        weeks.append((o, h, l, c, 800_000.0))
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    assert res["hit"] is True
    assert res["pivot"] is not None
    assert res["pivot"] < 96.0
    assert res["pivot"] >= 90.0
    assert res["buy_order"] is None
    assert res["stage"] in ("approaching_pivot", "in_base")


def test_wide_noisy_range_is_not_staircase():
    """宽幅来回不是台阶底，避免普通震荡被扫进观察名单。"""
    weeks = _pad(16, px=50.0)
    px = 50.0
    for i in range(12):
        o = px
        c = px * (1.04 if i % 2 == 0 else 0.96)
        h = max(o, c) * 1.08
        l = min(o, c) * 0.92
        weeks.append((o, h, l, c, 1_000_000.0))
        px = c
    res = detect(_daily_from_weeks(weeks), as_of=ASOF)
    if res.get("hit"):
        assert "staircase" not in (res.get("tags") or [])


def test_watch_cn_pool_loads_code_field():
    from gates.weekly_base import load_pool_symbols
    items = load_pool_symbols(os.path.join("watch", "watch_cn.json"))
    assert len(items) >= 80
    assert all(it.get("sym") for it in items)
    assert any(it["sym"] == "300604" for it in items)
    etf = [it for it in items if it["sym"] == "588170"]
    assert etf and etf[0].get("prefix") == "sh"
