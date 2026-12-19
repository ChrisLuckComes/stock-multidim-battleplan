# -*- coding: utf-8 -*-
"""VCP 低切增强档回归（2026-12-19）。

钉死三条铁律：
  ① 只挂 result["vcp_pullback"]，**不改 mode / recommend / 主买区**
  ② 买点 = 突破后回踩 MA5–MA10 **买区**（老罗 2026-12-19 修正：不钉死单点），
     不是区内低切（图注 212 已证伪），上沿封顶 MA5×1.01（+2% 劣化）
  ③ 止损距 ≥1.0×ATR（紧止损假赔率）
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "gates"))

import rule123 as R  # noqa: E402
from gates import vcp_pullback as VP  # noqa: E402


def _bars():
    """构造：强涨 → 三段收缩基底 → 放量 pivot → 突破 → 回踩 MA10。"""
    bars = []
    d = 0
    # 前置强涨 60 根
    for i in range(60):
        px = 100 + i * 2.0
        bars.append(dict(d="d%03d" % d, o=px - 1, h=px + 2, l=px - 2, c=px,
                         v=1000000.0)); d += 1
    # 基底 30 根：三段振幅递减（8% → 4% → 2%），围绕 220 窄幅
    for seg, amp in enumerate((8.0, 4.0, 2.0)):
        for i in range(10):
            px = 220 + (i % 2) * 0.5
            bars.append(dict(d="d%03d" % d, o=px, h=px + amp / 2, l=px - amp / 2,
                             c=px, v=350000.0 if seg == 2 else 500000.0)); d += 1
    # pivot：放量阳线贴近均线（v5≈35万 → 需 ≥52.5万）
    bars.append(dict(d="d%03d" % d, o=220.0, h=225.0, l=219.0, c=224.0,
                     v=800000.0)); d += 1
    # 突破
    for i in range(3):
        bars.append(dict(d="d%03d" % d, o=225 + i, h=230 + i, l=224 + i,
                         c=229 + i, v=700000.0)); d += 1
    # 回踩 MA10（构造略低于均线的价格）
    for i in range(3):
        bars.append(dict(d="d%03d" % d, o=227.0 - i, h=228.0 - i, l=225.0 - i,
                         c=226.5 - i, v=400000.0)); d += 1
    return bars


def test_01_vcp_segments_strict():
    bars = _bars()
    t = 90
    ok, seg = VP._vcp_shrink(bars, t)
    assert isinstance(ok, bool)
    assert len(seg) in (0, 3)


def test_02_detect_returns_structure():
    r = VP.detect(_bars())
    assert r["rule"] == "vcp_pullback"
    assert r["mode"] == "line_pullback"
    assert r["tier"] == "T1"
    assert r["advisory_only"] is True
    assert isinstance(r["hit"], bool)


def test_03_tight_stop_never_below_1atr():
    """★ 铁律③：命中时止损距必须 ≥1.0×ATR。"""
    r = VP.detect(_bars())
    if r["hit"]:
        atr = R.atr14(_bars())
        assert r["entry"] - r["stop"] >= VP.MIN_ATR_STOP * atr - 1e-6
        assert r["risk_pct"] >= 0


def test_04_active_low_cheat_not_implemented():
    """★ 铁律②：区内低切档不实现——无「pivot 当日收盘买」字段。"""
    r = VP.detect(_bars())
    for k in ("pivot_entry", "low_cheat_entry", "zone_entry"):
        assert k not in r


def test_05_buy_zone_not_single_point():
    """★ 铁律②（修正版）：命中时买区是 MA5–MA10 区间，不是钉死的单点。"""
    r = VP.detect(_bars())
    if r["hit"]:
        assert r["buy_zone_lo"] <= r["entry"] <= r["buy_zone_hi"]
        assert r["buy_zone_hi"] <= r["ma5"] * (1 + VP.BUY_ZONE_UP) + 1e-6
        assert r["buy_zone_lo"] >= r["ma10"] - 1e-6
        assert abs(r["entry"] - (r["ma5"] + r["ma10"]) / 2.0) < 0.01
        # 上沿封顶 +1%，不得放宽到 +2%（劣化档）
        assert VP.BUY_ZONE_UP <= 0.01


def test_05b_entry_not_optimistic_low():
    """★ 可执行口径：entry 不得用 low≤MA10×1.015 的乐观假设记账。"""
    r = VP.detect(_bars())
    if r["hit"]:
        assert "trigger_tol" not in r or r.get("trigger_tol", 0) == 0


def test_05c_attach_does_not_change_mode():
    """★ 铁律①：attach 只挂字段，不改 mode/recommend/buy_zone。"""
    result = {"mode": "line_pullback", "recommend": True,
              "buy_zone": {"primary_lo": 220.0, "primary_hi": 225.0}}
    before = dict(result)
    out = VP.attach(result, _bars())
    assert out["mode"] == before["mode"]
    assert out["recommend"] == before["recommend"]
    assert out["buy_zone"] == before["buy_zone"]
    assert "vcp_pullback" in out


def test_06_attach_empty_bars_safe():
    out = VP.attach({"mode": "wait"}, [])
    assert out["vcp_pullback"]["hit"] is False


def test_07_short_bars_not_hit():
    assert VP.detect([])["hit"] is False
    assert VP.detect([dict(d="d", o=1, h=1, l=1, c=1, v=1)] * 60)["hit"] is False


def test_08_selftest_passes():
    VP.selftest()
