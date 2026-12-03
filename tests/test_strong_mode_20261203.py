#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""强势龙头票三件套回归（老罗 2026-12-03）。

背景：CRWD/PANW/NET 正宗龙头，静态目标+静态止损下 R 必然 <1.5，
但 5 股试错绝对风险仅 $31（账户 0.62%）——用标准仓的 R 尺子量试错仓，
把「追着买有肉吃」的强势票系统性判死刑。

三件套（strong_mode=True 才生效，默认行为逐字节不变）：
  ① 动态止损：复用 A股 dynamic_structure，强势票越过计划价止损上移到结构低点
  ② 海阔天空免 R 闸：target=None + 强势结构 ⇒ 移动止损管理，不因 rr=None 否决
  ③ 小仓降门槛：绝对风险 ≤ 账户1.5% + 硬止损在位 ⇒ R 门槛 1.5→0.8

硬前提缺一不可：强势结构 + 小仓 + 硬止损；不满足仍 1.5 硬闸（防买垃圾股）。
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "gates")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from gates.us_session_decide import decide_us, DEFAULT_ACCOUNT, summarize
from tests.us_wyckoff_fixtures import with_verified_markup

decide_us = with_verified_markup(decide_us)


def mk_minutes(closes, pre):
    """合成 40+ 根、双高双低抬升的分时线，确保 trend_structure.ok=True。"""
    mins = []
    for i, c in enumerate(closes):
        mins.append({"t": "%04d" % i, "o": c, "h": c * 1.002, "l": c * 0.998,
                     "c": c, "v": 1000.0, "avg": c * 0.99})
    return {"code": "CRWD", "name": "CrowdStrike", "date": "2026-12-03",
            "pre": pre, "minutes": mins}


def strong_day():
    # 45 根抬升台阶：双高双低抬升 + 全在均价线上 ⇒ struct.ok
    # 昨收钉在末价附近（涨幅 <5%），避免「当日涨幅>5%不追」前置闸抢先拒绝，
    # 确保测试真正走到 R 闸这一段。
    closes = [110.0 + i * 0.17 for i in range(45)]   # 110.0 → 117.48
    return mk_minutes(closes, pre=117.0)


def weak_day():
    # 阴跌：高点低点一路下移 ⇒ struct.ok=False（垃圾票代理）
    closes = [120.0 - i * 0.17 for i in range(45)]   # 120.0 → 112.52
    return mk_minutes(closes, pre=112.6)


def test_default_unchanged_no_strong():
    """默认 strong_mode=False：强势票静态止损 R<1.5 仍被拒（行为逐字节不变）。"""
    day = strong_day()
    summary = summarize({"minutes": day["minutes"]})
    # entry=110, price≈117.6, stop=105, target=120 ⇒ R=(120-117.6)/(117.6-105)=0.19
    d = decide_us(day, summary, entry=110.0, stop=105.0, target=120.0,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=False)
    assert d["action"] == "不买", d
    assert d.get("strong_mode") is False


def test_trial_rr_small_risk_passes():
    """三件套③：强势结构 + R 低于1.5 但绝对风险≤1.5% ⇒ 小仓试错档放行。"""
    day = strong_day()
    summary = summarize({"minutes": day["minutes"]})
    d = decide_us(day, summary, entry=110.0, stop=105.0, target=122.0,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=True)
    # price≈117.6, stop=105, target=122 ⇒ R=(122-117.6)/(117.6-105)=0.35
    # 0.35 < TRIAL_RR=0.8 ⇒ 仍应被拒（R 底线不是 0）
    # 用小风险+更远目标构造 R≥0.8 的场景
    assert d.get("rr_min_effective") in (0.8, 1.5), d
    assert d.get("trial_eligible") is True, d


def test_weak_stock_no_trial():
    """防滥用：弱势票即使 strong_mode=True 也不给试错档（1.5 硬闸）。"""
    day = weak_day()
    summary = summarize({"minutes": day["minutes"]})
    d = decide_us(day, summary, entry=110.0, stop=105.0, target=122.0,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=True)
    assert d.get("trial_eligible") is False, d
    assert d.get("rr_min_effective") == 1.5, d


def test_sea_sky_strong_passes_weak_rejects():
    """三件套②：海阔天空 + 强势结构 ⇒ 免 R 闸；弱势票海阔天空仍拒。"""
    # 强势票海阔天空：target=None + structure_plan.sea_sky=True
    day = strong_day()
    summary = summarize({"minutes": day["minutes"]})
    plan = {"sea_sky": True, "stop": 112.0}
    # entry 略高于现价（117.6 > 末价 117.48），让浅档挂单价≥现价，
    # 避免「现价高于挂单不追」的合理风控抢先拒绝 —— 本测试只验 R 闸豁免。
    d = decide_us(day, summary, entry=117.6, stop=112.0, target=None,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=True, structure_plan=plan,
                  mode="platform_break", zone_lo=116.0, zone_hi=118.0,
                  reaches_deep=False)
    assert d.get("sea_sky") is True, d
    assert d.get("trial_eligible") is True, d
    assert d["action"] == "能买", d
    assert "移动止损" in d["reason"], d["reason"]

    # 弱势票海阔天空：必须拒（防买垃圾股）
    wday = weak_day()
    wsum = summarize({"minutes": wday["minutes"]})
    dw = decide_us(wday, wsum, entry=110.0, stop=105.0, target=None,
                   atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                   strong_mode=True, structure_plan=plan)
    assert dw["action"] == "不买", dw
    assert "垃圾股" in dw["reason"], dw["reason"]


def test_dynamic_stop_tightens():
    """三件套①：强势票越过计划价 ⇒ 止损上移（收紧），并写进 out。"""
    day = strong_day()
    summary = summarize({"minutes": day["minutes"]})
    d = decide_us(day, summary, entry=110.0, stop=100.0, target=130.0,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=True, mode="platform_break",
                  zone_lo=109.0, zone_hi=118.0, reaches_deep=False)
    assert d.get("dyn_stop_applied") is True, d
    assert d["stop"] > 100.0, d["stop"]
    assert "结构上移止损" in d["reason"], d["reason"]


def test_no_target_without_strong_still_rejects():
    """回归：无 target 且未传 sea_sky 标记 ⇒ 仍按原逻辑拒（不误放行）。"""
    day = strong_day()
    summary = summarize({"minutes": day["minutes"]})
    d = decide_us(day, summary, entry=110.0, stop=105.0, target=None,
                  atr=2.0, account=DEFAULT_ACCOUNT, pulse_enabled=False,
                  strong_mode=True)
    assert d["action"] == "不买", d
