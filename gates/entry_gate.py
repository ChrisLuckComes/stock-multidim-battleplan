# -*- coding: utf-8 -*-
"""开仓闸门（必要条件）—— 板块 RS + 威科夫。老罗 2026-11-25 定。

## 为什么换掉筹码闸

老罗原话：「筹码面的作用不大，发散或者派发出货中，不一定跌，吸筹中或者锁仓中也不一定涨，
参考的价值在哪」「还经常误判，和威科夫冲突」→「筹码不作为闸门，换成新闸门」。

实证（`research/bt_chip_drain_exempt_2026-11-25.py`，2376 样本 / 297 只 / 18 时点，
超额 = 前向收益 − 同日全样本均值）：

| 筹码七态 | 超额 | 胜率 |
|---|---|---|
| 派发出货中 | **−6.66%** | 22% |
| 拉升脱离成本区中 | −1.72% | 43% |
| 筹码发散 | −1.40% | 38% |
| 吸筹中 | −0.08% | ~0（噪音） |
| 集中锁仓中 | +0.82% | 45%（近无效） |

⇒ 筹码的全部信息量只有一条「派发=坏」，而派发就是威科夫 distribution，
  被威科夫层完整吸收 ⇒ 筹码不必再单独当闸门，只留作附注。

## 必要条件（2026-12-01 起三条）

① **板块内 RS 不在后排**（`gates/sector_rs.py`，deny 线分位 0.40）
   实测后 20% 组 −0.58%/−0.68%、20~40% 组 −0.19%/−0.18%（趋势票池内）。
② **威科夫不是派发**（`gates/wyckoff_stage.py`）
   派发单维 −15.30%/胜率 0%（任何趋势背景都负，见 `bt_chip_drain_exempt` 分层表）。
   ⚑ **唯一能否决的阶段只有派发；过渡与下跌都中性放行**（老罗 2026-12-01 20:12「过渡就是
   unknown，判断不清楚就走均线系统，应该 B」→ 20:55「markdown 也可以走均线系统判断」）。
   语义：威科夫没给出方向（或给出的方向不与均线系统同维）时**不得由它否决**，判定权交给
   均线闸——但中性放行也不加分，均线不合格照样 deny。
   实证 `research/bt_wy_transition_2026-12-01.py`（19076 样本，超额 = 减同日全池均值）：
   过渡 −1.36% / 吸筹 −1.85% / 上涨 −4.26% / 下跌 +0.08% / 派发 −8.39%——
   除派发外各阶段差异远小于派发，且「上涨 −4.26%」比「下跌 +0.08%」更差（涨完=追高）
   ⇒ 威科夫阶段对未来收益几乎没有正向排序能力，**只能排雷，不能做正向筛选**。
   ⚠ 单窗口（个股日线仅 346 根），只支撑「不该被否决」，不支撑阶段间优劣排序。
   结构上也支持放开下跌：`markdown` 的判据是 pos250≤40 + **MA200 20日斜率 ≤ −2%** + 无需求信号，
   与均线闸 P1（MA50>MA150>MA200 且周线多头排列）并不互斥——年线还在下行、均线已翻多，
   正是「底部反转第一波」，把它一刀切掉反而漏掉最早期的一段。
③ **均线生命周期 日线+周线 在短均线上方**（`gates/ma_lifecycle.py`）
   老罗 2026-12-01：「一起简简单单用威科夫 + 这套新均线系统快速判断能不能做多」。
   **两档通过，不是一档**（同日追加：「多头排列不做严格要求，区分优先级，
   在均线之上就可做，优先级次于多头排列」）：
   - **P1 优先档** = 日线+周线双确认阶段2（三均线多头排列 + 价>短均 + 中长斜率>0）→ 通过，×1.0
   - **P2 次级档** = 日线收盘>MA50 AND 周线收盘>MA10，但排列未成 → **也通过**，×0.6
   - P3（不在均线上方 / 顶部形态）、P4（双空头排列）→ 否决
   - 样本不足 → unknown，不误杀
   ⚑ P2 是**放宽**：原来「非阶段2一律不做」已按老罗追加指令改掉；
     但两条底线没松 —— 必须**双周期**都在短均线上方、且**顶部形态不进 P2**。

组合：三条都验证通过 ⇒ `pass`；任一否决 ⇒ `deny`；其余 ⇒ `unknown`
（**不否决也不放行** —— 未验证就不假装通过，与「算不出的数据不得用于否决」同纪律）。
⚑ 威科夫过渡/下跌虽在 `unk` 的语义里，但**不阻塞 pass**（中性放行），`unk` 只用来提示
「这条没给方向」，它不会单独把结论压成 unknown。

⚑ `life=None`（第三参数缺省）= 未接入，**完全不参与**（向后兼容，旧调用/旧 jsonl 结论不变）。

## 定位

本模块只做**判定**，不算数：RS 由 `sector_rs.assess()` 算、威科夫由
`wyckoff_stage.stage_of()` 算，这里只把两路结论合成一个 verdict + 理由。
报告层（`report_render.build_entry_gate`）与扫描层（`screener/scr_sweep.py`）
共用本模块 ⇒ 单票报告与全市场名单不会出现两套口径。

跑法：`python gates/entry_gate.py --selftest`
"""
from __future__ import annotations

