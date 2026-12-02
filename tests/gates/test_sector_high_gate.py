# -*- coding: utf-8 -*-
"""高位闸门 · 禁开锚点口径回归（老罗 2026-12-02 拍板）。

病根：旧版 high_gate 用盘中现价算乖离/距低判 L2 禁开，强势板块启动日
盘中一冲高就触发 L2，再经 HIGH_LINK_MIN=1 联动把整个大类禁开
（12-02 华为昇腾盘中乖离 23% ⇒ L2，PCB/算力芯片被连坐；收盘锚点仅 L1）。

修复：L1 禁追高用盘中现价；L2/L3 禁开用「最近已确认收盘价」（盘中=昨收，
收盘后=当日收盘）；联动的 n2 只数收盘口径已达 L2 的子板块。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from gates import sector_selfcalc as S  # noqa: E402


def _quote(cur, prev, chg):
    return {"cur": cur, "prev": prev, "chg": chg}


def _hist(members, d0_count=0):
    """members: {code: {low60, ma19, d0c}}"""
    return {"sectors": {"测试·大类A": {
        "members": members, "d0_count": d0_count, "d0_date": None,
    }}}


def _quotes(members, cur_mult=1.0):
    """由 ma19 反推昨收（ma19 = 19日收盘和，昨收取 ma19/19），现价按倍率放大。"""
    q = {}
    for c, m in members.items():
        prev = m["ma19"] / 19.0
        cur = prev * cur_mult
        q[c] = _quote(cur, prev, (cur / prev - 1) * 100)
    return q


# ---------------------------------------------------------------- L2 禁开口径
def test_intraday_spike_does_not_ban_open():
    """盘中冲高到 L2 阈值但昨收只到 L1 ⇒ 不判禁开，只禁追高。"""
    members = {"000001": {"low60": 8.0, "ma19": 190.0, "d0c": None}}
    q = _quotes(members, cur_mult=1.25)   # 盘中 +25% ⇒ 乖离≈20%+ 触发盘中 L2
    hist = _hist(members)
    rows = S.high_gate(quotes=q, hist=hist, weak=False, ban_ref="prev")
    r = rows[0]
    assert r["ma20_dev"] >= S.HIGH_L2_MA20_DEV, "盘中口径须确实已达 L2 阈值"
    assert r["ban_ma20_dev"] < S.HIGH_L2_MA20_DEV, "昨收口径须低于 L2 阈值"
    assert r["level"] == 1, "只应为 L1 禁追高"
    assert r["block_open"] is False, "盘中冲高不得禁开"
    assert r["chase_ban"] is True, "L1 仍须限价禁追高"


def test_close_anchor_l2_bans_open():
    """收盘后已确认的高位 ⇒ 正常判 L2 禁开（不滞后一天）。"""
    members = {"000001": {"low60": 8.0, "ma19": 190.0, "d0c": None}}
    q = _quotes(members, cur_mult=1.25)
    hist = _hist(members)
    rows = S.high_gate(quotes=q, hist=hist, weak=False, ban_ref="cur")
    r = rows[0]
    assert r["level"] == 2
    assert r["block_open"] is True


def test_prev_anchor_ban_dist_low():
    """距低点触发 L2 同样走 ban_ref 口径。"""
    members = {"000001": {"low60": 10.0, "ma19": 190.0, "d0c": None}}
    q = _quotes(members, cur_mult=1.60)   # 盘中距低 +60%，昨收距低 +0%
    rows = S.high_gate(quotes=q, hist=_hist(members), weak=False, ban_ref="prev")
    r = rows[0]
    assert r["dist_low"] >= S.HIGH_L2_DIST_LOW
    assert r["ban_dist_low"] < S.HIGH_L2_DIST_LOW
    assert r["block_open"] is False


# ---------------------------------------------------------------- 联动
def test_intraday_spike_does_not_link_ban_sibling():
    """同大类一个子板块盘中冲高，不得联动禁开兄弟板块。"""
    h = {"sectors": {
        "AI硬件·子A": {"members": {"000001": {"low60": 8.0, "ma19": 190.0, "d0c": None}},
                       "d0_count": 0, "d0_date": None},
        "AI硬件·子B": {"members": {"000002": {"low60": 8.0, "ma19": 100.0, "d0c": None}},
                       "d0_count": 0, "d0_date": None},
    }}
    q = {
        "000001": _quote(190 / 19.0 * 1.25, 190 / 19.0, 25.0),  # 子A 昨收=L0，盘中冲到 L2
        "000002": _quote(100 / 19.0, 100 / 19.0, 0.0),          # 子B 昨收=现价，L0
    }
    rows = S.high_gate(quotes=q, hist=h, weak=False, ban_ref="prev")
    by = {r["name"]: r for r in rows}
    assert by["AI硬件·子A"]["level"] == 1
    assert by["AI硬件·子B"]["block_open"] is False, "盘中冲高不得连坐兄弟板块"


def test_close_l2_links_ban_sibling():
    """收盘口径确认 L2 时，联动禁开仍须生效（不能一起废掉）。"""
    h = {"sectors": {
        "AI硬件·子A": {"members": {"000001": {"low60": 8.0, "ma19": 190.0, "d0c": None}},
                       "d0_count": 0, "d0_date": None},
        "AI硬件·子B": {"members": {"000002": {"low60": 8.0, "ma19": 100.0, "d0c": None}},
                       "d0_count": 0, "d0_date": None},
    }}
    q = {
        "000001": _quote(190 / 19.0 * 1.25, 190 / 19.0, 25.0),  # 当日收盘确认在 L2
        "000002": _quote(100 / 19.0, 100 / 19.0, 0.0),
    }
    rows = S.high_gate(quotes=q, hist=h, weak=False, ban_ref="cur")
    by = {r["name"]: r for r in rows}
    assert by["AI硬件·子A"]["level"] == 2
    assert by["AI硬件·子B"]["block_open"] is True, "收盘 L2 联动禁开须保留"


def test_fields_expose_both_calibers():
    """两个口径都须暴露，便于盘中核查「是盘中冲高还是真高位」。"""
    members = {"000001": {"low60": 8.0, "ma19": 190.0, "d0c": None}}
    q = _quotes(members, cur_mult=1.25)
    r = S.high_gate(quotes=q, hist=_hist(members), weak=False, ban_ref="prev")[0]
    for k in ("dist_low", "ma20_dev", "ban_dist_low", "ban_ma20_dev", "ban_ref"):
        assert k in r, "缺少字段 %s" % k
    assert r["ban_ref"] == "prev"
