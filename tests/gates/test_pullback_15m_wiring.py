# -*- coding: utf-8 -*-
"""美股 pullback 15m 接入：按美股交易日切片、回踩日锚、两处调用透传、重判不沿用。"""
import rule123 as R
from gates import pullback_setup as PB
from tests.gates.pb_synth import trend_bars, with_ema9_dip_reclaim


def _us_daily():
    bars = trend_bars(60, start_px=80.0, step=0.5)
    return with_ema9_dip_reclaim(bars, dip=4.0)


def _m15_bar(stamp, ema9, high_off, low_off, close_off):
    return {
        "d": stamp,
        "o": ema9 + 0.1,
        "h": ema9 + high_off,
        "l": ema9 + low_off,
        "c": ema9 + close_off,
    }


def _multi_day_15m(ema9):
    """两段跨北京日期的美股交易日 15m，各自含一根收回 K。"""
    return [
        # 美股 12-23：北京 12-23 22:30 ~ 12-24 05:00（跨北京日期）
        _m15_bar("2026-12-23 22:30", ema9, 0.2, -0.3, -0.2),
        _m15_bar("2026-12-24 04:45", ema9, 1.46, -1.11, 0.40),
        # 美股 12-28：北京 12-28 22:30 ~ 12-29 05:00（前 20 根带北京 12-29 前缀）
        _m15_bar("2026-12-29 00:15", ema9, 1.35, -1.04, 0.35),
        # 美股 12-29：北京 12-29 22:30 ~ 12-30 05:00（目标交易日）
        _m15_bar("2026-12-29 22:45", ema9, 1.56, -1.22, 0.44),
        _m15_bar("2026-12-30 04:45", ema9, 0.2, -0.3, -0.2),
    ]


def test_prepare_us_15m_slices_by_us_trade_date_not_bj_date():
    daily = _us_daily()
    ema9 = PB.detect(daily, market="US")["confluence"]["ema9"]
    seg = PB.prepare_us_15m(daily, _multi_day_15m(ema9), dip_date="2026-12-29")
    assert len(seg) == 2
    assert [b["d"] for b in seg] == ["2026-12-29 22:45", "2026-12-30 04:45"]
    got = PB.detect_us_15m_reclaim(seg, ema9)
    assert got["ok"] is True
    assert round(got["entry"], 4) == round(ema9 + 1.56, 4)
    assert round(got["stop"], 4) == round(ema9 - 1.22, 4)


def test_detect_exposes_dip_date_and_prepare_follows_dip_not_basis():
    daily = _us_daily()
    # 让末日不跌破 EMA9，回踩落在倒数第 2 根；基准日（末根）不同。
    ema9 = PB.detect(daily, market="US")["confluence"]["ema9"]
    daily[-1]["o"] = max(daily[-1]["o"], ema9 + 0.05)
    daily[-1]["l"] = max(daily[-1]["l"], ema9 + 0.05)
    daily[-2]["d"] = "2026-12-29"
    daily[-1]["d"] = "2026-12-30"
    row = PB.detect(daily, market="US")
    assert row["dip_date"] == "2026-12-29"
    assert row["dip_index"] == len(daily) - 2
    seg = PB.prepare_us_15m(daily, _multi_day_15m(ema9))
    assert [b["d"] for b in seg] == ["2026-12-29 22:45", "2026-12-30 04:45"]


def test_attach_to_analysis_recomputes_when_15m_supplied(monkeypatch):
    daily = _us_daily()
    daily[-1]["d"] = "2026-12-29"
    ema9 = PB.detect(daily, market="US")["confluence"]["ema9"]
    seg = PB.prepare_us_15m(daily, _multi_day_15m(ema9), dip_date="2026-12-29")
    # 模拟 evaluate 已把日线口径的 Martin Luk 回踩写进 plan。
    plan = {"mode": "wait", "recommend": False, "setup": "wait"}
    PB.apply_to_plan(plan, daily, market="US")
    assert plan["pullback_setup"]["pending_intraday"] is True
    assert plan["pullback_authority"] == "martin_luk"
    note_before = plan["note"]
    analysis = {"meta": {"market": "US"}, "plan": plan}
    payload = PB.attach_to_analysis(analysis, daily, market="US", bars_15m=seg)
    assert payload["intraday"]["ok"] is True
    assert payload["stop_basis"] == "15m_reclaim_bar_low"
    assert payload["pending_intraday"] is False
    assert plan["buy_zone"]["hard_stop"] == round(payload["stop"], 4)
    assert plan["note"].count("回踩以 Martin Luk 为准") == 1
    assert note_before != plan["note"]


def test_plan_entry_passes_15m_through(monkeypatch):
    from tests.entry.test_t0_passthrough import t0_series
    ev, bb, _ = R.build_ev(t0_series(), drop_live=False, ticker="UAL")
    assert ev is not None
    seen = []
    orig = PB.apply_to_plan

    def _spy(result, *args, **kwargs):
        seen.append(kwargs.get("bars_15m"))
        return orig(result, *args, **kwargs)

    monkeypatch.setattr(PB, "apply_to_plan", _spy)
    R.plan_entry(bb, ev, sym="UAL")
    assert seen and seen[-1] is None
    seg = [{"d": "2026-12-29 22:45", "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5}]
    R.plan_entry(bb, ev, sym="UAL", pullback_bars_15m=seg)
    assert seen[-1] is seg


def test_fetch_us_15m_bars_fail_closed(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("Yahoo 403")
    monkeypatch.setattr(R, "bars_from_yahoo_min", _boom)
    monkeypatch.setattr(PB, "bars_from_xueqiu_15m", _boom)
    monkeypatch.setattr(R, "bars_from_em_us", _boom)
    assert PB.fetch_us_15m_bars("UAL") == []
    bars, src, errs = PB.fetch_us_15m_bars_ex("UAL")
    assert bars == [] and src is None and len(errs) == 3


def test_fetch_us_15m_bars_ex_falls_back_to_xueqiu(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("Yahoo 403")
    fake = [{"d": "2026-12-29 22:45", "o": 107.6, "h": 107.57,
             "l": 106.926, "c": 107.57, "v": 100}]
    monkeypatch.setattr(R, "bars_from_yahoo_min", _boom)
    monkeypatch.setattr(PB, "bars_from_xueqiu_15m", lambda *a, **k: fake)
    bars, src, errs = PB.fetch_us_15m_bars_ex("UAL")
    assert bars == fake and src == "xueqiu" and errs == ["yahoo=RuntimeError"]


def test_bars_from_xueqiu_15m_shifts_end_to_start(monkeypatch):
    import datetime
    import json
    import urllib.request

    end_ms = int(datetime.datetime(2026, 12, 29, 23, 0).timestamp() * 1000)
    payload = {"data": {
        "column": ["timestamp", "volume", "open", "high", "low", "close"],
        "item": [[end_ms, 46434, 106.9686, 107.57, 106.926, 107.57]],
    }}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    class _Opener:
        def __init__(self, *a, **k):
            pass

        def open(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(urllib.request, "build_opener", _Opener)
    bars = PB.bars_from_xueqiu_15m("UAL")
    assert len(bars) == 1
    assert bars[0]["d"] == "2026-12-29 22:45"   # 结束 23:00 → 开始 22:45，对齐 Yahoo
    assert bars[0]["h"] == 107.57 and bars[0]["l"] == 106.926
