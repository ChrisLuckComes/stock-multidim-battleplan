#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VCP 低切提前入场 —— line_pullback 的 MA10 增强档（2026-12-19 老罗定）。

★★ 不是第九种战法：只挂 `result["vcp_pullback"]` 字段、不改 mode / 优先级 / 主止损。
   老罗拍板「line_pullback 的 VCP 增强变体」，SKILL.md「禁止 AI 自拟第九种」仍有效。

依据（AGENTS.md §1d-3）：
  A股 n=2218，★ 可执行口径（限价挂上沿、触及成交、成交价=上沿；原 MA10×1.015
  触发却按 MA10 记账会高估成本优势，已废止）：买区中值 PF 1.350 / unit_r 0.266，
  MA10 1.314/0.236、MA5 1.337/0.242，均优于经典突破位 1.258/0.208；
  但买区上沿 MA5+2% 劣化至 1.111/0.080 ⇒ 上沿封顶 MA5+1%。
  2026 弱势年各买区档转负（中值 −0.232），「弱市抗跌」是旧记账偏差造成的假象，已纠正。
  区内低切（图注 212）A股 PF<1 已证伪，本模块**不实现**该档。

判据（与 research/bt_low_cheat.py 的 B2 同口径，严格无前视）：
  前置：过去 90 根高点回撤 4~30%（强涨后基底，非下跌段）
  VCP ：最近 15 根分三段，振幅逐段递减（逐级收缩）
  均线：MA5/10/20 极差 ≤8% 收盘价（粘合）
  量能：最近 10 根均量 ≤ 前 20 根均量 ×0.85
  RS  ：个股 20 日收益 > 宽基同期（idx_bars 缺失则跳过该判据，不误杀）
  买点（★ 老罗 2026-12-19 修正：不钉死单点）：突破窄区上沿后回踩到
        MA5–MA10 买区——下沿 = MA10，上沿 = MA5×1.01（「上方一些」封顶 +1%，
        MA5+2% 单位风险期望劣化至 0.080，不能无限放宽）；
        推荐挂单价 = (MA5+MA10)/2（全样本 unit_r 0.266 最优，可执行口径）。
        触发必须 low ≤ 挂单价（限价单真触及才成交，不用 low≤MA10×1.015 的乐观假设）。
  止损：回踩段低点 −0.5×ATR，且强制 entry−stop ≥1.0×ATR

用法：
  python gates/vcp_pullback.py 600519 [--json]
  python gates/vcp_pullback.py --selftest
