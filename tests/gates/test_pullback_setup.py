# -*- coding: utf-8 -*-
"""回踩 setup：美股 15m 收回、A 股收盘止损、汇合、再入场、无前视扫描。"""
from gates.pullback_setup import (
    apply_to_plan, detect, detect_us_15m_reclaim, scan_history,
    structure_intact, trend_alignment,
)
from tests.gates.pb_synth import (
    downtrend_bounce_bars, trend_bars, with_ema9_dip_reclaim,
)
import open_playbook as OP
from gates.pullback_setup import attach_to_analysis
import rule123 as R


def _us_ready():
    bars = trend_bars(60, start_px=80.0, step=0.5)
    return with_ema9_dip_reclaim(bars, dip=4.0)


def test_us_daily_dip_reclaim_sets_pending_15m_stop_basis():
    bars = _us_ready()
    row = detect(bars, market="US")
    assert row["checks"]["dip_below_ema9"] is True
    assert row["checks"]["trend_aligned"] is True
    assert row["stop_confirm"] == "intrabar_or_15m_close_below_stop"
    assert row["eligible"] is True
    assert row["stop"] < row["entry"]
    assert row["stop_basis"] in (
        "today_dip_low_pending_15m", "recent_dip_low_pending_15m")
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
    bars = trend_bars(60, start_px=80.0, step=0.5)
    row = detect(bars, market="US")
    # 稳步上行未必天天跌破 9EMA；若近 5 日未跌破则不合格
    if not row["checks"]["dip_below_ema9"]:
        assert row["eligible"] is False
        assert "us_no_ema9_dip_reclaim" in row["reasons"]


def test_ashare_blocks_chase_breakout():
    bars = trend_bars(60, start_px=20.0, step=0.3)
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
    bars = with_ema9_dip_reclaim(trend_bars(60, start_px=20.0, step=0.25), dip=1.5)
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
    plan = apply_to_plan(
        {"mode": "line_pullback", "recommend": True, "setup": "pullback",
         "note": "旧回踩"},
        trend_bars(10), market="US")
    assert plan.get("pullback_deferred") == "bars_short"
    assert plan.get("recommend") is True


def test_sizing_attached_when_account_given():
    row = detect(_us_ready(), market="US", account=10000, risk_pct=0.015)
    if row["eligible"]:
        assert row["sizing"]["ok"] is True
        assert row["sizing"]["shares"] >= 1
        assert row["sizing"]["formula"].startswith("shares = floor")


def test_attach_syncs_authoritative_pullback():
    analysis = {"meta": {"market": "US", "account": 5000, "risk_pct": 0.015},
                "plan": {"recommend": True, "mode": "line_pullback"},
                "odds_recommend": {"entry": 10, "stop": 9}}
    attach_to_analysis(analysis, _us_ready(), market="US")
    assert analysis["plan"]["pullback_authority"] == "martin_luk"
    assert "pullback_setup" in analysis


def test_open_playbook_carries_execution_rule():
    us = OP.build(last=100.0, entry=98.0, stop=95.0, target=104.0, market="US")
    cn = OP.build(last=47.00, entry=46.58, stop=45.36, target=48.99, market="CN")
    assert us["execution_rule"]["market"] == "US"
    assert us["sizing_rule"] == "fixed_risk_div_stop_width"
    assert cn["execution_rule"]["market"] == "CN"
    assert cn["execution_rule"]["stop_confirm"] == "close"


def test_downtrend_bounce_over_ema9_is_not_long_pullback():
    bars = downtrend_bounce_bars()
    trend = trend_alignment(bars)
    row = detect(bars, market="US")
    assert trend["aligned"] is False
    assert row["eligible"] is False
    assert row["checks"]["trend_aligned"] is False
    assert any(str(x).startswith("trend_not_aligned") for x in row["reasons"])


def test_ashare_falling_knife_red_close_below_support_rejected():
    bars = with_ema9_dip_reclaim(trend_bars(60, start_px=20.0, step=0.25), dip=1.5)
    ema21 = detect(bars, market="CN")["checks"]["ema21"]
    bars[-1]["o"] = float(ema21) + 0.4
    bars[-1]["c"] = float(ema21) - 0.6
    bars[-1]["h"] = float(bars[-1]["o"]) + 0.1
    bars[-1]["l"] = float(bars[-1]["c"]) - 0.2
    row = detect(bars, market="CN")
    assert row["checks"]["falling_knife"] is True
    assert row["eligible"] is False
    assert "ashare_falling_knife_close_below_support" in row["reasons"]


def test_us_today_dip_uses_today_low_not_older_low():
    bars = trend_bars(60, start_px=80.0, step=0.5)
    # 先造一个更早、更深的无关低点
    bars[-4]["l"] = float(bars[-4]["c"]) - 8.0
    probe = detect(bars, market="US")
    ema9 = probe["checks"]["ema9"]
    bars[-1]["o"] = float(ema9) + 0.3
    bars[-1]["l"] = float(ema9) - 0.4
    bars[-1]["c"] = float(ema9) + 0.5
    bars[-1]["h"] = float(bars[-1]["c"]) + 0.2
    row = detect(bars, market="US")
    assert row["checks"]["today_dip_below_ema9"] is True
    if row["eligible"]:
        assert row["stop"] == bars[-1]["l"]
        assert row["stop_basis"] == "today_dip_low_pending_15m"
        assert row["stop"] > bars[-4]["l"]


def test_apply_to_plan_overrides_legacy_ma_pullback():
    bars = _us_ready()
    plan = {
        "mode": "line_pullback",
        "recommend": True,
        "setup": "pullback",
        "verdict": "沿线回踩(优先T1)",
        "buy_zone": {"anchor": "ema10", "level": 12.3,
                     "primary_lo": 12.0, "primary_hi": 13.0},
        "note": "沿线回踩EMA10",
    }
    out = apply_to_plan(plan, bars, market="US")
    assert out["pullback_authority"] == "martin_luk"
    if out["pullback_setup"]["eligible"]:
        assert out["mode"] == "line_pullback"
        assert out["recommend"] is True
        assert out["buy_zone"]["authority"] == "martin_luk"
        assert out["buy_zone"]["anchor"] == "ema9_reclaim"
        assert out["stop_plan"]["hard"] == out["pullback_setup"]["stop"]
    else:
        assert out["recommend"] is False
        assert out["pullback_legacy_superseded"] is True


def test_apply_to_plan_does_not_steal_breakout():
    bars = _us_ready()
    plan = {"mode": "platform_break", "recommend": True, "setup": "breakout",
            "buy_zone": {"level": 10}}
    out = apply_to_plan(plan, bars, market="US")
    assert out["mode"] == "platform_break"
    assert out["recommend"] is True
    assert out["pullback_skipped_for_breakout"] == "platform_break"


def test_plan_entry_marks_martin_luk_authority():
    bars = _us_ready()
    ev, bars2, _ = R.build_ev(bars, drop_live=False, ticker="TEST")
    if ev is None:
        return
    plan = R.plan_entry(bars2, ev, sym="TEST")
    assert plan.get("pullback_authority") == "martin_luk"
    assert "pullback_setup" in plan
    if plan.get("mode") == "line_pullback" and plan.get("recommend"):
        assert (plan.get("buy_zone") or {}).get("authority") == "martin_luk"
