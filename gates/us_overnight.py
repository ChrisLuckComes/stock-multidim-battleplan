#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""us_overnight.py — 美股夜盘（ATS 20:00–03:59 ET）实时参考价 + 数据陈旧闸门。

背景（2026-11-13 实测，老罗要求「避免美股相关代码夜盘无法正常运行」）
------------------------------------------------------------------
Nasdaq /chart 只给 04:00–19:59 ET 的 960 根分钟线；东财 trends2 / CNBC / Yahoo
也只到 20:00 ET。亚洲白天（北京 09:00–16:59 = ET 20:00–03:59）跑 us_session_decide，
`summary["last"]["c"]` 实际是**昨夜盘后收盘的静态快照**，却会照常输出「能买 + 限价」。
这是会真亏钱的假价单。

解决：Tiingo `24x5 Consolidated Real-time`（官方 changelog 2026-11-04 出 beta）
—— **免费 Starter 计划即含** 8:00 PM–3:59 AM ET 夜盘派生覆盖，REST 端点
`https://api.tiingo.com/tiingo/equity/intraday/<TICKER>`，只需免费注册拿 token。
Starter 限额（官方 pricing 页）：500 标的/月、50 请求/小时、1000 请求/天、1 GB/月，
Internal Use Only。⇒ **只在夜盘时段调用**，其余时段一次请求都不发。

⚑ 四条口径（不要改）
1. **不违反 AGENTS.md §1c 第 4 条「24h 交易买点一律按可执行」**：这里不排除夜盘，
   只禁用「拿不到实时价时照旧出可执行买单」。有新鲜报价 ⇒ 夜盘照样可判「能买」。
2. **双源，CNBC 优先（2026-12-21）**：夜盘先取 CNBC `ExtendedMktQuote` —— 它由
   NASDAQ Last Sale / NYSE Arca 出 last、CTA 出量、带秒级 ISO 时间戳，是**真实盘口成交价**，
   可直接用于限价单校准；取不到/陈旧才降级 Tiingo 24x5 合成参考价（须按券商盘口校准）。
   「Tiingo 合成价非可成交盘口」是它的定性，**不是 CNBC 报价的定性**，别混为一谈。
3. **夜盘 bar 绝不并入当日日线**（MA/ATR/RS 会被污染），也绝不写回 bars 缓存。
   这里只是把参考价作为**分时序列的最后一根**供判价用，v/amt 恒为 0（诚实标注无成交量）。
4. **取数失败 / 未配 token / 时间戳过旧 ⇒ `fresh=False` ⇒ 调用方 fail-closed 不出买单**。
   脚本本身不抛异常、不崩，仍输出计划与盯价（可用性优先）。

注册与配置
----------
1. 打开 https://api.tiingo.com → 右上角 Sign-up（免费 Starter $0/月），验证邮箱
2. token 页 https://api.tiingo.com/account/api/token
3. 写进仓库根 `.env.local`（已被 .gitignore 忽略，绝不提交）：
       TIINGO_TOKEN=你的token
   `.env` 是**已入库的共享模板（零密钥）**，clone 下来脚本就能跑；
   本机私有 token 只放 `.env.local`（读取优先级：进程 env > .env.local > .env）。
