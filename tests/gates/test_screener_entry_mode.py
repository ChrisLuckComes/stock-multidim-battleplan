# -*- coding: utf-8 -*-
"""扫描器接入「首次进入 P1/P2」选股模式（2026-12-04）回归。

覆盖：RS 软闸降级传参、短多豁免、ma_entry 标记提升、src=db 不标记、
选股模式 CLI 过滤（只留首入+过闸）。
"""
from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from gates import entry_gate as EG  # noqa: E402
from screener import scr_sweep as SS  # noqa: E402


def _bars(n, fn):
    d0 = dt.date(2024, 1, 1)
    out = []
    for i in range(n):
        c = fn(i)
        out.append({"d": (d0 + dt.timedelta(days=i)).isoformat(),
                    "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1e6})
    return out


def _reclaim(i):
    return 200.0 - 0.20 * i if i < 599 else 130.0


# ── 闸门传参 ──────────────────────────────────────────────────────────────
def test_gate_call_uses_new_caliber(monkeypatch):
    """annotate_gate 必须传 rs_hard=False + mode，否则名单与老口径一样。"""
    seen = {}

    def fake_judge(rs, wy, life, rs_hard=True, mode=None):
        seen.update(rs_hard=rs_hard, mode=mode)
        return {"verdict": "pass", "reason_cn": "ok", "fails": [], "oks": [],
                "unk": [], "soft": [], "is_gate": True}

    monkeypatch.setattr(SS.EG, "judge", fake_judge)
    monkeypatch.setattr(SS.SR, "assess_many", lambda codes, asof=None: {})
    monkeypatch.setattr(SS, "_wy_one",
                        lambda c, n: {"stage": "markup", "stage_cn": "上涨", "src": "tx",
                                      "life": {"ok": True, "tier": 2, "allow_long": True,
                                               "entry": {"entered": True, "ok": True,
                                                         "today_tier": 2, "prev_tier": 4}}})

    rows = [{"code": "300604", "name": "长川", "mode": "ma_bull_align"}]
    SS.annotate_gate(rows, verbose=False)
    assert seen["rs_hard"] is False
    assert seen["mode"] == "ma_bull_align"
    assert rows[0]["ma_entry"]["entered"] is True
    assert rows[0]["ma_entry"]["prev_tier"] == 4


def test_db_source_no_entry_mark(monkeypatch):
    """本地库回落（src=db）⇒ 不可信源不标首入。"""
    monkeypatch.setattr(SS.SR, "assess_many", lambda codes, asof=None: {})
    monkeypatch.setattr(SS, "_wy_one",
                        lambda c, n: {"stage": "markup", "stage_cn": "上涨", "src": "db",
                                      "life": {"ok": True, "tier": 2, "allow_long": True,
                                               "entry": {"entered": True, "ok": True}}})

    rows = [{"code": "300604", "name": "长川", "mode": "platform_break"}]
    SS.annotate_gate(rows, verbose=False)
    assert rows[0]["ma_entry"]["entered"] is False


# ── 零额外取数：同一份 bars 带出 entry ────────────────────────────────────
def test_life_of_carries_entry(monkeypatch):
    import gates.ma_lifecycle as ML
    real_classify, real_entry = ML.classify, ML.just_entered
    calls = {"n": 0}

    def spy(bars, sym=None):
        calls["n"] += 1
        return real_entry(bars, sym)

    monkeypatch.setattr(ML, "just_entered", spy)
    life = SS._life_of(_bars(600, _reclaim), "TEST")
    assert calls["n"] == 1
    assert life["entry"]["entered"] is True
    assert life["tier"] in (1, 2)
    monkeypatch.setattr(ML, "just_entered", real_entry)


# ── 单元格显示 ────────────────────────────────────────────────────────────
def test_entry_cell():
    assert SS._entry_cell({"ma_entry": {"entered": True, "today_tier": 2,
                                        "prev_tier": 4}}) == "★首入 P2←P4"
    assert SS._entry_cell({"ma_entry": {"entered": False, "today_tier": 1}}) == "连续 P1"
    assert SS._entry_cell({}) == "—"


# ── 闸门组合（新口径）────────────────────────────────────────────────────
RS_DENY = {"verdict": "deny", "rank": 40, "n_ranked": 42, "tier": "back"}
LIFE = {"ok": True, "allow_long": True, "stage": "above_ma", "tier": 2,
        "day": {"stage_cn": "底部盘整"}, "week": {"stage_cn": "底部盘整"}}


def test_new_gate_pass_with_rs_back():
    r = EG.judge(RS_DENY, {"stage": "transition"}, LIFE, rs_hard=False)
    assert r["verdict"] == "pass" and "RS软" in EG.summary_line(r)


def test_new_gate_deny_wy_distribution():
    r = EG.judge(RS_DENY, {"stage": "distribution"}, LIFE, rs_hard=False)
    assert r["verdict"] == "deny"
