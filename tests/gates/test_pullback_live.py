import datetime as dt
import pytest
from gates import pullback_live as pb


def test_plan_risk_bound():
    from tests.gates.pb_synth import trend_bars, with_ema9_dip_reclaim
    from gates.pullback_setup import detect
    setup = detect(with_ema9_dip_reclaim(trend_bars(60, start_px=80, step=.5), dip=4))
    plan = setup["next_session_15m"]
    cap = plan["max_price_1_5r"]
    assert plan["target"] - cap == pytest.approx(1.5 * (cap - plan["stop"]))


def check(rows, px=101, target=110, cap=102):
    return pb.confirm(rows, 99, 97, px, 100, 96, target, cap)


def test_reclaim():
    assert "EMA9" in check([(585, 98, 100, 100)])
    assert "EMA21" in check([(585, 96, 100, 98)])


@pytest.mark.parametrize("px,target,cap", [(100,110,102), (101,108,102), (101,110,100)])
def test_wait(px, target, cap):
    with pytest.raises(ValueError):
        check([(585,98,100,100)], px, target, cap)


def test_invalidated():
    with pytest.raises(ValueError):
        check([(585,98,100,100), (600,97,102,101)])


def test_cn_partial():
    rows = [dict(t="09:%02d" % m, l=98, h=100, c=100) for m in range(31,47)]
    day = dict(minutes=rows, date="2026-12-31")
    now = dt.datetime(2026,12,31,9,46)
    assert list(pb.completed(day,"CN",now)) == [(585,98,100,100)]
    rows.pop()
    assert not list(pb.completed(day,"CN",now))


def test_us_cross_midnight(monkeypatch):
    monkeypatch.setattr(pb,"fetch_us_15m_bars_ex",lambda code: (
        [dict(d="2027-01-01 00:00",l=98,h=100,c=100)],"yahoo",[]))
    day = dict(minutes=[dict(t="11:16")],code="TEST")
    assert list(pb.completed(day,"US",dt.datetime(2026,12,31,11,16))) == [(675,98,100,100)]


def test_requested_line_only():
    rows = [(585,96,100,98)]
    with pytest.raises(ValueError, match="未见"):
        pb.confirm(rows,99,97,101,100,96,110,102,9)
    assert "EMA21" in pb.confirm(rows,99,97,101,100,96,110,102,21)
    rows.append((600,99.1,100,99.9))
    assert "EMA9" in pb.confirm(rows,99,97,101,100,96,110,102,9)
    with pytest.raises(ValueError, match="100.01"):
        pb.confirm(rows,99,97,100,100,96,110,102,9)


def test_stock_only_defaults():
    import inspect
    from gates.session_decide import decide
    from gates.us_session_decide import decide_us
    for fn in (decide, decide_us):
        assert inspect.signature(fn).parameters["pulse_enabled"].default is False
