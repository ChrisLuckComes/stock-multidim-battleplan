#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股强度快判（「跑一下」前置闸门）。

老罗 2026-10-15 定：以后「跑一下」先判个股强度，不达标的只回强度结论、
不跑完整报告（battle_analyze）。本模块给出 STRONG / NEUTRAL / WEAK 三档 + 指标 + 理由。

强度 = 个股自身趋势 + 相对宽基 RS（复用 market_regime 的 RS/regime 计算）。
- 个股自身：收盘 vs MA20、MA20 斜率方向、MA10 vs MA20、近 20/5 日收益、近 10 日最大回撤。
- 相对强度 RS：个股收盘 / 宽基指数收盘 的 20 日斜率（跑赢大盘=正）；复用 market_regime.stock_rs。

判定（老罗 2026-12-01 重定口径，取代 2026-10-15 版）：
- **硬闸门只有一条**：收盘同时站上 MA10 与 MA20 ⇒ 就可以做（不跑报告才是例外）。
- WEAK（硬中止）：收盘 < MA10 或 收盘 < MA20（任一条没站上）/ 日线不足 25 根。
- STRONG = **P1 优先档**：站上两线 + MA10 > MA20 + MA20 斜率 > 0（多头排列且中期向上）。
- NEUTRAL = **P2 可做档**：站上两线，但 MA10<=MA20 或 MA20 斜率<=0（反抽刚起步/中期线仍下行）。
  ⇒ MA10>MA20 只是**排序优先级**（P1 高于 P2），**不是硬条件**，不得用它否决。
- **RS 对宽基不是硬闸门**：既不判 WEAK、也不阻 STRONG，只作理由注记。
  宽基自身异动（近 5 日 ≥ BROAD_ANOMALY_RET5）时标 `broad_anomaly=True`，
  RS 注记为「失真·仅参考」。依据（2026-12-01 实测）：全市场个股 20 日中位数 -4.73%，
  而科创50 20 日 +19.14% —— 基准被权重暴量拉爆期，几乎所有个股 RS 都为负，
  拿它评个股强弱等于集体误判，故降为纯注记。
- fresh_reclaim 豁免保留在 metrics 里供下游/report 使用；新口径下 WEAK 只由价格是否
  站上两条均线决定，而 fresh_reclaim 定义已蕴含「站上 MA5/MA10/MA20」，故无需再豁免。

