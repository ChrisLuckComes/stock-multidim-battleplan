#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回踩 setup 检测（美股 / A 股），供 2027 全年验证与回测。

设计约束：
  - 纯函数，只吃 bars，默认不联网。
  - 不改 rule123 的 mode / recommend / 主止损，只产出独立字段 pullback_setup。
  - 每条判定都有 reason / checks，方便审计。
  - scan_history 按日切片，禁止前视。

美股：
  日线代理 = 近几日低点跌破 9 EMA 后收盘收回。
  若传入 15 分钟 bars，入场改为收回后的 15 分钟突破，止损 = 该 15 分钟低点。
A 股：
  只认回踩到 9/21 EMA、未回补缺口或摆动低点 AVWAP 汇合区。
  收盘创近端新高视为追突破，直接不合格。
  止损收盘确认。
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
    unfilled_gaps,
)
from gates.us_fixed_risk import (  # noqa: E402
    ashare_close_stop_rule, size_from_risk, us_15m_reclaim_rule,
)

EMA_FAST = 9
EMA_SLOW = 21
MIN_BARS = 30
DIP_LOOKBACK = 5
CONFLUENCE_ATR = 0.40
CHASE_LOOKBACK = 10
BIG_GAIN_LOOKBACK = 10
BIG_GAIN_PCT = 0.20
SWING_LEFT = 3
SWING_RIGHT = 3


def _closes(bars):
    return [float(b["c"]) for b in bars]


def _ema_pair(bars):
    closes = _closes(bars)
    e9 = R.ema_series(closes, EMA_FAST)
    e21 = R.ema_series(closes, EMA_SLOW)
    return e9, e21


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
    start = max(0, len(bars) - lookback)
    dip_i = None
    dip_low = None
    for i in range(start, len(bars)):
        e9 = e9s[i]
        if e9 is None:
            continue
        if float(bars[i]["l"]) < float(e9):
            dip_i = i
            low = float(bars[i]["l"])
            if dip_low is None or low < dip_low:
                dip_low = low
    return dip_i, dip_low


def _is_chase_breakout(bars, lookback=CHASE_LOOKBACK):
    if len(bars) < lookback + 1:
        return False
    prior_high = max(float(b["h"]) for b in bars[-(lookback + 1):-1])
    return float(bars[-1]["c"]) > prior_high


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


def detect(bars, market="US", bars_15m=None, account=None, risk_pct=None,
           cash=None, setup="primary", prior_exit=None):
    """末日回踩判定。market=US/CN。prior_exit 用于再入场审计。"""
    mkt = "US" if str(market).upper().startswith("US") else "CN"
    rule = us_15m_reclaim_rule() if mkt == "US" else ashare_close_stop_rule()
    out = {
        "rule": "pullback_setup",
        "market": mkt,
        "date": bars[-1].get("d") if bars else None,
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
        "stop_basis": None,
        "stop_confirm": rule["stop_confirm"],
        "target": None,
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
    dip_i, dip_low = _recent_dip_below_ema9(bars, e9s)
    close = float(bars[-1]["c"])
    ema9 = conf["ema9"]
    reclaimed = bool(ema9 is not None and dip_i is not None and close > float(ema9))
    chase = _is_chase_breakout(bars)
    big, big_ret = _big_gain(bars)
    out["checks"] = {
        "dip_below_ema9": dip_i is not None,
        "reclaimed_ema9": reclaimed,
        "confluence_count": conf["count"],
        "chase_breakout": chase,
        "big_gain": big,
        "big_gain_ret": big_ret,
        "ema9": ema9,
        "ema21": conf["ema21"],
    }

    if mkt == "CN" and chase:
        out["chase_blocked"] = True
        out["reasons"].append("ashare_avoid_chase_breakout")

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
            stop_basis = "daily_dip_low_pending_15m"
            pending = True
        else:
            out["reasons"].append("us_no_ema9_dip_reclaim")
    else:
        pulled = conf["count"] >= 1 and dip_i is not None
        if pulled and not chase:
            entry = close
            stop = dip_low if dip_low is not None else st_px
            stop_basis = "pullback_low_close_confirm"
        elif chase:
            pass
        else:
            out["reasons"].append("ashare_no_pullback_confluence")

    out["pending_intraday"] = pending
    out["entry"] = entry
    out["stop"] = stop
    out["stop_basis"] = stop_basis

    if entry is not None and stop is not None and stop >= entry:
        out["reasons"].append("stop_not_below_entry")
        entry = None
        stop = None
        out["entry"] = None
        out["stop"] = None

    if entry is not None:
        # 目标：近端摆动高点；没有则 entry + 2*ATR
        _, sh = last_swing(bars, kind="high", left=SWING_LEFT, right=SWING_RIGHT)
        atr = conf["atr"] or (entry * 0.02)
        if sh is not None and sh > entry:
            target = float(sh)
        else:
            target = entry + 2.0 * atr
        out["target"] = target

    scale = 1.0
    if str(setup).lower() in ("secondary", "second", "trial"):
        scale *= 0.5
        out["reasons"].append("secondary_setup_half_size")
    if big:
        scale *= 0.5
        out["reasons"].append("scale_slower_after_big_gain")
    out["scale"] = scale

    signal = bool(entry is not None and stop is not None and intact
                  and not out["chase_blocked"])
    if mkt == "US":
        signal = signal and (reclaimed or (intra and intra.get("ok")))
    else:
        signal = signal and conf["count"] >= 1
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
            "stop_basis": row["stop_basis"],
            "confluence_count": (row.get("confluence") or {}).get("count"),
            "chase_blocked": row["chase_blocked"],
            "structure_intact": row["structure_intact"],
            "reasons": list(row["reasons"]),
        })
    return rows


def attach_to_analysis(analysis, bars, market=None, bars_15m=None):
    """挂到 analysis['pullback_setup']，不改 recommend。"""
    meta = (analysis or {}).get("meta") or {}
    mkt = market or meta.get("market") or "CN"
    rec = (analysis or {}).get("odds_recommend") or {}
    setup = "primary"
    if rec and rec.get("trial"):
        setup = "secondary"
    payload = detect(
        bars, market=mkt, bars_15m=bars_15m,
        account=meta.get("account"),
        risk_pct=meta.get("risk_pct"),
        cash=meta.get("cash"),
        setup=setup,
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
