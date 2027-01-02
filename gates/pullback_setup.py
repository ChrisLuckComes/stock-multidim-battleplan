#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Martin Luk 回踩战法（美股 / A 股），主引擎回踩入口的权威口径。

设计约束：
  - 纯函数，只吃 bars，默认不联网。
  - `apply_to_plan` 接管 `line_pullback` 的买点 / 止损 / recommend。
  - 突破类与 T0 不抢标。
  - 每条判定都有 reason / checks，方便审计。
  - scan_history 按日切片，禁止前视。

共同前提：
  - EMA9 >= EMA21 >= EMA50 且收盘站上 EMA50，否则不做多回踩。
  - 9/21/50 粘合时记 ma_cluster 甜点，只标注不另开闸。

美股：
  - 日线代理 = 跌破 9 EMA 后收盘收回。
  - 当日自己跌破并收回时，止损用当日低点，不用更早的无关低点。
  - 若传入 15 分钟 bars，入场 = 收回后的 15 分钟突破，止损 = 该 15 分钟低点。
A 股：
  - 只认回踩到 9/21 EMA、未回补缺口或摆动低点 AVWAP 汇合区。
  - 收盘创近端新高视为追突破，直接不合格。
  - 阴线收盘跌破 EMA21 / 汇合支撑 = 飞刀，不合格。
  - 须收盘守住 EMA21 或收回 EMA9。
  - 信号日收在当日振幅下 1/3（收盘位置 < 0.35）视为弱K，不合格。
  - 止损收盘确认；结构低点过窄时抬到 max(0.5*ATR, 1.5%)。
  - 近端摆动高点只记 near_wall，不作硬止盈；主出场为 1R 后 21EMA 跟踪。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import rule123 as R  # noqa: E402
from gates.anchored_vwap import (  # noqa: E402
    anchored_vwap, atr_proxy, bar_touched, last_swing, near_level,
    swing_indices, unfilled_gaps,
)
from gates.us_fixed_risk import (  # noqa: E402
    ashare_close_stop_rule, size_from_risk, us_15m_reclaim_rule,
)

EMA_FAST = 9
EMA_SLOW = 21
EMA_TREND = 50
MIN_BARS = 30
MA_CLUSTER_PCT = 0.04
BREAKOUT_KEEP = (
    "platform_break", "flag_tl_break", "w_bottom_break",
    "downtrend_tl_break", "ma_reclaim_break",
)
DIP_LOOKBACK = 5
CONFLUENCE_ATR = 0.40
CHASE_LOOKBACK = 10
BIG_GAIN_LOOKBACK = 10
BIG_GAIN_PCT = 0.20
SWING_LEFT = 3
SWING_RIGHT = 3
CN_WEAK_CLOSE_LOC = 0.35
CN_STOP_ATR_MULT = 0.5
CN_STOP_MIN_PCT = 0.015
NEAR_WALL_NOTE = "近墙是阻力/减仓参考，不是硬止盈目标。"


def _closes(bars):
    return [float(b["c"]) for b in bars]


def _ema_pair(bars):
    closes = _closes(bars)
    e9 = R.ema_series(closes, EMA_FAST)
    e21 = R.ema_series(closes, EMA_SLOW)
    return e9, e21


def market_of_sym(sym):
    s = str(sym or "").strip().lower()
    if not s:
        return "CN"
    if s.isdigit() or s.startswith(("sh", "sz", "bj")):
        return "CN"
    if "." in s and s.split(".")[0].isdigit():
        return "CN"
    return "US"


