# -*- coding: utf-8 -*-
"""周线台阶 + 威科夫细分标注回归。

覆盖附图那类上涨台阶、顶部后下跌台阶；并确认：
  - 不改威科夫 stage / sub_stage；
  - 下跌台阶不是做空信号；
  - 日线样本不足时威科夫与台阶都不判；
  - 既有突破/派发约定不被台阶改写。
"""
import datetime as dt
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.weekly_staircase import (
    IMPULSE_MAX_WEEKS, detect, refine_wyckoff_detail, resample_weekly, _walk,
)
from gates.wyckoff_stage import MIN_BARS, stage_of
from gates.us_wyckoff import judge


def _monday(d0, week_i):
    return d0 + dt.timedelta(days=7 * week_i)


def _daily_from_weeks(weeks, start=dt.date(2024, 1, 1)):
    """每周 5 根日线，周线 OHLC 由这 5 根聚合后应回到给定值。"""
    bars = []
    for i, (o, h, l, c) in enumerate(weeks):
        monday = _monday(start, i)
        closes = [o, (o + c) / 2.0, c, c, c]
        opens = [o, closes[0], closes[1], closes[2], closes[3]]
        for k in range(5):
            d = monday + dt.timedelta(days=k)
            ck = closes[k]
            ok = opens[k]
            hk = max(ok, ck, h if k == 2 else max(ok, ck))
            lk = min(ok, ck, l if k == 1 else min(ok, ck))
            bars.append({
                "d": d.isoformat(),
                "o": round(ok, 4), "h": round(max(hk, ok, ck), 4),
                "l": round(min(lk, ok, ck), 4), "c": round(ck, 4),
                "v": 1_000_000.0,
            })
    return bars


def _up_stair_weeks():
    """缓升垫场 → 爆发 → 整理 → 再突破 → 再爆发 → 整理。"""
    weeks = []
    px = 10.0
    for _ in range(24):
        o = px
        c = px * 1.01
        weeks.append((o, c * 1.01, o * 0.99, c))
        px = c
    # 爆发 1：约 6 周 +80%
    for _ in range(6):
        o = px
        c = px * 1.12
        weeks.append((o, c * 1.02, o * 0.98, c))
        px = c
    peak1 = px
    # 整理 6 周，区间收窄
    band = [0.98, 0.96, 0.99, 0.97, 0.985, 0.975]
    for f in band:
        c = peak1 * f
        weeks.append((c * 1.005, peak1 * 0.995, peak1 * 0.94, c))
        px = c
    # 再突破
    o = px
    c = peak1 * 1.06
    weeks.append((o, c * 1.01, o * 0.99, c))
    px = c
    # 爆发 2
    for _ in range(6):
        o = px
        c = px * 1.12
        weeks.append((o, c * 1.02, o * 0.98, c))
        px = c
    peak2 = px
    for f in (0.98, 0.96, 0.99, 0.97, 0.98, 0.975):
        c = peak2 * f
        weeks.append((c * 1.004, peak2 * 0.992, peak2 * 0.95, c))
        px = c
    return weeks, peak2


def _down_stair_weeks():
    weeks, peak = _up_stair_weeks()
    px = weeks[-1][3]
    # 筑顶：反抽不过前高
    for f in (0.97, 0.95, 0.96, 0.94):
        c = peak * f
        weeks.append((c * 1.01, peak * 0.97, peak * 0.90, c))
        px = c
    # 急跌
    for _ in range(4):
        o = px
        c = px * 0.88
        weeks.append((o, o * 1.01, c * 0.98, c))
        px = c
    low = px
    # 急跌后整理
    for f in (1.04, 1.02, 1.06, 1.03, 1.05, 1.01):
        c = low * f
        weeks.append((c * 0.99, low * 1.10, low * 0.98, c))
        px = c
    return weeks, peak, low


def test_up_staircase_phases():
    weeks, peak = _up_stair_weeks()
    bars = _daily_from_weeks(weeks)
    # 截到第一段整理末
    cons1_end = 24 + 6 + 6
    r_cons = detect(_daily_from_weeks(weeks[:cons1_end]))
    assert r_cons["ok"] is True
    assert r_cons["phase"] == "up_consolidation", r_cons
    assert r_cons["last_impulse_pct"] is not None and r_cons["last_impulse_pct"] >= 25
    assert r_cons["cons_weeks"] and r_cons["cons_weeks"] >= 3
    assert r_cons["is_short_signal"] is False

    r_re = detect(_daily_from_weeks(weeks[:cons1_end + 1]))
    assert r_re["phase"] == "rebreak", r_re

    r_imp = detect(_daily_from_weeks(weeks[:cons1_end + 1 + 4]))
    assert r_imp["phase"] == "impulse_up", r_imp

    r_now = detect(bars)
    assert r_now["phase"] == "up_consolidation", r_now
    assert r_now["steps_up"] >= 2
    if r_now["cons_narrowing"] is not None:
        assert r_now["cons_narrowing"] <= 1.2


