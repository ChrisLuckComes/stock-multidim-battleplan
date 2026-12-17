# -*- coding: utf-8 -*-
"""同花顺金融数据（fuyao.aicubes.cn）REST 客户端 + A 股日线兜底源。

接口契约（官方文档：https://github.com/Hithink-Tech-Org/Financial-API）：
  * Base URL   https://fuyao.aicubes.cn
  * 认证       HTTP Header `X-api-key: <HITHINK_FINANCE_API_KEY>`
  * 成功判断   HTTP 200 且响应信封 `code == 0`（`{code, message, request_id, data}`）
  * 只读公开数据；「端内专用」能力（资金流向 / 筹码形态 / 高频动向等）Key 无权限，
    本模块不提供，也不需要。

密钥：写在本机 `.env.local`（已 gitignore）的 `HITHINK_FINANCE_API_KEY`，绝不入库、
不打印；也支持进程环境变量覆盖（优先级 env > .env.local > .env，与 account_config 同）。

用途：
  1. 单独取数（CLI / 函数）：行情快照、日 K、标的检索、估值快照、涨停池 / 连板天梯。
  2. `bars_source.ash_bars` 的兜底源：sina 返回空时、且开关 `ASH_HITHINK_FALLBACK`
     （默认开，但无 key 时自动不启用）调用 `daily_ash`。
     ⚑ 口径：日 K 默认 `adjust="none"` 不复权，与 sina 主力 / baostock 兜底同口径；
     volume 单位为「股」，与 sina 一致，无需换算。

用法（CLI 冒烟）：
    python hithink_api.py ping
    python hithink_api.py quote 600519 000001
    python hithink_api.py kline 600519 --start 2026-06-01 --end 2026-12-17 --adjust none
    python hithink_api.py search 茅台 --limit 5
    python hithink_api.py valuation 600519.SH,000001.SZ
    python hithink_api.py limit-up --size 20
    python hithink_api.py ladder
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE_URL = os.environ.get("HITHINK_BASE_URL") or "https://fuyao.aicubes.cn"
ENV_KEY = "HITHINK_FINANCE_API_KEY"
ENV_FALLBACK = "ASH_HITHINK_FALLBACK"

TIMEOUT = 20.0
RETRIES = 3
# 契约：4001 限流、5xxx 服务端/上游异常 可退避重试；1xxx / 2xxx / 3xxx 是调用方可修错误，不重试
_RETRY_CODES = (4001, 5001, 5002, 5003)

_TZ = dt.timezone(dt.timedelta(hours=8))     # 接口日期与窗口按 Asia/Shanghai 解释

# 错误码中文说明（见官方文档「错误处理」表）
_CODE_MEANING = {
    1001: "缺少必填参数",
    1002: "参数格式无效",
    1003: "参数超出范围",
    1004: "参数冲突",
    2001: "未认证（缺少 X-api-key）",
    2003: "无权限或 Key 无效",
    2004: "当前凭据未获该能力授权",
    3001: "标的不存在",
    3002: "数据尚未准备",
    3004: "目标类型不支持该能力",
    4001: "限流",
    5001: "服务端异常",
    5002: "上游超时",
    5003: "上游异常",
}


class HithinkError(RuntimeError):
    """同花顺接口错误（业务码非 0、缺 key 或网络失败）。"""

    def __init__(self, code, message="", request_id=None, path=None):
        self.code = code
        self.message = message or _CODE_MEANING.get(code, "")
        self.request_id = request_id
        self.path = path
        tip = _CODE_MEANING.get(code)
        msg = "同花顺接口错误 code=%s%s" % (code, ("（%s）" % tip) if tip and tip not in self.message else "")
        if self.message:
            msg += "：%s" % self.message
        if request_id:
            msg += " [request_id=%s]" % request_id
        if path:
            msg += " (%s)" % path
        super().__init__(msg)

    @property
    def retryable(self):
        return self.code in _RETRY_CODES or self.code == -1


# ─────────────────────────── 密钥 / 请求 ───────────────────────────
def _load_key():
    """读 HITHINK_FINANCE_API_KEY：进程 env → .env.local → .env（经 account_config 加载）。"""
    key = os.environ.get(ENV_KEY)
    if not key:
        try:
            import account_config
            account_config.load_account_config(dotenv=True)   # 把 .env.local/.env 注入 os.environ
        except Exception:
            pass
        key = os.environ.get(ENV_KEY)
    return (key or "").strip()


def has_key():
    return bool(_load_key())


def _get_json(path, params):
    qs = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = BASE_URL.rstrip("/") + path + ("?" + qs if qs else "")
    headers = {"X-api-key": _load_key(), "User-Agent": "stock-multidim-battleplan/hithink"}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = r.read().decode("utf-8", "replace")
    return json.loads(body)


def request(path, params=None, *, retries=RETRIES, sleep=time.sleep):
    """GET 一个接口，返回信封里的 `data`。业务码非 0 抛 HithinkError；可重试码退避重试。"""
    if not _load_key():
        raise HithinkError(2001, "缺少 %s，请写入仓库根 .env.local（已 gitignore）" % ENV_KEY, path=path)
    last = None
    for attempt in range(max(1, int(retries))):
        try:
            env = _get_json(path, params)
        except HithinkError:
            raise
        except Exception as e:                      # 网络错误 / 非 JSON → 可重试
            last = HithinkError(-1, "%s: %s" % (type(e).__name__, e), path=path)
            if attempt + 1 < retries:
                sleep(0.4 * (2 ** attempt))
                continue
            raise last
        code = env.get("code")
        if code == 0:
            return env.get("data") if env.get("data") is not None else {}
        err = HithinkError(code, env.get("message"), env.get("request_id"), path)
        if code in _RETRY_CODES and attempt + 1 < retries:
            last = err
            sleep(0.4 * (2 ** attempt))
            continue
        raise err
    raise last if last else HithinkError(-1, "请求失败", path=path)


# ─────────────────────────── 代码 / 日期工具 ───────────────────────────
def thscode(code):
    """任意写法 → 同花顺完整代码（如 600519 → 600519.SH，sh000001 → 000001.SH）。

    带后缀（600519.SH / 000001.sz）原样规范化；带前缀（sh600519 / sz000001 / bj920522）
    按前缀；裸 6 位走 `ash_market.split_code`（北交所 920/8xx/43 判 bj），
    另补 5 开头沪市基金（split_code 对 5 开头会判 sz，同花顺应为 .SH）。
    """
    raw = str(code).strip().upper()
    if "." in raw:
        t, ex = raw.rsplit(".", 1)
        if len(t) == 6 and t.isdigit() and ex in ("SH", "SZ", "BJ"):
            return "%s.%s" % (t, ex)
    low = str(code).strip().lower()
    if len(low) == 6 and low.isdigit() and low.startswith("5"):
        return "%s.SH" % low
    import ash_market
    m, d = ash_market.split_code(code)
    return "%s.%s" % (d, {"sh": "SH", "sz": "SZ", "bj": "BJ"}[m])


def _to_ms(value, *, end=False):
    """'YYYY-MM-DD' / date / datetime / 13位毫秒戳 → 毫秒戳（日期按上海时区零点，end=True 取当日 23:59:59.999）。"""
    if isinstance(value, (int, float)):
        v = int(value)
        if v < 10 ** 11:            # 传进来的是秒
            v *= 1000
        return v
    if isinstance(value, dt.datetime):
        d = value.astimezone(_TZ).date() if value.tzinfo else value.date()
    elif isinstance(value, dt.date):
        d = value
    else:
        s = str(value).strip()
        if s.isdigit() and len(s) >= 10:
            return _to_ms(int(s), end=end)
        s = s[:10]
        d = dt.datetime.strptime(s, "%Y-%m-%d").date()
    if end:
        t = dt.datetime(d.year, d.month, d.day, 23, 59, 59, 999000, tzinfo=_TZ)
    else:
        t = dt.datetime(d.year, d.month, d.day, tzinfo=_TZ)
    return int(t.timestamp() * 1000)


def _ms_to_date(ms):
    return dt.datetime.fromtimestamp(int(ms) / 1000.0, _TZ).date().isoformat()


def _ms_to_dt(ms):
    return dt.datetime.fromtimestamp(int(ms) / 1000.0, _TZ).strftime("%Y-%m-%d %H:%M:%S") if ms else None


# ─────────────────────────── 行情 ───────────────────────────
def snapshot(codes):
    """行情快照（原始 item 列表，字段见官方 prices-snapshot）。按入参顺序分批（每批 ≤100）。"""
    tcs = [thscode(c) for c in codes]
    out = []
    for i in range(0, len(tcs), 100):
        chunk = tcs[i:i + 100]
        data = request("/api/a-share/prices/snapshot", {"thscodes": ",".join(chunk)})
        out.extend(data.get("item") or [])
    return out


def _norm_quote(it):
    return {
        "ticker": it.get("ticker"),
        "market": "ASH",
        "name": it.get("name") or "",
        "spot": it.get("last_price"),
        "prev_close": it.get("prev_price"),
        "open": it.get("open_price"),
        "high": it.get("high_price"),
        "low": it.get("low_price"),
        "volume": it.get("volume"),
        "turnover": it.get("turnover"),
        "change_pct": it.get("price_change_ratio_pct"),
        "change": it.get("price_change"),
        "thscode": it.get("thscode"),
        "source": "hithink",
    }


def quote(code):
    """单只行情快照 → 项目统一 quote 口径（与 fetch_market.fetch_ash 字段名对齐）。"""
    items = snapshot([code])
    if not items:
        raise HithinkError(3001, "无行情快照：%s" % code)
    return _norm_quote(items[0])


def _to_bars(items):
    bars = []
    for it in items or []:
        try:
            bars.append({
                "d": _ms_to_date(it["date_ms"]),
                "o": float(it["open_price"]),
                "h": float(it["high_price"]),
                "l": float(it["low_price"]),
                "c": float(it["close_price"]),
                "v": float(it["volume"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    bars.sort(key=lambda b: b["d"])
    return bars


def kline(code, start, end=None, *, adjust="none", interval="1d"):
    """单只历史日 K → 项目 bars 口径 `[{d,o,h,l,c,v}]`（旧→新，volume 单位股）。

    adjust：`none` 不复权（默认，与 sina 主力 / baostock 兜底同口径）/ `forward` 前复权 /
    `backward` 后复权。窗口跨度上限 10 年。
    """
    end = end or dt.datetime.now(_TZ).date()
    data = request("/api/a-share/prices/historical", {
        "thscode": thscode(code),
        "interval": interval,
        "start": _to_ms(start),
        "end": _to_ms(end, end=True),
        "adjust": adjust,
    })
    return _to_bars(data.get("item"))


def kline_batch(codes, start, end=None, *, adjust="none", interval="1d"):
    """批量历史 K 线（单次 ≤10 只）→ {thscode: bars}。"""
    tcs = [thscode(c) for c in codes]
    end = end or dt.datetime.now(_TZ).date()
    out = {}
    for i in range(0, len(tcs), 10):
        chunk = tcs[i:i + 10]
        data = request("/api/a-share/prices/historical-batch", {
            "thscodes": ",".join(chunk),
            "interval": interval,
            "start": _to_ms(start),
            "end": _to_ms(end, end=True),
            "adjust": adjust,
        })
        for grp in data.get("item") or []:
            out[grp.get("thscode")] = _to_bars(grp.get("item"))
    return out


def ticker_search(q, limit=10, asset_type=None):
    """标的检索（代码 / 中文名子串）→ 原始 item 列表。"""
    data = request("/api/meta/tickers/search",
                   {"q": q, "limit": limit, "asset_type": asset_type})
    return data.get("item") or []


def valuation(codes):
    """估值快照（pe_ttm / pe_mrq / pb_mrq / ps_ttm / pcf_ttm）→ 原始 item 列表。"""
    tcs = [thscode(c) for c in codes]
    out = []
    for i in range(0, len(tcs), 100):
        data = request("/api/a-share/valuations/snapshot", {"thscodes": ",".join(tcs[i:i + 100])})
        out.extend(data.get("item") or [])
    return out


# ─────────────────────────── 特色数据（涨停 / 炸板） ───────────────────────────
def limit_up_pool(date=None, page=1, size=50, sort_field="limit_up_time", sort_dir="desc"):
    params = {"page": page, "size": size, "sort_field": sort_field, "sort_dir": sort_dir}
    if date is not None:
        params["date_ms"] = _to_ms(date)
    return request("/api/a-share/special-data/limit-up-pool", params)


def limit_down_pool(date=None, page=1, size=50, sort_field="last_limit_time", sort_dir="desc"):
    params = {"page": page, "size": size, "sort_field": sort_field, "sort_dir": sort_dir}
    if date is not None:
        params["date_ms"] = _to_ms(date)
    return request("/api/a-share/special-data/limit-down-pool", params)


def limit_break_pool(date=None, page=1, size=50, sort_field="price_change_ratio_pct",
                     sort_dir="desc"):
    params = {"page": page, "size": size, "sort_field": sort_field, "sort_dir": sort_dir}
    if date is not None:
        params["date_ms"] = _to_ms(date)
    return request("/api/a-share/special-data/limit-break-pool", params)


def limit_up_ladder():
    return request("/api/a-share/special-data/limit-up-ladder")


# ─────────────────────────── bars_source 兜底接口 ───────────────────────────
def enabled():
    """兜底源开关：ASH_HITHINK_FALLBACK=0 显式关闭；默认开，但无 key 时自动不启用。"""
    if os.environ.get(ENV_FALLBACK, "1") == "0":
        return False
    return has_key()


def daily_ash(prefix, code, n=140):
    """sina 返回空后的同花顺日线兜底。

    出口契约与 `fetch/bao_fallback.bao_daily_ash` 一致：
        (bars=[{d,o,h,l,c,v}] 旧→新, note=None 成功 / note="原因" 失败)；
        未启用或无 key 返回 ([], None)（不刷屏）。
    """
    if not enabled():
        return [], None
    c = str(code).strip()
    p = str(prefix or "").strip().lower()
    try:
        if len(p) == 2 and p in ("sh", "sz", "bj") and len(c) == 6 and c.isdigit():
            tc = "%s.%s" % (c, p.upper())
        else:
            tc = thscode(c)
    except Exception as e:
        return [], "同花顺兜底代码无法识别（%s）" % e
    days = int(n) * 2 + 30                    # 自然日窗口：留足停牌/长假余量
    end = dt.datetime.now(_TZ).date()
    start = end - dt.timedelta(days=days)
    try:
        bars = kline(tc, start, end, adjust="none")
    except Exception as e:
        return [], "同花顺兜底异常已忽略（%s: %s）" % (type(e).__name__, str(e)[:120])
    if not bars:
        return [], "同花顺兜底返回空（%s）" % tc
    if len(bars) > int(n):
        bars = bars[-int(n):]
    return bars, None


# ─────────────────────────── CLI ───────────────────────────
def _split_codes(argv_codes):
    out = []
    for c in argv_codes:
        out.extend([x.strip() for x in str(c).replace("，", ",").split(",") if x.strip()])
    return out


def _print_quote(q):
    print("%-6s %-8s 现价 %-9s 涨跌 %+6.2f%%  开 %-8s 高 %-8s 低 %-8s 量 %s" % (
        q["ticker"], q.get("name") or "", q.get("spot"), float(q.get("change_pct") or 0),
        q.get("open"), q.get("high"), q.get("low"), q.get("volume")))


def main(argv=None):
    ap = argparse.ArgumentParser(description="同花顺金融数据 REST 客户端（fuyao.aicubes.cn）")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("ping", help="连通性 + Key 有效性自检")

    p = sub.add_parser("quote", help="行情快照（可多只）")
    p.add_argument("codes", nargs="+")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("kline", help="历史日 K")
    p.add_argument("code")
    p.add_argument("--start", required=True)
    p.add_argument("--end", default=None)
    p.add_argument("--adjust", default="none", choices=("none", "forward", "backward"))
    p.add_argument("--out", default=None, help="写 bars JSON（[{d,o,h,l,c,v}]）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("search", help="标的检索")
    p.add_argument("q")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--asset", default=None, help="如 a-share / fund-etf")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("valuation", help="估值快照")
    p.add_argument("codes", nargs="+")
    p.add_argument("--json", action="store_true")

    for nm in ("limit-up", "limit-down", "limit-break"):
        p = sub.add_parser(nm, help=nm + " 股票池")
        p.add_argument("--date", default=None)
        p.add_argument("--page", type=int, default=1)
        p.add_argument("--size", type=int, default=50)
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("ladder", help="连板天梯（近 30 交易日）")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 0
    try:
        if args.cmd == "ping":
            if not has_key():
                print("未配置 %s（写到仓库根 .env.local）" % ENV_KEY)
                return 2
            items = snapshot(["600519"])
            if not items:
                print("接口返回空，检查 Key 权限")
                return 2
            q = quote("600519")
            print("OK 同花顺接口连通；示例快照：")
            _print_quote(q)
            return 0
        if args.cmd == "quote":
            codes = _split_codes(args.codes)
            items = snapshot(codes)
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    _print_quote(_norm_quote(it))
            return 0
        if args.cmd == "kline":
            bars = kline(args.code, args.start, args.end, adjust=args.adjust)
            if args.out:
                with open(args.out, "w", encoding="utf-8") as f:
                    json.dump(bars, f, ensure_ascii=False)
                print("已写入 %s（%d 根，%s ~ %s）" % (
                    args.out, len(bars), bars[0]["d"] if bars else "-", bars[-1]["d"] if bars else "-"))
            elif args.json:
                print(json.dumps(bars, ensure_ascii=False))
            else:
                print("%s %s 共 %d 根（adjust=%s）" % (
                    thscode(args.code), bars[-1]["d"] if bars else "-", len(bars), args.adjust))
                for b in bars[-5:]:
                    print(" ", b)
            return 0
        if args.cmd == "search":
            items = ticker_search(args.q, limit=args.limit, asset_type=args.asset)
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    print("%-10s %-8s %-10s %s" % (it.get("thscode"), it.get("ticker"),
                                                   it.get("name"), it.get("asset_type")))
            return 0
        if args.cmd == "valuation":
            items = valuation(_split_codes(args.codes))
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    print("%-10s %-8s PE_TTM %-8s PE_MRQ %-8s PB %-7s PS %-8s PCF %s" % (
                        it.get("thscode"), it.get("name"), it.get("pe_ttm"), it.get("pe_mrq"),
                        it.get("pb_mrq"), it.get("ps_ttm"), it.get("pcf_ttm")))
            return 0
        if args.cmd in ("limit-up", "limit-down", "limit-break"):
            fn = {"limit-up": limit_up_pool, "limit-down": limit_down_pool,
                  "limit-break": limit_break_pool}[args.cmd]
            data = fn(date=args.date, page=args.page, size=args.size)
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                pg = data.get("pagination") or {}
                print("共 %s 条，第 %s/%s 页" % (pg.get("total"), pg.get("page"), pg.get("pages")))
                for it in data.get("item") or []:
                    print("  %-10s %-8s %-22s %s" % (
                        it.get("thscode"), it.get("name"),
                        it.get("limit_up_reason") or it.get("continue_day_text") or "",
                        it.get("last_price")))
            return 0
        if args.cmd == "ladder":
            data = limit_up_ladder()
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                win = data.get("window") or {}
                print("窗口 %s 日：%s" % (win.get("length"),
                                         ", ".join((win.get("date_list") or [])[:5])))
                for it in (data.get("item") or [])[:3]:
                    boards = it.get("boards") or {}
                    cnt = sum(len(v or []) for v in boards.values())
                    print("  %s 连板股 %d 只" % (it.get("date"), cnt))
            return 0
    except HithinkError as e:
        print(str(e), file=sys.stderr)
        return 2
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