def trend_alignment(bars):
    """多头倾向：EMA9>=EMA21 且收盘站上 EMA50。

    2026-12-30 老罗定：EMA21<EMA50 不作为否决（仅降级为提示），
    收盘站上 EMA50 与 EMA9>=EMA21 仍是硬条件。
    """
    closes = _closes(bars)
    e9 = R.ema(closes, EMA_FAST)
    e21 = R.ema(closes, EMA_SLOW)
    e50 = R.ema(closes, EMA_TREND)
    close = closes[-1] if closes else None
    out = {
        "ema9": e9, "ema21": e21, "ema50": e50, "close": close,
        "aligned": False, "ma_cluster": False, "ema21_below_ema50": False,
        "reason": "ema_missing",
    }
    if None in (e9, e21, close) or close <= 0:
        return out
    if e50 is None:
        # 不足 50 根时不能算 EMA50，退回 EMA9/EMA21 与收盘站上 EMA21，不因样本短误杀。
        stacked = (e9 + 1e-12 >= e21) and (close > e21)
        out["aligned"] = bool(stacked)
        out["ma_cluster"] = False
        out["reason"] = ("ema50_unavailable_use_ema21" if stacked
                         else "short_sample_not_aligned")
        return out
    stacked = (e9 + 1e-12 >= e21) and (close > e50)
    spread = (max(e9, e21, e50) - min(e9, e21, e50)) / close
    e21_below_e50 = bool(e21 + 1e-12 < e50)
    out["aligned"] = bool(stacked)
    out["ma_cluster"] = bool(stacked and spread <= MA_CLUSTER_PCT)
    out["ema21_below_ema50"] = e21_below_e50
    out["spread_pct"] = spread
    if not stacked:
        if close <= e50:
            out["reason"] = "close_below_ema50"
        else:
            out["reason"] = "ema9_below_ema21"
    else:
        out["reason"] = ("bullish_alignment_ema21_below_ema50_not_veto"
                         if e21_below_e50 else "bullish_alignment")
    return out


def structure_intact(bars, side="long"):
    """结构是否仍在。多用最近确认摆动低点，空用摆动高点。收盘破才算坏。"""
    if len(bars) < MIN_BARS:
        return False, "bars_short", None
    close = float(bars[-1]["c"])
    if side == "long":
        idx, px = last_swing(bars, kind="low", left=SWING_LEFT, right=SWING_RIGHT)
        if px is None:
            prior = bars[-11:-1] if len(bars) > 1 else bars
            floor = min(float(b["l"]) for b in prior)
            ok = close >= floor
            return ok, ("swing_low_proxy" if ok else "close_below_recent_low"), floor
        ok = close >= px
        return ok, ("above_swing_low" if ok else "close_below_swing_low"), px
    idx, px = last_swing(bars, kind="high", left=SWING_LEFT, right=SWING_RIGHT)
    if px is None:
        prior = bars[-11:-1] if len(bars) > 1 else bars
        cap = max(float(b["h"]) for b in prior)
        ok = close <= cap
        return ok, ("swing_high_proxy" if ok else "close_above_recent_high"), cap
    ok = close <= px
    return ok, ("below_swing_high" if ok else "close_above_swing_high"), px


def confluence_levels(bars, side="long"):
    """汇合位清单：9/21 EMA、未回补缺口、Anchored VWAP。"""
    e9s, e21s = _ema_pair(bars)
    e9 = e9s[-1]
    e21 = e21s[-1]
    atr = atr_proxy(bars)
    last = bars[-1]
    levels = []
    if e9 is not None:
        levels.append({"name": "ema9", "price": float(e9),
                       "hit": bar_touched(last, e9) or near_level(last["c"], e9, atr)})
    if e21 is not None:
        levels.append({"name": "ema21", "price": float(e21),
                       "hit": bar_touched(last, e21) or near_level(last["c"], e21, atr)})
    gaps = unfilled_gaps(bars)
    if side == "long":
        for g in gaps:
            if g["kind"] != "gap_up":
                continue
            mid = (g["lo"] + g["hi"]) / 2.0
            levels.append({"name": "unfilled_gap_up", "price": mid,
                           "hit": bar_touched(last, mid) or near_level(last["c"], mid, atr),
                           "gap": g})
        sw_i, sw_px = last_swing(bars, kind="low", left=SWING_LEFT, right=SWING_RIGHT)
        if sw_i is not None:
            av = anchored_vwap(bars, sw_i)
            if av is not None:
                levels.append({"name": "avwap_swing_low", "price": float(av),
                               "hit": bar_touched(last, av) or near_level(last["c"], av, atr),
                               "anchor_index": sw_i, "anchor_price": sw_px})
    else:
        for g in gaps:
            if g["kind"] != "gap_down":
                continue
            mid = (g["lo"] + g["hi"]) / 2.0
            levels.append({"name": "unfilled_gap_down", "price": mid,
                           "hit": bar_touched(last, mid) or near_level(last["c"], mid, atr),
                           "gap": g})
        sw_i, sw_px = last_swing(bars, kind="high", left=SWING_LEFT, right=SWING_RIGHT)
        if sw_i is not None:
            av = anchored_vwap(bars, sw_i)
            if av is not None:
                levels.append({"name": "avwap_failed_high", "price": float(av),
                               "hit": bar_touched(last, av) or near_level(last["c"], av, atr),
                               "anchor_index": sw_i, "anchor_price": sw_px})
    hits = [lv for lv in levels if lv.get("hit")]
    return {
        "ema9": e9,
        "ema21": e21,
        "atr": atr,
        "levels": levels,
        "hits": hits,
        "count": len(hits),
        "names": [lv["name"] for lv in hits],
    }


