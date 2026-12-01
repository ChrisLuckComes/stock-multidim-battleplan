#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""均线生命周期闸的**接线**端到端验证：plan_entry → evaluate → 报告层。

不联网：monkeypatch `rule123.get_bars` + 受控 `_plan_entry_core` 替身
（同 `test_market_regime_e2e.py` 的做法），保留 plan_entry 里真实的
均线闸（`gates.ma_lifecycle.apply_lifecycle_gate`），只隔离下游战法层。

⚠ 本文件存在的原因（2026-12-01 实测 688072 拓荆科技）：
`rule123.evaluate()` 结尾是**重建** out（只挑白名单字段），历史多次漏键
（`ma_reclaim`/`tier_t0` 各漏过一次）。本次 `ma_lifecycle` 又被漏，
导致 `plan_entry` 已判「P2 次级档」而 `battle_analyze` 写出的 analysis.json
里没有该键、报告只能显示「第三条判据未参与」。这条测试就是钉住这个白名单。
"""
import datetime
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import rule123

pytestmark = pytest.mark.market_regime


@pytest.fixture(autouse=True)
def _restore_globals():
    saved = (getattr(rule123, "_plan_entry_core", None),
             getattr(rule123, "get_bars", None))
    try:
        yield
    finally:
        if saved[0] is not None:
            rule123._plan_entry_core = saved[0]
        if saved[1] is not None:
            rule123.get_bars = saved[1]


def _bars(n, fn):
    """单边趋势 + 正弦波动：既能让均线成排列，又能让 build_ev 取到枢轴点。"""
    out = []
    base = datetime.date(2024, 1, 1)
    for i in range(n):
        c = round(fn(i) + 0.6 * math.sin(i / 3.0), 2)
        out.append({"d": (base + datetime.timedelta(days=i)).isoformat(),
                    "o": round(c - 0.05, 2), "h": round(c + 0.2, 2),
                    "l": round(c - 0.2, 2), "c": c, "v": 1_000_000})
    return out


def _fake_core(bars, ev):
    return {
        "mode": "platform_break",
        "recommend": True,
        "verdict": "合成结构",
        "buy_zone": {"zone_low": 19.0, "zone_high": 20.0},
        "note": "synthetic",
        "setup": "platform",
        "path": "synthetic",
        "priority": 1,
        "days_above_r1": 0,
        "days_above_platform": 0,
    }


def _patch(monkeypatch, bars):
    rule123._plan_entry_core = _fake_core
    monkeypatch.setattr(rule123, "get_bars",
                        lambda sym, data_file=None: (bars, {"price": bars[-1]["c"]}, None))


def test_evaluate_forwards_ma_lifecycle_to_out(monkeypatch):
    """plan_entry 判出的 ma_lifecycle 必须出现在 evaluate 的 out 里（白名单不得漏）。"""
    bars = _bars(600, lambda i: 10.0 + 0.08 * i)      # 稳定上行 ⇒ P1
    _patch(monkeypatch, bars)
    out = rule123.evaluate("301069", eod=True)
    assert "ma_lifecycle" in out, "evaluate 重建 out 时把 ma_lifecycle 漏掉了"
    lf = out["ma_lifecycle"]
    assert lf.get("ok") is True, lf
    assert lf.get("tier") == 1, lf
    assert lf.get("allow_long") is True
    # mode 可能被别的闸（market_regime）压，这里只验均线闸没否决
    assert out.get("ma_lifecycle_veto") is not True


def test_evaluate_forwards_lifecycle_veto(monkeypatch):
    """均线否决时，veto 标记与 mode=wait 必须一起透传到报告层。"""
    bars = _bars(600, lambda i: 90.0 - 0.08 * i)      # 稳定下行 ⇒ P4
    _patch(monkeypatch, bars)
    out = rule123.evaluate("301069", eod=True)
    assert "ma_lifecycle" in out
    assert out["ma_lifecycle"]["tier"] == 4
    assert out.get("ma_lifecycle_veto") is True, "否决标记漏了 ⇒ 报告看不出被闸拦"
    assert out["mode"] == "wait" and out["recommend"] is False
    assert out.get("short_allowed") is True


def test_evaluate_keeps_lifecycle_when_samples_short(monkeypatch):
    """样本不足 ⇒ ma_lifecycle 仍要在 out 里（ok=False、unknown 不误杀）。"""
    bars = _bars(100, lambda i: 10.0 + 0.05 * i)
    _patch(monkeypatch, bars)
    out = rule123.evaluate("301069", eod=True)
    assert "ma_lifecycle" in out, "样本不足也要带键，否则报告误显示「未接入」"
    assert out["ma_lifecycle"].get("ok") is False
    assert out.get("ma_lifecycle_veto") is not True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
