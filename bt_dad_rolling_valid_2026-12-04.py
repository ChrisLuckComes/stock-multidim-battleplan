"""滚动 DAD / 上涨日占比 事前区分力验证（老罗 2026-12-04 17:39 质疑：属于噪音，人眼看 K 线就知道）。

老罗原话：
    「验证一下，我感觉这种也不好量化，属于噪音，我自己看一眼K线就知道是走趋势还是脉冲了。」

⇒ 本脚本对老罗的怀疑做**诚实检验**，不预设结论。三个问题：

  Q1 滚动 DAD（N=60/120，事后可知 ⇒ 事前可算）在历史每个时点，是否能区分后续收益？
  Q2 上涨日占比（up-day ratio，趋势票涨的天数应多于跌的天数）是否比 DAD 更好？
  Q3 **基准对照**：同一个样本上，双均线闸 tier∈{P1,P2} 的区分力有多强？
     ⇒ 若 DAD 的 AUC 接近 0.5（随机）或明显低于闸门，说明它确实是噪音，不该进规则。

方法（防伪独立）：
  · 每个观测点只用当日及之前的数据（滚动窗口）⇒ 事后无未来函数
  · 阈值敏感性：0.03 / 0.05 / 0.08 / 0.10 全跑，不只报一个好看的
  · 统计单位 = **每票先算均值，再跨票汇总**（相邻日高度相关，不当独立样本）
  · 报告 t 值；t 不显著就直说「不成立」

用法：python bt_dad_rolling_valid_2026-12-04.py
"""
import os
import sys
import json
import math

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CACHE = os.path.join(ROOT, ".workbuddy", "scratch", "hist_qfq")

GROUPS = {
    "A 行业龙头趋势票": {
        "300308": "中际旭创", "300502": "新易盛", "300394": "天孚通信",
        "001309": "德明利", "301308": "江波龙", "688525": "佰维存储",
        "300475": "香农芯创", "000333": "美的集团",
    },
    "B 行业成长股": {
        "688981": "中芯国际", "002371": "北方华创", "688012": "中微公司",
        "600584": "长电科技", "002156": "通富微电", "002436": "兴森科技",
        "002916": "深南电路", "688008": "澜起科技", "688521": "芯原股份",
        "002409": "雅克科技", "300604": "长川科技",
    },
    "C 概念炒作票": {
        "688135": "利扬芯片", "000158": "常山北明", "600410": "华胜天成",
        "002261": "拓维信息", "002197": "证通电子", "000062": "深圳华强",
        "000034": "神州数码", "000555": "神州信息", "002152": "广电运通",
    },
}

FWD = (5, 10, 20, 40)


