#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""周线底部 + 量先于价 观察扫描。

定位：watch / candidate 过滤器，不是买点引擎。
  - 不改日线 T0、20d/60d 突破、回踩买区；
  - 不发追涨买单；突破周涨幅过大时 entry_mode=wait_pullback；
  - 周线收盘站上 pivot 才算突破，盘中刺破不算。

用法：
  python gates/weekly_base.py
  python gates/weekly_base.py SNDK MU
  python gates/weekly_base.py --json
  python gates/weekly_base.py --pool watch/pool_us.json
  python gates/weekly_base.py --pool watch/watch_cn.json
  python gates/weekly_base.py SNDK --data out_us/snap.json
  python gates/weekly_base.py 300604
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gates.weekly_staircase import resample_weekly  # noqa: E402

DEFAULT_POOL = os.path.join("watch", "pool_us.json")
FETCH_N = 400

BASE_MIN_WEEKS = 10
BASE_MAX_WEEKS = 30
IPO_MIN_WEEKS = 10
IPO_HISTORY_WEEKS = 40
DEPTH_MIN = 0.14
DEPTH_MAX = 0.39
LONG_DEPTH_MAX = 0.24
DEEP_DEPTH_MIN = 0.30
SECOND_LEG_RALLY = 0.30
APPROACH_PCT = 0.10
EXTENDED_GAIN = 0.15
POST_BREAKOUT_WEEKS = 6
HIGH_VOL_MULT = 1.50
VBP_LOOKBACK = 26
DEEP_BREAKOUT_VOL = 2.0
IPO_VOL_MIN = 0.50
VOLUME_GAP_MULT = 5.0
VOLUME_GAP_GAIN = 0.15
VOL_AVG_WEEKS = 10
QUIET_NET_MAX = 0.25
CONTRACT_RATIO = 0.85
DRYUP_RATIO = 0.85
FALL_PCT = 0.03
# 第二段整理的上沿常出现在窗口前半，不必钉死在最初 3 周
HIGH_FRONT_FRAC = 0.50
# 台阶爬升：高点在右侧，但周振幅要紧、低点抬高、收盘贴近上沿
STAIR_DEPTH_MAX = 0.28
STAIR_NEAR_PCT = 0.08
STAIR_MEDIAN_RANGE = 0.08
STAIR_MIN_DOWN_WEEKS = 2
# 深跌后收回：允许净涨幅超过安静底 25%，但末端要收成平台
RECOVERY_NET_MAX = 0.48
RECOVERY_CLIMB_MIN = 0.18
RECOVERY_LATE_WEEKS = 4
RECOVERY_LATE_RANGE = 0.55
# 左侧冲高已过时，改用近端平台高点做 pivot
PLATFORM_WEEKS = 6
PLATFORM_GAP = 0.04
PLATFORM_GAP_MAX = 0.10
PLATFORM_NEAR = 0.88
PLATFORM_PULLBACK = 0.12
PLATFORM_EXTEND = 1.03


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


def _is_us(code):
    c = str(code).strip()
    return not (c.isdigit() and len(c) == 6)


def _avg(vals):
    xs = [x for x in vals if x is not None]
    if not xs:
        return None
    return sum(xs) / float(len(xs))


