"""Daily proxy only. Compare next open vs next day break of signal high."""
import argparse
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rule123 import ema_series


def run(floor, reward, cost, split="line"):
    db = sqlite3.connect((ROOT / "data/screener.db").as_uri() + "?mode=ro", uri=True)
    results = defaultdict(list)
    idx = db.execute("select d,c from bars where code='sh000300' order by d").fetchall()
    benchmark = {d: (idx[j-20][0], c/idx[j-20][1], c > sum(
        x[1] for x in idx[j-19:j+1])/20) for j, (d, c) in enumerate(idx) if j >= 20}
    codes = db.execute("select distinct code from bars where length(code)=6 and code not glob '*[^0-9]*'").fetchall()
    print(len(codes))
    for (code,) in codes:
        records = db.execute("select d,o,h,l,c,v from bars where code=? and v>0 order by d", (code,)).fetchall()
        rows = [r[:5] for r in records]
        closes = [r[4] for r in rows]
        fast, slow, trend = [ema_series(closes, n) for n in (9, 21, 50)]
        next_free = 0
        for i in range(50, len(rows)-10):
            date, _, high, low, close = rows[i]
            if i < next_free or not (fast[i] >= slow[i] and low <= fast[i] < close
                                     and close > trend[i]):
                continue
            next_free = i + 11
            line = 21 if low <= slow[i] else 9
            if split != "line":
                if date not in benchmark or benchmark[date][0] != rows[i-20][0]:
                    continue
                _, ratio, up = benchmark[date]
                market = "above" if up else "below"
                strength = "leader" if close/closes[i-20] > ratio else "lag"
                volume = "dry" if records[i][5]*20 < sum(r[5] for r in records[i-20:i]) else "wet"
                fresh = "fresh" if all(rows[j][3] > fast[j] for j in range(i-5,i)) else "repeat"
                slope = "rising" if slow[i] > slow[i-5] else "flat_down"
                line = {"market": market, "rs": strength, "volume": volume,
                        "fresh": fresh, "slope": slope,
                        "joint": (market, strength, volume)}[split]
            _, op, hi, lo, _ = rows[i+1]
            for method in ('open', 'break'):
                group = results[date[:4], line, method]
                entry = op if method == 'open' else max(op, high + .01)
                if op <= low or hi == lo or entry > hi:
                    group.append(None)
                    continue
                risk = max(entry-low, floor*entry)
                stop, target = entry-risk, entry+reward*risk
                price = rows[i+10][4]
                for _, o, h, l, _ in rows[i+2:i+11]:
                    if o <= stop or o >= target:
                        price = o
                        break
                    if l <= stop or h >= target:
                        price = stop if l <= stop else target
                        break
                group.append((price-entry-cost*entry)/risk)
    print("year line method opportunities fills meanR R/opportunity PF")
    for key, group in sorted(results.items()):
        x = [r for r in group if r is not None]
        loss = -sum(r for r in x if r < 0)
        if x and loss:
            print(*key, len(group), len(x), round(sum(x)/len(x),3),
                  round(sum(x)/len(group),3), round(1+sum(x)/loss,3))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument("--floor", type=float, default=.03)
    parser.add_argument("--reward", type=float, default=2.)
    parser.add_argument("--cost", type=float, default=.002)
    parser.add_argument("--split", choices=["line", "market", "rs", "volume", "fresh", "slope", "joint"], default="line")
    args = parser.parse_args()
    run(args.floor, args.reward, args.cost, args.split)
