#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""us_short.py —— 美股日内做空作战卡

来历（2026-09-24，SNDK 实战定稿）：
  老罗在 MRVL 止损后要做空存储板块（经 SNDQ 等反向 ETF），当日盘前一路下坠
  不给反抽。实战沉淀出三条硬判据：
  ① **反抽空点，不追跌** —— 空点锚 = 跌破的 MA5 / 昨低回抽；入场价越低盈亏比
     单调递减（止损锚与目标位固定时是纯数学），跌破 1.5 门槛线 = 负期望。
  ② **RR 临界入场价** —— 止损锚 S 与目标 T1 固定时，
     `min_entry(RR) = (RR×S + T1) / (1 + RR)`。RR≥1.5 是门槛，不是参考。
  ③ **指标一律走引擎口径** —— Wilder ATR（rule123.atr14）与 SMA（rule123.sma）。
     当日手工用简单均值 ATR 算出 106.42，引擎口径 116.50，止损锚差 9.5% ——
     手算口径已废弃，本脚本是唯一出处。

  ④ **全量裸K重构（2026-10-09，2026-10-10 收紧）** —— 触发/止损/目标全改裸K结构位
     （摆动高低点）。破位=跌破最近结构支撑；止损=收回破位区/阻力上方+0.5×ATR（且
     ≥入场+0.25×ATR）；目标=下一结构支撑。根因：原「反抽MA5不过空」是均值回归模型，
     与趋势派打法错配，且把 MA 当目标会产出虚假支撑/阻力（破位延续空单曾被误判「入场价
     无效」）。参考极简：跌破平台就是空、跌破趋势线就是空。
     ⚑ **纯裸K·不接受任何指标否决（2026-10-10 老罗定）**：均线（含 MA20）与 RSI
     只在展示区出现，**不参与能否空的判定**。RSI 超卖在趋势下跌中会钝化（一直超卖
     一直跌），不是禁空理由；MA20 滞后且不属裸K体系，不作趋势过滤。能否空只取决于
     ①结构是否破位 ②RR≥1.5 ③止损距离≥0.25×ATR。

反向 ETF 方向（务必先读）：
  买入 SOXS/MUZ/SNDQ/SKDD/LITZ/AAOZ **等于做空**标的；在券商下 `sell short` 单 =
  **双倍做多**标的。换算用名义杠杆（默认），实测单日 beta 会漂（9/23 实测
  1.93~1.95x / SOXS 3.11x），可用 --beta 修正。

用法：
  python us_short.py SNDK                     # 结构 + 空点候选 + 临界价表 + 多空地图 + ETF 换算
  python us_short.py SNDK --entry 1761 --stop 1805
                                              # 已持仓：算这笔的 RR / 股数 / 最大亏损
  python us_short.py MU --etf MUZ             # 指定反向工具（默认按映射表）
  python us_short.py SNDK --beta 1.95         # 用实测 beta 替代名义杠杆

股池映射（2026-09-24 配置化）：正股 ↔ 反向ETF 对应关系在 `gates/reverse_etf.json`
的 pairs 里维护（etf/lev 必填，beta/note 可选），加一对就支持一只新票，代码零改动。
无映射时脚本会提示怎么加；内置兜底含 MU/SNDK/SKHY/SOXX/LITE（文件缺失时用）。

多空转换（2026-09-24 老罗追加需求）：
  「在压力位/非常超买处做空，到支撑位平空，站稳支撑则建议做多」→ 输出
  「多空转换地图」：上方压力位=做空参考（反抽站不上才空），
  下方支撑位=平空档（持空单到该位主动减/平）；**支撑位反多的前提是收盘站稳
  （贴均线 <0.25×ATR 需两日确认）**，盘中触碰不算数——与「均线之上才做多」
  同一口径，禁止接下跌中的刀。

返回码：0 正常；2 = 数据不可用。
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import rule123 as R          # noqa: E402  指标只走引擎口径（Wilder ATR / SMA）
from open_playbook import long_grade as OP_GRADE  # noqa: E402  五档与做多同一套
# ★ 2026-11-16：夜盘现价统一校准（Tiingo 24x5）；日线 bars 不碰，只换 spot。
from gates.us_overnight import refine_night_spot  # noqa: E402

# 压力/支撑/RSI/多空转换地图 —— 2026-09-24 抽到独立模块 levels.py
# （A 股 T0 / 缩量回调同样可调，市场无关）。这里 re-export 保持旧调用名可用。
from levels import (NOISE_ATR, RSI_OB, RSI_OS,               # noqa: F401
                    flex_map, levels_from_bars, resistance_levels,
                    rsi14, rsi_stance, support_levels,
                    structural_levels)
# 经典头肩顶做空形态（参考/排序器，非闸门）—— 2026-10-31 老罗给的经典模型图接入
from top_patterns import detect_head_shoulders_top, fmt_hs   # noqa: E402

# 已核实方向与名义杠杆的反向 ETF —— **配置化（2026-09-24）**：真实股池在
# 同目录 `reverse_etf.json`（老罗自行扩充），此处仅留代码内置兜底（文件缺失/损坏时用，
# 保证脚本不至于因为配置问题整个跑不了）。扩充新对前仍须先核 direction/
# 杠杆/成立日——json 的 _readme 字段写了核实清单。
DEFAULT_REVERSE_ETF = {
    "MU": {"etf": "MUZ", "lev": 2.0},
    "SNDK": {"etf": "SNDQ", "lev": 2.0},
    "SKHY": {"etf": "SKDD", "lev": 2.0},
    "SOXX": {"etf": "SOXS", "lev": 3.0},
    "LITE": {"etf": "LITZ", "lev": 2.0},
    "AMD": {"etf": "DAMD", "lev": 2.0},
    "ANT": {"etf": "ANDD", "lev": 2.0},
}
REVERSE_ETF_PATH = os.path.join(HERE, "reverse_etf.json")

_MAP_CACHE = None


def load_reverse_etf(path=None, refresh=False):
    """读 reverse_etf.json 并叠加到内置兜底上（配置优先）。

    返回 {sym: {"etf":…, "lev":…, "beta":…(可选), "note":…(可选)}}。
    文件缺失 → 只用内置兜底；JSON 损坏 / pairs 非法 → ValueError（配置错了
    要人改，不许静默吞掉）。进程内缓存，refresh=True 强制重读。
    """
    global _MAP_CACHE
    p = path or REVERSE_ETF_PATH
    if not refresh and _MAP_CACHE is not None and _MAP_CACHE[0] == p:
        return _MAP_CACHE[1]
    merged = {k: dict(v) for k, v in DEFAULT_REVERSE_ETF.items()}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        pairs = cfg.get("pairs") if isinstance(cfg, dict) else None
        if not isinstance(pairs, dict) or not pairs:
            raise ValueError(f"{p}: 缺少非空 'pairs' 对象")
        for sym, it in pairs.items():
            if not isinstance(it, dict) or not it.get("etf"):
                raise ValueError(f"{p}: pairs.{sym} 缺 'etf' 字段")
            if not isinstance(it.get("lev"), (int, float)) or it["lev"] <= 0:
                raise ValueError(f"{p}: pairs.{sym} 的 'lev' 必须是正数")
            merged[sym.upper()] = {k: v for k, v in it.items() if v is not None}
    _MAP_CACHE = (p, merged)
    return merged

# RR_LADDER / MIN_RR / rr_ratio / min_entry_for_rr 由下方 rr_core re-export 提供
# ★ 裸K重构：结构止损缓冲 = 收回破位区/阻力上方 + N×ATR
# ⚑ 2026-10-10 老罗定：0.50 → **0.30**。根因 = 0.5×ATR 缓冲系统性太宽，凭空把 risk 撑大，
#   把 RR 压到门槛下 ⇒ 天天判「不给过」＝**系统性踏空**（美股盘中做空最大的抱怨）。
#   实证（2026-10-09，4 只存储/半导体）：同一批候选档，0.5ATR 下 SOXX RR 仅 1.39（不合格），
#   改 0.3ATR 后 RR 2.32（合格）；老罗 09:42 @SOXX 564.19 那笔进场后**零回撤**（最高 564.21），
#   0.25~0.3ATR 止损余量足足 4~5 块根本不会扫，RR 可达 2.06~3.01 —— 引擎却因 0.5ATR 判不合格。
# ⚑ 权衡（不是免费午餐）：缓冲越紧 RR 越好看但**被扫概率上升**。实测 SNDK/SKHY 紧止损既合格
#   又不被扫；SOXX/MU 若在「首次触及」时进场会被后续反抽扫掉 —— **晚一步确认反而更稳**。
#   ⇒ 仍需多日回测（对比 0.25/0.30/0.50 的合格数与扫损率）才能定死，当前 0.30 为待验证默认值。
STRUCT_STOP_ATR = 0.30
# 反抽空入场区宽度：上沿=近处结构 rebound，下沿再向下 0.25×ATR。
# 0.20~0.30 网格里 0.25 的合计收益/利润因子最好，且与 NOISE_ATR 同宽。
ZONE_ATR = 0.25


