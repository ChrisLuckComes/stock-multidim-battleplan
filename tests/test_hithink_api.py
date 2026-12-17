# -*- coding: utf-8 -*-
"""同花顺金融数据客户端（hithink_api.py）与 bars_source 兜底的回归测试。

全部离线：网络层 `_get_json` / `kline` 一律 monkeypatch，不真联网、不需要 Key。
"""
import datetime as dt

import pytest

import bars_source as BS
import hithink_api as H


# ─────────────────────────── 代码 / 日期规范化 ───────────────────────────
def test_thscode_normalization():
    assert H.thscode("600519") == "600519.SH"
    assert H.thscode("000001") == "000001.SZ"
    assert H.thscode("300308") == "300308.SZ"
    assert H.thscode("688449") == "688449.SH"
    assert H.thscode("920522") == "920522.BJ"       # 北交所 92 开头先于「9=沪市」
    assert H.thscode("sh600519") == "600519.SH"
    assert H.thscode("sz000001") == "000001.SZ"
    assert H.thscode("600519.sh") == "600519.SH"
    assert H.thscode("sh000001") == "000001.SH"     # 带前缀的上证指数
    assert H.thscode("510300") == "510300.SH"       # 5 开头沪市基金


def test_ms_date_roundtrip_shanghai():
    # 接口 date_ms 是上海时区零点；不得因 UTC 换算差一天
    ms = H._to_ms("2026-12-17")
    assert H._ms_to_date(ms) == "2026-12-17"
    assert ms == 1797436800000
    # end=True 取当日 23:59:59.999
    ms_end = H._to_ms("2026-12-17", end=True)
    assert H._ms_to_date(ms_end) == "2026-12-17"
    assert ms_end - ms == 24 * 3600 * 1000 - 1
    # 13 位毫秒戳与 date/datetime 透传
    assert H._to_ms(ms) == ms
    assert H._to_ms(dt.date(2026, 12, 17)) == ms


# ─────────────────────────── 请求 / 重试 / 错误 ───────────────────────────
def _env(code=0, data=None, msg="success"):
    return {"code": code, "message": msg, "data": data, "request_id": "rid"}


def test_request_success_returns_data(monkeypatch):
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    calls = []

    def fake_get(path, params):
        calls.append((path, params))
        return _env(0, {"item": [{"x": 1}]})

    monkeypatch.setattr(H, "_get_json", fake_get)
    out = H.request("/api/x", {"a": 1})
    assert out == {"item": [{"x": 1}]}
    assert calls == [("/api/x", {"a": 1})]


def test_request_retries_on_retryable_code(monkeypatch):
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    seq = [_env(5003, None, "上游异常"), _env(4001, None, "限流"), _env(0, {"ok": True})]
    slept = []

    def fake_get(path, params):
        return seq.pop(0)

    monkeypatch.setattr(H, "_get_json", fake_get)
    out = H.request("/api/x", {}, sleep=slept.append)
    assert out == {"ok": True}
    assert len(slept) == 2 and slept[0] <= slept[1]


def test_request_does_not_retry_caller_errors(monkeypatch):
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    hits = []

    def fake_get(path, params):
        hits.append(1)
        return _env(1002, None, "Invalid thscode")

    monkeypatch.setattr(H, "_get_json", fake_get)
    with pytest.raises(H.HithinkError) as ei:
        H.request("/api/x", {})
    assert ei.value.code == 1002
    assert len(hits) == 1                 # 1xxx 不重试


def test_request_retry_exhausted_raises(monkeypatch):
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    hits = []

    def fake_get(path, params):
        hits.append(1)
        return _env(5001, None, "服务端异常")

    monkeypatch.setattr(H, "_get_json", fake_get)
    with pytest.raises(H.HithinkError) as ei:
        H.request("/api/x", {}, sleep=lambda s: None)
    assert ei.value.code == 5001
    assert len(hits) == 3


def test_request_without_key_raises_2001(monkeypatch):
    monkeypatch.setattr(H, "_load_key", lambda: "")
    monkeypatch.setattr(H, "_get_json", lambda *a, **k: pytest.fail("无 key 不得发请求"))
    with pytest.raises(H.HithinkError) as ei:
        H.request("/api/x", {})
    assert ei.value.code == 2001


# ─────────────────────────── 数据规整 ───────────────────────────
def test_kline_normalizes_and_sorts(monkeypatch):
    seen = {}

    def fake_request(path, params, **kw):
        seen["path"] = path
        seen["params"] = params
        return {"item": [
            {"date_ms": H._to_ms("2026-12-17"), "open_price": 10, "high_price": 11,
             "low_price": 9.5, "close_price": 10.5, "volume": 1000, "turnover": 10500},
            {"date_ms": H._to_ms("2026-12-16"), "open_price": 9, "high_price": 10,
             "low_price": 8.8, "close_price": 9.9, "volume": 900, "turnover": 8910},
        ]}

    monkeypatch.setattr(H, "request", fake_request)
    bars = H.kline("600519", "2026-12-01", "2026-12-17", adjust="none")
    assert seen["path"] == "/api/a-share/prices/historical"
    assert seen["params"]["thscode"] == "600519.SH"
    assert seen["params"]["interval"] == "1d"
    assert seen["params"]["adjust"] == "none"
    assert [b["d"] for b in bars] == ["2026-12-16", "2026-12-17"]
    assert bars[-1] == {"d": "2026-12-17", "o": 10.0, "h": 11.0, "l": 9.5,
                        "c": 10.5, "v": 1000.0}


