#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""us_short_watch.py —— 美股固定标的 · 做空决策卡（一键多票）

★ 适用范围（老罗 2026-10-31 定）：**只做美股固定标的**。
  A 股没有融券、美股不用融资（也没有融资额度）⇒ **做空只能走反向ETF入场**
  （买 SNDQ = 空 SNDK）。因此本脚本只处理「正股 → 反向ETF」这条链路。

用法
----
    python gates/us_short_watch.py                      # 默认固定标的池，一屏输出
    python gates/us_short_watch.py SNDK MU              # 临时指定（覆盖池）
    python gates/us_short_watch.py --json              # 结构化（给脚本/Agent）
    python gates/us_short_watch.py --pool my.json      # 自定义标的池

输出 = 每票一段**作战方案**（老罗 2026-10-31 定：「以后我会这样问 或者定时跑
    然后直接出作战方案 点位 盈亏比 推荐/不推荐」）：
    ① 背景层（形态 / 成立日 / 年龄 / 成熟度 / 是否仍有效）
    ② 进场层（入场点位 / 止损 / 目标 / **盈亏比** / 触发模板）
    ③ 落地层（**反向ETF 可执行价**：买点 / 止损 / 目标 / 杠杆倍数）
    ④ **推荐 / 不推荐** 结论 + 理由
    末尾给「今日可做空清单」与「今日盯盘清单」。

★ 判定口径（**已按校准实证固化**，见 bt_us_short_calib_2026-10-31.py）：
    · 波段内（顶部形态已破位）才给入场信号 —— 见顶前做空超额 -7.55%，是负期望；
    · 背景年龄 ≤ 10 根（越晚进场越差）；
    · 目标截断 2R、同票冷却 5 根、止损 = 信号棒高 + 0.30×ATR。
    ⚠ 盈亏比只作**参考排序**，不作参与门槛（RR 计算值不代表实际能达成）。

