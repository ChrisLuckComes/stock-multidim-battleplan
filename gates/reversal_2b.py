#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2B 法则 / 123 法则：趋势反转与「突破失败」的代码判定（老罗 2026-12-10 定）。

来源：老罗给的两张图。
  2B 底部：跌破前期低点 → 无法延续下跌 → 重新收回前低上方 ⇒ 潜在趋势反转
  2B 顶部：突破前期高点 → 无法延续上涨 → 重新跌回前高下方 ⇒ 突破失败（多头的 2B）
  123 法则：① 跌破下降趋势线 ② 回踩低点抬高 ③ 突破反弹高点 ⇒ 反转逐级确认

与现有模块的关系（不重复造轮子、不进决策链）：
  · wyckoff_stage._events 的 spring 只判「破 20 日低 + 下影 ≥2%」，
    **缺『收回前低上方』『未再延续』两条**，普通破位也会被标成终极震仓（假信号）；
    本模块是它的严格版，并额外给出「是否已被后续走势证伪」。
  · wyckoff 全库**没有 2B 顶部 / 突破失败**判定，本模块补这一半。
  · 定位＝标注层（与 staged_entry 同级）：不改 recommend / odds / 仓位 / 止损，
    不被 rule123 / session_decide 的决策链 import。

口径（全部可改参，不擅自改默认）：
  · PIVOT_K=3        枢轴点＝左右各 3 根内的唯一极值
  · BREAK_EPS=0.3%   破位/突破幅度，滤掉 1 个 tick 的假破
  · RECOVER_EPS=0.5% 收回幅度，收盘站回前低/前高另一侧才认
  · RECOVER_MAX=8    破位后最多 8 根内必须收回，否则不算 2B（那是真突破）
  · SCAN_MAX=40      前低/前高之后 40 根内找不到破位就跳过该枢轴
  · LOOKBACK=120     只在最近 120 根里找

CLI:
  python gates/reversal_2b.py 300567 [--json] [--bars N]
  python gates/reversal_2b.py --selftest
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

PIVOT_K = 3
BREAK_EPS = 0.003
RECOVER_EPS = 0.005
RECOVER_MAX = 8
REF_BARS = 20        # 「前期低/高点」的回看窗口
SCAN_MAX = 40
LOOKBACK = 120
MIN_BARS = 40


# ─────────────────────────── 工具 ───────────────────────────

def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _r(v, nd=2):
    x = _num(v)
    return round(x, nd) if x is not None else None


def _clean(bars):
    out = []
    for b in bars or []:
        if not isinstance(b, dict):
            continue
        if any(_num(b.get(k)) is None for k in ("o", "h", "l", "c", "v")):
            continue
        if b.get("d") is None:
            continue
        out.append({"d": str(b["d"]), "o": float(b["o"]), "h": float(b["h"]),
                    "l": float(b["l"]), "c": float(b["c"]), "v": float(b["v"])})
    return out


def _pivots(bars, k=PIVOT_K):
    """枢轴低/高点下标。要求是窗口内**唯一**极值，横盘平底不产生一堆假枢轴。"""
    lows, highs = [], []
    n = len(bars)
    for i in range(k, n - k):
        seg = bars[i - k:i + k + 1]
        lv, hv = bars[i]["l"], bars[i]["h"]
        if lv <= min(x["l"] for x in seg) and sum(1 for x in seg if x["l"] == lv) == 1:
            lows.append(i)
        if hv >= max(x["h"] for x in seg) and sum(1 for x in seg if x["h"] == hv) == 1:
            highs.append(i)
    return lows, highs


def _day(bars, i):
    return bars[i]["d"][5:] if 0 <= i < len(bars) else None


# ─────────────────────────── 2B 底部 ───────────────────────────

