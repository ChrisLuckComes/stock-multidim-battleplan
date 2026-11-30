# -*- coding: utf-8 -*-
"""卖出票 · 倒T回补观察扫描（老罗 2026-11-30 定的「信号模板」口径）。

⚑ 与 reclaim_watch 方向相反、不可混用：
  - reclaim_watch = 收盘站上卖出价+放量 → 认错追回（买回价 > 卖价）
  - 本脚本         = 相对卖价有差价 + 缩量回踩/双底 + 主力转正 + 站VWAP
                    → 低吸倒T（买回价 < 卖价，做低成本）

⚑ 四信号判据（老罗 2026-11-30 拍板）：
  前提  差价：现价 <= 卖出价 × (1 - gap_pct)，否则「非倒T场景/已站上卖出价」不提醒；
  ①站VWAP    现价 > 分时均价（VWAP）；
  ②主力转正  主力净额 > 0 且最近 5 分钟仍在净流入（排除一瞬间的假转正）；
  ③结构      分时双底第二脚抬高（第二底 > 第一底）或 缩量回踩不破 MA5。
  质量分 = ①②③ 命中数：3/3=★★强提醒，2/3=★关注，<=1/3=静默。

⚑ fail-closed（与全仓库盘中口径一致）：
  取数失败 / 当日无分时 / 末根日期非今日 ⇒ 该票标 stale，不出任何回补提醒
  （宁可漏报，不可拿陈旧数据喊接回 = 接刀）。非交易日/盘前盘后同样不出。

⚑ 职责边界：只读观察池 + 分时/资金/均线，只输出「可评估倒T接回」提醒；
  不下单、不改池、不触资料库。是否执行仍走四闸 + R 口径 + T+1。

用法：
  python gates/sold_watch.py                # 文本报告
  python gates/sold_watch.py --json         # 结构化（供自动化取字段）
  python gates/sold_watch.py --code 688018  # 只看某票（调试）
  python gates/sold_watch.py --asof 2026-11-30  # 指定基准日（回放/测试）
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gates.tape_review import load_day_fast  # noqa: E402

POOL = os.path.join(ROOT, "watch", "sold_watch.json")

# ── 判据常数 ──
FLOW_LOOKBACK = 5       # 「主力续流入」回看根数（分钟）
MA_N = 5                # 回踩均线口径
NEAR_MA_PCT = 2.0       # 现价距 MA5 ±2% 视为「回踩到均线附近」（不是远离追高）


def load_pool(path=POOL):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg


def latest_trade_day(now=None):
    now = now or datetime.date.today()
    d = now
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.isoformat()


def ma_of(code, n=MA_N):
    """取最近 n 日收盘均线（含今日实时 bar）。失败返回 None，由调用方 fail-closed。"""
    import urllib.request
    sym = ("sh" if str(code).startswith("6") else "sz") + str(code)
    url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
           f"?param={sym},day,,,40,qfq")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
    node = d["data"][sym]
    kl = node.get("qfqday") or node.get("day") or []
    if len(kl) < n:
        return None, None
    closes = [float(x[2]) for x in kl]
    return sum(closes[-n:]) / n, {"last_bar": kl[-1][0], "last_close": closes[-1]}


def double_bottom_second_leg(minutes, lookback=120):
    """分时双底第二脚：在最近 lookback 分钟内找两个谷，第二谷 >= 第一谷（抬高）。

    返回 (ok, detail)。保守判据：
      - 第一谷 = 前半段最低点；第二谷 = 后半段最低点；
      - 第二谷 > 第一谷（抬高），且两谷间隔 >= 8 分钟（排除连续噪音）；
      - 现价已站上第二谷（未破第二脚）。
    """
    seg = minutes[-lookback:] if minutes else []
    if len(seg) < 20:
        return False, None
    half = len(seg) // 2
    a, b = seg[:half], seg[half:]
    if not a or not b:
        return False, None
    p1 = min(a, key=lambda x: x["c"])
    p2 = min(b, key=lambda x: x["c"])
    i1 = seg.index(p1)
    i2 = half + b.index(p2)
    gap = i2 - i1
    last = seg[-1]["c"]
    ok = (p2["c"] > p1["c"] and gap >= 8 and last >= p2["c"])
    detail = {
        "p1": round(p1["c"], 2), "p1_t": p1["t"],
        "p2": round(p2["c"], 2), "p2_t": p2["t"],
        "lift_pct": round((p2["c"] / p1["c"] - 1) * 100, 2),
        "gap_min": gap, "last": round(last, 2),
    }
    return ok, detail


def main_flow_turning_positive(flows, lookback=FLOW_LOOKBACK):
    """主力净额 > 0 且最近 lookback 分钟仍在净流入（末值 > lookback 前值）。"""
    if not flows:
        return False, None
    last = flows[-1]
    m_now = float(last.get("main") or 0)
    ref = flows[-min(lookback, len(flows))]
    m_ref = float(ref.get("main") or 0)
    ok = (m_now > 0) and (m_now >= m_ref)
    return ok, {"main_wan": round(m_now / 1e4, 0),
                "ref_wan": round(m_ref / 1e4, 0),
                "delta_wan": round((m_now - m_ref) / 1e4, 0)}


def scan_one(item, asof=None):
    code = item["code"]
    name = item.get("name") or code
    sold = float(item["sold_price"])
    gap_pct = float(item.get("gap_pct") or 2.0)
    r = {
        "code": code, "name": name, "sold_price": sold,
        "sold_date": item.get("sold_date"), "direction": item.get("direction"),
        "logic_strength": item.get("logic_strength"),
        "status": item.get("status"), "price": None, "chg_vs_sold_pct": None,
        "gap_required_pct": -gap_pct, "has_gap": False,
        "above_vwap": None, "flow_ok": None, "struct_ok": None,
        "struct_detail": None, "flow_detail": None, "ma5": None,
        "score": 0, "level": "silent", "action": "", "stale": False,
        "bars_date": None, "note": item.get("note") or "",
    }
    try:
        d = load_day_fast(code)
    except Exception as e:  # noqa: BLE001
        r["stale"] = True
        r["action"] = f"取数失败({type(e).__name__})，本次不出回补提醒"
        return r
    if not d or not d.get("minutes"):
        r["stale"] = True
        r["action"] = "当日无分时（停牌/源失败/未开盘），本次不出回补提醒"
        return r

    mins = d["minutes"]
    last = mins[-1]
    bars_date = str(d.get("date") or "")[:10]
    r["bars_date"] = bars_date
    expect = asof or latest_trade_day()
    if bars_date != expect:
        r["stale"] = True
        r["action"] = (f"基准日陈旧：末根 {bars_date} ≠ 期望 {expect}，"
                       "fail-closed 不出回补提醒")
        return r

    price = float(last["c"])
    r["price"] = price
    r["chg_vs_sold_pct"] = round((price / sold - 1) * 100, 2)
    r["has_gap"] = price <= sold * (1 - gap_pct / 100.0)

    # ① 站 VWAP
    avg = float(last.get("avg") or 0)
    r["above_vwap"] = bool(avg and price > avg)
    r["vwap"] = round(avg, 2) if avg else None

    # ② 主力转正 + 续流入
    f_ok, f_detail = main_flow_turning_positive(d.get("flows") or [])
    r["flow_ok"], r["flow_detail"] = f_ok, f_detail

    # ③ 结构：双底第二脚 或 缩量回踩不破 MA5
    db_ok, db_detail = double_bottom_second_leg(mins)
    ma5, ma_info = ma_of(code)
    r["ma5"] = round(ma5, 2) if ma5 else None
    near_ma = False
    if ma5:
        bias = (price / ma5 - 1) * 100
        near_ma = abs(bias) <= NEAR_MA_PCT and price >= ma5 * 0.985
    struct_ok = db_ok or near_ma
    r["struct_ok"] = struct_ok
    parts = []
    if db_ok:
        parts.append("分时双底抬高(第二脚%.2f>第一脚%.2f)" % (db_detail["p2"], db_detail["p1"]))
    if near_ma:
        parts.append("缩量回踩不破MA5(%.2f)" % ma5)
    r["struct_detail"] = " + ".join(parts) if parts else None

    # 质量分（前提=有差价）
    score = sum(1 for x in (r["above_vwap"], f_ok, struct_ok) if x)
    r["score"] = score
    if not r["has_gap"]:
        r["level"] = "no_gap"
        r["action"] = (f"现价 {price:g} 较卖价 {sold:g} {r['chg_vs_sold_pct']:+.2f}%，"
                       f"未跌出 {gap_pct:g}% 差价 → 非倒T场景，不出回补提醒")
    elif score == 3:
        r["level"] = "strong"
        r["action"] = ("★★ 可评估倒T接回：差价达标 + 站VWAP + 主力续流入 + 结构企稳"
                       "（仍须过四闸+R口径+T+1，只提醒不下单）")
    elif score == 2:
        r["level"] = "watch"
        r["action"] = "★ 关注：差价达标 + 2/3 信号，等第三信号齐再评估"
    else:
        r["level"] = "silent"
        r["action"] = f"差价达标但仅 {score}/3 信号，静默（勿接刀）"
    return r


def scan_all(cfg, asof=None, codes=None):
    items = cfg.get("pool", [])
    if codes:
        want = set(codes)
        items = [it for it in items if it["code"] in want]
    return [scan_one(it, asof=asof)
            for it in items if it.get("status") == "watching"]


def render(rows, asof=None):
    day = asof or latest_trade_day()
    L = [f"【卖出票·倒T回补观察】基准日 {day} ｜ 跟踪 {len(rows)} 只（盘中定点扫）"]
    L.append("  " + "─" * 64)
    groups = [
        ("strong", "★★ 可评估倒T接回（前提+3信号齐，仍走四闸/R/T+1）"),
        ("watch", "★ 关注（差价达标 + 2/3 信号）"),
        ("silent", "○ 静默（差价达标但信号不足，勿接刀）"),
        ("no_gap", "· 无差价/已站上卖出价（非倒T场景，不追）"),
        ("stale", "⚠ 取数失败/陈旧（fail-closed，本次不判）"),
    ]
    for key, title in groups:
        grp = [r for r in rows if (r["stale"] and key == "stale") or
               (not r["stale"] and r["level"] == key)]
        if not grp:
            continue
        L.append("  " + title)
        for r in grp:
            if r["stale"]:
                L.append(f"    {r['code']} {r['name']:<8} {r['action']}")
                continue
            p = f"现{r['price']:g}" if r["price"] is not None else "现?"
            chg = "" if r["chg_vs_sold_pct"] is None else f" {r['chg_vs_sold_pct']:+.2f}%"
            sig = "/".join([
                "VWAP✓" if r["above_vwap"] else "VWAP✗",
                "主力✓" if r["flow_ok"] else "主力✗",
                "结构✓" if r["struct_ok"] else "结构✗",
            ])
            L.append(f"    {r['code']} {r['name']:<8} 卖{r['sold_price']:g} {p}{chg} "
                     f"[{r['score']}/3 {sig}]")
            L.append(f"       {r['action']}")
    L.append("  " + "─" * 64)
    L.append("  口径：前提=现价≤卖价×(1-gap)；质量=站VWAP+主力续流入+结构(双底抬高/回踩不破MA5)。")
    L.append("        只提醒不下单；逻辑弱票(如消息驱动反弹)即使信号齐也只最小仓。")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="卖出票·倒T回补观察扫描（盘中定点）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--asof", help="基准日 YYYY-MM-DD（回放/测试）")
    ap.add_argument("--code", action="append", help="只看某代码（可多次）")
    a = ap.parse_args()
    cfg = load_pool()
    rows = scan_all(cfg, asof=a.asof, codes=a.code)
    if a.json:
        print(json.dumps({"asof": a.asof or latest_trade_day(), "rows": rows},
                         ensure_ascii=False, indent=2))
        return
    print(render(rows, asof=a.asof))


if __name__ == "__main__":
    main()
