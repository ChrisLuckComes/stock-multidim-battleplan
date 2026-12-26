# -*- coding: utf-8 -*-
"""2026-12-26 两处数据刷新缺陷回归（老罗「修」）。

① 周末刷新把周五分钟线错标成周六：
   2026-12-26（周六）刷新时 target=_today_bj()=12-26，合成层取到周五 12-25 分钟线
   却按 target 贴上 12-26 日期入库（与 12-20 周日污染 3099 行同源）。
   ⇒ 刷新/合成目标日一律 `_latest_trade_day()`（周末回退周五）。

② verify_today_volume 撞号 + 指数量纲：
   `_sina_hq_vol` 裸 key `000001` 被先到的 `sh000001`（上证指数）占用，
   复核层 `real.get("000001")` 命中错量 ⇒ 上证指数量写进平安银行 000001；
   且新浪 hq 的指数成交量是「手」、个股是「股」，混复核把 8 个指数日量缩小 100 倍。
   ⇒ 裸码先按 split_code 映射带前缀；只复核个股，跳过指数。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fetch import fetch_ashare as FA  # noqa: E402
from screener import bao_store as store  # noqa: E402


def _mk_conn():
    conn = sqlite3.connect(":memory:")
    store.init_db(conn)
    return conn


# ────────────────────── ① 周末目标日回退到周五 ──────────────────────
def test_latest_trade_day_rolls_weekend(monkeypatch):
    assert store._latest_trade_day("2026-12-26") == "2026-12-25"   # 周六 → 周五
    assert store._latest_trade_day("2026-12-27") == "2026-12-25"   # 周日 → 周五
    assert store._latest_trade_day("2026-12-25") == "2026-12-25"   # 周五原样
    assert store._latest_trade_day("2026-12-28") == "2026-12-28"   # 周一原样
    monkeypatch.setattr(store, "_today_bj", lambda: "2026-12-26")
    assert store._latest_trade_day() == "2026-12-25"


def test_synth_weekend_minute_bar_labeled_friday(monkeypatch):
    """周六合成：只能用周五分钟线，日期必须标 12-25，不得标 12-26。"""
    monkeypatch.setattr(store, "_today_bj", lambda: "2026-12-26")
    # 新浪日K 没有 12-26 那根（周末）⇒ 落分钟线分支
    monkeypatch.setattr(FA, "fetch_kline", lambda code, n=3: [])
    payload = {"data": {"sh600000": {"data": {"data": [
        "09:30 10.00 100", "15:00 10.50 5000"]}}}}
    monkeypatch.setattr(store, "_http_get", lambda url, **kw: json.dumps(payload))
    tb = store._synth_today_bar_raw("600000")
    assert tb is not None
    assert tb["d"] == "2026-12-25", "周末不得把周五分钟线标成周六: %r" % tb["d"]
    assert tb["c"] == 10.5 and tb["o"] == 10.0


def test_finalize_on_weekend_targets_friday(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(store, "_today_bj", lambda: "2026-12-26")
    seen = {}

    def fake_ensure(conn, target=None, **kw):
        seen["target"] = target
        return {"target": target, "checked": 0, "filled": 0, "failed": 0,
                "failed_codes": [], "vol_fixed": 0}

    monkeypatch.setattr(store, "ensure_today_bars", fake_ensure)
    store._finalize_today_bars(conn, {})
    assert seen["target"] == "2026-12-25"


def test_ensure_default_target_no_weekend_row(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(store, "_today_bj", lambda: "2026-12-26")
    conn.execute("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                 ("600000", "2026-12-25", 10, 10, 10, 10, 100))
    conn.commit()
    monkeypatch.setattr(store, "verify_today_volume", lambda *a, **k: {"fixed": 0})
    res = store.ensure_today_bars(conn, verbose=False)
    assert res["target"] == "2026-12-25"
    assert res["checked"] == 0
    assert conn.execute("SELECT MAX(d) FROM bars WHERE code='600000'").fetchone()[0] == "2026-12-25"
    assert conn.execute("SELECT COUNT(*) FROM bars WHERE d='2026-12-26'").fetchone()[0] == 0


def test_refresh_bars_weekend_end_is_friday(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(store, "_today_bj", lambda: "2026-12-26")
    seen = {}

    def fake_tc(conn, codes, full=False, start=None, end=None, **kw):
        seen["end"] = end
        return {"ok": 0, "skip": 0, "refetch": 0, "source": "tencent"}

    monkeypatch.setattr(store, "_refresh_bars_tencent", fake_tc)
    monkeypatch.setattr(store, "_finalize_today_bars", lambda conn, res, verbose=True: res)
    store.refresh_bars(conn, codes=[("600000", "浦发银行")], source="tencent", verbose=False)
    assert seen["end"] == "2026-12-25"


# ────────────────────── ② 量纲复核：撞号 + 指数跳过 ──────────────────────
def test_sina_hq_vol_drops_ambiguous_bare_key(monkeypatch):
    payload = (
        'var hq_str_sh000001="上证指数,3700,3700,3700,3700,3700,0,0,12345,67890";\n'
        'var hq_str_sz000001="平安银行,10.0,10.1,10.2,10.3,10.4,0,0,22222,33333";\n'
    )

    class _Resp:
        def read(self):
            return payload.encode("gbk")

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp())
    out = store._sina_hq_vol(["000001", "sh000001"])
    assert out["sh000001"] == 12345.0
    assert out["sz000001"] == 22222.0
    assert "000001" not in out, "撞号裸 key 不得写入（会串给 000001 平安银行）"

    # 无歧义（仅一只 600000）时保留裸 key 兼容
    payload2 = 'var hq_str_sh600000="浦发银行,10,10,10,10,10,0,0,888,999";\n'
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: type("R", (), {"read": lambda self: payload2.encode("gbk")})())
    out2 = store._sina_hq_vol(["600000"])
    assert out2["sh600000"] == 888.0 and out2["600000"] == 888.0


def test_verify_today_volume_maps_bare_to_sz_and_skips_index(monkeypatch):
    conn = _mk_conn()
    d = "2026-12-25"
    conn.execute("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                 ("000001", d, 10, 10, 10, 10, 111))
    conn.execute("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                 ("sh000001", d, 3700, 3700, 3700, 3700, 999999))
    conn.commit()
    monkeypatch.setattr(store, "_today_bj", lambda: d)
    asked = {}

    def fake_sina(codes, timeout=15):
        asked["codes"] = list(codes)
        # 模拟真实返回：带前缀真值 + 一个错的裸 key（上证指数的量）
        return {"sh000001": 555.0, "sz000001": 222.0, "000001": 555.0}

    monkeypatch.setattr(store, "_sina_hq_vol", fake_sina)
    res = store.verify_today_volume(conn, verbose=False)
    assert asked["codes"] == ["000001"], "指数不进个股量纲复核"
    v_stock = conn.execute("SELECT v FROM bars WHERE code='000001'").fetchone()[0]
    v_idx = conn.execute("SELECT v FROM bars WHERE code='sh000001'").fetchone()[0]
    assert v_stock == 222.0, "000001 应取 sz000001 真值，不能被上证指数量串"
    assert v_idx == 999999.0, "指数不应被新浪「手」口径改写"
    assert res["fixed"] == 1 and res["codes"] == ["000001"]
