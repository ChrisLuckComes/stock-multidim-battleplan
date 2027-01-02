#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""session_decide.py — 盘中临时决策：对照昨晚计划，看分时有没有派发，算现价盈亏比。

用法
----
    python gates/session_decide.py 601218 --entry 5.30 --stop 5.00 --target 5.99 --cap 5.52
    python gates/session_decide.py 601218 --plan out_cn/analysis_601218.json [--notes notes.json]
    python gates/session_decide.py 601218 --entry 5.30 --stop 5.00 --target 5.99 --asof 13:30
    python gates/session_decide.py 601218                # 纯代码自动计划（对齐美股，无需 --plan/--entry）

不打板。回答四件事：至今有没有派发迹象、能不能买、推荐限价、仓位。
止损和目标沿用计划，不改。未收盘不下全天派发结论；至今偏派发就先不买。

相对昨收 0%%～2%% 是常见可买窗口（吉鑫 601218 2026-09-28 一天里多次出现）。
现价落在挂单价～买入上限之间、且 R≥1.5、分时不是偏派发 ⇒ 能买。
★ 追高定义（2026-10-13 纠偏）：禁追高 = 不买在「价格远离分时均线(VWAP)」，不是「不买在涨」。
  涨 2%%~3%% 或涨停初期贴着均线都不算高；只禁「被拉到高于均线过多（情绪高点接盘）」。
