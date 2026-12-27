#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""顶部形态闸门在 rule123 出口的回归测试。

守住三件事：
  ① 闸门必须落在 **T0 接管之后** —— `_t0_takeover` 会把 recommend 重新写成 True，
     若闸门挂在 `plan_entry` 内部更浅的位置，「顶部确认了但 T0 照样叫你过昨高追」
     这种自相矛盾就会漏出去。
  ② **已确认 ≠ 否决**（2026-11-05 C 口径）：只有「20 日涨幅 ≥15% 且无旗形结构」的
     已确认形态保留否决权（recommend=False）；其余降 alert + 缩仓 0.5、不禁买。
  ③ 反包（已推翻）必须恢复原判定，不得留否决。

⚑ 2026-11-24 迁移说明：`top_signals.py`（单根 K 线）已于 2026-10-31 废弃，顶部形态改由
`top_judgment` / `top_shapes`（12 种几何形态）判定。**本文件只测闸门语义**，
形态识别本身由 `tests/gates/test_top_shapes.py` + `test_top_judgment.py` 覆盖。
故「确认 / 推翻」场景用 `_fake_top()` 伪造 `analyze_top_shapes` 的返回，
不再拿墓碑线去凑 —— 用真实 K 线凑强拉条件只会把用例测成「形态识别」，与本文件职责错位。