# ────────────────────────────── 纯函数（回归覆盖） ──────────────────────────────
# ★ 全修①：公式/常量收敛到 rr_core 单一真源。
#   做空 rr_ratio 的第二个参数是**目标价**，不再写死 t1 —— 调用方传 T1 就是 T1 口径、
#   传 T2 就是 T2 口径，杜绝「展示用 T2、门槛用 T1」的混用。
from rr_core import (MIN_RR, RR_LADDER, SHORT_BOUNCE_RR_NEAR,  # noqa: E402,F401
                     SHORT_RR_LOOSE, SHORT_T1_MOVE_MIN,
                     short_rr as rr_ratio, min_entry_for_rr,
                     grade as short_grade, short_hang_rr_ok,
                     is_short_bounce_leg, hang_rr_floor,
                     short_hang_entry_gate, short_t1_move_pct)


def etf_from_underlying(und_px, und_ref, etf_ref, lev):
    """反向 ETF 价格：正股涨 x% → ETF 跌 x×lev%（线性近似，日内口径）。"""
    return etf_ref * (1.0 - (und_px / und_ref - 1.0) * lev)


def underlying_from_etf(etf_px, und_ref, etf_ref, lev):
    """反向换算：ETF 价 → 隐含正股价。"""
    return und_ref * (1.0 - (etf_px / etf_ref - 1.0) / lev)


def rebound_entry_zone(zone_high, atr, t1, stop, k=None):
    """反抽空入场区 [zone_low, zone_high]。

    zone_high = 近处结构反抽位。
    zone_low = max(zone_high - k×ATR, T1 可挂门槛价)。
    门槛价来自 short_hang_entry_gate，避免把已经跌穿赔率的价格算进可空区。
    zone_low > zone_high 时无有效区。
    """
    k = ZONE_ATR if k is None else float(k)
    out = {
        "zone_high": zone_high,
        "zone_low": None,
        "zone_valid": False,
        "zone_k": k,
        "hang_gate": None,
        "elastic_low": None,
    }
    if zone_high is None or atr is None or t1 is None or stop is None:
        return out
    try:
        zone_high = float(zone_high)
        atr = float(atr)
        t1 = float(t1)
        stop = float(stop)
    except (TypeError, ValueError):
        return out
    if atr <= 0 or stop <= zone_high or t1 >= zone_high:
        return out
    elastic = zone_high - k * atr
    gate = short_hang_entry_gate(t1, stop, is_bounce=True)
    out["elastic_low"] = elastic
    out["hang_gate"] = gate
    zone_low = elastic
    if gate is not None:
        zone_low = max(zone_low, float(gate))
    out["zone_low"] = zone_low
    if zone_low > zone_high + 1e-12:
        return out
    if not (t1 < zone_low < stop):
        return out
    out["zone_valid"] = True
    return out


def in_rebound_zone(live, zone_low, zone_high=None):
    """现价是否已进入反抽空区。高于上沿仍算到位，低于下沿才是等到位。"""
    if live is None or zone_low is None:
        return False
    return float(live) + 1e-9 >= float(zone_low)


def conservative_zone_fill(open_px, high_px, zone_low, zone_high):
    """日线保守成交：开盘已在区内按开盘价；否则从下方摸到下沿按 zone_low。

    开盘已高于上沿视为跳空越过结构，不当反抽成交。
    """
    if None in (open_px, high_px, zone_low, zone_high):
        return None
    o, h = float(open_px), float(high_px)
    zlo, zhi = float(zone_low), float(zone_high)
    if zlo > zhi + 1e-12:
        return None
    if o > zhi + 1e-12:
        return None
    if zlo - 1e-12 <= o <= zhi + 1e-12:
        return o
    if o < zlo - 1e-12 and h + 1e-12 >= zlo:
        return zlo
    return None


def point_rebound_fill(open_px, high_px, rebound):
    """单点反抽成交：开盘在结构下、最高价触及后按 rebound 成交。"""
    if None in (open_px, high_px, rebound):
        return None
    o, h, lvl = float(open_px), float(high_px), float(rebound)
    if o < lvl - 1e-12 and h + 1e-12 >= lvl:
        return lvl
    return None


def zone_stop(zone_high, atr, stop_atr=STRUCT_STOP_ATR, entry=None):
    """止损钉在 zone_high 上方；实际入场再受 NOISE_ATR 下限约束。"""
    if zone_high is None or atr is None:
        return None
    st = float(zone_high) + float(stop_atr) * float(atr)
    if entry is not None and st > float(entry):
        st = max(st, float(entry) + NOISE_ATR * float(atr))
    return st


# ── 反抽进区 + 15m 受阻确认 + 15m 高点极小止损 + 不隔夜睡前平 ──
# 回测胜出档：bt_us_short_day --intraday-flat。实盘与回测共用下面这些函数。
ET_TZ = ZoneInfo("America/New_York")
SH_TZ = ZoneInfo("Asia/Shanghai")
REJECT_STOP_BUF = 0.001
DEFAULT_SLEEP_CUTOFF_ET = "13:00"
CLOSE_CUTOFF_ET = "16:00"
DEFAULT_15M_RISK_PCT = 0.01
FLATTEN_NOTE = "不隔夜，睡前（默认 13:00 ET / 上海约 02:00）前平仓"


def parse_hhmm(txt):
    hh, mm = str(txt).split(":")
    return int(hh), int(mm)


def infer_stamp_tz(bars_15m):
    """根据各日第一根 15m 的时刻判断缓存时区。"""
    firsts = {}
    for b in bars_15m or []:
        raw = str(b.get("d") or "")
        day, tm = raw[:10], raw[11:16]
        if not day or not tm:
            continue
        if day not in firsts or tm < firsts[day]:
            firsts[day] = tm
    if not firsts:
        return timezone.utc
    counts = {}
    for tm in firsts.values():
        counts[tm] = counts.get(tm, 0) + 1
    common = max(counts, key=counts.get)
    if common.startswith("09:3") or common.startswith("9:3"):
        return ET_TZ
    if common[:2] in ("21", "22"):
        return SH_TZ
    return timezone.utc


def bar_et_datetime(bar, stamp_tz=None):
    raw = str(bar.get("d") or "")
    dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    tz = stamp_tz or timezone.utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(ET_TZ)


def normalize_15m_to_et(bars_15m):
    tz = infer_stamp_tz(bars_15m)
    out = []
    for b in bars_15m or []:
        nb = dict(b)
        et = bar_et_datetime(b, tz)
        nb["d"] = et.strftime("%Y-%m-%d %H:%M")
        out.append(nb)
    return out


def bar_end_et(bar):
    raw = str(bar.get("d") or "")
    dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=ET_TZ) + timedelta(minutes=15)


def bars_before_cutoff(sess, cutoff_et):
    """只保留结束时刻 <= cutoff 的 bar。13:00 截止用 12:45 那根的收盘价。"""
    hh, mm = parse_hhmm(cutoff_et)
    cutoff_mins = hh * 60 + mm
    out = []
    for bar in sess or []:
        end = bar_end_et(bar)
        if end.hour * 60 + end.minute <= cutoff_mins:
            out.append(bar)
    return out


def is_15m_reject_bar(bar):
    """15m 拒绝：收阴，或收盘低于开盘方向上的冲高失败。与回测同一口径。"""
    o, h, c = float(bar["o"]), float(bar["h"]), float(bar["c"])
    if c < o - 1e-12:
        return True
    rng = h - float(bar["l"])
    if rng <= 0:
        return False
    return (h - c) / rng >= 0.5 and c <= o + 1e-12


def reject_bar_stop(bar_high, buf=REJECT_STOP_BUF):
    """15m 受阻确认后的紧止损：该根最高价 + 0.1%。不走 0.25×ATR 噪声下限。"""
    if bar_high is None:
        return None
    return float(bar_high) * (1.0 + float(buf))


