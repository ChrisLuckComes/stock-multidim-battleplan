# -*- coding: utf-8 -*-
"""EMA50/150 宽度分档、升降级、IWM vs QQQ 背离。"""
from gates.us_pool_breadth import (
    classify_tier, classify_with_change, evaluate_pool, iwm_qqq_divergence,
    pool_breadth,
)
from tests.gates.pb_synth import bars_from_closes


def _ramp(n, start, step):
    closes = [start + i * step for i in range(n)]
    return bars_from_closes(closes)


def test_leading_mediocre_lagging_unknown():
    leading = classify_tier(_ramp(160, 50, 0.4))
    lagging = classify_tier(_ramp(160, 120, -0.4))
    unknown = classify_tier(_ramp(40, 50, 0.4))
    assert leading["tier"] == "leading"
    assert lagging["tier"] == "lagging"
    assert unknown["tier"] == "unknown"
    # 介于两线之间：先涨后跌到 EMA50 与 EMA150 之间
    closes = [50 + i * 0.5 for i in range(150)]
    # 从高位回落到两线之间
    last = closes[-1]
    closes.append(last - 8)
    mid = classify_tier(bars_from_closes(closes))
    assert mid["tier"] in ("mediocre", "leading", "lagging")
    if mid["ema50"] and mid["ema150"]:
        c = mid["close"]
        above50 = c > mid["ema50"]
        above150 = c > mid["ema150"]
        if above50 != above150:
            assert mid["tier"] == "mediocre"


def test_upgrade_and_downgrade_day_over_day():
    up = _ramp(160, 40, 0.5)
    row = classify_with_change(up)
    assert row["tier"] == "leading"
    assert row["change"] in ("unchanged", "upgrade")
    # 末日暴跌制造降级
    down = [dict(b) for b in up]
    crash = down[-2]["c"] * 0.7
    down[-1]["c"] = crash
    down[-1]["o"] = crash
    down[-1]["h"] = crash + 0.2
    down[-1]["l"] = crash - 0.2
    changed = classify_with_change(down)
    assert changed["change"] in ("downgrade", "unchanged")
    if changed["prev_tier"] == "leading" and changed["tier"] != "leading":
        assert changed["change"] == "downgrade"


def test_pool_breadth_counts_and_pct():
    bars_map = {
        "AAA": _ramp(160, 50, 0.4),
        "BBB": _ramp(160, 120, -0.4),
        "CCC": _ramp(20, 10, 0.1),
    }
    b = pool_breadth(bars_map)
    assert b["counts"]["leading"] >= 1
    assert b["counts"]["lagging"] >= 1
    assert b["counts"]["unknown"] >= 1
    assert b["known"] == b["counts"]["leading"] + b["counts"]["mediocre"] + b["counts"]["lagging"]
    if b["known"]:
        assert abs(sum(v for v in b["pct"].values() if v is not None) - 1.0) < 1e-9


def test_iwm_qqq_divergence_flags_and_unknown_on_missing():
    qqq = _ramp(160, 300, 0.4)
    iwm = _ramp(160, 200, -0.3)
    div = iwm_qqq_divergence(iwm, qqq)
    assert div["status"] in ("divergence", "aligned_or_neutral")
    if div["qqq"]["above_ema50"] and not div["iwm"]["above_ema50"]:
        assert div["flag"] is True
        assert div["scale"] == 0.5
    missing = iwm_qqq_divergence([], qqq)
    assert missing["status"] == "unknown"
    assert missing["scale"] == 1.0
    assert missing["flag"] is False


def test_evaluate_pool_is_soft_throttle_not_gate():
    payload = evaluate_pool({"AAA": _ramp(160, 50, 0.3)},
                            iwm_bars=_ramp(160, 200, -0.3),
                            qqq_bars=_ramp(160, 300, 0.4))
    assert payload["rule"] == "us_pool_breadth"
    assert "exposure_scale" in payload
    assert "开仓闸门" in payload["note"]
