# -*- coding: utf-8 -*-
"""周线台阶识别（通用形态标注，不是某只票的规则）。

最强动量股走台阶、不走直线：几周内爆发上涨，随后紧凑整理数周到数月，
再突破后再走一段爆发。趋势结束时先筑顶、再向下破位，之后常反过来
一级一级往下走：急跌、整理、再破位。

本模块只描述当前处在台阶的哪一段，以及上一段上涨幅度/周数、
整理周数与区间收窄程度。不产生买卖结论，不把下跌台阶当成做空信号。
由 gates/wyckoff_stage.py 消费，用来把威科夫阶段分得更细。
"""
from __future__ import annotations

PHASES = {
    "impulse_up": "爆发上涨",
    "up_consolidation": "上涨后整理",
    "rebreak": "整理后再突破",
    "topping": "筑顶",
    "down_impulse": "急跌",
    "down_consolidation": "急跌后整理",
    "down_break": "再破位",
    "none": "无明显台阶",
    "unknown": "周线样本不足",
}

MIN_WEEKS = 16
PAUSE_WEEKS = 3
IMPULSE_MIN = 0.25
HEALTHY_DD = 0.32
REBREAK_BUF = 0.01
REBREAK_FRESH = 2
TOPPING_MIN_WEEKS = 4
TOPPING_REBOUND = 0.92
TOPPING_PULLBACK = 0.82
DOWN_IMPULSE_MIN = 0.18
RECLAIM_BUF = 0.02


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _r2(v, nd=2):
    v = _num(v)
    return round(v, nd) if v is not None else None


def resample_weekly(bars):
    """日线聚合成周线。复用均线生命周期的 ISO 周聚合，避免两套周线口径。"""
    try:
        from gates.ma_lifecycle import resample_weekly as _rw
    except ImportError:  # noqa: BLE001
        from ma_lifecycle import resample_weekly as _rw
    clean = []
    for b in bars or []:
        if b.get("d") is None:
            continue
        if any(_num(b.get(k)) is None for k in ("o", "h", "l", "c")):
            continue
        clean.append({
            "d": str(b["d"])[:10],
            "o": float(b["o"]), "h": float(b["h"]),
            "l": float(b["l"]), "c": float(b["c"]),
            "v": float(b.get("v") or 0),
        })
    return _rw(clean)


def _unknown(reason, weeks=0):
    return {
        "ok": False, "reason": reason, "weeks": weeks,
        "phase": "unknown", "phase_cn": PHASES["unknown"],
        "regime": "unknown",
        "last_impulse_pct": None, "last_impulse_weeks": None,
        "cons_weeks": None, "cons_range_pct": None, "cons_narrowing": None,
        "cycle_high": None, "cycle_high_date": None,
        "drawdown_from_cycle_high_pct": None,
        "steps_up": 0, "note": reason,
        "is_short_signal": False,
    }


def _range_pct(weeks):
    if not weeks:
        return None
    hi = max(w["h"] for w in weeks)
    lo = min(w["l"] for w in weeks)
    mid = (hi + lo) / 2.0
    if mid <= 0:
        return None
    return (hi - lo) / mid * 100.0


def _narrowing(weeks):
    """整理后半段振幅 / 前半段振幅；小于 1 表示区间在收窄。"""
    if len(weeks) < 4:
        return None
    mid = len(weeks) // 2
    first, second = weeks[:mid], weeks[mid:]
    r1 = max(w["h"] for w in first) - min(w["l"] for w in first)
    r2 = max(w["h"] for w in second) - min(w["l"] for w in second)
    if r1 <= 0:
        return None
    return r2 / r1


def _cycle_high(weeks):
    hi = max(w["h"] for w in weeks)
    idx = max(i for i, w in enumerate(weeks) if w["h"] == hi)
    return hi, idx, weeks[idx]["d"]


