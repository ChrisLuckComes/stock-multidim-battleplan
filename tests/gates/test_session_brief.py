from gates.session_brief import brief


def test_buy_band():
    d = dict(action="能买",price=100,stop=96,target=110.02,cap=110)
    assert brief(d,"US") == "能买，100.00–101.60 美元"
    assert brief(dict(d, hang_px=100),"US") == "能买，100.00–100.01 美元"
    assert brief(dict(d,cap=100),"US") == "能买，100.00 美元"
    assert brief(dict(d,stop_exec=95,vwap=100),"CN",6,.015) == "能买，100.00–101.00 元"
    assert brief(dict(d,vwap=95),"CN",6,.015) == "能买，100.00–100.70 元"


def test_no_false_range():
    d = dict(action="能买",price=100,stop=96,target=110,cap=110)
    for changes in [dict(action="不买"),dict(size={"qty":0}),dict(target=None),
                    dict(cap=99),dict(target=105),dict(stale_quote_authorized=True),
                    dict(channel_source="test",channel_stop=95,channel_target=120,limit_buy=98)]:
        assert brief(dict(d,**changes),"US") == "不买"
