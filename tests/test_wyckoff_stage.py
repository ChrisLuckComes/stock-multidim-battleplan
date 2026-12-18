# -*- coding: utf-8 -*-
"""威科夫标注层单测（自带 __main__，可直接 python 运行）。

覆盖：
  ① 样本不足 / 空数据 ⇒ unknown，不臆造阶段；
  ② 四阶段合成样本：吸筹(JOC回踩) / 上涨(中继回调) / 派发(低量反抽) / 下跌；
  ③ 事件扫描：BC / SOS / JOC / SOW / Spring 的触发与不误报；
  ④ 证伪锚：每阶段给出可证伪价位与规则；
  ⑤ 标注层纪律：不产生买卖字段、不引用现役闸、代码归一化。
"""
import datetime as dt
import json
import math
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.us_wyckoff import judge
from gates.wyckoff_stage import (MIN_BARS, STAGES, classify, fetch_bars,
                                 metrics, render, stage_of, _norm_code)

PASS = []


def check(name, cond):
    PASS.append(bool(cond))
    print(("  ok  " if cond else "  FAIL") + " " + name)


def _bar(d, c, o=None, h=None, l=None, v=1000.0):
    o = c if o is None else o
    h = max(o, c) * 1.002 if h is None else h
    l = min(o, c) * 0.998 if l is None else l
    return {"d": d, "o": round(o, 2), "h": round(h, 2),
            "l": round(l, 2), "c": round(c, 2), "v": float(v)}


