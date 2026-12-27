#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股池宽度温度计：EMA50/150 三档 + IWM vs QQQ 背离。

Leading  : close > EMA50 且 close > EMA150
Mediocre : 介于两线之间（一线之上一线之下）
Lagging  : close < EMA50 且 close < EMA150
样本不足 150 根记 unknown，不计入分母。

IWM vs QQQ：QQQ 仍站上关键 EMA、IWM 跌破关键 EMA 时，给出降敞口软信号。
取数失败 = unknown，系数 1.0，不误杀。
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
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rule123 as R  # noqa: E402

EMA_FAST = 50
EMA_SLOW = 150
TIER_RANK = {"lagging": 0, "mediocre": 1, "leading": 2, "unknown": -1}


def _closes(bars):
    return [float(b["c"]) for b in bars]


def classify_tier(bars):
    if not bars or len(bars) < EMA_SLOW:
        return {
            "tier": "unknown",
            "close": None if not bars else float(bars[-1]["c"]),
            "ema50": None,
            "ema150": None,
            "reason": "bars_short",
        }
    closes = _closes(bars)
    e50 = R.ema(closes, EMA_FAST)
    e150 = R.ema(closes, EMA_SLOW)
    close = closes[-1]
    if e50 is None or e150 is None:
        tier = "unknown"
        reason = "ema_none"
    elif close > e50 and close > e150:
        tier = "leading"
        reason = "close_above_ema50_and_ema150"
    elif close < e50 and close < e150:
        tier = "lagging"
        reason = "close_below_ema50_and_ema150"
    else:
        tier = "mediocre"
        reason = "between_ema50_and_ema150"
    return {
        "tier": tier,
        "close": close,
        "ema50": e50,
        "ema150": e150,
        "reason": reason,
        "date": bars[-1].get("d"),
    }


def classify_with_change(bars):
    today = classify_tier(bars)
    yday = classify_tier(bars[:-1]) if bars and len(bars) > EMA_SLOW else {
        "tier": "unknown"}
    chg = "unchanged"
    if today["tier"] != "unknown" and yday.get("tier") not in (None, "unknown"):
        a = TIER_RANK.get(yday["tier"], -1)
        b = TIER_RANK.get(today["tier"], -1)
        if b > a:
            chg = "upgrade"
        elif b < a:
            chg = "downgrade"
    today["prev_tier"] = yday.get("tier")
    today["change"] = chg
    return today


def pool_breadth(bars_map):
    rows = []
    counts = {"leading": 0, "mediocre": 0, "lagging": 0, "unknown": 0}
    upgrades = []
    downgrades = []
    for sym, bars in (bars_map or {}).items():
        row = classify_with_change(bars or [])
        row["sym"] = str(sym).upper()
        rows.append(row)
        counts[row["tier"]] = counts.get(row["tier"], 0) + 1
        if row["change"] == "upgrade":
            upgrades.append(row["sym"])
        elif row["change"] == "downgrade":
            downgrades.append(row["sym"])
    known = counts["leading"] + counts["mediocre"] + counts["lagging"]
    pct = {}
    for k in ("leading", "mediocre", "lagging"):
        pct[k] = (counts[k] / known) if known else None
    return {
        "n": len(rows),
        "known": known,
        "counts": counts,
        "pct": pct,
        "upgrades": upgrades,
        "downgrades": downgrades,
        "rows": rows,
    }


def _ema_align(bars):
    info = classify_tier(bars) if bars and len(bars) >= EMA_SLOW else None
    if not bars or len(bars) < EMA_FAST:
        return {"ok": False, "reason": "bars_short"}
    closes = _closes(bars)
    e50 = R.ema(closes, EMA_FAST)
    e150 = R.ema(closes, EMA_SLOW) if len(closes) >= EMA_SLOW else None
    close = closes[-1]
    ret20 = None
    if len(closes) > 20 and closes[-21] > 0:
        ret20 = close / closes[-21] - 1.0
    return {
        "ok": True,
        "close": close,
        "ema50": e50,
        "ema150": e150,
        "above_ema50": bool(e50 is not None and close > e50),
        "above_ema150": bool(e150 is not None and close > e150),
        "ret20": ret20,
        "tier": None if info is None else info.get("tier"),
    }


