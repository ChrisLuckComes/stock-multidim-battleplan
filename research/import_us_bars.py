# -*- coding: utf-8 -*-
"""把 data/cache/us_*.json（Yahoo/Tiingo 美股缓存）落库到 data/screener.db。

目的：美股历史 bar 一次落库、后续反复重用（回测/威科夫/均线判定统一走 db），
不再每次读散落的 json 缓存，也不再联网。

口径：
  - bars 表 (code, d, o, h, l, c, v)，主键 code+d，INSERT OR REPLACE 幂等；
  - code 用 ticker 原样（大写），与 gates.wyckoff_stage._norm_code「美股 ticker 原样」兼容；
  - stocks 表登记 market='us' / board='us'，便于 universe 区分；
  - 排除非行情文件（holiday_ashare_next_* 等）：只有 bars 内含合法 OHLC 才导入；
  - 只增不删：缓存 snapshot 已覆盖的日期以缓存为准覆盖，库里其它来源的历史不删除。

用法：
  python research/import_us_bars.py                 # 全部
  python research/import_us_bars.py --codes ARM,QQQ # 指定
  python research/import_us_bars.py --dry-run       # 只统计不落库
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB = os.path.join(ROOT, "data", "screener.db")
CACHE = os.path.join(ROOT, "data", "cache")


def _valid_bar(b):
    try:
        return (b.get("d") and float(b["c"]) > 0 and float(b["o"]) >= 0
                and float(b["h"]) >= float(b["l"]) >= 0)
    except (TypeError, ValueError, KeyError):
        return False


def load_cache(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return None, []
    bars = d.get("bars") or []
    clean = [{"d": str(b["d"])[:10], "o": float(b["o"]), "h": float(b["h"]),
              "l": float(b["l"]), "c": float(b["c"]), "v": float(b.get("v") or 0)}
             for b in bars if _valid_bar(b)]
    return d, clean


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="", help="逗号分隔 ticker，空=全部")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    want = set(c.strip().upper() for c in args.codes.split(",") if c.strip())

    paths = sorted(glob.glob(os.path.join(CACHE, "us_*.json")))
    print("缓存文件 %d 个" % len(paths))

    conn = None if args.dry_run else sqlite3.connect(DB)
    tot_files = tot_bars = new_bars = 0
    skip = []
    for p in paths:
        code = os.path.basename(p)[3:-5].upper()
        if want and code not in want:
            continue
        meta, bars = load_cache(p)
        # 非行情文件 / 空数据跳过
        if not bars:
            skip.append((code, "无合法OHLC")); continue
        if len(bars) < 30:
            skip.append((code, "bar过少(%d)" % len(bars))); continue
        tot_files += 1
        tot_bars += len(bars)
        if conn:
            before = conn.execute("select count(*) from bars where code=?", (code,)).fetchone()[0]
            conn.executemany(
                "insert or replace into bars(code,d,o,h,l,c,v) values(?,?,?,?,?,?,?)",
                [(code, b["d"], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bars])
            after = conn.execute("select count(*) from bars where code=?", (code,)).fetchone()[0]
            new_bars += after - before
            conn.execute(
                "insert or replace into stocks(code,name,market,board,updated) values(?,?,?,?,?)",
                (code, meta.get("code", code) if meta else code, "us", "us",
                 (meta.get("saved_at") or "")[:10] if meta else ""))
        print("  %-6s bars=%-5d %s" % (code, len(bars), "dry" if args.dry_run else "ok"))

    if conn:
        conn.commit()
        # 校验
        chk = conn.execute("select count(distinct code) from bars where code glob '*[A-Z]*'").fetchone()[0]
        conn.close()
        print("\n落库完成：%d 只 / %d 根 bar；其中新增 %d 根" % (tot_files, tot_bars, new_bars))
        print("库内美股代码数(粗筛): %d" % chk)
    else:
        print("\n[dry-run] 应落库 %d 只 / %d 根 bar" % (tot_files, tot_bars))
    if skip:
        print("跳过 %d 个:" % len(skip))
        for c, why in skip:
            print("  %-28s %s" % (c, why))


if __name__ == "__main__":
    main()
