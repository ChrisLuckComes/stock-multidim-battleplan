# -*- coding: utf-8 -*-
"""端侧链条：移远/瑞芯微/乐鑫 + 同链对照，跑「威科夫 + 均线生命周期」双闸。"""
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")

from gates.ma_lifecycle import classify, PERIODS, _slope, resample_weekly, sma  # noqa: E402
from gates.wyckoff_stage import fetch_bars, stage_of                          # noqa: E402

# (code, name, 定位)
TARGETS = [
    ("603236", "移远通信", "无线模组·端侧出口"),
    ("603893", "瑞芯微",   "端侧SoC"),
    ("688018", "乐鑫科技", "WiFiMCU·AIoT"),
    ("688608", "恒玄科技", "TWS/可穿戴SoC"),
    ("688332", "中科蓝讯", "蓝牙音频SoC"),
    ("688049", "炬芯科技", "音频SoC"),
    ("688099", "晶晨股份", "机顶盒/AIoT SoC"),
    ("688521", "芯原股份", "IP/定制芯片"),
    ("688220", "翱捷科技", "蜂窝基带/模组芯片"),
    ("688591", "泰凌微",   "低功耗无线SoC"),
    ("300613", "富瀚微",   "视频SoC"),
    ("300458", "全志科技", "应用处理器SoC"),
]


def judge(closes, frame):
    ns, nm, nl = PERIODS[frame]
    ms, mm, ml = sma(closes, ns), sma(closes, nm), sma(closes, nl)
    ss, sm, sl = _slope(closes, ns), _slope(closes, nm), _slope(closes, nl)
    if None in (ms, mm, ml, ss, sm, sl):
        return None
    c = closes[-1]
    return {"A": (ms > mm > ml) and c > ms and sm > 0 and sl > 0,
            "B": ss > 0 and sm > 0 and sl > 0 and c > max(ms, mm, ml),
            "C": ss > 0 and sm > 0 and sl > 0,
            "ms": round(ms, 2), "mm": round(mm, 2), "ml": round(ml, 2),
            "ss": round(ss, 2), "sm": round(sm, 2), "sl": round(sl, 2),
            "c": round(c, 2)}


def one(t):
    code, name, tag = t
    out = {"code": code, "name": name, "tag": tag}
    bars = []
    for a in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception as e:                          # noqa: BLE001
            out["err"] = repr(e)[:60]
        time.sleep(1.0 * (a + 1))
    if not bars:
        out["verdict"] = "取数失败"
        return out
    try:
        life = classify(bars, sym=code)
        d, w = life.get("day") or {}, life.get("week") or {}
        out.update(day=d.get("stage"), week=w.get("stage"),
                   allow_long=life.get("allow_long"),
                   verdict=life.get("verdict"),
                   day_why=d.get("reason"), week_why=w.get("reason"))
        out["dl"] = judge([float(b["c"]) for b in bars], "day")
        out["wl"] = judge([float(b["c"]) for b in resample_weekly(bars)], "week")
    except Exception as e:                              # noqa: BLE001
        out["life_err"] = repr(e)[:90]
    try:
        ww = stage_of(bars, code=code, name=name)
        out["wy"] = ww.get("stage_cn")
        why = ww.get("why")
        out["wy_why"] = "；".join(why) if isinstance(why, list) else why
    except Exception as e:                              # noqa: BLE001
        out["wy"] = "unknown"
        out["wy_why"] = "失败:%s" % e
    cl = [float(b["c"]) for b in bars]
    hi = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    c = cl[-1]
    out["close"] = c
    out["dev20"] = round((c / (sum(cl[-20:]) / 20) - 1) * 100, 2)
    out["dev200"] = round((c / (sum(cl[-200:]) / 200) - 1) * 100, 2)
    out["fromlo60"] = round((c / min(lo[-60:]) - 1) * 100, 2)
    out["fromhi60"] = round((c / max(hi[-60:]) - 1) * 100, 2)
    out["pos250"] = round((c - min(lo[-250:])) / (max(hi[-250:]) - min(lo[-250:])) * 100, 1)
    v20 = sum(b["v"] for b in bars[-21:-1]) / 20
    out["vr"] = round(bars[-1]["v"] / v20, 2) if v20 else 0
    out["last_date"] = bars[-1]["d"]
    return out


def main():
    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(one, TARGETS):
            res.append(r)
            print("...%-7s %-5s day=%-10s week=%-10s wy=%-4s allow=%s" %
                  (r["code"], r["name"], r.get("day"), r.get("week"),
                   r.get("wy"), r.get("allow_long")), flush=True)
    json.dump(res, open("out_cn/_edge_chain_gate.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("DONE %.1fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
