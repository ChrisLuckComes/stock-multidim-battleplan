# -*- coding: utf-8 -*-
"""battle_analyze.py — 一键分析（A 股单票）

把过去"临时脚本 + 手工计算"的 5 件事合并成一条命令：

    python battle_analyze.py 601208 --peers 600183,300476,603078 --out analysis.json

依次完成：
  1. 取日线（bars_source 三级链路：本地快照 → 进程内记忆 → 磁盘缓存 → 网络）；
  2. 跑 rule123 结构判定（evaluate）→ plan；
  3. 跑 probe_intraday.probe → 量价研判 / 预案单 / 盘中通道（原样返回，不解析文本）；
  4. 补算引擎不输出的量：均线族与方向、贴线真伪（±1/±2/±3% 命中）、ATR、
     关键结构位、上方枢轴阶梯、区间涨幅、多周期分位、止损锚候选；
  5. **全档赔率枚举**（买入 × 结构锚，剔除 risk < 0.25×ATR 的纸面档）；
  6. 当日 5 分钟分时复盘；
  7. 同行轻量对照（阶段涨幅 / 距年内高 / 距 MA20 / ATR%，全部由日线自算，
     **不读行情接口的「区间涨幅」字段** —— 见 output-pitfalls 对锐捷 301165 的记录）。

产物 `analysis.json` 是 `report_render.py` 的唯一输入。报告里的表格全部由它渲染，
LLM 只需要另外写一份很小的 `notes.json`（判断与叙述）。

⚠ 本脚本只输出数据，不做任何买卖决策，也不联网检索公告/新闻（扫雷与六维研究
   仍由 Agent 检索一手来源后写进 notes.json）。
"""

import argparse
import concurrent.futures as cf
import contextlib
import datetime as dt
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import account_config as _AC            # noqa: E402
import rule123 as R                     # noqa: E402
import probe_intraday as P              # noqa: E402
import bars_source as BS                # noqa: E402
import fetch_market as FM               # noqa: E402
import top_judgment as TS_TOP             # noqa: E402  顶部形态判断（几何形态版）
import confluence as CF                 # noqa: E402  叠加概率七层计数（只汇总，不否决）

VERSION = "1.0"

# 全档赔率枚举的门槛
MIN_RISK_ATR = 0.25          # 风险低于 0.25×ATR 的组合 = 纸面赔率，剔除
# ★ 2026-10-18 老罗拍板 A 方案：流星砸坑专用推荐档的赔率门槛。
#   沿用全局「R≥1.5 才做」的执行铁律（与 RR_GATE / us_session_decide 同一把尺）。
from rr_core import MIN_RR, MIN_RR as METEOR_RR_GATE  # noqa: E402  ★ 全修① 单一真源
BIG_YANG_BODY_ATR = 0.80     # 大阳判定：实体 ≥ 0.8×ATR
TIE_LINE_LOOK = 8            # 贴线命中统计回看根数（output-pitfalls #21：±1% ≥2/8）
PEER_WORKERS = 12            # 同行日线是网络 I/O；与 scan_all/enum.py 同上限，口径不变


# ────────────────────────────── 小工具 ──────────────────────────────

def _f(v, nd=2):
    """安全四舍五入；None 原样返回。"""
    if v is None:
        return None
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def _pct(a, b, nd=2):
    """(a/b - 1) × 100"""
    if not a or not b:
        return None
    return round((a / b - 1) * 100, nd)


def _ma(closes, n):
    return R.sma(closes, n)


def _dir_of(series):
    """均线方向：拿末值与 5 根前比。返回 +1 / -1 / 0。"""
    if len(series) < 6:
        return 0
    d = series[-1] - series[-6]
    if d > 1e-9:
        return 1
    if d < -1e-9:
        return -1
    return 0


def _cmp_series(bars, kind, n):
    """逐根均线序列，用于判方向。"""
    closes = [b["c"] for b in bars]
    if kind == "sma":
        return [R.sma_at(closes, n, i) for i in range(len(bars))]
    if kind == "ema":
        return R.ema_series(closes, n)
    raise ValueError(kind)


def tie_line_hits(bars, level, k):
    """近 TIE_LINE_LOOK 根里，最低价或收盘价落在 level 的 ±k 内的根数。

    真贴线判据（output-pitfalls #21）：±1% 命中 ≥2/8 且均线方向不为负。
    """
    if not level:
        return 0
    seg = bars[-TIE_LINE_LOOK:]
    return sum(1 for b in seg
               if abs(b["l"] / level - 1) <= k or abs(b["c"] / level - 1) <= k)


def pivots_ladder(bars, atr_v, last_c, w=3, keep=6):
    """上方枢轴阶梯（由近及远、按价格升序）。

    排序陷阱（见 pool-sync-and-feature-port §7.2）：先按时间倒序取最近 keep 个，
    **再按价格升序**排 —— 直接用 min(h) 会拿到紧贴现价的薄枢轴、算出负赔率。
    """
    try:
        Hs, Ls = R.pivots(bars, w)
    except Exception:
        return [], []
    ups = sorted([(i, h) for i, h in Hs if h > last_c], key=lambda x: -x[0])[:keep]
    ups = sorted(ups, key=lambda x: x[1])
    downs = sorted([(i, l) for i, l in Ls if l < last_c], key=lambda x: -x[0])[:keep]
    downs = sorted(downs, key=lambda x: -x[1])
    def pack(rows):
        out = []
        for i, px in rows:
            out.append({
                "date": bars[i]["d"], "price": _f(px, 2),
                "dist_pct": _pct(px, last_c),
                "dist_atr": _f(abs(px - last_c) / atr_v, 2) if atr_v else None,
            })
        return out
    return pack(ups), pack(downs)


def structural_levels(bars):
    """近 N 根的高低点（多周期）。"""
    out = {}
    for lb in (10, 20, 60, 250):
        seg = bars[-lb:] if len(bars) >= lb else bars
        hi = max(seg, key=lambda b: b["h"])
        lo = min(seg, key=lambda b: b["l"])
        out[str(lb)] = {
            "hi": _f(hi["h"]), "hi_date": hi["d"],
            "lo": _f(lo["l"]), "lo_date": lo["d"],
            "bars_used": len(seg),
        }
    return out


def range_change(bars):
    """区间涨幅（日线自算，不用行情接口字段）。"""
    c = bars[-1]["c"]
    out = {}
    for n in (3, 5, 10, 20, 60, 120, 250):
        if len(bars) > n:
            base = bars[-1 - n]["c"]
            out["%dd" % n] = _pct(c, base)
    return out


def percentile(bars, last_c):
    """多周期位置分位（%）。>68 触发用户的高位追入自查线。"""
    out = {}
    for lb in (60, 120, 250):
        seg = bars[-lb:] if len(bars) >= lb else bars
        hi = max(b["h"] for b in seg)
        lo = min(b["l"] for b in seg)
        if hi > lo:
            out[str(lb)] = {
                "pct": _f((last_c - lo) / (hi - lo) * 100, 1),
                "gap_hi_pct": _pct(hi, last_c),
                "lo": _f(lo), "hi": _f(hi),
            }
    return out


# ────────────────────────── 止损锚候选 ──────────────────────────

def stop_anchor_candidates(bars, plan, atr_v):
    """结构止损锚候选（只放真实结构位，不放硬止损那种噪声带锚）。

    ★ 2026-09-23 对齐 T0 口径（东微半导 688261 案例，用户定「修」）：
      T0 的 K 线锚是「**最近的突破均线的日K**」（`find_ma_reclaim_bar`），
      当 `kanchor_back ≥ 1` 时它**不是最后一根**，于是锚表与引擎计划会各说一套：
        ① 最后一根在**执行语义**上 = 「**触发日前一根 K**」（触发日 = D1，
           前一根 = D0 = bars[-1]）⇒ 有 kanchor_back 时按此命名，与 rule123 第 6 条
           止损锚候选同名，报表和计划才读得通；
        ② 补入**突破日**的实体中点 / 低点 —— 它们本来就在引擎 `stop_basis` 的
           候选集里，却从未出现在锚表 ⇒ 同屏两套口径（东微：计划锚在 09-17，
           锚表只给 MA5 75.68 / 基准日 78.27）。
      `kanchor_back == 0` 时行为**逐字不变**（那时最后一根就是突破日）。
    """
    z = plan.get("buy_zone") or {}
    t0 = plan.get("ma_reclaim") or {}
    kb_back = t0.get("kanchor_back") or 0
    c0 = bars[-1]["c"]
    last = bars[-1]
    prev = bars[-2] if len(bars) > 1 else last
    cands = []

    def add(name, price, note=""):
        if price is None:
            return
        cands.append({"name": name, "price": _f(price, 2),
                      "dist_pct": _pct(price, c0), "note": note})

    add("引擎结构止损", z.get("struct_stop"), z.get("struct_anchor") or "")
    if kb_back:
        add("突破日实体中点", t0.get("kanchor_mid"),
            "K线锚 %s" % (t0.get("kanchor_date") or ""))
        add("突破日低点", t0.get("kanchor_low"),
            "K线锚 %s" % (t0.get("kanchor_date") or ""))
    closes = [b["c"] for b in bars]
    add("EMA10", R.ema(closes, 10), "回踩锚候选")
    add("MA5", R.sma(closes, 5), "")
    add("MA20", R.sma(closes, 20), "")
    add("基准日实体中点", (last["o"] + last["c"]) / 2, "断头铡刀位")
    add("触发日前一根K低点" if kb_back else "基准日最低", last["l"],
        "T0 突破前最后支撑" if kb_back else "")
    add("前一日最低", prev["l"], "")
    # 最近一根大阳（实体 ≥ 0.8×ATR）
    for i in range(len(bars) - 1, max(0, len(bars) - 25), -1):
        b = bars[i]
        if b["c"] > b["o"] and (b["c"] - b["o"]) >= BIG_YANG_BODY_ATR * atr_v:
            add("最近大阳实体中点", (b["o"] + b["c"]) / 2, "%s 大阳" % b["d"][5:])
            add("最近大阳最低", b["l"], "%s 大阳" % b["d"][5:])
            break
    add("近 10 根最低", min(b["l"] for b in bars[-10:]), "")
    add("近 20 根最低", min(b["l"] for b in bars[-20:]), "")
    # 去重（同价只留先出现的、名字更结构化的那个）
    seen, uniq = set(), []
    for x in cands:
        if x["price"] is None:
            continue
        key = x["price"]
        if key in seen:
            continue
        seen.add(key)
        uniq.append(x)
    return uniq


# ────────────────────────── 入场候选 ──────────────────────────

def rolling_sma_last(bars, n):
    """下一日平收近似滚动 MA：把最后一根 close 当作「下一日」close 再滚一次。

    ★ 2026-10-11 对齐用户铁律①（实时均线口径）：静态快照 MA 会因新大阳进入窗口而
    低估，导致低吸档算出「破位价」。例：301449 快照 MA5=41.39 < struct_stop 41.71
    （破位），但实盘滚动后 MA5≈42.83 反而是结构未破的可买位。用滚动值生成低吸档，
    避免把「结构已坏」的价误当成可低吸位（接飞刀）。
    注意：这只是「下一日若平收」的近似，真正实盘均线以当日收盘后为准；
    它解决的是「周末跑引擎时快照过低」的口径偏差，而非预测次日走势。
    """
    if not bars or len(bars) < n:
        return None
    closes = [b["c"] for b in bars[-(n - 1):]] + [bars[-1]["c"]]
    return sum(closes) / len(closes)


def intraday_action_from_probe(probe_out):
    """提取盘中通道的**可执行先手仓**（2026-10-16 老罗口径：盘中决策要真能用）。

    盘中决策分两层：昨收预案单 + 盘中通道（量能突变 / 关键位突破 / 回踩确认）。
    只取一笔，顺序固定：量能突变，其次关键位突破，最后回踩。不叠加仓位。
    旧交付层只读预案层 —— 预案一 wait，首屏就演「结论：不做」，盘中通道放行的
    先手仓被整层埋掉（利元亨 688499 2026-10-16 11:00 踏空正因：③振幅按 ATR
    已放行，信号却到不了读者）。本函数把可执行动作提出来，与预案**并列不覆盖**。

    返回 (action|None, 来源行|None)。资金不够的通道不出 action
    （probe 侧 allow 已置 False，见 probe_intraday 量能突变/突破通道）。
    """
    po = probe_out or {}
    for key, label in (("intraday", "盘中量能突变"),
                       ("ash_break", "关键位突破"),
                       ("ash_pullback", "回踩确认")):
        act = (po.get(key) or {}).get("action")
        if act:
            src = ("%s先手仓：挂 %.2f / 止损 %.2f / %s 股 / 估算最大亏 %s 元"
                   "（占账户 %s%%；T+1 跳空实际亏损只大不小）"
                   % (label, act.get("entry") or 0, act.get("stop") or 0,
                      act.get("qty"), "%d" % (act.get("est_loss") or 0),
                      act.get("pct_account")))
            return act, src
    return None, None


def entry_candidates(bars, plan, probe_out, atr_v, odds_from_probe=None):
    """入场候选：上方（突破跟单类）/ 现价 / 下方（低吸类）。

    ★ 2026-10-11 结构完整性闸门（用户定）：低吸（below）档的买点必须 > 结构破位线
    struct_stop，否则结构/趋势/突破已破坏 = 接飞刀，不生成该档。这直接砍掉「近 10/20
    根低点」「贴着/跌破结构止损的买区下沿」这类纸面高赔率、实盘不可达的接飞刀档。
    下方均线档改用 rolling_sma_last（实时均线近似），让低吸档位落在结构未破区。
    """
    z = plan.get("buy_zone") or {}
    c0 = bars[-1]["c"]
    last = bars[-1]
    struct_floor = z.get("struct_stop")  # 结构破位线：低吸不得跌破
    cands = []

    def add(name, price, kind, note=""):
        if price is None:
            return
        p = _f(price, 2)
        # 规则 21：向上/向下以相对现价为准；标签不得与价位矛盾
        # （例：大阳后「引擎挂单价」仍标 above，但价已落在现价下方）
        if kind in ("above", "below"):
            if p > c0:
                kind = "above"
            elif p < c0:
                kind = "below"
            else:
                kind = "now"
        # ★ 结构完整性闸门：低吸档跌破结构破位线 = 接飞刀，剔除
        if kind == "below" and struct_floor is not None and p <= struct_floor:
            return
        cands.append({"name": name, "price": p, "kind": kind,
                      "dist_pct": _pct(price, c0),
                      "dist_need": _pct(price, c0), "note": note})

    # 上方（意图）；实际 kind 由 add() 按相对现价改写
    hi10 = max(b["h"] for b in bars[-10:])
    add("近 10 根高点（突破跟单）", hi10, "above", "突破确认价")
    add("买区上沿", z.get("primary_hi"), "above", "引擎买区上沿")
    po = probe_out.get("pre_order") or {}
    if po.get("limit") and po.get("limit") != z.get("primary_hi"):
        add("引擎挂单价", po["limit"], "above", "probe 预案单挂价")
    # 现价
    add("基准日收盘（现价）", c0, "now", "市价追")
    # 下方（低吸类）—— 必须 > struct_floor（结构未破）；均线用滚动值
    vw = z.get("vwap5")
    if vw:
        add("5日", vw, "below", "近5日典型价，不是当日分时均价")
    ma5r = rolling_sma_last(bars, 5)
    if ma5r is not None:
        add("MA5(滚动)", ma5r, "below", "低吸首选·实时均线(下一日平收近似)")
    ma10r = rolling_sma_last(bars, 10)
    if ma10r is not None:
        add("MA10(滚动)", ma10r, "below", "低吸·实时均线")
    ma20r = rolling_sma_last(bars, 20)
    if ma20r is not None:
        add("MA20(滚动)", ma20r, "below", "趋势线·实时均线")
    # 回踩深一档（结构止损上方 0.5×ATR，结构仍完整）
    # ★ 2026-10-27 修（老罗质疑回踩档畸变 10.04/7.85）：小 ATR 票上「结构止损+0.5×ATR」
    #   会落在买区下沿之下、紧贴止损，属纸面高赔率、实盘不可达（与 299-302 注释要砍的
    #   「贴着结构止损的买区下沿」同类）。加买区下界闸门：该档必须 ≥ 买区下沿 primary_lo
    #   才生成；出买区下沿即视为畸变剔除。趋势线/均线深档（如乐鑫 MA20 133.42<primary_lo）
    #   是真实支撑、不在此列，不受影响。primary_lo 缺失时退化为原行为（不拦）。
    _deep = (struct_floor or 0) + 0.5 * atr_v if struct_floor else None
    _zone_lo = z.get("primary_lo")
    if _deep is not None and (_zone_lo is None or _deep >= _zone_lo):
        add("结构止损上方 0.5×ATR", _deep, "below", "回踩深一档")
    # ★ 深度 review P0 修（2026-11-05）：追价授权进 odds/推荐池（之前只告警、不进表）。
    #   向上突破跟单档（entry > 现价；A 股无 buy-stop、不可隔夜预挂，须盯盘手动打）
    #   必须与向下回踩档**并列给价**，否则主推档 0% 向上 = 系统性踏空（回测实证）。
    #   「仅次日」时效：issued 必须等于基准日，过期授权不得再挂（避免越权半仓）。
    _ch = (z or {}).get("next_day_chase") or {}
    if _ch.get("limit") and bars and _ch.get("issued") == bars[-1]["d"]:
        add("追价授权（次日突破跟单）", _ch["limit"], "above",
            "突破跟单·需盯盘手动打·不可隔夜预挂")
    # 去重
    seen, uniq = set(), []
    for x in cands:
        if x["price"] is None:
            continue
        if x["price"] in seen:
            continue
        seen.add(x["price"])
        uniq.append(x)
    uniq.sort(key=lambda x: -x["price"])
    return uniq


def _next_wall(wall_list, above):
    """T2 取目标上方的下一档墙，不拿整段最高价当第二目标。"""
    if not wall_list or above is None:
        return None
    for px in wall_list:
        if px > float(above) + 1e-9:
            return px
    return None


