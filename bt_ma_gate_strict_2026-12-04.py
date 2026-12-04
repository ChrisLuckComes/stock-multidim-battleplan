"""双均线闸严格策略回测（老罗 2026-12-04 口径）。

规则（老罗原话）：
    「符合闸门买进去，不符合就出局」
    ⇒ 持仓状态 = 双均线生命周期 tier ∈ {P1, P2}；掉出（P3/P4）即清仓。

要点：
1. 无未来函数：t 日收盘判定的 tier 决定 t+1 日的持仓，收益用 t+1 日收盘/ t 日收盘。
2. 前复权（adjustflag='1'）：不复权数据在除权日会出现假跳空，导致闸门误判掉闸。
3. 费用：单次往返 0.11%（佣金双边 0.03%×2 + 印花税 0.05% 卖出），可关。
4. 分组：龙头组（易中天+存储四强+美的）vs 泛票组（20 只链上票），并按大盘 regime 分层。

用法：
    python bt_ma_gate_strict_2026-12-04.py            # 跑全部
    python bt_ma_gate_strict_2026-12-04.py --fetch    # 只补数据
"""
import os
import sys
import json
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

CACHE = os.path.join(ROOT, ".workbuddy", "scratch", "hist_qfq")
START = "2023-01-01"

LEADERS = {
    "300308": "中际旭创",
    "300502": "新易盛",
    "300394": "天孚通信",
    "001309": "德明利",
    "301308": "江波龙",
    "688525": "佰维存储",
    "300475": "香农芯创",
    "000333": "美的集团",
}

BROAD = {
    "688135": "利扬芯片", "000158": "常山北明", "600410": "华胜天成",
    "002261": "拓维信息", "002197": "证通电子", "000062": "深圳华强",
    "000034": "神州数码", "000555": "神州信息", "002152": "广电运通",
    "600584": "长电科技", "688981": "中芯国际", "688008": "澜起科技",
    "300604": "长川科技", "002371": "北方华创", "688012": "中微公司",
    "002409": "雅克科技", "002916": "深南电路", "002436": "兴森科技",
    "688521": "芯原股份", "002156": "通富微电",
}

FEE_ROUNDTRIP = 0.0011   # 单次往返费用
MIN_BARS = 260           # 双均线+周线所需最小样本


# ---------------------------------------------------------------- 取数

def ensure_data(codes, start=START):
    """拉前复权日线并落盘缓存。"""
    import baostock as bs
    import src_baostock as sb
    os.makedirs(CACHE, exist_ok=True)
    need = []
    for c in codes:
        p = os.path.join(CACHE, c + ".json")
        if os.path.exists(p):
            try:
                if len(json.load(open(p, encoding="utf-8"))) >= MIN_BARS:
                    continue
            except Exception:
                pass
        need.append(c)
    if not need:
        return
    bs.login()
    t0 = time.time()
    for c in need:
        bars = sb.fetch_daily(c, start, adjustflag="1")
        if len(bars) >= MIN_BARS:
            json.dump(bars, open(os.path.join(CACHE, c + ".json"), "w", encoding="utf-8"))
        else:
            print("  [skip] %s 样本不足 %d" % (c, len(bars)))
    print("  取数完成 %d 只，耗时 %.1fs" % (len(need), time.time() - t0))


