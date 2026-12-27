# -*- coding: utf-8 -*-
"""
open_playbook.py —— 开盘作战方案生成器（2026-09-25 老罗要求）

老罗原话：「下次给最佳价格时，需要制定开盘详细作战方案，向上，向下，
刚好符合，竞价买不买等。」

为什么需要单独一块
------------------
此前所有作战计划只回答「挂多少钱」这一个点，但**挂单价只是计划的一半** ——
另一半是「明天开盘价落在哪里时我该怎么办」。同一张挂单，遇到跳空高开 /
平开 / 低开未破位 / 低开破止损，正确动作完全不同；没有预先写死，
临场就靠情绪决策，这正是「手痒模式」的入口。

本模块把开盘价 O 相对挂单价 E 与止损位 S 切成若干档，每档给出
「买不买 / 挂单动不动 / 止损怎么执行 / T+1 怎么办」，并回答集合竞价买不买。

⚑ 性质（与全仓库同口径）
- **不新增取数、不改任何交易规则**，只把既有规则（挂单价 / 止损位 /
  未成交不下移挂单价 / 收盘破止损 / 硬约束）铺到开盘的时间轴上。
- **不是准入闸门**：它不回答「能不能买」（那是挂单档位那一节的事），
  只回答「开盘价落在 X 时该做什么」。
- **L003 边界（2026-10-27）**：竞价默认不买只约束 09:15–09:25；观察窗管乱追、不禁跑
  `session_decide`。开盘价落在买区且近昨收 0 轴时，检查点含先跑 `session_decide`
  （见 references/trade-lessons.md L003），不要把「等深档回踩」扩成全日不买。

⚑ A 股 T+1 是这里最硬的一条
买入当日不能卖出 ⇒ **当日买入 = 当日不存在止损腿**。
因此「低开破止损」这一档不是「便宜」，而是「买入后当天无法止损」，
按硬约束直接禁买（结构已坏 + 该腿不可执行）。

用法
----
    python open_playbook.py <analysis.json> [--entry 46.58 --stop 45.36
            --target 48.99 --shares 100] [--board 20] [--md]

模块接口
--------
    build(...)          -> dict（结构化，供 report_render / 池层复用）
    from_analysis(a, n) -> dict（从 analysis.json + notes 自动取档位）
    format_md(pb)       -> str（终端 / notes 文本）
    format_html(pb)     -> str（报告插槽 OPEN_PLAYBOOK）
    section_lines(pb)   -> list[str]
"""

from __future__ import print_function

import argparse
import json
import os
import sys

# ---------------------------------------------------------------- 常量

# 板块涨跌幅限制（A 股）：主板 10% / 创业板·科创板 20% / 北交所 30%
BOARD_LIMIT = {
    "main": 0.10,
    "gem": 0.20,      # 创业板 300/301
    "star": 0.20,     # 科创板 688
    "bse": 0.30,      # 北交所 8xx/4xx
}

# 小高开阈值：开盘涨幅超过它 ⇒ 追进去赔率已塌，当日不参与
GAP_UP_MAX = 0.02
# 深低开阈值：开盘价低于挂单价超过它 ⇒ 需要验证性质（缩量回落 vs 放量出逃）
GAP_DN_VERIFY = 0.01
# 观察窗：开盘后这段时间内不做买卖决定（波动最大、假信号最多）
WATCH_MIN = 15
# 美股做多价梯（与做空卡同一组门槛）。入场越高 R 越低。
# ★ 2026-11-05 全修①：RR 常量与公式收敛到 rr_core 单一真源。
#   这里只做 re-export —— 既有 `from open_playbook import RR_QUALIFIED` 等调用点
#   全部保持可用，但值/公式只此一份，杜绝「6 处 1.5 各写各的」。
from rr_core import (RR_LADDER, MIN_RR, RR_RECOMMEND, RR_STRONG,   # noqa: F401
                     long_rr, max_entry_for_rr, grade as long_grade)
RR_QUALIFIED = MIN_RR

NOTE_HEAD = (
    "本表只回答「开盘价落在哪、该做什么」，不回答「能不能买」"
    "（那是挂单档位那一节的事）。全部判据锚在既有规则上："
    "未成交不下移挂单价 · 止损收盘破 · 硬约束（涨停买不到 / 结构已坏）。"
)

T1_NOTE = (
    "⚠ A 股 T+1：当日买入当日不能卖出 ⇒ <b>当日买入 = 当日不存在止损腿</b>。"
    "所以「低开破止损」不是「更便宜」，而是「买了之后当天无法止损」——"
    "按硬约束直接禁买。同理，任何追高开的动作都在用无法止损的仓位承担隔夜风险。"
)


# ---------------------------------------------------------------- 板块

def board_of(code):
    """按代码前缀判板块涨跌幅限制。返回 ('gem'|'star'|'bse'|'main', pct)。

    北交所（8xxxxx / 4xxxxx / 920）30%。``900`` 是沪 B，不是北交所，仍走主板 10%。
    """
    c = str(code or "").strip()
    if c.startswith("688"):
        return "star", BOARD_LIMIT["star"]
    if c.startswith(("300", "301")):
        return "gem", BOARD_LIMIT["gem"]
    import ash_market
    if ash_market.is_bj(c):
        return "bse", BOARD_LIMIT["bse"]
    return "main", BOARD_LIMIT["main"]


def _round_px(p, board):
    """A 股价格最小变动 0.01。"""
    return round(float(p) + 1e-9, 2)


# long_rr / max_entry_for_rr / long_grade 已由上方 rr_core re-export 提供，
# 不再重复定义（重复定义 = 同一公式两份实现，正是本次要修的病根）。


def price_grade(price, target, stop):
    """一个价格只落一档。用价梯上已经四舍五入的价，避免 1.499 被判成不推荐。"""
    if price is None or target is None or stop is None or target <= stop:
        return None
    if price <= stop:
        return "放弃"
    for row in long_ladder(target, stop):
        if price <= row["entry"]:
            return row["grade"]
    return "不推荐"


def long_ladder(target, stop):
    """价梯。目标不高于止损时不出。"""
    if target is None or stop is None or target <= stop:
        return []
    rows = []
    for rr in RR_LADDER:
        rows.append({
            "rr": rr,
            "entry": round(max_entry_for_rr(rr, target, stop), 2),
            "grade": long_grade(rr),
        })
    return rows


# ---------------------------------------------------------------- 主体

