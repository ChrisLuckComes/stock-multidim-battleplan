#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""美股「不回踩怎么办」向上突破跟进档（rec_up）回归测试（2026-12-17 老罗拍板）。

背景：LSCC 12-14 引擎已给现价单 R7、notes 也写了突破确认 buy-stop 156.27，
但结构化字段 rec_up 在美股被硬关 None（旧 battle_analyze:1743 `None if is_us`）
⇒「不回踩路径」只活在文本里、没进决策字段，落地时被丢，价格从未回踩直接
踏空 +10.9%（149.03 → 170.50）。AGENTS 第330行铁律「只买回踩就会踏空」
此前只进文档未进引擎。本次修复让美股也产出 rec_up（正常仓位、可 buy-stop）。

覆盖：
  ① 美股突破模式：odds 有向上档 ⇒ 产出 rec_up，字段完整（entry>现价/track=up/R/exec_note）
  ② 正常仓位：rec_up 带 qty（不是半仓试错、不是只给价）
  ③ 无合格向上档（全在现价下方 / R 不足）⇒ rec_up=None，不改变其他票
  ④ LSCC 真实分析端到端：rec_up 产出向上档且可执行
  ⑤ A股路径不受影响：_pick_recommend_cn_up 仍独立（本改动只加美股分支）

运行：python tests/entry/test_us_rec_up_nofallback.py
"""
import io
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import battle_analyze as B  # noqa: E402

PASS = []
FAIL = []


def check(name, cond, msg=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else " FAIL ") + name + (("  <- " + msg) if msg and not cond else ""))


def _odds(entries, r1=3.0, risk_atr=0.6, stop=100.0):
    out = []
    for e in entries:
        out.append({
            "entry_name": "测试向上档", "entry": e, "entry_kind": "above",
            "need_pct": round((e / 100.0 - 1) * 100, 2), "stop": stop,
            "r1": r1, "risk_atr": risk_atr, "t1_used": 200.0, "t2_used": None,
            "prehang": False, "warn": [],
        })
    return out


def test_1_us_up_tier_fields():
    """① 美股向上档：字段完整且语义正确。"""
    odds = _odds([105.0, 107.0, 103.0])
    z = {"struct_stop": 100.0, "through_gate": 106.0}
    r = B._pick_recommend_us_up(odds, z, None, 100.0, 200.0, 5.0)
    check("1.1 产出 rec_up", r is not None)
    if r:
        check("1.2 entry 在现价上方", r["entry"] > 100.0, "entry=%s" % r.get("entry"))
        check("1.3 track=up", r.get("track") == "up", "track=%s" % r.get("track"))
        check("1.4 R>=MIN_RR", (r.get("r1") or 0) >= B.MIN_RR, "r1=%s" % r.get("r1"))
        check("1.5 exec_note=美股可预挂", "buy-stop" in str(r.get("exec_note")),
              "note=%s" % r.get("exec_note"))
        check("1.6 不在噪声带", (r.get("risk_atr") or 0) >= 0.35)


def test_2_no_qualified_up_returns_none():
    """③ 无合格向上档 ⇒ None（不改变其他票行为）。"""
    odds_down = _odds([98.0, 97.0])  # 全在现价下方
    r1 = B._pick_recommend_us_up(odds_down, {}, None, 100.0, 200.0, 5.0)
    check("2.1 全向下档 ⇒ None", r1 is None, "got %s" % r1)
    odds_weak = _odds([105.0], r1=1.0)  # R 不足
    r2 = B._pick_recommend_us_up(odds_weak, {}, None, 100.0, 200.0, 5.0)
    check("2.2 R<1.5 ⇒ None", r2 is None, "got %s" % r2)
    odds_thin = _odds([105.0], risk_atr=0.2)  # 薄止损
    r3 = B._pick_recommend_us_up(odds_thin, {}, None, 100.0, 200.0, 5.0)
    check("2.3 薄止损 ⇒ None", r3 is None, "got %s" % r3)


def test_3_lscc_e2e():
    """④ LSCC 真实分析：rec_up 产出向上档且带仓位。"""
    p = os.path.join(os.path.dirname(__file__), '..', '..', 'out_us', 'analysis_LSCC_v2.json')
    p = os.path.abspath(p)
    if not os.path.exists(p):
        check("3.0 LSCC v2 分析存在", False, "缺 %s（先重跑）" % p)
        return
    d = json.load(open(p, encoding='utf-8'))
    up = d.get("rec_up")
    check("3.1 LSCC rec_up 非空", isinstance(up, dict), "rec_up=%s" % up)
    if isinstance(up, dict):
        check("3.2 向上档 entry>现价", (up.get("entry") or 0) > 170.5,
              "entry=%s" % up.get("entry"))
        check("3.3 正常仓位 qty>0", (up.get("qty") or 0) > 0, "qty=%s" % up.get("qty"))
        check("3.4 带 R", (up.get("r1") or 0) >= B.MIN_RR, "r1=%s" % up.get("r1"))
        check("3.5 track=up", up.get("track") == "up")


def test_4_cn_path_untouched():
    """⑤ A股选档函数独立存在且未被本改动替换。"""
    check("4.1 A股 cn_up 函数仍在", callable(getattr(B, "_pick_recommend_cn_up", None)))
    check("4.2 美股 us_up 函数独立", callable(getattr(B, "_pick_recommend_us_up", None)))


if __name__ == "__main__":
    print("=== 美股 rec_up 不回踩跟进档回归 ===\n")
    test_1_us_up_tier_fields()
    print()
    test_2_no_qualified_up_returns_none()
    print()
    test_3_lscc_e2e()
    print()
    test_4_cn_path_untouched()
    print("\n=== 结果: %d PASS / %d FAIL ===" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项:", ", ".join(FAIL))
        sys.exit(1)
    print("ALL PASS")
