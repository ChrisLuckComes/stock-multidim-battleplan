#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""evidence_policy.py —— 外部事实 / 概念映射证据的「时效 + 等级」闸（DS-17 代码化）
====================================================================================
来历（2026-12-21 新凯来映射，老罗拿 ChatGPT 复核结果打脸）：
  把国力电子写成「多次来确认良率、无订单」、强瑞技术归「仅财经梳理」。
  实际：国力 e互动 2026-12-01「高可靠真空电容器已批量导入新凯来等设备厂商，
  目前处于批量稳定交付进程中」；强瑞 2024 年报「新凯来核心供应商之一」。
  病根三条：① 搜 query 没带时间过滤 ② 信了记忆里 2025-10 的旧口径
  ③ 看到第一页像答案就停（确认偏误）。
  ⇒ 本模块把「每条证据必须带来源等级 + 证据日期，超期即待复核」写成可执行代码，
    不再只靠对话记忆（换电脑/新会话就丢）。

口径（三件事，写死）：
  1) 等级 grade_of(source)：
       1 = 公司原文（互动易 / e互动 / 公告 / 年报 / 定增预案 / 招股书）
       2 = 机构调研 / 投关活动记录表 / 业绩说明会
       3 = 媒体转述 / 券商研报（引述公司口径）
       4 = 财经号梳理 / 博客 / 传闻
     只有 grade==1 才可进 S/A 档；2 → A/B；3 → B；4 → 仅 D 档线索。
     未识别的来源类型 ⇒ 按 4 处理（fail-closed，不静默当实锤）。
  2) 时效：证据日期距今 > MAX_AGE_DAYS(90) 自然日 ⇒ stale，标「待复核」，不得当结论。
     日期缺失 / 非法 / 晚于今天 ⇒ fail-closed（stale=True 并给出理由）。
  3) 查询契约（REQUIRED_QUERY_*，给脚本/工具拼 query 用）：
     每票单独搜；必带时间过滤（WebSearch freshness 取 m1~m3，或 query 写明年份/「最新」）；
     先看最近 1~3 个月，再补历史，按时间倒序；优先站点见 AUTHORITATIVE_HOSTS。

用法：
  python gates/evidence_policy.py --file evidence.json          # [{sym, claim, source, date, source_type?}]
  python gates/evidence_policy.py --self-test                   # 内置样例（默认 today=2026-12-21）
  python gates/evidence_policy.py --file x.json --today 2026-12-21
  退出码：0 全部通过 / 2 存在 stale（需重查）或弱来源 / 1 参数缺失

被引用于：AGENTS.md §1d-4、references/xinkailai-chain.md、tests/test_evidence_policy.py
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

# ---- 可调常量（改这里就是改口径）------------------------------------------------
MAX_AGE_DAYS = 90

# 查询契约：工具/脚本拼 query 时照抄，禁止裸 query（不带时间）
QUERY_FRESHNESS = ("m1", "m3")          # WebSearch freshness 首选最近 1 个月，其次 3 个月
QUERY_HINTS = ("2026", "最新", "回复", "互动")  # query 里至少带其一，或用 freshness 过滤
AUTHORITATIVE_HOSTS = (
    "irm.cninfo.com.cn",    # 深交所互动易
    "sns.sseinfo.com",      # 上证 e 互动
    "cninfo.com.cn",        # 巨潮（公告/年报）
    "sse.com.cn",           # 上交所公告
    "szse.cn",              # 深交所公告
)

SOURCE_GRADE = {
    # 1 公司原文
    "official": 1, "announcement": 1, "annual_report": 1, "irm": 1,
    "e_interaction": 1, "prospectus": 1, "company_statement": 1,
    # 2 机构调研
    "survey": 2, "ir_record": 2,
    # 3 媒体 / 研报
    "media": 3, "research": 3, "broker": 3,
    # 4 财经号 / 传闻
    "blog": 4, "rumor": 4, "third_party": 4,
}
GRADE_CN = {1: "公司原文", 2: "机构调研", 3: "媒体/研报", 4: "财经号梳理/传闻"}
TIER_MAX = {1: "S/A", 2: "A/B", 3: "B", 4: "D"}

_KW_GRADE = (
    (1, ("互动易", "e互动", "e_interaction", "irm", "公告", "年报", "预案", "招股",
         "official", "announcement", "annual")),
    (2, ("调研", "记录表", "说明会", "survey", "ir_record")),
    (3, ("研报", "券商", "媒体", "新闻", "转载", "research", "broker", "media")),
    (4, ("博客", "财富号", "梳理", "传闻", "雪球", "股吧", "blog", "rumor")),
)


def grade_of(source):
    """来源等级 1~4（1=公司原文 … 4=财经号/传闻）。未识别 ⇒ 4（保守）。"""
    s = str(source or "").strip().lower()
    if not s:
        return 4
    if s in SOURCE_GRADE:
        return SOURCE_GRADE[s]
    for g, kws in _KW_GRADE:
        if any(k in s for k in kws):
            return g
    return 4