import sys

VERDICTS = ("pass", "deny", "unknown")
VERDICT_CN = {"pass": "通过", "deny": "否决", "unknown": "未验证"}

#: 威科夫「正向证据」：吸筹 / 上涨。
WY_OK = ("accumulation", "markup")
WY_BAD = ("distribution",)
#: 威科夫「无方向 ⇒ 中性放行」：过渡 / 下跌。⚑ 老罗 2026-12-01 20:12「过渡就是
#: unknown，判断不清楚就走均线系统，应该 B」；20:55 追加「markdown 也可以走均线系统判断」。
#: 语义：**威科夫唯一能否决的阶段只有派发**，其余阶段要么给正向证据、要么不表态，
#: 不表态的判定权整条交给均线闸（均线闸不放行照样 deny）。
#: 实证（`research/bt_wy_transition_2026-12-01.py`，19076 样本，超额 = 减同日全池均值）：
#: 过渡 −1.36% / 吸筹 −1.85% / 上涨 −4.26% / 下跌 +0.08% / 派发 −8.39%——
#: 除派发外各阶段超额差异远小于派发，且「上涨 −4.26%」比「下跌 +0.08%」更差（涨完=追高），
#: 说明威科夫阶段对未来收益几乎没有正向排序能力，只能做排雷，不能做正向筛选。
#: ⚠ 该实证只有**单窗口**（库里个股日线 346 根，四个时点全落 2026-08~11），
#: 只支撑「不该被否决」，不支撑任何阶段间的优劣排序。
WY_NEUTRAL = ("transition", "markdown")

#: 文案里的实测数字（改判据必须同步改这里，别让报告说旧数）
NUM_POISON = "派发单维 −15.30%/胜率 0%（任何趋势背景都负）"
NUM_BACK = "后 20% 组 −0.58%/−0.68%、20~40% 组 −0.19%/−0.18%（趋势票池内）"
NUM_CHIP = "吸筹 −0.08%（噪音）/ 锁仓 +0.82%（近无效）/ 拉升 −1.72%（反向）/ 派发 −6.66%（唯一有效）"


def _txt(v):
    return "" if v is None else str(v)


