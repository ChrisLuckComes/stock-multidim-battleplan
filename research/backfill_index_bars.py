#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回填宽基指数历史日线到 data/screener.db（供 market_regime 按历史截点复算）。

背景：`gates.market_regime.fetch_index_bars` 在线只取最近 65 根 ⇒ 回测截点上
MA20/RS 全在窗口外（状态恒 up，闸门形同虚设）。这里把 `BROAD_BY_BOARD` 用到的
全部宽基按同一落库口径写进 screener.db 的 bars 表（code = sh000001 这类带前缀码），
回测用 `research/backtest_trailing.py` 的 `_asof_fetch` 按日期切片读取。

取数：baostock 优先（adjustflag=3 不复权，指数无需复权）；科创指数/北证50
baostock 无数据 → 新浪日K兜底（500 根，覆盖 2024-11 起）。

用法：
  python research/backfill_index_bars.py                 # 默认 2024-11-01 ~ 今天
  python research/backfill_index_bars.py --start 2024-11-01 --end 2026-12-16
  python research/backfill_index_bars.py --check         # 只查库内覆盖
"""
import argparse
import datetime
import json
import os
import sqlite3
import sys
import urllib.request

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gates.market_regime import BROAD_BY_BOARD          # noqa: E402
from screener import bao_store as store                  # noqa: E402

INDEX_CODES = sorted({c for chain in BROAD_BY_BOARD.values() for c in chain})


def _fetch_baostock(code, start, end):
    import baostock as bs
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError("baostock login 失败：%s %s" % (lg.error_code, lg.error_msg))
    try:
        bs_code = code[:2] + "." + code[2:] if code[:2] in ("sh", "sz", "bj") else code
        rs = bs.query_history_k_data_plus(
            bs_code, "date,open,high,low,close,volume",
            start_date=start, end_date=end, frequency="d", adjustflag="3")
        if rs.error_code != "0":
            raise RuntimeError(rs.error_msg)
        out = []
        while rs.next():
            r = rs.get_row_data()
            try:
                v = float(r[5]) if r[5] not in ("", None) else 0.0
            except ValueError:
                v = 0.0
            out.append({"d": r[0], "o": float(r[1]), "h": float(r[2]),
                        "l": float(r[3]), "c": float(r[4]), "v": v})
        return out
    finally:
        try:
            bs.logout()
        except Exception:  # noqa: BLE001
            pass


def _fetch_sina(code, start, end, n=500):
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d"
           % (code, n))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        arr = json.loads(r.read().decode("utf-8", "ignore")) or []
    out = []
    for d in arr:
        day = str(d.get("day") or "")[:10]
        if not (start <= day <= end):
            continue
        out.append({"d": day, "o": float(d["open"]), "h": float(d["high"]),
                    "l": float(d["low"]), "c": float(d["close"]),
                    "v": float(d.get("volume") or 0.0)})
    return out


def refresh(start, end):
    conn = sqlite3.connect(store.DB_PATH)
    try:
        for code in INDEX_CODES:
            bars = []
            src = "baostock"
            try:
                bars = _fetch_baostock(code, start, end)
            except Exception as e:  # noqa: BLE001
                print("  %s baostock 失败：%r → 试新浪" % (code, e))
            if not bars:
                src = "sina"
                try:
                    bars = _fetch_sina(code, start, end)
                except Exception as e:  # noqa: BLE001
                    print("  %s 新浪也失败：%r" % (code, e))
            if not bars:
                print("✗ %s 无数据（start=%s end=%s）" % (code, start, end))
                continue
            n = store.save_bars(conn, code, bars)
            conn.commit()
            print("✓ %s 写入 %d 根（%s，%s ~ %s，末根收 %.2f）"
                  % (code, n, src, bars[0]["d"], bars[-1]["d"], bars[-1]["c"]))
    finally:
        conn.close()


def check():
    conn = sqlite3.connect(store.DB_PATH)
    try:
        for code in INDEX_CODES:
            r = conn.execute(
                "SELECT COUNT(*), MIN(d), MAX(d) FROM bars WHERE code=?",
                (code,)).fetchone()
            print("%-10s n=%-4s %s ~ %s" % (code, r[0], r[1], r[2]))
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2024-11-01")
    ap.add_argument("--end", default=datetime.date.today().isoformat())
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.check:
        check()
        return
    print("宽基指数清单：", ", ".join(INDEX_CODES))
    refresh(args.start, args.end)
    check()


if __name__ == "__main__":
    main()
