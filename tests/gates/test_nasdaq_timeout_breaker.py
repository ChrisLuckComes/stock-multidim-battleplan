# -*- coding: utf-8 -*-
"""2026-12-31 老罗「调短，不要傻等」：Nasdaq 取数超时 20s×2 → 8s×1 + 连续失败熔断。"""
import rule123 as R


def test_nasdaq_timeout_is_short(monkeypatch):
    assert R.NASDAQ_TIMEOUT <= 10
    assert R.NASDAQ_RETRIES == 1
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["timeout"] = timeout
        raise TimeoutError("boom")

    monkeypatch.setattr(R.urllib.request, "urlopen", fake_urlopen)
    R.reset_nasdaq_breaker()
    try:
        try:
            R.fetch_json_nasdaq("https://api.nasdaq.com/x")
        except TimeoutError:
            pass
        assert seen["timeout"] == R.NASDAQ_TIMEOUT
    finally:
        R.reset_nasdaq_breaker()


def test_nasdaq_breaker_trips_and_short_circuits(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(timeout)
        raise TimeoutError("boom")

    monkeypatch.setattr(R.urllib.request, "urlopen", fake_urlopen)
    R.reset_nasdaq_breaker()
    try:
        for _ in range(R.NASDAQ_FAIL_LIMIT):
            try:
                R.fetch_json_nasdaq("https://api.nasdaq.com/x")
            except TimeoutError:
                pass
        assert len(calls) == R.NASDAQ_FAIL_LIMIT
        # 第 4 次：熔断直接抛，不再等网络
        try:
            R.fetch_json_nasdaq("https://api.nasdaq.com/x")
            raise AssertionError("应熔断")
        except RuntimeError as e:
            assert "熔断" in str(e)
        assert len(calls) == R.NASDAQ_FAIL_LIMIT
    finally:
        R.reset_nasdaq_breaker()


def test_nasdaq_success_resets_streak(monkeypatch):
    state = {"fail": True}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": 1}'

    def fake_urlopen(req, timeout=None):
        if state["fail"]:
            raise TimeoutError("boom")
        return _Resp()

    monkeypatch.setattr(R.urllib.request, "urlopen", fake_urlopen)
    R.reset_nasdaq_breaker()
    try:
        for _ in range(R.NASDAQ_FAIL_LIMIT - 1):
            try:
                R.fetch_json_nasdaq("https://api.nasdaq.com/x")
            except TimeoutError:
                pass
        state["fail"] = False
        assert R.fetch_json_nasdaq("https://api.nasdaq.com/x") == {"ok": 1}
        assert R._NASDAQ_FAIL_STREAK == 0 and R._NASDAQ_DOWN_UNTIL == 0.0
    finally:
        R.reset_nasdaq_breaker()