def build(last, entry, stop, target=None, atr=None, board=None,
          code="", name="", shares=None, lot=100, r_mult=None,
          prev_close=None, upper_entry=None, market="CN", knife_edge=None,
          chase=None, up_plan=None):
    """生成开盘作战方案。

    last      基准日收盘价（挂单是隔夜预挂，故次日开盘的参照系）
    entry     挂单价（限价买单）
    stop      结构止损位（收盘破）
    target    目标位（用于重算实际 R，可空）
    atr       ATR14（可空，仅用于显示 ×ATR）
    board     'gem'/'star'/'main'/'bse'，空则按 code 判（仅 A 股有意义）
    market    'CN' / 'US' —— 美股无涨跌停、无集合竞价。做多出价梯，
              不套 A 股「差几个点就等回踩」。半夜不盯盘：正股可拿过觉，
              起来盘后确认止损；2 倍 ETF 睡前无论盈亏都平仓。
    upper_entry  buy 区上沿（在现价上方、不可预挂、只能盯盘），可空
    knife_edge   「贴线待突破」档（`plan["knife_edge"]`，旗面线 / 下降趋势线
                 已下移到收盘价附近）。有则插在 **⓪ 档**（成本最低），并写明
                  「开盘不低开 + 放量」两条同时成立才执行。
    chase      ★ 2026-09-27 新增 —— 「追价授权」dict，可空。字段：
                  {"limit": 追价上限, "stop": 追价档止损, "shares": 追价档股数,
                   "src": 授权来源说明}
               来历：锚点迁移规则（老罗 2026-09-27 裁定）—— 旗形整理结束、
               突破完成之后，原旗形不再适用，突破之上形成**新结构**，锚迁移
               到新结构上沿（rule123 的 `buy_zone.through_gate`）。此时
               「开盘价落在挂单价上方」不再一律「不追、干等回踩」，
               而是「**新结构顶以内按授权仓位追**，越过才算追高」。
               不传 ⇒ 行为与改动前完全一致（上界 = 前收盘 +2%，②③ 档不追），
               故其余 45 张无 next_day_chase 的票不受影响。
    """
    is_cn = str(market or "CN").upper().startswith("CN")
    if board is None:
        board, lim = board_of(code)
    else:
        lim = BOARD_LIMIT.get(board, 0.10)
    last = float(last)
    entry = float(entry)
    stop = float(entry if stop is None else stop)
    base = float(prev_close if prev_close else last)
    if is_cn:
        up_limit = round(base * (1 + lim), 2)
        dn_limit = round(base * (1 - lim), 2)
    else:                       # 美股无涨跌停 ⇒ 只给一个「异常跳空」参照线
        up_limit = round(base * 1.08, 2)
        dn_limit = round(base * 0.92, 2)
        lim = None
    if atr:
        atr = float(atr)
    if target:
        target = float(target)
        if target > entry and entry > stop:
            r_mult = (target - entry) / (entry - stop)

    def px(p):
        return _round_px(p, board)

    ladder = []
    directions = []
    if not is_cn:
        bands, ladder, directions = _us_bands(entry, stop, target, shares)
        hi_gap = None
        lo_ok = None
    else:
        bands = []
        hi_gap = None
        lo_ok = None

    # ── ⓪「贴线待突破」：旗面线 / 下降趋势线已下移到收盘价附近 —— **成本最低的一档**。
    #   老罗 2026-09-26：「如果形成牛旗，**不在旗形上沿买入，而是在平台顶买入**的话，
    #   虽然都能说得通，但**没有了成本优势，盈亏比变得差很多**」——实测两组：
    #     · ILMN 2026-09-15 上沿 208.95 vs 平台突破 231.81 ⇒ **便宜 9.9%**
    #       （到 09-24 高 277.95：+33.0% vs +19.9%）
    #     · 赛分科技 2026-09-11 过线单 27.92 vs 平台突破 32.10 ⇒ **便宜 13.1%**
    #       （到 09-23 高 34.79：+24.6% vs +8.4%）
    #   范围条件：`knife_edge["level"] ≤ entry`（比原挂单更低才有资格叫「成本优势」；
    #   人工在 notes 里把挂单价改到更低时会自动让位，不打架）。
    #   ⚠ 它同时是**条件档**：廉价过线整体负期望（实测 n=213：5 日中位 −1.81%、
    #   胜率 43.8%），必须「开盘不低开 **且** 放量」两条同时成立（规则见
    #   `rule123.flag_knife_edge` docstring 的四组实测表）⇒ 成立才算买点，缩量作废。
    ke = None
    if isinstance(knife_edge, dict) and knife_edge.get("level"):
        _klv = float(knife_edge["level"])
        if _klv <= entry:
            _krv = float(knife_edge.get("rvol_min") or 1.5)
            _khd = knife_edge.get("hard_stop")
            _lab = knife_edge.get("label") or "牛旗面线"
            ke = {"level": _klv, "rvol_min": _krv, "hard_stop": _khd,
                  "label": _lab,
                  "gap_atr": knife_edge.get("gap_atr"),
                  "line_from": knife_edge.get("line_from")}
            _cost = ""
            if entry > _klv:
                _cost = ("；比原挂单 %.2f <b>低 %.1f%%</b>"
                         % (entry, (entry - _klv) / entry * 100))
            bands.insert(0, {
                "key": "knife_edge",
                "title": "⓪ 贴线待突破（上沿买 · 成本最低档）",
                # 上界取涨停价（美股取 1.08× 异常跳空参照线）—— 否则「一字/涨停
                # 开盘」会同时命中本档与 ①：那种情况量必然缩，本档「放量」条件
                # 不成立，写清区间可免读者误判。
                "cond": "%.2f ≤ O ＜ %.2f 且 量 ≥ <b>%.1f×</b>近5日均量" % (
                    _klv, up_limit, _krv),
                "act": (
                    "<b>这是成本最低的一档</b>：%s 已下移到收盘价附近 "
                    "（线值 <b>%.2f</b>、今收 %.2f、相距 %s×ATR）⇒ 次日"
                    "<b>不低开即算「过线」= 过牛旗</b>%s。"
                    "⚠ 廉价过线整体负期望 ⇒ <b>必须量能确认</b>："
                    "上面两条<b>同时</b>成立才买；<b>缩量 = 本档不成立、不追</b>，"
                    "回到下面各档按原计划做。"
                    "★ 在上沿买而不是等平台突破买 —— 那才是成本优势所在。"
                    % (_lab, _klv, last,
                       ("%+.2f" % knife_edge["gap_atr"]) if knife_edge.get("gap_atr") is not None else "0.00",
                       _cost)),
                "pos": (("%d 股" % shares) if shares else "计划仓位") + "（放量确认后为<b>第一优先</b>）",
                "stop": ("收盘破 <b>%s</b>（线下 1×ATR）" % _khd) if _khd else "—",
                "tone": "on",
            })

    # ── ① 一字 / 涨停开盘：买不到（硬约束）。美股不走这六档。
    if is_cn:
        b1 = {
            "key": "limit_up",
            "title": "① 涨停 / 一字开盘",
            "cond": "O ≥ %.2f（+%.0f%%）" % (up_limit, lim * 100),
            "act": ("<b>不成交、当日放弃</b>。涨停板排队属另一套玩法，不在本计划内。"
                    "挂单留着无意义，撤。"),
        }
        b1.update({"pos": "0 股", "stop": "—", "tone": "off"})
        bands.append(b1)

    # ── ★ 向上突破档（2026-10-10 老罗 3：向上档原在表外单独一段，内容分散）──
    #   「跌破/突破平台就是空/多」是趋势派主触发，必须和回踩档**并列在同一张表**里，
    #   而不是做成表底的一段补充说明 —— 分开写的结果就是读者只看回踩、永远踏空。
    #   判据：开盘价已站上突破触发价 ⇒ 突破成立 ⇒ 按向上突破单执行（盯盘手动）。
    #   ⚠ 区间与②重叠时②让位（突破位以内不算「追高」，那是有授权的突破买点）。
    _trg = None
    if is_cn and isinstance(up_plan, dict) and up_plan.get("trigger"):
        try:
            _trg = float(up_plan["trigger"])
        except (TypeError, ValueError):
            _trg = None
    if _trg and _trg < up_limit:
        _ustop = up_plan.get("stop")
        _urisk = up_plan.get("risk")
        _uat = up_plan.get("dist_atr")
        bands.append({
            "key": "breakout_up",
            "title": "★ 向上突破档（开盘已站上突破位 %.2f）" % _trg,
            "cond": "%.2f ≤ O ＜ %.2f" % (_trg, up_limit),
            "act": ("<b>按向上突破单执行</b>：突破 <b>%.2f</b> 成立 ⇒ 手动买入（A 股无原生 "
                    "buy-stop，<b>只能盯盘</b>或券商条件单）。硬止损 <b>%s</b>"
                    "（跌回突破位下方 = 假突破离场）｜ 每股风险 %s（%s×ATR）。<br>"
                    "突破后按<b>移动止损</b>管理、不设固定目标；与回踩单<b>互斥</b>，"
                    "先到先做、不两档都成交。"
                    % (_trg,
                       ("%.2f" % _ustop) if _ustop else "—",
                       ("%.2f" % _urisk) if _urisk is not None else "—",
                       ("%.2f" % _uat) if _uat is not None else "—")),
            "pos": ("%d 股" % shares) if shares else "计划仓位",
            "stop": ("收盘破 <b>%.2f</b>" % _ustop) if _ustop else "跌回突破位下方离场",
            "tone": "on",
        })

    # ── ②③ 档的上界：默认「前收盘 +2%」；有追价授权时改用授权上限 ──
    #    （锚点迁移 ⇒ 新结构顶以内可追，越过才算追高。见 build() docstring）
    _gap = None       # 美股分支保持 None（与改动前一致，hi_gap 不参与 _us_bands）
    if is_cn:
        _gap = px(last * (1 + GAP_UP_MAX))
    _ct = None      # chase_top：有授权则为 float，否则 None
    _cstop = None
    _csh = None
    _csrc = ""
    _rr_cap = None      # ★ 追价档的「赔率闸门」上限（R≥RR_QUALIFIED 的最高入场价）
    _ct0 = None         # 结构顶（锚点迁移原始授权价），与 rr_cap 取严后得 _ct
    if is_cn and isinstance(chase, dict):
        try:
            _l = float(chase.get("limit"))
        except (TypeError, ValueError):
            _l = None
        try:
            _cstop = float(chase.get("stop"))
        except (TypeError, ValueError):
            _cstop = None
        # ★ 2026-11-05（老罗拍板 A 方案）：授权上限**不再要求宽于默认 +2% 线**。
        #   买区内 R 不足的票，授权锚 = min(买区上沿, 前收×1.02)，本就在 +2% 线以内；
        #   旧守卫 `_l > _gap` 会把它整条丢掉 ⇒ ③ 档退回「0 股等回踩」= 死区
        #   （实测 20/23 有死区、中位 3.65%、最宽 8.60%）。
        #   现在：授权价 > 挂单价且未顶穿涨停 ⇒ 生效，hi_gap 收到授权价；授权价以上
        #   归 ② 档（那才是真的追高）。
        if _l and _l < up_limit and _l > entry:
            _ct0 = px(_l)
            # ── ★★ 第二道闸：赔率闸（2026-09-28 老罗「追 ≤5.89 太草率」定）──
            #   chase.limit（锚点迁移后的新结构顶）只回答「结构上能不能追」，
            #   **不回答「这个价追划不划算」**。实测吉鑫 601218：through_gate
            #   5.89 处 R 仅 0.15（买的是全天最贵的价），而 R≥1.5 的临界只有
            #   5.50 —— 两道闸必须**取严者**。
            #   公式 = max_entry_for_rr(RR_QUALIFIED, target, chase_stop)
            #        = (target + RR×stop) / (1 + RR)   ← 与 build() 价梯同一算法
            #   ⚠ 无 target 或 chase_stop（或 target ≤ stop）⇒ 不启用本闸，
            #     行为与改动前完全一致（不误伤既有 45 张 chase 票）。
            if target and _cstop and target > _cstop and _cstop > 0:
                _rr_cap = px(max_entry_for_rr(RR_QUALIFIED, target, _cstop))
                _ct = min(_ct0, _rr_cap)
                if _ct <= entry:
                    # 门槛比挂单价还低 ⇒ 追价档根本没有可执行空间，授权作废
                    # （此时回退默认 +2% 线；吉鑫这类「门槛 5.52 > 挂单 5.30」
                    #   不属此列，保留压低后的门槛）
                    _ct = None
                    _csrc = ("R≥%.1f 门槛 %.2f ≤ 挂单价 %.2f ⇒ 追价档不成立"
                             % (RR_QUALIFIED, _rr_cap, entry))
                elif _ct < _ct0:
                    # ⚠ 即使门槛比默认 +2% 线（_gap）更严，也**取严者**，
                    #   绝不回退到更宽的默认线 —— 否则会在 R<1.5 的区间放行。
                    _csrc = ("%s · <b>R≥%.1f 门槛 %.2f（两闸取严，结构顶 %.2f 被压低%s）</b>"
                             % (str(chase.get("src") or ""), RR_QUALIFIED, _ct, _ct0,
                                "，且严于默认线 %.2f" % _gap if _ct < _gap else ""))
                else:
                    _csrc = str(chase.get("src") or "")
            else:
                _ct = _ct0
                _csrc = str(chase.get("src") or "")
            try:
                _csh = int(chase.get("shares")) if chase.get("shares") else None
            except (TypeError, ValueError):
                _csh = None
        del _l
    hi_gap = _ct if _ct else _gap

    if is_cn:
        # 上界：有向上突破档时收到突破位为止 —— 突破位以内归★向上突破档，
        # 本档只管「高开但还没到突破位」的情形，两档区间不重叠。
        _hi_bound = up_limit
        if _trg and hi_gap < _trg < up_limit:
            _hi_bound = _trg
        bands.append({
        "key": "gap_up",
        "title": ("② 跳空高开（越过追价上限 %.2f）" % hi_gap) if _ct
                 else ("② 跳空高开（> +%.0f%%）" % (GAP_UP_MAX * 100)),
        "cond": "%.2f ＜ O ＜ %.2f" % (hi_gap, _hi_bound),
        "act": ("<b>不追</b>。%.2f 是%s —— 越过%s = 追高，"
                "赔率被开票价吃掉。<b>本笔踏空、成本 = 0</b>：不追、不补、不上移。"
                "⚑ 未成交<b>不上移</b>挂单价（铁律：不下移，也不上移）。"
                "若当日回踩到 ≤ %.2f ⇒ 按原单成交，仍照正常执行。"
                % (hi_gap,
                   ("<b>追价授权上限</b>（新结构顶%s）" % ("，来源：%s" % _csrc if _csrc else ""))
                   if _ct else "<b>不追高闸门</b>（前收盘 +%.0f%%）" % (GAP_UP_MAX * 100),
                   "上限" if _ct else "闸门",
                   entry)),
        "pos": "0 股",
        "stop": "—",
        "tone": "off",
    })

    # ── ③ 小高开 / 平开（高于挂单价）：默认不成交等回踩；有授权则改为追 ──
    if is_cn:
        if _ct:
            # ★ 两种授权来源文案分开（2026-11-05 A 方案）：
            #   · 锚点迁移（强突破次日不回踩）—— 原口径
            #   · 买区内 R 不足（rule123 新发）—— 本次新增，说的是「买区上沿太贵」
            _zone_auth = "买区内 R 不足" in str(_csrc)
            _ctx = (
                ("买区上沿的 <b>R 不足</b>（R≥%.1f 只能挂到更低价）⇒ 本档按<b>半仓追价授权</b>"
                 "执行、止损同步收紧；死等回踩实测多数等不到（同类 5 日回踩触及率约 66%%，"
                 "挂价被压低后更低）。" % RR_QUALIFIED)
                if _zone_auth else
                ("锚点迁移后 %.2f 以内属新结构、<b>不算追高</b>，死等回踩会系统性错过"
                 "万向德农式剧本（次日 +3.8%%）。" % hi_gap)
            )
            bands.append({
                "key": "flat_up",
                "title": "③ 小高开 / 平开（<b>含平开 %.2f</b> ⇒ 新结构顶以内）" % last,
                "cond": "%.2f ＜ O ≤ %.2f" % (entry, hi_gap),
                "act": ("<b>不等回踩 —— 按追价授权买入</b>（限价单挂 ≤ %.2f，"
                        "开盘价落在本档即以 O 成交）。<b>⚠ 这是定稿口径变更</b>："
                        "%s<br>"
                        "执行（一次性判定、与原回踩单<b>互斥</b>）：先看开盘价 —— "
                        "落在 %.2f 以下走 ④⑤ 档用原单 %d 股；落在本档则用授权 %d 股，"
                        "<b>当日不再依赖原回踩单</b>（避免同票双档成交）。<br>"
                        "止损收紧到 <b>%.2f</b>（追价档专用，≠ 原计划 %.2f）—— "
                        "追高的代价就是止损更近、<b>不允许再放宽</b>。<br>"
                        "⚠ 本档成交后<b>当日不能卖（T+1）</b>，且必须盯盘挂单（A 股无 buy-stop）。"
                        % (hi_gap, _ctx, entry,
                           int(shares) if shares else 0,
                           int(_csh) if _csh else 0,
                           _cstop if _cstop else stop, stop)),
                "pos": ("<b>%d 股</b>（授权仓位）" % _csh) if _csh
                       else "授权仓位（notes 未给 shares）",
                "stop": ("收盘破 <b>%.2f</b> ⇒ 次日开盘卖" % _cstop) if _cstop
                        else "收盘破 %.2f ⇒ 次日开盘卖" % stop,
                "tone": "on",
            })
        elif entry >= hi_gap:
            # ── 挂单价本身就在不追高闸门之上（如「突破确认后回踩接」类买点）：
            #    (entry, hi_gap] 是空区间，照抄会打印出「33.70 < O ≤ 33.57」
            #    这种下界>上界的假档位（洪都 600316 2026-09-28 实测）。
            #    本档显式标空，并说清这单只能盯盘手动、不存在「开盘更高也成交」。
            bands.append({
                "key": "flat_up",
                "title": ("③ 小高开 / 平开（<b>空档</b> —— 挂单价 %.2f 已在不追高闸门之上）"
                          % entry),
                "cond": "—（无价格可落：%.2f ≥ %.2f）" % (entry, hi_gap),
                "act": ("<b>本档不存在</b>：挂单价 %.2f 高于不追高闸门 %.2f（前收盘 +%.0f%%）"
                        " ⇒ 它是<b>突破确认后的回踩接单价</b>，不是低吸单，"
                        "A 股无 buy-stop ⇒ <b>只能盯盘手动挂</b>，不能隔夜预挂。<br>"
                        "开盘价 ≥ %.2f 一律<b>不追</b>（那已是 ② 档）；"
                        "只有盘中回踩到 ≤ %.2f 才成交。"
                        % (entry, hi_gap, GAP_UP_MAX * 100, entry, entry)),
                "pos": "0 股（等回踩）",
                "stop": "—",
                "tone": "wait",
            })
        else:
            bands.append({
                "key": "flat_up",
                "title": "③ 小高开 / 平开（在挂单价上方）",
                "cond": "%.2f ＜ O ≤ %.2f" % (entry, hi_gap),
                "act": ("<b>不成交</b>，保留挂单等回踩。开盘 %.0f 分钟内不动作；"
                        "若 10:00 前回踩到 ≤ %.2f ⇒ 按原单成交；若强势横盘不回踩 ⇒ 当日放弃。"
                        % (WATCH_MIN, entry)),
                "pos": "0 股（等回踩）",
                "stop": "—",
                "tone": "wait",
            })

    # ── ④ 刚好符合（开盘价落在挂单价附近）。仅 A 股。
