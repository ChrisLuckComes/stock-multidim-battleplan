"""闸门出场口径三版本对比（老罗 2026-12-04 拍板方向）。

老罗两条修正：
    ① 「减少换仓是对的，P2 是正常回调不能确认趋势破坏」
    ② 「现在熊市以保住本金为主，不可以这样去博趋势；牛市我这点亏损根本不会动的」

落地成三个可回测版本：

    V0 基准（现行口径）
        入场 = tier ∈ {P1,P2}（日线+周线都在短均线上方）
        出场 = tier 掉出 {P1,P2} 立即清仓（不管掉出原因）

    V1 改良出场（对应①「减少换仓」）
        入场 = tier ∈ {P1,P2}
        出场 = **跌破双均线才清仓**：日线收盘 < MA50 **或** 周线收盘 < MA10
               ⇒ 「顶部形态」(P3-top，价格仍在均线上方) 与 P2 回调都不算破坏
               ⇒ P1↔P2 切换不动（现行口径本来也不动，V1 主要砍 P3-top 的假出局）

    V2 = V1 + regime 闸（对应②「熊市不博趋势，以保住本金为主」）
        熊市（以上证指数判定）期间**不开新仓、且清掉已有持仓**
        牛市/震荡沿用 V1

    V3 牛市最终底线（老罗 2026-12-04 17:26 补充：「一般牛市就是 MA20 跌破走人，
      这是最后底线」）+ V4 = V3 + 熊市闸
        入场 = tier ∈ {P1,P2}（双均线闸仍是必要条件）
        出场 = **跌破 MA20 即走人**，不看 tier 掉出、不等 MA50
        ⇒ P2 回调、P3-top 假信号都不再触发退出，只有一条 MA20 底线
        MA20 静态口径（不含当日半根 bar），与老罗 12-04 长川口径一致

    V4 分层出场（老罗 2026-12-04 17:32 定：「熊市 MA5 就出场」）
        入场 = tier ∈ {P1,P2}（各 regime 都可开仓）
        出场 = 牛市 跌破 MA20 走人 / 熊市 跌破 MA5 走人（保本金，不扛）
               震荡 跌破双均线（日线 MA50 或 周线 MA10）走人
    V5 = V4 + 熊市只平不开（老罗「熊市不博趋势」的严格版）

收益口径：t 日收盘判信号 → t+1 日收盘计收益；单次往返费 0.11%；前复权。
"""
import os
import sys
import json

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CACHE = os.path.join(ROOT, ".workbuddy", "scratch", "hist_qfq")
FEE = 0.0011
VERS = ("V0", "V1", "V2", "V3", "V4", "V5")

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


