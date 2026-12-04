#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""均线生命周期四阶段 · 方向主闸（老罗 2026-12-01 定）。

老罗原话（逐条落地，禁自行加戏）：
  「50，200天均线向上多头排列，价格在50天线上方，定义为上升趋势。
    50，200天线向下空头排列，价格在50天线下方，定义为下跌趋势。
    现在我再加上一条150天线，150天和200天线多头，都向上运动的，
    就是中长期上涨趋势。50，150，200天在周线图对应的就是10，30，40周期均线。」
  「1：底部盘整，价格围绕长期均线上下波动。2：上升趋势，三均线多头排列，
    价格在50天线上方运动。3：顶部形态，价格开始向下触碰或围绕长期均线波动。
    4：三均线空头排列，价格在50天线下方运动。
    1，3阶段我们什么也不做。2阶段做多。4阶段空仓或者做空。」
  「日线+周线结合使用，如果满足这个形态，再找战法进场做多。」
  「和现有规则合并，如有冲突，以这个新规则为主。」
  「对于均线多头排列，不做严格要求，而是区分优先级，在均线之上就可做，
    优先级次于多头排列。」（2026-12-01 追加 ⇒ 本文件 P1/P2 分级）

★★ 两档放行（2026-12-01 追加 → 同日二次校正）★★
  ⚑ 老罗 2026-12-01 19:49 校正原话：「P1档是均线上且多头排列，P2是均线上，非多头排列。」
    ⇒ 两档的**唯一区分依据是「多头排列」**，不是斜率：
      均线上 + 多头排列 ⇒ P1；均线上 + 非多头排列 ⇒ P2。
      斜率自此**只作说明字段，不参与分层**（此前把「MA中/长斜率>0」塞进 P1、
      把「斜率未转正」塞进 P2，是把判据加多了，已按老罗原话拆掉）。

  P1 优先档 = 均线上 AND 多头排列 ⇒ 做多，仓位系数 1.0
              均线上  ：日线收盘>MA50 且 周线收盘>MA10（双周期）
              多头排列：日线 MA50>MA150>MA200 且 周线 MA10>MA30>MA40
  P2 次级档 = 均线上 AND 非多头排列 ⇒ **也可做多**，仓位系数 0.6，优先级低于 P1
  P4 禁做   = 日线+周线双空头排列 ⇒ 空仓/做空
  其余      = 观望（底部盘整 / 顶部形态 / 混合）
  ⚑ 两条底线未松：① 必须**日线+周线都在短均线上方**（老罗「日线+周线结合使用」）；
    ② **顶部形态不进 P2**（老罗「1、3 阶段什么也不做」）。

★★ 定位（与 cycle_stage 标注层的区别，必须分清）★★
  cycle_stage  = 14 心理阶段，**标注层**，只导航不否决；
  本模块      = 四阶段**方向主闸**，冲突时覆盖现役战法闸：
    - 只有「日线阶段2 AND 周线阶段2」双确认通过，才允许战法做多；
    - 阶段1/3（观望）、阶段4（空仓/做空）一律禁开新多；
    - 闸放行 ≠ 买入授权，仍要 rule123/session_decide 给具体战法买点。

判据（严格用老罗口径，不自造数字）：
  日线：MA50 / MA150 / MA200；周线：MA10 / MA30 / MA40（日线按 ISO 周聚合）。
  阶段2 上升趋势 = 三均线多头排列(MA短>MA中>MA长) + 收盘>MA短
                   + MA中、MA长斜率均 > 0（「都向上运动」）；
  阶段4 下跌趋势 = 三均线空头排列(MA短<MA中<MA长) + 收盘<MA短
                   + MA中、MA长斜率均 < 0；
  阶段3 顶部形态 = 非2非4，价格在长期均线附近，且 MA短>MA中
                   （刚从多头下来、向下触碰长期均线）；
  阶段1 底部盘整 = 其余（价格围绕长期均线上下波动，均线粘合/刚收敛）。
  斜率窗口 SLOPE_N = 20 根（本周期），与 market_regime.index_regime 同口径
  （当前MA vs SLOPE_N 根前MA 的变化率 %）。

fail-closed 边界：
  - 日线 < 220 根 或 周线 < 60 根 ⇒ unknown ⇒ 闸放行（不误杀，对齐仓库
    「取数失败=unknown 放行」铁律）；
  - 取数异常 / 字段缺失 ⇒ unknown，不臆造阶段。

