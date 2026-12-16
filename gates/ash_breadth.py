# -*- coding: utf-8 -*-
"""按本地回放停掉负期望战法的自动主推（形态仍保留）。

★ 2026-12-16 复核（老罗要求：盈亏比按**移动止盈退出**重算，不追求胜率，看总赚钱是否大于总亏钱）。
  脚本 research/backtest_trailing.py：
  800 只 × 60 截点（2025-06 ~ 2026-10）× T+1..T+20，两档止损（结构腿收盘口径 +
  硬止损腿盘中口径），移动止盈 = 达 t1/t2 各减半 + 2×ATR 跟踪 + 浮盈 1R 止损上移成本，
  扣往返 0.20%。同批推荐档 21344 条：

    战法                 n      fixed avgR  trail avgR  trail 日期 t
    line_pullback      5338    -0.190      -0.193        -1.94
    platform_break      760    -0.297      -0.337        -0.91
    flag_tl_break       401    -0.147      -0.292        +0.62
    w_bottom_break      269    -0.359      -0.491        -3.10
    downtrend_tl_break 1555    -0.207      -0.186        -2.43
    ma_reclaim_break    418    -0.425      -0.441        -4.33
    ma_bull_align       140    -0.236      -0.188        -1.22
    impulse_pause        90    +0.004      -0.162        -0.61
    meteor_pit           36    +0.257      +0.246        +0.57  （样本太小，未停）

  ⚑ 旧版「宽度 ≥60% 时 downtrend_tl_break / ma_reclaim_break 转正、<60% 全停」的口径
    **不成立**：同一样本里日度均值与宽度的相关系数 |r| ≤ 0.12（全为噪声），
    且 ma_reclaim_break（-0.44R，t=-4.33）是全场最差之一却被旧闸门在强宽度日放行。
    故宽度分档放行整条删除，改为一律停主推（判据只看回放期望，不看当日宽度）。

宽度（非 ST 股票收盘站上自己 MA20 的比例）保留为诊断读数，不再参与闸门。
"""
import os
import sqlite3

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB = os.path.join(ROOT, "data", "screener.db")
STRONG = 0.60
_CACHE = {}

PAUSE_ALWAYS = ("line_pullback", "platform_break", "flag_tl_break",
                "downtrend_tl_break", "ma_reclaim_break")
PAUSE_UNLESS_STRONG = ()      # ★ 2026-12-16：宽度分档无依据，已清空

_ALWAYS_WHY = (
    "自动主推暂停：按移动止盈退出的本地回放是负期望（总亏大于总赚）。"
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
