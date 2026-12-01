#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""均线生命周期四阶段 · 方向主闸（老罗 2026-12-01 定）。

老罗原话（逐条落地，禁自行加戏）：
  「50，200天均线向上多头排列，价格在50天线上方，定义为上升趋势。
    50，200天线向下空头排列，价格在50天线下方，定义为下跌趋势。
    现在我再加上一条150天线，150天和200天线多头，都向上运动的，
    就是中长期上涨趋势。50，150，200天在周线图对应的就是10，30，40周期均线。」
  「1：底部盘整，价格围绕长期均线上下波动。2：上升趋势，三均线多头排列，
    价格在50天线上方运动。3：顶部形态，价格开始向下触碰或围绕长期均线波动。
    4：三均线空头排列，价格在50天线下方运动。
    1，3阶段我们什么也不做。2阶段做多。4阶段空仓或者做空。」
  「日线+周线结合使用，如果满足这个形态，再找战法进场做多。」
  「和现有规则合并，如有冲突，以这个新规则为主。」

★★ 定位（与 cycle_stage 标注层的区别，必须分清）★★
  cycle_stage  = 14 心理阶段，**标注层**，只导航不否决；
  本模块      = 四阶段**方向主闸**，冲突时覆盖现役战法闸：
    - 只有「日线阶段2 AND 周线阶段2」双确认通过，才允许战法做多；
    - 阶段1/3（观望）、阶段4（空仓/做空）一律禁开新多；
    - 闸放行 ≠ 买入授权，仍要 rule123/session_decide 给具体战法买点。

判据（严格用老罗口径，不自造数字）：
  日线：MA50 / MA150 / MA200；周线：MA10 / MA30 / MA40（日线按 ISO 周聚合）。
  阶段2 上升趋势 = 三均线多头排列(MA短>MA中>MA长) + 收盘>MA短
                   + MA中、MA长斜率均 > 0（「都向上运动」）；
  阶段4 下跌趋势 = 三均线空头排列(MA短<MA中<MA长) + 收盘<MA短
                   + MA中、MA长斜率均 < 0；
  阶段3 顶部形态 = 非2非4，价格在长期均线附近，且 MA短>MA中
                   （刚从多头下来、向下触碰长期均线）；
  阶段1 底部盘整 = 其余（价格围绕长期均线上下波动，均线粘合/刚收敛）。
  斜率窗口 SLOPE_N = 20 根（本周期），与 market_regime.index_regime 同口径
  （当前MA vs SLOPE_N 根前MA 的变化率 %）。

fail-closed 边界：
  - 日线 < 220 根 或 周线 < 60 根 ⇒ unknown ⇒ 闸放行（不误杀，对齐仓库
    「取数失败=unknown 放行」铁律）；
  - 取数异常 / 字段缺失 ⇒ unknown，不臆造阶段。

CLI：
  python gates/ma_lifecycle.py <code> [--data 本地JSON] [--json]
  python gates/ma_lifecycle.py --selftest       # 合成数据自检四阶段
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 周期参数：日线 50/150/200 ↔ 周线 10/30/40（老罗口径）
PERIODS = {
    "day":  (50, 150, 200),
    "week": (10, 30, 40),
}
SLOPE_N = 20          # 斜率窗口（本周期bar数）
# 长期均线附近带宽：用 ATR 无关的相对偏离，只用于 1/3 标注区分，不影响动作
NEAR_LONG_BAND = 0.12   # |close/MA长 - 1| <= 12% 视为「围绕长期均线」
# 顶部 vs 底部区分：老罗「顶部=价格从上方下来触碰长期均线」⇒ 短均须仍显著高于
# 中均（刚从多头下来）；底部盘整是均线粘合（ms≈mm）。0.5% 是粘合/分离的分辨率，
# 非交易闸，只影响 1/3 标注，两者动作同为「观望·什么也不做」。
TOP_SEPARATION = 0.005

STAGE_ACTIONS = {
    "bottom":    ("底部盘整", "观望·什么也不做", "none"),
    "uptrend":   ("上升趋势", "做多（仍须战法买点）", "long"),
    "top":       ("顶部形态", "观望·什么也不做", "none"),
    "downtrend": ("下跌趋势", "空仓或做空", "flat_or_short"),
}


def sma(closes, n):
    if not closes or len(closes) < n:
        return None
    return sum(closes[-n:]) / float(n)


def _slope(closes, n, win=SLOPE_N):
    """当前 MA(n) 相对 win 根前 MA(n) 的变化率 %；不足返回 None。"""
    if len(closes) < n + win:
        return None
    now = sum(closes[-n:]) / float(n)
    prev = sum(closes[-(n + win):-win]) / float(n)
    if prev == 0:
        return None
    return (now / prev - 1.0) * 100.0


