#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""universe_screen.py —— 「先拉全票、再筛票」防漏筛闸门（DS-18，老罗 2026-12-23 定）
====================================================================================
来历（2026-12-23 光刻机板块）：
  沿新闻/记忆零散拼名单 → 漏掉板块内不出名但标签最硬的票：
  东方嘉盛 002889（A 股唯一光刻机寄售维修保税仓）、华亚智能 003043（半导体设备精密金属件）。
  老罗原话「这两个我都没听说过」，并要求**把顺序固化到代码里，避免漏筛**；
  随后追加「美股也一样，美股票多，更容易漏筛」。

所以本模块不是「又一个选股器」，是**流程闸门**：漏一步就报错（fail-closed）。

硬流程（A 股）：
  1) pull   —— 拉东财概念板块**全部**成分（分页拉满，条数 != total 直接抛错，禁止截断当全量）；
               原始 json 落盘 references/<topic>_constituents.json（含 source/fetched_at/total/items）。
  2) screen —— 逐只冷筛（交易板/一手金额/停牌/市值）+ 技术面同批算（MA20/50/120/250、ATR%、距 60/120 日高）；
               **一手金额/市值只标注 lot_flag/cap_flag，不剔除**（老罗 2026-12-23：「不要按金额剔除，
               列出来，买不买我自己决定」）；只有停牌/无日线这类无数据才 dropped 且必须带 drop_reason。
  3) audit  —— 交付前强制对账：
                ① 交付里出现的票必须都在全样本里（不在 = 凭空/串板块 ⇒ 报错）
                ② 全样本里每只都必须有 kept/dropped 结论（没有 = 漏筛 ⇒ 报错）
                ③ dropped 必须有理由（无理由 = 假筛 ⇒ 报错）
               并输出**全样本计数**（总数/各板/kept/dropped/站上年线），报告不许只给精选名单。

硬流程（美股）：
  美股没有东财板块表 ⇒ merge_us：主题 ETF 持仓 + screener 全量 + 指数成分 三路合并去重，
  每只记录 seen_in 来源；来源 < US_MIN_SOURCES(2) 直接报错；同样跑 screen-us / audit。

用法：
  python gates/universe_screen.py pull   --bk BK0884 --topic gkj-2026-12-23
  python gates/universe_screen.py screen --file references/gkj-2026-12-23_constituents.json --max-lot 10000
  python gates/universe_screen.py audit  --file references/gkj-2026-12-23_constituents.json --delivered 301421,002889
  python gates/universe_screen.py merge-us --topic us-robotics --source ETF:BOTZ=botz.json --source screener:finviz=finviz.json
  退出码：0 通过 / 2 审计不通过（有漏筛或未知票）/ 1 参数或取数错误

