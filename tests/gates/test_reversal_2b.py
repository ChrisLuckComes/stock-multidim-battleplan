# -*- coding: utf-8 -*-
"""reversal_2b 回归测试：2B 法则 / 123 法则（趋势反转 vs 突破失败）。

覆盖：
  ① 2B 底部：破前低 → 1 根内收回 → 后续未再破 ⇒ hit & valid
  ② 2B 顶部（突破失败）：破前高 → 跌回 → 后续未再新高 ⇒ hit & valid
  ③ 负例：破位后一路新低不收回 ⇒ 不算 2B（防止把阴跌标成反转）
  ④ 证伪：2B 曾成立但后续创新低 ⇒ valid=False
  ⑤ 123 三步全完成
  ⑥ 123 回踩跌破原始低点 ⇒ 作废（valid=False，不得继续数到第③步）
  ⑦ 真实案例：精测电子 300567 —— 11-27 二连板起点是 2B 底，
     12-04 冲 133.38 后跌破是 2B 顶（突破失败），123 卡在第②步待破 133.38
"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from gates.reversal_2b import analyze, find_2b_bottom, find_2b_top, rule123


def _mk(d, o, h, l, c, v=1e6):
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}


def _flat(n, start=0, px=100.0, span=0.5, v=1e6):
    return [_mk("2026-01-%02d" % (start + i + 1), px, px + span, px - span, px, v)
            for i in range(n)]


# ─────────────────────── ① 2B 底部 ───────────────────────

def test_2b_bottom_hit_and_valid():
    bars = _flat(6)                                        # 99.5 / 100.5 平台
    bars.append(_mk("2026-01-07", 100, 100.5, 94.8, 96))    # 破前低 99.5
    bars.append(_mk("2026-01-08", 96, 101.5, 95.5, 101))    # 次日收回
    bars += _flat(6, start=8)                              # 后续未再破
    r = find_2b_bottom(bars)
    assert r["hit"] and r["valid"], r
    assert abs(r["ref_low"] - 99.5) < 1e-6, r
    assert abs(r["new_low"] - 94.8) < 1e-6, r
    assert r["recover_d"] == "01-08", r
    assert r["bars_to_recover"] == 1, r


# ─────────────────────── ② 2B 顶部 / 突破失败 ───────────────────────

def test_2b_top_failed_breakout():
    bars = _flat(6, px=100.0, span=0.5)                    # 前高 100.5
    bars.append(_mk("2026-01-07", 100, 106.2, 99.8, 105))  # 突破到 106.2
    bars.append(_mk("2026-01-08", 105, 105.5, 98.5, 99))   # 跌回 100.5 下方
    bars += [_mk("2026-01-%02d" % (10 + i), 98, 99.5, 96.5, 98) for i in range(6)]
    r = find_2b_top(bars)
    assert r["hit"] and r["valid"], r
    assert abs(r["ref_high"] - 100.5) < 1e-6, r
    assert abs(r["new_high"] - 106.2) < 1e-6, r
    assert r["fallback_d"] == "01-08", r


# ─────────────────────── ③ 负例：阴跌不是 2B ───────────────────────

def test_2b_bottom_false_on_continuous_decline():
    bars = _flat(6)
    for i in range(8):
        bars.append(_mk("2026-01-%02d" % (7 + i), 96 - i, 97 - i, 93 - i, 94 - i))
    assert not find_2b_bottom(bars)["hit"]

    bars2 = _flat(6)
    for i in range(8):
        bars2.append(_mk("2026-01-%02d" % (7 + i), 104 + i, 107 + i, 103 + i, 106 + i))
    assert not find_2b_top(bars2)["hit"]


# ─────────────────────── ④ 证伪：后续创新低 ───────────────────────

def test_2b_bottom_invalidated_by_new_low():
    bars = _flat(6)
    bars.append(_mk("2026-01-07", 100, 100.5, 94.8, 96))
    bars.append(_mk("2026-01-08", 96, 101.5, 95.5, 101))    # 收回
    bars.append(_mk("2026-01-09", 101, 101.5, 93.0, 93))    # 又破 94.8，且不收回
    bars += [_mk("2026-01-%02d" % (10 + i), 92, 92.5, 91.5, 92) for i in range(6)]
    r = find_2b_bottom(bars)
    assert r["hit"] and not r["valid"], r
    assert r["invalid_by"] is not None, r


# ─────────────────────── ⑤ 123 三步完成 ───────────────────────

# 一段带两个下降枢轴高点(158 / 134)、底部 92、反弹 111 的完整形状
# （单调下跌造不出枢轴高点，必须带反抽）
_SHAPE = ([160, 159, 157, 155, 153, 151, 149, 147, 152, 148, 158, 154, 150, 146] +
          [144, 140, 136, 132, 129, 127] +
          [134, 131, 127, 122, 118, 114, 110, 106, 102, 98, 95, 92] +
          [96, 101, 106, 111] +        # 反弹高点 111（枢轴）
          [106, 101, 98] +             # 回踩 98 > 原始低 92
          [103, 108, 114])             # 收 114 破 111


def _path_bars(path):
    return [_mk("2026-02-%02d" % (i + 1), c, c + 1, c - 1, c) for i, c in enumerate(path)]


def test_rule123_three_steps():
    r = rule123(_path_bars(_SHAPE))
    assert r["computable"], r
    assert r["step"] == 3, r
    assert r["valid"], r
    assert abs(r["rebound_high"] - 112) < 1e-6, r   # c=111，h=c+1
    assert r["step3_close"] >= 114, r


def test_rule123_not_valid_when_pullback_breaks_low():
    """回踩直接跌回底部下方 ⇒ 不构成 123，valid 必须为 False。"""
    path = _SHAPE[:36] + [106, 101, 90, 88]
    r = rule123(_path_bars(path))
    assert r["computable"], r
    assert not r["valid"] and r["step"] <= 1, r


# ─────────────────────── ⑦ 真实案例：精测电子 300567 ───────────────────────

def _load_jc():
    p = os.path.join(_ROOT, "tests", "fixtures", "reversal_300567.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)["bars"]


def test_jingce_2b_bottom_1127():
    """11-26 破 84.04 创新低 81.82，11-27 一字不落地收回 ⇒ 2B 底，二连板起点。"""
    r = analyze(_load_jc())
    b = r["bottom_2b"]
    assert b["hit"] and b["valid"], b
    assert abs(b["new_low"] - 81.82) < 0.01, b
    assert b["recover_d"] == "11-27", b
    assert abs(b["recover_close"] - 100.44) < 0.01, b


def test_jingce_2b_top_1204_failed_breakout():
    """12-04 冲 133.38 破前高 131.32，12-07 收 118.32 跌回 ⇒ 突破失败。"""
    t = analyze(_load_jc())["top_2b"]
    assert t["hit"] and t["valid"], t
    assert abs(t["new_high"] - 133.38) < 0.01, t
    assert abs(t["ref_high"] - 131.32) < 0.01, t
    assert t["fallback_d"] == "12-07", t


def test_jingce_rule123_stuck_at_step2():
    """123 走到第②步：12-08 回踩 112.66 > 原始低 81.82，待收盘破 133.38。"""
    r = rule123(_load_jc())
    assert r["computable"], r
    assert r["step"] == 2, r
    assert r["valid"], r
    assert abs(r["orig_low"] - 81.82) < 0.01, r
    assert abs(r["step2_low"] - 112.66) < 0.01, r
    assert abs(r["rebound_high"] - 133.38) < 0.01, r
    assert any("133.38" in m for m in r["missing"]), r


# ─────────────────────── ⑧ 样本不足不臆造 ───────────────────────

def test_analyze_not_computable_on_short_bars():
    r = analyze(_flat(10))
    assert not r["computable"], r
    assert "样本不足" in r["reason"], r


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    bad = 0
    for fn in fns:
        try:
            fn()
            print("PASS", fn.__name__)
        except AssertionError as e:
            bad += 1
            print("FAIL", fn.__name__, e)
    print("%d/%d passed" % (len(fns) - bad, len(fns)))
    sys.exit(1 if bad else 0)
