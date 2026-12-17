# -*- coding: utf-8 -*-
"""akshare A 股盘后源回归（2026-12-17 接入；与 baostock 互补）。

全部离线：mock akshare 的返回（DataFrame 形状用 `_DF` 模拟），不联网、不依赖 akshare 已装。
覆盖：
  1. 三个后端的量纲/日期/过滤口径（东财「手」×100；腾讯/新浪已是「股」；v<=0 丢弃）
  2. em 只接 6 位股票代码（带前缀指数 sh000001 绝不走 em，否则会串成平安银行）
  3. 东财限流 → 冷却并降级 tx；下次自动跳过 em
  4. 后端降级链 em→tx→sina 与显式 backend
  5. _refresh_bars_akshare：全量 / 增量 / 除权漂移整票重拉 / 失败上报 failed_codes
  6. refresh_bars 的 auto 降级 akshare、失败再落腾讯、北交所走 akshare（失败兜腾讯）
  7. ensure_today_bars 的 akshare 兜底（且尊重 ASH_AK_FALLBACK=0）
"""
import datetime
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "screener")):
    if p not in sys.path:
        sys.path.insert(0, p)

from screener import ak_store as AK   # noqa: E402
from screener import bao_store as S    # noqa: E402


class _DF:
    """最小 DataFrame 替身：ak_store 只用 len() 和 .to_dict("records")。"""

    def __init__(self, rows):
        self._rows = list(rows)

    def __len__(self):
        return len(self._rows)

    def to_dict(self, orient="records"):
        assert orient == "records"
        return [dict(r) for r in self._rows]


class Push2RateLimitError(Exception):
    """与 akshare.utils.http.Push2RateLimitError 同名（ak_store 按类名/文案识别限流）。"""


class _FakeAk:
    def __init__(self, em=None, tx=None, sina=None):
        self.calls = {"em": 0, "tx": 0, "sina": 0}
        self._em, self._tx, self._sina = em, tx, sina

    def stock_zh_a_hist_em(self, **kw):
        self.calls["em"] += 1
        return self._em(kw) if callable(self._em) else self._em

    def stock_zh_a_hist_tx(self, **kw):
        self.calls["tx"] += 1
        return self._tx(kw) if callable(self._tx) else self._tx

    def stock_zh_a_hist_sina(self, **kw):
        self.calls["sina"] += 1
        return self._sina(kw) if callable(self._sina) else self._sina


def _em_rows():
    return _DF([
        {"日期": "2026-12-15", "开盘": 10.0, "收盘": 10.5, "最高": 10.8, "最低": 9.9, "成交量": 1000},
        {"日期": "2026-12-16", "开盘": 10.5, "收盘": 10.6, "最高": 10.9, "最低": 10.4, "成交量": 2000},
    ])


@pytest.fixture(autouse=True)
def _reset_em():
    AK.reset_em_cooldown()
    yield
    AK.reset_em_cooldown()


# ────────────────────── 1. 口径规整 ──────────────────────
def test_norm_records_em_volume_to_shares_and_filter():
    recs = [
        {"日期": "2026-12-16", "开盘": 10.5, "收盘": 10.6, "最高": 10.9, "最低": 10.4, "成交量": 2000},
        {"日期": datetime.date(2026, 12, 15), "开盘": 10.0, "收盘": 10.5,
         "最高": 10.8, "最低": 9.9, "成交量": 1000},
        {"日期": "2026-12-14", "开盘": 9.0, "收盘": 9.5, "最高": 9.8, "最低": 8.9, "成交量": 0},  # v=0 占位丢
        {"日期": "2026-12-10", "开盘": 9.0, "收盘": 9.5, "最高": 9.8, "最低": 8.9, "成交量": 500},  # 区间外
        {"日期": "2026-12-13", "开盘": None, "收盘": 9.5, "最高": 9.8, "最低": 8.9, "成交量": 500},  # 缺值丢
    ]
    bars = AK._norm_records(recs, "2026-12-14", "2026-12-16", "em")
    assert [b["d"] for b in bars] == ["2026-12-15", "2026-12-16"]      # 旧→新
    assert bars[-1]["v"] == 2000 * 100.0                                # 东财「手」→ 股
    assert bars[0]["o"] == 10.0 and bars[0]["c"] == 10.5
    assert all(b["v"] > 0 for b in bars)