def test_down_staircase_after_top():
    weeks, peak, low = _down_stair_weeks()
    bars = _daily_from_weeks(weeks)
    r = detect(bars)
    assert r["ok"] is True
    assert r["phase"] in ("down_consolidation", "down_impulse", "down_break", "topping"), r
    assert r["regime"] in ("down", "top")
    assert r["is_short_signal"] is False
    assert r["drawdown_from_cycle_high_pct"] is not None
    assert r["drawdown_from_cycle_high_pct"] < -20

    # 急跌段：截到下跌刚开始后几周
    up_n = len(_up_stair_weeks()[0])
    r_drop = detect(_daily_from_weeks(weeks[:up_n + 4 + 3]))
    assert r_drop["phase"] in ("down_impulse", "topping", "down_consolidation"), r_drop
    assert r_drop["is_short_signal"] is False


def test_short_series_unknown():
    weeks, _ = _up_stair_weeks()
    bars = _daily_from_weeks(weeks[:8])
    r = detect(bars)
    assert r["ok"] is False
    assert r["phase"] == "unknown"


def test_wyckoff_attaches_stair_without_changing_stage():
    weeks, _ = _up_stair_weeks()
    bars = _daily_from_weeks(weeks)
    # 垫到威科夫最小日线样本
    while len(bars) < MIN_BARS:
        last = bars[0]
        d = dt.date.fromisoformat(bars[0]["d"]) - dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        bars.insert(0, {
            "d": d.isoformat(), "o": last["o"], "h": last["h"],
            "l": last["l"], "c": last["c"], "v": last["v"],
        })
    res = stage_of(bars, code="TEST")
    assert res["stage"] != "unknown"
    assert "staircase" in res
    assert res["staircase"]["is_short_signal"] is False
    assert res["stair_phase"] == res["staircase"]["phase"]
    # 台阶不得把结果改成买卖字段
    assert not any(k in res for k in ("signal", "action", "verdict", "buy", "sell", "veto"))
    gate = judge(res)
    # 闸门仍只看 stage，不看 stair_phase
    assert gate["wy_stage"] == res["stage"]
    detail = refine_wyckoff_detail(res["stage"], res["sub_stage"], res["staircase"])
    if res["stage"] == "markup" and res["stair_phase"] == "up_consolidation":
        assert detail == "上涨中停顿/再吸筹"


def test_insufficient_daily_skips_wyckoff_and_stair():
    bars = _daily_from_weeks(_up_stair_weeks()[0][:10])
    res = stage_of(bars, code="NEW")
    assert res["stage"] == "unknown"
    assert res["staircase"]["phase"] == "unknown"
    assert res["stage_detail"] is None


def test_down_detail_is_not_healthy_pause():
    weeks, _, _ = _down_stair_weeks()
    bars = _daily_from_weeks(weeks)
    stair = detect(bars)
    detail = refine_wyckoff_detail("transition", None, stair)
    if stair["phase"] == "down_consolidation":
        assert detail == "下跌中整理"
    elif stair["phase"] in ("down_impulse", "down_break"):
        assert detail == "下跌台阶"
    markup_detail = refine_wyckoff_detail("markup", "中继回调", {
        "ok": True, "phase": "up_consolidation", "phase_cn": "上涨后整理",
    })
    assert markup_detail == "上涨中停顿/再吸筹"
    # 同一段横盘，上涨中 vs 下跌中必须给出不同细分
    down_detail = refine_wyckoff_detail("markdown", "持续走弱", {
        "ok": True, "phase": "down_consolidation", "phase_cn": "急跌后整理",
    })
    assert down_detail == "下跌中整理"
    assert markup_detail != down_detail


def _review_bars():
    fixture = os.path.join(_ROOT, "tests", "fixtures", "stair_review_bars_2026-12-24.json")
    return json.load(open(fixture, encoding="utf-8"))


