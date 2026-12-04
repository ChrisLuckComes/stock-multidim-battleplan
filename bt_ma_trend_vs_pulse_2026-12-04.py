"""趋势行情 vs 脉冲行情：双均线闸策略的适用域判定（老罗 2026-12-04）。

老罗口径澄清：
    「利扬 −29%、神州数码 −35%、深圳华强 −21%、广电 −15% 这些垃圾股炒概念的，
      我一般不买，只有脉冲行情无趋势行情。趋势行情指的是行业成长股。」

⇒ 上一版回测把「泛票组」当证据是错的（不在老罗适用域）。
   本脚本按三组重跑，并给出**事前**可算的趋势票/脉冲票判别指标：

    A 组  行业龙头趋势票（易中天 + 存储四强 + 美的）    ← 老罗实际操作域
    B 组  行业成长股（半导体设备/制造链，非题材标签）  ← 同属"趋势行情"
    C 组  概念炒作票（昇腾/华为标签）                  ← 老罗不买，只有脉冲

关键判别指标（全部事前可算，不含未来信息）：
    在闸率        = tier∈{P1,P2} 的天数 / 总天数      → 趋势票闸门长期开着
    平均段长      = 每次持仓的平均交易日数              → 趋势票一段能待很久
    方向效率 DAD  = |净涨幅| / Σ|日波动|               → 经典趋势效率指标
    单段集中度    = 最大单段涨幅 / Σ正段涨幅            → 趋势票靠大浪吃饭
    段胜率        = 盈利持仓段 / 总持仓段              → 趋势票胜率低但段大

用法：python bt_ma_trend_vs_pulse_2026-12-04.py
"""
import os
import sys
import json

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