def _recent_dip_below_ema9(bars, e9s, lookback=DIP_LOOKBACK):
    """优先用当日跌破的低点；否则取最近一次跌破，不用窗口内更早的最低点。"""
    if not bars:
        return None, None, False
    last_i = len(bars) - 1
    e9_last = e9s[last_i] if last_i < len(e9s) else None
    if e9_last is not None and float(bars[last_i]["l"]) < float(e9_last):
        return last_i, float(bars[last_i]["l"]), True
    start = max(0, len(bars) - lookback)
    for i in range(last_i - 1, start - 1, -1):
        e9 = e9s[i]
        if e9 is None:
            continue
        if float(bars[i]["l"]) < float(e9):
            return i, float(bars[i]["l"]), False
    return None, None, False


def _is_chase_breakout(bars, lookback=CHASE_LOOKBACK):
    if len(bars) < lookback + 1:
        return False
    prior_high = max(float(b["h"]) for b in bars[-(lookback + 1):-1])
    return float(bars[-1]["c"]) > prior_high


def _close_location(bar):
    high = float(bar["h"])
    low = float(bar["l"])
    if high <= low:
        return None
    return (float(bar["c"]) - low) / (high - low)


def _cn_stop_floor(entry, atr):
    pct_floor = float(entry) * CN_STOP_MIN_PCT
    if atr is None:
        return pct_floor
    try:
        atr_v = float(atr)
    except (TypeError, ValueError):
        return pct_floor
    if atr_v <= 0:
        return pct_floor
    return max(CN_STOP_ATR_MULT * atr_v, pct_floor)


def _swing_highs_above(bars, entry):
    highs = []
    for i in swing_indices(bars, kind="high", left=SWING_LEFT, right=SWING_RIGHT):
        px = float(bars[i]["h"])
        if px > float(entry):
            highs.append(px)
    return highs


def _exit_targets(bars, entry, stop, atr):
    """近墙只作减仓参考；target 不得被 <2R 近墙封顶。"""
    risk = float(entry) - float(stop)
    try:
        atr_use = float(atr)
    except (TypeError, ValueError):
        atr_use = 0.0
    if atr_use <= 0:
        atr_use = float(entry) * 0.02
    min_target = max(float(entry) + 2.0 * risk, float(entry) + 2.0 * atr_use)
    highs = _swing_highs_above(bars, entry)
    near_wall = min(highs) if highs else None
    near_wall_r = None
    if near_wall is not None and risk > 0:
        near_wall_r = (near_wall - float(entry)) / risk
    usable = [h for h in highs if h + 1e-12 >= min_target]
    target = min(usable) if usable else min_target
    exit_plan = _empty_exit_plan()
    exit_plan["near_wall"] = near_wall
    return target, near_wall, near_wall_r, exit_plan


def _empty_exit_plan():
    return {
        "mode": "ema_trail",
        "activate_after_r": 1.0,
        "primary_trail": "ema21",
        "fast_trail": "ema9",
        "near_wall": None,
        "near_wall_note": NEAR_WALL_NOTE,
    }


def _big_gain(bars):
    if len(bars) <= BIG_GAIN_LOOKBACK:
        return False, None
    prev = float(bars[-1 - BIG_GAIN_LOOKBACK]["c"])
    if prev <= 0:
        return False, None
    ret = float(bars[-1]["c"]) / prev - 1.0
    return ret >= BIG_GAIN_PCT, ret


def detect_us_15m_reclaim(bars_15m, ema9):
    """15 分钟收回：先跌破日线 9EMA，再有一根收盘站回，入场=该根高点突破，止损=该根低点。"""
    out = {
        "ok": False,
        "dipped": False,
        "reclaimed": False,
        "entry": None,
        "stop": None,
        "reclaim_index": None,
        "reason": "no_15m_bars",
    }
    if not bars_15m or ema9 is None:
        return out
    dipped = False
    reclaim_i = None
    for i, b in enumerate(bars_15m):
        if float(b["l"]) < float(ema9):
            dipped = True
        if dipped and float(b["c"]) > float(ema9):
            reclaim_i = i
            break
    out["dipped"] = dipped
    if not dipped:
        out["reason"] = "no_morning_dip_below_ema9"
        return out
    if reclaim_i is None:
        out["reason"] = "dipped_but_not_reclaimed"
        return out
    rec = bars_15m[reclaim_i]
    out.update({
        "ok": True,
        "reclaimed": True,
        "entry": float(rec["h"]),
        "stop": float(rec["l"]),
        "reclaim_index": reclaim_i,
        "reason": "15m_reclaim",
    })
    return out