def test_norm_records_tx_sina_volume_already_shares():
    rec = [{"date": "2026-12-16", "open": 10.5, "close": 10.6, "high": 10.9, "low": 10.4, "volume": 2820869.0}]
    for kind in ("tx", "sina"):
        bars = AK._norm_records(rec, "2026-12-15", "2026-12-17", kind)
        assert len(bars) == 1
        assert bars[0]["v"] == 2820869.0, kind   # 已是股，不再 ×100


# ────────────────────── 2. em 只接 6 位股票代码 ──────────────────────
def test_em_rejects_prefixed_index_code():
    fake = _FakeAk(em=_em_rows())
    with pytest.raises(ValueError):
        AK._raw_em(fake, "sh000001", "2026-12-14", "2026-12-16", "qfq")
    assert fake.calls["em"] == 0, "带前缀指数不该调东财接口（会把 000001 串成平安银行）"


def test_tx_symbol_keeps_market_prefix():
    seen = {}
    fake = _FakeAk(tx=lambda kw: seen.update(kw) or _DF([]))
    AK._raw_tx(fake, "920522", "2026-12-14", "2026-12-16", "qfq")
    assert seen["symbol"] == "bj920522"
    assert seen["start_date"] == "20261214" and seen["end_date"] == "20261216"
    assert seen["adjust"] == "qfq"
    fake2 = _FakeAk(tx=lambda kw: seen.update(kw) or _DF([]))
    AK._raw_tx(fake2, "sh000001", "2026-12-14", "2026-12-16", "qfq")
    assert seen["symbol"] == "sh000001"     # 指数带前缀透传


# ────────────────────── 3. 限流 → 冷却 → 降级 tx ──────────────────────
def test_rate_limit_falls_back_to_tx_and_cools_down(monkeypatch):
    def em_boom(kw):
        raise Push2RateLimitError("东方财富 push2 限流")

    tx_rows = _DF([{"date": "2026-12-16", "open": 1.0, "close": 1.1, "high": 1.2, "low": 0.9,
                    "volume": 1000.0}])
    fake = _FakeAk(em=em_boom, tx=tx_rows)
    monkeypatch.setattr(AK, "_ak", lambda: fake)
    monkeypatch.setattr(AK, "EM_COOLDOWN", 300.0)

    bars, used, notes = AK.fetch_daily_meta("600519", "2026-12-15", "2026-12-16")
    assert used == "tx" and len(bars) == 1
    assert any("限流" in n for n in notes)
    assert AK._em_cooling()
    assert fake.calls["em"] == 1

    bars2, used2, notes2 = AK.fetch_daily_meta("600519", "2026-12-15", "2026-12-16")
    assert used2 == "tx" and len(bars2) == 1
    assert fake.calls["em"] == 1, "冷却期内不应再打东财"
    assert any("冷却" in n for n in notes2)


# ────────────────────── 4. 降级链与显式后端 ──────────────────────
def test_chain_em_empty_then_tx_error_then_sina(monkeypatch):
    def tx_boom(kw):
        raise RuntimeError("tx down")

    sina_rows = _DF([{"date": "2026-12-16", "open": 1.0, "close": 1.1, "high": 1.2,
                      "low": 0.9, "volume": 1000.0}])
    fake = _FakeAk(em=_DF([]), tx=tx_boom, sina=sina_rows)
    monkeypatch.setattr(AK, "_ak", lambda: fake)
    bars, used, notes = AK.fetch_daily_meta("600519", "2026-12-15", "2026-12-16")
    assert used == "sina" and len(bars) == 1
    assert fake.calls == {"em": 1, "tx": 1, "sina": 1}