"""
import argparse
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "gates"))

import rule123 as R  # noqa: E402

ZONE_N = 15
SEG_N = 5
RS_N = 20
MAX_MA_SPREAD = 0.08
VOL_SHRINK = 0.85
PP_VOL_MULT = 1.5
PP_MA_TOL = 0.04
MIN_ATR_STOP = 1.0
HORIZON = 20
BUY_ZONE_UP = 0.01   # 买区上沿 = MA5×1.01；+2% 已劣化，故封顶 +1%


def _sma(cl, n, i):
    if i + 1 < n:
        return None
    return sum(cl[i - n + 1:i + 1]) / n


def _vcp_shrink(bars, t):
    """最近 15 根分三段，振幅逐段递减。返回 (hit, 三段振幅)。"""
    seg = []
    for k in range(3):
        lo = t - ZONE_N + k * SEG_N
        part = bars[lo:lo + SEG_N]
        if len(part) < SEG_N:
            return False, []
        avg_c = sum(b["c"] for b in part) / len(part)
        if avg_c <= 0:
            return False, []
        seg.append((max(b["h"] for b in part) - min(b["l"] for b in part)) / avg_c)
    return bool(seg[0] > seg[1] > seg[2]), seg


def detect(bars, idx_bars=None, t=None):
    """在 t 时点（默认末根）检测 VCP+MA10 回踩买点。返回 dict（hit=False 时给原因）。"""
    out = {"hit": False, "rule": "vcp_pullback", "mode": "line_pullback",
           "tier": "T1", "advisory_only": True,
           "note": "未命中 VCP 低切增强档"}
    if not bars or len(bars) < 90:
        out["note"] = "样本不足（<90 根）"
        return out
    n = len(bars)
    if t is None:
        # 最迟 t+29 突破、突破后最多 10 根回踩。只保留末日新触发。
        for i in range(n - 3, max(89, n - 41), -1):
            if bars[i]["c"] <= bars[i]["o"]:
                continue
            if bars[i]["v"] * 5 < PP_VOL_MULT * sum(b["v"] for b in bars[i-5:i]):
                continue
            candidate = detect(bars, idx_bars=idx_bars, t=i)
            if candidate["hit"] and candidate["pullback_i"] == n - 1:
                candidate["pivot_i"] = i
                return candidate
        return out
    t = int(t)
    if t < 90 or t + 2 >= n:
        out["note"] = "时点越界"
        return out
    cl = [b["c"] for b in bars]
    c = cl[t]

    # 前置强势：90 根内高点回撤 4~30%
    hh = max(b["h"] for b in bars[t - 90:t - ZONE_N])
    dd = (hh - c) / hh if hh else 0
    if not (0.04 <= dd <= 0.30):
        out["note"] = "前置回撤不在 4~30%%（%.1f%%）" % (dd * 100)
        return out

    # VCP 三段收缩
    ok, seg = _vcp_shrink(bars, t)
    if not ok:
        out["note"] = "波动未逐级收缩（%s）" % "/".join("%.2f" % x for x in seg)
        return out

    # 均线粘合
    ma = [_sma(cl, p, t) for p in (5, 10, 20)]
    if any(x is None for x in ma):
        out["note"] = "均线样本不足"
        return out
    spread = (max(ma) - min(ma)) / c
    if spread > MAX_MA_SPREAD:
        out["note"] = "均线未粘合（极差 %.1f%%）" % (spread * 100)
        return out

    # 量能收缩
    v_recent = sum(b["v"] for b in bars[t - 10:t]) / 10.0
    v_before = sum(b["v"] for b in bars[t - 30:t - 10]) / 20.0
    if v_before <= 0 or v_recent > VOL_SHRINK * v_before:
        out["note"] = "量能未收缩（%.2f×）" % (v_recent / v_before if v_before else -1)
        return out

    # RS：有宽基数据才判，缺则跳过（不误杀）
    rs_val = None
    if idx_bars and t - RS_N >= 0:
        imap = {b["d"]: b["c"] for b in idx_bars}
        d0, d1 = bars[t - RS_N]["d"], bars[t]["d"]
        if d0 in imap and d1 in imap:
            rs_stock = c / cl[t - RS_N] - 1
            rs_idx = imap[d1] / imap[d0] - 1
            rs_val = rs_stock - rs_idx
            if rs_stock <= rs_idx:
                out["note"] = "RS 弱于宽基（差 %.2f%%）" % ((rs_stock - rs_idx) * 100)
                return out

    # pocket pivot：t 日放量阳线且贴近 MA10
    v5 = sum(b["v"] for b in bars[t - 5:t]) / 5.0
    if not (v5 > 0 and bars[t]["v"] >= PP_VOL_MULT * v5 and bars[t]["c"] > bars[t]["o"]):
        out["note"] = "无 pocket pivot（未放量阳线）"
        return out
    if abs(c - ma[1]) / c > PP_MA_TOL:
        out["note"] = "pivot 日远离 MA10（%.1f%%）" % (abs(c - ma[1]) / c * 100)
        return out

    # 窄区上沿与突破：t 之后首次收盘破上沿，再回踩 MA10
    zone_lo = min(b["l"] for b in bars[t - ZONE_N:t])
    zone_hi = max(b["h"] for b in bars[t - ZONE_N:t])
    k = None
    for j in range(t + 1, min(t + 30, n)):
        if bars[j]["c"] > zone_hi:
            k = j
            break
    if k is None:
        out["note"] = "突破后无回踩窗口（未破窄区上沿）"
        return out
    for j in range(k + 1, min(k + 11, n)):
        m5, m10 = _sma(cl, 5, j), _sma(cl, 10, j)
        if m5 is None or m10 is None:
            continue
        # ★ 买区（不钉死）：下沿 MA10、上沿 MA5×1.01；推荐挂单价取中值
        zone_bottom = round(m10, 4)
        zone_top = round(m5 * (1 + BUY_ZONE_UP), 4)
        entry = round((m5 + m10) / 2.0, 4)
        # 可执行口径：限价单真触及挂单价才成交（不用 low≤MA10×1.015 的乐观假设）
        if bars[j]["l"] <= entry and bars[j]["c"] >= zone_hi * 0.98:
            atr = R.atr14(bars[:t + 1])
            if not atr or atr <= 0:
                out["note"] = "ATR 不可用"
                return out
            lo = min(b["l"] for b in bars[max(k, j - 3):j + 1])
            stop = round(lo - 0.5 * atr, 4)
            if entry - stop < MIN_ATR_STOP * atr:
                stop = round(entry - MIN_ATR_STOP * atr, 4)
            out.update(hit=True,
                       note="VCP 收缩 + RS 上行 + pocket pivot → 突破后回踩 MA5–MA10 买区",
                       entry=entry, stop=stop,
                       buy_zone_lo=zone_bottom, buy_zone_hi=zone_top,
                       ma5=round(m5, 3), ma10=round(m10, 3),
                       zone_lo=round(zone_lo, 3), zone_hi=round(zone_hi, 3),
                       breakout_i=k, pullback_i=j,
                       pullback_d=bars[j]["d"], risk_pct=round((entry - stop) / entry * 100, 2),
                       vcp_segments=[round(x * 100, 2) for x in seg],
                       rs_excess_pct=round(rs_val * 100, 2) if rs_val is not None else None,
                       invalid_below=stop, horizon=HORIZON,
                       evidence="A股买区中值 PF1.350/unit_r0.266；上沿封顶 MA5+1%（+2% 劣化至 0.080）")
            return out
    out["note"] = "突破后 10 根内未回踩 MA5–MA10 买区"
    return out


def attach(result, bars, idx_bars=None):
    """挂字段到 plan_entry 结果；不改 mode / recommend / 主止损。"""
    if not isinstance(result, dict):
        return result
    try:
        result["vcp_pullback"] = detect(bars, idx_bars=idx_bars)
    except Exception as e:  # 形态模块异常不影响主链
        result["vcp_pullback"] = {"hit": False, "note": "检测异常：%s" % e}
    return result


def selftest():
    base = []
    for i in range(130):
        base.append({"d": "d%03d" % i, "o": 100 + i * 0.5, "h": 102 + i * 0.5,
                     "l": 98 + i * 0.5, "c": 100 + i * 0.5, "v": 1000000.0})
    r = detect(base)
    assert r["hit"] is False, r
    assert detect([])["hit"] is False
    assert detect(base[:60])["hit"] is False
    print("SELFTEST_OK")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code", nargs="?")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return
    data_file = os.path.join(ROOT, "data", "%s.json" % args.code)
    if not os.path.exists(data_file):
        print("未找到 %s；取数请用 rule123/evaluate" % data_file)
        return
    bars = json.load(open(data_file, encoding="utf-8")).get("bars", [])
    out = detect(bars)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("【VCP 低切增强档】", "命中" if out["hit"] else "未命中")
        print("说明：", out["note"])
        if out["hit"]:
            print("买区 %.2f–%.2f（挂单 %.2f）/ 止损 %.2f / 风险 %.2f%% / 日期 %s" %
                  (out["buy_zone_lo"], out["buy_zone_hi"], out["entry"],
                   out["stop"], out["risk_pct"], out["pullback_d"]))


if __name__ == "__main__":
    main()
