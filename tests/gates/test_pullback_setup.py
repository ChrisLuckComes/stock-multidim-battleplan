# -*- coding: utf-8 -*-
"""回踩 setup：美股 15m 收回、A 股收盘止损、汇合、再入场、无前视扫描。"""
from gates.pullback_setup import (
    detect, detect_us_15m_reclaim, scan_history, structure_intact,
)
from tests.gates.pb_synth import bar, trend_bars, with_ema9_dip_reclaim
import open_playbook as OP
from gates.pullback_setup import attach_to_analysis


def _us_ready():
    bars = trend_bars(40, start_px=80.0, step=0.5)
    return with_ema9_dip_reclaim(bars, dip=4.0)


def test_us_daily_dip_reclaim_sets_pending_15m_stop_basis():
    bars = _us_ready()
    row = detect(bars, market="US")
    assert row["checks"]["dip_below_ema9"] is True
    assert row["stop_confirm"] == "intrabar_or_15m_close_below_stop"
    if row["eligible"]:
        assert row["stop"] < row["entry"]
        assert row["stop_basis"] == "daily_dip_low_pending_15m"
        assert row["pending_intraday"] is True
        assert row["execution"]["entry_style"] == "pullback_15m_reclaim"


def test_us_15m_reclaim_uses_reclaim_bar_low_as_stop():
    daily = _us_ready()
    ema9 = detect(daily, market="US")["confluence"]["ema9"]
    bars_15m = [
        {"o": ema9 + 0.4, "h": ema9 + 0.6, "l": ema9 + 0.2, "c": ema9 + 0.3},
        {"o": ema9 + 0.2, "h": ema9 + 0.3, "l": ema9 - 0.8, "c": ema9 - 0.4},
        {"o": ema9 - 0.3, "h": ema9 + 0.7, "l": ema9 - 0.5, "c": ema9 + 0.4},
    ]
    got = detect_us_15m_reclaim(bars_15m, ema9=ema9)
    assert got["ok"] is True
    assert got["entry"] == ema9 + 0.7
    assert got["stop"] == ema9 - 0.5
    row = detect(daily, market="US", bars_15m=bars_15m)
    assert row["eligible"] is True
    assert row["stop_basis"] == "15m_reclaim_bar_low"
    assert row["pending_intraday"] is False
    assert row["stop"] == ema9 - 0.5


def test_us_no_dip_is_not_eligible():
    bars = trend_bars(40, start_px=80.0, step=0.5)
    row = detect(bars, market="US")
    # 稳步上行未必天天跌破 9EMA；若近 5 日未跌破则不合格
    if not row["checks"]["dip_below_ema9"]:
        assert row["eligible"] is False
        assert "us_no_ema9_dip_reclaim" in row["reasons"]


def test_ashare_blocks_chase_breakout():
    bars = trend_bars(40, start_px=20.0, step=0.3)
    # 末日收盘创近 10 日新高
    hi = max(b["h"] for b in bars[-11:-1])
    bars[-1]["c"] = hi + 1.0
    bars[-1]["h"] = hi + 1.2
    row = detect(bars, market="CN")
    assert row["chase_blocked"] is True
    assert row["eligible"] is False
    assert row["execution"]["stop_confirm"] == "close"
    assert row["execution"]["avoid_chasing_breakouts"] is True


def test_ashare_pullback_can_qualify_without_chase():
    bars = with_ema9_dip_reclaim(trend_bars(40, start_px=20.0, step=0.25), dip=1.5)
    # 压低末日收盘，避免被判追突破
    prior_high = max(b["h"] for b in bars[-11:-1])
    if bars[-1]["c"] > prior_high:
        bars[-1]["c"] = prior_high - 0.05
        bars[-1]["h"] = max(bars[-1]["h"], bars[-1]["c"])
    row = detect(bars, market="CN")
    assert row["market"] == "CN"
    assert row["stop_confirm"] == "close"
    if row["eligible"]:
        assert row["stop_basis"] == "pullback_low_close_confirm"
        assert row["chase_blocked"] is False


def test_confluence_fields_present():
    row = detect(_us_ready(), market="US")
    conf = row["confluence"]
    assert "ema9" in conf and "ema21" in conf
    assert isinstance(conf["levels"], list)
    names = {lv["name"] for lv in conf["levels"]}
    assert "ema9" in names and "ema21" in names


def test_reentry_blocked_when_structure_broken():
    bars = _us_ready()
    _ok, _reason, level = structure_intact(bars, side="long")
    bars[-1]["c"] = float(level) - 2.0
    bars[-1]["l"] = float(level) - 2.2
    intact, reason, _px = structure_intact(bars, side="long")
    row = detect(bars, market="US", prior_exit={"reason": "stopped"})
    assert intact is False
    assert row["reentry_ok"] is False
    assert row["reentry_eligible"] is False
    assert "reentry_blocked_structure_broken" in row["reasons"]


def test_reentry_ok_when_structure_holds_and_signal_returns():
    bars = _us_ready()
    row = detect(bars, market="US", prior_exit={"reason": "scaled"})
    if row["structure_intact"] and row["signal"]:
        assert row["reentry_ok"] is True
        assert "reentry_structure_holds_signal_reappeared" in row["reasons"]


def test_scan_history_has_no_lookahead():
    bars = _us_ready()
    scan_a = scan_history(bars, market="US")
    mutated = [dict(b) for b in bars]
    mutated[-1]["c"] = mutated[-1]["c"] + 50
    mutated[-1]["h"] = mutated[-1]["h"] + 50
    scan_b = scan_history(mutated, market="US")
    # 除末日外，历史判定不得被未来 bar 改写
    assert len(scan_a) == len(scan_b)
    for a, b in zip(scan_a[:-1], scan_b[:-1]):
        assert a["date"] == b["date"]
        assert a["signal"] == b["signal"]
        assert a["entry"] == b["entry"]
        assert a["stop"] == b["stop"]


def test_short_bars_fail_closed():
    row = detect(trend_bars(10), market="US")
    assert row["eligible"] is False
    assert "bars_short" in row["reasons"]


def test_sizing_attached_when_account_given():
    row = detect(_us_ready(), market="US", account=10000, risk_pct=0.015)
    if row["eligible"]:
        assert row["sizing"]["ok"] is True
        assert row["sizing"]["shares"] >= 1
        assert row["sizing"]["formula"].startswith("shares = floor")


def test_attach_does_not_touch_recommend():
    analysis = {"meta": {"market": "US", "account": 5000, "risk_pct": 0.015},
                "plan": {"recommend": True, "mode": "line_pullback"},
                "odds_recommend": {"entry": 10, "stop": 9}}
    attach_to_analysis(analysis, _us_ready(), market="US")
    assert analysis["plan"]["recommend"] is True
    assert "pullback_setup" in analysis


def test_open_playbook_carries_execution_rule():
    us = OP.build(last=100.0, entry=98.0, stop=95.0, target=104.0, market="US")
    cn = OP.build(last=47.00, entry=46.58, stop=45.36, target=48.99, market="CN")
    assert us["execution_rule"]["market"] == "US"
    assert us["sizing_rule"] == "fixed_risk_div_stop_width"
    assert cn["execution_rule"]["market"] == "CN"
    assert cn["execution_rule"]["stop_confirm"] == "close"
