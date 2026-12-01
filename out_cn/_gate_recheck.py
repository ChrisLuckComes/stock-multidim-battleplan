# -*- coding: utf-8 -*-
"""重算三池闸门结论（不改判据、不重取数）——只把 `entry_gate.judge` 换新版跑一遍。

背景：2026-12-01 20:55 老罗「markdown 也可以走均线系统判断」⇒ `WY_NEUTRAL`
加入 markdown。威科夫阶段与均线分层都来自 `_semi_gate_v2.json`（原始字段未变），
所以无需重新联网，只需重跑合成层，保证「改一条判据 → 名单怎么变」可追溯。

读 `out_cn/_semi_gate_v2.json` → 写 `out_cn/_gate_recheck.json`
"""
import io
import json
import sys
from collections import Counter

sys.path.insert(0, ".")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from gates.entry_gate import judge, summary_line          # noqa: E402

RS_PASS = {"verdict": "pass", "tier_cn": "板块前列（本轮未接横截面）",
           "sector": "-", "rank": "-", "n_ranked": "-", "pct": 1.0,
           "action_cn": "可做"}


def life_of(r):
    """从 v2 原始字段还原 classify() 的必要部分（judge 只读这几个键）。"""
    if r.get("tier") is None:
        return {"ok": False, "allow_long": False, "stage": None, "tier": None,
                "day": {"stage_cn": None}, "week": {"stage_cn": None}}
    return {
        "ok": r.get("life_verdict") != "unknown",
        "allow_long": r.get("allow_long"),
        "stage": r.get("life_verdict"),
        "tier": r.get("tier"),
        "day": {"stage_cn": r.get("day_cn")},
        "week": {"stage_cn": r.get("week_cn")},
    }


def main():
    rows = json.load(open("out_cn/_semi_gate_v2.json", encoding="utf-8"))
    out = []
    for r in rows:
        if r.get("fail"):
            continue
        g = judge(RS_PASS, {"stage": r.get("wy"), "stage_cn": r.get("wy_cn")}, life_of(r))
        out.append({**r, "v": g["verdict"], "vl": summary_line(g),
                    "reason": g["reason_cn"], "v_old": r.get("v")})
    json.dump(out, open("out_cn/_gate_recheck.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=0)

    c = Counter(x["v"] for x in out)
    print("总数 %d ⇒ pass %d / deny %d / unknown %d"
          % (len(out), c["pass"], c["deny"], c["unknown"]))
    print()
    print("== 相对旧口径（markdown=unknown）新增/减少的 pass ==")
    for x in out:
        if x["v"] == "pass" and x.get("v_old") not in (None, "pass"):
            print("  + %s %-6s P%s 威%s 距MA50%+5.1f%% 距低%+5.1f%%  %s"
                  % (x["code"], x["name"], x["tier"], x["wy_cn"],
                     x["close"] / x["ma50"] * 100 - 100, x["fromlo60"], x["vl"]))
    for x in out:
        if x["v"] != "pass" and x.get("v_old") == "pass":
            print("  - %s %-6s %s" % (x["code"], x["name"], x["vl"]))
    print()
    print("== 全部 pass（按 tier 升序、距 MA50 升序）==")
    for x in sorted([y for y in out if y["v"] == "pass"],
                    key=lambda y: (y["tier"] or 9, y["close"] / y["ma50"])):
        print("  %s %-6s P%s %-16s 收%7.2f 距MA50%+5.1f%% 距低%+5.1f%% pos%4.1f%% 量比%.2f"
              % (x["code"], x["name"], x["tier"], x["vl"], x["close"],
                 x["close"] / x["ma50"] * 100 - 100, x["fromlo60"], x["pos250"], x["vr"]))


if __name__ == "__main__":
    main()