def test_review_real_bars_stair_not_contradict_chart():
    """审查样本：近高点的票不得标下跌中整理；steps 日期不得颠倒。"""
    import json
    data = _review_bars()
    expect_wy = {
        "SHOP": "transition",
        "ANF": "markup",
        "CRL": "markup",
        "SNDK": "transition",
        "NVDA": "markdown",
        "MU": "transition",
        "688981": "transition",
        "300750": "markdown",
    }
    down_phases = ("down_consolidation", "down_impulse", "down_break")
    for code, bars in data.items():
        res = stage_of(bars, code=code)
        stair = res["staircase"]
        assert res["stage"] == expect_wy[code], (code, res["stage"], res["why"])
        assert stair["is_short_signal"] is False
        for s in stair.get("steps") or []:
            assert s["start_d"] <= s["end_d"], (code, s)
            if s["kind"] == "down_impulse" and s.get("pct") is not None:
                assert s["pct"] >= 18.0, (code, s)
        dd = stair.get("drawdown_from_cycle_high_pct")
        if dd is not None and dd >= -8.0:
            assert stair["phase"] not in down_phases, (code, stair["phase"], dd)
            assert res.get("stage_detail") != "下跌中整理", (code, res.get("stage_detail"))
        if res["stage"] == "markup":
            assert stair["phase"] not in down_phases, (code, stair["phase"])
            assert res.get("stage_detail") != "下跌中整理"

    shop = stage_of(data["SHOP"], code="SHOP")
    anf = stage_of(data["ANF"], code="ANF")
    crl = stage_of(data["CRL"], code="CRL")
    sndk = stage_of(data["SNDK"], code="SNDK")
    catl = stage_of(data["300750"], code="300750")
    assert shop["staircase"]["phase"] in ("rebreak", "impulse_up", "up_consolidation")
    assert anf["staircase"]["phase"] in ("impulse_up", "up_consolidation", "rebreak")
    assert crl["staircase"]["phase"] in ("impulse_up", "up_consolidation", "rebreak")
    assert sndk["staircase"]["phase"] == "down_consolidation"
    assert sndk["stage_detail"] == "下跌中整理"
    # 300750 近端是底部横盘，不应再标跌幅不足 18% 的急跌
    assert catl["staircase"]["phase"] == "down_consolidation"


def _last_week_date(bars):
    from gates.weekly_staircase import resample_weekly
    weeks = resample_weekly(bars[-640:] if len(bars) > 640 else bars)
    return weeks[-1]["d"]


def test_review_steps_reach_latest_and_match_phase():
    """历史段落要走到最近一周，最后一段与当前阶段一致，上一段上涨不能停在多年前。"""
    data = _review_bars()
    for code, bars in data.items():
        stair = detect(bars)
        assert stair["ok"] is True, code
        steps = stair.get("steps") or []
        assert steps, code
        for s in steps:
            assert s["start_d"] <= s["end_d"], (code, s)
        last = steps[-1]
        assert last["kind"] == stair["phase"], (code, last, stair["phase"])
        assert last["end_d"] == _last_week_date(bars), (code, last, _last_week_date(bars))
        assert stair.get("last_impulse_end"), code
        # 夹具末根在 2026-12，上一段上涨结束日不得早于 2024-12
        assert stair["last_impulse_end"] >= "2024-12-01", (code, stair["last_impulse_end"])


def test_full_history_does_not_keep_ipo_impulse():
    """即使传入上市以来的长历史，上一段上涨也必须落在最近走势上。"""
    data = _review_bars()
    recent = data["ANF"]
    old = []
    px = 8.0
    d0 = dt.date(1996, 9, 26)
    # 上市初期先走一段旧的爆发，再横很多年，接到夹具
    for i in range(80):
        d = d0 + dt.timedelta(days=i)
        if d.weekday() >= 5:
            continue
        c = px * (1.08 if i < 15 else 1.0)
        old.append({"d": d.isoformat(), "o": px, "h": max(px, c) * 1.01,
                    "l": min(px, c) * 0.99, "c": c, "v": 1_000_000.0})
        px = c
    # 用夹具首日前的交易日把旧段和近端接上，价格接到夹具开盘附近
    bars = old + recent
    stair = detect(bars)
    assert stair["ok"] is True
    assert stair["last_impulse_end"] >= "2024-12-01", stair
    assert stair["steps"][-1]["kind"] == stair["phase"]
    assert stair["steps"][-1]["end_d"] == _last_week_date(recent)
    for s in stair["steps"]:
        assert s["start_d"] <= s["end_d"], s
        assert s["start_d"] >= "2024-01-01", s


