# -*- coding: utf-8 -*-
"""V 型反转右侧战法回测（A股 + 美股，同一口径，移动止盈退出）。

★ 2026-12-21 老罗要求：把「V 型右侧买入」做成战法前先回测有效性，
  A股、美股都测，退出按移动止盈（与 backtest_trailing.py 同一套）。

战法定义（= 老罗贴的 V 右侧五步的精确量化，复用现成 reversal_2b.123 法则）：
  ① 恐慌抛售 + 首次反弹 → 123 法则「原始低点 / 破下降趋势线」；
  ② 抬高的低点         → 123 第②步（回踩低点 > 原始低点）；
  ③ 楔形突破           → 123 第③步（收盘突破反弹高点）= 信号日 T；
  入场 = T+1 起第一根触及 T 收盘价的 bar（与 backtest_trailing._entry_fill 同口径）；
  止损 = 第②步抬高的低点（结构位），目标 = 反弹高点 + 2×ATR（结构投射，非涨停）。

退出两套对照：
  fixed : 固定目标 + 固定止损（backtest_trailing.simulate_fixed）；
  trail : 移动止盈（达目标减半 + 2×ATR 跟踪 + 浮盈 1R 上移成本，同 simulate_trail）。

数据源：
  A股 = data/screener.db（前复权，零联网）；
  美股 = data/cache/us_*.json（Yahoo/Tiingo 缓存，零联网）。
  ⚑ 无未来函数：信号只用 bars[:T+1]，持仓只用 T 之后的 bar。

判定标准（老罗口径）：不追求胜率，看 net_r（ΣR）> 0 且 pf > 1。
  样本太小（n<30）只报告不下结论。

用法：
  python research/bt_v_reversal_right.py --market cn --stocks 400 --horizon 20
  python research/bt_v_reversal_right.py --market us --horizon 20
  python research/bt_v_reversal_right.py --market both --stocks 400 --horizon 20 \
         --out scratch/bt_v_reversal.json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys
from collections import Counter

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (ROOT, os.path.join(ROOT, "gates"), os.path.join(ROOT, "research")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backtest_trailing as BT          # noqa: E402  (simulate_fixed / simulate_trail / _stat)
import backtest_battleplan as BBP        # noqa: E402  (load_universe)
from reversal_2b import rule123         # noqa: E402

MIN_BARS = 60          # 123 法则自身要 40，留足 60
MAX_SIGNAL_AGE = 5     # 信号日距今 ≤5 根才算「刚完成」，避免拿半年前的老信号重复入场


def _atr(bars, i, n=14):
    if i < n:
        return None
    trs = []
    for k in range(i - n + 1, i + 1):
        b, p = bars[k], bars[k - 1]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])))
    return sum(trs) / n


def _bars_cn(conn, code):
    rows = conn.execute("select d,o,h,l,c,v from bars where code=? order by d", (code,)).fetchall()
    return [{"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
            for d, o, h, l, c, v in rows if c and c > 0]


def _bars_us(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return []
    rows = d.get("bars") or []
    return [{"d": b.get("d"), "o": float(b["o"]), "h": float(b["h"]),
             "l": float(b["l"]), "c": float(b["c"]), "v": float(b.get("v") or 0)}
            for b in rows if b.get("c") and float(b["c"]) > 0]


def _signal_on(bars, horizon, max_age=MAX_SIGNAL_AGE):
    """在整段历史上找「123 第③步刚完成」的信号点。
    返回 [(T, entry, stop, target, atr)]，T 为信号日索引。
    ⚑ 每个 code 只取每个信号一次；同一波反转的第③步只触发一根 bar。"""
    out = []
    n = len(bars)
    if n < MIN_BARS + horizon:
        return out
    # 只看有足够未来 bar 的窗口，避免末尾半截
    for T in range(MIN_BARS, n - horizon):
        r = rule123(bars[:T + 1])
        if not r.get("computable") or r.get("step") != 3 or not r.get("valid"):
            continue
        # step3_d 是 'MM-DD' 字符串；用 bars[T]['d'] 比对，确认第③步就是今天完成的
        sig_day = r.get("step3_d")
        today = bars[T]["d"][-5:] if bars[T]["d"] else ""
        if sig_day != today:
            continue
        entry = float(r.get("step3_close") or bars[T]["c"])
        # 止损 = 第②步抬高的低点（结构位）；太近(<0.5ATR)则用原始低点
        sl = r.get("step2_low")
        atr = _atr(bars, T)
        if not isinstance(sl, (int, float)) or sl is None or sl >= entry:
            continue
        if atr and (entry - sl) < 0.5 * atr:
            sl = r.get("orig_low")
        if not isinstance(sl, (int, float)) or sl >= entry:
            continue
        rh = r.get("rebound_high")
        if not isinstance(rh, (int, float)):
            continue
        tgt = rh + 2 * (atr or (entry - sl) * 0.5)
        if tgt <= entry:
            continue
        out.append((T, entry, float(sl), float(tgt), atr))
    return out


def _run_one(bars, code, horizon, trail_atr=2.0, be_r=1.0):
    sigs = _signal_on(bars, horizon)
    rows_f, rows_t = [], []
    for T, entry, stop, target, atr in sigs:
        rec = {"entry": entry, "stop": stop, "t1_used": target, "t2_used": None}
        ctx = {"last_c": bars[T]["c"], "atr": atr}
        future = bars[T + 1: T + 1 + horizon]
        if not future:
            continue
        rows_f.append(_wrap(BT.simulate_fixed(rec, future, ctx), code, T, bars))
        rows_t.append(_wrap(BT.simulate_trail(rec, future, ctx,
                                              trail_atr=trail_atr, be_r=be_r,
                                              partial_t1=0.5, partial_t2=0.0),
                            code, T, bars))
    return rows_f, rows_t, len(sigs)


def _wrap(res, code, T, bars):
    d = dict(res or {})
    d["code"] = code
    d["sig_d"] = bars[T]["d"] if T < len(bars) else ""
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=("cn", "us", "both"), default="both")
    ap.add_argument("--stocks", type=int, default=300, help="A股抽样只数")
    ap.add_argument("--horizon", type=int, default=20)
    ap.add_argument("--trail-atr", type=float, default=2.0)
    ap.add_argument("--be-r", type=float, default=1.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    all_f, all_t, meta = [], [], {}
    if args.market in ("cn", "both"):
        conn = sqlite3.connect(os.path.join(ROOT, "data", "screener.db"))
        codes = BBP.load_universe(conn, args.stocks)
        print("A股 %d 只，逐只滚动判 123 第③步…" % len(codes), flush=True)
        nf = nt = ns = 0
        for j, code in enumerate(codes):
            bars = _bars_cn(conn, code)
            f, t, s = _run_one(bars, code, args.horizon, args.trail_atr, args.be_r)
            all_f += f; all_t += t; ns += s
            nf += len(f); nt += len(t)
            if (j + 1) % 50 == 0:
                print("  A股 %d/%d  信号 %d" % (j + 1, len(codes), ns), flush=True)
        conn.close()
        meta["cn"] = {"stocks": len(codes), "signal": ns}
    if args.market in ("us", "both"):
        paths = sorted(glob.glob(os.path.join(ROOT, "data", "cache", "us_*.json")))
        print("美股 %d 只缓存，逐只滚动判 123 第③步…" % len(paths), flush=True)
        nf = nt = ns = 0
        for j, p in enumerate(paths):
            code = os.path.basename(p)[3:-5].upper()
            bars = _bars_us(p)
            f, t, s = _run_one(bars, code, args.horizon, args.trail_atr, args.be_r)
            all_f += f; all_t += t; ns += s
            nf += len(f); nt += len(t)
        meta["us"] = {"stocks": len(paths), "signal": ns}

    res = {
        "args": vars(args), "meta": meta,
        "fixed_all": BT._stat(all_f, "fixed_all"),
        "trail_all": BT._stat(all_t, "trail_all"),
    }
    # 按市场分（美股代码是字母，A股纯数字）
    for m, test in (("cn", lambda c: str(c).isdigit()),
                    ("us", lambda c: not str(c).isdigit())):
        f = [r for r in all_f if test(r["code"])]
        t = [r for r in all_t if test(r["code"])]
        res["fixed_" + m] = BT._stat(f, "fixed_" + m)
        res["trail_" + m] = BT._stat(t, "trail_" + m)

    txt = json.dumps(res, ensure_ascii=False, indent=2)
    print("\n" + txt)
    if args.out:
        out = args.out if os.path.isabs(args.out) else os.path.join(ROOT, args.out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(txt)
        print("\nwritten:", out)


if __name__ == "__main__":
    main()
