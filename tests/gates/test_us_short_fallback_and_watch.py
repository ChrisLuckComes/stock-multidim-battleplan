# -*- coding: utf-8 -*-
"""2026-12-31 修三处：
① rule123.bars_from_us 补新浪日K兜底（nasdaq / 东财 / Yahoo+stooq 三源全灭时）
② us_short_watch --asof 下 night_quote=None 的 AttributeError
③ 「推荐·等15m受阻」既不进可做空也不进盯盘 → 两榜皆空
"""
import sys

import rule123 as R


def test_bars_from_us_falls_back_to_sina(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("source down")

    monkeypatch.setattr(R, "bars_from_nasdaq", boom)
    monkeypatch.setattr(R, "bars_from_em_us", boom)
    monkeypatch.setattr(R, "bars_from_yahoo", boom)
    bars = [{"d": "2026-12-%02d" % d, "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100}
            for d in range(1, 31)]
    monkeypatch.setattr(R, "bars_from_sina_us",
                        lambda s: (bars, 10.5, {"session": "Closed", "as_of": None,
                                                "prev_close": 10.4, "source": "sina"}))
    monkeypatch.setattr(R, "refine_us_spot", lambda sym, b, sp, meta: (b, sp, meta))
    b, sp, meta = R.bars_from_us("TESTX")
    assert meta.get("source") == "sina"
    assert len(b) == 30 and sp == 10.5


def test_bars_from_sina_us_wraps_fetch_market(monkeypatch):
    import fetch_market as fm
    fake = {"bars": [{"d": "2026-12-29", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10},
                     {"d": "2026-12-30", "o": 2, "h": 3, "l": 2, "c": 2.5, "v": 20}],
            "spot": 2.5, "session": "Closed", "as_of": None, "prev_close": 2.0}
    monkeypatch.setattr(fm, "fetch_us_sina", lambda s: fake)
    bars, spot, meta = R.bars_from_sina_us("AAA")
    assert len(bars) == 2 and spot == 2.5
    assert meta["source"] == "sina" and meta["prev_close"] == 2.5


def _patch_main(monkeypatch, card):
    import gates.us_short_watch as W
    monkeypatch.setattr(W, "load_pool", lambda p: [card["sym"]])
    monkeypatch.setattr(W, "filter_short_watch", lambda s: list(s))
    monkeypatch.setattr(W, "load_reverse_etf", lambda: {})
    monkeypatch.setattr(W, "one_card", lambda *a, **k: dict(card))
    monkeypatch.setattr(W, "line", lambda c: "  (stub)")
    return W


def test_main_with_night_quote_none_does_not_crash(monkeypatch, capsys):
    card = {"sym": "AAA", "error": "boom", "night_quote": None}
    W = _patch_main(monkeypatch, card)
    monkeypatch.setattr(sys, "argv", ["us_short_watch.py"])
    W.main()
    out = capsys.readouterr().out
    assert "AAA" in out and "今日可做空" in out


def test_wait_15m_verdict_lands_in_watch_list(monkeypatch, capsys):
    card = {"sym": "AAA", "ctx_alive": True, "ctx_name": "头肩顶", "ctx_age": 3,
            "ctx_grade": "A", "verdict": "推荐·等15m受阻",
            "verdict_reason": "无 15m 数据｜当日了结", "night_quote": None}
    W = _patch_main(monkeypatch, card)
    monkeypatch.setattr(sys, "argv", ["us_short_watch.py"])
    W.main()
    out = capsys.readouterr().out
    head, _, tail = out.partition("【今日盯盘】")
    assert "AAA" in tail, "等15m受阻 应进盯盘榜"
    assert "推荐·等15m受阻" in tail, "盯盘行要打印 verdict，别让票从屏幕上消失"