def judge(rs=None, wy=None, life=None, rs_hard=True, mode=None):
    """多路标注 → 闸门结论。

    参数
    ----
    rs   : dict | None  —— `sector_rs.assess()` 结果（读 verdict/tier/rank/n_ranked/sector）
    wy   : dict | None  —— `wyckoff_stage.stage_of()` 结果（读 stage/stage_cn）
    life : dict | None  —— `ma_lifecycle.classify()` 结果（读 allow_long/ok/stage/verdict）
    rs_hard : bool —— 板块 RS 是否作硬闸（老罗 2026-12-04 新口径：**扫描层传 False，
        RS 降级为软标注、不否决**；默认 True 保持旧调用/旧报告/单测不变）
    mode : str | None —— 战法 mode。老罗 2026-12-04「短多豁免双均线」：
        `ma_bull_align` 时 life 的 P3/P4 不否决，标 `life_exempt=True`。
        ⚑ 覆盖旧规则「短多不豁免」（ma-lifecycle.md 2026-12-01），仅本参数生效时改变。

    ⚑ `life` 传 None = 未接入（向后兼容，不参与判定、不改旧结论）；
    传 dict 才作为第三条必要条件参与。扫描层与报告层必须都传，否则两套口径。

    返回
    ----
    dict: {verdict, verdict_cn, fails[], oks[], unk[], soft[], reason_cn, is_gate,
           life_exempt, rs_hard}
      soft[] = 软约束标注（RS 降级 / 短多豁免），只解释、不参与 verdict。
    """
    rs = rs if isinstance(rs, dict) else {}
    wy = wy if isinstance(wy, dict) else {}
    fails, oks, unk, soft = [], [], [], []
    rs_hard = bool(rs_hard)
    mode_short = (mode == "ma_bull_align")

    # ① 板块内 RS（老罗 2026-12-04：扫描层 rs_hard=False ⇒ 降级软标注）
    rv = _txt(rs.get("verdict")) or "unknown"
    rk = rs.get("rank")
    nr = rs.get("n_ranked")
    sec = _txt(rs.get("sector")) or "板块"
    if rv == "deny":
        if rs_hard:
            fails.append("板块 RS 后排：%s 内第 %s/%s 名（分位 %s%%）—— %s"
                         % (sec, rk, nr, _pct(rs.get("pct")), NUM_BACK))
        else:
            soft.append("板块 RS 后排（%s 第 %s/%s 名，软约束·不否决）"
                        % (sec, rk, nr))
    elif rv == "pass":
        oks.append("板块 RS %s（%s 第 %s/%s 名）"
                   % (_txt(rs.get("tier_cn")) or "非后排", sec, rk, nr))
    elif rs_hard:
        unk.append("板块 RS 未验证（%s）" % (_txt(rs.get("action_cn")) or "无法定位"))
    else:
        soft.append("板块 RS 未验证（软约束·不否决）")

    # ② 威科夫
    ws = _txt(wy.get("stage"))
    wy_cn = _txt(wy.get("stage_cn")) or "未知"
    wy_neutral = ws in WY_NEUTRAL
    if ws in WY_BAD:
        fails.append("威科夫派发（%s）—— %s" % (wy_cn, NUM_POISON))
    elif ws in WY_OK:
        oks.append("威科夫 %s" % wy_cn)
    elif wy_neutral:
        # ⚑ 老罗 2026-12-01 20:12 / 20:55：过渡与下跌都不表态 ⇒ 中性放行，判定交给均线系统
        oks.append("威科夫 %s（不表态·中性放行，判定交给均线系统）" % wy_cn)
    elif ws:
        unk.append("威科夫 %s（无方向）" % wy_cn)
    else:
        unk.append("威科夫未验证（未算）")

    # ③ 均线生命周期（老罗 2026-12-01：日线50/150/200 + 周线10/30/40 双确认）
    #    life=None ⇒ 未接入，不参与（向后兼容）；只有显式传入才当必要条件。
    life_given = isinstance(life, dict)
    life_ok = None
    life_tier = None
    if life_given:
        dcn = _txt(((life.get("day") or {})).get("stage_cn"))
        wcn = _txt(((life.get("week") or {})).get("stage_cn"))
        tier = life.get("tier")
        if life.get("allow_long") is True and tier in (None, 1, 2):
            life_ok = True
            life_tier = tier or 1        # 旧 dict 无 tier ⇒ 按 P1 处理（向后兼容）
            if life_tier == 2:
                oks.append("均线 P2 次级档（日线%s / 周线%s，价在 MA50/MA10 上方，"
                           "但未成多头排列 ⇒ 可做、降档）" % (dcn or "?", wcn or "?"))
            else:
                oks.append("均线 P1 优先档（日线+周线多头排列，价在短均上方）")
        elif life.get("ok"):
            if mode_short:
                # ⚑ 老罗 2026-12-04：短多豁免双均线（覆盖旧「短多不豁免」）
                life_ok = True
                soft.append("均线 P%s（日线%s / 周线%s）—— 短多战法豁免双均线闸"
                            % (tier or "3/4", dcn or "?", wcn or "?"))
            else:
                life_ok = False
                fails.append("均线生命周期 P%s（日线%s / 周线%s）—— 不在均线上方，不做多"
                             % (tier or "3/4", dcn or "?", wcn or "?"))
        else:
            unk.append("均线生命周期未验证（日线%s / 周线%s）"
                       % (dcn or "样本不足", wcn or "样本不足"))

    # RS 软口径下：deny 不再阻塞 pass；unknown 也不再阻塞（与 rs_hard=True 旧行为区分）
    rs_ok = rv == "pass" or (not rs_hard and rv != "pass")
    if fails:
        verdict = "deny"
        reason = "；".join(fails)
    elif rs_ok and (ws in WY_OK or wy_neutral) and (life_ok is True or not life_given):
        # life 缺省 ⇒ 旧行为；life 已接入 ⇒ 必须明证 stage2/P2（短多豁免算明证）
        verdict = "pass"
        reason = "必要条件都验证通过：" + "、".join(oks)
        if soft:
            reason += "；软约束：" + "、".join(soft)
    else:
        verdict = "unknown"
        reason = "未验证：" + ("；".join(unk) if unk else "缺数据") + "（不否决也不放行）"
        if soft:
            reason += "；软约束：" + "、".join(soft)

    return {
        "verdict": verdict,
        "verdict_cn": VERDICT_CN[verdict],
        "fails": fails, "oks": oks, "unk": unk, "soft": soft,
        "reason_cn": reason,
        "rs_verdict": rv, "wy_stage": ws, "wy_neutral": wy_neutral,
        "life_stage": _txt(life.get("stage")) if life_given else None,
        "life_gate": life_ok,
        "life_tier": life_tier,
        "life_exempt": bool(mode_short and life_given),
        "rs_hard": rs_hard,
        "is_gate": True,
    }


