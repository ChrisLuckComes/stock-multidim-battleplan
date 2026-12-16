# -*- coding: utf-8 -*-
"""A 股宽度，以及按 2026 本地回放降级自动主推。

宽度 = 非 ST 股票里，收盘站上自己 20 日均线的比例。只读 data/screener.db。
库没有、样本不足、查询失败都返回 None，调用方不得据此否决。

回放（400 只、2026 年 5 个强宽度日对 5 个弱宽度日、成交后最多 6 根、扣 0.20%）：
  宽度 ≥ 60% 时，下降趋势线突破和均线收复的成交均值为正。
  沿线回踩、平台突破、牛旗在强、弱两种日子里都是负的。
  宽度 < 60% 时，上面两种赚钱的战法也转负。
形态仍保留，只停自动主推。
"""
import os
import sqlite3

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB = os.path.join(ROOT, "data", "screener.db")
STRONG = 0.60
_CACHE = {}

PAUSE_ALWAYS = ("line_pullback", "platform_break", "flag_tl_break")
PAUSE_UNLESS_STRONG = ("ma_reclaim_break", "downtrend_tl_break")

_ALWAYS_WHY = (
    "自动主推暂停：2026本地回放里，强宽度日和弱宽度日的成交都是负期望。"
    "形态仍保留，不删除。"
)
_WEAK_WHY = (
    "自动主推暂停：2026本地回放里，这条只在全市场收盘站上MA20的比例达到60%%时有正期望。"
    "当日宽度 %.0f%%。形态仍保留。"
)


def breadth_frac(asof):
    """最近一个已入库交易日的宽度。没有库或样本不足返回 None。"""
    asof = str(asof or "")[:10]
    if not asof:
        return None
    if asof in _CACHE:
        return _CACHE[asof]
    if not os.path.exists(DB):
        _CACHE[asof] = None
        return None
    try:
        frac = _query(asof)
    except Exception:
        frac = None
    _CACHE[asof] = frac
    return frac


def _query(asof):
    conn = sqlite3.connect(DB)
    try:
        dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT d FROM bars WHERE d<=? ORDER BY d DESC LIMIT 20",
            (asof,))]
        if len(dates) < 20:
            return None
        dates = sorted(str(d)[:10] for d in dates)
        start, end = dates[0], dates[-1]
        ok_codes = {r[0] for r in conn.execute(
            "SELECT code FROM stocks WHERE name NOT LIKE '%ST%' "
            "AND name NOT LIKE '%退%'")}
        sums = {}
        counts = {}
        last_c = {}
        last_d = {}
        for code, d, c in conn.execute(
                "SELECT code, d, c FROM bars WHERE d>=? AND d<=?", (start, end)):
            if code not in ok_codes or c is None:
                continue
            d = str(d)[:10]
            sums[code] = sums.get(code, 0.0) + float(c)
            counts[code] = counts.get(code, 0) + 1
            if last_d.get(code) is None or d >= last_d[code]:
                last_d[code] = d
                last_c[code] = float(c)
        above = 0
        total = 0
        for code, n in counts.items():
            if n < 20 or last_d.get(code) != end:
                continue
            total += 1
            if last_c[code] > sums[code] / float(n):
                above += 1
        if total < 200:
            return None
        return above / float(total)
    finally:
        conn.close()


def _pause(result, why):
    result["recommend"] = False
    result["execution_block"] = why
    prev = result.get("note") or ""
    result["note"] = why + ("｜" + prev if prev else "")
    return result


def apply_tactic_payoff_gate(result, asof):
    """停掉回放里赢不了的自动主推。mode 不动，检测还在。"""
    if not isinstance(result, dict) or not result.get("recommend"):
        return result
    mode = result.get("mode")
    if mode in PAUSE_ALWAYS:
        return _pause(result, _ALWAYS_WHY)
    if mode not in PAUSE_UNLESS_STRONG:
        return result
    frac = breadth_frac(asof)
    result["ash_breadth"] = frac
    if frac is None or frac >= STRONG:
        return result
    return _pause(result, _WEAK_WHY % (frac * 100.0))