# ── ④ ★ 刚好符合（最理想）
    if is_cn:
        # ★ 2026-10-07：notes 显式给 shares=0（结论=不做）时，④⑤ 两档不能还写
        #   「按计划成交 / N 股」—— 那会让报告第 1 节写「不做」、第 9 节写「买 N 股」。
        _no_trade = (shares == 0)
        lo_ok = px(entry * (1 - GAP_DN_VERIFY))
        bands.append({
        "key": "match",
        "title": "④ ★ 刚好符合（最理想）",
        "cond": "%.2f ≤ O ≤ %.2f" % (lo_ok, entry),
        "act": (("<b>本计划结论=不做，不成交</b>。价格正好落到观察位 %.2f 也不买 —— "
                 "买入的前置条件是「资金面翻正 + 放量承接」，不是「价格到了」。"
                 "详见上方执行方案的三条必要条件。" % entry)
                if _no_trade else
                ("<b>按计划成交</b>（限价单成交于 O 或 %.2f）。这是计划设计的那档："
                "回踩到位、未破结构。成交后<b>当日不能卖</b>，止损按次日执行（见下）。" % entry)),
        "pos": ("0 股（本计划不做）" if _no_trade
                else ("%d 股" % shares) if shares else "按计划仓位"),
        "stop": ("—" if _no_trade else "收盘破 %.2f ⇒ 次日开盘卖" % stop),
        "tone": "off" if _no_trade else "on",
    })

    # ── ⑤ 深低开但未破止损：成交，但必须验证性质。仅 A 股。
    if is_cn:
        bands.append({
            "key": "gap_dn",
            "title": "⑤ 低开（更深，但仍在止损位上方）",
            "cond": "%.2f ＜ O ＜ %.2f" % (stop, lo_ok),
            "act": ("<b>不买。</b>低开不是买入理由 —— 本计划结论=不做，"
                    "低开只说明前面判断的资金问题还没解决。"
                    if shares == 0 else
                    "<b>成交（以更低价）</b>，但必须分性质："
                    "<b>缩量低开</b>（竞价量明显小于前日均量）⇒ 情绪回落，接受；"
                    "<b>放量低开</b> ⇒ 出逃嫌疑，等 %.0f 分钟看能否站回 %.2f，"
                    "站不回 ⇒ 次日开盘先减半。<b>不因便宜加仓</b>。" % (WATCH_MIN, entry)),
            "pos": ("0 股（本计划不做）" if shares == 0
                    else ("%d 股（不加仓）" % shares) if shares else "按计划仓位（不加仓）"),
            "stop": ("—" if shares == 0 else "收盘破 %.2f ⇒ 次日开盘卖" % stop),
            "tone": "off" if shares == 0 else "warn",
    })

    # ── ⑥ 低开破止损：不接飞刀（硬约束）。仅 A 股。
    if is_cn:
        bands.append({
            "key": "below_stop",
            "title": "⑥ 低开破止损（含跌停）",
            "cond": "O ≤ %.2f（跌停 %.2f）" % (stop, dn_limit),
            "act": ("<b>不接飞刀，开盘前撤单</b>。开盘已破 %.2f 而止损是「收盘破」口径 ⇒ "
                    "买入当天<b>既没有止损腿也卖不掉（T+1）</b> ⇒ 硬约束，禁买。"
                    "若当日收盘收复 %.2f 之上 ⇒ 次日<b>重跑引擎</b>重新评估，不自动恢复原单。" % (stop, stop)),
            "pos": "0 股",
            "stop": "—（结构已坏）",
            "tone": "off",
        })

    # 买区上沿（在现价上方、只能盯盘）单独提示。仅 A 股：美股看价梯，不看上沿在不在现价上方。
    upper_note = ""
    if is_cn and upper_entry and float(upper_entry) > last:
        upper_note = (
            "⚠ 买区上沿 %.2f 在现价上方 ⇒ <b>不可隔夜预挂</b>（A 股无 buy-stop），"
            "只能盯盘手动。本计划的挂单是下方的 %.2f，上沿不作挂单。" % (float(upper_entry), entry)
        )

    pb = {
        "code": str(code or ""),
        "name": str(name or ""),
        "board": board,
        "limit_pct": lim,
        "last": last,
        "entry": entry,
        "stop": stop,
        "target": target,
        "atr": atr,
        "r_mult": r_mult,
        "shares": shares,
        "lot": lot,
        "up_limit": up_limit,
        "dn_limit": dn_limit,
        "hi_gap": hi_gap,
        "lo_ok": lo_ok,
        # ★ 追价授权（锚点迁移后才有；无则 None，渲染层据此决定是否显示）
        "chase": ({"top": _ct, "stop": _cstop, "shares": _csh, "src": _csrc,
                   # ★ 赔率闸：R≥RR_QUALIFIED 的最高入场价；None=未启用
                   "rr_cap": _rr_cap,
                   # 结构顶（锚点迁移原始授权），用于报告显示「是否被赔率闸压低」
                   "struct_top": (_ct0 if _ct else None)}
                  if _ct else None),
        "chase_default_gap": _gap if is_cn else None,
        "risk_per_share": round(entry - stop, 2),
        "risk_atr": (round((entry - stop) / atr, 2) if atr else None),
        "upper_entry": (float(upper_entry) if upper_entry else None),
        "upper_note": upper_note,
        "bands": bands,
        "knife_edge": ke,                                  # ⓪ 档（无则 None）
        "ladder": ladder,
        "directions": directions,
        "entry_grade": long_grade(r_mult) if not is_cn else None,
        "auction": _auction_rules(stop, lot, is_cn),
        "checkpoints": _checkpoints(entry, stop, is_cn, ladder),
        "note": NOTE_HEAD if is_cn else US_NOTE_HEAD,
        "t1_note": T1_NOTE if is_cn else US_NOTE,
        "market": "CN" if is_cn else "US",
        "execution_rule": None,
        "sizing_rule": "fixed_risk_div_stop_width",
    }
    try:
        from gates.us_fixed_risk import ashare_close_stop_rule, us_15m_reclaim_rule
        pb["execution_rule"] = (ashare_close_stop_rule() if is_cn
                                else us_15m_reclaim_rule())
    except Exception:
        pb["execution_rule"] = None
    return pb