def _pct(p):
    try:
        return "%.0f" % (float(p) * 100)
    except (TypeError, ValueError):
        return "?"


def describe(g, nd=2):
    """闸门 → 一行文案（终端/名单用）。"""
    g = g or {}
    v = _txt(g.get("verdict")) or "unknown"
    return "[%s] %s" % (VERDICT_CN.get(v, v), _txt(g.get("reason_cn")) or "-")


def summary_line(g):
    """短句（表格单元格用）：通过 / 通过·P2次级 / 通过·威过渡 / 通过·威下跌 /
    否·板块后排 / 未验证·X。"""
    g = g or {}
    v = _txt(g.get("verdict")) or "unknown"
    if v == "pass":
        tags = []
        if g.get("life_tier") == 2:
            tags.append("P2次级")
        if g.get("life_exempt"):
            tags.append("短多豁免均线")
        if g.get("rs_hard") is False and g.get("rs_verdict") == "deny":
            tags.append("RS软")
        if g.get("wy_neutral"):
            # 中性放行要分清是哪种不表态：过渡（没方向）与下跌（有方向但交均线判）
            tags.append("威下跌" if g.get("wy_stage") == "markdown" else "威过渡")
        return "通过·" + "+".join(tags) if tags else "通过"
    if v == "deny":
        tags = []
        if g.get("rs_verdict") == "deny" and g.get("rs_hard") is not False:
            tags.append("板块后排")
        if g.get("wy_stage") in WY_BAD:
            tags.append("威科夫派发")
        if g.get("life_gate") is False:
            tags.append("不在均线上方")
        return "否·" + "+".join(tags or ["闸门"])
    unk = g.get("unk") or []
    if not unk:
        return "未验证"
    # 只给「缺哪一条」的短标签，不要再把未验证原因原样拼进去
    # （否则会出现「未验证·RS 未验证」这种自我重复）
    tags = []
    joined = " ".join(unk)
    if "板块 RS" in joined:
        tags.append("RS")
    if "威科夫" in joined:
        tags.append("威科夫")
    if "均线生命周期" in joined:
        tags.append("均线")
    return "未验证·" + "+".join(tags) if tags else "未验证"