def bars_from_xueqiu_15m(sym, count=120, timeout=6):
    """雪球美股原生 15m OHLCV（北京时间，bar 开始时间，与 Yahoo 口径对齐）。

    雪球返回时间戳为 bar **结束**时间，统一减 15 分钟；先访问首页取 cookie。
    实测 2026-12-30：Yahoo 直连 403、东财 push2his 502 时雪球可用。
    失败 raise，由 fetch_us_15m_bars_ex 降级捕获。
    """
    import datetime
    import http.cookiejar
    import json as _json
    import time
    import urllib.request

    s = str(sym).upper().split(".")[0]
    ua = {"User-Agent": "Mozilla/5.0", "Referer": "https://xueqiu.com/"}
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        opener.open(urllib.request.Request("https://xueqiu.com/", headers=ua),
                    timeout=timeout).read()
    except Exception:
        pass
    url = ("https://stock.xueqiu.com/v5/stock/chart/kline.json"
           f"?symbol={s}&begin={int(time.time() * 1000)}"
           f"&period=15m&type=before&count=-{int(count)}&indicator=kline")
    with opener.open(urllib.request.Request(url, headers=ua), timeout=timeout) as r:
        j = _json.loads(r.read().decode("utf-8", "ignore"))
    d = j.get("data") or {}
    cols = d.get("column") or []
    idx = {c: i for i, c in enumerate(cols)}
    need = ("timestamp", "open", "high", "low", "close")
    if not d.get("item") or not all(k in idx for k in need):
        raise RuntimeError("雪球 15m 无数据")
    bars = []
    vol_i = idx.get("volume")
    for row in d["item"]:
        ts = row[idx["timestamp"]]
        if ts is None:
            continue
        # 雪球时间戳 = bar 结束时间（北京），减 15 分钟对齐 Yahoo 的开始时间口径
        dt = datetime.datetime.fromtimestamp(ts / 1000.0) - datetime.timedelta(minutes=15)
        bars.append({
            "d": dt.strftime("%Y-%m-%d %H:%M"),
            "o": float(row[idx["open"]]), "h": float(row[idx["high"]]),
            "l": float(row[idx["low"]]), "c": float(row[idx["close"]]),
            "v": float(row[vol_i] or 0) if vol_i is not None else 0.0,
        })
    bars.sort(key=lambda b: b["d"])
    if not bars:
        raise RuntimeError("雪球 15m 解析为空")
    return bars


def fetch_us_15m_bars_ex(sym, range_="5d"):
    """美股 15m 多源降级：Yahoo → 雪球 → 东财；返回 (bars, source, errs)。

    全失败返回 ([], None, errs)，由调用方 fail-closed
    （保持 pending_intraday，不回退日线收当 entry）。
    """
    s = str(sym).upper().split(".")[0]
    errs = []
    for name, fn in (
        ("yahoo", lambda: R.bars_from_yahoo_min(
            s, interval="15m", range_=range_)[0]),
        ("xueqiu", lambda: bars_from_xueqiu_15m(s)),
        ("eastmoney", lambda: R.bars_from_em_us(s, klt=15, lmt=130)[0]),
    ):
        try:
            bars = fn()
            if bars:
                return bars, name, errs
            errs.append("%s=empty" % name)
        except Exception as e:                    # noqa: BLE001
            errs.append("%s=%s" % (name, type(e).__name__))
    return [], None, errs


def fetch_us_15m_bars(sym, range_="5d"):
    """美股 15m bars（北京时间时间戳，多源降级）；失败返回 []。"""
    return fetch_us_15m_bars_ex(sym, range_=range_)[0]


def prepare_us_15m(bars, bars_15m, dip_date=None):
    """把多日 15m bars 按「日线回踩所属美股交易日」切成单日段。

    Yahoo 15m 时间戳是北京时间，冬令时一个美股交易日跨 22:30~次日 05:00，
    不能按北京日期前缀切；用 probe_intraday.us_trade_date 归美股交易日。
    回踩日取法与 _recent_dip_below_ema9 一致：优先当日跌破，否则最近 5 根内最后一次跌破。
    """
    if not bars_15m or not bars:
        return []
    if dip_date is None:
        e9s, _ = _ema_pair(bars)
        dip_i, _, _ = _recent_dip_below_ema9(bars, e9s)
        dip_date = bars[dip_i].get("d") if dip_i is not None else bars[-1].get("d")
    if not dip_date:
        return []
    from probe_intraday import us_trade_date
    td = str(dip_date)[:10]
    return [b for b in bars_15m if us_trade_date(b.get("d")) == td]