"""

from __future__ import print_function

import argparse
import datetime
import json
import os
import sys

_HERE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from account_config import cfg as account_cfg
from gates.tape_review import load_day_fast, summarize, conclude
from open_playbook import GAP_UP_MAX, RR_QUALIFIED, long_rr, max_entry_for_rr
from probe_intraday import ash_lots, ash_risk_warning, first_lot_of
import ash_market  # noqa: E402  A 股代码→市场/涨跌幅判定唯一真源（920=北交所 30%）

import time


def round_px(p):
    return round(float(p) + 1e-9, 2)


# ─────────────────────── 自动计划（纯代码，对齐美股 us_session_decide） ───────────────────────
AUTO_LOW_N = 25      # 自动计划：止损取近 N 分最低点
AUTO_HIGH_N = 40     # 自动计划：目标取近 N 分最高点（仅美股用；A 股目标=日线结构阻力）
# ★ A 股自动计划最小止损距（老罗 2026-11-06 定）。
#   病根：A 股 T+1 —— 今天买、今天卖不掉，止损腿只能明天开盘执行。
#   用 0.25×ATR（levels.NOISE_ATR，日内噪声带）当最小止损距 ⇒ 止损被抬到 1.0%~1.4%
#   ⇒ 目标却按涨停价（+8%）算 ⇒ R 虚高到 6~8，属纸面赔率：
#     600316 ATR14=1.97（5.5%）→ 止损 1.27%；002315 ATR14=1.24 → 止损 1.02%，
#     隔夜一个常规跳空就穿透，这个 R 不可执行。
#   口径：隔夜止损必须覆盖「一个典型日波动」，即 ≥1×ATR。
#   ⚠ 只作用于自动计划（auto_plan_cn）；--plan / 显式 --stop 是人给的止损，
#     仍走 decide() 里的 0.25×ATR 下限（那里只防「贴脸止损 ⇒ R 爆表」，不强改数值）。
T1_MIN_RISK_ATR = 1.0
# ★ A 股自动计划目标锚：日线结构阻力（老罗 2026-11-06 定）。
#   旧版 target = 涨停价（刻意设计，源自杭氧 002430「近高≈现价 ⇒ R 坍缩 ⇒ 误杀」），
#   但它把 R 变成了 ATR 的倒数：ATR 越大 ⇒ 止损越宽 ⇒ R 越低 ⇒ 波动大的强票被系统性
#   判弱、波动小的弱票被判强（2026-11-06 实测：洪都一路拉升 R1.47 判不买、
#   焦点冲高回落 R2.19 判能买，与强弱正好相反）。
#   改为：取日线前 10/20/60/120 日高里「高于现价且距离 ≥1×ATR」的最近一档。
#   · 距离下限 1×ATR：避免贴着阻力买导致 R 坍缩成 0.2 的假否决；
#   · 全部在前价之下（创 N 日新高）= 上方真空 ⇒ 退化为 现价 + 2×ATR。
AUTO_RESIST_DAYS = (10, 20, 60, 120)
AUTO_VACUUM_ATR = 2.0


def _cn_daily_bars(code, n=60):
    """A 股日 K 唯一取数入口（bars_source.ash_bars）；取不到返回 []。

    ★ 2026-11-11 防守修：ATR 与 ATR 延伸闸共用同一份日 K。延伸闸靠它在
    显式 --entry/--stop、无 --plan 自动计划两条路径兜底自算 —— 绝不允许
    atr_extension=None 静默绕过「涨幅过大禁开新多」。延迟导入避常路径开销。
    """
    try:
        import bars_source as BS
        prefix = "sh" if str(code)[0] in "69" else "sz"
        bars, _src, _notes = BS.ash_bars(prefix, code, n=n)
        return list(bars or [])
    except Exception:
        return []


def _cn_atr14(code, bars=None):
    """尽力取 A 股日 ATR14（bars_source.ash_bars → rule123.atr14）；
    取不到返回 None，由 auto_plan_cn 用分时区间兜底。延迟导入，避免常路径开销。

    bars: 可选，复用调用方已取的日 K，避免同一票盘中重复请求（延伸闸同用一份）。
    """
    try:
        import rule123 as R                       # noqa: F401
        bb = bars if bars is not None else _cn_daily_bars(code)
        if bb and len(bb) >= 15:
            return float(R.atr14(bb))
    except Exception:
        pass
    return None


def _cn_resistance(code, cur, a, bars=None, session_date=None):
    """日线结构阻力（A 股自动计划目标锚，2026-11-06）。

    取前 AUTO_RESIST_DAYS 日（10/20/60/120）最高价中「高于现价且距离 ≥1×ATR」的
    最近一档作为 target：
      · 距离下限 1×ATR —— 贴着阻力买会让 R 坍缩成 0.2 的假否决，跳过一档取上一级；
      · 全部低于现价（创 120 日新高）⇒ 上方真空，退化为 现价 + AUTO_VACUUM_ATR×ATR。

    返回 (target, label)；取不到日线返回 (None, "")，由调用方退化到 ATR 倍数。
    """
    try:
        if bars is None:
            import bars_source as BS
            prefix = "sh" if str(code)[0] in "69" else "sz"
            bars, _src, _notes = BS.ash_bars(prefix, code, n=max(AUTO_RESIST_DAYS) + 10)
        if not bars or len(bars) < 15:
            return None, ""
        # 未给会话日时，末根按数据源惯例是当日未收盘，丢掉。
        # 给了会话日时，只丢掉日期等于这一会话的末根；已完成的昨日高点留下。
        prev = list(bars)
        if len(prev) > 15:
            last_d = str(prev[-1].get("d") or "")[:10]
            drop_last = session_date is None or last_d == str(session_date)[:10]
            if drop_last:
                prev = prev[:-1]
        # ★ 跨复权段截断（2026-11-11，敏芯 688286 实测）：bars_source 给的是**不复权**
        #   日线，除权日之前的高价与当前价不是同一基准。688286 于 2026-07-02 除权
        #   （收 133.33 → 85.77），不截断时「前120日高」取到除权前的 138.07，而同段
        #   前复权阻力只有 98.64 ⇒ target 虚高 40%、R 从 2.0 虚高到 8.98（纸面赔率）。
        #   从后往前找最近一次单日 >25% 跳变（A 股常规限幅 20%，跳变只可能来自
        #   除权/拆合股；北交所 30% 等例外误判的后果只是走真空分支，属保守侧），
        #   只保留跳变之后的同基准 bar；窗口不够则按既有逻辑自然落到「上方真空」。
        cut = 0
        for i in range(len(prev) - 1, 0, -1):
            c0, c1 = float(prev[i - 1]["c"]), float(prev[i]["c"])
            if c0 > 0 and (c1 / c0 > 1.25 or c1 / c0 < 0.80):
                cut = i
                break
        if cut:
            prev = prev[cut:]
        if len(prev) < 15:
            return None, ""
        highs = [float(b["h"]) for b in prev]
        floor = cur + T1_MIN_RISK_ATR * a
        cands = []
        for d in AUTO_RESIST_DAYS:
            if len(highs) >= d:
                h = max(highs[-d:])
                if h >= floor:
                    cands.append((h, "前%d日高" % d))
        if cands:
            best = min(cands, key=lambda x: x[0])
            return round_px(best[0]), best[1]
        return round_px(cur + AUTO_VACUUM_ATR * a), "创%d日新高·真空" % len(highs)
    except Exception:
        return None, ""


def auto_plan_cn(minutes, code, pre, atr=None, session_date=None):
    """无 --plan / 无 --entry 时的自动计划：entry=现价，stop=近 AUTO_LOW_N 分低点，
    target=**日线结构阻力**（前 10/20/60/120 日高中距现价 ≥1×ATR 的最近一档；
    创 120 日新高时退化为 现价 + 2×ATR）。
    语义 = 「若现在买，合理的止损/目标在哪」。买在高位→R<1.5→decide 如实答不买；
    买在回踩→R≥1.5→答能买。cap 留空交 decide 算。

    止损三条约束（依次）：
      ① 近 AUTO_LOW_N 分低点；low 贴住现价时退化 cur−1×ATR；
      ② 上限 3×ATR（防止损过宽）；
      ③ 下限 T1_MIN_RISK_ATR×ATR = 1×ATR（★ T+1：隔夜止损必须覆盖一个典型日波动，
         用 0.25×ATR 的日内噪声带会被隔夜跳空穿透 ⇒ R 虚高 6~8，不可执行）。

    target 为何不用涨停价（2026-11-06 老罗定）：涨停价把 R 变成 ATR 的倒数 ——
    ATR 越大止损越宽、R 越低 ⇒ 波动大的强票被判弱、波动小的弱票被判强，方向反了。
    日线结构阻力是真实空间，R 才可比。

    对齐美股 us_session_decide.auto_plan_us；差异：美股 target 用近 N 分高点，
    A 股用日线结构阻力；A 股买上限仍由 decide 按 R≥1.5 与 昨收+2% 自动算
    （不用 pre+2ATR），故 cap 返回 None。
    """
    if not minutes:
        raise RuntimeError("无分钟序列，无法自动计划")
    cur = float(minutes[-1]["c"])
    n = len(minutes)
    low_n = max(5, min(AUTO_LOW_N, n))
    high_n = max(10, min(AUTO_HIGH_N, n))
    low = min(float(m["l"]) for m in minutes[-low_n:])
    high = max(float(m["h"]) for m in minutes[-high_n:])
    if atr is None:                      # ★ 2026-11-11：复用 CLI 已取的 ATR，避免重复请求
        atr = _cn_atr14(code)
    a = atr if atr else max(0.01, (high - low) / 2.0)
    # ★ 2026-11-06：low 贴住现价时过去用 cur−1.5×ATR，与下面 1×ATR 下限不连续
    #   ⇒ 同一只票「近25分低点=现价」的那几分钟给 −6.2%，下一分钟给 −4.2%，
    #   结论在「不买 / 能买」之间来回翻转（002389 实测）。统一用 T1_MIN_RISK_ATR，
    #   保证 T+1 隔夜止损位稳定，不随窗口滚动跳变。
    stop = low if low < cur else cur - T1_MIN_RISK_ATR * a
    if cur - stop > 3.0 * a:          # 风险距过宽 → 收紧到 3×ATR（买在高位时自然触发）
        stop = cur - 3.0 * a
    # ★ T+1 最小止损距（2026-11-06）：A 股今天买明天才能卖，隔夜止损必须覆盖
    #   一个典型日波动 ⇒ 1×ATR。旧版用 NOISE_ATR=0.25×ATR（日内噪声带）⇒ 止损被
    #   抬到 1.0%~1.4%，而 target 是涨停（+8%）⇒ R 虚高 6~8，属纸面赔率。
    _min_risk = T1_MIN_RISK_ATR * a
    if cur - stop < _min_risk:
        stop = cur - _min_risk
    # ★ 2026-11-06 老罗定：target = **日线结构阻力**，不再用涨停价。
    #   旧注释的理由（杭氧：「近高≈现价 ⇒ R 坍缩 ⇒ 误杀」）只对「当日近高」成立，
    #   对「日线多日形成的前高」不成立；而涨停价把 R 变成 ATR 的倒数 ——
    #   ATR 越大 ⇒ 止损越宽 ⇒ R 越低 ⇒ 强票被判弱、弱票被判强（洪都 vs 焦点实测反向）。
    #   取不到日线时退化涨停价兜底，保证 target 不丢。
    if session_date:
        target, _tag = _cn_resistance(code, cur, a, session_date=session_date)
    else:
        target, _tag = _cn_resistance(code, cur, a)
    if target is None or target <= cur * 1.002:
        target = limit_up_price(pre, code)
        _tag = "涨停价·兜底"
    if target is None or target <= cur:
        target = cur + 2.5 * a
        _tag = "2.5×ATR·兜底"
    return {"entry": round_px(cur), "stop": round_px(stop),
            "target": round_px(target), "cap": None, "target_src": _tag}


# 相对昨收的常见回踩窗口（不是新买法，只作位置标注）
DIP_ZONE_LO = 0.0
DIP_ZONE_HI = 0.02
# 离涨停太近就不追（与 probe 同口径量级）
LIMIT_NEAR = 0.015
# ★ 追高定义（老罗 2026-10-13 纠偏）：禁追高 = 不买在「价格远离分时均线(VWAP)」，
#   不是「不买在涨的时候」。涨 2%~3% 或涨停初期贴着均线都不算高；
#   只有价格高于分时均线达此阈值（情绪高点接盘）才禁买。美股不启用此闸。
CHASE_DEV_PCT = 6.0
# ★ 买入上限容差带（浮动买区）：cap 上方允许的小幅浮动范围。
#   2026-10-12 老罗反馈：固定点 cap 导致天溯计量 301449 在 -4%(43.09) 被 42.42 硬拒，
#   而实际 R=2.35 是合法买点——差 0.45~0.67 元就放跑绝佳机会。
#   改为 cap 上方容差带内仍可买（按实际价重算 R，必须仍 ≥RR_QUALIFIED）。
#   含义：买区是「小的浮动范围」而非「固定点位」。可用 --cap-tol-pct 调整，也可由计划买区携带。
CAP_TOL_PCT = 0.02
# 计划目标距现价 ≤ 此倍数 × ATR，视为目标已贴脸、盈亏比失真，改问盘中通道。
NEAR_TARGET_ATR = 0.5
# ★ 全修③ 日内结构重算参数：
MIN_STRUCT_RISK_ATR = 0.25   # 迁移后止损距现价的最小 ATR 倍数（防毛刺扫损 / R 虚高）
STALE_TARGET_TOL = 0.005     # 目标已被现价贴脸（≤0.5%）⇒ 不硬凑 R
MIN_STRUCT_MINUTES = 30      # 启用日内结构重算所需的最少分时根数


def target_is_stale(price, target, atr):
    """目标已在现价或贴到 0.5×ATR 以内。没有目标不算失真，仍走原「补 target」拒绝。"""
    if target is None or price is None:
        return False
    if float(target) <= float(price) + 1e-9:
        return True
    if atr and float(atr) > 0:
        return (float(target) - float(price)) <= NEAR_TARGET_ATR * float(atr)
    return False


def board_limit_ratio(code, name=None):
    """涨跌幅上限。⚠ 统一走 ash_market（唯一真源）。

    2026-10-20 老罗纠错：旧代码只认 ``8``/``4`` 开头判 30%，**漏了 ``92``**
    ⇒ 北交所 920522 被当成主板 10% 算涨停价，把涨停/跌停价都判错。
    ★ 深度 review 二次修（2026-11-05）：ash_market 的 ST 5% 判据依赖 name，
      改前包装层不传 ⇒ ST 永远按 10%/20% 算。现全链透传 name。
    """
    return ash_market.board_limit_ratio(code, name or "")


def limit_up_price(pre, code, name=None):
    if pre is None:
        return None
    return round_px(pre * (1.0 + board_limit_ratio(code, name)))


def limit_down_price(pre, code, name=None):
    """跌停价。与 limit_up_price 对称。

    2026-10-09 老罗实证：大金重工 002487 昨收 48.61，当日 43.75 = 跌停板
    （−10.00%），引擎因只检涨停价、未检跌停 ⇒ 在跌停板上判「能买 · R 8.96」，
    属接飞刀。跌停板不可买：次日大概率继续低开且卖盘排队。
    """
    if pre is None:
        return None
    return round_px(pre * (1.0 - board_limit_ratio(code, name)))


def plan_from_files(analysis_path, notes_path=None):
    with open(analysis_path, encoding="utf-8") as f:
        a = json.load(f)
    n = {}
    if notes_path:
        with open(notes_path, encoding="utf-8") as f:
            n = json.load(f)
    ov = n.get("open_playbook") or {}
    rec = a.get("odds_recommend") or {}
    z = (a.get("plan") or {}).get("buy_zone") or {}
    entry = ov.get("entry") if ov.get("entry") is not None else rec.get("entry")
    stop = ov.get("stop") if ov.get("stop") is not None else rec.get("stop")
    if stop is None:
        stop = z.get("struct_stop") or z.get("hard_stop")
    target = ov.get("target")
    if target is None:
        t = a.get("targets") or {}
        target = t.get("t1") or t.get("wall_far") or t.get("ath")
    cap = ov.get("cap") or n.get("buy_cap")
    # ★ 全修②：把 rule123 的「次日追价授权」接进盘中决策。
    #   改前 plan_from_files 不读它 ⇒ 授权只写进报告、盘中一律按静态 cap 判「等回踩」，
    #   等于死字段（老罗踏空来源之一）。授权语义：现价 ≤ limit 可半仓执行，止损收紧到 stop。
    chase = None
    _zc = ((a.get("plan") or {}).get("buy_zone") or {}).get("next_day_chase")
    if isinstance(_zc, dict) and _zc.get("limit") is not None:
        # ★ 深度 review 二次修（2026-11-05）：删掉文件 mtime 兜底。
        #   复制/重写 analysis 会把 mtime 刷成今天 ⇒ 数天前的旧授权「续命」。
        #   缺 issued 一律由 chase_guard fail-closed 停用，请重跑计划。
        _issued = (_zc.get("issued") or (a.get("meta") or {}).get("date")
                   or a.get("as_of") or a.get("date"))
        chase = {"limit": float(_zc["limit"]),
                 "stop": _zc.get("stop"),
                 "size_ratio": float(_zc.get("size_ratio") or 0.5),
                 "src": _zc.get("src") or "次日追价授权",
                 "valid_for": _zc.get("valid_for") or "仅次日",
                 "issued": str(_issued)[:10] if _issued else None}
    plan = a.get("plan") or {}
    return {
        "code": (a.get("meta") or {}).get("code"),
        "name": (a.get("meta") or {}).get("name"),
        "blocked": plan.get("execution_block") or None,
        "entry": entry,
        "stop": stop,
        "target": target,
        "cap": cap,
        "shares": ov.get("shares") or rec.get("qty"),
        "chase": chase,
        "atr_extension": a.get("atr_extension"),
        "zone_hi": z.get("primary_hi"),
        "zone_lo": z.get("primary_lo"),
    }


from chase_guard import still_valid as chase_still_valid  # noqa: E402
# ↑ ★ 深度 review 二次修（2026-11-05）：时效闸抽到根模块 chase_guard，A 股 / 美股共用。
#  改前美股 plan_from_us 不读 issued、decide_us 不校验时效 ⇒ 同一张过期授权在美股
#  无限期生效。保留旧名 re-export，零破坏既有调用点与回归。


def truncate_day(day, asof):
    """把分时和资金截到 asof（含），用于回放某一分钟的决策。"""
    if not asof:
        return day
    t = asof.strip()
    if len(t) == 4 and t[1] == ":":
        t = "0" + t
    out = dict(day)
    minutes = [x for x in day["minutes"] if x["t"] <= t]
    if not minutes:
        raise ValueError("asof %s 之前没有分时" % asof)
    flows = [x for x in day["flows"] if x["t"] <= t]
    ticks = [x for x in day.get("ticks") or [] if x["t"][:5] <= t]
    bench = [x for x in day.get("bench_minutes") or [] if x["t"] <= t]
    out["minutes"] = minutes
    out["flows"] = flows
    out["ticks"] = ticks
    out["bench_minutes"] = bench
    out["session_done"] = False
    last = minutes[-1]
    q = dict(day.get("quote") or {})
    q["f46"] = minutes[0]["o"]
    if day.get("pre"):
        q["f170"] = (last["c"] / day["pre"] - 1.0) * 100.0
    out["quote"] = q
    out["date"] = "%s @%s" % (day["date"][:10], t)
    return out


def tape_so_far(day, summary):
    """盘中用的软读数。不下全天派发，只说至今偏哪边。"""
    flow = summary.get("flow") or {}
    main = flow.get("main")
    last = summary["last"]
    if last.get("avg") is None:
        return {"label": "读数不全", "ok": False, "text": "均价不全。"}
    above = last["c"] >= last["avg"]
    after = summary.get("after_share") or 0.0
    closed = bool(summary.get("session_done"))
    if main is None:
        if closed:
            return {"label": "读数不全", "ok": False, "text": "资金不全。"}
        return {
            "label": "资金未到",
            "ok": True,
            "text": "开盘初期资金流还没到，只按价格与计划判。",
        }
    if closed:
        c = conclude(day, summary)
        ok = c["label"] != "派发" and c["buy"] != "不买"
        return {"label": c["label"], "ok": ok, "text": c["text"]}
    if (not above) and after >= 0.45 and main < 0:
        return {
            "label": "至今偏派发",
            "ok": False,
            "text": "收在均价下、高点后量已近半、主力净卖。先不买。",
        }
    if main > 0:
        where = "均价上方" if above else "均价下方"
        return {
            "label": "至今偏承接",
            "ok": True,
            "text": "主力净买，现价在%s。可以对照计划看盈亏比。" % where,
        }
    if main < 0 and above:
        return {
            "label": "至今多空都有",
            "ok": True,
            "text": "收在均价上但主力净卖。能买只接计划内回踩，不追。",
        }
    return {
        "label": "至今偏弱",
        "ok": False,
        "text": "主力净卖且在均价下。先不买。",
    }


def zone_vs_pre(price, pre):
    if price is None or not pre:
        return None, None
    pct = price / pre - 1.0
    in_dip = DIP_ZONE_LO <= pct <= DIP_ZONE_HI
    return pct, in_dip


def count_dip_minutes(minutes, pre):
    """相对昨收落在 0%%～2%% 的分钟数。"""
    if not pre:
        return 0
    n = 0
    for x in minutes:
        pct = x["c"] / pre - 1.0
        if DIP_ZONE_LO <= pct <= DIP_ZONE_HI:
            n += 1
    return n


def dynamic_structure(day, price, entry, stop, target, atr, struct, rally):
    """★ 全修③：现价越过昨晚挂单价时，用**当日已形成的分时结构**重算止损 / cap 基准。

    根因（踏空）：旧 decide 拿「现价」代进「昨晚静态 target/stop」算 R ——
      价格越涨，分子 (target−price) 缩、分母 (price−stop) 涨 ⇒ R 单调降，
      强势票必然 R<1.5 被拒；cap 又锚死昨收+2%，六道闸全在回答「能否按昨晚的价买」。

    口径（不编造目标、只迁移止损与基准，遵守老罗「结构迁移」既有纪律）：
      · 触发：price > entry（计划价已过）且当日分时结构健康
              （trend_structure 双高双低抬升，或 rally_state 拉升成立）。
      · 止损：上移到「当日最新一段结构低点」，但不得低于昨晚止损、且必须留
              MIN_STRUCT_RISK_ATR×ATR 的风控距；这是**收紧**不是放宽。
      · 目标：沿用昨晚目标，不凭空造；若目标已被现价贴脸 ⇒ applied=False，
              交回原 handoff 路径（不硬凑 R）。
      · cap 基准：从昨收迁移到 max(昨收, 今开, 计划挂单价) ⇒ 突破位成为新参照。

    返回 {applied, stop, target, cap_base, why}。默认路径（回踩 / 结构不健康）一律
    applied=False，decide 保持旧行为 ⇒ 既有回归不受影响。
    """
    out = {"applied": False, "stop": stop, "target": target,
           "cap_base": None, "why": ""}
    if price <= entry:
        return out
    # 数据充分性门槛：分钟线不足 30 根（开盘早期 / 回放夹具）不启用，
    # 这时「日内结构」尚未形成，重算等于拿几根毛刺当结构 ⇒ 会造出假突破。
    if len(day.get("minutes") or []) < MIN_STRUCT_MINUTES:
        out["why"] = "分时数据不足 %d 根，不重算结构" % MIN_STRUCT_MINUTES
        return out
    healthy = bool((struct or {}).get("ok")) or bool((rally or {}).get("ok"))
    if not healthy:
        return out
    if target is None or target <= price * (1.0 + STALE_TARGET_TOL):
        out["why"] = "计划目标已被现价贴脸/击穿，不硬凑 R"
        return out
    minutes = day.get("minutes") or []
    lo_recent = None
    # 优先用 trend_structure 已算好的「最新一段结构低点」，语义 = 突破后新结构的底
    seg_lo = (struct or {}).get("lo") or []
    if seg_lo:
        lo_recent = float(seg_lo[-1])
    elif minutes:
        lo_recent = min(float(m["l"]) for m in minutes[-20:])
    if lo_recent is None:
        return out
    new_stop = max(float(stop), lo_recent)
    # 风控距：止损不能贴到现价（否则 R 虚高 / 毛刺即扫）
    min_risk = (MIN_STRUCT_RISK_ATR * float(atr)) if atr else 0.0
    if price - new_stop < max(min_risk, 0.01):
        new_stop = price - max(min_risk, 0.01)
    if new_stop <= float(stop) + 1e-9:
        return out                      # 结构没抬升 ⇒ 不触发
    day_open = float(minutes[0]["o"]) if minutes else None
    pre = day.get("pre")
    cap_base = max([v for v in (pre, day_open, entry, price * 0.99) if v is not None])
    out.update({"applied": True, "stop": new_stop, "target": target,
                "cap_base": cap_base,
                "why": "日内结构上移止损 %.2f→%.2f，cap 基准迁到 %.2f" % (
                    float(stop), new_stop, cap_base)})
    return out


def resolve_cap(entry, stop, target, cap, pre, day_open=None, structure_base=None):
    """买入上限：显式 cap、R≥1.5 门槛、昨收+2% 三选严。

    ⚠️ 闸归属必须说清（2026-10-09 金石亚药 300434 教训）：
      cap 是三闸取严，**不能说「cap=12.55 是昨收+2% 造成的」**——
      金石那次真正压住的是 **R 闸**：stop 11.70 / target 13.82 / R≥1.5
      ⇒ cap = 11.70 + 1.5×(13.82−11.70) = 12.55；而昨收+2% 闸给的是 12.66。
      两者只差 0.11 元，很容易误判归因。**任何 cap 被拒的场合都必须先逐闸打印，
      再说是哪一闸。**

    day_open 参数保留给「昨收+2% 闸失效」的场景（前一日大跌 + 当日跳空高开时，
    昨收基准已无意义，改用开盘价）。金石那次不属此类，属 R 闸正常收紧。
    """
    caps = []
    if cap is not None:
        caps.append(float(cap))
    if target is not None and stop is not None and target > stop:
        rr_cap = max_entry_for_rr(RR_QUALIFIED, float(target), float(stop))
        if rr_cap is not None and entry is not None and rr_cap > entry:
            caps.append(rr_cap)
    if pre is not None and entry is not None:
        base = float(pre)
        if day_open is not None and float(day_open) > base * (1.0 + GAP_UP_MAX):
            base = float(day_open)
        # ★ 全修③：cap 基准随突破位迁移（只在日内结构确认时由 decide 传入）
        if structure_base is not None:
            base = max(base, float(structure_base))
        gap_cap = base * (1.0 + GAP_UP_MAX)
        if gap_cap > entry:
            caps.append(gap_cap)
    if not caps:
        return None
    return round_px(min(caps))


def cap_gates(entry, stop, target, cap, pre, day_open=None, structure_base=None):
    """逐闸返回各闸给出的上限 + 最终 cap，用于**如实报告是哪一闸在收紧**。

    ★ 纪律第 22 条（2026-10-09 立）：cap 被拒时必须先调本函数打印三闸，
      不得凭印象归因。金石亚药当天我误把 R 闸的 12.55 归给「昨收+2%」，
      差 0.11 元，方向就判错了。
    """
    out = {"explicit": None, "rr_gate": None, "gap_gate": None,
           "gap_base": None, "final": None}
    if cap is not None:
        out["explicit"] = float(cap)
    if target is not None and stop is not None and target > stop:
        rr_cap = max_entry_for_rr(RR_QUALIFIED, float(target), float(stop))
        if rr_cap is not None and entry is not None and rr_cap > entry:
            out["rr_gate"] = round_px(rr_cap)
    if pre is not None and entry is not None:
        base = float(pre)
        src = "昨收"
        if day_open is not None and float(day_open) > base * (1.0 + GAP_UP_MAX):
            base = float(day_open)
            src = "开盘价（昨收基准失效）"
        if structure_base is not None and float(structure_base) > base:
            base = float(structure_base)
            src = "日内突破位（结构迁移）"
        out["gap_base"] = base
        out["gap_base_src"] = src
        gap_cap = base * (1.0 + GAP_UP_MAX)
        if gap_cap > entry:
            out["gap_gate"] = round_px(gap_cap)
    out["final"] = resolve_cap(entry, stop, target, cap, pre, day_open, structure_base)
    cands = [(k, v) for k, v in (("显式cap", out["explicit"]),
                                  ("R闸", out["rr_gate"]),
                                  ("昨收+2%闸", out["gap_gate"])) if v is not None]
    if cands:
        out["tightest"] = min(cands, key=lambda kv: kv[1])[0]
    return out


def size_for(code, entry, stop, account=None, risk_scale=1.0):
    cfg = account_cfg()
    account = account if account is not None else cfg["ash_account"]
    risk_pct = cfg["ash_risk_pct"] * risk_scale
    qty = ash_lots(account, entry, stop, code, risk_pct=risk_pct)
    warn = ash_risk_warning(account, entry, stop, qty, risk_pct=risk_pct) if qty else None
    amt = (qty * entry) if qty else 0
    risk_amt = (qty * (entry - stop)) if qty else 0
    return {
        "account": account,
        "qty": qty,
        "amount": amt,
        "risk_amt": risk_amt,
        "risk_pct_budget": risk_pct,
        "lot": first_lot_of(code),
        "warn": warn,
    }


def _pulse_scale_for(code, pulse=None, enabled=True):
    """取市场脉搏的仓位系数（两市通用，A股走本函数）。

    ⚑ **脉搏是软约束，只缩不放**（gates/market_pulse.py 铁律①）：
    取数失败 ⇒ 系数 1.0（放行），绝不因拿不到指数就误杀。
    """
    if not enabled:
        return 1.0, None
    p = pulse
    if p is None:
        try:
            from gates.market_pulse import pulse_for
            p = pulse_for(code)
        except Exception:
            return 1.0, None
    try:
        from gates.market_pulse import pulse_scale
        return float(pulse_scale(p)), p
    except Exception:
        return 1.0, None


def _sized_by_pulse(size, base_scale, pulse_scale, code):
    """脉搏缩仓后 qty 归零 ⇒ **回退到最小申报单位**（软约束不得变成硬否决）。

    老罗 2026-10-16：「我要的效果就是 A 股盘中决策可以真正用起来，
    而不是每次都说不买，导致我踏空。」
    ⇒ 脉搏只该让仓位变小，**不该让这笔单消失**。

    返回 (size, note)。note 非空表示发生过回退。
    """
    if size.get("qty"):
        return size, ""
    if not pulse_scale or pulse_scale >= 1.0:
        return size, ""
    # 脉搏缩到 0 ⇒ 用未缩放的系数重算一次，取最小单位
    try:
        alt = size_for(code, size.get("_entry") or 0, size.get("_stop") or 0,
                       account=size.get("account"), risk_scale=base_scale)
    except Exception:
        return size, ""
    if alt.get("qty"):
        note = ("市场脉搏系数×%.2f 缩仓后不足最小申报单位，"
                "已回退为 %d 股（软约束不否决开仓）" % (pulse_scale, alt["qty"]))
        alt["pulse_fallback"] = True
        return alt, note
    return size, ""


def arm_price(entry, stop, target, buy_cap, limit_px, limit_dn=None):
    """现价还不能买时：涨到哪一档开始能按计划买。优先挂单价。"""
    floor = round_px(stop + 0.01)
    # ★ 跌停时买点必须抬到跌停价之上（2026-10-09 新增）：跌停板上「能买」是假象。
    if limit_dn is not None and (floor is None or floor <= limit_dn):
        floor = round_px(limit_dn + 0.01)
    ceiling = buy_cap
    if target is not None and stop < target:
        rr_cap = round_px(max_entry_for_rr(RR_QUALIFIED, target, stop))
        if rr_cap is not None and rr_cap > stop:
            ceiling = rr_cap if ceiling is None else min(ceiling, rr_cap)
    if limit_px is not None:
        near = round_px(limit_px * (1.0 - LIMIT_NEAR) - 0.01)
        ceiling = near if ceiling is None else min(ceiling, near)
    if ceiling is not None and floor > ceiling + 1e-9:
        return None, "止损上方已没有 R≥%.1f 的买点" % RR_QUALIFIED
    if entry >= floor - 1e-9 and (ceiling is None or entry <= ceiling + 1e-9):
        rr = long_rr(entry, target, stop) if target is not None else RR_QUALIFIED
        if rr is not None and rr >= RR_QUALIFIED:
            return round_px(entry), "到挂单价 %.2f 按计划买（止损上方第一档是 %.2f）" % (
                round_px(entry), floor)
    return floor, "涨过止损后，从 %.2f 起可再判（上限 %s）" % (
        floor, ("%.2f" % ceiling) if ceiling is not None else "—")


def rally_state(minutes):
    """当前是否处于盘中拉升中（只用已发生的分钟线，无 lookahead）。

    判据三档见 research/rally_detect.py TIERS，2026-10-09 六票全分钟网格扫描标定：
      观察   gap≥0.5 / 10分≥0.4 / 20分≥0.8 / 近20分收均价上≥70%
      拉升中 gap≥1.0 / 10分≥0.6 / 20分≥1.2 / 近20分收均价上≥80%  ← 默认判定
      强拉升 gap≥2.0 / 10分≥1.0 / 20分≥2.0 / 近20分收均价上≥100%
    同日实测：芒果 12/16 时点命中（平均后续 +7.02%），
              三夫 0 信号、金徽 1 个且为误报 ⇒ 有区分度，不是「见涨就报」。
    封板后 10 分涨幅归零会自动熄火 ⇒ 不会把「已封板」误报成拉升机会。
    """
    if not minutes or len(minutes) < 6:
        return {"tier": "数据不足", "ok": False}
    tiers = ((0.5, 0.4, 0.8, 0.70, "观察"),
             (1.0, 0.6, 1.2, 0.80, "拉升中"),
             (2.0, 1.0, 2.0, 1.00, "强拉升"))
    m = minutes
    i = len(m) - 1
    win = m[max(0, i - 20):i + 1]
    c = float(m[i]["c"])
    avg = float(m[i]["avg"])
    gap = (c / avg - 1.0) * 100 if avg else 0.0
    rise10 = (c / float(m[max(0, i - 10)]["c"]) - 1.0) * 100
    rise20 = (c / float(win[0]["c"]) - 1.0) * 100
    above = sum(1 for x in win if x["c"] > x["avg"]) / float(len(win))

    def hit(g, r10, r20, ab):
        return gap >= g and rise10 >= r10 and rise20 >= r20 and above >= ab

    tier = "观察档以下"
    for g, r10, r20, ab, name in reversed(tiers):
        if hit(g, r10, r20, ab):
            tier = name
            break
    ok = tier == "拉升中" or tier == "强拉升"
    return {"tier": tier, "ok": ok, "gap": round(gap, 2),
            "rise10": round(rise10, 2), "rise20": round(rise20, 2),
            "above": round(above * 100, 0)}


def trend_structure(minutes):
    """★ 分时结构判据：双高双低 + 均价线上（老罗 2026-10-09 14:45 原话）。

    「今天斯菱智驱、高毅达、芒果超媒，包括金徽酒都是涨的，都符合一个共同点：
      高点一个比一个高，低点一个比一个低，大部分时间在均价线上方。」

    这与 rally_state() 的区别很关键：rally 看「已经涨了多少」（幅度/速度），
    **本判据看结构**（波峰波谷是否同步抬升）⇒ 能在幅度还很小的时候就识别，
    是三者中唯一能提前的。实测金徽酒首个信号 10:36（幅度类判据要 10:47 之后）。

    返回 {ok, gap, above, hi[3], lo[3]}；数据不足时 ok=False。
    """
    n = len(minutes or [])
    if n < 41:
        return {"ok": False, "why": "数据不足"}
    m = minutes
    i = n - 1
    w60 = m[max(0, i - 60):i + 1]
    segs = [w60[0:20], w60[20:40], w60[40:60]]
    highs = [max(x["h"] for x in s) for s in segs]
    lows = [min(x["l"] for x in s) for s in segs]
    high_up = highs[1] >= highs[0] * 0.999 and highs[2] >= highs[1] * 0.999
    low_up = lows[1] >= lows[0] * 0.999 and lows[2] >= lows[1] * 0.999
    c = float(m[i]["c"])
    avg = float(m[i]["avg"])
    gap = (c / avg - 1.0) * 100 if avg else 0.0
    w20 = m[max(0, i - 20):i + 1]
    above = sum(1 for x in w20 if x["c"] > x["avg"]) / float(len(w20))
    return {"ok": bool(high_up and low_up and above >= 0.6 and gap > 0),
            "high_up": high_up, "low_up": low_up,
            "above": round(above * 100, 0), "gap": round(gap, 2),
            "hi": [round(x, 2) for x in highs], "lo": [round(x, 2) for x in lows]}


def trend_shape(minutes, win=30):
    """★ 上涨形态分类（老罗 2026-10-09 15:00 口述，结构化落地）。

    「上涨有几种，一种是震荡上升、阶梯上升，另一种是斜线或直线拉升，推土机走势
      这种随时上车没问题，直线这种，就要谨慎，买在刚刚起涨的时候没问题。」

    两类给**不同动作口径**（这是本函数存在的意义，不是标签）：
        stepped 推土机（震荡/阶梯上升）⇒ 随时可按计划买（entry/cap 内）
        linear 直线/斜线拉升            ⇒ 只在刚起涨买；缺口已 >1.2% 禁止追

    量化依据（2026-10-09 三票全分钟回测，买入→收盘收益）：
        芒果 stepped 缺口<0.5% → +20.32%   | 缺口>1.2% → +5.59%（linear）
        斯菱 stepped 缺口<0.5% → +9.46%    | 缺口>1.2% → +2.95%
        金徽 stepped 缺口<0.5% → +3.47%    | 缺口>1.2% → +1.01%
      ⇒ **同一形态内，缺口 >1.2% 的买入收益掉到 1/3 ~ 1/7**。
        这就是「直线票要买在刚刚起涨」的数字，也是「阶梯票随时可上」的依据。

    返回 {kind, label, advice, r2, steps, gap, chg30}。
    """
    n = len(minutes or [])
    if n < win + 1:
        return {"kind": "unknown", "label": "数据不足", "advice": ""}
    m = minutes
    w = m[max(0, n - 1 - win):n]
    ys = [float(x["c"]) for x in w]
    N = len(ys)
    xs = list(range(N))
    mx = sum(xs) / N
    my = sum(ys) / N
    denom = sum((x - mx) ** 2 for x in xs)
    b = (sum((xs[k] - mx) * (ys[k] - my) for k in range(N)) / denom) if denom else 0.0
    a = my - b * mx
    ss = sum((ys[k] - (a + b * xs[k])) ** 2 for k in range(N))
    tot = sum((y - my) ** 2 for y in ys)
    r2 = (1 - ss / tot) if tot > 0 else 0.0
    steps = 0
    last_h = ys[0]
    for y in ys:
        if y > last_h * 1.003:
            last_h = y
        elif y < last_h * 0.997:
            steps += 1
            last_h = y
    c = ys[-1]
    avg = float(m[-1]["avg"])
    gap = (c / avg - 1.0) * 100 if avg else 0.0
    chg30 = (c / ys[0] - 1.0) * 100

    is_linear = r2 >= 0.85 and steps <= 2 and chg30 >= 3.0
    is_stepped = r2 < 0.70 and steps > 2 and chg30 < 3.0
    if is_linear:
        kind, label = "linear", "直线/斜线拉升（谨慎）"
        advice = ("已拉高（缺口 %+.2f%%>1.2%%）⇒ 不追；直线票只买刚起涨那一下。"
                  % gap if gap > 1.2 else
                  "刚起涨（缺口 %+.2f%%）⇒ 直线票唯一安全买点，可小仓进。" % gap)
    elif is_stepped:
        kind, label = "stepped", "震荡/阶梯上升（推土机）"
        advice = "结构在且缺口未拉大 ⇒ 随时可按计划买（entry/cap 内）。"
    else:
        kind, label = "mixed", "混合/过渡形态"
        advice = "形态未定 ⇒ 按高低点抬升执行，不因形态加码。"
    return {"kind": kind, "label": label, "advice": advice,
            "r2": round(r2, 3), "steps": steps, "gap": round(gap, 2),
            "chg30": round(chg30, 2)}


def volume_burst(minutes, lookback=20, ratio=6.0, gap_min=1.0):
    """★ 起涨异动：量能突然放大 + 价格离开均价（老罗「起涨前提示」的真抓手）。

    2026-10-09 两次实证（麒麟信安 688152、深信服 300454）：
        直线/阶梯拉升的**第一分钟**缺口往往只有 +0.25~0.65%，按 rally 的 gap≥1.0
        门槛会漏掉；但那一分钟成交量已放大数倍。
        ⇒ **「刚起涨」的可测特征不是涨幅，是「量能突然放大 + 价格开始离开均价」。**

    判据（只用 [0..i]）：
        ① 本分钟量 ≥ 前 lookback 分钟均量的 ratio 倍
        ② 现价在分时均价上方（缺口 ≥ gap_min）

    ★ 阈值由 2026-10-09 八票全分钟扫描标定（ratio ∈ {8, 6, 5} 三档实测对比）：
        ratio≥8 → 麒麟 13:02 命中，但**深信服全漏**（其当日最高量比仅 7.0）
        **ratio≥6 → 麒麟(+16.37%) 与 深信服(+7.11%) 均命中；
          芒果/金石/金徽/三夫/兖矿 全天不报（不误报）** ✅
        ratio≥5 → 芒果（14:18 涨停板位、距最低 +22.4%）、金徽、兖矿 开始误报
      ⇒ 取 **6.0**。仍属单日样本，明日须复测。
    """
    n = len(minutes or [])
    if n < lookback + 2:
        return {"hit": False, "why": "数据不足"}
    m = minutes
    i = n - 1
    cur = float(m[i]["v"])
    base = sum(float(x["v"]) for x in m[max(0, i - lookback):i]) / float(lookback)
    vr = (cur / base) if base > 0 else 0.0
    c = float(m[i]["c"])
    avg = float(m[i]["avg"])
    gap = (c / avg - 1.0) * 100 if avg else 0.0
    return {"hit": bool(vr >= ratio and gap >= gap_min),
            "vr": round(vr, 2), "gap": round(gap, 2), "px": c,
            "avg_vol": round(base, 1), "ratio_need": ratio,
            "gap_need": gap_min}


def chase_risk(minutes, lookback=20, ratio=6.0, gap_min=1.0, dev_max=6.0):
    """★ 追高风险判据（老罗 2026-10-13 纠偏：追高 = 价格远离分时均线，不是距当日最低涨多少）。

    老罗 2026-10-09 15:07 提问：「如何区分芒果和斯菱智驱的买入？芒果不会被套能
    吃到涨停，斯菱要追高被套，有没有识别的方法。」

    ★ 实测找到了唯一有区分度的量：**起涨点出现时，价格距「分时均线(VWAP)」已偏离多少**。
    （旧版用「距当日最低」，会被「全天低位横盘后拉起」误判为斯菱型——低位横盘时
     距最低本就小，但拉起后若已远离均线才是真追高。）

      麒麟信安 688152：起涨 13:02 @39.40，距当时最低 37.45 已涨 **+5.21%** ⇒ 到收盘 **+16.37%**
      斯菱智驱 301550：起涨 13:01 @100.54，距当时最低 92.33 已涨 **+8.89%** ⇒ 到收盘 **仅 +2.75%**
      ⇒ 同为「起涨异动」，位置差 3.7 个点，收益差 13.6 个点。**位置决定生死。**

    判据（全部实时可算，只用 [0..i]）：
        ① 先要求 volume_burst 命中（量能突增 = 起涨）
        ② 再看 **现价 / 分时均线(VWAP) − 1 ≤ dev_max**（默认 6%）
           ≤6%  ⇒ 贴着均线起涨 ⇒ 可上手（芒果/麒麟型）
           >6%  ⇒ 远离均线追涨 ⇒ **不买**（斯菱型）
        ③ 叠加硬闸：现价必须 ≤ cap（entry/cap 区间内）

    ⚠️ 单日样本（今天 6 只票里只有麒麟/斯菱触发起涨），
       阈值 6% 落在麒麟 5.21% 与斯菱 8.89% 之间，属**插值而非实测分界**，
       明日须用新样本复测。
    """
    n = len(minutes or [])
    if n < lookback + 2:
        return {"ok": False, "why": "数据不足"}
    m = minutes
    i = n - 1
    burst = volume_burst(m, lookback, ratio, gap_min)
    # 累计 VWAP（到当前分钟）
    cv = 0.0
    cvv = 0.0
    for x in m:
        v = float(x.get("v", 0))
        cv += float(x["c"]) * v
        cvv += v
    vwap = cv / cvv if cvv else float(m[i]["c"])
    c = float(m[i]["c"])
    dev = (c / vwap - 1.0) * 100 if vwap else 0.0
    is_burst = bool(burst.get("hit"))
    ok = is_burst and dev <= dev_max
    if not is_burst:
        why = "未起涨（量比 %.1f / 缺口 %+.2f%%）" % (burst.get("vr", 0), burst.get("gap", 0))
    elif dev > dev_max:
        why = ("已起涨但远离分时均线（高于 VWAP %+.2f%% > %.1f%%）⇒ 斯菱型，不追"
               % (dev, dev_max))
    else:
        why = ("起涨且贴着均线（高于 VWAP %+.2f%% ≤ %.1f%%）⇒ 芒果/麒麟型，可上手"
               % (dev, dev_max))
    return {"ok": ok, "burst": is_burst, "dev": round(dev, 2),
            "vwap": round(vwap, 2), "need": dev_max, "why": why,
            "vr": burst.get("vr"), "gap": burst.get("gap")}


def decide(day, summary, entry, stop, target, cap=None, account=None,
            risk_scale=1.0, quality=None, cap_tol_pct=None, atr=None,
            pulse=None, pulse_enabled=False, chase=None, zone_hi=None,
            daily_bars=None, atr_extension=None):
    """核心判定。返回结构化结果，供 CLI 与测试用。

    ★ 盘中口径（老罗 2026-10-09 14:26 定调）：
        **只看 K线形态 + 结构位 + 分时资金流向，不掺基本面。**
        基本面（估值 / 长线位置 / 雷族）由老罗在完整报告环节自行判断。

    quality: gates.quality_gate.assess() 的返回值，**默认不传（CLI 需显式 --quality）**。
        level=="block" ⇒ 硬否决（仅 --quality-strict 才可能出现）
        level=="warn"  ⇒ risk_scale 乘以质量系数（降权不否决）
    pulse: 市场脉搏返回值（gates/market_pulse.pulse_for）。仅显式启用时使用。
        ⚑ 脉搏**只缩放仓位**，不改 recommend / mode / 买区 / 止损（软约束，铁律①）。
        ⚑ 脉搏缩到 qty 归零时**回退到最小申报单位**（见 _sized_by_pulse），
           避免软约束变成硬否决 → 踏空。
    pulse_enabled: False ⇒ 完全不启用脉搏（CLI --no-pulse）。
    """
    entry = float(entry)
    stop = float(stop)
    target = float(target) if target is not None else None
    last = summary["last"]
    price = float(last["c"])
    vwap = float(last["avg"])
    dev = (price / vwap - 1.0) * 100 if vwap else 0.0   # 现价高于分时均线幅度（%）
    pre = day.get("pre")
    code = day["code"]
    day_open = float(day["minutes"][0]["o"]) if day.get("minutes") else None
    limit_px = limit_up_price(pre, code, day.get("name"))
    limit_dn = limit_down_price(pre, code, day.get("name"))
    # ★ 全修③：现价越过昨晚挂单价且日内结构确认 ⇒ 止损随新结构上移、cap 基准迁到突破位。
    #   默认（回踩 / 结构未确认 / 数据不足）完全走旧路径，不影响既有回归。
    dyn = dynamic_structure(
        day, price, entry, stop, target, atr,
        trend_structure(day["minutes"]), rally_state(day["minutes"]))
    stop_eff = dyn["stop"] if dyn["applied"] else stop
    structure_base = dyn["cap_base"] if dyn["applied"] else None
    # ★ 全修②：追价授权命中（现价越过买区上沿、但未顶穿授权价）⇒
    #   ① cap 上界抬到授权 limit（否则静态 cap 必拒）
    #   ② 执行止损换成授权的收紧 stop
    #   ③ 仓位减半（size_ratio）
    #   R 闸仍照常生效（用收紧后的 stop 重算，通常更容易达标），不放宽赔率。
    chase_hit = None
    _chase_fresh, chase_expired = chase_still_valid(chase, day.get("date"))
    if _chase_fresh and chase and isinstance(chase, dict) and chase.get("limit") is not None:
        _lim = float(chase["limit"])
        _cstop = chase.get("stop")
        if (price <= _lim + 1e-9 and price > entry
                and _cstop is not None and float(_cstop) < price):
            chase_hit = dict(chase)
            stop_eff = max(stop_eff, float(_cstop))
            structure_base = max(structure_base or 0.0, _lim)
    # ★ 深度 review 二次修 P0（2026-11-05）：最小止损距改前只做在 auto_plan_cn，
    #   走 --plan / 显式 --stop 时贴脸止损 ⇒ R 虚高过闸、size_for 股数爆表。
    #   铁律：担心止损太贴，唯一正确修法 = 止损端往下加缓冲带（不是剔除买点）。
    from levels import NOISE_ATR
    _min_risk = NOISE_ATR * float(atr or 0.0)
    min_stop_applied = False
    # 噪声距离只处理「还在原止损上方、但贴得太近」。已经跌破原止损时不得把止损下移后再判能买。
    if price > stop_eff and _min_risk > 0 and (price - stop_eff) < _min_risk:
        stop_eff = price - _min_risk
        min_stop_applied = True
    buy_cap = resolve_cap(entry, stop_eff, target, cap, pre, day_open, structure_base)
    gates = cap_gates(entry, stop_eff, target, cap, pre, day_open, structure_base)
    if chase_hit:
        # ★ 深度 review P0-A 修（2026-11-05）：授权只能**收紧**，不得掀翻三闸取严。
        #   改前 `max(buy_cap, limit)` 把显式 cap / R≥1.5 闸 / 昨收+2% 闸一次性
        #   作废，只剩下方「现价 R」一道闸 —— 等于授权给了无条件越权下单。
        #   正确口径：limit 只是**额外一道上界**，与三闸结果取 min。
        #     ① 授权收紧的 stop_eff 已让 resolve_cap 的 R 闸自然抬高，无需放宽；
        #     ② structure_base 迁到 limit 只是让「昨收+2%」闸基准不把授权压死
        #        （rule123 生成 limit 时已取 min(hi, 前收×1.02)，本就过闸）；
        #     ③ 显式 --cap 是用户硬约束，任何授权都不得越过。
        _lim_cap = round_px(float(chase_hit["limit"]))
        _combined = [v for v in (buy_cap, _lim_cap,
                                 float(cap) if cap is not None else None)
                     if v is not None]
        buy_cap = round_px(min(_combined)) if _combined else _lim_cap
        if limit_px is not None:
            buy_cap = min(buy_cap, round_px(limit_px * (1.0 - LIMIT_NEAR) - 0.01))
        gates["final"] = buy_cap
        gates["chase_limit"] = _lim_cap
        # 归因同步：final 若由授权/显式cap收紧，tightest 必须如实标出，
        # 否则 render 会打印「卡住的是 R闸」而 final 其实由别的闸给出。
        _cands = [(k, v) for k, v in (("显式cap", gates.get("explicit")),
                                      ("R闸", gates.get("rr_gate")),
                                      ("昨收+2%闸", gates.get("gap_gate")),
                                      ("追价授权limit", _lim_cap)) if v is not None]
        gates["tightest"] = min(_cands, key=lambda kv: kv[1])[0] if _cands else "—"
        gates["chase_applied"] = chase_hit
        gates["chase_tightened"] = True
    # ★ 浮动买区：cap 上方容差带内视为「计划内」（2026-10-12 老罗反馈）。
    #   固定点 cap 会差 0.45~0.67 元就放跑合法买点（天溯 -4% 实证）。
    #   near_zone=True 时仍按实际价重算 R（下方 R 闸照常卡 ≥1.5），仅放宽「价格上限」这一道。
    tol = CAP_TOL_PCT if cap_tol_pct is None else float(cap_tol_pct)
    soft_cap = round_px(buy_cap * (1.0 + tol)) if buy_cap is not None else None
    near_zone = bool(
        buy_cap is not None and price > buy_cap + 1e-9
        and soft_cap is not None and price <= soft_cap + 1e-9
    )
    rr = long_rr(price, target, stop_eff) if target is not None else None
    rr_at_entry = long_rr(entry, target, stop) if target is not None else None
    if quality and quality.get("level") == "warn":
        risk_scale = risk_scale * float(quality.get("scale") or 1.0)
    # ★ 市场脉搏（2026-11-02，两市通用软约束）：只缩放仓位，不否决开仓。
    #   与情绪分系数**取更严的**（min），不是相乘 —— 相乘会过度缩仓 → 踏空。
    risk_scale_user = float(risk_scale)
    _pulse_scale, _pulse = _pulse_scale_for(code, pulse=pulse, enabled=pulse_enabled)
    risk_scale = min(risk_scale_user, _pulse_scale) if risk_scale_user > 0 else risk_scale_user
    pct_pre, in_dip = zone_vs_pre(price, pre)
    tape = tape_so_far(day, summary)
    rally = rally_state(day["minutes"])
    struct_ok = trend_structure(day["minutes"])
    shape = trend_shape(day["minutes"])
    burst = volume_burst(day["minutes"])
    chase = chase_risk(day["minutes"])
    dip_n = count_dip_minutes(day["minutes"], pre)
    wait_px, wait_note = arm_price(entry, stop, target, soft_cap, limit_px, limit_dn)

    out = {
        "code": code,
        "name": day.get("name") or "",
        "date": day.get("date"),
        "price": price,
        "vwap": round_px(vwap),
        "dev_vwap_pct": round(dev, 2),
        "pre": pre,
        "pct_pre": pct_pre,
        "in_dip_zone": in_dip,
        "dip_minutes": dip_n,
        "entry": entry,
        "stop": stop,
        "stop_exec": stop_eff,      # ★ 实际执行止损（结构迁移后与计划止损不同）
        "target": target,
        "cap": buy_cap,
        "cap_band": soft_cap,
        "near_zone": near_zone,
        "cap_tol_pct": tol,
        "limit_up": limit_px,
        "rr": rr,
        "rr_at_entry": rr_at_entry,
        "tape": tape,
        "action": "不买",
        "limit_buy": None,
        "reason": "",
        "size": None,
        "caution": "",
        "arm_price": wait_px,
        "arm_note": wait_note,
        "quality": quality,
        "rally": rally,
        "structure": struct_ok,
        "shape": shape,
        "burst": burst,
        "chase": chase,
        "cap_gates": gates,
        # ★ 全修③：日内结构重算的可审计字段（报告层据此明示"止损已随结构上移"）
        "stop_eff": stop_eff,
        "structure_recalc": bool(dyn["applied"]),
        "structure_recalc_why": dyn["why"],
        "structure_cap_base": structure_base,
        # ★ 全修②：追价授权 + 并列向上档（谁先到做谁，不再只给向下回踩档）
        "chase_applied": chase_hit,
        "chase_size_ratio": (chase_hit or {}).get("size_ratio"),
        "chase_expired": chase_expired,
        "min_stop_applied": min_stop_applied,
        "above_entry": (chase_hit or {}).get("limit") or zone_hi,
        # ★ 深度 review P1：向下/向上两档各自给**真实可成交价 + 执行方式**，
        #   不再是一行「档位 X ｜ Y」的文案（limit_buy 恒=现价 ⇒ 只有一条路径）。
        "two_ways": {
            "down": {
                "price": round_px(min(entry, buy_cap)) if buy_cap is not None else round_px(entry),
                "exec": "可隔夜预挂限价",
                "trigger": "现价回落到该价及以下即成交",
            },
            "up": {
                "price": round_px(float((chase_hit or {}).get("limit") or zone_hi or entry)),
                "exec": "需盯盘手动打（A股无 buy-stop，不可隔夜预挂）",
                "trigger": "站上该价且 R≥%.1f / 分时结构健康" % RR_QUALIFIED,
                "authorized": bool(chase_hit),
            },
        },
        "handoff": False,
        "risk_scale": risk_scale,
        "pulse_scale": _pulse_scale,
        "pulse_state": (_pulse or {}).get("state"),
        "pulse_state_cn": (_pulse or {}).get("state_cn"),
    }

    def _reject(reason):
        out["reason"] = reason
        if wait_px is not None and price < wait_px:
            out["reason"] = reason + " 盯 %.2f：%s" % (wait_px, wait_note)
        elif wait_px is not None and price > wait_px and soft_cap is not None and price > soft_cap:
            out["reason"] = reason + " 买点窗口已过（容差带上沿 %.2f）。" % soft_cap
        # ⚑ 位置闸提示（老罗 2026-10-27）：现价离主力成本区太远 = 追高。
        #   **只提示、不否决** —— 盘中「能否买」仍由四要件决定（分时资金关 + R≥1.5 +
        #   cap + 不追涨停，见 AGENTS.md §1b）。主力成本取自最近收盘的 scr jsonl，
        #   盘中已「旧」，故只作位置参考，不作否决依据。
        try:
            from screener import filters as _F
            _mc = _F.load_main_cost(code)
            if _mc:
                _note = _F.high_pos_note(price, _mc)
                if _note:
                    out["high_pos_note"] = _note
        except Exception:
            pass
        return out

    def _handoff(why):
        out["handoff"] = True
        out["handoff_why"] = why
        out["arm_price"] = None
        out["arm_note"] = "计划价已过，改看盘中通道"
        out["reason"] = why
        out["action"] = "不买"
        return out

    tight = (gates or {}).get("tightest")
    stale_tgt = target_is_stale(price, target, atr)

    # ★ ATR 延伸闸（atr_extension · 2026-11-06）：≥7×ATR 高于 MA50 ⇒ 禁开新多。
    #   价位与延伸倍数必须可见，禁止静默软否决。不是做空信号。
    #   ★ 2026-11-11 防守修（对齐美股 decide_us）：调用方没算延伸时，有日 K 就兜底自算，
    #     堵住「显式 --entry/--stop」与「无 --plan 自动计划」两条路径 atr_extension=None
    #     被静默放行、绕过禁开的缺口。定位只禁开新多（≥7×），不改止损、不接管持仓
    #     分级减仓（那是持仓侧独立规则）、不是做空信号。
    _ext = atr_extension if isinstance(atr_extension, dict) else None
    if _ext is None and daily_bars:
        try:
            from gates.atr_extension import assess_bars as _ext_bars
            _ext = _ext_bars(daily_bars, market="ASH")
        except Exception:  # noqa: BLE001 —— 闸自算失败不升级成硬错误，但见下方可见性
            _ext = None
    if _ext and _ext.get("ban_new_long"):
        out["atr_extension"] = _ext
        return _reject(_ext.get("ban_reason") or _ext.get("line")
                       or "延伸过度，满 7 倍 ATR 高于 MA50，禁开/不追")
    if _ext:
        out["atr_extension"] = _ext

    if price <= stop_eff:
        return _reject("现价已在%s止损下方，不接飞刀。" %
                       ("日内结构" if dyn["applied"] else ""))
    # ★ 跌停板硬拦（2026-10-09 老罗纠正后新增）：跌停价是可成交的，所以 R 算得出来，
    #   但那不是买点——次日大概率继续低开、卖盘排队，实际卖不出。
    #   口径与涨停对称，且优先于 R 与 cap：跌停板上的 R 再高也不买。
    if limit_dn is not None and price <= limit_dn + 1e-9:
        # 不清 arm_price：盯价要保留，且已被 arm_price() 抬到跌停价之上（=开板后再判）。
        out["arm_note"] = "跌停板，开板回到 %.2f 以上才可再判" % (limit_dn + 0.01)
        return _reject("已跌停（%.2f），不接飞刀。" % limit_dn)
    if limit_px is not None and price >= limit_px:
        out["arm_price"] = None
        out["arm_note"] = "已涨停，没有可买价"
        return _reject("已涨停，买不到。")
    if limit_px is not None and price >= limit_px * (1.0 - LIMIT_NEAR):
        return _reject("离涨停不足 %.1f%%，不追板。" % (LIMIT_NEAR * 100))
    # ★ 标的质量闸（2026-10-09 老罗定调「不评估标的质量属于甩锅」后新增）：
    #   放在价格闸之后、cap/R 之前——价格再合规，标的质量 BLOCK 就是不买。
    if quality and quality.get("level") == "block":
        out["arm_price"] = None
        out["arm_note"] = "标的质量否决，价格到位也不买"
        return _reject("标的质量否决：" + "；".join(quality.get("blocks") or []))
    # ★ 追高定义（老罗 2026-10-13 纠偏）：禁追高 = 不买在「价格远离分时均线」，
    #   不是「不买在涨」。价高于 VWAP 达 CHASE_DEV_PCT% 才禁买（情绪高点接盘）；
    #   涨 2%~3% 或涨停初期贴着均线都不算高，照常判。
    if dev > CHASE_DEV_PCT:
        out["arm_price"] = None
        out["arm_note"] = "价格远离分时均线 %.1f%%，等回踩均线再判" % dev
        return _reject("现价 %.2f 高于分时均线 %.2f 达 %+.1f%%（追高：远离均线，不买）。"
                       % (price, vwap, dev))
    # 分时资金是软约束（老罗 2026-10-09 定）：它只否决「追高」，不否决「回踩到价」。
    # 能否决的硬约束只有：跌破止损 / 涨停买不到 / 超买入上限 / R 不足 —— 各自在别处判。
    # 依据：主力净流出在盘中会反转（斯菱 301550 于 13:37 由 −1922 万转 +4435 万，
    # 当日 92.33→103.78），把软读数当硬闸门会误杀整段行情。
    if not tape["ok"]:
        out["caution"] = tape["text"]
        # ★ 软约束只否决「追高」（价格远离均线），不否决回踩/均线附近（老罗 2026-10-13 纠偏）
        if dev > CHASE_DEV_PCT and not near_zone:
            return _reject(tape["text"] + " 价格已远离分时均线（%+.1f%%），不追高。" % dev)
    explicit_cap = (gates or {}).get("explicit")
    if explicit_cap is not None and price > float(explicit_cap) + 1e-9:
        return _reject("现价 %.2f 高于你给的买入上限 %.2f，不交接盘中通道。"
                       % (price, float(explicit_cap)))
    if buy_cap is not None and price > buy_cap + 1e-9 and not near_zone:
        if tight == "显式cap":
            return _reject("现价 %.2f 高于你给的买入上限 %.2f，不交接盘中通道。"
                           % (price, buy_cap))
        if tight == "昨收+2%闸" or stale_tgt:
            return _handoff(
                "现价 %.2f 已高出计划买区（上限 %.2f，卡住的是%s）。"
                "不抬昨晚挂单价，改看盘中通道。"
                % (price, buy_cap, tight or "—"))
        return _reject("现价 %.2f 高于买入上限 %.2f（容差带 %.2f 仍超）。"
                       % (price, buy_cap, soft_cap))
    if target is None:
        # ★ 无目标价 ⇒ 无赔率（R 恒为 None）⇒ 不得判「能买」。
        #   2026-10-09 老罗要求引擎优化时发现：300434 金石亚药、600188 兖矿能源
        #   的 analysis 无 odds_recommend.target，旧实现直接跳过 R 闸门，
        #   上午 09:30~09:48 一路判「能买」——拿一个算不出赔率的计划去下单是不对的。
        out["arm_price"] = None
        out["arm_note"] = ""
        return _reject("计划无目标价，赔率算不出（不是买点）。先补 target 再判。")
    if rr is None or rr < RR_QUALIFIED:
        if stale_tgt:
            return _handoff(
                "计划目标 %.2f 已贴到现价 %.2f，盈亏比失真。改看盘中通道。"
                % (target, price))
        return _reject("现价盈亏比 %s，低于 %.1f。" % (
            ("%.2f" % rr) if rr is not None else "—", RR_QUALIFIED))

    if price <= entry:
        limit_buy = round_px(price)
        tag = "按计划回踩"
    elif in_dip:
        limit_buy = round_px(price)
        tag = "昨收 0%~2% 窗口"
    elif near_zone:
        limit_buy = round_px(price)
        tag = "计划区上方容差内（较计划高 %.2f%%）" % ((price / buy_cap - 1.0) * 100)
    else:
        limit_buy = round_px(price)
        tag = "计划上限内"

    # ★ 全修③：仓位按**实际执行止损**算（结构迁移后止损上移 ⇒ 风险距收窄 ⇒ 股数变化），
    #   否则会出现「R 用新止损、仓位用旧止损」的新不一致。
    # ★ 全修②：授权命中 ⇒ 半仓（size_ratio），与 rule123 的授权口径一致
    _size_ratio = float((chase_hit or {}).get("size_ratio") or 1.0)
    size = size_for(code, limit_buy, stop_eff, account=account,
                    risk_scale=risk_scale * _size_ratio)
    if not size["qty"] and _pulse_scale < 1.0:
        # ★ 脉搏缩仓把 qty 压没了 ⇒ 回退到最小申报单位（软约束不得变成硬否决）。
        #   只在「未缩放时买得起」的前提下回退；本来就买不起的不给放宽。
        base_size = size_for(code, limit_buy, stop_eff, account=account,
                             risk_scale=risk_scale_user * _size_ratio)
        if base_size.get("qty"):
            size = base_size
            size["pulse_fallback"] = True
            out["pulse_note"] = (
                "市场脉搏系数×%.2f（%s）缩仓后不足最小申报单位，"
                "已回退为 %d 股 —— 脉搏只缩仓、不否决开仓。"
                % (_pulse_scale, (_pulse or {}).get("state_cn") or "—",
                   size["qty"]))
    if not size["qty"]:
        out["reason"] = "买得起的手数算不出来（钱不够或价高于硬顶）。"
        out["size"] = size
        return out

    out["action"] = "能买"
    out["limit_buy"] = limit_buy
    out["size"] = size
    out["arm_price"] = None
    out["arm_note"] = ""
    out["reason"] = (
        "%s。限价 %.2f，止损 %.2f，目标 %s，现价 R %s。"
        % (tag, limit_buy, stop_eff,
           ("%.2f" % target) if target is not None else "—",
           ("%.2f" % rr) if rr is not None else "—")
    )
    if dyn["applied"]:
        out["reason"] += " ◆ 止损已随日内结构上移 %.2f→%.2f（非放宽风控）。" % (stop, stop_eff)
    if chase_hit:
        out["reason"] += (" ◆ 追价授权命中（≤%.2f），执行止损收紧到 %.2f、"
                          "仓位 %.0f%%。" % (float(chase_hit["limit"]),
                                            stop_eff, _size_ratio * 100))
    if out["caution"]:
        out["reason"] += " ⚠ " + out["caution"] + "（资金读数偏弱，建议减半仓）"
    return out


def render(d):
    lines = []
    lines.append("%s %s  %s" % (d["name"], d["code"], d["date"]))
    pct = d["pct_pre"]
    pct_s = ("%.2f%%" % (pct * 100)) if pct is not None else "—"
    zone = "在昨收 0%~2% 窗口" if d["in_dip_zone"] else "不在 0%~2% 窗口"
    lines.append(
        "现价 %.2f（较昨收 %s，%s）  均价 %.2f  昨收 %s"
        % (d["price"], pct_s, zone, d["vwap"], d["pre"] if d["pre"] is not None else "—")
    )
    cap_s = ("%.2f" % d["cap"]) if d["cap"] is not None else "—"
    if d.get("cap_band") is not None:
        cap_disp = "%s（容差带 %.2f）" % (cap_s, d["cap_band"])
    else:
        cap_disp = cap_s
    lines.append(
        "计划  挂单 %.2f  止损 %.2f  目标 %s  买入上限 %s  涨停 %s"
        % (d["entry"], d["stop"],
           ("%.2f" % d["target"]) if d["target"] is not None else "—",
           cap_disp,
           ("%.2f" % d["limit_up"]) if d["limit_up"] is not None else "—")
    )
    rr_s = ("%.2f" % d["rr"]) if d["rr"] is not None else "—"
    rr_e = ("%.2f" % d["rr_at_entry"]) if d["rr_at_entry"] is not None else "—"
    lines.append("盈亏比  现价 R %s  挂单价 R %s" % (rr_s, rr_e))
    if d.get("structure_recalc"):
        lines.append("结构  ◆ 日内结构重算：%s｜执行止损 %.2f（计划 %.2f）"
                     % (d.get("structure_recalc_why") or "—",
                        d.get("stop_exec") or d["stop"], d["stop"]))
    lines.append("分时  %s  %s" % (d["tape"]["label"], d["tape"]["text"]))
    lines.append("窗口  全天已出现 %d 根落在昨收 0%%～2%%" % d["dip_minutes"])
    lines.append("结论  %s。%s" % (d["action"], d["reason"]))
    if d.get("atr_extension"):
        _xb = d["atr_extension"]
        # ★ 2026-11-11：延伸闸状态必须可见（算到倍数 / 算不了），禁止静默漏检。
        lines.append("延伸  %s" % (_xb.get("line") or "状态未知"))
    if d.get("pulse_state_cn"):
        lines.append("大盘  %s（脉搏系数×%.2f·只缩放仓位不否决开仓）"
                     % (d["pulse_state_cn"], d.get("pulse_scale") or 1.0))
    if d.get("pulse_note"):
        lines.append("◆ %s" % d["pulse_note"])
    if d.get("high_pos_note"):
        lines.append("位置  ⚠ %s" % d["high_pos_note"])
    if d.get("channel_source"):
        lines.append("来源  盘中通道·%s（计划买区已过，止损 %.2f，目标 %.2f）"
                     % (d["channel_source"], d["channel_stop"], d["channel_target"]))
    if d.get("near_zone"):
        lines.append("◆ 浮动买区：现价 %.2f 落在 cap %.2f 上方容差带（≤%.2f，+%.1f%%）内，"
                     "按实际价重算 R 仍合格 ⇒ 视为计划内。"
                     % (d["price"], d["cap"], d["cap_band"], (d["cap_tol_pct"] or 0) * 100))
    # ★ 深度 review P1：两档并列，**各自给价 + 各自执行方式**（谁先到做谁）。
    #   向下档可预挂，向上档 A股无 buy-stop ⇒ 只能盯盘手动打，必须分开说清。
    _ways = d.get("two_ways") or {}
    if _ways.get("down") and _ways.get("up"):
        _dw, _up = _ways["down"], _ways["up"]
        lines.append("档位  向下回踩 %.2f ｜ %s（%s）"
                     % (_dw["price"], _dw["exec"], _dw["trigger"]))
        lines.append("      向上突破/追价 %.2f ｜ %s%s"
                     % (_up["price"], _up["exec"],
                        " ·授权半仓" if d.get("chase_applied") else " ·未授权"))
    elif d.get("above_entry") is not None:
        lines.append("档位  向下回踩 %.2f ｜ 向上突破/追价 %.2f（现价 %.2f）"
                     % (d["entry"], float(d["above_entry"]), d["price"]))
    if d.get("chase_expired"):
        lines.append("授权  ✖ %s" % d["chase_expired"])
    if d["action"] != "能买" and d.get("arm_price") is not None:
        lines.append("盯价  %.2f  %s" % (d["arm_price"], d.get("arm_note") or ""))
    if d.get("stage") is not None:
        lines.append("档位  分步试仓第 %d/4 档（风险权重 %d%%；总预算 1.5%% 按档切分，"
                     "非每档 1.5%%）"
                     % (d["stage"], round((d.get("stage_weight") or 0) * 100)))
    if d["action"] == "能买" and d["size"]:
        s = d["size"]
        lines.append(
            "下单  限价 %.2f  %d 股  金额 %.0f  单笔风险 %.0f（预算 %.2f%%）"
            % (d["limit_buy"], s["qty"], s["amount"], s["risk_amt"],
               s["risk_pct_budget"] * 100)
        )
        if s.get("warn"):
            lines.append(s["warn"])
    if d["action"] == "能买" and d.get("caution"):
        lines.append("⚠ 资金读数偏弱，回踩档可接但建议减半仓（软约束不否决买入）")
    r = d.get("rally") or {}
    st = d.get("structure") or {}
    sh = d.get("shape") or {}
    vb = d.get("burst") or {}
    if vb.get("vr") is not None:
        cs = d.get("chase") or {}
        if cs.get("ok"):
            lines.append("◆ 低位起涨（可上手）：量比 %.1f 倍、缺口 %+.2f%%、"
                         "高于 VWAP %+.2f%% ≤ %.1f%% ⇒ 芒果/麒麟型，"
                         "这是今天唯一敢动手的位置。" % (vb["vr"], vb["gap"],
                                                      cs["dev"], cs["need"]))
        elif cs.get("burst"):
            lines.append("✗ 追高风险：已起涨但高于 VWAP %+.2f%% > %.1f%% ⇒ 斯菱型，**不追**"
                         % (cs["dev"], cs["need"]))
    if vb.get("vr") is not None:
        if vb.get("hit"):
            lines.append("◆ 起涨异动：本分钟量为前20分均量的 **%.1f 倍**，缺口 %+.2f%% "
                         "⇒ 直线拉升的起涨瞬间，这是唯一该抢的位置（拉起来后按纪律第21条不追）。"
                         % (vb["vr"], vb["gap"]))
        else:
            lines.append("· 起涨异动：量能 %.1f 倍于前20分均量、缺口 %+.2f%%"
                         "（起涨阈值 6.0 倍 / +1.00%%）" % (vb["vr"], vb["gap"]))
    if sh.get("label") and sh["label"] != "数据不足":
        lines.append("◆ 形态：%s  R²=%s 回撤%s次 缺口%+.2f%% 近30分%+.2f%%"
                     % (sh["label"], sh.get("r2"), sh.get("steps"),
                        sh.get("gap", 0), sh.get("chg30", 0)))
        if sh.get("advice"):
            lines.append("  %s" % sh["advice"])
    if st.get("ok"):
        lines.append("★ 分时结构：高点抬高 %s → %s、低点抬高 %s → %s，"
                     "近20分 %.0f%% 时间在均价上方（缺口 %+.2f%%）"
                     % (st["hi"][0], st["hi"][2], st["lo"][0], st["lo"][2],
                        st["above"], st["gap"]))
        lines.append("  结构成立：方向对，可以按计划执行；买价仍以 entry/cap 为准，"
                     "不因在涨而抬高（实测追信号比当日最低价少赚 4~5 个点）。")
    if r.get("tier") and r["tier"] != "数据不足":
        mark = "★" if r.get("ok") else "·"
        lines.append("%s 盘中拉升：%s（缺口 %+.2f%% 10分 %+.2f%% 20分 %+.2f%% 近20分收均价上 %.0f%%）"
                     % (mark, r["tier"], r.get("gap", 0), r.get("rise10", 0),
                        r.get("rise20", 0), r.get("above", 0)))
        lines.append("  用途：拉升确认「方向对」，**不是买点信号**。买价仍以 entry/cap 为准，"
                     "不因在涨而抬高（2026-10-09 实测：追首个拉升信号比当日最低价少赚 4~5 个点）。")
    lines.append("盘中口径：只看 K线形态 + 结构位 + 分时资金流向，不掺基本面。")
    g = d.get("cap_gates") or {}
    if g.get("final") is not None:
        tight = g.get("tightest") or "—"
        lines.append("买入上限 %.2f 来自哪一闸：%s（显式 %s / R闸 %s / 昨收+2%%闸 %s / 授权limit %s%s）"
                     % (g["final"], tight, g.get("explicit") or "无",
                        g.get("rr_gate") or "无", g.get("gap_gate") or "无",
                        g.get("chase_limit") or "无",
                        "，基准=%s" % g["gap_base_src"] if g.get("gap_base_src") else ""))
    q = d.get("quality")
    if not q:
        lines.append("  基本面（估值/长线位置/雷族）不在盘中判定内 —— 由老罗在完整报告时判断；"
                     "需要时加 --quality 出提示（只提示不否决）。")
    else:
        try:
            from gates import quality_gate
            lines.append(quality_gate.render(q).replace("\n", "\n  "))
        except Exception:
            lines.append("  质量闸 %s / 系数 %.2f" % (q.get("level"), q.get("scale", 1.0)))
        lines.append("  质量闸盲区：经营现金流 / 商誉 / 股东户数 / 合同负债不在 analysis 内，"
                     "且估值读的是 basis_date（昨收口径），今日大涨后 PE 已失真。")
        lines.append("  R 高≠好票（世名 2026-10-09 价格闸给 R=10.15，当天 −2.6%；"
                     "质量闸默认只提示，要否决须加 --quality-strict）。")
    lines.append("不打板。止损目标沿用计划。T+1：当日买入当日没有止损腿。")
    return "\n".join(lines)


def apply_channel_handoff(d, channel, account=None):
    """计划买区已过时，用盘中通道的价重算。通道盈亏比仍要 ≥1.5，否则维持不买。"""
    if not d.get("handoff"):
        return d
    act = (channel or {}).get("action")
    why = (channel or {}).get("why") or "通道无信号"
    src = (channel or {}).get("source")
    d["channel"] = {"source": src, "why": why,
                    "entry": None if not act else act.get("entry")}
    if not act:
        d["reason"] = "计划买区已过。盘中通道不放行：%s" % why
        d["action"] = "不买"
        return d
    entry = float(act["entry"])
    stop = float(act["stop"])
    # ★ 深度 review 二次修 P0（2026-11-05）：handoff 在 decide 已判「不买」之后
    #   重开「能买」，改前只复核 R 与 qty ⇒ 跌停 / 近板 / cap / 现价破止损
    #   四道闸全部被绕过。补齐后再谈赔率。
    _price = float(d.get("price") or entry)
    _pre, _name = d.get("pre"), d.get("name")
    _lim_dn = limit_down_price(_pre, d.get("code"), _name)
    _lim_up = limit_up_price(_pre, d.get("code"), _name)
    if _lim_dn is not None and _price <= _lim_dn * 1.002:
        d["reason"] = "盘中通道给出价位，但现价已贴/破跌停（接飞刀）⇒ 不买。"
        d["action"] = "不买"
        return d
    if _lim_up is not None and _price >= _lim_up * (1.0 - LIMIT_NEAR):
        d["reason"] = "盘中通道给出价位，但现价已贴涨停（买不到）⇒ 不买。"
        d["action"] = "不买"
        return d
    if _price <= stop:
        d["reason"] = "盘中通道给出价位，但现价已跌破该通道止损 ⇒ 不买。"
        d["action"] = "不买"
        return d
    # ⚠ handoff 的语义就是「计划买区已过，用通道价重算」：自动 cap 是**旧计划**
    #   的 R闸/昨收+2% 算出来的，拿它卡新通道价会让 handoff 永远不买（回归红灯）。
    #   只有**用户显式硬顶** cap_gates.explicit 属不可越过的硬约束。
    _explicit_cap = (d.get("cap_gates") or {}).get("explicit")
    if _explicit_cap is not None and entry > float(_explicit_cap) + 1e-9:
        d["reason"] = ("盘中通道价 %.2f 高于用户显式买入上限 %.2f ⇒ 不买。"
                       % (entry, float(_explicit_cap)))
        d["action"] = "不买"
        return d
    target = act.get("target1")
    if target is None or float(target) <= entry:
        target = limit_up_price(d.get("pre"), d.get("code"))
    rr = long_rr(entry, float(target), stop) if target is not None else None
    if rr is None or rr < RR_QUALIFIED:
        shown = ("%.2f" % rr) if rr is not None else "—"
        d["reason"] = ("计划买区已过。盘中通道·%s 给出 %.2f / 止损 %.2f，"
                       "盈亏比 %s 低于 %.1f，不买。"
                       % (src or "—", entry, stop, shown, RR_QUALIFIED))
        d["action"] = "不买"
        return d
    size = size_for(d["code"], entry, stop, account=account,
                    risk_scale=d.get("risk_scale") or 1.0)
    if not size["qty"]:
        d["reason"] = "盘中通道放行但买得起的手数算不出来（钱不够或价高于硬顶）。"
        d["size"] = size
        d["action"] = "不买"
        return d
    d["action"] = "能买"
    d["limit_buy"] = round_px(entry)
    # ★ 深度 review 二次修：通道价与现价的关系要上屏（改前 limit_buy 恒用通道价，
    #   看不出这张单是「按现价成交」还是「等回踩」）。
    d["channel_price"] = round_px(_price)
    d["channel_fill_note"] = (
        "通道价 %.2f 高于现价 %.2f ⇒ 限价单按现价成交" % (entry, _price)
        if entry > _price else
        "通道价 %.2f 低于现价 %.2f ⇒ 等回踩，需盯盘/预挂" % (entry, _price))
    d["channel_source"] = src
    d["channel_stop"] = round_px(stop)
    d["channel_target"] = round_px(target)
    d["rr_plan"] = d.get("rr")
    d["rr"] = rr
    d["size"] = size
    d["arm_price"] = None
    d["arm_note"] = ""
    d["reason"] = ("盘中通道·%s。限价 %.2f，止损 %.2f，目标 %.2f，R %.2f。"
                   "这笔不沿用昨晚挂单价。"
                   % (src, d["limit_buy"], d["channel_stop"],
                      d["channel_target"], rr))
    return d


_CHANNEL_BARS_CACHE = {}


def channels_for_session(code, day, account=None, bars_override=None):
    """用当日 1 分钟合成 5 分钟，按昨收结构问三条盘中通道。取数失败写进 why。

    ★ 深度 review 二次修 P1（2026-11-05）：改前每次调用都实时重拉日线重算 ATR，
      同一分钟跑两次可能给不同结论、`--asof` 回放不可复现。改为按 (code, date)
      缓存日线，并允许 bars_override 注入固定基准（回测 / 回放用）。
    """
    import probe_intraday as P
    import rule123 as R
    import bars_source as BS
    minutes = day.get("minutes") or []
    date = (day.get("date") or "")[:10]
    mins5 = P.aggregate_5m(minutes, date)
    if len(mins5) < 3:
        return {"action": None, "source": None, "why": "5分钟线不足"}
    prefix = "sh" if str(code)[0] in "69" else "sz"
    _key = (str(code), date)
    if bars_override is not None:
        bars = bars_override
    elif _key in _CHANNEL_BARS_CACHE:
        bars = _CHANNEL_BARS_CACHE[_key]
    else:
        bars, _src, _notes = BS.ash_bars(prefix, str(code), n=80)
        _CHANNEL_BARS_CACHE[_key] = bars
    if date:
        bars = [b for b in (bars or []) if str(b.get("d") or "")[:10] <= date]
    if not bars or len(bars) < 20:
        return {"action": None, "source": None, "why": "日线不足"}
    if date and str(bars[-1].get("d") or "")[:10] == date:
        basis = bars[:-1]
    else:
        basis = list(bars)
    if len(basis) < 20:
        return {"action": None, "source": None, "why": "基准日线不足"}
    atr_v = R.atr14(basis)
    prev = basis[-1]["c"]
    res = P.eval_ash_intraday(mins5, code, atr_v, prev, basis, account=account)
    act = (res or {}).get("action") if isinstance(res, dict) else None
    last_px = float(mins5[-1]["c"]) if mins5 else None
    if act and last_px is not None and act.get("stop") is not None and last_px <= float(act["stop"]):
        res = {"action": None, "source": None, "why": "通道触发后现价已到止损，旧动作作废"}
    if isinstance(res, dict):
        res["channel_basis_date"] = str(basis[-1].get("d") or "")[:10]
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description="盘中临时决策：计划 + 分时 + 现价盈亏比")
    ap.add_argument("code")
    ap.add_argument("--entry", type=float, default=None)
    ap.add_argument("--stop", type=float, default=None)
    ap.add_argument("--target", type=float, default=None)
    ap.add_argument("--cap", type=float, default=None,
                    help="买入上限；默认取 R>=1.5 与昨收+2%% 的更严者")
    ap.add_argument("--cap-tol", type=float, default=None,
                    help="买入上限容差（绝对价）；cap 上方该幅度内仍视为计划内买点")
    ap.add_argument("--cap-tol-pct", type=float, default=None,
                    help="买入上限容差（百分比，如 2 表示 2%%；默认 2%%）；"
                         "cap 上方该幅度内仍视为计划内")
    ap.add_argument("--plan", default=None, help="analysis.json，从中读挂单/止损/目标")
    ap.add_argument("--notes", default=None, help="notes.json，可覆盖 open_playbook")
    ap.add_argument("--asof", default=None, help="回放时刻 HH:MM")
    ap.add_argument("--account", type=float, default=None)
    ap.add_argument("--risk-scale", type=float, default=1.0,
                    help="情绪缩放，极弱可传 0.25")
    ap.add_argument("--stage", type=int, default=None, choices=(1, 2, 3, 4),
                    help="分步试仓档位 1~4（老罗 2026-11-24 L1）：按 40/30/20/10 "
                         "缩放单笔风险预算。等价于 --risk-scale 0.4/0.3/0.2/0.1，"
                         "只是便利映射；不改任何买卖判定，与 --risk-scale 同性质。"
                         "完整分档买价/股数见报告「趋势转换分步试仓」卡片。")
    ap.add_argument("--no-pulse", action="store_true",
                    help="兼容旧命令，盘中默认不取指数")
    ap.add_argument("--no-lifecycle", action="store_true",
                    help="关闭均线生命周期方向闸（默认开：日线50/150/200+周线10/30/40"
                         "双确认阶段2才放行做多，冲突以新规则为主）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quality", action="store_true",
                    help="接入标的质量闸（默认关！老罗 2026-10-09 14:26 定调："
                         "盘中纯看技术面+K线形态+资金流向，基本面由老罗在完整报告时判断）")
    ap.add_argument("--quality-strict", action="store_true",
                    help="质量闸严格模式：允许否决（需同时给 --quality；"
                         "默认只提示+降权）")
    ap.add_argument("--brief", action="store_true", help="只答能否买及当前价格范围")
    ap.add_argument("--ema", type=int, choices=(9, 21), help="指定回踩均线并启用15分钟确认")
    ap.add_argument("--pullback15", action="store_true", help="实时追加 EMA9/21 收回后突破确认，可用自动计划")
    args = ap.parse_args(argv)

    # 1) 取数（自动计划也需要分钟序列 / 昨收，故先取）
    try:
        t0 = time.perf_counter()
        day = load_day_fast(args.code)
        if args.asof:
            day = truncate_day(day, args.asof)
        summary = summarize(day)
        fetch_ms = (time.perf_counter() - t0) * 1000.0
    except Exception as e:
        print("取数失败: %s" % e)
        return 3
    if summary is None:
        print("没有分时")
        return 3

    # 2) 解析 entry/stop/target（--plan < --entry/--stop 显式 < 自动计划）
    plan_src = ""
    chase, zone_hi = None, None          # ★ 全修②：追价授权 / 并列向上档
    atr_extension = None
    # ★ 2026-11-11 防守：日 K 一次取数，ATR 与 ATR 延伸闸共用同一份，
    #   不增加盘中网络请求；延伸闸靠它在无 --plan 路径兜底自算、堵住禁开绕过。
    daily_bars = _cn_daily_bars(args.code)
    atr_v = _cn_atr14(args.code, bars=daily_bars)
    pb_plan = None
    if args.plan:
        p = plan_from_files(args.plan, args.notes)
        if p.get("blocked") and args.entry is None:
            print(p["blocked"])
            return 2
        entry = args.entry if args.entry is not None else p["entry"]
        stop = args.stop if args.stop is not None else p["stop"]
        target = args.target if args.target is not None else p["target"]
        cap = args.cap if args.cap is not None else p["cap"]
        chase, zone_hi = p.get("chase"), p.get("zone_hi")
        atr_extension = p.get("atr_extension")
        plan_src = "计划文件 %s" % args.plan
    elif (args.ema or args.pullback15) and (args.entry is None or args.stop is None):
        from gates.pullback_live import auto_live
        pb_plan = auto_live(day, daily_bars, "CN", args)
        if pb_plan is None:
            return 2
        entry, stop, target, cap, atr_v = (pb_plan[k] for k in ("entry", "stop", "target", "cap", "atr"))
        plan_src = "动态EMA%d 回踩突破 %.2f 止损 %.2f 目标 %.2f" % (pb_plan["ema"], entry, stop, target)
    elif args.entry is not None and args.stop is not None:
        entry, stop, target, cap = args.entry, args.stop, args.target, args.cap
        plan_src = "显式参数"
    else:
        # 纯代码自动计划（对齐美股 us_session_decide）：无 --plan / 无 --entry 时
        # entry=现价，stop=近 N 分低点，target=近 N 分高点，cap 留空交 decide 算。
        ap_plan = auto_plan_cn(day["minutes"], args.code, day.get("pre"), atr=atr_v,
                               session_date=day.get("date"))
        entry, stop, target, cap = (ap_plan["entry"], ap_plan["stop"],
                                    ap_plan["target"], ap_plan["cap"])
        plan_src = ("自动计划(无--plan)：entry=现价 %.2f，stop=近%d分低点/≥%g×ATR %.2f，"
                    "target=%s %.2f" % (entry, AUTO_LOW_N, T1_MIN_RISK_ATR, stop,
                                        ap_plan.get("target_src") or "日线结构阻力", target))

    if pb_plan is None and (args.pullback15 or args.ema):
        from gates.pullback_live import live_check
        if args.asof or getattr(args, "asof_date", None):
            print("不买" if args.brief else "15m确认仅实时使用")
            return 3
        try:
            confirmation = live_check(day, daily_bars, "CN", entry, stop, target, cap, args.ema)
            if not args.brief and not args.json:
                print("15m确认", confirmation)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            if args.brief and str(exc).startswith("等突破"):
                print("不买，" + str(exc))
            else:
                print("不买" if args.brief else "不买 · 15m未通过 " + str(exc))
            return 2

    if entry is None or stop is None:
        print("无法解析 entry/stop（计划文件缺字段且未给 --entry/--stop）")
        return 3
    if float(entry) <= float(stop):
        print("挂单价必须高于止损")
        return 3

    # --cap-tol-pct 以「百分比」为单位（如 2 表示 2%），内部转比例；
    # --cap-tol 以「绝对价」为单位，转比例 = tol/abs(cap)。
    cap_tol_pct = (args.cap_tol_pct / 100.0) if args.cap_tol_pct is not None else None
    if args.cap_tol is not None and cap is not None:
        cap_tol_pct = args.cap_tol / float(cap)

    # ★ 分步试仓档位（老罗 2026-11-24 L1）：--stage 只缩放风险预算，不碰买卖判定。
    #   权重 40/30/20/10 与 gates/staged_entry.WEIGHTS 同源；这里内联避免盘中取数链
    #   多 import 一个模块（纯常量，无副作用）。与用户 --risk-scale 相乘后再走
    #   quality/pulse 的 min 缩仓，口径一致。
    stage_weight = None
    if args.stage is not None:
        stage_weight = (0.40, 0.30, 0.20, 0.10)[args.stage - 1]

    t1 = time.perf_counter()
    quality = None
    if args.quality:
        try:
            from gates import quality_gate
            quality = quality_gate.assess(args.code, analysis_path=args.plan,
                                          spot=float(summary["last"]["c"]),
                                          strict=args.quality_strict)
        except Exception as e:                      # 质量闸不得因自身故障挡住决策
            quality = {"level": "unknown", "scale": 1.0,
                       "blocks": [], "notes": ["质量闸异常：%s" % e], "facts": {}}
    if atr_extension is None and not daily_bars:
        # ★ 2026-11-11 防守：日 K 取不到时也让「延伸闸算不了」可见，
        #   绝不静默放行（「禁止静默软否决」的镜像：禁止静默漏检）。
        try:
            from gates.atr_extension import assess as _ext_assess
            atr_extension = _ext_assess(None, None, None, skip_reason="无日线（取数失败）")
        except Exception:
            atr_extension = None
    _eff_risk = args.risk_scale * (stage_weight if stage_weight is not None else 1.0)
    d = decide(
        day, summary, entry, stop, target,
        cap=cap, account=args.account, risk_scale=_eff_risk,
        quality=quality, cap_tol_pct=cap_tol_pct, atr=atr_v,
        pulse_enabled=False,
        chase=chase, zone_hi=zone_hi,       # ★ 全修②
        daily_bars=daily_bars,              # ★ 延伸闸兜底自算数据源（2026-11-11）
        atr_extension=atr_extension,
    )
    if d.get("handoff") and not (args.ema or args.pullback15):
        try:
            ch = channels_for_session(args.code, day, account=args.account)
        except Exception as e:
            ch = {"action": None, "source": None, "why": "通道取数失败：%s" % e}
        d = apply_channel_handoff(d, ch, account=args.account)
    # ★ 2026-12-16 删去「全市场宽度<60% 一律不买」的盘中闸：60 截点移动止盈回测里
    #   宽度与各战法日度均值相关 |r|≤0.12（噪声），且弱宽度并不更差；该闸还会把
    #   未被暂停的战法（流星砸坑等）与显式计划一并拦掉。战法级暂停由 rule123 的
    #   apply_tactic_payoff_gate 管，盘中只按四要件判（AGENTS.md §1b）。
    # ★ 均线生命周期方向主闸（老罗 2026-12-01：日线+周线双确认，冲突以新规则为主）
    #   挂在 decide() 出口而非核心函数，不改现有回归结构；样本不足/异常 ⇒ 放行。
    if not getattr(args, "no_lifecycle", False):
        try:
            from gates.ma_lifecycle import apply_lifecycle_to_session
            d = apply_lifecycle_to_session(d, args.code, daily_bars=daily_bars)
        except Exception:
            pass
    if pb_plan is not None:
        d["pullback15"] = pb_plan
    d["plan_src"] = plan_src
    if stage_weight is not None:
        d["stage"] = args.stage
        d["stage_weight"] = stage_weight
        d["risk_scale_base"] = args.risk_scale
    decide_ms = (time.perf_counter() - t1) * 1000.0
    d["elapsed_ms"] = round(fetch_ms + decide_ms, 1)
    d["fetch_ms"] = round(fetch_ms, 1)
    d["decide_ms"] = round(decide_ms, 1)
    if args.brief and not args.json:
        from gates.session_brief import brief
        print(brief(d, "CN", CHASE_DEV_PCT, LIMIT_NEAR))
        return 0
    if args.json:
        print(json.dumps(d, ensure_ascii=False, default=str))
    else:
        if plan_src:
            print(plan_src)
        print(render(d))
        print("耗时  取数 %.0fms  判定 %.0fms  合计 %.0fms" % (
            fetch_ms, decide_ms, fetch_ms + decide_ms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
