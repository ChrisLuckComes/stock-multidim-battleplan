#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pool_us.py —— 美股股池收盘复盘器（与 watch_us.py 盯盘器分工不同）

为什么需要它：
  watch_us.py 是**盘中**盯盘器（probe_intraday 口径，靠你守着屏幕）。
  但美股在你这边是深夜，多数时候你是**不能在盘中守着**的。所以真正每天要看的
  是这份**收盘复盘**：我池子里这几只今天走到哪了、有没有进买区、能不能开仓。

与 A 股版（watch_cn.py）的差异（都是真实规则差异，不是风格差异）：
  1. **致富证券既无 buy-stop 也无条件单（2026-09-19 用户确认）** —— 别把美股"市场支持
     stop 单"当成"你的券商能挂"。实际能力 = **只有限价单 + 市价单**：
       · 买点在现价**下方**（回踩/低吸买）→ 限价单可隔夜预挂 ✓ 睡觉也能成交
       · 买点在现价**上方**（突破买）→ 限价挂出会立即成交（等于市价+价格上限），
         想"等上行触发"**只能盯盘** ✗（美股盘中在你这里是深夜 → 实际做不了）
     ⇒ 结论：**美股只有"回踩买"是可执行的**；突破类买点标为「不可预挂 / 需盯盘」。
  2. **券商不支持挂止损单（2026-08-26 确认）** —— 不能盯盘时硬止损档直接失效，
     真实敞口 = 隔夜跳空。所以仓位要按**最坏跳空**反推，不按止损宽度。
     本脚本直接给「不让最坏损失超过预算」的股数表。
  3. **财报是最大的墙** —— 跳空幅度常是止损宽度的 3~4 倍。跨财报持仓单列风险。
  4. 账户 $4,694.80（2026-09-18 结算后），单笔风险预算 1.5% = $70.42。

用法：
  python pool_us.py                 # 复盘（文本）
  python pool_us.py --save          # 复盘 + 存档 reports/us_YYYY-MM-DD.md
  python pool_us.py --json          # 只输出 JSON
  python pool_us.py SNDK MU         # 临时指定代码
  python pool_us.py --weekly-base   # 复盘后附加周线底部/量先于价观察名单
