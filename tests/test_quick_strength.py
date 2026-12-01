# -*- coding: utf-8 -*-
"""quick_strength 回归测试（自带 __main__，可直接 python 运行）。

覆盖：WEAK（跌破MA20 / MA20向下 / 短弱+RS负）、NEUTRAL（上方盘整+RS未知）、
STRONG（上行+RS正）。RS 维度用显式 broad_bars 控制，保证确定性。
"""
import os
import sys
import json
import urllib.request
import urllib.error

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from gates.quick_strength import quick_strength, fetch_stock_bars, TX_FQ_ENDPOINTS


class _Resp:
    """urlopen 返回体的最小替身（支持 with）。"""

    def __init__(self, payload):
        self._b = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _qfq_payload(sym, vol_mult):
    """造腾讯 qfqday 响应；qt[37] 万元成交额按 vol_mult 反解成「股」。"""
    close, raw_v = 10.0, 10000.0
    amt_wan = raw_v * close * vol_mult / 1e4
    rows = []
    for i, d in enumerate(("2026-11-27", "2026-11-28", "2026-12-01")):
        rows.append([d, "9.8", str(close), "10.2", "9.7", str(raw_v), {},
                     "0.0", str(raw_v / 100), ""])
    qt = [str(i) for i in range(38)]
    qt[37] = str(amt_wan)
    return {"data": {sym: {"qfqday": rows, "qt": {sym: qt}}}}


def _with_urlopen(responses):
    """responses = {端点 base: payload}；未列出的 URL 一律抛 501。返回 (calls, 恢复函数)。"""
    calls = []
    orig = urllib.request.urlopen

    def fake(req, timeout=None):
        u = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(u)
        for base, payload in responses.items():
            if base in u:
                return _Resp(payload)
        raise urllib.error.HTTPError(u, 501, "Not Implemented", None, None)

    urllib.request.urlopen = fake

    def restore():
        urllib.request.urlopen = orig

    return calls, restore


def _mk(closes):
    """由收盘价列表造日线（旧→新），OHLC 用相邻值近似，只保证 c 真实。"""
    bars = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c * 0.99
        o = prev
        h = max(o, c) * 1.001
        l = min(o, c) * 0.999
        bars.append({"d": "2026-%02d-01" % ((i % 12) + 1),
                     "o": round(o, 2), "c": round(c, 2),
                     "h": round(h, 2), "l": round(l, 2), "v": 1.0})
    return bars


def _broad(vals):
    return [{"d": b["d"], "c": v} for b, v in zip(_mk([0] * len(vals)), vals)]


def _mk_seq(closes):
    """同 _mk，但日期唯一。

    ⚑ _mk 的日期按月份循环（"2026-%02d-01" % (i%12+1)），40 根会出现重复日期；
    stock_rs 用 idx_map={d:c} 按日对齐，重复日期被折叠成「最后一次出现」，
    导致个股与宽基错配、RS 正负号翻转（2026-12-01 新增用例时踩到）。
    凡是要算 RS 的夹具都必须用本函数。
    """
    bars = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c * 0.99
        o = prev
        h = max(o, c) * 1.001
        l = min(o, c) * 0.999
        bars.append({"d": "2026-%04d" % (i + 1), "o": round(o, 2), "c": round(c, 2),
                     "h": round(h, 2), "l": round(l, 2), "v": 1.0})
    return bars


def _broad_seq(vals):
    return [{"d": b["d"], "c": v} for b, v in zip(_mk_seq([0] * len(vals)), vals)]


def _neutral_stock():
    """精确构造 NEUTRAL：上行后高位回踩、MA10 掉到 MA20 下方，但收盘仍站 MA20 上方、
    MA20 仍向上（动量未破）。用于区分 WEAK（破 MA20/MA20 向下）与 NEUTRAL。"""
    s = [10.0 + 0.4138 * i for i in range(30)]   # days1-30: 10 → ~22（上行）
    s += [18.0] * 9                             # days31-39：回踩
    s += [19.5]                                 # day40：翘头，收盘仍在 MA20 上方
    return s


def _rising(n, start, step):
    return [start + step * i for i in range(n)]


PASS = []


def check(name, cond):
    PASS.append(cond)
    print(("  ok  " if cond else "  FAIL") + " " + name)


