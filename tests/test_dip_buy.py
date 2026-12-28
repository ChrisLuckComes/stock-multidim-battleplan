# -*- coding: utf-8 -*-
"""gates/dip_buy.py 单测：临界价递推 / 开盘下探 / 挂单带 / 上升趋势回测 / fail-closed。"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gates.dip_buy import (critical_close, forecast, percentile, wick_stats,
                           entry_bands, open_dip_bands, backtest_dip, pick_dip,
                           trend_ok, build, backtest_for_entry, split_plan,
                           best_extended_buy)


def _bars(closes, extra_wick=0.0):
    out = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i else c
        o = prev
        h = max(o, c) * 1.01
        l = min(o, c) * (1 - extra_wick)
        out.append({"d": "2026-01-%02d" % (i % 28 + 1), "o": o, "h": h, "l": l,
                    "c": c, "v": 1000})
    return out


def test_percentile_edges():
    assert percentile([], .5) is None
    assert percentile([7.0], .9) == 7.0
    assert percentile([1.0, 3.0], .5) == 2.0
    assert percentile([1.0, 2.0, 3.0, 4.0], .75) == 3.25


def test_critical_close_identity():
    # 收盘恰好等于 MA5 ⇒ C = 前4日收盘均值
    closes = [10.0, 11.0, 12.0, 13.0]
    assert critical_close(closes, 5) == 11.5
    assert critical_close([1.0, 2.0], 5) is None
    c = critical_close(closes, 5)
    assert sum(closes + [c]) / 5 == c


def test_forecast_critical_path_and_flat_scenario():
    closes = [10.0 + i * 0.1 for i in range(40)]
    r = forecast(closes, days=3, ma_n=5, scenarios={"横盘": [closes[-1]] * 3},
                 last_date="2026-12-25")
    assert r["ok"]
    path = r["critical_path"]
    assert len(path) == 3
    assert path[0]["critical"] == round(sum(closes[-4:]) / 4, 3)
    seq = list(closes)
    for row in path:
        c = row["critical"]
        assert abs(sum(seq[-4:] + [c]) / 5 - c) < 1e-2
        seq.append(c)
    assert all(row["date"] > "2026-12-25" for row in path)
    flat = r["scenarios"]["横盘"]
    assert len(flat) == 3
    assert flat[-1]["ma"] > flat[0]["ma"]


def test_forecast_drops_bad_scenario():
    closes = [10.0] * 40
    r = forecast(closes, days=2, ma_n=5, scenarios={"坏": [1.0]})
    assert r["ok"] and r["scenarios"] == {}


def test_wick_stats_and_entry_bands():
    closes = [20.0] * 40
    bars = _bars(closes, extra_wick=0.02)
    wk = wick_stats(bars, window=30, ma_n=5)
    assert wk["ok"]
    assert wk["close_to_low"]["p50"] > 0
    assert wk["close_to_low"]["p90"] >= wk["close_to_low"]["p50"]
    b = entry_bands(28.442, wk)
    assert b["ok"]
    assert b["p50"] >= b["p75"] >= b["p90"]
    assert b["p90"] == round(28.442 * (1 - wk["ma_break_recover"]["p90"] / 100.0), 3)


def test_ma_break_recover_only_counts_intraday_break():
    bars = []
    for i in range(40):
        c = 10.0
        l = 9.0 if i == 39 else 10.0
        bars.append({"d": "d%d" % i, "o": 10.0, "h": 10.1, "l": l, "c": c, "v": 100})
    wk = wick_stats(bars, window=30, ma_n=5)
    assert wk["ma_break_recover"]["n"] == 1
    assert wk["ma_break_recover"]["p50"] == 10.0


def test_open_to_low_and_open_dip_bands():
    import datetime
    start = datetime.date(2026, 10, 1)
    bars = []
    for i in range(40):
        o = 10.0
        l = 9.5 if i == 39 else 9.9
        bars.append({"d": (start + datetime.timedelta(days=i)).isoformat(),
                     "o": o, "h": 10.1, "l": l, "c": 10.0, "v": 100})
    wk = wick_stats(bars, window=30, ma_n=5)
    assert wk["open_to_low"]["p50"] == 1.0
    assert wk["open_to_low"]["max"] == 5.0
    assert wk["low_vs_prev_close"]["max"] == -1.0
    b = open_dip_bands(20.0, wk)
    assert b["ok"] and b["p50"] == 19.8 and b["p90"] == 19.8
    assert b["fill_rate_p50"] == 50.0 and b["fill_rate_p75"] == 25.0
    assert b["fill_rate_p90"] == 10.0
    assert build("600801", bars, open_px=20.0)["open_dip_bands"]["p50"] == 19.8


def _uptrend_bars(last_o, last_l, last_c):
    """构造 80 根缓升趋势（收盘>MA50且MA50上行），最后一根指定 O/L/C。"""
    import datetime
    start = datetime.date(2026, 8, 1)
    bars = []
    for i in range(80):
        c = 10.0 + 0.03 * i
        o = c - 0.01
        bars.append({"d": (start + datetime.timedelta(days=i)).isoformat(),
                     "o": o, "h": c + 0.02, "l": o - 0.03, "c": c, "v": 1000})
    bars[-1].update({"o": last_o, "l": last_l, "c": last_c,
                     "h": max(last_o, last_c) + 0.02})
    return bars


def test_backtest_dip_fail_loss_boundary():
    # O=10, L=9.80 ⇒ d=2% 挂 9.80 必成交；C=9.702 ⇒ 恰好 -1.0% ⇒ 成功
    bars = _uptrend_bars(10.0, 9.80, 9.702)
    bt = backtest_dip(bars, mode="ma50", dips=(2.0, 3.0), fail_loss=1.0,
                      start_idx=len(bars) - 1)
    assert bt["ok"]
    r2 = [r for r in bt["table"] if r["dip_pct"] == 2.0][0]
    r3 = [r for r in bt["table"] if r["dip_pct"] == 3.0][0]
    assert r2["filled"] == 1 and r2["wins"] == 1 and r2["losses"] == 0
    assert r3["filled"] == 0 and r3["win_rate"] is None

    # C=9.70 ⇒ 买入 9.80 到收盘 -1.02% ⇒ 失败
    bars2 = _uptrend_bars(10.0, 9.80, 9.70)
    bt2 = backtest_dip(bars2, mode="ma50", dips=(2.0,), fail_loss=1.0,
                       start_idx=len(bars2) - 1)
    r2b = bt2["table"][0]
    assert r2b["filled"] == 1 and r2b["wins"] == 0 and r2b["losses"] == 1


def test_backtest_dip_no_lookahead_and_pick_dip():
    bars = _uptrend_bars(10.0, 9.80, 10.10)
    # 趋势判定用前一日 bars[:idx]，不含当日
    assert trend_ok(bars, len(bars) - 1, "ma50") is True
    bt = backtest_dip(bars, mode="ma50", dips=(1.0, 2.0, 3.0), start_idx=len(bars) - 1)
    assert bt["ok"] and bt["use_prev_trend"] is True
    pk = pick_dip(bt)
    assert pk is not None and pk["win_rate"] == 100.0
    assert pick_dip({"ok": False}) is None
    synth = {"ok": True, "table": [
        {"dip_pct": 1.0, "fill_rate": 40.0, "win_rate": 60.0, "avg_ret": 0.1},
        {"dip_pct": 2.0, "fill_rate": 25.0, "win_rate": 88.0, "avg_ret": 0.8},
        {"dip_pct": 3.0, "fill_rate": 5.0, "win_rate": 100.0, "avg_ret": 1.5},
    ]}
    assert pick_dip(synth, min_fill=15.0, min_win=80.0)["dip_pct"] == 2.0


def test_build_includes_backtest_and_live():
    bars = _uptrend_bars(10.0, 9.80, 10.10)
    res = build("600801", bars, trend="ma50", dips=(2.0,), open_px=10.0,
                start_idx=len(bars) - 1)
    assert res["ok"] and res["backtest"]["ok"]
    assert res["live"]["buy"] == 9.8


def test_backtest_dip_drops_unclosed_bar():
    """铁律18：CLI/回测引擎自身也剔除未收盘 bar，与主引擎同口径。"""
    import datetime
    now = datetime.datetime(2026, 12, 28, 14, 58)
    bars = _uptrend_bars(10.0, 9.80, 10.10)
    bars[-1]["d"] = "2026-12-28"
    bt = backtest_dip(bars, mode="ma50", dips=(2.0,), now=now)
    base = backtest_dip(bars[:-1], mode="ma50", dips=(2.0,), now=now)
    assert bt["ok"] and bt["to"] == bars[-2]["d"] == base["to"]
    assert bt["table"] == base["table"]


def test_build_auto_split_matches_engine_caliber():
    """★ 2026-12-28：CLI build 与主引擎同口径自动定档，不再走旧 pick_dip 深档。"""
    from gates.dip_buy import suggest_dips_from_table, GRID_DIPS
    bars = _uptrend_bars(10.0, 9.80, 10.10)
    for b in bars[30:-1]:
        b["l"] = b["o"] * 0.96
    res = build("600801", bars, trend="ma50", open_px=10.0)
    assert res["ok"] and res["backtest"]["ok"]
    assert set(r["dip_pct"] for r in res["backtest"]["table"]) == set(GRID_DIPS)
    assert res["split"]["ok"] and res["split"]["auto"] is True
    sel = suggest_dips_from_table(res["backtest"]["table"])
    assert [t["dip_pct"] for t in res["split"]["tranches"]] == list(sel["dips"])
    assert all(t["buy"] == round(10.0 * (1 - t["dip_pct"] / 100.0), 3)
               for t in res["split"]["tranches"])


def test_build_fail_closed():
    assert build("600801", [], days=4, ma_n=5)["ok"] is False
    assert build("600801", _bars([10.0] * 10), days=4, ma_n=5)["ok"] is False


def test_backtest_for_entry_and_split_plan():
    bars = _uptrend_bars(10.0, 9.80, 9.702)
    # 主引擎推荐档 9.80，昨收 9.702 ⇒ 但 9.80 > 昨收 ⇒ 非低吸档
    assert backtest_for_entry(bars, 9.80, last_close=9.702, mode="ma50")["ok"] is False
    # 低吸档 9.80 相对昨收 10.0 ⇒ 折价 2.0%，成交且恰好 -1% ⇒ 成功
    bars[-1]["c"] = 10.0
    ev = backtest_for_entry(bars, 9.80, last_close=10.0, mode="ma50",
                            start_idx=len(bars) - 1)
    assert ev["ok"] and ev["dip_from_close"] == 2.0
    assert ev["filled"] == 1 and ev["win_rate"] == 100.0
    assert ev["fail_loss"] == 1.0 and ev["trend_days"] == 1

    bt = backtest_dip(bars, mode="ma50", dips=(1.5, 2.0), start_idx=len(bars) - 1)
    sp = split_plan(open_px=10.0, dips=(1.5, 2.0), weights=(0.5, 0.5), bt=bt,
                    stop=9.5)
    assert sp["ok"] and sp["stop"] == 9.5
    assert [t["buy"] for t in sp["tranches"]] == [9.85, 9.8]
    assert [t["weight"] for t in sp["tranches"]] == [0.5, 0.5]
    # 最后一根 O=10/L=9.80 ⇒ −1.5% 挂 9.85 与 −2% 挂 9.80 均成交
    assert sp["tranches"][0]["hist_fill_rate"] == 100.0
    assert sp["tranches"][1]["hist_win_rate"] == 100.0
    # 无 open_px 时只给规则与回测，不臆造价格
    sp2 = split_plan(dips=(1.5, 2.0), weights=(0.5, 0.5), bt=bt)
    assert sp2["ok"] and all(t["buy"] is None for t in sp2["tranches"])
    # 权重非法 / 成功率门槛不过 ⇒ fail-closed
    assert split_plan(10.0, dips=(1.5, 2.0), weights=(0.5, 0.3))["ok"] is False
    weak_bt = {"ok": True, "table": [
        {"dip_pct": 1.5, "fill_rate": 40.0, "win_rate": 60.0},
        {"dip_pct": 2.0, "fill_rate": 30.0, "win_rate": 85.0}]}
    assert split_plan(10.0, dips=(1.5, 2.0), weights=(0.5, 0.5), bt=weak_bt,
                      min_win=80.0)["ok"] is False
    # 边界回归：3档及以上不传权重时均分不得因 round(1/3,3) 求和 0.999 被误拒
    sp3 = split_plan(10.0, dips=(1.0, 2.0, 3.0))
    assert sp3["ok"] and len(sp3["tranches"]) == 3
    assert all(abs(t["weight"] - 1 / 3) < 1e-6 or t["weight"] == 0.333 for t in sp3["tranches"])
    assert split_plan(10.0, dips=())["ok"] is False
    # min_win 必须有有效回测数据，不能跳过校验直接放行
    assert split_plan(10.0, dips=(1.5, 2.0), weights=(0.5, 0.5),
                      bt=None, min_win=80.0)["ok"] is False


def test_best_extended_buy_24h_cheapest_and_fail_closed():
    # 盘前最低价低于挂单价 ⇒ 按盘前更低价捡
    r = best_extended_buy(180.0, {"premarket": 177.5, "regular": 181.0})
    assert r["ok"] and r["filled"] is True
    assert r["buy_px"] == 177.5 and r["session"] == "premarket"
    assert r["saved_pct"] == 1.39
    # 夜盘更便宜 ⇒ 夜盘优先
    r2 = best_extended_buy(180.0, {"overnight": 175.2, "premarket": 178.0,
                                   "regular": 181.0})
    assert r2["session"] == "overnight" and r2["buy_px"] == 175.2
    # 常规盘跳空低开
    r3 = best_extended_buy(180.0, regular_open=176.8)
    assert r3["session"] == "regular" and r3["buy_px"] == 176.8
    # 观测最低价均高于挂单价 ⇒ 未成交，不臆造其它时段
    r4 = best_extended_buy(180.0, {"premarket": 181.0, "regular": 182.0})
    assert r4["ok"] and r4["filled"] is False and r4["buy_px"] is None
    assert best_extended_buy(None)["ok"] is False


def test_us_split_plan_and_backtest_session_basis():
    bars = _uptrend_bars(10.0, 9.80, 9.702)
    bars[-1]["c"] = 10.0
    bt = backtest_dip(bars, mode="ma50", dips=(1.5, 2.0), us=True,
                      start_idx=len(bars) - 1)
    assert bt["ok"] and "24h" in bt["session_basis"]
    assert "盘前夜盘" in bt["session_basis"]
    sp = split_plan(open_px=10.0, dips=(1.5, 2.0), weights=(0.5, 0.5),
                    bt=bt, us=True)
    assert sp["ok"] and sp["extended_hours"] is True
    assert "24h" in sp["basis"] and "盘前夜盘" in sp["basis"]
    assert "session_basis" in sp["bt_meta"]


def test_suggest_dips_from_table_is_data_driven_not_hardcoded():
    """★ 2026-12-28 老罗定：档位按个股插针/回测数据算，不写死百分比。"""
    from gates.dip_buy import suggest_dips_from_table, suggest_dips, GRID_DIPS
    # 浅插针票：1.0% 就已有 62% 成交、胜率 84%
    shallow = [
        {"dip_pct": 0.6, "fill_rate": 78.0, "win_rate": 76.0, "filled": 20, "avg_ret": 0.4, "worst_ret": -3.0},
        {"dip_pct": 0.8, "fill_rate": 70.0, "win_rate": 79.0, "filled": 18, "avg_ret": 0.5, "worst_ret": -2.8},
        {"dip_pct": 1.0, "fill_rate": 62.0, "win_rate": 84.0, "filled": 16, "avg_ret": 0.7, "worst_ret": -2.5},
        {"dip_pct": 1.4, "fill_rate": 48.0, "win_rate": 86.0, "filled": 12, "avg_ret": 0.6, "worst_ret": -2.0},
        {"dip_pct": 2.0, "fill_rate": 32.0, "win_rate": 88.0, "filled": 8, "avg_ret": 0.6, "worst_ret": -1.8},
    ]
    # 深插针票：要 2.6% 才达到 82% 胜率
    deep = [
        {"dip_pct": 1.0, "fill_rate": 65.0, "win_rate": 66.0, "filled": 20, "avg_ret": -0.3, "worst_ret": -6.0},
        {"dip_pct": 1.8, "fill_rate": 50.0, "win_rate": 74.0, "filled": 15, "avg_ret": 0.1, "worst_ret": -5.0},
        {"dip_pct": 2.6, "fill_rate": 38.0, "win_rate": 82.0, "filled": 11, "avg_ret": 0.5, "worst_ret": -3.5},
        {"dip_pct": 3.4, "fill_rate": 25.0, "win_rate": 87.0, "filled": 7, "avg_ret": 0.6, "worst_ret": -3.0},
    ]
    s1 = suggest_dips_from_table(shallow)
    s2 = suggest_dips_from_table(deep)
    assert s1["ok"] and s1["dips"] == (1.0, 2.0)
    assert s2["ok"] and s2["dips"] == (2.6,)
    assert s1["dips"] != s2["dips"]
    bt = {"ok": True, "table": shallow, "mode": "ma50", "from": "2024-01-01",
          "to": "2026-12-28", "trend_days": 30, "fail_loss": 1.0}
    sp = split_plan(open_px=10.0, bt=bt)
    assert sp["ok"] and sp["auto"] is True
    assert [t["dip_pct"] for t in sp["tranches"]] == [1.0, 2.0]
    assert sp["tranches"][0]["buy"] == 9.9
    assert sp["selection"]["target_win"] == 80.0
    # 显式传参仍可用（向后兼容）
    assert [t["dip_pct"] for t in split_plan(10.0, dips=(1.5, 2.0), bt=bt)["tranches"]] == [1.5, 2.0]
    # 更深达标档全为负期望 ⇒ 只出一档，不接负期望第二笔
    neg_deeper = [
        {"dip_pct": 1.0, "fill_rate": 62.0, "win_rate": 84.0, "filled": 16, "avg_ret": 0.7, "worst_ret": -2.5},
        {"dip_pct": 2.0, "fill_rate": 32.0, "win_rate": 81.0, "filled": 10, "avg_ret": -0.4, "worst_ret": -3.0},
    ]
    assert suggest_dips_from_table(neg_deeper)["dips"] == (1.0,)
    # fail-closed：无达标档 / 无回测数据
    assert suggest_dips_from_table(deep, target_win=95.0)["ok"] is False
    assert split_plan(10.0, bt=None)["ok"] is False
    # suggest_dips 走细网格
    bars = _bars([10.0 + 0.05 * i for i in range(80)], extra_wick=0.02)
    sd = suggest_dips(bars, mode="ma50")
    assert sd["ok"] and all(d in GRID_DIPS for d in sd["dips"])


def test_extended_buy_plan_uses_only_observed_session_lows():
    """★ 美股 24h 执行链接入：只认真实观测低点，未观测时段不臆造。"""
    from gates.dip_buy import session_lows_from_quote, extended_buy_plan
    q = {"session": "Pre-Market", "low": 176.5, "ohlc_basis": "today",
         "extended": {"session": "Pre-Market", "low": 176.5}}
    lows = session_lows_from_quote(q)
    assert lows == {"premarket": 176.5}
    assert session_lows_from_quote({"session": "Cache", "low": 100.0}) == {}
    sp = split_plan(open_px=180.0, dips=(1.5, 2.0), weights=(0.5, 0.5))
    ep = extended_buy_plan(sp, lows)
    assert ep["ok"] and ep["any_filled"] is True
    assert ep["tranches"][0]["extended"]["buy_px"] == 176.5
    assert ep["tranches"][0]["extended"]["session"] == "premarket"
    assert "overnight" not in ep["session_lows"]
    # 观测低价均高于挂单价 ⇒ 不臆造成交
    ep2 = extended_buy_plan(sp, {"premarket": 179.9})
    assert ep2["any_filled"] is False