def test_topping_and_down_break_are_recognized():
    """筑顶和再破位必须能被当前相位识别，不能一直是 0。"""
    weeks, peak = _up_stair_weeks()
    # 第二段爆发的周线高点高于收盘；筑顶样本从该高点之后立刻离开，不再贴着前高整理
    bars_up = _daily_from_weeks(weeks)
    from gates.weekly_staircase import resample_weekly
    up_weeks = resample_weekly(bars_up)
    peak_i = max(range(len(up_weeks)), key=lambda i: up_weeks[i]["h"])
    peak_h = up_weeks[peak_i]["h"]
    cut = up_weeks[peak_i]["d"]
    weeks = weeks[:peak_i + 1]
    for f in (0.88, 0.86, 0.87, 0.85, 0.84, 0.83):
        c = peak_h * f
        weeks.append((c * 1.005, peak_h * 0.89, peak_h * 0.78, c))
    top_bars = _daily_from_weeks(weeks)
    top = detect(top_bars)
    assert top["phase"] == "topping", top
    assert top["steps"][-1]["kind"] == "topping"
    assert top["is_short_signal"] is False
    raw_top = _walk(resample_weekly(top_bars))
    for prev, nxt in zip(raw_top, raw_top[1:]):
        assert prev["end_d"] <= nxt["start_d"], (prev, nxt)
        assert prev["end"] <= nxt["start"], (prev, nxt)

    # 急跌后整理，再收盘跌破整理低点
    weeks, _, low = _down_stair_weeks()
    box_low = low * 0.98
    o = weeks[-1][3]
    c = box_low * 0.97
    weeks.append((o, o * 1.01, c * 0.99, c))
    brk = detect(_daily_from_weeks(weeks))
    assert brk["phase"] == "down_break", brk
    assert brk["steps"][-1]["kind"] == "down_break"
    assert brk["is_short_signal"] is False


def test_raw_walk_reaches_latest_and_matches_phase():
    """不经事后改写：原始段落走到最近一周，最后一段等于当前阶段，爆发不超过 16 周。"""
    data = _review_bars()
    expect_phase = {
        "SHOP": "rebreak",
        "ANF": "up_consolidation",
        "CRL": "up_consolidation",
        "SNDK": "down_consolidation",
        "NVDA": "down_consolidation",
        "MU": "down_consolidation",
        "688981": "down_consolidation",
        "300750": "down_consolidation",
    }
    for code, bars in data.items():
        use = bars[-640:] if len(bars) > 640 else bars
        weeks = resample_weekly(use)
        raw = _walk(weeks)
        stair = detect(bars)
        assert raw, code
        assert raw[-1]["kind"] == stair["phase"], (code, raw[-1], stair["phase"])
        assert raw[-1]["end_d"] == weeks[-1]["d"], (code, raw[-1], weeks[-1]["d"])
        assert stair["steps"][-1]["kind"] == raw[-1]["kind"]
        assert stair["steps"][-1]["end_d"] == raw[-1]["end_d"]
        for s in raw:
            assert s["start_d"] <= s["end_d"], (code, s)
            if s["kind"] == "impulse_up":
                assert s["weeks"] <= IMPULSE_MAX_WEEKS, (code, s)
        for prev, nxt in zip(raw, raw[1:]):
            assert prev["end_d"] <= nxt["start_d"], (code, prev, nxt)
            assert prev["end"] <= nxt["start"], (code, prev, nxt)
            assert prev["start"] <= nxt["start"], (code, prev, nxt)
        if code in expect_phase:
            assert stair["phase"] == expect_phase[code], (code, stair["phase"])
        dd = stair.get("drawdown_from_cycle_high_pct")
        if dd is not None and dd >= -8.0:
            assert stair["phase"] not in ("down_consolidation", "down_impulse", "down_break")


def test_fixture_wyckoff_stages_unchanged():
    """台阶接入后，2026-11-23 三票既有阶段/子状态不得漂移。"""
    import json
    fixture = os.path.join(_ROOT, "tests", "fixtures", "wyckoff_bars_2026-11-23.json")
    data = json.load(open(fixture, encoding="utf-8"))
    expect = {
        "688981": ("accumulation", "JOC回踩"),
        "688018": ("markup", "中继回调"),
        "603236": ("distribution", "低量反抽"),
    }
    for code, (stage, sub) in expect.items():
        res = stage_of(data[code]["bars"], code=code, name=data[code]["name"])
        assert res["stage"] == stage
        assert res["sub_stage"] == sub
        assert res["staircase"]["is_short_signal"] is False
        gate = judge(res)
        if stage == "distribution":
            assert gate["verdict"] == "deny"
        else:
            assert gate["verdict"] == "pass"
