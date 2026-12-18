#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""几何形态「破颈线确认」回归测试（2026-12-17 用户拍板）。

背景 bug：top_judgment.confirm_state 对几何形态（V顶/双顶…）错误沿用了
单K线的「次日收盘 < 信号棒收盘」判据 ⇒ 大阳线突破后次日正常回调一律被锁成
顶部（ATEN 12/8 峰收 40.22 / 12/9 收 37.61 即 confirmed，而颈线 36.07
从未收盘跌破）。修复：传 break_level 时用「收盘跌破颈线」确认。

覆盖：① 大阳线回调未破颈线 → pending（不误判）
      ② 收盘跌破颈线 → confirmed(level=破颈线)
      ③ 反包收盘 > 信号棒最高 → invalidated，且压倒破位
      ④ 不传 break_level → 完全保留单K线旧口径（兼容）

运行：python -m pytest tests/top/test_geometry_confirm_neckline.py -q
"""
import io
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import top_judgment as TJ  # noqa: E402


def bar(o, h, l, c, v=1.0, d="2026-01-01"):
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}


# 信号棒：大阳线突破 O36.85 / H40.85 / L36.35 / C40.22（ATEN 12/8 原型）
SIGNAL = bar(36.85, 40.85, 36.35, 40.22, d="2026-12-08")
NECK = 36.07  # 形态颈线（峰后低点）


def test_big_bullish_pullback_above_neckline_stays_pending():
    """① 大阳线突破 + 次日回调但未破颈线 ⇒ pending，不得 confirmed。"""
    bars = [
        SIGNAL,
        bar(37.00, 38.73, 36.16, 37.61, d="2026-12-09"),  # 收 37.61 > 颈线 36.07
        bar(37.46, 38.72, 36.67, 36.92, d="2026-12-10"),
    ]
    st, info = TJ.confirm_state(bars, 0, SIGNAL, break_level=NECK)
    assert st == "pending", (st, info)
    assert "破颈线" not in (info.get("level") or "")


def test_close_below_neckline_confirms_geometry():
    """② 某日收盘跌破颈线 ⇒ confirmed，level 标注破颈线。"""
    bars = [
        SIGNAL,
        bar(37.00, 38.73, 36.16, 37.61, d="2026-12-09"),
        bar(37.46, 38.72, 35.90, 35.50, d="2026-12-10"),  # 收 35.50 < 36.07
    ]
    st, info = TJ.confirm_state(bars, 0, SIGNAL, break_level=NECK)
    assert st == "confirmed", (st, info)
    assert info["level"] == "破颈线"
    assert "36.07" in info["reason"]
    assert info["d"] == "2026-12-10"


def test_engulf_wins_over_earlier_neckline_break():
    """③ 反包（收盘 > 信号棒最高 40.85）压倒一切，即便中途破过颈线。"""
    bars = [
        SIGNAL,
        bar(37.00, 36.50, 35.90, 35.50, d="2026-12-09"),  # 先破颈线
        bar(40.00, 41.20, 39.90, 41.00, d="2026-12-10"),  # 再反包 > 40.85
    ]
    st, info = TJ.confirm_state(bars, 0, SIGNAL, break_level=NECK)
    assert st == "invalidated", (st, info)
    assert "反包" in info["level"]


def test_no_break_level_keeps_legacy_single_bar_rule():
    """④ 不传 break_level ⇒ 完全保留旧口径：收盘 < 信号棒收盘即 confirmed。"""
    bars = [
        SIGNAL,
        bar(37.00, 38.73, 36.16, 37.61, d="2026-12-09"),  # 37.61 < 40.22
    ]
    st, info = TJ.confirm_state(bars, 0, SIGNAL)  # 无 break_level
    assert st == "confirmed", (st, info)
    assert info["level"] == "收低"  # 旧口径的标注，不是「破颈线」


def test_aten_real_bars_not_hard_blocked():
    """⑤ 真实 ATEN 缓存：修复后应为 pending/alert，不再 block。"""
    import json
    cache = os.path.join(os.path.dirname(__file__), '..', '..',
                         'data', 'cache', 'us_ATEN.json')
    if not os.path.exists(cache):
        return  # 缓存缺失则跳过，不制造 CI 依赖
    with open(cache, encoding="utf-8") as fh:
        bars = json.load(fh)["bars"]
    v = TJ.top_verdict(bars, name="ATEN")
    assert v["state"] == "pending", (v["state"], v.get("level"))
    assert v["level"] == "alert", (v["level"], v.get("level_cn"))
    assert v["exit_code"] == 1


if __name__ == "__main__":
    # 无 pytest 环境下按函数顺序自跑，统计 PASS/FAIL
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    fails = 0
    for fn in fns:
        try:
            fn()
            print("PASS", fn.__name__)
        except AssertionError as exc:
            fails += 1
            print("FAIL", fn.__name__, exc)
    print("== %d/%d passed ==" % (len(fns) - fails, len(fns)))
    sys.exit(1 if fails else 0)
