# -*- coding: utf-8 -*-
"""端侧板块横截面（盘中 D0 三件套）。"""
import io
import sys
import urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

GROUPS = {
    "核心芯片": [
        ("603893", "瑞芯微"), ("688608", "恒玄科技"), ("688332", "中科蓝讯"),
        ("688049", "炬芯科技"), ("688018", "乐鑫科技"), ("300458", "全志科技"),
        ("688099", "晶晨股份"), ("300613", "富瀚微"), ("300223", "北京君正"),
    ],
    "模组通信": [
        ("603236", "移远通信"), ("300638", "广和通"), ("002881", "美格智能"),
        ("603068", "博通集成"),
    ],
    "眼镜光学": [
        ("002241", "歌尔股份"), ("301101", "明月镜片"), ("002273", "水晶光电"),
        ("688127", "蓝特光学"), ("001314", "亿道信息"), ("300793", "佳禾智能"),
    ],
}


def sym(c):
    return ("sh" if c[0] == "6" else "sz") + c


allc = [c for g in GROUPS.values() for c, _ in g]
url = "https://qt.gtimg.cn/q=" + ",".join(sym(c) for c in allc)
raw = urllib.request.urlopen(url, timeout=10).read().decode("gbk")

q = {}
for line in raw.strip().split(";"):
    f = line.split("~")
    if len(f) < 52:
        continue
    q[f[2]] = {
        "name": f[1], "px": float(f[3]), "pre": float(f[4]), "open": float(f[5]),
        "chg": float(f[32]), "high": float(f[33]), "low": float(f[34]),
        "amt": float(f[37]), "turn": f[38], "rvol": f[49],
        "vwap": float(f[51]), "t": f[30][8:12],
    }

# 创业板指
try:
    idx = urllib.request.urlopen("https://qt.gtimg.cn/q=sz399006", timeout=8).read().decode("gbk")
    fi = idx.split("~")
    cyb = float(fi[32])
except Exception:
    cyb = float("nan")

print("创业板指 %.2f%%   采样时间 %s\n" % (cyb, list(q.values())[0]["t"]))

tot = []
for gname, lst in GROUPS.items():
    rows = [(c, n, q[c]) for c, n in lst if c in q]
    chgs = [r[2]["chg"] for r in rows]
    up = sum(1 for x in chgs if x > 0)
    eq = sum(chgs) / len(chgs)
    print("=" * 68)
    print("%s  n=%d  等权 %+.2f%%  超额 %+.2fpt  扩散 %d/%d=%.0f%%"
          % (gname, len(rows), eq, eq - cyb, up, len(rows), up / len(rows) * 100))
    for c, n, v in sorted(rows, key=lambda r: -r[2]["chg"]):
        pos = (v["px"] - v["low"]) / (v["high"] - v["low"]) * 100 if v["high"] > v["low"] else 50
        print("  %-6s %-6s %8.2f %+7.2f%%  量比%5s 额%8.1f亿 均价%7.2f 日内位%3.0f%%"
              % (c, n, v["px"], v["chg"], v["rvol"], v["amt"] / 10000, v["vwap"], pos))
    tot.extend(rows)

print("=" * 68)
allchg = [v["chg"] for _, _, v in tot]
up = sum(1 for x in allchg if x > 0)
eq = sum(allchg) / len(allchg)
print("端侧合计 n=%d  等权 %+.2f%%  超额 %+.2fpt  扩散 %d/%d=%.0f%%"
      % (len(allchg), eq, eq - cyb, up, len(allchg), up / len(allchg) * 100))
d0 = eq >= 2.0 and (eq - cyb) >= 1.5 and up / len(allchg) >= 0.70
warm = eq >= 1.0 and (eq - cyb) >= 0.8 and up / len(allchg) >= 0.60
print("D0 判定: %s   WARM: %s" % ("✅ D0" if d0 else "❌", "✅" if warm else "❌"))
