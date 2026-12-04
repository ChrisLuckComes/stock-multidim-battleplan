# -*- coding: utf-8 -*-
"""选股模式「下跌趋势转上升趋势」= 首次进入 P1/P2（老罗 2026-12-04 定）。

判据：今日 tier∈(1,2) 且昨日 tier∉(1,2)；只报第一天，连续在档不算。
零新增门槛、零取数、fail-open（样本不足不误报）。
"""
from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from gates.ma_lifecycle import classify, just_entered  # noqa: E402


def _bars(n, fn):
    d0 = dt.date(2024, 1, 1)
    out = []
    for i in range(n):
        c = fn(i)
        out.append({"d": (d0 + dt.timedelta(days=i)).isoformat(),
                    "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6})
    return out


def _reclaim_path(i):
    """长期下跌 → 最后一根大阳线同时收回日线 MA50 与周线 MA10（P4→P2）。"""
    if i < 599:
        return 200.0 - 0.20 * i
    return 130.0


def _uptrend(n=600):
    return _bars(n, lambda i: 10.0 + 0.08 * i)


def _downtrend(n=600):
    return _bars(n, lambda i: 90.0 - 0.08 * i)


# ── 核心：首次转入 ────────────────────────────────────────────────────────
def test_p4_to_p2_single_day_reclaim_enters():
    """跌破又收回：昨日 P4 → 今日 P2 ⇒ entered=True。"""
    r = just_entered(_bars(600, _reclaim_path), sym="TEST")
    assert r["ok"] is True
    assert r["prev_tier"] == 4, r["reason"]
    assert r["today_tier"] == 2, r["reason"]
    assert r["entered"] is True
    assert "首次转入" in r["reason"]


def test_consecutive_days_not_first_entry():
    """连续在档：昨日 P1 → 今日 P1 ⇒ entered=False（只报第一天）。"""
    r = just_entered(_uptrend(), sym="UP")
    assert r["ok"] is True
    assert r["today_tier"] == 1
    assert r["prev_tier"] == 1
    assert r["entered"] is False
    assert "连续" in r["reason"]


def test_downtrend_not_enters():
    """昨日 P4 → 今日 P4 ⇒ 未进入 P1/P2。"""
    r = just_entered(_downtrend(), sym="DOWN")
    assert r["today_tier"] == 4
    assert r["entered"] is False
    assert "未进入" in r["reason"]


def test_prev_bar_is_excluded_from_today_classify():
    """昨日判定用 bars[:-1]，不能把今日大阳线混进昨日。"""
    bars = _bars(600, _reclaim_path)
    prev_only = classify(bars[:-1])
    assert prev_only["tier"] == 4
    assert prev_only["day"]["close"] < 100


# ── fail-open ─────────────────────────────────────────────────────────────
def test_short_bars_no_false_entry():
    """样本不足 ⇒ ok=False、entered=False，不误报买点。"""
    r = just_entered(_bars(100, lambda i: 10 + 0.1 * i), sym="SHORT")
    assert r["ok"] is False
    assert r["entered"] is False
    assert "样本不足" in r["reason"]


def test_prev_short_bars_no_false_entry():
    """今日够 600 根、昨日 599 根仍够；用 221 根今日 / 220 根昨日测边界。

    周线需 60 根（约 300 日），220 根日线只够 31 周 ⇒ 昨日周线不足 ⇒ ok=False。
    """
    r = just_entered(_bars(221, lambda i: 10 + 0.1 * i), sym="EDGE")
    assert r["ok"] is False
    assert r["entered"] is False