被引用于：AGENTS.md §1d-5、tests/test_universe_screen.py
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))
for _p in (ROOT, os.path.join(ROOT, "gates")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

__all__ = [
    "UniverseIncomplete", "LeakageError", "MIN_ORDER_SHARES", "US_MIN_SOURCES",
    "board_of", "normalize_code", "tx_symbol", "min_order_shares", "lot_cost",
    "fetch_board_items", "fetch_tencent_bars", "save_universe", "load_universe",
    "is_suspended", "cold_filter", "tech_metrics", "screen_enrich",
    "audit_coverage", "counts_block", "merge_us_sources", "us_cold_filter",
]

# ---- 口径常量（改这里 = 改口径，必须同步 AGENTS.md §1d-5）-------------------------
MIN_ORDER_SHARES = {"科创板": 200, "创业板": 100, "主板": 100, "北交所": 100}
US_MIN_SOURCES = 2                     # 美股至少两路来源（ETF + screener/指数），防单源漏筛
EM_CLIST = "https://push2.eastmoney.com/api/qt/clist/get"
EM_FIELDS = "f12,f14,f2,f3,f5,f6,f8,f9,f20,f21,f13"
PAGE_SIZE = 100
MAX_PAGES = 60
TECH_FIELDS = ("ma20", "ma50", "ma120", "ma250", "atr_pct", "d60", "d120", "above_250")


class UniverseIncomplete(RuntimeError):
    """全样本没拉满（分页截断 / 接口返回条数 != total）——禁止当全量用。"""


class LeakageError(RuntimeError):
    """交付审计不通过：漏筛 / 未知票 / 剔除无理由。"""


# ---- 基础工具 -------------------------------------------------------------------
def normalize_code(code) -> str:
    """把 002889 / sz002889 / 002889.SZ 统一成 6 位数字；美股 ticker 统一大写。"""
    s = str(code or "").strip().upper()
    if not s:
        return ""
    if s[-3:] in (".SZ", ".SH", ".BJ"):
        s = s[:-3]
    if s[:2] in ("SZ", "SH", "BJ") and s[2:].isdigit():
        s = s[2:]
    return s


def board_of(code) -> str:
    c = normalize_code(code)
    if c.startswith("68"):
        return "科创板"
    if c.startswith(("30", "301", "302")):
        return "创业板"
    if c.startswith(("92", "8", "4")) and len(c) == 6 and not c.startswith("60"):
        return "北交所"
    return "主板"


def tx_symbol(code) -> str:
    c = normalize_code(code)
    if c.startswith("6"):
        return "sh" + c
    if c.startswith(("92", "8", "4")):
        return "bj" + c
    return "sz" + c


def min_order_shares(board: str) -> int:
    return int(MIN_ORDER_SHARES.get(board, 100))


def lot_cost(price, board="主板", shares=None) -> float | None:
    """最低一手（或该板最小申报股数）所需金额（元）。价格缺失 ⇒ None。"""
    try:
        p = float(price)
    except (TypeError, ValueError):
        return None
    if p <= 0:
        return None
    n = int(shares) if shares else min_order_shares(board)
    return round(p * n, 2)


def is_suspended(item) -> bool:
    """现价缺失/为 0、或成交额/涨跌幅缺失 ⇒ 视为停牌/无有效成交。"""
    for k in ("price", "chg"):
        v = item.get(k)
        if v is None or v == "-" or v == "":
            return True
    try:
        return float(item.get("price") or 0) <= 0
    except (TypeError, ValueError):
        return True


# ---- A 股：拉全量成分 -----------------------------------------------------------
def _num(v):
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _norm_em_item(x) -> dict:
    code = normalize_code(x.get("f12"))
    price = _num(x.get("f2"))
    return {
        "code": code,
        "name": str(x.get("f14") or "").strip(),
        "price": price,
        "chg": _num(x.get("f3")),
        "mktcap": _num(x.get("f20")),
        "pe": _num(x.get("f9")),
        "turnover": _num(x.get("f8")),
        "amount": _num(x.get("f6")),
        "board": board_of(code),
    }


def fetch_board_items(bk, page_size=PAGE_SIZE, max_pages=MAX_PAGES, fetch=None):
    """分页拉满一个东财板块的全部成分；任何截断都会抛 UniverseIncomplete。

    fetch: 注入用（离线测试替身），默认 gates.market_sentiment.fetch_json（http 优先）。
    """
    if fetch is None:
        from market_sentiment import fetch_json as fetch  # noqa: PLC0415
    bk = str(bk).strip().upper()
    if not bk.startswith("BK"):
        raise ValueError("bk 必须是 BK 开头的东财板块代码，如 BK0884")
    out, total, seen, pn = [], None, set(), 1
    while pn <= max_pages:
        url = (f"{EM_CLIST}?pn={pn}&pz={page_size}&po=1&np=1&fltt=2&invt=2"
               f"&fid=f3&fs=b:{bk}&fields={EM_FIELDS}")
        j = fetch(url)
        data = (j or {}).get("data") or {}
        if total is None:
            total = int(data.get("total") or 0)
            if total <= 0:
                raise UniverseIncomplete(f"{bk} 返回 total=0，板块无效或接口异常（禁止当全量）")
        diff = data.get("diff") or []
        if not diff:
            break
        for x in diff:
            it = _norm_em_item(x)
            if it["code"] and it["code"] not in seen:
                seen.add(it["code"])
                out.append(it)
        if len(out) >= total:
            break
        pn += 1
    if total is None or len(out) < total:
        raise UniverseIncomplete(
            f"{bk} 分页未拉满：拿到 {len(out)} / total={total}（禁止截断当全量，重试或调大 max_pages）")
    return out


def fetch_tencent_bars(code, n=300, timeout=12):
    """腾讯前复权日线，返回 [(date, open, close, high, low, vol), ...] 老→新。

    腾讯取不到/不足 20 根（北交所 bj 常见只回 1 根）⇒ 自动回退东财 http 日线（secid 前缀 1=沪, 0=深/北）。
    两路都失败才抛错——不许把「取数失败」悄悄当「无年线」。
    """
    import urllib.request
    hdr = {"User-Agent": "Mozilla/5.0"}
    c = normalize_code(code)
    sym = tx_symbol(c)
    try:
        u = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq"
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request(u, headers=hdr), timeout=timeout).read().decode("utf-8"))
        k = d["data"][sym].get("qfqday") or d["data"][sym].get("day") or []
        bars = [tuple(row[:6]) for row in k]
    except Exception:  # noqa: BLE001
        bars = []
    if len(bars) >= 20:
        return bars
    secid = ("1." if c.startswith("6") else "0.") + c
    u2 = ("http://push2his.eastmoney.com/api/qt/stock/kline/get?secid=" + secid +
          "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56&klt=101&fqt=1&end=20500101&lmt=" + str(n))
    kl, last_err = [], None
    for _ in range(3):
        try:
            d2 = json.loads(urllib.request.urlopen(
                urllib.request.Request(u2, headers=dict(hdr, Referer="https://quote.eastmoney.com/")),
                timeout=timeout).read().decode("utf-8"))
            kl = ((d2 or {}).get("data") or {}).get("klines") or []
            if kl:
                break
        except Exception as e:  # noqa: BLE001
            last_err = e
    if not kl:
        raise RuntimeError(f"{c} 日线两路均无数据（腾讯 {len(bars)} 根 / 东财 0 根 {type(last_err).__name__ if last_err else ''}）")
    return [tuple(x.split(",")[:6]) for x in kl]


