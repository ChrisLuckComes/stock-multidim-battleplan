# -*- coding: utf-8 -*-
"""15m 受阻确认、紧止损、1% 风险仓位、截止闸、盯盘状态。"""
from datetime import datetime
from zoneinfo import ZoneInfo

from gates.us_short import (
    DEFAULT_SLEEP_CUTOFF_ET, FLATTEN_NOTE, detect_15m_rejection,
    is_15m_reject_bar, plan_levels, reject_bar_stop, size_short_etf_fixed_risk,
)
from gates.us_short_watch import _verdict, actionable
from gates.us_short import plan_levels as plan_levels_again

ET = ZoneInfo("America/New_York")


def _bar(hhmm, o, h, l, c, day="2026-12-23"):
    return {"d": "%s %s" % (day, hhmm), "o": o, "h": h, "l": l, "c": c, "v": 1}


def test_reject_bar_yin_or_failed_high():
    assert is_15m_reject_bar(_bar("10:00", 100, 101, 99, 99.5))
    assert is_15m_reject_bar(_bar("10:00", 100, 102, 99, 100.0))
    assert not is_15m_reject_bar(_bar("10:00", 100, 101, 99.8, 100.8))


def test_reject_stop_is_high_plus_tenth_percent():
    assert abs(reject_bar_stop(200.0) - 200.2) < 1e-12


def test_detect_confirms_rejection_inside_zone_before_cutoff():
    bars = [
        _bar("09:30", 96.0, 96.5, 95.5, 96.2),
        _bar("10:00", 99.0, 99.4, 96.8, 98.6),  # 进区后收阴
        _bar("10:15", 98.5, 98.8, 97.9, 98.0),
    ]
    det = detect_15m_rejection(
        bars, 97.5, 100.0, 90.0, cutoff_et="13:00",
        now_et=datetime(2026, 12, 23, 10, 20, tzinfo=ET),
        session_date="2026-12-23", completed_only=False)
    assert det["state"] == "confirmed"
    assert det["entry"] == 98.6
    assert abs(det["stop"] - 99.4 * 1.001) < 1e-9
    assert det["stop"] > det["entry"] > 90.0


def test_detect_waits_when_in_zone_without_reject():
    bars = [
        _bar("09:30", 96.0, 96.4, 95.8, 96.1),
        _bar("10:00", 97.6, 98.4, 97.5, 98.2),  # 阳线且收在高位
    ]
    det = detect_15m_rejection(
        bars, 97.5, 100.0, 90.0, cutoff_et="13:00",
        now_et=datetime(2026, 12, 23, 10, 20, tzinfo=ET),
        live_px=98.2, session_date="2026-12-23", completed_only=False)
    assert det["state"] == "wait_reject"
    assert "等 15m 受阻" in det["reason"]


def test_detect_gap_above_zone_is_not_a_bounce():
    bars = [_bar("09:30", 101.0, 102.0, 100.5, 101.2)]
    det = detect_15m_rejection(
        bars, 97.5, 100.0, 90.0, session_date="2026-12-23",
        completed_only=False)
    assert det["state"] == "gap_above"


def test_cutoff_suppresses_new_entry_even_if_reject_exists():
    bars = [
        _bar("09:30", 96.0, 96.5, 95.5, 96.2),
        _bar("10:00", 99.0, 99.4, 96.8, 98.6),
    ]
    det = detect_15m_rejection(
        bars, 97.5, 100.0, 90.0, cutoff_et=DEFAULT_SLEEP_CUTOFF_ET,
        now_et=datetime(2026, 12, 23, 13, 5, tzinfo=ET),
        session_date="2026-12-23", completed_only=False)
    assert det["state"] == "cutoff"
    assert "不隔夜" in det["reason"]
    assert FLATTEN_NOTE.startswith("不隔夜")


def test_fixed_risk_etf_size_caps_cash_and_uses_leverage():
    sized = size_short_etf_fixed_risk(
        100000, 0.01, 100.0, 101.0, 2.0, etf_entry=20.0, cash=100000)
    # 正股止损 1%，2x ETF 止损 2%，1% 风险 ⇒ ETF 资金 50% 账户
    assert sized["ok"]
    assert abs(sized["budget"] - 1000.0) < 1e-9
    assert abs(sized["etf_capital"] - 50000.0) < 1e-6
    assert sized["etf_shares"] == 2500
    tight = size_short_etf_fixed_risk(
        10000, 0.01, 100.0, 100.05, 2.0, etf_entry=10.0, cash=10000)
    assert tight["capped_by"] in ("cash", "account")
    assert tight["etf_capital"] <= 10000 + 1e-6


def test_watch_states_wait_confirm_and_cutoff():
    base = {
        "sym": "MU", "ctx_name": "头肩顶", "ctx_alive": True, "ctx_age": 5,
        "close": 99.0, "t1": 90.0,
        "main_cands": [{"name": "反抽阻力不过空", "rr": 2.0, "entry": 100.0,
                        "stop": 103.0, "target1": 90.0, "zone_low": 97.5,
                        "zone_high": 100.0}],
        "zone_low": 97.5, "zone_high": 100.0, "zone_valid": True,
        "etf": {"code": "MUZ", "ref": 20.0, "quote_basis": True},
        "rr_ladder": [(1.5, 98.0)],
    }
    wait = dict(base, m15_exec={"state": "wait_reject",
                                "reason": "价格进入反抽区，等 15m 受阻 K 线确认"})
    tier, why = _verdict(wait)
    assert tier == "推荐·等15m受阻"
    assert "等 15m 受阻" in why
    assert not actionable(dict(wait, verdict=tier, quote_fresh=True))

    ok = dict(base, m15_exec={"state": "confirmed", "entry": 98.6, "stop": 99.5,
                              "size": {"etf_shares": 12}})
    tier2, why2 = _verdict(ok)
    assert tier2 in ("推荐", "推荐(优先)")
    assert "15m 受阻已确认" in why2
    assert actionable(dict(ok, verdict=tier2, quote_fresh=True))

    cut = dict(base, m15_exec={"state": "cutoff", "reason": "已过截止时刻"})
    tier3, why3 = _verdict(cut)
    assert tier3 == "盯盘"
    assert "不隔夜" in why3
    assert not actionable(dict(cut, verdict=tier3, quote_fresh=True))


def test_plan_levels_fields_stay_backward_compatible():
    bars = []
    px = 100.0
    for i in range(40):
        px = 100 + i * 0.3
        bars.append({"d": "2026-06-%02d" % (i + 1) if i < 30 else "2026-07-%02d" % (i - 29),
                     "o": px - 0.2, "h": px + 0.8, "l": px - 0.8, "c": px, "v": 1000})
    pl = plan_levels(bars, bars[-1]["c"])
    for key in ("atr", "t1", "t2", "rebound", "zone_low", "zone_high",
                "zone_valid", "stop", "broken"):
        assert key in pl
    assert plan_levels_again is plan_levels
