#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""固定风险 / 止损宽度 仓位，以及美股 vs A 股执行止损语义。

仓位公式（多空共用）：
  risk_budget = account * risk_pct
  stop_width_pct = abs(entry - stop) / entry
  position_notional = risk_budget / stop_width_pct
  shares = floor(position_notional / entry)
         = floor(risk_budget / abs(entry - stop))

窄止损回踩拿标准仓；宽止损或次级 setup 自动缩小。再按账户全额 / 现金夹上限。
未传 max_notional 时默认单票名义不超过账户全额，避免极窄止损在省略 cash 时算出离谱杠杆。
美股最小 1 股；A 股整手由调用方再取整，本模块只给理论股数。
"""
from __future__ import annotations

PRIMARY_SCALE = 1.0
SECONDARY_SCALE = 0.5
BIG_GAIN_SCALE = 0.5


def stop_width_pct(entry, stop):
    if entry is None or stop is None:
        return None
    entry = float(entry)
    stop = float(stop)
    if entry <= 0:
        return None
    width = abs(entry - stop)
    if width <= 0:
        return None
    return width / entry


def size_from_risk(account, risk_pct, entry, stop, cash=None,
                   setup="primary", scale=None, min_shares=1,
                   max_notional=None):
    """返回可审计的仓位拆解。不合格输入 shares=0。"""
    out = {
        "ok": False,
        "account": None if account is None else float(account),
        "risk_pct": None if risk_pct is None else float(risk_pct),
        "entry": None if entry is None else float(entry),
        "stop": None if stop is None else float(stop),
        "stop_width": None,
        "stop_width_pct": None,
        "risk_budget": None,
        "setup": setup or "primary",
        "scale": PRIMARY_SCALE,
        "position_notional": None,
        "sized_notional": None,
        "shares": 0,
        "capped_by": None,
        "formula": "shares = floor(account * risk_pct / abs(entry-stop) * scale)",
    }
    if account is None or risk_pct is None or entry is None or stop is None:
        out["reason"] = "missing_input"
        return out
    account = float(account)
    risk_pct = float(risk_pct)
    entry = float(entry)
    stop = float(stop)
    if account <= 0 or risk_pct <= 0 or entry <= 0:
        out["reason"] = "non_positive_account_or_entry"
        return out
    width = abs(entry - stop)
    if width <= 0:
        out["reason"] = "zero_stop_width"
        return out
    if scale is None:
        if str(setup).lower() in ("secondary", "second", "trial"):
            scale = SECONDARY_SCALE
        else:
            scale = PRIMARY_SCALE
    scale = float(scale)
    if scale <= 0:
        out["reason"] = "non_positive_scale"
        return out
    budget = account * risk_pct * scale
    sw_pct = width / entry
    notional = budget / sw_pct
    shares = int(budget / width)
    cap_acct = int(account / entry)
    capped_by = None
    if cap_acct < shares:
        shares = cap_acct
        capped_by = "account"
    if cash is not None:
        cap_cash = int(float(cash) / entry)
        if cap_cash < shares:
            shares = max(0, cap_cash)
            capped_by = "cash"
    # 省略 cash 时仍按账户全额封顶；调用方可再传入更严的 max_notional。
    notional_cap = account if max_notional is None else float(max_notional)
    if notional_cap > 0:
        cap_n = int(notional_cap / entry)
        if cap_n < shares:
            shares = max(0, cap_n)
            if max_notional is None:
                capped_by = "account"
            else:
                capped_by = "max_notional"
    if shares < int(min_shares):
        shares = 0
        if capped_by is None:
            capped_by = "min_shares"
    out.update({
        "ok": shares > 0,
        "stop_width": width,
        "stop_width_pct": sw_pct,
        "risk_budget": budget,
        "scale": scale,
        "position_notional": notional,
        "sized_notional": shares * entry,
        "shares": shares,
        "capped_by": capped_by,
        "reason": None if shares > 0 else (out.get("reason") or "shares_zero"),
    })
    return out


def us_15m_reclaim_rule():
    """美股做多执行：15 分钟收回 + 窄止损。结构化字段，供报告/回测读取。"""
    return {
        "market": "US",
        "entry_style": "pullback_15m_reclaim",
        "wait_morning_dip_below_ema9": True,
        "enter_on_15m_breakout_after_reclaim": True,
        "stop_basis": "15m_reclaim_bar_low",
        "stop_confirm": "intrabar_or_15m_close_below_stop",
        "do_not_exit_on_index_noise_if_stop_untouched": True,
        "reentry_if_structure_holds_and_signal_reappears": True,
        "scale_slower_after_big_gains": True,
        "notes": [
            "等早盘回落到 9 EMA 下方再收回，不追开盘直线拉升。",
            "入场看收回后的 15 分钟突破，止损钉在该 15 分钟 K 线低点。",
            "止损未触及则不因指数噪声提前离场。",
            "结构仍在且信号再现允许再入场。",
            "大涨之后加仓放慢。",
        ],
    }


def ashare_close_stop_rule():
    """A 股：回踩为主，禁止追突破；止损收盘确认。"""
    return {
        "market": "CN",
        "entry_style": "pullback_only",
        "avoid_chasing_breakouts": True,
        "chase_block_reason": "quant_bull_trap",
        "stop_basis": "structure_or_pullback_low",
        "stop_confirm": "close",
        "t_plus_1_no_same_day_stop_leg": True,
        "reentry_if_structure_holds_and_signal_reappears": True,
        "notes": [
            "A 股回踩接，不追突破，防量化多头陷阱。",
            "止损按收盘确认，盘中刺破只标注。",
            "T+1 当日买入当日无止损腿。",
            "结构仍在且信号再现允许再评估再入场。",
        ],
    }