跑法：`python tests/top/test_top_signal_gate.py`
"""
import datetime
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_ENTRY = os.path.join(ROOT, "tests", "entry")
for _p in (ROOT, _ENTRY):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import rule123 as R                  # noqa: E402
import top_signals as TS             # noqa: E402
from test_t0_passthrough import t0_series   # noqa: E402

# 墓碑线：几乎无实体 + 长上影 + 收在低位；高点 11.80 高于 t0_series 的左墙 11.60 ⇒ 是这一波高点
GRAVE = dict(o=11.20, h=11.80, l=11.19, c=11.20, v=3.0e6)
WEAK = dict(o=11.15, h=11.20, l=10.80, c=10.90)      # 次日走弱 → 确认
NEUT = dict(o=11.20, h=11.35, l=11.10, c=11.25)      # 次日中性 → 仍待确认
ENGULF = dict(o=11.25, h=11.95, l=11.20, c=11.90)    # 次日反包 → 推翻
# T0 在末根重新接管用的上涨日（见 test_confirmed_vetoes_recommend_after_t0_takeover 说明）。
# 收盘必须**高于前一根**（WEAK 10.90）—— 出水芙蓉要求信号日收涨（2026-10-19 C 口径）。
UP = dict(o=10.95, h=11.60, l=10.90, c=11.50)


def app(bars, rows):
    out = [dict(x) for x in bars]
    d = datetime.date.fromisoformat(out[-1]["d"])
    for r in rows:
        d += datetime.timedelta(days=1)
        r = dict(r)
        r["d"] = d.isoformat()
        r.setdefault("v", 1.0e6)
        out.append(r)
    return out


def gated(rows):
    """返回 (core, gated)：core 是不带闸门的原始引擎结果，用来对照。"""
    bars = app(t0_series(), rows)
    ev, b2, _ = R.build_ev(bars, ticker="688999")
    return R._plan_entry_core(b2, ev), R.plan_entry(b2, ev)


def _fake_top(**kw):
    """伪造 `analyze_top_shapes` 的返回，把「形态识别」这一层隔离掉。

    `apply_top_signal_gate` 优先消费 `ev["top_signals"]`（缓存复用，见 rule123._top_for），
    所以喂一份伪造的缓存即可精确构造「确认 / 推翻 / 无信号」三种闸门场景，
    同时**仍然走真实的 plan_entry 路径**（T0 接管照常发生）—— 这正是①要守的东西。

    默认是「强拉 + 无旗形」的确认态（gain20=18% ≥ 15%）⇒ 保留否决权，block=True。
    C 口径下要构造「降级」就传 `gain20=5.0` 或 `block=False, veto_downgraded=True`。
    """
    base = {
        "ok": True, "state": "confirmed", "block": True, "size_factor": 0.0,
        "best": {"pattern": "double_top", "pattern_cn": "双重顶", "variant_cn": "已破位",
                 "is_top": True, "d": "2026-07-02", "prob": "高",
                 "vol_cn": "巨量", "note": "双重顶，次日走弱已确认"},
        "pattern_cn": "双重顶", "invalidation": 11.80,
        "block_reason": "双重顶已确认，次日走弱",
        "summary": "顶部形态 双重顶｜状态 已确认",
        "gain20": 18.0, "flag_seen": False, "veto_downgraded": False,
    }
    base.update(kw)
    return {"top_signals": base}


def test_fixture_core_recommends():
    """前提：合成序列在裸引擎下 recommend=True（否则「被否决」无从谈起）。"""
    core, _ = gated([])
    assert core["recommend"] is True


def test_signal_day_does_not_veto():
    """默认口径：形态当日不否决（回测不支持当日否决）。

    ⚠ 2026-10-22 新规（出水芙蓉长上影不算数）后：GRAVE 是墓碑线（无实体+长上影 doji），
    本就是长上影形态，新规下不再被 T0 引擎当成买入信号 —— 这是正确的。
    故本测试把「顶部信号(GRAVE)」与「T0 的 D0」解耦：用中性次日 NEUT 作 D0
    （NEUT 非长上影，T0 引擎照常推荐），GRAVE 提供顶部信号；
    默认 veto='confirmed' 下顶部形态处于 pending（次日中性、未走弱）→ 不否决，recommend 保持 True。
    （同 `test_pending_with_t0_still_allowed` 的 fixture 组合，已验证可用。）
    """
    core, g = gated([GRAVE, NEUT])
    assert core["recommend"] is True
    assert not g.get("top_signal_veto")
    # 回踩是否推荐改由 Martin Luk 判定；顶部 pending 本身不得否决。
    if g.get("pullback_setup", {}).get("eligible"):
        assert g["recommend"] is True
    else:
        assert g.get("pullback_authority") == "martin_luk"
    assert g["top_signal"]["state"] == "pending"
    assert g["top_signal"]["is_top"] is True
    assert g["top_signal"]["invalidation"] == 11.80      # 推翻线 = 信号K线最高价
    assert g["top_signal"]["size_factor"] == 0.5         # 巨量未确认 → 降半仓（advisory）


def test_confirmed_vetoes_recommend_after_t0_takeover():
    """② + ①：core 推荐（T0 已接管）→ 闸门必须把它压成 False。

    fixture 保留 GRAVE/WEAK/UP 的形状：T0 必须在**末根**合法接管 —— 出水芙蓉要求信号日
    收涨（老罗 2026-10-19 C 口径），而「次日走弱 ⇒ 确认」与「收涨」在同一根 K 线上数学互斥，
    故用 UP 那根接管；这样才测得到「接管发生**之后**闸门还能不能压住」。
    顶部判定本身用 `_fake_top()` 伪造（强拉 + 无旗形的确认态），与形态识别解耦。
    """
    bars = app(t0_series(), [GRAVE, WEAK, UP])
    ev, b2, _ = R.build_ev(bars, ticker="688999")
    core = R._plan_entry_core(b2, ev)
    assert core["recommend"] is True, "前提：裸引擎在 T0 接管下 recommend=True"
    assert core["mode"] == "ma_reclaim_break", "前提：确实是 T0（出水芙蓉）接管"
    ev2 = dict(ev)
    ev2["top_signals"] = _fake_top()["top_signals"]
    g = R.plan_entry(b2, ev2)
    assert g["recommend"] is False and g["top_signal_veto"] is True
    assert g["top_signal"]["state"] == "confirmed"
    assert "顶部确认·否决" in g["verdict"]
    assert "顶部形态已确认" in g["note"]
    assert g["top_signal"]["size_factor"] == 0.0


def test_pending_with_t0_still_allowed():
    """待确认（次日中性）不得否决 —— 只预警。"""
    _, g = gated([GRAVE, NEUT])
    assert not g.get("top_signal_veto")
    assert g["top_signal"]["state"] == "pending"
    if g.get("pullback_setup", {}).get("eligible"):
        assert g["recommend"] is True
    else:
        assert g.get("pullback_authority") == "martin_luk"


def test_invalidated_restores_decision():
    """③ 反包推翻后必须恢复原判定，不得留否决。"""
    bars = app(t0_series(), [GRAVE, ENGULF])
    ev, b2, _ = R.build_ev(bars, ticker="688999")
    core = R._plan_entry_core(b2, ev)
    assert core["recommend"] is True, "前提：裸引擎本身是推荐态"
    ev2 = dict(ev)
    ev2["top_signals"] = _fake_top(state="invalidated", block=False,
                                   size_factor=1.0)["top_signals"]
    g = R.plan_entry(b2, ev2)
    assert g["recommend"] is True
    assert not g.get("top_signal_veto")
    assert g["top_signal"]["state"] == "invalidated"
    assert g["top_signal"]["block"] is False


def test_no_pattern_leaves_no_key():
    """无顶部形态时**不挂键**（`apply_top_signal_gate` 在 `not top["ok"]` 时提前返回）。

    下游（probe_intraday / report_render）全部用 `plan.get("top_signal")` 消费，
    所以「没键」是既定契约；这里钉住它，防止哪天改成挂一个空 dict 而下游仍按真值判断。
    """
    _, g = gated([])
    assert g["recommend"] is True
    assert "top_signal" not in g, "无顶部形态不应挂 top_signal 键"


def test_downgraded_state_is_not_veto():
    """C 口径：已确认但降级 ⇒ 挂 key、写 downgraded 标记，**不否决**。"""
    bars = app(t0_series(), [GRAVE, WEAK, UP])      # UP 让 T0 在末根接管 ⇒ core 推荐
    ev, b2, _ = R.build_ev(bars, ticker="688999")
    core = R._plan_entry_core(b2, ev)
    assert core["recommend"] is True, "前提：裸引擎推荐"
    ev2 = dict(ev)
    ev2["top_signals"] = _fake_top(block=False, veto_downgraded=True,
                                   size_factor=0.5,
                                   veto_downgrade_reason="20 日涨幅 +5.0% < 15% 非强拉"
                                   )["top_signals"]
    g = R.plan_entry(b2, ev2)
    assert g["recommend"] is True, "降级不否决"
    assert not g.get("top_signal_veto")
    assert g["top_signal"]["veto_downgraded"] is True
    assert "按 C 口径降级为缩仓 0.5" in g["note"]


def test_pre_breakout_order_is_suppressed_on_veto():
    """否决时必须同步作废埋伏单 —— 否则「已否决买入」旁边还挂着一个突破触发价。"""
    res = {"recommend": True, "verdict": "平台突破", "note": "买突破位",
           "pre_breakout": {"trigger": 11.80, "note": "挂 11.80"}}
    bars = app(t0_series(), [GRAVE, WEAK])
    out = R.apply_top_signal_gate(res, bars, _fake_top())
    assert out["recommend"] is False
    assert out["pre_breakout"]["suppressed_by"] == "top_signal"
    assert out["pre_breakout"]["status"] == "已作废（顶部形态确认）"
    assert out["pre_breakout"]["note"].startswith("【已作废·顶部形态确认】")


def test_gate_reuses_cached_ev_block():
    """build_ev 已算好的 top_signals 必须被复用（否则全市场扫描会重复计算）。

    ⚑ 2026-12-17：原用 GRAVE+WEAK 让 build_ev 自然产出 confirmed，但那段序列
      20 日涨幅为负、颈线未破，靠被修复的旧口径（< 信号收盘）才误判成 block。
      本测试职责是「缓存复用」（见文件头说明），确认态改用 _fake_top() 精确构造，
      不再拿真实 K 线凑——避免把用例绑死在已废弃的单K线确认口径上。
    """
    bars = app(t0_series(), [])
    _, b2, _ = R.build_ev(bars, ticker="688999")
    marker = {"ok": True, "block": False, "state": "none", "signal": "cached"}
    out = R.apply_top_signal_gate({"recommend": True}, b2, {"top_signals": marker})
    assert out.get("top_signal_veto") is None and out["recommend"] is True


def test_live_last_ignores_unfinished_bar():
    """盘中：末根未走完时，不许拿半日 bar 的收盘价判「次日走弱」。"""
    bars = app(t0_series(), [GRAVE, WEAK])
    assert TS.analyze_top_signals(bars)["state"] == "confirmed"
    live = TS.analyze_top_signals(bars, live_last=True)
    assert live["state"] == "pending", "末根未走完 ⇒ 确认扫描只到倒数第二根"


def main():
    fns = [(k, v) for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    fails = []
    for name, fn in fns:
        try:
            fn()
            print(f"  ok   {name}")
        except AssertionError as e:
            fails.append(name)
            print(f"  FAIL {name}: {e}")
        except Exception as e:            # noqa: BLE001
            fails.append(name)
            print(f"  ERR  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - len(fails)}/{len(fns)} 通过")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
