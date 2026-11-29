# -*- coding: utf-8 -*-
"""相似K线 / 形态 是否有预测力 —— 半导体票实证（老罗 2026-11-29）

回应的争论：「研究历史走势是不是刻舟求剑」vs 利弗莫尔「华尔街没有新鲜事」。
不靠嘴辩，靠对照实验。三条硬规矩（沿用 research_top_candles.py 的教训）：
  1. 无前视：锚点 t 的相似窗口 j 必须满足 j+W+H <= t（相似者的「后续」在 t 之前已走完）
  2. 有对照：全样本基准 + 随机信号 IC 对照（否则强势票池天然正收益会冒充「形态有效」）
  3. 分层看：位置（距60日高）分层，高位/低位的形态含义相反，混在一起必然假阴性

口径：腾讯 newfqkline 前复权日线（DS-13 统一口径），640 根。纯 Python，无 numpy。
"""
import os, sys, json, urllib.request, statistics, random

HERE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, HERE)
UA = {"User-Agent": "Mozilla/5.0"}
W, H, K = 20, 10, 12          # 形态窗长 / 前瞻日 / 相似邻居数
MIN_POS = 60                   # 位置分层所需预热

STOCKS = [
    ("sh688018", "乐鑫科技"), ("sh688981", "中芯国际"), ("sh603893", "瑞芯微"),
    ("sh688256", "寒武纪"),   ("sz002371", "北方华创"), ("sh688012", "中微公司"),
    ("sh603986", "兆易创新"), ("sh688183", "生益电子"), ("sh688072", "拓荆科技"),
    ("sh688521", "芯原股份"),
]


def fetch(sym):
    u = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,1000,qfq"
    d = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=25).read().decode("utf-8"))
    node = d["data"][sym]
    kl = node.get("qfqday") or node.get("day")
    return [{"d": x[0], "o": float(x[1]), "c": float(x[2]), "h": float(x[3]),
             "l": float(x[4]), "v": float(x[5])} for x in kl]


def shape(cl, s, w=W):
    """把 [s, s+w) 收盘序列归一成『形状』：相对首日涨幅 ÷ 窗口振幅。
    保留方向（涨/跌），缩放幅度，让不同价位/不同波动的票可比。"""
    seq = cl[s:s + w]
    rel = [(x / seq[0] - 1) * 100 for x in seq]
    span = max(rel) - min(rel)
    if span < 1e-9:
        return [0.0] * w
    return [x / span for x in rel]


def dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b))


