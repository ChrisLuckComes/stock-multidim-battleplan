# -*- coding: utf-8 -*-
"""UTAD / 失败高点 AVWAP / 做空旁证；可挂口径与 SPCX 排除保持不变。"""
from gates.us_utad_short import (
    SHORT_WATCH_EXCLUDE, analyze_short_setup, detect_utad, filter_short_watch,
)
from gates.us_short_watch import load_pool
from rr_core import SHORT_BOUNCE_RR_NEAR, SHORT_RR_LOOSE, SHORT_T1_MOVE_MIN, MIN_RR
from tests.gates.pb_synth import trend_bars, utad_bars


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
    if payload["utad"]["detected"]:
        assert payload["short_swing_days"] == "2-3"
        assert payload["confluence"]["avwap_failed_high"] is not None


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