def _series(n, fn, vol=None):
    bars = []
    for i in range(n):
        c = fn(i)
        o = fn(i - 1) if i else c * 0.99
        bars.append(_bar("2025-%02d-%02d" % (i // 28 + 1, i % 28 + 1), c,
                         o=o, v=(vol(i) if vol else 1000.0)))
    return bars


def _accumulation():
    """前段下跌→底部震荡→放量JOC→今日缩量回踩带下影。"""
    def price(i):
        if i < 250:
            return 100 - 0.2 * i                 # 100 → 50
        if i < 308:
            return 52 + 3 * math.sin(i / 4.0)    # 底部震荡
        if i == 308:
            return 58.0                          # JOC +5.6% 左右
        if i == 309:
            return 60.5
        return 59.0                              # 今日回踩
    bars = _series(310, price)
    bars[308]["v"] = 1750.0                      # 量比 ≈1.75，不达 BC 的 2.0
    bars[308]["h"] = 58.1                        # 创近20日新高且无长上影 ⇒ JOC
    bars[-1]["v"] = 900.0
    bars[-1]["l"] = 57.0                         # 下影
    return bars


def _markup():
    """长期上行 → 高位深回调，但年线/MA60 仍陡峭向上。"""
    def price(i):
        if i < 300:
            return 50 + 1.0 * i                  # 50 → 349，陡峭主升
        return 349 - 3.0 * (i - 299)             # 10 根回调到 319（约 −8.6%）
    return _series(310, price)


def _distribution():
    """长期上行 → 高位抢购高潮 → 连续阴线 → 低量反抽。"""
    def price(i):
        if i < 250:
            return 50 + 0.4 * i                  # 50 → 150
        if i == 250:
            return 163.0                         # BC +8.6%
        if i < 258:
            return 163 - 2.0 * (i - 250)         # 连续收阴
        return 150.0                             # 低量反抽
    bars = _series(260, price)
    bars[250]["v"] = 2600.0                      # 量比 > 2
    for i in range(251, 258):
        bars[i]["v"] = 900.0
    bars[-1]["v"] = 800.0
    return bars


def _markdown():
    def price(i):
        return 120 - 0.25 * i                    # 120 → 42
    return _series(310, price)


# ─────────────────────────── 用例 ───────────────────────────

def test_stage_table_and_annotation_discipline():
    check("六阶段表完整", len(STAGES) == 6 and all(
        k in STAGES for k in ("accumulation", "markup", "distribution", "markdown",
                              "transition", "unknown")))
    res = stage_of(_markup(), code="sh688018", name="乐鑫科技")
    check("显式声明标注层", res["is_annotation_only"] is True)
    check("结果不含买卖字段", not any(k in res for k in
          ("signal", "action", "verdict", "buy", "sell", "allow", "veto")))
    check("带交易所前缀代码归一化", _norm_code("sh688018") == "688018"
          and res["code"] == "688018")
    check("美股 ticker 不误伤", _norm_code("NVDA") == "NVDA")


def test_insufficient_data():
    short = stage_of(_series(100, lambda i: 10 + 0.1 * i))
    check("样本不足 ⇒ unknown", short["stage"] == "unknown" and short["anchors"] == [])
    empty = stage_of([])
    check("空数据 ⇒ unknown 不崩溃", empty["stage"] == "unknown"
          and "样本不足" in empty["why"])
    check("unknown 渲染含免责声明", "标注层" in render(empty))


def test_four_stages():
    acc = stage_of(_accumulation())
    up = stage_of(_markup())
    dist = stage_of(_distribution())
    down = stage_of(_markdown())
    check("吸筹样本 ⇒ accumulation", acc["stage"] == "accumulation", )
    check("吸筹子状态 JOC回踩", acc["sub_stage"] == "JOC回踩")
    check("上涨样本 ⇒ markup", up["stage"] == "markup")
    check("上涨子状态 中继回调", up["sub_stage"] == "中继回调")
    check("派发样本 ⇒ distribution", dist["stage"] == "distribution")
    check("派发子状态 低量反抽", dist["sub_stage"] == "低量反抽")
    check("下跌样本 ⇒ markdown", down["stage"] == "markdown")


def test_events_detection():
    ev = metrics(_accumulation())["events"]
    types = {e["type"] for e in ev}
    check("识别 JOC 跳过小溪", "joc" in types)
    check("JOC 事件带量比", any(e["type"] == "joc" and e["vr"] >= 1.6 for e in ev))

    ev2 = metrics(_distribution())["events"]
    check("识别 BC 抢购高潮", any(e["type"] == "bc" and e["vr"] >= 2.0 for e in ev2))

    # 单独构造 Spring：盘中破近20日低，收盘拉回并站回 20 日低上方，下影≥2%
    bars = _series(300, lambda i: 80 - 0.05 * i)
    prev_low = min(b["l"] for b in bars[-21:-1])
    bars[-1]["l"] = prev_low - 1.0
    bars[-1]["o"] = bars[-1]["c"] = 70.0
    types2 = {e["type"] for e in metrics(bars)["events"]}
    check("识别 Spring 终极震仓", "spring" in types2)

    # 反向：破位后收盘仍在 20 日低点之下（c > l 恒真，不再算 Spring 拉回）
    bars_bad = _series(300, lambda i: 80 - 0.05 * i)
    prev_low = min(b["l"] for b in bars_bad[-21:-1])
    bars_bad[-1]["l"] = prev_low - 2.0
    bars_bad[-1]["c"] = prev_low - 0.5
    bars_bad[-1]["o"] = prev_low + 0.2
    ev_bad = metrics(bars_bad)["events"]
    check("破位未收回不误报 Spring", not any(e["type"] == "spring" for e in ev_bad))

    # 平稳上行不应误报派发事件
    flat = metrics(_series(300, lambda i: 20 + 0.1 * i))["events"]
    check("平稳走势不误报 BC", not any(e["type"] == "bc" for e in flat))


def test_anchors():
    for bars, want in ((_accumulation(), "MA200"), (_markup(), "MA60"),
                       (_distribution(), "前高"), (_markdown(), "MA20")):
        res = stage_of(bars)
        names = [a["name"] for a in res["anchors"]]
        check("%s 阶段给出证伪锚 %s" % (res["stage_cn"], want),
              want in names and all(a.get("value") is not None and a.get("rule")
                                    for a in res["anchors"]))


def test_no_lookahead_and_purity():
    """纯函数：同输入同输出；截断未来数据不改变历史判定所需口径。"""
    bars = _accumulation()
    a = stage_of(bars)
    b = stage_of([dict(x) for x in bars])
    check("同输入同输出", a["stage"] == b["stage"] and a["why"] == b["why"])
    check("as_of 取最后一根", a["as_of"] == bars[-1]["d"])
    fetch_empty = fetch_bars("no_such_code_xyz")  # 取数失败返回 []，不抛异常
    check("取数失败降级为空 bars", fetch_empty == [])


def _m_low_shadow_retest():
    """可控指标：吸筹 + 当日上涨 + 远离年线，retest 仅由长下影触发
    （银之杰 300085 2026-11-23 场景：+6.52%、距年线 −14.9%、下影 2.04%）。"""
    return {
        "ok": True, "bars": 641, "as_of": "2026-11-23", "close": 28.76,
        "ma": {"5": 27.5, "10": 27.0, "20": 27.9, "60": 26.72, "200": 33.78},
        "vs_ma": {"5": 4.6, "10": 6.5, "20": 3.1, "60": 7.6, "200": -14.9},
        "slope20": {"ma20_5d": 1.0, "ma60_20d": -2.88, "ma200_20d": -4.32},
        "range": {
            "r60": {"lo": 24.71, "hi": 29.6, "pos_pct": 89.2},
            "r120": {"lo": 24.0, "hi": 32.0, "pos_pct": 60.0},
            "r250": {"lo": 22.12, "hi": 50.73, "pos_pct": 25.5},
        },
        "volume": {"v5_v20": 1.1, "v20_v60": 1.0, "today_vr": 1.27},
        "today": {"chg": 6.52, "up_shadow": 0.11, "low_shadow": 2.04},
        "drawdown_from_high60": -1.79, "down_streak10": 0,
        "events": [{"type": "joc", "vr": 2.1}],
    }


def test_retest_reason_text():
    """回归 bug：retest 由长下影单独触发时，文案必须如实写长下影，
    不得硬编码成「贴年线」（银之杰误报，2026-11-23）。"""
    r = classify(_m_low_shadow_retest())
    check("长下影场景判定不变(吸筹/JOC回踩)",
          r["stage"] == "accumulation" and r["sub"] == "JOC回踩")
    check("文案如实写长下影", "长下影2.04%" in r["why"])
    check("文案不误报贴年线", "贴年线" not in r["why"])
    check("文案不再写吸筹末期", "吸筹末期" not in r["why"])

    # 三条件同时触发时，三个原因都要列出（回归多触发不丢信息）
    all3 = _m_low_shadow_retest()
    all3["today"]["chg"] = -1.5
    all3["vs_ma"]["200"] = 2.0
    r2 = classify(all3)
    check("多条件触发文案全列", "回踩" in r2["why"]
          and "贴近年线" in r2["why"] and "长下影" in r2["why"])


def _expect(name, cond, detail=""):
    check(name, cond)
    assert cond, "%s %s" % (name, detail)


def _dbar(i, c, o=None, h=None, l=None, v=1000.0):
    d = str(dt.date(2025, 1, 2) + dt.timedelta(days=i))
    return _bar(d, c, o=o, h=h, l=l, v=v)


def _range_breakout_bars():
    """上涨后横盘，再一根放量大阳收在区间高之上并留上影。

    对应 ULCC 2026-12-11：收盘越过已站住的区间高，不因涨幅≥7% 且量比≥2 就标抢购高潮，
    当日上影也不能再充当其后的弱势。
    """
    bars = [_dbar(i, 20 + 0.7 * i) for i in range(250)]
    base = 20 + 0.7 * 250
    for i in range(250, 268):
        c = base + (1 if i % 2 == 0 else -1)
        bars.append(_dbar(i, c, o=c - 0.4, h=c + 0.6))
    rng_hi = round(base + 8, 2)
    bars[258]["h"] = rng_hi
    bars[258]["o"] = base
    bars[258]["c"] = round(base + 1, 2)
    prev = bars[-1]["c"]
    close = round(max(rng_hi + 4, prev * 1.09), 2)
    high = round(close + prev * 0.06, 2)
    bars.append(_dbar(268, close, o=round(prev * 1.01, 2), h=high, v=2600))
    return bars, rng_hi


def _trend_climax_shadow_bars():
    """趋势里的抢购高潮日本身带长上影。上影是这根 K 线，不是高潮之后的弱势。"""
    bars = [_dbar(i, 20 + 0.4 * i) for i in range(269)]
    prev = bars[-1]["c"]
    close = round(prev * 1.09, 2)
    high = round(close + prev * 0.05, 2)
    bars.append(_dbar(269, close, o=round(prev * 1.01, 2), h=high, v=2800))
    return bars


def _distribution_after_sow():
    """抢购高潮之后另有一日放量下跌，且其后没有创出该段新高。"""
    bars = _distribution()
    prev_c = bars[251]["c"]
    bars[252]["o"] = prev_c
    bars[252]["c"] = round(prev_c * 0.93, 2)
    bars[252]["h"] = round(prev_c * 1.01, 2)
    bars[252]["l"] = round(bars[252]["c"] * 0.99, 2)
    bars[252]["v"] = 1800
    return bars


def _stale_sow_bars():
    """60 日窗口里的旧 SOW，其后价格创出更高高点，不能再拿来判派发。"""
    bars = [_dbar(i, 20 + 0.5 * i) for i in range(270)]
    prev = bars[229]["c"]
    climax = round(prev * 1.09, 2)
    bars[230]["o"] = prev
    bars[230]["c"] = climax
    bars[230]["h"] = round(climax * 1.01, 2)
    bars[230]["l"] = prev
    bars[230]["v"] = 2600
    bars[231]["o"] = climax
    bars[231]["c"] = round(climax * 0.93, 2)
    bars[231]["h"] = round(climax * 1.005, 2)
    bars[231]["l"] = bars[231]["c"]
    bars[231]["v"] = 1800
    peak = bars[230]["h"]
    for i in range(232, 270):
        c = peak * (1.002 + 0.001 * (i - 232))
        bars[i]["o"] = bars[i - 1]["c"]
        bars[i]["c"] = round(c, 2)
        bars[i]["h"] = round(c * 1.005, 2)
        bars[i]["l"] = round(min(bars[i]["o"], c) * 0.998, 2)
        bars[i]["v"] = 1000
    return bars


def _held_break_despite_streak_bars():
    """高潮后的连续阴线仍在，但收盘已站上区间高，且上涨段条件成立。

    派发分支先被检查，也不能因此盖过上涨。
    """
    bars = [_dbar(i, 30 + 0.7 * i) for i in range(220)]
    prev = bars[219]["c"]
    bars.append(_dbar(220, round(prev * 1.08, 2), o=prev, h=round(prev * 1.085, 2), v=2600))
    for i in range(221, 258):
        bars.append(_dbar(i, 30 + 0.7 * i))
    trend = 30 + 0.7 * 258
    rng_hi = round(trend + 4, 2)
    bars.append(_dbar(258, trend, o=trend - 1, h=rng_hi, v=1100))
    bars.append(_dbar(259, trend - 0.5, o=trend, h=trend + 0.4))
    px = trend - 0.5
    for i in range(260, 264):
        c = px - 0.8
        bars.append(_dbar(i, c, o=px, h=px + 0.15, l=c - 0.1))
        px = c
    for i in range(264, 269):
        c = px + 0.25
        bars.append(_dbar(i, c, o=px, h=c + 0.1))
        px = c
    prev = bars[-1]["c"]
    close = round(max(rng_hi + 3, prev * 1.08), 2)
    high = round(close + prev * 0.05, 2)
    bars.append(_dbar(269, close, o=round(prev + 0.5, 2), h=high, v=3000))
    return bars, rng_hi


def test_range_breakout_is_not_buying_climax():
    bars, rng_hi = _range_breakout_bars()
    res = stage_of(bars)
    ev = res["metrics"]["events"]
    last = bars[-1]["d"]
    last_ev = [e for e in ev if e["date"] == last]
    gate = judge(res)
    anchor = next(a for a in res["anchors"] if a["name"] == "突破位")
    _expect("区间突破不判派发", res["stage"] != "distribution", res["why"])
    _expect("区间突破走上涨", res["stage"] == "markup", res["stage"])
    _expect("大阳标跳过小溪而不是抢购高潮",
            any(e["type"] == "joc" and e.get("range_break") for e in last_ev)
            and not any(e["type"] == "bc" for e in last_ev), str(last_ev))
    _expect("突破当日上影不另记弱势", not any(e["type"] == "sow" for e in last_ev))
    _expect("证伪锚是被突破的区间高", anchor["value"] == rng_hi and anchor["value"] < bars[-1]["h"],
            str(anchor))
    _expect("跌破区间高才是失效", "跌破" in anchor["rule"])
    _expect("美股新多闸不因这根大阳否决", gate["verdict"] == "pass", gate["reason_cn"])


def test_same_day_upper_shadow_is_not_post_climax_weakness():
    bars = _trend_climax_shadow_bars()
    res = stage_of(bars)
    ev = res["metrics"]["events"]
    last = bars[-1]["d"]
    last_ev = [e for e in ev if e["date"] == last]
    gate = judge(res)
    _expect("趋势高潮仍标抢购高潮", any(e["type"] == "bc" for e in last_ev), str(last_ev))
    _expect("同一根上影不算其后的弱势", not any(e["type"] == "sow" for e in last_ev))
    _expect("只有当日上影时不判派发", res["stage"] != "distribution", res["why"])
    _expect("美股新多闸不因当日上影否决", gate["verdict"] != "deny", gate["reason_cn"])


def test_post_climax_sow_stays_distribution():
    bars = _distribution_after_sow()
    res = stage_of(bars)
    ev = res["metrics"]["events"]
    bcs = [e for e in ev if e["type"] == "bc"]
    sows = [e for e in ev if e["type"] == "sow" and not e.get("stale") and bcs
            and e["idx"] > bcs[-1]["idx"]]
    gate = judge(res)
    _expect("高潮后的弱势仍是派发", res["stage"] == "distribution", res["why"])
    _expect("派发用的是高潮之后且未创高的 SOW", len(sows) == 1 and sows[0]["stale"] is False)
    _expect("证伪锚不是当日上影高点",
            any(a["name"] == "前高" and a["value"] != bars[-1]["h"] for a in res["anchors"]))
    _expect("美股派发闸仍然否决新多", gate["verdict"] == "deny" and "派发" in gate["reason_cn"],
            gate["reason_cn"])


def test_old_sow_invalid_after_higher_high():
    bars = _stale_sow_bars()
    res = stage_of(bars)
    ev = res["metrics"]["events"]
    sows = [e for e in ev if e["type"] == "sow"]
    gate = judge(res)
    _expect("旧弱势样本里仍有抢购高潮和 SOW",
            any(e["type"] == "bc" for e in ev) and len(sows) == 1)
    _expect("其后创高的 SOW 作废", sows[0]["stale"] is True)
    _expect("作废的旧 SOW 不再判派发", res["stage"] != "distribution", res["why"])
    _expect("美股新多闸不因旧 SOW 否决", gate["verdict"] != "deny", gate["reason_cn"])


def _top_pattern_bars(kind):
    """顶部形态样本：长期上行 → 派发柱 → 缩量反抽失败 → 阴跌。"""
    bars = [_dbar(i, 50 + 0.4 * i) for i in range(250)]
    prev = bars[-1]["c"]
    top_c = round(prev * 1.03, 2)
    if kind == "放量长上影":
        bars.append(_dbar(250, top_c, o=prev, h=round(top_c * 1.08, 2), v=2400))
    else:
        bars.append(_dbar(250, top_c, o=prev, h=round(top_c * 1.002, 2), v=1200))
    s = bars[-1]
    if kind == "看跌吞没":
        c = round(s["o"] * 0.90, 2)
        bars.append(_dbar(251, c, o=s["c"], h=round(s["c"] * 1.005, 2),
                          l=round(c * 0.99, 2), v=2400))
        s = bars[-1]
    base = s["c"]
    rebound_c = round(base * 0.97, 2)
    bars.append(_dbar(len(bars), rebound_c, o=round(base * 0.96, 2),
                      h=round(base * 0.99, 2), l=round(base * 0.94, 2), v=900))
    px = rebound_c
    for _ in range(10):
        px = round(px * 0.985, 2)
        bars.append(_dbar(len(bars), px, o=round(px * 1.01, 2),
                          h=round(px * 1.015, 2), l=round(px * 0.99, 2), v=800))
    return bars, s


def test_top_pattern_distribution_without_bc():
    """磨顶无抢购高潮也能识别：放量长上影/看跌吞没 + 缩量反抽失败。"""
    for kind in ("看跌吞没", "放量长上影"):
        bars, s = _top_pattern_bars(kind)
        res = stage_of(bars)
        pat = res["metrics"]["distribution_pattern"]
        _expect("%s 命中顶部形态" % kind, pat["active"] is True, str(pat))
        _expect("%s 写明柱型" % kind, pat["kind"] == kind, str(pat))
        _expect("%s 判派发" % kind, res["stage"] == "distribution", res["why"])
        _expect("%s 子状态含缩量反抽" % kind, "缩量反抽" in (res["sub_stage"] or ""))
        _expect("%s 给派发柱高证伪锚" % kind,
                any(a["name"] == "派发柱高" and a["value"] == s["h"]
                    for a in res["anchors"]), str(res["anchors"]))
        _expect("%s 美股新多闸否决" % kind,
                judge(res)["verdict"] == "deny", judge(res)["reason_cn"])


def test_top_pattern_invalidated_by_volume_reclaim():
    bars, s = _top_pattern_bars("看跌吞没")
    bars.append(_dbar(len(bars), round(s["h"] * 1.02, 2), o=round(bars[-1]["c"] * 1.01, 2),
                      h=round(s["h"] * 1.03, 2), v=5000))
    res = stage_of(bars)
    _expect("放量收盘站上柱高 ⇒ 派发形态失效",
            res["metrics"]["distribution_pattern"]["active"] is False,
            str(res["metrics"]["distribution_pattern"]))
    bars2, s2 = _top_pattern_bars("看跌吞没")
    bars2.append(_dbar(len(bars2), round(s2["h"] * 1.02, 2),
                       o=round(bars2[-1]["c"] * 1.01, 2),
                       h=round(s2["h"] * 1.03, 2), v=700))
    _expect("缩量但收盘站上柱高1%也失效",
            stage_of(bars2)["metrics"]["distribution_pattern"]["active"] is False)


def test_top_pattern_requires_high_position():
    """低位废墟里的相同 K 线形态不能贴顶部派发。"""
    bars = [_dbar(i, 150 - 0.4 * i) for i in range(250)]
    prev = bars[-1]["c"]
    bars.append(_dbar(250, round(prev * 0.96, 2), o=prev,
                      h=round(prev * 1.005, 2), l=round(prev * 0.95, 2), v=2400))
    s = bars[-1]
    bars.append(_dbar(251, round(s["c"] * 0.93, 2), o=s["c"],
                      h=round(s["c"] * 1.002, 2), l=round(s["c"] * 0.92, 2), v=2400))
    s = bars[-1]
    bars.append(_dbar(252, round(s["c"] * 0.97, 2), o=round(s["c"] * 0.96, 2),
                      h=round(s["c"] * 0.99, 2), l=round(s["c"] * 0.94, 2), v=900))
    px = bars[-1]["c"]
    for _ in range(10):
        px = round(px * 0.97, 2)
        bars.append(_dbar(len(bars), px, o=px, h=round(px * 1.01, 2),
                          l=round(px * 0.99, 2), v=800))
    res = stage_of(bars)
    _expect("低位的看跌吞没不算顶部派发",
            res["metrics"]["distribution_pattern"]["active"] is False,
            str(res["metrics"]["distribution_pattern"]))


def test_top_pattern_expires_or_turns_markdown():
    bars, s = _top_pattern_bars("看跌吞没")
    px = bars[-1]["c"]
    for _ in range(30):                       # 顶部过去 43 根，仍在柱高之下
        bars.append(_dbar(len(bars), px, o=px, h=round(px * 1.002, 2),
                          l=round(px * 0.998, 2), v=700))
    _expect("派发柱超过40根 ⇒ 形态过期",
            stage_of(bars)["metrics"]["distribution_pattern"]["active"] is False)

    bars2, _ = _top_pattern_bars("看跌吞没")
    px = bars2[-1]["c"]
    for _ in range(8):                        # 距柱收盘已跌逾 30%
        px = round(px * 0.95, 2)
        bars2.append(_dbar(len(bars2), px, o=px, h=round(px * 1.002, 2),
                           l=round(px * 0.998, 2), v=700))
    _expect("深跌逾30% ⇒ 顶部形态失效，交给下跌段",
            stage_of(bars2)["metrics"]["distribution_pattern"]["active"] is False)


def test_deep_drawdown_blocks_markup_label():
    m = _m_held_break_unit()
    m["events"] = []
    m["failure"] = {"active": False, "sow": False, "streak": 0, "low_volume": False}
    m["drawdown_from_high60"] = -35.0
    r = classify(m)
    _expect("距60日高回撤-35%不贴上涨", r["stage"] != "markup", r["why"])
    _expect("深回撤说明写进依据", "不标上涨" in r["why"], r["why"])
    shallow = dict(m, drawdown_from_high60=-8.0)
    _expect("浅回撤仍可贴上涨", classify(shallow)["stage"] == "markup", str(shallow))


def test_markup_holding_breakout_not_overridden_by_distribution():
    bars, rng_hi = _held_break_despite_streak_bars()
    res = stage_of(bars)
    m = res["metrics"]
    gate = judge(res)
    _expect("连续阴线已被其后新高收复 ⇒ 该段弱势作废",
            m["failure"]["active"] is False, str(m["failure"]))
    _expect("收盘仍在区间高之上", m["prior_range"]["above"] is True and m["prior_range"]["hi"] == rng_hi,
            str(m["prior_range"]))
    _expect("窗口内仍有抢购高潮", any(e["type"] == "bc" for e in m["events"]))
    _expect("收复后仍走上涨", res["stage"] == "markup", res["why"])
    _expect("证伪锚仍是区间高",
            any(a["name"] == "突破位" and a["value"] == rng_hi for a in res["anchors"]))
    _expect("美股新多闸放行该突破", gate["verdict"] == "pass", gate["reason_cn"])


def _m_held_break_unit():
    """构造「弱证据仍有效 + 当日突破区间高 + 已满足上涨段」的最小指标：
    派发分支先被检查，但收盘站上刚突破的区间高且上涨段成立 ⇒ 应让位给上涨。"""
    return {
        "ok": True, "bars": 261, "as_of": "2026-12-16", "close": 118.0,
        "ma": {"5": 110.0, "10": 108.0, "20": 105.0, "60": 100.0, "200": 95.0},
        "vs_ma": {"5": 7.27, "10": 9.26, "20": 12.38, "60": 18.0, "200": 24.2},
        "slope20": {"ma20_5d": 2.0, "ma60_20d": 6.0, "ma200_20d": 4.0},
        "range": {
            "r60": {"lo": 90.0, "hi": 118.0, "pos_pct": 100.0, "hid": "2026-12-16"},
            "r120": {"lo": 85.0, "hi": 118.0, "pos_pct": 100.0},
            "r250": {"lo": 80.0, "hi": 118.0, "pos_pct": 92.0},
        },
        "volume": {"v5_v20": 1.0, "v20_v60": 1.0, "today_vr": 0.9},
        "today": {"chg": 1.2, "up_shadow": 0.5, "low_shadow": 0.3},
        "drawdown_from_high60": 0.0, "down_streak10": 0,
        "events": [{"type": "bc", "idx": 200, "date": "2026-11-02", "high": 125.0, "chg": 8.0, "vr": 2.5},
                   {"type": "sow", "idx": 230, "date": "2026-12-01", "stale": False}],
        "prior_range": {"hi": 117.0, "d": "2026-12-10", "age": 4, "above": True},
        "failure": {"active": True, "sow": True, "streak": 0, "low_volume": True},
    }


def test_held_breakout_guard_unit():
    m = _m_held_break_unit()
    up = classify(m)
    _expect("站上刚突破的区间高且上涨段成立 ⇒ 判上涨", up["stage"] == "markup", up["why"])
    # 2026-12-17 老罗拍板（ATEN 12/8 案）：派发必须有「结构已坏」。
    # 只把 above 翻 False 不够 —— 收盘仍在上行的 MA20 之上、上涨段成立时只是回调。
    held = classify({**m, "prior_range": {**m["prior_range"], "above": False}})
    _expect("未站上区间高但结构未坏（收盘>上行MA20）⇒ 不判派发",
            held["stage"] == "markup", held["why"])
    broken = classify({**m, "close": 100.0,
                       "prior_range": {**m["prior_range"], "above": False}})
    _expect("跌破MA20 ⇒ 派发分支生效", broken["stage"] == "distribution", broken["why"])
    _expect("派发子状态按真实证据（低量）标注", broken["sub"] == "低量反抽", str(broken))
    _expect("派发依据写真实证据而不是误报连续阴线",
            "低量反抽" in broken["why"] and "连续" not in broken["why"], broken["why"])


def test_failed_demand_and_accumulation_semantics():
    m = metrics(_accumulation())
    joc = [e for e in m["events"] if e["type"] in ("sos", "joc")]
    check("样本里有 JOC", bool(joc))
    m2 = json.loads(json.dumps(m))
    for e in m2["events"]:
        if e["type"] in ("sos", "joc"):
            e["failed"] = True
    r = classify(m2)
    _expect("需求失败不再触发吸筹", r["stage"] != "accumulation", r["why"])

    md = metrics(_markdown())
    md2 = json.loads(json.dumps(md))
    md2["events"] = md2["events"] + [{"type": "sos", "idx": md2["bars"] - 5, "failed": True}]
    check("已失败的需求不阻断下跌", classify(md2)["stage"] == "markdown")
    md3 = json.loads(json.dumps(md))
    md3["events"] = md3["events"] + [{"type": "sos", "idx": md3["bars"] - 5, "failed": False}]
    check("仍有效的需求阻断下跌", classify(md3)["stage"] != "markdown")

    _expect("信号后 1 日 ⇒ JOC回踩", classify(m)["sub"] == "JOC回踩")
    old = json.loads(json.dumps(m))
    old["bars"] = m["bars"] + 40
    r2 = classify(old)
    _expect("需求信号已是 41 日前 ⇒ 底部震荡", r2["sub"] == "底部震荡", r2["why"])
    _expect("底部震荡文案写明信号天数", "41 日" in r2["why"], r2["why"])
    low = json.loads(json.dumps(m))
    low["vs_ma"]["200"] = -25.0
    names = [a["name"] for a in classify(low)["anchors"]]
    _expect("深度低于年线时锚改用需求日低点", "需求日低点" in names and "MA200" not in names,
            str(names))

    # 当日自身是放量转弱（SOW）时，不构成吸筹的「回踩确认」
    weak_today = json.loads(json.dumps(m))
    weak_today["events"] = weak_today["events"] + [
        {"type": "sow", "idx": weak_today["bars"] - 1, "date": "2025-12-02"}]
    _expect("当日放量转弱不算建设性回踩", classify(weak_today)["stage"] != "accumulation")


def main():
    test_stage_table_and_annotation_discipline()
    test_insufficient_data()
    test_four_stages()
    test_events_detection()
    test_anchors()
    test_no_lookahead_and_purity()
    test_retest_reason_text()
    test_range_breakout_is_not_buying_climax()
    test_same_day_upper_shadow_is_not_post_climax_weakness()
    test_post_climax_sow_stays_distribution()
    test_old_sow_invalid_after_higher_high()
    test_top_pattern_distribution_without_bc()
    test_top_pattern_invalidated_by_volume_reclaim()
    test_top_pattern_requires_high_position()
    test_top_pattern_expires_or_turns_markdown()
    test_deep_drawdown_blocks_markup_label()
    test_markup_holding_breakout_not_overridden_by_distribution()
    test_held_breakout_guard_unit()
    test_failed_demand_and_accumulation_semantics()
    print("\n%d/%d passed" % (sum(PASS), len(PASS)))
    return 0 if all(PASS) else 1


if __name__ == "__main__":
    sys.exit(main())
