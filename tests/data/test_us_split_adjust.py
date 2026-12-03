# -*- coding: utf-8 -*-
"""美股拆股前复权的回归钉（2026-12-04 老罗要求「修正拆股」）。

背景（实测 SOXX）：四个源（nasdaq/yahoo/stooq/sina）返回的都是**未复权原始价**，
SOXX 在 2024-03-07 与 2026-11-05 各做过一次 3:1 拆股，未复权时：
    MA50 显示 381.50（真值 162.66，错 2.3 倍）
    20 日涨跌显示 −69.64%（真值 −8.93%）
    距 250 日高显示 −78.48%（真值 −35.44%）
⇒ 「涨超趋势 / 崩了」这类判断会被数据直接骗反。故在 fetch_us 出源前统一前复权。

钉死五条：
  1. **两次真实拆股（SOXX 2024-03-07、2026-11-05，均 3:1）必须被检出**，不许多检也不许漏检。
  2. **前复权不改最新价**；拆股日之前的 OHLC 按累计比例缩小、成交量按比例放大。
  3. **复权后跨拆股日不得再有断层**（日涨跌幅回到正常量级）。
  4. **真实单日暴跌不许误判成拆股**（−30% 与「−67% 但 20 日内反弹回去」两例）。
  5. **无拆股时原样返回同一对象**（不拷贝、不扰动量纲）。

跑法：`python tests/data/test_us_split_adjust.py`（自带 main，无需 pytest）。
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
import fetch_market as FM

FAIL = []


def eq(got, want, msg):
    if got != want:
        FAIL.append(f"{msg}：得到 {got!r}，期望 {want!r}")
        print(f"  FAIL {msg} → {got!r} != {want!r}")
    else:
        print(f"  ok   {msg} → {got!r}")


def close_to(got, want, tol, msg):
    if got is None or abs(got - want) > tol:
        FAIL.append(f"{msg}：得到 {got!r}，期望 {want!r}±{tol}")
        print(f"  FAIL {msg} → {got!r} 偏离 {want!r} 超过 {tol}")
    else:
        print(f"  ok   {msg} → {got!r}（目标 {want!r}±{tol}）")


# ── 真实原始数据（sina 源未复权，直接取自线上）──
RAW_2024 = [
    {"d": "2024-03-05", "o": 678.22, "h": 682.93, "l": 665.68, "c": 673.06, "v": 2419978.0},
    {"d": "2024-03-06", "o": 687.08, "h": 696.85, "l": 681.94, "c": 689.60, "v": 1843873.0},
    {"d": "2024-03-07", "o": 232.79, "h": 238.71, "l": 232.65, "c": 237.75, "v": 4799524.0},
    {"d": "2024-03-08", "o": 238.55, "h": 240.01, "l": 227.97, "c": 228.13, "v": 10483033.0},
    {"d": "2024-03-11", "o": 225.50, "h": 226.79, "l": 222.52, "c": 225.10, "v": 4499763.0},
]
RAW_2026 = [
    {"d": "2026-11-03", "o": 466.01, "h": 472.63, "l": 461.83, "c": 465.00, "v": 13294744.0},
    {"d": "2026-11-04", "o": 458.28, "h": 469.22, "l": 441.68, "c": 450.41, "v": 17564368.0},
    {"d": "2026-11-05", "o": 143.08, "h": 143.73, "l": 130.75, "c": 131.90, "v": 67658480.0},
    {"d": "2026-11-06", "o": 139.56, "h": 140.21, "l": 133.80, "c": 136.53, "v": 59291082.0},
    {"d": "2026-11-09", "o": 138.59, "h": 148.00, "l": 137.97, "c": 146.76, "v": 40107157.0},
]


def synth_two_splits():
    """合成：涨价段 → 3:1 拆股 → 续涨段，用于验证「复权后无断层」。"""
    bars = []
    px = 100.0
    # 拆股前 20 根：100 → 150 稳步上行
    for i in range(20):
        d = f"2026-10-{i + 1:02d}"
        o = px
        c = px * 1.022
        bars.append({"d": d, "o": o, "h": c * 1.005, "l": o * 0.995, "c": c,
                     "v": 1_000_000.0})
        px = c
    pre_last = bars[-1]["c"]              # ≈150
    # 拆股当天：开盘按 3:1 下调
    post = pre_last / 3.0
    for i in range(10):
        d = f"2026-11-{i + 1:02d}"
        o = post
        c = post * 1.02
        bars.append({"d": d, "o": o, "h": c * 1.005, "l": o * 0.995, "c": c,
                     "v": 3_000_000.0})
        post = c
    return bars


def main():
    print("[1] 真实拆股检测（SOXX 两次 3:1）")
    s1 = FM.detect_us_splits(RAW_2024)
    eq(len(s1), 1, "2024-03 段检出 1 个拆股点")
    if s1:
        eq(s1[0][0], "2024-03-07", "拆股日")
        eq(s1[0][1], 3, "拆股比例 3:1")
    s2 = FM.detect_us_splits(RAW_2026)
    eq(len(s2), 1, "2026-11 段检出 1 个拆股点")
    if s2:
        eq(s2[0][0], "2026-11-05", "拆股日")
        eq(s2[0][1], 3, "拆股比例 3:1")

    print("\n[2] 前复权数值：最新价不动，历史价 ÷3，量 ×3")
    adj, sp = FM.adjust_us_splits(RAW_2026)
    eq(sp, [("2026-11-05", 3)], "splits 回传")
    eq(adj[-1]["c"], RAW_2026[-1]["c"], "最新价不变（146.76）")
    close_to(adj[1]["c"], 450.41 / 3, 0.01, "11-04 收盘 ÷3 → 150.14")
    close_to(adj[1]["o"], 458.28 / 3, 0.01, "11-04 开盘 ÷3")
    close_to(adj[1]["v"], 17564368.0 * 3, 1.0, "11-04 成交量 ×3")
    eq(adj[2]["c"], RAW_2026[2]["c"], "拆股当日及其后不复权（131.90）")

    print("\n[3] 复权后断面消失（核心目的）")
    raw_chg = (RAW_2026[2]["c"] / RAW_2026[1]["c"] - 1) * 100
    adj_chg = (adj[2]["c"] / adj[1]["c"] - 1) * 100
    close_to(raw_chg, -70.72, 0.5, "复权前拆股日「跌幅」−70.7%（假信号）")
    close_to(adj_chg, -12.15, 0.5, "复权后同日真实跌幅 −12.2%")
    if abs(adj_chg) < 20:
        print("  ok   复权后无 −50%+ 断层")
    else:
        FAIL.append(f"复权后仍有断层 {adj_chg:.1f}%")
        print(f"  FAIL 复权后仍有断层 {adj_chg:.1f}%")

    print("\n[4] 合成两段：复权后相邻日涨跌全在 ±25% 内")
    bars = synth_two_splits()
    adj2, sp2 = FM.adjust_us_splits(bars)
    eq(len(sp2), 1, "合成序列检出 1 个拆股点")
    worst = 0.0
    for i in range(1, len(adj2)):
        chg = abs(adj2[i]["c"] / adj2[i - 1]["c"] - 1) * 100
        worst = max(worst, chg)
    if worst < 25:
        print(f"  ok   复权后最大单日变动 {worst:.1f}%（<25%）")
    else:
        FAIL.append(f"复权后仍有大跳变 {worst:.1f}%")
        print(f"  FAIL 复权后仍有大跳变 {worst:.1f}%")
    eq(adj2[-1]["c"], bars[-1]["c"], "合成序列最新价不变")

    print("\n[5] 真实暴跌不得误判为拆股")
    crash30 = [
        {"d": "2026-11-02", "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0, "v": 1e6},
        {"d": "2026-11-03", "o": 70.0, "h": 72.0, "l": 69.0, "c": 71.0, "v": 5e6},
        {"d": "2026-11-04", "o": 71.0, "h": 73.0, "l": 70.0, "c": 72.0, "v": 3e6},
    ]
    eq(FM.detect_us_splits(crash30), [], "−30% 暴跌（前收/开=1.43）不判拆股")

    crash67_rebound = [
        {"d": "2026-11-02", "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0, "v": 1e6},
        {"d": "2026-11-03", "o": 33.3, "h": 34.0, "l": 32.0, "c": 33.5, "v": 5e6},
    ]
    # 20 日内反弹到 80 > 33.3*1.7=56.7 ⇒ 不是拆股，是砸盘回升
    px = 33.5
    for i in range(25):
        px = px * 1.04
        crash67_rebound.append({"d": f"2026-12-{i + 1:02d}", "o": px, "h": px * 1.01,
                                "l": px * 0.99, "c": px, "v": 2e6})
    eq(FM.detect_us_splits(crash67_rebound), [],
       "−67% 但 20 日内反弹（比值判据）不判拆股")

    print("\n[6] 无拆股：原样返回同一对象")
    plain = RAW_2026[3:]
    out, sp3 = FM.adjust_us_splits(plain)
    eq(sp3, [], "splits 为空")
    eq(out is plain, True, "返回同一 list 对象（不拷贝）")

    print("\n[7] fetch_us 端到端：出源即已复权")
    _orig = FM.fetch_us_sina
    FM.fetch_us_sina = lambda sym: {"ticker": sym, "market": "US", "bars":
                                    [dict(b) for b in RAW_2026],
                                    "source": "sina"}
    try:
        q = FM.fetch_us("SOXX")
    finally:
        FM.fetch_us_sina = _orig
    eq(q.get("split_adjusted"), True, "split_adjusted 标记")
    eq([(s["date"], s["ratio"]) for s in (q.get("splits") or [])],
       [("2026-11-05", 3)], "splits 写入 quote")
    close_to(q["bars"][1]["c"], 150.14, 0.01, "端到端：11-04 收盘已 ÷3")

    print("\n" + "=" * 60)
    if FAIL:
        print(f"{len(FAIL)} 项失败：")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