def detect(bars, market="US", bars_15m=None, account=None, risk_pct=None,
           cash=None, setup="primary", prior_exit=None):
    """末日回踩判定。market=US/CN。prior_exit 用于再入场审计。"""
    mkt = "US" if str(market).upper().startswith("US") else "CN"
    rule = us_15m_reclaim_rule() if mkt == "US" else ashare_close_stop_rule()
    out = {
        "rule": "pullback_setup",
        "market": mkt,
        "date": bars[-1].get("d") if bars else None,
        "dip_date": None,
        "dip_index": None,
        "signal": False,
        "eligible": False,
        "reentry_ok": False,
        "reentry_eligible": False,
        "chase_blocked": False,
        "structure_intact": False,
        "structure_reason": None,
        "confluence": None,
        "entry": None,
        "stop": None,
        "raw_stop": None,
        "stop_basis": None,
        "stop_confirm": rule["stop_confirm"],
        "target": None,
        "near_wall": None,
        "near_wall_r": None,
        "exit_plan": _empty_exit_plan(),
        "setup": setup,
        "scale": 1.0,
        "sizing": None,
        "execution": rule,
        "checks": {},
        "reasons": [],
        "pending_intraday": False,
    }
    if not bars or len(bars) < MIN_BARS:
        out["reasons"].append("bars_short")
        return out

    intact, st_reason, st_px = structure_intact(bars, side="long")
    out["structure_intact"] = bool(intact)
    out["structure_reason"] = st_reason
    out["structure_level"] = st_px
    conf = confluence_levels(bars, side="long")
    out["confluence"] = {
        "count": conf["count"],
        "names": conf["names"],
        "ema9": conf["ema9"],
        "ema21": conf["ema21"],
        "atr": conf["atr"],
        "levels": conf["levels"],
    }
    e9s, e21s = _ema_pair(bars)
    dip_i, dip_low, today_dip = _recent_dip_below_ema9(bars, e9s)
    out["dip_index"] = dip_i
    out["dip_date"] = bars[dip_i].get("d") if dip_i is not None else None
    close = float(bars[-1]["c"])
    last = bars[-1]
    ema9 = conf["ema9"]
    ema21 = conf["ema21"]
    reclaimed = bool(ema9 is not None and dip_i is not None and close > float(ema9))
    chase = _is_chase_breakout(bars)
    big, big_ret = _big_gain(bars)
    trend = trend_alignment(bars)
    red_bar = float(last["c"]) < float(last["o"])
    support = ema21 if ema21 is not None else ema9
    held_support = bool(
        (ema21 is not None and close + 1e-12 >= float(ema21))
        or (ema9 is not None and close > float(ema9) and reclaimed)
    )
    falling_knife = bool(
        mkt == "CN" and red_bar and support is not None and close < float(support)
    )
    close_loc = _close_location(last)
    weak_close = bool(
        mkt == "CN" and close_loc is not None and close_loc < CN_WEAK_CLOSE_LOC
    )
    out["checks"] = {
        "dip_below_ema9": dip_i is not None,
        "today_dip_below_ema9": today_dip,
        "reclaimed_ema9": reclaimed,
        "confluence_count": conf["count"],
        "chase_breakout": chase,
        "big_gain": big,
        "big_gain_ret": big_ret,
        "ema9": ema9,
        "ema21": ema21,
        "ema50": trend.get("ema50"),
        "trend_aligned": trend.get("aligned"),
        "ma_cluster": trend.get("ma_cluster"),
        "ema21_below_ema50": trend.get("ema21_below_ema50"),
        "trend_reason": trend.get("reason"),
        "held_support": held_support,
        "falling_knife": falling_knife,
        "red_bar": red_bar,
        "close_location": close_loc,
        "weak_close_near_low": weak_close,
        "stop_floored": False,
    }
    out["trend"] = trend

    if not trend.get("aligned"):
        out["reasons"].append("trend_not_aligned:" + str(trend.get("reason")))
    elif trend.get("ema21_below_ema50"):
        out["reasons"].append("ema21_below_ema50_not_veto")
    if mkt == "CN" and chase:
        out["chase_blocked"] = True
        out["reasons"].append("ashare_avoid_chase_breakout")
    if falling_knife:
        out["reasons"].append("ashare_falling_knife_close_below_support")
    elif mkt == "CN" and not held_support:
        out["reasons"].append("ashare_close_not_holding_support")
    if weak_close:
        out["reasons"].append("ashare_weak_close_near_low")

    intra = None
    if mkt == "US" and bars_15m:
        intra = detect_us_15m_reclaim(bars_15m, ema9)
        out["intraday"] = intra

    entry = None
    stop = None
    stop_basis = None
    pending = False
    if mkt == "US":
        if intra and intra.get("ok"):
            entry = intra["entry"]
            stop = intra["stop"]
            stop_basis = "15m_reclaim_bar_low"
        elif reclaimed:
            entry = close
            stop = dip_low
            if today_dip:
                stop_basis = "today_dip_low_pending_15m"
            else:
                stop_basis = "recent_dip_low_pending_15m"
            pending = True
        else:
            out["reasons"].append("us_no_ema9_dip_reclaim")
    else:
        pulled = conf["count"] >= 1 and dip_i is not None
        if pulled and not chase and held_support and not falling_knife and not weak_close:
            entry = close
            stop = dip_low if dip_low is not None else st_px
            stop_basis = "pullback_low_close_confirm"
        elif chase or falling_knife or not held_support or weak_close:
            pass
        else:
            out["reasons"].append("ashare_no_pullback_confluence")

    out["pending_intraday"] = pending
    out["entry"] = entry
    out["stop"] = stop
    out["stop_basis"] = stop_basis

    if mkt == "CN" and entry is not None and stop is not None:
        floor_w = _cn_stop_floor(entry, conf.get("atr"))
        raw_stop = float(stop)
        out["raw_stop"] = raw_stop
        if entry - raw_stop < floor_w:
            stop = min(raw_stop, entry - floor_w)
            stop_basis = "pullback_low_floored_close_confirm"
            out["stop"] = stop
            out["stop_basis"] = stop_basis
            out["checks"]["stop_floored"] = True
    elif stop is not None:
        out["raw_stop"] = stop

    if entry is not None and stop is not None and stop >= entry:
        out["reasons"].append("stop_not_below_entry")
        entry = None
        stop = None
        out["entry"] = None
        out["stop"] = None

    if entry is not None and stop is not None:
        target, near_wall, near_wall_r, exit_plan = _exit_targets(
            bars, entry, stop, conf.get("atr"))
        out["target"] = target
        out["near_wall"] = near_wall
        out["near_wall_r"] = near_wall_r
        out["exit_plan"] = exit_plan

    scale = 1.0
    if str(setup).lower() in ("secondary", "second", "trial"):
        scale *= 0.5
        out["reasons"].append("secondary_setup_half_size")
    if big:
        scale *= 0.5
        out["reasons"].append("scale_slower_after_big_gain")
    out["scale"] = scale

    signal = bool(entry is not None and stop is not None and intact
                  and not out["chase_blocked"] and trend.get("aligned"))
    if mkt == "US":
        signal = signal and (reclaimed or (intra and intra.get("ok")))
    else:
        signal = signal and conf["count"] >= 1 and held_support and not falling_knife
        signal = signal and not weak_close
    out["signal"] = bool(signal)
    out["eligible"] = bool(signal)

    if prior_exit:
        # 再入场：结构仍在 + 信号再现。结构坏则禁止。
        out["reentry_ok"] = bool(intact and signal)
        out["reentry_eligible"] = bool(intact)
        if not intact:
            out["reasons"].append("reentry_blocked_structure_broken")
        elif not signal:
            out["reasons"].append("reentry_waiting_signal")
        else:
            out["reasons"].append("reentry_structure_holds_signal_reappeared")
    else:
        out["reentry_ok"] = bool(intact and signal)
        out["reentry_eligible"] = bool(intact)

    if account and risk_pct and entry and stop:
        out["sizing"] = size_from_risk(
            account, risk_pct, entry, stop, cash=cash,
            setup=setup, scale=scale, min_shares=1)
    if not out["reasons"] and out["eligible"]:
        out["reasons"].append("pullback_eligible")
    if signal and target and stop < entry < target:
        out["next_session_15m"] = {
            "basis_date": bars[-1].get("d"), "ema9": ema9, "ema21": ema21,
            "trigger": "above_completed_reclaim_high",
            "stop": stop, "target": target,
            "max_price_1_5r": (target + 1.5 * stop) / 2.5,
            "rr_at_entry": (target - entry) / (entry - stop),
            "same_day_exit": mkt == "US",
        }
    return out


