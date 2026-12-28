#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""低吸位置决策器 · 开盘价下探分位 + 上升趋势回测成功率（老罗 2026-12-25 定）。

目标：确定「低吸挂在哪一档」——重点标的 600801 华新建材、603127 昭衍新药。

老罗口径（2026-12-25 17:57 逐条纠正后定稿）：
  1. 低吸折价锚 = **从开盘价开始的下探幅度** open_to_low = (O-L)/O，与 MA5 无关。
  2. 分位数 P ≠ 成交概率：挂单价 = 开盘价 × (1 - d%)，只有当日下探 ≥ d% 才成交；
     历史成交率 = 开盘下探幅度 ≥ d% 的交易日占比（P50→50%、P75→25%、P90→10%）。
  3. 回测只在**上升趋势**中做（双均线 P1/P2，见 gates/ma_lifecycle.py），
     且用**前一日**收盘的趋势状态决定今日是否允许低吸 ⇒ 无前视、盘中可执行。
  4. 成败定义（老罗原话）：「买入到收盘亏损超过1%算失败，亏损小于等于1%或者盈利算成功」
     ⇒ 成交价 buy = O×(1-d/100)，若 L ≤ buy 视为成交；
       ret = (C - buy)/buy × 100；ret < -fail_loss 为失败，ret >= -fail_loss 为成功。
  5. 同时输出滚动 MA 临界价与情景轨迹（辅助参考，不作低吸折价锚）。

fail-closed：bars 不足或取数失败 ⇒ ok=False，不臆造分位或成功率。
用法：
  python gates/dip_buy.py 600801 603127 --open 27.98
  python gates/dip_buy.py 600801 --trend p1p2 --json
  python gates/dip_buy.py 600801 --trend p1 --dips 1,2,3,4