def resample_weekly(bars):
    """日线 → 周线（ISO 周聚合，旧→新）。

    每周取首日开 / 末日收 / 周内最高最低 / 周内量和；周 unfinished（最后一周
    未到周五）仍纳入——周线 MA 用「已形成的周 bar」，最后一根未完成周在日线
    收盘后可视为当周定型，与仓库「当日bar必须完成」口径不冲突（周线粒度更粗）。
    """
    weeks = {}
    for b in bars or []:
        d = str(b.get("d") or "")[:10]
        try:
            dt = _dt.date.fromisoformat(d)
        except ValueError:
            continue
        key = dt.isocalendar()[:2]          # (year, week)
        o, h, l, c = (float(b.get(k)) for k in ("o", "h", "l", "c"))
        v = float(b.get("v") or 0)
        if key not in weeks:
            weeks[key] = {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
        else:
            w = weeks[key]
            w["h"] = max(w["h"], h)
            w["l"] = min(w["l"], l)
            w["c"] = c
            w["v"] += v
    return [weeks[k] for k in sorted(weeks)]


def classify_single(bars, frame="day"):
    """单周期四阶段判定。bars: [{d,o,h,l,c,v}...] 旧→新。

    返回 {stage, stage_cn, action, action_cn, ma_short, ma_mid, ma_long,
          slope_mid, slope_long, close, ok, reason}；样本不足 ok=False。
    """
    ns, nm, nl = PERIODS[frame]
    need = max(nl + SLOPE_N, ns + SLOPE_N)
    out = {"stage": None, "ok": False, "frame": frame,
           "ma_short": None, "ma_mid": None, "ma_long": None,
           "slope_mid": None, "slope_long": None, "close": None,
           "reason": ""}
    if not bars or len(bars) < need:
        out["reason"] = "样本不足（%d < %d）" % (len(bars or []), need)
        return out
    try:
        closes = [float(b["c"]) for b in bars]
        close = closes[-1]
        ms, mm, ml = sma(closes, ns), sma(closes, nm), sma(closes, nl)
        sm, sl = _slope(closes, nm), _slope(closes, nl)
    except (KeyError, TypeError, ValueError) as exc:
        out["reason"] = "字段异常：%s" % exc
        return out
    if None in (ms, mm, ml, sm, sl):
        out["reason"] = "均线/斜率不足"
        return out
    out.update(ma_short=round(ms, 3), ma_mid=round(mm, 3), ma_long=round(ml, 3),
               slope_mid=round(sm, 3), slope_long=round(sl, 3), close=round(close, 3))

    bull = (ms > mm > ml) and close > ms and sm > 0 and sl > 0
    bear = (ms < mm < ml) and close < ms and sm < 0 and sl < 0
    if bull:
        stage = "uptrend"
        why = "三均线多头排列 + 收盘>MA%d + MA%d/MA%d 斜率均向上（%+.2f%%/%+.2f%%）" % (
            ns, nm, nl, sm, sl)
    elif bear:
        stage = "downtrend"
        why = "三均线空头排列 + 收盘<MA%d + MA%d/MA%d 斜率均向下（%+.2f%%/%+.2f%%）" % (
            ns, nm, nl, sm, sl)
    elif (ml > 0 and abs(close / ml - 1.0) <= NEAR_LONG_BAND
          and ms / mm - 1.0 > TOP_SEPARATION):
        stage = "top"
        why = ("价格向下触碰长期均线（收盘%.2f vs MA%d %.2f）+ 短均仍高于中均%.2f%%"
               " ⇒ 顶部形态（刚从多头下来）" % (close, nl, ml, (ms / mm - 1.0) * 100))
    else:
        stage = "bottom"
        why = "价格围绕长期均线波动/均线粘合，未成多头或空头排列 ⇒ 底部盘整"
    cn, action, code = STAGE_ACTIONS[stage]
    out.update(stage=stage, stage_cn=cn, action=code, action_cn=action,
               ok=True, reason=why)
    return out


def classify(bars, sym=None):
    """日线 + 周线双确认（老罗 2026-12-01：「日线+周线结合使用」）。

    放行条件：日线阶段2 AND 周线阶段2。
    任一周期 unknown ⇒ 整体 unknown ⇒ 闸放行（不误杀，对齐仓库惯例）。
    冲突以本规则为主：日线阶段2但周线非2 ⇒ 仍禁开（双确认未过）。
    """
    d = classify_single(bars, "day")
    w = classify_single(resample_weekly(bars), "week")
    all_ok = bool(d.get("ok") and w.get("ok"))
    both_up = all_ok and d["stage"] == "uptrend" and w["stage"] == "uptrend"
    both_down = all_ok and d["stage"] == "downtrend" and w["stage"] == "downtrend"
    if not all_ok:
        stage, action, verdict = None, "unknown", "日线/周线样本不足 ⇒ unknown，闸放行不误杀"
    elif both_up:
        stage, action = "uptrend", "long"
        verdict = "日线+周线双确认阶段2（上升趋势）⇒ 方向放行，再找战法买点"
    elif both_down:
        stage, action = "downtrend", "flat_or_short"
        verdict = "日线+周线双确认阶段4（下跌趋势）⇒ 空仓或做空，禁开新多"
    else:
        stage, action = "transition", "none"
        verdict = ("日线%s / 周线%s ⇒ 双确认未过，观望（1/3/混合阶段什么也不做）"
                   % (d["stage_cn"], w["stage_cn"]))
    return {
        "stage": stage, "action": action, "allow_long": action == "long",
        "verdict": verdict, "day": d, "week": w,
        "ok": all_ok, "symbol": sym,
    }


_FETCH_N = 330          # 日线需 MA200+斜率20=220；周线需 40+20=60周≈300日 ⇒ 取330


def _fetch_long_bars(sym):
    """独立取 330 根日线（主链通常只传 60~140 根，不够本闸判定）。

    A 股走 quick_strength.fetch_stock_bars（腾讯前复权两跳链，DS-15）；
    美股走同函数内的 bars_source.us_quote 分支。失败返回 []（⇒ unknown 放行）。
    """
    if not sym:
        return []
    try:
        try:
            from gates.quick_strength import fetch_stock_bars
        except ImportError:
            from quick_strength import fetch_stock_bars
        return list(fetch_stock_bars(sym, n=_FETCH_N) or [])
    except Exception:
        return []


def apply_lifecycle_gate(result, bars, sym=None, enabled=True, fetch=False):
    """挂到 plan_entry 出口的方向主闸：冲突时覆盖现役战法结论。

    只做：① 挂 result["ma_lifecycle"]；② 双确认未过（含阶段1/3/4）时
    把 recommend 压 False、mode→wait；③ 阶段4 额外标 short_allowed。
    unknown（样本不足/取数异常）⇒ 不否决。闸放行 ≠ 买入授权。

    ⚑ `fetch`（默认 **False**）：传入 bars 不足 220 根时是否独立取 330 根。
    - False（默认，纯函数）：不足 ⇒ unknown 放行，**绝不联网**。`plan_entry` 走这条，
      因为 `battle_analyze.analyze(n=330)` 已给够 330 根；测试里的合成 bars 也就不会误打网络。
    - True：仅盘中链 CLI 用（它的 daily_bars 只有 60~80 根）。
    """
    if not isinstance(result, dict):
        return result
    if not enabled:
        result["ma_lifecycle"] = {"enabled": False}
        return result
    try:
        use_bars = bars
        if fetch and (not use_bars or len(use_bars) < 220):
            long_bars = _fetch_long_bars(sym)
            if len(long_bars) > len(use_bars or []):
                use_bars = long_bars
        life = classify(use_bars, sym=sym)
        life["bars_n"] = len(use_bars or [])
        life["bars_source"] = "传入bars" if use_bars is bars else "独立取330根"
    except Exception as exc:                      # noqa: BLE001
        result["ma_lifecycle"] = {"enabled": True, "ok": False,
                                  "reason": "判定异常：%s" % exc}
        return result
    result["ma_lifecycle"] = life
    if not life.get("ok"):
        return result
    if life["allow_long"]:
        return result
    if life["action"] == "flat_or_short":
        result["short_allowed"] = True
    mode = result.get("mode")
    if mode not in (None, "wait"):
        result["mode_before_lifecycle"] = mode
    result["recommend"] = False
    result["mode"] = "wait"
    result["ma_lifecycle_veto"] = True
    result["verdict"] = "均线生命周期·%s｜%s" % (life["verdict"], result.get("verdict") or "")
    result["note"] = ("【日线+周线生命周期闸】%s；战法买点仅作观察，冲突以本规则为主。｜%s"
                      % (life["verdict"], result.get("note") or ""))
    return result


def apply_lifecycle_to_session(out, sym, daily_bars=None, fetch=True):
    """盘中链（session_decide / us_session_decide）出口适配闸。

    两链 decide() 输出 action ∈ {"能买","不买"}（无 recommend/mode），故单独适配：
    双确认未过且原判「能买」⇒ 压成「不买」，冲突以新规则为主；
    unknown ⇒ 原样放行；阶段4 标 short_allowed。核心 decide() 不动，回归测试不受影响。

    ⚑ `fetch` 默认 **True**：盘中链 daily_bars 通常只有 60~80 根，不足 220，
    必须独立取 330 根才判得动（这是唯一允许自动联网的入口）。
    """
    if not isinstance(out, dict):
        return out
    try:
        use = daily_bars or []
        if fetch and len(use) < 220:
            long_bars = _fetch_long_bars(sym)
            if len(long_bars) > len(use):
                use = long_bars
        life = classify(use, sym=sym)
        life["bars_n"] = len(use)
        out["ma_lifecycle"] = life
        if not life.get("ok") or life["allow_long"]:
            return out
        if life["action"] == "flat_or_short":
            out["short_allowed"] = True
        if out.get("action") == "能买":
            out["action"] = "不买"
            out["ma_lifecycle_veto"] = True
            out["reason"] = ("均线生命周期闸·%s（日线+周线双确认未过，冲突以本规则为主）。"
                             "｜原判：%s" % (life["verdict"], out.get("reason") or ""))
    except Exception as exc:                      # noqa: BLE001
        out["ma_lifecycle"] = {"ok": False, "reason": "判定异常：%s" % exc}
    return out


def _selftest():
    """合成四阶段：周线需 40+20=60 根 ⇒ 日线造 600 根（≈86 周）。"""
    import math

    def mk(days, fn):
        out = []
        for i in range(days):
            c = fn(i)
            out.append({"d": (_dt.date(2024, 1, 1) + _dt.timedelta(days=i)).isoformat(),
                        "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6})
        return out

    def top_path(i):
        # 长期上涨后急跌回落到长期均线附近：均线仍多、价格已破短均
        return 10.0 + 0.10 * i if i < 590 else max(60.0, 69.0 - (i - 590) * 3.0)

    n = 600
    cases = [
        ("uptrend",   lambda i: 10.0 + 0.08 * i),                     # 稳定上行
        ("downtrend", lambda i: 90.0 - 0.08 * i),                     # 稳定下行
        ("bottom",    lambda i: 20.0 + 0.4 * math.sin(i / 10.0)),     # 长期均线附近窄幅震荡
        ("top",       top_path),                                       # 先涨后急跌回长期均线
    ]
    ok = True
    for want, fn in cases:
        bars = mk(n, fn)
        d = classify_single(bars, "day")
        w = classify_single(resample_weekly(bars), "week")
        flag = "OK" if d["stage"] == want else "FAIL"
        if flag == "FAIL":
            ok = False
        print("[%s] want=%-10s day=%-10s week=%-10s  %s" %
              (flag, want, d["stage"], w["stage"], d["reason"]))
    short = classify_single(mk(100, lambda i: 10 + 0.05 * i), "day")
    print("[%s] 样本不足 ⇒ ok=%s（闸应放行）" %
          ("OK" if not short["ok"] else "FAIL", short["ok"]))
    ok = ok and (not short["ok"])
    print("SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    import argparse
    ap = argparse.ArgumentParser(description="均线生命周期四阶段（日线50/150/200 + 周线10/30/40）")
    ap.add_argument("code", nargs="?", help="6位A股代码或美股ticker")
    ap.add_argument("--data", help="本地日线 JSON（含 bars 键）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="合成数据自检四阶段")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    bars = None
    if a.data:
        d = json.load(open(a.data, encoding="utf-8"))
        bars = d.get("bars") or (d.get("data", {}) or {}).get("bars")
    if not bars and a.code:
        try:
            from gates.quick_strength import fetch_stock_bars
        except ImportError:
            from quick_strength import fetch_stock_bars
        bars = fetch_stock_bars(a.code, n=330)
    if not bars:
        print("无法取数（免费源不可达或无本地 bars）→ 生命周期判定中止")
        return 1
    res = classify(bars, sym=a.code)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    else:
        print("=== 均线生命周期 · %s ===" % (a.code or "?"))
        print("综合：%s ｜ 动作：%s ｜ allow_long=%s" %
              (res["verdict"], res["action"], res["allow_long"]))
        for k in ("day", "week"):
            s = res[k]
            print("  %-4s %-6s MA%s/MA%s/MA%s = %s/%s/%s  斜率 %s%%/%s%%  收%s" %
                  (k, s.get("stage_cn") or "样本不足",
                   PERIODS[k][0], PERIODS[k][1], PERIODS[k][2],
                   s.get("ma_short"), s.get("ma_mid"), s.get("ma_long"),
                   s.get("slope_mid"), s.get("slope_long"), s.get("close")))
            print("       %s" % s.get("reason"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