4. 自检（只读、不下单）：`python gates/us_overnight.py NVDA`
"""

from __future__ import print_function

import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request

TIINGO_TOKEN_ENV = "TIINGO_TOKEN"
TIINGO_ENDPOINT = "https://api.tiingo.com/tiingo/equity/intraday/%s"
TIINGO_SIGNUP = "https://api.tiingo.com"
TIINGO_TOKEN_PAGE = "https://api.tiingo.com/account/api/token"
TIINGO_MAX_STALE_SEC = 300          # 5 分钟；可用 TIINGO_MAX_STALE_SEC 环境变量覆盖
STALE_ENV = "TIINGO_MAX_STALE_SEC"
# CNBC 是**真实盘口成交价**，冷门票夜盘成交稀疏（实测 PANW 滞留 474s、RMBS 1772s、
# LSCC/RMBS 的 UNCH 更长），30 分钟内最后一次真实成交仍优于昨收静态快照。
# ⚠ 但 changetype=UNCH（价=昨收、无成交）单独拦，不靠时间阈值放它过。
CNBC_MAX_STALE_SEC = 1800           # 30 分钟；可用 CNBC_MAX_STALE_SEC 环境变量覆盖
CNBC_STALE_ENV = "CNBC_MAX_STALE_SEC"

UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json",
      "Content-Type": "application/json"}

_HERE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


# ───────────────────────── 时段判定 ─────────────────────────
def _us_dst(d):
    """美东 DST：3 月第 2 个周日 ~ 11 月第 1 个周日（与 us_session_decide._us_dst 同口径）。"""
    def _nth_sunday(month, n):
        first = dt.date(d.year, month, 1)
        off = (6 - first.weekday()) % 7
        return dt.date(d.year, month, 1 + off + 7 * (n - 1))
    return _nth_sunday(3, 2) <= d < _nth_sunday(11, 1)


def _et_datetime(now_utc=None):
    """UTC → 美东墙上时钟（naive）。Windows 无 IANA tzdata 时按 DST 规则兜底。"""
    if now_utc is None:
        now_utc = dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now_utc.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
    except Exception:
        offset = 4 if _us_dst(now_utc.date()) else 5
        return (now_utc - dt.timedelta(hours=offset)).replace(tzinfo=None)


def us_session_at(now_utc=None):
    """返回 'overnight' / 'pre' / 'regular' / 'post' / 'closed'（按 ET 时钟）。

    夜盘 = 周日 20:00 ET 起，至周五 04:00 ET 止（周日~周四每晚 20:00–03:59）。
    ⚑ 周五 20:00 ET 之后到周日 20:00 ET 之前 **没有夜盘**（TRF 周六关闭）。
    """
    et = _et_datetime(now_utc)
    wd, hm = et.weekday(), et.hour * 60 + et.minute     # Mon=0 ... Sun=6
    if wd == 5:                                        # 周六
        return "closed"
    if wd == 6:                                        # 周日
        return "overnight" if hm >= 20 * 60 else "closed"
    if hm < 4 * 60:                                    # 周一~周五凌晨 = 昨夜夜盘尾段
        return "overnight"
    if hm < 9 * 60 + 30:
        return "pre"
    if hm < 16 * 60:
        return "regular"
    if hm < 20 * 60:
        return "post"
    return "overnight" if wd <= 3 else "closed"         # 周五晚 20:00 起无夜盘


def is_overnight(now_utc=None):
    return us_session_at(now_utc) == "overnight"


# ───────────────────────── token / 配置 ─────────────────────────
DOTENV_FILES = (".env.local", ".env")   # 先命中者胜出；与 account_config 同口径


def read_token():
    """进程 env > .env.local > .env。token 绝不打印、绝不写日志、绝不入库。

    不复用 account_config.ENV_KEYS：那张表只管数值型账户键，把字符串 token 塞进去
    会污染 cfg() 的返回值与指纹语义。这里按同样优先级单独读一次。
    ⚑ 入库模板 `.env` 里的 token 行是注释 / 空占位，必须跳过空值继续找下一层。
    """
    tok = (os.environ.get(TIINGO_TOKEN_ENV) or "").strip()
    if tok:
        return tok
    for name in DOTENV_FILES:
        try:
            path = os.path.join(_HERE, name)
            with open(path, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, _, v = line.partition("=")
                    if k.strip() != TIINGO_TOKEN_ENV:
                        continue
                    v = v.strip().strip('"').strip("'")
                    if v:
                        return v
        except OSError:
            pass
    return ""


def max_stale_sec(env=None, default=None):
    """陈旧阈值：Tiingo 300s / CNBC 1800s（各自环境变量可覆盖）。

    不传参 ⇒ 兼容旧调用（Tiingo 阈值）；CNBC 用 max_stale_sec(CNBC_STALE_ENV, CNBC_MAX_STALE_SEC)。
    """
    env = env or STALE_ENV
    default = default or TIINGO_MAX_STALE_SEC
    try:
        return max(60, int(os.environ.get(env) or default))
    except (TypeError, ValueError):
        return default


# ───────────────────────── 报价解析 ─────────────────────────
def _parse_ts(txt, now_utc=None):
    """ISO8601 → UTC datetime；解析不了返回 None（不猜时间）。"""
    if not txt:
        return None
    try:
        s = str(txt).strip().replace("Z", "+00:00")
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except Exception:
        return None


def _opt_float(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_quote(payload):
    """从 Tiingo 24x5 快照里取参考价/时间戳/流动性盘口。

    ★ 字段按 2026-11-16 夜盘**真实返回体**校准（不是照文档猜）：
      ticker / timestamp / open / high / low / tngoLast / prevClose / prevDate /
      volume / lqSpread / lqBidPrice / lqBidSize / lqRefPrice / lqAskPrice / lqAskSize
      timestamp 形如 "2026-11-15T21:17:52.013355036-05:00"（带 ET 偏移）。
    ⚑ `volume` 是该 session **累计量**，不是单分钟成交量 —— 不许塞进分钟 bar 的 v
      （会让 volume_burst / 量比判据爆表），只用于展示与流动性诊断。
    """
    if isinstance(payload, dict) and not any(
            k in payload for k in ("tngoLast", "lqRefPrice", "last", "timestamp")):
        payload = (payload.get("data") or payload.get("results") or [payload])
    rows = payload if isinstance(payload, list) else [payload]
    for r in rows:
        if not isinstance(r, dict):
            continue
        px = r.get("tngoLast")
        if px is None:
            px = r.get("lqRefPrice")
        if px is None:
            px = r.get("last")
        try:
            px = float(px)
        except (TypeError, ValueError):
            continue
        if px <= 0:
            continue
        return {"price": px,
                "timestamp": r.get("timestamp"),
                "prev_close": _opt_float(r.get("prevClose")),
                "prev_date": r.get("prevDate"),
                "ticker": r.get("ticker"),
                "volume": _opt_float(r.get("volume")),
                "bid": _opt_float(r.get("lqBidPrice")),
                "ask": _opt_float(r.get("lqAskPrice")),
                "spread": _opt_float(r.get("lqSpread")),
                "open": _opt_float(r.get("open")),
                "high": _opt_float(r.get("high")),
                "low": _opt_float(r.get("low"))}
    return None


def fetch_quote(symbol, token=None, timeout=10, opener=None, now_utc=None):
    """拉一次 Tiingo 24x5 快照。失败返回 ok=False + 原因，**不抛异常**。

    返回 dict：ok / price / stale_sec / source / note / raw_ts / prev_close
    """
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    tok = (token if token is not None else read_token()).strip()
    if not tok:
        return {"ok": False, "price": None, "stale_sec": None,
                "source": "tiingo_24x5", "note": "未配置 %s" % TIINGO_TOKEN_ENV}
    u = TIINGO_ENDPOINT % urllib.parse.quote(str(symbol).upper())
    u += "?" + urllib.parse.urlencode({"token": tok})
    try:
        op = opener or urllib.request.urlopen
        raw = op(urllib.request.Request(u, headers=UA), timeout=timeout).read()
        q = parse_quote(json.loads(raw.decode("utf-8", "ignore")))
    except Exception as e:
        # 不把 URL/异常里的 token 带出去
        return {"ok": False, "price": None, "stale_sec": None,
                "source": "tiingo_24x5",
                "note": "Tiingo 取数失败（%s）：检查 token / 邮箱是否已验证 / 免费层配额" %
                        type(e).__name__}
    if not q:
        return {"ok": False, "price": None, "stale_sec": None,
                "source": "tiingo_24x5", "note": "Tiingo 返回体无可用参考价"}
    ts = _parse_ts(q["timestamp"], now_utc)
    book = {"bid": q["bid"], "ask": q["ask"], "spread": q["spread"],
            "volume": q["volume"], "open": q["open"], "high": q["high"],
            "low": q["low"], "prev_close": q["prev_close"],
            "prev_date": q["prev_date"], "raw_ts": q["timestamp"]}
    if ts is None:
        return dict(book, ok=False, price=q["price"], stale_sec=None,
                    source="tiingo_24x5",
                    note="Tiingo 时间戳无法解析，按陈旧处理")
    stale = max(0.0, (now_utc - ts).total_seconds())
    lim = max_stale_sec()
    if stale > lim:
        return dict(book, ok=False, price=q["price"], stale_sec=round(stale, 1),
                    source="tiingo_24x5",
                    note="Tiingo 报价已滞留 %.0f 秒（阈值 %d 秒），按陈旧处理" % (stale, lim))
    return dict(book, ok=True, price=q["price"], stale_sec=round(stale, 1),
                source="tiingo_24x5",
                note="Tiingo 24x5 合成实时参考价（非可成交盘口）")


CNBC_QUOTE_ENDPOINT = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols={sym}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
)
CNBC_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.cnbc.com/"}


def parse_cnbc_quote(payload, symbol=None):
    """从 CNBC restQuote 返回体取夜盘盘前/盘后真实盘口价。

    实测返回体（2026-12-20 周日夜盘 PANW）：
      FormattedQuote[0].ExtendedMktQuote = {
        "type": "PRE_MKT", "source": "Last NASDAQ LS, VOL From CTA",
        "last": "500.50", "last_timedate": "9:55 PM EST",
        "last_time": "2026-12-20T21:55:39.127-0500", "change_pct": "+2.68%",
        "volume": "37,910", "changetype": "UP"}
    ⚠ 盘口价取 ExtendedMktQuote.last（真实成交），昨收取顶层 previous_day_closing。
      UNCH（无夜盘成交）时 last 等于昨收，此时不当成新鲜可成交价（见 fetch_cnbc_quote）。
    """
    d = payload or {}
    rows = (((d.get("FormattedQuoteResult") or {}).get("FormattedQuote") or []))
    if not rows or not isinstance(rows[0], dict):
        return None
    q = rows[0]
    ext = q.get("ExtendedMktQuote") or {}
    if not ext:
        return None

    def num(x):
        if x is None:
            return None
        t = str(x).strip().replace("$", "").replace(",", "").replace("%", "").replace("+", "")
        if t in ("", "--", "-", "UNCH", "NA", "N/A", "null", "None"):
            return None
        try:
            return float(t)
        except ValueError:
            return None

    px = num(ext.get("last"))
    if px is None or px <= 0:
        return None
    return {"price": px,
            "timestamp": ext.get("last_time") or ext.get("last_timedate"),
            "source_label": ext.get("source"),
            "session": ext.get("type"),
            "changetype": ext.get("changetype"),
            "change_pct": num(ext.get("change_pct")),
            "volume": num(ext.get("volume")),
            "prev_close": num(q.get("previous_day_closing")),
            "ticker": (q.get("symbol") or symbol or ""),
            "last_timedate": ext.get("last_timedate")}


def fetch_cnbc_quote(symbol, timeout=10, opener=None, now_utc=None):
    """拉一次 CNBC 夜盘盘口快照。失败返回 ok=False + 原因，**不抛异常**（与 fetch_quote 同构）。"""
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    u = CNBC_QUOTE_ENDPOINT.format(sym=urllib.parse.quote(str(symbol).upper()))
    try:
        op = opener or urllib.request.urlopen
        raw = op(urllib.request.Request(u, headers=CNBC_UA), timeout=timeout).read()
        q = parse_cnbc_quote(json.loads(raw.decode("utf-8", "ignore")), symbol)
    except Exception as e:
        return {"ok": False, "price": None, "stale_sec": None, "source": "cnbc",
                "note": "CNBC 取数失败（%s）" % type(e).__name__}
    if not q:
        return {"ok": False, "price": None, "stale_sec": None, "source": "cnbc",
                "note": "CNBC 返回体无可用盘口价"}
    ts = _parse_ts(q["timestamp"], now_utc)
    book = {"source_label": q.get("source_label"), "session": q.get("session"),
            "changetype": q.get("changetype"), "change_pct": q.get("change_pct"),
            "volume": q.get("volume"), "prev_close": q.get("prev_close"),
            "raw_ts": q.get("timestamp"), "last_timedate": q.get("last_timedate"),
            "bid": None, "ask": None, "spread": None, "open": None,
            "high": None, "low": None, "prev_date": None}
    if ts is None:
        return dict(book, ok=False, price=q["price"], stale_sec=None,
                    source="cnbc", note="CNBC 时间戳无法解析，按陈旧处理")
    stale = max(0.0, (now_utc - ts).total_seconds())
    lim = max_stale_sec(CNBC_STALE_ENV, CNBC_MAX_STALE_SEC)
    if stale > lim:
        return dict(book, ok=False, price=q["price"], stale_sec=round(stale, 1),
                    source="cnbc", note="CNBC 盘口已滞留 %.0f 秒（阈值 %d 秒），按陈旧处理"
                    % (stale, lim))
    # UNCH = 夜盘无真实成交，last 只是昨收的复制品 ⇒ 不当「新鲜可成交价」用。
    if str(q.get("changetype") or "").upper() == "UNCH":
        return dict(book, ok=False, price=q["price"], stale_sec=round(stale, 1),
                    source="cnbc", note="CNBC 夜盘 UNCH（无成交，价=昨收），不当可成交价")
    return dict(book, ok=True, price=q["price"], stale_sec=round(stale, 1),
                source="cnbc", note="CNBC 真实盘口成交价（%s）" % (q.get("source_label") or "盘口"))


def fetch_live_quote(symbol, opener=None, now_utc=None, token=None):
    """夜盘双源取价：CNBC 真实盘口优先 → Tiingo 合成参考价降级。

    两源都失败 ⇒ 返回最后一源的失败结果（带 note），由 resolve_night_quote 打 fresh=False。
    """
    q = fetch_cnbc_quote(symbol, opener=opener, now_utc=now_utc)
    if q.get("ok"):
        return q
    t = fetch_quote(symbol, token=token, opener=opener, now_utc=now_utc)
    if t.get("ok"):
        return dict(t, note=(t.get("note") or "") +
                    "；CNBC 盘口不可用（%s）" % (q.get("note") or "取数失败"))
    # 都失败：拼两条原因，便于定位是 token 没配还是盘口没量
    return dict(t, note="CNBC：%s | Tiingo：%s" % (q.get("note") or "无报价",
                                                   t.get("note") or "无报价"))


def resolve_night_quote(symbol, fallback_price, now_utc=None, fetcher=None):
    """夜盘取价统一入口（CNBC 优先 → Tiingo 降级）。

    非夜盘 ⇒ 不触网、fresh=True、原样用 Nasdaq/东财序列（现有行为零改动）。
    夜盘   ⇒ 有新鲜真实盘口价用它；否则 fresh=False 让调用方 fail-closed。
    """
    session = us_session_at(now_utc)
    base = {"session": session, "price": float(fallback_price),
            "source": "nasdaq_static", "fresh": True, "stale_sec": None,
            "note": "", "max_stale_sec": max_stale_sec(),
            "raw_ts": None, "prev_close": None, "prev_date": None,
            "bid": None, "ask": None, "spread": None, "volume": None,
            "open": None, "high": None, "low": None}
    if session != "overnight":
        return base
    fn = fetcher or fetch_live_quote
    q = fn(symbol, now_utc=now_utc)
    if q.get("ok"):
        # 旧 mock fetcher 不带 source ⇒ 默认 tiingo_24x5（保持既有测试语义）；
        # 真源 fetch_live_quote 一定带 source（cnbc / tiingo_24x5），按实际记。
        return dict(base, price=float(q["price"]), source=q.get("source") or "tiingo_24x5",
                    fresh=True, stale_sec=q.get("stale_sec"),
                    note=q.get("note") or "",
                    **{k: q.get(k) for k in
                       ("raw_ts", "prev_close", "prev_date", "bid", "ask",
                        "spread", "volume", "open", "high", "low",
                        "source_label", "session", "changetype", "change_pct",
                        "last_timedate")})
    return dict(base, fresh=False, source="nasdaq_static",
                stale_sec=q.get("stale_sec"),
                note=q.get("note") or "夜盘无实时报价")


def _flat_zero_tape(mins):
    """每根都是同一个价、且没有成交量。这种序列不能当成当前会话报价。"""
    if not mins:
        return False
    for m in mins:
        if float(m.get("v") or 0) != 0:
            return False
        if not (m.get("o") == m.get("h") == m.get("l") == m.get("c")):
            return False
    return True


def apply_night_quote(day, symbol, allow=True, resolver=None, now_utc=None):
    """在 `load_us_day` 返回的分时结构上打标 + 追加最后一根参考价分钟。

    ★ 只在夜盘且 allow=True 时生效；--asof 回放必须 allow=False（否则用实时价污染历史窗口）。
    ★ 追加 bar 的 v=amt=0：Tiingo 的 `volume` 是 **session 累计量**（实测 NVDA 935,222 /
      SPY 63,960 / ARKG 0），不是这一分钟的成交量；把它塞进分钟 bar 会让 volume_burst /
      量比判据爆表。宁可置 0 也不伪造单分钟量能，累计量单独放在 night_quote 供诊断。
    ★ 绝不写回 bars 缓存 / 日线。
    """
    mins = day.get("minutes") or []
    if not mins:
        return day
    fallback = float(mins[-1]["c"])
    if not allow or not is_overnight(now_utc):
        day["night_quote"] = None
        if _flat_zero_tape(mins):
            day["quote_fresh"] = False
            day["quote_note"] = "分时只有一个价且没有成交量，不能当成当前会话报价"
        else:
            day["quote_fresh"] = True
            day["quote_note"] = ""
        return day
    fn = resolver or resolve_night_quote
    q = fn(symbol, fallback, now_utc=now_utc)
    day["night_quote"] = q
    day["quote_fresh"] = bool(q.get("fresh"))
    day["quote_note"] = q.get("note") or ""
    if q.get("fresh") and q.get("source") in ("cnbc", "tiingo_24x5"):
        et = _et_datetime(now_utc)
        px = float(q["price"])
        mins.append({"t": "%02d:%02d" % (et.hour, et.minute),
                     "o": px, "h": px, "l": px, "c": px,
                     "v": 0.0, "amt": 0.0, "avg": px})
        day["minutes"] = mins
    return day


def refine_night_spot(symbol, spot, meta=None, allow=True, resolver=None, now_utc=None):
    """把 `rule123.bars_from_us` 的现价按夜盘实时报价校准 —— 做空卡统一入口。

    与 `apply_night_quote` 的区别：那里是给 `us_session_decide` 的分时序列追加
    零量参考价 bar；这里 `us_short` / `us_short_watch` 只吃**日线结构 + 独立现价**，
    所以只校准 spot 与 meta，绝不碰日线 bars（MA/ATR/RS/结构位不被污染）。

    ★ 行为（与 us_session_decide 同一口径）：
      非夜盘 / --asof 回放（allow=False）⇒ 原样返回，fresh=True、零请求。
      夜盘且有新鲜 Tiingo 价 ⇒ spot 换成实时参考价，spot_source=tiingo_24x5。
      夜盘但取数失败/陈旧 ⇒ **保留原 spot**（Yahoo/新浪的盘后静态价），
        fresh=False + note 说清；调用方据此降级「今日可做空」为不可执行。
      绝不抛异常：取数层失败时脚本仍能出计划与盯价（可用性优先）。

    返回 (spot, meta)；meta 一定含 quote_fresh / quote_note / night_quote。
    """
    meta = dict(meta or {})
    if not allow or not is_overnight(now_utc):
        meta.update(quote_fresh=True, quote_note="", night_quote=None)
        return spot, meta
    fn = resolver or resolve_night_quote
    try:
        q = fn(symbol, float(spot) if spot else 0.0, now_utc=now_utc)
    except Exception as e:
        q = {"ok": False, "fresh": False, "price": None,
             "note": "夜盘报价异常（%s）" % type(e).__name__}
    fresh = bool(q.get("fresh"))
    meta.update(quote_fresh=fresh,
                quote_note=(q.get("note") or "") if not fresh else "",
                night_quote=q)
    if fresh and q.get("source") in ("cnbc", "tiingo_24x5") and q.get("price"):
        meta["spot_source"] = q.get("source")
        return float(q["price"]), meta
    return spot, meta


# ───────────────────────── 自检 CLI（只读、不下单）─────────────────────────
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="美股夜盘实时参考价自检（只读，不下单）")
    ap.add_argument("symbol", nargs="?", default="SPY")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    s = args.symbol.upper()
    q = resolve_night_quote(s, 0.0)
    out = {"symbol": s, "session": q["session"], "fresh": q["fresh"],
           "price": q["price"] if q["price"] else None,
           "source": q["source"], "stale_sec": q.get("stale_sec"),
           "note": q["note"], "max_stale_sec": q["max_stale_sec"],
           "bid": q.get("bid"), "ask": q.get("ask"),
           "spread": q.get("spread"), "volume": q.get("volume"),
           "prev_close": q.get("prev_close"), "raw_ts": q.get("raw_ts"),
           "signup": TIINGO_SIGNUP, "token_page": TIINGO_TOKEN_PAGE,
           "token_configured": bool(read_token())}
    if args.json:
        print(json.dumps(out, ensure_ascii=False))
        return 0
    print("%s  时段=%s  实时=%s  价源=%s  价=%s  滞留=%s秒"
          % (s, q["session"], "是" if q["fresh"] else "否", q["source"],
             ("%.2f" % q["price"]) if q["price"] else "—",
             q.get("stale_sec") if q.get("stale_sec") is not None else "—"))
    if q.get("fresh") and q.get("bid") is not None:
        sp, vol = q.get("spread"), q.get("volume")
        print("  参考盘口 bid %.2f / ask %.2f ｜ spread %s ｜ session累计量 %s ｜ 昨收 %s"
              % (q["bid"], q["ask"],
                 ("%.3f%%" % (sp * 100)) if sp is not None else "—",
                 ("%.0f" % vol) if vol is not None else "—",
                 ("%.2f" % q["prev_close"]) if q.get("prev_close") else "—"))
    if q["note"]:
        print("  %s" % q["note"])
    if q["session"] == "overnight" and not q["fresh"]:
        print("  ⇒ 美股决策将 fail-closed：不出可执行买单（脚本仍正常运行）。")
        print("  夜盘双源：CNBC 盘口（免 key，无需配置）+ Tiingo 合成参考价（需 TIINGO_TOKEN）。")
        if not out["token_configured"]:
            print("  注册 %s → 右上角 Sign-up（免费 Starter）→ 验证邮箱 → %s"
                  % (TIINGO_SIGNUP, TIINGO_TOKEN_PAGE))
            print("  再把 TIINGO_TOKEN=... 写进仓库根 .env.local（已被 .gitignore 忽略）；"
                  "入库的 .env 是零密钥模板。")
    elif q["session"] == "overnight":
        if q["source"] == "cnbc":
            print("  ⚑ CNBC 真实盘口成交价（Last NASDAQ LS / Arca + CTA 量），可直接用于限价单校准。")
        else:
            print("  ⚑ Tiingo 合成参考价非可成交盘口，限价单按券商 BOATS 盘口校准。")
    else:
        print("  非夜盘时段：沿用 Nasdaq/东财分钟线，不触网。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