def odds_matrix(entries, anchors, atr_v, t1, t2, last_c, walls=None,
                engine_t1=None):
    """全档赔率枚举。返回按 R→t1 降序的列表（已剔除纸面档）。

    R = (目标 − 买入) ÷ (买入 − 止损)。
    结构性约束：止损必须 < 买入；风险 ≥ MIN_RISK_ATR×ATR。

    ★★ 2026-10-20 修（老罗质疑「R 锚定平台上沿」— 方案 A）：目标 **按每一档买价
    独立求**，不再全票共用一个 t1 / 远端墙。
      旧口径三重失真（301119 实测：现价 34.31、当日 +20% 涨停创新高）：
        ① 海阔天空本应「不设目标」，却被 `_t1 = t1 or t2` 回落成近 20/60 根高点
           wall_far=34.40 ≈ 现价 —— 凭空造了个最悲观的假目标，违背让利润奔跑；
        ② 全票共用 t1 ⇒ 买价越贴上沿 R 越小，在 34.31 买入 R=(34.40−34.31)/risk ≈ 0；
        ③ 薄止损撑出虚高 R（风险 0.67 档 R=3.42 vs 风险 3.42 档 R=0.83）。
      新口径：目标 = **该买价 + 0.5×ATR 之上最近的一道墙**（walls = 上枢轴阶梯
        ∪ 近端墙 ∪ ATH ∪ 引擎 t1/t2）；上方无墙 ⇒ 如实标「海阔天空·不设目标」、
        r1 = None（不编造目标价）。
    """
    # walls=None ⇒ 旧口径（全票共用 t1/t2），保证 tests/report/test_battle_report.py
    # 等既有用例的向后兼容；主流程显式传入阶梯 ⇒ 走「每档买价独立求目标」新口径。
    # ★ 深度 review P0-B 修（2026-11-05）：空 walls 与 walls=None 必须同结论。
    #   改前 walls=[] 走「新口径」但没有任何墙 ⇒ tgt1=None 标「海阔天空」；
    #   walls=None 走「旧口径」用 t1/t2 给出目标 —— 同一份输入两种相反结论。
    #   「没给墙」是数据缺失，应退回旧口径，而不是宣称「上方无阻力」。
    _et1 = float(engine_t1) if engine_t1 is not None else None   # 判定提到分支外
    wall_list = (sorted({float(p) for p in walls if p})
                 if walls is not None and len(walls) > 0 else None)
    rows = []
    for e in entries:
        buy = e["price"]
        for a in anchors:
            stp = a["price"]
            if stp is None or buy is None or stp >= buy:
                continue
            risk = buy - stp
            if atr_v and risk < MIN_RISK_ATR * atr_v:
                continue
            # ★ 2026-09-27 修（老罗质疑「推荐 57.77 为何变 57.60」定位到的 bug）：
            #   原写法 t1 缺失时 r1 恒为 None ⇒ 下面排序 key 的第一项全部相等，
            #   排序退化成第二项 `-(risk_atr)` = **risk_atr 降序 = 止损最宽优先**，
            #   推荐档因此反向选中「近 10 根最低」这类远锚（688581 实测 stop 50.2 =
            #   4.06×ATR，200 股风险 1514 元 = 超预算 2 倍；而执行口径 56.69 仅 186 元）。
            #   修法：t1 算不出时回落到 t2（远端墙），让 R 有值、排序回到「赔率优先」。
            #   回落时标记 r1_basis，报告端可据此说明「R 用的是远端墙而非 t1」。
            # ★ 2026-10-20 方案 A 覆盖：目标改按「本档买价 + 0.5×ATR 之上最近的墙」求。
            #   `need` = 目标至少要高出买价 0.5×ATR，否则这笔单不值得做（覆盖摩擦+噪声）。
            # ★ 深度 review P0-B 修（2026-11-05）：engine_t1 是**全票同一把尺**
            #   （引擎已用 last_c 过 POKE_ATR + RR_GATE）。改前只在「新口径」分支里
            #   认它、且还要求满足逐档 need = 买价+0.5ATR ⇒ 追高档（买价贴 t1）
            #   会把引擎已认可的目标丢掉，回落到近墙/None，R 凭空消失 ⇒ 判不买。
            #   现在判定提到分支外：只要 t1 高于本档买价（能给出正 R），一律优先采用。
            # ★ 深度 review P1 修（2026-11-05）：engine_t1 也要满足 buy+0.5ATR 下界，
            #   否则贴脸 t1（买价≈t1）会被认作有效目标、算出 R≈0 的档 ⇒ 判不买。
            #   改前只在「新口径」分支认它且绕开 need=buy+0.5ATR ⇒ 追高档 R 凭空消失。
            if _et1 is not None and atr_v and _et1 >= buy + 0.5 * atr_v:
                tgt1 = _et1
                tgt2 = _next_wall(wall_list, tgt1) if wall_list else t2
                basis1 = "引擎targets.t1（已过RR闸）"
            elif wall_list is None:                     # 旧口径（兼容既有测试 / 无墙数据）
                tgt1 = t1 if t1 else t2
                tgt2 = t2
                basis1 = ("t1" if t1 else
                          ("t2·远端墙（t1 缺失回落）" if t2 else None))
            else:                                       # 新口径：按本档买价求墙
                need = buy + 0.5 * atr_v if atr_v else buy
                tgt1 = next((p for p in wall_list if p >= need), None)
                tgt2 = _next_wall(wall_list, tgt1)
                if tgt1 is None:
                    basis1 = "海阔天空·不设目标"
                elif t1 and abs(tgt1 - t1) < max(0.01, atr_v * 0.05):
                    basis1 = "t1"
                else:
                    basis1 = "近墙@%.2f（买价+0.5ATR之上）" % tgt1
            if tgt2 is not None and tgt1 is not None and tgt2 <= tgt1:
                tgt2 = None
            r1 = round((tgt1 - buy) / risk, 2) if tgt1 else None
            r2 = round((tgt2 - buy) / risk, 2) if tgt2 else None
            rows.append({
                "entry_name": e["name"], "entry": buy, "entry_kind": e["kind"],
                "need_pct": e["dist_pct"],
                "stop_name": a["name"], "stop": stp,
                "risk": _f(risk, 2), "risk_atr": _f(risk / atr_v, 2) if atr_v else None,
                "risk_pct": _f(risk / buy * 100, 2),
                "r1": r1, "r2": r2,
                "r1_basis": basis1,
                "t1_used": _f(tgt1, 2) if tgt1 else None,   # 本档实际采用的目标价
                "t2_used": _f(tgt2, 2) if tgt2 else None,
                "open_sky": tgt1 is None,                    # 上方无墙＝海阔天空
                # 可预挂 = 买点在现价下方（A 股限价单可隔夜挂）
                "prehang": buy <= last_c,
            })
    rows.sort(key=lambda x: (-(x["r1"] if x["r1"] is not None else -999),
                             -(x["risk_atr"] or 0)))
    return rows


# ────────────────────────── 分时复盘 ──────────────────────────

