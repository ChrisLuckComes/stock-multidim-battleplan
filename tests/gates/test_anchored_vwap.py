# -*- coding: utf-8 -*-
"""Anchored VWAP 离线回归。"""
from gates.anchored_vwap import (
    anchored_vwap, anchored_vwap_series, last_swing, unfilled_gaps,
)
from tests.gates.pb_synth import bar, trend_bars


def test_constant_price_equals_typical():
    bars = [bar(i, 10, 10, 10, 10, v=100) for i in range(5)]
    assert anchored_vwap(bars, 0) == 10.0


def test_volume_weighted():
    bars = [
        bar(0, 10, 12, 8, 10, v=100),   # typical 10
        bar(1, 20, 22, 18, 20, v=300),  # typical 20
    ]
    # (10*100 + 20*300) / 400 = 17.5
    assert abs(anchored_vwap(bars, 0) - 17.5) < 1e-9


def test_zero_volume_falls_back_to_typical_mean():
    bars = [
        bar(0, 10, 12, 8, 10, v=0),
        bar(1, 20, 22, 18, 20, v=0),
    ]
    assert abs(anchored_vwap(bars, 0) - 15.0) < 1e-9


def test_invalid_anchor_returns_none():
    bars = trend_bars(5)
    assert anchored_vwap(bars, -1) is None
    assert anchored_vwap(bars, 99) is None
    assert anchored_vwap([], 0) is None


def test_series_none_before_anchor():
    bars = trend_bars(6)
    series = anchored_vwap_series(bars, 3)
    assert series[0] is None and series[2] is None
    assert series[3] is not None
    assert series[-1] == anchored_vwap(bars, 3)


def test_unfilled_gap_up_and_fill():
    bars = [
        bar(0, 10, 10.5, 9.8, 10.2),
        bar(1, 11.2, 11.5, 11.0, 11.3),  # gap up: low 11.0 > prev high 10.5
        bar(2, 11.3, 11.6, 11.1, 11.4),
    ]
    gaps = unfilled_gaps(bars, lookback=10)
    assert len(gaps) == 1 and gaps[0]["kind"] == "gap_up"
    bars.append(bar(3, 11.0, 11.1, 10.4, 10.6))  # fill
    assert unfilled_gaps(bars, lookback=10) == []


def test_last_swing_high_needs_right_confirm():
    bars = trend_bars(20)
    # 制造一个确认摆动高点
    bars[10]["h"] = 200.0
    idx, px = last_swing(bars, kind="high", left=2, right=2)
    assert idx == 10
    assert px == 200.0