def _risk_fraction(risk_pct):
    if risk_pct is None:
        return DEFAULT_15M_RISK_PCT
    risk = float(risk_pct)
    if risk > 1.0:
        return risk / 100.0
    return risk


def size_short_etf_fixed_risk(account, risk_pct, und_entry, und_stop, lev,
                              etf_entry=None, cash=None):
    """1% 固定风险：反向 ETF 资金 = 正股名义 / 杠杆，现金上限 100%。"""
    out = {
        "ok": False, "account": None, "risk_pct": None, "budget": None,
        "und_entry": und_entry, "und_stop": und_stop, "lev": lev,
        "stop_pct": None, "etf_stop_pct": None,
        "und_notional": None, "etf_capital": None,
        "und_shares": 0, "etf_shares": 0, "max_loss": None,
        "capped_by": None,
    }
    if None in (account, und_entry, und_stop, lev):
        out["reason"] = "missing_input"
        return out
    account = float(account)
    und_entry = float(und_entry)
    und_stop = float(und_stop)
    lev = float(lev)
    risk = _risk_fraction(risk_pct)
    if account <= 0 or und_entry <= 0 or und_stop <= und_entry or lev <= 0 or risk <= 0:
        out["reason"] = "invalid_input"
        return out
    budget = account * risk
    stop_pct = (und_stop - und_entry) / und_entry
    und_notional = budget / stop_pct
    capped_by = None
    if und_notional > account:
        und_notional = account
        capped_by = "account"
    etf_capital = und_notional / lev
    cash_cap = account if cash is None else min(account, float(cash))
    if etf_capital > cash_cap:
        etf_capital = cash_cap
        und_notional = etf_capital * lev
        capped_by = "cash"
    und_shares = int(und_notional / und_entry)
    etf_shares = 0
    if etf_entry is not None and float(etf_entry) > 0:
        etf_shares = int(etf_capital / float(etf_entry))
        etf_capital = etf_shares * float(etf_entry)
    max_loss = etf_capital * stop_pct * lev
    out.update({
        "ok": (etf_shares > 0) or (etf_entry is None and und_shares > 0),
        "account": account, "risk_pct": risk, "budget": budget,
        "stop_pct": stop_pct, "etf_stop_pct": stop_pct * lev,
        "und_notional": und_notional, "etf_capital": etf_capital,
        "und_shares": und_shares, "etf_shares": etf_shares,
        "max_loss": max_loss, "capped_by": capped_by, "reason": None,
    })
    return out


def session_15m_bars(bars_15m, session_date=None, now_et=None, completed_only=True):
    et_bars = normalize_15m_to_et(bars_15m)
    if session_date is None:
        ref = now_et or datetime.now(ET_TZ)
        session_date = ref.strftime("%Y-%m-%d")
    day = [b for b in et_bars if str(b.get("d") or "")[:10] == str(session_date)[:10]]
    day.sort(key=lambda x: str(x.get("d") or ""))
    if completed_only and now_et is not None:
        day = [b for b in day if bar_end_et(b) <= now_et]
    return day


def detect_15m_rejection(bars_15m, zone_low, zone_high, t1,
                         cutoff_et=DEFAULT_SLEEP_CUTOFF_ET,
                         now_et=None, live_px=None, session_date=None,
                         completed_only=True):
    """反抽进区后，等完成的 15m 受阻 K。截止后不再给新开仓信号。"""
    out = {
        "state": "no_data",
        "entry": None, "stop": None, "bar": None, "bar_time": None,
        "zone_low": zone_low, "zone_high": zone_high, "t1": t1,
        "cutoff_et": cutoff_et or DEFAULT_SLEEP_CUTOFF_ET,
        "flatten_note": FLATTEN_NOTE,
        "reason": "",
        "rr": None,
    }
    if zone_low is None or zone_high is None or t1 is None:
        out["state"] = "invalid_zone"
        out["reason"] = "入场区无效"
        return out
    if float(zone_low) > float(zone_high) + 1e-12:
        out["state"] = "invalid_zone"
        out["reason"] = "入场区无效"
        return out
    if not bars_15m:
        out["reason"] = "无 15m 数据"
        return out
    sess = session_15m_bars(
        bars_15m, session_date=session_date, now_et=now_et,
        completed_only=completed_only)
    if not sess:
        out["reason"] = "当日无已完成 15m"
        if live_px is not None and float(live_px) + 1e-9 >= float(zone_low):
            out["state"] = "wait_reject"
            out["reason"] = "价格进入反抽区，等 15m 受阻 K 线确认"
        else:
            out["state"] = "wait_zone"
            out["reason"] = "等待反抽进入入场区"
        return out
    if float(sess[0]["o"]) > float(zone_high) + 1e-12:
        out["state"] = "gap_above"
        out["reason"] = "开盘已高于入场区上沿，不当反抽"
        return out
    cutoff = out["cutoff_et"]
    eligible = bars_before_cutoff(sess, cutoff)
    entered = False
    found = None
    for bar in eligible:
        hi, lo, cl = float(bar["h"]), float(bar["l"]), float(bar["c"])
        if hi + 1e-12 >= float(zone_low) and lo - 1e-12 <= float(zone_high):
            entered = True
        if not entered or not is_15m_reject_bar(bar):
            continue
        if cl > float(zone_high) + 1e-12:
            continue
        cand = cl if float(zone_low) - 1e-12 <= cl <= float(zone_high) + 1e-12 else None
        if cand is None and hi + 1e-12 >= float(zone_low):
            cand = min(float(zone_high), max(float(zone_low), cl))
        if cand is None or not (float(t1) < cand <= float(zone_high) + 1e-12):
            continue
        st = reject_bar_stop(hi)
        if st is None or not (st > cand > float(t1)):
            continue
        rr = rr_ratio(cand, t1, st)
        if not short_hang_rr_ok(rr, name="反抽阻力不过空", entry=cand, t1=t1):
            continue
        found = (bar, cand, st, rr)
        break
    after_cutoff = False
    if now_et is not None:
        hh, mm = parse_hhmm(cutoff)
        after_cutoff = (now_et.hour, now_et.minute) >= (hh, mm)
    if found:
        bar, cand, st, rr = found
        out.update({
            "entry": cand, "stop": st, "bar": bar,
            "bar_time": bar.get("d"), "rr": rr,
        })
        if after_cutoff:
            out["state"] = "cutoff"
            out["reason"] = "已过截止时刻，不再开新仓；" + FLATTEN_NOTE
        else:
            out["state"] = "confirmed"
            out["reason"] = "15m 受阻已确认（可空）"
        return out
    if after_cutoff:
        out["state"] = "cutoff"
        out["reason"] = "已过截止时刻，不再开新仓；" + FLATTEN_NOTE
        return out
    in_zone = entered
    if live_px is not None and float(live_px) + 1e-9 >= float(zone_low):
        in_zone = True
    if in_zone:
        out["state"] = "wait_reject"
        out["reason"] = "价格进入反抽区，等 15m 受阻 K 线确认"
    else:
        out["state"] = "wait_zone"
        out["reason"] = "等待反抽进入入场区 [%s, %s]" % (zone_low, zone_high)
    return out


def fetch_15m_bars(sym, range_="5d"):
    try:
        bars, _spot, _meta = R.bars_from_yahoo_min(
            str(sym).upper(), interval="15m", range_=range_)
        return bars or []
    except Exception:
        return []


def build_15m_exec_plan(sym, plan, bars_15m=None, cutoff_et=DEFAULT_SLEEP_CUTOFF_ET,
                        now_et=None, live_px=None, account=None, risk_pct=None,
                        lev=2.0, etf_entry=None, cash=None, session_date=None):
    """给 CLI / 盯盘用的 15m 执行计划。"""
    bars = bars_15m if bars_15m is not None else fetch_15m_bars(sym)
    det = detect_15m_rejection(
        bars, plan.get("zone_low"), plan.get("zone_high"), plan.get("t1"),
        cutoff_et=cutoff_et, now_et=now_et, live_px=live_px,
        session_date=session_date)
    sized = None
    if det.get("state") == "confirmed" and account is not None:
        sized = size_short_etf_fixed_risk(
            account, risk_pct if risk_pct is not None else DEFAULT_15M_RISK_PCT,
            det["entry"], det["stop"], lev, etf_entry=etf_entry, cash=cash)
    det["size"] = sized
    det["structural_stop"] = plan.get("stop")
    det["n_15m"] = len(bars or [])
    return det


