# -*- coding: utf-8 -*-
"""做多止盈三阶段（take_profit，2026-12-31）。

按用户给定的生命周期，从入场价和初始止损算出 1R，再列出三档价：

1. 0R ~ +1.5R：守初始止损，不卖。+1R 不减仓。
2. +1.5R ~ +2.5R：仍不卖，止损上移到保本位（入场价）。
3. +3R ~ +5R：第一次卖出，只减 10%~15%。其后剩余仓位改看日线，
   收盘不破 9 EMA（平稳趋势改 21 EMA）就继续拿。盘中刺破、收盘收回不算破。

目标1 / 目标2 仍是赔率参照，不是这一笔的卖点。
本模块只列价和当前该做什么，不改 recommend，不改初始止损算法。

A 股约束：买入当日不能卖；减仓不足一手时本阶段不减，只执行止损上移。
初始止损沿用作战计划已有的硬止损，不另改成日内低点。
"""
from __future__ import annotations

RULE_ID = "take_profit"
RULE_DATE = "2026-12-31"
CITE = "%s · %s" % (RULE_ID, RULE_DATE)

R_HOLD = 1.5
R_BE_HI = 2.5
R_TRIM_LO = 3.0
R_TRIM_HI = 5.0
TRIM_LO = 0.10
TRIM_HI = 0.15
EMA_FAST = 9
EMA_SLOW = 21
# 股性「活」或 ATR% 达到这一档，剩余仓位跟 9 EMA；否则跟 21 EMA。
ATR_PCT_FAST = 4.0


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _px(v):
    x = _num(v)
    if x is None:
        return None
    return round(x, 2)


def _ema(closes, n):
    from rule123 import ema
    return ema(closes, n)


def _lot(code, market):
    if str(market).upper() == "US":
        return 1
    text = str(code or "")
    if text.startswith(("688", "689")):
        return 200
    return 100


