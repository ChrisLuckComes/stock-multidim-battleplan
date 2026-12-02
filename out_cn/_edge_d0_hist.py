# -*- coding: utf-8 -*-
"""端侧板块近 6 个交易日 D0 回溯（日线口径，等权 vs 创业板指）。"""
import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")
from bars_source import ash_bars  # noqa: E402

CHIP = ["603893", "688608", "688332", "688049", "688018", "300458", "688099", "300613", "300223"]
MOD = ["603236", "300638", "002881", "603068"]
OPT = ["002241", "301101", "002273", "688127", "001314", "300793"]
ALL = CHIP + MOD + OPT


def sym(c):
    return ("sh" if c[0] == "6" else "sz") + c


def load(c, n=40):
    r = ash_bars(sym(c)[:2], c, n)
    b = r[0] if isinstance(r, tuple) else r
    return {x["d"][:10]: x["c"] for x in b}


data = {}
for c in ALL:
    try:
        data[c] = load(c)
    except Exception as e:
        print("ERR", c, e)

idx = load("399006")
data["399006"] = idx


def pct(c, d):
    s = data.get(c) or {}
    ds = sorted(k for k in s if k <= d)
    if len(ds) < 2:
        return None
    i = ds.index(d) if d in s else None
    if i is None:
        return None
    if i == 0:
        return None
    return s[d] / s[ds[i - 1]] * 100 - 100


days = sorted(idx)[-7:]
print("%-12s %10s %10s %8s %8s %10s" % ("日期", "端侧等权", "创业板", "超额pt", "扩散", "判定"))
for d in days:
    vals = [pct(c, d) for c in ALL]
    vals = [v for v in vals if v is not None]
    if not vals:
        continue
    eq = sum(vals) / len(vals)
    cy = pct("399006", d)
    up = sum(1 for v in vals if v > 0)
    disp = up / len(vals)
    tag = "D0" if (eq >= 2.0 and eq - cy >= 1.5 and disp >= 0.7) else (
        "WARM" if (eq >= 1.0 and eq - cy >= 0.8 and disp >= 0.6) else "-")
    print("%-12s %+9.2f%% %+9.2f%% %+7.2f %5d/%-3d %8s"
          % (d, eq, cy, eq - cy, up, len(vals), tag))

print()
print("--- 11-27 至今各票累计（相对 11-26 收盘）---")
base = days[days.index("2026-11-27") - 1] if "2026-11-27" in days else None
if base:
    rows = []
    for c in ALL:
        s = data.get(c) or {}
        if base in s:
            last = max(s)
            rows.append((c, last, s[last] / s[base] * 100 - 100))
    for c, last, g in sorted(rows, key=lambda r: -r[2]):
        print("  %-6s %-6s 至 %s  %+7.2f%%" % (c, last, last, g))