def _as_date(v):
    if isinstance(v, datetime.date):
        return v
    try:
        return datetime.date.fromisoformat(str(v).strip()[:10])
    except (ValueError, TypeError):
        return None


def age_days(date_str, today=None):
    """证据日期距今自然日数；日期非法 ⇒ None。today 缺省=系统当天。"""
    d = _as_date(date_str)
    t = _as_date(today) if today is not None else datetime.date.today()
    if d is None or t is None:
        return None
    return (t - d).days


def check_one(ev, today=None):
    """检查单条证据。返回 dict：grade / age_days / stale / need_recheck / max_tier / reasons。"""
    sym = str(ev.get("sym") or ev.get("code") or "").strip()
    stype = ev.get("source_type") or ev.get("source") or ev.get("src") or ""
    grade = grade_of(stype)
    age = age_days(ev.get("date"), today)
    reasons = []
    stale = False
    if age is None:
        stale = True
        reasons.append("证据日期缺失/非法 ⇒ fail-closed，待复核")
    elif age < 0:
        stale = True
        reasons.append("证据日期 %s 晚于今天 ⇒ 日期可疑，待复核" % str(ev.get("date"))[:10])
    elif age > MAX_AGE_DAYS:
        stale = True
        reasons.append("距今 %d 天 > %d 天 ⇒ 待复核，不得当结论" % (age, MAX_AGE_DAYS))
    if grade >= 3:
        reasons.append("来源等级 %d(%s) ⇒ 最高只能进 %s 档，不得当 S/A 实锤"
                       % (grade, GRADE_CN[grade], TIER_MAX[grade]))
    return {
        "sym": sym,
        "claim": str(ev.get("claim") or ""),
        "source": str(ev.get("source") or ""),
        "date": str(ev.get("date") or "")[:10],
        "grade": grade,
        "grade_cn": GRADE_CN[grade],
        "age_days": age,
        "stale": stale,
        "need_recheck": stale,
        "max_tier": TIER_MAX[grade],
        "reasons": reasons,
    }


def check_table(rows, today=None):
    """批量检查。返回 {n, stale, weak, ok, items}。"""
    items = [check_one(r, today) for r in (rows or [])]
    stale = sum(1 for i in items if i["stale"])
    weak = sum(1 for i in items if i["grade"] >= 3)
    return {"n": len(items), "stale": stale, "weak": weak,
            "ok": stale == 0, "items": items}


def format_report(res):
    lines = []
    for it in res["items"]:
        tag = "STALE" if it["stale"] else "OK"
        age = "?" if it["age_days"] is None else "%dd" % it["age_days"]
        lines.append("[%s] %s grade=%d(%s) age=%s 最高档=%s | %s"
                     % (tag, it["sym"] or "-", it["grade"], it["grade_cn"], age,
                        it["max_tier"], it["claim"][:40]))
        for r in it["reasons"]:
            lines.append("        · " + r)
    lines.append("合计 %d 条｜待复核 %d 条｜弱来源 %d 条" % (res["n"], res["stale"], res["weak"]))
    return "\n".join(lines)


SELF_TEST_ROWS = [
    {"sym": "688103 国力电子", "claim": "高可靠真空电容器已批量导入新凯来等设备厂商，批量稳定交付中",
     "source": "e互动 2026-12-01", "source_type": "e互动", "date": "2026-12-01"},
    {"sym": "603690 至纯科技", "claim": "与深圳新凯来多年保持合作（产品不明）",
     "source": "互动易 2025-04-01", "source_type": "互动易", "date": "2025-04-01"},
    {"sym": "605588 冠石科技", "claim": "SAQP 协同（传闻）",
     "source": "财富号梳理", "source_type": "blog", "date": "2026-12-18"},
    {"sym": "000000 无日期样例", "claim": "缺日期 fail-closed",
     "source": "互动易", "source_type": "互动易", "date": ""},
]


def main(argv=None):
    ap = argparse.ArgumentParser(description="外部事实/概念映射证据的时效+等级检查（DS-17）")
    ap.add_argument("--file", help="JSON 数组文件：[{sym, claim, source, date, source_type?}]")
    ap.add_argument("--today", help="覆盖当天日期 YYYY-MM-DD（默认系统日期）")
    ap.add_argument("--self-test", action="store_true", help="用内置样例跑一遍")
    args = ap.parse_args(argv)

    if args.self_test:
        res = check_table(SELF_TEST_ROWS, today=args.today or "2026-12-21")
        print(format_report(res))
        return 0 if res["ok"] else 2

    if not args.file:
        ap.print_help()
        return 1
    if not os.path.exists(args.file):
        print("找不到文件：%s" % args.file)
        return 1
    with open(args.file, "r", encoding="utf-8") as f:
        rows = json.load(f)
    if isinstance(rows, dict):
        rows = rows.get("evidence") or rows.get("items") or []
    res = check_table(rows, today=args.today)
    print(format_report(res))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