def scan_history(bars, market="US", min_bars=MIN_BARS):
    """无前视逐日扫描。返回每日判定，便于 2027 回测对账。"""
    rows = []
    if not bars:
        return rows
    start = max(min_bars, 1)
    for i in range(start, len(bars) + 1):
        window = bars[:i]
        row = detect(window, market=market)
        rows.append({
            "date": window[-1].get("d"),
            "signal": row["signal"],
            "eligible": row["eligible"],
            "entry": row["entry"],
            "stop": row["stop"],
            "raw_stop": row.get("raw_stop"),
            "stop_basis": row["stop_basis"],
            "target": row.get("target"),
            "near_wall": row.get("near_wall"),
            "confluence_count": (row.get("confluence") or {}).get("count"),
            "chase_blocked": row["chase_blocked"],
            "structure_intact": row["structure_intact"],
            "reasons": list(row["reasons"]),
        })
    return rows


def _legacy_snapshot(result):
    z = result.get("buy_zone") or {}
    return {
        "mode": result.get("mode"),
        "recommend": result.get("recommend"),
        "verdict": result.get("verdict"),
        "setup": result.get("setup"),
        "anchor": z.get("anchor"),
        "level": z.get("level"),
        "primary_lo": z.get("primary_lo"),
        "primary_hi": z.get("primary_hi"),
    }