def find_2b_bottom(bars, break_eps=BREAK_EPS, recover_eps=RECOVER_EPS,
                   recover_max=RECOVER_MAX, lookback=LOOKBACK, ref=REF_BARS):
    """跌破前低 → N 根内收盘收回前低上方 → 且此后未再创新低 ⇒ 2B 底部。

    破位日的定义（关键，不能只认枢轴）：第 i 根同时满足
      a) 是 [i, i+recover_max] 区间的最低（右侧没继续更低 ⇒ 「未延续」）
      b) 低于 [i-ref, i-1] 区间的最低点 P（P 即前期低点支撑）
      c) 其后 recover_max 根内某根收盘 > P（收回）
    平台横盘的低点往往不是枢轴（多个等值低点），只认枢轴会漏掉绝大多数真 2B。
    """
    n = len(bars)
    hits = []
    start_i = max(2, n - lookback)   # i 之前至少 2 根才能取「前期低/高点」
    for i in range(start_i, n):
        right = min(i + 1, n - 1)   # 只看次日是否更低/更高，宽窗口会吞掉「后被证伪」的候选
        if bars[i]["l"] > min(bars[x]["l"] for x in range(i, right + 1)):
            continue
        P = min(bars[x]["l"] for x in range(max(0, i - ref), i))
        pj = min(range(max(0, i - ref), i), key=lambda x: bars[x]["l"])
        if bars[i]["l"] >= P * (1 - break_eps):
            continue
        m = None
        for x in range(i + 1, min(n, i + recover_max + 1)):
            if bars[x]["c"] > P * (1 + recover_eps):
                m = x
                break
        if m is None:
            continue
        sl_i = min(range(i, m + 1), key=lambda x: bars[x]["l"])
        seg_low = bars[sl_i]["l"]
        after = min(bars[x]["l"] for x in range(m + 1, n)) if m + 1 < n else None
        after_cmin = min(bars[x]["c"] for x in range(m + 1, n)) if m + 1 < n else None
        lost_ref = after_cmin is not None and after_cmin < P * (1 - recover_eps)
        broken_again = (after is not None and after < seg_low * (1 - break_eps)) or lost_ref
        hits.append({
            "ref_low": _r(P), "ref_low_d": _day(bars, pj),
            "new_low": _r(seg_low), "break_d": _day(bars, i), "new_low_d": _day(bars, sl_i),
            "recover_close": _r(bars[m]["c"]), "recover_d": _day(bars, m),
            "bars_to_recover": m - sl_i,
            "days_ago": n - 1 - m,
            "valid": (not broken_again),
            "invalid_by": (_r(after_cmin) if lost_ref else _r(after)) if broken_again else None,
            "invalid_why": ("收盘跌回前低 %.2f 下方" % _r(P)) if lost_ref else
                           ("再创新低 %.2f" % _r(after) if broken_again else None),
        })
    if not hits:
        return {"hit": False, "valid": False, "note": "近 %d 根内无「破前低后收回」结构" % lookback}
    best = min(hits, key=lambda h: h["days_ago"])
    best = dict(best)
    best["hit"] = True
    best["note"] = ("2B 底部成立，%d 根前收复，此后未再破 %.2f"
                    % (best["days_ago"], best["new_low"])) if best["valid"] else \
                   ("2B 底部曾成立，但 %s 已破 %.2f ⇒ 证伪" % (best["break_d"], best["new_low"]))
    return best


# ─────────────────────────── 2B 顶部（突破失败） ───────────────────────────