# ---- 落盘 / 读取 ---------------------------------------------------------------
def save_universe(path, topic, items, source, fetched_at=None, market="cn", extra=None):
    """落盘原始/增强样本。total 永远 = len(items)，读取时强校验。"""
    payload = {
        "topic": topic,
        "market": market,
        "source": source,
        "fetched_at": fetched_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(items),
        "items": items,
    }
    if extra:
        payload.update(extra)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return path


def load_universe(path):
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    items = d.get("items")
    if not isinstance(items, list) or not items:
        raise UniverseIncomplete(f"{path} 没有 items，禁止当全量")
    total = d.get("total")
    if total is not None and int(total) != len(items):
        raise UniverseIncomplete(f"{path} total={total} 与 items={len(items)} 不一致（文件被截断）")
    for it in items:
        if not (it.get("code") or it.get("ticker")):
            raise UniverseIncomplete(f"{path} 存在无代码条目：{it}")
    return d


# ---- 冷筛（不看新闻，先按硬约束分层） --------------------------------------------
def cold_filter(items, exclude_suspended=True):
    """机械冷筛只剔「无数据」，不做偏好性剔除（老罗 2026-12-23：一手金额/市值不剔除）。"""
    kept, dropped = [], []
    for it in items:
        code = it.get("code") or it.get("ticker")
        if exclude_suspended and is_suspended(it):
            dropped.append((code, "停牌/无有效成交"))
        else:
            kept.append(it)
    return kept, dropped


# ---- 技术面（同批算，禁止只挑好看的） --------------------------------------------
def tech_metrics(closes, highs, lows):
    """全样本同批计算。样本不足 250 根 ⇒ ma250/above_250 为 None（次新无年线）。"""
    cl = [float(x) for x in closes]
    hi = [float(x) for x in highs]
    lo = [float(x) for x in lows]
    n = len(cl)
    if n == 0:
        return {k: None for k in TECH_FIELDS}

    def ma(k):
        return round(sum(cl[-k:]) / k, 3) if n >= k else None

    cur = cl[-1]
    trs = [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
           for i in range(1, n)]
    atr = sum(trs[-14:]) / min(14, len(trs)) if trs else 0.0
    m250 = ma(250)
    return {
        "ma20": ma(20), "ma50": ma(50), "ma120": ma(120), "ma250": m250,
        "atr_pct": round(atr / cur * 100, 2) if cur else None,
        "d60": round((cur / max(hi[-60:]) - 1) * 100, 2) if n >= 2 else None,
        "d120": round((cur / max(hi[-120:]) - 1) * 100, 2) if n >= 2 else None,
        "above_250": (cur > m250) if m250 else None,
        "bars": n,
    }


