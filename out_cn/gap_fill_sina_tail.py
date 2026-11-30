# -*- coding: utf-8 -*-
"""尾部落后补数：腾讯源分批更新时部分票缺最后一根（末根停在旧交易日），
新浪不复权在同日无除权时与库内腾讯 qfq 收盘价一致（多次采样差 0）。

与 gap_fill_sina.py 的区别：那个补"中间空洞"（有更晚的 bar 但缺中间日），
本脚本补"末尾落后"（末根 < 目标日，中间不缺），并加锚点校验：

  锚点日 = 库内末根日（如 11-27）。新浪锚点日收盘必须与库内一致（<0.5%），
  否则说明区间内除权 ⇒ 拒写并列出，交 rebase_sina_factor.py 整票重建。

用法：
    python out_cn/gap_fill_sina_tail.py --target 2026-11-30
    python out_cn/gap_fill_sina_tail.py --target 2026-11-30 --codes 000034,000513
    python out_cn/gap_fill_sina_tail.py --target 2026-11-30 --dry-run
"""
import os
import sys
import time
import sqlite3
import argparse
import concurrent.futures as cf

ROOT = os.path.dirname(os.path.dirname(os.abspath(__file__))) if False else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fetch.fetch_ashare import fetch_kline  # noqa: E402

DB = os.path.join(ROOT, "data", "screener.db")
ANCHOR_TOL = 0.005   # 锚点日收盘一致容差 0.5%


def lag_codes(conn, target, exclude=()):
    """末根 < target 的票，排除 ST/退市及指定票。"""
    rows = conn.execute(
        "SELECT b.code, s.name, MAX(b.d) d FROM bars b "
        "LEFT JOIN stocks s ON s.code=b.code GROUP BY b.code "
        "HAVING MAX(b.d) < ?", (target,)).fetchall()
    out = []
    for code, name, last in rows:
        nm = name or ""
        if "ST" in nm or "退" in nm:
            continue
        if code in exclude:
            continue
        out.append((code, last))
    return out


def fetch_one(code, target):
    for i in range(3):
        try:
            bars = fetch_kline(code, n=10)
            d = {b["d"]: b for b in bars}
            return code, d.get(target), d
        except Exception:
            if i < 2:
                time.sleep(0.4 * (i + 1))
    return code, None, {}


def vol_ok(conn, code, bar):
    rows = conn.execute(
        "SELECT v FROM bars WHERE code=? AND v>0 ORDER BY d DESC LIMIT 3",
        (code,)).fetchall()
    if not rows or not bar["v"]:
        return True
    r = bar["v"] / rows[0][0] if rows[0][0] else 1
    return 0.01 < r < 100


def main(target, codes=None, dry=False, workers=8, exclude=()):
    conn = sqlite3.connect(DB)
    todo = codes or [c for c, _ in lag_codes(conn, target, exclude)]
    print("待补 %d 只（目标日 %s，锚点=库内末根）" % (len(todo), target), flush=True)
    if not todo:
        conn.close()
        return

    anchor = {}
    for c in todo:
        r = conn.execute("SELECT MAX(d) FROM bars WHERE code=?", (c,)).fetchone()
        anchor[c] = r[0] if r else None

    results = {}
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_one, c, target) for c in todo]
        done = 0
        for fut in cf.as_completed(futs):
            code, bar, d = fut.result()
            results[code] = (bar, d)
            done += 1
            if done % 200 == 0:
                print("  拉取 %d/%d 用时%.0fs" % (done, len(todo), time.time() - t0), flush=True)

    filled = skipped = drift = rejected = 0
    drift_list = []
    for code, (bar, d) in results.items():
        if not bar:
            skipped += 1
            continue
        ad = anchor.get(code)
        ab = d.get(ad) if ad else None
        dbc = conn.execute("SELECT c FROM bars WHERE code=? AND d=?", (code, ad)).fetchone()
        if ab and dbc and dbc[0]:
            dev = abs(ab["c"] - dbc[0]) / dbc[0]
            if dev > ANCHOR_TOL:
                drift += 1
                drift_list.append((code, ad, round(dbc[0], 3), round(ab["c"], 3), round(dev * 100, 2)))
                continue
        if not vol_ok(conn, code, bar):
            rejected += 1
            continue
        if not dry:
            conn.execute(
                "INSERT OR REPLACE INTO bars(code,d,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)",
                (code, bar["d"], bar["o"], bar["h"], bar["l"], bar["c"], bar["v"]))
            filled += 1
    if not dry:
        conn.commit()
    conn.close()
    print("完成：补入 %d 跳过(无目标bar) %d 锚点漂移 %d 量纲拒绝 %d 用时%.0fs%s"
          % (filled, skipped, drift, rejected, time.time() - t0,
             "（dry-run 未写库）" if dry else ""), flush=True)
    if drift_list:
        print("锚点漂移（需整票重建）前30:", drift_list[:30], flush=True)
        print("锚点漂移总数:", len(drift_list), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--codes", default=None)
    ap.add_argument("--exclude", default="", help="逗号分隔，排除的票（已知除权漂移）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    codes = a.codes.split(",") if a.codes else None
    exclude = tuple(x for x in a.exclude.split(",") if x)
    main(a.target, codes, a.dry_run, a.workers, exclude)