def intraday_review(mins, bars, atr_v):
    """当日 5 分钟复盘：开高低收、收盘位置、分钟涨跌量比、分时段量能。"""
    if not mins:
        return None
    day = mins[-1]["d"][:10]
    seg = [b for b in mins if b["d"][:10] == day]
    if len(seg) < 3:
        return None
    o, h, l, c = seg[0]["o"], max(b["h"] for b in seg), min(b["l"] for b in seg), seg[-1]["c"]
    hi_bar = max(seg, key=lambda b: b["h"])
    lo_bar = min(seg, key=lambda b: b["l"])
    # 上涨/下跌根按「相对前一根收盘」判定（分钟级标准口径；用 c>=o 会把低开高走的
    # 空头回补根算成上涨根，涨跌量比随之偏高）
    up_v, dn_v = [], []
    prev_ref = seg[0]["o"]
    for b in seg[1:]:
        (up_v if b["c"] >= prev_ref else dn_v).append(b["v"])
        prev_ref = b["c"]
    up_avg = sum(up_v) / len(up_v) if up_v else 0
    dn_avg = sum(dn_v) / len(dn_v) if dn_v else 0
    # 分时段量能（按 30 分钟桶）
    buckets = {}
    for b in seg:
        hhmm = b["d"][11:16]
        try:
            hh, mm = int(hhmm[:2]), int(hhmm[3:5])
        except ValueError:
            continue
        key = "%02d:%02d-%02d:%02d" % (hh, (mm // 30) * 30, hh, (mm // 30) * 30 + 30)
        buckets[key] = buckets.get(key, 0.0) + b["v"]
    tot = sum(buckets.values()) or 1.0
    tail = sum(v for k, v in buckets.items() if k >= "14:30")
    prev_c = bars[-2]["c"] if len(bars) > 1 else None
    return {
        "date": day,
        "bars": len(seg),
        "open": _f(o), "high": _f(h), "low": _f(l), "close": _f(c),
        "high_at": hi_bar["d"][11:16], "low_at": lo_bar["d"][11:16],
        "chg_pct": _pct(c, prev_c),
        "open_pct": _pct(o, prev_c),
        "high_pct": _pct(h, prev_c),
        "low_pct": _pct(l, prev_c),
        "amp_pct": _f((h - l) / prev_c * 100) if prev_c else None,
        "body": _f(c - o),
        "upper_shadow": _f(h - max(o, c)),
        "lower_shadow": _f(min(o, c) - l),
        "close_pos": _f((c - l) / (h - l), 2) if h > l else None,
        "up_dn_vol_ratio": _f(up_avg / dn_avg, 2) if dn_avg else None,
        "up_avg_vol": _f(up_avg, 0), "dn_avg_vol": _f(dn_avg, 0),
        "tail30_pct": _f(tail / tot * 100, 1),
        "buckets": {k: _f(v, 0) for k, v in sorted(buckets.items())},
    }


# ────────────────────────── 近 20 日量价 ──────────────────────────

def _breakout_hard_applies(z, entry):
    """突破硬止损只约束突破买点。买在买区下沿之下的是回踩档，用它自己的止损。"""
    if z.get("mode") not in (
        "platform_break", "w_bottom_break", "flag_tl_break", "downtrend_tl_break",
    ):
        return True
    floor = z.get("primary_lo")
    if floor is None or entry is None:
        return True
    return entry >= floor


def annotate_odds(rows, z, atr_v, last_c):
    """给每条赔率加风控标注（不删除任何一条 —— 全档枚举是硬要求）。"""
    struct_stop = z.get("struct_stop")
    zone_hi = z.get("primary_hi")
    zone_lo = z.get("primary_lo")
    hard = z.get("hard_stop")
    for r in rows:
        w = []
        if struct_stop is not None and r["entry"] <= struct_stop:
            w.append("买价≤结构止损位（开仓即止损口径）")
        if hard is not None and _breakout_hard_applies(z, r["entry"]) and r["entry"] <= hard:
            w.append("买价≤硬止损")
        if zone_hi is not None and r["entry"] > zone_hi:
            w.append("追高（超出买区上沿）")
        # ★ 2026-10-28 方案 C（老罗 301361 质疑「盈亏比最高 28.58 与买区 29.63~31.04 为何不一致」）：
        #   买区下沿之下的深档属「回踩低吸」买法（vwap5 / 均线），与「平台突破」买区是两套
        #   不同参照物 ⇒ 判据不动、不删档，只在标注里显式写明「买区外·回踩档」，避免把
        #   它误当成突破买区内的档。与上方「追高（超出买区上沿）」对称。
        # ⚑ 不以「买价≤/追高」开头 ⇒ 不计入 weak（回踩低吸是合法买法，不是弱/坏档）。
        if zone_lo is not None and r["entry"] < zone_lo:
            w.append("买区外·回踩档（低于买区下沿 %.2f）" % zone_lo)
        if r["risk_atr"] is not None and r["risk_atr"] < 0.35:
            w.append("薄止损（<0.35×ATR，噪声带内）")
        if not r["prehang"]:
            w.append("买点在现价上方·不可隔夜预挂")
        r["warn"] = w
        r["weak"] = bool([x for x in w if x.startswith(("买价≤", "追高"))])
    return rows


def sizing_stop_of(rec, z):
    """★ 仓位分母 = 这笔单**实际会执行**的那条止损腿（2026-09-22 统一口径）。

    为什么必须统一：`stop_anchor_candidates()` 取的是**原始结构价**（基准日最低 / 均线 /
    大阳中点…），而计划里可执行的止损是「锚 − gap」并分两条轨（结构轨 / 硬止损轨）。
    拿矩阵的账面止损去算股数会**系统性超配** —— 688428 实测：矩阵止损 30.09（基准日最低）
    vs 计划硬止损 29.91（同锚 − gap），每股风险 0.81 vs 0.99 ⇒ 925 股 vs 预案单 757 股，
    报告里同屏出现两个数字（用户 2026-09-22 提出，要求引擎侧统一）。

    规则：**取两者中更低的那条**（止损更低 = 每股风险更大 = 股数更少 = 保守），
    并要求它落在买价之下（否则是「开仓即止损」，不参与仓位计算）。

    返回 (stop, basis_txt)；拿不到计划腿时退回矩阵止损。
    """
    entry = rec.get("entry")
    stop = rec.get("stop")
    hard = z.get("hard_stop")
    if not _breakout_hard_applies(z, entry):
        hard = None
    if isinstance(hard, (int, float)) and entry is not None and hard < entry:
        if not isinstance(stop, (int, float)) or hard < stop:
            return hard, "计划硬止损 %s（%s · 盘中触价）" % (
                round(hard, 2), z.get("hard_anchor") or "引擎")
    if isinstance(stop, (int, float)):
        return stop, "矩阵结构止损 %s（%s）" % (round(stop, 2), rec.get("stop_name") or "锚")
    return stop, "矩阵结构止损（%s）" % (rec.get("stop_name") or "锚")


def _executable_r(rec, z):
    """用策略结构失效位重算 R。算不出就返回 None，调用方不得把它当成已通过。

    ★ 2026-12-16 修（601208 实测）：分母只能用「结构失效位」（交易真正走人的那条线），
      不能用 sizing_stop_of —— 那是**仓位分母**，故意取了更宽的成本兜底/缓冲腿。
      混用后果：5% 成本兜底把账面 R 2.06 压到 0.82，line_pullback 推荐档成片被剔
      （60 只抽样里 odds_recommend 空值 40→15），与「R 门槛锚定结构失效位、
      缓冲带只用于 qty」的既有口径相反（见 _pick_recommend_cn 的 2026-10-29 注释）。
      矩阵档自己的止损若更紧（高于结构位）就先触发它 ⇒ 取两条里较高的那条。
    """
    entry = rec.get("entry")
    t1 = rec.get("t1_used")
    if not isinstance(entry, (int, float)) or not isinstance(t1, (int, float)):
        return None
    cands = [v for v in (rec.get("stop"), z.get("struct_stop"))
             if isinstance(v, (int, float)) and v < entry]
    if not cands:
        return None
    stop = max(cands)
    return (float(t1) - float(entry)) / (float(entry) - stop)


def single_cap_with_cash(account, cash=None):
    """单笔金额上限 = **min(单笔绝对额硬顶, 真实可用现金)**（2026-09-22 修）。

    原来是 `cap_amt=cash` 直接传下去，而 `ash_lots` 里是 `cap = cap_amt or ash_single_cap(...)`
    ⇒ 只要「可用现金 > 单笔硬顶」，硬顶就被整个顶掉（cap 变成现金本身）。
    5 万硬顶是**绝对额**，不能被「账户里恰好有钱」豁免。
    """
    cap = P.ash_single_cap(account)
    if cash is None:
        return cap
    if cash <= 0:
        return 0
    return min(cash, cap) if cap else cash


def limit_touch_rate(bars, limit_px, horizon=1):
    """挂单价的历史触达率：按同样的距收盘比例，后 horizon 日最低价碰到的占比。

    ★ 深度 review P1 修（2026-11-05）：可预挂限价单是**隔夜 1 日单**，故默认 horizon=1
    （取历史「次日最低是否跌破该价」）。旧默认 horizon=5 高估触达率，会把等不到的深档
    抬进主推（无前视泄漏：last_i 已截断，不拿未来数据）。
    """
    """挂单价的历史触达率：按同样的距收盘比例，后 horizon 日最低价碰到的占比。"""
    if not bars or limit_px is None or len(bars) < horizon + 30:
        return None
    last = bars[-1]["c"]
    if not last or limit_px >= last:
        return None
    ratio = limit_px / last
    hits = 0
    n = 0
    last_i = len(bars) - horizon - 1
    for i in range(last_i):
        c = bars[i]["c"]
        if not c:
            continue
        cap = c * ratio
        n += 1
        for b in bars[i + 1:i + 1 + horizon]:
            if b["l"] <= cap:
                hits += 1
                break
    if n < 30:
        return None
    return {"px": round(limit_px, 2), "pct": round(hits / n * 100, 1), "n": n, "horizon": horizon}


def dip_backtest_of(bars, dips=None, mode="p1p2", fail_loss=1.0, us=False, now=None):
    """主引擎→低吸回测桥接（gates/dip_buy.py）。

    无前视（前一日双均线趋势决定当日是否允许低吸）；挂单 O×(1−d%)；
    买入到收盘亏损 >fail_loss% 算失败，其余算成功。
    ★ 铁律18：末根日期晚于最近已完成交易日 ⇒ 盘中半日 bar，必须剔除后才能进回测，
      否则当日未收盘 L/C 会被当成一根完整日统计（用完了也不知道）。
    fail-closed：bars 不足 / 取数失败 / 上升趋势样本为 0 ⇒ ok=False，不改任何推荐档。
    """
    if not bars or len(bars) < 35:
        return {"ok": False, "reason": "bars 不足，低吸回测不可用"}
    try:
        from gates import dip_buy
    except ImportError:
        try:
            import dip_buy
        except ImportError:
            return {"ok": False, "reason": "dip_buy 模块不可用"}
    try:
        return dip_buy.backtest_dip(bars, mode=mode,
                                    dips=dips or dip_buy.DEFAULT_DIPS,
                                    fail_loss=fail_loss, us=us, now=now)
    except Exception as e:                      # noqa: BLE001
        return {"ok": False, "reason": "低吸回测失败：%s" % e}


def attach_dip_bt(rows, bt, last_c, us=False):
    """给每个买入档附上升趋势回测证据（按相对基准收盘折价匹配，容差 0.15%）。

    挂在 odds 每一行上 ⇒ 无论首屏主推取 odds_top 还是 odds_recommend，
    都能显示回测成交率/成功率/均值/最差，不再出现「无回测数据的推荐价」。
    us=True ⇒ 美股 24h 口径：实盘夜盘/盘前/盘中/盘后触及即成交，回测分母仅常规盘日线。
    """
    if not (bt and bt.get("ok") and last_c):
        return 0
    by_dip = {x["dip_pct"]: x for x in bt["table"]}
    n = 0
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        e = r.get("entry")
        if not isinstance(e, (int, float)) or not (0 < e < last_c):
            continue
        d = round((last_c - e) / last_c * 100.0, 1)
        ev = by_dip.get(d)
        if ev is None and by_dip:
            near = min(by_dip.values(), key=lambda x: abs(x["dip_pct"] - d))
            if abs(near["dip_pct"] - d) <= 0.15:
                ev = near
        if ev and ev.get("win_rate") is not None:
            r["dip_bt"] = {
                "dip_pct": ev["dip_pct"], "dip_from_close": d,
                "fill_rate": ev["fill_rate"], "win_rate": ev["win_rate"],
                "avg_ret": ev["avg_ret"], "worst_ret": ev["worst_ret"],
                "filled": ev["filled"], "trend_days": bt["trend_days"],
                "from": bt["from"], "to": bt["to"],
                "mode": bt["mode"], "fail_loss": bt["fail_loss"],
                "basis": ("24h可执行(夜盘/盘前/盘中/盘后触及即成交)；回测按常规盘日线开盘价×(1−折价)、"
                          "次日平开近似" if us else "当日开盘价×(1−折价)；按次日平开近似"),
                "extended_hours": bool(us),
            }
            n += 1
    return n


def pick_recommend(rows, z, us=False, bars=None, no_chase=False, dip_bt=None):
    """推荐档。A 股、美股分开。

    A 股当日买入不能卖，仍在可预挂的回踩档里取「达成率×赔率」联合最高的一条。
    美股可以随时离场：现价或现价上方的档自己 R≥1.5，就推荐这档追涨，
    不因为下面还有 R 更大的回踩而改去等。

    ★ 2026-10-18 流星砸坑例外（老罗拍板 A 方案）：该战法的买点**定义**就是
      「站上5日线」，通用打分器会把推荐档压到最深的 MA20 档
      （两个原因见 `_pick_recommend_meteor` 的注释），故优先走专用入口；
      专用档不合格（赔率不够 / 取不到）才回落到通用选档，其他模式行为不变。
    """
    if us:
        return _pick_recommend_us(rows, z, bars=bars, dip_bt=dip_bt)
    if (z or {}).get("anchor") == "meteor_pit":
        r = _pick_recommend_meteor(rows, z, bars=bars)
        if r is not None:
            return r
    return _pick_recommend_cn(rows, z, bars=bars, no_chase=no_chase, dip_bt=dip_bt)


def _attain_rate(r, bars):
    """达成率估计（0~1）：到价概率，不是胜率。

    低吸用历史「次日最低碰到」或「需跌」启发式。
    向上突破不能借用次日低点模型，需涨越多，到价概率越低。
    """
    e = r.get("entry")
    npct = r.get("need_pct")
    upward = isinstance(npct, (int, float)) and npct > 0
    if bars and e is not None and not upward:
        try:
            t = limit_touch_rate(bars, e)
        except Exception:
            t = None
        if t and isinstance(t.get("pct"), (int, float)):
            return max(0.0, min(1.0, t["pct"] / 100.0)), "历史触达率%d%%" % t["pct"]
    if isinstance(npct, (int, float)):
        if upward:
            a = 1.0 - npct / 8.0
            label = "启发式(需涨%.1f%%)" % npct
        else:
            a = 1.0 + npct / 8.0
            label = "启发式(需跌%.1f%%)" % npct
        a = max(0.03, min(1.0, a))
        return a, label
    return 0.5, "未知"


def exec_stop_of(z, bars):
    """执行止损腿（往下加缓冲带）：取 struct_stop / hard_stop / MA20 中**低于买点**的
    最低可用价。

    ★ 2026-10-11 对齐用户：最佳推荐档的止损要「往下加缓冲带」（取更低执行止损，
      而非贴着结构破位线）。本例 hard_stop=struct_stop=41.71 并未真正缓冲到 MA20=40.77，
      导致推荐档赔率列贴着结构线虚高。此处把 MA20 纳入缓冲候选，让推荐档的实际
      执行止损落到更低、更稳的位。与 sizing_stop_of 取「更低腿」的口径一致。
    """
    cands = []
    for k in ("hard_stop", "struct_stop"):
        v = z.get(k)
        if isinstance(v, (int, float)):
            cands.append(v)
    if bars:
        try:
            cands.append(R.sma([b["c"] for b in bars], 20))
        except Exception:
            pass
    cands = [c for c in cands if isinstance(c, (int, float))]
    return min(cands) if cands else None


def _primary_pool(rows, struct_stop):
    """「止损 = 引擎结构止损」的子集 —— 即报告主表 odds_primary 的口径。

    ★ 2026-09-27 新增：全矩阵里混着「近 10/20 根最低」这类远锚（688581 实测
      50.2 = 4.06×ATR），与 `plan.stop_plan.struct`（真正会执行的那条腿）不是一回事。
    推荐档必须先在**执行口径**里挑，挑不到才回落到全矩阵，否则报告首屏的
    「最高盈亏比路径」会给出虚高风险 / 超预算的股数。
    """
    if struct_stop is None:
        return []
    # ⚑ 用 .get + 类型检查：老 fixture / 极简 row 不一定带 stop 键，
    #   直接 r["stop"] 会 KeyError（tests/report/test_battle_report.py 实测）。
    #   取不到就返回空 ⇒ 上层回落到全矩阵，行为与修复前一致。
    return [r for r in rows
            if isinstance(r.get("stop"), (int, float))
            and abs(r["stop"] - struct_stop) < 0.005]


def _tactical_pool(rows, struct_stop):
    """结构位本身，或更紧、仍在结构位之上的技术锚。

    宽于结构位的止损（5% 成本兜底、近 10/20 根最低）不参与作战 R。
    那些锚把分母撑大，会把买区上沿这种短线档压成无意义的超低 R。
    """
    if struct_stop is None:
        return []
    out = []
    for r in rows:
        stp = r.get("stop")
        if not isinstance(stp, (int, float)):
            continue
        if stp < struct_stop - 0.005:
            continue
        name = r.get("stop_name") or ""
        if "成本兜底" in name or name.startswith("近 10") or name.startswith("近 20"):
            continue
        out.append(r)
    return out


def _pick_recommend_cn(rows, z, bars=None, no_chase=False, dip_bt=None):
    """A 股：可预挂、不追高、不破位、风险够，里面「达成率×赔率」联合最高的一条。

    ★ 2026-10-11 改（用户定）：最佳推荐档 = 达成率 × 赔率 联合排序，不只看赔率最高。
      纯 R 最大常选中「需深跌才能到」的接飞刀档（达成率≈0），与「等不到的价=0」铁律冲突。
      结构完整性已由 entry_candidates 闸门保证（below 档均 > struct_stop），此处再叠加达成率。
      止损端用「往下加缓冲带」的执行止损（exec_stop，含 MA20），而非贴着结构破位线，
      买点端一档不动 —— 贴均线买不是问题，问题只在止损没加够缓冲。
    ★ 2026-09-27 修：优先在「止损 = 执行止损腿」的口径里挑（与 sizing 同一套数），
      挑不到才回落全矩阵。
    ★ 2026-11-19 修（伟测 688372）：新增 `no_chase` —— 引擎已判「突破已延伸·不追」
      时，本函数仍会推荐「现价市价追」（因为现价 attain=1.0 天然最高分），与结论
      自相矛盾。此开关把 need_pct ≥ 0 的档（现价 + 上方追价档）整体剔出候选，
      只允许给**回踩档**；回踩档配不出止损就返回 None（宁可不给，不给错的）。
    """
    no_chase = bool(no_chase)
    struct_stop = z.get("struct_stop")
    zone_hi = z.get("primary_hi")
    zone_lo = z.get("primary_lo")
    hard_stop = z.get("hard_stop")
    exec_stop = exec_stop_of(z, bars)  # ★ 往下加缓冲的执行止损
    breakout_zone = z.get("mode") in (
        "platform_break", "w_bottom_break", "flag_tl_break", "downtrend_tl_break")
    # ★ 2026-12-25 老罗定：推荐买入档位必须带上升趋势回测成功率（gates/dip_buy.py）。
    #   一次算全档表，按「相对基准收盘折价」匹配各候选档；回测不可用则完全回退原打分。
    last_c = bars[-1]["c"] if bars else None
    bt = dip_bt if (dip_bt and dip_bt.get("ok")) else None
    if bt is None and bars and last_c:
        cand_dips = sorted(set(
            round((last_c - r["entry"]) / last_c * 100.0, 1)
            for r in rows
            if r.get("entry") is not None and 0 < r["entry"] < last_c))
        if cand_dips:
            bt = dip_backtest_of(bars, dips=cand_dips)
            if not bt.get("ok"):
                bt = None
    attach_dip_bt(rows, bt, last_c)

    def _feas(pool):
        out = []
        for r in pool:
            if not r["prehang"]:
                continue
            # no_chase：引擎判「突破已延伸」⇒ 现价及上方档一律不作推荐（见 docstring）
            if no_chase and (r.get("need_pct") or 0) >= 0:
                continue
            # no_chase 且买价已落到**硬止损线**之下 ⇒ 到价时结构已坏（硬止损是盘中破就走的线），
            # 那不是在支撑上买，是接飞刀。伟测 688372 实测：回踩 MA5 85.75 已低于硬止损
            # 88.42（阳线下沿）⇒ 该档被剔后返回 None，报告如实说「当前无推荐档」。
            if (no_chase and isinstance(hard_stop, (int, float))
                    and isinstance(r.get("entry"), (int, float))
                    and r["entry"] < hard_stop):
                continue
            if struct_stop is not None and r["entry"] <= struct_stop:
                continue
            if zone_hi is not None and r["entry"] > zone_hi:
                continue
            if breakout_zone and zone_lo is not None and r["entry"] < zone_lo:
                continue
            # ★ 深度 review P0 修（2026-11-05）：薄止损（<0.35×ATR）是真「假赔率」——
            #   容不下日内波动必被毛刺扫掉（回测：薄止损组扫损 79.1%、PF 0.699）。
            #   与 _top 处 tight 兜底（>=0.35）口径统一：薄止损档不许靠 R 排序上位。
            if r["risk_atr"] is None or r["risk_atr"] < 0.35:
                continue
            # ★★ 2026-11-19 修（伟测 688372 实测）：原来只防薄止损、不防宽止损 ⇒
            #   「现价 92.08 配结构失效线 77.97」这种 **2.07×ATR / 风险 15.3%** 的档，
            #   靠 need_pct=0 ⇒ attain=1.0 拿到全场最高分（2.27），被当选推荐档；
            #   而它根本不可执行（200 股风险 2822 元 = 预算 3.8 倍）。
            #   止损距买价 >1.5×ATR 已不是「止损」而是「腰斩保护」，不入推荐档候选。
            #   ⚑ 与薄止损闸门（<0.35×ATR）配对，两头都堵：薄了必被扫、宽了配不出预算。
            if r["risk_atr"] > 1.5:
                continue
            exr = _executable_r(r, z)
            if exr is not None and exr < MIN_RR:
                continue
            # ★ 2026-10-11 放宽：原 -4.0% 硬剔除会误删「最近均线回踩」档
            #   （如 301449 滚动MA5=42.83 需跌 -4.6%）；改为软因子交由达成率×赔率联合排序
            if r.get("need_pct") is not None and r["need_pct"] < -9.0:
                continue
            out.append(r)
        scored = []
        for r in out:
            ar, src = _attain_rate(r, bars)
            r1 = r["r1"] if r["r1"] is not None else 0
            # 回测成功率因子：ar=成交率、win_rate=成交后到收盘不亏超1%的概率，
            # 二者相乘 = 单日可执行概率；没有回测证据时 wf=1.0（完全回退旧口径）。
            wf = 1.0
            ev = r.get("dip_bt")
            if ev and ev.get("win_rate") is not None:
                wf = ev["win_rate"] / 100.0
                src = "%s + 回测成功率%.1f%%" % (src, ev["win_rate"])
            scored.append((round(r1 * ar * wf, 3), ar, src, r))
        scored.sort(key=lambda x: -x[0])
        return scored

    # ★ 2026-10-29 修（老罗定口径）：推荐档筛选必须用 struct_stop（交易逻辑失效位），
    #   而不是 exec_stop（含 MA20 缓冲带的更宽执行位）。
    #   理由：A股 T+1 当天买进当天止损不了 ⇒ 止损位只是「次日的退路」，
    #   纠结缓冲带宽窄没有意义；R 门槛衡量的是「这笔交易值不值得做」，
    #   应锚定结构失效位。
    #   ⚑ 修复前此处传 exec_stop，与本函数 docstring「止损 = 引擎结构止损」
    #     及 _pick_recommend_us 的写法均不一致 ⇒ 注释与实现脱节。
    #   ⚑ 缓冲带并未作废：exec_stop 保留给 qty 仓位换算（更宽 ⇒ 更保守），
    #     恰好补偿 T+1 隔夜跳空 —— 两个用途分用两把尺，互不干扰。
    primary = _primary_pool(rows, struct_stop
                            if struct_stop is not None else exec_stop)
    tactical = _tactical_pool(rows, struct_stop)

    def _top(pool):
        if not pool:
            return None
        sc = _feas(pool)
        if not sc:
            return None
        return sc[0]

    best = _top(primary)
    # 结构位那一档 R<1.5 时，改用仍在结构位之上的更紧技术锚。
    # 不回落到结构位以下的宽止损 —— 那是仓位口径，不是作战 R。
    if best is None or (best[3].get("r1") or 0) < MIN_RR:
        # 薄止损（<0.35×ATR，与 annotate_odds 同一档）不能拿来把 R 做上去。
        tight = [r for r in tactical
                 if (r.get("r1") or 0) >= MIN_RR
                 and (r.get("risk_atr") or 0) >= 0.35]
        alt = _top(tight)
        if alt is not None:
            best = alt
    if best is None:
        best = _top(rows)
    if best is None:
        return None
    score, ar, src, r = best
    # 把达成率/联合分写回最优项，供报告展示（不污染其他 row）
    r["attain_rate"] = round(ar, 3)
    r["attain_src"] = src
    r["score"] = score
    r["exec_stop"] = round(exec_stop, 2) if exec_stop is not None else None
    return r


def _pick_recommend_cn_up(rows, z, bars, last_c, t1, atr_v):
    """★ 深度 review P0 修（2026-11-05）：A 股**向上突破跟单档**（与向下回踩档并列）。

    回测实证：24.6% 计划带追价授权、79.9% 后续触及授权价，但主推档 95.5% 仍是向下，
    推荐档选向上档 0.0% —— 根因是选档器把「A 股无 buy-stop、不可隔夜预挂」的向上档
    全剔。向上档不是「不能做」，而是「须盯盘手动打、不可隔夜预挂」—— 与向下档
    （可预挂）是并列的两组价位，谁先到做谁。

    取价优先级：
      ① 追价授权（next_day_chase）：带自身止损，R 最准，标注「需盯盘手动打」；
      ② 回落到 odds 里 entry > 现价的向上行，按 r1 × 向上达成率 联合排序。
    薄止损（<0.35×ATR）与 R<MIN_RR 的向上档一律不要（假赔率 / 等不到）。
    """
    if last_c is None:
        return None
    up = None
    # ① 追价授权优先（带自身止损，R 与仓位同源）
    ch = (z or {}).get("next_day_chase") or {}
    ch_ok = (ch.get("limit") and ch.get("stop") and ch.get("issued") == (
        bars[-1]["d"] if bars else None))
    if ch_ok and ch["stop"] < ch["limit"]:
        _limit = ch["limit"]; _stop = ch["stop"]
        _risk = _limit - _stop
        _risk_atr = (_risk / atr_v) if atr_v else 1
        if _risk > 0 and _risk_atr >= 0.35:
            _r1 = (t1 - _limit) / _risk if (t1 and t1 > _limit) else None
            if _r1 is None or _r1 >= MIN_RR:
                up = {
                    "entry_name": "追价授权（次日突破跟单）",
                    "entry": _f(_limit, 2), "entry_kind": "above",
                    "stop_name": "追价授权止损", "stop": _f(_stop, 2),
                    "risk": _f(_risk, 2),
                    "risk_atr": _f(_risk_atr, 2),
                    "risk_pct": _f(_risk / _limit * 100, 2),
                    "r1": round(_r1, 2) if _r1 is not None else None,
                    "r1_basis": ("t1" if (t1 and t1 > _limit) else "海阔天空·不设目标"),
                    "t1_used": _f(t1, 2) if (t1 and t1 > _limit) else None,
                    "t2_used": None, "open_sky": (t1 is None or t1 <= _limit),
                    "prehang": False,
                    "exec_stop": _f(_stop, 2),
                    "exec_note": "需盯盘手动打·不可隔夜预挂",
                    "track": "up",
                }
    # ② 回落到 odds 里 entry > 现价的向上行（按 r1 × 向上达成率 联合排序）
    if up is None:
        cands = [r for r in rows
                 if not r.get("prehang") and r["entry"] > last_c
                 and (r.get("risk_atr") or 0) >= 0.35
                 and (r.get("r1") or 0) >= MIN_RR]
        if cands:
            scored = []
            for r in cands:
                ar, src = _attain_rate(r, bars)
                # 向上达成率：距现价的正向缺口越小越易触发（启发式夹在 0.1~1.0）
                gap = (r["entry"] - last_c) / last_c if last_c else 0
                up_attain = max(0.1, min(1.0, 1.0 - gap / 0.08))
                _score = round((r.get("r1") or 0) * up_attain, 3)
                scored.append((_score, r))
            scored.sort(key=lambda x: -x[0])
            up = dict(scored[0][1])
            up["exec_stop"] = up.get("stop")
            up["exec_note"] = "需盯盘手动打·不可隔夜预挂"
            up["track"] = "up"
    if up is not None and up.get("entry") is not None:
        return up
    return None


def _pick_recommend_meteor(rows, z, bars=None):
    """★ 流星砸坑专用推荐档（老罗 2026-10-18 拍板 A 方案）。

    老罗原话：「我选择A，我就是冲着站上MA5来的，当然是在MA5附近买入。」
    本战法的**定义性买点**就是「站上5日线」（rule123.py:4330「买点贴 MA5、
    止损在坑底，盈亏比高」），所以推荐档必须是 **live MA5 附近的回踩档**，
    止损锚坑底、目标锚坑顶（主升浪）。

    ⚑ 为什么不走通用打分器 `_pick_recommend_cn` —— 它在流星砸坑上会**系统性选错**：
      ① 天花板用的是 `zone_hi = primary_hi = ma5_at_vol`（**天量日**的 MA5，陈旧锚）。
         live MA5 常略高于它（688499 实测 live 41.68 vs 天量日 41.61），
         于是 `entry > zone_hi` 把「回踩 MA5」这一档**整档剔除**；
      ② `exec_stop_of` 恒取坑底 ⇒ **固定止损下越深的档 R 越高**（688499：
         MA20 档 R 5.74 vs MA5 档 0.87）⇒ 打分器必然滑向最深的 MA20/坑底档，
         与「买点贴 MA5」的战法本意相反，等于让人白等 −8% 的深回踩。
    故此处绕过通用打分，直接锚 live MA5 选档，并按**坑顶**重算 R
    （通用 t1 是近端墙，会把「抓主升浪」的赔率算成 0.87 而自我否决）。

    取不到合格档就返回 None ⇒ 上层回落到通用选档，不改变其他模式的行为。
    """
    pit_low = z.get("struct_stop")       # 坑底 = 硬止损 = 结构止损（同一锚）
    peak_hi = z.get("peak_hi")           # 坑顶（天量窗口最高价）= 主升浪目标
    ma5_now = z.get("ma5_now")           # live MA5 = 战法买点锚
    if not all(isinstance(v, (int, float)) for v in (pit_low, peak_hi, ma5_now)):
        return None
    if peak_hi <= pit_low:
        return None
    # 只认「止损 = 坑底」这一执行口径的行（与 _primary_pool 同一把尺）
    pool = [r for r in rows
            if isinstance(r.get("stop"), (int, float))
            and abs(r["stop"] - pit_low) < 0.005
            and r.get("prehang")                     # 可隔夜预挂（回踩档）
            and r.get("entry_kind") != "above"       # 不要上方突破档（无 buy-stop）
            and r["entry"] > pit_low                 # 不接跌破坑底的飞刀
            and (r.get("risk_atr") or 0) >= MIN_RISK_ATR]
    if not pool:
        return None
    # 取离 live MA5 最近的那一档 —— 战法买点就是「站上5日线」⇒ 贴 MA5 买
    best = min(pool, key=lambda r: abs(r["entry"] - ma5_now))
    r1 = (peak_hi - best["entry"]) / (best["entry"] - pit_low)
    if r1 < METEOR_RR_GATE:              # 赔率不够就不给（R≥1.5 铁律）
        return None
    best["r1"] = round(r1, 2)
    best["r1_basis"] = "坑顶（流星砸坑·主升浪目标，非近端墙）"
    # ★ 深度 review P1 修（2026-11-05）：覆盖 r1 为坑顶口径时，同步 t1_used 与清 r2，
    #   否则同一行 R / 目标 / r2 三套口径互斥（展示 R 用坑顶、t1_used 却是近端墙）。
    best["t1_used"] = round(peak_hi, 2)
    best["t2_used"] = None
    best["r2"] = None
    ar, src = _attain_rate(best, bars)
    best["attain_rate"] = round(ar, 3)
    best["attain_src"] = src
    best["score"] = round(r1 * ar, 3)
    best["exec_stop"] = round(pit_low, 2)
    return best


def _pick_recommend_us(rows, z, bars=None, dip_bt=None):
    """美股：追涨档 R≥1.5 就做。没有合格的追涨档，才退回 R≥1.5 的回踩。

    ★ 2026-09-27 修：同 CN，优先在「止损 = 引擎结构止损」的口径里挑。
    ★ 2026-12-25（老罗拍板 A +「盘前夜盘也算」）：回踩档接入 dip_buy 上升趋势回测，
      按 r1 × 达成率 × 回测成功率联合排序；回测不可用 ⇒ wf=1.0 完全回退原口径。
      美股 24h 可执行（夜盘/盘前/盘中/盘后触及即成交），不受常规盘 09:30 开盘锚限制。
    """
    last_c = bars[-1]["c"] if bars else None
    bt = dip_bt if (dip_bt and dip_bt.get("ok")) else None
    attach_dip_bt(rows, bt, last_c, us=True)
    struct_stop = z.get("struct_stop")
    zone_lo = z.get("primary_lo")
    breakout_zone = z.get("mode") in (
        "platform_break", "w_bottom_break", "flag_tl_break", "downtrend_tl_break")

    def _split(pool):
        chase, pull = [], []
        for r in pool:
            if r.get("r1") is None or r["r1"] < MIN_RR:
                continue
            exr = _executable_r(r, z)
            if exr is not None and exr < MIN_RR:
                continue
            if struct_stop is not None and r["entry"] <= struct_stop:
                continue
            if breakout_zone and zone_lo is not None and r["entry"] < zone_lo:
                continue
            if r.get("risk_atr") is None or r["risk_atr"] < MIN_RISK_ATR:
                continue
            need = r.get("need_pct")
            if need is not None and need < -9.0:
                continue
            if need is None or need >= 0:
                chase.append(r)
            else:
                pull.append(r)
        return chase, pull

    pools = [_primary_pool(rows, struct_stop), rows]
    for pool in pools:
        if not pool:
            continue
        chase, pull = _split(pool)
        if chase:
            # ★ 深度 review P1 修（2026-11-05）：美股与 A 股同尺 —— 按 r1 × 达成率
            #   联合排序，不再纯 r1（纯 r1 偏向「需深跌、等不到」的档，违「等不到的价=0」）。
            for r in chase:
                ar, _ = _attain_rate(r, bars)
                r["_score"] = round((r.get("r1") or 0) * ar, 3)
            chase.sort(key=lambda r: (-r.get("_score", 0),
                                      abs(r.get("need_pct") or 0)))
            return chase[0]
        if pull:
            for r in pull:
                ar, src = _attain_rate(r, bars)
                wf = 1.0
                ev = r.get("dip_bt")
                if ev and ev.get("win_rate") is not None:
                    wf = ev["win_rate"] / 100.0
                    src = "%s + 回测成功率%.1f%%" % (src, ev["win_rate"])
                    r["attain_src"] = src
                r["_score"] = round((r.get("r1") or 0) * ar * wf, 3)
            pull.sort(key=lambda r: -r.get("_score", 0))
            return pull[0]
    return None


def _pick_recommend_us_up(rows, z, bars, last_c, t1, atr_v):
    """★ 2026-12-17（老罗拍板）：美股**向上突破跟进档**（不回踩怎么办）。

    根因：LSCC 12-14 引擎已给现价档 R7、notes 也写了突破确认 buy-stop 156.27，
    但结构化字段 rec_up 在美股被硬关 None（旧 1743 行 `None if is_us ...`），
    不回踩路径只活在文本里、没进决策字段 ⇒ 落地时被丢，价格从未回踩直接踏空 +10.9%。
    AGENTS 第 330 行铁律「只买回踩就会踏空」此前只进文档未进引擎——本函数补上。

    与 A 股 `_pick_recommend_cn_up` 对齐，但执行口径按美股：
      · 可 buy-stop 隔夜预挂（T+0、无 T+1 约束）⇒ exec_note 不再写「需盯盘手动打」；
      · 正常仓位（老罗 12-17 拍板，不搞半仓试错），股数由下游统一按 us_lots 算；
      · 取价：odds 里 entry > 现价（need_pct>0）、R≥MIN_RR、止损≥0.35×ATR 的向上行，
        按 r1 × 向上达成率联合排序（与 A 股同尺，避免纯 r1 偏向等不到的深价）；
      · 禁追场景（大阳当日 / 延伸）下，**与主档并列给价**——主档等回踩，本档给向上突破，
        谁先到做谁；顶部确认 / 硬否决由上层闸门处理，本函数只负责「给价」。
    取不到合格档就返回 None，不改变其他票行为。
    """
    if last_c is None:
        return None
    struct_stop = (z or {}).get("struct_stop")
    cands = []
    for r in rows or []:
        if r.get("entry") is None or r["entry"] <= last_c:
            continue
        if r.get("r1") is None or r["r1"] < MIN_RR:
            continue
        if (r.get("risk_atr") or 0) < 0.35:
            continue
        if struct_stop is not None and r["entry"] <= struct_stop:
            continue
        cands.append(r)
    if not cands:
        return None
    scored = []
    for r in cands:
        ar, _ = _attain_rate(r, bars)
        gap = (r["entry"] - last_c) / last_c if last_c else 0
        up_attain = max(0.1, min(1.0, 1.0 - gap / 0.08))
        scored.append((round((r.get("r1") or 0) * up_attain, 3), r))
    scored.sort(key=lambda x: -x[0])
    up = dict(scored[0][1])
    up["track"] = "up"
    up["exec_stop"] = up.get("stop")
    up["exec_note"] = "向上突破跟进·可 buy-stop 隔夜预挂；跌回突破位即走"
    return up


def volprice_20d(bars):
    """近 20 日量价节奏（涨跌量比、放量/缩量天数、量能趋势）。"""
    seg = bars[-20:]
    up = [b for b in seg if b["c"] >= b["o"]]
    dn = [b for b in seg if b["c"] < b["o"]]
    uv = sum(b["v"] for b in up) / len(up) if up else 0
    dv = sum(b["v"] for b in dn) / len(dn) if dn else 0
    vols = [b["v"] for b in bars]
    ma5v = sum(vols[-5:]) / 5 if len(vols) >= 5 else 0
    ma20v = sum(vols[-20:]) / 20 if len(vols) >= 20 else 0
    prev20 = sum(vols[-40:-20]) / 20 if len(vols) >= 40 else 0
    return {
        "up_dn_vol_ratio": _f(uv / dv, 2) if dv else None,
        "up_days": len(up), "dn_days": len(dn),
        "rvol20": _f(vols[-1] / ma20v, 2) if ma20v else None,
        "vol_ma5_over_ma20": _f(ma5v / ma20v, 2) if ma20v else None,
        "vol_trend_pct": _pct(ma20v, prev20) if prev20 else None,
        "max_vol_day": max(seg, key=lambda b: b["v"])["d"],
        "max_vol_rel": _f(max(b["v"] for b in seg) / ma20v, 2) if ma20v else None,
        "swing_pct": _f((max(b["h"] for b in seg) - min(b["l"] for b in seg))
                        / min(b["l"] for b in seg) * 100, 1),
    }


# ────────────────────────── 同行轻量对照 ──────────────────────────

# ★ 2026-11-19（老罗提「伟测是华为的测试，同行应该还有利扬芯片」）：
#   半导体「独立测试（测试代工）」与「封测一体」是**两种商业模式** —— 前者只做
#   晶圆/成品测试（伟测、利扬），后者封装+测试捆绑（长电、通富、华天、甬矽）。
#   混在一张表里算「同向只数」，等于拿封测景气度去判测试环节的共振：
#   伟测 +14.5%、利扬 +3.1%，而长电/通富/甬矽 −7~−15% ⇒ 全体口径判「板块 off」，
#   把「测试环节相对强势」这条真信息抹掉了。故给每行标业务类型，分组呈现。
INDEP_TEST_PEERS = {"688135": "利扬芯片", "688372": "伟测科技"}


def _peer_group(code):
    """同行业务类型：独立测试 / 封测一体。只作归类展示，不参与任何闸门。"""
    return "独立测试" if str(code) in INDEP_TEST_PEERS else "封测一体"


def _stock_name(code):
    """本地库补股票名（2026-11-19）。

    `--peers 688135,002156` 手工指定时不带名字，报告第 6 节只剩代码，读不出
    「利扬芯片 / 通富微电」。用本地 screener.db 补，零联网、失败就退回代码。
    """
    try:
        import sqlite3
        db = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "data", "screener.db")
        if not os.path.exists(db):
            return ""
        con = sqlite3.connect(db)
        try:
            r = con.execute("select name from stocks where code=?",
                            (str(code),)).fetchone()
        finally:
            con.close()
        return (r[0] or "").strip() if r else ""
    except Exception:                             # noqa: BLE001
        return ""


def peer_row(prefix, code, name=None, n=150):
    if not name:
        name = _stock_name(code) or None
    bars, src, notes = BS.ash_bars(prefix, code, n=max(n, 140))
    if not bars or len(bars) < 25:
        return {"code": code, "name": name or code, "error": "日线不足",
                "src": src}
    c = bars[-1]["c"]
    atr = R.atr14(bars)
    ma20 = R.sma([b["c"] for b in bars], 20)
    ytd_hi = max(b["h"] for b in bars[-250:]) if len(bars) >= 250 else max(b["h"] for b in bars)
    row = {
        "code": code, "name": name or code, "src": src,
        "group": _peer_group(code),
        "close": _f(c), "atr_pct": _f(atr / c * 100) if atr else None,
        "d3": _pct(c, bars[-4]["c"]) if len(bars) > 4 else None,
        "d5": _pct(c, bars[-6]["c"]) if len(bars) > 6 else None,
        "d10": _pct(c, bars[-11]["c"]) if len(bars) > 11 else None,
        "d20": _pct(c, bars[-21]["c"]) if len(bars) > 21 else None,
        "d60": _pct(c, bars[-61]["c"]) if len(bars) > 61 else None,
        "gap_ytd_hi": _pct(ytd_hi, c),
        "dist_ma20": _pct(c, ma20) if ma20 else None,
        "bars": len(bars),
    }
    if notes:
        row["notes"] = notes[:2]
    return row


def auto_peer_codes(code, limit=5):
    """★ 自动同板块对照（2026-10-10 老罗「7. 无对照」修）。

    未传 `--peers` 时报告的同板块表是空表、叠加概率的「板块主题 / 领导者」两层
    也一起变 `无数据` —— 这是**静默降级**：读者看到空表只会以为「没有同行」。
    本函数用东财板块成分自动补上：
        个股所属板块 → 挑最具体的那个（成分家数最少且 ≥BOARD_MEMBER_MIN）
        → 按 60 日涨幅降序取前 `limit` 只（排除自己）
    返回 `(板块名, [(code, name), ...])`；任何一步失败返回 `(None, [])`，
    **不抛异常、不影响主流程** —— 自动对照是增强，不是前置条件。
    """
    if not (str(code).isdigit() and len(str(code)) == 6):
        return None, []
    try:
        from gates import surge_pick as SP
    except Exception:                                  # noqa: BLE001
        return None, []
    try:
        cands = SP.pick_boards(SP.boards_of(code), limit=6, drop_event=True)
        if not cands:
            return None, []
        # ⚑ 取东财返回的**第一个（主板块）**，不用 order_boards 挑「成分家数最少」——
        #   后者是为「定领头羊」设计的（越具体越好），用到同行对照上会跑偏：
        #   金石亚药 300434 兼营管道机械 ⇒ 被归到「地下管网」，
        #   对照出来是雄塑科技/金洲管道，与它的主营（化学制剂）毫无关系。
        bk, bname = cands[0]["bk"], cands[0]["name"]
        try:
            _tot, mem = SP.board_members(bk, pz=80)
        except Exception:                          # noqa: BLE001
            # ★ 2026-11-18 老罗「别留空」：本机 clist 成分接口常被拒，但板块名
            #   已由 boards_of 拿到 —— 成分挂了也要把 bname 回传，否则 meta.theme
            #   跟着变 None，叠加概率「板块主题」层无端变无数据。同行表仍为空，
            #   由渲染层如实标注「成分接口失败」，不编造同行。
            return bname, []
        out = []
        for r in mem or []:
            c = str(r.get("f12") or "")
            if not (c.isdigit() and len(c) == 6) or c == str(code):
                continue
            out.append((c, str(r.get("f14") or c)))
            if len(out) >= limit:
                break
        return bname, out
    except Exception:                                  # noqa: BLE001
        return None, []


def peer_row_us(code, name=None, n=150):
    """美股同行行：与 peer_row 同口径，日线走 bars_source.us_quote。

    2026-09-22 加。为什么要这个：美股 pool 里「同线对照」过去靠临时脚本手摇，
    口径与 A 股那份不一致（有的用盘前价、有的用收盘价，ALAB 一度写错成 +30.8%）。
    统一走这里 = 一律「末根已收盘日线」，与主标的同源。
    """
    q, notes = BS.us_quote(str(code).upper(), min_bars=max(n, 140))
    bars = list(q.get("bars") or [])
    if not bars or len(bars) < 25:
        return {"code": code, "name": name or code, "error": "日线不足",
                "src": q.get("src")}
    c = bars[-1]["c"]
    atr = R.atr14(bars)
    ma20 = R.sma([b["c"] for b in bars], 20)
    ytd_hi = max(b["h"] for b in bars[-250:]) if len(bars) >= 250 else max(b["h"] for b in bars)
    row = {
        "code": code, "name": name or q.get("name") or code, "src": q.get("src"),
        "close": _f(c), "atr_pct": _f(atr / c * 100) if atr else None,
        "d3": _pct(c, bars[-4]["c"]) if len(bars) > 4 else None,
        "d5": _pct(c, bars[-6]["c"]) if len(bars) > 6 else None,
        "d10": _pct(c, bars[-11]["c"]) if len(bars) > 11 else None,
        "d20": _pct(c, bars[-21]["c"]) if len(bars) > 21 else None,
        "d60": _pct(c, bars[-61]["c"]) if len(bars) > 61 else None,
        "gap_ytd_hi": _pct(ytd_hi, c),
        "dist_ma20": _pct(c, ma20) if ma20 else None,
        "bars": len(bars),
    }
    if notes:
        row["notes"] = notes[:2]
    return row


# ────────────────────────── 主流程 ──────────────────────────

def tie_line_check(z, ma_info):
    """贴线真伪（output-pitfalls #21，2026-09-21 固化成代码）。

    真「价格沿均线走」= 近 8 根最低/收盘价**多次**落进该均线 ±1%，**且该均线方向不为负**。
    两个反例都属于「视觉贴线、性质不同」：
      · 方向为负（下行）—— 价格是在反弹**反超**一条下移的线（688152：EMA10 下行，
        价格 9-16 还收盘破过线，9-18 才收回）；
      · ±1% 命中不足、要放宽到 ±3% 才多次 —— 那只是「在均线附近运行」，不是沿均线走。
    旧版这里写 `tie_line_verdict: None` 并注释「由渲染器判定」，但渲染器里根本没有
    这段逻辑 ⇒ 最重要的那条警告被静默掉了（与「结构判不出买区」同类问题）。
    """
    if not z or not z.get("anchor"):
        return None
    #   ★ 2026-09-24 晚：补 `sma20` —— `ma_ride_state` 的 anchor 用的是 `sma20`
    #     （对应 ANCHOR_LABEL），而 ma_info 的行名是 `MA20`；缺这条映射会让
    #     「回踩 MA20 改道」的票在这里静默 return None，贴线真伪判定整段消失。
    key = {"ma5": "MA5", "ma10": "MA10", "ema10": "EMA10",
           "ma20": "MA20", "sma20": "MA20", "ma50": "MA50"}.get(str(z["anchor"]).lower())
    if not key:
        return None
    row = next((x for x in (ma_info or []) if x.get("name") == key), None)
    if not row:
        return None
    h1, h2, h3 = row.get("hit1") or 0, row.get("hit2") or 0, row.get("hit3") or 0
    d = row.get("dir") or 0
    ok = (h1 >= 2 and d >= 0)
    if ok:
        note = ("%s 近 8 根 ±1%% 命中 <b>%d</b> 次、方向%s ⇒ 满足判据，贴线为真。"
                % (key, h1, row.get("dir_txt")))
    elif d < 0:
        note = ("%s 近 8 根 ±1%% 命中 <b>%d</b> 次，但方向<b>%s</b> ⇒ 不满足判据"
                "（需 ±1%% 多次命中<b>且方向不为负</b>）。价格只是「在均线附近运行」，"
                "不是「沿均线走」—— 这条线<b>不是已确认的支撑</b>，而是一条正在下移、"
                "被价格反超的线。" % (key, h1, row.get("dir_txt")))
    else:
        note = ("%s 近 8 根 ±1%% 只命中 <b>%d</b> 次（±2%% %d 次 / ±3%% %d 次）⇒ 不满足判据，"
                "属「在均线上方运行」，不是沿均线走。" % (key, h1, h2, h3))
    return {"anchor": z["anchor"], "name": key, "level": row.get("value"),
            "hit1": h1, "hit2": h2, "hit3": h3,
            "dir": d, "dir_txt": row.get("dir_txt"), "ok": ok,
            "verdict": "真贴线" if ok else "存疑", "note": note}


def is_us_code(code):
    """市场判定（2026-09-22 抽成函数，便于单测）。

    6 位纯数字 = A 股；其余按美股 ticker 处理（1~8 位字母数字，可含 `-` / `.`）。
    非法输入直接 SystemExit —— 不静默当成美股，否则会拿一个错 ticker 去联网。

    ★ 历史：这里原本是「非 6 位数字一律 SystemExit」，导致美股<b>永远出不了 HTML 报告</b>
      （只能拿 rule123 CLI 的 JSON 手搓）。美股通道（bars_source.us_quote /
      probe_intraday.probe_us / probe_intraday.us_lots）一直都在，缺的只是入口。
    """
    c = str(code).strip()
    if c.isdigit() and len(c) == 6:
        return False
    if c.isdigit():
        raise SystemExit("无法识别的代码：%s（A 股须为 6 位数字）" % code)
    if not (1 <= len(c) <= 8 and c.replace("-", "").replace(".", "").isalnum()):
        raise SystemExit("无法识别的代码 / ticker：%s" % code)
    return True


# ────────────────────────────── 个股强度前置闸门（老罗 2026-10-15 定） ──────────────────────────────

def _strength_gate(code, bars, is_us=False, name=None):
    """个股强度快判（quick_strength）调用 + 异常兜底。

    返回 quick_strength 结果 dict。闸门自身故障（导入失败 / 判定炸）时不阻断
    主流程 —— 与 market_regime 同一哲学：记 reasons、按 NEUTRAL 放行，
    把问题交给后续闸门和报告层暴露，而不是让整条分析崩掉。
    """
    try:
        from gates.quick_strength import quick_strength
        return quick_strength(code, bars, name=name)
    except Exception as e:
        return {"verdict": "NEUTRAL", "code": str(code), "name": name or str(code),
                "reasons": ["强度闸门异常（%s）→ 按 NEUTRAL 放行，不阻断主流程" % e]}


def _print_strength_abort(res):
    """硬中止时的人类可读输出：结论 + 指标 + **不通过的理由**（老罗：必须给理由）。"""
    qs = res.get("strength_gate") or {}
    m = qs.get("metrics") or {}
    md = res.get("meta") or {}
    L = []
    L.append("=" * 72)
    L.append(" %s %s   个股强度前置闸门：%s ⛔ 硬中止（不跑完整报告）"
             % (md.get("code"), md.get("name"), qs.get("verdict", "WEAK")))
    L.append("=" * 72)
    L.append(" 不满足「跑一下」前置条件 —— 只回强度结论，完整分析流程未执行。")
    if m:
        L.append(" 收盘/MA20      : %s / %s（站上MA20：%s）"
                 % (m.get("last_close"), m.get("ma20"), m.get("above_ma20")))
        L.append(" MA10/MA20      : %s / %s（MA10>MA20：%s）"
                 % (m.get("ma10"), m.get("ma20"), m.get("ma10_gt_ma20")))
        L.append(" MA20斜率       : %s%%" % m.get("ma20_slope"))
        L.append(" 近20日/5日收益 : %s%% / %s%%" % (m.get("ret20"), m.get("ret5")))
        L.append(" RS斜率(对宽基) : %s（leader：%s）   宽基状态：%s"
                 % (m.get("rs_slope"), m.get("leader"), qs.get("broad_state")))
    L.append(" 不通过的理由：")
    for r in (qs.get("reasons") or []):
        L.append("   - %s" % r)
    L.append("→ 结论：强度不达标，按纪律硬中止；如需强行分析加 --no-strength。")
    print("\n".join(L))


def _activity_fail(reason):
    return {"activity": None, "activity_label": None,
            "activity_divergent": False, "hard_gate": False,
            "reason": reason, "formula": ""}


def _merge_turns(base, extra):
    out = dict(base or {})
    for k, v in (extra or {}).items():
        if k not in out and v is not None:
            out[k] = v
    return out


def _last_turn_missing(bars, turns, bar_turnover):
    if not bars:
        return True
    return bar_turnover(bars[-1], turns) is None


def _scr_series_turns(scr, turnovers_of):
    if not isinstance(scr, dict) or scr.get("error"):
        return {}
    return turnovers_of(scr.get("series"))


def _scr_last_turn(bars, scr, turnovers_of, day_key):
    """筹码结果里的当日换手，只贴到同一天。没有 as_of 时沿用末根日期。"""
    if not bars or not isinstance(scr, dict) or scr.get("error"):
        return {}
    as_of = scr.get("as_of")
    last_d = bars[-1].get("d")
    if as_of and day_key(as_of) != day_key(last_d):
        return {}
    return turnovers_of([{"d": last_d, "turnover": scr.get("turnover")}])


def _cache_turns(code, turnovers_of):
    """同日筹码缓存里的换手。TTL 外的不算，避免拿过期盘中换手。"""
    try:
        import scr_chip as _SC
        path = _SC._cache_path(code)
        if not os.path.isfile(path):
            return {}, ""
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        if not _SC._cache_valid(payload, dt.datetime.now()):
            return {}, ""
        meta = payload.get("meta") or {}
        src = "tx" if meta.get("kline") == "tx" else "cache"
        return turnovers_of(payload.get("bars")), src
    except Exception:
        return {}, ""


def _pull_chip_turns(code, n, turnovers_of):
    """筹码取数：东财日线，失败再腾讯流通股本反算。不把 0 收进表。"""
    try:
        import scr_chip as _SC
    except Exception:
        return {}, ""
    try:
        bars, _name, _ff, meta = _SC.fetch_all_meta(
            code, n=n, use_cache=False, allow_fallback=True)
        src = "tx" if (meta or {}).get("kline") == "tx" else "chip"
        got = turnovers_of(bars)
        if got:
            return got, src
    except Exception:
        pass
    try:
        bars, _name = _SC.fetch_bars_tx(code, n=n)
        return turnovers_of(bars), "tx"
    except Exception:
        return {}, ""


def _tx_today_turn(code, bars, turnovers_of, day_key):
    """末根就是今天、日线仍缺换手时，用腾讯报价里的当日换手。不回填历史。"""
    if not bars:
        return {}
    if day_key(bars[-1].get("d")) != dt.date.today().isoformat():
        return {}
    try:
        import scr_chip as _SC
        _shares, turn = _SC.tx_float_shares(_SC.tx_symbol(code))
    except Exception:
        return {}
    return turnovers_of([{"d": bars[-1].get("d"), "turnover": turn}])


def _collect_turnovers(code, bars, scr):
    """换手优先级：日线字段 → 筹码序列 → 同日缓存 → 当日换手 → 筹码取数 → 今日报价。"""
    from gates.activity import bar_turnover, day_key, turnovers_of

    turns = turnovers_of(bars)
    src = "bar" if not _last_turn_missing(bars, turns, bar_turnover) else ""
    if src:
        return turns, src
    turns = _merge_turns(turns, _scr_series_turns(scr, turnovers_of))
    if not _last_turn_missing(bars, turns, bar_turnover):
        return turns, "scr"
    cached, cache_src = _cache_turns(code, turnovers_of)
    turns = _merge_turns(turns, cached)
    if not _last_turn_missing(bars, turns, bar_turnover):
        return turns, cache_src or "cache"
    turns = _merge_turns(turns, _scr_last_turn(bars, scr, turnovers_of, day_key))
    if not _last_turn_missing(bars, turns, bar_turnover):
        return turns, "scr"
    n = 120
    if bars:
        n = min(max(len(bars), 40), 160)
    pulled, pull_src = _pull_chip_turns(code, n, turnovers_of)
    turns = _merge_turns(turns, pulled)
    if not _last_turn_missing(bars, turns, bar_turnover):
        return turns, pull_src or "chip"
    turns = _merge_turns(turns, _tx_today_turn(code, bars, turnovers_of, day_key))
    if not _last_turn_missing(bars, turns, bar_turnover):
        return turns, "tx_quote"
    return turns, ""


def _cn_activity(code, bars, scr):
    """A 股股性活跃度。软约束；失败只记未知，不打断分析。

    价用战术日线（不复权）。换手先用日线上的换手字段；没有则用筹码序列、
    同日缓存、筹码取数（东财，失败走腾讯流通股本反算）。仍没有就明示缺换手，
    不把 0 当成换手。不改 recommend。
    """
    try:
        from gates.activity import assess
    except Exception as e:
        return _activity_fail("模块不可用：%s" % e)
    try:
        turns, src = _collect_turnovers(code, bars, scr)
        r = assess(bars, turnovers=turns or None)
    except Exception as e:
        return _activity_fail("计算失败：%s" % e)
    if r.get("activity") is not None and src == "tx":
        note = "换手来自腾讯备用源（成交量/当前流通股本反算）。"
        if note not in (r.get("reason") or ""):
            r["reason"] = (r.get("reason") or "") + note
    elif r.get("activity") is not None and src == "tx_quote":
        note = "换手来自腾讯报价当日换手。"
        if note not in (r.get("reason") or ""):
            r["reason"] = (r.get("reason") or "") + note
    r["turnover_src"] = src or None
    r["hard_gate"] = False
    return r


def _activity_line(block):
    try:
        from gates.activity import format_line
        return format_line(block)
    except Exception:
        return "股性活跃度：未知"


def analyze(code, account=None, peers=None, data_file=None, n=330,
            intraday=True, min_scale=5, name=None, theme=None,
            peer_names=None, no_cache=False, cash=None,
            auto_peers=True, auto_peer_n=5, scr=True,
            strength_gate=True, enrich=False):
    # ⚑ enrich 默认关：只由 CLI（--enrich 默认开）显式传 True。
    #   直接调 analyze() 的离线测试/回测脚本不会因此联网（测试不许 flaky，见 conftest）。
    # ★ 账户 / 现金口径一律从 account_config 现取（env > .env > DEFAULTS），
    #   不在签名里写 50000 —— 那是「代码写死」，改配置还得改代码。
    code = str(code).strip()
    # ★ 2026-09-22：市场分流（见 is_us_code）。
    is_us = is_us_code(code)
    if is_us:
        code = code.upper()
    if account is None:
        account = _AC.cfg()["us_account"] if is_us else _AC.cfg()["ash_account"]
    prefix = None if is_us else P.prefix_of(code)
    sym = code if is_us else prefix + code
    peer_names = peer_names or {}
    notes_all = []

    # 1) 日线
    if data_file:
        market_data = P.load_daily_snapshot(data_file)
        bars = list(market_data.get("bars") or [])
        src = "file:" + os.path.basename(data_file)
    else:
        if is_us:
            # 美股日线走 bars_source 三级链路（快照 → 缓存 → 网络），
            # 与 rule123 CLI / probe_us / 扫描器同一口径。
            q, notes = BS.us_quote(code, min_bars=max(n, 140),
                                   use_cache=not no_cache)
            notes_all += notes
            bars = list(q.get("bars") or [])
            src = q.get("src") or q.get("source") or "net"
            market_data = {
                "ticker": code, "code": code, "market": "US",
                "name": name or q.get("name") or code,
                "source": q.get("source") or src, "period": "day",
                "spot": q.get("spot"), "prev_close": q.get("prev_close"),
                "open": q.get("open"), "high": q.get("high"),
                "low": q.get("low"), "volume": q.get("volume"),
                "ohlc_basis": q.get("ohlc_basis"), "extended": q.get("extended"),
                "session": q.get("session"), "as_of": q.get("as_of"),
                "bars": bars,
            }
        else:
            bars, src, notes = BS.ash_bars(prefix, code, n=n,
                                           use_cache=not no_cache)
            notes_all += notes
            # 快照/缓存里常带 spot/prev/name，尽量复用
            snap = {}
            p = BS.find_snapshot(code)
            if p:
                try:
                    with open(p, encoding="utf-8") as f:
                        snap = json.load(f)
                except Exception:
                    snap = {}
            market_data = {
                "ticker": code, "code": code, "market": "CN",
                "name": name or snap.get("name") or code,
                "source": src, "period": "day",
                "spot": snap.get("spot") if snap.get("bars") else None,
                "prev_close": None, "open": None, "high": None, "low": None,
                "volume": None, "turnover": snap.get("turnover"),
                "bars": bars,
            }
    if not bars or len(bars) < 60:
        raise SystemExit("日线不足（拿到 %d 根）→ 无法定结构" % len(bars))

    # ★ 个股强度前置闸门（老罗 2026-10-15 定：前置判断；WEAK 硬中止、不跑完整
    #   报告，但必须给出不通过的理由）。A 股/美股同一套通用逻辑 —— quick_strength
    #   只用 bars + RS，宽基由 market_regime 按代码自动分流，不按市场重复实现。
    if strength_gate:
        qs = _strength_gate(code, bars, is_us=is_us,
                            name=name or market_data.get("name"))
        if qs.get("verdict") == "WEAK":
            return {
                "meta": {"code": code, "name": name or market_data.get("name"),
                         "market": "US" if is_us else "CN", "src": src,
                         "bars": len(bars), "abort": True},
                "aborted": True,
                "abort_reason": "strength_weak",
                "strength_gate": qs,
            }

    # 2) rule123 结构判定（走 evaluate，与 CLI 完全同源）
    # 美股 pullback 15m 收回确认：一次取数，按回踩所属美股交易日切片后透传 plan_entry 与 attach_to_analysis。
    pullback_bars_15m = None
    if is_us:
        try:
            from gates.pullback_setup import fetch_us_15m_bars_ex, prepare_us_15m
            m15_raw, m15_src, m15_errs = fetch_us_15m_bars_ex(code)
            if m15_src:
                notes_all.append("回踩15m源：%s%s" % (
                    m15_src, ("（降级：" + ",".join(m15_errs) + "）") if m15_errs else ""))
            elif m15_errs:
                notes_all.append("回踩15m取数失败：%s" % ",".join(m15_errs))
            pullback_bars_15m = prepare_us_15m(bars, m15_raw)
        except Exception as e:                    # noqa: BLE001
            notes_all.append("回踩15m取数失败：%s" % e)
        if not pullback_bars_15m:
            notes_all.append("回踩15m取数失败或为空：保持 pending_15m，不回退日线收")
    plan = R.evaluate(code, market_data, pullback_bars_15m=pullback_bars_15m)
    if not plan:
        raise SystemExit("结构判定失败：evaluate 返回空")
    # ★ 判不出买区（wait / 枢轴不足 / ERR）不是崩溃，但必须显式留痕 ——
    #   否则报告会拿一堆「没有买区的赔率」当结论用。
    plan_warn = None
    if plan.get("verdict") == "ERR":
        plan_warn = "结构判定报错：%s" % plan.get("reason")
    elif not (plan.get("buy_zone") or plan.get("mode")):
        plan_warn = ("结构判不出可执行买区（verdict=%s：%s）—— 本票当前应给「不参与 / 等」"
                     "结论；下方赔率表仅为压力位测算，不构成买点。"
                     % (plan.get("verdict"), plan.get("reason")))

    # 3) probe（量价研判 / 预案单 / 盘中通道）；只留返回 dict，文本丢弃
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if is_us:
            # 美股版：T+0 口径、盘前通道、盘中量能突变（probe_intraday.probe_us）
            probe_out = P.probe_us(code, account=account, min_scale=min_scale,
                                   market_data=market_data) or {}
        else:
            probe_out = P.probe(code, account=account, min_scale=min_scale,
                                market_data=market_data) or {}
    probe_txt = buf.getvalue()

    # 4) 补算
    closes = [b["c"] for b in bars]
    last = bars[-1]
    last_c = last["c"]
    atr_v = R.atr14(bars)
    # ★ 顶部标志 K 线「硬指标」（2026-09-25 老罗：单独提取作为硬指标，跑个股时避雷）——
    #   与 rule123 的 veto 同一套口径，但这里给的是**单票结论**（level / 退出码 / 仓位系数 /
    #   处置文案），终端摘要与 HTML 报告都读它，不各自解释 plan["top_signal"]。
    #   `live_last`：盘中末根未走完时不判「次日走弱」，否则盘中一探底就误报顶部确认。
    _ts_live = R.is_live_bar(bars, market="US" if is_us else "ASH")
    top_verdict = TS_TOP.top_verdict(bars, atr_v=atr_v, live_last=_ts_live,
                                     name=name or market_data.get("name"))
    z = plan.get("buy_zone") or {}
    # ★ 2026-10-29 修：把 stop_plan 的两档止损补回 buy_zone。
    #   rule123.attach_stops_targets 只在**部分**分支里回写 z["struct_stop"]/["hard_stop"]
    #   （第 2819 行附近），另有一些构造路径直接给 result["stop_plan"] 赋值（如 5816 行）
    #   而**不回写 z** ⇒ 这些票的 buy_zone 里根本没有这两个键（300244 实测确认）。
    #   后果有三，且都静默：
    #     ① entry_candidates 的「结构完整性闸门」（规则 21，老罗 2026-10-11 定：
    #        below 档买点必须 > struct_stop，否则＝接飞刀不生成）恒因
    #        struct_floor=None 而**完全失效** ⇒ 接飞刀档没被砍掉；
    #     ② _primary_pool 恒返回 [] ⇒ 推荐档永远回落到全矩阵，优先口径形同虚设；
    #     ③ exec_stop_of 退化成「只取 MA20」⇒ 缓冲带口径失真（本该在
    #        struct/hard/MA20 三者里取最低）。
    #   此处统一补键，让三个下游口径都拿到真实的结构/硬止损。
    _sp = plan.get("stop_plan") or {}
    for _k, _v in (("struct_stop", _sp.get("struct")),
                   ("hard_stop", _sp.get("hard")),
                   ("hard_trigger", _sp.get("trigger"))):
        if z.get(_k) is None and isinstance(_v, (int, float)):
            z[_k] = _v
    ma5 = R.sma(closes, 5)
    ema10 = R.ema(closes, 10)
    ma20 = R.sma(closes, 20)
    ma50 = R.sma(closes, 50)

    ma_info = []
    for nm, val, kind in (("MA5", ma5, "sma"), ("EMA10", ema10, "ema"),
                          ("MA20", ma20, "sma"), ("MA50", ma50, "sma")):
        ser = _cmp_series(bars, kind, 5 if nm == "MA5" else (10 if nm == "EMA10"
                                                            else (20 if nm == "MA20" else 50)))
        d = _dir_of(ser)
        ma_info.append({
            "name": nm, "value": _f(val), "dir": d,
            "dir_txt": "上行" if d > 0 else ("下行" if d < 0 else "走平"),
            "dist_pct": _pct(last_c, val),
            "hit1": tie_line_hits(bars, val, 0.01),
            "hit2": tie_line_hits(bars, val, 0.02),
            "hit3": tie_line_hits(bars, val, 0.03),
        })

    ups, downs = pivots_ladder(bars, atr_v, last_c)
    lv = structural_levels(bars)
    # ★ 补「近端墙」：pivots(w=3) 要求右侧有 3 根确认 → 最近 3 根内的高点永远进不了
    #   阶梯，而它常常正是最贴近买价的那道压力（如东材 9-17 的 55.50）。
    near_wall = lv["10"]["hi"]
    if near_wall and not any(abs(x["price"] - near_wall) < max(0.01, atr_v * 0.05)
                             for x in ups):
        ups.append({"date": lv["10"]["hi_date"], "price": _f(near_wall),
                    "dist_pct": _pct(near_wall, last_c),
                    "dist_atr": _f((near_wall - last_c) / atr_v, 2) if atr_v else None,
                    "near_wall": True})
    ups.sort(key=lambda x: x["price"])
    t1 = (plan.get("targets") or {}).get("target1")
    t2_engine = (plan.get("targets") or {}).get("target2")
    wall_far = lv["60"]["hi"] if lv["60"]["hi"] and (not t1 or lv["60"]["hi"] > t1) else None
    if wall_far is None and lv["20"]["hi"] > (t1 or 0):
        wall_far = lv["20"]["hi"]
    ath = lv["250"]["hi"]

    # ★ 2026-10-20 方案 A：目标阶梯 = 上枢轴（含 near_wall）∪ ATH ∪ 引擎 t1/t2。
    #   odds_matrix 据此按「每档买价 + 0.5×ATR 之上最近的墙」独立求目标，
    #   不再全票共用 wall_far（旧口径会让贴沿买入的 R→0）。
    walls = sorted({float(x["price"]) for x in ups if x.get("price") is not None}
                   | {float(v) for v in (t1, t2_engine, ath) if isinstance(v, (int, float))})
    anchors = stop_anchor_candidates(bars, plan, atr_v)
    entries = entry_candidates(bars, plan, probe_out, atr_v)
    odds = odds_matrix(entries, anchors, atr_v, t1, wall_far if wall_far else t2_engine,
                       last_c, walls=walls, engine_t1=t1)   # ★ 全修⑤ 报告与引擎同尺
    odds = annotate_odds(odds, z, atr_v, last_c)
    # ⚑ 判据必须同时满足「延伸」+「引擎判不可买（recommend is False）」：
    #   000034 那种「突破已延伸·只挂回踩单 22.61」仍 recommend=True（≤2ATR 可执行），
    #   只关向上档、保留回踩档 —— 用单一「延伸」判会把这种误伤成无推荐档。
    _no_chase = ("延伸" in str((plan or {}).get("verdict") or "")
                 and (plan or {}).get("recommend") is False)
    # ★ 2026-12-25：主引擎买入档位接入 gates/dip_buy.py 上升趋势回测
    #   （前一日双均线趋势无前视；挂 O×(1−d%)；买入到收盘亏>1%算失败）。
    #   ★ 老罗拍板 A +「盘前夜盘也算」：美股同样放开，且 24h 任意时段触及即成交；
    #     回测分母仍只用常规盘日线（历史无多年24×5分钟），盘前夜盘更低价属实盘额外便宜。
    #   ★ 2026-12-28 老罗定：档位禁止写死百分比，按个股细网格回测曲线自动选档
    #     （达标中取成交率最高为第一档，更深档中取成功率最高为第二档）。
    dip_bt, dip_plan = None, None
    _lc = bars[-1]["c"] if bars else None
    _cd = sorted(set(
        round((_lc - r["entry"]) / _lc * 100.0, 1)
        for r in odds if r.get("entry") is not None and 0 < r["entry"] < _lc
    )) if _lc else []
    try:
        from gates import dip_buy as _dip_buy
        _dd = sorted(set(list(_dip_buy.GRID_DIPS) + _cd))
    except ImportError:
        _dd = sorted(set([1.0, 1.5, 2.0, 2.5, 3.0] + _cd))
    paused = bool(plan.get("execution_block"))
    if not paused:
        dip_bt = dip_backtest_of(bars, dips=_dd, us=is_us)
        attach_dip_bt(odds, dip_bt, _lc, us=is_us)
    if dip_bt and dip_bt.get("ok"):
        try:
            from gates import dip_buy as _dip_buy
            dip_plan = _dip_buy.split_plan(
                open_px=None, bt=dip_bt,
                stop=z.get("struct_stop"), us=is_us)
            # ★ 美股 24h：把 Nasdaq 真实观测时段低点套到自动定档价上，
            #   给出「盘前/夜盘更低价优先捡」的实际成交价；无观测不臆造。
            if is_us and dip_plan and dip_plan.get("ok"):
                _lows = _dip_buy.session_lows_from_quote(market_data)
                _base = market_data.get("open") or _lc
                if _lows and _base:
                    _dp = dict(dip_plan)
                    _dp["open"] = _base
                    for _t in _dp.get("tranches") or []:
                        _t["buy"] = round(_base * (1 - _t["dip_pct"] / 100.0), 3)
                    _dp["extended"] = _dip_buy.extended_buy_plan(_dp, _lows)
                    dip_plan = _dp
        except ImportError:
            pass
    rec = None if paused else pick_recommend(odds, z, bars=bars, us=is_us, no_chase=_no_chase,
                         dip_bt=dip_bt)
    # ★ 深度 review P0 修（2026-11-05）：向上突破跟单档（与向下回踩档并列）。
    # ★ 2026-12-17（老罗拍板）：美股也产出 rec_up —— 旧版 `is_us` 硬关成 None，
    #   致 LSCC 12-14「不回踩怎么办」只在 notes 文本里、没进决策字段而踏空 +10.9%。
    #   美股走专用选档（可 buy-stop 预挂、正常仓位），A 股维持原逻辑。
    # ★ 2026-11-19：A 股引擎判「突破已延伸·不追」时向上档一并关闭 ——
    #   94.86 那种「再涨 3% 追」与「突破段已走完」冲突（正是追高）。美股不走此关：
    #   禁追场景恰恰需要「不回踩」的向上突破路径，与本档语义一致（见函数 docstring）。
    rec_up = None if paused else (
        _pick_recommend_us_up(odds, z, bars, last_c, t1, atr_v) if is_us else
        (None if _no_chase else _pick_recommend_cn_up(odds, z, bars, last_c, t1, atr_v))
    )
    touch_px = None
    if rec and rec.get("entry") is not None and rec["entry"] < last_c:
        touch_px = rec["entry"]
    if touch_px is None:
        line = (plan.get("ma_ride") or {}).get("line")
        if line is None:
            line = (z or {}).get("level")
        if line is not None and line < last_c:
            touch_px = line
    touch = None if paused else limit_touch_rate(bars, touch_px)
    if rec is not None and touch:
        rec["touch_rate"] = touch["pct"]
        rec["touch_px"] = touch["px"]
    # ★ 股数一律走引擎自己的风险预算法（ash_lots）——别在这里另写一套：
    #   它同时受「账户 × risk_pct / 每股风险」与「单笔金额硬顶 ash_single_cap」约束，
    #   并按最小申报单位取整（科创板 200 起 1 股递增）。自成一套迟早与引擎走偏。
    if rec:
        # ★ 仓位分母统一到「实际执行的止损腿」（见 sizing_stop_of 的注释）。
        #   原来直接用 `rec["stop"]`（矩阵原始锚），与 probe 预案单口径不同 → 两个股数。
        _sz_stop, _sz_basis = sizing_stop_of(rec, z)
        rec["stop_sizing"] = _f(_sz_stop)
        rec["stop_sizing_basis"] = _sz_basis
        rec["risk_sizing"] = (_f(rec["entry"] - _sz_stop, 2)
                              if isinstance(_sz_stop, (int, float)) else None)
        if (rec["risk_sizing"] is not None and rec.get("stop") is not None
                and abs(_sz_stop - rec["stop"]) > 1e-9):
            rec["qty_note"] = (
                "股数按 %s 计（每股风险 %s）；赔率列的账面止损 %s 未计 gap/噪声带，"
                "只用于排序、不用来算股数（否则超配）。"
                % (_sz_basis, rec["risk_sizing"], rec["stop"]))
        _rp = P.US_RISK_PCT if is_us else P.ASH_RISK_PCT
        if is_us:
            # ★ 美股：1 股起（无整手约束）、T+0。股数走 probe_intraday.us_lots
            #   （账户 × US_RISK_PCT ÷ 每股风险，再用「账户 / 价格」夹上限）。
            #   传了 cash 再用真实可用现金夹一次 —— 账户总额 ≠ 能动用的钱。
            rec["qty"] = P.us_lots(account, rec["entry"], _sz_stop)
            if rec["qty"] and cash is not None:
                room = int(cash / rec["entry"]) if rec["entry"] else 0
                rec["qty"] = min(rec["qty"], max(0, room))
        else:
            #   ★ cash（真实可用现金）传入时作为单笔金额上限：**账户总额 ≠ 能动用的钱**。
            #     持续持仓的账户上两者能差一半（688152：账户 5 万，已持 21,574 元，
            #     可用现金只有 28,426 元），不传就会算出「钱不够的股数」。
            #   ★ 2026-09-22 修：原来直接 `cap_amt=cash` —— 现金 > 单笔绝对额硬顶时
            #    会把 5 万硬顶整个顶掉（_cap 变成现金本身）。必须「现金与硬顶取小」。
            _cap = single_cap_with_cash(account, cash)
            rec["qty"] = P.ash_lots(account, rec["entry"], _sz_stop, code,
                                    cap_amt=_cap)
        scale = (plan or {}).get("size_scale_lifecycle")
        if isinstance(scale, (int, float)) and 0 < float(scale) < 1 and rec.get("qty"):
            scaled = int(rec["qty"] * float(scale))
            if not is_us:
                scaled = P.ash_round_qty(scaled, code)
            rec["qty"] = scaled or 0
            rec["size_scale_applied"] = float(scale)
        rec["amount"] = _f((rec["qty"] or 0) * rec["entry"], 0)
        rec["pct_account"] = _f(rec["amount"] / account * 100, 1) if account else None
        rec["cash"] = cash
        rec["pct_cash"] = _f(rec["amount"] / cash * 100, 1) if cash else None
        rec["risk_amt"] = _f((rec["qty"] or 0) * (rec["risk_sizing"] or rec["risk"]), 0)
        rec["risk_warning"] = P.ash_risk_warning(account, rec["entry"], _sz_stop,
                                                 rec["qty"], risk_pct=_rp) if rec["qty"] else None
        # ★ 与 probe 预案单对账：同价位 + 同止损腿 ⇒ 必须同股数。不一致就地报出来，
        #   别让报告里出现两个数字（2026-09-22 用户提出的口径问题）。
        _po = (probe_out or {}).get("pre_order") or {}
        if (rec["qty"] and _po.get("qty") and _po.get("limit") is not None
                and abs(_po["limit"] - rec["entry"]) < 0.005):
            rec["qty_probe"] = _po["qty"]
            if int(_po["qty"]) != int(rec["qty"]):
                notes_all.append(
                    "⚠ 仓位口径不一致：赔率档 %s 股 vs 预案单 %s 股（同一入场 %s）"
                    % (rec["qty"], _po["qty"], rec["entry"]))
        # ★ 分母落在噪声带内时，**把「按收盘轨实亏」的口径也算出来**（只标注，不静默改口径）。
        #   硬止损距买区下沿 <0.3×ATR（hard_noise）时，它更像是「报警线」而不是可执行的
        #   离场线：688428 实测硬止损 29.91 距买区下沿仅 0.05×ATR，而当天振幅 2.23 元
        #   ⇒ 757 股按 29.91 算风险正好 749 元（=预算），但若真按收盘轨 29.14 走，
        #   同样 757 股要亏 1,332 元（1.8×预算）。报告里那句「925 股已放弃」就是
        #   人工替引擎兜的这一段。现在引擎直接给出「按收盘轨应降到几股」。
        _st = z.get("struct_stop")
        if (z.get("hard_noise") and rec.get("qty") and isinstance(_st, (int, float))
                and _sz_stop is not None and _st < _sz_stop and rec["entry"] > _st):
            rec["qty_if_struct"] = (
                P.us_lots(account, rec["entry"], _st) if is_us else
                P.ash_lots(account, rec["entry"], _st, code,
                           cap_amt=single_cap_with_cash(account, cash)))
            if rec["qty_if_struct"] and rec["qty_if_struct"] < rec["qty"]:
                _loss = (rec["entry"] - _st) * rec["qty"]
                rec["qty_note"] = (rec.get("qty_note") or "") + (
                    " ⚠ 但硬止损 %s 落在噪声带内（距买区下沿 %s×ATR，等于没有）："
                    "若改按收盘轨 %s 结算，同样 %s 股会亏 %s 元 ≈ 预算的 %.1f 倍 "
                    "⇒ 建议降到 %s 股。"
                    % (round(_sz_stop, 2), z.get("hard_dist_atr"), round(_st, 2),
                       rec["qty"], "%d" % _loss,
                       (_loss / (account * _rp)) if account else 0, rec["qty_if_struct"]))
    # ★ 2026-12-17：向上突破跟进档（rec_up）算正常仓位 —— 老罗拍板「正常仓位、
    #   不搞半仓试错」。用本档自己的 entry / 执行止损，走与 rec 同一套 us_lots /
    #   ash_lots 风险预算法；现金与单笔硬顶同样夹一次，避免「只给价不给股数」。
    if rec_up and rec_up.get("entry") is not None:
        _up_stop = rec_up.get("exec_stop") or rec_up.get("stop")
        _up_stop, _up_basis = sizing_stop_of(rec_up, z)
        rec_up["stop_sizing"] = _f(_up_stop)
        rec_up["stop_sizing_basis"] = _up_basis
        rec_up["risk_sizing"] = (_f(rec_up["entry"] - _up_stop, 2)
                                 if isinstance(_up_stop, (int, float)) else None)
        _up_rp = P.US_RISK_PCT if is_us else P.ASH_RISK_PCT
        if is_us:
            rec_up["qty"] = P.us_lots(account, rec_up["entry"], _up_stop)
            if rec_up["qty"] and cash is not None:
                _room = int(cash / rec_up["entry"]) if rec_up["entry"] else 0
                rec_up["qty"] = min(rec_up["qty"], max(0, _room))
        else:
            rec_up["qty"] = P.ash_lots(account, rec_up["entry"], _up_stop, code,
                                       cap_amt=single_cap_with_cash(account, cash))
        if isinstance(scale, (int, float)) and 0 < float(scale) < 1 and rec_up.get("qty"):
            _us = int(rec_up["qty"] * float(scale))
            if not is_us:
                _us = P.ash_round_qty(_us, code)
            rec_up["qty"] = _us or 0
            rec_up["size_scale_applied"] = float(scale)
        rec_up["amount"] = _f((rec_up["qty"] or 0) * rec_up["entry"], 0)
        rec_up["pct_account"] = _f(rec_up["amount"] / account * 100, 1) if account else None
        rec_up["risk_amt"] = _f((rec_up["qty"] or 0) * (rec_up["risk_sizing"] or 0), 0)
    # ★ 深度 review P0 修（2026-11-05）：R 单一真源 —— 展示 R 用「实际执行止损腿」
    #   （stop_sizing / risk_sizing，与仓位同源）重算，不再用矩阵账面止损撑出两套 R。
    #   回测：34.8% 的推荐档 exec_stop 偏离 >5% ⇒ 同一份报告两套止损 / 两套 R（薄止损假赔率）。
    #   原地改 rec（不复制），保持与 odds 共享对象的身份，表格高亮仍命中。
    if rec and rec.get("stop_sizing") is not None and rec.get("risk_sizing"):
        _sz = rec["stop_sizing"]; _rk = rec["risk_sizing"]
        _t1u = rec.get("t1_used"); _t2u = rec.get("t2_used")
        if _t1u and rec["entry"] > _sz:
            rec["stop"] = round(_sz, 2)
            rec["risk"] = round(_rk, 2)
            rec["risk_atr"] = round(_rk / atr_v, 2) if atr_v else rec.get("risk_atr")
            rec["r1"] = round((_t1u - rec["entry"]) / _rk, 2)
            rec["r2"] = round((_t2u - rec["entry"]) / _rk, 2) if _t2u else None
            rec["r1_basis"] = (rec.get("r1_basis") or "t1") + "·R按执行止损重算(同源)"
    # ★ 主表口径：止损统一取引擎结构锚（ma_reclaim_break 取 MA5、其他战法多为 EMA10，以 z["struct_stop"] 为准，不写死 EMA10）——
    #   全矩阵 70+ 行走附录，主表只留「一个入场一行」，否则表格没法读。
    struct_stop = z.get("struct_stop")
    odds_primary = [r for r in odds
                    if struct_stop is not None and abs(r["stop"] - struct_stop) < 0.005]
    odds_primary.sort(key=lambda r: -(r["r1"] if r["r1"] is not None else -999))

    # 5) 分时
    intra = None
    mint = []

    # 6) 同行（并发取日线；非法 A 股代码仍跳过；完成后按 d20 排序，与串行结果一致）
    def _peer_one(pc):
        pcode = pc if isinstance(pc, str) else pc.get("code")
        pname = (peer_names or {}).get(pcode) or (
            pc.get("name") if isinstance(pc, dict) else None)
        if is_us:
            try:
                return peer_row_us(str(pcode).upper(), pname)
            except Exception as e:
                return {"code": pcode, "name": pname or pcode, "error": str(e)}
        if not (str(pcode).isdigit() and len(str(pcode)) == 6):
            return None
        try:
            return peer_row(P.prefix_of(str(pcode)), str(pcode), pname)
        except Exception as e:
            return {"code": pcode, "name": pname or pcode, "error": str(e)}

    peer_list = list(peers or [])
    # ★ 自动补同板块对照（2026-10-10）：只有显式 --peers 为空时才补，
    #   手工给的优先级更高 —— 自动结果永远不覆盖人工选择。
    auto_theme = None
    if not peer_list and auto_peers and not is_us:
        # ★ 老罗 2026-11-25：同行/板块一律取「市场实际炒作概念」（自维护映射表），
        #   不用东财行业。反例：宝丽迪 300905 申万行业是「其他化学纤维」⇒ 东财同行
        #   给的是中复神鹰/吉林碳谷（碳纤维），而市场炒的是光刻胶 ⇒ 整张对照表取错。
        _sec_m, _mem_m = None, []
        try:
            from gates.sector_rs import sector_of as _sector_of_m
            from gates.sector_rs import fetch_closes as _fetch_closes_m
            _sec_m, _mem_m = _sector_of_m(code)
        except Exception:                       # noqa: BLE001
            _sec_m, _mem_m = None, []
        if _sec_m and len(_mem_m) > 1:
            auto_theme = _sec_m
            _cl_m, _ = _fetch_closes_m([c for c in _mem_m if c != code])
            _sl = {}
            for _c, _seq in _cl_m.items():
                if len(_seq) >= 21 and _seq[-21][1] > 0:
                    _sl[_c] = _seq[-1][1] / _seq[-21][1] - 1.0
            _pick = sorted(_sl.items(), key=lambda kv: -kv[1])[:auto_peer_n]
            _names = {}
            _db = os.path.join(HERE, "data", "screener.db")
            if _pick and os.path.exists(_db):
                try:
                    import sqlite3 as _sq
                    _con = _sq.connect(_db)
                    _q = ",".join("?" * len(_pick))
                    for _c, _n in _con.execute(
                            "select code,name from stocks where code in (%s)" % _q,
                            [x[0] for x in _pick]):
                        _names[_c] = _n
                    _con.close()
                except Exception:               # noqa: BLE001
                    _names = {}
            peer_list = [{"code": c, "name": _names.get(c, c)} for c, _ in _pick]
            for c, _ in _pick:
                peer_names.setdefault(c, _names.get(c, c))
            notes_all.append(
                "同行对照自动补：按炒作板块[%s] 取 20 日最强 %d 只（映射表口径，非东财行业）"
                % (auto_theme, len(peer_list)))
        else:
            auto_theme, _acodes = auto_peer_codes(code, limit=auto_peer_n)
            if _acodes:
                peer_list = [{"code": c, "name": nm} for c, nm in _acodes]
                for c, nm in _acodes:
                    peer_names.setdefault(c, nm)
                notes_all.append("同行对照自动补：板块[%s] 取 %d 只（东财行业口径：映射表未覆盖本票）"
                                 % (auto_theme, len(_acodes)))
            else:
                notes_all.append("同行对照自动补失败（板块成分取不到），对照表为空")
    peer_rows = []
    if peer_list or not is_us or enrich:
        # 同行仍参与板块退潮闸。估值和前复权日线不依赖同行结果。
        def fetch_adjusted():
            from gates.wyckoff_stage import fetch_bars
            return fetch_bars(code, n=640)

        def fetch_context():
            import context_enrich as CE
            return CE.enrich(code, basis_date=last["d"])

        def fetch_chip():
            import scr_chip
            return scr_chip.analyze(code)

        with cf.ThreadPoolExecutor(max_workers=min(len(peer_list), PEER_WORKERS) + 5) as ex:
            if enrich:
                context_job = ex.submit(fetch_context)
            if not is_us:
                import ash_market
                valuation_job = ex.submit(FM.fetch_ash_valuation, ash_market.em_secid(code))
                adjusted_job = ex.submit(fetch_adjusted)
                if scr:
                    chip_job = ex.submit(fetch_chip)
                if intraday:
                    minute_job = ex.submit(P.kline, sym, min_scale, 144)
            for row in ex.map(_peer_one, peer_list):
                if row:
                    peer_rows.append(row)
    peer_rows.sort(key=lambda r: -(r.get("d20") or -999))
    if intraday and not is_us:
        try:
            mint = minute_job.result()
        except Exception as e:
            notes_all.append("分时取数失败：%s" % e)
        if mint:
            intra = intraday_review(mint, bars, atr_v)

    valuation = None
    if not is_us:
        # ⚠ 统一走 ash_market（920 北交所 secid 前缀 0；旧口径给 "1." ⇒ 东财返空）
        try:
            valuation = valuation_job.result()
        except Exception as e:
            valuation = {"error": str(e)}
        # 联网估值不可得（报错/空）时，用本地财报快照自算兜底 —— 口径见 valuation_pe.py
        # 场景：小盘/次新股无卖方覆盖 + 东财接口失败，valuation 长期为空 ⇒ 报告交白卷
        if (not valuation) or valuation.get("error"):
            try:
                import valuation_pe as _VP
                _loc = _VP.estimate(code, close=last_c)
            except Exception:
                _loc = None
            if _loc:
                valuation = {
                    "src": "valuation_pe.py 本地自算（联网估值不可得，口径见脚本头部）",
                    "error": valuation.get("error") if isinstance(valuation, dict) else "接口返空",
                    "market_cap": _loc["mkt_cap"] * 1e8,
                    "float_cap": (_loc.get("float_mkt_cap") or 0) * 1e8,
                    "pe_dynamic": _loc["mid"]["pe"],
                    "pe_static": None, "pe_ttm": None, "pb": None,
                    "local": _loc,
                }

    vp20 = volprice_20d(bars)

    # ★ 板块名取「市场实际炒作概念」优先（老罗 2026-11-25：宝丽迪炒光刻胶，报告却取化学纤维）。
    #   优先级：--theme（人工）> 自维护映射表（按炒作概念归集）> 东财板块（行业口径，易取错）。
    #   理由：申万行业「化学纤维」不是可交易主线，用它判板块 D0 / RS 排位会整体失真。
    _map_theme = None
    if not is_us:
        try:
            from gates.sector_rs import sector_of as _sector_of
            _map_theme = _sector_of(code)[0]
        except Exception:                       # noqa: BLE001
            _map_theme = None

    out = {
        "meta": {
            "generator": "battle_analyze.py v%s" % VERSION,
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "code": code, "sym": sym, "market": "US" if is_us else "CN",
            "name": name or market_data.get("name") or code,
            # 板块名：显式 --theme 优先；否则用自动对照查到的板块（供叠加概率板块层用）
            "theme": theme or _map_theme or auto_theme,
            "theme_auto": (None if theme else auto_theme),
            "theme_map": _map_theme,
            "theme_source": ("manual" if theme
                             else ("sector_map" if _map_theme
                                   else ("em" if auto_theme else None))),
            "basis_date": last["d"],
            "basis_close": _f(last_c),
            "prev_close": _f(bars[-2]["c"]) if len(bars) > 1 else None,
            "src": src, "bars": len(bars),
            "first_bar": bars[0]["d"], "last_bar": last["d"],
            "account": account,
            "cash": cash,
            "risk_pct": P.US_RISK_PCT if is_us else P.ASH_RISK_PCT,
            "lot": 1 if is_us else P.first_lot_of(code),
            "fetch_notes": notes_all,
            "plan_ok": plan_warn is None,
            "plan_warning": plan_warn,
        },
        "plan": plan,
        "valuation": valuation,
        "top_verdict": top_verdict,
        "probe": probe_out,
        "struct": {
            "atr14": _f(atr_v, 3),
            "atr_pct": _f(atr_v / last_c * 100, 2) if atr_v else None,
            "ma": ma_info,
            "levels": lv,
            "range_change": range_change(bars),
            "percentile": percentile(bars, last_c),
            "pivots_up": ups,
            "pivots_down": downs,
            "volprice20": vp20,
            "tie_line_verdict": tie_line_check(z, ma_info),
        },
        "targets": {"t1": _f(t1), "t2_engine": _f(t2_engine),
                    "wall_far": _f(wall_far), "ath": _f(ath),
                    "sea_sky": bool(z.get("sea_sky")),
                    "measured_kind": z.get("measured_kind"),
                    "no_room_above": bool(z.get("no_room_above")),
                    "rr_target1": (plan.get("targets") or {}).get("rr_target1")},
        "anchors": anchors,
        "entries": entries,
        "odds": odds,
        "odds_primary": odds_primary,
        "odds_recommend": rec,
        "dip_backtest": dip_bt,
        "dip_plan": dip_plan,
        "rec_up": rec_up,
        "odds_top": odds[0] if odds else None,
        "intraday": intra,
        "peers": peer_rows,
        "probe_text": probe_txt,
    }
    # ★ 深度 review P1 修（2026-11-05）：板块龙头退潮硬闸门（虎口夺食）在**引擎层**落地 ——
    #   之前 sector_risk 只写字段 + 报告红卡，决策链零消费者 ⇒ 闸门名存实亡。
    #   avoid（板块大跌 / 龙头严重异动）→ 引擎直接把 recommend / rec_up 置空（后排禁买）。
    #   与 notes.sector_risk 取**最严**者（notes 不能把硬闸门降级；取严不取宽）。
    try:
        from gates.sector_check import sector_risk_of as _sector_risk_of
        _sector = _sector_risk_of(code, out)
    except Exception as e:                      # noqa: BLE001
        _sector = {"risk": "unknown", "reason": "板块检查失败：%s" % e}
    _sector_avoid = (_sector.get("risk") == "avoid")
    if _sector_avoid:
        if rec is not None:
            notes_all.append("⛔ 板块龙头退潮（虎口夺食）硬闸门：后排禁买，recommend 已置空")
        # 闸门前原值留档：报告仍要能显示「为什么不做 + 原可挂档在哪」，
        # 回归测试也用它验证赔率链本身没被闸门改动（老罗 2026-11-25）。
        out.setdefault("odds_recommend_pre_gate", rec)
        out.setdefault("rec_up_pre_gate", rec_up)
        rec = None
        rec_up = None
        out["odds_recommend"] = None
        out["rec_up"] = None
        # 清掉已写的「仓位口径不一致」提示（已不交易，提示无意义）
        notes_all = [x for x in notes_all if "仓位口径不一致" not in x]
    out["sector_risk"] = _sector
    from gates.cup_handle import cup_handle
    out["cup_handle"] = cup_handle(bars[:-1] if _ts_live else bars)
    # 回踩以 Martin Luk 为准：plan_entry 已接管主买点，这里同步审计字段。
    try:
        from gates.pullback_setup import attach_to_analysis as _attach_pb
        if plan.get("pullback_setup") and plan.get("pullback_authority") == "martin_luk":
            out["pullback_setup"] = plan["pullback_setup"]
        else:
            _attach_pb(out, bars, market=("US" if is_us else "CN"),
                       bars_15m=pullback_bars_15m)
    except Exception as e:                      # noqa: BLE001
        out["pullback_setup"] = {"eligible": False, "error": "%s: %s" % (
            type(e).__name__, e)}
    try:
        from gates.us_fixed_risk import (
            ashare_close_stop_rule, us_15m_reclaim_rule)
        out["execution_rule"] = (us_15m_reclaim_rule() if is_us
                                 else ashare_close_stop_rule())
    except Exception as e:                      # noqa: BLE001
        out["execution_rule"] = {"error": "%s: %s" % (type(e).__name__, e)}
    # ★ 板块内 RS 排位 —— 老罗 2026-12-04 改口径：RS 从「选股必要条件」降为**排序参考**，
    #   deny（后排）不再撤 odds_recommend，只标 note + rs_back_row=True，交给排序器排先后。
    #   实测依据见 gates/sector_rs.py docstring（57 板块 807 只 / 296 交易日）：
    #   板块内后 40% 组超额 −0.58%/−0.68%（趋势票池内）⇒ 后排确实要回避，
    #   但方式是「排序靠后」而非「一票否决」（前排无正 alpha，RS 不配当硬闸）。
    #   ⚑ 硬闸现为威科夫 + 双均线；「虎口夺食」（板块龙头退潮） veto 另算、仍有效。
    try:
        from gates.sector_rs import assess as _rs_assess
        out["sector_rs"] = _rs_assess(
            code, name=name or market_data.get("name"),
            market=("US" if is_us else "CN"),
            asof=(out.get("meta") or {}).get("basis_date"))
    except Exception as e:                      # noqa: BLE001
        out["sector_rs"] = {
            "code": code, "computable": False, "verdict": "unknown",
            "tier": "unknown", "tier_cn": "未定位",
            "action_cn": "RS 计算失败：%s" % e,
            "reasons": ["RS 计算失败，不因此否决（与算不出的数据同纪律）"],
            "is_gate": True,
        }
    # ★ 老罗 2026-12-04：RS 从「必要条件闸门」降为**排序参考**，不再撤推荐档。
    #   原行为：verdict==deny ⇒ rec/rec_up 置空（一票否决）；
    #   新行为：只写 note 标注「板块内 RS 后排·排序靠后」，推荐档保留，
    #   由排序器（gen_pass_list.rs_tier_of）按 RS 档位决定先后，而非否决。
    #   ⚑ 威科夫派发、均线 P3/P4 仍是硬闸，不受本改动影响。
    _rs_back = (out["sector_rs"].get("verdict") == "deny")
    if _rs_back:
        _rs = out["sector_rs"]
        if rec is not None or rec_up is not None:
            notes_all.append(
                "⚠ 板块内 RS 后排（%s 第 %s/%s 名）——排序参考、不作硬闸："
                "仍在候选内但排位靠后，是否开仓由威科夫+双均线硬闸与盘中扳机定"
                % (_rs.get("sector") or "板块", _rs.get("rank"), _rs.get("n_ranked")))
        out["rs_back_row"] = True
    # ★ 2026-10-14 筹码面（scr_chip.py）：SCR 集中度 / 底部锁仓 / 主力成本。
    #   老罗要求「完整报告必须带筹码面结论、且放最前」⇒ 在引擎层就落地，报告只负责渲染。
    #   ⚠ 只支持 A 股（东财换手率口径）；美股与 --no-scr 一律记 None，报告层据此出占位说明。
    #   ⚠ 失败不得影响主流程（筹码面是增强项，不是闸门）。
    if scr and not is_us:
        try:
            out["scr"] = chip_job.result()
        except Exception as e:                  # noqa: BLE001
            out["scr"] = {"error": "%s: %s" % (type(e).__name__, e)}
    else:
        # ⚑ 显式标记「本次主动跳过」：否则报告层的 A 股现算兜底会把 --no-scr 的提速意图
        #   悄悄抵消（老罗要的是**明示**，不是静默补算 —— 静默＝读者以为跑过了）。
        out["scr"] = None
        if not is_us:
            out["scr_skipped"] = True
    # ★ 2026-10-16 交付层（Grok 建议4 + 盟固利 301487 教训）：最终「等/不做」
    #   必须写明来源 —— 同一句「不做」可能来自 probe、可能来自闸门，不写清就以为引擎漏判。
    #   ⚑ 2026-11-25 老罗定：筹码退出闸门 ⇒ 这里改挂**新闸门两条必要条件**
    #   （板块 RS / 威科夫），不再出现「筹码闸」字样。
    _vsrc = []
    _po = out.get("probe") or {}
    _po_pre = _po.get("pre_order") or {}
    if _po.get("recommend"):
        _vsrc.append("probe 预案可买（限价 %s / 硬止损 %s）"
                     % (_po_pre.get("limit"), _po_pre.get("stop_hard")))
    else:
        _vsrc.append("probe 预案不可买（%s）"
                     % (_po.get("note") or _po.get("mode") or ""))
    for _w in (_po.get("wait_source") or []):
        _vsrc.append(_w)
    # ★ 盘中通道先手仓并列展示（2026-10-16 老罗口径）：预案层 wait ≠ 无可执行
    #   动作。没有这一行，③（振幅按 ATR）放行的先手仓到不了报告首屏 ——
    #   「每次都不买/踏空」的交付层根因。插在预案行之后、wait 原因之前。
    _ia_act, _ia_src = intraday_action_from_probe(_po)
    if _ia_src:
        _vsrc.insert(1, _ia_src)
    # ★ 新闸门来源（老罗 2026-11-25）：板块 RS + 威科夫，取代原「筹码闸」那一行。
    _rs_d = out.get("sector_rs") or {}
    if _rs_d:
        _rk = ("（%s 第 %s/%s 名）" % (_rs_d.get("sector"), _rs_d.get("rank"),
                                    _rs_d.get("n_ranked"))) if _rs_d.get("rank") else ""
        _vsrc.append("板块RS：%s%s" % (_rs_d.get("tier_cn") or "未定位", _rk))
    _wy_d = out.get("wyckoff") or {}
    if _wy_d.get("stage_cn"):
        _vsrc.append("威科夫：%s" % _wy_d["stage_cn"])
    _scr_d = out.get("scr") or {}
    if _scr_d and not _scr_d.get("error"):
        # ⚑ 位置闸（老罗 2026-10-27）：现价离主力成本区太远 ⇒ 追高、赔率被吃光。
        #   提示级（**不改 recommend**）；闸门单一真源 screener/filters.py。
        #   与 gen_pass_list / q3_filter 同一口径 ⇒ 报告层与名单层不会打架。
        try:
            from screener import filters as _F
            _mc = _scr_d.get("main_cost")
            _spot = None
            try:
                _spot = (bars[-1] or {}).get("c") if bars else None
            except Exception:
                _spot = None
            if not _spot:
                _spot = (out.get("market_data") or {}).get("spot")
            if _mc and _spot:
                _dev = _F.dev_main_pct(_spot, _mc)
                if _dev is not None:
                    _vsrc.append("位置闸：现价 %.2f 距主力成本 %.2f 偏离 %+.1f%% ⇒ %s"
                                 % (_spot, _mc, _dev,
                                    "✅未脱离成本区" if _dev < _F.HIGH_DEV_LIMIT
                                    else "⛔高位·脱离成本区（追高风险大）"))
        except Exception:
            pass
    _tv_d = out.get("top_verdict") or {}
    if _tv_d.get("level") in ("block", "alert"):
        _vsrc.append("顶部形态：%s %s" % (_tv_d.get("level"),
                                        _tv_d.get("pattern_cn") or ""))
    out["verdict_source"] = _vsrc
    # ★ 盘中先手仓结构化字段（report_render 首屏结论用）：预案 wait 时
    #   首屏改演「盘中先手 1/3 仓」而不是「不做」—— 老罗 2026-10-16 口径。
    if _ia_act:
        out["intraday_action"] = _ia_act
    # ★ 名字兜底：日线快照里常不带 name，报告 H1 会退化成 6 位代码（688543 已踩）。
    #   scr_chip 走东财 kline、一定带名字 ⇒ 拿到了就补上，不额外发请求。
    if not is_us and out.get("scr") and not out["scr"].get("error"):
        _nm = out["scr"].get("name")
        if _nm and (not out["meta"].get("name") or out["meta"]["name"] == code):
            out["meta"]["name"] = _nm
    # ★ 股性活跃度（A 股软约束）。换手走筹码缓存里的东财流通换手，价用战术日线。
    #   僵尸 / 高价压制 / 价升活降只提示，不改 recommend，也不进战法扫描。
    if is_us:
        out["activity"] = {
            "activity": None, "activity_label": None,
            "activity_divergent": False, "hard_gate": False,
            "reason": "美股不适用", "formula": "",
        }
    else:
        out["activity"] = _cn_activity(code, bars, out.get("scr"))
    # ★ 2026-10-14 突破有效性闸门（gates/breakout_hold.py）：老罗三条铁律。
    #   ⚑⚑ **突破买法复核的参照物只能是突破位，不许换成均线**（301087 可孚医疗教训）。
    #   ⚑ **突破位守住 ≠ 突破有效**：还要查突破阳/涨停实体有没有被吃完（600882 妙可蓝多教训）。
    #   ⚑ 失败不得影响主流程（增强项，不是闸门）。
    if not is_us:
        try:
            import breakout_hold as _BH
            # ⚠ auto_level 默认返回 **(price, kind) 二元组**（kind 供报告标明突破位来源：
            #   正在压的未破沿 / 刚被破的沿）。**必须解包**，整包传给 check_breakout_edge
            #   会让 `close >= level` 炸成 "float vs tuple"（2026-10-15 002244/600830 实测）。
            # ⚑ 2026-11-30 修：with_next=True 返回三元组，第三项是「上方未破压力价」；
            #   kind="pressing" 时 price=None ⇒ 判「尚未突破」，不再拿未破压力算「跌破」。
            _lvl, _lvl_kind, _next_res = _BH.auto_level(bars, with_next=True)
            _e = _BH.check_breakout_edge(bars, _lvl, level_kind=_lvl_kind)
            if _lvl_kind:
                _e["level_kind"] = _lvl_kind
            if _next_res:
                _e["next_resistance"] = _next_res
            try:
                _e["flow_note"] = _BH.check_flow_vs_edge(
                    (out.get("scr") or {}).get("main_cost_flow"), _e)
            except Exception:
                pass
            # ★ 铁律四：大阳/涨停实体回吐。两者可给相反结论，此时**实体回吐优先**
            #   （实体全废 = 当日所有买家浮亏 = 突破质量已被否定，比「突破位还在」更致命）。
            #   ⚠ `body_over_edge` 只在**突破位确实还在**时才置 True —— 若突破位也已破，
            #   两者是「同向都坏」，不该报成「结论相反」（否则会写出「突破位尚在」这种错话）。
            try:
                _br = _BH.check_body_retest(bars)
                _br["edge_verdict"] = _e.get("verdict")
                _edge_intact = _e.get("verdict") in ("有效", "勉强有效")
                _body_gone = _br.get("ret_pct") is not None \
                    and _br["ret_pct"] >= 100.0
                _e["body_retest"] = _br
                _e["body_over_edge"] = bool(_edge_intact and _body_gone)
                _e["body_edge_conflict"] = bool(
                    _body_gone and _e.get("verdict") == "有效")
            except Exception:
                pass
            # ★ 铁律五：跌量 vs 涨量（**相对量能**）。老罗 2026-10-14 定 ——
            #   「可孚是缩量回调我认可不是派发；妙可是放量下跌，相比突破上涨前面都是爆量」。
            #   ⚑ 我曾用「换手才 3%、不算放量」反驳，错方向：放量/缩量本就是相对概念。
            #   ⚑ 只作为「洗盘 vs 派发」的定性证据，**不否决可孚那类缩量回调的好票**。
            try:
                _vv = _BH.check_vol_vs_body(bars, body=(_e.get("body_retest") or {}))
                _vv["body_gone"] = bool(_e.get("body_over_edge")
                                        or _e.get("body_edge_conflict"))
                _e["vol_vs_body"] = _vv
            except Exception:
                pass
            out["breakout_hold"] = _e
        except Exception as e:                  # noqa: BLE001
            out["breakout_hold"] = {"error": "%s: %s" % (type(e).__name__, e)}
    # ★ 事实栏位自动补全（老罗 2026-11-18「该调接口就调，别留空」）：
    #   拉正式财报 / F10 主营 / 公告催化 / 公告扫雷 / 当日情绪分，写 out["enrich"]。
    #   ⚑ 必须放在 confluence 之前 —— 情绪分落盘到 data/sentiment_<行情日>.json 后，
    #     下面的 CF.from_analysis 才能在市场层读到；顺序反了就还是「无数据」。
    #   只补事实、不改 recommend/odds/仓位/止损；任一子项失败独立降级；可 --no-enrich 关。
    try:
        if enrich:
            out["enrich"] = context_job.result()
        else:
            out["enrich"] = {"status": "skipped", "reason": "--no-enrich"}
    except Exception as e:                       # noqa: BLE001
        out["enrich"] = {"status": "failed", "reason": "%s: %s" % (type(e).__name__, e)}
        notes_all.append("事实栏位补全失败（不影响其余分析）：%s" % e)
    # ★ 叠加概率七层计数（2026-09-25 新增）：把上面已经算好的结论**汇总成一个数**，
    #   回答「这单是单因素还是多因素」。市场层自动去 data/sentiment_<基准日>.json 找
    #   当日情绪分（日期必须严格一致，隔日不算）；板块与催化剂单票报告拿不到，
    #   由 report_render 在模型写好 notes.json 后注入。
    #   ⚠ 只汇总、不裁决：失败也不得影响主流程（计数缺失 ≠ 分析失败）。
    try:
        out["confluence"] = CF.from_analysis(out)
    except Exception as e:                      # noqa: BLE001
        out["confluence"] = None
        notes_all.append("叠加计数生成失败（不影响其余分析）：%s" % e)
    # ★ 形态质量排序器（ranking_bonus，2026-11-18 老罗吸收 1/2/3）：
    #   回踩企稳确认 + 回撤幅度递减 + 平台紧凑度。**只加分不否决**，
    #   只写 out["ranking_bonus"] 一个软键；绝不改 recommend/odds/仓位/止损
    #   及任何既有阈值。失败降级 computable=False，不打断主流程。
    try:
        from gates.ranking_bonus import from_analysis as _rb_from
        out["ranking_bonus"] = _rb_from(out, bars=bars)
    except Exception as e:                      # noqa: BLE001
        out["ranking_bonus"] = {
            "rule": "ranking_bonus", "date": "2026-11-18",
            "hard_gate": False, "advisory_only": True, "computable": False,
            "bonus_hits": 0, "bonus_max": 3, "items": {},
            "line": "形态质量排序器（只加分不否决）：未评估（%s）" % e,
        }
    # ★ 双轨打分机械粗评（dual_score，2026-11-19 老罗「双轨打分数据缺失」）：
    #   把已有证据（财报 metrics / valuation / struct / odds_recommend / probe /
    #   top_verdict / scr / sector_risk）按写死档位表折成两个 0–10 的数，填报告第 7 节。
    #   ⚠ advisory_only：不改 recommend/odds/仓位/止损；notes 手写 score_* 优先覆盖它。
    try:
        from gates.dual_score import from_analysis as _ds_from
        out["dual_score"] = _ds_from(out)
    except Exception as e:                      # noqa: BLE001
        out["dual_score"] = None
        notes_all.append("双轨粗评生成失败（不影响其余分析）：%s" % e)
    # 赢家持有（hold_winners，2026-10-27）：软标签。不改 recommend。
    # 卖出对错的硬纠正只在 review_sell（用户同步卖出）里。
    try:
        from gates.hold_winners import from_analysis as _hold_from
        out["hold_winners"] = _hold_from(out)
    except Exception as e:                      # noqa: BLE001
        out["hold_winners"] = {
            "rule": "hold_winners",
            "date": "2026-10-27",
            "label": "unknown",
            "hard_gate": False,
            "line": "赢家持有（hold_winners · 2026-10-27）：未知（%s）" % e,
        }
    # 止盈三阶段（2026-12-31）：只列价，不改 recommend、不改初始止损。
    try:
        from gates.take_profit import from_analysis as _tp_from
        out["take_profit"] = _tp_from(out, bars=bars)
    except Exception as e:                      # noqa: BLE001
        out["take_profit"] = {
            "rule": "take_profit",
            "date": "2026-12-31",
            "computable": False,
            "hard_gate": False,
            "line": "止盈三阶段：未知（%s）" % e,
            "lines": ["止盈三阶段：未知（%s）" % e],
        }
    # ★ ATR 延伸（atr_extension，2026-11-06）：A股/美股多头共用。
    #   extension=(已完成日线收盘−MA50)/ATR14(Wilder)。≥7 禁开新多（价位仍可见）；
    #   持仓 6/7/8 分级减仓留 runner。不是做空信号；不收紧结构止损。
    try:
        from gates.atr_extension import assess_bars as _ext_bars
        from gates.atr_extension import apply_new_long_ban as _ext_ban
        _ext = _ext_bars(bars, market="US" if is_us else "ASH")
        out["atr_extension"] = _ext
        _ext_ban(out, _ext, notes_all=notes_all)
    except Exception as e:                      # noqa: BLE001
        out["atr_extension"] = {
            "rule": "atr_extension",
            "date": "2026-11-06",
            "computable": False,
            "tier": "skip",
            "ban_new_long": False,
            "allow_new_long": None,
            "is_short_signal": False,
            "line": "ATR 延伸（atr_extension · 2026-11-06）：未知（%s）" % e,
            "skip_reason": "%s" % e,
        }
    # ★ 威科夫阶段：分类器保持纯标注；美股新多由 us_wyckoff 消费为必要条件。
    #   A股既有流程不变；不移植 A股板块RS，不改 VCP/赔率/止损阈值。
    #   ⚠ 取数口径：本函数上游 bars 来自 ash_bars 的**不复权缓存**（乐鑫 2026-06-05
    #   有 −29.7% 除权跳空，会把 MA200 虚高到 139.2、斜率算成 −1.76% 假值）。
    #   所以 A 股必须用 wyckoff_stage.fetch_bars 的**腾讯前复权**链重取（真实 MA200≈120、
    #   斜率 +2.18%），不能用不复权 bars；美股 ticker 无此问题，沿用传入 bars。
    #   失败降级 computable=False，不打断报告（与 ranking_bonus/dual_score 同纪律）。
    _se_bars = bars                            # 分步试仓复用威科夫前复权链（见下方挂载）
    try:
        from gates.wyckoff_stage import stage_of as _wyckoff_stage_of
        if is_us:
            from gates.atr_extension import completed_bars as _wy_completed
            _wy_bars = _wy_completed(bars, market="US")
        else:
            _wy_bars = adjusted_job.result()
        if not _wy_bars and not is_us:         # A股前复权失败保留原兼容路径
            _wy_bars = bars
            notes_all.append("威科夫阶段：前复权取数失败，回落不复权 bars（均线可能受除权污染）")
        _se_bars = _wy_bars
        _wy = _wyckoff_stage_of(_wy_bars, code=code, name=name or market_data.get("name"))
        if not isinstance(_wy.get("metrics"), dict) or not _wy["metrics"].get("ok"):
            _wy["computable"] = False
        out["wyckoff"] = _wy
    except Exception as e:                      # noqa: BLE001
        out["wyckoff"] = {
            "code": code, "name": name, "stage": "unknown", "stage_cn": "未知",
            "phase": "unknown", "phase_cn": "未知", "sub_stage": None,
            "why": "威科夫阶段计算失败：%s" % e, "anchors": [], "metrics": {},
            "computable": False, "is_annotation_only": True,
        }
    # ★ 威科夫结论补进 verdict_source（老罗 2026-11-25：筹码闸换成「板块RS + 威科夫」）。
    #   威科夫在 verdict_source 之后才算 ⇒ 这里补挂，否则结论来源只剩 RS 一条腿。
    if isinstance(out.get("wyckoff"), dict) and out["wyckoff"].get("stage_cn"):
        out.setdefault("verdict_source", []).append(
            "威科夫：%s" % out["wyckoff"]["stage_cn"])
    if is_us:
        from gates.us_wyckoff import apply_to_analysis as _apply_us_wyckoff
        _apply_us_wyckoff(out, notes_all=notes_all)
    # ★ 趋势转换分步试仓（老罗 2026-11-24 定 L1：标注层，不是闸）。
    #   与威科夫同纪律：只写 out["staged_entry"] 一个软键，绝不改 recommend/odds/
    #   仓位/止损/任何阈值；复用威科夫已取的前复权 640 根，不额外联网取数。
    #   失败降级 computable=False，不打断报告。
    try:
        from gates.staged_entry import assess as _se_assess
        _se_plan = dict(plan)
        _se_plan["code"] = code
        # ★ 推荐档在 out 顶层（odds_recommend），不在 plan 内 ⇒ 显式并入，
        #   否则分档试仓拿不到可执行买价/止损，股数全算不出来（端到端踩过）。
        _se_rec = out.get("odds_recommend") or out.get("odds_recommend_pre_gate")
        if isinstance(_se_rec, dict):
            _se_plan["odds_recommend"] = _se_rec
        out["staged_entry"] = _se_assess(
            _se_bars, plan=_se_plan, wyckoff=out.get("wyckoff"), account=account)
    except Exception as e:                      # noqa: BLE001
        out["staged_entry"] = {
            "computable": False, "reason": "分步试仓计算失败：%s" % e,
            "stage_n": 0, "gate": "unknown", "steps": [], "tranches": [],
            "is_annotation_only": True,
        }
    # ★ 筹码面 × 威科夫 组合观点（老罗 2026-11-25 定：两个标注要合成一句结论）。
    #   依据：2376 样本交叉回测 —— 同一筹码状态在不同趋势背景下含义相反
    #   （破位下行：威多 +1.36% / 威中性 −1.63%），单看任一维度都会双向错。
    #   与威科夫同纪律：只写 out["combo_view"] 一个软键，不改 recommend/odds/
    #   仓位/止损/任何阈值；失败降级 computable=False，不打断报告。
    try:
        from gates.chip_wy_combo import combine as _cw_combine
        out["combo_view"] = _cw_combine(chip=out.get("scr"), wyckoff=out.get("wyckoff"))
    except Exception as e:                      # noqa: BLE001
        out["combo_view"] = {
            "computable": False, "action": "watch",
            "headline": "组合观点计算失败：%s" % e,
            "reasons": [], "evidence": [], "is_annotation_only": True,
        }
    return out


def main():
    ap = argparse.ArgumentParser(description="一键分析（A 股单票）")
    ap.add_argument("codes", nargs="+", help="6 位 A 股代码，或美股 ticker（如 ALAB），可多个")
    ap.add_argument("--account", type=float, default=None, help="账户资金（A 股 ¥ / 美股 $）")
    ap.add_argument("--cash", type=float, default=None,
                    help="可用现金（持仓后能动用的钱）；不传则按账户总额封顶"
                         "（A 股不传时回落到 ASH_CASH 配置）")
    ap.add_argument("--peers", default=None,
                    help="同行代码，逗号分隔（如 600183,300476,603078）")
    ap.add_argument("--peer-names", default=None,
                    help="同行名称，形如 600183=生益科技,300476=胜宏科技")
    ap.add_argument("--data", default=None, help="指定日线快照 JSON（只支持单票）")
    ap.add_argument("--n", type=int, default=330, help="取多少根日线")
    ap.add_argument("--name", default=None, help="覆盖股票名")
    ap.add_argument("--theme", default=None, help="主线概念/板块（写进 meta 供报告用）")
    ap.add_argument("--no-auto-peers", action="store_true",
                    help="关闭自动同板块对照（默认开：未传 --peers 时用东财板块成分自动取）")
    ap.add_argument("--auto-peer-n", type=int, default=5,
                    help="自动对照取几只同行（默认 5）")
    ap.add_argument("--no-intraday", action="store_true", help="跳过 5 分钟复盘")
    ap.add_argument("--no-cache", action="store_true", help="不用磁盘/进程缓存")
    ap.add_argument("--min-scale", type=int, default=5)
    ap.add_argument("--out", default=None, help="输出 JSON 路径")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--no-scr", action="store_true",
                    help="跳过筹码面 scr_chip（批量扫描提速用；单票报告默认必跑）")
    ap.add_argument("--no-strength", action="store_true",
                    help="跳过个股强度前置闸门（默认开：WEAK 硬中止不跑报告，见 gates/quick_strength）")
    ap.add_argument("--no-enrich", action="store_true",
                    help="跳过事实栏位自动补全（默认开：拉财报/F10主营/公告催化/扫雷/当日情绪分，"
                         "批量扫描提速用；单票完整报告不要关）")
    a = ap.parse_args()

    # ★ 永久黑名单前置闸门（2026-09-27）：命中后直接退出，连日线都不拉。
    import blacklist as BL
    BL.gate_any_or_exit(a.codes)

    if a.data and len(a.codes) != 1:
        ap.error("--data 只支持单票")
    peers = [x.strip() for x in (a.peers or "").split(",") if x.strip()]
    pnames = {}
    for kv in (a.peer_names or "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            pnames[k.strip()] = v.strip()

    for code in a.codes:
        # 账户/现金按每只票自己的市场取：一次跑多票混市场时不能被第一只锁定
        _c = str(code).strip()
        _is_us = not (_c.isdigit() and len(_c) == 6)
        account = a.account if a.account is not None else (
            _AC.cfg()["us_account"] if _is_us else _AC.cfg()["ash_account"])
        cash = a.cash if a.cash is not None else (
            None if _is_us else _AC.cfg()["ash_cash"])
        res = analyze(code, account=account, peers=peers, data_file=a.data,
                      n=a.n, intraday=not a.no_intraday, min_scale=a.min_scale,
                      name=a.name, theme=a.theme, peer_names=pnames,
                      no_cache=a.no_cache, cash=cash,
                      auto_peers=not a.no_auto_peers,
                      auto_peer_n=a.auto_peer_n, scr=not a.no_scr,
                      strength_gate=not a.no_strength,
                      enrich=not a.no_enrich)
        # ★ 个股强度前置闸门硬中止：不写 analysis json、不跑 summarize，
        #   打印强度结论 + 不通过的理由，继续下一只（批量不被单只中断）。
        if isinstance(res, dict) and res.get("aborted"):
            if not a.quiet:
                _print_strength_abort(res)
            continue
        out_path = a.out or os.path.join(HERE, "out_us" if _is_us else "out_cn",
                                        "analysis_%s.json" % _c.upper())
        md = os.path.dirname(out_path)
        if md:
            os.makedirs(md, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2, default=str)
        if not a.quiet:
            lines = summarize(res)
            print("\n".join(lines))
            print("\n-> %s" % out_path)


def summarize(r):
    """紧凑人类摘要（给 Agent 看，不是报告）。"""
    m, s, p = r["meta"], r["struct"], r["plan"]
    z = p.get("buy_zone") or {}
    L = []
    L.append("=" * 72)
    L.append(" %s %s   基准 %s 收 %s   （取数 %s · %d 根 %s→%s）"
             % (m["code"], m["name"], m["basis_date"], m["basis_close"],
                m["src"], m["bars"], m["first_bar"], m["last_bar"]))
    L.append("=" * 72)
    L.append(" 模式 %s（%s）recommend=%s  regime=%s" % (
        p.get("mode"), p.get("verdict"), p.get("recommend"), p.get("regime")))
    _pb = r.get("pullback_setup") or {}
    if _pb:
        L.append(" 回踩setup eligible=%s entry=%s stop=%s basis=%s conf=%s"
                 % (_pb.get("eligible"), _pb.get("entry"), _pb.get("stop"),
                    _pb.get("stop_basis"),
                    ((_pb.get("confluence") or {}).get("names"))))
    L.append(" " + _activity_line(r.get("activity")))
    for _fk, _fcn in (("ma_ride_week", "周线"), ("ma_ride_month", "月线")):
        _fr = p.get(_fk) or {}
        if _fr.get("state") in ("line_ride", "new_high"):
            L.append(" %s %s %s %s" % (
                _fcn, _fr["state"], _fr.get("line_label"), _fr.get("line")))
    if m.get("plan_warning"):
        L.append(" ★★ %s" % m["plan_warning"])
    # ★ 顶部标志 K 线硬指标：跑个股必看的一项（有信号才打，避免噪音）
    _tv = r.get("top_verdict") or {}
    if _tv.get("hit"):
        _mk = {"block": "[X] 顶部已确认·避雷",
               "alert": "[!] 顶部预警·未确认"}.get(_tv["level"], _tv["level"])
        L.append(" ★★ 顶部硬指标 %s（退出码 %d）：%s"
                 % (_mk, _tv.get("exit_code", 0), _tv.get("advice")))
    elif _tv.get("state") == "invalidated":
        L.append(" 顶部硬指标：曾有顶部形态但已被反包推翻（形态失效），不构成限制")
    _ht = _tv.get("higher_top")
    if _ht and _ht.get("horizon") == "拉黑":
        L.append(" ★★ %s" % _ht.get("note"))
    elif _ht:
        L.append(" ★★ %s（日线买点不因此改）" % _ht.get("note"))
    # ★ 叠加计数（七层）：只汇总不裁决。放在这里是因为它和顶部硬指标同属
    #   「看一眼就知道这单成色」的首屏信息，但性质相反 —— 顶部是指标是否决权，
    #   这里是解释力，**不能互相抵消**。
    _cf = r.get("confluence")
    if _cf:
        L.append("")
        L.extend(CF.format_lines(_cf))
    L.append(" 买区 %s ~ %s   持仓防守 %s" % (z.get("primary_lo"), z.get("primary_hi"),
                                            z.get("invalidation")))
    L.append(" 结构止损 %s(%s) / 硬止损 %s(%s)  hard_dist_atr=%s" % (
        z.get("struct_stop"), z.get("struct_anchor"), z.get("hard_stop"),
        z.get("hard_anchor"), z.get("hard_dist_atr")))
    # ★ 2026-09-29：hard_dist_atr 的语义是「硬止损距结构止损线的余量」
    #   （rule123 回踩类 hard = 回踩线 −0.10×ATR ⇒ 该值恒 ≈0.10），**不是**「现价距止损」。
    #   它打在止损价后面，已被连续误读两次（东富龙 300171 打印 0.04、华森 002907 打印 0.1，
    #   都被当成「现价贴止损 0.0x×ATR」写进 notes；按现价实算真值是 0.39 / 0.31×ATR）。
    #   这里补一列真正的「现价距止损 ×ATR」——「止损塞在噪声带内」要读的是这一列。
    _last_px = m.get("basis_close")
    _atr_v = ((r.get("struct") or {}).get("atr14") or 0)
    _dist_txt = []
    for _nm, _sv in (("结构", z.get("struct_stop")), ("硬", z.get("hard_stop"))):
        if _last_px and _sv and _atr_v:
            _dist_txt.append("距%s止损 %.2f×ATR" % (_nm, (_last_px - _sv) / _atr_v))
    if _dist_txt:
        L.append(" ★ 现价 %s：%s —— 这才是「止损塞噪声带」要读的口径"
                 "（hard_dist_atr 是硬止损距结构线的余量，别混用）"
                 % (_last_px, " ／ ".join(_dist_txt)))
    _hw = r.get("hold_winners")
    if not isinstance(_hw, dict) or not _hw.get("line"):
        try:
            from gates.hold_winners import from_analysis as _hold_from
            _hw = _hold_from(r)
        except Exception:                       # noqa: BLE001
            _hw = None
    if isinstance(_hw, dict) and _hw.get("line"):
        L.append(" " + _hw["line"])
    _tp = r.get("take_profit")
    if isinstance(_tp, dict):
        for _ln in (_tp.get("lines") or ([_tp["line"]] if _tp.get("line") else [])):
            L.append(" " + _ln)
    _ext = r.get("atr_extension")
    if isinstance(_ext, dict) and _ext.get("line"):
        L.append(" " + _ext["line"])
    # ★ 2026-09-26：两条**成交口径**以前只活在引擎里、人读输出一行都不打 ——
    #   老罗读不到就等于没落地（回放实测这两条各多买中一笔：中科飞测 06-15 +83.0%、
    #   兆易创新 04-29 +74.1%，且无副作用）。这里与报告/探针保持同一份文案来源。
    if z.get("fills_policy") == "limit_reclaim":
        L.append(" 成交口径   沿线限价成交：限价 %s（开盘已在买区内按开盘成交；否则日内"
                 "回升触及即成交；开盘破硬止损且全天未回到限价 ⇒ 不成交）"
                 % z.get("limit_px"))
    _tt = p.get("t0_tail") or {}
    if _tt:
        L.append(" ★ T0 尾盘腿：次日未过昨高 %s、收盘仍站上 MA5/MA10/MA20 且 > 硬止损 %s "
                 "⇒ 尾盘按收盘价成交" % (_tt.get("trigger"), _tt.get("hard_stop")))
    _tg = r["targets"]
    if _tg.get("sea_sky"):
        L.append(" 目标 🌊 海阔天空：创新高、上方无历史阻力、无可量度形态 ⇒ 不预设目标价"
                 "（经典测幅公式不适用，O'Neil 口径：买新高、让利润奔跑）；"
                 "用移动止损（MA5 / 大阳中点）替代固定目标，让利润奔跑")
    elif _tg.get("no_room_above"):
        L.append(" 目标 ⛔ 涨停封死：当日不可追、上方空间归零；已在涨停板上的仓位"
                 "按移动止损管理，不在板上加仓")
    else:
        L.append(" 目标 t1=%s  t2=%s  远端墙=%s  ATH=%s  (rr_target1=%s)" % (
            _tg["t1"], _tg["t2_engine"], _tg["wall_far"],
            _tg["ath"], _tg.get("rr_target1")))
    # ★ 威科夫阶段（老罗 2026-11-23：完整报告必带「个股处于哪个阶段」= 重点买入参考）
    _wy = r.get("wyckoff") or {}
    if isinstance(_wy, dict) and _wy.get("stage"):
        _wy_head = "%s · %s%s" % (
            _wy.get("stage_cn"), _wy.get("phase_cn") or "",
            ("（%s）" % _wy.get("sub_stage")) if _wy.get("sub_stage") else "")
        L.append(" ★ 威科夫阶段：%s —— %s" % (_wy_head, _wy.get("why") or ""))
        _stair = _wy.get("staircase") if isinstance(_wy.get("staircase"), dict) else None
        if _stair:
            try:
                from gates.weekly_staircase import summary_line as _stair_line
                _sl = _stair_line(_stair)
            except Exception:                   # noqa: BLE001
                _sl = "周线台阶：%s" % (_wy.get("stair_phase_cn") or "未知")
            if _wy.get("stage_detail"):
                _sl = "%s · 细分 %s" % (_sl, _wy.get("stage_detail"))
            L.append("     %s（只作细分标注，不改买卖；下跌台阶不是做空信号）" % _sl)
        for _wa in (_wy.get("anchors") or [])[:2]:
            L.append("     证伪锚 %s=%s ⇒ %s" % (
                _wa.get("name"), _wa.get("value"), _wa.get("rule")))
        if str((r.get("meta") or {}).get("market") or "").upper() == "US":
            from gates.us_wyckoff import us_profile_footer as _us_wy_footer
            L.append("     " + _us_wy_footer(r.get("wyckoff_gate")))
        else:
            L.append("     ⚑ 重点买入参考（位置画像），非开仓闸；开仓仍认 D0+站上MA20+放量确认。")
    L.append(" ATR %s (%s%%)   分位 60/120/250 = %s / %s / %s" % (
        s["atr14"], s["atr_pct"],
        s["percentile"].get("60", {}).get("pct"),
        s["percentile"].get("120", {}).get("pct"),
        s["percentile"].get("250", {}).get("pct")))
    L.append(" 区间涨幅 " + "  ".join("%s=%s%%" % (k, v)
                                    for k, v in s["range_change"].items()))
    L.append(" 均线 " + " | ".join(
        "%s %s(%s, 距%s%%, ±1%%命中%s/12)" % (x["name"], x["value"], x["dir_txt"],
                                           x["dist_pct"], x["hit1"])
        for x in s["ma"]))
    L.append(" 上方枢轴 " + " → ".join(
        "%s(%s, %s×ATR)" % (x["date"][5:], x["price"], x["dist_atr"])
        for x in s["pivots_up"][:6]))
    L.append("")
    L.append(" ── 全档赔率（按 R→t1 降序，已剔除 risk<0.25×ATR 的纸面档）──")
    L.append("   %-22s %7s %8s %-18s %7s %6s %7s %7s %5s %s" % (
        "买法", "买价", "需变动", "止损锚", "止损", "风险", "R→t1", "R→墙", "预挂", "风控标注"))
    rec = r.get("odds_recommend")

    def _odds_rows(sub, n):
        out = []
        for o in sub[:n]:
            star = "★" if (rec and o is rec) else " "
            out.append(" %s %-22s %7s %7s%% %-18s %7s %6s %7s %7s %5s %s" % (
                star, o["entry_name"][:22], o["entry"], o["need_pct"],
                o["stop_name"][:18], o["stop"], o["risk"], o["r1"], o["r2"],
                "✓" if o["prehang"] else "✗", "; ".join(o.get("warn") or [])))
        return out

    # ★ 2026-09-29 规则 21：向上/向下两组**都必须可见**，不许只报一边。
    #   旧写法 `odds[:10]` 按 R→t1 降序截断 —— 回踩档买价更低、R 天然更高，
    #   会把向上档**整组挤掉**（麒麟 688152：22 个 above 档一个都不显示）。
    #   分组以「买价 vs 现价」为准（与 entry_kind 一致，但防旧标签漂到现价下方）。
    _last = (r.get("meta") or {}).get("basis_close")
    if _last is None:
        _last = 0
    _dn = [o for o in r["odds"] if o.get("entry") is not None and o["entry"] < _last]
    _up = [o for o in r["odds"] if o.get("entry") is not None and o["entry"] > _last]
    _dump_mak = str((r.get("meta") or {}).get("market") or "CN").upper()
    L.append("   【向下 / 回踩档】买点在现价下方 ⇒ 可隔夜预挂限价"
             + ("（美股 24h 任意时段触及即成交，盘前/夜盘更低价优先捡）"
                if _dump_mak == "US" else ""))
    L.extend(_odds_rows(_dn, 6))
    if _up:
        _up_how = ("美股可 buy-stop 隔夜预挂" if _dump_mak == "US"
                   else "A股无 buy-stop，只能盯盘手动打")
        L.append("   【向上 / 突破档】★ 触发价在现价上方 ⇒ %s" % _up_how)
        L.extend(_odds_rows(_up, 6))
    else:
        L.append("   【向上 / 突破档】⚠ 本模式未给出上方触发档（应复核，规则 21 要求双向）")
    if rec:
        L.append(" ★ 推荐（可执行且赔率最高）：%s 买 %s / %s 止损 %s → 风险 %s（%s×ATR）R→t1=%s"
                 % (rec["entry_name"], rec["entry"], rec["stop_name"], rec["stop"],
                    rec["risk"], rec["risk_atr"], rec["r1"]))
        _dbt = rec.get("dip_bt")
        if _dbt:
            L.append("   回测证据（%s→%s 上升趋势日%d，亏>%.1f%%为失败）：折价%.1f%% ⇒ 成交率%s%% / "
                     "成功率%s%% / 均值%s%% / 最差%s%%（%s）"
                     % (_dbt["from"], _dbt["to"], _dbt["trend_days"], _dbt["fail_loss"],
                        _dbt["dip_from_close"] or 0, _dbt["fill_rate"], _dbt["win_rate"],
                        _dbt["avg_ret"], _dbt["worst_ret"], _dbt["basis"]))
        _dp = r.get("dip_plan")
        if _dp and _dp.get("ok"):
            _dp_lbl = ("24h任意时段触及即成交·基准次日开盘价×(1−折价)" if _dp.get("extended_hours")
                       else "次日开盘价×(1−折价)")
            L.append("   回测分批低吸（%s）：" % _dp_lbl +
                     "；".join("−%.1f%% 买%s%%（成交%s%%/成功率%s%%）"
                              % (t["dip_pct"], round(t["weight"] * 100),
                                 t["hist_fill_rate"], t["hist_win_rate"])
                              for t in _dp["tranches"]))
    if r["intraday"]:
        d = r["intraday"]
        L.append("")
        L.append(" ── 当日分时 ── 开%s 高%s@%s 低%s@%s 收%s 收盘位%s 涨跌量比%s 尾盘30m占比%s%%"
                 % (d["open"], d["high"], d["high_at"], d["low"], d["low_at"],
                    d["close"], d["close_pos"], d["up_dn_vol_ratio"], d["tail30_pct"]))
    L.append(" 近20日 涨跌量比=%s  RVOL=%s  量趋势=%s%%  振幅=%s%%"
             % (s["volprice20"]["up_dn_vol_ratio"], s["volprice20"]["rvol20"],
                s["volprice20"]["vol_trend_pct"], s["volprice20"]["swing_pct"]))
    if r["peers"]:
        L.append("")
        L.append(" ── 同行轻量对照（日线自算）──")
        for x in r["peers"]:
            if x.get("error"):
                L.append("   %s %s  取数失败：%s" % (x["code"], x["name"], x["error"]))
                continue
            L.append("   %-6s %-8s 收%7s  3日%7s%%  5日%7s%%  10日%7s%%  20日%7s%%  60日%7s%%  距年内高%7s%%  距MA20%7s%%  ATR%5s%%"
                     % (x["code"], x["name"], x["close"], x["d3"], x["d5"], x["d10"],
                        x["d20"], x["d60"], x["gap_ytd_hi"], x["dist_ma20"], x["atr_pct"]))
    L.append("")
    return L


if __name__ == "__main__":
    main()