def screen_enrich(items, bars_provider, max_lot=None, min_mktcap=None,
                  exclude_suspended=True):
    """冷筛 + 全样本技术面写回；**金额/市值只标注、不剔除**（买不买由老罗定）。

    剔除只针对「无数据」：停牌无成交、无日线。
    max_lot / min_mktcap 仅打 `lot_flag` / `cap_flag` 标注位，status 仍是 kept。
    bars_provider(code) -> [(date, open, close, high, low, vol), ...] 或 None；
    None / 抛错 ⇒ status dropped，理由「无日线(取数失败)」——不许静默留空。
    """
    kept, dropped = cold_filter(items, exclude_suspended=exclude_suspended)
    drop_map = dict(dropped)
    out = []
    for it in items:
        it2 = dict(it)
        code = it2.get("code") or it2.get("ticker")
        if code in drop_map:
            it2["status"] = "dropped"
            it2["drop_reason"] = drop_map[code]
        else:
            it2["status"] = "kept"
            it2["drop_reason"] = ""
        # 一手金额 / 市值：只标注
        board = it2.get("board") or board_of(code)
        cost = lot_cost(it2.get("price"), board)
        it2["lot_cost"] = cost
        it2["lot_flag"] = bool(max_lot is not None and cost is not None and cost > max_lot)
        mc = it2.get("mktcap")
        it2["cap_flag"] = bool(min_mktcap is not None and isinstance(mc, (int, float))
                               and mc < min_mktcap)
        # 技术面：kept 必算
        it2["tech"] = None
        if it2["status"] == "kept":
            try:
                bars = bars_provider(code)
            except Exception as e:  # noqa: BLE001
                bars = None
                it2["drop_reason"] = f"无日线(取数失败:{type(e).__name__})"
            if bars and len(bars) >= 20:
                it2["tech"] = tech_metrics([b[2] for b in bars],
                                           [b[3] for b in bars],
                                           [b[4] for b in bars])
            else:
                it2["status"] = "dropped"
                it2["drop_reason"] = it2["drop_reason"] or "无日线(样本不足或取数失败)"
        out.append(it2)
    return out, summarize(out)


def summarize(items):
    kept = [x for x in items if x.get("status") == "kept"]
    dropped = [x for x in items if x.get("status") == "dropped"]
    by_board = {}
    for x in items:
        b = x.get("board") or "?"
        by_board[b] = by_board.get(b, 0) + 1
    above = sum(1 for x in kept if (x.get("tech") or {}).get("above_250") is True)
    with_tech = sum(1 for x in kept if x.get("tech"))
    return {
        "total": len(items),
        "kept": len(kept),
        "dropped": len(dropped),
        "by_board": by_board,
        "kept_with_tech": with_tech,
        "kept_above_250": above,
        "lot_over": sum(1 for x in kept if x.get("lot_flag")),
    }


def counts_block(summary) -> str:
    """交付必须带的全样本计数块（直接粘贴进报告，禁止只给精选名单）。"""
    boards = " / ".join(f"{k}{v}" for k, v in sorted(summary["by_board"].items(), key=lambda z: -z[1]))
    extra = f"｜一手超参考上限 {summary['lot_over']}（仅标注不剔除）" if summary.get("lot_over") else ""
    return (f"全样本 {summary['total']} 只（{boards}）｜无数据剔除 {summary['dropped']}、保留 {summary['kept']}"
            f"｜保留中已算技术面 {summary['kept_with_tech']}、站上年线 {summary['kept_above_250']}{extra}")


# ---- 交付前对账（防漏筛的核心） --------------------------------------------------
def audit_coverage(items, delivered):
    """检查交付名单是否「既不凭空、也不漏筛」。返回 (ok, errors, counts)。

    - delivered 里任何不在全样本的票 ⇒ 错误（串板块 / 记忆里的票）
    - 全样本里 status 不是 kept/dropped 的 ⇒ 错误（漏筛）
    - dropped 无 drop_reason ⇒ 错误（假筛）
    """
    errors = []
    if not items:
        errors.append("全样本为空：禁止以空样本交付")
        return False, errors, {}
    codes = {x.get("code") or x.get("ticker") for x in items}
    if any(x.get("status") not in ("kept", "dropped") for x in items):
        miss = [x.get("code") or x.get("ticker") for x in items
                if x.get("status") not in ("kept", "dropped")]
        errors.append(f"漏筛 {len(miss)} 只（无 kept/dropped 结论）：{','.join(miss[:20])}")
    fake = [x.get("code") or x.get("ticker") for x in items
            if x.get("status") == "dropped" and not str(x.get("drop_reason") or "").strip()]
    if fake:
        errors.append(f"剔除无理由 {len(fake)} 只（假筛）：{','.join(fake[:20])}")
    dl = [normalize_code(c) if not _looks_us(c) else str(c).strip().upper() for c in (delivered or [])]
    unknown = [c for c in dl if c not in codes]
    if unknown:
        errors.append(f"交付里出现全样本之外的票 {len(unknown)} 只：{','.join(unknown[:20])}")
    s = summarize(items)
    kept_codes = {x.get("code") or x.get("ticker") for x in items if x.get("status") == "kept"}
    s["delivered"] = len(set(dl))
    s["delivered_kept"] = sum(1 for c in set(dl) if c in kept_codes)
    return (not errors), errors, s