市场通用（老罗 2026-10-15）：判定逻辑只依赖 bars + RS，A 股/美股同一套、
不按市场重复实现；宽基由 market_regime.select_broad_indices 按代码分流
（A 股板块宽基 / 美股 QQQ+SPY），RS 用不到时才标 unknown。
"""
import os
import sys
import json
import urllib.request

# ── 路径：兼容 `python gates/quick_strength.py` 与 `import gates.quick_strength` ──
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)
try:
    from gates.market_regime import (compute_market_regime, fetch_index_bars,
                                     sma, stock_rs)
except Exception:  # 作为脚本直接在 gates/ 下运行
    from market_regime import compute_market_regime, fetch_index_bars, sma, stock_rs


# ── 宽基异动阈值（老罗 2026-12-01）：宽基近 5 日涨幅 ≥ 此值 ⇒ RS 判为失真、仅参考 ──
# 依据：2026-12-01 科创50 近 3 日 +17.24% / 近 5 日 +9.73% / 近 20 日 +19.14%，
# 同期全市场个股中位数 5 日 +4.19%、20 日 -4.73%。基准被权重暴量拉爆时，
# 个股"跑输宽基"是基准问题不是个股问题，RS 必须降级为注记。
BROAD_ANOMALY_RET5 = 6.0


def _slope_of(closes, k):
    """与 market_regime.index_regime 同口径：最近 k 日均线相对前一段的斜率(%)。"""
    if len(closes) < k + 5:
        return 0.0
    a = sum(closes[-(k + 5):-5]) / k
    b = sum(closes[-k:]) / k
    return (b - a) / a * 100.0 if a else 0.0


def _max_drawdown(closes, n):
    """最近 n 根收盘的最大回撤(%)（负值）。"""
    seg = closes[-n:]
    if len(seg) < 2:
        return 0.0
    peak = seg[0]
    mdd = 0.0
    for x in seg:
        if x > peak:
            peak = x
        if peak:
            dd = (x - peak) / peak * 100.0
            if dd < mdd:
                mdd = dd
    return mdd


def quick_strength(code, bars, broad_bars=None, name=None):
    """个股强度快判。

    参数
    ----
    code       : 6 位 A 股代码或美股 ticker（宽基由 market_regime 分流：
                 A 股板块指数 / 美股 QQQ+SPY；取不到 RS 才 unknown）
    bars       : 个股日线 [{d,o,h,l,c,v}...]（旧→新）
    broad_bars : 可选宽基日线；不传则由 compute_market_regime 自动取（腾讯免费源）
    name       : 显示名

    返回 dict：{verdict, code, name, metrics{...}, reasons[...], rs_state, broad_state}
    """
    out = {
        "verdict": "NEUTRAL",
        "priority": None,
        "code": str(code),
        "name": name or str(code),
        "metrics": {},
        "reasons": [],
        "rs_state": "unknown",
        "broad_state": "unknown",
        "broad_anomaly": False,
    }
    reasons = out["reasons"]
    m = out["metrics"]

    if not bars or len(bars) < 25:
        out["verdict"] = "WEAK"
        out["priority"] = "P0"
        reasons.append("日线不足 25 根（数据不足，无法判定强度，按弱处理）")
        return out

    closes = [float(b["c"]) for b in bars]
    last = closes[-1]
    ma5 = sma(closes, 5)
    ma10 = sma(closes, 10)
    ma20 = sma(closes, 20)
    ma50 = sma(closes, 50)
    s20 = _slope_of(closes, 20)
    ma10_vs_ma20 = (ma10 > ma20) if (ma10 and ma20) else None

    # 反转启动豁免（老罗 2026-10-21 方案A）：巨阳刚收复中期线、但 MA20 斜率仍滞后朝下的
    # fresh_reclaim 场景。特征 = 收盘站上 MA5/MA10/MA20 且 MA10>MA5（短期均线尚未多头排列、
    # 恰好是反抽启动位）。满足时不因 MA20 斜率<=0 前置硬拒，放行到 rule123 的
    # fresh_reclaim/line_ride 判定反转质量；持续空头（收盘<MA20）不满足豁免 → 仍判弱。
    fresh_reclaim_exempt = (
        bool(ma5 and ma10 and ma20)
        and last > ma5 and last > ma10 and last > ma20
        and ma10 > ma5
    )

    # 收益 / 回撤
    ret20 = (closes[-1] / closes[-21] - 1) * 100 if len(closes) > 20 else None
    ret5 = (closes[-1] / closes[-6] - 1) * 100 if len(closes) > 5 else None
    mdd10 = _max_drawdown(closes, 10)

    m.update({
        "last_close": round(last, 2),
        "ma5": round(ma5, 2) if ma5 else None,
        "ma10": round(ma10, 2) if ma10 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "ma50": round(ma50, 2) if ma50 else None,
        "ma20_slope": round(s20, 2),
        "ma10_gt_ma20": ma10_vs_ma20,
        "ret20": round(ret20, 2) if ret20 is not None else None,
        "ret5": round(ret5, 2) if ret5 is not None else None,
        "mdd10": round(mdd10, 2),
        "above_ma10": (last > ma10) if ma10 else None,
        "above_ma20": (last > ma20) if ma20 else None,
        # 保留供下游/report 显示；新口径下已不作为 WEAK 豁免开关（见模块 docstring）
        "fresh_reclaim": fresh_reclaim_exempt,
    })

    # ── RS / 宽基（复用 market_regime）──
    rs_slope = None
    leader = False
    if broad_bars is not None:
        rs = stock_rs(bars, broad_bars)
        rs_slope = rs.get("rs_slope")
        leader = rs.get("leader", False)
        out["rs_state"] = "ok" if rs.get("ok") else "unknown"
    else:
        mkt = compute_market_regime(code, bars, enabled=True)
        out["broad_state"] = mkt.get("broad_state", "unknown")
        rs = mkt.get("rs", {}) or {}
        rs_slope = rs.get("rs_slope")
        leader = mkt.get("leader", False)
        out["rs_state"] = "ok" if rs.get("ok") else "unknown"
        out["broad_index"] = mkt.get("broad_index")
    m["rs_slope"] = rs_slope
    m["leader"] = leader

    # ── 宽基异动检测（老罗 2026-12-01）：宽基自身近 5 日暴量急涨 ⇒ RS 是「基准失真」
    #    而非「个股走弱」，故只注记、不参与任何档位判定。
    broad_ret5 = None
    if broad_bars:
        bc = [float(b["c"]) for b in broad_bars]
        if len(bc) > 5 and bc[-6]:
            broad_ret5 = (bc[-1] / bc[-6] - 1) * 100
    else:
        ix = out.get("broad_index")
        if ix:
            try:
                ib = fetch_index_bars(ix)       # market_regime 内部带 TTL 缓存，二次取免费
                if ib and len(ib) > 5 and float(ib[-6]["c"]):
                    ic = [float(x["c"]) for x in ib]
                    broad_ret5 = (ic[-1] / ic[-6] - 1) * 100
            except Exception:
                broad_ret5 = None
    broad_anomaly = (broad_ret5 is not None and broad_ret5 >= BROAD_ANOMALY_RET5)
    out["broad_anomaly"] = broad_anomaly
    m["broad_ret5"] = round(broad_ret5, 2) if broad_ret5 is not None else None

    # ── 收集理由 ──
    above_ma10 = m.get("above_ma10")
    above_ma20 = m.get("above_ma20")
    if above_ma10 is False:
        reasons.append(f"收盘 {last:.2f} < MA10 {ma10:.2f}（未站上短期线）")
    if above_ma20 is False:
        reasons.append(f"收盘 {last:.2f} < MA20 {ma20:.2f}（未站上中期线）")
    if ma10_vs_ma20 is False:
        reasons.append("MA10 ≤ MA20（短期不强于中期 → 降为 P2 次优先，不否决）")
    if ma20 and s20 is not None and s20 <= 0:
        reasons.append(f"MA20 斜率 {s20:.2f}% ≤ 0（中期线仍下行 → 按反抽对待，降为 P2，不否决）")
    if rs_slope is not None and rs_slope < 0:
        if broad_anomaly:
            reasons.append(
                f"RS 斜率 {rs_slope:.2f}% < 0（宽基近5日 {broad_ret5:+.1f}% 异常急涨，"
                f"相对强弱基准失真·仅参考，不参与判定）")
        else:
            reasons.append(f"RS 斜率 {rs_slope:.2f}% < 0（相对宽基走弱·仅注记，不否决）")

    # ── 判定（老罗 2026-12-01：硬闸门只有「站上 MA10 与 MA20」一条）──
    weak = (above_ma10 is False) or (above_ma20 is False)
    if weak:
        out["verdict"] = "WEAK"
        out["priority"] = "P0"
        reasons.insert(0, "个股强度弱：未同时站上 MA10 与 MA20 → 只回强度结论，不跑完整报告。")
        return out

    # P1 = 站上两线 + MA10>MA20 + MA20 上行（多头排列且中期向上）
    # ⚑ MA10>MA20 与 MA20 斜率只区分 **P1/P2 优先级**，都不得判 WEAK（排序器不是否决器）。
    strong = bool(
        (above_ma10 is True) and (above_ma20 is True)
        and (ma10_vs_ma20 is True)
        and (s20 is not None and s20 > 0)
    )
    if strong:
        out["verdict"] = "STRONG"
        out["priority"] = "P1"
        reasons.insert(0, "个股强度强（P1 优先档）：站上 MA10/MA20 + MA10>MA20 + MA20 上行 → 跑完整报告。")
    else:
        out["verdict"] = "NEUTRAL"
        out["priority"] = "P2"
        reasons.insert(0, "个股强度可用（P2 次优先档）：已站上 MA10/MA20，可跑完整报告，但非多头排列/中期线未上行。")
    return out


# ───────────────────────────── 免费源取数（A股腾讯 / 美股 bars_source） ─────────────────────────────
def _tencent_prefix(code):
    """腾讯行情前缀。⚠ 统一走 ash_market（920 = 北交所 bj，此前 920 会落到 sz）。"""
    import ash_market
    return ash_market.tx_prefix(code) + str(code).strip().zfill(6)


# ── 成交量单位：不许假定，必须对拍反解（2026-11-24 实测修正） ───────────────────
# ⚑ 腾讯 qfqday 的成交量单位**按板块不同**：
#     科创板 688/689 → 「股」；沪深主板 / 创业板 → 「手」（两者差 100 倍）。
#   而 bars_source（sina 源）与本地 db 一律是「股」。
#   两者混用 ⇒ 跨源算成交额/量比会**静默错 100 倍**（2026-11-24 盘中算
#   「今日成交额 / 昨日 bar 成交额」时踩到：胜宏科技算出 0.53 亿，实际 53 亿）。
#   注：同源比值（v5/v20、today_vr）量纲会约掉，所以历史强度/威科夫判定未受污染。
#   修法：用同一响应里的 qt 实时成交额 f[37]（单位「万元」）与最后一根 bar 对拍，
#        比值≈1 ⇒ 原单位是股；比值≈100 ⇒ 原单位是手。判不了才退回代码前缀兜底。
VOL_MULT_SHARE_PAIR = (0.6, 1.7)      # v*close / 成交额 ≈ 1   ⇒ 「股」
VOL_MULT_HAND_PAIR = (55.0, 180.0)    # v*close / 成交额 ≈ 100 ⇒ 「手」


def _resolve_vol_mult(code, qt_row, last_v, last_close):
    """反解「成交量 → 股」的乘数：1.0（原单位已是股）或 100.0（原单位是手）。

    对拍锚点：qt[37] = 当日成交额（万元），与 qfqday 最后一根同源同时点，
    所以 last_v * last_close 与该值的比值能直接暴露单位（实测：300476≈101、
    601138≈100、688018≈1.02）。
    """
    try:
        amt_wan = float(qt_row[37]) if qt_row and len(qt_row) > 37 else 0.0
    except (TypeError, ValueError, IndexError):
        amt_wan = 0.0
    if last_v and last_close and amt_wan > 0:
        try:
            k = (amt_wan * 1e4) / (float(last_v) * float(last_close))
        except (TypeError, ValueError, ZeroDivisionError):
            k = 0.0
        lo, hi = VOL_MULT_SHARE_PAIR
        if lo <= k <= hi:
            return 1.0
        lo, hi = VOL_MULT_HAND_PAIR
        if lo <= k <= hi:
            return 100.0
    # 对拍不可用（停牌 / qt 缺字段）⇒ 退回代码前缀兜底，仍是显式口径而非假定
    return 1.0 if str(code).strip().startswith(("688", "689")) else 100.0


# ── A 股前复权端点链（2026-12-01 修：旧端点 501 ⇒ 威科夫双通过连续 5 日归零）──
# 旧 web.ifzq.gtimg.cn 自 2026-11 起对 n>=140 稳定 HTTP 501（market_regime 已注明），
# 新 proxy.finance.qq.com/ifzqgtimg/.../newfqkline/get 是同家腾讯前复权接口，
# 实测 n=640 返回 641 根 qfqday，字段顺序与 qt[37] 成交额对拍口径完全一致。
# ⚑ 两跳都必须前复权同源：禁把新浪(不复权)/本地库掺进这条链 —— scr_sweep 会
#   把 src=db 的阶段降 unknown（防跨源假 pass），混源放行等于制造假 pass。
#   全失败才返回 []，由上游 fail-closed。
TX_FQ_ENDPOINTS = (
    ("old", "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"),
    ("new", "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"),
)


def _parse_fqkline(txt, sym, code):
    """解析腾讯 qfqday 响应 → [{d,o,h,l,c,v}]（v 统一「股」）；无有效行返回 []。"""
    node = json.loads(txt)["data"][sym]
    rows = node.get("qfqday") or node.get("day") or []
    if not rows:
        return []
    qt_map = node.get("qt") or {}
    qt_row = qt_map.get(sym) if isinstance(qt_map, dict) else None
    # 用最后一根有效 bar 对拍反解单位（停牌当日 v=0 时往前找一根）
    probe = None
    for r in reversed(rows):
        try:
            if len(r) >= 6 and float(r[5]) > 0 and float(r[2]) > 0:
                probe = r
                break
        except (ValueError, TypeError, IndexError):
            continue
    mult = _resolve_vol_mult(
        code, qt_row,
        float(probe[5]) if probe else 0.0,
        float(probe[2]) if probe else 0.0,
    )
    return [{"d": r[0], "o": float(r[1]), "c": float(r[2]),
             "h": float(r[3]), "l": float(r[4]),
             "v": float(r[5]) * mult} for r in rows]


def fetch_stock_bars(code, n=140):
    """个股日线 → [{d,o,h,l,c,v}]（旧→新），失败返回 []。★ v 单位统一为「股」。

    市场分流（老罗 2026-10-15 实测修正）：A 股走腾讯前复权日K；美股 ticker 走
    bars_source.us_quote 三级链路 —— 腾讯美股日K只回稀疏快照（实测 n=140 仅得
    1~2 根），强度判定要 25+ 根，只有项目既有美股链路能给满。

    ⚑ A 股两跳链（2026-12-01）：旧端点 501 ⇒ 自动切腾讯新端点 newfqkline；
      两跳都失败才返回 []。两跳同为腾讯前复权，与 scr_sweep 的单票报告口径一致。

    ⚑ 成交量量纲（2026-11-24 修）：腾讯 qfqday 对科创板返回「股」、对主板/创业板
    返回「手」，**必须反解后统一乘成「股」**，才与 bars_source / 本地 db 同口径。
    见 `_resolve_vol_mult`。下游若只用同源比值（如 today_vr）不受影响；跨源算
    成交额的地方全靠这条归一化。
    """
    c = str(code).strip()
    if c.isalpha():                      # 美股 ticker（如 ALAB）
        try:
            import bars_source as BS
            q, _notes = BS.us_quote(c, min_bars=n, use_cache=True)
            return list(q.get("bars") or [])
        except Exception:
            return []
    sym = _tencent_prefix(code)
    for _tag, base in TX_FQ_ENDPOINTS:
        url = f"{base}?param={sym},day,,,{n},qfq"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            txt = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
            bars = _parse_fqkline(txt, sym, c)
            if bars:
                return bars
        except Exception:
            continue
    return []


def main():
    import argparse
    ap = argparse.ArgumentParser(description="个股强度快判（跑一下前置闸门）")
    ap.add_argument("code", help="6 位 A 股代码")
    ap.add_argument("--name", help="显示名")
    ap.add_argument("--data", help="本地日线 JSON（含 bars 键）；不传则腾讯免费源取数")
    ap.add_argument("--no-fetch", action="store_true",
                    help="不取数（需配合 --data 或依赖传入 bars 的调用）")
    a = ap.parse_args()

    bars = None
    if a.data:
        d = json.load(open(a.data, encoding="utf-8"))
        bars = d.get("bars") or (d.get("data", {}) or {}).get("bars")
    if not bars and not a.no_fetch:
        bars = fetch_stock_bars(a.code)
    if not bars:
        print(f"[{a.code}] 无法取数（免费源不可达或本地文件无 bars）→ 强度判定中止")
        return 1

    res = quick_strength(a.code, bars, name=a.name)
    v = res["verdict"]
    print(f"\n=== 个股强度快判 · {res['name']} {a.code} ===")
    print(f"结论：{v}" + (f"（{res.get('priority')} 档）" if res.get("priority") else ""))
    m = res["metrics"]
    print(f"  最新收盘      : {m.get('last_close')}")
    print(f"  MA10/MA20/MA50: {m.get('ma10')} / {m.get('ma20')} / {m.get('ma50')}")
    print(f"  收盘>MA10     : {m.get('above_ma10')}   收盘>MA20 : {m.get('above_ma20')}"
          f"   MA10>MA20 : {m.get('ma10_gt_ma20')}")
    print(f"  MA20斜率      : {m.get('ma20_slope')}%")
    print(f"  近20日/5日收益: {m.get('ret20')}% / {m.get('ret5')}%")
    print(f"  近10日最大回撤: {m.get('mdd10')}%")
    print(f"  RS斜率(对宽基): {m.get('rs_slope')}   龙头(leader) : {m.get('leader')}"
          f"   宽基近5日: {m.get('broad_ret5')}%")
    print(f"  宽基状态      : {res.get('broad_state')}   RS状态 : {res.get('rs_state')}"
          f"   宽基异动(RS失真): {res.get('broad_anomaly')}")
    print("  理由：")
    for r in res["reasons"]:
        print(f"    - {r}")
    if v == "WEAK":
        print("\n→ 强度不达标，按纪律只回此结论，不跑 battle_analyze 完整报告。")
    else:
        print("\n→ 强度达标，可继续 battle_analyze 完整报告。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