def _us_bands(entry, stop, target, shares):
    """美股做多五档：不推荐 / 合格 / 推荐 / 强烈推荐 / 放弃。A 股不走这里。"""
    ladder = long_ladder(target, stop)
    pos = ("%d 股" % shares) if shares else "按计划仓位"
    hold = "正股拿过半夜；起来盘后确认是否打到 %.2f，再处理" % stop
    if not ladder:
        bands = [{
            "key": "no_ladder",
            "title": "价梯不出（缺目标）",
            "cond": "目标未给定或目标 ≤ 止损",
            "act": "没有目标就没有合格线。先补目标再下单。",
            "pos": "0 股",
            "stop": hold,
            "tone": "wait",
        }]
        directions = [
            "目标缺失，不写涨到哪里只看、杀回哪里再买。",
            "正股可以拿着睡觉。起来后在盘后确认是否打到 %.2f，再处理。" % stop,
            "2 倍 ETF 睡觉之前无论盈亏都平仓。",
        ]
        return bands, [], directions
    by_rr = {}
    for row in ladder:
        by_rr[row["rr"]] = row["entry"]
    ok_px = by_rr[RR_QUALIFIED]
    rec_px = by_rr[RR_RECOMMEND]
    strong_px = by_rr[RR_STRONG]
    where = _plan_where(entry, stop, strong_px, rec_px, ok_px)
    bands = [
        {
            "key": "not_recommended",
            "title": "① 不推荐",
            "cond": "价格 &gt; %.2f" % ok_px,
            "act": "<b>不买</b>。R 低于 1.5。%s" % _on_band(where, "不推荐"),
            "pos": "0 股",
            "stop": "—",
            "tone": "off",
        },
        {
            "key": "qualified",
            "title": "② 合格",
            "cond": "%.2f &lt; 价格 ≤ %.2f" % (rec_px, ok_px),
            "act": "<b>买</b>。1.5 ≤ R &lt; 2。到价就做，不必死等更低一档。%s" % _on_band(where, "合格"),
            "pos": pos,
            "stop": hold,
            "tone": "on",
        },
        {
            "key": "recommend",
            "title": "③ 推荐",
            "cond": "%.2f &lt; 价格 ≤ %.2f" % (strong_px, rec_px),
            "act": "<b>买</b>。2 ≤ R &lt; 3。%s" % _on_band(where, "推荐"),
            "pos": pos,
            "stop": hold,
            "tone": "on",
        },
        {
            "key": "strong",
            "title": "④ 强烈推荐",
            "cond": "%.2f &lt; 价格 ≤ %.2f" % (stop, strong_px),
            "act": "<b>买</b>。R ≥ 3。%s" % _on_band(where, "强烈推荐"),
            "pos": pos,
            "stop": hold,
            "tone": "on",
        },
        {
            "key": "abandon",
            "title": "⑤ 放弃",
            "cond": "价格 ≤ %.2f" % stop,
            "act": ("<b>不新开</b>。已经拿着的正股不必半夜砍，起来后在盘后确认"
                    "是否打到 %.2f，再处理。" % stop),
            "pos": "0 股",
            "stop": hold,
            "tone": "off",
        },
    ]
    directions = [
        "高于 %.2f：不推荐，不买。" % ok_px,
        "高于 %.2f、不超过 %.2f：合格，买。" % (rec_px, ok_px),
        "高于 %.2f、不超过 %.2f：推荐，买。" % (strong_px, rec_px),
        "高于 %.2f、不超过 %.2f：强烈推荐，买。" % (stop, strong_px),
        "不超过 %.2f：放弃，不新开。" % stop,
    ]
    return bands, ladder, directions