def find_2b_top(bars, break_eps=BREAK_EPS, recover_eps=RECOVER_EPS,
                recover_max=RECOVER_MAX, lookback=LOOKBACK, ref=REF_BARS):
    """突破前高 → N 根内收盘跌回前高下方 → 且此后未再创新高 ⇒ 2B 顶部（突破失败）。

    「突破失败」与 2B 顶部是同一件事：多头一次性冲过前高但守不住，
    收回前高下方即证明突破是假动作。破位日定义与 find_2b_bottom 镜像。
    """
    n = len(bars)
    hits = []
    start_i = max(2, n - lookback)   # i 之前至少 2 根才能取「前期低/高点」
    for i in range(start_i, n):
        right = min(i + 1, n - 1)   # 只看次日是否更低/更高，宽窗口会吞掉「后被证伪」的候选
        if bars[i]["h"] < max(bars[x]["h"] for x in range(i, right + 1)):
            continue
        pj = max(range(max(0, i - ref), i), key=lambda x: bars[x]["h"])
        P = bars[pj]["h"]
        if bars[i]["h"] <= P * (1 + break_eps):
            continue
        m = None
        for x in range(i + 1, min(n, i + recover_max + 1)):
            if bars[x]["c"] < P * (1 - recover_eps):
                m = x
                break
        if m is None:
            continue
        sh_i = max(range(i, m + 1), key=lambda x: bars[x]["h"])
        seg_high = bars[sh_i]["h"]
        after = max(bars[x]["h"] for x in range(m + 1, n)) if m + 1 < n else None
        after_cmax = max(bars[x]["c"] for x in range(m + 1, n)) if m + 1 < n else None
        reclaimed = after_cmax is not None and after_cmax > P * (1 + recover_eps)
        broken_again = (after is not None and after > seg_high * (1 + break_eps)) or reclaimed
        hits.append({
            "ref_high": _r(P), "ref_high_d": _day(bars, pj),
            "new_high": _r(seg_high), "break_d": _day(bars, i), "new_high_d": _day(bars, sh_i),
            "fallback_close": _r(bars[m]["c"]), "fallback_d": _day(bars, m),
            "bars_to_fallback": m - sh_i,
            "days_ago": n - 1 - m,
            "valid": (not broken_again),
            "invalid_by": (_r(after_cmax) if reclaimed else _r(after)) if broken_again else None,
            "invalid_why": ("收盘收复前高 %.2f 上方" % _r(P)) if reclaimed else
                           ("再创新高 %.2f" % _r(after) if broken_again else None),
        })
    if not hits:
        return {"hit": False, "valid": False, "note": "近 %d 根内无「破前高后跌回」结构" % lookback}
    best = min(hits, key=lambda h: h["days_ago"])
    best = dict(best)
    best["hit"] = True
    best["note"] = ("突破失败：%d 根前冲 %.2f 未守住，回落 %.2f 下方，至今未收复"
                    % (best["days_ago"], best["new_high"], best["ref_high"])) if best["valid"] else \
                   ("曾突破失败，但后续 %s 又创 %.2f 新高 ⇒ 失败结论被推翻"
                    % (best["break_d"], best["new_high"]))
    return best


# ─────────────────────────── 123 法则 ───────────────────────────