CLI：
  python gates/ma_lifecycle.py <code> [--data 本地JSON] [--json]
  python gates/ma_lifecycle.py --selftest       # 合成数据自检四阶段
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 周期参数：日线 50/150/200 ↔ 周线 10/30/40（老罗口径）
PERIODS = {
    "day":  (50, 150, 200),
    "week": (10, 30, 40),
}
SLOPE_N = 20          # 斜率窗口（本周期bar数）
# 长期均线附近带宽：用 ATR 无关的相对偏离，只用于 1/3 标注区分，不影响动作
NEAR_LONG_BAND = 0.12   # |close/MA长 - 1| <= 12% 视为「围绕长期均线」
# 顶部 vs 底部区分：老罗「顶部=价格从上方下来触碰长期均线」⇒ 短均须仍显著高于
# 中均（刚从多头下来）；底部盘整是均线粘合（ms≈mm）。0.5% 是粘合/分离的分辨率，
# 非交易闸，只影响 1/3 标注，两者动作同为「观望·什么也不做」。
TOP_SEPARATION = 0.005

STAGE_ACTIONS = {
    "bottom":    ("底部盘整", "观望·什么也不做", "none"),
    "uptrend":   ("上升趋势", "做多（仍须战法买点）", "long"),
    "above_ma":  ("价在均线上", "做多（次级·降档，仍须战法买点）", "long_secondary"),
    "top":       ("顶部形态", "观望·什么也不做", "none"),
    "downtrend": ("下跌趋势", "空仓或做空", "flat_or_short"),
}

#: 优先级（老罗 2026-12-01：「区分优先级，在均线之上就可做，优先级次于多头排列」）
#: scale 只是**建议**仓位系数，不在本模块内执行；按 0.6 降档是我给的初值，老罗可改。
TIERS = {
    1: {"key": "p1", "cn": "优先·多头排列", "action": "long", "scale": 1.0},
    2: {"key": "p2", "cn": "次级·价在均线上", "action": "long_secondary", "scale": 0.6},
    3: {"key": "p3", "cn": "观望·不做", "action": "none", "scale": 0.0},
    4: {"key": "p4", "cn": "禁做·空头排列", "action": "flat_or_short", "scale": 0.0},
}


def sma(closes, n):
    if not closes or len(closes) < n:
        return None
    return sum(closes[-n:]) / float(n)


def _slope(closes, n, win=SLOPE_N):
    """当前 MA(n) 相对 win 根前 MA(n) 的变化率 %；不足返回 None。"""
    if len(closes) < n + win:
        return None
    now = sum(closes[-n:]) / float(n)
    prev = sum(closes[-(n + win):-win]) / float(n)
    if prev == 0:
        return None
    return (now / prev - 1.0) * 100.0