def _selftest():
    ok = 0

    def chk(cond, msg):
        nonlocal ok
        assert cond, msg
        ok += 1

    RS_PASS = {"verdict": "pass", "tier_cn": "板块前列", "sector": "半导体·光刻胶",
               "rank": 4, "n_ranked": 17, "pct": 0.81, "action_cn": "可做"}
    RS_DENY = {"verdict": "deny", "tier_cn": "板块后排", "sector": "半导体·设备与材料",
               "rank": 38, "n_ranked": 42, "pct": 0.10, "action_cn": "不做"}
    RS_UNK = {"verdict": "unknown", "tier_cn": "未定位", "sector": None,
              "action_cn": "RS 无法定位（不否决，需人工确认）"}

    g = judge(RS_PASS, {"stage": "markup", "stage_cn": "上涨"})
    chk(g["verdict"] == "pass", "两条都过应 pass")
    chk(not g["fails"], "pass 不该有 fails")

    g = judge(RS_DENY, {"stage": "markup", "stage_cn": "上涨"})
    chk(g["verdict"] == "deny", "RS 后排应 deny")
    chk("板块" in g["fails"][0], "理由要点明板块后排")

    g = judge(RS_PASS, {"stage": "distribution", "stage_cn": "派发"})
    chk(g["verdict"] == "deny", "威科夫派发应 deny")
    chk("派发" in g["fails"][0], "理由要点明派发")

    g = judge(RS_DENY, {"stage": "distribution", "stage_cn": "派发"})
    chk(g["verdict"] == "deny" and len(g["fails"]) == 2, "两条都否要并列")

    g = judge(RS_PASS, {"stage": "transition", "stage_cn": "过渡"})
    chk(g["verdict"] == "pass", "威科夫过渡应放行（老罗 2026-12-01 20:12：判断不清就走均线）")
    chk(g["wy_neutral"] is True, "过渡要标 wy_neutral")
    chk(any("中性放行" in x for x in g["oks"]), "过渡理由必须写明中性放行")
    chk(summary_line(g) == "通过·威过渡", "过渡短句必须标出来")

    g = judge(RS_UNK, {"stage": "markup", "stage_cn": "上涨"})
    chk(g["verdict"] == "unknown", "RS 未验证应 unknown")

    g = judge(None, None)
    chk(g["verdict"] == "unknown", "全缺应 unknown，绝不 pass")
    chk(g["is_gate"] is True, "必须自标闸门")

    g = judge(RS_PASS, {"stage": "markdown", "stage_cn": "下跌"})
    chk(g["verdict"] == "pass", "markdown 也中性放行（老罗 2026-12-01 20:55：走均线系统判断）")
    chk(g["wy_neutral"] is True, "下跌要标 wy_neutral")
    chk(summary_line(g) == "通过·威下跌", "下跌短句必须与过渡区分开")

    # 表格短句
    chk(summary_line(judge(RS_PASS, {"stage": "markup"})) == "通过", "短句·通过")
    chk(summary_line(judge(RS_DENY, {"stage": "markup"})).startswith("否·板块后排"), "短句·后排")
    chk("派发" in summary_line(judge(RS_PASS, {"stage": "distribution"})), "短句·派发")
    chk(summary_line(judge(RS_PASS, {"stage": "unknown"})).startswith("未验证"), "短句·未验证")

    # ── 第三条：均线生命周期（life=None 向后兼容，不得改变旧结论）──────────
    LIFE_UP = {"ok": True, "allow_long": True, "stage": "uptrend", "tier": 1,
               "day": {"stage_cn": "上升趋势"}, "week": {"stage_cn": "上升趋势"}}
    LIFE_P2 = {"ok": True, "allow_long": True, "stage": "above_ma", "tier": 2,
               "size_scale": 0.6,
               "day": {"stage_cn": "底部盘整"}, "week": {"stage_cn": "底部盘整"}}
    LIFE_FLAT = {"ok": True, "allow_long": False, "stage": "transition", "tier": 3,
                 "day": {"stage_cn": "底部盘整"}, "week": {"stage_cn": "底部盘整"}}
    LIFE_DOWN = {"ok": True, "allow_long": False, "stage": "downtrend", "tier": 4,
                 "day": {"stage_cn": "下跌趋势"}, "week": {"stage_cn": "下跌趋势"}}
    LIFE_UNK = {"ok": False, "allow_long": False, "stage": None,
                "day": {"stage_cn": None}, "week": {"stage_cn": None}}

    # 不传 life ⇒ 与旧行为完全一致（向后兼容，旧调用不回归）
    chk(judge(RS_PASS, {"stage": "markup"})["verdict"] == "pass", "life 缺省不得改变结论")
    chk(judge(RS_PASS, {"stage": "markup"})["life_gate"] is None, "life 缺省 life_gate 应为 None")

    g = judge(RS_PASS, {"stage": "markup"}, LIFE_UP)
    chk(g["verdict"] == "pass", "三条都过应 pass")
    chk(g["life_gate"] is True, "life_gate 应为 True")
    chk(g["life_stage"] == "uptrend", "life_stage 应回写")
    chk(g["life_tier"] == 1, "P1 应回写 life_tier=1")
    chk(summary_line(g) == "通过", "P1 短句应为「通过」")

    # ⚑ P2 次级档：价在均线上方但未成多头排列 ⇒ 也 pass，且必须标优先级
    g = judge(RS_PASS, {"stage": "markup"}, LIFE_P2)
    chk(g["verdict"] == "pass", "P2 次级档应 pass（老罗 2026-12-01 放宽）")
    chk(g["life_gate"] is True and g["life_tier"] == 2, "P2 要回写 life_tier=2")
    chk(any("P2" in x for x in g["oks"]), "P2 理由必须点名次级档")
    chk(summary_line(g) == "通过·P2次级", "P2 短句必须与 P1 区分开")

    g = judge(RS_PASS, {"stage": "markup"}, LIFE_FLAT)
    chk(g["verdict"] == "deny", "均线不在上方应 deny（威科夫过也不放行）")
    chk("均线生命周期" in g["fails"][0], "理由要点明均线")
    chk("底部盘整" in g["fails"][0], "理由要带出日线/周线阶段")

    chk(judge(RS_PASS, {"stage": "markup"}, LIFE_DOWN)["verdict"] == "deny", "阶段4应 deny")

    g = judge(RS_PASS, {"stage": "markup"}, LIFE_UNK)
    chk(g["verdict"] == "unknown", "均线样本不足应 unknown（不误杀）")
    chk("均线生命周期" in " ".join(g["unk"]), "unknown 要写均线")

    chk("不在均线上方" in summary_line(judge(RS_PASS, {"stage": "markup"}, LIFE_FLAT)),
        "短句·不在均线上方")
    chk("均线" in summary_line(judge(RS_PASS, {"stage": "markup"}, LIFE_UNK)),
        "短句·均线未验证")

    # ── 过渡 × 均线：过渡只是「不否决」，不是「能替代均线」────────────────
    chk(judge(RS_PASS, {"stage": "transition", "stage_cn": "过渡"},
              LIFE_FLAT)["verdict"] == "deny",
        "过渡不得豁免均线闸（P3 仍 deny）")
    chk(judge(RS_PASS, {"stage": "transition", "stage_cn": "过渡"},
              LIFE_DOWN)["verdict"] == "deny",
        "过渡不得豁免均线闸（P4 仍 deny）")
    g = judge(RS_PASS, {"stage": "transition", "stage_cn": "过渡"}, LIFE_P2)
    chk(g["verdict"] == "pass", "过渡 + P2 应 pass")
    chk(summary_line(g) == "通过·P2次级+威过渡", "过渡+P2 两个降档标记都要出")
    g = judge(RS_PASS, {"stage": "transition", "stage_cn": "过渡"}, LIFE_UP)
    chk(g["verdict"] == "pass" and summary_line(g) == "通过·威过渡", "过渡 + P1 应 pass 且标过渡")

    # ── 下跌 × 均线：与过渡同权，全交均线闸（老罗 2026-12-01 20:55）────────
    chk(judge(RS_PASS, {"stage": "markdown", "stage_cn": "下跌"},
              LIFE_FLAT)["verdict"] == "deny",
        "下跌不得豁免均线闸（P3 仍 deny）")
    chk(judge(RS_PASS, {"stage": "markdown", "stage_cn": "下跌"},
              LIFE_DOWN)["verdict"] == "deny",
        "下跌不得豁免均线闸（P4 仍 deny）")
    g = judge(RS_PASS, {"stage": "markdown", "stage_cn": "下跌"}, LIFE_P2)
    chk(g["verdict"] == "pass", "下跌 + P2 应 pass（走均线系统判断）")
    chk(summary_line(g) == "通过·P2次级+威下跌", "下跌+P2 两个降档标记都要出")
    g = judge(RS_PASS, {"stage": "markdown", "stage_cn": "下跌"}, LIFE_UP)
    chk(g["verdict"] == "pass" and summary_line(g) == "通过·威下跌", "下跌 + P1 应 pass 且标下跌")

    # ── 2026-12-04 新口径：RS 软闸 + 短多豁免双均线 ───────────────────────
    g = judge(RS_DENY, {"stage": "markup"}, LIFE_UP, rs_hard=False)
    chk(g["verdict"] == "pass", "RS 软口径下后排不应否决")
    chk(g["rs_hard"] is False and any("软约束" in x for x in g["soft"]),
        "RS 降级要落 soft 标注")
    chk("RS软" in summary_line(g), "短句要标 RS软")

    # RS 软口径下威科夫派发仍是硬闸（老罗「威科夫要过」）
    chk(judge(RS_DENY, {"stage": "distribution"}, LIFE_UP, rs_hard=False)["verdict"] == "deny",
        "RS 软口径下威科夫派发仍必须否决")
    chk(judge(RS_DENY, {"stage": "markup"}, LIFE_FLAT, rs_hard=False)["verdict"] == "deny",
        "RS 软口径下 P3 仍必须否决（只剩威科夫+双均线两条硬闸）")

    # 短多豁免：P3/P4 在 ma_bull_align 下不否决；其他 mode 仍否决
    g = judge(RS_PASS, {"stage": "markup"}, LIFE_FLAT, mode="ma_bull_align")
    chk(g["verdict"] == "pass" and g["life_exempt"] is True,
        "短多豁免 P3（覆盖旧「短多不豁免」）")
    chk("短多豁免均线" in summary_line(g), "短句要标短多豁免")
    chk(judge(RS_PASS, {"stage": "markup"}, LIFE_DOWN,
              mode="ma_bull_align")["verdict"] == "pass", "短多豁免 P4")
    chk(judge(RS_PASS, {"stage": "markup"}, LIFE_FLAT,
              mode="platform_break")["verdict"] == "deny", "非短多 mode 不豁免")
    # 短多也不豁免威科夫派发
    chk(judge(RS_PASS, {"stage": "distribution"}, LIFE_FLAT,
              mode="ma_bull_align")["verdict"] == "deny", "短多不豁免威科夫派发")

    print("entry_gate 自检通过：%d 项" % ok)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        print(__doc__)
