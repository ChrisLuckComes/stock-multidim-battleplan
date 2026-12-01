# -*- coding: utf-8 -*-
"""① 科创50 阶段2进度拆解  ② 科创板半导体设备/材料池双闸

阶段2 五条件（老罗定义）：MA50>MA150、MA150>MA200、收盘>MA50、
MA50 斜率>0、MA150/MA200 斜率>0。按满足数给进度分。
"""
import json
import sys
import io
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")

from gates.ma_lifecycle import classify          # noqa: E402
from gates.wyckoff_stage import fetch_bars, stage_of  # noqa: E402

SLOPE_N = 20


def slopes(cl):
    """各均线近 SLOPE_N 日变化率（%）。"""
    out = {}
    for n in (50, 150, 200):
        if len(cl) < n + SLOPE_N:
            out[n] = None
            continue
        now = sum(cl[-n:]) / n
        prev = sum(cl[-n - SLOPE_N:-SLOPE_N]) / n
        out[n] = (now / prev - 1) * 100
    return out


def one(item):
    code, name = item[0], item[1]
    out = {"code": code, "name": name}
    bars = []
    for attempt in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception as e:                   # noqa: BLE001
            out["err"] = repr(e)[:60]
        time.sleep(1.0 * (attempt + 1))
    if not bars:
        out["verdict"] = "取数失败"
        return out

    cl = [x["c"] for x in bars]
    c = cl[-1]
    ma = lambda n: sum(cl[-n:]) / n            # noqa: E731
    out["close"] = c
    conds = []
    conds.append(("MA50>MA150", ma(50) > ma(150)))
    conds.append(("MA150>MA200", ma(150) > ma(200)))
    conds.append(("收盘>MA50", c > ma(50)))
    s = slopes(cl)
    conds.append(("MA50斜率>0", (s.get(50) or -99) > 0))
    conds.append(("MA150&200斜率>0", (s.get(150) or -99) > 0 and (s.get(200) or -99) > 0))
    out["conds"] = {k: v for k, v in conds}
    out["score"] = sum(1 for _, v in conds if v)
    out["s50"], out["s150"], out["s200"] = s.get(50), s.get(150), s.get(200)

    try:
        life = classify(bars, sym=code)
        out["day"] = (life.get("day") or {}).get("stage")
        out["week"] = (life.get("week") or {}).get("stage")
        out["allow_long"] = life.get("allow_long")
    except Exception as e:                       # noqa: BLE001
        out["allow_long"] = None
        out["life_err"] = repr(e)[:80]

    try:
        w = stage_of(bars, code=code, name=name)
        out["wy"], out["wy_cn"] = w.get("stage"), w.get("stage_cn")
    except Exception:                            # noqa: BLE001
        out["wy"] = "unknown"

    out["dev20"] = (c / ma(20) - 1) * 100
    out["dev200"] = (c / ma(200) - 1) * 100
    out["fromlo60"] = (c / min(x["l"] for x in bars[-60:]) - 1) * 100
    v20 = sum(x["v"] for x in bars[-21:-1]) / 20
    out["vr"] = bars[-1]["v"] / v20 if v20 else 0
    return out


def run(items, tag):
    res = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(one, items):
            res.append(r)
    json.dump(res, open("out_cn/_gate_%s.json" % tag, "w", encoding="utf-8"),
              ensure_ascii=False)
    print("[%s] %d 只完成" % (tag, len(res)), flush=True)
    return res


def show(res, title):
    print("\n===== %s =====" % title)
    print("%-8s %-8s %3s %7s %7s %7s %7s %6s %8s %7s" %
          ("代码", "名称", "分", "日线", "周线", "威科夫", "s50%", "乖离20", "距低60", "量比"))
    for x in sorted(res, key=lambda y: (-(y.get("score") or 0), -(y.get("dev20") or -99))):
        if x.get("verdict") == "取数失败":
            print("%-8s %-8s 取数失败" % (x["code"], x["name"]))
            continue
        print("%-8s %-8s %3d %7s %7s %7s %+7.2f %6.1f %8.1f %7.2f" % (
            x["code"], x["name"][:8], x.get("score") or 0,
            x.get("day") or "-", x.get("week") or "-", x.get("wy_cn") or "-",
            x.get("s50") or 0, x.get("dev20") or 0,
            x.get("fromlo60") or 0, x.get("vr") or 0))


if __name__ == "__main__":
    L = json.load(open("out_cn/_kcb_lists.json", encoding="utf-8"))
    k50 = [(c, n) for c, n, _, _, _ in L["k50"]]
    r50 = run(k50, "kc50_progress")
    show(r50, "科创50 · 阶段2进度（5分制）")
    allow = [x for x in r50 if x.get("allow_long")]
    print("\n科创50 通过双闸：%d 只" % len(allow))
    for x in allow:
        print("  ", x["code"], x["name"])