def leg_hang_status(name, entry, stop, t1, rr1, live, zone_low=None, zone_high=None,
                    zone_valid=None):
    """条件计划状态：条件可挂 / 等到位 / 不挂。

    可挂：RR>=1.5；或反抽空 RR 接近 1.5；或 RR>=0.80 且正股到 T1 至少 3%
    （两倍反向 ETF 大约 6%）。反抽空优先看入场区下沿，不再要求必须碰到单点结构。
    不得用 T2 凑过门槛。两倍杠杆不把 RR 乘 2。
    """
    is_bounce = is_short_bounce_leg(name)
    gate = short_hang_entry_gate(t1, stop, is_bounce=is_bounce)
    reasons = []
    rr_s = "—" if rr1 is None else f"{rr1:.2f}"
    wait_px = entry
    if is_bounce and zone_low is not None:
        wait_px = zone_low
    if is_bounce and zone_valid is False:
        reasons.append("反抽入场区无效（下沿高于上沿，或可挂门槛已越过结构）")
        return "不挂", reasons, gate
    eval_entry = entry
    eval_rr = rr1
    if (is_bounce and live is not None and zone_low is not None
            and in_rebound_zone(live, zone_low, zone_high)
            and stop is not None and t1 is not None and live < stop):
        live_rr = rr_ratio(live, t1, stop)
        if live_rr is not None:
            eval_entry = live
            eval_rr = live_rr
            rr_s = f"{live_rr:.2f}"
    if not short_hang_rr_ok(eval_rr, is_bounce=is_bounce, entry=eval_entry, t1=t1):
        reasons.append(f"RR1 {rr_s} 未达可挂口径（只用T1，不用T2凑）")
        if gate is not None and live is not None and gate > live + 1e-9 and (stop is None or gate < stop):
            pct = (gate / live - 1) * 100
            reasons.append(f"锚未到可挂入场 {gate:.2f}，需反抽 {pct:+.1f}%")
            return "等到位", reasons, gate
        return "不挂", reasons, gate
    if is_bounce and live is not None and wait_px is not None and live + 1e-9 < wait_px:
        pct = (wait_px / live - 1) * 100
        reasons.append(f"锚未到反抽入场区下沿 {wait_px:.2f}，需反抽 {pct:+.1f}%")
        return "等到位", reasons, wait_px
    move = short_t1_move_pct(eval_entry, t1)
    notes = []
    if eval_rr is not None and eval_rr + 1e-9 < MIN_RR:
        if is_bounce:
            notes.append("接近 1.5，放宽可挂")
        if move is not None and move + 1e-9 >= SHORT_T1_MOVE_MIN:
            notes.append(f"正股到 T1 {move*100:.1f}%（两倍 ETF 约 {move*200:.0f}%）")
    if is_bounce and zone_low is not None and zone_high is not None:
        notes.append(f"入场区 {zone_low:.2f}~{zone_high:.2f}")
    note = ("（" + "；".join(notes) + "）") if notes else ""
    reasons.append(f"T1 口径可挂{note}（条件计划，非已确认触发）")
    return "条件可挂", reasons, gate


def short_objectives(entry, stop, t1, t2):
    """同源空点目标：门槛只看 T1/R1，T2/R2 只展示，不得用远目标凑过 1.5R。

    近墙（下方最近结构）是途中障碍，不是自动止盈。返回的 rr/rr1 同为 T1 口径，
    供 verdict / 临界表沿用既有 `rr` 字段。
    """
    r1 = rr_ratio(entry, t1, stop)
    r2 = rr_ratio(entry, t2, stop)
    return dict(entry=entry, stop=stop, target1=t1, target2=t2,
                rr=r1, rr1=r1, rr2=r2, rr_far=r2, rr_basis="T1")


def format_short_objectives(name, obj, near_wall=None):
    """旧式实战卡一行：入场·止损·T1/R1·T2/R2，并标明近墙不是自动止盈。"""
    def px(v):
        return "—" if v is None else f"{v:.2f}"
    def rr(v):
        return "—" if v is None else f"{v:.2f}"
    wall = ("｜近墙 %s 为途中障碍，不是自动止盈" % px(near_wall)
            if near_wall is not None else "｜近墙为途中障碍，不是自动止盈")
    zone = ""
    if obj.get("zone_low") is not None and obj.get("zone_high") is not None:
        zone = f"  入场区 {px(obj.get('zone_low'))}~{px(obj.get('zone_high'))}"
        if obj.get("zone_valid") is False:
            zone += "（无效）"
    return (f"{name}: 入场 {px(obj.get('entry'))}{zone}  止损 {px(obj.get('stop'))}  "
            f"T1 {px(obj.get('target1'))}/R1 {rr(obj.get('rr1'))}  "
            f"T2 {px(obj.get('target2'))}/R2 {rr(obj.get('rr2'))}{wall}")


def warnings_for(entry, stop, t1, atr):
    """数字失真 / 负期望告警。返回 [str]。"""
    ws = []
    r = rr_ratio(entry, t1, stop)
    if r is not None and not short_hang_rr_ok(r, entry=entry, t1=t1):
        floor = short_hang_entry_gate(t1, stop) or min_entry_for_rr(MIN_RR, t1, stop)
        ws.append(f"⚠ 未达可挂口径 RR {r:.2f}（临界入场价 {floor:.2f}）")
    if entry is not None and stop is not None and atr:
        # ⚑ 相对容差：止损最小距离兜底把 stop 恰好推到 entry+0.25×ATR 时，
        #   浮点误差会让「11.66 < 11.66」成立 → 兜底成功了却仍在告警（误导）。
        if (stop - entry) < NOISE_ATR * atr * (1.0 - 1e-9):
            ws.append(f"⚠ 止损距离 {stop - entry:.2f} < 0.25×ATR({NOISE_ATR * atr:.2f})"
                      f" = 噪声带，毛刺级止损必被扫")
    return ws