def detect(bars):
    """日线 → 周线台阶标注。纯函数，不联网。"""
    weeks = resample_weekly(bars)
    n = len(weeks)
    if n < MIN_WEEKS:
        return _unknown("周线不足 %d<%d" % (n, MIN_WEEKS), n)

    cycle_high, cycle_idx, cycle_date = _cycle_high(weeks)
    last = weeks[-1]
    dd = (last["c"] / cycle_high - 1.0) * 100.0 if cycle_high else None
    steps = _walk(weeks)
    phase, cons_start, cons_end, note = _current_phase(
        weeks, steps, cycle_idx, cycle_high, dd)

    impulse_pct = impulse_weeks = None
    for s in reversed(steps):
        if s["kind"] == "impulse_up":
            impulse_pct, impulse_weeks = s.get("pct"), s.get("weeks")
            break
    cons_weeks = cons_range = cons_narrow = None
    if cons_start is not None and cons_end is not None and cons_start <= cons_end:
        seg = weeks[cons_start:cons_end + 1]
        cons_weeks = len(seg)
        cons_range = _range_pct(seg)
        cons_narrow = _narrowing(seg)
    steps_up = sum(1 for s in steps if s["kind"] == "impulse_up")

    regime = "none"
    if phase in ("impulse_up", "up_consolidation", "rebreak"):
        regime = "up"
    elif phase == "topping":
        regime = "top"
    elif phase in ("down_impulse", "down_consolidation", "down_break"):
        regime = "down"

    return {
        "ok": True, "reason": None, "weeks": n,
        "phase": phase, "phase_cn": PHASES.get(phase, phase),
        "regime": regime,
        "last_impulse_pct": _r2(impulse_pct, 1),
        "last_impulse_weeks": impulse_weeks,
        "cons_weeks": cons_weeks,
        "cons_range_pct": _r2(cons_range, 1),
        "cons_narrowing": _r2(cons_narrow, 2),
        "cycle_high": _r2(cycle_high),
        "cycle_high_date": cycle_date,
        "drawdown_from_cycle_high_pct": _r2(dd, 1),
        "steps_up": steps_up,
        "steps": [{k: s[k] for k in ("kind", "start_d", "end_d", "pct", "weeks")
                   if k in s} for s in steps[-10:]],
        "note": note,
        "is_short_signal": False,
    }


def _step(kind, weeks, start, end, pct=None):
    start = max(0, start)
    end = min(len(weeks) - 1, end)
    return {
        "kind": kind, "start": start, "end": end,
        "start_d": weeks[start]["d"], "end_d": weeks[end]["d"],
        "pct": None if pct is None else round(pct, 2),
        "weeks": max(1, end - start + 1),
    }


def _walk(weeks):
    """状态机：上涨台阶与下跌台阶可互相切换，收复前高后重新数上涨。"""
    n = len(weeks)
    steps = []
    i = 0
    guard = 0
    while i < n and guard < n * 4:
        guard += 1
        found = _find_impulse_up(weeks, i)
        if found is None:
            break
        lo_i, hi_i, lo, hi, end_i, still_open = found
        steps.append(_step("impulse_up", weeks, lo_i, hi_i, (hi / lo - 1.0) * 100.0))
        if still_open:
            break
        cons = _read_up_pause(weeks, hi_i, hi)
        if cons is None:
            break
        kind, c0, c1, event_i = cons
        if kind == "up_consolidation" and c1 >= c0:
            steps.append(_step(kind, weeks, c0, c1))
        elif kind in ("topping", "down_impulse") and c1 >= c0:
            steps.append(_step(kind, weeks, c0, c1))
        if event_i is None:
            break
        if event_i < n and weeks[event_i]["c"] > hi * (1.0 + REBREAK_BUF):
            steps.append(_step("rebreak", weeks, event_i, event_i))
            i = event_i
            continue
        # 向下破位，进入下跌台阶；收复前高则回到上涨
        down_steps, resume_i = _walk_down(weeks, event_i, hi)
        steps.extend(down_steps)
        if resume_i is None:
            break
        i = resume_i
    return steps


def _find_impulse_up(weeks, start):
    """从 start 起找下一段涨幅达到门槛的上涨。返回低点/高点下标与是否仍在推进。"""
    n = len(weeks)
    if start >= n:
        return None
    lo_i = start
    lo = weeks[start]["l"]
    hi_i = start
    hi = weeks[start]["h"]
    last_high_i = start
    j = start
    while j < n:
        # 尚未创出有效新高前，允许低点下移，把起点放到真正的起涨低点
        if weeks[j]["l"] < lo and hi / max(lo, 1e-9) - 1.0 < IMPULSE_MIN:
            lo = weeks[j]["l"]
            lo_i = j
        if weeks[j]["h"] > hi:
            hi = weeks[j]["h"]
            hi_i = j
            last_high_i = j
        gain = hi / lo - 1.0 if lo else 0.0
        paused = (j - last_high_i) >= PAUSE_WEEKS
        dropped = bool(hi) and weeks[j]["c"] <= hi * (1.0 - HEALTHY_DD)
        if gain >= IMPULSE_MIN and (paused or dropped):
            return lo_i, hi_i, lo, hi, j, False
        if gain >= IMPULSE_MIN and j == n - 1:
            still_open = (j - last_high_i) < PAUSE_WEEKS and not dropped
            return lo_i, hi_i, lo, hi, j, still_open
        j += 1
    return None