def test_explicit_backend_only_uses_it(monkeypatch):
    fake = _FakeAk(em=_em_rows(), tx=_DF([]), sina=_DF([]))
    monkeypatch.setattr(AK, "_ak", lambda: fake)
    bars, used, _ = AK.fetch_daily_meta("600519", "2026-12-15", "2026-12-16", backend="tx")
    assert used is None and bars == []
    assert fake.calls == {"em": 0, "tx": 1, "sina": 0}


def test_fetch_daily_ak_returns_empty_when_all_fail(monkeypatch):
    fake = _FakeAk(em=_DF([]), tx=_DF([]), sina=_DF([]))
    monkeypatch.setattr(AK, "_ak", lambda: fake)
    assert AK.fetch_daily_ak("600519", "2026-12-15", "2026-12-16") == []


# ────────────────────── 5. _refresh_bars_akshare ──────────────────────
def _mk_bars(n=80, first="2025-09-01", base=10.0):
    d0 = datetime.date.fromisoformat(first)
    return [{"d": (d0 + datetime.timedelta(days=i)).isoformat(),
             "o": base + i, "h": base + i + 0.5, "l": base + i - 0.5,
             "c": base + i, "v": 1e6} for i in range(n)]


def _mk_conn():
    conn = sqlite3.connect(":memory:")
    S.init_db(conn)
    return conn


