"""December 2026 real opening ranges. Projected EMA is a research control only."""
import pytest
from gates.pullback_live import confirm
from gates.session_brief import brief


@pytest.mark.parametrize("fast,slow,low,high,close,entry,stop,target,strict", [
    (128.1681,123.64,128.30,133.01,131.98,133.02,122.51,154.04,False),
    (157.7615,151.49,155.88,164.58,162.20,164.59,155.88,182.19,True),
    (159.5352,152.86,161.00,170.23,170.17,170.24,161.00,188.72,False),
])
def test_first_bar(fast,slow,low,high,close,entry,stop,target,strict):
    def check(level, px, goal=target):
        return confirm([(585,low,high,close)],level,slow,px,entry,stop,goal,None,9)

    if strict:
        assert "EMA9" in check(fast,entry)
    else:
        with pytest.raises(ValueError,match="未见"):
            check(fast,entry)
    projected = .8*fast + .2*close
    with pytest.raises(ValueError,match="等突破"):
        check(projected,high)
    with pytest.raises(ValueError,match="缺少止盈"):
        check(projected,entry,None)
    assert "EMA9" in check(projected,entry)


def test_shop_hang_limits_theoretical_cap():
    assert brief(dict(price=164.59,action="能买",hang_px=164.59,cap=166.404,
                      stop=155.88,target=182.19),"US") == "能买，164.59–164.60 美元"


@pytest.mark.parametrize("market,fast,slow,low,high,close,atr,expected", [
    ("CN",128.1681,123.64,128.30,133.01,131.98,10.508,133.02),
    ("US",157.7615,151.49,155.88,164.580001831,162.20,8.569,164.59),
    ("US",159.5352,152.86,161.00,170.2299957,170.17,8.841,170.24),
])
def test_auto_trigger(monkeypatch,market,fast,slow,low,high,close,atr,expected):
    from gates import pullback_live as pb
    monkeypatch.setattr(pb,"trend_alignment",lambda _: dict(aligned=True,ema9=fast,ema21=slow,ema50=slow))
    monkeypatch.setattr(pb,"atr14",lambda _: atr)
    bars = [(585,low,high,close)]
    plan = pb.setup_plan([],bars,market,9)
    assert plan["entry"] == expected
    assert plan["stop"] == (122.51 if market=="CN" else low)
    assert plan["target"] > plan["rr_ceiling"] >= expected
    assert pb.setup_plan([],bars+[(600,high,high+5,high+4)],market,9) == plan
    with pytest.raises(ValueError,match="已失守"):
        pb.setup_plan([],bars+[(600,low,high,close)],market,9)
    with pytest.raises(ValueError,match="上限"):
        pb.setup_plan([],bars,market,9,expected-.01)


def test_auto_live_wait_and_break(monkeypatch,capsys):
    import datetime as dt
    from types import SimpleNamespace
    from gates import pullback_live as pb
    et = pb._et_datetime
    monkeypatch.setattr(pb,"_et_datetime",lambda utc=None: et(utc) if utc else dt.datetime(2026,12,17,10,1))
    monkeypatch.setattr(pb,"fetch_us_15m_bars_ex",lambda code: (
        [dict(d="2026-12-17 22:30",l=155.88,h=164.58,c=162.20)],"yahoo",[]))
    monkeypatch.setattr(pb,"trend_alignment",lambda _: dict(aligned=True,ema9=157.76,ema21=151.49,ema50=149.78))
    monkeypatch.setattr(pb,"atr14",lambda _: 8.569)
    args=SimpleNamespace(asof=None,entry=None,stop=None,target=None,cap=None,ema=9,brief=True,json=False)
    row=dict(t="10:01",l=164,c=164.58)
    day=dict(code="SHOP",minutes=[row])
    assert pb.auto_live(day,[],"US",args) is None
    assert "等突破至 164.59" in capsys.readouterr().out
    row["c"]=164.59
    assert pb.auto_live(day,[],"US",args)["entry"] == 164.59
    row["l"]=155
    assert pb.auto_live(day,[],"US",args) is None
