# -*- coding: utf-8 -*-
"""反抽空点须贴近当前结构，不得钉在本轮下跌从未回踩的旧摆动低点。"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from gates.us_short import nearby_rebound_level, plan_levels, rr_ratio, short_hang_rr_ok
from levels import structural_levels

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "mu_daily_2026-12-29.json"

def _mu_bars():
    payload = json.loads(FIXTURE.read_text())
    return payload["bars"]


def _idx(bars, day):
    for i, b in enumerate(bars):
        if b["d"] == day:
            return i
    raise AssertionError("missing session %s" % day)


def _plan_before(bars, day):
    i = _idx(bars, day)
    prior = bars[:i]
    anchor = prior[-1]["c"]
    pl = plan_levels(prior, anchor)
    return prior, anchor, pl, bars[i]


def _bar(d, c, wick=0.4):
    return dict(d=d, o=c, h=c + wick, l=c - wick, c=c, v=1000)


def test_nearby_prefers_recent_high_over_distant_old_low():
    """旧支撑远在上方、近处有本轮反弹高点时，反抽档取近处。"""
    seq = []
    seq += [100 + i * 2.0 for i in range(11)]       # 100 -> 120
    seq += [120 - i * 1.5 for i in range(1, 11)]    # -> 105  旧摆动低点
    seq += [105 + i * 2.0 for i in range(1, 9)]     # -> 121
    seq += [121 - i * 2.0 for i in range(1, 8)]     # -> 107
    seq += [107 + i * 1.0 for i in range(1, 6)]     # -> 112  近处反弹高点
    seq += [112 - i * 1.5 for i in range(1, 8)]     # -> 101.5
    bars = []
    day = datetime(2026, 6, 1)
    for i, c in enumerate(seq):
        bars.append(_bar((day + timedelta(days=i)).strftime("%Y-%m-%d"), c))
    anchor = bars[-1]["c"]
    lows, highs = structural_levels(bars)
    rebound = nearby_rebound_level(bars, anchor, lows, highs)
    pl = plan_levels(bars, anchor)
    assert rebound is not None
    assert pl["rebound"] == rebound
    old_lows = [px for _, px in lows if px >= anchor]
    assert old_lows, "fixture must keep a broken swing low above the anchor"
    distant = min(old_lows)
    assert distant > rebound + 1.0
    assert pl["s_broken"] == rebound
    assert pl["s_broken"] < distant
    assert pl["s_broken_swing"] == distant
    assert pl["stop"] > pl["rebound"]


def test_rebound_does_not_chase_prior_close():
    bars = _mu_bars()
    prior, anchor, pl, _sess = _plan_before(bars, "2026-12-23")
    assert pl["rebound"] > anchor
    assert abs(pl["rebound"] - anchor) > 1e-6
    # 计划只用昨收及以前的日线，不含当日高低点
    assert prior[-1]["d"] == "2026-12-22"
    assert all(b["d"] < "2026-12-23" for b in prior)


def test_mu_decline_rebound_is_nearby_not_old_swing_low():
    bars = _mu_bars()
    distant_days = {
        "2026-12-18": 887.61,
        "2026-12-21": 849.25,
        "2026-12-22": 804.00,
        "2026-12-23": 804.00,
        "2026-12-24": 804.00,
        "2026-12-28": 804.00,
        "2026-12-29": 804.00,
    }
    for day, old in distant_days.items():
        _prior, anchor, pl, sess = _plan_before(bars, day)
        assert pl["s_broken_swing"] == old or abs(pl["s_broken_swing"] - old) < 0.02
        assert pl["rebound"] < old - 0.5
        assert pl["rebound"] > anchor
        # 近档须明显近于旧支撑
        assert (pl["rebound"] - anchor) < (old - anchor) - 0.5


def test_mu_nearby_rebound_can_fill_on_actual_bounce_days():
    """12-23 / 12-24 本轮反弹摸到近档并收回，旧 804 档两天都摸不到。"""
    bars = _mu_bars()
    filled = []
    for day in ("2026-12-23", "2026-12-24"):
        _prior, anchor, pl, sess = _plan_before(bars, day)
        entry = pl["rebound"]
        stop = entry + 0.30 * pl["atr"]
        rr = rr_ratio(entry, pl["t1"], stop)
        reached = sess["h"] + 1e-9 >= entry
        rejected = sess["c"] < entry - 1e-9
        opened_below = sess["o"] < entry - 1e-9
        hang = short_hang_rr_ok(rr, name="反抽阻力不过空", entry=entry, t1=pl["t1"])
        assert reached and rejected and opened_below and hang
        filled.append(day)
        old = pl["s_broken_swing"]
        assert sess["h"] < old
    assert filled == ["2026-12-23", "2026-12-24"]


def test_mu_plan_has_no_lookahead_of_session_bar():
    bars = _mu_bars()
    day = "2026-12-24"
    prior, _anchor, pl, sess = _plan_before(bars, day)
    assert prior[-1]["d"] == "2026-12-23"
    assert pl["lv"]["last_date"] == "2026-12-23"
    # 当日高点尚未发生，不能成为反抽档
    assert abs(pl["rebound"] - sess["h"]) > 0.05
    poisoned = plan_levels(prior + [sess], prior[-1]["c"])
    assert poisoned["lv"]["last_date"] == day
    assert poisoned["rebound"] != pl["rebound"] or poisoned["lv"]["prev_high"] == sess["h"]