"""
import argparse
import concurrent.futures as cf
import datetime
import json
import os
import sys
import threading
import unicodedata
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import account_config as _AC  # noqa: E402
import fetch_market as F  # noqa: E402
from bars_source import us_quote as _bs_us_quote  # noqa: E402
from rule123 import build_ev, plan_entry, atr14  # noqa: E402
import confluence as CF  # noqa: E402  叠加概率七层计数（只汇总排序，不否决）

CFG = os.path.join(HERE, "pool_us.json")
REPORTS = os.path.join(_ROOT, "reports")
MAX_WORKERS = 4
_QUOTE_CACHE = {}
_QUOTE_LOCK = threading.Lock()

# 取数策略（2026-09-21）：默认「本地快照 → 磁盘缓存 → Nasdaq/Yahoo/stooq」三级，见 bars_source.py。
# ★ 美股特有的安全闸：**盘中/盘前的实时价绝不入缓存** —— 缓存只存已定稿的日线，
#   命中缓存时 spot=None + session="Cache"，下游不会把昨天的价当今天的实时价。
SNAP_DIRS = None            # None = 用 bars_source 默认目录（data/tdx、data/）
USE_SNAP = True
USE_CACHE = True
_SRC_CNT = Counter()
_SNAP_INFO = {}             # sym → 快照取数时刻说明（用快照时才填；与 watch_cn.py 同构）

# 财报跳空经验幅度：INTC 历史次日 −7.89%/+23.60%/−17.03%，均值 ~12%。
# 用途只有一个 —— 反推「跨财报时最多能拿几股」。
GAP_BREAK_PCT = 0.12
GAP_BUDGET_PCT = 3.0        # 跨财报口径可接受的最坏损失（账户 %）
ATR_HIGH_PCT = 4.0          # ATR 占价格 > 4% = 高波动，不能盯盘时格外危险

# 细分 theme → 粗粒度板块（板块共振要按**粗**粒度比，否则同步启动的票会被拆开）
# 2026-09-20 加：SNDK「存储·NAND闪存」vs MU「存储·DRAM/HBM」细分不同却同链；
# 「加密经纪·交易平台」vs「加密财库·HYPE」同理。按细分串比 = 误判「无共振」。
BUCKET_RULES = [
    ("加密", "加密链"),          # 币股：HOOD/PURR/MSTR/COIN/CRCL 同步性最高
    ("存储", "存储链"),          # SNDK/MU/SKHY
    ("半导体", "半导体"),        # INTC 等
    ("AI服务器", "算力硬件"),
    ("AI云", "算力硬件"),
    ("医疗AI", "AI医疗"),
    ("AI制药", "AI医疗"),
    ("基因测序", "AI医疗"),
    ("合成生物", "AI医疗"),
]


def sk_bucket(theme):
    """theme 串 → 粗粒度板块名（板块共振分组用）。"""
    th = theme or ""
    for kw, bucket in BUCKET_RULES:
        if kw in th:
            return bucket
    return th.split("·")[0] or "未分类"


def load_cfg():
    with open(CFG, encoding="utf-8") as f:
        return json.load(f)


def fetch_us(sym):
    """三级取数：本地快照（含 Agent 用通达信落的盘）→ 磁盘缓存 → 网络。

    进程内再叠一层 `_QUOTE_CACHE`，因为池子与温度计/指数可能撞同一标的。
    """
    key = sym.upper()
    with _QUOTE_LOCK:
        quote = _QUOTE_CACHE.get(key)
    if quote is None:
        quote, _notes = _bs_us_quote(key, fetch=F.fetch_us, snap_dirs=SNAP_DIRS,
                                     use_snap=USE_SNAP, use_cache=USE_CACHE)
        with _QUOTE_LOCK:
            _QUOTE_CACHE[key] = quote
            tag = ("快照" if quote.get("src") == "snapshot" else
                   ("缓存" if quote.get("src") == "cache" else "网络"))
            _SRC_CNT[tag] += 1
            if tag == "快照" and _notes:
                # 报告要能说清「这份数据是哪一刻取的」，否则分不清是新是旧
                _SNAP_INFO[key] = _notes[0]
    return quote


# ─────────────────────────── 仓位反推 ───────────────────────────
def us_account(cfg):
    """美股账户美元：account_config（env / .env）为真源。

    json 里若仍有 `account` 字段则视为**显式覆盖**，但与本配置不一致时会打印
    一行提醒 —— 两个源并存时必须让分叉可见（2026-09-21 的教训）。
    """
    v = cfg.get("account")
    conf = _AC.cfg()["us_account"]
    if v and float(v) != float(conf):
        print(f"[warn] pool_us.json 的 account={v} 与 .env 的 US_ACCOUNT={conf} 不一致"
              f" —— 本次以 json 为准；要统一请删掉 json 里的 account")
        return float(v)
    return float(conf)


def us_risk_pct(cfg):
    """美股单笔风险预算（%）：json 的 risk_pct 优先，否则取配置 US_RISK_PCT×100。"""
    v = cfg.get("risk_pct")
    return float(v) if v else _AC.cfg()["us_risk_pct"] * 100


def size_plan(spot, atr, acct, risk_pct):
    """不能盯盘（= 硬止损失效）时的股数上限。

    两个口径：
      A 常规坏日子：单日 −2×ATR 的行程，预算 = risk_pct
      B 跨财报跳空：−GAP_BREAK_PCT，预算 = GAP_BUDGET_PCT（跳空拦不住，只能靠小仓位）
    """
    budget_a = acct * risk_pct / 100.0
    budget_b = acct * GAP_BUDGET_PCT / 100.0
    one_a = 2 * atr if atr and atr > 0 else 0          # 1 股在常规坏日子的损失
    one_b = GAP_BREAK_PCT * spot if spot else 0        # 1 股跨财报的损失
    q_a = int(budget_a // one_a) if one_a > 0 else 0
    q_b = int(budget_b // one_b) if one_b > 0 else 0
    return {
        "budget_a": round(budget_a, 2), "qty_2atr": q_a,
        "budget_b": round(budget_b, 2), "qty_gap": q_b,
        "qty_take": min(q_a, q_b) if (q_a and q_b) else max(q_a, q_b),
        "one_a": round(one_a, 2), "one_b": round(one_b, 2),
        "one_a_pct": round(one_a / acct * 100, 2) if acct else 0,
        "one_b_pct": round(one_b / acct * 100, 2) if acct else 0,
        "pos_pct_1": round(spot / acct * 100, 1) if acct and spot else 0,
        # 连 1 股都超预算 → 这只票在现有账户上做不了仓位管理
        "unaffordable": bool(q_a == 0),
    }


# ─────────────────────────── 单票分析 ───────────────────────────
def analyze_one(item, cfg):
    sym, name = item["sym"], item["name"]
    r = {"sym": sym, "name": name, "theme": item.get("theme"),
         "pos": item.get("pos"), "flag": item.get("flag"), "err": None}
    try:
        q = fetch_us(sym)
    except Exception as e:
        r["err"] = f"{type(e).__name__}: {str(e)[:160]}"
        return r

    bars = q.get("bars") or []
    if len(bars) < 60:
        r["err"] = f"数据不足（{len(bars)} 根，需 ≥60）"
        return r

    spot = bars[-1]["c"]
    prev = bars[-2]["c"]
    r["src"] = q.get("source")
    r["session"] = q.get("session")
    r["live"] = q.get("spot")
    r["spot"] = round(spot, 2)
    r["chg_pct"] = round((spot / prev - 1) * 100, 2) if prev else None
    # 20 日涨幅（日线自算）。用途：叠加计数的「领导者」层 —— 同板块内谁涨得最好。
    # 日线已在本函数内存里，不额外取数；口径与 battle_analyze 的 range_change["20d"] 一致。
    r["d20"] = (round((spot / bars[-21]["c"] - 1) * 100, 2)
                if len(bars) > 21 else None)
    r["date"] = bars[-1]["d"]
    r["prev_close"] = round(prev, 2)
    r["nbars"] = len(bars)
    # 盘中口径偏离告警：session 未收盘时 quote.spot 是更新的实时价
    if (r["live"] and spot and r["session"] not in (None, "Closed")
            and abs(r["live"] - spot) / spot > 0.005):
        r["live_warn"] = (f"盘中口径：实时 {r['live']:.2f} vs 末根收盘 {spot:.2f}"
                          f"（结构基准仍用收盘）")

    ev, bars2, meta = build_ev(bars, drop_live=False)
    if ev is None:
        r["err"] = "build_ev 返回空"
        return r
    plan = plan_entry(bars2, ev, sym=sym)
    z = plan.get("buy_zone") or {}
    sp = plan.get("stop_plan") or {}
    tg = plan.get("targets") or {}
    atr = meta.get("atr_v") or atr14(bars2) or spot * 0.02
    r["atr"] = round(atr, 2)
    r["atr_pct"] = round(atr / spot * 100, 2)
    r["high_vol"] = bool(r["atr_pct"] > ATR_HIGH_PCT)

    r["regime"] = meta.get("regime")
    r["mode"] = plan.get("mode")
    r["path"] = plan.get("path")
    r["recommend"] = bool(plan.get("recommend"))
    r["verdict"] = plan.get("verdict")
    r["note"] = plan.get("note")
    try:
        from gates.atr_extension import annotate_row as _ext_ann
        _ext_ann(r, bars2, market="US")
    except Exception as _e:  # noqa: BLE001
        r["atr_extension"] = {"computable": False, "skip_reason": "%s" % _e,
                              "is_short_signal": False}
    r["buy_type"] = z.get("type")
    r["zone_lo"] = z.get("primary_lo")
    r["zone_hi"] = z.get("primary_hi")
    r["in_zone"] = z.get("in_zone")
    r["struct_stop"] = sp.get("struct") or z.get("struct_stop")
    r["hard_stop"] = sp.get("hard") or z.get("hard_stop")
    r["struct_exec"] = sp.get("struct_exec") or z.get("struct_exec")
    r["hard_exec"] = sp.get("hard_exec") or z.get("hard_exec")
    r["hard_anchor"] = sp.get("hard_anchor") or z.get("hard_anchor")
    r["hard_noise"] = bool(sp.get("hard_noise") or z.get("hard_noise"))
    r["stop_warning"] = sp.get("warning") or z.get("stop_warning")
    r["stop_above_price"] = bool(plan.get("stop_above_price"))
    r["T1"] = tg.get("target1")
    r["T2"] = tg.get("target2")
    r["rr1"] = tg.get("rr_target1")
    r["pre_breakout"] = plan.get("pre_breakout") or None
    r["rvol"] = round(meta["rvol20"], 2) if meta.get("rvol20") else None
    r["ma5"] = z.get("ma5")
    r["ma20"] = round(meta["sma20"], 2) if meta.get("sma20") else None

    # ★ T0「均线收复+过昨高」（2026-09-20 用户定级高于 T1）
    t0 = plan.get("ma_reclaim") or None
    r["t0"] = t0
    r["tier"] = plan.get("tier") or ("T0" if t0 else None)
    r["is_t0"] = bool(t0) and plan.get("mode") == "ma_reclaim_break"
    if t0:
        r["t0_trigger"] = t0.get("trigger")
        r["t0_stop"] = t0.get("hard_stop")
        r["t0_risk_pct"] = t0.get("risk_pct")
        r["t0_anchor"] = t0.get("stop_anchor")
        r["t0_wall"] = t0.get("resistance")
        r["t0_wall_from"] = t0.get("resistance_from")
        r["t0_gap_pct"] = t0.get("dist_to_wall_pct")
        r["t0_grade"] = t0.get("grade")
        r["t0_risk_over"] = bool(t0.get("risk_over_limit"))
        r["t0_ma_aligned"] = bool(t0.get("ma_aligned"))

    for k, v in (("d_struct_atr", r["struct_stop"]), ("d_hard_atr", r["hard_stop"])):
        r[k] = round((spot - v) / atr, 2) if v else None
    r["d_zone_hi_atr"] = round((spot - r["zone_hi"]) / atr, 2) if r["zone_hi"] else None
    r["d_zone_lo_atr"] = round((spot - r["zone_lo"]) / atr, 2) if r["zone_lo"] else None
    # 现价落在买区哪一段：0=下沿(低吸位) 1=上沿(追高位)
    if r["zone_lo"] and r["zone_hi"] and r["zone_hi"] > r["zone_lo"]:
        r["zone_pos"] = round((spot - r["zone_lo"]) / (r["zone_hi"] - r["zone_lo"]), 2)
    else:
        r["zone_pos"] = None
    r["stop_too_close"] = bool(r["d_struct_atr"] is not None and r["d_struct_atr"] < 0.25)

    # 买点方向：决定"怎么挂"。致富证券无条件单 → 只有「买点在下方」的限价单能预挂
    pb = r["pre_breakout"] or {}
    trg = pb.get("trigger") or pb.get("K")
    parts = []
    if r.get("in_zone"):
        zp = r.get("zone_pos")
        parts.append(f"现价在买区内（位置 {zp:.0%}）→ 可直接买，但先看是否靠近下沿"
                     if zp is not None else "现价在买区内")
    elif r["zone_hi"] and spot > r["zone_hi"]:
        parts.append(f"买点在下方 → 等回踩到 {r['zone_lo']:.2f}~{r['zone_hi']:.2f}"
                     f"（**限价单可隔夜预挂** ✓）")
    elif r["zone_lo"] and spot < r["zone_lo"]:
        parts.append(f"现价已低于买区下沿 {r['zone_lo']:.2f}（回踩过深，等企稳再说）")
    if trg and trg > spot:
        parts.append(f"上方突破买 站上 {trg:.2f}（**无 buy-stop → 只能手动点**，"
                     f"但 24h 可交易含盘前/盘后/夜盘，限价单挂上即可在对应时段成交）")
    r["buy_side"] = "；".join(parts) if parts else "—"

    # 信号冲突：主判"不追"但突破单几乎贴现价 → 两个结论互斥，必须人工二选一
    if (r.get("mode") == "wait" and pb.get("dist_atr") is not None
            and pb["dist_atr"] < 0.25 and trg):
        r["signal_conflict"] = (
            f"⚠ 信号冲突：主判 wait（{r.get('verdict')}），"
            f"但突破埋伏单站上 {trg:.2f} 距现价仅 {pb['dist_atr']:.2f}×ATR "
            f"—— 下一个交易日开盘就可能触发。「不追」与「突破买」互斥，须二选一。")

    # 仓位反推（不能盯盘时的唯一防线）
    acct = us_account(cfg)
    rp = us_risk_pct(cfg)
    r["size"] = size_plan(spot, atr, acct, rp)

    # 持仓
    pos = item.get("pos")
    if pos:
        qty, cost, stop = pos.get("qty"), pos.get("cost"), pos.get("stop")
        if not (qty and cost and stop):
            r["pos_missing"] = [k for k in ("qty", "cost", "stop")
                                if pos.get(k) in (None, "", 0)]
        else:
            r["pnl"] = round((spot - cost) * qty, 2)
            r["pnl_pct"] = round((spot / cost - 1) * 100, 2)
            r["pnl_amt_pct"] = round((spot - cost) * qty / acct * 100, 2)
            r["stop_dist"] = round(spot - stop, 2)
            r["stop_dist_pct"] = round((spot / stop - 1) * 100, 2)
            low = bars2[-1]["l"]
            r["stop_broken"] = bool(spot < stop)
            r["stop_ambiguous"] = bool(low <= stop <= spot)
            r["amp_today"] = round(bars2[-1]["h"] - low, 2)
            r["stop_inside_noise"] = bool(r["amp_today"] and r["stop_dist"] < r["amp_today"])
    return r


# ─────────────────────── 温度计 / 指数 ───────────────────────
def quote_of(sym, bars=None):
    """单个报价（指数/温度计）。bars 可外部传入，避免重复抓取（Yahoo 源不稳）。"""
    try:
        if bars is None:
            bars = fetch_us(sym).get("bars") or []
        if len(bars) < 2:
            return None
        return {"px": round(bars[-1]["c"], 2),
                "chg": round((bars[-1]["c"] / bars[-2]["c"] - 1) * 100, 2),
                "date": bars[-1]["d"]}
    except Exception:
        return None


def read_sentiment(st):
    tag, px, chg = st.get("tag"), st.get("px"), st.get("chg")
    if px is None:
        return "读数失败"
    if tag == "风险温度":
        if px >= 22:
            return "高（VIX≥22）→ 风险偏好退潮，池内高 beta 先减不加"
        if px >= 17:
            return "偏高（17~22）→ 有避险情绪，新开仓压小"
        return "低（<17）→ 风险偏好在，可按结构做"
    return ""


def fmt(v, nd=2):
    return "n/a" if v is None else f"{v:.{nd}f}"


def wpad(s, width):
    """按显示宽度左对齐（中文占 2 列），否则表格会歪。"""
    s = str(s)
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)
    return s + " " * max(0, width - w)


def rpad(s, width):
    """按显示宽度右对齐。"""
    s = str(s)
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)
    return " " * max(0, width - w) + s


# ─────────────────────────── 渲染 ───────────────────────────
def render(cfg, rows, watch_rows, senti, idx, manual, src_stat=None, snap_info=None):
    L = []
    today = next((r["date"] for r in rows if r.get("date")), "?")
    holds_all = [r for r in rows if r.get("pos")]
    holds = [r for r in holds_all if not r.get("err")]
    failed_holds = [r for r in holds_all if r.get("err")]
    acct = us_account(cfg)
    rp = us_risk_pct(cfg)
    L.append("=" * 96)
    L.append(f"美股股池复盘 · {today} 收盘   ｜   交易候选 {len(rows)} 只 · "
             f"观察位 {len(watch_rows)} 只 · 持仓 {len(holds_all)} 只"
             f"（成功 {len(holds)} / 异常 {len(failed_holds)}）")
    L.append(f"账户 ${acct:,.2f}   单笔风险预算 {rp}% = ${acct * rp / 100:,.2f}"
             f"   跨财报预算 {GAP_BUDGET_PCT}% = ${acct * GAP_BUDGET_PCT / 100:,.2f}")
    if src_stat:
        L.append("取数：" + " · ".join(f"{k} {v} 只" for k, v in src_stat.items())
                 + "（缓存命中时用已定稿日线，不带实时价）")
    if snap_info:
        L.append("快照时点：" + "；".join(f"{k} {v}" for k, v in list(snap_info.items())[:6])
                 + ("…" if len(snap_info) > 6 else ""))
    L.append("=" * 96)

    warns = [r["live_warn"] for r in rows if r.get("live_warn")]
    if warns:
        L.append("⚠ 盘中口径告警（以下结构基准仍用收盘价，实时价已偏离 >0.5%）：")
        for w in warns:
            L.append(f"    {w}")

    # 一、市场温度
    L.append("")
    L.append("【一】市场温度")
    ok_idx = [it for it in idx if it.get("px") is not None]
    if ok_idx:
        for it in ok_idx:
            L.append("  " + wpad(it["name"], 12)
                     + rpad(f"{it['px']:,.2f}", 12) + f"  {it['chg']:+.2f}%")
    else:
        L.append("  指数取数失败（Nasdaq / Yahoo / stooq 三源均不可用，稍后重试）")
    L.append("  " + "-" * 60)
    ok_senti = [st for st in senti if st.get("px") is not None]
    if ok_senti:
        for st in ok_senti:
            L.append("  " + wpad(st["tag"], 10) + wpad(st["name"], 16)
                     + rpad(f"{st['px']:,.2f}", 12) + f"  {st['chg']:+.2f}%   "
                     + st.get("read_txt", ""))
    else:
        L.append("  ⚠ 情绪温度计取数失败：^VIX 只有 Yahoo 源，当前隧道代理 502。")
        L.append("     替代读数：看指数（QQQ/SOXX）与池内高 beta（NBIS/PURR/SNDK）"
                 "是否同步走弱 —— 同步走弱 = 风险偏好退潮。")

    # 二、持仓
    L.append("")
    L.append("【二】持仓 —— 今天破止损了吗")
    for r in failed_holds:
        L.append(f"  {r['name']:<16} 取价失败：{r.get('err')}（仍在持仓清单）")
    if not holds and not failed_holds:
        L.append("  无持仓（当前美股空仓 = 敞口 0）")
    for r in holds:
        p = r["pos"]
        if r.get("pos_missing") or r.get("stop_dist") is None:
            L.append(f"  {r['name']:<16} 持仓缺 {','.join(r.get('pos_missing') or ['止损'])}（仍在清单）")
            continue
        if r.get("stop_broken"):
            mark = "✖ 收盘破止损·按纪律卖出"
        elif r.get("stop_ambiguous"):
            mark = "盘中曾到止损，收盘守住，不能判未破"
        else:
            mark = "○ 未破"
        noise = "  ⚠止损距现价 < 当日振幅（噪声带）" if r.get("stop_inside_noise") else ""
        L.append(f"  {r['name']:<16} {p['qty']}股@{p['cost']:.2f}  收 {fmt(r['spot'])}  "
                 f"{r['chg_pct']:+.2f}%")
        L.append(f"      浮盈亏 {r['pnl']:+,.2f}（{r['pnl_pct']:+.2f}% 账户 {r['pnl_amt_pct']:+.2f}%）"
                 f"   │ 止损 {p['stop']:.2f}（{p.get('stop_exec', '收盘破')}）"
                 f" 距 {r['stop_dist']:+.2f} = {r['stop_dist_pct']:+.2f}%  {mark}{noise}")
        if r.get("flag"):
            L.append(f"      ⚑ {r['flag']}")
        if r.get("struct_stop"):
            L.append(f"      引擎结构止损 {fmt(r['struct_stop'])}"
                     f"（距现价 {r['d_struct_atr']:+.2f}×ATR）")

    # 三、候选总览
    L.append("")
    L.append("【三】交易候选 —— 今天进买区了吗")
    L.append("  " + wpad("名称", 20) + rpad("现价", 10) + rpad("涨幅", 9)
             + rpad("ATR%", 7) + "  " + wpad("regime", 14) + wpad("mode", 20) + "位置")
    L.append("  " + "-" * 92)
    free = [r for r in rows if not r.get("pos")]
    for r in free:
        if r.get("err"):
            L.append("  " + wpad(r["name"], 20) + rpad("拉取失败", 10) + "  " + r["err"])
            continue
        zp, dz_hi, dz_lo = r.get("zone_pos"), r.get("d_zone_hi_atr"), r.get("d_zone_lo_atr")
        # 位置一律用 zone_pos 重算：引擎 in_zone 判定比 primary_lo/hi 宽
        if zp is not None and 0.0 <= zp <= 1.0:
            if zp < 0.34:
                pos_txt = f"区内·近下沿(低吸{zp:.0%})"
            elif zp > 0.66:
                pos_txt = f"区内·近上沿(追高{zp:.0%})"
            else:
                pos_txt = f"区内·中段({zp:.0%})"
        elif dz_hi is not None and dz_hi > 0:
            pos_txt = f"上沿外 +{dz_hi:.2f}×ATR"
        elif dz_lo is not None:
            pos_txt = f"下沿外 {dz_lo:+.2f}×ATR"
        else:
            pos_txt = "n/a"
        L.append("  " + wpad(r["name"], 20) + rpad(fmt(r["spot"]), 10)
                 + rpad(f"{r['chg_pct']:+.2f}%", 9) + rpad(f"{r['atr_pct']:.2f}%", 7)
                 + "  " + wpad(r.get("regime"), 14) + wpad(r.get("mode"), 20) + pos_txt)

    # 三·B、T0 专区 —— 均线收复+过昨高（用户定级最高，优先于 T1 买突破）
    t0rows = [r for r in rows if r.get("t0") and not r.get("err")]
    L.append("")
    L.append("【三·B】★ T0 均线收复+过昨高 —— 定级高于 T1 买突破（盈亏比最高）")
    if not t0rows:
        L.append("  今日无 T0 信号")
    for r in t0rows:
        t = r["t0"]
        det = "（已接管为当日首选）" if r.get("is_t0") else "（并列·当日另有买点）"
        L.append(f"  {wpad(r['name'], 20)}{rpad(fmt(r['spot']), 10)}  {r.get('t0_grade') or ''}"
                 f"  距墙 {fmt(r.get('t0_gap_pct'))}%{det}")
        L.append(f"      触发 {fmt(r.get('t0_trigger'))} 买（过昨高即买；D1 开盘已过高 → 直接用开盘价）"
                 f"  ｜ 止损 {fmt(r.get('t0_stop'))}·锚{r.get('t0_anchor')}"
                 f"  风险 {fmt(r.get('t0_risk_pct'))}%")
        L.append(f"      阻力位 {fmt(r.get('t0_wall'))}（{r.get('t0_wall_from')}）"
                 f"  ｜ 均线排列 {'多头' if r.get('t0_ma_aligned') else '未走顺（不拦，符合口径）'}")
        if r.get("t0_risk_over"):
            L.append(f"      ⚠ 风险 {fmt(r.get('t0_risk_pct'))}%>8% —— 小账户难做仓位管理，"
                     f"建议降半仓或改做更贴墙的标的")
        # 板块共振（用户：「对板块强度有要求，能提高胜率，大部分是同时启动的」）
        cnt = r.get("t0_theme_count")
        if cnt and cnt >= 2:
            L.append(f"      ★ 板块共振 [{r.get('t0_bucket') or r.get('theme')}] 同日 {cnt} 只出 T0："
                     f"{'、'.join(r.get('t0_theme_peers') or [])} —— 板块级资金流入，胜率上修")
        elif cnt == 1:
            L.append("      · 本主题仅此 1 只出 T0（无共振）")
        L.append("      执行：触发价在现价上方 → 致富无 buy-stop，**只能盯盘手动打 ✗**"
                 "（美股盘中在北京深夜）；不过昨高则次日再看（无尾盘可等）")

    # 四、可执行明细
    L.append("")
    L.append("【四】可执行明细（买区 · 两档止损 · 目标 · 仓位上限）")
    detailed = [r for r in rows if not r.get("err") and (
        r.get("recommend") or r.get("in_zone")
        or r.get("mode") not in (None, "wait", "none") or r.get("pre_breakout"))]
    if not detailed:
        L.append("  今日无 —— 候选全部 wait/无信号")
    for r in detailed:
        L.append("")
        tag = "★可买" if r.get("recommend") else ("◆观察" if r.get("mode") != "wait" else "·待机")
        hv = "  【高波动 ATR>4%】" if r.get("high_vol") else ""
        L.append(f"  {tag} {r['name']}（{r['sym']}） {r['theme'] or ''}{hv}")
        L.append(f"      regime={r.get('regime')}  mode={r.get('mode')}  path={r.get('path')}"
                 f"  RVOL={r.get('rvol')}")
        if r.get("verdict"):
            L.append(f"      研判：{r['verdict']}")
        if r.get("note"):
            L.append(f"      依据：{r['note']}")
        if r.get("extension_ban_line"):
            L.append(f"      ⛔ ATR延伸：{r['extension_ban_line']}")
        elif (r.get("atr_extension") or {}).get("line") and (r.get("atr_extension") or {}).get("computable"):
            _xl = r["atr_extension"]["line"]
            if _xl and _xl not in (r.get("note") or ""):
                L.append(f"      ATR延伸：{_xl}")
        if r.get("buy_type"):
            L.append(f"      买区：{fmt(r.get('zone_lo'))} ~ {fmt(r.get('zone_hi'))}"
                     f"（{r['buy_type']}）" + ("  ← 现价在区内" if r.get("in_zone") else ""))
        st = (f"结构性 {fmt(r.get('struct_stop'))}"
              f"（{r.get('struct_exec') or '收盘破'}）") if r.get("struct_stop") else None
        hd = (f"硬 {fmt(r.get('hard_stop'))}"
              f"（{r.get('hard_exec') or '盘中破'}·锚{r.get('hard_anchor')}）"
              ) if r.get("hard_stop") else None
        if st or hd:
            dd = []
            if r.get("d_struct_atr") is not None:
                dd.append(f"距结构 {r['d_struct_atr']:+.2f}×ATR")
            if r.get("d_hard_atr") is not None:
                dd.append(f"距硬 {r['d_hard_atr']:+.2f}×ATR")
            L.append(f"      止损：{st or '—'} ｜ {hd or '—'}   {'  '.join(dd)}")
        if r.get("stop_warning"):
            L.append(f"      ⚠ {r['stop_warning']}")
        if r.get("hard_noise"):
            L.append("      ⚠ 硬止损落在噪声带内（<0.25×ATR）")
        if r.get("stop_above_price"):
            L.append("      ⚠ 止损锚在现价之上 → 买入即止损，整单撤销")
        if r.get("stop_too_close"):
            L.append(f"      ⚠ 现价距结构止损仅 {r['d_struct_atr']:+.2f}×ATR（<0.25 噪声带）"
                     f"→ 现在买＝贴着止损买，应等回到买区下沿 {fmt(r.get('zone_lo'))} 附近。")
        if r.get("T1") or r.get("T2"):
            L.append(f"      目标：T1 {fmt(r.get('T1'))}  T2 {fmt(r.get('T2'))}"
                     + (f"  盈亏比 {fmt(r.get('rr1'))}" if r.get("rr1") else ""))
        pb = r.get("pre_breakout") or {}
        if pb:
            L.append(f"      突破埋伏单：站上 {fmt(pb.get('trigger') or pb.get('K'))} 买"
                     f"（**致富无 buy-stop → 只能盯盘，不可预挂**）  止损 {fmt(pb.get('stop'))}"
                     + (f"  距今 {fmt(pb.get('dist_atr'))}×ATR"
                        if pb.get("dist_atr") is not None else ""))
        if r.get("buy_side") and r["buy_side"] != "—":
            L.append(f"      买点方向：{r['buy_side']}")
        if r.get("signal_conflict"):
            L.append(f"      {r['signal_conflict']}")
        s = r.get("size") or {}
        if s.get("unaffordable"):
            L.append(f"      ⚠ 仓位上限（不能盯盘时）：**装不下** —— 连 1 股的最坏损失都有 "
                     f"${s['one_a']:,.2f}（账户 {s['one_a_pct']:.2f}%，预算只给 "
                     f"${s['budget_a']:,.2f}）；1 股即占账户 {s['pos_pct_1']:.1f}%。"
                     f" → 这只票在 ${acct:,.2f} 的账户上做不了仓位管理（= 不能开）")
        elif s:
            L.append(f"      仓位上限（不能盯盘时）：常规 −2×ATR → {s['qty_2atr']}股"
                     f"（最坏 ${s['budget_a']:,.2f}）； 跨财报 −12% 跳空 → {s['qty_gap']}股"
                     f"（最坏 ${s['budget_b']:,.2f}）  ⇒ 跨财报窗口取 {s['qty_take']} 股")

    # 五、观察位
    L.append("")
    L.append("【五】观察位 —— 已突破过远，只跟踪不追")
    for r in watch_rows:
        if r.get("err"):
            L.append("  " + wpad(r["name"], 20) + "拉取失败  " + r["err"])
            continue
        zp, dz_hi = r.get("zone_pos"), r.get("d_zone_hi_atr")
        if zp is not None and 0.0 <= zp <= 1.0:
            pos_txt = f"回落到买区内({zp:.0%})"
        elif dz_hi is not None and dz_hi > 0:
            pos_txt = f"高于买区上沿 +{dz_hi:.2f}×ATR（还追不了）"
        elif r.get("mode") in (None, "wait", "none"):
            pos_txt = "无结构（无买区可算）"
        else:
            pos_txt = "n/a"
        L.append("  " + wpad(r["name"], 20) + rpad(fmt(r["spot"]), 10)
                 + rpad(f"{r['chg_pct']:+.2f}%", 9) + rpad(f"{r['atr_pct']:.2f}%", 7)
                 + "  " + wpad(r.get("mode") or "-", 20) + pos_txt)
        s = r.get("size") or {}
        cap = ("装不下（1股即 %.1f%% 账户）" % s.get("pos_pct_1", 0)) if s.get("unaffordable") \
            else f"{s.get('qty_2atr')}股"
        L.append(f"      买区 {fmt(r.get('zone_lo'))}~{fmt(r.get('zone_hi'))}"
                 f"  结构止损 {fmt(r.get('struct_stop'))}"
                 f"  距止损 {fmt(r.get('d_struct_atr'))}×ATR"
                 f"  仓位上限 {cap}")

    # 六、需在富途自看
    if manual:
        L.append("")
        L.append("【六】数据源拿不到（请在富途自看）")
        for m in manual:
            L.append(f"  {m['name']}（{m['code']}） —— {m['note']}")

    L.append("")
    # ★ 叠加概率七层计数（2026-09-25 新增）：把「对上了几层」变成可比的排序，
    #   直接回答推文那句「哪种情况给你更多汇合因素」。**只排序，不改任何买卖结论**。
    _cf_entries = [(r.get("name") or r.get("sym"), r.get("confluence"))
                   for r in rows if not r.get("err")]
    L.extend(CF.section_lines(
        _cf_entries, "【七】叠加计数（七层）—— 只排序，不否决"))
    L.append("")
    L.append("─" * 96)
    L.append("口径提醒：")
    L.append("  · **致富证券：既无 buy-stop、也无条件单（2026-09-19 用户确认）** —— 别把")
    L.append("    「美股市场支持 stop 单」当成「你的券商能挂」。实际只有限价单 + 市价单。")
    L.append("    ⇒ **买点在现价下方（回踩/低吸）→ 限价单可隔夜预挂 ✓**")
    L.append("    ⇒ **买点在现价上方（突破）→ 只能盯盘才能等触发 ✗**（美股盘中在你的深夜）")
    L.append("    ⇒ 选标的时这是一个硬维度：同一逻辑里优先做「买点在下方」的那只。")
    L.append("  · 且**券商不能挂止损单** —— 不能盯盘时硬止损档失效，真实敞口 = 隔夜跳空，")
    L.append("    所以仓位按「最坏跳空」反推（见每只的仓位上限），不按止损宽度。")
    L.append("  · 日线取 Nasdaq 官方（Yahoo/stooq 降级）；yahoo 源可能只有 ~127 根。")
    L.append("  · 「在买区内」≠「现价是好买点」—— 回踩类要看是否靠近买区下沿。")
    return "\n".join(L)


def _pool_breadth_scan(items):
    """EMA50/150 宽度 + IWM/QQQ 背离。复用 fetch_us 缓存，失败不改复盘结论。"""
    from gates.us_pool_breadth import evaluate_pool
    bars_map = {}
    for it in items:
        sym = (it.get("sym") or "").strip().upper()
        if not sym or str(sym).startswith("^"):
            continue
        try:
            bars_map[sym] = fetch_us(sym).get("bars") or []
        except Exception:
            bars_map[sym] = []
    try:
        iwm = fetch_us("IWM").get("bars") or []
    except Exception:
        iwm = []
    try:
        qqq = fetch_us("QQQ").get("bars") or []
    except Exception:
        qqq = []
    return evaluate_pool(bars_map, iwm_bars=iwm, qqq_bars=qqq)


def _weekly_base_scan(items, no_cache=False):
    """周线底部观察名单。只追加过滤结果，不改日线 T0 / 突破判定。"""
    from gates.weekly_base import scan_symbols
    scan_items = []
    for it in items:
        sym = (it.get("sym") or "").strip()
        if not sym or str(sym).startswith("^"):
            continue
        scan_items.append({"sym": sym, "name": it.get("name") or sym})
    return scan_symbols(scan_items, no_cache=no_cache)


# ─────────────────────────── 主流程 ───────────────────────────
def main():
    global SNAP_DIRS, USE_SNAP, USE_CACHE
    ap = argparse.ArgumentParser(description="美股股池收盘复盘")
    ap.add_argument("codes", nargs="*", help="临时指定代码（覆盖池子）")
    ap.add_argument("--save", action="store_true", help="存档到 reports/")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--snap-dir", action="append", default=None,
                    help="本地快照目录（可多次；默认 data/tdx、data/）")
    ap.add_argument("--no-snap", action="store_true", help="忽略本地快照")
    ap.add_argument("--no-cache", action="store_true", help="禁用磁盘缓存")
    ap.add_argument("--weekly-base", action="store_true",
                    help="附加周线底部/量先于价观察名单（不改日线 T0/突破结论）")
    a = ap.parse_args()

    if a.snap_dir:
        SNAP_DIRS = [d if os.path.isabs(d) else os.path.join(_ROOT, d) for d in a.snap_dir]
    USE_SNAP = not a.no_snap
    USE_CACHE = not a.no_cache

    cfg = load_cfg()
    pool = cfg["pool"]
    watch = cfg.get("watch", [])
    if a.codes:
        want = {c.upper() for c in a.codes}
        pool = [p for p in pool if p["sym"].upper() in want]
        watch = [p for p in watch if p["sym"].upper() in want]

    items = [(p, cfg) for p in pool + watch]
    workers = min(MAX_WORKERS, len(items))
    if workers:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            analyzed = list(ex.map(lambda args: analyze_one(*args), items))
    else:
        analyzed = []
    rows = analyzed[:len(pool)]
    watch_rows = analyzed[len(pool):]

    # ★ 板块共振聚合（2026-09-20 从 watch_cn.py 移植）。用户：「对板块强度有要求，
    #   能提高胜率，大部分是同时启动的」。引擎单票判不了板块，故在批处理层统计：
    #   同一板块内当日有多少只票同时给出 T0 信号。
    #   实证：09-18 加密链 HOOD/MSTR/COIN/PURR/CRCL 同日共振 5 只（池内 PURR+HOOD 2 只）。
    #   ★ 分组必须用**粗粒度板块**：SNDK「存储·NAND闪存」与 MU「存储·DRAM/HBM」细分
    #     不同，但同属存储链、同步启动 —— 按细分串比会误判「无共振」。见 sk_bucket()。
    def _grp(r):
        return sk_bucket(r.get("theme") or "")

    _all = rows + watch_rows
    _by_theme = {}
    for r in _all:
        # ★ 用「有没有 T0 块」判断，**不用 is_t0**。
        #   is_t0 还要求 mode=="ma_reclaim_break"（= T0 已接管为首选），
        #   但 mode 是 w_bottom_break / line_pullback 的票同样会挂 T0 块并参与共振
        #   （实证：09-18 PURR mode=w_bottom_break 却给 T0，与 HOOD 同属加密链）。
        #   用 is_t0 筛 → 共振数被系统性少算（加密链 2 只误报成「无共振」）。
        if r.get("t0"):
            _by_theme.setdefault(_grp(r), []).append(r.get("name") or r.get("sym"))
    for r in rows:
        peers = _by_theme.get(_grp(r), [])
        me = r.get("name") or r.get("sym")
        r["t0_bucket"] = _grp(r)
        r["t0_theme_peers"] = [x for x in peers if x != me]
        r["t0_theme_count"] = len(peers)
        r["sector_resonance"] = (
            "强" if len(peers) >= 3 else ("中" if len(peers) == 2
                                          else ("弱" if len(peers) == 1 else None)))
    # ★ 叠加概率七层计数（2026-09-25 新增）。池层是唯一能拿到「板块共振」的地方，
    #   所以七层里最关键的板块层只有在这里才算得出来。**只排序，不否决** ——
    #   与情绪分同一分工：软约束只换做法/排序，不作开不开仓的开关。
    #   领导者层需要「同板块内谁 20 日涨得最好」，故按 sk_bucket 再分一次组。
    _by_bucket = {}
    for r in _all:
        _by_bucket.setdefault(_grp(r), []).append(r)
    for r in rows:
        try:
            r["confluence"] = CF.from_pool_row(
                r, bucket_rows=_by_bucket.get(_grp(r)))
        except Exception:                      # noqa: BLE001  计数失败不影响复盘
            r["confluence"] = None

    sentiment_cfg = cfg.get("sentiment", [])
    index_cfg = cfg.get("indices", [])
    market_cfg = sentiment_cfg + index_cfg
    market_workers = min(MAX_WORKERS, len(market_cfg))
    if market_workers:
        with cf.ThreadPoolExecutor(max_workers=market_workers) as ex:
            market_quotes = list(ex.map(
                lambda item: quote_of(item["sym"]), market_cfg))
    else:
        market_quotes = []

    senti = []
    for s, q in zip(sentiment_cfg, market_quotes[:len(sentiment_cfg)]):
        st = {**s, "px": q["px"] if q else None, "chg": q["chg"] if q else None}
        st["read_txt"] = read_sentiment(st)
        senti.append(st)
    idx = []
    for i, q in zip(index_cfg, market_quotes[len(sentiment_cfg):]):
        idx.append({**i, "px": q["px"] if q else None, "chg": q["chg"] if q else None})

    weekly_payload = None
    if a.weekly_base:
        weekly_payload = _weekly_base_scan(pool + watch, no_cache=a.no_cache)

    breadth_payload = None
    try:
        breadth_payload = _pool_breadth_scan(pool + watch)
    except Exception as e:                      # noqa: BLE001
        breadth_payload = {"error": "%s: %s" % (type(e).__name__, e),
                           "exposure_scale": 1.0}

    if a.json:
        payload = {"rows": rows, "watch": watch_rows,
                   "sentiment": senti, "indices": idx}
        if weekly_payload is not None:
            payload["weekly_base"] = weekly_payload
        if breadth_payload is not None:
            payload["pool_breadth"] = breadth_payload
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    day = (next((r["date"] for r in rows + watch_rows if r.get("date")), None)
           or datetime.date.today().isoformat())
    stat = {k: _SRC_CNT[k] for k in ("快照", "缓存", "网络") if _SRC_CNT.get(k)}
    txt = render(cfg, rows, watch_rows, senti, idx, cfg.get("manual", []),
                 src_stat=stat, snap_info=dict(_SNAP_INFO))
    print(txt)
    if weekly_payload is not None:
        from gates.weekly_base import render_scan
        print()
        print(render_scan(weekly_payload), end="")
    if breadth_payload is not None and not breadth_payload.get("error"):
        from gates.us_pool_breadth import render_breadth
        print()
        print(render_breadth(breadth_payload))
    elif breadth_payload is not None:
        print()
        print("【宽度温度计】计算失败：%s（敞口系数 1.0）" % breadth_payload.get("error"))

    if a.save:
        os.makedirs(REPORTS, exist_ok=True)
        p = os.path.join(REPORTS, f"us_{day}.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(txt + "\n")
            if weekly_payload is not None:
                from gates.weekly_base import render_scan
                f.write("\n" + render_scan(weekly_payload))
            if breadth_payload is not None and not breadth_payload.get("error"):
                from gates.us_pool_breadth import render_breadth
                f.write("\n" + render_breadth(breadth_payload) + "\n")
        pj = os.path.join(REPORTS, f"us_{day}.json")
        saved = {"rows": rows, "watch": watch_rows,
                 "sentiment": senti, "indices": idx}
        if weekly_payload is not None:
            saved["weekly_base"] = weekly_payload
        if breadth_payload is not None:
            saved["pool_breadth"] = breadth_payload
        with open(pj, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
        print(f"\n[saved] {p}")
        print(f"[saved] {pj}")


if __name__ == "__main__":
    main()