def load_bars(code):
    p = os.path.join(CACHE, code + ".json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


# ---------------------------------------------------------------- 闸门序列

def gate_tiers(bars, code):
    """逐日 tier 序列，返回 (tier 列表, 起始下标)。前 250 根样本不足，跳过。"""
    from gates.ma_lifecycle import classify
    start = 250
    tiers = [classify(bars[:i + 1], code).get("tier") for i in range(start, len(bars))]
    return tiers, start


# ---------------------------------------------------------------- 策略回测

def backtest(bars, code, fee=FEE_ROUNDTRIP):
    """严格闸门策略：tier∈{P1,P2} 持有，掉出即出局。

    返回 dict。收益用 (close[i+1]/close[i]-1)，tier 取 i 日收盘判定。
    """
    tiers, start = gate_tiers(bars, code)
    if not tiers:
        return None
    hold = 0
    gross = 1.0
    net = 1.0
    turnover = 0
    legs = []          # 每段持仓：起止日、收益
    leg_start = None
    leg_px = None
    curve = []
    for k, tier in enumerate(tiers):
        i = start + k
        want = 1 if tier in (1, 2) else 0
        if i + 1 >= len(bars):
            break
        ret = bars[i + 1]["c"] / bars[i]["c"] - 1
        if want == hold:
            if hold:
                gross *= (1 + ret)
                net *= (1 + ret)
            curve.append((bars[i + 1]["d"], net))
            continue
        # 换仓：先结清旧仓，再开新仓，各扣一次往返费
        if hold:
            gross *= (1 + ret)
            net *= (1 + ret)
            legs.append((leg_start, bars[i + 1]["d"], leg_px, bars[i + 1]["c"]))
        net *= (1 - fee)
        turnover += 1
        hold = want
        if hold:
            leg_start = bars[i]["d"]
            leg_px = bars[i]["c"]
            gross *= (1 + ret)
            net *= (1 + ret)
        curve.append((bars[i + 1]["d"], net))
    if hold and leg_start:
        legs.append((leg_start, bars[-1]["d"], leg_px, bars[-1]["c"]))

    def maxdd(series):
        peak = series[0]
        dd = 0.0
        for v in series:
            peak = max(peak, v)
            dd = min(dd, v / peak - 1)
        return dd

    nav = [c[1] for c in curve]
    bh = bars[start]["c"]
    bh_gross = bars[-1]["c"] / bh
    win = sum(1 for l in legs if l[3] > l[2]) / len(legs) if legs else 0.0
    return {
        "code": code,
        "bars": len(bars),
        "start": bars[start]["d"],
        "end": bars[-1]["d"],
        "net": net - 1,
        "gross": gross - 1,
        "turnover": turnover,
        "legs": len(legs),
        "win_rate": win,
        "mdd": maxdd(nav),
        "bh": bh_gross - 1,
        "curve": curve,
        "leg_list": legs,
    }


# ---------------------------------------------------------------- 大盘 regime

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


# ---------------------------------------------------------------- 主流程

def fmt_pct(x):
    return "%+.1f%%" % (x * 100)


def run_group(title, codes, names, idx_map=None):
    print("\n===== %s =====" % title)
    print("%-10s %8s %8s %9s %8s %8s %9s %8s" % (
        "标的", "策略净", "策略毛", "买入持有", "换仓次数", "持仓段", "胜率", "最大回撤"))
    rows = []
    for c in codes:
        bars = load_bars(c)
        if not bars:
            print("%-10s  [no data]" % names.get(c, c))
            continue
        r = backtest(bars, c)
        if not r:
            continue
        rows.append((names.get(c, c), r))
        print("%-10s %8s %8s %9s %8d %8d %8.0f%% %8s" % (
            names.get(c, c), fmt_pct(r["net"]), fmt_pct(r["gross"]), fmt_pct(r["bh"]),
            r["turnover"], r["legs"], r["win_rate"] * 100, fmt_pct(r["mdd"])))
    if not rows:
        return
    n = len(rows)
    avg_net = sum(r["net"] for _, r in rows) / n
    avg_bh = sum(r["bh"] for _, r in rows) / n
    avg_mdd = sum(r["mdd"] for _, r in rows) / n
    avg_turn = sum(r["turnover"] for _, r in rows) / n
    pos = sum(1 for _, r in rows if r["net"] > 0) / n
    print("-" * 78)
    print("组合（等权均值）净收益 %s   买入持有 %s   平均回撤 %s   平均换仓 %.1f 次   盈利占比 %.0f%%"
          % (fmt_pct(avg_net), fmt_pct(avg_bh), fmt_pct(avg_mdd), avg_turn, pos * 100))
    return rows


def run_regime_split(rows, idx_map):
    """按大盘 regime 统计策略收益（用持仓期日收益归因）。"""
    if not idx_map:
        return
    print("\n----- 按大盘 regime 拆分（策略日收益归因） -----")
    for rg in ("牛市", "震荡", "熊市"):
        tot = 0.0
        n = 0
        hold_days = 0
        for nm, r in rows:
            curve = r["curve"]
            for j in range(1, len(curve)):
                d = curve[j][0]
                rgd = idx_map.get(d)
                if rgd != rg:
                    continue
                prev = curve[j - 1][1]
                dr = curve[j][1] / prev - 1
                tot += dr
                n += 1
                hold_days += 1 if dr != 0 or True else 0
        if n:
            print("  %s：%d 个交易日，平均日收益 %+.4f%%（累计约 %+.1f%%）"
                  % (rg, n, tot / n * 100, tot * 100))


def main():
    if "--fetch" in sys.argv:
        ensure_data(list(LEADERS) + list(BROAD))
        return
    ensure_data(list(LEADERS) + list(BROAD))
    idx = load_index()
    idx_map = regime_map(idx) if idx else None

    lead_rows = run_group("龙头组（严格闸门策略）", list(LEADERS), LEADERS, idx_map)
    broad_rows = run_group("泛票组（严格闸门策略）", list(BROAD), BROAD, idx_map)

    if idx_map:
        print("\n----- 大盘基准 -----")
        idx_ret = idx[-1]["c"] / idx[250]["c"] - 1
        print("  上证 %s→%s：%s" % (idx[250]["d"], idx[-1]["d"], fmt_pct(idx_ret)))
        run_regime_split(lead_rows, idx_map)

    print("\n结论要点：")
    print("  策略 = tier∈{P1,P2} 持有，掉出即清仓（老罗 2026-12-04 口径）")
    print("  对比基准 = 买入持有；费用按单次往返 0.11%% 计")


if __name__ == "__main__":
    main()
