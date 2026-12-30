# -*- coding: utf-8 -*-
"""gates/universe_screen.py 回归：先拉全票、再筛票，交付前对账（DS-18）。

纯离线，不触网。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from gates import universe_screen as U  # noqa: E402


def _em_item(code, name="", price=10.0, chg=1.0, mktcap=1e10, f9=20, f8=1.0):
    return {"f12": code, "f14": name, "f2": price, "f3": chg, "f20": mktcap,
            "f9": f9, "f8": f8, "f6": 1e8}


# ---- 基础映射 ----------------------------------------------------------------
def test_board_and_lot_cost():
    assert U.board_of("002889") == "主板"
    assert U.board_of("603009") == "主板"
    assert U.board_of("300115") == "创业板"
    assert U.board_of("301421") == "创业板"
    assert U.board_of("688502") == "科创板"
    assert U.board_of("920001") == "北交所"
    # 科创板最小申报 200 股，其余 100 股
    assert U.min_order_shares("科创板") == 200
    assert U.lot_cost(91.2, "创业板") == 9120.0
    assert U.lot_cost(485.1, "科创板") == 97020.0
    assert U.lot_cost(None) is None
    assert U.lot_cost(0) is None


def test_normalize_and_tx_symbol():
    assert U.normalize_code("sz002889") == "002889"
    assert U.normalize_code("002889.SZ") == "002889"
    assert U.normalize_code("AAPL") == "AAPL"
    assert U.tx_symbol("688502") == "sh688502"
    assert U.tx_symbol("301421") == "sz301421"
    assert U.tx_symbol("920001") == "bj920001"


def test_is_suspended():
    assert U.is_suspended({"price": 0, "chg": 0}) is True
    assert U.is_suspended({"price": None, "chg": 1}) is True
    assert U.is_suspended({"price": 10, "chg": None}) is True
    assert U.is_suspended({"price": 10, "chg": 1.2}) is False


# ---- 分页拉满 ----------------------------------------------------------------
def test_fetch_board_items_paginates_until_total():
    universe = [f"{i:06d}" for i in range(1, 206)]  # 205 只，PAGE_SIZE=100 → 3 页
    pages = [universe[i:i + 100] for i in range(0, len(universe), 100)]

    def fake_fetch(url):
        pn = int(url.split("pn=")[1].split("&")[0])
        rows = [_em_item(c, f"票{c}") for c in (pages[pn - 1] if pn <= len(pages) else [])]
        return {"data": {"total": len(universe), "diff": rows}}

    out = U.fetch_board_items("BK0884", fetch=fake_fetch)
    assert len(out) == 205
    assert len({x["code"] for x in out}) == 205
    assert out[0]["board"] in ("主板", "创业板", "科创板", "北交所")


def test_fetch_board_items_truncated_raises():
    # total=205 但接口只给一页（100）⇒ 必须抛错，禁止截断当全量
    def fake_fetch(url):
        pn = int(url.split("pn=")[1].split("&")[0])
        rows = [_em_item(f"{i:06d}") for i in range(1, 101)] if pn == 1 else []
        return {"data": {"total": 205, "diff": rows}}

    try:
        U.fetch_board_items("BK0884", fetch=fake_fetch)
        raise AssertionError("应抛 UniverseIncomplete")
    except U.UniverseIncomplete as e:
        assert "未拉满" in str(e)


def test_fetch_board_items_total_zero_raises():
    def fake_fetch(url):
        return {"data": {"total": 0, "diff": []}}

    try:
        U.fetch_board_items("BK9999", fetch=fake_fetch)
        raise AssertionError("应抛 UniverseIncomplete")
    except U.UniverseIncomplete:
        pass


# ---- 落盘/读取 ----------------------------------------------------------------
def test_save_load_roundtrip_and_truncation_guard(tmp_path):
    items = [{"code": "002889", "name": "东方嘉盛", "price": 16.41, "chg": 9.99},
             {"code": "301421", "name": "波长光电", "price": 91.2, "chg": 9.5}]
    p = str(tmp_path / "u.json")
    U.save_universe(p, "gkj", items, source="test")
    d = U.load_universe(p)
    assert d["total"] == 2 and len(d["items"]) == 2
    # 手工截断 items 但 total 不变 ⇒ 读取报错
    d["items"] = d["items"][:1]
    json.dump(d, open(p, "w", encoding="utf-8"))
    try:
        U.load_universe(p)
        raise AssertionError("应抛 UniverseIncomplete")
    except U.UniverseIncomplete as e:
        assert "不一致" in str(e)


# ---- 冷筛 + 技术面 ------------------------------------------------------------
def _bars(n=300, start=10.0, step=0.05):
    out, px = [], start
    for i in range(n):
        px = px + step
        out.append((f"2026-01-{i%28+1:02d}", px, px, px * 1.01, px * 0.99, 1000))
    return out


def test_tech_metrics_basic():
    bars = _bars(300)
    t = U.tech_metrics([b[2] for b in bars], [b[3] for b in bars], [b[4] for b in bars])
    assert t["ma250"] is not None and t["above_250"] is True
    assert t["atr_pct"] is not None and t["atr_pct"] > 0
    assert t["d60"] is not None and t["d60"] <= 0
    # 不足 250 根 ⇒ 次新，无年线判定
    t2 = U.tech_metrics([b[2] for b in bars[:120]], [b[3] for b in bars[:120]], [b[4] for b in bars[:120]])
    assert t2["ma250"] is None and t2["above_250"] is None


def test_screen_enrich_marks_every_item():
    items = [
        {"code": "002889", "name": "东方嘉盛", "price": 16.41, "chg": 9.99},
        {"code": "688502", "name": "茂莱光学", "price": 485.1, "chg": 5.0},
        {"code": "301611", "name": "珂玛科技", "price": 0, "chg": None},   # 停牌
        {"code": "300999", "name": "失败票", "price": 10.0, "chg": 1.0},   # 取数失败
    ]

    def prov(code):
        if code == "300999":
            raise RuntimeError("timeout")
        return _bars(300)

    out, s = U.screen_enrich(items, prov, max_lot=10000)
    by = {x["code"]: x for x in out}
    # 每只都有结论，没有留空
    assert all(x["status"] in ("kept", "dropped") for x in out)
    assert all(x["drop_reason"] for x in out if x["status"] == "dropped")
    assert by["002889"]["status"] == "kept" and by["002889"]["tech"]["ma250"]
    # 一手超参考上限 ⇒ 只标注、不剔除（老罗：金额不剔除）
    assert by["688502"]["status"] == "kept" and by["688502"]["lot_flag"] is True
    assert by["688502"]["tech"] is not None
    # 停牌 ⇒ 无数据才剔除
    assert by["301611"]["status"] == "dropped" and "停牌" in by["301611"]["drop_reason"]
    # 取数失败 ⇒ 不能静默 kept，落到 dropped 带理由
    assert by["300999"]["status"] == "dropped" and "无日线" in by["300999"]["drop_reason"]
    assert s["total"] == 4 and s["kept"] == 2 and s["dropped"] == 2
    assert s["lot_over"] == 1
    assert "全样本 4 只" in U.counts_block(s)
    assert "一手超参考上限 1" in U.counts_block(s)


# ---- 对账（核心防漏筛） --------------------------------------------------------
def _enriched():
    items = [
        {"code": "002889", "name": "东方嘉盛", "price": 16.41, "chg": 9.99},
        {"code": "301421", "name": "波长光电", "price": 91.2, "chg": 9.5},
        {"code": "688502", "name": "茂莱光学", "price": 485.1, "chg": 5.0},
    ]
    out, _ = U.screen_enrich(items, lambda c: _bars(300), max_lot=10000)
    return out


def test_audit_pass():
    items = _enriched()
    ok, errs, s = U.audit_coverage(items, ["301421", "002889"])
    assert ok, errs
    assert s["delivered"] == 2 and s["delivered_kept"] == 2


def test_audit_catches_unscreened():
    items = _enriched()
    items[1]["status"] = None  # 模拟没筛
    ok, errs, _ = U.audit_coverage(items, ["301421"])
    assert not ok
    assert any("漏筛" in e for e in errs)


def test_audit_catches_unknown_delivered():
    items = _enriched()
    ok, errs, _ = U.audit_coverage(items, ["301421", "603043"])  # 603043 不在板块里
    assert not ok
    assert any("全样本之外" in e for e in errs)


def test_audit_catches_dropped_without_reason():
    items = _enriched()
    items[0]["status"] = "dropped"
    items[0]["drop_reason"] = ""  # 剔除但没给理由
    ok, errs, _ = U.audit_coverage(items, [])
    assert not ok
    assert any("剔除无理由" in e for e in errs)


def test_audit_empty_universe_fails():
    ok, errs, _ = U.audit_coverage([], ["002889"])
    assert not ok and "全样本为空" in errs[0]


def test_audit_cli_exit_code(tmp_path):
    p = str(tmp_path / "u.json")
    U.save_universe(p, "t", _enriched(), source="test")
    # 通过
    r = subprocess.run([sys.executable, os.path.join(ROOT, "gates", "universe_screen.py"),
                        "audit", "--file", p, "--delivered", "301421"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AUDIT PASS" in r.stdout
    # 未知票 ⇒ 退出码 2
    r2 = subprocess.run([sys.executable, os.path.join(ROOT, "gates", "universe_screen.py"),
                         "audit", "--file", p, "--delivered", "600000"],
                        capture_output=True, text=True)
    assert r2.returncode == 2
    assert "AUDIT FAIL" in r2.stdout


# ---- 美股并集 ----------------------------------------------------------------
def test_merge_us_sources_dedupes_and_tracks_seen_in():
    srcs = {
        "ETF:BOTZ": [{"ticker": "ISRG", "name": "Intuitive", "price": 430},
                     {"symbol": "NVDA", "price": 180}],
        "screener:finviz": [{"ticker": "ISRG", "mktcap": 1.5e11},
                            {"ticker": "ADSK"}],
    }
    d = U.merge_us_sources(srcs, topic="us-robot")
    by = {x["ticker"]: x for x in d["items"]}
    assert set(by) == {"ISRG", "NVDA", "ADSK"}
    assert sorted(by["ISRG"]["seen_in"]) == ["ETF:BOTZ", "screener:finviz"]
    assert by["ISRG"]["price"] == 430 and by["ISRG"]["mktcap"] == 1.5e11
    assert d["total"] == 3


def test_merge_us_requires_multiple_source_families():
    one = {"ETF:BOTZ": [{"ticker": "ISRG"}]}
    try:
        U.merge_us_sources(one)
        raise AssertionError("单源应报错")
    except U.UniverseIncomplete as e:
        assert "来源不足" in str(e)
    # 两路同族（两个 ETF）也不行：要求跨类
    same = {"ETF:BOTZ": [{"ticker": "ISRG"}], "ETF:ROBO": [{"ticker": "ADSK"}]}
    try:
        U.merge_us_sources(same)
        raise AssertionError("同族多路也应报错")
    except U.UniverseIncomplete:
        pass


def test_merge_us_empty_source_raises():
    srcs = {"ETF:BOTZ": [{"ticker": "ISRG"}], "screener:x": []}
    try:
        U.merge_us_sources(srcs)
        raise AssertionError("空来源应报错")
    except U.UniverseIncomplete as e:
        assert "为空" in str(e)


def test_us_cold_filter():
    items = [{"ticker": "A", "price": 5, "adv": 1e5, "mktcap": 1e8},
             {"ticker": "B", "price": 50, "adv": 5e7, "mktcap": 1e10}]
    out = U.us_cold_filter(items, min_adv=1e6, min_price=10, min_mktcap=1e9)
    by = {x["ticker"]: x for x in out}
    # 只标注不剔除，两只都保留
    assert set(by) == {"A", "B"}
    assert len(by["A"]["flags"]) == 3
    assert by["B"]["flags"] == []
