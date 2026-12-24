# -*- coding: utf-8 -*-
"""周线台阶识别（通用形态标注，不是某只票的规则）。

最强动量股走台阶、不走直线：几周内爆发上涨，随后紧凑整理数周到数月，
再突破后再走一段爆发。趋势结束时先筑顶、再向下破位，之后常反过来
一级一级往下走：急跌、整理、再破位。

本模块只描述当前处在台阶的哪一段，以及上一段上涨幅度/周数、
整理周数与区间收窄程度。不产生买卖结论，不把下跌台阶当成做空信号。
由 gates/wyckoff_stage.py 消费，用来把威科夫阶段分得更细。

台阶腿按时间从左到右切，起止日期不得颠倒。当前相位看近 52 周高低点：
距高点只回撤几个百分点时，不得标成下跌中整理。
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
NEAR_HIGH = 0.08
REBREAK_BUF = 0.01
REBREAK_FRESH = 2
TOPPING_MIN_WEEKS = 4
TOPPING_REBOUND = 0.92
TOPPING_PULLBACK = 0.82
DOWN_IMPULSE_MIN = 0.18
CYCLE_WEEKS = 52
CONS_MAX_WEEKS = 26
BASE_RANGE_MAX = 22.0
# 美股取数的 n 只是最少根数，常返回上市以来全部日线。台阶只看最近这段。
STAIR_BARS = 640
# 上一段上涨按爆发腿计，超过约一个季度的慢涨不并成一段
IMPULSE_MAX_WEEKS = 16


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
        "last_impulse_start": None, "last_impulse_end": None,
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


def _window_high(weeks, lookback=CYCLE_WEEKS):
    start = max(0, len(weeks) - lookback)
    hi = max(w["h"] for w in weeks[start:])
    idx = max(i for i in range(start, len(weeks)) if weeks[i]["h"] == hi)
    return hi, idx, weeks[idx]["d"]


def _step(kind, weeks, start, end, pct=None):
    if start > end:
        start, end = end, start
    start = max(0, int(start))
    end = min(len(weeks) - 1, int(end))
    return {
        "kind": kind, "start": start, "end": end,
        "start_d": weeks[start]["d"], "end_d": weeks[end]["d"],
        "pct": None if pct is None else round(pct, 2),
        "weeks": max(1, end - start + 1),
    }


def detect(bars):
    """日线 → 周线台阶标注。纯函数，不联网。"""
    if bars and len(bars) > STAIR_BARS:
        bars = bars[-STAIR_BARS:]
    weeks = resample_weekly(bars)
    n = len(weeks)
    if n < MIN_WEEKS:
        return _unknown("周线不足 %d<%d" % (n, MIN_WEEKS), n)

    cycle_high, cycle_idx, cycle_date = _window_high(weeks, CYCLE_WEEKS)
    last = weeks[-1]
    dd = (last["c"] / cycle_high - 1.0) * 100.0 if cycle_high else None
    raw_steps = _walk(weeks)
    phase, cons_start, cons_end, note = _current_phase(
        weeks, cycle_idx, cycle_high, dd)
    latest = _latest_impulse(weeks)
    steps = _align_steps(weeks, raw_steps, phase, cons_start, latest)

    impulse_pct = impulse_weeks = None
    impulse_start = impulse_end = None
    if latest is not None:
        impulse_start = weeks[latest[0]]["d"]
        impulse_end = weeks[latest[1]]["d"]
        impulse_pct = latest[2]
        impulse_weeks = latest[1] - latest[0] + 1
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

    pub_steps = []
    for s in steps[-10:]:
        row = {k: s[k] for k in ("kind", "start_d", "end_d", "pct", "weeks") if k in s}
        pub_steps.append(row)

    return {
        "ok": True, "reason": None, "weeks": n,
        "phase": phase, "phase_cn": PHASES.get(phase, phase),
        "regime": regime,
        "last_impulse_pct": _r2(impulse_pct, 1),
        "last_impulse_weeks": impulse_weeks,
        "last_impulse_start": impulse_start,
        "last_impulse_end": impulse_end,
        "cons_weeks": cons_weeks,
        "cons_range_pct": _r2(cons_range, 1),
        "cons_narrowing": _r2(cons_narrow, 2),
        "cycle_high": _r2(cycle_high),
        "cycle_high_date": cycle_date,
        "drawdown_from_cycle_high_pct": _r2(dd, 1),
        "steps_up": steps_up,
        "steps": pub_steps,
        "note": note,
        "is_short_signal": False,
    }


def _walk(weeks):
    """从左到右切台阶腿。下跌段结束后继续往后走，直到最近一周。"""
    n = len(weeks)
    steps = []
    i = 0
    guard = 0
    while i < n and guard < n * 4:
        guard += 1
        found = _impulse_up_from(weeks, i)
        if found is None:
            down_steps, nxt = _walk_down(weeks, i)
            steps.extend(down_steps)
            if nxt is None or nxt <= i or nxt >= n:
                break
            i = nxt
            continue
        lo_i, hi_i, lo, hi, still_open = found
        steps.append(_step("impulse_up", weeks, lo_i, hi_i, (hi / lo - 1.0) * 100.0))
        if still_open:
            break
        cons_start = hi_i + 1
        if cons_start >= n:
            break
        event, event_i, cons_end = _pause_after_high(weeks, hi_i, hi)
        if event == "rebreak":
            if cons_end >= cons_start:
                steps.append(_step("up_consolidation", weeks, cons_start, cons_end))
            steps.append(_step("rebreak", weeks, event_i, event_i))
            if event_i <= i:
                break
            i = event_i
            continue
        if event == "topping":
            if cons_end >= cons_start:
                steps.append(_step("topping", weeks, cons_start, cons_end))
            down_steps, nxt = _walk_down(weeks, event_i)
            steps.extend(down_steps)
        elif event == "down_impulse":
            down_steps, nxt = _walk_down(weeks, event_i)
            steps.extend(down_steps)
        elif event == "up_consolidation":
            if cons_end >= cons_start:
                steps.append(_step("up_consolidation", weeks, cons_start, cons_end))
            break
        else:
            break
        if nxt is None or nxt <= event_i or nxt >= n:
            break
        i = nxt
    return steps


def _impulse_up_from(weeks, start):
    """从 start 向右找一段低点到高点的上涨。返回 (lo_i, hi_i, lo, hi, still_open)。"""
    n = len(weeks)
    if start >= n - 1:
        return None
    lo_i = start
    lo = weeks[start]["l"]
    # 起涨前允许低点后移，但低点必须出现在高点之前
    j = start
    hi_i = start
    hi = weeks[start]["h"]
    last_high_i = start
    while j < n:
        gain_now = hi / lo - 1.0 if lo else 0.0
        if weeks[j]["l"] < lo and gain_now < IMPULSE_MIN:
            lo = weeks[j]["l"]
            lo_i = j
            hi = weeks[j]["h"]
            hi_i = j
            last_high_i = j
        if weeks[j]["h"] > hi:
            hi = weeks[j]["h"]
            hi_i = j
            last_high_i = j
        gain = hi / lo - 1.0 if lo else 0.0
        # 高低点振幅不够：下跌周的长影线不能算上涨腿
        closed_up = bool(lo) and weeks[hi_i]["c"] >= lo * (1.0 + IMPULSE_MIN)
        paused = (j - last_high_i) >= PAUSE_WEEKS
        dropped = bool(hi) and weeks[j]["c"] <= hi * (1.0 - HEALTHY_DD)
        if gain >= IMPULSE_MIN and closed_up and hi_i >= lo_i and (paused or dropped):
            return lo_i, hi_i, lo, hi, False
        if gain >= IMPULSE_MIN and closed_up and hi_i >= lo_i and j == n - 1:
            still_open = (j - last_high_i) < PAUSE_WEEKS and not dropped
            return lo_i, hi_i, lo, hi, still_open
        j += 1
    return None


def _pause_after_high(weeks, hi_i, impulse_high):
    """高点之后：整理、再突破、筑顶或向下破位。"""
    n = len(weeks)
    cons_start = hi_i + 1
    k = cons_start
    while k < n:
        close = weeks[k]["c"]
        weeks_in = k - cons_start + 1
        if close > impulse_high * (1.0 + REBREAK_BUF):
            return "rebreak", k, k - 1
        if close <= impulse_high * (1.0 - HEALTHY_DD):
            rebound_high = max(weeks[t]["h"] for t in range(cons_start, k + 1))
            pull_low = min(weeks[t]["l"] for t in range(cons_start, k + 1))
            if (weeks_in >= TOPPING_MIN_WEEKS
                    and rebound_high < impulse_high * TOPPING_REBOUND
                    and pull_low < impulse_high * TOPPING_PULLBACK):
                return "topping", k, k
            return "down_impulse", k, k
        k += 1
    return "up_consolidation", n - 1, n - 1


def _walk_down(weeks, start):
    """下跌腿。返回 (steps, next_i)。next_i 是收复后应继续的周；走完则 >= n。"""
    n = len(weeks)
    steps = []
    i = start
    guard = 0
    while i < n and guard < n * 2:
        guard += 1
        found = _impulse_down_from(weeks, i)
        if found is None:
            return steps, None
        hi_i, lo_i, hi, lo, still_open = found
        drop = (1.0 - lo / hi) * 100.0 if hi else None
        if drop is None or drop < DOWN_IMPULSE_MIN * 100.0:
            return steps, None
        steps.append(_step("down_impulse", weeks, hi_i, lo_i, drop))
        if still_open or lo_i + 1 >= n:
            return steps, n
        cons_start = lo_i + 1
        box_low = lo
        k = cons_start
        broke = False
        while k < n:
            if weeks[k]["c"] < box_low * (1.0 - REBREAK_BUF) and k > cons_start:
                if k - 1 >= cons_start:
                    steps.append(_step("down_consolidation", weeks, cons_start, k - 1))
                steps.append(_step("down_break", weeks, k, k))
                i = k
                broke = True
                break
            # 收盘重新站上这段下跌的起点高点，结束下跌腿，从收复周继续
            if weeks[k]["c"] >= hi * (1.0 - 0.02):
                if k - 1 >= cons_start:
                    steps.append(_step("down_consolidation", weeks, cons_start, k - 1))
                return steps, k
            k += 1
        if broke:
            continue
        steps.append(_step("down_consolidation", weeks, cons_start, n - 1))
        return steps, n
    return steps, None


def _impulse_down_from(weeks, start):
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
        drop_now = 1.0 - lo / hi if hi else 0.0
        # 下跌尚未达到门槛前，高点可以后移，但高点不得晚于最终低点
        if weeks[j]["h"] > hi and drop_now < DOWN_IMPULSE_MIN:
            hi = weeks[j]["h"]
            hi_i = j
            lo = weeks[j]["l"]
            lo_i = j
            last_low_i = j
        if weeks[j]["l"] < lo:
            lo = weeks[j]["l"]
            lo_i = j
            last_low_i = j
        drop = 1.0 - lo / hi if hi else 0.0
        paused = (j - last_low_i) >= PAUSE_WEEKS
        bounced = bool(lo) and weeks[j]["c"] >= lo * (1.0 + DOWN_IMPULSE_MIN)
        if drop >= DOWN_IMPULSE_MIN and lo_i >= hi_i and (paused or bounced):
            return hi_i, lo_i, hi, lo, False
        if drop >= DOWN_IMPULSE_MIN and lo_i >= hi_i and j == n - 1:
            still_open = (j - last_low_i) < PAUSE_WEEKS and not bounced
            return hi_i, lo_i, hi, lo, still_open
        j += 1
    return None


def _latest_impulse(weeks):
    """最近一段收盘确认的上涨腿。下跌状态机漏掉的反弹也算，避免停在多年前。"""
    n = len(weeks)
    best = None
    i = 0
    guard = 0
    while i < n - 1 and guard < n * 4:
        guard += 1
        found = _impulse_up_from(weeks, i)
        if not found:
            i += 1
            continue
        lo_i, hi_i, lo, hi, _still = found
        if hi_i >= lo_i and lo:
            span = hi_i - lo_i + 1
            if span > IMPULSE_MAX_WEEKS:
                lo2 = hi_i - IMPULSE_MAX_WEEKS + 1
                lo_s = min(weeks[t]["l"] for t in range(lo2, hi_i + 1))
                hi_s = max(weeks[t]["h"] for t in range(lo2, hi_i + 1))
                if lo_s and weeks[hi_i]["c"] >= lo_s * (1.0 + IMPULSE_MIN):
                    lo_i, lo, hi = lo2, lo_s, hi_s
            if lo and weeks[hi_i]["c"] >= lo * (1.0 + IMPULSE_MIN):
                best = (lo_i, hi_i, (hi / lo - 1.0) * 100.0)
        i = hi_i + 1 if hi_i >= i else i + 1
    return best


def _align_steps(weeks, steps, phase, cons_start, latest=None):
    """段落收到最近一周，最后一段与当前相位一致。"""
    n = len(weeks)
    if n == 0 or phase not in PHASES or phase in ("none", "unknown"):
        return steps
    last_i = n - 1
    out = []
    for s in steps or []:
        if s.get("start") is None or s.get("end") is None:
            continue
        if s["start"] <= s["end"]:
            out.append(dict(s))
    if out and out[-1]["kind"] == phase and out[-1]["end"] == last_i:
        return out
    if phase in ("rebreak", "down_break"):
        c0 = last_i
    elif phase == "impulse_up" and latest is not None:
        c0 = latest[0]
    elif phase == "down_impulse":
        c0 = max(0, last_i - PAUSE_WEEKS + 1)
    elif cons_start is not None:
        c0 = max(0, min(int(cons_start), last_i))
    elif out and out[-1]["end"] < last_i:
        c0 = out[-1]["end"] + 1
    elif out:
        c0 = out[-1]["start"]
    else:
        c0 = max(0, last_i - PAUSE_WEEKS + 1)
    while out and out[-1]["start"] >= c0:
        out.pop()
    if out and out[-1]["end"] >= c0:
        end = c0 - 1
        if end < out[-1]["start"]:
            out.pop()
        else:
            out[-1]["end"] = end
            out[-1]["end_d"] = weeks[end]["d"]
            out[-1]["weeks"] = end - out[-1]["start"] + 1
    out.append(_step(phase, weeks, c0, last_i))
    return out


def _recent_low_after(weeks, high_idx):
    if high_idx >= len(weeks) - 1:
        return weeks[-1]["l"], len(weeks) - 1
    lo = weeks[high_idx + 1]["l"]
    lo_i = high_idx + 1
    for i in range(high_idx + 1, len(weeks)):
        if weeks[i]["l"] < lo:
            lo, lo_i = weeks[i]["l"], i
    return lo, lo_i


def _basing(weeks, n=4):
    seg = weeks[-n:] if len(weeks) >= n else weeks
    rng = _range_pct(seg)
    return rng is not None and rng <= BASE_RANGE_MAX


def _current_phase(weeks, cycle_idx, cycle_high, dd):
    n = len(weeks)
    last_i = n - 1
    last_c = weeks[-1]["c"]
    weeks_since_high = last_i - cycle_idx
    dd_frac = (dd / 100.0) if dd is not None else 0.0

    if _fresh_rebreak(weeks):
        return "rebreak", None, None, "整理后收盘重新站上前一段整理上沿"

    if dd_frac >= -NEAR_HIGH:
        if weeks_since_high >= PAUSE_WEEKS:
            c0 = min(cycle_idx + 1, last_i)
            return ("up_consolidation", c0, last_i,
                    "上涨后的整理，用来准备下一次入场，不在爆发中途追")
        return "impulse_up", None, None, "周线处于爆发上涨段"

    if dd_frac >= -HEALTHY_DD:
        pull_low, _ = _recent_low_after(weeks, cycle_idx)
        # 反抽高点不含见顶那一周，否则 rebound 恒等于 cycle high，筑顶永远不成立
        after = weeks[cycle_idx + 1:]
        rebound_high = max((w["h"] for w in after), default=0.0)
        c0 = min(cycle_idx + 1, last_i)
        if (weeks_since_high >= TOPPING_MIN_WEEKS
                and rebound_high < cycle_high * TOPPING_REBOUND
                and pull_low < cycle_high * TOPPING_PULLBACK):
            return "topping", c0, last_i, "高点后反抽未创新高，趋势进入筑顶观察"
        return ("up_consolidation", c0, last_i,
                "上涨后的整理，用来准备下一次入场，不在爆发中途追")

    low_after, low_idx = _recent_low_after(weeks, cycle_idx)
    drop_from_high = 1.0 - low_after / cycle_high if cycle_high else 0.0
    weeks_since_low = last_i - low_idx
    # 当前下跌腿：从高点后的反抽高点或 52 周高点之后算
    leg_high = max(w["h"] for w in weeks[cycle_idx:])
    drop_now = 1.0 - last_c / leg_high if leg_high else 0.0

    basing = _basing(weeks, 4) or weeks_since_low >= PAUSE_WEEKS
    still_falling = (weeks_since_low < PAUSE_WEEKS
                     and last_c <= low_after * 1.05
                     and drop_now >= DOWN_IMPULSE_MIN
                     and not _basing(weeks, 3))
    if still_falling and drop_from_high >= DOWN_IMPULSE_MIN:
        return "down_impulse", None, None, "顶部或整理破位后的急跌"

    if drop_from_high >= DOWN_IMPULSE_MIN and _fresh_down_break(weeks):
        return "down_break", last_i, last_i, "下跌整理后再向下破位，不是做空信号"

    cons_start = min(low_idx + 1, last_i) if weeks_since_low >= 1 else max(0, last_i - 3)
    if last_i - cons_start + 1 > CONS_MAX_WEEKS:
        cons_start = last_i - CONS_MAX_WEEKS + 1
    if basing or last_c > low_after * 1.03:
        return ("down_consolidation", cons_start, last_i,
                "顶部破位后的下跌整理，不是上涨趋势中的健康停顿")
    return "down_impulse", None, None, "顶部或整理破位后的急跌"


def _fresh_down_break(weeks):
    """最近一两周收盘跌破此前整理低点。"""
    n = len(weeks)
    if n < PAUSE_WEEKS + 2:
        return False
    for age in range(REBREAK_FRESH):
        i = n - 1 - age
        if i < PAUSE_WEEKS:
            continue
        prior = weeks[max(0, i - 8):i]
        if len(prior) < PAUSE_WEEKS:
            continue
        box_low = min(w["l"] for w in prior)
        rng = _range_pct(prior)
        if (weeks[i]["c"] < box_low * (1.0 - REBREAK_BUF)
                and rng is not None and rng <= 35):
            return True
    return False


def _fresh_rebreak(weeks):
    n = len(weeks)
    if n < PAUSE_WEEKS + 2:
        return False
    for age in range(REBREAK_FRESH):
        i = n - 1 - age
        if i < PAUSE_WEEKS:
            continue
        prior = weeks[max(0, i - 8):i]
        if len(prior) < PAUSE_WEEKS:
            continue
        box_high = max(w["h"] for w in prior)
        rng = _range_pct(prior)
        if (weeks[i]["c"] > box_high * (1.0 + REBREAK_BUF)
                and rng is not None and rng <= 35):
            return True
    return False


def refine_wyckoff_detail(stage, sub_stage, stair):
    """把台阶相位翻译成威科夫细分说明。不改 stage 键，不改买卖结论。"""
    if not isinstance(stair, dict) or not stair.get("ok"):
        return None
    phase = stair.get("phase")
    if phase in (None, "unknown", "none"):
        return None
    dd = stair.get("drawdown_from_cycle_high_pct")
    if (dd is not None and dd >= -NEAR_HIGH * 100
            and phase in ("down_consolidation", "down_impulse", "down_break")):
        phase = "up_consolidation"
    if stage == "markup" and phase in ("down_consolidation", "down_impulse", "down_break"):
        # 威科夫已判上涨时，细分不得写成下跌中整理
        phase = "up_consolidation"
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
    return PHASES.get(phase, stair.get("phase_cn"))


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
