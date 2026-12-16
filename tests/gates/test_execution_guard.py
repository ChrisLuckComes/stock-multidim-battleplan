"""2026-12-16 审查回归：硬约束不能被后道改写。"""
import gates.session_decide as sd
import gates.us_session_decide as ud
from gates.us_short_watch import _verdict
from probe_intraday import aggregate_5m
from tests.us_wyckoff_fixtures import with_verified_markup


def _cn(price, **kw):
    day = {"code": "000001", "name": "测试", "pre": kw.pop("pre", 10.0),
           "minutes": [{"t": "09:31", "o": price, "c": price, "v": 10000, "avg": price}]}
    summary = {"last": {"c": price, "avg": price}}
    return sd.decide(day, summary, pulse_enabled=False, **kw)


def test_cn_noise_does_not_buy_through_broken_stop():
    out = _cn(9.4, entry=10, stop=9.5, target=11.5, atr=0.4)
    assert out["action"] != "能买"
    assert float(out.get("stop") or 9.5) >= 9.5 - 1e-9


def test_cn_explicit_cap_beats_near_zone():
    out = _cn(10.1, entry=9.8, stop=9.2, target=12, atr=0.3, cap=10, pre=10)
    assert out["action"] != "能买"


def test_us_second_look_cannot_cross_explicit_cap():
    mins = [{"t": "09:31", "o": 101, "h": 101, "l": 100, "c": 101,
             "v": 1000, "avg": 101}]
    day = {"code": "NVDA", "name": "NVDA", "date": "2026-12-16",
           "pre": 100, "minutes": mins}
    out = with_verified_markup(ud.decide_us)(
        day, {"last": mins[-1]}, 100, 98, 110, cap=100, atr=2,
        pulse_enabled=False)
    assert out["action"] != "能买"


def test_us_size_does_not_force_one_share_without_cash():
    assert ud.size_for_us(101, 99, account=100)["qty"] == 0


def test_incomplete_five_minute_bucket_is_dropped():
    bars = aggregate_5m([{"t": "09:46", "o": 10, "h": 10.15, "l": 10, "c": 10.15, "v": 1}],
                        "2026-12-16")
    assert bars == []


def test_short_without_etf_quote_is_not_actionable():
    grade, why = _verdict({
        "ctx_name": "头肩顶",
        "ctx_alive": True,
        "etf": {"code": "SOXS", "error": "无报价"},
        "main_cands": [{"name": "反抽", "rr": 2, "entry": 100, "target1": 90}],
    })
    assert grade == "不推荐"
    assert "报价" in why


def test_trial_r_cap_is_looser_than_one_point_five_and_explicit_cap_wins():
    loose = ud.resolve_cap_us(100, 96, 104, None, 100, 2, rr_min=0.8)
    tight = ud.resolve_cap_us(100, 96, 104, None, 100, 2)
    assert loose > 100
    assert tight < 100
    pinned = ud.resolve_cap_us(100, 96, 104, 99, 100, 2, rr_min=0.8)
    assert abs(pinned - 99) < 1e-9


def test_flat_zero_volume_tape_cannot_buy():
    mins = [{"t": "09:31", "o": 10, "h": 10, "l": 10, "c": 10, "v": 0}]
    day = {"code": "NVDA", "name": "NVDA", "date": "2026-12-16",
           "pre": 10, "minutes": mins, "quote_fresh": True}
    out = with_verified_markup(ud.decide_us)(
        day, {"last": mins[-1]}, 10, 9, 12, atr=0.4, pulse_enabled=False)
    assert out["action"] != "能买"
    assert "成交量" in out["reason"]


def test_regular_tape_is_not_marked_stale():
    from gates.us_overnight import apply_night_quote
    flat = {"minutes": [{"t": "09:31", "o": 1, "h": 1, "l": 1, "c": 1, "v": 0}]}
    apply_night_quote(flat, "NVDA", allow=False)
    assert flat["quote_fresh"] is False
    live = {"minutes": [{"t": "09:31", "o": 1, "h": 2, "l": 1, "c": 1.5, "v": 10}]}
    apply_night_quote(live, "NVDA", allow=False)
    assert live["quote_fresh"] is True


def test_short_window_vacuum_is_not_labeled_120_days():
    bars = [{"d": "2026-01-%02d" % (i + 1), "o": 8, "h": 8, "l": 8, "c": 8, "v": 1}
            for i in range(20)]
    _t, tag = sd._cn_resistance("600000", 10.0, 0.5, bars=bars,
                                session_date="2026-02-01")
    assert "真空" in tag
    assert "120" not in tag
    bars[-1]["h"] = 12
    kept, kept_tag = sd._cn_resistance("600000", 10.0, 0.5, bars=bars,
                                       session_date="2026-02-01")
    assert abs(kept - 12) < 1e-6
    assert "真空" not in kept_tag


def test_quote_mismatch_and_unrejected_bounce_are_not_executable():
    base = {
        "ctx_name": "头肩顶",
        "ctx_alive": True,
        "close": 100,
        "main_cands": [{"name": "反抽R1不过空", "rr": 2, "entry": 100, "target1": 90}],
    }
    grade, why = _verdict(dict(base, etf={"code": "SOXS", "ref": 10, "quote_basis": False}))
    assert grade == "不推荐"
    assert "同一交易日" in why
    grade, _why = _verdict(dict(base, etf={"code": "SOXS", "ref": 10},
                                bounce_rejected=False))
    assert grade.endswith("等拒绝")
    assert grade not in ("推荐", "推荐(优先)")


def test_upward_need_does_not_get_full_fill_odds():
    from battle_analyze import _attain_rate
    up, src = _attain_rate({"entry": 108, "need_pct": 8}, None)
    down, _src = _attain_rate({"entry": 99, "need_pct": -1}, None)
    assert up <= 0.05
    assert "需涨" in src
    assert down > 0.8


def test_breakout_primary_does_not_pick_below_zone():
    from battle_analyze import pick_recommend
    z = {"mode": "platform_break", "primary_lo": 20.81, "primary_hi": 22.0,
         "struct_stop": 19.5, "hard_stop": 19.5}
    deep = {"entry": 20.64, "stop": 19.5, "t1_used": 23.0, "r1": 3.0,
            "prehang": True, "risk_atr": 0.8, "need_pct": -1.0}
    inside = {"entry": 21.0, "stop": 19.5, "t1_used": 23.5, "r1": 2.0,
              "prehang": True, "risk_atr": 0.8, "need_pct": 0.0}
    got = pick_recommend([deep, inside], z, us=False, bars=None)
    assert got["entry"] == 21.0
    pull = pick_recommend([deep], dict(z, mode="line_pullback"), us=False, bars=None)
    assert pull["entry"] == 20.64


def test_losing_modes_stay_visible_but_are_not_auto_buys():
    from gates.ash_breadth import apply_tactic_payoff_gate
    line = apply_tactic_payoff_gate(
        {"mode": "line_pullback", "recommend": True, "note": ""}, "2026-08-12")
    assert line["mode"] == "line_pullback"
    assert line["recommend"] is False
    assert line["execution_block"]
    flag = apply_tactic_payoff_gate(
        {"mode": "flag_tl_break", "recommend": True}, "2026-08-12")
    assert flag["recommend"] is False
    strong = apply_tactic_payoff_gate(
        {"mode": "downtrend_tl_break", "recommend": True}, "2026-08-12")
    weak = apply_tactic_payoff_gate(
        {"mode": "ma_reclaim_break", "recommend": True}, "2026-07-23")
    assert strong["recommend"] is True
    assert weak["recommend"] is False
    assert weak["mode"] == "ma_reclaim_break"
