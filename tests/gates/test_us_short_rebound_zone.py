# -*- coding: utf-8 -*-
"""反抽空入场区 [zone_low, zone_high]：边界、等到位、保守成交、无未来函数。"""
import json
from pathlib import Path

from gates.us_short import (
    ZONE_ATR, conservative_zone_fill, in_rebound_zone, leg_hang_status,
    plan_levels, point_rebound_fill, rebound_entry_zone, rr_ratio,
    short_objectives, zone_stop,
)
from rr_core import short_hang_entry_gate, short_hang_rr_ok

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "mu_daily_2026-12-29.json"


def _mu_bars():
    return json.loads(FIXTURE.read_text())["bars"]


def _idx(bars, day):
    for i, b in enumerate(bars):
        if b["d"] == day:
            return i
    raise AssertionError("missing session %s" % day)


def _plan_before(bars, day):
    i = _idx(bars, day)
    prior = bars[:i]
    return prior, prior[-1]["c"], plan_levels(prior, prior[-1]["c"]), bars[i]


def test_zone_atr_matches_noise_band():
    assert abs(ZONE_ATR - 0.25) < 1e-12


def test_zone_low_is_max_of_elastic_band_and_hang_gate():
    zone_high, atr, t1 = 100.0, 10.0, 90.0
    stop = zone_high + 0.30 * atr
    z = rebound_entry_zone(zone_high, atr, t1, stop)
    gate = short_hang_entry_gate(t1, stop, is_bounce=True)
    elastic = zone_high - ZONE_ATR * atr
    assert z["zone_valid"] is True
    assert z["zone_high"] == zone_high
    assert abs(z["zone_low"] - max(elastic, gate)) < 1e-9
    assert z["zone_low"] <= z["zone_high"]
    rr_lo = rr_ratio(z["zone_low"], t1, stop)
    assert short_hang_rr_ok(rr_lo, name="反抽阻力不过空", entry=z["zone_low"], t1=t1)


def test_zone_invalid_when_hang_gate_above_structure():
    # 目标贴着反抽位，可挂门槛高于结构上沿
    zone_high, atr, t1, stop = 100.0, 4.0, 99.2, 101.2
    z = rebound_entry_zone(zone_high, atr, t1, stop)
    assert z["hang_gate"] is None or z["hang_gate"] > zone_high or z["zone_valid"] is False
    if z["zone_low"] is not None and z["zone_low"] > zone_high:
        assert z["zone_valid"] is False


def test_live_inside_zone_is_actionable_below_zone_low_waits():
    zone_high, atr, t1 = 100.0, 8.0, 88.0
    stop = zone_stop(zone_high, atr)
    z = rebound_entry_zone(zone_high, atr, t1, stop)
    assert z["zone_valid"]
    rr_hi = rr_ratio(zone_high, t1, stop)
    live_in = (z["zone_low"] + zone_high) / 2.0
    st, reasons, gate = leg_hang_status(
        "反抽阻力不过空", zone_high, stop, t1, rr_hi, live_in,
        zone_low=z["zone_low"], zone_high=zone_high, zone_valid=True)
    assert st == "条件可挂"
    assert in_rebound_zone(live_in, z["zone_low"], zone_high)
    live_lo = z["zone_low"] - 0.5
    st2, reasons2, gate2 = leg_hang_status(
        "反抽阻力不过空", zone_high, stop, t1, rr_hi, live_lo,
        zone_low=z["zone_low"], zone_high=zone_high, zone_valid=True)
    assert st2 == "等到位"
    assert abs(gate2 - z["zone_low"]) < 1e-9
    assert any("下沿" in r for r in reasons2)


def test_legacy_single_point_wait_without_zone_args():
    entry, stop, t1 = 594.84, 616.07, 573.73
    obj = short_objectives(entry, stop, t1, 548.24)
    st, _, _ = leg_hang_status("反抽S_broken不过空", entry, stop, t1, obj["rr1"], 591.94)
    assert st == "等到位"


def test_conservative_fill_uses_open_inside_zone_else_zone_low():
    zlo, zhi = 97.5, 100.0
    assert conservative_zone_fill(98.2, 99.0, zlo, zhi) == 98.2
    assert conservative_zone_fill(96.0, 98.0, zlo, zhi) == zlo
    assert conservative_zone_fill(96.0, 97.0, zlo, zhi) is None
    assert conservative_zone_fill(100.5, 101.0, zlo, zhi) is None
    assert point_rebound_fill(96.0, 100.0, 100.0) == 100.0
    assert point_rebound_fill(96.0, 99.4, 100.0) is None


def test_lower_fill_widens_risk_and_cuts_size():
    zone_high, atr = 100.0, 8.0
    stop = zone_stop(zone_high, atr)
    budget = 75.0
    qty_hi = int(budget // (stop - zone_high))
    qty_lo = int(budget // (stop - (zone_high - ZONE_ATR * atr)))
    assert stop - (zone_high - ZONE_ATR * atr) > stop - zone_high
    assert qty_lo < qty_hi


def test_plan_levels_emits_zone_and_keeps_rebound_as_high():
    bars = _mu_bars()
    _prior, _anc, pl, _sess = _plan_before(bars, "2026-12-23")
    assert pl["zone_high"] == pl["rebound"]
    assert pl["stop"] > pl["zone_high"]
    if pl["zone_valid"]:
        assert pl["zone_low"] <= pl["zone_high"]
        assert pl["zone_low"] > pl["t1"]
    # 计划只用昨收及以前
    assert _prior[-1]["d"] == "2026-12-22"


def test_mu_zone_fill_on_dec23_without_requiring_exact_rebound_tick():
    bars = _mu_bars()
    _prior, _anc, pl, sess = _plan_before(bars, "2026-12-23")
    assert pl["zone_valid"]
    fill = conservative_zone_fill(sess["o"], sess["h"], pl["zone_low"], pl["zone_high"])
    assert fill is not None
    # 当日最高价摸到上沿附近；保守成交不高于上沿
    assert fill <= pl["zone_high"] + 1e-9
    point = point_rebound_fill(sess["o"], sess["h"], pl["rebound"])
    assert point == pl["rebound"]


def test_mu_dec21_zone_invalid_when_hang_gate_clears_structure():
    bars = _mu_bars()
    _prior, _anc, pl, sess = _plan_before(bars, "2026-12-21")
    assert pl["zone_low"] > pl["zone_high"]
    assert pl["zone_valid"] is False
    fill = conservative_zone_fill(sess["o"], sess["h"], pl["zone_low"], pl["zone_high"])
    assert fill is None


def test_mu_plan_zone_has_no_lookahead():
    bars = _mu_bars()
    day = "2026-12-24"
    prior, _anc, pl, sess = _plan_before(bars, day)
    assert prior[-1]["d"] == "2026-12-23"
    poisoned = plan_levels(prior + [sess], prior[-1]["c"])
    assert poisoned["lv"]["last_date"] == day
    assert pl["lv"]["last_date"] == "2026-12-23"


def test_invalid_zone_when_low_exceeds_high_is_reported():
    z = rebound_entry_zone(50.0, 1.0, 49.8, 50.3)
    if z["zone_low"] is not None and z["zone_high"] is not None:
        if z["zone_low"] > z["zone_high"]:
            assert z["zone_valid"] is False
