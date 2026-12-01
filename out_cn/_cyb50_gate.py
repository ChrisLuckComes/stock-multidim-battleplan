# -*- coding: utf-8 -*-
"""创业板50 成分股批量跑「威科夫 + 均线生命周期」双闸（复用 _kc50_gate 口径）。"""
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")

from gates.ma_lifecycle import classify                  # noqa: E402
from gates.wyckoff_stage import fetch_bars, stage_of    # noqa: E402

TARGETS = [x for x in json.load(open("out_cn/_cyb50_list.json", encoding="utf-8"))
           if x["code"].startswith("30")]


def one(item):
    code, name = item["code"], item["name"]
    out = {"code": code, "name": name, "px": item.get("px"),
           "pct": item.get("pct"), "mktcap": item.get("mktcap")}
    bars = []
    for attempt in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception as e:                           # noqa: BLE001
            out["err"] = repr(e)[:80]
        time.sleep(1.0 * (attempt + 1))
    if not bars:
        out["verdict"] = "取数失败"
        return out

    try:
        life = classify(bars, sym=code)
        d, w = life.get("day") or {}, life.get("week") or {}
        out.update(day=d.get("stage"), week=w.get("stage"),
                   allow_long=life.get("allow_long"),
                   life_verdict=life.get("verdict"),
                   day_why=d.get("reason"), week_why=w.get("reason"),
                   ma50=d.get("ma_short"), ma150=d.get("ma_mid"),
                   ma200=d.get("ma_long"),
                   sl_mid=d.get("slope_mid"), sl_long=d.get("slope_long"),
                   w_ma10=w.get("ma_short"), w_ma30=w.get("ma_mid"),
                   w_ma40=w.get("ma_long"),
                   w_sl_mid=w.get("slope_mid"), w_sl_long=w.get("slope_long"))
    except Exception as e:                               # noqa: BLE001
        out["life_err"] = repr(e)[:100]
        out["allow_long"] = None

    try:
        w = stage_of(bars, code=code, name=name)
        out["wy"] = w.get("stage")
        out["wy_cn"] = w.get("stage_cn")
        why = w.get("why")
        out["wy_why"] = "；".join(why) if isinstance(why, list) else why
    except Exception as e:                               # noqa: BLE001
        out["wy"] = "unknown"
        out["wy_why"] = "计算失败:%s" % e

    cl = [x["c"] for x in bars]
    hi = [x["h"] for x in bars]
    lo = [x["l"] for x in bars]
    c = cl[-1]

    def ma(n):
        return sum(cl[-n:]) / n

    out["close"] = c
    out["dev20"] = (c / ma(20) - 1) * 100
    out["dev200"] = (c / ma(200) - 1) * 100
    out["fromlo60"] = (c / min(lo[-60:]) - 1) * 100
    out["fromhi60"] = (c / max(hi[-60:]) - 1) * 100
    out["pos250"] = ((c - min(lo[-250:])) / (max(hi[-250:]) - min(lo[-250:])) * 100
                     if len(lo) >= 250 else None)
    v20 = sum(x["v"] for x in bars[-21:-1]) / 20
    out["vr"] = bars[-1]["v"] / v20 if v20 else 0
    out["last_date"] = bars[-1]["d"]
    out["bars_n"] = len(bars)
    return out


def main():
    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(one, TARGETS):
            res.append(r)
            print("...%-8s %-6s day=%-10s week=%-10s wy=%-13s allow=%s" %
                  (r["code"], r.get("name"), r.get("day"), r.get("week"),
                   r.get("wy"), r.get("allow_long")), flush=True)
    json.dump(res, open("out_cn/_cyb50_gate.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("DONE %d 只  %.1fs" % (len(res), time.time() - t0))


if __name__ == "__main__":
    main()