固定标的池：gates/us_short_watchlist.json（可直接编辑增删）
"""
import argparse
import json
import os
import sys

_HERE = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__))))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from gates.us_short import (etf_from_underlying, load_reverse_etf,   # noqa: E402
                            STRUCT_STOP_ATR, DEFAULT_SLEEP_CUTOFF_ET,
                            DEFAULT_15M_RISK_PCT, FLATTEN_NOTE,
                            build_15m_exec_plan, fetch_15m_bars)
# ★ 2026-11-16：夜盘现价统一校准（Tiingo 24x5）；日线 bars 不碰，只换 spot。
from gates.us_overnight import refine_night_spot               # noqa: E402
from levels import levels_from_bars                                # noqa: E402
from us_short import min_entry_for_rr                              # noqa: E402
from top_patterns import detect_head_shoulders_top                  # noqa: E402
from top_shapes import bearish_context, ctx_grade                  # noqa: E402
from gates.us_utad_short import (                                  # noqa: E402
    SHORT_WATCH_EXCLUDE, analyze_short_setup, filter_short_watch,
)

POOL_PATH = os.path.join(_HERE, "us_short_watchlist.json")
DEFAULT_POOL = ["SNDK", "MU", "SKHY", "SOXX", "AMD", "ANT"]


def load_pool(path=None):
    p = path or POOL_PATH
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f) or {}
        lst = cfg.get("symbols") if isinstance(cfg, dict) else None
        if lst:
            return filter_short_watch(lst)
    return filter_short_watch(DEFAULT_POOL)


def _bounce_rejected(last, cands, zone_low=None, zone_high=None):
    """反抽必须先摸到入场区、再收回去。只摸到不算拒绝。没有反抽候选时返回 None。"""
    if not last:
        return None
    high = last.get("h")
    close = last.get("c")
    if high is None or close is None:
        return None
    saw = False
    touch = zone_low
    reject_below = zone_high
    for name, entry, _stop in cands or []:
        if "反抽" not in str(name) or entry is None:
            continue
        saw = True
        lvl_touch = float(touch) if touch is not None else float(entry)
        lvl_reject = float(reject_below) if reject_below is not None else float(entry)
        if float(high) + 1e-9 >= lvl_touch and float(close) < lvl_reject - 1e-9:
            return True
    if saw:
        return False
    return None


def one_card(sym, pairs, allow_night=True, cutoff_et=None):
    """单票决策卡。返回 dict（任何异常都收敛成 error 字段，不中断整屏）。

    `allow_night=False`（--asof 回放）禁用夜盘实时价，避免实时报价污染历史窗口。
    """
    import rule123 as R
    try:
        bars, spot, _meta = R.bars_from_us(sym)
    except Exception as e:
        return {"sym": sym, "error": "%s: %s" % (type(e).__name__, e)}
    # ★ 夜盘实时参考价校准（日线结构/ATR 不动）；无报价 ⇒ quote_fresh=False
    #   ⇒ actionable() 拒进「今日可做空」，只在盯盘/计划区展示。
    spot, _meta = refine_night_spot(sym, spot, _meta, allow=allow_night)
    if len(bars) < 60:
        return {"sym": sym, "error": "日线不足 %d 根" % len(bars)}
    lv = levels_from_bars(bars)
    ref_close = bars[-1]["c"]                       # 昨收：ETF 换算 und_ref 固定用昨收
    live = spot if spot is not None else ref_close   # 现价（夜盘/盘前 spot；收盘=昨收）—— 与 us_short 锚价一致，消除同票数字漂移
    hs = detect_head_shoulders_top(bars, ma50=lv.get("ma50"))
    ctx = bearish_context(bars)
    # ── ★ ① 主决策（裸K结构位，**口径唯一真源** plan_levels，与 us_short.py 同源）──
    from gates.us_short import (NOISE_ATR, STRUCT_STOP_ATR, plan_levels,
                                rr_ratio, short_objectives)
    anchor = live                                     # 结构位锚 = 现价（与 us_short 的 spot 一致）
    pl = plan_levels(bars, anchor, STRUCT_STOP_ATR, lv=lv)
    atr = pl["atr"]
    main_cands = []
    rebound = pl.get("rebound", pl["s_broken"])
    zone_low = pl.get("zone_low")
    zone_high = pl.get("zone_high", rebound)
    zone_valid = bool(pl.get("zone_valid"))
    bounce_stop = pl["stop"]
    if bounce_stop is None or bounce_stop <= rebound:
        bounce_stop = rebound + STRUCT_STOP_ATR * atr
    if pl["broken"]:
        main_cands.append(("破位延续空", anchor, pl["stop"]))
        main_cands.append(("反抽阻力不过空", rebound, bounce_stop))
    else:
        main_cands.append(("反抽阻力不过空", rebound, bounce_stop))
    rr_ladder = []
    t1, t2 = pl["t1"], pl["t2"]
    for rr in (3.0, 2.5, 2.0, 1.5, 1.0):
        e = min_entry_for_rr(rr, t1, pl["stop"])
        rr_ladder.append((rr, e))
    # ── ★ 日内追跌档（老罗手法：跌势成立顺势做，止损=前一日低点）──
    #   ⚠ 实证（bt_us_short_trend_2026-10-31.py，270 笔 13:00 平仓）：
    #     反抽不过 = +6.56%／胜率 91.3%（肥）；**跳空低开就追 = −0.47%／胜率 45%（亏）**
    prev_low5 = min(b["l"] for b in bars[-6:-1]) if len(bars) > 6 else None
    # ── ★ 深跌反抽（**实时**，老罗手法：夜盘/盘前跌深 → 反抽 → 进）──
    #   ⚠ 日线回测实证（bt_us_short_trend_2026-10-31.py 邻近口径）：
    #     「跌深」本身无 alpha（次日 ≥20% 占 0%）⇒ 它不是信号，是**执行位置**。
    #   ⇒ 本档只做**执行提示**：现价已跌透 ⇒ 给出「反抽到 X% 就进」的触发带 + ETF 价 + 止损参考。
    #   ⚠ 出场由老罗自己决定（「我什么时候平仓就是我自己看着办」）⇒ 系统不设平仓时点。
    deep = None
    cur = live                                       # 同票现价（spot 或昨收），与锚价一致
    cur_pct = (cur / ref_close - 1.0) * 100.0
    if cur_pct <= -DEEP_D:
        trig_pct = -DEEP_R
        trig_px = ref_close * (1 + trig_pct / 100.0)
        deep = {"cur": cur, "cur_pct": cur_pct,
                "trig_px": trig_px, "trig_pct": trig_pct,
                "stop_ref": prev_low5,
                "note": "已跌 %.1f%%（≥%.0f%%）⇒ 反抽到 %.1f%%（%.2f）后等拒绝，触及不是进场"
                        % (cur_pct, DEEP_D, trig_pct, trig_px)}
    chase = []
    if ctx and ctx.get("alive") and prev_low5:
        for lvl, nm in ((pl.get("rebound", pl["s_broken"]), "反抽阻力不过"), (pl["r1"], "反抽R1不过")):
            # ⚠ 只留**距现价 ≤1.5×ATR** 的反抽位：太远的反抽（如 +24%）当日摸不到，
            #   报了也是噪音（老罗：一屏干净、别看无效档）。
            if lvl > anchor and (lvl - anchor) <= 1.5 * atr:
                stop = lvl + (0.30 * atr if atr else 0)
                if stop > lvl:
                    chase.append((nm, lvl, stop))
    grade, score = ctx_grade(ctx) if ctx else ("无背景", 0)
    # 背景下入场信号（最新一笔）
    from gates.reverse_kline_short import scan_reversal_kline
    # ⚑ 走**校准固化口径**：波段内（背景已破位）+ 目标截2R + 同票冷却5根
    sigs, _h, _supp = scan_reversal_kline(bars, from_date=None, lv=lv, hs=hs,
                                           atr=lv["atr14"], ctx_only=True)
    sig = None
    for s in reversed(sigs):
        if s.get("ctx_age") is not None and s["ctx_age"] >= 0:
            sig = s
            break
    last = bars[-1]
    # ★ 信号距今多少根（新鲜度）—— 旧信号不再推荐
    sig_age = None
    if sig is not None:
        try:
            j = [k for k, b in enumerate(bars) if b["d"] == sig["date"]]
            if j:
                sig_age = len(bars) - 1 - j[0]
        except Exception:
            sig_age = None
    card = {
        "sym": sym, "date": last["d"], "close": live,
        # ★ 2026-11-16 夜盘数据（无实时报价 ⇒ actionable 拒进「今日可做空」）
        "quote_fresh": bool(_meta.get("quote_fresh", True)),
        "quote_note": _meta.get("quote_note") or "",
        "spot_source": _meta.get("spot_source"),
        "night_quote": _meta.get("night_quote"),
        "session": _meta.get("session"),
        "ref_close": ref_close,                       # 昨收：ETF 换算 und_ref 固定用昨收（与 close=live 解耦）
        "sig_age": sig_age,
        "mode": "破位结构空" if pl["broken"] else "反抽结构空",
        # 主 RR / 门槛 / 临界表一律 T1 口径；T2/R2 同源展示，不得用远目标凑过 1.5R。
        "main_cands": [
            dict(name=n, **short_objectives(e, cs, t1, t2),
                 **({"zone_low": zone_low, "zone_high": zone_high,
                     "zone_valid": zone_valid} if "反抽" in n else {}))
            for (n, e, cs) in main_cands
        ],
        "zone_low": zone_low, "zone_high": zone_high, "zone_valid": zone_valid,
        "rebound": rebound,
        "rr_ladder": rr_ladder,
        "s_broken": pl["s_broken"], "r1": pl["r1"], "t1": pl["t1"], "t2": pl["t2"],
        "atr": atr,
        "chase": [{"name": n, "entry": e, "stop": st} for (n, e, st) in chase],
        "deep": deep,
        "ctx_name": (ctx or {}).get("name"),
        "ctx_fallback": bool((ctx or {}).get("fallback")),
        "ctx_break": (ctx or {}).get("break_level"),
        "ctx_start_d": (ctx or {}).get("start_d"),
        "ctx_age": (ctx or {}).get("age_bars"),
        "ctx_grade": grade, "ctx_score": score,
        "ctx_alive": bool((ctx or {}).get("alive")),
        "levels_estimated": bool(pl.get("levels_estimated")),
        "bounce_rejected": _bounce_rejected(
            last, main_cands, zone_low=zone_low, zone_high=zone_high),
        "signal": None, "etf": None,
        "m15_exec": None,
    }
    cutoff = cutoff_et or DEFAULT_SLEEP_CUTOFF_ET
    try:
        import account_config as AC
        acct = float(AC.load().get("us_account") or 5000)
    except Exception:
        acct = 5000.0
    etf_ref_px = None
    pair = pairs.get(sym, {})
    try:
        m15_bars = fetch_15m_bars(sym)
        card["m15_exec"] = build_15m_exec_plan(
            sym, pl, bars_15m=m15_bars, cutoff_et=cutoff,
            live_px=live, account=acct, risk_pct=DEFAULT_15M_RISK_PCT,
            lev=float(pair.get("lev") or 2.0),
            etf_entry=None, cash=acct)
    except Exception as e:
        card["m15_exec"] = {
            "state": "no_data", "reason": "15m 取数失败：%s" % e,
            "flatten_note": FLATTEN_NOTE, "cutoff_et": cutoff,
        }
    if sig:
        card["signal"] = {
            "date": sig["date"], "templates": sig.get("templates"),
            "entry": sig["entry"], "stop": sig["stop"], "target": sig["target"],
            "rr": sig.get("rr"), "ctx_age": sig.get("ctx_age"),
            "ctx_grade": sig.get("ctx_grade"), "resist": (sig.get("resist") or ("-",))[0],
            "rr_capped": bool(sig.get("rr_capped")),
            "target_raw": sig.get("target_raw"),
        }
    # ── ★ 旁证字段（非主决策；主决策统一看上方 main_cands ①主决策）──
    #   下列仅作仓位/极限目标参考提示，不进入推荐判定、不产生第二套价。
    # ⚑ #5 修复：structural_levels 返回 (lows, highs)；原 `_i2, s_lows` 误把 highs 赋给
    #    s_lows ⇒ 远目标 target_far 取到摆动高点（只伤远目标）。现改为正确解包。
    try:
        from levels import structural_levels
        _lows, _highs = structural_levels(bars)
        _down = sorted([px for (_, px) in _lows if px < anchor * 0.999], reverse=True)
        target_far = _down[0] if _down else None      # 极限目标（下方最近结构支撑，仅参考）
    except Exception:
        target_far = None
    # 风险占现价比例（来自主决策首档，用于仓位：单笔风险预算 1.5%）
    _mc = card.get("main_cands") or []
    _cd0 = _mc[0] if _mc else None
    risk_pct = ((_cd0["stop"] - _cd0["entry"]) / _cd0["entry"] * 100.0
                if _cd0 and _cd0["entry"] else None)
    # 追空提示（**不否决**，只提示）：现价相对信号入场价已跌多少
    chased_pct = ((anchor / sig["entry"] - 1.0) * 100.0
                  if (sig and sig.get("entry") and anchor) else None)
    # 日内振幅参考
    day_range_pct = ((last["h"] - last["l"]) / last["c"] * 100.0
                     if last.get("c") else None)
    card["target_far"] = target_far
    card["risk_pct"] = risk_pct
    card["chased_pct"] = chased_pct
    card["day_range_pct"] = day_range_pct
    try:
        # 短空标签只在 UTAD 检出时出现；汇合字段保留作诊断，不单独高亮。
        card["utad_short"] = analyze_short_setup(bars)
    except Exception as e:                          # noqa: BLE001
        card["utad_short"] = {"error": "%s: %s" % (type(e).__name__, e)}

    # 反向ETF 可执行价
    pair = pairs.get(sym, {})
    etf_code = (pair.get("etf") or "").upper()
    lev = pair.get("lev")
    if etf_code and lev:
        try:
            eb, _s, _m = R.bars_from_us(etf_code)
            etf_ref = eb[-1]["c"]
            etf_ref_px = _s or etf_ref
            und_day = str(last.get("d") or "")[:10]
            etf_day = str(eb[-1].get("d") or "")[:10]
            card["etf"] = {"code": etf_code, "lev": lev, "ref": etf_ref,
                           "ref_date": etf_day, "und_date": und_day,
                           "quote_basis": bool(etf_ref) and bool(und_day) and und_day == etf_day}
            m15 = card.get("m15_exec") or {}
            if m15.get("state") == "confirmed" and m15.get("entry") and m15.get("stop"):
                from gates.us_short import size_short_etf_fixed_risk
                und_ref = card.get("ref_close") or live
                etf_entry = etf_from_underlying(
                    m15["entry"], und_ref, etf_ref, lev)
                m15["etf_entry"] = etf_entry
                m15["etf_stop"] = etf_from_underlying(
                    m15["stop"], und_ref, etf_ref, lev)
                m15["size"] = size_short_etf_fixed_risk(
                    acct, DEFAULT_15M_RISK_PCT, m15["entry"], m15["stop"],
                    lev, etf_entry=etf_entry, cash=acct)
                card["m15_exec"] = m15
            if sig:
                ref = lv["last_close"]
                card["etf"].update({
                    "entry": etf_from_underlying(sig["entry"], ref, etf_ref, lev),
                    "stop": etf_from_underlying(sig["stop"], ref, etf_ref, lev),
                    "target": etf_from_underlying(sig["target"], ref, etf_ref, lev),
                })
        except Exception as e:
            card["etf"] = {"code": etf_code, "lev": lev, "error": str(e)[:40]}
    else:
        card["etf"] = None

    # ── ★ 推荐 / 不推荐（口径按校准实证固化）──
    # ⚑ 必须在**ETF 换算之后**判定：早期版本在这里算，导致「有ETF价却判无ETF可执行价」
    card["verdict"], card["verdict_reason"] = _verdict(card)
    return card


# ⚑⚑ **2026-10-31 老罗纠正后作废的两个阈值**（我拍脑袋设的，数据不支持）：
#   MAX_BG_AGE = 10    —— 背景年龄硬闸。日内回测 124 笔：晚期26~60 最差(+0.02%)
#                         但**超晚期>60 又回到 +6.26%** ⇒ 年龄**不是单调排序器**，
#                         那个负收益是 SOXX 一只票的锅（3x ETF 噪音）⇒ 闸门作废。
#   MAX_SIG_AGE = 3    —— 信号新鲜度硬闸。老罗：「盈亏比到位就能做」「难道下跌只能
#                         跌这么多天吗？有的无底洞呢」⇒ 改用**价格口径**判定（见下）。
# ★ 现在的唯一门槛：**用当前价格重算盈亏比，到位就能做**（老罗原则）。
from rr_core import (MIN_RR as MIN_RR_NOW,  # noqa: E402  ★ 全修① 单一真源
                     short_hang_rr_ok, short_hang_entry_gate)
# ★ 深跌反抽档（老罗 2026-10-31：「夜盘开盘 -3%，反抽到 -1% 买进去」）
DEEP_D = 3.0           # 跌深门槛：现价较昨收跌 ≥3%（老罗的 -3%）
DEEP_R = 1.0           # 反抽触发：反抽回到 -1% 就进（老罗的 -1%）
# ⚑ 全修① 清理：此处原有一个 `MIN_RR = 1.0`（「RR 只作参考排序门槛」），
#   全文件无人使用，却与 rr_core.MIN_RR=1.5 同名不同值 —— 正是「两套口径混回一屏」
#   的隐患。现在门槛只有一个：MIN_RR_NOW（= rr_core.MIN_RR）；排序由 RR 大小直接比，
#   不需要另设 1.0 下限。


def _verdict(c):
    """给出「推荐 / 不推荐」结论 + 理由。

    ★★ 老罗 2026-10-31 定（**不设任何拍脑袋的数值阈值**）：
       「做空是**以日内为主**，持仓不会过夜，**盈亏比到位就能做**」
       「虽然晚期肯定没有早期进好」—— 晚期是**排序器**不是闸门
       「难道下跌就只能跌这么多天吗？有的无底洞呢」
       ⇒ 我此前设的「背景年龄 ≤10 根」「信号 ≤3 天」两个闸门**已作废**
         （日内回测 124 笔：晚期26~60 最差 +0.02%，但**超晚期>60 又回到 +6.26%**
           ⇒ 年龄**不是单调排序器**；那个负收益是 SOXX 一只票的锅，不是年龄的锅）。

    ⇒ 2026-11-01 Grok 复核修正 #2：推荐徽章由**主决策结构空点 RR≥1.5** 驱动。

    ⇒ 2026-11-05 深度 review 修（docstring 与实现自相矛盾）：必须区分两分法 ——
       · **战法准入 = 标的级结构前提，可硬否决**：有没有顶部破位背景（没见顶
         做空 = 抢跑，见顶前超额 −7.55%）、背景是否仍成立（价格重回触发位
         上方 = 结构坏）。这属于老罗铁律里「顶部确认 / 结构坏」的标的级否决，
         **不是「旁证」**，改前 docstring 把二者混为一谈。
       · **旁证 = 只排序不否决**：顶部形态的**类型 / 强度 / 年龄**、大背景强弱、
         反转K线信号、极限目标、止损占现价、较信号价追空幅度。
       · **硬约束**：结构空点未达可挂口径（RR<1.5，且不满足接近 1.5 的反抽空，且正股到 T1 不足 3% 或 RR<0.80）、无反向 ETF 映射（无法落地）。
       按老罗铁律保留 ①② 硬闸，只把口径写对，不擅自放行「未见顶就做空」。
    """
    if str(c.get("sym") or "").upper() in SHORT_WATCH_EXCLUDE:
        return "不推荐", "SPCX 不在做空观察池"
    if c.get("error"):
        return "不推荐", "取数/数据问题：" + c["error"]
    # 战法准入①（标的级结构前提，非旁证）：顶部破位确认 —— 否则做空=抢跑
    if not c.get("ctx_name"):
        return "不推荐", "无顶部破位背景 ⇒ 尚未见顶，做空是抢跑（校准：见顶前超额 -7.55%）"
    # 战法准入②（标的级结构坏）：背景失效 = 下跌结构被破坏
    if not c.get("ctx_alive"):
        return "不推荐", "背景已失效（价格重回颈线/触发位上方）⇒ 下跌波段可能已结束"
    # 硬约束③：结构空点可挂口径 —— RR≥1.5，或反抽接近 1.5，或 RR≥0.80 且正股到 T1≥3%。
    # 2026-11-18：提高容错；两倍杠杆不把 RR 乘 2。不得用 T2 凑。
    cands = c.get("main_cands") or []
    for x in cands:
        if "反抽" in str(x.get("name") or ""):
            x["zone_low"] = c.get("zone_low")
            x["zone_high"] = c.get("zone_high")
            x["zone_valid"] = c.get("zone_valid")
    ok_cands = [x for x in cands
                if short_hang_rr_ok(x.get("rr"), name=x.get("name"),
                                    entry=x.get("entry"), t1=x.get("target1") or x.get("t1"))
                and not ("反抽" in str(x.get("name") or "") and c.get("zone_valid") is False)]
    if not ok_cands:
        rrs = [x["rr"] for x in cands if x.get("rr") is not None]
        best_rr = max(rrs) if rrs else 0.0
        return "不推荐", ("结构空点未达可挂口径（最佳 RR(T1) %.2f；需 ≥1.5，或反抽接近 1.5，或 RR≥0.80 且正股到 T1≥3%%）"
                          % best_rr)
    # 硬闸④：可执行（只做反向ETF）
    etf = c.get("etf") or {}
    if not etf.get("code"):
        return "不推荐", "无反向ETF映射 ⇒ 无法落地（只做反向ETF）"
    if etf.get("error"):
        return "不推荐", "反向ETF无同基准报价，不能用正股价格代替"
    if etf.get("quote_basis") is False:
        return "不推荐", "反向ETF与正股不是同一交易日的报价，不能换算后执行"
    if c.get("levels_estimated"):
        return "不推荐", "结构位来自百分比估计，不是已验证的摆动高低点"
    # ── 排序器：背景年龄（越新越好，只分档不否决；用**当前**背景年龄，信号年龄仅兜底）──
    #   ⚑ 必须用当前背景年龄（波段已成立的时长），不能用信号当时的年龄——
    #     信号是 30+ 天前发的，不等于现在"早"，否则会把老波段误判成"优先"。
    sg = c.get("signal")
    age = c.get("ctx_age")
    if age is None:
        age = (sg or {}).get("ctx_age")
    if age is not None and age <= 10:
        tier = "推荐(优先)"
    else:
        tier = "推荐"
    # ★ 深度 review P1：徽章的「推荐」来自**候选空点 RR**，门槛行的主语是
    #   **现价 vs 临界入场价**。改前同屏「推荐」+「门槛不够」像自相矛盾。
    #   现价未到临界价时如实标「等到位」，明确达标的是候选位，不是现在就做。
    # 现价是否已到可挂入场：反抽空用结构反抽位（接近 1.5 时不再要求 1.5 临界价）；
    # 若候选没有入场价，再回退到 1.5 临界表。
    close = c.get("close")
    at_gate = False
    has_entry = False
    for x in ok_cands:
        e = x.get("entry")
        if e is None or close is None:
            continue
        has_entry = True
        trigger = e
        if "反抽" in str(x.get("name") or "") and x.get("zone_low") is not None:
            trigger = x.get("zone_low")
        if close + 1e-9 >= trigger:
            at_gate = True
            break
    if not has_entry:
        lad = c.get("rr_ladder") or []
        gate = [x for x in lad if abs(x[0] - MIN_RR_NOW) < 1e-9 and x[1] is not None]
        at_gate = bool(gate and close is not None and close >= gate[0][1])
    m15 = c.get("m15_exec") or {}
    m15_state = m15.get("state")
    if m15_state == "cutoff":
        return "盯盘", (m15.get("reason") or "已过截止，不再开新仓") + "｜" + FLATTEN_NOTE
    if m15_state in ("wait_zone", "wait_reject", "no_data", "gap_above", "invalid_zone"):
        label = {
            "wait_zone": "推荐·等到位",
            "wait_reject": "推荐·等15m受阻",
            "no_data": "推荐·等15m受阻",
            "gap_above": "不推荐",
            "invalid_zone": "不推荐",
        }[m15_state]
        why = m15.get("reason") or m15_state
        if label == "不推荐":
            return label, why
        return label, why + "｜" + FLATTEN_NOTE
    if m15_state == "confirmed":
        tier = "推荐(优先)" if (age is not None and age <= 10) else "推荐"
        sz = m15.get("size") or {}
        return tier, ("15m 受阻已确认（可空）入场 %.2f 止损 %.2f ETF %s 股｜%s"
                      % (m15.get("entry") or 0.0, m15.get("stop") or 0.0,
                         sz.get("etf_shares") or 0, FLATTEN_NOTE))
    if not at_gate:
        tier += "·等到位"
    elif c.get("bounce_rejected") is False:
        continuation_ready = False
        for x in ok_cands:
            name = str(x.get("name") or "")
            entry = x.get("entry")
            if "反抽" in name or entry is None or close is None:
                continue
            if close + 1e-9 >= float(entry):
                continuation_ready = True
                break
        if not continuation_ready:
            tier += "·等拒绝"
    # ── 旁证提示（不否决）──
    tips = []
    rp = c.get("risk_pct")
    if rp:
        tips.append("止损占现价%.1f%%（单笔风险预算1.5%% ⇒ 仓位≤%.0f%%）"
                    % (rp, min(100.0, 1.5 / rp * 100.0)))
    tf = c.get("target_far")
    if tf:
        tips.append("极限目标(下方结构支撑) %.2f" % tf)
    ch = c.get("chased_pct")
    if ch is not None and ch < -0.5:
        tips.append("较信号价已跌%.1f%%（追空幅度，只提示）" % ch)
    if age is not None and age > 25:
        tips.append("波段偏老(第%s根)·排序靠后，只提示" % age)
    nm = "/".join((sg or {}).get("templates") or [])[:14]
    return tier, ("波段内(%s·第%s根·%s)%s ｜ **主决策空点 RR≥1.5 达标（候选位）**｜日内不过夜%s"
                  % (c.get("ctx_name"), age, c.get("ctx_grade"),
                     (" + %s 触发" % nm) if nm else "",
                     ("｜" + "；".join(tips)) if tips else ""))


def _fmt_etf_cand(cd, e, ref, er, lev, t1_und=None, t2_und=None):
    """单候选：**ETF 执行价为主**（买/止损/T1/T2），正股入场/止损仅作锚参考。

    门槛只用 T1/R1；T2/R2 同源展示。兼容旧卡缺 target1 时回退 card.t1 或 target。
    """
    t1 = cd.get("target1", t1_und if t1_und is not None else cd.get("target"))
    t2 = cd.get("target2", t2_und)
    r1 = cd.get("rr1", cd.get("rr"))
    r2 = cd.get("rr2", cd.get("rr_far"))
    e_u, s_u = cd["entry"], cd["stop"]
    def rr(v):
        return "—" if v is None else ("%.2f" % v)
    wall = "｜近墙为途中障碍，不是自动止盈"
    if not e.get("code"):
        t1s = "—" if t1 is None else ("%.2f" % t1)
        t2s = "—" if t2 is None else ("%.2f" % t2)
        line = ("%s 买%.2f 止损%.2f T1 %s/R1 %s  T2 %s/R2 %s%s" % (
            cd["name"], e_u, s_u, t1s, rr(r1), t2s, rr(r2), wall))
        if cd.get("zone_low") is not None and cd.get("zone_high") is not None:
            line += "｜入场区 %.2f~%.2f" % (cd["zone_low"], cd["zone_high"])
        return line
    b = etf_from_underlying(e_u, ref, er, lev)
    s = etf_from_underlying(s_u, ref, er, lev)
    t1e = etf_from_underlying(t1, ref, er, lev) if t1 is not None else None
    t2e = etf_from_underlying(t2, ref, er, lev) if t2 is not None else None
    def etf_px(v):
        return "—" if v is None else ("%.4g" % v)
    st = ("%s 买%.4g 止损%.4g T1 %s/R1 %s  T2 %s/R2 %s%s｜正股%.2f/%.2f" % (
        cd["name"], b, s, etf_px(t1e), rr(r1), etf_px(t2e), rr(r2), wall, e_u, s_u))
    zlo, zhi = cd.get("zone_low"), cd.get("zone_high")
    if zlo is not None and zhi is not None:
        ez_hi = etf_from_underlying(zhi, ref, er, lev)
        ez_lo = etf_from_underlying(zlo, ref, er, lev)
        st += "｜正股区 %.2f~%.2f ETF区 %.4g~%.4g" % (
            zlo, zhi, min(ez_hi, ez_lo), max(ez_hi, ez_lo))
    return st



def _hang_gate_px(c):
    """可挂临界入场：结构位已经可挂时等结构入场；否则用放宽后的最低可挂价，再回退 1.5 临界表。"""
    for cd in (c.get("main_cands") or []):
        t1 = cd.get("target1") or cd.get("t1") or c.get("t1")
        stop = cd.get("stop")
        entry = cd.get("entry")
        name = cd.get("name")
        if short_hang_rr_ok(cd.get("rr"), name=name, entry=entry, t1=t1):
            if "反抽" in str(name or "") and cd.get("zone_low") is not None:
                return cd.get("zone_low")
            if "反抽" in str(name or "") and c.get("zone_low") is not None:
                return c.get("zone_low")
            return entry if entry is not None else short_hang_entry_gate(t1, stop, name=name)
        g = short_hang_entry_gate(t1, stop, name=name)
        if g is not None:
            return g
    lad = c.get("rr_ladder") or []
    gate = [x for x in lad if abs(x[0] - MIN_RR_NOW) < 1e-9]
    if gate and gate[0][1] is not None:
        return gate[0][1]
    return None


def brief_line(c):
    """★ 纯文本摘要（贴进对话）：**①主决策=ETF执行价**（你实际下单的价）+ 正股锚 + 旁证。"""
    if c.get("error"):
        return "  %-6s ⚠ %s" % (c["sym"], c["error"])
    v = c.get("verdict") or "?"
    e = c.get("etf") or {}
    ref = c.get("ref_close") or c["close"]
    lev = e.get("lev") or 2.0
    er = e.get("ref") or ref
    etf_now = etf_from_underlying(c["close"], ref, er, lev) if e.get("code") else None
    if e.get("code"):
        head = "%s→%s  正股%-9.2f / ETF%-8.4g  【%s】%s" % (
            c["sym"], e["code"], c["close"], etf_now, v,
            ("  " + c.get("mode", "")) if c.get("mode") else "")
    else:
        head = "%-6s %-9.2f  【%s】%s" % (c["sym"], c["close"], v,
                                          ("  " + c.get("mode", "")) if c.get("mode") else "")
    out = []
    cands = c.get("main_cands") or []
    t1_und, t2_und = c.get("t1"), c.get("t2")
    if cands:
        bits = [_fmt_etf_cand(cd, e, ref, er, lev, t1_und, t2_und) for cd in cands]
        out.append("%s\n           ① 主决策(ETF执行价)：%s" % (head, " ｜ ".join(bits)))
        gp = _hang_gate_px(c)
        if gp is not None:
            # ★ 深度 review P1：门槛行的主语是「现价 vs 临界入场价」，
            #   与徽章的「候选位 RR 达标」不是同一件事，文案必须说清。
            state = ("现价可挂" if c["close"] >= gp else
                     "现价未到·需反抽 +%.1f%%"
                     % ((gp / c["close"] - 1) * 100 if c["close"] else 0))
            if e.get("code"):
                ge = etf_from_underlying(gp, ref, er, lev)
                out.append("            可挂临界入场 ETF ≤ %.4g（正股 ≥ %.2f）｜当前 ETF %.4g / 正股 %.2f → %s"
                           % (ge, gp, etf_now, c["close"], state))
            else:
                out.append("            可挂临界入场 ≥ %.2f（当前 %.2f）→ %s"
                           % (gp, c["close"], state))
    else:
        out.append("%s\n           ① 主决策(ETF执行价)：—" % head)
    # ② 执行位置（**不是信号**）：反抽到位再进，比开盘追更安全
    ch = c.get("chase") or []
    if ch:
        cd = ch[0]
        if e.get("code"):
            be = etf_from_underlying(cd["entry"], ref, er, lev)
            se = etf_from_underlying(cd["stop"], ref, er, lev)
            out.append("            ② 执行位置(ETF)：%s 买%.4g 止损%.4g（正股回抽 %.2f(+%.1f%%)｜止损前低 %.2f）"
                       % (cd["name"], be, se, cd["entry"],
                          (cd["entry"] / c["close"] - 1) * 100 if c.get("close") else 0,
                          cd["stop"]))
        else:
            out.append("            ② 执行位置（非信号）：%s（回抽到 %.2f(+%.1f%%)就进｜止损 前低 %.2f）"
                       % (cd["name"], cd["entry"],
                          (cd["entry"] / c["close"] - 1) * 100 if c.get("close") else 0,
                          cd["stop"]))
    # ②b 深跌反抽实时档（执行位置提示，不是信号）
    dp = c.get("deep")
    if dp:
        etx = ""
        if e.get("code"):
            etx = ("｜**%s 触发价 %.4g**｜止损参考 %.2f"
                   % (e["code"], etf_from_underlying(dp["trig_px"], ref, er, lev),
                      dp["stop_ref"] or 0))
        out.append("            ②b 深跌反抽：%s%s" % (dp["note"], etx))
    m15 = c.get("m15_exec") or {}
    if m15:
        out.append("            ③b 15m：%s — %s｜%s"
                   % (m15.get("state"), m15.get("reason") or "",
                      m15.get("flatten_note") or FLATTEN_NOTE))
    # ④ 旁证一行
    ctx = c.get("ctx_name") or "无"
    age = (c.get("signal") or {}).get("ctx_age")
    _rs = (c.get("verdict_reason") or "").split("｜")[0][:34]
    out.append("            ④ 旁证：背景 %s（%s）｜%s"
               % (ctx, ("信号时第%s根" % age) if age is not None else "未破位", _rs))
    return "\n".join(out)


def line(c):
    """单票作战方案（老罗要的：点位 / 盈亏比 / 推荐与否）。"""
    if c.get("error"):
        return "  %-6s ⚠ %s" % (c["sym"], c["error"])
    out = []
    v = c.get("verdict") or "?"
    vmark = {"推荐": "★推荐", "推荐(优先)": "★★推荐(优先)",
             "推荐·等到位": "☆推荐·等到位",
             "推荐(优先)·等到位": "☆推荐(优先)·等到位",
             "盯盘": "◐盯盘",
             "不推荐": "✗不推荐"}.get(v, ("⚠" + v if v.startswith("谨慎") else v))
    sg = c.get("signal")
    e = c.get("etf") or {}
    ref = c.get("ref_close") or c["close"]
    lev = e.get("lev") or 2.0
    er = e.get("ref") or ref
    out.append("─" * 116)
    out.append("%-6s %-9.2f  (%s)   %s" % (c["sym"], c["close"], c.get("date", "")[:10], vmark))
    # ① 背景层（⚠ 统一用**信号时**的背景年龄 = 进场那一刻；另注当前年龄与信号距今）
    if c.get("ctx_name"):
        sig_age_at = (c.get("signal") or {}).get("ctx_age")
        out.append("   ① 背景  : %s%s（%s 破位｜**信号时第 %s 根**｜现第 %s 根）%s" % (
            c["ctx_name"], " ★兜底" if c.get("ctx_fallback") else "",
            (c.get("ctx_start_d") or "-")[:10],
            sig_age_at if sig_age_at is not None else "-", c.get("ctx_age"),
            "" if c.get("ctx_alive") else "　⚠ 已失效"))
        sa = c.get("sig_age")
        if sa is not None and sa > 0:
            out.append("            ⚠ 入场信号是 %d 个交易日前（%s）⇒ 现价入场属追空，"
                       "看盈亏比与当日可达性再决定" % (sa, (c.get("signal") or {}).get("date")))
    else:
        out.append("   ① 背景  : 无（尚未见顶）")
    # ① 主决策（★ **ETF 执行价为主**，你实际下单的价；正股仅作锚参考）
    cands = c.get("main_cands") or []
    t1_und, t2_und = c.get("t1"), c.get("t2")
    if cands:
        for cd in cands:
            out.append("   ① 主决策(ETF): %s" % _fmt_etf_cand(cd, e, ref, er, lev, t1_und, t2_und))
        gp = _hang_gate_px(c)
        if gp is not None:
            state = ("现价可挂" if c["close"] >= gp else
                     "现价未到·需反抽 +%.1f%%"
                     % ((gp / c["close"] - 1) * 100 if c["close"] else 0))
            if e.get("code"):
                ge = etf_from_underlying(gp, ref, er, lev)
                out.append("            可挂临界入场 ETF ≤ %.4g（正股 ≥ %.2f）｜当前 ETF %.4g / 正股 %.2f → %s"
                           % (ge, gp, etf_from_underlying(c["close"], ref, er, lev),
                              c["close"], state))
            else:
                out.append("            可挂临界入场 ≥ %.2f（当前 %.2f）→ %s"
                           % (gp, c["close"], state))
    else:
        out.append("   ① 主决策(ETF): —")
    # ② 旁证·反转K线信号（**非主决策**：顶部形态/大背景/反转K 均为旁证，不否决）
    if sg:
        out.append("   ② 旁证·反转K: %s ｜ %s ｜ 阻力 %s" % (
            sg["date"], "/".join(sg.get("templates") or []), sg.get("resist")))
        out.append("            信号点位  入场 %.2f ｜ 止损 %.2f ｜ 目标 %.2f ｜ 信号盈亏比 %.2f"
                   % (sg["entry"], sg["stop"], sg["target"], sg.get("rr") or 0))
        if c.get("chased_pct") is not None and c["chased_pct"] < -0.5:
            out.append("            ⚠ 较信号入场价(%.2f)已跌 %.1f%% ⇒ 追空提示（不否决，看主决策盈亏比）"
                       % (sg.get("entry") or 0, c["chased_pct"]))
    else:
        out.append("   ② 旁证·反转K: 无（按主决策结构空点执行即可，不需等信号）")
    # ③ 落地（ETF 执行价已在①主决策给出；此处仅兜底无映射 / 取数失败）
    if not e.get("code"):
        out.append("   ③ 落地  : 无反向ETF映射 ⇒ 无法落地")
    elif e.get("error"):
        out.append("   ③ 落地  : %s 取数失败（%s）" % (e["code"], e["error"]))
    m15 = c.get("m15_exec") or {}
    if m15:
        out.append("   ③b 15m执行: %s — %s" % (m15.get("state"), m15.get("reason") or ""))
        if c.get("zone_low") is not None and c.get("zone_high") is not None:
            out.append("            盯盘区 [%.2f, %.2f]  结构止损仅作次选参考"
                       % (c["zone_low"], c["zone_high"]))
        if m15.get("state") == "confirmed":
            sz = m15.get("size") or {}
            out.append("            可空 入场 %.2f  止损 %.2f（15m高+0.1%%）  ETF买 %s  止损 %s  股数 %s"
                       % (m15.get("entry") or 0.0, m15.get("stop") or 0.0,
                          ("%.4g" % m15["etf_entry"]) if m15.get("etf_entry") else "—",
                          ("%.4g" % m15["etf_stop"]) if m15.get("etf_stop") else "—",
                          sz.get("etf_shares") or 0))
        out.append("            " + (m15.get("flatten_note") or FLATTEN_NOTE))
    # ④ 结论
    out.append("   ④ 结论  : %s — %s" % (v, c.get("verdict_reason") or ""))
    return "\n".join(out)


def actionable(c):
    """可做空判定：只有**现价已到临界入场价**的推荐才进「今日可做空」。

    ⚠ 「谨慎(波段偏老)」/「谨慎(2R日内吃不到)」**不算可做**——但它们是
      **提示**不是**否决**：老罗「晚期肯定没有早期进好」是排序，不是不能做。
      若要放宽，用 --include-caution。
    ★ 深度 review 二次修（2026-11-05）：_verdict 新增「推荐·等到位」表示
      **候选反抽位 RR 达标、但现价还没到临界价**。改前 startswith("推荐")
      把它也算进「今日可做空」，与门槛行「现价未到·需反抽」自相矛盾
      （上一轮双价问题的残留）⇒ 等到位只进盯盘，不进可做空。
    """
    # ★ 2026-11-16 fail-closed：夜盘无实时报价 ⇒ 现价是盘后静态价冒充，
    #   「现价已到临界价」这个判定不成立 ⇒ 不得进「今日可做空」可执行清单。
    #   计划/盯盘照常展示（可用性优先），只是不背书为可执行。
    if not c.get("quote_fresh", True):
        return False
    m15 = c.get("m15_exec") or {}
    if m15 and m15.get("state") != "confirmed":
        return False
    v = str(c.get("verdict") or "")
    return v in ("推荐", "推荐(优先)")


def main():
    ap = argparse.ArgumentParser(description="美股固定标的 · 做空决策卡（一键多票）")
    ap.add_argument("symbols", nargs="*", help="指定 ticker（默认用固定标的池）")
    ap.add_argument("--pool", default=None, help="自定义标的池 JSON")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--brief", action="store_true",
                    help="★ 纯文本摘要（贴进对话用）：每票一段，去掉装饰线")
    ap.add_argument("--asof", action="store_true",
                    help="历史复盘：禁用夜盘实时价（防实时报价污染历史窗口）")
    ap.add_argument("--cutoff", default=DEFAULT_SLEEP_CUTOFF_ET,
                    help="睡前平仓截止（美东 HH:MM，默认 13:00）")
    a = ap.parse_args()

    raw_syms = [s.upper() for s in a.symbols] if a.symbols else load_pool(a.pool)
    skipped = [s for s in raw_syms if s in SHORT_WATCH_EXCLUDE]
    syms = filter_short_watch(raw_syms)
    if skipped:
        print("已排除做空观察池: " + ",".join(skipped))
    pairs = load_reverse_etf()
    cards = [one_card(s, pairs, allow_night=not a.asof, cutoff_et=a.cutoff)
             for s in syms]
    # ★ 夜盘数据横幅：有实时价=合成参考（非可成交盘口）；无=静态价，全部降级为计划
    _stale = [c for c in cards if not c.get("error") and not c.get("quote_fresh", True)]
    if _stale:
        print("⚠⚠ 夜盘无实时报价（%s）⇒ %d 只票的现价是盘后静态价冒充；"
              "下方结论降为**计划/盯价**，不得按当前价进出。"
              "配 TIINGO_TOKEN 或等 04:00 ET 盘前再判。"
              % (_stale[0].get("quote_note") or "数据陈旧", len(_stale)))
    _live = [c for c in cards if (c.get("night_quote") or {}).get("source") == "tiingo_24x5"]
    if _live:
        print("ℹ 夜盘实时参考价已接入（Tiingo 24x5 合成派生，非可成交盘口；"
              "按券商 BOATS 盘口校准）：%s"
              % "、".join("%s %.2f" % (c["sym"], c["close"]) for c in _live))

    if a.json:
        print(json.dumps(cards, ensure_ascii=False, default=str, indent=2))
        return
    if a.brief:
        # ★ 纯文本摘要模式：老罗 2026-10-31 定「只推文本摘要到对话」
        print("【美股做空作战方案】%s（数据 %s）" % (" ".join(syms),
                                                 cards[0].get("date", "")[:10] if cards else ""))
        fresh = [c for c in cards if (c.get("sig_age") == 0)]
        print("★ 今日新信号（当日可入场）：%s"
              % ("、".join("%s(%s)" % (c["sym"], "/".join((c.get("signal") or {}).get("templates") or [])[:8])
                           for c in fresh) if fresh else "无（今日无新反转K线信号 ⇒ 等，或看旧信号的现价赔率）"))
        for c in cards:
            print(brief_line(c))
    else:
        print("=" * 118)
        print("美股固定标的 · 做空作战方案（%s）｜⚠ A股无融券、美股无融资 ⇒ 做空只走反向ETF"
              % " ".join(syms))
        print("=" * 118)
        for c in cards:
            print(line(c))
    ok = [c for c in cards if actionable(c)]
    # ★ 排序键：**背景年龄升序**（刚成立优先）—— 模拟实盘 413 笔：刚成立档
    #   胜率 69.2%、中晚期 46~59% ⇒ 早的先做，这比任何硬闸门都实用。
    def _age_key(c):
        # ★ 与 _verdict 一致：排序用**当前**背景年龄（波段已成立时长），信号年龄仅兜底。
        #   否则老信号（信号时第5根）会把已第28根的老波段误排到"刚成立"前面。
        a = c.get("ctx_age")
        if a is None:
            a = (c.get("signal") or {}).get("ctx_age")
        return a if a is not None else 9999
    ok.sort(key=_age_key)
    # 今日盯盘：背景仍有效（下跌波段中）但今天还不能挂单 ⇒ 等更好入场位 / 等 15m 受阻确认
    #   ★ 2026-12-31：原条件只收 verdict=="不推荐" 或含"等到位"，
    #     「推荐·等15m受阻」(wait_reject / no_data) 两个既不进可做空（m15 未 confirmed）
    #     也不进盯盘 ⇒ 6 只票两榜皆空、从屏幕上整体消失。改成「背景仍活且不在可做空清单」
    #     = 全部留在盯盘，并打印各自 verdict 与理由。
    watch = [c for c in cards if c.get("ctx_alive") and c not in ok]
    watch.sort(key=_age_key)
    print("=" * 118)
    print("【今日可做空】%s" % ("、".join(
        "%s→%s" % (c["sym"], (c.get("etf") or {}).get("code")) for c in ok)
        if ok else "（无）"))
    for c in ok:
        e = c.get("etf") or {}
        ref = c.get("ref_close") or c["close"]
        lev = e.get("lev") or 2.0
        er = e.get("ref") or ref
        cands = c.get("main_cands") or []
        t1_und, t2_und = c.get("t1"), c.get("t2")
        bits = [_fmt_etf_cand(cd, e, ref, er, lev, t1_und, t2_und) for cd in cands]
        print("  %-6s %s" % (c["sym"], " ｜ ".join(bits)))
        if e.get("code"):
            print("        └─ %s（%sx）｜背景 %s 第%s根(%s)"
                  % (e["code"], lev, c["ctx_name"], c["ctx_age"], c["ctx_grade"]))
    if not ok:
        print("  （无：要么背景未成立/已失效，要么结构空点未达可挂口径）")
    print()
    print("【今日盯盘】%s" % ("、".join("%s(%s第%s根)" % (c["sym"], c["ctx_name"], c["ctx_age"])
                                       for c in watch) if watch else "（无）"))
    for c in watch:
        print("  %-6s %s｜%s｜%s — %s"
              % (c["sym"], c["ctx_name"], c["ctx_grade"],
                 c.get("verdict") or "?", (c.get("verdict_reason") or "").split("｜")[0][:46]))
    if not a.brief:
        print()
        print("纪律：① 先看背景（形态破位⇒下跌波段成立）② 背景越新越好（刚成立>早期>中段>晚期）")
        print("      ③ 只在波段内做空、不追跌 ④ 目标截 2R、同票冷却 5 根 ⑤ 可挂：RR≥1.5，或反抽接近 1.5，或 RR≥0.80 且正股到 T1≥3%")
        print("      ⑥ 2倍/3倍反向ETF 当日了结（不留隔夜仓）")

if __name__ == "__main__":
    main()