def main():
    # 1) STRONG：个股持续上行，宽基上行但更慢（RS 正）
    stock = _mk(_rising(40, 10, 0.3))           # 10 → 10+0.3*39=21.7
    broad = _broad(_rising(40, 1000, 2))         # 1000 → 1078，明显慢
    r = quick_strength("002317", stock, broad_bars=broad)
    check("STRONG: verdict", r["verdict"] == "STRONG")
    check("STRONG: 收盘>MA20", r["metrics"]["above_ma20"] is True)
    check("STRONG: MA20斜率>0", r["metrics"]["ma20_slope"] > 0)
    check("STRONG: RS斜率>0", r["metrics"]["rs_slope"] > 0)

    # 2) WEAK（跌破 MA20）：上行后末段急跌，最新收在 MA20 下方
    s2 = _rising(36, 10, 0.3) + [15.0, 14.0, 13.0]   # 末三根砸到 13，MA20 仍高
    r2 = quick_strength("002317", _mk(s2), broad_bars=broad[:len(s2)])
    check("WEAK(below MA20): verdict", r2["verdict"] == "WEAK")
    check("WEAK(below MA20): 收盘<MA20", r2["metrics"]["above_ma20"] is False)

    # 3) WEAK（MA20 向下）：整体下行
    s3 = _rising(40, 30, -0.3)                      # 30 → 下行
    r3 = quick_strength("002317", _mk(s3), broad_bars=_broad(_rising(40, 1000, 1)))
    check("WEAK(MA20 down): verdict", r3["verdict"] == "WEAK")
    check("WEAK(MA20 down): MA20斜率<=0", r3["metrics"]["ma20_slope"] <= 0)

    # 4) NEUTRAL：上方盘整（MA10<=MA20）且 RS 未知（不传 broad）
    r4 = quick_strength("002317", _mk(_neutral_stock()))   # 不传 broad → RS unknown
    check("NEUTRAL: verdict", r4["verdict"] == "NEUTRAL")
    check("NEUTRAL: 收盘>MA20", r4["metrics"]["above_ma20"] is True)
    check("NEUTRAL: MA10<=MA20", r4["metrics"]["ma10_gt_ma20"] is False)

    # 5) NEUTRAL（短弱 + RS 负）：MA10<=MA20 且 RS 明显负（宽基快涨、个股跑输）
    #    ★ 深度 review P2 修（2026-11-05）：RS 是相对指标，不得作为 WEAK 硬否决成分
    #      ⇒ 不再判 WEAK，而是 NEUTRAL（RS<0 仍作理由注记、仍阻止 STRONG）。
    broad5 = _broad(_rising(40, 1000, 60))              # 宽基 40 日 +234% ⇒ 个股显著跑输
    r5 = quick_strength("002317", _mk(_neutral_stock()), broad_bars=broad5)
    check("NEUTRAL(short weak + RS<0): verdict", r5["verdict"] == "NEUTRAL")
    check("NEUTRAL(short weak + RS<0): RS斜率<0", r5["metrics"]["rs_slope"] < 0)
    check("NEUTRAL(short weak + RS<0): RS<0 仍在理由中",
          any("RS" in (x or "") for x in r5["reasons"]))

    # 6) fresh_reclaim 豁免（老罗 2026-10-21 方案A 回归）：鼎捷数智 2026-10-20 真实形态
    #    收盘 +10.23% 站上 MA5/MA10/MA20，但 MA20 斜率仍 -1.33%（滞后朝下）、MA10>MA5
    #    （短期均线尚未多头排列）→ 恰是巨阳刚收复中期线的 fresh_reclaim 瞬间。
    #    旧逻辑会因 MA20 斜率<=0 一刀切判 WEAK 误杀；方案A豁免后应放行（NEUTRAL，非 STRONG）。
    fx = json.load(open(os.path.join(_ROOT, "tests", "entry", "fixtures",
                                     "300378_bars_20261020.json"), encoding="utf-8"))
    fx_bars = fx["bars"]
    fx_broad = [{"d": b["d"], "c": 1000 + 5 * i} for i, b in enumerate(fx_bars)]  # 慢涨→RS正
    r6 = quick_strength("300378", fx_bars, broad_bars=fx_broad, name="鼎捷数智")
    check("fresh_reclaim: verdict != WEAK", r6["verdict"] != "WEAK")
    check("fresh_reclaim: verdict == NEUTRAL", r6["verdict"] == "NEUTRAL")
    check("fresh_reclaim: MA20斜率仍<=0(朝下)", r6["metrics"]["ma20_slope"] <= 0)
    check("fresh_reclaim: 收盘>MA20(已收复)", r6["metrics"]["above_ma20"] is True)
    check("fresh_reclaim: MA10>MA5(短期未多头排列)",
          r6["metrics"]["ma10"] is not None and r6["metrics"]["ma5"] <= r6["metrics"]["ma10"])

    # 7) 对照：持续空头（长期下行）不满足豁免 → 仍 WEAK（豁免不漏放）
    s7 = _rising(40, 30, -0.5)                       # 30 → 持续下行，MA20 向下、收盘<MA20
    r7 = quick_strength("002317", _mk(s7), broad_bars=_broad(_rising(40, 1000, 1)))
    check("对照 持续空头 仍 WEAK（豁免不漏放）", r7["verdict"] == "WEAK")

    # ── 老罗 2026-12-01 重定口径回归 ─────────────────────────────────────
    # 新口径：硬闸门只有「收盘同时站上 MA10 与 MA20」；MA10>MA20 与 MA20 斜率只区分
    # P1/P2 优先级；RS 对宽基**不参与任何档位判定**（宽基异动期只标注失真）。

    # 9) ★核心变化：RS 明显为负，但站上两线 + MA10>MA20 + MA20 上行 ⇒ 仍 STRONG(P1)
    s9 = _rising(40, 10, 0.3)                  # 个股 40 日 +117%
    b9 = _broad_seq(_rising(40, 1000, 60))     # 宽基 40 日 +234% ⇒ 个股显著跑输
    r9 = quick_strength("002317", _mk_seq(s9), broad_bars=b9)
    check("RS不作硬闸门: 站上两线+多头排列 ⇒ 仍 STRONG", r9["verdict"] == "STRONG")
    check("RS不作硬闸门: 该票 RS 确实为负", r9["metrics"]["rs_slope"] < 0)
    check("RS不作硬闸门: 归 P1 档", r9.get("priority") == "P1")

    # 10) 紧一档：站上 MA20 但收盘跌破 MA10 ⇒ WEAK（新口径须同时站上两线）
    s10 = _rising(40, 10, 0.3)
    s10[-3:] = [19.5, 19.2, 19.0]              # 末段回踩：破 MA10、仍在 MA20 上方
    r10 = quick_strength("002317", _mk_seq(s10), broad_bars=_broad_seq(_rising(40, 1000, 2)))
    check("站上MA20但破MA10 ⇒ WEAK（须同时站上两线）", r10["verdict"] == "WEAK")
    check("站上MA20但破MA10: above_ma10=False", r10["metrics"]["above_ma10"] is False)
    check("站上MA20但破MA10: above_ma20=True", r10["metrics"]["above_ma20"] is True)
    check("站上MA20但破MA10: 理由点名 MA10",
          any("MA10" in (x or "") for x in r10["reasons"]))

    # 11) P2 可做档：站上两线但 MA10<=MA20 ⇒ NEUTRAL + priority=P2（不否决）
    r11 = quick_strength("002317", _mk(_neutral_stock()))
    check("P2: 站上两线但 MA10<=MA20 ⇒ NEUTRAL", r11["verdict"] == "NEUTRAL")
    check("P2: priority=P2", r11.get("priority") == "P2")
    check("P2: 两条线都站上", r11["metrics"]["above_ma10"] is True
          and r11["metrics"]["above_ma20"] is True)

    # 12) 宽基异动（近5日 ≥6%）⇒ broad_anomaly=True，RS 注记为「失真」而不是「个股走弱」
    b12v = _rising(40, 1000, 1)
    b12v[-1] = b12v[-6] * 1.09                 # 宽基末根较 5 日前 +9%
    r12 = quick_strength("002317", _mk_seq(_neutral_stock()), broad_bars=_broad_seq(b12v))
    check("宽基异动: broad_anomaly=True", r12.get("broad_anomaly") is True)
    check("宽基异动: broad_ret5≈+9%", abs((r12["metrics"]["broad_ret5"] or 0) - 9.0) < 0.5)
    check("宽基异动: RS 注记含「失真」", any("失真" in (x or "") for x in r12["reasons"]))
    check("宽基异动: 不因此判 WEAK", r12["verdict"] != "WEAK")

    # 13) 宽基平稳时不该误标异动（阈值下限守门）
    r13 = quick_strength("002317", _mk_seq(_neutral_stock()),
                         broad_bars=_broad_seq(_rising(40, 1000, 1)))
    check("宽基平稳: broad_anomaly=False", r13.get("broad_anomaly") is False)

    # 8) 前复权两跳链（2026-12-01）：旧端点 501 ⇒ 自动切腾讯 newfqkline，威科夫不再全落 src=db
    old_ep, new_ep = TX_FQ_ENDPOINTS[0][1], TX_FQ_ENDPOINTS[1][1]
    calls, restore = _with_urlopen({new_ep: _qfq_payload("sh603799", 100.0)})
    try:
        bars = fetch_stock_bars("603799", n=640)
    finally:
        restore()
    check("取数两跳链：旧端点501后新端点拿到bar", len(bars) == 3)
    check("取数两跳链：旧端点先被尝试", len(calls) == 2 and old_ep in calls[0] and new_ep in calls[1])
    check("取数两跳链：主板量纲反解为股(×100)",
          len(bars) == 3 and abs(bars[-1]["v"] - 10000.0 * 100) < 1e-6)

    calls2, restore2 = _with_urlopen({new_ep: _qfq_payload("sh688018", 1.0)})
    try:
        bars2 = fetch_stock_bars("688018", n=640)
    finally:
        restore2()
    check("取数两跳链：科创板量纲为股(×1)",
          len(bars2) == 3 and abs(bars2[-1]["v"] - 10000.0) < 1e-6)

    calls3, restore3 = _with_urlopen({})
    try:
        bars3 = fetch_stock_bars("603799", n=640)
    finally:
        restore3()
    check("取数两跳链：全失败返回空(fail-closed)", bars3 == [] and len(calls3) == 2)

    calls4, restore4 = _with_urlopen({old_ep: _qfq_payload("sz300905", 100.0)})
    try:
        bars4 = fetch_stock_bars("300905", n=640)
    finally:
        restore4()
    check("取数两跳链：旧端点恢复后不再打新端点",
          len(bars4) == 3 and len(calls4) == 1 and old_ep in calls4[0])

    print("\n%d/%d 通过" % (sum(PASS), len(PASS)))
    return 0 if all(PASS) else 1


if __name__ == "__main__":
    sys.exit(main())