def _looks_us(code) -> bool:
    s = str(code or "").strip()
    return s.isalpha() or (s.upper() == s and any(ch.isalpha() for ch in s))


# ---- 美股：三路并集 + 去重 + 来源留痕 --------------------------------------------
def _norm_us_item(raw, source_key) -> dict:
    """raw 允许 {"ticker"/"symbol", "name", "price", "mktcap", "adv"} 等常见字段。"""
    t = str(raw.get("ticker") or raw.get("symbol") or raw.get("code") or "").strip().upper()
    return {
        "ticker": t,
        "code": t,
        "name": str(raw.get("name") or raw.get("company") or "").strip(),
        "price": _num(raw.get("price")),
        "mktcap": _num(raw.get("mktcap") or raw.get("market_cap")),
        "adv": _num(raw.get("adv") or raw.get("avg_volume") or raw.get("dollar_adv")),
        "sector": raw.get("sector") or raw.get("industry") or "",
        "seen_in": [source_key],
    }


def merge_us_sources(sources, topic="", fetched_at=None, min_sources=US_MIN_SOURCES):
    """sources: {"ETF:BOTZ": [ {...}, ... ], "screener:finviz": [...], "index:SP500": [...]}

    合并去重（按 ticker），每只保留 seen_in 来源列表；来源种类不足 min_sources ⇒ 报错。
    返回 universe payload（可直接 save_universe）。
    """
    kinds = {k.split(":")[0].lower() for k in (sources or {})}
    if len(sources or {}) < min_sources or len(kinds) < min_sources:
        raise UniverseIncomplete(
            f"美股全宇宙来源不足：{len(sources or {})} 路 / {len(kinds)} 类（需≥{min_sources} 路且跨类，"
            f"如 ETF + screener/指数），单源必然漏筛")
    merged = {}
    for src, rows in sources.items():
        if not rows:
            raise UniverseIncomplete(f"来源 {src} 为空，禁止混充全量")
        for raw in rows:
            it = _norm_us_item(raw, src)
            t = it["ticker"]
            if not t:
                continue
            if t in merged:
                if src not in merged[t]["seen_in"]:
                    merged[t]["seen_in"].append(src)
                for k in ("price", "mktcap", "adv", "name", "sector"):
                    if merged[t].get(k) in (None, "", 0) and it.get(k) not in (None, "", 0):
                        merged[t][k] = it[k]
            else:
                merged[t] = it
    items = sorted(merged.values(), key=lambda z: z["ticker"])
    return {
        "topic": topic, "market": "us",
        "sources": list(sources.keys()),
        "fetched_at": fetched_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(items), "items": items,
    }


def us_cold_filter(items, min_adv=None, min_price=None, min_mktcap=None):
    """美股冷筛：**只标注 flags，不剔除**（老罗：列出来，买不买自己决定）。"""
    out = []
    for it in items:
        it2 = dict(it)
        flags = []
        if min_adv is not None and it.get("adv") is not None and it["adv"] < min_adv:
            flags.append(f"ADV {it['adv']:,.0f} < 参考 {min_adv:,.0f}")
        if min_price is not None and it.get("price") is not None and it["price"] < min_price:
            flags.append(f"股价 {it['price']} < 参考 {min_price}")
        if min_mktcap is not None and it.get("mktcap") is not None and it["mktcap"] < min_mktcap:
            flags.append(f"市值 {it['mktcap']:,.0f} < 参考 {min_mktcap:,.0f}")
        it2["flags"] = flags
        out.append(it2)
    return out


# ---- CLI -----------------------------------------------------------------------
def _cmd_pull(args):
    from market_sentiment import fetch_json  # noqa: PLC0415
    items = fetch_board_items(args.bk, fetch=fetch_json)
    path = args.out or os.path.join("references", f"{args.topic}_constituents.json")
    save_universe(path, args.topic, items, source=f"eastmoney clist fs=b:{args.bk}",
                  extra={"bk": args.bk})
    print(f"拉取 {args.bk} 全量 {len(items)} 只 → {path}")
    by = {}
    for x in items:
        by[x["board"]] = by.get(x["board"], 0) + 1
    print("全样本计数：" + " / ".join(f"{k}{v}" for k, v in sorted(by.items(), key=lambda z: -z[1])))
    return 0