def _trim_shares(qty, code, market):
    """返回 (可卖股数, 说明)。不足一手或减完会超过 15% 以上的被迫放大，则不减。"""
    q = _num(qty)
    if q is None or q <= 0:
        return None, "股数未知，只列比例 10%~15%"
    q = int(q)
    lot = _lot(code, market)
    hi = int(q * TRIM_HI)
    if str(market).upper() != "US" and str(code or "").startswith(("688", "689")):
        # 科创板单笔申报不低于 200 股；15% 仍不足 200 时，按规则减仓会超过上限。
        if hi < 200:
            return 0, "15% 不足 200 股，本阶段不减，只把止损留在保本位"
        return hi, "减 %d 股（不超过持仓 15%%）" % hi
    sell = (hi // lot) * lot
    if sell < lot:
        return 0, "15% 不足一手，本阶段不减，只把止损留在保本位"
    if sell > q * TRIM_HI + 1e-9:
        return 0, "一手已超过持仓 15%，本阶段不减"
    return sell, "减 %d 股（约持仓 %.0f%%）" % (sell, sell * 100.0 / q)


def _trail_name(activity, atr_pct):
    label = ""
    if isinstance(activity, dict):
        label = str(activity.get("activity_label") or "")
    pct = _num(atr_pct)
    if label == "活" or (pct is not None and pct >= ATR_PCT_FAST):
        return EMA_FAST, "9 EMA"
    return EMA_SLOW, "21 EMA"


def plan(entry, stop, close=None, bars=None, code=None, market="CN",
         qty=None, activity=None, atr_pct=None, holding=False):
    """算出三阶段止盈位。entry/stop 缺失或 entry<=stop 时返回不可计算。"""
    entry_v = _num(entry)
    stop_v = _num(stop)
    close_v = _num(close)
    out = {
        "rule": RULE_ID,
        "date": RULE_DATE,
        "hard_gate": False,
        "computable": False,
        "entry": _px(entry_v),
        "initial_stop": _px(stop_v),
        "lines": [],
    }
    if entry_v is None or stop_v is None or entry_v <= stop_v:
        out["line"] = "止盈三阶段（%s）：入场价或初始止损缺失，列不出止盈位。" % CITE
        out["lines"] = [out["line"]]
        return out

    risk = entry_v - stop_v
    lv = {
        "r": _px(risk),
        "hold_until": _px(entry_v + R_HOLD * risk),
        "breakeven_from": _px(entry_v + R_HOLD * risk),
        "breakeven_to": _px(entry_v + R_BE_HI * risk),
        "breakeven_stop": _px(entry_v),
        "trim_from": _px(entry_v + R_TRIM_LO * risk),
        "trim_to": _px(entry_v + R_TRIM_HI * risk),
    }
    closes = []
    if bars:
        for b in bars:
            c = _num(b.get("c") if isinstance(b, dict) else None)
            if c is not None:
                closes.append(c)
    ema9 = _ema(closes, EMA_FAST) if len(closes) >= EMA_FAST else None
    ema21 = _ema(closes, EMA_SLOW) if len(closes) >= EMA_SLOW else None
    trail_n, trail_label = _trail_name(activity, atr_pct)
    trail_px = ema9 if trail_n == EMA_FAST else ema21
    sell_n, sell_note = _trim_shares(qty, code, market)

    r_now = None
    if holding and close_v is not None:
        r_now = (close_v - entry_v) / risk

    stage = "plan"
    action = "未确认持仓。下面是按计划入场价和初始止损列出的三阶段价位，未成交不卖。"
    stop_now = stop_v
    if holding and r_now is not None:
        if close_v is not None and close_v <= stop_v and r_now < R_HOLD:
            stage = "stop"
            action = "收盘已到初始止损 %s，按初始止损离场。" % _px(stop_v)
        elif r_now < R_HOLD:
            stage = "1"
            action = "阶段1：浮盈 %.2fR，未到 +1.5R。守初始止损 %s，不卖。" % (
                r_now, _px(stop_v))
            stop_now = stop_v
        elif r_now < R_TRIM_LO:
            stage = "2"
            action = ("阶段2：浮盈 %.2fR。不卖，止损上移到保本位 %s。"
                      % (r_now, _px(entry_v)))
            stop_now = entry_v
            if close_v is not None and close_v <= entry_v:
                action = "阶段2：收盘已回到保本位 %s，保本离场，不退回初始止损。" % _px(entry_v)
        else:
            stage = "3"
            stop_now = entry_v
            if trail_px is not None and close_v is not None and close_v < trail_px:
                action = ("阶段3：日线收盘 %s 已破 %s %s，剩余仓位离场。"
                          % (_px(close_v), trail_label, _px(trail_px)))
            else:
                action = ("阶段3：浮盈 %.2fR，已到 +3R。第一次只减 10%%~15%%（%s）；"
                          "其余继续拿，收盘破 %s 才走。"
                          % (r_now, sell_note, trail_label))
            stop_now = max(entry_v, trail_px) if trail_px is not None else entry_v

    lines = [
        "止盈三阶段（%s）：1R = %s − %s = %s。目标1不是卖点。"
        % (CITE, _px(entry_v), _px(stop_v), _px(risk)),
        "阶段1  0R~+1.5R：守初始止损 %s。价格到 %s 之前不卖，+1R 也不减。"
        % (_px(stop_v), lv["hold_until"]),
        "阶段2  +1.5R 起（%s，约到 %s）：不卖，止损上移到保本位 %s。未到 +3R 之前都不卖。"
        % (lv["breakeven_from"], lv["breakeven_to"], lv["breakeven_stop"]),
        "阶段3  +3R~+5R（%s ~ %s）：第一次只卖 10%%~15%%（%s）。"
        "其后剩余仓位看日线：收盘破 %s 才走，且离场线不低于保本位 %s；"
        "盘中刺破收回不算。当前 %s = %s。"
        % (lv["trim_from"], lv["trim_to"], sell_note, trail_label,
           lv["breakeven_stop"], trail_label,
           _px(trail_px) if trail_px is not None else "样本不足"),
        "当前：%s" % action,
    ]
    if str(market).upper() != "US":
        lines.append("A股：买入当日不能卖；上述卖出和保本离场从下一交易日开始执行。")

    out.update({
        "computable": True,
        "risk": lv["r"],
        "levels": lv,
        "ema9": _px(ema9),
        "ema21": _px(ema21),
        "trail": trail_label,
        "trail_px": _px(trail_px),
        "trim_shares": sell_n,
        "trim_note": sell_note,
        "holding": bool(holding),
        "r_now": None if r_now is None else round(r_now, 2),
        "stage": stage,
        "stop_now": _px(stop_now),
        "action": action,
        "lines": lines,
        "line": lines[0] + " " + action,
    })
    return out


def from_analysis(analysis, bars=None):
    """从作战计划取推荐档入场价和止损。没有推荐档时退回买区下沿和硬止损。"""
    a = analysis if isinstance(analysis, dict) else {}
    meta = a.get("meta") or {}
    plan_d = a.get("plan") or {}
    zone = plan_d.get("buy_zone") or {}
    rec = a.get("odds_recommend") or {}
    entry = rec.get("entry")
    stop = rec.get("stop")
    if entry is None:
        entry = zone.get("primary_lo") or zone.get("limit_px")
    if stop is None:
        stop = zone.get("hard_stop") or rec.get("stop")
    qty = rec.get("qty")
    struct = a.get("struct") or {}
    return plan(
        entry, stop,
        close=meta.get("basis_close"),
        bars=bars,
        code=meta.get("code"),
        market=meta.get("market") or "CN",
        qty=qty,
        activity=a.get("activity"),
        atr_pct=struct.get("atr_pct"),
        holding=False,
    )
