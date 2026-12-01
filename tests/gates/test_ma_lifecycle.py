# -*- coding: utf-8 -*-
"""均线生命周期四阶段方向主闸（ma_lifecycle · 2026-12-01）回归。

覆盖：日线四阶段判据、周线10/30/40聚合、日线+周线双确认、样本不足放行、
方向闸覆盖现役战法（冲突以新规则为主）、阶段4空仓/做空、关开关不干预。
"""
from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import gates.ma_lifecycle as ML  # noqa: E402
from gates.ma_lifecycle import (  # noqa: E402
    NEAR_LONG_BAND,
    PERIODS,
    TOP_SEPARATION,
    apply_lifecycle_gate,
    apply_lifecycle_to_session,
    classify,
    classify_single,
    resample_weekly,
)


def _bars(n, fn, start="2024-01-01"):
    d0 = dt.date.fromisoformat(start)
    out = []
    for i in range(n):
        c = fn(i)
        out.append({"d": (d0 + dt.timedelta(days=i)).isoformat(),
                    "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6})
    return out


def _uptrend(n=600):
    return _bars(n, lambda i: 10.0 + 0.08 * i)


def _downtrend(n=600):
    return _bars(n, lambda i: 90.0 - 0.08 * i)


def _bottom(n=600):
    import math
    return _bars(n, lambda i: 20.0 + 0.4 * math.sin(i / 10.0))


def _top(n=600):
    return _bars(n, lambda i: 10.0 + 0.10 * i if i < 590
                 else max(60.0, 69.0 - (i - 590) * 3.0))


def _above_ma(n=600):
    """P2 次级档样本：长期下跌 → 低位窄幅震荡（三线仍非多头排列）→ 尾段拉到 MA50 上方。

    语义＝老罗 2026-12-01 追加档：「在均线之上就可做，优先级次于多头排列」。
    """
    import math

    def path(i):
        if i < 500:
            return 100.0 - 0.13 * i
        if i < 580:
            return 35.0 + 2.5 * math.sin((i - 500) / 9.0)
        base = 35.0 + 2.5 * math.sin((580 - 500) / 9.0)
        return base + (i - 579) * 0.5

    return _bars(n, path)


# ── 周期参数 ──────────────────────────────────────────────────────────────
def test_periods_match_rule():
    assert PERIODS["day"] == (50, 150, 200)
    assert PERIODS["week"] == (10, 30, 40)


# ── 单周期四阶段 ──────────────────────────────────────────────────────────
def test_day_uptrend():
    r = classify_single(_uptrend(), "day")
    assert r["ok"] and r["stage"] == "uptrend" and r["action"] == "long"
    assert r["slope_mid"] > 0 and r["slope_long"] > 0


def test_day_downtrend():
    r = classify_single(_downtrend(), "day")
    assert r["ok"] and r["stage"] == "downtrend" and r["action"] == "flat_or_short"
    assert r["slope_mid"] < 0 and r["slope_long"] < 0


def test_day_bottom():
    r = classify_single(_bottom(), "day")
    assert r["ok"] and r["stage"] == "bottom" and r["action"] == "none"


def test_day_top():
    r = classify_single(_top(), "day")
    assert r["ok"] and r["stage"] == "top" and r["action"] == "none"


def test_short_sample_unknown():
    r = classify_single(_bars(100, lambda i: 10 + 0.05 * i), "day")
    assert not r["ok"] and r["stage"] is None


# ── 周线聚合 ──────────────────────────────────────────────────────────────
def test_weekly_resample():
    w = resample_weekly(_bars(600, lambda i: 10 + 0.05 * i))
    assert len(w) >= 60
    assert w[0]["d"] <= w[-1]["d"]
    assert all(x["c"] >= x["l"] and x["c"] <= x["h"] for x in w)


def test_week_periods_used():
    w = resample_weekly(_uptrend())
    r = classify_single(w, "week")
    assert r["ok"] and r["stage"] == "uptrend"


# ── 双确认 ────────────────────────────────────────────────────────────────
def test_both_up_allow_long():
    r = classify(_uptrend())
    assert r["ok"] and r["allow_long"] and r["stage"] == "uptrend"
    assert r["day"]["stage"] == "uptrend" and r["week"]["stage"] == "uptrend"
    assert r["tier"] == 1 and r["size_scale"] == 1.0, "多头排列必须留在 P1 优先档"


def test_p2_above_ma_also_allows_long():
    """⚑ 老罗 2026-12-01 放宽：价在均线之上就可做，只是优先级次于多头排列。

    双周期收盘都在短均线上方、但三线未成多头排列 ⇒ tier=2、allow_long=True、
    建议仓位 ×0.6。这条不成立就等于放宽没落地。
    """
    r = classify(_above_ma())
    assert r["ok"], r["verdict"]
    assert r["day"]["above_short"] and r["week"]["above_short"], \
        "P2 样本必须日线周线都在短均线上方"
    assert r["stage"] == "above_ma" and r["tier"] == 2
    assert r["allow_long"] is True, "P2 必须放行（这是本轮放宽的核心）"
    assert r["size_scale"] == 0.6, "P2 要降档，不能与 P1 同权"
    assert "P2 次级档" in r["verdict"]


def test_p2_requires_both_frames_above():
    """只日线在均线上、周线在 MA10 下方 ⇒ 不给 P2（双周期底线没松）。"""
    # 长期下跌末端急拉：日线站上 MA50，但周线 MA10 还没收上去
    def path(i):
        return 100.0 - 0.16 * i if i < 596 else 100.0 - 0.16 * 596 + (i - 595) * 0.9
    r = classify(_bars(600, path))
    assert r["tier"] != 2, "周线未站上 MA10 时不得进 P2"


def test_p4_stays_blocked():
    r = classify(_downtrend())
    assert r["tier"] == 4 and r["allow_long"] is False
    assert r["size_scale"] == 0.0


def test_mixed_blocks_long():
    """日线阶段2但周线非2 ⇒ 双确认未过，禁开（老罗：日线+周线结合）。"""
    # 长涨后近 60 日横盘：日线仍可能多头、周线已走平/下行
    def path(i):
        return 10.0 + 0.10 * i if i < 540 else 64.0
    r = classify(_bars(600, path))
    assert not r["allow_long"], r
    assert r["stage"] == "transition" or r["stage"] == "downtrend"


def test_both_down_short_allowed():
    r = classify(_downtrend())
    assert not r["allow_long"] and r["action"] == "flat_or_short"


# ── 方向主闸覆盖现役战法 ──────────────────────────────────────────────────
def _gate_result(mode="platform_break"):
    return {"recommend": True, "mode": mode, "verdict": "原战法买点",
            "note": "原note"}


def test_gate_veto_on_transition(monkeypatch):
    """双确认未过 ⇒ 原战法 recommend 被压 False（冲突以新规则为主）。"""
    bars = _bottom()
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    g = apply_lifecycle_gate(_gate_result(), bars, sym="000000")
    assert g["recommend"] is False
    assert g["mode"] == "wait"
    assert g["ma_lifecycle_veto"] is True
    assert g["mode_before_lifecycle"] == "platform_break"
    assert "生命周期" in g["verdict"]


def test_gate_allow_on_uptrend(monkeypatch):
    bars = _uptrend()
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    g = apply_lifecycle_gate(_gate_result(), bars, sym="000000")
    assert g["recommend"] is True
    assert g["mode"] == "platform_break"
    assert g["ma_lifecycle"]["allow_long"] is True


def test_gate_p2_keeps_recommend_but_marks_tier2(monkeypatch):
    """P2 放行 ≠ 等同 P1：recommend 保留，但必须挂降档标记与仓位系数。"""
    bars = _above_ma()
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    g = apply_lifecycle_gate(_gate_result(), bars, sym="000000")
    assert g["recommend"] is True and g["mode"] == "platform_break"
    assert g["ma_lifecycle_tier2"] is True
    assert g["size_scale_lifecycle"] == 0.6
    assert "P2 次级档" in g["note"]


def test_gate_downtrend_marks_short(monkeypatch):
    bars = _downtrend()
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    g = apply_lifecycle_gate(_gate_result(), bars, sym="000000")
    assert g["recommend"] is False
    assert g.get("short_allowed") is True


def test_gate_unknown_fail_open(monkeypatch):
    """样本不足 ⇒ unknown ⇒ 放行，不误杀。"""
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    g = apply_lifecycle_gate(_gate_result(), _bars(100, lambda i: 10 + i * 0.1), sym="000000")
    assert g["recommend"] is True
    assert g["ma_lifecycle"]["ok"] is False


def test_gate_disabled_noop(monkeypatch):
    def boom(sym):
        raise AssertionError("关开关不应取数")
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", boom)
    g = apply_lifecycle_gate(_gate_result(), [], sym="000000", enabled=False)
    assert g["recommend"] is True
    assert g["ma_lifecycle"]["enabled"] is False


# ── 盘中链适配（action 能买/不买） ────────────────────────────────────────
def test_session_adapter_veto(monkeypatch):
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    out = {"action": "能买", "reason": "原判能买"}
    r = apply_lifecycle_to_session(out, "000000", daily_bars=_bottom())
    assert r["action"] == "不买" and r["ma_lifecycle_veto"] is True
    assert "生命周期闸" in r["reason"]


def test_session_adapter_allow(monkeypatch):
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    out = {"action": "能买", "reason": "原判能买"}
    r = apply_lifecycle_to_session(out, "000000", daily_bars=_uptrend())
    assert r["action"] == "能买" and not r.get("ma_lifecycle_veto")


def test_session_adapter_p2_still_buys(monkeypatch):
    """P2 次级档：盘中链不得压成「不买」，但 reason 要标出降档。"""
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    out = {"action": "能买", "reason": "原判能买"}
    r = apply_lifecycle_to_session(out, "000000", daily_bars=_above_ma())
    assert r["action"] == "能买" and not r.get("ma_lifecycle_veto")
    assert r["ma_lifecycle_tier2"] is True
    assert "P2 次级档" in r["reason"]


def test_session_adapter_unknown_passthrough(monkeypatch):
    monkeypatch.setattr("gates.ma_lifecycle._fetch_long_bars", lambda sym: [])
    out = {"action": "能买", "reason": "原判能买"}
    r = apply_lifecycle_to_session(out, "000000", daily_bars=_bars(100, lambda i: 10 + i))
    assert r["action"] == "能买" and r["ma_lifecycle"]["ok"] is False


# ── 分层唯一依据 = 多头排列（老罗 2026-12-01 19:49 校正） ────────────────
def _stub_frame(aligned, above, close=100.0, ma_short=90.0, slope=-0.1, stage="uptrend"):
    return {"ok": True, "stage": stage, "stage_cn": "上升趋势",
            "above_short": above, "aligned": aligned,
            "close": close, "ma_short": ma_short,
            "ma_mid": 80.0, "ma_long": 70.0,
            "slope_short": slope, "slope_mid": slope, "slope_long": slope}


def test_p1_ignores_slope(monkeypatch):
    """均线上 + 多头排列即 P1 —— MA中/长斜率即使为负也不得降级。

    老罗原话：「P1档是均线上且多头排列」。此前把「斜率>0」塞进 P1，
    导致敏芯 688286（排列成立、MA200 斜率 −0.1%）被误降 P2。
    """
    d = _stub_frame(aligned=True, above=True, slope=-9.9)
    w = _stub_frame(aligned=True, above=True, slope=-9.9)
    monkeypatch.setattr(ML, "classify_single",
                        lambda bars, frame="day": d if frame == "day" else w)
    r = ML.classify([{"c": 1.0}] * 10)
    assert r["tier"] == 1 and r["allow_long"] is True
    assert r["size_scale"] == 1.0


def test_p2_when_above_but_not_aligned(monkeypatch):
    """均线上但非多头排列 ⇒ P2（放行、降档）。"""
    d = _stub_frame(aligned=False, above=True, slope=9.9, stage="bottom")
    w = _stub_frame(aligned=False, above=True, slope=9.9, stage="bottom")
    monkeypatch.setattr(ML, "classify_single",
                        lambda bars, frame="day": d if frame == "day" else w)
    r = ML.classify([{"c": 1.0}] * 10)
    assert r["tier"] == 2 and r["allow_long"] is True and r["size_scale"] == 0.6


def test_aligned_but_below_short_ma_not_p1(monkeypatch):
    """排列成立但价格跌破短均 ⇒ 不是 P1（「均线上」是硬前提）。"""
    d = _stub_frame(aligned=True, above=False, stage="top")
    w = _stub_frame(aligned=True, above=False, stage="top")
    monkeypatch.setattr(ML, "classify_single",
                        lambda bars, frame="day": d if frame == "day" else w)
    r = ML.classify([{"c": 1.0}] * 10)
    assert r["tier"] == 3 and r["allow_long"] is False


# ── 边界常量 ──────────────────────────────────────────────────────────────
def test_constants_sane():
    assert 0 < TOP_SEPARATION < 0.05
    assert 0.05 < NEAR_LONG_BAND < 0.30