def _cmd_screen(args):
    d = load_universe(args.file)
    items = d["items"]
    bars = (lambda code: fetch_tencent_bars(code, args.bars_n)) if not args.no_net else (lambda code: None)
    items2, s = screen_enrich(items, bars, max_lot=args.max_lot, min_mktcap=args.min_mktcap)
    d["items"] = items2
    d["total"] = len(items2)
    d["screened_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    d["counts"] = s
    with open(args.file, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    print("代码    名称        板     现价    涨%    一手金额   status   ATR%   vs年线  距60高  标注")
    for x in sorted(items2, key=lambda z: -(z.get("chg") or -999)):
        t = x.get("tech") or {}
        ab = t.get("above_250")
        flag = ("一手超参考上限 " if x.get("lot_flag") else "")
        print(f"{x['code']:<7}{x['name']:<10}{x.get('board',''):<5}"
              f"{str(x.get('price')):>7}{str(x.get('chg')):>7}"
              f"{str(x.get('lot_cost')):>10}"
              f"  {x.get('status'):<7}{(t.get('atr_pct') if t.get('atr_pct') is not None else '-'):>6}"
              f"{('站上' if ab else ('年线下' if ab is False else '无年线')):>7}"
              f"{(t.get('d60') if t.get('d60') is not None else '-'):>7}  {flag}")
    print(counts_block(s))
    for x in items2:
        if x.get("status") == "dropped":
            print(f"  剔除 {x['code']} {x.get('name','')}：{x.get('drop_reason')}")
    return 0


def _cmd_audit(args):
    d = load_universe(args.file)
    delivered = [c.strip() for c in str(args.delivered or "").replace(" ", ",").split(",") if c.strip()]
    ok, errors, s = audit_coverage(d["items"], delivered)
    if s:
        print(counts_block(summarize(d["items"])))
        print(f"交付名单 {args.delivered} | 其中冷筛保留 {s.get('delivered_kept')} 只")
    if not ok:
        print("AUDIT FAIL:")
        for e in errors:
            print(" -", e)
        return 2
    print("AUDIT PASS：交付票全在全样本内、全样本无漏筛、剔除均有理由")
    return 0


def _cmd_merge_us(args):
    sources = {}
    for spec in args.source:
        key, _, path = spec.partition("=")
        with open(path, "r", encoding="utf-8") as f:
            rows = json.load(f)
        if isinstance(rows, dict):
            rows = rows.get("items") or []
        sources[key] = rows
    payload = merge_us_sources(sources, topic=args.topic)
    path = args.out or os.path.join("references", f"{args.topic}_constituents.json")
    save_universe(path, args.topic, payload["items"], source=",".join(payload["sources"]),
                  market="us", extra={"sources": payload["sources"]})
    print(f"美股并集 {len(payload['items'])} 只（{len(payload['sources'])} 路来源）→ {path}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="先拉全票再筛票 · 防漏筛闸门")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("pull", help="拉东财板块全量成分并落盘")
    p1.add_argument("--bk", required=True)
    p1.add_argument("--topic", required=True)
    p1.add_argument("--out")
    p1.set_defaults(func=_cmd_pull)

    p2 = sub.add_parser("screen", help="冷筛 + 全样本技术面同批算")
    p2.add_argument("--file", required=True)
    p2.add_argument("--max-lot", type=float)
    p2.add_argument("--min-mktcap", type=float)
    p2.add_argument("--bars-n", type=int, default=300)
    p2.add_argument("--no-net", action="store_true", help="不取日线（仅验证冷筛/流程）")
    p2.set_defaults(func=_cmd_screen)

    p3 = sub.add_parser("audit", help="交付前对账：未知票/漏筛/无理由剔除")
    p3.add_argument("--file", required=True)
    p3.add_argument("--delivered", default="", help="交付名单，逗号分隔")
    p3.set_defaults(func=_cmd_audit)

    p4 = sub.add_parser("merge-us", help="美股多来源并集（ETF+screener+指数）")
    p4.add_argument("--topic", required=True)
    p4.add_argument("--source", action="append", required=True, help="KIND:NAME=path.json")
    p4.add_argument("--out")
    p4.set_defaults(func=_cmd_merge_us)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (UniverseIncomplete, LeakageError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