def test_kline_default_adjust_is_none(monkeypatch):
    seen = {}
    monkeypatch.setattr(H, "request",
                        lambda path, params, **k: seen.update(params) or {"item": []})
    H.kline("000001", "2026-12-01", "2026-12-17")
    assert seen["adjust"] == "none"             # 与 sina / baostock 兜底同口径（不复权）


def test_snapshot_chunks_by_100(monkeypatch):
    calls = []

    def fake_request(path, params, **k):
        calls.append(params["thscodes"])
        return {"item": [{"t": x} for x in params["thscodes"].split(",")]}

    monkeypatch.setattr(H, "request", fake_request)
    codes = ["%06d" % i for i in range(101)]
    rows = H.snapshot(codes)
    assert len(calls) == 2 and len(calls[0].split(",")) == 100
    assert len(rows) == 101


def test_quote_maps_to_project_fields(monkeypatch):
    monkeypatch.setattr(H, "snapshot", lambda codes: [{
        "thscode": "600519.SH", "ticker": "600519", "last_price": 1512.0,
        "price_change": -2.02, "price_change_ratio_pct": -0.13, "open_price": 1508.0,
        "high_price": 1524.1, "low_price": 1506.06, "prev_price": 1514.02,
        "volume": 2390963, "turnover": 3616596300}])
    q = H.quote("600519")
    assert q["market"] == "ASH" and q["source"] == "hithink"
    assert q["spot"] == 1512.0 and q["prev_close"] == 1514.02
    assert q["change_pct"] == -0.13 and q["volume"] == 2390963


def test_limit_up_pool_date_param(monkeypatch):
    seen = {}
    monkeypatch.setattr(H, "request",
                        lambda path, params, **k: seen.update(path=path, params=params) or {})
    H.limit_up_pool(date="2026-12-17", size=20)
    assert seen["path"] == "/api/a-share/special-data/limit-up-pool"
    assert seen["params"]["date_ms"] == H._to_ms("2026-12-17")
    assert seen["params"]["size"] == 20


# ─────────────────────────── bars_source 兜底 ───────────────────────────
def test_daily_ash_disabled_without_flag(monkeypatch):
    monkeypatch.setenv("ASH_HITHINK_FALLBACK", "0")
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    monkeypatch.setattr(H, "kline", lambda *a, **k: pytest.fail("开关关闭不得联网"))
    assert H.daily_ash("sh", "600519", 10) == ([], None)


def test_daily_ash_trims_to_n_and_uses_none_adjust(monkeypatch):
    monkeypatch.setenv("ASH_HITHINK_FALLBACK", "1")
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    seen = {}

    def fake_kline(tc, start, end, **kw):
        seen.update(tc=tc, start=start, end=end, kw=kw)
        return [{"d": "2026-12-%02d" % i, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}
                for i in range(1, 26)]

    monkeypatch.setattr(H, "kline", fake_kline)
    bars, note = H.daily_ash("sh", "600519", 10)
    assert note is None and len(bars) == 10 and bars[-1]["d"] == "2026-12-25"
    assert seen["tc"] == "600519.SH" and seen["kw"]["adjust"] == "none"


def test_bars_source_falls_back_to_hithink(monkeypatch):
    monkeypatch.setenv("ASH_HITHINK_FALLBACK", "1")
    monkeypatch.setattr(H, "_load_key", lambda: "k")
    fake = [{"d": "2026-12-16", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100},
            {"d": "2026-12-17", "o": 1.5, "h": 2, "l": 1, "c": 1.8, "v": 200}]
    monkeypatch.setattr(H, "kline", lambda *a, **k: list(fake))
    now = dt.datetime(2026, 12, 17, 23, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    bars, src, notes = BS.ash_bars("sh", "600519", n=2, fetch=lambda p, c, n: [],
                                   use_cache=False, use_snap=False, now=now)
    assert src == "net" and bars == fake
    assert any("同花顺兜底" in x for x in notes)
    assert not any("baostock" in x for x in notes)      # hithink 成功即止，不落到 bao


def test_bars_source_hithink_failure_falls_through(monkeypatch):
    monkeypatch.setenv("ASH_HITHINK_FALLBACK", "1")
    monkeypatch.setattr(H, "_load_key", lambda: "k")

    def boom(*a, **k):
        raise H.HithinkError(5003, "上游异常")

    monkeypatch.setattr(H, "kline", boom)
    monkeypatch.setattr(BS, "_bao_fallback", lambda p, c, n: ([{"d": "2026-12-17", "o": 1, "h": 1,
                                                                  "l": 1, "c": 1, "v": 1}], None))
    now = dt.datetime(2026, 12, 17, 23, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    bars, src, notes = BS.ash_bars("sh", "600519", n=1, fetch=lambda p, c, n: [],
                                   use_cache=False, use_snap=False, now=now)
    assert src == "net" and len(bars) == 1
    assert any("同花顺兜底异常" in x for x in notes)     # 失败有记录，且继续落到 baostock


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