def load_index():
    p = os.path.join(ROOT, ".workbuddy", "scratch", "hist", "idx_sh_000001.json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


def regime_map(idx):
    out = {}
    for i in range(210, len(idx)):
        px = idx[i]["c"]
        ma50 = sum(x["c"] for x in idx[i - 49:i + 1]) / 50
        ma200 = sum(x["c"] for x in idx[i - 199:i + 1]) / 200
        slope = (ma50 - sum(x["c"] for x in idx[i - 69:i - 19]) / 50) / 50 * 100
        lo250 = min(x["l"] for x in idx[max(0, i - 249):i + 1])
        if px > ma50 and ma50 > ma200 and slope > 0 and px / lo250 > 1.25:
            out[idx[i]["d"]] = "牛市"
        elif px < ma50 and ma50 < ma200 and slope < 0:
            out[idx[i]["d"]] = "熊市"
        else:
            out[idx[i]["d"]] = "震荡"
    return out


def build_signals(bars, code):
    """返回逐日 (tier, day_above, week_above, day_stage, week_stage)。"""
    from gates.ma_lifecycle import classify
    start = 250
    sig = []
    for i in range(start, len(bars)):
        r = classify(bars[:i + 1], code)
        d = r.get("day", {})
        w = r.get("week", {})
        sig.append({
            "i": i,
            "d": bars[i]["d"],
            "tier": r.get("tier"),
            "day_above": bool(d.get("above_short")),
            "week_above": bool(w.get("above_short")),
            "day_stage": d.get("stage"),
            "week_stage": w.get("stage"),
        })
    return start, sig


def run_version(bars, code, version, rg_map=None):
    """返回该版本的策略结果。"""
    start, sig = build_signals(bars, code)
    hold = 0
    net = 1.0
    turnover = 0
    legs = []
    leg_start = leg_px = None
    nav = []
    for s in sig:
        i = s["i"]
        if i + 1 >= len(bars):
            break
        ret = bars[i + 1]["c"] / bars[i]["c"] - 1
        rg = rg_map.get(s["d"]) if rg_map else None

        if version == "V0":
            want = 1 if s["tier"] in (1, 2) else 0
        elif version == "V1":
            # 入场仍要 tier∈{P1,P2}；出场只认跌破双均线
            if hold:
                want = 1 if (s["day_above"] and s["week_above"]) else 0
            else:
                want = 1 if s["tier"] in (1, 2) else 0
        elif version == "V2":
            if rg == "熊市":
                want = 0                      # 熊市清仓且不开新仓
            else:
                if hold:
                    want = 1 if (s["day_above"] and s["week_above"]) else 0
                else:
                    want = 1 if s["tier"] in (1, 2) else 0
        elif version in ("V3", "V4", "V5"):
            # 静态口径 MA：不含当日半根 bar（老罗 12-04 长川口径）
            ma20_s = sum(x["c"] for x in bars[i - 20:i]) / 20 if i >= 20 else None
            ma5_s = sum(x["c"] for x in bars[i - 5:i]) / 5 if i >= 5 else None
            brk20 = ma20_s is not None and bars[i]["c"] < ma20_s
            brk5 = ma5_s is not None and bars[i]["c"] < ma5_s
            if version == "V3":
                if hold:
                    want = 0 if brk20 else 1
                else:
                    want = 1 if s["tier"] in (1, 2) else 0
            elif version in ("V4", "V5"):
                if version == "V5" and rg == "熊市":
                    want = 0                      # 熊市只平不开
                elif hold:
                    if rg == "牛市":
                        want = 0 if brk20 else 1   # 牛市：MA20 底线，能扛回撤
                    elif rg == "熊市":
                        want = 0 if brk5 else 1    # 熊市：MA5 就走，保本金
                    else:
                        # 震荡：跌破双均线
                        want = 1 if (s["day_above"] and s["week_above"]) else 0
                else:
                    want = 1 if s["tier"] in (1, 2) else 0
        else:
            raise ValueError(version)

        if want == hold:
            if hold:
                net *= (1 + ret)
            nav.append(net)
            continue
        if hold:
            net *= (1 + ret)
            legs.append((leg_start, bars[i + 1]["d"], leg_px, bars[i + 1]["c"]))
        net *= (1 - FEE)
        turnover += 1
        hold = want
        if hold:
            leg_start = bars[i]["d"]
            leg_px = bars[i]["c"]
            net *= (1 + ret)
        nav.append(net)
    if hold and leg_start:
        legs.append((leg_start, bars[-1]["d"], leg_px, bars[-1]["c"]))

    peak = nav[0] if nav else 1.0
    mdd = 0.0
    for v in nav:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    bh = bars[-1]["c"] / bars[start]["c"] - 1
    return {
        "net": net - 1,
        "bh": bh,
        "turnover": turnover,
        "legs": len(legs),
        "mdd": mdd,
    }


def fmt(x):
    return "%+.1f%%" % (x * 100)


def main():
    idx = load_index()
    rg_map = regime_map(idx) if idx else None
    print("=" * 100)
    print("闸门出场口径三版本对比 · 前复权 · 单次往返费 0.11%")
    print("  V0 基准：tier∈{P1,P2} 持有，掉出即清")
    print("  V1 改良：入场同 V0，出场只认跌破双均线（日线<MA50 或 周线<MA10）")
    print("  V2 = V1 + 熊市 regime 清仓且不开新仓")
    print("=" * 100)

    summary = {}
    for gname, codes in GROUPS.items():
        print("\n########## %s ##########" % gname)
        print("%-10s | %-17s | %-17s | %-17s | %-17s" % (
            "标的", "V0 基准", "V1 改出场", "V2 +熊市闸", "V3 MA20底线"))
        print("%-10s | %7s %5s %5s | %7s %5s %5s | %7s %5s %5s | %7s %5s %5s" % (
            "", "净收益", "换仓", "回撤", "净收益", "换仓", "回撤", "净收益", "换仓", "回撤",
            "净收益", "换仓", "回撤"))
        acc = {v: [] for v in VERS}
        for code, nm in codes.items():
            bars = load_bars(code)
            if not bars:
                continue
            cells = []
            for ver in VERS:
                r = run_version(bars, code, ver, rg_map)
                acc[ver].append(r)
                cells.append("%7s %5d %5s" % (fmt(r["net"]), r["turnover"], fmt(r["mdd"])))
            print("%-10s | %s | %s | %s | %s" % (nm, cells[0], cells[1], cells[2], cells[3]))
        print("-" * 100)
        line = "组均值      |"
        for ver in VERS:
            rs = acc[ver]
            if not rs:
                continue
            n = len(rs)
            line += " %6s %5.1f %5s |" % (
                fmt(sum(r["net"] for r in rs) / n),
                sum(r["turnover"] for r in rs) / n,
                fmt(sum(r["mdd"] for r in rs) / n))
        print(line)
        summary[gname] = acc

    # 老罗适用域合计
    tr = {v: (summary.get("A 行业龙头趋势票", {}).get(v, []) +
              summary.get("B 行业成长股", {}).get(v, []))
          for v in VERS}
    if tr["V0"]:
        print("\n" + "=" * 100)
        print("★ 老罗适用域合计（A+B，%d 只）" % len(tr["V0"]))
        print("=" * 100)
        for ver in VERS:
            rs = tr[ver]
            n = len(rs)
            print("  %s：净收益 %s　买入持有 %s　平均换仓 %.1f　平均回撤 %s　段数 %.1f" % (
                ver, fmt(sum(r["net"] for r in rs) / n), fmt(sum(r["bh"] for r in rs) / n),
                sum(r["turnover"] for r in rs) / n, fmt(sum(r["mdd"] for r in rs) / n),
                sum(r["legs"] for r in rs) / n))

    # 熊市期间：V1 vs V2 的差 = 「熊市不博趋势」这条规则的收益
    if rg_map:
        print("\n----- 熊市段（2026-08 起）单独看 -----")
        for gname in ("A 行业龙头趋势票", "B 行业成长股"):
            acc = summary.get(gname)
            if not acc:
                continue
            for ver in ("V0", "V1", "V2", "V3"):
                rs = acc[ver]
                n = len(rs)
                print("  %-14s %s：净收益 %s　平均回撤 %s" % (
                    gname[:12], ver, fmt(sum(r["net"] for r in rs) / n), fmt(sum(r["mdd"] for r in rs) / n)))

    print("\n结论要点：")
    print("  V1−V0 = 「P3-top 不算破坏」带来的改善（换仓次数与回撤）")
    print("  V2−V1 = 熊市空仓的贡献 ⇒ 老罗「熊市不博趋势」的量化")


if __name__ == "__main__":
    main()
