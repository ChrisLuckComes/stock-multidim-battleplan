# -*- coding: utf-8 -*-
"""科创板三个池 · 威科夫 + 均线生命周期（P1/P2 分级）筛选。

池口径：
  K50    = 科创50 成分股（国证样本股文件 399673，50 只）
  SEMI   = 科创板半导体全产业链（设计/制造/封测/设备/材料/EDA/IP）
  EQUIP  = 其中「半导体设备 + 关键零部件 + 量测/测试 + 材料」

⚑ 分级来自老罗 2026-12-01 追加：「多头排列不做严格要求，区分优先级，
  在均线之上就可做，优先级次于多头排列」⇒ P1 多头排列 ×1.0 / P2 价在均线上 ×0.6。
⚑ 板块 RS 不参与（本轮无板块横截面数据），只出 威科夫 + 均线 两条。
"""
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, ".")

from gates.ma_lifecycle import classify                       # noqa: E402
from gates.wyckoff_stage import fetch_bars, stage_of          # noqa: E402

# ── 设备 + 关键零部件 + 量测/测试 ────────────────────────────────────────
SEMI_EQUIP = [
    "688012", "688072", "688082", "688120", "688361", "688037", "688147",
    "688652", "688729", "688383", "688627", "688409", "688596", "688605",
    "688630", "688700", "688200", "688809", "688808", "688328", "688003",
    "688400", "688686", "688610", "688170", "688025", "688291", "688757",
    "688372", "688135", "688112", "688337", "688628", "688001",
]
# ── 半导体材料（硅片/电子特气/光刻胶/掩模/封装材料/CMP 材料）───────────
SEMI_MAT = [
    "688126", "688233", "688432", "688584", "688783", "688019", "688549",
    "688545", "688268", "688106", "688548", "688146", "688603", "688720",
    "688727", "688721", "688138", "688401", "688535", "688035", "688733",
]
# ── 设计（SoC/模拟/射频/CIS/存储/功率/MCU/CPU-GPU/光芯片/EDA/IP）────────
SEMI_DESIGN = [
    "688008", "688110", "688123", "688141", "688153", "688173", "688209",
    "688213", "688220", "688230", "688252", "688256", "688259", "688261",
    "688262", "688279", "688286", "688325", "688332", "688368", "688380",
    "688381", "688385", "688391", "688416", "688458", "688484", "688486",
    "688508", "688511", "688512", "688515", "688521", "688536", "688582",
    "688589", "688591", "688593", "688595", "688601", "688608", "688620",
    "688699", "688702", "688709", "688711", "688728", "688766", "688781",
    "688790", "688798", "688807", "688049", "688018", "688099", "688107",
    "688130", "688206", "688041", "688047", "688048", "688795", "688801",
    "688802", "688498", "688313", "688167", "688270", "688439",
]
# ── 制造（代工/IDM）────────────────────────────────────────────────────
SEMI_FAB = ["688981", "688347", "688249", "688469", "688396", "688172"]
# ── 封测 ───────────────────────────────────────────────────────────────
SEMI_PKG = ["688362", "688403", "688352"]

SEMI_ALL = sorted(set(SEMI_EQUIP + SEMI_MAT + SEMI_DESIGN + SEMI_FAB + SEMI_PKG))
EQUIP_ALL = sorted(set(SEMI_EQUIP + SEMI_MAT))

LISTS = json.load(open("out_cn/_kcb_lists.json", encoding="utf-8"))
NAMES = {c: n for c, n, *_ in LISTS["kcb"]}
K50 = [c for c, *_ in LISTS["k50"]]
UNIVERSE = sorted(set(SEMI_ALL) | set(K50))


def _ma(cl, n):
    return sum(cl[-n:]) / n if len(cl) >= n else None


def one(code):
    name = NAMES.get(code, code)
    out = {"code": code, "name": name,
           "in_semi": code in SEMI_ALL, "in_equip": code in EQUIP_ALL,
           "in_k50": code in K50}
    bars = []
    for attempt in range(3):
        try:
            bars = fetch_bars(code, n=640)
            if bars:
                break
        except Exception as e:                     # noqa: BLE001
            out["err"] = repr(e)[:60]
        time.sleep(1.0 * (attempt + 1))
    if not bars:
        out["fail"] = "取数失败"
        return out

    life = classify(bars, sym=code)
    d, w = life.get("day") or {}, life.get("week") or {}
    out.update({
        "tier": life.get("tier"), "tier_cn": life.get("tier_cn"),
        "allow_long": life.get("allow_long"), "size_scale": life.get("size_scale"),
        "life_verdict": life.get("verdict"),
        "day": d.get("stage"), "week": w.get("stage"),
        "day_cn": d.get("stage_cn"), "week_cn": w.get("stage_cn"),
        "close": d.get("close"),
        "ma50": d.get("ma_short"), "ma150": d.get("ma_mid"), "ma200": d.get("ma_long"),
        "s150": d.get("slope_mid"), "s200": d.get("slope_long"), "s50": d.get("slope_short"),
        "w_close": w.get("close"),
        "w_ma10": w.get("ma_short"), "w_ma30": w.get("ma_mid"), "w_ma40": w.get("ma_long"),
        "ws30": w.get("slope_mid"), "ws40": w.get("slope_long"),
        "above_day": d.get("above_short"), "above_week": w.get("above_short"),
    })
    try:
        wy = stage_of(bars, code=code, name=name)
        out["wy"] = wy.get("stage")
        out["wy_cn"] = wy.get("stage_cn")
    except Exception as e:                         # noqa: BLE001
        out["wy"] = "unknown"
        out["wy_cn"] = "计算失败:%s" % (repr(e)[:40],)

    cl = [float(x["c"]) for x in bars]
    hi = [float(x["h"]) for x in bars]
    lo = [float(x["l"]) for x in bars]
    c = cl[-1]
    out["dev20"] = (c / _ma(cl, 20) - 1) * 100
    out["fromlo60"] = (c / min(lo[-60:]) - 1) * 100
    out["pos250"] = ((c - min(lo[-250:])) / (max(hi[-250:]) - min(lo[-250:])) * 100
                     if max(hi[-250:]) > min(lo[-250:]) else 0.0)
    v20 = sum(float(x["v"]) for x in bars[-21:-1]) / 20
    out["vr"] = (float(bars[-1]["v"]) / v20) if v20 else 0.0
    out["last_date"] = bars[-1]["d"]
    # 距 P1 还差：MA50 需上穿 MA150 的涨幅%（正数=还差多少）
    if out["ma50"] and out["ma150"] and out["ma50"] < out["ma150"]:
        out["gap_p1"] = (out["ma150"] / out["ma50"] - 1) * 100
    else:
        out["gap_p1"] = 0.0
    return out


def main():
    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        for r in ex.map(one, UNIVERSE):
            res.append(r)
            print("...", r["code"], r["name"], r.get("tier"), r.get("wy"),
                  flush=True)
    json.dump(res, open("out_cn/_semi_gate_v2.json", "w", encoding="utf-8"),
              ensure_ascii=False)
    print("DONE %d 只  %.1fs" % (len(res), time.time() - t0))


if __name__ == "__main__":
    main()