def rule123(bars, k=PIVOT_K):
    """下降趋势线 → 低点抬高 → 突破反弹高点，逐级确认反转。

    只在「最近一次显著下跌段」上做，避免拿半年前的过时趋势线乱判：
    取近 LOOKBACK 根最低点为原始低点 L，L 之前两个枢轴高点连成下降趋势线。
    """
    n = len(bars)
    if n < MIN_BARS:
        return {"computable": False, "reason": "样本不足 %d<%d" % (n, MIN_BARS), "step": 0}
    s = max(0, n - LOOKBACK)
    lows, highs = _pivots(bars, k)
    seg_low_i = min(range(s, n), key=lambda x: bars[x]["l"])
    orig_low = bars[seg_low_i]["l"]

    pre_highs = [i for i in highs if i < seg_low_i]
    if len(pre_highs) < 2:
        return {"computable": False, "reason": "下跌段前不足两个枢轴高点", "step": 0,
                "orig_low": _r(orig_low), "orig_low_d": _day(bars, seg_low_i)}

    ph2 = pre_highs[-1]
    ph1 = None
    for i in reversed(pre_highs[:-1]):
        if bars[i]["h"] > bars[ph2]["h"]:
            ph1 = i
            break
    if ph1 is None:
        return {"computable": False, "reason": "低点前未形成下降的高点对", "step": 0,
                "orig_low": _r(orig_low), "orig_low_d": _day(bars, seg_low_i)}

    h1, h2 = bars[ph1]["h"], bars[ph2]["h"]
    slope = (h2 - h1) / (ph2 - ph1)

    def line(x):
        return h1 + slope * (x - ph1)

    # ① 收盘站上趋势线
    step1 = None
    for x in range(seg_low_i + 1, n):
        if bars[x]["c"] > line(x):
            step1 = x
            break
    base = {"trendline": {"from_d": _day(bars, ph1), "from_h": _r(h1),
                          "to_d": _day(bars, ph2), "to_h": _r(h2),
                          "slope_pct_per_bar": _r(slope / h1 * 100, 3)},
            "orig_low": _r(orig_low), "orig_low_d": _day(bars, seg_low_i)}
    if step1 is None:
        return dict(base, computable=True, step=0, valid=False,
                    missing=["收盘站上下降趋势线（%.2f 起）" % _r(line(n - 1))],
                    note="仍未突破下降趋势线，旧趋势有效")
    base.update({"step1_d": _day(bars, step1), "step1_close": _r(bars[step1]["c"])})
    # 原始低点冻结在「破线那一刻」：破线之后再创新低不算 123 的底，而是趋势没结束
    orig_low = min(bars[x]["l"] for x in range(s, step1 + 1))
    base["orig_low"] = _r(orig_low)

    # ② 先有「反弹高点」，再有「回踩低点抬高」——顺序不能反。
    #    直接取 step1 之后最低点会把涨停日冲高前的低点误当成回踩（11-30 就是这么错的）。
    hs = [i for i in highs if i > step1]
    rh_i, rh_confirmed = (hs[0], True) if hs else (None, False)
    if rh_i is None and step1 + 1 < n:
        rh_i = max(range(step1 + 1, n), key=lambda x: bars[x]["h"])
    if rh_i is None:
        return dict(base, computable=True, step=1, valid=True,
                    missing=["反弹高点"],
                    note="已破下降趋势线，尚未形成反弹高点")
    RH = bars[rh_i]["h"]
    base.update({"rebound_high": _r(RH), "rebound_high_d": _day(bars, rh_i),
                 "rebound_confirmed": rh_confirmed})

    if rh_i + 1 >= n:
        return dict(base, computable=True, step=1, valid=True,
                    missing=["回踩低点抬高（>%.2f）" % _r(orig_low)],
                    note="反弹高点 %.2f 已出，等回踩确认低点抬高" % _r(RH))
    pj2 = min(range(rh_i + 1, n), key=lambda x: bars[x]["l"])
    if bars[pj2]["l"] <= orig_low:
        return dict(base, computable=True, step=1, valid=False, invalid_d=_day(bars, pj2),
                    missing=["回踩守住原始低点 %.2f" % _r(orig_low)],
                    note="回踩已破原始低点 %.2f ⇒ 123 作废，旧下跌趋势未结束" % _r(orig_low))
    step2 = pj2
    base.update({"step2_d": _day(bars, step2), "step2_low": _r(bars[step2]["l"]),
                 "step2_confirmed": step2 in lows})
    # ③ 收盘突破反弹高点
    step3 = None
    for x in range(step2 + 1, n):
        if bars[x]["c"] > RH:
            step3 = x
            break
    if step3 is None:
        return dict(base, computable=True, step=2, valid=True,
                    missing=["收盘突破反弹高点 %.2f" % _r(RH)],
                    current_vs_high_pct=_r((bars[-1]["c"] / RH - 1) * 100),
                    note="①破线 ②低点抬高 已完成，第③步待收盘突破 %.2f" % _r(RH))

    base.update({"step3_d": _day(bars, step3), "step3_close": _r(bars[step3]["c"])})
    return dict(base, computable=True, step=3, valid=True, missing=[],
                note="123 三步全完成：%s 收盘 %.2f 破 %.2f ⇒ 反转结构确认"
                     % (_day(bars, step3), _r(bars[step3]["c"]), _r(RH)))


# ─────────────────────────── 汇总 ───────────────────────────

def standard_entry(b, t, r123):
    """原图口径的标准买点：形态触发那根 K 线的收盘价。

    - 2B 底部图：红点「重新收复支撑」= recover_close（recover_d）
    - 123 法则图：橙色③「突破反弹高点」= step3_close（step3_d）
    - 2B 顶部是「突破失败」= 离场信号，不是买点，不进候选。
    - 只有 valid 的形态才算；2B 底被证伪 / 123 未走完第③步都不给。
    - 多个有效形态并存时，primary 取触发日最近者；all 列出全部候选供对照。
    ⚑ 这是「图上标准买点」，不是可执行下单价：不含止损/目标/仓位，
      也不过双均线闸 + 威科夫 + 板块 D0（标注层边界不变）。
    """
    cands = []
    if b.get("hit") and b.get("valid") and b.get("recover_d"):
        cands.append({"day": b["recover_d"], "price": _r(b["recover_close"]),
                      "source": "2B底·重新收复支撑"})
    if r123.get("computable") and r123.get("step") == 3 and r123.get("valid") and r123.get("step3_d"):
        cands.append({"day": r123["step3_d"], "price": _r(r123["step3_close"]),
                      "source": "123·突破反弹高点"})
    if not cands:
        return {"hit": False, "price": None, "day": None, "source": None, "all": []}
    cands.sort(key=lambda x: x["day"])
    p = cands[-1]
    return {"hit": True, "price": p["price"], "day": p["day"], "source": p["source"],
            "all": cands}