def spearman(x, y):
    n = len(x)
    if n < 3:
        return 0.0

    def rank(v):
        srt = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[srt[j + 1]] == v[srt[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                r[srt[k]] = avg
            i = j + 1
        return r
    rx, ry = rank(x), rank(y)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = sum((rx[i] - mx) ** 2 for i in range(n)) ** .5
    dy = sum((ry[i] - my) ** 2 for i in range(n)) ** .5
    return num / (dx * dy) if dx and dy else 0.0


def fwd_ret(cl, i, h=H):
    return (cl[i - 1 + h] / cl[i - 1] - 1) * 100 if i - 1 + h < len(cl) else None


def quantile(v, q):
    s = sorted(v)
    return s[min(len(s) - 1, int(len(s) * q))]


def similar_signal(cl):
    """对每个锚点 t，找 t 之前、且后续H日已走完的 top-K 相似窗口，
    signal = 这些相似窗口『后续H日收益』的中位数。"""
    n = len(cl)
    out = []
    for t in range(W + H, n - H):
        cur = shape(cl, t - W)
        cands = []
        for j in range(0, t - W - H + 1):
            cands.append((dist(cur, shape(cl, j)), j))
        cands.sort()
        neigh = [fwd_ret(cl, j + W) for _, j in cands[:K]]
        neigh = [x for x in neigh if x is not None]
        if not neigh:
            continue
        sig = statistics.median(neigh)
        act = fwd_ret(cl, t)
        if act is None:
            continue
        # 位置：距过去60日最高收盘的距离
        hi60 = max(cl[max(0, t - 60):t])
        pos = (cl[t - 1] / hi60 - 1) * 100
        out.append((sig, act, pos))
    return out


def fmt_pct(x):
    return f"{x:+.2f}%" if x is not None else "  --"


print("=" * 92)
print("实验一：相似K线预测力（signal=历史相似形态后续10日中位收益 → 预测当前后续10日）")
print("=" * 92)
print(f"{'股票':<10}{'样本':>6}{'IC':>8}{'基准中位':>10}{'sig>0实收':>11}{'sig<0实收':>11}{'胜率提升':>10}")
print("-" * 92)

all_sig, all_act, all_pos = [], [], []
per_stock = []
for sym, name in STOCKS:
    try:
        bars = fetch(sym)
    except Exception as e:
        print(f"{name:<10} 取数失败 {type(e).__name__}")
        continue
    if len(bars) < 150:
        print(f"{name:<10} bars不足 {len(bars)}")
        continue
    cl = [b["c"] for b in bars]
    rows = similar_signal(cl)
    if len(rows) < 50:
        print(f"{name:<10} 有效样本不足 {len(rows)}")
        continue
    sig = [r[0] for r in rows]; act = [r[1] for r in rows]; pos = [r[2] for r in rows]
    ic = spearman(sig, act)
    base = statistics.median(act)
    up = [a for s, a in zip(sig, act) if s > 0]
    dn = [a for s, a in zip(sig, act) if s <= 0]
    up_mean = statistics.mean(up) if up else 0
    dn_mean = statistics.mean(dn) if dn else 0
    base_win = sum(1 for a in act if a > 0) / len(act)
    up_win = sum(1 for a in up if a > 0) / len(up) if up else 0
    print(f"{name:<10}{len(rows):>6}{ic:>8.3f}{fmt_pct(base):>10}{fmt_pct(up_mean):>11}"
          f"{fmt_pct(dn_mean):>11}{f'{(up_win-base_win)*100:+.1f}pt':>10}")
    all_sig += sig; all_act += act; all_pos += pos
    per_stock.append((name, ic, len(rows)))

if all_sig:
    ic_all = spearman(all_sig, all_act)
    base = statistics.median(all_act)
    # 随机信号对照（打乱signal 200次看IC分布）
    rnd = random.Random(42)
    ics = []
    for _ in range(200):
        s2 = all_sig[:]
        rnd.shuffle(s2)
        ics.append(spearman(s2, all_act))
    p05, p95 = quantile(ics, .05), quantile(ics, .95)
    verdict = "显著为正" if ic_all > p95 else ("显著为负(均值回归)" if ic_all < p05 else "不显著≈随机")
    print("-" * 92)
    print(f"{'合计/对照':<10}{len(all_sig):>6}{ic_all:>8.3f}{fmt_pct(base):>10}")
    print(f"  随机信号IC对照: 200次均值={statistics.mean(ics):+.3f} "
          f"5分位={p05:+.3f} 95分位={p95:+.3f} → 真实IC {verdict}")
    print(f"  单票IC: {' '.join(f'{n}={ic:+.2f}' for n, ic, _ in per_stock)}")

    # 位置分层：高位（距60日高 > -5%）vs 非高位
    hi = [(s, a) for s, a, p in zip(all_sig, all_act, all_pos) if p > -5]
    lo = [(s, a) for s, a, p in zip(all_sig, all_act, all_pos) if p <= -5]
    print("\n  位置分层（距60日高）：")
    for label, g in [("高位>-5%", hi), ("非高位<=-5%", lo)]:
        if len(g) < 20:
            continue
        s = [x[0] for x in g]; a = [x[1] for x in g]
        print(f"    {label:<14} n={len(g):<5} IC={spearman(s,a):+.3f} "
              f"基准中位={fmt_pct(statistics.median(a))} "
              f"sig>0实收={fmt_pct(statistics.mean([v for ss,v in g if ss>0]) if any(ss>0 for ss,v in g) else 0)}")

print()
print("=" * 92)
print("实验二：经典形态后10日收益 vs 同股全样本基准（形态单独看，不做相似匹配）")
print("=" * 92)
print(f"{'形态':<16}{'样本':>7}{'10日中位':>11}{'10日均值':>11}{'胜率':>8}{'相对基准':>10}")
print("-" * 92)

def position_bucket(cl, i):
    hi60 = max(cl[max(0, i - 60):i + 1])
    return "高位" if (cl[i] / hi60 - 1) * 100 > -5 else "非高位"


pats = {k: [] for k in ["大阳线(>=5%)", "放量(>=1.5x)", "20日新高(突破)", "缩量回调", "全样本基准"]}
bucketed = {k: {"高位": [], "非高位": []} for k in pats}   # 记录形态标签→位置→收益
for sym, name in STOCKS:
    try:
        bars = fetch(sym)
    except Exception:
        continue
    if len(bars) < 150:
        continue
    cl = [b["c"] for b in bars]; lo = [b["l"] for b in bars]; hi = [b["h"] for b in bars]
    vol = [b["v"] for b in bars]
    for i in range(MIN_POS, len(cl) - H):
        seg = bars[i + 1:i + 1 + H]
        if len(seg) < H:
            continue
        r = (cl[i + H] / cl[i] - 1) * 100
        low_pct = (min(b["l"] for b in seg) / cl[i] - 1) * 100
        high_pct = (max(b["h"] for b in seg) / cl[i] - 1) * 100
        chg = (cl[i] / cl[i - 1] - 1) * 100
        v5 = statistics.mean(vol[i - 5:i])
        vr = vol[i] / v5 if v5 > 0 else 1
        bk = position_bucket(cl, i)
        tags = ["全样本基准"]
        if chg >= 5: tags.append("大阳线(>=5%)")
        if vr >= 1.5: tags.append("放量(>=1.5x)")
        if cl[i] >= max(cl[i - 20:i + 1]): tags.append("20日新高(突破)")
        if chg < 0 and vr < .8: tags.append("缩量回调")
        for t in tags:
            pats[t].append(r)
            bucketed[t][bk].append((r, low_pct, high_pct))

base = statistics.mean(pats["全样本基准"])
print(f"{'形态':<16}{'样本':>7}{'10日中位':>11}{'10日均值':>11}{'胜率':>8}{'超基准':>10}"
      f"{'触及-5%':>10}{'触及+5%':>10}")
print("-" * 98)
for k, v in pats.items():
    if len(v) < 10:
        continue
    win = sum(1 for x in v if x > 0) / len(v)
    allb = bucketed[k]["高位"] + bucketed[k]["非高位"]
    hit_lo = sum(1 for _, l, _ in allb if l <= -5) / len(allb) * 100
    hit_hi = sum(1 for _, _, h in allb if h >= 5) / len(allb) * 100
    print(f"{k:<16}{len(v):>7}{fmt_pct(statistics.median(v)):>11}{fmt_pct(statistics.mean(v)):>11}"
          f"{f'{win*100:.1f}%':>8}{f'{(statistics.mean(v)-base):+.2f}pt':>10}"
          f"{f'{hit_lo:.1f}%':>10}{f'{hit_hi:.1f}%':>10}")
print(f"\n基准（全体半导体票全样本）10日均值={fmt_pct(base)} "
      f"中位={fmt_pct(statistics.median(pats['全样本基准']))} "
      f"胜率={sum(1 for x in pats['全样本基准'] if x>0)/len(pats['全样本基准'])*100:.1f}%")

print("\n" + "=" * 92)
print("实验三：位置分层对照 —— 同形态在高位/低位的后10日收益（刻舟求剑的核心陷阱）")
print("=" * 92)
print(f"{'形态':<18}{'位置':<10}{'样本':>7}{'10日中位':>11}{'10日均值':>11}{'胜率':>8}{'触及-5%':>10}")
print("-" * 92)
for k in ["大阳线(>=5%)", "20日新高(突破)", "缩量回调", "全样本基准"]:
    for bk in ["高位", "非高位"]:
        g = bucketed[k][bk]
        if len(g) < 20:
            continue
        rs = [x[0] for x in g]
        win = sum(1 for x in rs if x > 0) / len(rs)
        hit_lo = sum(1 for _, l, _ in g if l <= -5) / len(g) * 100
        print(f"{k:<18}{bk:<10}{len(g):>7}{fmt_pct(statistics.median(rs)):>11}"
              f"{fmt_pct(statistics.mean(rs)):>11}{f'{win*100:.1f}%':>8}{f'{hit_lo:.1f}%':>10}")
