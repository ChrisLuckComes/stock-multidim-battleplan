#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""威科夫阶段标注（老罗 2026-11-23 定：把当日三票判定固化成独立模块）。

来源：老罗提供的威科夫四阶段图（吸筹 → 上涨 → 派发 → 下跌，附 SOS/JOC/Spring/
抢购高潮/SOW 等关键事件）。把「位置 + 量价事件 + 均线方向」翻译成四阶段标签，
并给出每只票的**可证伪锚点**。

★★★ 定位（铁的纪律，§B0 禁自己加戏）★★★
本模块与 gates/cycle_stage.py 同级，是**位置标注层，不是闸**：
  ① 阶段标签只回答「现在大概在威科夫周期的哪个位置」，只做导航；
  ② **不产生买卖结论、不否决任何交易、不新增阈值到决策链**——
     开仓/否决永远只认现役口径：板块 D0 + 收盘站上 MA20 + 放量确认 + session_decide；
  ③ 本模块不修改、不被 rule123 / session_decide / 任何闸门 import，保持 isolatable；
  ④ 取数失败 / 样本不足 ⇒ unknown，不臆造阶段，不因标注误杀。

★★★ 重点用途：排雷（老罗 2026-11-23 定，实证回测支持）★★★
作为「重点参考」时，用法是**方向导航 + 排雷器，不是发令枪**：
  · 判「派发 / 下跌」⇒ 否决性参考：重点用来排雷，这类标的不参与；
  · 判「吸筹 / 上涨」⇒ 只作加分项，仍需现役闸门给扳机，不单独当买点
    （吸筹→上涨是慢过程，段首买入20日仅1%真转上涨段）。
  实证（5004票/39.3万评估点，src=data/screener.db 前复权，脚本 scratch/bt_wyckoff_long_2026-11-23.py）：
    派发做多胜率19.9%、持有20日均−8.95%（全样本基准33.8%/−2.51%）；
    判下跌后20日转上涨概率0%；派发/下跌作否决有数据支持。
    样本仅约340根滚动bar、未覆盖完整牛熊，胜率数字勿当常数。
  ⚑ 边界：这是**人工读报告时的参考原则**——模块本身不进决策链、不改 recommend/
    止损，也绝不把「派发=必卖/吸筹=必买」自动化（仍守上面①②③④）。

判定口径（描述性阈值，只用于贴标签，不具备交易否决权）：
  · 位置：250 日区间位置 pos250 <45% 为低位、>70% 为高位；
  · 方向：MA200/MA60 的 20 日斜率（%）；
  · 事件（近 60 日）：
      SOS  放量需求信号：chg≥5% 且量比≥1.6
      JOC  跳过小溪：chg≥4% 且量比≥1.6 且创近 20 日新高；
           另：chg≥7% 且量比≥2 但收盘站上已站住的区间高（见下）也标 JOC，不标 BC
      BC   抢购高潮：chg≥7% 且量比≥2.0，且不是「收盘越过区间高」的突破
      SOW  弱势信号：chg≤−4% 且量比≥1.4，或长上影≥4% 且量比≥1.5。
           高潮/突破当日的上影不另记 SOW（同一根不能既是高潮又是其后的转弱）
      Spring 终极震仓：盘中破近 20 日低，但收盘拉回并站回 20 日低之上（下影≥2%）
  · 需求信号有效性：SOS/JOC 之后若收盘跌破该日低点 ⇒ 需求失败，不再算有效需求
    （不触发吸筹，也不阻断下跌段）。
  · 派发的「转弱」必须发生在抢购高潮之后，且是没守住高点：
      高潮之前的旧 SOW 不算；SOW 之后又创出更高高点的 SOW 作废；
      连续阴线之后若已收复「高潮→阴线末」的高点，该段弱势同样作废；
      收盘仍在刚突破的区间高之上、且本就满足上涨段时，不因派发先判而盖过上涨；
      派发须「结构已坏」（2026-12-17）：上涨段成立且收盘仍在上行 MA20 之上时，
      高位 BC + 其后 SOW/低量反抽 只算主升中的回调，不判派发（ATEN 12/8 案）。
  · 顶部形态派发（无抢购高潮也能识别，解决磨顶/暴跌被误标上涨）：
      近 60 日内出现「派发柱」——发生在当日 pos250≥70 且高点接近该段最高价
      （≥该段高点×0.94）的：① 放量长上影（上影≥4%、量比≥1.8）；
      ② 看跌吞没（阴线实体包住前一阳线实体，允许 1% 缺口容差，跌幅≤−3.5%、量比≥1.5）。
      派发柱之后须有「缩量反抽失败」：反抽最高价回到派发柱收盘附近（≥97%），
      但从未放量收盘站上派发柱高点；最近的反抽柱量 < 派发柱量×0.95，
      且最新收盘仍低于派发柱高点。该形态命中即判派发（子状态写明柱型），
      证伪锚为派发柱高点：其后任一根收盘站上柱高 1% 以上，或放量(≥柱量)
      收盘站上柱高 ⇒ 派发形态失败。
      有效性上限：派发柱超过 40 根，或收盘已低于柱收盘 30% 以上，
      就不再挂「派发」，交由下跌段描述（避免把废墟里的票长期标成顶部）。
  · 上涨段限制：距 60 日高回撤超过 −30% 时，即便 MA60/MA200 斜率仍向上
    （长周期斜率滞后，如 8 月低点后的 60 日斜率），也不再贴「上涨」标签。
  · 周线台阶（2026-12-24）：日线聚合成周线后识别爆发上涨 / 上涨后整理 /
    整理后再突破 / 筑顶 / 急跌 / 急跌后整理 / 再破位。只作阶段细分标注，
    不改 stage 键，不改买卖或否决；下跌台阶只说明上涨趋势已结束或处于下跌，
    不是做空信号。次新股日线不足 MIN_BARS 时整段威科夫（含台阶）都不判。

