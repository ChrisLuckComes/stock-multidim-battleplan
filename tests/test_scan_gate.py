# -*- coding: utf-8 -*-
"""全市场扫描换闸回归（老罗 2026-11-25「全市场扫描换闸」）。

覆盖三块：
  ① `gates/entry_gate.py` —— 两条必要条件（板块RS + 威科夫）的判定真值表
  ② `screener/gate_view.py` —— 新旧 jsonl 的统一读取口（旧格式回落 + 标 legacy）
  ③ `screener/scr_sweep.py::annotate_gate` —— 批量写 gate 字段（不联网，打桩取数）
  ④ `gates/sector_rs.py` —— 自动兜底表命中时必须降级 unknown（不参与否决）

判据依据（改判据先改这里）：
  · 板块内 RS 后 20% 组 −0.58%/−0.68%、20~40% 组 −0.19%/−0.18%（趋势票池内）
  · 威科夫派发单维 −15.30%/胜率 0%；过渡（威中性）−1.63%/胜率 41%
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gates import entry_gate as EG          # noqa: E402
from gates import sector_rs as SR           # noqa: E402
from screener import gate_view as GV        # noqa: E402
from screener import scr_sweep as SS        # noqa: E402


RS_PASS = {"verdict": "pass", "tier": "front", "tier_cn": "板块前列",
           "sector": "半导体·光刻胶", "rank": 4, "n_ranked": 17, "pct": 0.81,
           "action_cn": "可做"}
RS_DENY = {"verdict": "deny", "tier": "back", "tier_cn": "板块后排",
           "sector": "半导体·设备与材料", "rank": 38, "n_ranked": 42, "pct": 0.10,
           "action_cn": "不做"}
RS_UNK = {"verdict": "unknown", "tier": "unknown", "tier_cn": "未定位",
          "action_cn": "RS 无法定位"}


# ── ① entry_gate 真值表 ─────────────────────────────────────────────
@pytest.mark.parametrize("rs,wy,expect", [
    (RS_PASS, {"stage": "markup", "stage_cn": "上涨"}, "pass"),
    (RS_PASS, {"stage": "accumulation", "stage_cn": "吸筹"}, "pass"),
    (RS_DENY, {"stage": "markup", "stage_cn": "上涨"}, "deny"),
    (RS_PASS, {"stage": "distribution", "stage_cn": "派发"}, "deny"),
    (RS_DENY, {"stage": "distribution", "stage_cn": "派发"}, "deny"),
    # ⚑ 过渡（无方向）⇒ 中性放行（老罗 2026-12-01 20:12：「判断不清楚就走均线系统」）
    (RS_PASS, {"stage": "transition", "stage_cn": "过渡"}, "pass"),
    # ⚑ 下跌同理 ⇒ 中性放行（老罗 2026-12-01 20:55：「markdown 也可以走均线系统判断」）
    (RS_PASS, {"stage": "markdown", "stage_cn": "下跌"}, "pass"),
    (RS_UNK, {"stage": "markup", "stage_cn": "上涨"}, "unknown"),
    (RS_UNK, {"stage": "markdown", "stage_cn": "下跌"}, "unknown"),
])
def test_judge_truth_table(rs, wy, expect):
    assert EG.judge(rs, wy)["verdict"] == expect


def test_judge_both_fail_lists_two_reasons():
    g = EG.judge(RS_DENY, {"stage": "distribution", "stage_cn": "派发"})
    assert len(g["fails"]) == 2, "两条都否必须并列，不能只报一条"


def test_judge_never_passes_without_data():
    """缺数据绝不 pass（与「算不出的数据不得用于否决」同纪律，但也不能放行）。"""
    assert EG.judge(None, None)["verdict"] == "unknown"
    assert EG.judge({}, {})["verdict"] == "unknown"


def test_judge_marks_itself_as_gate():
    assert EG.judge(RS_PASS, {"stage": "markup"})["is_gate"] is True


def test_summary_line_short_forms():
    assert EG.summary_line(EG.judge(RS_PASS, {"stage": "markup"})) == "通过"
    assert EG.summary_line(EG.judge(RS_DENY, {"stage": "markup"})).startswith("否·板块后排")
    assert "派发" in EG.summary_line(EG.judge(RS_PASS, {"stage": "distribution"}))
    # 过渡放行但必须自带标记，不得与「威科夫吸筹/上涨」的通过混称
    assert EG.summary_line(EG.judge(RS_PASS, {"stage": "transition"})) == "通过·威过渡"
    # 下跌同样放行，且标记必须与过渡区分（一个是没方向，一个是有方向但交均线判）
    assert EG.summary_line(EG.judge(RS_PASS, {"stage": "markdown"})) == "通过·威下跌"
    assert EG.summary_line(EG.judge(RS_PASS, {"stage": "unknown"})).startswith("未验证")


# ── ② gate_view 统一读取口 ──────────────────────────────────────────
def test_gate_view_reads_new_format():
    assert GV.verdict_of({"gate": {"verdict": "pass"}}) == "pass"
    assert GV.is_legacy({"gate": {"verdict": "pass"}}) is False


def test_gate_view_falls_back_to_legacy_chip_gate():
    """旧 jsonl 没有 gate 键 ⇒ 回落筹码 allow_new，并标 legacy（报告要注明旧口径）。"""
    row = {"scr": {"allow_new": True}}
    assert GV.verdict_of(row) == "pass"
    assert GV.is_legacy(row) is True
    assert "旧" in GV.summary(row)


def test_gate_view_unknown_is_not_pass():
    """unknown 不算通过 —— 这是「不假装通过」的直接落地。"""
    assert GV.is_pass({"gate": {"verdict": "unknown"}}) is False
    assert GV.is_pass({}) is False


def test_gate_view_counts_groups():
    p, d, u = GV.counts([{"gate": {"verdict": "pass"}}, {"gate": {"verdict": "deny"}},
                         {"gate": {"verdict": "unknown"}}, {}])
    assert (len(p), len(d), len(u)) == (1, 1, 2)


# ── ③ scr_sweep.annotate_gate 批量写 gate ───────────────────────────
def test_annotate_gate_writes_verdict_and_brief(monkeypatch):
    """批量体检：写 gate.verdict + sector_rs_brief（含 tier，排序器要用）。"""
    rows = [
        {"code": "688018", "name": "乐鑫科技"},
        {"code": "300905", "name": "宝丽迪"},
    ]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {
        "688018": dict(RS_PASS), "300905": dict(RS_UNK)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx"})
    out = SS.annotate_gate(rows, asof="2026-11-25", verbose=False)
    assert out[0]["gate"]["verdict"] == "pass"
    # ⚑ 2026-12-04 新口径：扫描层 rs_hard=False，RS 未验证/后排降为软标注、不阻塞。
    #   威科夫 markup 已过且 life 未接入 ⇒ pass（RS 不再能把结论压成 unknown）。
    #   「unknown 不假装通过」的语义由 test_gate_view_unknown_is_not_pass 单独守。
    assert out[1]["gate"]["verdict"] == "pass"
    assert any("软约束" in x for x in out[1]["gate"]["soft"])
    brief = out[0]["sector_rs_brief"]
    assert brief["tier"] == "front" and brief["tier_cn"] == "板块前列", (
        "sector_rs_brief 必须带 tier 键，否则「强度×板块RS」排序全退化到 0 档")


def test_annotate_gate_deny_on_distribution(monkeypatch):
    rows = [{"code": "000635", "name": "英力特"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"000635": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "distribution", "stage_cn": "派发", "src": "tx"})
    out = SS.annotate_gate(rows, asof="2026-11-25", verbose=False)
    assert out[0]["gate"]["verdict"] == "deny"
    assert "派发" in out[0]["gate"]["fails"][0]


def test_annotate_gate_survives_fetch_failure(monkeypatch):
    """取数失败不能抛：整批体检不能因一只票崩掉。"""
    rows = [{"code": "600000", "name": "浦发银行"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"600000": dict(RS_UNK)})

    def boom(code, name=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(SS, "_wy_one", boom)
    out = SS.annotate_gate(rows, asof="2026-11-25", verbose=False)
    assert out[0]["gate"]["verdict"] == "unknown", "取数炸了也要落 unknown，不能 pass"


def test_annotate_gate_db_source_never_passes(monkeypatch):
    """本地库来源（腾讯取数失败回落）**不放过**。

    依据：本地库 baostock 前复权 vs 单票报告腾讯前复权，实测判不同阶段
    （宝丽迪 300905：本地「吸筹」/ 腾讯「过渡」）⇒ 用本地库结论放行 = 假 pass。
    """
    rows = [{"code": "300905", "name": "宝丽迪"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"300905": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "accumulation", "stage_cn": "吸筹", "src": "db"})
    out = SS.annotate_gate(rows, asof="2026-11-25", verbose=False)
    assert out[0]["gate"]["verdict"] == "unknown", "本地库来源不得放行"
    # 名次/阶段仍要留给人看
    assert out[0]["wyckoff"]["stage"] == "accumulation"
    assert "本地库" in out[0]["gate"]["unk"][-1]
    # 均线闸在不可信源上不参与判定（不产生 unk 噪音、也不否决）
    assert out[0]["gate"]["life_gate"] is None
    assert not any("均线生命周期" in x for x in out[0]["gate"]["unk"])


# ── ③-b 均线生命周期作为第三条必要条件（2026-12-01）──────────────────
#    P1 优先档（多头排列）×1.0 / P2 次级档（价在均线上）×0.6 都放行；
#    P3 观望 / P4 空头排列 否决（老罗 2026-12-01 放宽：在均线之上就可做）
LIFE_UP = {"ok": True, "allow_long": True, "stage": "uptrend", "tier": 1,
           "day": {"stage_cn": "上升趋势"}, "week": {"stage_cn": "上升趋势"}}
LIFE_P2 = {"ok": True, "allow_long": True, "stage": "above_ma", "tier": 2,
           "size_scale": 0.6,
           "day": {"stage_cn": "底部盘整"}, "week": {"stage_cn": "底部盘整"}}
LIFE_FLAT = {"ok": True, "allow_long": False, "stage": "transition", "tier": 3,
             "day": {"stage_cn": "底部盘整"}, "week": {"stage_cn": "底部盘整"}}
LIFE_UNK = {"ok": False, "allow_long": False, "stage": None, "day": {}, "week": {}}


def test_annotate_gate_lifecycle_blocks_when_not_stage2(monkeypatch):
    """威科夫「上涨」+ RS 前列，但均线不在短均线上方（P3）⇒ 仍 deny。"""
    rows = [{"code": "603799", "name": "华友钴业"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"603799": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx", "life": dict(LIFE_FLAT)})
    out = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)
    assert out[0]["gate"]["verdict"] == "deny"
    assert out[0]["gate"]["life_gate"] is False
    assert any("均线生命周期" in x for x in out[0]["gate"]["fails"])
    assert "不在均线上方" in EG.summary_line(out[0]["gate"])


def test_annotate_gate_lifecycle_p2_passes_with_priority(monkeypatch):
    """P2 次级档（价在 MA50/MA10 上方但未成多头排列）⇒ **pass**，且标优先级。

    老罗 2026-12-01：「多头排列不做严格要求，区分优先级，在均线之上就可做，
    优先级次于多头排列」⇒ P2 必须放行，但短句要与 P1 区分，不能混成「通过」。
    """
    rows = [{"code": "688187", "name": "时代电气"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"688187": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx", "life": dict(LIFE_P2)})
    out = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)
    g = out[0]["gate"]
    assert g["verdict"] == "pass", "P2 应放行（这是本轮放宽的核心）"
    assert g["life_gate"] is True and g["life_tier"] == 2
    assert EG.summary_line(g) == "通过·P2次级", "P2 不得与 P1 混成同一档"


def test_annotate_gate_lifecycle_pass_needs_all_three(monkeypatch):
    """RS 前列 + 威科夫上涨 + 均线双确认阶段2 ⇒ 才 pass。"""
    rows = [{"code": "603799", "name": "华友钴业"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"603799": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx", "life": dict(LIFE_UP)})
    out = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)
    assert out[0]["gate"]["verdict"] == "pass"
    assert out[0]["gate"]["life_gate"] is True


def test_annotate_gate_lifecycle_unknown_does_not_veto(monkeypatch):
    """均线样本不足 ⇒ unknown 不误杀（新股/短样本）。"""
    rows = [{"code": "301219", "name": "腾远钴业"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"301219": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx", "life": dict(LIFE_UNK)})
    out = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)
    assert out[0]["gate"]["verdict"] == "unknown", "样本不足不得否决、也不得放行"
    assert "均线" in EG.summary_line(out[0]["gate"])


def test_annotate_gate_transition_neutral_not_exempt_ma(monkeypatch):
    """威科夫过渡 ⇒ 中性放行；但它**不能豁免均线闸**（过渡只是「不否决」）。

    老罗 2026-12-01 20:12：「过渡就是 unknown，判断不清楚就走均线系统，应该 B」。
    """
    rows = [{"code": "688072", "name": "拓荆科技"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"688072": dict(RS_PASS)})

    # 过渡 + 均线 P2 ⇒ pass，且必须带「威过渡」标记，不得混称普通通过
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "transition", "stage_cn": "过渡", "src": "tx", "life": dict(LIFE_P2)})
    g = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)[0]["gate"]
    assert g["verdict"] == "pass", "过渡不得阻塞 pass"
    assert g["wy_neutral"] is True
    assert EG.summary_line(g) == "通过·P2次级+威过渡"

    # 过渡 + 均线 P3（不在均线上方）⇒ 仍 deny：过渡不豁免均线
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "transition", "stage_cn": "过渡", "src": "tx", "life": dict(LIFE_FLAT)})
    g = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)[0]["gate"]
    assert g["verdict"] == "deny", "过渡 + P3 必须 deny"


def test_annotate_gate_without_life_field_keeps_old_behavior(monkeypatch):
    """`_wy_one` 未提供 life（旧实现/旧 jsonl）⇒ 第三条不参与，结论与旧版一致。"""
    rows = [{"code": "603799", "name": "华友钴业"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"603799": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "markup", "stage_cn": "上涨", "src": "tx"})
    out = SS.annotate_gate(rows, asof="2026-12-01", verbose=False)
    assert out[0]["gate"]["verdict"] == "pass", "缺 life 时向后兼容"
    assert out[0]["gate"]["life_gate"] is None


def test_annotate_gate_db_source_still_denies_distribution(monkeypatch):
    """本地库判派发仍可否决（否决方向不需要跨源一致性）。"""
    rows = [{"code": "000635", "name": "英力特"}]
    monkeypatch.setattr(SR, "assess_many", lambda codes, asof=None: {"000635": dict(RS_PASS)})
    monkeypatch.setattr(SS, "_wy_one", lambda code, name=None: {
        "stage": "distribution", "stage_cn": "派发", "src": "db"})
    out = SS.annotate_gate(rows, asof="2026-11-25", verbose=False)
    assert out[0]["gate"]["verdict"] == "deny"


# ── ④ sector_rs 自动兜底降级 ────────────────────────────────────────
def test_auto_fallback_degrades_to_unknown(monkeypatch, tmp_path):
    """兜底表（新浪概念）命中时必须 unknown：名次只参考、不参与否决。

    依据：兜底表混入伪概念（上汽 600104 被归到「整体上市」），用它否决会误伤。
    """
    code = "600104"
    members = ["%06d" % (600100 + i) for i in range(10)]  # 含 600104
    fake = {c: [("2026-01-%02d" % (j + 1), 10.0 * (1 + 0.01 * i * j / 20.0))
                for j in range(21)] for i, c in enumerate(members)}
    monkeypatch.setattr(SR, "fetch_closes",
                        lambda codes, db_path=None, win=20: (
                            {c: fake[c] for c in codes if c in fake}, "2026-01-21"))
    # 人工表里没有这只票；兜底表里有
    monkeypatch.setattr(SR, "load_map", lambda path=None: ({}, {}))
    monkeypatch.setattr(SR, "load_auto", lambda path=None: (
        {code: "整体上市"}, {"整体上市": members}, {"asof": "2026-01-21"}))
    monkeypatch.setattr(SR, "market_med20", lambda *a, **k: None)

    r = SR.assess(code, asof="2026-01-21")
    assert r["sector_source"] == "auto"
    assert r["verdict"] == "unknown", "兜底表不得给出 pass/deny"
    assert r.get("rank") is not None, "名次仍要算出来供参考"
    assert any("兜底" in x for x in r["reasons"])


def test_manual_map_still_denies(monkeypatch):
    """人工表（老罗精挑）命中时仍要能否决 —— 闸门不能因为兜底降级而全部失效。"""
    code = "600000"                       # i=0 ⇒ 20 日涨幅最低 ⇒ 板块末位
    members = ["%06d" % (600000 + i) for i in range(10)]
    fake = {c: [("2026-01-%02d" % (j + 1), 10.0 * (1 + 0.01 * i * j / 20.0))
                for j in range(21)] for i, c in enumerate(members)}
    monkeypatch.setattr(SR, "fetch_closes",
                        lambda codes, db_path=None, win=20: (
                            {c: fake[c] for c in codes if c in fake}, "2026-01-21"))
    monkeypatch.setattr(SR, "load_map",
                        lambda path=None: ({code: "测试板块"}, {"测试板块": members}))
    monkeypatch.setattr(SR, "market_med20", lambda *a, **k: None)
    r = SR.assess(code, asof="2026-01-21")
    assert r["sector_source"] == "manual"
    assert r["verdict"] == "deny", "人工表覆盖的末位票必须能否决"