"""
import argparse
import datetime
import json
import os
import sys

MIN_BARS = 30
DEFAULT_DIPS = (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 7.0)
# 个股定档扫描网格（老罗 2026-12-28：「参数不能写死，按个股数据确定」）：
# 细网格回测后由 suggest_dips_from_table 按该股自身成交率/成功率曲线选档。
GRID_DIPS = tuple(round(0.4 + 0.2 * i, 1) for i in range(26))  # 0.4% ~ 5.4%
TARGET_WIN = 80.0   # 选档成功率底线（沿用 pick_dip 的 min_win，非价格百分比）
MIN_FILLED = 8      # 单档最小成交笔数，防小样本噪声


def percentile(values, p):
    """线性插值分位数，p∈[0,1]；空序列返回 None。"""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def critical_close(closes, ma_n):
    """收盘恰好等于 MA(ma_n) 的价格 = 前 ma_n-1 日收盘均值。"""
    if len(closes) < ma_n - 1 or ma_n < 2:
        return None
    return sum(closes[-(ma_n - 1):]) / (ma_n - 1)


def future_weekdays(n, last_date=None):
    """生成接下来 n 个工作日标签（仅跳周末，不处理法定节假日）。"""
    d = datetime.date.fromisoformat(last_date) if last_date else datetime.date.today()
    out = []
    while len(out) < n:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


def forecast(closes, days=4, ma_n=5, scenarios=None, last_date=None):
    """未来 days 日：临界价递推 + 各情景 MA 轨迹（辅助参考）。"""
    if len(closes) < max(ma_n, MIN_BARS):
        return {"ok": False, "reason": "历史收盘不足 %d 根" % ma_n}
    scenarios = scenarios or {"横盘": [closes[-1]] * days}
    dates = future_weekdays(days, last_date)
    crit_path = []
    c_crit = list(closes)
    for dt in dates:
        v = critical_close(c_crit, ma_n)
        crit_path.append({"date": dt, "critical": round(v, 3)})
        c_crit.append(v)
    out = {"ok": True, "ma_n": ma_n, "critical_path": crit_path, "scenarios": {}}
    for name, seq in scenarios.items():
        if len(seq) != days:
            continue
        c = list(closes)
        path = []
        for dt, px in zip(dates, seq):
            c.append(px)
            ma = sum(c[-ma_n:]) / ma_n
            path.append({"date": dt, "close": round(px, 3),
                         "ma": round(ma, 3),
                         "dev_pct": round((px / ma - 1) * 100, 2)})
        out["scenarios"][name] = path
    return out


def wick_stats(bars, window=60, ma_n=5):
    """近 window 日插针波动分布：开盘下探为主锚，其余为旁证。"""
    s = bars[-window:]
    if len(s) < ma_n + 5:
        return {"ok": False, "reason": "样本不足 %d 根" % (ma_n + 5)}
    closes_all = [b["c"] for b in bars]
    start = len(bars) - len(s)
    o2l, l2pc, c2l, b2l, amp, brk = [], [], [], [], [], []
    for i, b in enumerate(s):
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        prev_c = closes_all[start + i - 1] if start + i > 0 else c
        if o > 0:
            o2l.append((o - l) / o * 100)
        if prev_c > 0:
            l2pc.append((l - prev_c) / prev_c * 100)
        if c > 0:
            c2l.append((c - l) / c * 100)
        base = min(o, c)
        if base > 0:
            b2l.append((base - l) / base * 100)
        if prev_c > 0:
            amp.append((h - l) / prev_c * 100)
        idx = start + i
        if idx >= ma_n:
            ma = sum(closes_all[idx - ma_n:idx]) / ma_n
            if l < ma and c >= ma:
                brk.append((ma - l) / ma * 100)
    def dist(a):
        return {"n": len(a),
                "p50": round(percentile(a, .50), 2) if a else None,
                "p75": round(percentile(a, .75), 2) if a else None,
                "p90": round(percentile(a, .90), 2) if a else None,
                "max": round(max(a), 2) if a else None}
    return {"ok": True, "window": len(s), "ma_n": ma_n,
            "open_to_low": dist(o2l),
            "low_vs_prev_close": dist(l2pc),
            "close_to_low": dist(c2l),
            "body_to_low": dist(b2l),
            "intraday_amp": dist(amp),
            "ma_break_recover": dist(brk)}


def entry_bands(critical, wick, key="ma_break_recover"):
    """均线锚挂单带：临界价 × (1 - 分位%)（辅助参考，非低吸主锚）。"""
    d = wick.get(key) or {}
    base = {"ok": False, "reason": "无插针分位数据"}
    if not critical or not d.get("p50"):
        return base
    out = {"ok": True, "critical": critical, "basis": key}
    for p in ("p50", "p75", "p90"):
        if d.get(p) is not None:
            out[p] = round(critical * (1 - d[p] / 100.0), 3)
    return out


def open_dip_bands(open_px, wick, key="open_to_low"):
    """开盘锚低吸挂单带：开盘价 × (1 - 开盘下探分位%)。
    成交概率 = 1 - 对应分位（P50→50%、P75→25%、P90→10%）。
    """
    d = wick.get(key) or {}
    base = {"ok": False, "reason": "无开盘下探分位数据"}
    if not open_px or not d.get("p50"):
        return base
    out = {"ok": True, "open": open_px, "basis": key}
    for p, q in (("p50", .50), ("p75", .75), ("p90", .90)):
        if d.get(p) is not None:
            out[p] = round(open_px * (1 - d[p] / 100.0), 3)
            # 挂单价=开盘×(1−P_q下探%) ⇒ 恰有 (1−q) 比例的交易日下探更深、能接到
            out["fill_rate_" + p] = round((1.0 - q) * 100, 1)
    return out


def _ma_lifecycle():
    try:
        from gates import ma_lifecycle
        return ma_lifecycle
    except ImportError:
        import ma_lifecycle
        return ma_lifecycle


def trend_ok(bars, idx, mode="p1p2"):
    """第 idx 日开盘前可用的趋势状态（只用 bars[:idx]，无前视）。
    mode: p1p2 = 双均线 P1/P2 上升趋势；p1 = 仅 P1；ma50 = 收盘>MA50 且 MA50 上行。
    """
    if idx < 30:
        return False
    if mode in ("p1p2", "p1"):
        ml = _ma_lifecycle()
        r = ml.classify(bars[:idx])
        if not r.get("ok"):
            return False
        tier = r.get("tier")
        return tier == 1 if mode == "p1" else tier in (1, 2)
    if mode == "ma50":
        c = [b["c"] for b in bars[:idx]]
        if len(c) < 60:
            return False
        ma50 = sum(c[-50:]) / 50.0
        ma50_prev = sum(c[-55:-5]) / 50.0
        return c[-1] > ma50 and ma50 > ma50_prev
    raise ValueError("unknown trend mode: %s" % mode)


def drop_unclosed(bars, us=False, now=None):
    """铁律18：末根日期晚于最近已完成交易日 ⇒ 盘中半日 bar，剔除后再回测。

    只做本地时钟 + 日期比较，不联网；时钟异常时回退原 bars（不误杀）。
    """
    if not bars:
        return bars
    try:
        from bars_source import last_completed_session
        need = last_completed_session("US" if us else "ASH", now=now).isoformat()
        if str(bars[-1].get("d") or "") > need:
            return bars[:-1]
    except Exception:                           # noqa: BLE001
        pass
    return bars


def backtest_dip(bars, mode="p1p2", dips=DEFAULT_DIPS, fail_loss=1.0,
                 use_prev_trend=True, start_idx=None, us=False, now=None):
    """上升趋势低吸回测。
    规则：前一日趋势为上升趋势 ⇒ 当日挂 O×(1-d/100)；若 L≤buy 视为成交，
    收盘 C 相对 buy 的收益 < -fail_loss 算失败，其余算成功。

    ⚑ 美股 24h 口径（老罗 2026-12-25 拍板 A +「盘前夜盘也算」）：
      历史多年 24×5 分钟不可得 ⇒ 回测分母仍只用常规盘日线 O/L/C（不臆造盘前夜盘胜率）；
      实盘执行按 24h 任意时段（夜盘 20:00–03:59 / 盘前 04:00–09:30 / 常规盘 / 盘后）
      触及挂单价即成交，盘前夜盘出现更低价则优先捡，见 best_extended_buy。
    """
    bars = drop_unclosed(bars, us=us, now=now)
    if not bars or len(bars) < MIN_BARS + 5:
        return {"ok": False, "reason": "bars 不足"}
    dips = sorted(set(float(x) for x in dips))
    start = max(start_idx or 0, MIN_BARS)
    all_dips = [(b["o"] - b["l"]) / b["o"] * 100 for b in bars[start:]
                if b.get("o", 0) > 0]
    rows = {d: {"dip_pct": d, "trend_days": 0, "filled": 0, "wins": 0,
                "rets": [], "losses": 0, "worst": None} for d in dips}
    trend_days = 0
    trend_dip_vals = []
    for i in range(start, len(bars)):
        b = bars[i]
        o, l, c = b["o"], b["l"], b["c"]
        if o <= 0 or c <= 0:
            continue
        ti = i if use_prev_trend else i + 1
        if not trend_ok(bars, ti, mode=mode):
            continue
        trend_days += 1
        trend_dip_vals.append((o - l) / o * 100)
        for d in dips:
            r = rows[d]
            r["trend_days"] += 1
            buy = o * (1 - d / 100.0)
            if l <= buy:
                r["filled"] += 1
                ret = (c - buy) / buy * 100.0
                r["rets"].append(ret)
                if ret >= -fail_loss - 1e-9:  # 恰好 -1% 算成功（老罗口径）
                    r["wins"] += 1
                else:
                    r["losses"] += 1
                r["worst"] = ret if r["worst"] is None else min(r["worst"], ret)
    if trend_days == 0:
        return {"ok": False, "reason": "上升趋势样本为 0（bars 不足或指定趋势档未出现）"}
    table = []
    for d in dips:
        r = rows[d]
        n = r["filled"]
        rets = r["rets"]
        table.append({
            "dip_pct": d,
            "trend_days": r["trend_days"],
            "filled": n,
            "fill_rate": round(n / r["trend_days"] * 100, 1),
            "wins": r["wins"],
            "losses": r["losses"],
            "win_rate": round(r["wins"] / n * 100, 1) if n else None,
            "avg_ret": round(sum(rets) / n, 2) if n else None,
            "worst_ret": round(r["worst"], 2) if r["worst"] is not None else None,
        })
    return {"ok": True, "mode": mode, "fail_loss": fail_loss,
            "use_prev_trend": use_prev_trend,
            "session_basis": (
                "24h可执行（夜盘/盘前/盘中/盘后触及即成交）；回测分母仅常规盘日线O×(1−d%)→C，"
                "盘前夜盘更低价属额外便宜、不虚增胜率" if us else "A股常规盘日线O×(1−d%)→C"),
            "from": bars[start]["d"], "to": bars[-1]["d"],
            "trend_days": trend_days, "total_days": len(bars) - start,
            "trend_open_dip": {"p50": round(percentile(trend_dip_vals, .50), 2),
                               "p75": round(percentile(trend_dip_vals, .75), 2),
                               "p90": round(percentile(trend_dip_vals, .90), 2)},
            "all_open_dip": {"p50": round(percentile(all_dips, .50), 2),
                             "p75": round(percentile(all_dips, .75), 2),
                             "p90": round(percentile(all_dips, .90), 2)},
            "table": table}


def backtest_for_entry(bars, entry, last_close=None, mode="p1p2",
                       fail_loss=1.0, start_idx=None):
    """给主引擎推荐档附回测证据：取「相对基准收盘的折价 d」对应开盘锚档回测。

    ⚑ 口径：主引擎的 entry 是次日预挂绝对价，回测的挂单是「当日开盘 O×(1−d)」。
      这里用 d=(last_close−entry)/last_close 近似（等价于次日平开假设），
      实操仍按**当日开盘价×同折价**挂单；报告须标明这一近似，不得混同。
    非低吸档（entry >= last_close）或无 bars ⇒ ok=False，不硬套。
    """
    if not bars or entry is None:
        return {"ok": False, "reason": "无 bars 或买价"}
    if last_close is None:
        last_close = bars[-1].get("c")
    if not last_close or entry >= last_close:
        return {"ok": False, "reason": "非低吸档（买价不低于基准收盘）"}
    dip = round((last_close - entry) / last_close * 100.0, 2)
    bt = backtest_dip(bars, mode=mode, dips=(dip,), fail_loss=fail_loss,
                      start_idx=start_idx)
    if not bt.get("ok"):
        return bt
    row = dict(bt["table"][0])
    row.update({"ok": True, "dip_from_close": dip,
                "basis": "当日开盘价×(1−折价)；此处按次日平开近似",
                "from": bt["from"], "to": bt["to"],
                "trend_days": bt["trend_days"], "mode": bt["mode"],
                "fail_loss": bt["fail_loss"]})
    return row


def suggest_dips_from_table(table, target_win=TARGET_WIN, min_filled=MIN_FILLED,
                            min_gap=0.3):
    """按**个股自身回测曲线**选分批低吸折价档，不写死任何百分比（老罗 2026-12-28 定）。

    判据（可解释、无价格魔数）：
      1. 第一档 = 成功率 ≥ target_win 且成交笔数 ≥ min_filled 的档中**成交率最高**者
         ⇒ 在不降胜率的前提下尽量浅挂，不让「本来能买到的价」被卡死；
      2. 第二档 = 更深的达标档（d ≥ d1 + min_gap）中**均值>0 且成功率最高**者
         ⇒ 给深坑留第二笔，不把第二笔接在负期望档上；无均值>0 的更深达标档则只出一档；
      3. 无达标档 / 样本不足 ⇒ ok=False，fail-closed，不臆造档位。
    """
    cand = [r for r in (table or [])
            if r.get("win_rate") is not None and r.get("fill_rate") is not None
            and r.get("filled", 0) >= min_filled and r["win_rate"] >= target_win]
    if not cand:
        return {"ok": False, "reason": "无满足成功率≥%.1f%%且成交≥%d笔的档，不臆造档位"
                % (target_win, min_filled)}
    d1 = max(cand, key=lambda r: (r["fill_rate"], r["win_rate"], -r["dip_pct"]))
    deeper = [r for r in cand if r["dip_pct"] >= d1["dip_pct"] + min_gap]
    positive = [r for r in deeper if (r.get("avg_ret") or 0) > 0]
    if positive:
        d2 = max(positive, key=lambda r: (r["win_rate"], r["avg_ret"], r["fill_rate"], -r["dip_pct"]))
        picks = [d1, d2]
    else:
        # 更深的达标档全为负期望 ⇒ 只出一档，绝不把第二笔接在亏损期望档上
        picks = [d1]
    return {"ok": True, "dips": tuple(r["dip_pct"] for r in picks),
            "weights": tuple(round(1.0 / len(picks), 3) for _ in picks),
            "target_win": target_win, "min_filled": min_filled,
            "qualified": True, "auto": True,
            "rule": "第一档=达标中成交率最高（最浅且胜率≥%.1f%%）；第二档=更深达标档中均值>0且成功率最高"
                    % target_win,
            "picks": picks}


def suggest_dips(bars, mode="p1p2", fail_loss=1.0, target_win=TARGET_WIN,
                 min_filled=MIN_FILLED, start_idx=None, us=False,
                 grid=GRID_DIPS):
    """用个股细网格回测自动定档；返回自带 bt，主引擎可直接复用。"""
    bt = backtest_dip(bars, mode=mode, dips=grid, fail_loss=fail_loss,
                      start_idx=start_idx, us=us)
    if not bt.get("ok"):
        return {"ok": False, "reason": bt.get("reason"), "bt": bt}
    sel = suggest_dips_from_table(bt["table"], target_win=target_win,
                                  min_filled=min_filled)
    sel["bt"] = bt
    return sel


def split_plan(open_px=None, dips=None, weights=None, bt=None,
               stop=None, min_win=None, us=False):
    """分批低吸计划（老罗 2026-12-28 定：**按个股数据自动定档，禁止写死百分比**）。

    dips=None 时由 suggest_dips_from_table 按 bt 的个股回测曲线自动选档；
    显式传 dips/weights 仅供手工指定或单测。每档价 = 次日开盘价 O × (1 − dip%)；
    open_px=None 时只给比例与回测证据，不臆造价格。
    us=True ⇒ 美股 24h 可执行：夜盘/盘前/盘中/盘后任一触及即成交，盘前夜盘更低价优先捡。
    """
    table = (bt or {}).get("table") or []
    auto = False
    selection = None
    if dips is None:
        if not table:
            return {"ok": False, "reason": "无个股回测数据，无法自动定档"}
        selection = suggest_dips_from_table(table)
        if not selection.get("ok"):
            return selection
        dips, weights = selection["dips"], selection["weights"]
        auto = True
    else:
        if not dips:
            return {"ok": False, "reason": "无低吸档位"}
        if weights is None:
            # 不先 round 到 3 位：3 档及以上 round(1/n,3) 求和会偏离 1（如 0.999）被误拒
            weights = tuple(1.0 / len(dips) for _ in dips)
    if len(dips) != len(weights) or abs(sum(float(w) for w in weights) - 1.0) > 1e-6:
        return {"ok": False, "reason": "dips/weights 长度不等或权重之和不为 1"}
    by_dip = {r["dip_pct"]: r for r in table}
    tranches = []
    for d, w in zip(dips, weights):
        d = float(d)
        ev = by_dip.get(d)
        if ev is None and table:
            ev = min(table, key=lambda r: abs(r["dip_pct"] - d))
            if abs(ev["dip_pct"] - d) > 0.01:
                ev = None
        tr = {"dip_pct": d, "weight": round(float(w), 3),
              "buy": round(open_px * (1 - d / 100.0), 3) if open_px else None,
              "hist_fill_rate": ev["fill_rate"] if ev else None,
              "hist_win_rate": ev["win_rate"] if ev else None,
              "avg_ret": ev.get("avg_ret") if ev else None,
              "worst_ret": ev.get("worst_ret") if ev else None,
              "filled": ev.get("filled") if ev else None}
        tranches.append(tr)
    ok_bt = bool(bt and bt.get("ok"))
    if min_win is not None:
        if not ok_bt:
            return {"ok": False, "reason": "无有效个股回测数据，无法校验成功率门槛"}
        bad = [t["dip_pct"] for t in tranches
               if t["hist_win_rate"] is None or t["hist_win_rate"] < min_win]
        if bad:
            return {"ok": False, "reason": "以下档历史成功率 <%.1f%%: %s" %
                    (min_win, bad), "tranches": tranches}
    return {"ok": True,
            "basis": ("24h 任意时段（夜盘/盘前/盘中/盘后）触及即成交；基准＝次日开盘价 O × (1 − dip%)，"
                      "盘前夜盘更低价优先捡；回测分母仅常规盘日线" if us else
                      "次日开盘价 O × (1 − dip%)（非昨收、非MA5）"),
            "extended_hours": bool(us),
            "auto": auto,
            "selection": ({"rule": selection["rule"],
                           "target_win": selection["target_win"],
                           "min_filled": selection["min_filled"]} if selection else None),
            "open": open_px, "stop": stop,
            "tranches": tranches,
            "bt_ok": ok_bt,
            "bt_meta": ({"mode": bt["mode"], "from": bt["from"], "to": bt["to"],
                         "trend_days": bt["trend_days"],
                         "fail_loss": bt["fail_loss"],
                         "session_basis": bt.get("session_basis")} if ok_bt else None)}


EXTENDED_SESSIONS = ("overnight", "premarket", "regular", "afterhours")
SESSION_LABELS = {"overnight": "夜盘(20:00–03:59 ET)",
                  "premarket": "盘前(04:00–09:30 ET)",
                  "regular": "常规盘(09:30–16:00 ET)",
                  "afterhours": "盘后(16:00–20:00 ET)"}


def best_extended_buy(limit_px, session_lows=None, regular_open=None):
    """美股 24h 低吸执行价（老罗 2026-12-25：「盘前夜盘也算，能捡便宜为什么不捡」）。

    美股 24h 可成交 ⇒ 低吸挂单不限常规盘 09:30 开盘价；夜盘/盘前/常规盘/盘后
    任一时段触及挂单价即成交，出现更低价就按更低价捡（限价上界 = min(挂单价, 观测低价)）。
    session_lows 只放**真实观测**到的时段最低价，缺的时段不臆造；未观测到 ≤ 挂单价
    的价格时 filled=False，不假设成交。
    """
    if not isinstance(limit_px, (int, float)) or limit_px <= 0:
        return {"ok": False, "reason": "无有效挂单价"}
    lows = {k: float(v) for k, v in (session_lows or {}).items()
            if k in EXTENDED_SESSIONS and isinstance(v, (int, float)) and v > 0}
    if isinstance(regular_open, (int, float)) and regular_open > 0:
        lows.setdefault("regular", float(regular_open))
    hits = {k: v for k, v in lows.items() if v <= limit_px}
    if not hits:
        return {"ok": True, "filled": False, "limit_px": round(limit_px, 4),
                "buy_px": None, "session": None, "session_label": None,
                "observed": {k: round(v, 4) for k, v in lows.items()},
                "note": "已观测时段最低价均高于挂单价 ⇒ 未成交（未观测时段不作假设）"}
    sess = min(hits, key=lambda k: hits[k])
    px = hits[sess]
    return {"ok": True, "filled": True, "limit_px": round(limit_px, 4),
            "buy_px": round(px, 4), "session": sess,
            "session_label": SESSION_LABELS.get(sess, sess),
            "saved_pct": round((limit_px - px) / limit_px * 100.0, 2),
            "observed": {k: round(v, 4) for k, v in lows.items()},
            "note": "24h 任意时段触及即成交；%s 观测低价 %.3f ≤ 挂单价 %.3f，"
                    "优先按更低价捡（限价上界取两者较低）"
                    % (SESSION_LABELS.get(sess, sess), px, limit_px)}


def session_lows_from_quote(q):
    """从 Nasdaq 实时报价提取**真实观测**时段最低价；无观测的时段不臆造。

    q = fetch_market.fetch_us 的 quote（session / low / ohlc_basis / extended）。
    仅 ohlc_basis == "today" 的当日区间低点入表；快照/缓存/离线口径一律不认。
    """
    if not isinstance(q, dict):
        return {}
    lows = {}
    sess = str(q.get("session") or "").lower()
    low = q.get("low")
    if isinstance(low, (int, float)) and low > 0 and q.get("ohlc_basis") == "today":
        if "pre" in sess:
            key = "premarket"
        elif "after" in sess:
            key = "afterhours"
        elif "open" in sess or "trading session" in sess:
            key = "regular"
        else:
            key = None
        if key:
            lows[key] = float(low)
    ext = q.get("extended")
    if isinstance(ext, dict):
        elow = ext.get("low")
        if isinstance(elow, (int, float)) and elow > 0:
            esess = str(ext.get("session") or sess).lower()
            if "pre" in esess:
                lows.setdefault("premarket", float(elow))
            elif "after" in esess:
                lows.setdefault("afterhours", float(elow))
    return lows


def extended_buy_plan(split, session_lows=None, regular_open=None):
    """把 24h 真实观测时段低点套到自动定档分批价上，给出实际可捡价。

    不与 best_extended_buy 重复臆造：未观测到 ≤ 挂单价的时段仍 filled=False。
    """
    if not (split and split.get("ok")):
        return {"ok": False, "reason": "无有效分批低吸计划"}
    tranches = []
    for t in split.get("tranches") or []:
        ev = best_extended_buy(t.get("buy"), session_lows=session_lows,
                               regular_open=regular_open)
        row = dict(t)
        row["extended"] = ev
        tranches.append(row)
    return {"ok": True, "extended_hours": True,
            "session_lows": {k: round(v, 4) for k, v in (session_lows or {}).items()},
            "tranches": tranches,
            "any_filled": any((x.get("extended") or {}).get("filled") for x in tranches)}


def pick_dip(bt, min_fill=15.0, min_win=80.0):
    """在成交率≥min_fill 且成功率≥min_win 的档中，取成功率最高、成交率次优者；
    若没有达标档，返回成交率≥min_fill 中成功率最高者。
    """
    if not bt.get("ok"):
        return None
    cand = [r for r in bt["table"] if r["fill_rate"] >= min_fill and r["win_rate"] is not None]
    ok = [r for r in cand if r["win_rate"] >= min_win]
    pool = ok or cand
    if not pool:
        return None
    best = max(pool, key=lambda r: (r["win_rate"], r["fill_rate"], -r["dip_pct"]))
    return {"dip_pct": best["dip_pct"], "fill_rate": best["fill_rate"],
            "win_rate": best["win_rate"], "avg_ret": best["avg_ret"],
            "qualified": bool(ok)}


def build(code, bars, days=4, ma_n=5, window=60, last_date=None, scenarios=None,
          open_px=None, trend="p1p2", dips=GRID_DIPS, fail_loss=1.0,
          start_idx=None, us=False):
    """总入口：bars=[{d,o,h,l,c,v}] 旧→新。

    2026-12-28 口径统一：CLI 默认走细网格 GRID_DIPS + split_plan 自动定档，
    与主引擎 battle_analyze 完全一致；pick/live 仅保留作旧口径参考。
    """
    if not bars or len(bars) < max(ma_n, MIN_BARS):
        return {"ok": False, "code": code, "reason": "bars 不足或取数失败"}
    closes = [b["c"] for b in bars]
    fc = forecast(closes, days=days, ma_n=ma_n, scenarios=scenarios,
                  last_date=bars[-1].get("d") or last_date)
    wk = wick_stats(bars, window=window, ma_n=ma_n)
    bands = {}
    if fc.get("ok") and wk.get("ok"):
        for row in fc["critical_path"]:
            bands[row["date"]] = entry_bands(row["critical"], wk)
    obands = open_dip_bands(open_px, wk) if open_px else None
    bt = backtest_dip(bars, mode=trend, dips=dips, fail_loss=fail_loss,
                      start_idx=start_idx, us=us)
    split = split_plan(open_px=open_px, bt=bt, us=us) if bt.get("ok") else None
    pick = pick_dip(bt)
    live = None
    if open_px and pick:
        buy = round(open_px * (1 - pick["dip_pct"] / 100.0), 3)
        live = {"open": open_px, "dip_pct": pick["dip_pct"], "buy": buy,
                "hist_fill_rate": pick["fill_rate"], "hist_win_rate": pick["win_rate"]}
    return {"ok": True, "code": code,
            "as_of": bars[-1].get("d"), "close": closes[-1],
            "forecast": fc, "wick": wk, "entry_bands": bands,
            "open_dip_bands": obands, "backtest": bt, "split": split,
            "pick": pick, "live": live}


def render(res):
    if not res.get("ok"):
        print("取数/样本不足，不输出预判：%s" % res.get("reason"))
        return
    print("=== %s 低吸位置决策 · 基准 %s 收 %.3f ===" %
          (res["code"], res["as_of"], res["close"]))
    bt = res["backtest"]
    if bt.get("ok"):
        print("\n[1] 上升趋势回测（%s；%s→%s；趋势日 %d/%d；判定=买入到收盘亏损>%.1f%%为失败）" %
              (bt["mode"], bt["from"], bt["to"], bt["trend_days"], bt["total_days"],
               bt["fail_loss"]))
        if bt.get("session_basis"):
            print("  时段口径：%s" % bt["session_basis"])
        print("  趋势日开盘下探分位：P50 %.2f%% / P75 %.2f%% / P90 %.2f%%（全样本 %.2f/%.2f/%.2f）" %
              (bt["trend_open_dip"]["p50"], bt["trend_open_dip"]["p75"],
               bt["trend_open_dip"]["p90"], bt["all_open_dip"]["p50"],
               bt["all_open_dip"]["p75"], bt["all_open_dip"]["p90"]))
        print("  %-8s %7s %7s %7s %7s %9s %9s" %
              ("折价", "成交率", "成交笔", "成功率", "失败笔", "平均收益", "最差单笔"))
        for r in bt["table"]:
            print("  −%-7.1f%% %6.1f%% %7d %6s%% %7d %8s%% %8s%%" %
                  (r["dip_pct"], r["fill_rate"], r["filled"],
                   "—" if r["win_rate"] is None else "%.1f" % r["win_rate"],
                   r["losses"],
                   "—" if r["avg_ret"] is None else "%+.2f" % r["avg_ret"],
                   "—" if r["worst_ret"] is None else "%+.2f" % r["worst_ret"]))
        sp = res.get("split")
        if sp and sp.get("ok"):
            print("\n[1b] 自动定档分批低吸计划（按本股回测曲线，与主引擎同口径）")
            for t in sp["tranches"]:
                buy_txt = (" ⇒ 挂 %.3f" % t["buy"]) if t.get("buy") else ""
                print("  开盘 −%.1f%% 买%.0f%%%s（成交率 %s%% / 成功率 %s%% / 均值 %s / 最差 %s）" %
                      (t["dip_pct"], t["weight"] * 100, buy_txt,
                       t["hist_fill_rate"], t["hist_win_rate"],
                       "—" if t["avg_ret"] is None else "%+.2f%%" % t["avg_ret"],
                       "—" if t["worst_ret"] is None else "%+.2f%%" % t["worst_ret"]))
        elif sp:
            print("\n[1b] 自动定档不可用：%s" % sp.get("reason"))
        pk = res["pick"]
        if pk:
            print("  （旧口径参考 pick_dip：开盘 −%.1f%%、成功率 %.1f%%；不作为主推）" %
                  (pk["dip_pct"], pk["win_rate"]))
    else:
        print("\n[1] 上升趋势回测不可用：%s" % bt.get("reason"))
    if res.get("live"):
        lv = res["live"]
        print("  （旧口径参考挂单价：开盘 %.3f × (1−%.1f%%) = %.3f）" %
              (lv["open"], lv["dip_pct"], lv["buy"]))
    wk = res["wick"]
    if wk.get("ok"):
        print("\n[2] 近 %d 日插针波动分布（%%）" % wk["window"])
        for k, label in (("open_to_low", "开盘→最低下探"),
                         ("low_vs_prev_close", "低点相对昨收"),
                         ("close_to_low", "收盘→最低下插"),
                         ("intraday_amp", "日内振幅"),
                         ("ma_break_recover", "盘中破MA但收盘收回·下破MA幅度")):
            d = wk[k]
            print("  %-26s n=%3d  P50 %6.2f  P75 %6.2f  P90 %6.2f  max %6.2f" %
                  (label, d["n"], d["p50"] or 0, d["p75"] or 0, d["p90"] or 0, d["max"] or 0))
        ob = res.get("open_dip_bands")
        if ob and ob.get("ok"):
            print("\n[3] 开盘锚挂单带（成交概率 = 1−分位）")
            print("  开盘 %.3f → P50 %.3f(约%.0f%%接到) / P75 %.3f(约%.0f%%) / P90 %.3f(约%.0f%%)" %
                  (ob["open"], ob["p50"], ob["fill_rate_p50"],
                   ob["p75"], ob["fill_rate_p75"], ob["p90"], ob["fill_rate_p90"]))
        print("  止损缓冲参考：开盘下探 P90=%.2f%% / max=%.2f%%，止损须放在该范围之外" %
              (wk["open_to_low"]["p90"], wk["open_to_low"]["max"]))
    fc = res["forecast"]
    if fc.get("ok"):
        print("\n[4] 辅助：收盘=当日MA%d 临界价" % fc["ma_n"])
        print("  " + " / ".join("%s %.3f" % (r["date"][5:], r["critical"])
                                for r in fc["critical_path"]))


def main():
    ap = argparse.ArgumentParser(description="低吸位置决策：开盘下探 + 上升趋势回测成功率")
    ap.add_argument("codes", nargs="+", help="1个或多个A股代码")
    ap.add_argument("--ma", type=int, default=5, help="辅助均线周期，默认5")
    ap.add_argument("--days", type=int, default=4, help="辅助未来交易日数，默认4")
    ap.add_argument("--window", type=int, default=60, help="插针统计窗口，默认60日")
    ap.add_argument("--trend", default="p1p2", choices=("p1p2", "p1", "ma50"),
                    help="上升趋势口径，默认双均线P1/P2")
    ap.add_argument("--dips", default=",".join(str(x) for x in GRID_DIPS),
                    help="回测折价档(%)，默认细网格 0.4~5.4 供自动定档，逗号分隔")
    ap.add_argument("--fail-loss", type=float, default=1.0,
                    help="失败阈值(%)，默认1.0：买入到收盘亏损>1%%算失败")
    ap.add_argument("--open", type=float, dest="open_px",
                    help="给定当日开盘价以输出可执行低吸挂单价")
    ap.add_argument("--bars", type=int, default=330,
                    help="取数根数，默认330（与主引擎 battle_analyze n=330 同源同窗）")
    ap.add_argument("--data", help="本地日线 JSON（含 bars 键）")
    ap.add_argument("--us", action="store_true",
                    help="美股 24h 可执行口径（夜盘/盘前/盘中/盘后触及即成交，回测分母仅常规盘日线）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _root not in sys.path:
        sys.path.insert(0, _root)
    dips = [float(x) for x in a.dips.split(",") if x.strip()]
    all_out = []
    for code in a.codes:
        bars = None
        if a.data and len(a.codes) == 1:
            d = json.load(open(a.data, encoding="utf-8"))
            bars = d.get("bars") or (d.get("data", {}) or {}).get("bars")
        if not bars:
            # ★ 与主引擎 battle_analyze 同源（bars_source），避免前复权/不复权
            #   与当日未收盘 bar 导致 CLI 与报告自动定档分叉。
            try:
                from bars_source import ash_bars as _ash_bars, us_quote as _us_quote
                if a.us:
                    bars = list((_us_quote(code, min_bars=a.bars)).get("bars") or [])
                else:
                    import probe_intraday as _am
                    bars, _, _ = _ash_bars(_am.prefix_of(code), code, n=a.bars)
            except (ImportError, AttributeError):
                try:
                    from gates.quick_strength import fetch_stock_bars
                except ImportError:
                    from quick_strength import fetch_stock_bars
                bars = fetch_stock_bars(code, n=a.bars)
        res = build(code, bars, days=a.days, ma_n=a.ma, window=a.window,
                    open_px=a.open_px, trend=a.trend, dips=dips,
                    fail_loss=a.fail_loss, us=a.us)
        all_out.append(res)
    if a.json:
        print(json.dumps(all_out if len(all_out) > 1 else all_out[0],
                         ensure_ascii=False, indent=2))
    else:
        for res in all_out:
            render(res)
    return 0 if all(r.get("ok") and (r.get("backtest") or {}).get("ok") for r in all_out) else 1


if __name__ == "__main__":
    sys.exit(main())
