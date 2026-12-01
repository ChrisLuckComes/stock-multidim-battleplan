#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""威科夫「过渡」到底能不能做？—— 各阶段前向收益横截面对拍。

背景：`gates/entry_gate.py` 里 WY_OK 只认 accumulation / markup，
transition（过渡）落 unknown ⇒ 三条必要条件不满 ⇒ 闸门不给 pass。
老罗 2026-12-01 问「威科夫过渡为啥不行」⇒ 本脚本给数据，不改规则。

口径
----
- 池：`data/screener.db` 全部个股（剔除指数 sh000xxx / sz399xxx）
- 时点：每只票第 260 / 280 / 300 / 320 根（stage_of 需 260 根）
- 标签：stage_of(bars[:i+1]) → accumulation / markup / transition / distribution / markdown
- 收益：close[i+N]/close[i]-1，N=10 / 20
- **超额** = 该样本收益 − **同一时点同一票池的均值**（去掉大盘共振，只看阶段本身的区分度）
- 显著性只做粗判（同票多时点有重叠，不能当独立样本）

跑法：python research/bt_wy_transition_2026-12-01.py [--json]
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import statistics as st
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "data", "screener.db")
IDX_POINTS = (260, 280, 300, 320)
FWD = (10, 20)
STAGES = ("accumulation", "markup", "transition", "distribution", "markdown")


def is_index(code):
    return code.startswith("sh000") or code.startswith("sz399")


def load_all(con):
    """读全库日线（含 o/h/l/v —— 威科夫要看量价，缺量会判错阶段）。"""
    data = {}
    for code, d, o, h, l, c, v in con.execute(
            "select code,d,o,h,l,c,v from bars order by code,d"):
        if c is None:
            continue
        data.setdefault(code, []).append(
            {"d": d, "o": o, "h": h, "l": l, "c": float(c), "v": v})
    return data


def main():
    from gates.wyckoff_stage import stage_of

    con = sqlite3.connect(DB)
    raw = load_all(con)
    codes = [c for c in raw if not is_index(c) and len(raw[c]) > max(IDX_POINTS) + max(FWD)]
    print("票池 %d 只（已剔指数，需 >%d 根）" % (len(codes), max(IDX_POINTS) + max(FWD)))

    recs = []          # (when_idx, code, stage, fwd10, fwd20)
    for code in codes:
        seq = raw[code]                      # [{d,o,h,l,c,v}...]
        closes = [x["c"] for x in seq]
        for i in IDX_POINTS:
            if i + max(FWD) >= len(closes):
                continue
            try:
                res = stage_of(seq[:i + 1], code=code)
            except Exception:                      # noqa: BLE001
                continue
            stg = (res or {}).get("stage")
            if stg not in STAGES:
                continue
            recs.append((i, code, stg,
                         closes[i + 10] / closes[i] - 1.0,
                         closes[i + 20] / closes[i] - 1.0))
    print("样本 %d 条" % len(recs))

    # 同期基准（同一时点全部样本均值）
    base = {}
    for n in FWD:
        k = "fwd%d" % n
        for i in IDX_POINTS:
            vals = [r[3] if n == 10 else r[4] for r in recs if r[0] == i]
            if vals:
                base[(i, n)] = sum(vals) / len(vals)

    out = {}
    for stg in STAGES:
        rows = [r for r in recs if r[2] == stg]
        if not rows:
            continue
        item = {"n": len(rows)}
        for n, pos in ((10, 3), (20, 4)):
            rets = [r[pos] for r in rows]
            excs = [r[pos] - base.get((r[0], n), 0.0) for r in rows]
            item["fwd%d_median" % n] = round(st.median(rets) * 100, 2)
            item["fwd%d_mean" % n] = round(sum(rets) / len(rets) * 100, 2)
            item["fwd%d_win" % n] = round(
                sum(1 for x in rets if x > 0) / len(rets) * 100, 1)
            item["exc%d_median" % n] = round(st.median(excs) * 100, 2)
            item["exc%d_mean" % n] = round(sum(excs) / len(excs) * 100, 2)
        out[stg] = item

    cn = {"accumulation": "吸筹", "markup": "上涨", "transition": "过渡",
          "distribution": "派发", "markdown": "下跌"}
    print()
    print("| 阶段 | n | T+10 中位 | T+10 胜率 | T+10 超额 | T+20 中位 | T+20 胜率 | T+20 超额 |")
    print("|---|---|---|---|---|---|---|---|")
    for stg in STAGES:
        r = out.get(stg)
        if not r:
            continue
        print("| %s | %d | %+.2f%% | %.1f%% | %+.2f%% | %+.2f%% | %.1f%% | %+.2f%% |"
              % (cn[stg], r["n"], r["fwd10_median"], r["fwd10_win"], r["exc10_median"],
                 r["fwd20_median"], r["fwd20_win"], r["exc20_median"]))

    if "--json" in sys.argv:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "bt_wy_transition_2026-12-01.json")
        json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n已写 %s" % p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