def test_refresh_akshare_full_saves_and_reports_failed(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(S, "AK_THROTTLE", 0.0)
    calls = []

    def fake_fetch(code, start=None, end=None, **kw):
        calls.append((code, start, end))
        if code == "600000":
            return _mk_bars(80)
        if code == "920522":
            return _mk_bars(70, first="2025-02-01", base=5.0)
        return []          # 000001 取不到

    import screener.ak_store as AKM
    monkeypatch.setattr(AKM, "fetch_daily_ak", fake_fetch)
    res = S._refresh_bars_akshare(
        conn, [("600000", "浦发"), ("920522", "纳科"), ("000001", "平安")],
        full=True, start=S.DEFAULT_START, end="2026-12-17", verbose=False, workers=2)
    assert res["ok"] == 2 and res["skip"] == 1
    assert res["failed_codes"] == ["000001"]
    assert S.max_date(conn, "600000") > "2025-02-01"
    assert len(S.load_bars(conn, "920522")) == 70
    assert S.meta_get(conn, "bars_source") == "akshare"
    assert all(c[1] == S.DEFAULT_START for c in calls)


def test_refresh_akshare_incremental_refetches_on_exright_drift(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(S, "AK_THROTTLE", 0.0)
    old = _mk_bars(80)                                  # 2025-09-01 起 80 根
    S.save_bars(conn, "600000", old)
    calls = []

    def fake_fetch(code, start=None, end=None, **kw):
        calls.append(start)
        if len(calls) == 1:                             # 第一次增量（含重叠区）
            return [dict(b, c=b["c"] + 5.0) for b in old[-20:]]   # 收盘差 > 0.5% → 漂移
        return _mk_bars(80, base=20.0)                  # 第二次=整票全量重拉

    import screener.ak_store as AKM
    monkeypatch.setattr(AKM, "fetch_daily_ak", fake_fetch)
    res = S._refresh_bars_akshare(
        conn, [("600000", "浦发")], full=False, start=S.DEFAULT_START,
        end="2026-12-17", verbose=False, workers=1)
    assert res["ok"] == 1 and res["refetch"] == 1
    assert len(calls) == 2 and calls[-1] == S.DEFAULT_START
    saved = S.load_bars(conn, "600000")
    assert saved[0]["c"] == 20.0, "整票重拉后的全历史应覆盖旧数据"


def test_refresh_akshare_short_new_listing_not_failed(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(S, "AK_THROTTLE", 0.0)

    def fake_fetch(code, start=None, end=None, **kw):
        return _mk_bars(10)          # 不足 MIN_BARS=60 的次新

    import screener.ak_store as AKM
    monkeypatch.setattr(AKM, "fetch_daily_ak", fake_fetch)
    res = S._refresh_bars_akshare(
        conn, [("600000", "浦发")], full=True, start=S.DEFAULT_START,
        end="2026-12-17", verbose=False, workers=1)
    assert res["ok"] == 0 and res["skip"] == 1
    assert res["failed_codes"] == []   # 源里本就不到 60 根，不算源故障，不交腾讯


# ────────────────────── 6. refresh_bars 的 auto/北交所 ──────────────────────
def _patch_common(monkeypatch):
    monkeypatch.setattr(S, "_finalize_today_bars", lambda conn, result, verbose=True: result)
    monkeypatch.setattr(S, "AK_THROTTLE", 0.0)


def test_auto_falls_back_to_akshare_when_baostock_down(monkeypatch):
    conn = _mk_conn()
    _patch_common(monkeypatch)
    monkeypatch.setenv("ASH_AK_FALLBACK", "1")
    monkeypatch.setattr(S, "bao_login_safe", lambda timeout=8: None)
    monkeypatch.setattr(S, "_ak_available", lambda: True)
    seen = {"ak": [], "tx": []}

    def fake_ak(conn, codes, **k):
        seen["ak"].append([c[0] if isinstance(c, tuple) else c for c in codes])
        return {"ok": 1, "skip": 0, "refetch": 0, "failed_codes": ["920522"],
                "source": "akshare"}

    def fake_tx(conn, codes, **k):
        seen["tx"].append([c[0] if isinstance(c, tuple) else c for c in codes])
        return {"ok": 1, "skip": 0, "refetch": 0}

    monkeypatch.setattr(S, "_refresh_bars_akshare", fake_ak)
    monkeypatch.setattr(S, "_refresh_bars_tencent", fake_tx)
    res = S.refresh_bars(conn, codes=[("600000", "浦发"), ("920522", "纳科")],
                         workers=1, source="auto", verbose=False)
    assert seen["ak"] == [["600000", "920522"]], "baostock 挂了整批走 akshare（含沪深京）"
    assert seen["tx"] == [["920522"]], "akshare 仍缺的票再落腾讯兜底"
    assert res["ok"] == 2 and "failed_codes" not in res


def test_auto_baostock_down_goes_tencent_when_fallback_off(monkeypatch):
    conn = _mk_conn()
    _patch_common(monkeypatch)
    monkeypatch.setenv("ASH_AK_FALLBACK", "0")
    monkeypatch.setattr(S, "bao_login_safe", lambda timeout=8: None)
    seen = []

    def fake_tx(conn, codes, **k):
        seen.append([c[0] if isinstance(c, tuple) else c for c in codes])
        return {"ok": 1, "skip": 0, "refetch": 0}

    monkeypatch.setattr(S, "_refresh_bars_tencent", fake_tx)
    S.refresh_bars(conn, codes=[("600000", "浦发")], workers=1, source="auto", verbose=False)
    assert seen == [["600000"]]


def test_baostock_path_bj_goes_akshare_then_tencent_fallback(monkeypatch):
    conn = _mk_conn()
    _patch_common(monkeypatch)
    monkeypatch.setenv("ASH_AK_FALLBACK", "1")
    monkeypatch.setattr(S, "bao_login_safe", lambda timeout=8: object())
    monkeypatch.setattr(S, "_ak_available", lambda: True)
    seen = {"bao": [], "ak": [], "tx": []}

    def fake_daily(bs, code, start=None, end=None):
        seen["bao"].append(code)
        return _mk_bars(80)

    def fake_ak(conn, codes, **k):
        seen["ak"].append([c[0] if isinstance(c, tuple) else c for c in codes])
        return {"ok": 0, "skip": 1, "refetch": 0, "failed_codes": ["920522"]}

    def fake_tx(conn, codes, **k):
        seen["tx"].append([c[0] if isinstance(c, tuple) else c for c in codes])
        return {"ok": 1, "skip": 0, "refetch": 0}

    monkeypatch.setattr(S, "fetch_daily", fake_daily)
    monkeypatch.setattr(S, "_refresh_bars_mp", lambda *a, **k: {"ok": 1, "skip": 0, "refetch": 0})
    monkeypatch.setattr(S, "_refresh_bars_akshare", fake_ak)
    monkeypatch.setattr(S, "_refresh_bars_tencent", fake_tx)
    # workers=1 让沪深走串行 baostock 分支；北交所分支独立
    S.refresh_bars(conn, codes=[("600000", "浦发"), ("920522", "纳科")],
                   workers=1, source="auto", verbose=False)
    assert seen["bao"] == ["600000"]
    assert seen["ak"] == [["920522"]]
    assert seen["tx"] == [["920522"]]


def test_explicit_akshare_source_does_not_fall_to_tencent(monkeypatch):
    conn = _mk_conn()
    _patch_common(monkeypatch)
    monkeypatch.setattr(S, "_ak_available", lambda: True)
    monkeypatch.setattr(S, "_refresh_bars_akshare",
                        lambda conn, codes, **k: {"ok": 0, "skip": 1, "refetch": 0,
                                                  "failed_codes": ["600000"],
                                                  "source": "akshare"})
    called = []
    monkeypatch.setattr(S, "_refresh_bars_tencent",
                        lambda *a, **k: called.append(1) or {"ok": 1, "skip": 0, "refetch": 0})
    res = S.refresh_bars(conn, codes=[("600000", "浦发")], workers=1,
                         source="akshare", verbose=False)
    assert called == [], "显式 --source akshare 不越俎，如实报缺"
    assert "failed_codes" not in res and res["skip"] == 1


def test_explicit_akshare_source_errors_without_akshare(monkeypatch):
    conn = _mk_conn()
    monkeypatch.setattr(S, "_ak_available", lambda: False)
    with pytest.raises(RuntimeError):
        S.refresh_bars(conn, codes=[("600000", "浦发")], workers=1,
                       source="akshare", verbose=False)


# ────────────────────── 7. ensure_today_bars akshare 兜底 ──────────────────────
def test_ensure_today_bars_akshare_fallback(monkeypatch):
    conn = _mk_conn()
    today = S._today_bj()
    conn.execute("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                 ("000001", "2026-01-01", 1, 1, 1, 1, 100))
    conn.commit()
    monkeypatch.setattr(S, "synth_today_bar_tencent", lambda *a, **k: None)
    monkeypatch.setattr(S, "verify_today_volume", lambda *a, **k: {"fixed": 0})
    monkeypatch.setattr(S, "AK_THROTTLE", 0.0)
    monkeypatch.setenv("ASH_AK_FALLBACK", "1")
    import screener.ak_store as AKM
    monkeypatch.setattr(AKM, "available", lambda: True)
    called = []

    def fake_fetch(code, start=None, end=None, **kw):
        called.append((code, start, end))
        return [{"d": today, "o": 2.0, "h": 2.2, "l": 1.9, "c": 2.1, "v": 1000.0}]

    monkeypatch.setattr(AKM, "fetch_daily_ak", fake_fetch)
    res = S.ensure_today_bars(conn, target=today, verbose=False, retry=0, workers=1,
                              codes=["000001"])
    assert res["filled"] == 1 and res["failed"] == 0
    assert called == [("000001", today, today)]
    assert S.max_date(conn, "000001") == today


def test_ensure_today_bars_akshare_respects_env_off(monkeypatch):
    conn = _mk_conn()
    today = S._today_bj()
    conn.execute("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                 ("000001", "2026-01-01", 1, 1, 1, 1, 100))
    conn.commit()
    monkeypatch.setattr(S, "synth_today_bar_tencent", lambda *a, **k: None)
    monkeypatch.setattr(S, "verify_today_volume", lambda *a, **k: {"fixed": 0})
    monkeypatch.setenv("ASH_AK_FALLBACK", "0")
    import screener.ak_store as AKM
    monkeypatch.setattr(AKM, "available", lambda: True)
    called = []
    monkeypatch.setattr(AKM, "fetch_daily_ak", lambda *a, **k: called.append(1) or [])
    res = S.ensure_today_bars(conn, target=today, verbose=False, retry=0, workers=1,
                              codes=["000001"])
    assert res["failed"] == 1 and called == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
