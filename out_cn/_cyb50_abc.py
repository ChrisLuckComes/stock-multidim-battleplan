# -*- coding: utf-8 -*-
"""创业板50：三种「多头排列」口径对比（A=代码现状链式 / B=三线向上+价在三线上 / C=仅斜率均正）。"""
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")

from gates.ma_lifecycle import PERIODS, _slope, resample_weekly, sma  # noqa: E402
from gates.wyckoff_stage import fetch_bars                            # noqa: E402

TARGETS = [x for x in json.load(open("out_cn/_cyb50_list.json", encoding="utf-8"))
           if x["code"].startswith("30")]


def judge(closes, frame):
    ns, nm, nl = PERIODS[frame]
    ms, mm, ml = sma(closes, ns), sma(closes, nm), sma(closes, nl)
    ss, sm, sl = _slope(closes, ns), _slope(closes, nm), _slope(closes, nl)
    if None in (ms, mm, ml, ss, sm, sl):
        return None
    c = closes[-1]
    A = (ms > mm > ml) and c > ms and sm > 0 and sl > 0
    B = ss > 0 and sm > 0 and sl > 0 and c > max(ms, mm, ml)
    C = ss > 0 and sm > 0 and sl > 0
    return {"A": A, "B": B, "C": C, "ms": ms, "mm": mm, "ml": ml,
            "ss": ss, "sm": sm, "sl": sl, "c": c}


def one(item):
    code, name = item["code"], item["name"]
    bars = []
    for a in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception:                                # noqa: BLE001
            pass
        time.sleep(1.0 * (a + 1))
    if not bars:
        return {"code": code, "name": name, "err": "取数失败"}
    cl = [float(b["c"]) for b in bars]
    wcl = [float(b["c"]) for b in resample_weekly(bars)]
    d, w = judge(cl, "day"), judge(wcl, "week")
    out = {"code": code, "name": name, "bars_n": len(bars)}
    for k in ("A", "B", "C"):
        out[k] = bool(d and w and d[k] and w[k])
    out["day"] = d
    out["week"] = w
    return out


def main():
    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(one, TARGETS):
            res.append(r)
    json.dump(res, open("out_cn/_cyb50_abc.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    for k in ("A", "B", "C"):
        hit = [r for r in res if r.get(k)]
        print("%s 口径 双确认通过: %d 只  %s" %
              (k, len(hit), [r["name"] for r in hit]))
    print()
    print("日线单边（不看周线）通过：")
    for k in ("A", "B", "C"):
        hit = [r["name"] for r in res if (r.get("day") or {}).get(k)]
        print("  %s: %d 只 %s" % (k, len(hit), hit))
    print()
    print("三线斜率全正（日线）的票：")
    for r in res:
        d = r.get("day") or {}
        if d and d["C"]:
            w = r.get("week") or {}
            print("  %-6s %-5s 日斜率 %+.1f/%+.1f/%+.1f  收盘 %.2f  MA50/150/200 %.1f/%.1f/%.1f | 周C=%s" %
                  (r["code"], r["name"], d["ss"], d["sm"], d["sl"], d["c"],
                   d["ms"], d["mm"], d["ml"], w.get("C")))
    print("DONE %.1fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