def _on_band(where, name):
    if where == name:
        return "计划挂单在本档。"
    return ""


def _plan_where(entry, stop, strong_px, rec_px, ok_px):
    """计划挂单价落在哪一档。返回档名，套不进就空。"""
    if entry <= stop:
        return "放弃"
    if entry <= strong_px:
        return "强烈推荐"
    if entry <= rec_px:
        return "推荐"
    if entry <= ok_px:
        return "合格"
    return "不推荐"


US_NOTE = (
    "半夜不好盯盘。正股可以拿着睡觉，起来之后在盘后确认是否打到止损，再处理。"
    "2 倍 ETF 睡觉之前无论盈亏都平仓，不拿过半夜。"
    "⚠ 致富证券无原生止损单/条件单 ⇒ 保护只能靠收盘轨自查（晨起核对）或买价替代止损。"
    "日内硬止损按即时价执行（T+0 可当日了结），日线结构确认仍只认正规时段收盘；"
    "不套 A 股「收盘破才算结构止损」的 T+1 口径。"
    "盘前、盘后、夜盘到价可以交易，盈亏算数；流动性差只影响滑点。"
    "五档：R≥3 强烈推荐，2≤R&lt;3 推荐，1.5≤R&lt;2 合格，R&lt;1.5 不推荐，价格≤止损放弃。"
    "前三档买，后两档不买。"
)

US_NOTE_HEAD = (
    "本表回答美股价格落在价梯的哪一档。止损和目标固定，入场越高 R 越低。"
    "日内硬止损按即时价执行（T+0 可当日了结），日线结构确认仍只认正规时段收盘。"
)


def _auction_rules(stop, lot, is_cn=True):
    """集合竞价：买不买。A 股默认答案 = 不买，理由三条。"""
    if not is_cn:
        return {
            "verdict": "美股无集合竞价。盘前、盘后、夜盘都能下单",
            "reasons": [
                "① 半夜不好盯盘。正股拿着睡觉，起来后在盘后确认是否打到止损，再处理。",
                "② 2 倍 ETF 睡觉之前无论盈亏都平仓，不拿过半夜。",
                "③ 盘前、盘后、夜盘流动性差只影响滑点。价格到了，盈亏都算数。",
            ],
            "rules": [
                "合格线以内用限价买，不必死等计划挂单价那一档。",
                "价格跌到 ≤ %.2f 不新开。已持有的正股等盘后确认再处理。" % stop,
                "日线结构（收盘站上、收盘破）只认正规时段收盘。",
            ],
        }
    return {
        "verdict": "默认<b>不在竞价买</b>",
        "reasons": [
            "① 竞价没有分时结构 —— 无法判断是冲高还是走弱，只能看到最后撮合出的一个价。",
            "② <b>A 股 T+1</b>：竞价买入当日不能卖出 ⇒ <b>当日止损腿不存在</b>。"
            "若开盘后直接走坏，只能眼睁睁到次日。",
            "③ 开盘价常是当日极值的一端 —— 用「一个价」换「一整天」，赔的是信息。",
        ],
        "rules": [
            "深交所集合竞价 9:15–9:25，其中 <b>9:15–9:20 可撤单、9:20–9:25 不可撤</b>"
            "（深证会〔2016〕138 号）—— 20 分后下的单撤不掉。",
            "挂单价在现价<b>下方</b> ⇒ 走<b>隔夜预挂限价</b>即可，根本不需要在竞价里抢；"
            "竞价结束后若开盘价已低于挂单价，限价单会自动以更低价成交。",
            "唯一例外：开盘价确定（9:25）后落在 <b>④刚好符合</b> 或 <b>⑤缩量低开</b> 档，"
            "才用限价单确认 —— 注意这是<b>竞价之后</b>下的单，不是竞价内下单。",
        ],
    }


def _checkpoints(entry, stop, is_cn=True, ladder=None):
    if not is_cn:
        ok_px = None
        for row in ladder or []:
            if row.get("rr") == RR_QUALIFIED:
                ok_px = row["entry"]
        buy = ("价格 ≤ %.2f（R≥1.5）可以买。" % ok_px) if ok_px else "合格线出来之前不买。"
        return [
            ("睡前", "正股可以拿着睡觉。2 倍 ETF 无论盈亏都平仓，不拿过半夜。"),
            ("起来·盘后", "确认正股是否打到止损 %.2f，打到就处理。" % stop),
            ("全时段", buy + "盘前、盘后、夜盘到价都算数。"),
            ("收盘", "日线结构只认正规时段收盘。收盘破 %.2f 才算结构止损。" % stop),
        ]
    return [
        ("09:15–09:20", "可撤单窗口。若要试探性挂单，只能在这段内（撤得掉）。"),
        ("09:20–09:25", "<b>不可撤</b>。此段下单必成交 ⇒ 本计划<b>不在此段操作</b>。"),
        ("09:25", "开盘价确定 ⇒ 对照上表选档，执行对应动作。"),
        ("09:30–09:45",
         "观察窗：<b>不做主动决策</b>（不追涨、不砍仓、不临时改价）—— 开盘 15 分钟波动最大、"
         "假信号最多，且盘中触及不算突破确认。<b>已预挂在下方的限价单照常被动成交</b>，"
         "成交即按计划执行（观察窗管的是手，不是单）。"
         "开盘落买区近昨收 ⇒ 检查点含先跑 <code>session_decide</code>（L003）。"),
        ("若一路不回头",
         "这 15 分钟没回踩就直线上去 ⇒ 本笔<b>踏空，踏空成本 = 0</b>；"
         "不要在这段追，改等 <b>14:57 尾盘单次判定</b>（收盘站上 + 放量才认）。"
         "追高的成本是套住 + 次日跳空，不是踏空。"),
        ("10:00", "第一次检验：是否跌破 %.2f / 是否站回 %.2f。" % (stop, entry)),
        ("11:00 / 13:30", "若已成交：看是否出现放量下破；未成交：回踩是否出现。"),
        ("14:30–14:57", "尾盘检验：收盘位 =(收−低)/(高−低)，&lt;0.2 属尾盘走弱（次日优先处理）。"),
        ("收盘", "止损按<b>收盘破</b> %.2f 执行 ⇒ 触发则次日 09:25 挂限价卖出，不博反抽。" % stop),
    ]