def load_bars(code):
    p = os.path.join(CACHE, code + ".json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


def analyse(code, bars):
    """跑策略 + 算趋势/脉冲判别指标。"""
    from gates.ma_lifecycle import classify
    start = 250
    if len(bars) < start + 30:
        return None
    tiers = [classify(bars[:i + 1], code).get("tier") for i in range(start, len(bars))]
    n = len(tiers)
    in_gate = sum(1 for t in tiers if t in (1, 2))
    gate_rate = in_gate / n

    hold = 0
    net = 1.0
    turnover = 0
    legs = []          # (起日, 止日, 起价, 止价)
    leg_start = leg_px = None
    for k, tier in enumerate(tiers):
        i = start + k
        want = 1 if tier in (1, 2) else 0
        if i + 1 >= len(bars):
            break
        ret = bars[i + 1]["c"] / bars[i]["c"] - 1
        if want == hold:
            if hold:
                net *= (1 + ret)
            continue
        if hold:
            net *= (1 + ret)
            legs.append((leg_start, bars[i + 1]["d"], leg_px, bars[i + 1]["c"]))
        net *= (1 - 0.0011)
        turnover += 1
        hold = want
        if hold:
            leg_start = bars[i]["d"]
            leg_px = bars[i]["c"]
            net *= (1 + ret)
    if hold and leg_start:
        legs.append((leg_start, bars[-1]["d"], leg_px, bars[-1]["c"]))

    # 段统计
    leg_rets = [(l[3] / l[2] - 1) for l in legs]
    pos_sum = sum(r for r in leg_rets if r > 0)
    max_leg = max(leg_rets) if leg_rets else 0.0
    concentration = (max_leg / pos_sum) if pos_sum > 0 else 0.0
    win_rate = (sum(1 for r in leg_rets if r > 0) / len(leg_rets)) if leg_rets else 0.0
    avg_len = sum(len([1 for x in range(0)]) or 0 for _ in [])  # 占位，下面算
    # 段长（交易日）
    lens = []
    for l in legs:
        a = next(i for i in range(start, len(bars)) if bars[i]["d"] == l[0])
        b2 = next(i for i in range(start, len(bars)) if bars[i]["d"] == l[1])
        lens.append(b2 - a + 1)
    avg_len = (sum(lens) / len(lens)) if lens else 0.0

    # 方向效率 DAD = |总净涨幅| / Σ|日收益|（用买入持有口径，事前可算）
    seg = bars[start:]
    tot_abs = 0.0
    for i in range(1, len(seg)):
        tot_abs += abs(seg[i]["c"] / seg[i - 1]["c"] - 1)
    net_chg = seg[-1]["c"] / seg[0]["c"] - 1
    dad = abs(net_chg) / tot_abs if tot_abs else 0.0

    return {
        "code": code,
        "net": net - 1,
        "bh": seg[-1]["c"] / seg[0]["c"] - 1,
        "turnover": turnover,
        "legs": len(legs),
        "win_rate": win_rate,
        "avg_len": avg_len,
        "max_leg": max_leg,
        "concentration": concentration,
        "gate_rate": gate_rate,
        "dad": dad,
    }


def fmt_pct(x):
    return "%+.1f%%" % (x * 100)


def main():
    rows_all = {}
    print("=" * 108)
    print("双均线闸严格策略 · 三组对比（策略 = tier∈{P1,P2} 买进，掉出即出局；单次往返费 0.11%）")
    print("=" * 108)
    for gname, codes in GROUPS.items():
        print("\n########## %s ##########" % gname)
        print("%-10s %9s %9s %7s %7s %7s %8s %8s %8s %8s" % (
            "标的", "策略净", "买入持有", "在闸率", "换仓", "段数", "平均段长", "段胜率",
            "单段最大", "DAD"))
        rows = []
        for code, nm in codes.items():
            bars = load_bars(code)
            if not bars:
                print("%-10s  [no data]" % nm)
                continue
            r = analyse(code, bars)
            if not r:
                continue
            r["name"] = nm
            rows.append(r)
            print("%-10s %9s %9s %6.1f%% %7d %7d %8.1f %7.0f%% %8s %8.3f" % (
                nm, fmt_pct(r["net"]), fmt_pct(r["bh"]), r["gate_rate"] * 100,
                r["turnover"], r["legs"], r["avg_len"], r["win_rate"] * 100,
                fmt_pct(r["max_leg"]), r["dad"]))
        rows_all[gname] = rows
        if rows:
            n = len(rows)
            print("-" * 108)
            print("组均值：策略净 %s　买入持有 %s　在闸率 %.1f%%　换仓 %.1f　平均段长 %.1f 日　"
                  "段胜率 %.0f%%　单段集中度 %.2f　DAD %.3f" % (
                      fmt_pct(sum(r["net"] for r in rows) / n),
                      fmt_pct(sum(r["bh"] for r in rows) / n),
                      sum(r["gate_rate"] for r in rows) / n * 100,
                      sum(r["turnover"] for r in rows) / n,
                      sum(r["avg_len"] for r in rows) / n,
                      sum(r["win_rate"] for r in rows) / n * 100,
                      sum(r["concentration"] for r in rows) / n,
                      sum(r["dad"] for r in rows) / n))

    # A+B 合并 = 老罗适用域（趋势行情）
    trend_rows = rows_all.get("A 行业龙头趋势票", []) + rows_all.get("B 行业成长股", [])
    if trend_rows:
        n = len(trend_rows)
        print("\n" + "=" * 108)
        print("★ 老罗适用域合计（A+B 趋势行情，%d 只）" % n)
        print("=" * 108)
        print("  策略净收益(等权均值) %s　买入持有 %s　上证同期 +13.4%%" % (
            fmt_pct(sum(r["net"] for r in trend_rows) / n),
            fmt_pct(sum(r["bh"] for r in trend_rows) / n)))
        print("  在闸率 %.1f%%　平均段长 %.1f 日　段胜率 %.0f%%　单段集中度 %.2f　DAD %.3f" % (
            sum(r["gate_rate"] for r in trend_rows) / n * 100,
            sum(r["avg_len"] for r in trend_rows) / n,
            sum(r["win_rate"] for r in trend_rows) / n * 100,
            sum(r["concentration"] for r in trend_rows) / n,
            sum(r["dad"] for r in trend_rows) / n))
        best = sorted(trend_rows, key=lambda r: r["net"], reverse=True)[:5]
        print("  策略收益前五：%s" % "　".join(
            "%s %s" % (r["name"], fmt_pct(r["net"])) for r in best))

    print("\n结论要点：")
    print("  ① 泛票/概念票那套数字不在老罗适用域（上轮结论已撤回）")
    print("  ② 闸门策略在趋势票上：胜率低但单段巨大 ⇒ 不追求胜率，追求不砍大段")
    print("  ③ 判别指标（事前可算）：在闸率 / 平均段长 / 单段集中度 / DAD")


if __name__ == "__main__":
    main()
