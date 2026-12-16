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