# ---------------------------------------------------------------- 输出

def format_md(pb):
    L = []
    L.append("── 开盘作战方案 ── %s %s（基准收盘 %.2f · 挂单 %.2f · 止损 %.2f%s）" % (
        pb["name"], pb["code"], pb["last"], pb["entry"], pb["stop"],
        " · R %.2f" % pb["r_mult"] if pb.get("r_mult") else ""))
    for b in pb["bands"]:
        tone = {"on": "[+]", "wait": "[~]", "warn": "[!]", "off": "[-]"}[b["tone"]]
        L.append(" %s %s  %s" % (tone, b["title"], b["cond"]))
        L.append("     动作：%s" % _strip(b["act"]))
        L.append("     仓位：%s ｜ 止损：%s" % (b["pos"], _strip(b["stop"])))
    a = pb["auction"]
    L.append(" 集合竞价：%s" % _strip(a["verdict"]))
    for r in a["reasons"]:
        L.append("     · %s" % _strip(r))
    for r in a["rules"]:
        L.append("     · %s" % _strip(r))
    L.append(" 时点：")
    for t, d in pb["checkpoints"]:
        L.append("     %-12s %s" % (t, _strip(d)))
    if pb.get("ladder"):
        L.append(" 价梯（入场 ≤ 该价才达到对应 R）：")
        for row in pb["ladder"]:
            mark = " ← 门槛" if row["rr"] == RR_QUALIFIED else ""
            L.append("     R≥%.1f  ≤ %.2f  %s%s" % (
                row["rr"], row["entry"], row["grade"], mark))
    for line in pb.get("directions") or []:
        L.append("     · %s" % line)
    if pb.get("upper_note"):
        L.append(" " + _strip(pb["upper_note"]))
    L.append(" " + _strip(pb["note"]))
    return "\n".join(L)


def format_html(pb):
    """报告插槽 OPEN_PLAYBOOK。"""
    tone_cls = {"on": "b-ok", "wait": "b-wait", "warn": "b-warn", "off": "b-bad"}
    h = []
    h.append("<div class='card'>")
    h.append("<h3>开盘作战方案（次日开盘价 → 动作）</h3>")
    if pb.get("limit_pct"):
        limit_txt = (" ｜ 板限 ±%.0f%%（涨停 %.2f / 跌停 %.2f）"
                     % (pb["limit_pct"] * 100, pb["up_limit"], pb["dn_limit"]))
    else:
        limit_txt = " ｜ 无涨跌停（异常跳空参照 %.2f / %.2f）" % (
            pb["up_limit"], pb["dn_limit"])
    h.append("<p class='note'>基准收盘 <b>%.2f</b> ｜ 挂单 <b>%.2f</b> ｜ 止损 <b>%.2f</b>"
                 " ｜ 每股风险 %.2f%s%s</p>" % (
                 pb["last"], pb["entry"], pb["stop"], pb["risk_per_share"],
                 "（%.2f×ATR）" % pb["risk_atr"] if pb.get("risk_atr") else "",
                 limit_txt))
    ch = pb.get("chase")
    if ch:
        h.append("<p class='note'>★ <b>追价授权已生效（锚点迁移）</b>：追价上限由默认"
                 " %.2f（前收盘 +2%%）上移到 <b>%.2f</b>（新结构顶%s）"
                 " ⇒ <b>②③ 档已据此重写</b>：上限以内<b>按授权 %s 追</b>（不等回踩），"
                 "越过才踏空。</p>" % (
                     pb.get("chase_default_gap") or 0, ch["top"],
                     "，来源：%s" % ch["src"] if ch.get("src") else "",
                     ("%d 股" % ch["shares"]) if ch.get("shares") else "仓位"))
    h.append("<table class='tbl'><thead><tr>"
             "<th style='width:19%%'>情形</th><th style='width:15%%'>开盘价区间</th>"
             "<th>动作</th><th style='width:11%%'>仓位</th><th style='width:16%%'>止损执行</th>"
             "</tr></thead><tbody>")
    for b in pb["bands"]:
        cls = tone_cls[b["tone"]]
        h.append("<tr class='%s'><td><b>%s</b></td><td>%s</td><td>%s</td>"
                 "<td>%s</td><td>%s</td></tr>" % (
                     cls, b["title"], b["cond"], b["act"], b["pos"], b["stop"]))
    h.append("</tbody></table>")

    if pb.get("ladder"):
        h.append("<h4 style='margin-top:14px'>做多价梯（止损、目标固定，入场越高 R 越低）</h4>")
        h.append("<table class='tbl'><thead><tr>"
                 "<th>R</th><th>入场价 ≤</th><th>档</th></tr></thead><tbody>")
        for row in pb["ladder"]:
            mark = " ← 门槛" if row["rr"] == RR_QUALIFIED else ""
            h.append("<tr><td>R≥%.1f</td><td><b>%.2f</b></td><td>%s%s</td></tr>" % (
                row["rr"], row["entry"], row["grade"], mark))
        h.append("</tbody></table>")
    if pb.get("directions"):
        h.append("<ul class='li'>")
        for line in pb["directions"]:
            h.append("<li>%s</li>" % line)
        h.append("</ul>")

    a = pb["auction"]
    head = "集合竞价：买不买？" if pb.get("market") != "US" else "时段与持仓"
    h.append("<h4 style='margin-top:14px'>%s</h4>" % head)
    # ★ 2026-10-10（老罗 3）：三条理由 + 三条规则原本各占一个 ul，六行横在表里。
    #   答案本身只有一句话（默认不在竞价买），依据属于「想知道再看」⇒ 收进 hover
    #   气泡，正文只留徽标，不再占位。
    _tip = " &#10; ".join(_strip(x) for x in (list(a["reasons"]) + list(a["rules"])))
    _tip = (_tip.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&quot;").replace("'", "&#39;"))
    h.append("<p><span class='badge b-bad' style='cursor:help' title='%s'>%s ⓘ</span>"
             "<span class='note' style='margin-left:6px'>（悬停看依据）</span></p>"
             % (_tip, a["verdict"]))

    h.append("<h4 style='margin-top:14px'>时点清单</h4>")
    h.append("<table class='tbl'><thead><tr><th style='width:16%'>时点</th><th>做什么</th>"
             "</tr></thead><tbody>")
    for t, d in pb["checkpoints"]:
        h.append("<tr><td><b>%s</b></td><td>%s</td></tr>" % (t, d))
    h.append("</tbody></table>")

    if pb.get("upper_note"):
        h.append("<p class='note'>%s</p>" % pb["upper_note"])
    h.append("<p class='note'>%s</p>" % pb["t1_note"])
    # ★ 2026-10-10：向上突破分支已并入主表（★向上突破档），此处不再重复渲染 ——
    #   同一内容出现两处 = 分散，老罗明确反对。
    h.append("<p class='note'>%s</p>" % pb["note"])
    h.append("</div>")
    return "".join(h)


def section_lines(pb, title="【开盘作战方案】—— 开盘价落在哪，就照哪一行做"):
    L = [title]
    for b in pb["bands"]:
        tone = {"on": "[+]", "wait": "[~]", "warn": "[!]", "off": "[-]"}[b["tone"]]
        L.append("  %s %s  %s ⇒ %s" % (tone, b["title"], b["cond"],
                                       _strip(b["pos"])))
    return L


def _strip(s):
    """去 HTML 粗体 + 反转义（供纯文本输出用）。"""
    return (s.replace("<b>", "").replace("</b>", "")
             .replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))


# ---------------------------------------------------------------- 从 analysis 取

def _up_plan(plan):
    """提取向上突破埋伏单（plan['pre_breakout']）用于开盘作战方案并列展示。

    与 §2 全档赔率枚举 / report_render「作战计划」统一口径：向上突破档必须并列给出。
    非突破型票 pre_breakout 为 None（如 wait / 已突破延伸），返回 None 即不渲染，
    不硬塞占位、避免静默降级。
    """
    pb = (plan or {}).get("pre_breakout")
    if not (isinstance(pb, dict) and pb.get("trigger")):
        return None
    return {
        "trigger": pb.get("trigger"),
        "level": pb.get("level"),
        "stop": pb.get("hard_stop"),
        "risk": pb.get("risk_per_share"),
        "dist_atr": pb.get("dist_atr"),
        "note": pb.get("note") or "",
    }


