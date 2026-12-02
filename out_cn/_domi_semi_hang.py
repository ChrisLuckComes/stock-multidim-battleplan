# -*- coding: utf-8 -*-
"""国产半导体「悬空度」扫描：现价距 MA20 有多少个 ATR、下方真空多远。"""
import io
import sys
import urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")
from bars_source import ash_bars  # noqa: E402

POOL = {
    "设备": ["002371", "688012", "688072", "688037", "688120", "300567",
             "688409", "300260", "603690", "688596"],
    "材料": ["688126", "688019", "300054", "300666", "002409", "300346",
             "603650", "300655", "688268"],
    "设计": ["688041", "688256", "688047", "603986", "688008", "300661", "688521"],
    "制造封测": ["688981", "688347", "600584", "002156", "002185"],
    "EDA": ["301269"],
}
NAMES = {
    "002371": "北方华创", "688012": "中微公司", "688072": "拓荆科技", "688037": "芯源微",
    "688120": "华海清科", "300567": "精测电子", "688409": "富创精密", "300260": "新莱应材",
    "603690": "至纯科技", "688596": "正帆科技", "688126": "沪硅产业", "688019": "安集科技",
    "300054": "鼎龙股份", "300666": "江丰电子", "002409": "雅克科技", "300346": "南大光电",
    "603650": "彤程新材", "300655": "晶瑞电材", "688268": "华特气体", "688041": "海光信息",
    "688256": "寒武纪", "688047": "龙芯中科", "603986": "兆易创新", "688008": "澜起科技",
    "300661": "圣邦股份", "688521": "芯原股份", "688981": "中芯国际", "688347": "华虹公司",
    "600584": "长电科技", "002156": "通富微电", "002185": "华天科技", "301269": "华大九天",
}


def sym(c):
    return ("sh" if c[0] == "6" else "sz") + c


allc = [c for g in POOL.values() for c in g]
raw = urllib.request.urlopen(
    "https://qt.gtimg.cn/q=" + ",".join(sym(c) for c in allc), timeout=12
).read().decode("gbk")
live = {}
for line in raw.strip().split(";"):
    f = line.split("~")
    if len(f) < 52:
        continue
    live[f[2]] = {"px": float(f[3]), "chg": float(f[32]), "rvol": f[49],
                  "amt": float(f[37])}


def atr(b, n=14):
    tr = []
    for i in range(1, len(b)):
        h, l, pc = b[i]["h"], b[i]["l"], b[i - 1]["c"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(tr[-n:]) / n


rows = []
for c in allc:
    try:
        r = ash_bars(sym(c)[:2], c, 260)
        b = r[0] if isinstance(r, tuple) else r
        cl = [x["c"] for x in b]
        px = live.get(c, {}).get("px") or cl[-1]
        a = atr(b)
        ma20 = sum(cl[-20:]) / 20
        ma50 = sum(cl[-50:]) / 50
        lo60 = min(x["l"] for x in b[-60:])
        hi250 = max(x["h"] for x in b[-250:])
        lo250 = min(x["l"] for x in b[-250:])
        rows.append({
            "c": c, "n": NAMES.get(c, c), "px": px,
            "chg": live.get(c, {}).get("chg", 0),
            "amt": live.get(c, {}).get("amt", 0),
            "b20": px / ma20 * 100 - 100, "b50": px / ma50 * 100 - 100,
            "atr": a, "atr_pct": a / px * 100,
            "vac": (px - ma20) / a,
            "lo60": px / lo60 * 100 - 100,
            "pos250": (px - lo250) / (hi250 - lo250) * 100 if hi250 > lo250 else 50,
        })
    except Exception as e:
        print("ERR", c, e)

print("=== 国产半导体 32 只 · 悬空度（真空 = (现价-MA20)/ATR）===")
print("%-6s %-6s %8s %7s %8s %8s %6s %7s %7s %8s" % (
    "code", "name", "现价", "涨%", "MA20乖离", "距MA50", "ATR%", "真空ATR", "距60低", "pos250"))
for r in sorted(rows, key=lambda x: -x["vac"]):
    print("%-6s %-6s %8.2f %+6.2f%% %+7.1f%% %+7.1f%% %5.1f%% %7.2f %+6.1f%% %7.1f%%" % (
        r["c"], r["n"], r["px"], r["chg"], r["b20"], r["b50"],
        r["atr_pct"], r["vac"], r["lo60"], r["pos250"]))

print()
import statistics as st
print("--- 分组中位数 ---")
for g, lst in POOL.items():
    sub = [r for r in rows if r["c"] in lst]
    if not sub:
        continue
    print("%-8s n=%2d  MA20乖离中位 %+6.1f%%  真空 %4.2f ATR  距60低 %+5.1f%%  pos250 %5.1f%%"
          % (g, len(sub), st.median([r["b20"] for r in sub]),
             st.median([r["vac"] for r in sub]),
             st.median([r["lo60"] for r in sub]),
             st.median([r["pos250"] for r in sub])))
print("%-8s n=%2d  MA20乖离中位 %+6.1f%%  真空 %4.2f ATR  距60低 %+5.1f%%  pos250 %5.1f%%"
      % ("全池", len(rows), st.median([r["b20"] for r in rows]),
         st.median([r["vac"] for r in rows]), st.median([r["lo60"] for r in rows]),
         st.median([r["pos250"] for r in rows])))
print()
n_susp = sum(1 for r in rows if r["vac"] >= 2.0)
n_norm = sum(1 for r in rows if r["vac"] < 1.0)
print("真空 ≥2.0 ATR（悬空）: %d 只 / %d" % (n_susp, len(rows)))
print("真空 <1.0 ATR（贴线，可买）: %d 只 / %d" % (n_norm, len(rows)))
