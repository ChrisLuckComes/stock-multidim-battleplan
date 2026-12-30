# -*- coding: utf-8 -*-
"""1% 固定风险账户曲线、跳空穿越止损、紧止损档解析。"""
import json
from pathlib import Path

from bt_us_short_day import (
    STOP_VARIANTS, _daily_exit, _exit_15m_same_day, bars_before_cutoff,
    normalize_15m_to_et, resolve_stop, simulate_fixed_risk_account,
    summarize_stop_trades,
)
from gates.us_short import STRUCT_STOP_ATR, zone_stop

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "mu_daily_2026-12-29.json"


def _bars_gap_stop():
    return [
        {"d": "2026-12-01", "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5},
        {"d": "2026-12-02", "o": 104.0, "h": 105.0, "l": 103.0, "c": 104.5},
        {"d": "2026-12-03", "o": 103.0, "h": 103.5, "l": 102.0, "c": 102.5},
    ]


def test_exact_stop_fills_at_stop_even_if_next_open_gaps_through():
    bars = _bars_gap_stop()
    px, j, why = _daily_exit(bars, 0, stop=102.0, t1=90.0, hold=3, gap_open=False)
    assert why == "stop"
    assert px == 102.0
    assert j == 1


def test_gap_open_stop_exits_at_open_not_stop():
    bars = _bars_gap_stop()
    px, j, why = _daily_exit(bars, 0, stop=102.0, t1=90.0, hold=3, gap_open=True)
    assert why == "stop_gap"
    assert px == 104.0
    assert j == 1


def test_gap_open_target_exits_at_open_when_gap_through_t1():
    bars = [
        {"d": "2026-12-01", "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0},
        {"d": "2026-12-02", "o": 94.0, "h": 95.0, "l": 93.0, "c": 94.5},
    ]
    px, j, why = _daily_exit(bars, 0, stop=110.0, t1=96.0, hold=3, gap_open=True)
    assert why == "t1_gap"
    assert px == 94.0
    assert j == 1


def test_same_day_stop_still_before_target():
    bars = [{"d": "2026-12-01", "o": 100.0, "h": 103.0, "l": 90.0, "c": 91.0}]
    px, j, why = _daily_exit(bars, 0, stop=102.0, t1=92.0, hold=3, gap_open=True)
    assert why == "stop"
    assert px == 102.0
    assert j == 0


def test_baseline_stop_keeps_noise_floor():
    spec = STOP_VARIANTS[0]
    fill, zone_high, atr = 100.0, 100.2, 10.0
    st = resolve_stop(spec, fill, zone_high, atr)
    assert st == zone_stop(zone_high, atr, STRUCT_STOP_ATR, entry=fill)
    assert st + 1e-12 >= fill + 0.25 * atr


def test_luk_entry_stop_can_be_tighter_than_noise_floor():
    spec = [v for v in STOP_VARIANTS if v["id"] == "luk_entry_010"][0]
    fill, zone_high, atr = 100.0, 101.0, 10.0
    st = resolve_stop(spec, fill, zone_high, atr)
    assert abs(st - 101.0) < 1e-12
    assert st < fill + 0.25 * atr


def test_fixed_pct_stop_is_relative_to_fill():
    spec = [v for v in STOP_VARIANTS if v["id"] == "fixed_1pct"][0]
    st = resolve_stop(spec, 200.0, 201.0, 8.0)
    assert abs(st - 202.0) < 1e-12


def test_fixed_risk_exact_stop_loses_about_one_percent():
    trades = [{
        "d": "2026-12-01", "exit_d": "2026-12-01", "sym": "MU",
        "fill": 100.0, "stop": 102.0, "ret": -0.02, "ret_gross": -0.02,
        "stop_pct": 0.02, "r": -1.0, "lev": 2.0,
        "etf_ret": -0.04,
    }]
    acct = simulate_fixed_risk_account(
        trades, risk_pct=0.01, start_equity=100000.0, capital_mode="etf")
    # ETF 止损 4%，1% 风险 ⇒ 占用 25% 资金，亏 4% ⇒ 账户约 -1%
    assert abs(acct["total_return"] + 0.01) < 1e-9
    assert acct["max_drawdown"] <= -0.01 + 1e-12


def test_gap_through_stop_loses_more_than_one_r():
    trades = [{
        "d": "2026-12-01", "exit_d": "2026-12-02", "sym": "MU",
        "fill": 100.0, "stop": 102.0, "ret": -0.04, "ret_gross": -0.04,
        "stop_pct": 0.02, "r": -2.0, "lev": 2.0,
        "etf_ret": -0.08,
    }]
    acct = simulate_fixed_risk_account(
        trades, risk_pct=0.01, start_equity=100000.0, capital_mode="etf")
    assert acct["total_return"] < -0.019
    stats = summarize_stop_trades(trades)
    assert stats["max_loss_r"] <= -2.0 + 1e-12


def test_cash_cap_prevents_notional_above_equity():
    trades = [{
        "d": "2026-12-01", "exit_d": "2026-12-01", "sym": "MU",
        "fill": 100.0, "stop": 100.05, "ret": -0.0005, "ret_gross": -0.0005,
        "stop_pct": 0.0005, "r": -1.0, "lev": 2.0,
        "etf_ret": -0.001,
    }]
    acct = simulate_fixed_risk_account(
        trades, risk_pct=0.01, start_equity=100000.0, capital_mode="etf")
    # 极窄止损本可放大仓位，但 ETF 资金上限 100%
    assert acct["end_equity"] >= 100000.0 * (1.0 - 0.001) - 1e-6
    assert acct["skipped_cash"] == 0


def test_overlapping_symbols_share_cash_and_compound():
    trades = [
        {"d": "2026-12-01", "exit_d": "2026-12-03", "sym": "MU",
         "fill": 100.0, "stop": 102.0, "ret": 0.02, "ret_gross": 0.02,
         "stop_pct": 0.02, "r": 1.0, "lev": 2.0, "etf_ret": 0.04},
        {"d": "2026-12-01", "exit_d": "2026-12-02", "sym": "AMD",
         "fill": 50.0, "stop": 51.0, "ret": -0.02, "ret_gross": -0.02,
         "stop_pct": 0.02, "r": -1.0, "lev": 2.0, "etf_ret": -0.04},
    ]
    acct = simulate_fixed_risk_account(
        trades, risk_pct=0.01, start_equity=100000.0, capital_mode="etf")
    assert acct["n_trades"] == 2
    exits = [row for row in acct["curve"] if row["event"] == "exit"]
    assert len(exits) == 2
    assert abs(exits[0]["equity"] - 99000.0) < 1e-6
    assert abs(acct["end_equity"] - 100000.0) < 1e-6


def test_mu_fixture_exists_for_replay_window():
    payload = json.loads(FIXTURE.read_text())
    days = [b["d"] for b in payload["bars"]]
    assert "2026-12-17" in days
    assert "2026-12-29" in days


def test_hold_one_day_ignores_next_open_gap():
    bars = _bars_gap_stop()
    px, j, why = _daily_exit(bars, 0, stop=102.0, t1=90.0, hold=1, gap_open=True)
    assert j == 0
    assert why == "time"
    assert px == 100.5


def test_utc_15m_converts_to_eastern_and_cutoff_1230():
    raw = [
        {"d": "2026-12-23 14:30", "o": 1, "h": 1, "l": 1, "c": 1},  # 09:30 ET
        {"d": "2026-12-23 17:15", "o": 1, "h": 1, "l": 1, "c": 1},  # 12:15 ET
        {"d": "2026-12-23 17:30", "o": 1, "h": 1, "l": 1, "c": 1},  # 12:30 ET
        {"d": "2026-12-23 20:45", "o": 1, "h": 1, "l": 1, "c": 1},  # 15:45 ET
    ]
    et = normalize_15m_to_et(raw)
    assert et[0]["d"] == "2026-12-23 09:30"
    kept = bars_before_cutoff(et, "12:30")
    assert [b["d"][11:] for b in kept] == ["09:30", "12:15"]
    close_kept = bars_before_cutoff(et, "16:00")
    assert close_kept[-1]["d"].endswith("15:45")


def test_same_day_15m_flattens_at_cutoff_close():
    sess = [
        {"d": "2026-12-23 10:00", "o": 100, "h": 100.5, "l": 99.5, "c": 100.2},
        {"d": "2026-12-23 12:15", "o": 99.0, "h": 99.2, "l": 98.4, "c": 98.6},
    ]
    px, why = _exit_15m_same_day(sess, 0, stop=103.0, t1=90.0)
    assert why == "cutoff_flat"
    assert px == 98.6


def test_same_day_15m_stop_before_target():
    sess = [{"d": "2026-12-23 10:00", "o": 100, "h": 103.5, "l": 90.0, "c": 91.0}]
    px, why = _exit_15m_same_day(sess, 0, stop=102.0, t1=92.0)
    assert why == "stop"
    assert px == 102.0
