# -*- coding: utf-8 -*-
"""科创50 成分股批量跑「威科夫 + 均线生命周期」双闸。

输出：通过 / 否决 / 未验证 三档，含位置与量能。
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

LISTS = json.load(open("out_cn/_kcb_lists.json", encoding="utf-8"))
TARGETS = LISTS["k50"]


def one(item):
    code, name, px, pct, mktcap = item
    out = {"code": code, "name": name, "px": px, "pct": pct, "mktcap": mktcap}
    bars = []
    for attempt in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception as e:                   # noqa: BLE001
            out["err"] = repr(e)[:80]
        time.sleep(1.2 * (attempt + 1))
    if not bars:
        out["verdict"] = "取数失败"
        return out

    try:
        life = classify(bars, sym=code)
        out["day"] = (life.get("day") or {}).get("stage")
        out["week"] = (life.get("week") or {}).get("stage")
        out["allow_long"] = life.get("allow_long")
        out["life_verdict"] = life.get("verdict")
        out["life_why_day"] = (life.get("day") or {}).get("reason")
        out["life_why_week"] = (life.get("week") or {}).get("reason")
    except Exception as e:                       # noqa: BLE001
        out["life_err"] = repr(e)[:100]
        out["allow_long"] = None

    try:
        w = stage_of(bars, code=code, name=name)
        out["wy"] = w.get("stage")
        out["wy_cn"] = w.get("stage_cn")
        why = w.get("why")
        out["wy_why"] = "；".join(why) if isinstance(why, list) else why
    except Exception as e:                       # noqa: BLE001
        out["wy"] = "unknown"
        out["wy_why"] = "计算失败:%s" % e

    # 位置指标（用未复权收盘序列算，系数一致性由同一源保证）
    cl = [x["c"] for x in bars]
    hi = [x["h"] for x in bars]
    lo = [x["l"] for x in bars]
    c = cl[-1]
    ma = lambda n: sum(cl[-n:]) / n            # noqa: E731
    out["close"] = c
    out["ma5"], out["ma20"], out["ma50"] = ma(5), ma(20), ma(50)
    out["ma150"], out["ma200"] = ma(150), ma(200)
    out["dev20"] = (c / ma(20) - 1) * 100
    out["dev200"] = (c / ma(200) - 1) * 100
    out["fromlo60"] = (c / min(lo[-60:]) - 1) * 100
    out["fromhi60"] = (c / max(hi[-60:]) - 1) * 100
    v20 = sum(x["v"] for x in bars[-21:-1]) / 20
    out["vr"] = bars[-1]["v"] / v20 if v20 else 0
    out["last_date"] = bars[-1]["d"]
    return out


def main():
    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(one, TARGETS):
            res.append(r)
            print("...", r["code"], r.get("name"), r.get("day"), r.get("week"),
                  r.get("wy"), flush=True)
    json.dump(res, open("out_cn/_kc50_gate.json", "w", encoding="utf-8"),
              ensure_ascii=False)
    print("DONE %d 只  %.1fs" % (len(res), time.time() - t0))


if __name__ == "__main__":
    main()