CLI:
  python gates/wyckoff_stage.py 688981 603236 688018 [--json]
  python gates/wyckoff_stage.py 688018 --data snapshot.json [--json]
"""
from __future__ import annotations

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 阶段字典：key → (中文, 所属大段, 说明)
STAGES = {
    "accumulation": ("吸筹", "trough", "抛售后低位震荡，需求开始控制"),
    "markup":       ("上涨", "expansion", "趋势展开，回调属中继"),
    "distribution": ("派发", "peak", "高位抢购后转弱，反抽需放量证伪"),
    "markdown":     ("下跌", "contraction", "高位或破位后持续走弱"),
    "transition":   ("过渡", "transition", "结构不清晰，等方向选择"),
    "unknown":      ("未知", "unknown", "样本不足或取数失败"),
}
PHASE_CN = {
    "trough": "筑底区", "expansion": "上涨段", "peak": "顶部区",
    "contraction": "下跌段", "transition": "过渡区", "unknown": "未知",
}
MIN_BARS = 260          # 250 日区间 + 200 日均线至少要多一点历史
EVENT_LOOKBACK = 60     # 事件扫描窗口
RANGE_LOOKBACK = 20     # 与 JOC 同一窗口：近端交易区间
RANGE_HIGH_MIN_AGE = 3  # 区间高至少已存在 3 根；昨高是趋势新高，不是已站住的上沿
CLIMAX_CHG = 7.0        # 抢购高潮的涨幅线；前一日已到这条线时，本日不是区间突破
# 顶部形态派发（无 BC 的磨顶/看跌吞没）
TOP_POS_MIN = 70.0      # 派发柱当日必须处于 250 日区间高位
TOP_NEAR_RATIO = 0.94   # 派发柱高点 ≥ 该段最高价×0.94
UPPER_SHADOW_MIN = 4.0  # 放量长上影：上影/昨收 ≥4%
UPPER_SHADOW_VR = 1.8   # 放量长上影：量比 ≥1.8
ENGULF_DROP_MIN = 3.5   # 看跌吞没：跌幅 ≥3.5%
ENGULF_VR = 1.5         # 看跌吞没：量比 ≥1.5
ENGULF_GAP_TOL = 0.01   # 吞没允许 1% 缺口容差
REBOUND_NEAR = 0.97     # 反抽高点需回到派发柱收盘的 97% 以上
REBOUND_VOL_MAX = 0.95  # 反抽柱量 < 派发柱量×0.95 ⇒ 缩量
REBOUND_MAX_AGE = 20    # 反抽失败必须发生在派发柱后 20 日内（含当日）
PATTERN_MAX_AGE = 40    # 派发柱超过 40 根 ⇒ 交给下跌段，不再长期挂「派发」
PATTERN_MAX_DECLINE = -30.0  # 距派发柱收盘已跌超 -30% ⇒ 进入下跌段
MARKUP_MAX_DD = -30.0   # 距 60 日高回撤超过 -30% ⇒ 不得再贴「上涨」

DISCLAIMER = ("标注层：只描述位置与量价结构，不构成买卖结论；"
              "开仓/否决仍认现役闸门（板块D0 + 收盘站上MA20 + 放量确认 + session_decide）。"
              "重点用途=排雷：判派发/下跌⇒不参与（否决性参考）；判吸筹/上涨⇒仅加分、仍待闸门扳机。")


# ─────────────────────────── 基础工具 ───────────────────────────

def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _norm_code(code):
    """带交易所前缀的 A 股代码归一化（sh688981 → 688981），美股 ticker 原样。"""
    c = str(code).strip()
    return c[2:] if c[:2].lower() in ("sh", "sz", "bj") and c[2:].isdigit() else c


def _sma(cs, k, i):
    """cs[i] 为终点、含 k 根的简单均线；不足返回 None。"""
    if i + 1 < k:
        return None
    return sum(cs[i - k + 1:i + 1]) / k


def _slope(cs, k, lookback, end_idx):
    """均线斜率：end_idx 时点的 k 日均线 vs lookback 日前，变化百分比。"""
    a = _sma(cs, k, end_idx)
    b = _sma(cs, k, end_idx - lookback)
    return (a / b - 1) * 100 if a and b else None


def _r2(v, nd=2):
    v = _num(v)
    return round(v, nd) if v is not None else None


def _range(bars, k, cur):
    """近 k 根高低区间与当前所处百分位（基于 high/low 极值）。"""
    seg = bars[-k:]
    hi = max(b["h"] for b in seg)
    lo = min(b["l"] for b in seg)
    hid = [b["d"] for b in seg if b["h"] == hi][-1]
    lod = [b["d"] for b in seg if b["l"] == lo][-1]
    pos = (cur - lo) / (hi - lo) * 100 if hi > lo else None
    return {"hi": _r2(hi), "hid": hid, "lo": _r2(lo), "lod": lod,
            "pos_pct": _r2(pos, 1)}


def _bar_chg(bars, i):
    if i <= 0:
        return 0.0
    prev_c = bars[i - 1]["c"]
    if not prev_c:
        return 0.0
    return (bars[i]["c"] / prev_c - 1.0) * 100.0


def _prior_range(bars, end, lookback=RANGE_LOOKBACK):
    """end 不含当日。取近端最高价最后一次出现的位置，age = 距 end 的根数。"""
    start = max(0, end - lookback)
    seg = bars[start:end]
    if not seg:
        return None
    hi = max(b["h"] for b in seg)
    rel = max(i for i, b in enumerate(seg) if b["h"] == hi)
    idx = start + rel
    return {"hi": hi, "d": bars[idx]["d"], "age": end - idx}


def _range_breakout_info(bars, i):
    """收盘越过已站住的区间高，且前一日不是高潮阳 → 突破 / 跳过小溪，不是抢购高潮。

    昨高（age < 3）是上升趋势里每天都在刷新的高点，大阳越过它仍是高潮。
    前一日涨幅已经 ≥7% 时，本日是连续加速，仍算抢购高潮。
    """
    info = _prior_range(bars, i)
    if info is None:
        return None
    prev_climax = i >= 2 and _bar_chg(bars, i - 1) >= CLIMAX_CHG
    above = (bars[i]["c"] > info["hi"] and info["age"] >= RANGE_HIGH_MIN_AGE
             and not prev_climax)
    return {"hi": info["hi"], "d": info["d"], "age": info["age"], "above": above}


def _evt(kind, cn, bar, i, val, vr, **extra):
    row = {"type": kind, "cn": cn, "d": str(bar["d"])[5:], "date": str(bar["d"]),
           "idx": i, "val": _r2(val), "vr": _r2(vr)}
    row.update(extra)
    return row


def _mark_stale_sow(bars, events):
    """SOW 之后又创出该段高点之上的新高 → 这条弱势已被后面的价格否定。"""
    bcs = [e for e in events if e["type"] == "bc"]
    for e in events:
        if e["type"] != "sow":
            continue
        prior = [b for b in bcs if b["idx"] < e["idx"]]
        start = prior[-1]["idx"] if prior else max(0, e["idx"] - EVENT_LOOKBACK)
        peak = max(b["h"] for b in bars[start:e["idx"] + 1])
        e["stale"] = any(b["h"] > peak for b in bars[e["idx"] + 1:])


def _mark_failed_demand(bars, events):
    """需求信号（SOS/JOC）之后收盘跌破该日低点 → 需求失败，不再算有效需求。"""
    for e in events:
        if e["type"] not in ("sos", "joc"):
            continue
        low = e.get("low")
        if low is None:
            low = bars[e["idx"]]["l"]
            e["low"] = _r2(low)
        e["failed"] = any(b["c"] < low for b in bars[e["idx"] + 1:])


def _pos_at(bars, idx, k=250):
    """idx 时点的 k 日区间位置（收盘价口径，与 _range 一致）。"""
    seg = bars[max(0, idx - k + 1):idx + 1]
    if not seg:
        return None
    hi = max(b["h"] for b in seg)
    lo = min(b["l"] for b in seg)
    return (seg[-1]["c"] - lo) / (hi - lo) * 100 if hi > lo else None


def _distribution_pattern(bars, n):
    """高位派发柱 + 缩量反抽失败（不依赖抢购高潮 BC）。

    只贴标签，不产生交易信号。派发柱 = 当日 pos250≥70、高点接近该段最高价，
    且为放量长上影或看跌吞没；其后 20 日内反抽到柱收盘附近但量能不足、
    始终未放量收复柱高 ⇒ 形态成立。放量收盘站上柱高即证伪。
    """
    out = {"active": False, "kind": None, "supply_date": None,
           "supply_high": None, "supply_close": None, "supply_vr": None,
           "pos_at_supply": None, "rebound_date": None, "rebound_vr": None,
           "rebound_age": None}
    for i in range(max(1, n - EVENT_LOOKBACK), n):
        b, prev = bars[i], bars[i - 1]
        base_v = sum(x["v"] for x in bars[i - 20:i]) / 20 if i >= 20 else 0
        if not base_v or not prev["c"]:
            continue
        pos = _pos_at(bars, i)
        if pos is None or pos < TOP_POS_MIN:
            continue
        window_hi = max(x["h"] for x in bars[max(0, i - EVENT_LOOKBACK + 1):i + 1])
        if b["h"] < window_hi * TOP_NEAR_RATIO:
            continue
        vr = b["v"] / base_v
        chg = (b["c"] / prev["c"] - 1) * 100
        up_sh = (b["h"] - max(b["o"], b["c"])) / prev["c"] * 100
        kind = None
        if up_sh >= UPPER_SHADOW_MIN and vr >= UPPER_SHADOW_VR:
            kind = "放量长上影"
        elif (b["c"] < b["o"] and prev["c"] > prev["o"]
              and b["o"] >= prev["c"] * (1 - ENGULF_GAP_TOL)
              and b["c"] <= prev["o"] * (1 + ENGULF_GAP_TOL)
              and chg <= -ENGULF_DROP_MIN and vr >= ENGULF_VR):
            kind = "看跌吞没"
        if not kind:
            continue
        follow = bars[i + 1:]
        cand_window = follow[:REBOUND_MAX_AGE]
        if not cand_window:
            continue
        rel, cand = max(enumerate(cand_window), key=lambda t: t[1]["h"])
        if cand["h"] < b["c"] * REBOUND_NEAR or cand["c"] >= b["h"]:
            continue
        cand_vr = cand["v"] / b["v"] if b["v"] else None
        if cand_vr is None or cand_vr >= REBOUND_VOL_MAX:
            continue
        if any(x["c"] > b["h"] * 1.01 or (x["c"] > b["h"] and x["v"] >= b["v"])
               for x in follow):
            continue                      # 其后收盘站上柱高1%或放量收复 ⇒ 形态失效
        if bars[-1]["c"] >= b["h"]:
            continue                      # 最新已站上柱高 ⇒ 不能再说反抽失败
        if n - 1 - i > PATTERN_MAX_AGE:
            continue                      # 顶部已过去太久 ⇒ 交给下跌段
        if bars[-1]["c"] < b["c"] * (1 + PATTERN_MAX_DECLINE / 100):
            continue                      # 已深跌到柱收盘 30% 以下 ⇒ 不是顶部区
        return {"active": True, "kind": kind, "supply_date": str(b["d"]),
                "supply_high": _r2(b["h"]), "supply_close": _r2(b["c"]),
                "supply_vr": _r2(vr), "pos_at_supply": _r2(pos, 1),
                "rebound_date": str(cand["d"]), "rebound_vr": _r2(cand_vr),
                "rebound_age": n - 1 - (i + 1 + rel)}
    return out


# ─────────────────────────── 指标与事件 ───────────────────────────

def _events(bars, n):
    """近 EVENT_LOOKBACK 日关键量价事件（只贴标签，不产生交易信号）。"""
    out = []
    for i in range(max(1, n - EVENT_LOOKBACK), n):
        b, prev = bars[i], bars[i - 1]
        base_v = sum(x["v"] for x in bars[i - 20:i]) / 20 if i >= 20 else None
        if not base_v:
            continue
        vr = b["v"] / base_v
        chg = (b["c"] / prev["c"] - 1) * 100 if prev["c"] else 0.0
        up_sh = (b["h"] - max(b["o"], b["c"])) / prev["c"] * 100
        lo_sh = (min(b["o"], b["c"]) - b["l"]) / prev["c"] * 100
        hi20 = max(x["h"] for x in bars[max(0, i - 20):i])
        lo20 = min(x["l"] for x in bars[max(0, i - 20):i])
        br = _range_breakout_info(bars, i)

        climaxish = False
        if chg >= CLIMAX_CHG and vr >= 2.0 and br and br["above"]:
            out.append(_evt("joc", "跳过小溪", b, i, chg, vr, low=_r2(b["l"]),
                            range_break=True, range_hi=_r2(br["hi"])))
            climaxish = True
        elif chg >= CLIMAX_CHG and vr >= 2.0:
            out.append(_evt("bc", "抢购高潮", b, i, chg, vr, high=b["h"]))
            climaxish = True
        elif chg >= 4 and vr >= 1.6 and b["c"] > hi20:
            out.append(_evt("joc", "跳过小溪", b, i, chg, vr, low=_r2(b["l"])))
        elif chg >= 5 and vr >= 1.6:
            out.append(_evt("sos", "需求信号", b, i, chg, vr, low=_r2(b["l"])))
        if chg <= -4 and vr >= 1.4:
            out.append(_evt("sow", "弱势信号", b, i, chg, vr))
        elif up_sh >= 4 and vr >= 1.5 and not climaxish:
            # 高潮或突破当天的上影是这根 K 线自己的一部分，不是「其后」的转弱。
            out.append(_evt("sow", "上影放量", b, i, up_sh, vr))
        # Spring 的「拉回」必须是收盘站回被破的 20 日低点之上，而不是 c > l（恒真）。
        if b["l"] < lo20 and lo_sh >= 2 and b["c"] > lo20:
            out.append(_evt("spring", "终极震仓", b, i, lo_sh, vr))
    _mark_stale_sow(bars, out)
    _mark_failed_demand(bars, out)
    return out


def _down_streak(bars, lookback=10):
    """近 lookback 日内最长连续阴线（收阴，不等同跌幅）长度。"""
    return _streak_of(bars[-lookback:])


def _streak_of(seg):
    best = cur = 0
    for b in seg:
        if b["c"] < b["o"]:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def _streak_after(bars, bc_idx, lookback=10):
    """高潮那根之后、且落在近 lookback 根里的最长连续阴线及结束位置。"""
    start = max(bc_idx + 1, len(bars) - lookback)
    best = cur = 0
    best_end = None
    for j in range(start, len(bars)):
        if bars[j]["c"] < bars[j]["o"]:
            cur += 1
            if cur > best:
                best, best_end = cur, j
        else:
            cur = 0
    return best, best_end


def _climax_failure(bars, events, today_vr):
    """派发所需的转弱：只认最近一次抢购高潮之后、且没有被更后新高否定的证据。"""
    bcs = [e for e in events if e["type"] == "bc"]
    if not bcs:
        return {"active": False, "sow": False, "streak": 0, "low_volume": False}
    last = bcs[-1]
    sow = any(e["type"] == "sow" and e["idx"] > last["idx"] and not e.get("stale")
              for e in events)
    streak, streak_end = _streak_after(bars, last["idx"])
    if streak >= 4 and streak_end is not None:
        # 连续阴线之后若已收复「高潮 → 阴线末」这一段的高点，该段弱势被否定。
        peak = max(b["h"] for b in bars[last["idx"]:streak_end + 1])
        if any(b["h"] > peak for b in bars[streak_end + 1:]):
            streak = 0
    failed_hold = bars[-1]["c"] < last["high"]
    low_volume = (today_vr is not None and today_vr < 1.2
                  and last["idx"] < len(bars) - 1 and failed_hold)
    return {"active": bool(sow or streak >= 4 or low_volume),
            "sow": sow, "streak": streak, "low_volume": low_volume}


def metrics(bars):
    """从日线计算标注所需全部量化指标（纯函数，不联网、不写文件）。"""
    bars = [b for b in (bars or []) if b.get("d") is not None and all(
        _num(b.get(k)) is not None for k in ("o", "h", "l", "c", "v"))]
    bars = [{"d": str(b["d"]), "o": float(b["o"]), "h": float(b["h"]),
             "l": float(b["l"]), "c": float(b["c"]), "v": float(b["v"])} for b in bars]
    n = len(bars)
    if n < MIN_BARS:
        return {"ok": False, "reason": "样本不足 %d<%d" % (n, MIN_BARS), "bars": n}
    cs = [b["c"] for b in bars]
    vs = [b["v"] for b in bars]
    last, prev = bars[-1], bars[-2]
    cur = last["c"]
    ma = {k: _sma(cs, k, n - 1) for k in (5, 10, 20, 60, 200)}
    v5 = sum(vs[-5:]) / 5
    v20 = sum(vs[-20:]) / 20
    v60 = sum(vs[-60:]) / 60
    r60, r120, r250 = _range(bars, 60, cur), _range(bars, 120, cur), _range(bars, 250, cur)
    high60 = r60["hi"]
    dd = (cur / high60 - 1) * 100 if high60 else None
    today_vr = vs[-1] / (sum(vs[-21:-1]) / 20)
    up_sh = (last["h"] - max(last["o"], last["c"])) / prev["c"] * 100
    lo_sh = (min(last["o"], last["c"]) - last["l"]) / prev["c"] * 100
    events = _events(bars, n)
    br = _range_breakout_info(bars, n - 1)
    prior_range = None
    if br:
        prior_range = {"hi": _r2(br["hi"]), "d": br["d"], "age": br["age"],
                       "above": br["above"]}
    return {
        "ok": True, "bars": n, "as_of": last["d"], "close": _r2(cur),
        "ma": {str(k): _r2(v) for k, v in ma.items()},
        "vs_ma": {str(k): _r2((cur / v - 1) * 100) if v else None for k, v in ma.items()},
        "slope20": {"ma20_5d": _r2(_slope(cs, 20, 5, n - 1)),
                    "ma60_20d": _r2(_slope(cs, 60, 20, n - 1)),
                    "ma200_20d": _r2(_slope(cs, 200, 20, n - 1))},
        "range": {"r60": r60, "r120": r120, "r250": r250},
        "volume": {"v5_v20": _r2(v5 / v20), "v20_v60": _r2(v20 / v60),
                   "today_vr": _r2(today_vr)},
        "today": {"chg": _r2((cur / prev["c"] - 1) * 100),
                  "up_shadow": _r2(up_sh), "low_shadow": _r2(lo_sh)},
        "drawdown_from_high60": _r2(dd),
        "down_streak10": _down_streak(bars),
        "events": events,
        "prior_range": prior_range,
        "failure": _climax_failure(bars, events, _r2(today_vr)),
        "distribution_pattern": _distribution_pattern(bars, n),
    }


# ─────────────────────────── 阶段判定 ───────────────────────────

def _anchor(name, value, rule):
    return {"name": name, "value": value, "rule": rule}


def classify(m):
    """指标 → 阶段标签 + 证据链 + 证伪锚（纯函数，不联网）。"""
    if not m.get("ok"):
        return {"stage": "unknown", "sub": None, "phase": "unknown",
                "why": m.get("reason", "指标缺失"), "evidence": {}, "anchors": []}

    rng = m["range"]
    r60, r250 = rng["r60"], rng["r250"]
    pos = r250["pos_pct"]
    sl = m["slope20"]
    vm = m["vs_ma"]
    ev = m["events"]
    ev_type = {e["type"] for e in ev}
    today_vr = m["volume"]["today_vr"]
    dd = m["drawdown_from_high60"]
    n = m.get("bars")
    today_idx = (n - 1) if isinstance(n, int) and n > 0 else None
    # 深回撤时 MA60/MA200 的 20 日斜率可能仍是上涨惯性（如 8 月低点起算），
    # 不能据此把已跌去 30% 以上的票继续叫「上涨·中继回调」。
    deep_dd = dd is not None and dd <= MARKUP_MAX_DD
    markup_ok = (vm.get("200") is not None and vm["200"] > 0
                 and sl["ma60_20d"] is not None and sl["ma60_20d"] >= 5
                 and sl["ma200_20d"] is not None and sl["ma200_20d"] > 0
                 and not deep_dd)
    holding_break = bool((m.get("prior_range") or {}).get("above"))
    failure = m.get("failure") or {}
    weak = bool(failure.get("active"))

    # 有效需求：SOS/JOC 且其后没有收盘跌破该日低点；旧信号不算。
    demand = [e for e in ev if e.get("type") in ("sos", "joc") and not e.get("failed")]
    last_demand = None
    demand_age = None
    if demand:
        with_idx = [e for e in demand if e.get("idx") is not None]
        if with_idx:
            last_demand = max(with_idx, key=lambda e: e["idx"])
            if today_idx is not None:
                demand_age = today_idx - last_demand["idx"]
        else:  # 兼容精简事件（无 idx）的调用方
            last_demand = demand[-1]

    # ① 派发：长期高位 + 抢购高潮 + 高潮之后的转弱。高位是前提，避免把底部反弹误判派发。
    # 收盘仍站在刚突破的区间高之上、且上涨段条件已成立时，不因本分支先写而盖过上涨。
    # 2026-12-17 老罗拍板（ATEN 12/8 案）：派发还须「上涨结构已坏」。
    #   上涨段条件成立（站上 MA200、MA60/MA200 双上行、未深回撤）且收盘仍在上行的
    #   MA20 之上 ⇒ 高位「抢购高潮 + 其后 SOW/低量反抽」只是主升中的震荡回踩，
    #   不得判派发（否则 RANGE_HIGH_MIN_AGE 把趋势新高读成高潮，任何回踩都被锁成派发）。
    _ma20 = m["ma"].get("20")
    structure_held = bool(markup_ok and _ma20 and m["close"] > _ma20
                          and (sl.get("ma20_5d") or 0) > 0)
    if (pos is not None and pos >= 70 and "bc" in ev_type and weak
            and not (markup_ok and holding_break) and not structure_held):
        parts = []
        if failure.get("sow"):
            parts.append("放量转弱(SOW)")
        if (failure.get("streak") or 0) >= 4:
            parts.append("连续%d根阴线" % failure["streak"])
        if failure.get("low_volume"):
            parts.append("低量反抽")
        if not parts:
            parts.append("高潮后转弱")
        if failure.get("low_volume"):
            sub = "低量反抽"
        elif failure.get("sow"):
            sub = "放量转弱"
        else:
            sub = "连续阴线"
        why = ("250日区间高位 %.1f%% + 出现抢购高潮 + 其后%s；今日量比 %s ⇒ 派发区反抽"
               % (pos, "、".join(parts), today_vr))
        anchors = [
            _anchor("前高", r250["hi"], "放量(量比>1.5)站上 ⇒ 改判上涨中继二次测试"),
            _anchor("区间低", r250["lo"], "收盘跌破 ⇒ 进入下跌段"),
        ]
        return {"stage": "distribution", "sub": sub, "phase": "peak",
                "why": why, "evidence": {"pos250": pos, "bc": True, "today_vr": today_vr},
                "anchors": anchors}

    # ①b 顶部形态派发：无抢购高潮的磨顶/看跌吞没，靠「缩量反抽失败」确认。
    pat = m.get("distribution_pattern") or {}
    if pat.get("active"):
        kind = pat["kind"]
        sub = "%s后缩量反抽" % kind
        why = ("%s %s(量比%s)出现在250日高位%.0f%% + 其后反抽量仅%s倍柱量、"
               "未放量站上柱高%s ⇒ 派发区反抽失败"
               % (kind, pat["supply_date"], pat["supply_vr"], pat["pos_at_supply"],
                  pat["rebound_vr"], pat["supply_high"]))
        anchors = [
            _anchor("派发柱高", pat["supply_high"], "放量收盘站上 ⇒ 派发失败，改判上涨中继"),
            _anchor("60日低", r60["lo"], "收盘跌破 ⇒ 派发确认，进入下跌段"),
        ]
        return {"stage": "distribution", "sub": sub, "phase": "peak",
                "why": why, "evidence": dict(pat), "anchors": anchors}

    # ② 吸筹：长期低位 + 年线仍下行/走平 + 有效需求信号 + 当下处在回踩/测试状态
    # retest 由三个独立条件之一触发；文案须按实际触发原因如实说明，不能硬编码。
    # 当日自身是放量转弱（SOW，且非同日 Spring）时，不算建设性回踩。
    chg_down = (m["today"]["chg"] is not None and m["today"]["chg"] < 0)
    near_ma200 = (vm.get("200") is not None and abs(vm["200"]) <= 5)
    low_shadow_retest = (m["today"]["low_shadow"] is not None
                         and m["today"]["low_shadow"] >= 1.5)
    today_sow = any(e.get("type") == "sow" and e.get("idx") == today_idx for e in ev)
    today_spring = any(e.get("type") == "spring" and e.get("idx") == today_idx for e in ev)
    retest = ((chg_down or near_ma200 or low_shadow_retest)
              and not (today_sow and not today_spring))
    if (pos is not None and pos <= 45 and demand and not markup_ok
            and sl["ma200_20d"] is not None and sl["ma200_20d"] <= 0.5 and retest):
        if demand_age is None:
            sub = "JOC回踩"
        elif demand_age == 0:
            sub = "需求信号当日"
        elif demand_age <= 15:
            sub = "JOC回踩"
        else:
            sub = "底部震荡"
        _rt = []
        if chg_down:
            _rt.append("今日收跌%.2f%%回踩" % abs(m["today"]["chg"]))
        if near_ma200:
            _rt.append("贴近年线(乖离%+.1f%%)" % vm["200"])
        if low_shadow_retest:
            _rt.append("今日长下影%.2f%%探底" % m["today"]["low_shadow"])
        if demand_age == 0:
            tail = "吸筹区需求信号当日确认"
        elif demand_age is None or demand_age <= 15:
            tail = "吸筹区需求确认/回踩测试"
        else:
            tail = "吸筹区底部震荡（需求信号已 %d 日）" % demand_age
        slope_cn = "仍下行" if sl["ma200_20d"] <= 0 else "已走平/微升"
        why = ("250日区间低位 %.1f%% + 年线斜率 %+.2f%%%s + 出现有效%s放量 + %s ⇒ %s"
               % (pos, sl["ma200_20d"], slope_cn, "SOS/JOC", "、".join(_rt), tail))
        demand_low = last_demand.get("low") if last_demand else None
        if vm.get("200") is not None and vm["200"] > -5:
            a1 = _anchor("MA200", m["ma"]["200"], "收盘有效跌破 ⇒ 突破作废，退回吸筹区重数")
        elif demand_low is not None:
            a1 = _anchor("需求日低点", demand_low, "收盘跌破 ⇒ 需求失败，退回吸筹区重数")
        else:
            a1 = _anchor("MA200", m["ma"]["200"], "收盘有效跌破 ⇒ 突破作废，退回吸筹区重数")
        anchors = [a1, _anchor("区间高", r250["hi"], "放量突破且站稳 ⇒ 转上涨段")]
        return {"stage": "accumulation", "sub": sub, "phase": "trough",
                "why": why, "evidence": {"pos250": pos, "ma200_slope": sl["ma200_20d"],
                                         "sos": True}, "anchors": anchors}

    # ③ 上涨：站上年线 + 中期均线陡峭上行 + 年线上行（回调即中继，不改阶段）
    if markup_ok:
        sub = "中继回调" if (dd is not None and dd <= -8) else "趋势推进"
        why = ("站上MA200 %+.1f%% + MA60斜率%+.2f%%、MA200斜率%+.2f%%双上行"
               " + 距60日高 %.1f%% ⇒ 上涨段%s"
               % (vm["200"], sl["ma60_20d"], sl["ma200_20d"], dd or 0, sub))
        anchors = [_anchor("MA60", m["ma"]["60"], "有效跌破 ⇒ 上涨结构破坏，改判派发/过渡")]
        # 60 日高若就是今日上影，收盘不可能站上自己的最高价。突破的证伪锚是被越过的区间高。
        if holding_break and r60.get("hid") == m.get("as_of"):
            anchors.append(_anchor(
                "突破位", m["prior_range"]["hi"], "收盘跌破 ⇒ 突破失效"))
        else:
            anchors.append(_anchor("60日高", r60["hi"], "放量站上 ⇒ 回调结束"))
        return {"stage": "markup", "sub": sub, "phase": "expansion",
                "why": why, "evidence": {"vs_ma200": vm["200"], "ma60_slope": sl["ma60_20d"],
                                         "drawdown": dd}, "anchors": anchors}

    # ④ 下跌：低位 + 年线陡峭下行，且没有仍有效的需求信号
    if (pos is not None and pos <= 40 and sl["ma200_20d"] is not None
            and sl["ma200_20d"] <= -2 and not demand):
        return {"stage": "markdown", "sub": "持续走弱", "phase": "contraction",
                "why": "250日低位 %.1f%% + 年线斜率 %+.2f%%陡峭下行 + 无有效需求信号" % (pos, sl["ma200_20d"]),
                "evidence": {"pos250": pos, "ma200_slope": sl["ma200_20d"]},
                "anchors": [_anchor("MA20", m["ma"]["20"], "放量站上 ⇒ 转过渡/吸筹观察")]}

    dd_note = ("；距60日高回撤%.1f%%已超-30%%，不标上涨" % dd) if deep_dd else ""
    return {"stage": "transition", "sub": None, "phase": "transition",
            "why": ("无主导结构：pos250=%s%%，MA200斜率=%s%%，MA60斜率=%s%%，事件=%s%s"
                    % (pos, sl["ma200_20d"], sl["ma60_20d"],
                       ",".join(sorted(ev_type)) or "无", dd_note)),
            "evidence": {"pos250": pos, "ma200_slope": sl["ma200_20d"],
                         "ma60_slope": sl["ma60_20d"], "drawdown": dd}, "anchors": []}


def _staircase_of(bars, metrics_ok):
    """日线样本够才做周线台阶；不够与威科夫同样 unknown，不臆造。"""
    try:
        from gates.weekly_staircase import detect as _stair_detect
    except ImportError:  # noqa: BLE001
        from weekly_staircase import detect as _stair_detect
    if not metrics_ok:
        return _stair_detect([])
    return _stair_detect(bars)


def stage_of(bars, code=None, name=None):
    """对外主入口：日线 bars → 完整标注结果（纯函数，不联网）。"""
    m = metrics(bars)
    c = classify(m)
    stair = _staircase_of(bars, bool(m.get("ok")))
    try:
        from gates.weekly_staircase import refine_wyckoff_detail as _stair_detail
    except ImportError:  # noqa: BLE001
        from weekly_staircase import refine_wyckoff_detail as _stair_detail
    detail = _stair_detail(c["stage"], c["sub"], stair)
    return {
        "code": _norm_code(code) if code else None,
        "name": name or code or "",
        "as_of": m.get("as_of"),
        "stage": c["stage"],
        "stage_cn": STAGES[c["stage"]][0],
        "phase": c["phase"],
        "phase_cn": PHASE_CN[c["phase"]],
        "sub_stage": c["sub"],
        "stage_detail": detail,
        "staircase": stair,
        "stair_phase": stair.get("phase"),
        "stair_phase_cn": stair.get("phase_cn"),
        "why": c["why"],
        "metrics": m,
        "anchors": c["anchors"],
        "is_annotation_only": True,   # 显式声明：标注层，不是闸
        "disclaimer": DISCLAIMER,
    }


# ─────────────────────────── 取数与渲染 ───────────────────────────

def fetch_bars(code, n=640):
    """复用现役腾讯前复权取数链（quick_strength），失败返回 []。不自造第二套取数。"""
    try:
        from gates.quick_strength import fetch_stock_bars
    except ImportError:  # noqa: BLE001
        from quick_strength import fetch_stock_bars
    return fetch_stock_bars(_norm_code(code), n=n) or []


def bars_from_db(code, n=340, db_path=None):
    """本地 `data/screener.db` 前复权 OHLCV（**零联网**，全市场扫描用）。

    与 `fetch_bars` 的差异：只读本地库、不取流通股本、不做任何网络请求 ⇒
    「300~500 只票判威科夫」从几十分钟降到几秒。
    库内不足 MIN_BARS（260 根）返回 []，`stage_of` 会判 unknown（不猜）。
    """
    import os as _os
    import sqlite3 as _sq
    c = _norm_code(code)
    db = db_path or _os.path.join(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__))), "data", "screener.db")
    if not _os.path.isfile(db):
        return []
    try:
        con = _sq.connect(db)
        try:
            rows = con.execute(
                "select d,o,h,l,c,v from bars where code=? order by d", (c,)).fetchall()
        finally:
            con.close()
    except Exception:                           # noqa: BLE001
        return []
    if len(rows) < MIN_BARS:
        return []
    rows = rows[-max(n, MIN_BARS):]
    return [{"d": d, "o": o, "h": h, "l": l, "c": cl, "v": v}
            for d, o, h, l, cl, v in rows if cl and cl > 0]


def render(res):
    code = res.get("code") or ""
    name = res.get("name") or ""
    lines = [
        "【威科夫阶段标注】%s %s  截至 %s" % (name, code, res.get("as_of") or "—"),
        "阶段：%s（%s）%s" % (res["stage_cn"], res["phase_cn"],
                            " · " + res["sub_stage"] if res.get("sub_stage") else ""),
        "依据：" + res.get("why", ""),
    ]
    m = res.get("metrics") or {}
    if m.get("ok"):
        lines.append("位置：250日 %s%% / 120日 %s%% / 60日 %s%%；距60日高 %s%%"
                     % (m["range"]["r250"]["pos_pct"], m["range"]["r120"]["pos_pct"],
                        m["range"]["r60"]["pos_pct"], m["drawdown_from_high60"]))
        sl = m["slope20"]
        lines.append("方向：MA200斜率 %s%% / MA60斜率 %s%%；现价距MA200 %s%%"
                     % (sl["ma200_20d"], sl["ma60_20d"], m["vs_ma"]["200"]))
        lines.append("量价：今日量比 %s，下影 %s%%；近60日事件 %s"
                     % (m["volume"]["today_vr"], m["today"]["low_shadow"],
                        ",".join(e["cn"] + "@" + e["d"] for e in m["events"][-6:]) or "无"))
    try:
        from gates.weekly_staircase import summary_line as _stair_line
    except ImportError:  # noqa: BLE001
        from weekly_staircase import summary_line as _stair_line
    stair = res.get("staircase")
    if stair:
        extra = ""
        if res.get("stage_detail"):
            extra = " · 细分 %s" % res["stage_detail"]
        lines.append(_stair_line(stair) + extra)
        if stair.get("note"):
            lines.append("台阶说明：" + stair["note"])
        lines.append("⚑ 周线台阶只作阶段细分，不改买卖结论，下跌台阶不是做空信号。")
    if res.get("anchors"):
        lines.append("证伪锚：")
        for a in res["anchors"]:
            lines.append("  · %s=%s ⇒ %s" % (a["name"], a["value"], a["rule"]))
    lines.append("⚑ " + DISCLAIMER)
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="威科夫阶段标注（位置画像，不产生买卖结论）")
    ap.add_argument("codes", nargs="*", help="6位A股代码或美股ticker（可多个）")
    ap.add_argument("--name", help="显示名（仅单标的）")
    ap.add_argument("--data", help="本地快照 JSON（含 bars；多标的用 {code: {name,bars}}）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args(argv)

    if not a.codes:
        ap.error("至少传一个代码")

    results = {}
    if a.data:
        d = json.load(open(a.data, encoding="utf-8"))
        if "bars" in d:
            results[a.codes[0]] = {"name": a.name, "bars": d["bars"]}
        else:
            results = d
    for code in a.codes:
        if code in results:
            continue
        bars = fetch_bars(code)
        if not bars:
            print("[%s] 取数失败 → 阶段判 unknown（不臆造）" % code, file=sys.stderr)
        results[code] = {"name": a.name if len(a.codes) == 1 else None, "bars": bars}

    out = {}
    for code, item in results.items():
        out[code] = stage_of(item.get("bars") or [], code=code, name=item.get("name"))
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for i, (code, res) in enumerate(out.items()):
            if i:
                print()
            print(render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