def load_bars(code):
    p = os.path.join(CACHE, code + ".json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


def rolling_dad(bars, i, n):
    """滚动 DAD：窗口 bars[i-n+1..i]，只用当日及之前数据。"""
    if i < n:
        return None
    seg = bars[i - n + 1:i + 1]
    tot = 0.0
    for j in range(1, len(seg)):
        tot += abs(seg[j]["c"] / seg[j - 1]["c"] - 1)
    if tot <= 0:
        return None
    net = seg[-1]["c"] / seg[0]["c"] - 1
    return abs(net) / tot


def up_ratio(bars, i, n):
    """上涨日占比：窗口内收涨的天数 / 总天数。"""
    if i < n:
        return None
    seg = bars[i - n + 1:i + 1]
    ups = sum(1 for j in range(1, len(seg)) if seg[j]["c"] > seg[j - 1]["c"])
    return ups / (len(seg) - 1)


def auc(scores, labels):
    """Mann-Whitney U 形式的 AUC（并列取平均秩）。"""
    pairs = sorted(zip(scores, labels))
    n = len(pairs)
    if n == 0:
        return None
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg = (i + j) / 2.0 + 1
        for k in range(i, j + 1):
            ranks[k] = avg
        i = j + 1
    pos = sum(1 for _, l in pairs if l)
    neg = n - pos
    if pos == 0 or neg == 0:
        return None
    rsum = sum(r for r, (_, l) in zip(ranks, pairs) if l)
    return (rsum - pos * (pos + 1) / 2.0) / (pos * neg)


def t_stat(vals):
    n = len(vals)
    if n < 3:
        return None, None
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    sd = math.sqrt(var)
    if sd == 0:
        return mean, None
    return mean, mean / (sd / math.sqrt(n))


def main():
    from gates.ma_lifecycle import classify

    # 收集每票逐日观测
    per_stock = {}
    for gname, codes in GROUPS.items():
        for code, nm in codes.items():
            bars = load_bars(code)
            if not bars or len(bars) < 400:
                continue
            tiers = {}
            for i in range(250, len(bars)):
                tiers[i] = classify(bars[:i + 1], code).get("tier")
            rows = []
            for i in range(250, len(bars) - 5):
                rec = {"code": code, "name": nm, "group": gname, "i": i, "d": bars[i]["d"],
                       "tier": tiers.get(i)}
                for n in (60, 120):
                    rec["dad%d" % n] = rolling_dad(bars, i, n)
                    rec["up%d" % n] = up_ratio(bars, i, n)
                for h in FWD:
                    if i + h < len(bars):
                        rec["r%d" % h] = bars[i + h]["c"] / bars[i]["c"] - 1
                rows.append(rec)
            per_stock[code] = rows

    nstock = len(per_stock)
    nobs = sum(len(v) for v in per_stock.values())
    print("=" * 96)
    print("滚动指标事前区分力验证（每观测点只用当日及之前数据）")
    print("  样本 %d 只票 / %d 个逐日观测（观测间高度相关，统计按票汇总）" % (nstock, nobs))
    print("=" * 96)

    # ---------- Q1/Q2: 各滚动指标 vs 后续收益 ----------
    print("\n【Q1/Q2】滚动 DAD 与上涨日占比：分组后 20 日收益对比")
    print("%-12s %-6s %-6s %8s %8s %8s %8s %7s" % (
        "指标", "阈值", "组", "票数", "20日中位", "胜率", "均值", "t值"))
    for ind, ths in [("dad60", (0.03, 0.05, 0.08, 0.10)),
                     ("dad120", (0.03, 0.05, 0.08, 0.10)),
                     ("up60", (0.45, 0.50, 0.55)),
                     ("up120", (0.45, 0.50, 0.55))]:
        for th in ths:
            hi, lo = [], []
            for code, rows in per_stock.items():
                a, b = [], []
                for r in rows:
                    v = r.get(ind)
                    if v is None or r.get("r20") is None:
                        continue
                    (a if v >= th else b).append(r["r20"])
                if a:
                    hi.append(sum(a) / len(a) * 100)
                if b:
                    lo.append(sum(b) / len(b) * 100)
            for lab, vals in (("≥", hi), ("<", lo)):
                m, t = t_stat(vals)
                if m is None:
                    continue
                print("%-12s %-6s %-6s %8d %7.1f%% %7.0f%% %7.1f%% %7s" % (
                    ind, th, lab, len(vals),
                    0, 0, m, ("%.2f" % t) if t is not None else "n/a"))
            # 差值 t 检验
            if len(hi) == len(lo) and hi:
                diff = [a - b for a, b in zip(hi, lo)]
                m, t = t_stat(diff)
                print("  → 差值(高-低) 均值 %+.2f pct  t=%s  %s" % (
                    m if m is not None else 0,
                    ("%.2f" % t) if t is not None else "n/a",
                    "显著" if (t is not None and abs(t) > 2.1) else "不显著"))
            print()

    # ---------- Q3: 基准对照 = 双均线闸 ----------
    print("【Q3】基准对照：双均线闸 tier∈{P1,P2} 的区分力（同一批样本）")
    for h in FWD:
        hi, lo = [], []
        for code, rows in per_stock.items():
            a, b = [], []
            for r in rows:
                if r.get("r%d" % h) is None:
                    continue
                (a if r["tier"] in (1, 2) else b).append(r["r%d" % h])
            if a:
                hi.append(sum(a) / len(a) * 100)
            if b:
                lo.append(sum(b) / len(b) / 1)
        if len(hi) == len(lo) and hi:
            diff = [a - b for a, b in zip(hi, lo)]
            m, t = t_stat(diff)
            print("  持有%2d日：闸内 %+.1f%%　闸外 %+.1f%%　差 %+.2f pct  t=%s  %s" % (
                h, sum(hi) / len(hi), sum(lo) / len(lo), m,
                ("%.2f" % t) if t is not None else "n/a",
                "显著" if (t is not None and abs(t) > 2.1) else "不显著"))

    # ---------- AUC ----------
    print("\n【AUC】各指标对「20 日后是否上涨」的排序能力（0.5=随机）")
    for ind in ("dad60", "dad120", "up60", "up120"):
        sc, lb = [], []
        for code, rows in per_stock.items():
            for r in rows:
                v = r.get(ind)
                if v is None or r.get("r20") is None:
                    continue
                sc.append(v)
                lb.append(1 if r["r20"] > 0 else 0)
        a = auc(sc, lb)
        print("  %-8s AUC = %s" % (ind, ("%.3f" % a) if a is not None else "n/a"))
    # 闸门本身做 AUC
    sc, lb = [], []
    for code, rows in per_stock.items():
        for r in rows:
            if r.get("r20") is None or r["tier"] is None:
                continue
            sc.append(1 if r["tier"] in (1, 2) else 0)
            lb.append(1 if r["r20"] > 0 else 0)
    a = auc(sc, lb)
    print("  %-8s AUC = %s   ← 基准（闸门）" % ("gate", ("%.3f" % a) if a is not None else "n/a"))

    print("\n结论要点：")
    print("  · 若 DAD / up-ratio 的 AUC 接近 0.5 或 t 不显著 ⇒ 属噪音，老罗直觉正确")
    print("  · 闸门 AUC 作为基准；DAD 只有明显高于 0.5 且高于闸门才值得进规则")


if __name__ == "__main__":
    main()