def _read_up_pause(weeks, hi_i, impulse_high):
    """上涨高点之后：健康整理、再突破、筑顶或向下破位。

    返回 (kind, cons_start, cons_end, event_i)。
    event_i 为再突破或破位发生的周；走到尽头则为 None。
    """
    n = len(weeks)
    cons_start = hi_i + 1
    if cons_start >= n:
        return "up_consolidation", hi_i, hi_i, None
    box_high = impulse_high
    k = cons_start
    while k < n:
        close = weeks[k]["c"]
        weeks_in = k - cons_start + 1
        if close > box_high * (1.0 + REBREAK_BUF):
            kind = "up_consolidation" if weeks_in > 1 else "rebreak"
            cons_end = k - 1 if k > cons_start else cons_start
            return kind, cons_start, cons_end, k
        if close <= box_high * (1.0 - HEALTHY_DD):
            rebound_high = max(weeks[t]["h"] for t in range(cons_start, k + 1))
            pull_low = min(weeks[t]["l"] for t in range(cons_start, k + 1))
            if (weeks_in >= TOPPING_MIN_WEEKS
                    and rebound_high < box_high * TOPPING_REBOUND
                    and pull_low < box_high * TOPPING_PULLBACK):
                return "topping", cons_start, k, k
            return "down_impulse", cons_start, k, k
        k += 1
    weeks_in = n - cons_start
    rebound_high = max(weeks[t]["h"] for t in range(cons_start, n))
    pull_low = min(weeks[t]["l"] for t in range(cons_start, n))
    if (weeks_in >= TOPPING_MIN_WEEKS
            and rebound_high < box_high * TOPPING_REBOUND
            and pull_low < box_high * TOPPING_PULLBACK):
        return "topping", cons_start, n - 1, None
    return "up_consolidation", cons_start, n - 1, None


def _walk_down(weeks, start, origin_high):
    """破位后的下跌台阶。若收盘收复破位前高，返回恢复上涨的周下标。"""
    n = len(weeks)
    steps = []
    i = start
    guard = 0
    while i < n and guard < n * 3:
        guard += 1
        if weeks[i]["c"] >= origin_high * (1.0 - RECLAIM_BUF):
            return steps, i
        found = _find_impulse_down(weeks, i)
        if found is None:
            steps.append(_step("down_impulse", weeks, i, n - 1))
            return steps, None
        hi_i, lo_i, hi, lo, end_i, still_open = found
        drop_pct = (1.0 - lo / hi) * 100.0 if hi else None
        steps.append(_step("down_impulse", weeks, hi_i, lo_i, drop_pct))
        if still_open:
            return steps, None
        cons_start = lo_i + 1
        if cons_start >= n:
            return steps, None
        box_low = lo
        box_high = weeks[cons_start]["h"]
        k = cons_start
        resolved = False
        while k < n:
            box_high = max(box_high, weeks[k]["h"])
            close = weeks[k]["c"]
            if close >= origin_high * (1.0 - RECLAIM_BUF):
                if k > cons_start:
                    steps.append(_step("down_consolidation", weeks, cons_start, k - 1))
                return steps, k
            if close < box_low * (1.0 - REBREAK_BUF) and k > cons_start:
                steps.append(_step("down_consolidation", weeks, cons_start, k - 1))
                steps.append(_step("down_break", weeks, k, k))
                i = k
                resolved = True
                break
            k += 1
        if resolved:
            continue
        steps.append(_step("down_consolidation", weeks, cons_start, n - 1))
        return steps, None
    return steps, None


def _find_impulse_down(weeks, start):
    n = len(weeks)
    if start >= n:
        return None
    hi_i = start
    hi = weeks[start]["h"]
    lo_i = start
    lo = weeks[start]["l"]
    last_low_i = start
    j = start
    while j < n:
        if weeks[j]["h"] > hi and (1.0 - lo / max(hi, 1e-9)) < DOWN_IMPULSE_MIN:
            hi = weeks[j]["h"]
            hi_i = j
        if weeks[j]["l"] < lo:
            lo = weeks[j]["l"]
            lo_i = j
            last_low_i = j
        drop = 1.0 - lo / hi if hi else 0.0
        paused = (j - last_low_i) >= PAUSE_WEEKS
        bounced = bool(lo) and weeks[j]["c"] >= lo * (1.0 + DOWN_IMPULSE_MIN)
        if drop >= DOWN_IMPULSE_MIN and (paused or bounced):
            return hi_i, lo_i, hi, lo, j, False
        if drop >= DOWN_IMPULSE_MIN and j == n - 1:
            still_open = (j - last_low_i) < PAUSE_WEEKS and not bounced
            return hi_i, lo_i, hi, lo, j, still_open
        j += 1
    if n - 1 >= start:
        return start, n - 1, weeks[start]["h"], min(w["l"] for w in weeks[start:]), n - 1, True
    return None