def _parse_date(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def last_week_complete(daily_bars, as_of=None):
    """最后一根日线所在 ISO 周是否已走完。

    周五及以后视为当周收完；若最后一根已落在更早的 ISO 周，也视为收完。
    """
    if not daily_bars:
        return False
    last = _parse_date(daily_bars[-1].get("d"))
    if last is None:
        return False
    today = as_of or dt.date.today()
    if last.isocalendar()[:2] < today.isocalendar()[:2]:
        return True
    if last.weekday() >= 4:
        return True
    # 周末且最后一根落在本周：周五休市时周四即当周收完
    if today.weekday() >= 5 and last.isocalendar()[:2] == today.isocalendar()[:2]:
        return True
    return False


def completed_weeks(daily_bars, as_of=None):
    """日线 → 已完成周线。未完成的当周丢掉，避免把半周收盘当周线收盘。"""
    weeks = resample_weekly(daily_bars)
    complete = last_week_complete(daily_bars, as_of=as_of)
    forming = None
    if weeks and not complete:
        forming = weeks[-1]
        weeks = weeks[:-1]
    return weeks, complete, forming


def _week_chg(prev, cur):
    if not prev or not prev.get("c"):
        if cur.get("o"):
            return cur["c"] / cur["o"] - 1.0
        return 0.0
    return cur["c"] / prev["c"] - 1.0


def _falling_week(prev, cur):
    chg = _week_chg(prev, cur)
    if chg <= -FALL_PCT:
        return True
    return cur["c"] < cur["o"] and chg < 0


def _vol_avg(weeks, end_idx, n=VOL_AVG_WEEKS):
    start = max(0, end_idx - n)
    chunk = weeks[start:end_idx]
    if not chunk:
        chunk = weeks[max(0, end_idx - n):end_idx + 1]
    return _avg([w.get("v") or 0.0 for w in chunk]) or 0.0


def _depth(window):
    hi = max(w["h"] for w in window)
    lo = min(w["l"] for w in window)
    if hi <= 0:
        return None, hi, lo
    return (hi - lo) / hi, hi, lo


def _left_side_high(window):
    """底部上沿应出现在左侧前几周，避免把前一段拉升吞进整理窗口。"""
    if not window:
        return False
    win_high = max(w["h"] for w in window)
    for w in window[:3]:
        if w["h"] >= win_high * 0.995:
            return True
    return False


def _high_in_front_half(window):
    """第二段整理允许上沿落在窗口前半，仍拒绝高点出现在右侧末端。"""
    if not window:
        return False
    if _left_side_high(window):
        return True
    win_high = max(w["h"] for w in window)
    front = max(3, int(round(len(window) * HIGH_FRONT_FRAC)))
    for w in window[:front]:
        if w["h"] >= win_high * 0.995:
            return True
    return False


def _net_change(window):
    c0 = window[0]["c"]
    if c0 <= 0:
        return None
    return window[-1]["c"] / c0 - 1.0


def _quiet(window, depth=None):
    net = _net_change(window)
    if net is None:
        return False
    if abs(net) > QUIET_NET_MAX:
        return False
    lo = min(w["l"] for w in window)
    return window[-1]["c"] >= lo * 1.02


def _higher_lows(window):
    n = len(window)
    if n < 6:
        return False
    k = max(2, n // 3)
    early = min(w["l"] for w in window[:k])
    late = min(w["l"] for w in window[-k:])
    return late > early * 1.01


def _down_weeks(window):
    n = 0
    for i in range(1, len(window)):
        if window[i]["c"] < window[i - 1]["c"]:
            n += 1
    return n


def _median_week_range(window):
    xs = []
    for w in window:
        if w["c"] > 0:
            xs.append((w["h"] - w["l"]) / w["c"])
    if not xs:
        return None
    xs.sort()
    return xs[len(xs) // 2]


def _is_staircase(window):
    """右侧高点的缓慢抬升平台：低点抬高、收盘贴上沿、周振幅收敛。"""
    depth, hi, _lo = _depth(window)
    if depth is None or depth < DEPTH_MIN or depth > STAIR_DEPTH_MAX:
        return False
    if not _quiet(window, depth):
        return False
    if hi <= 0 or window[-1]["c"] < hi * (1.0 - STAIR_NEAR_PCT):
        return False
    if not _higher_lows(window):
        return False
    if _down_weeks(window) < STAIR_MIN_DOWN_WEEKS:
        return False
    med = _median_week_range(window)
    if med is None or med > STAIR_MEDIAN_RANGE:
        return False
    return True


def _is_recovery(window, weeks=None, start=None):
    """深跌后收回：先有一段回撤，低点在前半段，末端收成平台。"""
    depth, hi, lo = _depth(window)
    if depth is None or depth < DEPTH_MIN or depth > DEPTH_MAX:
        return False
    n = len(window)
    if n < BASE_MIN_WEEKS:
        return False
    low_idx = min(range(n), key=lambda i: window[i]["l"])
    if low_idx > int(n * 0.60):
        return False
    look = list(window[: max(3, low_idx + 1)])
    if weeks is not None and start:
        look = list(weeks[max(0, start - 6):start]) + look
    early_hi = max(w["h"] for w in look) if look else hi
    if early_hi <= 0 or (early_hi - lo) / early_hi < DEPTH_MIN:
        return False
    net = _net_change(window)
    if net is None or net < RECOVERY_CLIMB_MIN or net > RECOVERY_NET_MAX:
        return False
    if hi <= 0 or window[-1]["c"] < hi * (1.0 - APPROACH_PCT):
        return False
    late = window[-RECOVERY_LATE_WEEKS:]
    late_range = max(w["h"] for w in late) - min(w["l"] for w in late)
    full = hi - lo
    if full <= 0 or late_range > full * RECOVERY_LATE_RANGE:
        return False
    return window[-1]["c"] >= lo * 1.02


def _missed_higher_lid(weeks, start, window):
    """窗口起点落在更高上沿之后，说明真正的 lid 被切掉了。"""
    if start < 1 or not window:
        return False
    prev = weeks[max(0, start - 4):start]
    if not prev:
        return False
    prev_hi = max(w["h"] for w in prev)
    win_hi = max(w["h"] for w in window)
    return prev_hi > win_hi * 1.10


def _later_platform_pivot(window, last_close=None):
    """左侧冲高已过时，用近端平台高点作为当前 lid。"""
    if len(window) < PLATFORM_WEEKS + 2:
        return None
    hi = max(w["h"] for w in window)
    hi_idx = 0
    for i, w in enumerate(window):
        if w["h"] >= hi * 0.995:
            hi_idx = i
            break
    if hi_idx > len(window) - PLATFORM_WEEKS - 1:
        return None
    later = window[-PLATFORM_WEEKS:]
    plat = max(w["h"] for w in later)
    gap = 1.0 - plat / hi
    if gap < PLATFORM_GAP or gap > PLATFORM_GAP_MAX:
        return None
    after_high = window[hi_idx + 1:]
    if not after_high:
        return None
    pull_low = min(w["l"] for w in after_high)
    if (hi - pull_low) / hi < PLATFORM_PULLBACK:
        return None
    tested = sum(1 for w in later if w["h"] >= plat * 0.97)
    if tested < 2:
        return None
    last_c = window[-1]["c"] if last_close is None else last_close
    if last_c < plat * PLATFORM_NEAR or last_c > plat * PLATFORM_EXTEND:
        return None
    return plat


def _range_of(window):
    if not window:
        return None
    return max(w["h"] for w in window) - min(w["l"] for w in window)


def _contracting(window):
    if len(window) < 8:
        return False
    mid = len(window) // 2
    r1 = _range_of(window[:mid])
    r2 = _range_of(window[mid:])
    if not r1:
        return False
    return r2 < r1 * CONTRACT_RATIO


def _late_dryup(window):
    if len(window) < 6:
        return False
    late = _avg([w.get("v") or 0.0 for w in window[-3:]])
    early = _avg([w.get("v") or 0.0 for w in window[: max(3, len(window) // 2)]])
    if not early:
        return False
    return late <= early * DRYUP_RATIO


def detect_volume_before_price(weeks, base_start, base_end):
    """底部内、突破前的量先于价线索。放量下跌记派发，不记吸筹。"""
    clues = []
    dist_weeks = []
    if base_end < base_start or base_end >= len(weeks):
        return {"hit": False, "clues": [], "distribution_weeks": []}

    look_start = max(0, base_end - VBP_LOOKBACK + 1)
    max_i = look_start
    for i in range(look_start, base_end + 1):
        if (weeks[i].get("v") or 0) > (weeks[max_i].get("v") or 0):
            max_i = i
    prev_max = weeks[max_i - 1] if max_i > 0 else None
    if base_start <= max_i <= base_end:
        if _falling_week(prev_max, weeks[max_i]):
            dist_weeks.append(weeks[max_i]["d"])
        else:
            clues.append("six_month_high_volume_in_base")

    avg = _vol_avg(weeks, base_start)
    if avg <= 0:
        avg = _avg([weeks[i].get("v") or 0.0 for i in range(base_start, base_end + 1)]) or 0.0
    high_hold = 0
    base_low = min(weeks[i]["l"] for i in range(base_start, base_end + 1))
    held = True
    for i in range(base_start, base_end + 1):
        prev = weeks[i - 1] if i > 0 else None
        w = weeks[i]
        falling = _falling_week(prev, w)
        high = avg > 0 and (w.get("v") or 0) >= HIGH_VOL_MULT * avg
        if high and falling:
            dist_weeks.append(w["d"])
        elif high and not falling:
            high_hold += 1
        if w["c"] < base_low:
            held = False
    if high_hold >= 2 and held:
        clues.append("multi_high_volume_hold")

    run = 0
    for i in range(base_start + 1, base_end + 1):
        prev, cur = weeks[i - 1], weeks[i]
        vol_up = (cur.get("v") or 0) > (prev.get("v") or 0)
        px_hold = cur["c"] >= prev["c"] * (1.0 - FALL_PCT)
        if vol_up and px_hold and not _falling_week(prev, cur):
            run += 1
            if run >= 2:
                clues.append("rising_volume_price_hold")
                break
        else:
            run = 0

    # 去重且保持顺序
    seen = set()
    uniq = []
    for c in clues:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    dist_uniq = []
    seen_d = set()
    for d in dist_weeks:
        if d not in seen_d:
            seen_d.add(d)
            dist_uniq.append(d)
    return {
        "hit": bool(uniq),
        "clues": uniq,
        "distribution_weeks": dist_uniq,
    }


def detect_volume_gap(weeks):
    """最近若干完成周里，是否出现爆量长阳。"""
    if len(weeks) < 3:
        return None
    start = max(1, len(weeks) - 4)
    best = None
    for i in range(start, len(weeks)):
        avg = _vol_avg(weeks, i)
        if avg <= 0:
            continue
        ratio = (weeks[i].get("v") or 0) / avg
        gain = _week_chg(weeks[i - 1], weeks[i])
        if ratio >= VOLUME_GAP_MULT and gain >= VOLUME_GAP_GAIN:
            best = {
                "week": weeks[i]["d"],
                "vol_ratio": _r2(ratio),
                "gain_pct": _r2(gain * 100.0),
                "stop_anchor": _r2(weeks[i]["l"]),
                "note": "观察次周是否守住或回撤，不追爆量周收盘",
            }
    return best


def _prior_rally(weeks, base_start):
    if base_start < 4:
        return None
    look = weeks[max(0, base_start - 16):base_start]
    if len(look) < 4:
        return None
    lo = min(w["l"] for w in look)
    hi = max(w["h"] for w in look)
    if lo <= 0:
        return None
    pct = hi / lo - 1.0
    if pct < SECOND_LEG_RALLY:
        return None
    return {"rally_pct": pct, "leg_high": hi, "leg_low": lo}


def _score_base(length, depth, quiet, end_ago, vbp_hit, last_close=None, pivot=None):
    # 长度只作弱偏好，避免 30 周旧高盖过正在测试的近端平台
    score = float(length) * 0.35
    if depth is not None:
        score -= abs(depth - 0.18) * 20.0
    if quiet:
        score += 4.0
    if end_ago == 0:
        score += 3.0
    else:
        score -= float(end_ago) * 1.5
    if vbp_hit:
        score += 2.0
    if last_close and pivot and pivot > 0:
        prox = last_close / pivot
        score += max(0.0, min(prox, 1.12)) * 12.0
        if last_close >= pivot * (1.0 - APPROACH_PCT) and last_close <= pivot * 1.08:
            score += 6.0
        elif last_close < pivot * 0.85:
            score -= 4.0
        elif last_close > pivot * 1.12:
            # 已经远离的旧突破，不再靠贴近低 pivot 抢窗口
            score -= 3.0
    return score


def find_base(weeks, ipo=False):
    """在已完成周线上找最近一段 10–30 周底部。突破周不并进底部。"""
    n = len(weeks)
    min_w = IPO_MIN_WEEKS if ipo else BASE_MIN_WEEKS
    if n < min_w:
        return None
    best = None
    max_ago = POST_BREAKOUT_WEEKS
    for ago in range(0, max_ago + 1):
        end = n - 1 - ago
        if end < min_w - 1:
            break
        max_len = min(BASE_MAX_WEEKS, end + 1)
        for length in range(min_w, max_len + 1):
            start = end - length + 1
            window = weeks[start:end + 1]
            depth, hi, lo = _depth(window)
            if depth is None or depth < DEPTH_MIN or depth > DEPTH_MAX:
                continue
            quiet = _quiet(window, depth)
            staircase = _is_staircase(window)
            recovery = _is_recovery(window, weeks=weeks, start=start)
            classic = quiet and _high_in_front_half(window)
            if not (classic or staircase or recovery):
                continue
            if _missed_higher_lid(weeks, start, window) and not staircase:
                continue
            last_close = weeks[-1]["c"]
            plat = _later_platform_pivot(window, last_close=last_close)
            pivot = plat if plat is not None else hi
            # 突破周收盘已站上此前上沿时，不得并进底部，否则 pivot 被抬到突破高点
            if end == n - 1 and length >= 2:
                prior_high = max(w["h"] for w in window[:-1])
                prior_plat = _later_platform_pivot(window[:-1], last_close=last_close)
                lid = prior_plat if prior_plat is not None else prior_high
                if window[-1]["c"] > lid:
                    continue
            after = weeks[end + 1:]
            broke = bool(after) and any(w["c"] > pivot for w in after)
            vbp = detect_volume_before_price(weeks, start, end)
            score = _score_base(
                length, depth, quiet or recovery, ago, vbp["hit"],
                last_close=last_close, pivot=pivot)
            if broke and ago <= 1:
                score += 8.0
            elif broke:
                score += 2.0
            if staircase:
                score += 1.5
            if recovery:
                score += 1.5
            if _prior_rally(weeks, start):
                score += 3.0
            cand = {
                "start": start,
                "end": end,
                "weeks": length,
                "high": hi,
                "low": lo,
                "depth": depth,
                "pivot": pivot,
                "quiet": quiet,
                "staircase": staircase,
                "recovery": recovery,
                "platform_pivot": plat is not None,
                "vbp": vbp,
                "score": score,
                "after": after,
            }
            if best is None or cand["score"] > best["score"]:
                best = cand
    return best


def _classify_tags(base, weeks, ipo, history_weeks):
    tags = []
    depth = base["depth"]
    window = weeks[base["start"]:base["end"] + 1]
    contracting = _contracting(window)
    dryup = _late_dryup(window)
    if DEPTH_MIN <= depth <= LONG_DEPTH_MAX:
        tags.append("long_base")
        if contracting or dryup:
            tags.append("vcp")
    if DEEP_DEPTH_MIN <= depth <= DEPTH_MAX:
        tags.append("deep_base")
    if ipo or history_weeks <= IPO_HISTORY_WEEKS:
        if base["weeks"] >= IPO_MIN_WEEKS:
            tags.append("ipo_base")
    rally = _prior_rally(weeks, base["start"])
    if rally and base["weeks"] >= BASE_MIN_WEEKS and (
            base["quiet"] or base.get("recovery") or base.get("staircase")):
        tags.append("second_leg_rest")
    if base.get("staircase"):
        tags.append("staircase")
    if base.get("recovery"):
        tags.append("recovery_base")
    if base["vbp"]["hit"]:
        tags.append("volume_before_price")
    return tags, contracting, dryup, rally


def _stage_of(weeks, base, last_close, pivot):
    after = base["after"]
    broke_weeks = [w for w in after if w["c"] > pivot]
    last = weeks[-1]
    if last_close > pivot:
        if broke_weeks:
            first_i = None
            for i, w in enumerate(weeks):
                if w["d"] == broke_weeks[0]["d"]:
                    first_i = i
                    break
            weeks_since = (len(weeks) - 1 - first_i) if first_i is not None else 0
            near_close = last_close <= pivot * (1.0 + APPROACH_PCT)
            if weeks_since >= 1 and near_close and last_close > pivot:
                # 突破当周不算回踩；其后收盘回到 pivot 附近且仍站上
                if weeks_since <= POST_BREAKOUT_WEEKS:
                    return "post_breakout_pullback"
        return "weekly_breakout"
    # 收盘未站上 pivot
    if last_close >= pivot * (1.0 - APPROACH_PCT):
        return "approaching_pivot"
    return "in_base"


def _breakout_vol_ratio(weeks, base):
    after = base["after"]
    bo = None
    for w in after:
        if w["c"] > base["pivot"]:
            bo = w
            break
    if bo is None and weeks[-1]["c"] > base["pivot"]:
        bo = weeks[-1]
    if bo is None:
        return None, None
    idx = None
    for i, w in enumerate(weeks):
        if w["d"] == bo["d"]:
            idx = i
            break
    if idx is None:
        return None, bo
    avg = _vol_avg(weeks, idx)
    if avg <= 0:
        return None, bo
    return (bo.get("v") or 0) / avg, bo


def _empty(reason, extra=None):
    out = {
        "ok": False,
        "hit": False,
        "role": "watch_filter",
        "candidate_only": True,
        "buy_order": None,
        "reason": reason,
        "tags": [],
        "stage": None,
        "entry_mode": None,
        "position_hint": None,
    }
    if extra:
        out.update(extra)
    return out


def detect(bars, as_of=None, code=None, name=None):
    """纯函数：日线 → 周线底部观察结果。不联网。"""
    daily = []
    for b in bars or []:
        if b.get("d") is None:
            continue
        if any(_num(b.get(k)) is None for k in ("o", "h", "l", "c")):
            continue
        daily.append({
            "d": str(b["d"])[:10],
            "o": float(b["o"]), "h": float(b["h"]),
            "l": float(b["l"]), "c": float(b["c"]),
            "v": float(b.get("v") or 0),
        })
    weeks, week_complete, forming = completed_weeks(daily, as_of=as_of)
    history_weeks = len(weeks)
    ipo = history_weeks < IPO_HISTORY_WEEKS
    min_need = IPO_MIN_WEEKS if ipo else BASE_MIN_WEEKS
    if history_weeks < min_need:
        return _empty(
            "完成周线不足 %d<%d" % (history_weeks, min_need),
            {"code": code, "name": name, "history_weeks": history_weeks,
             "week_complete": week_complete, "ipo": ipo},
        )

    base = find_base(weeks, ipo=ipo)
    gap = detect_volume_gap(weeks)
    last = weeks[-1]
    last_close = last["c"]

    if base is None and gap is None:
        return _empty(
            "未识别到 10–30 周底部",
            {"code": code, "name": name, "history_weeks": history_weeks,
             "week_complete": week_complete, "ipo": ipo,
             "last_week": last["d"], "last_close": _r2(last_close)},
        )

    tags = []
    stage = None
    pivot = None
    depth = None
    contracting = dryup = False
    rally = None
    vbp = {"hit": False, "clues": [], "distribution_weeks": []}
    vol_ratio = None
    bo_week = None
    position_hint = None
    notes = []
    breakout_volume_ok = None

    if base is not None:
        tags, contracting, dryup, rally = _classify_tags(
            base, weeks, ipo, history_weeks)
        vbp = base["vbp"]
        pivot = base["pivot"]
        depth = base["depth"]
        stage = _stage_of(weeks, base, last_close, pivot)
        vol_ratio, bo_week = _breakout_vol_ratio(weeks, base)

        breakout_volume_ok = True
        if "deep_base" in tags:
            position_hint = "half_size"
            if stage in ("weekly_breakout", "post_breakout_pullback"):
                need = DEEP_BREAKOUT_VOL
                if vol_ratio is None or vol_ratio < need:
                    breakout_volume_ok = False
                    notes.append(
                        "深底突破量能不足（需 >= %.1fx 周均量），只观察不确认突破" % need)
        elif (ipo or "ipo_base" in tags) and stage == "weekly_breakout":
            # IPO 允许 0.5x–1.0x，不因量能偏低直接剔除
            if vol_ratio is not None and vol_ratio < IPO_VOL_MIN:
                notes.append("IPO 底部突破量能低于 0.5x，仅观察")

        if rally and last_close >= rally["leg_high"] * (1.0 - APPROACH_PCT):
            notes.append("第二段整理接近前一段高点")

    if gap is not None:
        tags.append("volume_gap")
        position_hint = "small_size"
        notes.append(gap["note"])

    # 去重 tags
    seen = set()
    tags_u = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            tags_u.append(t)
    tags = tags_u

    week_gain = _week_chg(weeks[-2] if len(weeks) >= 2 else None, last)
    extended = week_gain >= EXTENDED_GAIN
    entry_mode = "watch"
    if stage in ("weekly_breakout", "post_breakout_pullback") or extended:
        entry_mode = "wait_pullback"
    if gap is not None:
        entry_mode = "wait_pullback"
    if extended and stage == "weekly_breakout":
        notes.append("突破周涨幅过大，等回踩，不追周线收盘")

    hit = bool(base is not None or gap is not None)
    if stage is None and gap is not None:
        stage = "volume_gap"

    return {
        "ok": True,
        "hit": hit,
        "role": "watch_filter",
        "candidate_only": True,
        "buy_order": None,
        "code": code,
        "name": name,
        "history_weeks": history_weeks,
        "week_complete": week_complete,
        "forming_week": None if forming is None else forming.get("d"),
        "ipo": ipo,
        "last_week": last["d"],
        "last_close": _r2(last_close),
        "week_gain_pct": _r2(week_gain * 100.0),
        "extended_breakout_week": bool(extended and stage == "weekly_breakout"),
        "base_weeks": None if base is None else base["weeks"],
        "base_start": None if base is None else weeks[base["start"]]["d"],
        "base_end": None if base is None else weeks[base["end"]]["d"],
        "base_high": None if base is None else _r2(base["high"]),
        "base_low": None if base is None else _r2(base["low"]),
        "depth_pct": None if depth is None else _r2(depth * 100.0),
        "pivot": None if pivot is None else _r2(pivot),
        "pivot_rule": "weekly_close_above_pivot",
        "stage": stage,
        "tags": tags,
        "contracting": contracting,
        "late_volume_dryup": dryup,
        "volume_before_price": vbp,
        "breakout_vol_ratio": _r2(vol_ratio) if vol_ratio is not None else None,
        "breakout_volume_ok": breakout_volume_ok if base is not None else None,
        "breakout_week": None if bo_week is None else bo_week.get("d"),
        "volume_gap": gap,
        "stop_anchor": None if gap is None else gap.get("stop_anchor"),
        "prior_leg_high": None if rally is None else _r2(rally["leg_high"]),
        "prior_leg_rally_pct": None if rally is None else _r2(rally["rally_pct"] * 100.0),
        "entry_mode": entry_mode,
        "position_hint": position_hint,
        "notes": notes,
        "reason": "观察候选，不构成追涨买单",
    }


def render_one(res):
    code = res.get("code") or ""
    name = res.get("name") or ""
    head = ("%s %s" % (name, code)).strip() or "—"
    if not res.get("ok") or not res.get("hit"):
        return "[%s] 无周线底部候选（%s）" % (head, res.get("reason") or "未命中")
    tags = ",".join(res.get("tags") or []) or "—"
    parts = [
        "[%s] %s  pivot=%s  收=%s  深度=%s%%  底=%s周"
        % (head, res.get("stage") or "—",
           res.get("pivot") if res.get("pivot") is not None else "—",
           res.get("last_close"),
           res.get("depth_pct") if res.get("depth_pct") is not None else "—",
           res.get("base_weeks") if res.get("base_weeks") is not None else "—"),
        "  标签: %s" % tags,
        "  纪律: role=watch_filter  entry_mode=%s  不发追涨单"
        % (res.get("entry_mode") or "watch"),
    ]
    if res.get("position_hint"):
        parts.append("  仓位提示: %s" % res["position_hint"])
    vbp = res.get("volume_before_price") or {}
    if vbp.get("hit"):
        parts.append("  量先于价: %s" % ",".join(vbp.get("clues") or []))
    if vbp.get("distribution_weeks"):
        parts.append("  放量下跌(排除): %s" % ",".join(vbp["distribution_weeks"]))
    if res.get("volume_gap"):
        g = res["volume_gap"]
        parts.append("  爆量缺口周 %s 量比 %s 涨 %s%% 止损锚 %s"
                     % (g.get("week"), g.get("vol_ratio"),
                        g.get("gain_pct"), g.get("stop_anchor")))
    for n in res.get("notes") or []:
        parts.append("  注: %s" % n)
    return "\n".join(parts)


def render_scan(payload):
    rows = payload.get("rows") or []
    hits = [r for r in rows if r.get("hit")]
    lines = [
        "周线底部 / 量先于价 观察名单（candidate filter，不改日线回踩纪律）",
        "命中 %d / %d" % (len(hits), len(rows)),
        "",
    ]
    show = hits if hits else rows
    for r in show:
        lines.append(render_one(r))
        lines.append("")
    if hits:
        miss = [r for r in rows if not r.get("hit")]
        if miss:
            lines.append("未命中 %d 只（略）" % len(miss))
    return "\n".join(lines).rstrip() + "\n"


def load_pool_symbols(pool_path):
    path = pool_path
    if not os.path.isabs(path):
        path = os.path.join(ROOT, path)
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    items = []
    for key in ("pool", "watch"):
        for it in cfg.get(key) or []:
            # 美股池用 sym，A 股 watch_cn.json 用 code
            sym = (it.get("sym") or it.get("code") or "").strip()
            if not sym or sym.startswith("^"):
                continue
            row = {"sym": sym, "name": it.get("name") or sym}
            prefix = (it.get("prefix") or "").strip()
            if prefix:
                row["prefix"] = prefix
            items.append(row)
    return items


def fetch_bars(code, n=FETCH_N, no_cache=False, data_file=None, prefix=None):
    """与 battle_analyze / probe 同一条 bars_source 三级链路。"""
    import bars_source as BS
    if data_file:
        with open(data_file, encoding="utf-8") as f:
            snap = json.load(f) or {}
        if "bars" in snap:
            return (list(snap.get("bars") or []),
                    "file:" + os.path.basename(data_file),
                    snap.get("name") or snap.get("ticker") or code)
        item = snap.get(str(code).upper()) or snap.get(code) or {}
        return (list(item.get("bars") or []),
                "file:" + os.path.basename(data_file),
                item.get("name") or code)
    if _is_us(code):
        q, _notes = BS.us_quote(str(code).upper(), min_bars=max(60, min(n, 140)),
                                use_cache=not no_cache)
        q = q or {}
        bars = list(q.get("bars") or [])
        if n and len(bars) > n:
            bars = bars[-n:]
        return bars, q.get("src") or q.get("source") or "net", q.get("name") or str(code).upper()
    from probe_intraday import prefix_of
    prefix = prefix or prefix_of(code)
    bars, src, _notes = BS.ash_bars(prefix, code, n=n,
                                    use_cache=not no_cache)
    if not bars:
        # 沪市 ETF 如 588xxx 会被前缀规则判成 sz，换一边再试一次
        alt = "sh" if prefix != "sh" else "sz"
        bars, src, _notes = BS.ash_bars(alt, code, n=n,
                                        use_cache=not no_cache)
    return list(bars or []), src, code


def _scan_one(it, no_cache=False, data_file=None, as_of=None):
    prefix = None
    if isinstance(it, str):
        sym, name = it, it
    else:
        sym, name = it.get("sym"), it.get("name")
        prefix = it.get("prefix")
    try:
        bars, src, fetched_name = fetch_bars(
            sym, no_cache=no_cache, data_file=data_file, prefix=prefix)
    except Exception as e:  # noqa: BLE001
        return _empty("取数失败: %s" % e, {"code": sym, "name": name})
    if not bars:
        return _empty("取数失败", {"code": sym, "name": name})
    res = detect(bars, as_of=as_of, code=sym, name=name or fetched_name)
    res["src"] = src
    res["nbars"] = len(bars)
    return res


def scan_symbols(items, no_cache=False, data_file=None, as_of=None):
    items = list(items or [])
    if len(items) <= 1 or data_file:
        rows = [_scan_one(it, no_cache=no_cache, data_file=data_file, as_of=as_of)
                for it in items]
    else:
        import concurrent.futures as cf
        workers = min(4, len(items))
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            rows = list(ex.map(
                lambda it: _scan_one(
                    it, no_cache=no_cache, data_file=data_file, as_of=as_of),
                items))
    hits = [r for r in rows if r.get("hit")]
    return {
        "role": "watch_filter",
        "candidate_only": True,
        "pool_default": DEFAULT_POOL,
        "n": len(rows),
        "hits": len(hits),
        "rows": rows,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="周线底部与量先于价观察扫描（不发追涨单）")
    ap.add_argument("codes", nargs="*", help="美股 ticker 或 6 位 A 股代码")
    ap.add_argument("--pool", default=DEFAULT_POOL,
                    help="默认 watch/pool_us.json；A 股可用 watch/watch_cn.json")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--data", help="本地快照 JSON（含 bars）")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--out", help="把 JSON 写到相对路径，例如 out_us/weekly_base.json")
    a = ap.parse_args(argv)

    if a.codes:
        items = [{"sym": c.upper() if _is_us(c) else c, "name": c} for c in a.codes]
    else:
        items = load_pool_symbols(a.pool)

    payload = scan_symbols(items, no_cache=a.no_cache, data_file=a.data)
    if a.out:
        out_path = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_scan(payload), end="")
        if a.out:
            print("[saved] %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