def iwm_qqq_divergence(iwm_bars, qqq_bars):
    """QQQ 撑住而 IWM 转弱 = 降敞口。任一侧取数失败则 unknown / scale=1.0。"""
    out = {
        "flag": False,
        "scale": 1.0,
        "status": "unknown",
        "reason": "missing_bars",
        "iwm": None,
        "qqq": None,
        "rs_iwm_vs_qqq": None,
    }
    if not iwm_bars or not qqq_bars:
        return out
    iwm = _ema_align(iwm_bars)
    qqq = _ema_align(qqq_bars)
    out["iwm"] = iwm
    out["qqq"] = qqq
    if not iwm.get("ok") or not qqq.get("ok"):
        out["reason"] = "align_failed"
        return out
    if iwm.get("ret20") is not None and qqq.get("ret20") is not None:
        out["rs_iwm_vs_qqq"] = iwm["ret20"] - qqq["ret20"]
    qqq_holds = bool(qqq.get("above_ema50"))
    iwm_weak = (not iwm.get("above_ema50")) or (
        iwm.get("ema150") is not None and not iwm.get("above_ema150"))
    if qqq_holds and iwm_weak:
        out.update({
            "flag": True,
            "scale": 0.5,
            "status": "divergence",
            "reason": "qqq_holds_iwm_weak_below_ema",
        })
    else:
        out.update({
            "flag": False,
            "scale": 1.0,
            "status": "aligned_or_neutral",
            "reason": "no_iwm_qqq_divergence",
        })
    return out


def evaluate_pool(bars_map, iwm_bars=None, qqq_bars=None):
    breadth = pool_breadth(bars_map)
    div = iwm_qqq_divergence(iwm_bars, qqq_bars)
    throttle = div.get("scale", 1.0)
    return {
        "rule": "us_pool_breadth",
        "breadth": breadth,
        "divergence": div,
        "exposure_scale": throttle,
        "note": "宽度与背离只作仓位软约束，不是开仓闸门",
    }


def render_breadth(payload):
    b = payload.get("breadth") or {}
    c = b.get("counts") or {}
    p = b.get("pct") or {}
    d = payload.get("divergence") or {}
    lines = []
    lines.append("【宽度温度计】EMA50/150  Leading/Mediocre/Lagging")
    lines.append("  Leading %s (%.0f%%)  Mediocre %s (%.0f%%)  Lagging %s (%.0f%%)  unknown %s"
                 % (c.get("leading", 0), 100 * (p.get("leading") or 0),
                    c.get("mediocre", 0), 100 * (p.get("mediocre") or 0),
                    c.get("lagging", 0), 100 * (p.get("lagging") or 0),
                    c.get("unknown", 0)))
    if b.get("upgrades"):
        lines.append("  升级: " + ", ".join(b["upgrades"]))
    if b.get("downgrades"):
        lines.append("  降级: " + ", ".join(b["downgrades"]))
    if d.get("status") == "unknown":
        lines.append("  IWM/QQQ 背离: 未知（取数失败，敞口系数 1.0）")
    elif d.get("flag"):
        lines.append("  IWM/QQQ 背离: QQQ 撑住而 IWM 转弱，敞口系数 %.2f" % d.get("scale", 0.5))
    else:
        lines.append("  IWM/QQQ 背离: 无，敞口系数 1.0")
    return "\n".join(lines)


def _load_pool_symbols(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    items = list(cfg.get("pool") or []) + list(cfg.get("watch") or [])
    return [str(it.get("sym")).upper() for it in items if it.get("sym")]


def _fetch_bars(sym):
    bars, _spot, _meta = R.bars_from_us(sym)
    return bars or []


def main():
    ap = argparse.ArgumentParser(description="美股池 EMA50/150 宽度 + IWM/QQQ 背离")
    ap.add_argument("--pool", default=os.path.join("watch", "pool_us.json"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--offline-json", help="本地 {sym: bars}，跳过联网")
    a = ap.parse_args()
    if a.offline_json:
        with open(a.offline_json, encoding="utf-8") as f:
            raw = json.load(f)
        bars_map = raw.get("bars_map") or raw
        iwm = raw.get("iwm")
        qqq = raw.get("qqq")
        payload = evaluate_pool(bars_map, iwm_bars=iwm, qqq_bars=qqq)
    else:
        pool_path = a.pool
        if not os.path.isabs(pool_path):
            pool_path = os.path.join(ROOT, pool_path)
        syms = _load_pool_symbols(pool_path)
        bars_map = {}
        for s in syms:
            try:
                bars_map[s] = _fetch_bars(s)
            except Exception:
                bars_map[s] = []
        try:
            iwm = _fetch_bars("IWM")
        except Exception:
            iwm = []
        try:
            qqq = _fetch_bars("QQQ")
        except Exception:
            qqq = []
        payload = evaluate_pool(bars_map, iwm_bars=iwm, qqq_bars=qqq)
    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_breadth(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