def position_rows(entry, stop, t1, t2, account, risk_pct, cash=None):
    """给定入场/止损 → 股数、最大亏损、目标到手。entry 为正股价差口径。"""
    per = stop - entry
    if per <= 0 or not entry:
        return None
    budget = account * risk_pct / 100.0
    qty = int(budget // per)
    if cash is not None:
        qty = min(qty, max(0, int(float(cash) / float(entry))))
    return {
        "qty": qty,
        "per_risk": per,
        "max_loss": qty * per,
        "budget": budget,
        "gain_t1": qty * (entry - t1) if qty else 0.0,
        "gain_t2": qty * (entry - t2) if qty else 0.0,
    }


# ────────────────────────────── CLI ──────────────────────────────
def _get_account_risk(a):
    try:
        import account_config as AC
        acc = a.account if a.account is not None else AC.load()["us_account"]
        risk = a.risk if a.risk is not None else AC.load()["us_risk_pct"]
        return float(acc), float(risk)
    except Exception:
        return float(a.account or 5000), float(a.risk or 1.5)


def nearby_rebound_level(bars, anchor, lows, highs, lv=None):
    """反抽空点 = 锚价上方最近的眼前结构。

    候选只取决策当时已知的日线：摆动低点、摆动高点、昨高；MA5 仅当它落在锚价上方
    时作为眼前参考位。取最近一档，避免把数月前、本轮下跌从未回踩的旧支撑当成反抽位。
    """
    cands = []
    for _, px in lows or []:
        if px >= anchor:
            cands.append(float(px))
    for _, px in highs or []:
        if px > anchor:
            cands.append(float(px))
    if bars:
        prev_high = bars[-1].get("h")
        if prev_high is not None and float(prev_high) > anchor:
            cands.append(float(prev_high))
    ma5 = None if not lv else lv.get("ma5")
    if ma5 is not None and float(ma5) > anchor:
        cands.append(float(ma5))
    if not cands:
        return None
    return min(cands)


def plan_levels(bars, anchor, stop_atr=STRUCT_STOP_ATR, entry=None, stop=None, lv=None):
    """裸K结构位 → 空点/止损/目标。**口径唯一真源**：main 与回测共用。

    ⚑ anchor 必须是「决策当时已知的价格」（复盘/回测恒填昨收），否则会把当天已走完
      的行情带进结构位（刚被跌破的摆动高点会被当成上方阻力）⇒ 事后诸葛的止损/RR。

    返回 dict：
      atr/lows/highs  结构位原始列表
      t1/t2           目标 = 下方最近两个摆动低点（S1/S2）
      s_broken/r1     反抽空点(=锚上方最近眼前结构) / 上方最近摆动高点
      s_broken_swing  刚跌破的摆动低点（诊断用；可能远离本轮反弹）
      rebound         与 s_broken 相同，反抽空点上沿
      zone_low/high   反抽空入场区；zone_high=rebound
      zone_valid      下沿不高于上沿，且下沿仍满足 T1 可挂门槛
      broken          已跌破结构支撑 = 破位模式（否则为反抽模式）
      stop            最终止损（已过最小距离兜底）
      stop_raw        纯结构止损（未兜底）
      fallback        结构锚落在入场价下方 ⇒ 已改用「入场价 + stop_atr×ATR」
    """
    if lv is None:
        lv = levels_from_bars(bars)
    atr = lv["atr14"]
    lows, highs = structural_levels(bars)
    sup_below = sorted([px for (_, px) in lows if px < anchor], reverse=True)  # 下方支撑(近→远)
    sup_above = sorted([px for (_, px) in lows if px >= anchor])               # 刚跌破/上方支撑
    res_above = sorted([px for (_, px) in highs if px > anchor])               # 上方阻力(近→远)
    t1 = sup_below[0] if sup_below else anchor * 0.95
    t2 = sup_below[1] if len(sup_below) > 1 else t1 * 0.95
    s_broken_swing = sup_above[0] if sup_above else None
    r1 = res_above[0] if res_above else anchor * 1.03          # 最近阻力
    nearby = nearby_rebound_level(bars, anchor, lows, highs, lv=lv)
    rebound = nearby
    if rebound is None:
        rebound = s_broken_swing
    if rebound is None:
        rebound = anchor * 1.03
    # 反抽空点改钉最近眼前结构；旧摆动低点只留诊断字段。
    s_broken = rebound
    broken = bool(sup_above) and anchor < s_broken
    t1_estimated = not sup_below
    stop_estimated = nearby is None
    stop_lvl = rebound
    struct_stop = stop_lvl + stop_atr * atr
    # ⚑ 2026-10-10：入场价高于结构锚（如 MU 1055 > R1 1036.13）时结构腿本就失效
    #   —— 结构止损会落到入场价**下方**，旧逻辑判「入场价无效」，把「反抽得越高越划算」
    #   的单误杀（老罗说的踏空）。正解：改用「入场价 + 缓冲×ATR」相对止损。
    fallback = False
    if stop is not None:
        st = stop
    elif entry is not None and struct_stop <= entry:
        fallback = True
        st = entry + stop_atr * atr
    else:
        st = struct_stop
    # ★ 止损最小距离兜底（2026-10-09 老罗定）：反抽越高，入场越贴止损 ⇒ RR 分母越小
    #   ⇒ RR 虚高（MU 1050 算 6.23、SKHY 175 算 10.47），但止损被压进噪声带(<0.25×ATR)，
    #   毛刺一扫就出局 = 假赔率。⇒ 结构锚可以更好，但**不许比 0.25×ATR 更近**。
    # ⚑ 仅在「结构止损本就合法(stop > entry)」时兜底：入场价已在结构止损之上（笔误的
    #   MU 1550）是无效档，兜底会把它错判成有效 —— 必须保留无效。
    if entry is not None and st > entry:
        st = max(st, entry + NOISE_ATR * atr)
    zone = rebound_entry_zone(rebound, atr, t1, struct_stop)
    return dict(lv=lv, atr=atr, lows=lows, highs=highs, t1=t1, t2=t2,
                s_broken=s_broken, s_broken_swing=s_broken_swing, rebound=rebound,
                r1=r1, broken=broken,
                stop=st, stop_raw=struct_stop, fallback=fallback,
                zone_low=zone["zone_low"], zone_high=zone["zone_high"],
                zone_valid=zone["zone_valid"], zone_k=zone["zone_k"],
                hang_gate=zone["hang_gate"],
                levels_estimated=bool(t1_estimated or stop_estimated))


def main():
    ap = argparse.ArgumentParser(description="美股日内做空作战卡")
    ap.add_argument("symbol", help="正股 ticker（如 SNDK / MU / SKHY / SOXX）")
    ap.add_argument("--entry", type=float, help="已入场/计划入场价（正股口径）")
    ap.add_argument("--stop", type=float, help="结构止损价（正股口径，默认 破位区/阻力+缓冲×ATR）")
    ap.add_argument("--stop-atr", type=float, default=STRUCT_STOP_ATR,
                    help=f"结构止损缓冲×ATR（默认 {STRUCT_STOP_ATR}）")
    ap.add_argument("--anchor", type=float,
                    help="结构位锚价（复盘历史单必填：填决策当时已知的价格，如昨收）。"
                         "默认用实时价——复盘时含今日已走完的行情，属未来函数")
    ap.add_argument("--full", action="store_true",
                    help="展开旁证面板（顶部形态/T0头肩顶/大背景/多空地图）；"
                         "默认收成一行，保持一屏干净")
    ap.add_argument("--etf", help="反向 ETF 代码（默认按映射表）")
    ap.add_argument("--lev", type=float, help="名义杠杆（默认按映射表）")
    ap.add_argument("--beta", type=float, help="实测 beta（替代名义杠杆做换算）")
    ap.add_argument("--account", type=float, help="账户美元（默认 account_config）")
    ap.add_argument("--risk", type=float, help="单笔风险 %%（默认 account_config）")
    ap.add_argument("--allow-stale-night-quote", action="store_true",
                    help="夜盘无实时报价时仍用静态价判（默认关闭：只出计划、标注不可执行）")
    ap.add_argument("--asof", action="store_true",
                    help="历史复盘：禁用夜盘实时价（与 us_session_decide 同口径）")
    ap.add_argument("--cutoff", default=DEFAULT_SLEEP_CUTOFF_ET,
                    help="睡前平仓截止（美东 HH:MM，默认 13:00）")
    a = ap.parse_args()
    # ★ 旁证面板默认**收成一行**（一屏干净）；--full 展开
    verbose = bool(a.full)

    sym = a.symbol.upper()
    try:
        bars, spot, meta = R.bars_from_us(sym)
    except Exception as e:
        print(f"[{sym}] 取数失败：{type(e).__name__}: {e}")
        sys.exit(2)
    # ★ 夜盘（ET 20:00–03:59）用 Tiingo 24x5 实时参考价校准现价；
    #   日线 bars/结构位/ATR 不动。无实时价 ⇒ quote_fresh=False ⇒ 下方只作计划。
    spot, meta = refine_night_spot(
        sym, spot, meta, allow=(not a.asof) and (not a.allow_stale_night_quote))
    lv = levels_from_bars(bars)
    ref = lv["last_close"]
    # ★ 2026-10-31：经典头肩顶形态参考（纯排序器，不参与能否空判定）。
    #   与现有「纯裸K·均线不否决」铁律兼容：仅提供颈线/MA50 参考锚 + 提升反抽空优先级。
    hs = detect_head_shoulders_top(bars, ma50=lv.get("ma50"))
    # ★ 全量裸K重构(2026-10-09)：触发/止损/目标全改裸K结构位。
    # 结构位 = 摆动高低点；破位 = 跌破最近结构支撑S_broken；止损 = 收回S_broken/R1上方+0.5ATR；
    # 目标 = 下一结构支撑(下方摆动低点)。不再把 MA 当目标/触发，消除滞后与虚假支撑。
    # ⚑ 2026-10-10 老罗定：连「MA20 趋势过滤」和「RSI 超卖禁空」一并移除——
    #   RSI 在强趋势中会钝化（一直超卖一直跌），MA20 滞后且不属裸K体系。
    #   均线/RSI 只在展示区出现，**一律不作否决依据**；能否空只由结构破位 + RR + 止损距离决定。
    # ⚑ --anchor：复盘历史单时必须填「决策当时已知的价格」（通常=昨收），否则用实时价
    #   会把今天已走完的行情带进结构位（刚被跌破的摆动高点会被当成上方阻力），
    #   得出事后诸葛的止损/RR。回测 bt_us_short_day.py 恒用昨收锚，两边才对得上。
    anchor = a.anchor if a.anchor is not None else (spot if spot else ref)
    atr = lv["atr14"]
    _p = plan_levels(bars, anchor, a.stop_atr, entry=a.entry, stop=a.stop, lv=lv)
    _lows, _highs = _p["lows"], _p["highs"]
    t1, t2 = _p["t1"], _p["t2"]
    S_broken, R1, broken = _p["s_broken"], _p["r1"], _p["broken"]
    rebound = _p.get("rebound", S_broken)
    zone_low, zone_high = _p.get("zone_low"), _p.get("zone_high", rebound)
    zone_valid = bool(_p.get("zone_valid"))
    stop, _fallback = _p["stop"], _p["fallback"]
    t1_lbl, t2_lbl = "S1", "S2"
    account, risk_pct = _get_account_risk(a)

    print("=" * 64)
    print(f"🩸 美股日内做空作战卡 · {sym} · {now_bj()}（北京）")
    print("=" * 64)
    # ⚑⚑ **本卡只认三块**（2026-10-31 据外部审核意见 + 老罗定）：
    #   ① 【破位结构空】/【反抽结构空】（类型）→ ② 空点候选（入场/止损/目标/RR）
    #   → ③ RR 临界入场价（够不够 1.5）—— **主空点只在这里**。
    #   ④ 反向ETF 换算 = 主决策的**落地价**（要下单的价）。
    #   ⑤ 顶部形态 / T0头肩顶 / 大背景 / 多空转换地图 = **旁证，默认收成一行**，
    #      表里也可能写出入场/RR，⚠ **别当成主空点**；用 --full 展开。
    print("【只看这三块】① 类型(破位/反抽) → ② 空点候选(入场/止损/目标/RR) → ③ RR临界(1.5，或正股到T1≥3%的放宽可挂)"
          "｜ETF价=落地价｜形态·T0·大背景=旁证(默认收起, --full 展开)")
    # ★ 2026-10-22：按时段标签现价（夜盘/盘前/盘后/盘中），禁止再写「实时/盘前」一把梭
    if not isinstance(meta, dict):
        meta = {}
    sess = meta.get("session") or "?"
    sess_lbl = meta.get("session_label") or {
        "Pre-Market": "盘前", "Open": "盘中", "After-Hours": "盘后",
        "Overnight": "夜盘", "Closed": "已收盘",
    }.get(sess, sess)
    spot_src = meta.get("spot_source") or meta.get("source") or "?"
    nasdaq_sess = meta.get("nasdaq_session")
    dev = f"{(spot / ref - 1) * 100:+.2f}%" if spot else "n/a"
    print(f"昨收 {ref:.2f}（{lv['last_date']}）  {sess_lbl}现价 "
          f"{spot if spot else 'n/a'} ({dev})  session={sess}"
          f"  spot_source={spot_src}"
          + (f"  nasdaq={nasdaq_sess}" if nasdaq_sess else ""))
    # ★ 夜盘数据上屏（2026-11-16）：实时=是⇒参考价为合成报价（非可成交盘口）；
    #   实时=否⇒现价是 Yahoo/新浪盘后静态价，下面点位只能当计划，不能当可执行价。
    _nq = meta.get("night_quote") or {}
    if sess_lbl == "夜盘" or _nq:
        _fresh = bool(meta.get("quote_fresh"))
        print(f"  夜盘数据  实时={'是' if _fresh else '否'}  价源={_nq.get('source') or 'nasdaq_static'}"
              + (f"  滞留={_nq.get('stale_sec')}s" if _nq.get("stale_sec") is not None else "")
              + (f"  session累计量={_nq.get('volume'):.0f}" if _nq.get("volume") else ""))
        if _nq.get("bid") is not None:
            print(f"  夜盘参考盘口  bid {_nq['bid']:.2f} / ask {_nq['ask']:.2f}"
                  f"  ⚑ 合成派生参考价，非可成交盘口；按券商 BOATS 盘口校准")
        if not _fresh:
            print(f"  ⚠⚠ 夜盘无实时报价（{meta.get('quote_note') or '数据陈旧'}）"
                  f"⇒ 下方空点/临界/RR 仅为**计划与盯价**，不得按当前静态价直接进出。"
                  f"配 TIINGO_TOKEN 或等 04:00 ET 盘前再判。")
    if spot:
        print(f"MA5 {lv['ma5']:.2f}（现价 {(spot / lv['ma5'] - 1) * 100:+.2f}%）"
              f"  MA10 {lv['ma10']:.2f}（{(spot / lv['ma10'] - 1) * 100:+.2f}%）  "
              f"MA20 {lv['ma20']:.2f}（{(spot / lv['ma20'] - 1) * 100:+.2f}%）"
              + (f"  MA50 {lv['ma50']:.2f}（{(spot / lv['ma50'] - 1) * 100:+.2f}%）"
                 if lv.get("ma50") else ""))
    else:
        print(f"MA5 {lv['ma5']:.2f}  MA10 {lv['ma10']:.2f}  MA20 {lv['ma20']:.2f}"
              + (f"  MA50 {lv['ma50']:.2f}" if lv.get("ma50") else "")
              + "  （均线仅展示，不作触发/过滤）")
    print(f"昨高 {lv['prev_high']:.2f}  昨低 {lv['prev_low']:.2f}  "
          f"ATR14(Wilder·引擎口径) {lv['atr14']:.2f}  "
          f"RSI14 {lv['rsi14']:.1f}" if lv.get("rsi14") is not None else
          f"昨高 {lv['prev_high']:.2f}  昨低 {lv['prev_low']:.2f}  "
          f"ATR14(Wilder·引擎口径) {lv['atr14']:.2f}")
    print()
    # 模式判定（裸K结构位口径）
    if broken:
        _mode = "【破位结构空】已跌破结构支撑 S_broken，目标看下一结构支撑；禁闭眼追跌，需确认"
    else:
        _mode = "【反抽结构位空】等反抽至阻力(R1)/破位区不过空才空，禁止开盘追跌"
    # ⚑ 纯裸K：不接受任何「指标否决」。RSI 超卖在趋势下跌中会钝化（一直超卖一直跌），
    #   不构成禁空理由；MA20 滞后且不属裸K体系，也不作趋势过滤——模式只看结构是否破位。
    print(_mode)
    if lv.get("rsi14") is not None:
        _st, _note = rsi_stance(lv["rsi14"])
        print(f"  （RSI14 {lv['rsi14']:.1f} {_st}：仅展示，超卖可钝化，不作禁空依据）")
    print()
    print("── 空点候选（裸K结构位：破位延续 / 反抽不过；禁闭眼追跌）──")
    # 候选：破位模式给「破位延续空」+「反抽S_broken不过空」；反抽模式给「反抽R1不过空」
    def _cs(e):
        # ★ 深度 review P1（2026-11-05）：候选止损必须与 plan_levels 的 NOISE_ATR
        #   兜底同源。改前候选用 e + stop_atr×ATR，而临界表/本笔用 _p["stop"]
        #   （已过 max(st, entry + 0.25ATR)）⇒ 同一屏两套止损、两套 R。
        return max(e + a.stop_atr * atr, e + NOISE_ATR * atr)

    _cands = []
    if broken:
        _cands.append(("破位延续空", anchor, _cs(anchor)))
        _cands.append((f"反抽阻力({rebound:.2f})不过空", rebound, stop if stop > rebound else _cs(rebound)))
    else:
        _cands.append((f"反抽阻力({rebound:.2f})不过空", rebound, stop if stop > rebound else _cs(rebound)))
    # 主 RR / 门槛 / 临界表一律 T1 口径；T2/R2 同源展示，不得用远目标凑过 1.5R。
    # 改前候选把「目标」写成 T2、RR 却按 T1 算，展示与门槛不是同一个价。
    for name, e, cs in _cands:
        if name.startswith("破位延续"):
            cs = max(cs, _p["stop"])
        obj = short_objectives(e, cs, t1, t2)
        if "反抽" in name:
            obj["zone_low"] = zone_low
            obj["zone_high"] = zone_high
            obj["zone_valid"] = zone_valid
        noise = (cs - e) < NOISE_ATR * atr
        tag = "  ⚠ 噪声带（止损距离 <0.25×ATR，假赔率）" if noise else ""
        print("  " + format_short_objectives(name, obj, near_wall=t1) + tag)
        if "反抽" in name:
            if zone_valid and zone_low is not None and zone_high is not None:
                rr_lo = rr_ratio(zone_low, t1, cs)
                print(f"    反抽入场区 [{zone_low:.2f}, {zone_high:.2f}]"
                      f"  下沿 RR {('%.2f' % rr_lo) if rr_lo is not None else '—'}"
                      f"  区内按实际入场价计仓：budget/(止损-入场)")
                if spot:
                    st, reasons, _g = leg_hang_status(
                        name, rebound, cs, t1, obj.get("rr1"), spot,
                        zone_low=zone_low, zone_high=zone_high, zone_valid=zone_valid)
                    print(f"    现价 {spot:.2f} → {st}；" + "；".join(reasons))
            else:
                print("    反抽入场区无效：可挂门槛已越过结构上沿，今日不追跌")
    print()
    print("── 15m 受阻确认（主执行：反抽进区 + 15m 高点止损 + 不隔夜）──")
    print("  " + FLATTEN_NOTE.replace("默认 13:00 ET", "截止 %s ET" % a.cutoff))
    pair0 = load_reverse_etf().get(sym, {})
    lev0 = float(a.lev or pair0.get("lev") or 2.0)
    etf_px = None
    if pair0.get("etf"):
        try:
            _eb, _es, _em = R.bars_from_us(pair0["etf"])
            etf_px = _es or (_eb[-1]["c"] if _eb else None)
        except Exception:
            etf_px = None
    m15 = build_15m_exec_plan(
        sym, _p, cutoff_et=a.cutoff, now_et=datetime.now(ET_TZ),
        live_px=spot, account=account,
        risk_pct=(a.risk if a.risk is not None else DEFAULT_15M_RISK_PCT),
        lev=lev0, etf_entry=etf_px, cash=account,
        session_date=None if not a.asof else lv.get("last_date"))
    if zone_valid and zone_low is not None and zone_high is not None:
        print("  盯盘区 [%0.2f, %0.2f]  结构止损参考 %.2f（仅次选）"
              % (zone_low, zone_high, stop))
    print("  状态 %s — %s" % (m15.get("state"), m15.get("reason")))
    if m15.get("state") == "confirmed":
        print("  主信号 入场 %.2f  止损 %.2f（15m高+0.1%%）  T1 %.2f  RR %s"
              % (m15["entry"], m15["stop"], t1,
                 ("%.2f" % m15["rr"]) if m15.get("rr") is not None else "—"))
        sz = m15.get("size") or {}
        if sz:
            print("  1%%风险 预算 $%.0f  正股约 %d 股  ETF %s %d 股  最大亏损约 $%.0f"
                  % (sz.get("budget") or 0.0, sz.get("und_shares") or 0,
                     pair0.get("etf") or "ETF", sz.get("etf_shares") or 0,
                     sz.get("max_loss") or 0.0))
        print("  " + FLATTEN_NOTE)
    else:
        print("  未确认前不空。等入场区内出现已完成的 15m 受阻 K，止损=该根最高价+0.1%。")
        print("  " + FLATTEN_NOTE)
    print()
    print("── RR 临界入场价（★ T1 口径：与主 RR / 门槛 / 判决同尺）──")
    for rr in RR_LADDER:
        e = min_entry_for_rr(rr, t1, stop)
        tag = " ← 门槛线" if rr == MIN_RR else (" ← 强烈推荐线" if rr == 3.0 else "")
        grade = "放弃" if e >= stop else OP_GRADE(rr)
        print(f"  RR≥{rr:.1f}  ⇔  入场价 ≥ {e:.2f}  {grade}{tag}")
    print()
    if verbose:
        print("── ② 【旁证】多空转换地图（压力做空 · 支撑平空 · 收盘站稳反多）──")
        for kind, txt in flex_map(anchor, lv, ref):
            print(f"  {txt}" if kind in ("head", "res_title", "sup_title", "rule")
                  else f"    {txt}")
        print()
    if verbose:
        print("── ② 【旁证】顶部形态上下文（经典头肩顶 · 仅参考，⚠ 别当主空点）──")
        for _hsl in fmt_hs(hs, bars):
            print(f"  {_hsl}")
        if hs.get("detected"):
            print("  用法：头肩顶确认后，等反弹至 颈线/MA50 附近不过（与「反抽结构位空」共振）才空；"
                  "禁止破位急跌中追空。**能否空/点位/盈亏比一律看上面①②③主决策**"
                  "（结构破位+RR≥1.5+止损距离≥0.25×ATR）；50日线仅参考锚，不作否决。")
        print()
    # ★ 2026-10-31：T0头肩顶战法 的入场部分 = 反转K线识别（4模板 × 3过滤）。
    #   头肩顶只提供「顶部结构阻力区」（见上方上下文），本识别在阻力区扫描裸K反转进场。
    #   注意：这是「入场触发」展示，原「破位/反抽结构位空 + RR≥1.5」决策闸仍独立生效，互不替代。
    _t0_sigs = []
    try:
        from reverse_kline_short import scan_reversal_kline, fmt_reversal  # 懒导入，避免循环
        _rfrom = bars[max(0, len(bars) - 90)]["d"]   # 近 ~90 日窗口看当前可触发信号
        # ⚑ 默认走**校准固化口径**：波段内（背景已破位）+ 目标截2R + 同票冷却5根
        _rsigs, _, _supp = scan_reversal_kline(bars, from_date=_rfrom, lv=lv, hs=hs,
                                                atr=atr, ctx_only=True)
        _t0_sigs = _rsigs
        if verbose:
            print("── ② 【旁证】T0头肩顶战法 · 反转K线识别（近90日；⚠ 别当主空点）──")
            for _rl in fmt_reversal(_rsigs, bars):
                print(f"  {_rl}")
            if _supp:
                print(f"  （另有 {_supp} 个合格信号未破 MA20 被闸门拦下）")
            print("  说明：反转K线识别只认「阻力区出现反转K线」；⚠ RR 仅参考排序、不作门槛；"
                  "全区间扫描请用 `python gates/reverse_kline_short.py %s`" % sym)
        else:
            _ls = _rsigs[-1] if _rsigs else None
            print("  ② 旁证·反转K线：%s" % (
                ("%d 笔（最近 %s %s｜背景第%s根）" % (
                    len(_rsigs), _ls["date"],
                    "/".join(_ls.get("templates") or [])[:8],
                    _ls.get("ctx_age"))) if _ls else "近90日无信号"))
    except Exception as e:
        _t0_sigs = []
        print(f"  （反转K线识别扫描异常：{type(e).__name__}: {e}）")
    # ★ 大背景层（老罗 2026-10-31 定的做空范式）：顶部形态破位 ⇒ 下跌波段成立，
    #   波段内**持续可做空**；「刚成立时进场」最优。
    try:
        from top_shapes import bearish_context, ctx_grade
        _ctx = bearish_context(bars)
        if _ctx:
            _gn, _gs = ctx_grade(_ctx)
            if verbose:
                print("── ② 【旁证】大背景（做空范式）──")
                print("  背景形态 : %s%s（触发位 %.2f%s）" % (
                    _ctx["name"], "　★兜底" if _ctx.get("fallback") else "",
                    _ctx["break_level"], " = 当时MA20" if _ctx.get("fallback") else ""))
                print("  背景成立 : %s（收盘跌破触发位）｜至今第 %d 根｜%s"
                      % (_ctx["start_d"], _ctx["age_bars"], _gn))
                print("  背景状态 : %s%s" % ("仍有效（价格仍在触发位下方）" if _ctx["alive"]
                                           else "⚠ 已失效（价格重回触发位上方）",
                                           "　⇒ 波段内可继续做空，但越晚进场越差" if _ctx["alive"] else ""))
            else:
                print("  ② 旁证·大背景：%s（%s破位·至今第%s根·%s）%s"
                      % (_ctx["name"], (_ctx["start_d"] or "")[:10], _ctx["age_bars"], _gn,
                         "" if _ctx["alive"] else "　⚠已失效"))
        else:
            print("  ② 旁证·大背景：无（尚未见顶；面板口径属抢跑，**不影响主决策**）")
    except Exception as _e:
        print("  （大背景计算异常：%s: %s）" % (type(_e).__name__, _e))
    print()
    try:
        from gates.us_utad_short import analyze_short_setup
        _utad = analyze_short_setup(bars)
        _u = _utad.get("utad") or {}
        _c = _utad.get("confluence") or {}
        print("── UTAD / 失败高点 AVWAP / 9-21EMA 汇合（旁证，不改可挂口径）──")
        print("  UTAD %s  原因 %s  峰值 %s  前高 %s"
              % ("是" if _u.get("detected") else "否",
                 _u.get("reason"),
                 ("%.2f" % _u["peak_price"]) if _u.get("peak_price") else "—",
                 ("%.2f" % _u["prior_high"]) if _u.get("prior_high") else "—"))
        if _c.get("avwap_failed_high") is not None:
            print("  失败高点 Anchored VWAP %.2f" % _c["avwap_failed_high"])
        print("  汇合阻力 %s  命中 %s（诊断，不单独触发短空）"
              % (_c.get("count"), ",".join(_c.get("names") or []) or "无"))
        if _utad.get("hold_style"):
            print("  标签 %s  持有 %s 日，3 日收盘平仓优先，硬止损始终生效"
                  "（仅见顶后下跌段；对照 SOXX/QQQ 均线与前低）"
                  % (_utad.get("hold_style"), _utad.get("short_swing_days")))
        print("  可挂口径仍为：T1 RR≥1.5，或反抽接近 1.5，或 RR≥0.80 且正股到 T1≥3%")
    except Exception as _ue:
        print("  （UTAD 旁证计算异常：%s: %s）" % (type(_ue).__name__, _ue))
    print()
    print("── 反向 ETF 换算（买入 = 做空；sell short = 双倍做多）──")
    pair = load_reverse_etf().get(sym, {})
    etf_code = (a.etf or pair.get("etf") or "")
    etf_code = etf_code.upper() if etf_code else None
    lev = a.beta or a.lev or pair.get("beta") or pair.get("lev")
    if pair.get("note"):
        print(f"  ※ {pair['note']}")
    etf_ref = None
    if etf_code and lev:
        try:
            eb, _, em = R.bars_from_us(etf_code)
            etf_ref = eb[-1]["c"]
            _ep = rebound
            rows = [("空点上沿", _ep), ("止损", stop),
                    (f"T1({t1_lbl})", t1), (f"T2({t2_lbl})", t2)]
            print(f"  {etf_code}  昨收 {etf_ref:.4g}  系数 {lev}x"
                  f"{'(实测beta)' if a.beta else ''}")
            for name, px in rows:
                print(f"    {name:<10} 正股 {px:9.2f} → {etf_code} "
                      f"{etf_from_underlying(px, ref, etf_ref, lev):.4g}")
            if zone_valid and zone_low is not None and zone_high is not None:
                etf_hi = etf_from_underlying(zone_high, ref, etf_ref, lev)
                etf_lo = etf_from_underlying(zone_low, ref, etf_ref, lev)
                print(f"    反抽区     正股 [{zone_low:.2f}, {zone_high:.2f}] → "
                      f"{etf_code} [{min(etf_hi, etf_lo):.4g}, {max(etf_hi, etf_lo):.4g}]"
                      f"（正股上沿对应 ETF 买区下沿）")
        except Exception as e:
            print(f"  [{etf_code}] 换算取数失败：{e}")
        # ★★ 老罗的用法（2026-10-31）：看**正股**的背景与信号，用**反向ETF**入场。
        #    例：SNDK 有背景下入场信号 ⇒ 买 SNDQ（2x 反向）= 空 SNDK。
        #    下面把「背景下最近一笔反转K线入场」直接换算成 ETF 的可执行价。
        _sigs = _t0_sigs or []
        if _sigs and etf_code and lev:
            print(f"  ── ② 旁证·历史背景下入场信号（**信号当时的价格，不是当前可执行价**）──")
            _shown = 0
            for _sg in reversed(_sigs):
                if _shown >= 2:
                    break
                _bga = _sg.get("ctx_age")
                _g = _sg.get("ctx_grade") or "-"
                if _bga is None or _bga < 0:
                    continue          # 抢跑（背景未成立）不在波段内，不给
                _qe = etf_from_underlying(_sg["entry"], ref, etf_ref, lev)
                _qs = etf_from_underlying(_sg["stop"], ref, etf_ref, lev)
                _qt = etf_from_underlying(_sg["target"], ref, etf_ref, lev)
                print(f"    {_sg['date']} {'/'.join(_sg.get('templates') or [])}"
                      f"｜背景 {_sg.get('ctx_name')}(第{_bga}根/{_g})"
                      f"｜正股 {_sg['entry']:.2f}→{etf_code} {_qe:.4g}"
                      f"｜ETF止损 {_qs:.4g}｜ETF目标 {_qt:.4g}")
                _shown += 1
            if not _shown:
                print("    （无「背景下」入场信号 —— 当前只有抢跑信号，不属波段内进场）")
    else:
        print(f"  （{sym} 无映射；往 reverse_etf.json 的 pairs 里加一行"
              f"\"{sym}\": {{\"etf\": \"…\", \"lev\": 2.0}}，"
              f"或用 --etf CODE --lev N 临时指定）")
    print()
    if a.entry is not None:
        entry = a.entry
        # 护栏：入场价超出昨日最高 ⇒ 当日结构无法验证（多半是笔误价，如 MU 1550），不给结论
        if entry > lv["prev_high"]:
            print("── 本笔核算 ──")
            print(f"  ⚠ 入场价 {entry:.2f} 高于昨高 {lv['prev_high']:.2f}，"
                  f"超出当日可验证结构 ⇒ 不给出结论（请核对是否笔误）")
            print("\n纪律：① 反抽到空点才空 ② 未达可挂口径不做（1.5，或正股到T1≥3%放宽） ③ 止损后同板块反手风险减半 "
                  "④ 2 倍 ETF 睡觉前无论盈亏都平仓（正股可以拿过半夜，起来盘后确认止损）")
            return
        r = rr_ratio(entry, t1, stop)
        print("── 本笔核算 ──")
        if _fallback:
            print(f"  （入场价 {entry:.2f} 已在结构锚 {_stop_lvl:.2f} 上方 ⇒ 结构腿失效，"
                  f"止损改用入场价 +{a.stop_atr:g}×ATR = {stop:.2f}）")
        print(f"  入场 {entry:.2f}  止损 {stop:.2f}  RR_T1 {r:.2f}  "
              f"RR_T2 {rr_ratio(entry, t2, stop):.2f}" if r else "  入场价无效（≥止损或≤T1）")
        if etf_ref and r:
            # 实际执行腿是反向 ETF：股数/最大亏损按 ETF 价差算，不按正股
            qe = etf_from_underlying(entry, ref, etf_ref, lev)
            qs = etf_from_underlying(stop, ref, etf_ref, lev)
            q1 = etf_from_underlying(t1, ref, etf_ref, lev)
            q2 = etf_from_underlying(t2, ref, etf_ref, lev)
            per = qe - qs
            budget = account * risk_pct / 100.0
            if per > 0:
                qty = int(budget // per)
                print(f"  [{etf_code} 执行腿] 买点 {qe:.4g}  止损 {qs:.4g}  "
                      f"每股风险 {per:.4g}")
                print(f"  风险预算 {risk_pct:.2f}% = ${budget:.0f} → {qty} 股  "
                      f"最大亏损 ${qty * per:.0f}"
                      f"（占账户 {qty * per / account * 100:.2f}%）")
                print(f"  到 T1 {q1:.4g} 赚 ${qty * (q1 - qe):.0f}  "
                      f"到 T2 {q2:.4g} 赚 ${qty * (q2 - qe):.0f}")
        elif r:
            pos = position_rows(entry, stop, t1, t2, account, risk_pct)
            if pos and pos["qty"]:
                print(f"  风险预算 {risk_pct:.2f}% = ${pos['budget']:.0f} → "
                      f"{pos['qty']} 股  最大亏损 ${pos['max_loss']:.0f}"
                      f"（占账户 {pos['max_loss']/account*100:.2f}%）")
                print(f"  到 T1 {t1:.2f} 赚 ${pos['gain_t1']:.0f}  "
                      f"到 T2 {t2:.2f} 赚 ${pos['gain_t2']:.0f}")
        for w in warnings_for(entry, stop, t1, lv["atr14"]):
            print(f"  {w}")
    print()
    print("纪律：① 反抽进区后等 15m 受阻确认才空 ② 止损=该 15m 最高价+0.1% ③ 止损后同板块反手风险减半"
          " ④ " + FLATTEN_NOTE)


def now_bj():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


if __name__ == "__main__":
    main()