def apply_to_plan(result, bars, market="CN", bars_15m=None, sym=None):
    """把 Martin Luk 回踩写成主引擎回踩入口。突破 / T0 不抢标。"""
    if not isinstance(result, dict):
        return result
    mkt = market or market_of_sym(sym)
    setup = detect(bars, market=mkt, bars_15m=bars_15m)
    result["pullback_setup"] = setup
    result["pullback_authority"] = "martin_luk"
    result["exit_plan"] = setup.get("exit_plan")
    result["near_wall"] = setup.get("near_wall")
    result["near_wall_r"] = setup.get("near_wall_r")
    if result.get("top_signal_veto"):
        return result
    # 样本不够做 Martin Luk 判定时，不改写原计划，避免短序列被误杀。
    if "bars_short" in (setup.get("reasons") or []):
        result["pullback_deferred"] = "bars_short"
        return result
    mode = result.get("mode")
    if mode in BREAKOUT_KEEP and result.get("recommend"):
        result["pullback_skipped_for_breakout"] = mode
        return result

    old_pullback = (
        mode == "line_pullback"
        or result.get("ride_redirected")
        or result.get("setup") == "pullback"
    )
    if setup.get("eligible"):
        entry = float(setup["entry"])
        stop = float(setup["stop"])
        legacy = _legacy_snapshot(result)
        z = dict(result.get("buy_zone") or {})
        z.update({
            "type": "Martin Luk 回踩",
            "anchor": "ema9_reclaim",
            "level": round(entry, 4),
            "primary_lo": round(stop, 4),
            "primary_hi": round(entry, 4),
            "struct_stop": round(stop, 4),
            "hard_stop": round(stop, 4),
            "in_zone": True,
            "fills_policy": "limit_reclaim",
            "limit_px": round(entry, 4),
            "authority": "martin_luk",
        })
        result["buy_zone"] = z
        result["mode"] = "line_pullback"
        result["setup"] = "pullback"
        result["path"] = "A"
        result["priority"] = 1
        result["recommend"] = True
        result["verdict"] = "Martin Luk 回踩"
        prev_note = result.get("note") or ""
        result["note"] = (
            "回踩以 Martin Luk 为准：趋势底线(EMA9≥EMA21、收>EMA50) + 9EMA 收回/汇合，"
            "止损 %s（%s）。旧均线回踩锚不再作为主买点。"
            % (round(stop, 4), setup.get("stop_basis"))
        )
        if prev_note:
            # 重判（15m 接入）时避免把旧 Martin Luk 前缀再拼一遍，保留其余原始 note。
            if prev_note.startswith("回踩以 Martin Luk 为准"):
                parts = prev_note.split("｜", 1)
                extra = parts[1] if len(parts) > 1 else ""
            else:
                extra = prev_note
            if extra:
                result["note"] = result["note"] + "｜" + extra
        sp = dict(result.get("stop_plan") or {})
        sp["struct"] = round(stop, 4)
        sp["hard"] = round(stop, 4)
        sp["struct_anchor"] = "MartinLuk回踩止损"
        sp["hard_anchor"] = setup.get("stop_basis")
        result["stop_plan"] = sp
        result["pullback_legacy"] = legacy
        result["entry"] = round(entry, 4)
        result["exit_plan"] = setup.get("exit_plan")
        result["near_wall"] = setup.get("near_wall")
        result["near_wall_r"] = setup.get("near_wall_r")
        if setup.get("target") is not None:
            result["pullback_target"] = round(float(setup["target"]), 4)
        return result

    if old_pullback:
        result["pullback_legacy"] = _legacy_snapshot(result)
        result["recommend"] = False
        result["mode"] = "wait"
        result["setup"] = "wait"
        result["verdict"] = "Martin Luk 回踩未成立"
        why = "；".join(setup.get("reasons") or ["no_signal"])
        prev = result.get("note") or ""
        result["note"] = (
            "旧均线回踩战法已停用，改以 Martin Luk 回踩为准。未成立："
            + why + (("｜" + prev) if prev else "")
        )
        result["pullback_legacy_superseded"] = True
    return result


