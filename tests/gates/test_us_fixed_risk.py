# -*- coding: utf-8 -*-
"""固定风险 / 止损宽度仓位，以及美股 vs A 股执行语义。"""
from gates.us_fixed_risk import (
    ashare_close_stop_rule, size_from_risk, stop_width_pct,
    us_15m_reclaim_rule,
)
from probe_intraday import us_lots


def test_stop_width_pct():
    assert abs(stop_width_pct(100, 95) - 0.05) < 1e-12
    assert stop_width_pct(100, 100) is None


def test_narrow_stop_gets_more_shares_than_wide_stop():
    narrow = size_from_risk(10000, 0.015, 100, 98)   # 2% stop
    wide = size_from_risk(10000, 0.015, 100, 90)     # 10% stop
    assert narrow["ok"] and wide["ok"]
    assert narrow["shares"] > wide["shares"]
    # shares = floor(budget / width) = floor(150 / 2) = 75
    assert narrow["shares"] == 75
    assert wide["shares"] == 15
    assert abs(narrow["position_notional"] - 150 / 0.02) < 1e-6


def test_secondary_setup_scales_down():
    primary = size_from_risk(10000, 0.015, 50, 48, setup="primary")
    secondary = size_from_risk(10000, 0.015, 50, 48, setup="secondary")
    assert secondary["shares"] == primary["shares"] // 2 or secondary["shares"] < primary["shares"]
    assert secondary["scale"] == 0.5


def test_cash_and_account_caps():
    sized = size_from_risk(10000, 0.015, 100, 99, cash=250)
    assert sized["shares"] <= 2
    assert sized["capped_by"] in ("cash", "account", None) or sized["shares"] == 2


def test_invalid_inputs_zero_shares():
    assert size_from_risk(10000, 0.015, 100, 100)["shares"] == 0
    assert size_from_risk(None, 0.015, 100, 95)["shares"] == 0


def test_ultra_narrow_stop_cannot_exceed_account_without_cash():
    # 002916 类：止损宽约 0.037%，公式名义会远超账户。
    sized = size_from_risk(10000, 0.015, 380.00, 379.86)
    assert sized["shares"] <= int(10000 / 380.00)
    assert sized["sized_notional"] <= 10000 + 1e-9
    assert sized["capped_by"] == "account"
    explicit = size_from_risk(10000, 0.015, 380.00, 379.86, max_notional=2000)
    assert explicit["sized_notional"] <= 2000 + 1e-9
    assert explicit["capped_by"] == "max_notional"


def test_formula_matches_us_lots_when_not_forced_min_one():
    # us_lots 在 cap>=1 时至少给 1 股；宽度足够时两者股数应一致。
    account, entry, stop, rp = 5000.0, 25.0, 24.0, 0.015
    sized = size_from_risk(account, rp, entry, stop)
    lots = us_lots(account, entry, stop, risk_pct=rp)
    assert sized["shares"] == lots


def test_us_and_ashare_execution_semantics_are_distinct():
    us = us_15m_reclaim_rule()
    cn = ashare_close_stop_rule()
    assert us["stop_basis"] == "15m_reclaim_bar_low"
    assert us["enter_on_15m_breakout_after_reclaim"] is True
    assert us["do_not_exit_on_index_noise_if_stop_untouched"] is True
    assert us["reentry_if_structure_holds_and_signal_reappears"] is True
    assert cn["avoid_chasing_breakouts"] is True
    assert cn["stop_confirm"] == "close"
    assert cn["t_plus_1_no_same_day_stop_leg"] is True
    assert us["market"] != cn["market"]