def analyze(bars):
    bars = _clean(bars)
    n = len(bars)
    if n < MIN_BARS:
        return {"computable": False, "reason": "样本不足 %d<%d" % (n, MIN_BARS), "bars": n}
    b, t, r123 = find_2b_bottom(bars), find_2b_top(bars), rule123(bars)
    return {
        "computable": True, "bars": n, "as_of": bars[-1]["d"], "close": _r(bars[-1]["c"]),
        "bottom_2b": b,
        "top_2b": t,
        "rule123": r123,
        "standard_entry": standard_entry(b, t, r123),
    }


def _verdict(r):
    """一句话结论：反转成立 / 突破失败 / 都没发生。"""
    b, t, r123 = r.get("bottom_2b") or {}, r.get("top_2b") or {}, r.get("rule123") or {}
    tags = []
    if b.get("hit") and b.get("valid"):
        tags.append("2B 底部成立")
    if t.get("hit") and t.get("valid"):
        tags.append("2B 顶部（突破失败）")
    st = r123.get("step")
    if st == 3:
        tags.append("123 三步确认")
    elif st == 2:
        tags.append("123 走到②")
    elif st == 1:
        tags.append("123 走到①")
    if not tags:
        return "无反转/失败结构（既未 2B，也未跑完 123）"
    return " / ".join(tags)


def _fmt(code, r):
    if not r.get("computable"):
        return "%s · 不可计算：%s" % (code, r.get("reason"))
    b, t, r123 = r["bottom_2b"], r["top_2b"], r["rule123"]
    L = ["%s · 截至 %s 收 %.2f（%d 根）" % (code, r["as_of"], r["close"], r["bars"]),
         "结论：%s" % _verdict(r), ""]
    if b.get("hit"):
        L.append("【2B 底部】%s 破前低 %.2f（%s）→ %s 创新低 %.2f，%s 收 %.2f 收回（%d 根内）%s"
                 % (b["break_d"], b["ref_low"], b["ref_low_d"],
                    b.get("new_low_d") or b["break_d"], b["new_low"],
                    b["recover_d"], b["recover_close"], b["bars_to_recover"],
                    "，至今未再破 ⇒ 有效" if b["valid"]
                    else "，但已%s ⇒ 证伪" % (b.get("invalid_why") or b["invalid_by"])))
    else:
        L.append("【2B 底部】未出现 —— %s" % b.get("note"))
    if t.get("hit"):
        L.append("【2B 顶部】%s 破前高 %.2f（%s）→ %s 冲 %.2f，%s 收 %.2f 跌回%s"
                 % (t["break_d"], t["ref_high"], t["ref_high_d"],
                    t.get("new_high_d") or t["break_d"], t["new_high"],
                    t["fallback_d"], t["fallback_close"],
                    "，至今未收复 ⇒ 突破失败成立" if t["valid"]
                    else "，但后续%s ⇒ 失败被推翻" % (t.get("invalid_why") or t["invalid_by"])))
    else:
        L.append("【2B 顶部】未出现 —— %s" % t.get("note"))
    if r123.get("computable"):
        tl = r123["trendline"]
        L.append("【123 法则】第 %d 步 ｜ 趋势线 %s→%s 斜率 %+.2f%%/根"
                 % (r123["step"], tl["from_d"], tl["to_d"], tl["slope_pct_per_bar"]))
        if r123.get("step1_d"):
            L.append("  ① %s 收盘 %.2f 站上趋势线" % (r123["step1_d"], r123["step1_close"]))
        if r123.get("step2_d"):
            L.append("  ② %s 回踩低点 %.2f > 原始低点 %.2f" % (r123["step2_d"], r123["step2_low"], r123["orig_low"]))
        if r123.get("step3_d"):
            L.append("  ③ %s 收盘 %.2f 破反弹高点 %.2f" % (r123["step3_d"], r123["step3_close"], r123["rebound_high"]))
        if r123.get("missing"):
            L.append("  尚缺：%s" % "；".join(r123["missing"]))
    else:
        L.append("【123 法则】不可计算：%s" % r123.get("reason"))
    L.append("")
    se = r.get("standard_entry") or {}
    if se.get("hit"):
        L.append("【标准买点·原图口径】%s 收 %.2f（%s）"
                 % (se["day"], se["price"], se["source"]))
        if len(se.get("all") or []) > 1:
            L.append("  并存候选：%s"
                     % "；".join("%s %.2f(%s)" % (c["day"], c["price"], c["source"])
                                 for c in se["all"]))
    else:
        L.append("【标准买点·原图口径】无有效底部形态 ⇒ 不给买点（2B顶是卖点不算）")
    L.append("")
    L.append("标注层：只识别结构，不构成买卖结论；开仓仍认 双均线闸 + 威科夫 + 板块 D0。")
    return "\n".join(L)