def attach_to_analysis(analysis, bars, market=None, bars_15m=None):
    """把权威回踩结果同步到 analysis。plan 已由 plan_entry 接管时只补字段。"""
    meta = (analysis or {}).get("meta") or {}
    mkt = market or meta.get("market") or "CN"
    rec = (analysis or {}).get("odds_recommend") or {}
    setup_name = "primary"
    if rec and rec.get("trial"):
        setup_name = "secondary"
    plan = (analysis or {}).get("plan")
    if isinstance(plan, dict) and plan.get("pullback_authority") == "martin_luk":
        # plan 已有 15m 判定则不沿用日线结果；传入 bars_15m 时重判并同步 plan 买点/止损。
        if bars_15m:
            apply_to_plan(plan, bars, market=mkt, bars_15m=bars_15m)
        payload = plan.get("pullback_setup") or detect(
            bars, market=mkt, bars_15m=bars_15m,
            account=meta.get("account"),
            risk_pct=meta.get("risk_pct"),
            cash=meta.get("cash"),
            setup=setup_name,
        )
        analysis["pullback_setup"] = payload
        return payload
    if isinstance(plan, dict):
        apply_to_plan(plan, bars, market=mkt, bars_15m=bars_15m)
        analysis["plan"] = plan
        analysis["pullback_setup"] = plan.get("pullback_setup")
        return analysis["pullback_setup"]
    payload = detect(
        bars, market=mkt, bars_15m=bars_15m,
        account=meta.get("account"),
        risk_pct=meta.get("risk_pct"),
        cash=meta.get("cash"),
        setup=setup_name,
    )
    analysis["pullback_setup"] = payload
    return payload


def main():
    ap = argparse.ArgumentParser(description="回踩 setup 审计（默认离线需 --data）")
    ap.add_argument("code", nargs="?", help="代码或 ticker")
    ap.add_argument("--us", action="store_true")
    ap.add_argument("--data", help="本地 bars json")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--scan", action="store_true", help="输出逐日扫描")
    a = ap.parse_args()
    bars = None
    if a.data:
        with open(a.data, encoding="utf-8") as f:
            raw = json.load(f)
        bars = raw["bars"] if isinstance(raw, dict) and "bars" in raw else raw
    elif a.code:
        if a.us or (a.code and not str(a.code).isdigit()):
            bars, _spot, _meta = R.bars_from_us(a.code)
        else:
            from bars_source import ash_bars
            bars = ash_bars(a.code)
    if not bars:
        print("无日线，停手")
        return 2
    market = "US" if a.us or (a.code and not str(a.code).isdigit()) else "CN"
    if a.scan:
        payload = scan_history(bars, market=market)
    else:
        payload = detect(bars, market=market)
    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        if a.scan:
            hits = [r for r in payload if r["signal"]]
            print("scan %d days, signals %d" % (len(payload), len(hits)))
            for r in hits[-10:]:
                print("%s entry=%s stop=%s conf=%s" % (
                    r["date"], r["entry"], r["stop"], r["confluence_count"]))
        else:
            print("eligible=%s entry=%s stop=%s basis=%s conf=%s reasons=%s" % (
                payload["eligible"], payload["entry"], payload["stop"],
                payload["stop_basis"],
                (payload.get("confluence") or {}).get("names"),
                payload["reasons"]))
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