def _current_phase(weeks, steps, cycle_idx, cycle_high, dd):
    n = len(weeks)
    last_i = n - 1
    if not steps:
        return "none", None, None, "未识别出足够幅度的周线台阶"
    last = steps[-1]
    kind = last["kind"]

    # 再突破只保留刚站上整理上沿的一两周，随后归入爆发上涨
    for s in reversed(steps):
        if s["kind"] == "rebreak" and (last_i - s["end"]) < REBREAK_FRESH:
            if kind in ("rebreak", "impulse_up"):
                return "rebreak", None, None, "整理后收盘重新站上前一段整理上沿"
        if s["kind"] == "rebreak":
            break

    if kind == "rebreak":
        kind = "impulse_up"

    if kind == "up_consolidation":
        c0, c1 = last["start"], last["end"]
        rebound_high = max(w["h"] for w in weeks[c0:c1 + 1])
        pull_low = min(w["l"] for w in weeks[c0:c1 + 1])
        weeks_since_high = last_i - cycle_idx
        near_high = dd is not None and dd > -HEALTHY_DD * 100
        if (weeks_since_high >= TOPPING_MIN_WEEKS
                and rebound_high < cycle_high * TOPPING_REBOUND
                and pull_low < cycle_high * TOPPING_PULLBACK
                and near_high):
            return "topping", c0, c1, "高点后反抽未创新高，趋势进入筑顶观察"
        return ("up_consolidation", c0, c1,
                "上涨后的整理，用来准备下一次入场，不在爆发中途追")

    if kind == "topping":
        return "topping", last["start"], last["end"], "上涨后筑顶，尚未确认向下破位"
    if kind == "impulse_up":
        return "impulse_up", None, None, "周线处于爆发上涨段"
    if kind == "down_consolidation":
        c0, c1 = last["start"], last["end"]
        rebound_high = max(w["h"] for w in weeks[c0:c1 + 1])
        pull_low = min(w["l"] for w in weeks[c0:c1 + 1])
        weeks_since_high = last_i - cycle_idx
        near_high = dd is not None and dd > -HEALTHY_DD * 100
        # 急跌后反抽回到高点附近、但未创新高：仍按筑顶读，不把反抽当成新的上涨台阶
        if (weeks_since_high >= TOPPING_MIN_WEEKS
                and rebound_high < cycle_high * TOPPING_REBOUND
                and pull_low < cycle_high * TOPPING_PULLBACK
                and near_high):
            return "topping", c0, c1, "高点后反抽未创新高，趋势进入筑顶观察"
        return ("down_consolidation", c0, c1,
                "顶部破位后的下跌整理，不是上涨趋势中的健康停顿")
    if kind == "down_break":
        return "down_break", None, None, "下跌整理后再破位，上涨趋势已结束"
    if kind == "down_impulse":
        return "down_impulse", None, None, "顶部或整理破位后的急跌"
    return "none", None, None, "未识别出足够幅度的周线台阶"


def refine_wyckoff_detail(stage, sub_stage, stair):
    """把台阶相位翻译成威科夫细分说明。不改 stage 键，不改买卖结论。"""
    if not isinstance(stair, dict) or not stair.get("ok"):
        return None
    phase = stair.get("phase")
    if phase in (None, "unknown", "none"):
        return None
    if stage == "markup" and phase == "up_consolidation":
        return "上涨中停顿/再吸筹"
    if stage == "markup" and phase == "impulse_up":
        return "爆发上涨"
    if stage == "markup" and phase == "rebreak":
        return "整理后再突破"
    if phase == "topping":
        return "筑顶"
    if phase == "down_consolidation":
        return "下跌中整理"
    if phase in ("down_impulse", "down_break"):
        return "下跌台阶"
    if stage in ("markdown", "transition", "distribution") and phase == "up_consolidation":
        return "周线仍像上涨后整理"
    return stair.get("phase_cn")


def summary_line(stair):
    if not isinstance(stair, dict) or not stair.get("ok"):
        reason = (stair or {}).get("reason") if isinstance(stair, dict) else None
        return "周线台阶：未知（%s）" % (reason or "样本不足")
    parts = ["周线台阶：%s" % stair.get("phase_cn")]
    if stair.get("last_impulse_pct") is not None:
        parts.append("上一段上涨 %s%% / %s 周" % (
            stair["last_impulse_pct"], stair.get("last_impulse_weeks") or "—"))
    if stair.get("cons_weeks"):
        narrow = stair.get("cons_narrowing")
        extra = "，收窄比 %s" % narrow if narrow is not None else ""
        parts.append("整理 %s 周，区间 %s%%%s" % (
            stair["cons_weeks"], stair.get("cons_range_pct"), extra))
    if stair.get("drawdown_from_cycle_high_pct") is not None:
        parts.append("距周线高点 %s%%" % stair["drawdown_from_cycle_high_pct"])
    return "；".join(parts)
