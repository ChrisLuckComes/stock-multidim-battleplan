# -*- coding: utf-8 -*-
"""主引擎买入档位接入 gates/dip_buy.py 回测证据（2026-12-25 老罗定）。"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import battle_analyze as BA
import report_render as RR


def _uptrend_bars(n=80):
    start = datetime.date(2026, 8, 1)
    bars = []
    for i in range(n):
        c = 10.0 + 0.03 * i
        o = c - 0.01
        bars.append({"d": (start + datetime.timedelta(days=i)).isoformat(),
                     "o": o, "h": c + 0.02, "l": o - 0.03, "c": c, "v": 1000})
    return bars


def _row(entry, r1, name="回踩档"):
    return {"entry": entry, "entry_name": name, "need_pct": -2.0,
            "stop": 9.0, "stop_name": "结构止损", "risk": 1.0,
            "risk_atr": 0.6, "risk_pct": 5.0, "r1": r1, "r2": None,
            "prehang": True, "warn": [], "weak": False}


def test_dip_backtest_of_fail_closed():
    assert BA.dip_backtest_of([])["ok"] is False
    assert BA.dip_backtest_of([{"d": "x", "o": 1, "h": 1, "l": 1, "c": 1}])["ok"] is False
    # 平缓上行样本下 ma50 口径可用（bars 足够）
    bt = BA.dip_backtest_of(_uptrend_bars(), dips=(1.5, 2.0), mode="ma50")
    assert bt["ok"] and bt["fail_loss"] == 1.0
    assert bt["use_prev_trend"] is True
    assert len(bt["table"]) == 2


def test_dip_backtest_of_excludes_unclosed_bar():
    """铁律18：盘中半日 bar 不得混入历史回测；收盘定稿后同一根可计入。"""
    import datetime
    now = datetime.datetime(2026, 12, 28, 14, 58)   # 盘中（<15:05）⇒ 已完成日=12-25
    bars = _uptrend_bars(80)
    bars[-1]["d"] = "2026-12-28"
    bt = BA.dip_backtest_of(bars, dips=(1.5, 2.0), mode="ma50", now=now)
    base = BA.dip_backtest_of(bars[:-1], dips=(1.5, 2.0), mode="ma50", now=now)
    assert bt["ok"] and bt["to"] == bars[-2]["d"] == base["to"]
    assert bt["table"] == base["table"]
    after = datetime.datetime(2026, 12, 28, 15, 10)  # 已定稿 ⇒ 末根合法
    bt2 = BA.dip_backtest_of(bars, dips=(1.5, 2.0), mode="ma50", now=after)
    assert bt2["ok"] and bt2["to"] == "2026-12-28"
    assert bt2["table"] != bt["table"]


def test_pick_recommend_attaches_dip_bt_and_uses_win_rate():
    bars = _uptrend_bars()
    # 让历史存在 4% 下探，使 limit_touch_rate 非零（否则两档 ar 都为 0，无法验证成功率因子）
    for b in bars[30:-1]:
        b["l"] = b["o"] * 0.96
    bars[-1]["c"] = 12.4
    last_c = bars[-1]["c"]
    # 构造两档相对昨收的折价：2.0% 与 3.0%
    deep = _row(round(last_c * 0.97, 2), 3.0, "深档")
    shallow = _row(round(last_c * 0.98, 2), 2.4, "浅档")
    z = {"struct_stop": 9.0, "hard_stop": 9.0, "primary_lo": 10.5,
         "primary_hi": 12.8, "mode": "line_pullback"}
    bt = {"ok": True, "mode": "ma50", "fail_loss": 1.0, "trend_days": 40,
          "from": "2026-08-01", "to": "2026-12-25", "table": [
              {"dip_pct": 2.0, "fill_rate": 40.0, "win_rate": 95.0,
               "avg_ret": 0.8, "worst_ret": -0.5, "filled": 16},
              {"dip_pct": 3.0, "fill_rate": 20.0, "win_rate": 50.0,
               "avg_ret": 0.2, "worst_ret": -5.0, "filled": 8},
          ]}
    rec = BA.pick_recommend([deep, shallow], z, bars=bars, dip_bt=bt)
    assert rec is not None
    assert rec["entry"] == shallow["entry"]
    assert rec["dip_bt"]["win_rate"] == 95.0
    assert "回测成功率95.0%" in rec["attain_src"]
    assert rec["dip_bt"]["basis"].startswith("当日开盘价")


def test_attach_dip_bt_covers_all_buy_rows():
    bt = {"ok": True, "mode": "p1p2", "fail_loss": 1.0, "trend_days": 40,
          "from": "2026-08-01", "to": "2026-12-25", "table": [
              {"dip_pct": 1.5, "fill_rate": 44.0, "win_rate": 82.6,
               "avg_ret": 0.58, "worst_ret": -6.69, "filled": 109},
              {"dip_pct": 2.0, "fill_rate": 32.4, "win_rate": 83.8,
               "avg_ret": 0.62, "worst_ret": -6.21, "filled": 80}]}
    rows = [_row(29.31 * 0.985, 1.2, "−1.5%档"),
            _row(29.31 * 0.980, 1.5, "−2.0%档"),
            _row(30.0, 2.0, "向上档")]
    assert BA.attach_dip_bt(rows, bt, 29.31) == 2
    assert rows[0]["dip_bt"]["win_rate"] == 82.6
    assert rows[1]["dip_bt"]["win_rate"] == 83.8
    assert "dip_bt" not in rows[2]


def test_pick_recommend_backward_compatible_without_bars():
    z = {"struct_stop": 9.0, "primary_hi": 12.8}
    deep = _row(10.0, 2.5, "深档")
    inside = _row(11.0, 1.8, "浅档")
    rec = BA.pick_recommend([deep, inside], z, bars=None)
    assert rec is not None and "dip_bt" not in rec


def test_report_render_shows_dip_backtest_only_when_present():
    a = {"meta": {"market": "CN", "account": 50000},
         "plan": {"buy_zone": {}},
         "odds": [], "odds_primary": [],
         "odds_recommend": {"entry": 28.62, "entry_name": "MA5(滚动)",
                            "stop": 27.88, "stop_name": "结构止损",
                            "risk": 0.74, "risk_atr": 0.64, "risk_pct": 2.58,
                            "r1": 1.59, "r2": None, "need_pct": -2.37,
                            "qty": 1200, "amount": 34344,
                            "dip_bt": {"dip_pct": 2.4, "dip_from_close": 2.4,
                                       "fill_rate": 20.6, "win_rate": 78.4,
                                       "avg_ret": 0.67, "worst_ret": -5.83}},
         "dip_plan": {"ok": True, "basis": "次日开盘价 O × (1 − dip%)",
                      "tranches": [{"dip_pct": 1.5, "weight": 0.5,
                                    "hist_fill_rate": 44.1, "hist_win_rate": 82.6,
                                    "avg_ret": 0.58, "worst_ret": -6.69},
                                   {"dip_pct": 2.0, "weight": 0.5,
                                    "hist_fill_rate": 32.4, "hist_win_rate": 83.8,
                                    "avg_ret": 0.62, "worst_ret": -6.21}],
                      "bt_meta": {"from": "2024-03-25", "to": "2026-12-25",
                                  "trend_days": 247, "fail_loss": 1.0}}}
    _title, html, note = RR.build_best(a, {})
    assert "回测成功率" in html and "78.4" in html
    assert "回测分批低吸计划" in note
    assert "2024-03-25" in note and "82.6" in note and "83.8" in note
    assert "次日开盘价" in note
    # 旧 analysis 无回测字段 ⇒ 不报错、不出现回测行
    old = dict(a)
    old["odds_recommend"] = {k: v for k, v in a["odds_recommend"].items()
                             if k != "dip_bt"}
    old["dip_plan"] = None
    _t2, h2, n2 = RR.build_best(old, {})
    assert "回测成功率" not in h2 and "回测分批低吸计划" not in n2


def test_us_pick_recommend_uses_dip_bt_with_24h_basis():
    """★ 2026-12-25 老罗拍板 A +「盘前夜盘也算」：美股回踩档同接回测成功率。"""
    bars = _uptrend_bars()
    for b in bars[30:-1]:
        b["l"] = b["o"] * 0.96
    bars[-1]["c"] = 12.4
    last_c = bars[-1]["c"]
    deep = _row(round(last_c * 0.97, 2), 3.0, "深档")
    shallow = _row(round(last_c * 0.98, 2), 2.4, "浅档")
    z = {"struct_stop": 9.0, "hard_stop": 9.0, "primary_lo": 10.5,
         "primary_hi": 12.8, "mode": "line_pullback"}
    bt = {"ok": True, "mode": "ma50", "fail_loss": 1.0, "trend_days": 40,
          "from": "2026-08-01", "to": "2026-12-25", "table": [
              {"dip_pct": 2.0, "fill_rate": 40.0, "win_rate": 95.0,
               "avg_ret": 0.8, "worst_ret": -0.5, "filled": 16},
              {"dip_pct": 3.0, "fill_rate": 20.0, "win_rate": 50.0,
               "avg_ret": 0.2, "worst_ret": -5.0, "filled": 8},
          ]}
    rec = BA.pick_recommend([deep, shallow], z, us=True, bars=bars, dip_bt=bt)
    assert rec is not None and rec["entry"] == shallow["entry"]
    assert rec["dip_bt"]["win_rate"] == 95.0
    assert rec["dip_bt"]["extended_hours"] is True
    assert "24h" in rec["dip_bt"]["basis"]
    assert "回测成功率95.0%" in rec["attain_src"]


def test_dip_backtest_of_us_session_basis():
    bt = BA.dip_backtest_of(_uptrend_bars(), dips=(1.5, 2.0),
                            mode="ma50", us=True)
    assert bt["ok"] and "24h" in bt["session_basis"]
    assert "盘前夜盘" in bt["session_basis"]


def test_report_render_us_shows_dip_plan_24h():
    a = {"meta": {"market": "US", "account": 50000},
         "wyckoff": {"stage": "markup", "metrics": {"ok": True}, "computable": True},
         "plan": {"buy_zone": {}},
         "odds": [], "odds_primary": [],
         "odds_recommend": {"entry": 180.0, "entry_name": "回踩档",
                            "stop": 170.3, "stop_name": "结构止损",
                            "risk": 9.7, "risk_atr": 0.6, "risk_pct": 5.1,
                            "r1": 1.8, "r2": None, "need_pct": -2.0,
                            "qty": 8, "amount": 1440,
                            "dip_bt": {"dip_pct": 2.0, "dip_from_close": 2.0,
                                       "fill_rate": 32.4, "win_rate": 73.7,
                                       "avg_ret": 0.71, "worst_ret": -4.2,
                                       "extended_hours": True}},
         "dip_plan": {"ok": True, "extended_hours": True,
                      "basis": "24h 任意时段触及即成交",
                      "tranches": [{"dip_pct": 1.5, "weight": 0.5,
                                    "hist_fill_rate": 44.1, "hist_win_rate": 74.0,
                                    "avg_ret": 0.65, "worst_ret": -4.8},
                                   {"dip_pct": 2.0, "weight": 0.5,
                                    "hist_fill_rate": 32.4, "hist_win_rate": 73.7,
                                    "avg_ret": 0.71, "worst_ret": -4.2}],
                      "bt_meta": {"from": "2024-03-25", "to": "2026-12-25",
                                  "trend_days": 200, "fail_loss": 1.0}}}
    _title, html, note = RR.build_best(a, {})
    assert "回测成功率" in html and "73.7" in html
    assert "回测分批低吸计划" in note
    assert "24h 可执行" in note and "盘前夜盘" in note
    assert "均值+0.71%" in html and "最差-4.20%" in html


def test_engine_dip_plan_auto_selected_and_report_label():
    """★ 2026-12-28 老罗定：主引擎分批档按个股数据自动算，不写死百分比。"""
    from gates import dip_buy as D
    bars = _uptrend_bars()
    for b in bars[30:-1]:
        b["l"] = b["o"] * 0.96  # 制造历史下探，使各档有成交样本
    bt = BA.dip_backtest_of(bars, dips=D.GRID_DIPS, mode="ma50")
    sp = D.split_plan(open_px=None, bt=bt)
    assert sp["ok"] and sp["auto"] is True
    assert len(sp["tranches"]) in (1, 2)
    assert all(t["dip_pct"] in D.GRID_DIPS for t in sp["tranches"])
    assert sp["selection"]["rule"]
    a = {"meta": {"market": "CN"}, "dip_plan": sp}
    txt = RR.dip_plan_sentence(a)
    assert "按本股回测自动定档" in txt
    assert "成功率≥80%" in txt


def test_report_render_shows_24h_observed_cheapest_price():
    a = {"meta": {"market": "US"},
         "dip_plan": {"ok": True, "extended_hours": True,
                      "tranches": [{"dip_pct": 1.0, "weight": 1.0,
                                    "hist_fill_rate": 60.0, "hist_win_rate": 85.0,
                                    "avg_ret": 0.5, "worst_ret": -2.0, "buy": 180.0}],
                      "bt_meta": {"from": "2024-01-01", "to": "2026-12-28",
                                  "trend_days": 100, "fail_loss": 1.0},
                      "extended": {"ok": True, "any_filled": True,
                                   "tranches": [{"dip_pct": 1.0, "buy": 180.0,
                                                 "extended": {"filled": True,
                                                              "buy_px": 176.5,
                                                              "session_label": "盘前(04:00–09:30 ET)",
                                                              "saved_pct": 1.94}}]}}}
    txt = RR.dip_plan_sentence(a)
    assert "实时观测" in txt and "176.50" in txt and "盘前" in txt
