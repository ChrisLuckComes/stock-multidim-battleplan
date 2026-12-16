# -*- coding: utf-8 -*-
"""各战法「移动止盈退出」盈亏比回测（与 backtest_battleplan 同一预测链）。

★ 2026-12-16 老罗要求：回测各种战法的盈亏比，**按移动止盈退出**来算，
  不追求胜率，追求「总赚钱 > 总亏钱」。所以本脚本对同一条推荐档同时跑两套退出：

  fixed : 原口径 —— 固定目标 t1_used / 固定止损 stop（与 backtest_battleplan.evaluate 同）。
  trail : 移动止盈 —— 文档 references/risk-exit.md 的落地：
          ① 初始止损 = 推荐档止损 rec["stop"]（策略结构失效位，与 R 同一分母）；
          ② 达 t1_used 减 partial_t1（默认 1/2），止损上移到成本；
          ③ 达 t2_used 再减 partial_t2（默认 1/2），剩余继续跟；
          ④ 其余仓位移动止损：止损只上移 = max(现止损, 持仓期最高价 − trail_atr×ATR)，
             浮盈 ≥ be_r×R 时止损至少上移到成本；
          ⑤ 触止损/到期按真实成交价出场（A 股 T+1：买入当日不卖，从次根 bar 起判）。
  ⚑ 同一条信号两种退出的样本完全一致（同 rec），差异只来自退出规则。

口径：
  · 数据 data/screener.db（前复权），严格 bars[:i+1] 无前视；每 (code, T) 预测一次。
  · 采样忽略 plan.recommend / execution_block（否则被暂停的战法无样本 → 无法验证暂停
    是否合理），只记录 plan_recommend / execution_block 供分组对照。
  · 成本：往返 0.20%（ROUND_TRIP）。
  · 不追求胜率：主看 net_r（ΣR，>0 才赚钱）、pf（总盈利R/总亏损R）、avg_r。

用法：
  python research/backtest_trailing.py --stocks 600 --dates 16 --horizon 20 \
         --out scratch/bt_trail.json
  python research/backtest_trailing.py --stocks 60 --dates 3 --horizon 10   # 冒烟
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "gates"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_battleplan as BT  # noqa: E402

ROUND_TRIP = 0.002
TACTICS = ("line_pullback", "platform_break", "flag_tl_break", "w_bottom_break",
           "impulse_pause", "downtrend_tl_break", "ma_bull_align",
           "ma_reclaim_break", "meteor_pit")


def _entry_fill(rec, future, last_c):
    """T+1 起找第一根成交 bar。返回 (idx, fill_px) 或 (None, None)。

    ⚑ 跳空低开把成交价压到止损边上（fill - stop < 0.3×(entry - stop)）→ 视为
      **不成交**（invalid）：开盘即破结构，按纪律「买在硬止损之下 = 开仓即止损」不做。
      不剔除会把 1R 的风险塌缩成 0.05R，R 值炸成 −8.9 / +8.5，纯属回测假象。
    """
    e = float(rec["entry"])
    stop = float(rec["stop"])
    above = e > float(last_c) + 1e-9
    for k, bar in enumerate(future):
        if above:
            if bar["h"] >= e:
                fill = max(float(bar["o"]), e)
                break
        else:
            if bar["l"] <= e:
                fill = min(float(bar["o"]), e)
                break
    else:
        return None, None
    if fill - stop < 0.30 * (e - stop):
        return -1, None
    return k, fill


def _two_leg_stops(rec, struct_stop, hard_stop):
    """两档止损：结构腿=收盘破才走（返回 close 基准），硬止损腿=盘中破就走。"""
    st = struct_stop if isinstance(struct_stop, (int, float)) else rec.get("stop")
    st = float(st) if isinstance(st, (int, float)) else None
    hd = hard_stop if isinstance(hard_stop, (int, float)) else None
    if hd is not None and st is not None and hd > st:
        # 硬止损高于结构位：先触发的是硬止损，两者都按各自口径判即可
        pass
    return st, hd


def simulate_fixed(rec, future, ctx, struct_stop=None, hard_stop=None):
    """固定目标 / 两档止损（结构腿收盘口径 + 硬止损腿盘中口径）。"""
    e = float(rec["entry"])
    stop = float(rec["stop"])
    tgt = rec.get("t1_used")
    tgt = float(tgt) if isinstance(tgt, (int, float)) else None
    if e <= stop or not future:
        return {"status": "invalid", "r": None}
    fi, fill = _entry_fill(rec, future, ctx["last_c"])
    if fi is None:
        return {"status": "miss", "r": 0.0, "bars": len(future)}
    if fi == -1:
        return {"status": "invalid", "r": None, "why": "gap_through_stop"}
    risk = fill - stop
    if risk <= 0:
        return {"status": "invalid", "r": None}
    st, hd = _two_leg_stops(rec, struct_stop, hard_stop)
    if hd is not None and hd >= fill:
        hd = None
    for k in range(fi + 1, len(future)):
        bar = future[k]
        o, h, l, c = (float(bar["o"]), float(bar["h"]),
                      float(bar["l"]), float(bar["c"]))
        if hd is not None and o <= hd:
            return _finish("stop", o, fill, risk, k, bar)
        if hd is not None and l <= hd:
            return _finish("stop", hd, fill, risk, k, bar)
        if st is not None and o <= st:
            return _finish("stop", o, fill, risk, k, bar)
        if st is not None and c < st:
            return _finish("stop", c, fill, risk, k, bar)
        if tgt is not None and o >= tgt:
            return _finish("target", o, fill, risk, k, bar)
        if tgt is not None and h >= tgt:
            return _finish("target", tgt, fill, risk, k, bar)
    return _finish("expiry", float(future[-1]["c"]), fill, risk, len(future) - 1,
                   future[-1])


def _finish(status, exit_px, fill, risk, k, bar):
    net = exit_px - fill - fill * ROUND_TRIP
    return {"status": status, "r": net / risk,
            "ret_pct": net / fill * 100.0, "bars": k, "fill_px": fill,
            "exit_px": exit_px}


def simulate_trail(rec, future, ctx, trail_atr=2.0, be_r=1.0,
                   partial_t1=0.5, partial_t2=0.5,
                   struct_stop=None, hard_stop=None):
    """移动止盈退出。两档止损起手（结构腿收盘口径 / 硬止损腿盘中口径），
    止损只上移；达 t1/t2 分批减仓并上移止损。返回加权 R。"""
    e = float(rec["entry"])
    stop0 = float(rec["stop"])
    t1 = rec.get("t1_used")
    t2 = rec.get("t2_used")
    t1 = float(t1) if isinstance(t1, (int, float)) else None
    t2 = float(t2) if isinstance(t2, (int, float)) else None
    atr = ctx.get("atr")
    if e <= stop0 or not future:
        return {"status": "invalid", "r": None}
    fi, fill = _entry_fill(rec, future, ctx["last_c"])
    if fi is None:
        return {"status": "miss", "r": 0.0, "bars": len(future)}
    if fi == -1:
        return {"status": "invalid", "r": None, "why": "gap_through_stop"}
    risk = fill - stop0
    if risk <= 0:
        return {"status": "invalid", "r": None}

    st, hd = _two_leg_stops(rec, struct_stop, hard_stop)
    if st is None or st >= fill:
        st = stop0
    if hd is not None and hd >= fill:
        hd = None
    stop_level = st
    close_basis = True
    raised = False
    hi = max(fill, float(future[fi]["h"]))
    legs = []
    w_left = 1.0
    p1_taken = partial_t1 <= 0 or t1 is None
    p2_taken = partial_t2 <= 0 or t2 is None
    hit_t1 = False
    hit_t2 = False
    exit_status = None

    for k in range(fi + 1, len(future)):
        bar = future[k]
        o, h, l, c = (float(bar["o"]), float(bar["h"]),
                      float(bar["l"]), float(bar["c"]))
        # ① 硬止损腿（盘中口径）
        if hd is not None and o <= hd:
            legs.append((w_left, o))
            w_left = 0.0
            exit_status = "trail" if raised else "stop"
            break
        if hd is not None and l <= hd:
            legs.append((w_left, hd))
            w_left = 0.0
            exit_status = "trail" if raised else "stop"
            break
        # ② 结构/移动止损腿（未上移前=收盘破才走；上移后=盘中触价走）
        if o <= stop_level:
            legs.append((w_left, o))
            w_left = 0.0
            exit_status = "trail" if raised else "stop"
            break
        if close_basis:
            if c < stop_level:
                legs.append((w_left, c))
                w_left = 0.0
                exit_status = "stop"
                break
        elif l <= stop_level:
            legs.append((w_left, stop_level))
            w_left = 0.0
            exit_status = "trail"
            break
        # ③ 分批止盈（先 t1 再 t2；同根只吃一档）
        if not p1_taken and t1 is not None:
            px = o if o >= t1 else (t1 if h >= t1 else None)
            if px is not None:
                take = min(partial_t1, w_left)
                legs.append((take, px))
                w_left -= take
                p1_taken = True
                hit_t1 = True
                if fill > stop_level:
                    stop_level = fill
                    close_basis = False
                    raised = True
                if w_left <= 1e-9:
                    exit_status = "partial_all"
                    break
        elif not p2_taken and t2 is not None:
            px = o if o >= t2 else (t2 if h >= t2 else None)
            if px is not None:
                take = min(partial_t2, w_left)
                legs.append((take, px))
                w_left -= take
                p2_taken = True
                hit_t2 = True
                if w_left <= 1e-9:
                    exit_status = "partial_all"
                    break
        # ④ 收盘后更新移动止损（只上移；下一根起生效）
        hi = max(hi, h)
        cand = stop_level
        if be_r and h >= fill + be_r * risk:
            cand = max(cand, fill)
        if isinstance(atr, (int, float)) and atr > 0 and trail_atr:
            cand = max(cand, hi - trail_atr * atr)
        if cand > stop_level + 1e-9:
            stop_level = cand
            raised = True
            if stop_level > st + 1e-9:
                close_basis = False
    if exit_status is None:
        if w_left > 1e-9:
            legs.append((w_left, float(future[-1]["c"])))
        exit_status = "expiry"

    exit_px = sum(w * px for w, px in legs)
    net = exit_px - fill - fill * ROUND_TRIP
    return {"status": exit_status, "r": net / risk,
            "ret_pct": net / fill * 100.0, "bars": len(future) - 1 - fi,
            "fill_px": fill, "exit_px": exit_px,
            "hit_t1": hit_t1, "hit_t2": hit_t2,
            "partial_r": sum(w * (px - fill) for w, px in legs[:-1]) / risk
            if len(legs) > 1 else 0.0}


def _stat(rows, label, rkey="r", skey="status"):
    n = len(rows)
    if not n:
        return {"label": label, "n": 0}
    st = Counter(r.get(skey) for r in rows)
    rs = [r[rkey] for r in rows if r.get(rkey) is not None]
    filled = [r for r in rows if r.get(skey) != "miss"]
    if not rs:
        return {"label": label, "n": n, "status": dict(st)}
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x < 0]
    gross = sum(wins)
    loss = abs(sum(losses))
    return {
        "label": label, "n": n,
        "filled": len(filled),
        "trigger_rate": round(len(filled) / n, 4),
        "miss_rate": round(st.get("miss", 0) / n, 4),
        "stop_rate": round((st.get("stop", 0) + st.get("trail", 0)) / len(filled), 4)
        if filled else None,
        "win_rate": round(len(wins) / len(rs), 4),
        "net_r": round(sum(rs), 2),
        "avg_r": round(sum(rs) / len(rs), 4),
        "med_r": round(sorted(rs)[len(rs) // 2], 4),
        "avg_win_r": round(gross / len(wins), 3) if wins else 0.0,
        "avg_loss_r": round(-loss / len(losses), 3) if losses else 0.0,
        "total_win_r": round(gross, 2),
        "total_loss_r": round(-loss, 2),
        "pf": round(gross / loss, 3) if loss > 0 else None,
        "hit_t1_rate": round(sum(1 for r in filled if r.get("hit_t1")) / len(filled), 4)
        if filled else None,
    }


def _group(rows, keyfn, label, rkey="r", skey="status"):
    g = defaultdict(list)
    for r in rows:
        k = keyfn(r)
        if k is not None:
            g[k].append(r)
    out = {}
    for k, v in sorted(g.items(), key=lambda kv: str(kv[0])):
        out[str(k)] = _stat(v, "%s:%s" % (label, k), rkey, skey)
    return out


def run(args):
    import rule123 as R
    import battle_analyze as BA
    from gates.ash_breadth import breadth_frac, STRONG
    conn = sqlite3.connect(BT.DB)
    codes = BT.load_universe(conn, args.stocks)
    all_dates = [r[0] for r in conn.execute("SELECT DISTINCT d FROM bars ORDER BY d")]
    dates = BT.pick_dates(all_dates, args.dates, args.horizon)
    print("样本 %d 只 × %d 截点 = %d 次；截点 %s ~ %s；horizon=%d"
          % (len(codes), len(dates), len(codes) * len(dates),
             dates[0], dates[-1], args.horizon))
    br = {}
    for T in dates:
        br[T] = breadth_frac(T)

    # ★ 历史截点的宽基按「当日及之前」切片喂给 market_regime（原在线接口只回最近 65 根，
    #   回测里各截点恒 up、闸门形同虚设）。指数日线由 research/backfill_index_bars.py 落库。
    from gates import market_regime as MR
    from screener import bao_store as store
    _orig_fetch = MR.fetch_index_bars
    _asof = [None]
    _idx_mem = {}

    def _hist_fetch(code, n=65):
        bars = _idx_mem.get(code)
        if bars is None:
            bars = store.load_bars(conn, code, n=2000)
            _idx_mem[code] = bars
            if not bars:
                print("⚠ 宽基 %s 库内无数据（先跑 research/backfill_index_bars.py）"
                      % code, flush=True)
        sub = [b for b in bars if _asof[0] is None or b["d"] <= _asof[0]]
        return sub[-n:] if n else sub

    if args.regime:
        MR.fetch_index_bars = _hist_fetch
    rows = []
    errs = Counter()
    t0 = time.perf_counter()
    try:
        for ci, code in enumerate(codes):
            bars = BT.load_bars(conn, code)
            if len(bars) < BT.MIN_BARS + args.horizon + 1:
                errs["bars_too_short"] += 1
                continue
            dmap = {b["d"]: i for i, b in enumerate(bars)}
            for T in dates:
                i = dmap.get(T)
                if i is None or i + 1 < BT.MIN_BARS:
                    errs["no_bar_at_T"] += 1
                    continue
                future = bars[i + 1:i + 1 + args.horizon]
                if len(future) < args.horizon:
                    errs["no_future"] += 1
                    continue
                _asof[0] = T
                rec, plan, ctx = BT.predict(bars[:i + 1], code, R, BA,
                                              market_regime_enabled=args.regime)
                if ctx.get("err"):
                    errs[ctx["err"]] += 1
                    continue
                mkt = (plan or {}).get("market_regime") or {}
                # ⚑ 战法身份取两个闸门改写前的原名：regime 先于 lifecycle，
                #   regime 已点名则它保留原始战法；否则 lifecycle 会留 mode_before_lifecycle。
                mode = ((plan or {}).get("mode_before_regime")
                        or (plan or {}).get("mode_before_lifecycle")
                        or (plan or {}).get("mode") or ctx.get("mode") or "?")
                row = {"code": code, "T": T, "mode": mode,
                       "breadth": br.get(T),
                       "broad_state": mkt.get("broad_state"),
                       "broad_index": mkt.get("broad_index"),
                       "mkt_leader": mkt.get("leader"),
                       "mkt_exempt": mkt.get("exempt"),
                       "regime_veto": bool((plan or {}).get("market_regime_veto")),
                       "lifecycle_veto": bool((plan or {}).get("ma_lifecycle_veto")),
                       "plan_recommend": bool((plan or {}).get("recommend")),
                       "blocked": (plan or {}).get("execution_block") or None}
                if rec is None or rec.get("entry") is None:
                    row["status"] = "no_rec"
                    rows.append(row)
                    continue
                z = (plan or {}).get("buy_zone") or {}
                _ss = z.get("struct_stop")
                _hs = z.get("hard_stop")
                try:
                    if not BA._breakout_hard_applies(z, rec.get("entry")):
                        _hs = None
                except Exception:
                    pass
                fixed = simulate_fixed(rec, future, ctx, struct_stop=_ss, hard_stop=_hs)
                trail = simulate_trail(
                    rec, future, ctx, trail_atr=args.trail_atr, be_r=args.be_r,
                    partial_t1=args.partial_t1, partial_t2=args.partial_t2,
                    struct_stop=_ss, hard_stop=_hs)
                row.update(fixed)
                row["r_fixed"] = fixed.get("r")
                row["status_fixed"] = fixed.get("status")
                row["r_trail"] = trail.get("r")
                row["status_trail"] = trail.get("status")
                row["hit_t1"] = trail.get("hit_t1")
                row["hit_t2"] = trail.get("hit_t2")
                row["partial_r"] = trail.get("partial_r")
                row["entry"] = rec.get("entry")
                row["pred_r1"] = rec.get("r1")
                row["risk_atr"] = rec.get("risk_atr")
                row["need_pct"] = rec.get("need_pct")
                row["t1_used"] = rec.get("t1_used")
                row["stop"] = rec.get("stop")
                row["r"] = fixed.get("r") if fixed.get("r") is not None else None
                # 统一状态用 fixed 的；trail 状态单独存在 status_trail
                rows.append(row)
            if (ci + 1) % 50 == 0:
                print("  ...%d/%d 只，%.1fs，信号 %d" % (
                    ci + 1, len(codes), time.perf_counter() - t0, len(rows)))
    finally:
        MR.fetch_index_bars = _orig_fetch
        conn.close()
    return summarize(rows, errs, args, br, dates)


def _date_cluster(rows, br):
    """按截点日期聚类，防少数极端交易日主导结论（每日期一个均值，跨日期 t 值）。"""
    import statistics
    by_date = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r.get("r_trail") is None:
            continue
        by_date[r["T"]][r["mode"]].append(r["r_trail"])
        by_date[r["T"]]["__all__"].append(r["r_trail"])
    dates = sorted(by_date)
    out = {"by_mode": {}}
    for m in TACTICS + ("__all__",):
        per = {}
        for d in dates:
            v = by_date[d].get(m)
            if v:
                per[d] = sum(v) / len(v)
        xs = list(per.values())
        if len(xs) < 2:
            continue
        mean = sum(xs) / len(xs)
        sd = statistics.pstdev(xs)
        se = sd / (len(xs) ** 0.5) if sd > 0 else 0.0
        rec = {"dates": len(xs),
               "pos_dates": sum(1 for x in xs if x > 0),
               "mean": round(mean, 4),
               "t": round(mean / se, 2) if se > 0 else None,
               "sum_r_trail": round(sum(
                   r["r_trail"] for r in rows
                   if r.get("r_trail") is not None
                   and (m == "__all__" or r["mode"] == m)), 2),
               "per_date": {d: round(v, 3) for d, v in per.items()}}
        pairs = [(br.get(d), per[d]) for d in per if br.get(d) is not None]
        if len(pairs) >= 4:
            xs2 = [p[0] for p in pairs]
            ys2 = [p[1] for p in pairs]
            mx = sum(xs2) / len(xs2)
            my = sum(ys2) / len(ys2)
            num = sum((x - mx) * (y - my) for x, y in pairs)
            den = ((sum((x - mx) ** 2 for x in xs2)
                    * sum((y - my) ** 2 for y in ys2)) ** 0.5)
            rec["corr_with_breadth"] = round(num / den, 3) if den > 0 else None
        out["by_mode"][m] = rec
    return out


def summarize(rows, errs, args, br, dates):
    recs = [r for r in rows if r.get("r") is not None and r.get("r_fixed") is not None]
    out = {
        "meta": {
            "stocks": args.stocks, "dates": args.dates,
            "horizon": args.horizon, "plans": len(rows), "with_rec": len(recs),
            "trail_atr": args.trail_atr, "be_r": args.be_r, "regime": args.regime,
            "partial_t1": args.partial_t1, "partial_t2": args.partial_t2,
            "breadth_by_date": {str(k): (round(v, 3) if v is not None else None)
                                for k, v in br.items()},
            "errors": dict(errs),
            "note": "前复权·存续样本·T+1·买入当日不卖·成本0.20%·"
                    "fixed与trail共用同一批推荐档",
        },
    }
    tactics = [r for r in recs if r["mode"] in TACTICS]
    out["ALL_recs"] = {
        "fixed": _stat(recs, "全部推荐档", "r_fixed"),
        "trail": _stat(recs, "全部推荐档", "r_trail", "status_trail"),
    }
    out["tactics"] = {}
    for m in TACTICS:
        sub = [r for r in tactics if r["mode"] == m]
        if not sub:
            continue
        out["tactics"][m] = {
            "fixed": _stat(sub, m, "r_fixed"),
            "trail": _stat(sub, m, "r_trail", "status_trail"),
        }
    # by breadth regime (each mode)
    out["by_breadth"] = {}
    for m in TACTICS:
        sub = [r for r in tactics if r["mode"] == m]
        if not sub:
            continue
        out["by_breadth"][m] = _group(
            sub, lambda r: ("强" if (r["breadth"] or 0) >= 0.60 else "弱")
            if r["breadth"] is not None else None, "宽", rkey="r_fixed")
    out["by_breadth_trail"] = {}
    for m in TACTICS:
        sub = [r for r in tactics if r["mode"] == m]
        if not sub:
            continue
        out["by_breadth_trail"][m] = _group(
            sub, lambda r: ("强" if (r["breadth"] or 0) >= 0.60 else "弱")
            if r["breadth"] is not None else None, "宽", rkey="r_trail",
            skey="status_trail")
    # wait 模式（预案，不是战法）仅作参照
    wait_sub = [r for r in recs if r["mode"] == "wait"]
    if wait_sub:
        out["wait_ref"] = {
            "fixed": _stat(wait_sub, "wait预案", "r_fixed"),
            "trail": _stat(wait_sub, "wait预案", "r_trail", "status_trail"),
        }
    # 当前已被暂停的样本（用于检验暂停是否合理）
    blocked = [r for r in tactics if r.get("blocked") or not r.get("plan_recommend")]
    out["currently_blocked"] = {
        "fixed": _stat(blocked, "当前被暂停", "r_fixed"),
        "trail": _stat(blocked, "当前被暂停", "r_trail", "status_trail"),
    }
    allowed = [r for r in tactics if r.get("plan_recommend") and not r.get("blocked")]
    out["currently_allowed"] = {
        "fixed": _stat(allowed, "当前放行", "r_fixed"),
        "trail": _stat(allowed, "当前放行", "r_trail", "status_trail"),
    }
    out["date_cluster"] = _date_cluster(tactics, br)
    # ★ 市场状态闸门历史复核（需 regime ON）：状态分布、被拦/放行实际表现、按状态分桶
    if args.regime:
        st_cnt = Counter()
        st_by_date = defaultdict(Counter)
        for r in rows:
            s = r.get("broad_state") or "unknown"
            st_cnt[s] += 1
            st_by_date[r["T"]][s] += 1
        out["regime_states"] = {
            "rows": dict(st_cnt),
            "dates_majority": {d: c.most_common(2) for d, c in st_by_date.items()},
        }
        vetoed = [r for r in tactics if r.get("regime_veto")]
        kept = [r for r in tactics if not r.get("regime_veto")]
        out["regime_veto"] = {
            "vetoed": {
                "fixed": _stat(vetoed, "被regime拦", "r_fixed"),
                "trail": _stat(vetoed, "被regime拦", "r_trail", "status_trail"),
            },
            "kept": {
                "fixed": _stat(kept, "未被regime拦", "r_fixed"),
                "trail": _stat(kept, "未被regime拦", "r_trail", "status_trail"),
            },
            "by_mode": {},
        }
        for m in TACTICS:
            sub = [r for r in tactics if r["mode"] == m and r.get("broad_state")]
            if not sub:
                continue
            out["regime_veto"]["by_mode"][m] = _group(
                sub, lambda r: ("拦" if r.get("regime_veto") else "放"),
                "regime", rkey="r_trail", skey="status_trail")
        out["by_broad_state_trail"] = {}
        for m in TACTICS:
            sub = [r for r in tactics if r["mode"] == m and r.get("broad_state")]
            if not sub:
                continue
            out["by_broad_state_trail"][m] = _group(
                sub, lambda r: r.get("broad_state"), "状态",
                rkey="r_trail", skey="status_trail")
        # 逐日聚类比较「被拦 vs 放行」均值差（治少数权重股/单日主导）
        by_d = defaultdict(lambda: {"v": [], "k": []})
        for r in tactics:
            if r.get("r_trail") is None:
                continue
            by_d[r["T"]]["v" if r.get("regime_veto") else "k"].append(r["r_trail"])
        diff_dates = {}
        for d, g in by_d.items():
            if g["v"] and g["k"]:
                diff_dates[d] = (sum(g["v"]) / len(g["v"]) - sum(g["k"]) / len(g["k"]),
                                 len(g["v"]), len(g["k"]))
        if len(diff_dates) >= 2:
            import statistics
            xs = [v[0] for v in diff_dates.values()]
            mu = sum(xs) / len(xs)
            sd = statistics.pstdev(xs)
            se = sd / (len(xs) ** 0.5) if sd > 0 else 0.0
            out["regime_veto"]["date_diff"] = {
                "dates": len(xs),
                "neg_dates": sum(1 for x in xs if x < 0),
                "mean_diff_r": round(mu, 4),
                "t": round(mu / se, 2) if se > 0 else None,
                "note": "mean(被拦) - mean(放行) 的逐日均值；<0 表示闸门拦掉的确实更差",
            }
    return out


def main():
    ap = argparse.ArgumentParser(description="各战法移动止盈退出回测")
    ap.add_argument("--stocks", type=int, default=600)
    ap.add_argument("--dates", type=int, default=16)
    ap.add_argument("--horizon", type=int, default=20)
    ap.add_argument("--trail-atr", type=float, default=2.0)
    ap.add_argument("--be-r", type=float, default=1.0)
    ap.add_argument("--partial-t1", type=float, default=0.5)
    ap.add_argument("--partial-t2", type=float, default=0.5)
    ap.add_argument("--regime", dest="regime", action="store_true", default=False,
                    help="启用市场状态闸门（2026-12-16 起主引擎默认关闭，此处同口径；"
                         "加此开关可临时回放验证）")
    ap.add_argument("--no-regime", dest="regime", action="store_false")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    res = run(a)
    txt = json.dumps(res, ensure_ascii=False, indent=2, default=str)
    print("\n===== 战法移动止盈回测 =====")
    print(txt[:12000])
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt)
        print("已写出 %s" % a.out)


if __name__ == "__main__":
    main()
