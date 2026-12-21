# -*- coding: utf-8 -*-
"""V右侧战法按「信号日大盘牛熊」分段回测 —— 验证老罗「牛市才适用」假设。

牛熊锚：信号日宽基指数收盘 vs 其 MA200（上方=牛，下方=熊）。
  A股 = sz399006 创业板指；美股 = QQQ。
复用 bt_v_reversal_right._run_one 出逐笔，按 sig_d 映射牛熊后分组统计。

判定：若牛市段 net_r>0 且 pf>1 显著为正、熊市段负 ⇒ 老罗对；
      若牛市段也是噪声/负 ⇒ 战法本身不行，不是市场问题。
"""
from __future__ import annotations

import glob
import json
import math
import os
import sqlite3
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (ROOT, os.path.join(ROOT, "gates"), os.path.join(ROOT, "research")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backtest_trailing as BT          # noqa: E402
import backtest_battleplan as BBP        # noqa: E402
from bt_v_reversal_right import _bars_cn, _bars_us, _run_one  # noqa: E402
from gates import wyckoff_stage as w     # noqa: E402


def build_regime(code, n=1200):
    bars = w.fetch_bars(code, n=n)
    if not bars:
        return {}, None
    closes = [b["c"] for b in bars]
    out = {}
    for i, b in enumerate(bars):
        if i < 200:
            continue
        ma200 = sum(closes[i - 199:i + 1]) / 200
        out[b["d"]] = "bull" if b["c"] > ma200 else "bear"
    return out, (bars[0]["d"], bars[-1]["d"], len(bars))


def stat(rows):
    """从逐笔 rows 里取 R，算 net_r / pf / win / t。"""
    rs = [r.get("r") for r in rows if isinstance(r.get("r"), (int, float))]
    if not rs:
        return {"n": 0}
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x <= 0]
    net = sum(rs)
    gp = sum(wins); gl = -sum(losses)
    pf = gp / gl if gl > 0 else float("inf")
    avg = net / len(rs)
    var = sum((x - avg) ** 2 for x in rs) / (len(rs) - 1) if len(rs) > 1 else 0
    sd = math.sqrt(var)
    t = avg / (sd / math.sqrt(len(rs))) if sd > 0 else 0
    return {
        "n": len(rs), "net_r": round(net, 2), "pf": round(pf, 3),
        "win_rate": round(len(wins) / len(rs), 4), "avg_r": round(avg, 4),
        "t": round(t, 2),
    }


def main():
    horizon = 20
    trail_atr = 2.0
    result = {"args": {"horizon": horizon, "trail_atr": trail_atr}}

    # ---------- A股 ----------
    reg_cn, meta_cn = build_regime("sz399006")
    result["regime_cn"] = meta_cn
    groups_cn = {"bull": [], "bear": [], "unknown": []}
    conn = sqlite3.connect(os.path.join(ROOT, "data", "screener.db"))
    codes = BBP.load_universe(conn, 300)
    print("A股 %d 只，创业板指牛熊锚 %s" % (len(codes), meta_cn), flush=True)
    for j, code in enumerate(codes):
        bars = _bars_cn(conn, code)
        _, rows_t, _ = _run_one(bars, code, horizon, trail_atr)
        for r in rows_t:
            d = r.get("sig_d", "")
            groups_cn[reg_cn.get(d, "unknown")].append(r)
        if (j + 1) % 100 == 0:
            print("  A股 %d/%d" % (j + 1, len(codes)), flush=True)
    conn.close()
    result["cn"] = {k: stat(v) for k, v in groups_cn.items()}

    # ---------- 美股 ----------
    reg_us, meta_us = build_regime("QQQ")
    result["regime_us"] = meta_us
    groups_us = {"bull": [], "bear": [], "unknown": []}
    paths = sorted(glob.glob(os.path.join(ROOT, "data", "cache", "us_*.json")))
    print("美股 %d 只，QQQ 牛熊锚 %s" % (len(paths), meta_us), flush=True)
    for j, p in enumerate(paths):
        code = os.path.basename(p)[3:-5].upper()
        bars = _bars_us(p)
        _, rows_t, _ = _run_one(bars, code, horizon, trail_atr)
        for r in rows_t:
            d = r.get("sig_d", "")
            groups_us[reg_us.get(d, "unknown")].append(r)
        if (j + 1) % 20 == 0:
            print("  美股 %d/%d" % (j + 1, len(paths)), flush=True)
    result["us"] = {k: stat(v) for k, v in groups_us.items()}

    txt = json.dumps(result, ensure_ascii=False, indent=2)
    print("\n" + txt)
    out = os.path.join(ROOT, "scratch", "bt_vrev_regime.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(txt)
    print("\nwritten:", out)


if __name__ == "__main__":
    main()