def from_analysis(a, n=None):
    """从 battle_analyze 的 analysis.json（+ notes）自动取档位生成方案。

    档位取 `odds_recommend`（即报告里那张「推荐档」），保证与报告一致。
    ⚑ 2026-09-27 老罗修复（本文件以 DEV 仓库为准，曾一度被同步覆盖、已据
      __pycache__ 里的 pyc 反汇编还原）：
      * `odds_recommend` 可能是 **list / 空 dict** —— 旧写法
        `a.get("odds_recommend") or a.get("odds_primary")` 对空 list 取假尚可，
        对**非空 list 取真却无 .get** ⇒ 直接崩。改为「必须是非空 dict 才认」。
      * T0（`plan.mode == "ma_reclaim_break"`）**没有赔率档** —— entry/stop 会
        全是 None，原逻辑直接 `return None` ⇒ 整份报告缺开盘作战方案。改为用
        触发价/硬止损兜底：entry ∈ {ma_reclaim.trigger, buy_zone.primary_hi}，
        stop ∈ {buy_zone.hard_stop, ma_reclaim.hard_stop}；target 兜
        struct.pivots_up[1]，再兜 entry + 6×ATR。
      * ★ 追价授权（锚点迁移规则，2026-09-27）：见下方 chase 块。
    """
    from gates.us_wyckoff import from_analysis as _us_wy_gate
    _wg = _us_wy_gate(a)
    if _wg is not None and not _wg["allow_new_long"]:
        return None  # never resurrect odds_primary/top, T0 or notes overrides
    n = n or {}
    plan = a.get("plan") or {}
    meta = a.get("meta") or {}
    if plan.get("execution_block"):
        return None
    # ★ 2026-11-19 修（伟测 688372）：引擎判「突破已延伸·不追」且没有推荐档时，
    #   **不许回落到 odds_primary** —— 那会把 80.64/77.97（0.39×ATR 薄止损、
    #   且买价已在硬止损 88.42 之下）拼成一份"看起来能用"的作战表，
    #   与「不追」结论直接打架，还会诱导用户在结构走坏后接飞刀。
    #   没有任何可执行挂单价 ⇒ 返回 None，由渲染层出一张「不出作战表」的说明卡。
    if ("延伸" in str(plan.get("verdict") or "")
            and plan.get("recommend") is False
            and not (isinstance(a.get("odds_recommend"), dict) and a.get("odds_recommend"))):
        return None
    # ⚑ 只看非空 dict —— list / 空 dict 一律回落到 odds_primary
    od = a.get("odds_recommend")
    if not (isinstance(od, dict) and od):
        # ⚑ odds_primary 也可能是 **list**（battle_analyze 按止损锚过滤后的列表），
        #   直接 `od.get()` 会 AttributeError → 整份报告的开盘方案块变成「生成失败」。
        #   （2026-10-10 同步后实测命中）⇒ list 一律取首个元素再当 dict 用。
        _op = a.get("odds_primary")
        if isinstance(_op, list):
            od = _op[0] if _op and isinstance(_op[0], dict) else {}
        else:
            od = _op if isinstance(_op, dict) else {}
    # ★ 回踩最优档（2026-10-01 修）：与 report_render 主推口径统一——优先 odds_top
    #   （回踩最优、赔率更高），回退 odds_recommend（现价可买）。避免报告主推 434.94
    #   现价档、notes 推荐 428.1 回踩档两套价打架，老罗要求口径统一。
    top = a.get("odds_top")
    top = top if (isinstance(top, dict) and top) else None
    ov = (n.get("open_playbook") or {}) if isinstance(n.get("open_playbook"), dict) else {}

    code = str(meta.get("code") or plan.get("sym") or "")
    last = ov.get("last") or meta.get("basis_close") or plan.get("last")

    # ★ 主推口径与 report_render.pick_rec 一致（2026-10-10）：odds_top 可能是
    #   「R 最高但止损距 <0.35×ATR / R 按远端墙虚算」的纸面档（301087 实测
    #   54.77 / R 33.77），直接拿它生成开盘方案会给一份买不到也站不住的计划。
    #   校验不过就回退 odds_recommend —— 与报告首屏同一个价，不许两套价打架。
    def _usable(r):
        if not (isinstance(r, dict) and r):
            return False
        if (r.get("risk_atr") or 0) < 0.35:
            return False
        if not str(r.get("r1_basis") or "t1").startswith("t1"):
            return False
        return True
    _pref = top if _usable(top) else (od if isinstance(od, dict) else {})
    entry = ov.get("entry") or _pref.get("entry") or od.get("entry")
    stop = ov.get("stop") or od.get("stop")
    z = plan.get("buy_zone") or {}
    t0 = plan.get("ma_reclaim") or {}
    _t0 = (plan.get("mode") == "ma_reclaim_break")
    # ── T0 无赔率档兜底：触发价 / 硬止损 ──
    if entry is None and _t0:
        entry = t0.get("trigger") or z.get("primary_hi")
    if stop is None and _t0:
        stop = z.get("hard_stop") or t0.get("hard_stop")
    target = ov.get("target")
    if target is None:
        tg = a.get("targets")
        if isinstance(tg, dict):
            target = tg.get("t1") or tg.get("target1") or tg.get("nearest")
        elif isinstance(tg, list) and tg:
            tr = tg[0]
            target = tr.get("price") if isinstance(tr, dict) else tr
    # ── T0 无目标档兜底：上方第二个枢轴；再兜「入场 + 6×ATR」──
    if target is None and _t0:
        st0 = a.get("struct") or {}
        atr = st0.get("atr14")
        piv = st0.get("pivots_up") or []
        if isinstance(piv, list) and len(piv) >= 2 and isinstance(piv[1], dict):
            target = piv[1].get("price") or piv[1].get("h")
        elif isinstance(piv, list) and len(piv) >= 2 and isinstance(piv[1], (int, float)):
            target = piv[1]
        if target is None and entry is not None and atr:
            target = round(float(entry) + 6.0 * float(atr), 2)
    # notes 显式 shares 优先，含 0（本计划不做）。key 缺失才回落。
    # 不能用 `or`：0 会被吃掉，报告变成「不做」却仍打印引擎股数。
    if "shares" in ov and ov.get("shares") is not None:
        try:
            shares = int(ov["shares"])
        except (TypeError, ValueError):
            shares = None
    else:
        shares = None
    if shares is None and _pref:
        shares = _pref.get("qty")
    if shares is None and _pref:
        # odds_top 无 qty：按风险预算重算 + 金额上限保护（与 report_render.build_exec 一致）
        _acct = meta.get("account") or 50000
        _rpct = meta.get("risk_pct") or 0.015
        _rk = _pref.get("risk") or od.get("risk")
        if _rk:
            shares = int(_acct * _rpct // _rk)
            if entry and shares * entry > _acct:
                shares = int(_acct // entry)
    if shares is None:
        shares = od.get("qty")
    if shares is not None:
        try:
            shares = int(shares)
        except (TypeError, ValueError):
            shares = None
    # 按最小申报单位取整（A 股 100/200 股，美股 1 股）。0 股保持 0，不取整成整手。
    _lot = meta.get("lot") or 1
    if shares and _lot > 1:
        shares = max(_lot, (int(shares) // _lot) * _lot)
    upper = ov.get("upper_entry") or od.get("buy_hi")
    if upper is None:
        ents = a.get("entries")
        if isinstance(ents, list):
            for e in ents:
                if isinstance(e, dict) and e.get("price") and last and e["price"] > last:
                    upper = e["price"]
                    break
    st = a.get("struct") or {}
    atr = st.get("atr14")

    # ★ 追价授权（锚点迁移规则，2026-09-27）：默认自动取引擎 rule123 算好的
    #   buy_zone.next_day_chase —— 目的正是消除「第 6 节说可追到 X、开盘六档却
    #   说 +2% 以上不追」的自相矛盾。notes 里给 open_playbook.chase 则覆盖。
    chase = None
    if isinstance(ov.get("chase"), dict):
        chase = ov["chase"]
    else:
        _z = plan.get("buy_zone") or {}
        _nc = _z.get("next_day_chase") or {}
        if _nc.get("limit"):
            # 授权股数：引擎给则用；没给则用「计划仓位 × size_ratio」推导
            # （rule123 的 next_day_chase.size_ratio 正是「半仓」等折算比例，
            #  如 601218 = 0.5 ⇒ 1000 股计划的 500 股，与 notes 口径自洽）
            _csh = _nc.get("shares")
            if _csh is None:
                try:
                    _r = float(_nc.get("size_ratio") or 1.0)
                except (TypeError, ValueError):
                    _r = 1.0
                try:
                    _csh = int(round(float(shares) * _r)) if shares else None
                except (TypeError, ValueError):
                    _csh = None
            chase = {"limit": _nc.get("limit"), "stop": _nc.get("stop"),
                     "shares": _csh,
                     "src": (("through_gate=%.2f" % _z["through_gate"])
                             if _z.get("through_gate") else "next_day_chase")}

    if last is None or entry is None or stop is None:
        return None
    # ★ 2026-09-26：「贴线待突破」档（老罗「在上沿买、不在平台顶买」）——
    #   直接取 plan 上已算好的那一档，作为 ⓪ 插入开盘作战方案。
    _ke = plan.get("knife_edge")
    # ★ 2026-10-10 改：向上突破**并入主表**作为「★向上突破档」，不再挂成表外分支
    #   （老罗 3：单独一段 = 内容分散，读者只看回踩档）。plan 里没有 pre_breakout 时
    #   _up_plan 返回 None ⇒ build 不生成该档，行为与旧版一致。
    _up = _up_plan(plan)
    pb = build(last=last, entry=entry, stop=stop, target=target, atr=atr,
               code=code, name=meta.get("name") or "", shares=shares,
               upper_entry=upper, market=meta.get("market") or "CN",
               knife_edge=_ke if isinstance(_ke, dict) else None,
               chase=chase, up_plan=_up)
    pb["up_plan"] = _up
    if str(meta.get("market") or "").upper() == "US":
        # Odds are not execution authorization; never rename the risk/hard leg
        # as a structural close stop, or recommend a cheaper broken-platform fill.
        sp = plan.get("stop_plan") or {}
        struct_stop = sp.get("struct") or z.get("struct_stop")
        hard_stop = sp.get("hard") or z.get("hard_stop")
        pb["struct_stop"], pb["hard_stop"] = struct_stop, hard_stop
        pb["is_execution_authorization"] = False
        pb["note"] += " 本表仅是条件赔率，不是硬闸放行；须重跑主引擎和盘中量价。"
        if struct_stop is not None:
            floor = max(float(stop), float(struct_stop))
            if float(entry) <= floor:
                return None
            pb["note"] += " 结构收盘止 %.2f；硬止 %s；赔率/仓位沿用风险止损 %.2f。" % (
                float(struct_stop), hard_stop, float(stop))
            # Intersect each mathematical RR band with the intact-structure region.
            caps = {r["rr"]: r["entry"] for r in pb["ladder"]}
            ranges = {"qualified": (caps.get(RR_RECOMMEND), caps.get(RR_QUALIFIED)),
                      "recommend": (caps.get(RR_STRONG), caps.get(RR_RECOMMEND)),
                      "strong": (floor, caps.get(RR_STRONG))}
            bands = []
            for band in pb["bands"]:
                key = band.get("key")
                if key in ranges:
                    lo, hi = ranges[key]
                    if lo is None or hi is None or hi <= floor:
                        continue
                    band["cond"] = "%.2f &lt; 价格 ≤ %.2f" % (max(float(lo), floor), hi)
                    band["act"] = ("<b>仅赔率合格，非买入授权</b>；须结构未破、反弹/承接确认与原风控通过。")
                elif key == "abandon":
                    band["cond"] = "价格 ≤ %.2f" % floor
                    band["act"] = "<b>不新开</b>；已到结构失效区，不因更低价/R更高而买入。"
                bands.append(band)
            pb["bands"] = bands
            pb["directions"] = ["所有赔率档仅在价格 > %.2f 且结构/量价与风控通过时有效；到价不等于买入授权。" % floor]
            pb["checkpoints"] = [
                ("结构", "正规时段收盘破 %.2f 是结构止损；新多不得在结构线下机械接单。" % float(struct_stop)),
                ("硬止", "硬止 %s 按即时价执行，不拖到起来再确认；不能把它当成结构收盘止。" % hard_stop),
                ("执行", "本表仅赔率条件；主引擎/威科夫必要条件与当前量价均须通过。")]
            hard_shown = hard_stop if hard_stop is not None else stop
            hard_txt = ("%.2f" % float(hard_shown)) if hard_shown is not None else "未给出"
            leg = ("结构止损只认正规时段收盘破 %.2f；硬止 %s 按即时价执行，不拖到起来再确认。"
                   % (float(struct_stop), hard_txt))
            split_keys = ("qualified", "recommend", "strong", "abandon", "no_ladder")
            for band in bands:
                shown = _strip(str(band.get("stop") or ""))
                if band.get("key") in split_keys or "半夜" in shown or "起来" in shown:
                    band["stop"] = leg
            pb["t1_note"] = (
                "结构止损 %.2f 只认正规时段收盘。硬止 %s 按即时价执行，不拖到起来再确认。"
                "2 倍 ETF 睡觉之前无论盈亏都平仓，这不推迟正股硬止。"
                "本表是条件赔率，不是买入授权。"
                % (float(struct_stop), hard_txt))
            pb["auction"]["reasons"] = [
                "① 硬止 %s 按即时价执行，不因半夜没盯盘改成起来再确认。" % hard_txt,
                "② 结构止损 %.2f 只认正规时段收盘，与硬止不是同一个价。" % float(struct_stop),
                "③ 2 倍 ETF 睡觉之前无论盈亏都平仓；这不改变正股硬止的执行时点。",
            ]
            pb["auction"]["rules"] = ["价格必须高于 %.2f；低于结构线不接。" % floor,
                                       "只显示条件赔率，不代表可挂/已触发；重跑主引擎与当前分时。"]
        pb.setdefault("directions", [])
        pb["directions"].extend([
            "回踩执行：等早盘回落到 9 EMA 下方再收回，15 分钟突破入场。",
            "止损钉在该 15 分钟 K 线低点；止损未触及不因指数噪声提前离场。",
            "结构仍在且信号再现允许再入场；大涨之后加仓放慢。",
        ])
    elif pb.get("market") == "CN":
        pb.setdefault("directions", [])
        pb["directions"].extend([
            "A 股只做回踩，不追突破，防量化多头陷阱。",
            "止损按收盘确认；T+1 当日买入当日无止损腿。",
            "结构仍在且信号再现允许再评估再入场。",
        ])
    return pb


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="开盘作战方案生成器")
    ap.add_argument("json", nargs="?", help="analysis.json")
    ap.add_argument("--notes", help="notes.json（含 open_playbook 档位覆盖）")
    ap.add_argument("--last", type=float)
    ap.add_argument("--entry", type=float)
    ap.add_argument("--stop", type=float)
    ap.add_argument("--target", type=float)
    ap.add_argument("--atr", type=float)
    ap.add_argument("--shares", type=int)
    ap.add_argument("--board", choices=sorted(BOARD_LIMIT.keys()))
    ap.add_argument("--market", default=None, help="CN / US，默认取 analysis.json")
    ap.add_argument("--md", action="store_true", help="输出 markdown 文本（默认 HTML）")
    ap.add_argument("--json-out", action="store_true")
    args = ap.parse_args(argv)

    if args.json:
        with open(args.json, encoding="utf-8") as f:
            a = json.load(f)
        _n = {}
        if args.notes:
            with open(args.notes, encoding="utf-8") as f:
                _n = json.load(f)
        pb = from_analysis(a, _n)
        if pb is None:
            print("!! analysis.json 缺 last/entry/stop，请用 --last/--entry/--stop 显式给")
            return 2
        if args.entry:
            pb = build(last=pb["last"], entry=args.entry, stop=args.stop or pb["stop"],
                       target=args.target or pb["target"], atr=pb["atr"],
                       board=pb["board"], code=pb["code"], name=pb["name"],
                       shares=args.shares or pb["shares"],
                       market=args.market or pb.get("market") or "CN")
    else:
        if None in (args.last, args.entry, args.stop):
            print("!! 需 --last --entry --stop")
            return 2
        pb = build(last=args.last, entry=args.entry, stop=args.stop,
                   target=args.target, atr=args.atr, board=args.board,
                   shares=args.shares, market=args.market or "CN")

    if args.json_out:
        print(json.dumps(pb, ensure_ascii=False, indent=1))
    elif args.md:
        print(format_md(pb))
    else:
        print(format_html(pb))
    return 0


if __name__ == "__main__":
    sys.exit(main())