def resample_weekly(bars):
    """日线 → 周线（ISO 周聚合，旧→新）。

    每周取首日开 / 末日收 / 周内最高最低 / 周内量和；周 unfinished（最后一周
    未到周五）仍纳入——周线 MA 用「已形成的周 bar」，最后一根未完成周在日线
    收盘后可视为当周定型，与仓库「当日bar必须完成」口径不冲突（周线粒度更粗）。
    """
    weeks = {}
    for b in bars or []:
        d = str(b.get("d") or "")[:10]
        try:
            dt = _dt.date.fromisoformat(d)
        except ValueError:
            continue
        key = dt.isocalendar()[:2]          # (year, week)
        o, h, l, c = (float(b.get(k)) for k in ("o", "h", "l", "c"))
        v = float(b.get("v") or 0)
        if key not in weeks:
            weeks[key] = {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
        else:
            w = weeks[key]
            w["h"] = max(w["h"], h)
            w["l"] = min(w["l"], l)
            w["c"] = c
            w["v"] += v
    return [weeks[k] for k in sorted(weeks)]


def classify_single(bars, frame="day"):
    """单周期四阶段判定。bars: [{d,o,h,l,c,v}...] 旧→新。

    返回 {stage, stage_cn, action, action_cn, ma_short, ma_mid, ma_long,
          slope_short, slope_mid, slope_long, close, above_short, aligned, ok, reason}；
    `aligned` = 三均线多头排列（ms>mm>ml），**分层唯一依据**；
    `slope_*` 只作说明，不参与 stage/tier 判定。样本不足 ok=False。
    """
    ns, nm, nl = PERIODS[frame]
    need = max(nl + SLOPE_N, ns + SLOPE_N)
    out = {"stage": None, "ok": False, "frame": frame,
           "ma_short": None, "ma_mid": None, "ma_long": None,
           "slope_short": None, "slope_mid": None, "slope_long": None,
           "close": None, "above_short": None, "aligned": None,
           "reason": ""}
    if not bars or len(bars) < need:
        out["reason"] = "样本不足（%d < %d）" % (len(bars or []), need)
        return out
    try:
        closes = [float(b["c"]) for b in bars]
        close = closes[-1]
        ms, mm, ml = sma(closes, ns), sma(closes, nm), sma(closes, nl)
        ss, sm, sl = _slope(closes, ns), _slope(closes, nm), _slope(closes, nl)
    except (KeyError, TypeError, ValueError) as exc:
        out["reason"] = "字段异常：%s" % exc
        return out
    if None in (ms, mm, ml):
        out["reason"] = "均线不足"
        return out
    out.update(ma_short=round(ms, 3), ma_mid=round(mm, 3), ma_long=round(ml, 3),
               slope_short=(None if ss is None else round(ss, 3)),
               slope_mid=(None if sm is None else round(sm, 3)),
               slope_long=(None if sl is None else round(sl, 3)),
               close=round(close, 3), above_short=bool(close > ms),
               aligned=bool(ms > mm > ml))

    # ⚑ 阶段2/4 只认「排列 + 价在短均线同侧」，**斜率不参与判定**
    #   （老罗 2026-12-01 19:49：「P1 是均线上且多头排列，P2 是均线上非多头排列」）。
    #   斜率仅写进 why 供参考，避免把「缓涨/掉头」混进分层。
    bull = (ms > mm > ml) and close > ms
    bear = (ms < mm < ml) and close < ms
    s_txt = "（斜率 %s / %s）" % (
        "n/a" if sm is None else "%+.2f%%" % sm,
        "n/a" if sl is None else "%+.2f%%" % sl)
    if bull:
        stage = "uptrend"
        why = "三均线多头排列 + 收盘>MA%d%s" % (ns, s_txt)
    elif bear:
        stage = "downtrend"
        why = "三均线空头排列 + 收盘<MA%d%s" % (ns, s_txt)
    elif (ml > 0 and abs(close / ml - 1.0) <= NEAR_LONG_BAND
          and ms / mm - 1.0 > TOP_SEPARATION):
        stage = "top"
        why = ("价格向下触碰长期均线（收盘%.2f vs MA%d %.2f）+ 短均仍高于中均%.2f%%"
               " ⇒ 顶部形态（刚从多头下来）%s"
               % (close, nl, ml, (ms / mm - 1.0) * 100, s_txt))
    else:
        stage = "bottom"
        why = "价格围绕长期均线波动/均线粘合，未成多头或空头排列 ⇒ 底部盘整%s" % s_txt
    cn, action, code = STAGE_ACTIONS[stage]
    out.update(stage=stage, stage_cn=cn, action=code, action_cn=action,
               ok=True, reason=why)
    return out


def classify(bars, sym=None):
    """日线 + 周线双确认 + **优先级分级**（老罗 2026-12-01，19:49 二次校正）。

    **唯一区分依据 = 多头排列**（老罗原话：「P1 是均线上且多头排列，P2 是均线上非多头排列」）：
    P1 优先档：均线上 AND 多头排列 ⇒ 可做，×1.0
               均线上  = 日线收盘>MA50 且 周线收盘>MA10
               多头排列 = 日线 MA50>MA150>MA200 且 周线 MA10>MA30>MA40
    P2 次级档：均线上 AND 非多头排列 ⇒ **也可做**，×0.6，优先级次于 P1
    P4 禁做  ：日线+周线双空头排列 ⇒ 空仓或做空
    其余     ：观望（底部盘整 / 顶部形态 / 不在短均线上）

    ⚑ 斜率已从分层判据里**拆掉**（只留 stage 说明字段）——
      此前把「MA中/长斜率>0」塞进 P1 是把判据加多了，敏芯股份就因此从 P1 掉到 P2。
    ⚑ 两条底线：① 必须**日线+周线都在短均线上方**；② **顶部形态不进 P2**。
    ⚑ 任一周期 unknown ⇒ 整体 unknown ⇒ 闸放行（不误杀，对齐仓库惯例）。
    """
    d = classify_single(bars, "day")
    w = classify_single(resample_weekly(bars), "week")
    all_ok = bool(d.get("ok") and w.get("ok"))
    both_down = all_ok and d["stage"] == "downtrend" and w["stage"] == "downtrend"
    d_above, w_above = bool(d.get("above_short")), bool(w.get("above_short"))
    d_align, w_align = bool(d.get("aligned")), bool(w.get("aligned"))
    above_both = all_ok and d_above and w_above
    align_both = all_ok and d_align and w_align
    has_top = all_ok and "top" in (d["stage"], w["stage"])

    tier = None
    if not all_ok:
        stage, action, verdict = None, "unknown", "日线/周线样本不足 ⇒ unknown，闸放行不误杀"
    elif above_both and align_both:
        tier, stage, action = 1, "uptrend", "long"
        verdict = ("P1 优先档｜均线上 + 多头排列（日线 MA50>MA150>MA200、"
                   "周线 MA10>MA30>MA40，且双周期收盘在短均线上方）⇒ 方向放行（×1.0），"
                   "再找战法买点")
    elif above_both and not has_top:
        tier, stage, action = 2, "above_ma", "long_secondary"
        verdict = ("P2 次级档｜均线上但非多头排列｜日线收%.2f>MA50 %.2f、周线收%.2f>MA10 %.2f，"
                   "排列未成（日线%s / 周线%s）⇒ 可做，优先级次于多头排列（建议×%.1f）"
                   % (d["close"], d["ma_short"], w["close"], w["ma_short"],
                      d["stage_cn"], w["stage_cn"], TIERS[2]["scale"]))
    elif both_down:
        tier, stage, action = 4, "downtrend", "flat_or_short"
        verdict = "P4 禁做档｜日线+周线双空头排列 ⇒ 空仓或做空，禁开新多"
    else:
        tier, stage, action = 3, "transition", "none"
        why = []
        if not d_above:
            why.append("日线收%.2f<MA50 %.2f" % (d["close"], d["ma_short"]))
        if not w_above:
            why.append("周线收%.2f<MA10 %.2f" % (w["close"], w["ma_short"]))
        if has_top:
            why.append("含顶部形态（3 阶段不做）")
        verdict = ("P3 观望档｜日线%s / 周线%s ⇒ 不做多（%s）"
                   % (d["stage_cn"], w["stage_cn"], "，".join(why) or "未在短均线上方"))

    t = TIERS.get(tier) or {}
    return {
        "stage": stage, "action": action, "allow_long": bool(tier in (1, 2)),
        "tier": tier, "tier_key": t.get("key"), "tier_cn": t.get("cn"),
        "size_scale": t.get("scale"), "verdict": verdict,
        "day": d, "week": w, "ok": all_ok, "symbol": sym,
    }


def just_entered(bars, sym=None):
    """★ 选股模式「下跌趋势转上升趋势」：昨日不在 P1/P2、今日首次进入 P1/P2。

    老罗 2026-12-04 定的第 9 种**筛选口径**（非战法、不动 rule123）：
    「刚好满足双均线系统的股（可以是跌破又收回，也可以是刚好站上）就是买点」。

    判据（`classify` 的两档放行口径，零新增门槛）：
      今日 tier ∈ (1, 2)  AND  昨日 tier ∉ (1, 2)
    两种形态都覆盖：
      - 「刚好站上」：昨日 P3（价在 MA50 下方）→ 今日站上 ⇒ entered
      - 「跌破又收回」：昨日 P3/P4（跌破）→ 今日收回 ⇒ entered
      - 「连续在 P1/P2」：昨日也在 ⇒ **不算**，只报第一天

    返回
    ----
    {entered, today_tier, prev_tier, today, prev, ok, reason}
      entered   : bool，仅「首次转入」为真
      today_tier: 今日档位（1/2/3/4/None）
      prev_tier : 昨日档位
      ok        : 昨今日都算得出（样本不足 ⇒ False）
      reason    : 中文说明，报告直接引用

    ⚑ fail-open：昨日样本不足 ⇒ entered=False、ok=False，**不误报买点**，也不否决。
    ⚑ 本函数纯函数、不联网、零取数；bars 旧→新，需 ≥ 330 根（周线 60 根）。
    """
    today = classify(bars, sym=sym)
    # 昨日 = 去掉最后一根日线；周线由 resample_weekly 按剩余日线重新聚合，
    # 与「当日收盘后才定型」口径一致（不会把今日半根 bar 混进昨日判定）。
    prev_bars = list(bars or [])[:-1]
    prev = classify(prev_bars, sym=sym)
    tt, pt = today.get("tier"), prev.get("tier")
    ok = bool(today.get("ok") and prev.get("ok"))
    entered = bool(ok and tt in (1, 2) and pt not in (1, 2))
    if not ok:
        reason = "昨/今日均线样本不足（今日ok=%s/昨日ok=%s）⇒ 不报首次转入" % (
            today.get("ok"), prev.get("ok"))
    elif entered:
        reason = ("首次转入 P%s（%s）：昨日 P%s（%s）→ 今日站上短均"
                  "（日线收%.2f vs MA50 %.2f / 周线收%.2f vs MA10 %.2f）"
                  % (tt, today.get("tier_cn"), pt, prev.get("tier_cn"),
                     (today.get("day") or {}).get("close") or 0,
                     (today.get("day") or {}).get("ma_short") or 0,
                     (today.get("week") or {}).get("close") or 0,
                     (today.get("week") or {}).get("ma_short") or 0))
    elif tt in (1, 2):
        reason = "连续在 P%s（昨日 P%s）⇒ 非首次转入，只报第一天" % (tt, pt)
    else:
        reason = "今日 P%s（%s）⇒ 未进入 P1/P2" % (tt, today.get("tier_cn") or "?")
    return {
        "entered": entered, "ok": ok,
        "today_tier": tt, "prev_tier": pt,
        "today": today, "prev": prev, "reason": reason,
    }


_FETCH_N = 330          # 日线需 MA200+斜率20=220；周线需 40+20=60周≈300日 ⇒ 取330


def _fetch_long_bars(sym):
    """独立取 330 根日线（主链通常只传 60~140 根，不够本闸判定）。

    A 股走 quick_strength.fetch_stock_bars（腾讯前复权两跳链，DS-15）；
    美股走同函数内的 bars_source.us_quote 分支。失败返回 []（⇒ unknown 放行）。
    """
    if not sym:
        return []
    try:
        try:
            from gates.quick_strength import fetch_stock_bars
        except ImportError:
            from quick_strength import fetch_stock_bars
        return list(fetch_stock_bars(sym, n=_FETCH_N) or [])
    except Exception:
        return []


def apply_lifecycle_gate(result, bars, sym=None, enabled=True, fetch=False):
    """挂到 plan_entry 出口的方向主闸：冲突时覆盖现役战法结论。

    只做：① 挂 result["ma_lifecycle"]；② 不做多（P3/P4/unknown 之外）时
    把 recommend 压 False、mode→wait；③ 阶段4 额外标 short_allowed；
    ④ **P2 次级档放行但标降档**（`ma_lifecycle_tier2=True` +
    `size_scale_lifecycle=0.6`，不改 qty，是否真降仓由调用方/老罗决定）。
    unknown（样本不足/取数异常）⇒ 不否决。闸放行 ≠ 买入授权。

    ⚑ `fetch`（默认 **False**）：传入 bars 不足 220 根时是否独立取 330 根。
    - False（默认，纯函数）：不足 ⇒ unknown 放行，**绝不联网**。`plan_entry` 走这条，
      因为 `battle_analyze.analyze(n=330)` 已给够 330 根；测试里的合成 bars 也就不会误打网络。
    - True：仅盘中链 CLI 用（它的 daily_bars 只有 60~80 根）。
    """
    if not isinstance(result, dict):
        return result
    if not enabled:
        result["ma_lifecycle"] = {"enabled": False}
        return result
    try:
        use_bars = bars
        if fetch and (not use_bars or len(use_bars) < 220):
            long_bars = _fetch_long_bars(sym)
            if len(long_bars) > len(use_bars or []):
                use_bars = long_bars
        life = classify(use_bars, sym=sym)
        life["bars_n"] = len(use_bars or [])
        life["bars_source"] = "传入bars" if use_bars is bars else "独立取330根"
    except Exception as exc:                      # noqa: BLE001
        result["ma_lifecycle"] = {"enabled": True, "ok": False,
                                  "reason": "判定异常：%s" % exc}
        return result
    result["ma_lifecycle"] = life
    if not life.get("ok"):
        return result
    if life["allow_long"]:
        if life.get("tier") == 2:
            result["ma_lifecycle_tier2"] = True
            result["size_scale_lifecycle"] = life.get("size_scale")
            result["note"] = ("【均线 P2 次级档】%s｜%s"
                              % (life["verdict"], result.get("note") or ""))
        return result
    if life["action"] == "flat_or_short":
        result["short_allowed"] = True
    mode = result.get("mode")
    if mode not in (None, "wait"):
        result["mode_before_lifecycle"] = mode
    result["recommend"] = False
    result["mode"] = "wait"
    result["ma_lifecycle_veto"] = True
    result["verdict"] = "均线生命周期·%s｜%s" % (life["verdict"], result.get("verdict") or "")
    result["note"] = ("【日线+周线生命周期闸】%s；战法买点仅作观察，冲突以本规则为主。｜%s"
                      % (life["verdict"], result.get("note") or ""))
    return result


def apply_lifecycle_to_session(out, sym, daily_bars=None, fetch=True):
    """盘中链（session_decide / us_session_decide）出口适配闸。

    两链 decide() 输出 action ∈ {"能买","不买"}（无 recommend/mode），故单独适配：
    不做多（P3/P4/unknown 之外）且原判「能买」⇒ 压成「不买」，冲突以新规则为主；
    **P2 次级档保持「能买」**，只在 reason 前加降档提示；
    unknown ⇒ 原样放行；阶段4 标 short_allowed。核心 decide() 不动，回归测试不受影响。

    ⚑ `fetch` 默认 **True**：盘中链 daily_bars 通常只有 60~80 根，不足 220，
    必须独立取 330 根才判得动（这是唯一允许自动联网的入口）。
    """
    if not isinstance(out, dict):
        return out
    try:
        use = daily_bars or []
        if fetch and len(use) < 220:
            long_bars = _fetch_long_bars(sym)
            if len(long_bars) > len(use):
                use = long_bars
        life = classify(use, sym=sym)
        life["bars_n"] = len(use)
        out["ma_lifecycle"] = life
        if not life.get("ok"):
            return out
        if life["allow_long"]:
            if life.get("tier") == 2:
                out["ma_lifecycle_tier2"] = True
                out["size_scale_lifecycle"] = life.get("size_scale")
                out["reason"] = ("均线 P2 次级档（%s）｜%s"
                                 % (life["verdict"], out.get("reason") or ""))
            return out
        if life["action"] == "flat_or_short":
            out["short_allowed"] = True
        if out.get("action") == "能买":
            out["action"] = "不买"
            out["ma_lifecycle_veto"] = True
            out["reason"] = ("均线生命周期闸·%s（日线+周线未放行，冲突以本规则为主）。"
                             "｜原判：%s" % (life["verdict"], out.get("reason") or ""))
    except Exception as exc:                      # noqa: BLE001
        out["ma_lifecycle"] = {"ok": False, "reason": "判定异常：%s" % exc}
    return out


def _selftest():
    """合成四阶段 + P2 次级档。周线需 40+20=60 根 ⇒ 日线造 600 根（≈86 周）。"""
    import math

    def mk(days, fn):
        out = []
        for i in range(days):
            c = fn(i)
            out.append({"d": (_dt.date(2024, 1, 1) + _dt.timedelta(days=i)).isoformat(),
                        "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6})
        return out

    def top_path(i):
        # 长期上涨后急跌回落到长期均线附近：均线仍多、价格已破短均
        return 10.0 + 0.10 * i if i < 590 else max(60.0, 69.0 - (i - 590) * 3.0)

    def p2_path(i):
        # 长期下跌 → 低位窄幅震荡（三线仍非多头排列）→ 最后急拉到 MA50 上方
        # 语义：价格在短均线上方、但趋势结构没转多 ⇒ 正是 P2 次级档
        if i < 500:
            return 100.0 - 0.13 * i
        if i < 580:
            return 35.0 + 2.5 * math.sin((i - 500) / 9.0)
        base = 35.0 + 2.5 * math.sin((580 - 500) / 9.0)
        return base + (i - 579) * 0.5

    n = 600
    cases = [
        ("uptrend",   lambda i: 10.0 + 0.08 * i),                     # 稳定上行
        ("downtrend", lambda i: 90.0 - 0.08 * i),                     # 稳定下行
        ("bottom",    lambda i: 20.0 + 0.4 * math.sin(i / 10.0)),     # 长期均线附近窄幅震荡
        ("top",       top_path),                                       # 先涨后急跌回长期均线
    ]
    ok = True
    for want, fn in cases:
        bars = mk(n, fn)
        d = classify_single(bars, "day")
        w = classify_single(resample_weekly(bars), "week")
        flag = "OK" if d["stage"] == want else "FAIL"
        if flag == "FAIL":
            ok = False
        print("[%s] want=%-10s day=%-10s week=%-10s  %s" %
              (flag, want, d["stage"], w["stage"], d["reason"]))

    # P2：双周期都在短均线上方，但未成多头排列 ⇒ 放行且降档
    p2 = classify(mk(n, p2_path), sym="P2")
    p2ok = (p2.get("tier") == 2 and p2["allow_long"] is True
            and p2.get("size_scale") == 0.6)
    print("[%s] P2 反抽站上短均: tier=%s allow_long=%s scale=%s | %s" %
          ("OK" if p2ok else "FAIL", p2.get("tier"), p2["allow_long"],
           p2.get("size_scale"), p2["verdict"]))
    ok = ok and p2ok

    # P1 的 tier 必须是 1、scale 1.0（回归：分级不能把多头排列降级）
    p1 = classify(mk(n, lambda i: 10.0 + 0.08 * i), sym="P1")
    p1ok = p1.get("tier") == 1 and p1["allow_long"] is True and p1.get("size_scale") == 1.0
    print("[%s] P1 多头排列: tier=%s scale=%s" %
          ("OK" if p1ok else "FAIL", p1.get("tier"), p1.get("size_scale")))
    ok = ok and p1ok

    # P4 的 tier 必须是 4 且不放行
    p4 = classify(mk(n, lambda i: 90.0 - 0.08 * i), sym="P4")
    p4ok = p4.get("tier") == 4 and p4["allow_long"] is False
    print("[%s] P4 空头排列: tier=%s allow_long=%s" %
          ("OK" if p4ok else "FAIL", p4.get("tier"), p4["allow_long"]))
    ok = ok and p4ok

    short = classify_single(mk(100, lambda i: 10 + 0.05 * i), "day")
    print("[%s] 样本不足 ⇒ ok=%s（闸应放行）" %
          ("OK" if not short["ok"] else "FAIL", short["ok"]))
    ok = ok and (not short["ok"])
    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    import argparse
    ap = argparse.ArgumentParser(description="均线生命周期四阶段（日线50/150/200 + 周线10/30/40）")
    ap.add_argument("code", nargs="?", help="6位A股代码或美股ticker")
    ap.add_argument("--data", help="本地日线 JSON（含 bars 键）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="合成数据自检四阶段")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    bars = None
    if a.data:
        d = json.load(open(a.data, encoding="utf-8"))
        bars = d.get("bars") or (d.get("data", {}) or {}).get("bars")
    if not bars and a.code:
        try:
            from gates.quick_strength import fetch_stock_bars
        except ImportError:
            from quick_strength import fetch_stock_bars
        bars = fetch_stock_bars(a.code, n=330)
    if not bars:
        print("无法取数（免费源不可达或无本地 bars）→ 生命周期判定中止")
        return 1
    res = classify(bars, sym=a.code)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    else:
        print("=== 均线生命周期 · %s ===" % (a.code or "?"))
        print("综合：%s ｜ tier=%s（%s）｜ 动作：%s ｜ allow_long=%s ｜ 建议仓位×%s" %
              (res["verdict"], res.get("tier"), res.get("tier_cn") or "unknown",
               res["action"], res["allow_long"], res.get("size_scale")))
        for k in ("day", "week"):
            s = res[k]
            print("  %-4s %-6s MA%s/MA%s/MA%s = %s/%s/%s  斜率 %s%%/%s%%  收%s  在MA%d上方=%s" %
                  (k, s.get("stage_cn") or "样本不足",
                   PERIODS[k][0], PERIODS[k][1], PERIODS[k][2],
                   s.get("ma_short"), s.get("ma_mid"), s.get("ma_long"),
                   s.get("slope_mid"), s.get("slope_long"), s.get("close"),
                   PERIODS[k][0], s.get("above_short")))
            print("       %s" % s.get("reason"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
