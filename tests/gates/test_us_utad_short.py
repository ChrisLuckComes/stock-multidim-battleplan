# -*- coding: utf-8 -*-
"""UTAD / 失败高点 AVWAP / 做空旁证；可挂口径与 SPCX 排除保持不变。"""
from gates.us_utad_short import (
    SHORT_WATCH_EXCLUDE, analyze_short_setup, detect_utad, filter_short_watch,
)
from gates.us_short_watch import load_pool
from rr_core import SHORT_BOUNCE_RR_NEAR, SHORT_RR_LOOSE, SHORT_T1_MOVE_MIN, MIN_RR
from tests.gates.pb_synth import trend_bars, utad_bars


def _confluence_without_utad_bars():
    """下跌段反抽摸到下行均线与缺口，汇合 >=2，但没有 UTAD。"""
    bars = trend_bars(50, start_px=120.0, step=-0.5)
    last = dict(bars[-1])
    last["o"] = bars[-2]["c"]
    last["c"] = bars[-2]["c"] + 2.0
    last["h"] = last["c"] + 0.2
    last["l"] = last["o"] - 0.2
    return bars[:-1] + [last]


def _assert_confluence_fields(conf):
    for key in ("ema9", "ema21", "avwap_failed_high", "hits", "count", "names", "levels"):
        assert key in conf
    assert isinstance(conf["hits"], list)
    assert isinstance(conf["names"], list)
    assert conf["count"] == len(conf["hits"])
    assert conf["names"] == [lv.get("name") for lv in conf["hits"]]


def test_utad_detects_failed_high_after_extension():
    bars = utad_bars()
    u = detect_utad(bars)
    assert u["extended"] is True
    assert u["failed"] is True
    assert u["detected"] is True
    assert u["peak_price"] > u["prior_high"]


def test_no_utad_on_quiet_trend_without_failed_break():
    bars = trend_bars(40, start_px=50.0, step=0.2)
    u = detect_utad(bars)
    assert u["detected"] is False


def test_analyze_tags_short_swing_without_changing_eligibility_flag():
    payload = analyze_short_setup(utad_bars())
    assert payload["eligibility_unchanged"] is True
    assert payload["cover_into_weakness"] is True
    assert payload["utad"]["detected"] is True
    assert payload["short_swing_days"] == "2-3"
    assert payload["hold_style"] == "short_swing_2_3d"
    assert payload["confluence"]["avwap_failed_high"] is not None
    _assert_confluence_fields(payload["confluence"])
    note = payload["note"]
    assert "仅 UTAD 检出触发" in note
    assert "不改 T1 RR 可挂口径" in note
    assert "3 日收盘平仓优先" in note
    assert "硬止损始终生效" in note
    assert "见顶后下跌段" in note
    assert "主升浪" in note


def test_confluence_alone_does_not_tag_short_swing():
    payload = analyze_short_setup(_confluence_without_utad_bars())
    assert payload["utad"]["detected"] is False
    assert payload["confluence"]["count"] >= 2
    assert payload["short_swing_days"] is None
    assert payload["hold_style"] is None
    _assert_confluence_fields(payload["confluence"])
    assert payload["confluence"]["hits"]
    assert payload["confluence"]["names"]
    assert "unfilled_gap_down" in payload["confluence"]["names"]
    assert payload["eligibility_unchanged"] is True


def test_cover_refs_include_stock_prior_low():
    payload = analyze_short_setup(utad_bars())
    assert payload["cover_refs"]["stock_prior_low"] is not None


def test_spcx_excluded_from_short_watch():
    assert "SPCX" in SHORT_WATCH_EXCLUDE
    assert "SPCX" not in filter_short_watch(["SNDK", "SPCX", "MU"])
    pool = load_pool()
    assert "SPCX" not in pool


def test_existing_short_rr_thresholds_unchanged():
    assert MIN_RR == 1.5
    assert SHORT_BOUNCE_RR_NEAR == 0.95
    assert SHORT_RR_LOOSE == 0.80
    assert SHORT_T1_MOVE_MIN == 0.03