def _selftest():
    """合成 5 根枢轴的最小用例，锁死判据不被后续改动破坏。"""
    def mk(d, o, h, l, c, v=1e6):
        return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}

    # 2B 底部：100 平台 → 破到 95 → 次日收回 101 → 后续不再破
    bars = [mk("2026-01-%02d" % (i + 1), 100, 101, 99.5, 100) for i in range(6)]
    bars += [mk("2026-01-07", 100, 100.5, 94.8, 96),
             mk("2026-01-08", 96, 101.5, 95.5, 101),
             mk("2026-01-09", 101, 102, 100.5, 101.5)]
    bars += [mk("2026-01-%02d" % (10 + i), 101, 102, 100.5, 101.5) for i in range(6)]
    b = find_2b_bottom(bars)
    assert b["hit"] and b["valid"], b
    assert abs(b["ref_low"] - 99.5) < 1e-6, b

    # 2B 顶部：100 平台 → 冲 106 → 次日收回 99 → 后续不再新高
    bars2 = [mk("2026-01-%02d" % (i + 1), 100, 100.5, 99.5, 100) for i in range(6)]
    bars2 += [mk("2026-01-07", 100, 106.2, 99.8, 105),
              mk("2026-01-08", 105, 105.5, 98.5, 99),
              mk("2026-01-09", 99, 99.5, 97.5, 98)]
    bars2 += [mk("2026-01-%02d" % (10 + i), 98, 99.5, 96.5, 98) for i in range(6)]
    t = find_2b_top(bars2)
    assert t["hit"] and t["valid"], t
    assert abs(t["ref_high"] - 100.5) < 1e-6, t

    # 破位后不收回（一路新低）⇒ 不算 2B
    bars3 = [mk("2026-01-%02d" % (i + 1), 100, 101, 99.5, 100) for i in range(6)]
    for i in range(8):
        bars3.append(mk("2026-01-%02d" % (7 + i), 96 - i, 97 - i, 93 - i, 94 - i))
    assert not find_2b_bottom(bars3)["hit"]

    # 标准买点：2B 底有效 ⇒ 取收复那根收盘；2B 顶不算买点
    se = standard_entry(b, find_2b_top(bars), {"computable": False})
    assert se["hit"] and abs(se["price"] - 101.0) < 1e-6 and se["day"] == "01-08", se
    se2 = standard_entry({"hit": False}, t, {"computable": False})
    assert not se2["hit"] and se2["price"] is None, se2
    # 多形态并存取触发最近者
    se3 = standard_entry(
        {"hit": True, "valid": True, "recover_d": "2026-01-08", "recover_close": 101.0},
        {}, {"computable": True, "step": 3, "valid": True,
             "step3_d": "2026-01-10", "step3_close": 105.0})
    assert se3["price"] == 105.0 and len(se3["all"]) == 2, se3

    print("selftest ok: 2B bottom / 2B top / 假破不误判 / 标准买点 四条通过")


def main():
    ap = argparse.ArgumentParser(description="2B 法则 / 123 法则 结构识别")
    ap.add_argument("code", nargs="?", help="A 股 6 位代码，可带 sh/sz 前缀")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bars", type=int, default=200)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if not a.code:
        ap.error("需要 code 或 --selftest")

    import ash_market
    from bars_source import ash_bars
    prefix, num = ash_market.split_code(a.code)
    bars, src, notes = ash_bars(prefix, num, n=a.bars)
    if not bars:
        print("%s · 取数失败：%s" % (a.code, notes))
        return 2
    r = analyze(bars)
    r["code"] = num
    r["src"] = src
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(_fmt(num, r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
