#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用行情取数脚本（零外部 skill 依赖 · 兜底数据源）
================================================
当 skill 运行在**非 WorkBuddy 环境**（如 Cursor / 通用 AI Agent）时，
wb-finance-skill 不可用，Agent 应改用本脚本取数。

支持 A 股（东方财富）与美股（Nasdaq 官方 API 主源 → stooq → 新浪日线；
CNBC / 腾讯 qt 作盘前盘后与实时快照补充源），输出统一 JSON 到 stdout，
供 rule123.py / Agent 直接消费。

⚑ 2026-12-21：Yahoo v8 chart 本机直连 403、代理隧道 502，已从美股降级链**剔除**；
  盘前盘后价改走 CNBC ExtendedMktQuote（真实盘口成交 + CTA 量 + 秒级时间戳）。

用法:
  python fetch_market.py 601233          # A股上海
  python fetch_market.py 688002          # A股科创板
  python fetch_market.py 000858          # A股深圳
  python fetch_market.py CF              # 美股
  python fetch_market.py CF --out cf.json

输出字段:
  ticker, market(ASH/US), name, spot, prev_close, open, high, low,
  volume, turnover, change_pct, pe_ttm, pb, market_cap, float_cap,
  bars[{d,o,h,l,c,v}], source
"""
import sys, json, re, urllib.request, urllib.parse, datetime, time, os
import concurrent.futures as cf

HEADERS = {"User-Agent": "Mozilla/5.0"}


def fetch_json(url, timeout=20, retries=2):
    last = None
    for n in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            if n + 1 < retries:
                time.sleep(0.3 * (n + 1))
    raise last


def fetch_json_fallback(url, timeout=20, retries=2):
    """东财优先走已验证可用的 HTTP，失败后再回退原协议。"""
    primary = url
    fallback = None
    if url.startswith("https://") and ".eastmoney.com/" in url:
        primary = "http://" + url[8:]
        fallback = url
    elif url.startswith("https://"):
        fallback = "http://" + url[8:]
    try:
        return fetch_json(primary, timeout=timeout, retries=retries)
    except Exception as e1:
        if fallback is None:
            raise
        try:
            return fetch_json(fallback, timeout=timeout, retries=1)
        except Exception as e2:
            raise RuntimeError(
                f"primary={type(e1).__name__}:{str(e1)[:50]} | "
                f"fallback={type(e2).__name__}:{str(e2)[:50]}")


def detect_market(ticker: str):
    """判断标的所属市场并返回 secid / symbol。"""
    ticker = ticker.strip().upper()
    # 显式后缀 .SS / .SZ / .BJ
    m = re.match(r"^(\d{6})\.(SS|SZ|BJ)$", ticker)
    if m:
        code, suffix = m.group(1), m.group(2)
        secid_map = {"SS": "1", "SZ": "0", "BJ": "0"}  # 北交所用 0 也通
        return "ASH", code, f"{secid_map[suffix]}.{code}"
    # 6 位数字 -> A 股
    if re.fullmatch(r"\d{6}", ticker):
        if ticker.startswith(("60", "68", "69")):
            return "ASH", ticker, f"1.{ticker}"
        else:
            return "ASH", ticker, f"0.{ticker}"
    # 否则视为美股
    return "US", ticker, ticker


def _flt(v):
    """东方财富部分字段以「分」为单位返回整数，这里统一转 float。"""
    if isinstance(v, (int, float)):
        return float(v)
    return v


def fetch_ash(secid):
    # 最新行情
    quote_url = (
        "https://push2.eastmoney.com/api/qt/stock/get"
        f"?secid={secid}&ut=fa5fd1943c7b386f172d6893dbfba10b&invt=2&fltt=2"
        "&fields=f43,f44,f45,f46,f47,f48,f50,f57,f58,f60,f116,f117,f162,f163,f164,f167,f168,f184,f189,f190"
    )
    # 日线历史（130 根约 6 个月）
    kline_url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid}&klt=101&fqt=1&end=20500101&lmt=130"
        "&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
    )
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        quote_f = ex.submit(fetch_json_fallback, quote_url)
        kline_f = ex.submit(fetch_json_fallback, kline_url)
        q = quote_f.result().get("data", {})
        kd = kline_f.result().get("data", {})
    if not q:
        raise RuntimeError(f"东方财富未返回 {secid} 行情")

    def fv(key):
        return _flt(q.get(key))

    prev_close = fv("f60") or 0.0
    spot = fv("f43") or 0.0
    change_pct = round((spot - prev_close) / prev_close * 100, 2) if prev_close else None

    quote = {
        "ticker": q.get("f57", secid.split(".")[-1]),
        "market": "ASH",
        "name": q.get("f58", ""),
        "spot": spot,
        "prev_close": prev_close,
        "open": fv("f46"),
        "high": fv("f44"),
        "low": fv("f45"),
        "volume": fv("f47"),
        "turnover": fv("f48"),
        "change_pct": change_pct,
        "pe_dynamic": fv("f162"),
        "pe_static": fv("f163"),
        "pe_ttm": fv("f164"),
        "pb": fv("f167"),
        "market_cap": fv("f116"),
        "float_cap": fv("f117"),
        "turnover_rate": fv("f168"),
        "amplitude": fv("f184"),
        "source": "eastmoney",
    }

    bars = []
    for line in kd.get("klines", []):
        parts = line.split(",")
        if len(parts) < 6:
            continue
        bars.append({
            "d": parts[0],
            "o": float(parts[1]),
            "c": float(parts[2]),
            "h": float(parts[3]),
            "l": float(parts[4]),
            "v": float(parts[5]),
        })
    quote["bars"] = bars
    return quote


def fetch_ash_valuation(secid):
    """只取估值，不拉 K 线。f162 动态 / f163 静态 / f164 TTM。"""
    url = (
        "https://push2.eastmoney.com/api/qt/stock/get"
        f"?secid={secid}&ut=fa5fd1943c7b386f172d6893dbfba10b&invt=2&fltt=2"
        "&fields=f43,f57,f58,f116,f117,f162,f163,f164,f167"
    )
    q = fetch_json_fallback(url).get("data") or {}
    if not q:
        raise RuntimeError("东方财富未返回 %s 估值" % secid)

    def fv(key):
        return _flt(q.get(key))

    return {
        "spot": fv("f43"),
        "pe_dynamic": fv("f162"),
        "pe_static": fv("f163"),
        "pe_ttm": fv("f164"),
        "pb": fv("f167"),
        "market_cap": fv("f116"),
        "float_cap": fv("f117"),
        "source": "eastmoney",
    }


def fetch_stooq_bars(sym):
    """stooq 免费日线 CSV 兜底（Yahoo 不可达时使用）。"""
    url = f"https://stooq.com/q/d/l/?s={sym.lower()}.us&i=d"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode("utf-8")
    bars = []
    for line in text.strip().split("\n"):
        if not line or line.startswith("Date"):
            continue
        p = line.split(",")
        if len(p) < 6:
            continue
        try:
            bars.append({
                "d": p[0],
                "o": float(p[1]), "h": float(p[2]), "l": float(p[3]), "c": float(p[4]),
                "v": float(p[5] or 0),
            })
        except ValueError:
            continue
    return bars


# ---------------------------------------------------------------------------
# 美股日线三源：Nasdaq 官方 API（主）→ stooq CSV → 新浪（Yahoo 已于 2026-12-21 剔除）
# 盘前盘后快照源：CNBC ExtendedMktQuote / 腾讯 qt（见下方「盘前盘后实时快照源」段）
# ---------------------------------------------------------------------------
NASDAQ_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nasdaq.com/",
}


def _nasdaq_json(url):
    req = urllib.request.Request(url, headers=NASDAQ_HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _num(s):
    """'$377.67' / '1,014,540' / '+0.43' / '-1.21%' → float；NA/空 → None。"""
    if s is None:
        return None
    t = (str(s).strip().replace("$", "").replace(",", "")
         .replace("%", "").replace("+", ""))
    if t in ("", "--", "-", "NA", "N/A", "null", "None"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def nasdaq_bars(sym, days=400):
    """Nasdaq 官方历史日线（只含已收盘交易日）→ [{d,o,h,l,c,v}] 旧→新。"""
    today = datetime.date.today()
    frm = today - datetime.timedelta(days=days)
    j = _nasdaq_json(f"https://api.nasdaq.com/api/quote/{sym}/historical"
                     f"?assetclass=stocks&fromdate={frm:%Y-%m-%d}"
                     f"&todate={today:%Y-%m-%d}&limit=300")
    rows = ((j.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    bars = []
    for r in rows:
        try:
            mm, dd, yy = str(r.get("date", "")).split("/")
        except ValueError:
            continue
        o, h, l, c = (_num(r.get("open")), _num(r.get("high")),
                      _num(r.get("low")), _num(r.get("close")))
        if None in (o, h, l, c):
            continue
        bars.append({"d": f"{yy}-{mm}-{dd}", "o": o, "h": h, "l": l, "c": c,
                     "v": _num(r.get("volume")) or 0.0})
    bars.sort(key=lambda b: b["d"])                      # 旧 → 新
    if not bars:
        raise RuntimeError(f"Nasdaq 未返回 {sym} 历史日线")
    return bars


def _nasdaq_day_range(sym):
    """Nasdaq `realtime-trades` → 当日区间 + 昨收（★ 仅常规时段，不含盘前盘后）。

    为什么必须单发（2026-09-22 实测）：
      · `/historical` 盘中不含当日 bar；
      · `/info` 的 `primaryData` 只有实时价（**没有当日开盘价**），
        且 `secondaryData` 已改为返回 `null` —— 旧代码依赖的
        `secondaryData.lastSalePrice`（昨收）**从此取不到**；
      ⇒ Nasdaq 链路里**当日 open/high/low/volume 整体缺失**。旧实现由 `bars[-1]`
        （= 上一交易日）顶上，等于把**昨天的区间当今天**用：实测 2026-09-22 盘中
        MRVL 交出 `o251.4/h261.18/l244.985`（全是 09-21 的），且昨收被 `bars[-2]`
        错算成 244.25（真值 257.38，误差 −2.8%）。
    返回 {high, low, volume, prev_close}；该接口没有当日开盘价，故不返回 open。
    取不到（无行/字段异常）返回 None。
    """
    j = _nasdaq_json(f"https://api.nasdaq.com/api/quote/{sym}/realtime-trades"
                     f"?assetclass=stocks&limit=1")
    rows = (((j.get("data") or {}).get("topTable") or {}).get("rows") or [])
    if not rows:
        return None
    r0 = rows[0]
    parts = str(r0.get("todayHighLow") or "").replace("$", "").split("/")
    if len(parts) != 2:
        return None
    hi, lo = _num(parts[0].strip()), _num(parts[1].strip())
    if hi is None or lo is None:
        return None
    return {"high": hi, "low": lo,
            "volume": _num(r0.get("nlsVolume")),
            "prev_close": _num(r0.get("previousClose"))}


_US_ACTIVE_OFF = ("pre-market", "after-hours")


def _us_status_active(status):
    """Nasdaq marketStatus 是否属于「有当日成交的活跃时段」。

    ★ 2026-12-17 实测：常规盘中改报 "U.S. Trading Session"（旧值 "Open"）。
    只写字面量 `in ("Open", ...)` 会让 active=False ⇒ 昨收掉成 bars[-2]
    （ARM 报 156.44，真值 170.79）、当日 high/low/volume 也丢。
    含 "open" 或 "trading session" 都算盘中；Pre-Market/After-Hours 照旧算活跃。
    """
    s = str(status or "").strip().lower()
    return s in _US_ACTIVE_OFF or "open" in s or "trading session" in s


def fetch_us_nasdaq(symbol):
    """Nasdaq 官方 API 主源：历史日线 + 实时/盘前快照。

    坑位（实测 2026-09-16 / 2026-09-22）：
      · /chart 的 previousClose 会滞后一整天（本例停在 9/14 的 382.29），
        昨收必须取 secondaryData.lastSalePrice（= 上一完整交易日收盘）；
        ★ 但 2026-09-22 起该字段已变为 `null` → 改由 `_nasdaq_day_range()` 的
        previousClose 兜底，最后才退到日线（**盘中 bars[-1] 才是昨收**，见下）。
      · historical 只含已收盘交易日，盘中不会出现当日 bar ⇒ 当日 open/high/low/volume
        必须另取（`_nasdaq_day_range()`，realtime-trades）。**禁止再用 bars[-1] 顶替**：
        它是上一交易日的区间，而 `open/high/low` 与 A 股（fetch_ash）**同名同义**，
        下游按「今日」读是合理的，拿昨天的值冒充就是静默算错。
      · marketStatus 由 Nasdaq 直接给出（Pre-Market/Open/Closed/After-Hours），
        免去自己判断夏令时/冬令时。
      · 当日区间取不到时，`open/high/low/volume` 一律置 None 并标
        `ohlc_basis="unavailable"`，**绝不用昨天的值冒充**。
    """
    sym = symbol.upper()
    info = {}
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        bars_f = ex.submit(nasdaq_bars, sym)
        info_f = ex.submit(
            _nasdaq_json,
            f"https://api.nasdaq.com/api/quote/{sym}/info?assetclass=stocks")
        bars = bars_f.result()
        try:
            info = (info_f.result().get("data") or {})
        except Exception:
            info = {}
    pdat = info.get("primaryData") or {}
    sdat = info.get("secondaryData") or {}
    mstatus = info.get("marketStatus") or ""

    spot = _num(pdat.get("lastSalePrice"))
    prev_close = _num(sdat.get("lastSalePrice"))          # ← 唯一可靠昨收（2026-09-22 起可能为 null）

    # 当日真实区间：/historical 盘中无当日 bar、/info 不带区间 ⇒ 单发 realtime-trades。
    #   ★ 只在有明确交易时段时取（session="Cache" 属离线口径，不许当实时）。
    #   2026-12-17 起常规盘中报 "U.S. Trading Session"（旧 "Open"）→ 统一走判定函数。
    active = _us_status_active(mstatus)
    day = None
    if active:
        try:
            day = _nasdaq_day_range(sym)
        except Exception:
            day = None

    if prev_close is None and day:
        prev_close = day.get("prev_close")
    if prev_close is None:
        # 盘中：bars[-1] 就是上一交易日；已收盘：bars[-1] 是当天 ⇒ 昨收取 bars[-2]
        #   （原实现无条件用 bars[-2]，盘中等于把前天的收盘当昨收）
        if active and bars:
            prev_close = bars[-1]["c"]
        elif len(bars) > 1:
            prev_close = bars[-2]["c"]
        else:
            prev_close = bars[-1]["o"]
    if spot is None:                                      # 接口降级 → 退化为末根收盘
        spot = bars[-1]["c"]
        mstatus = mstatus or "Closed"

    change_pct = _num(pdat.get("percentageChange"))
    if change_pct is None and prev_close:
        change_pct = round((spot - prev_close) / prev_close * 100, 2)

    last = bars[-1]                                       # 最近一个已收盘交易日
    o, h, l, v = last["o"], last["h"], last["l"], last["v"]
    if day:                                               # 当日区间到手 → 用当日的
        o, h, l = None, day["high"], day["low"]           # （Nasdaq 无当日开盘价，宁缺勿假）
        v = day.get("volume")
        basis = "today"
    elif active:                                          # 盘中但取不到 → 明确留空
        o = h = l = v = None
        basis = "unavailable"
    else:                                                 # Closed / 未知口径 → 末根已收盘 bar
        basis = "last_closed"
    quote = {
        "ticker": sym,
        "market": "US",
        "name": info.get("companyName") or sym,
        "exchange": info.get("exchange"),
        "session": mstatus,                               # Pre-Market/Open/Closed/After-Hours
        "as_of": pdat.get("lastTradeTimestamp") or f"Closed at {last['d']}",
        "is_realtime": bool(pdat.get("isRealTime")),
        "spot": spot,
        "prev_close": prev_close,
        "bid": _num(pdat.get("bidPrice")),
        "ask": _num(pdat.get("askPrice")),
        "open": o, "high": h, "low": l, "volume": v,
        "day_high": (day or {}).get("high"),
        "day_low": (day or {}).get("low"),
        "ohlc_basis": basis,                              # today / unavailable / last_closed
        "turnover": None,
        "change_pct": change_pct,
        "pe_ttm": None, "pb": None, "market_cap": None, "float_cap": None,
        "bars": bars,
        "source": "nasdaq",
    }

    # 盘前/盘后明细：盘前量对判断「开盘会不会跳空」最有用
    mt = {"Pre-Market": "pre", "After-Hours": "after"}.get(mstatus)
    if mt:
        try:
            et = (_nasdaq_json(f"https://api.nasdaq.com/api/quote/{sym}/extended-trading"
                               f"?assetclass=stocks&markettype={mt}").get("data") or {})
            rows = ((et.get("infoTable") or {}).get("rows") or [])
            if rows:
                r0 = rows[0]
                quote["extended"] = {
                    "session": mstatus,
                    "last": _num(str(r0.get("consolidated", "")).split()[0]),
                    "volume": _num(r0.get("volume")),
                    "high": _num(str(r0.get("highPrice", "")).split()[0]),
                    "low": _num(str(r0.get("lowPrice", "")).split()[0]),
                }
        except Exception:
            pass
    return quote


def fetch_us_yahoo(symbol):
    """Yahoo v8 chart（备用源）。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=6mo&interval=1d"
    j = fetch_json(url)
    result = j.get("chart", {}).get("result", [None])[0]
    if not result:
        raise RuntimeError(f"Yahoo 未返回 {symbol} 数据")
    meta = result.get("meta", {})
    ts = result.get("timestamp", [])
    q = result.get("indicators", {}).get("quote", [{}])[0]
    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    spot = meta.get("regularMarketPrice")

    bars = []
    opens, highs, lows, closes, vols = (
        q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", []),
    )
    for i, t in enumerate(ts):
        o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
        if None in (o, h, l, c):
            continue
        bars.append({
            "d": datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc).strftime("%Y-%m-%d"),
            "o": float(o), "h": float(h), "l": float(l), "c": float(c),
            "v": float(v or 0),
        })
    if not bars:
        raise RuntimeError(f"Yahoo 返回空 bars：{symbol}")
    last = bars[-1]
    spot = spot if spot is not None else last["c"]
    # Yahoo meta 的 chartPreviousClose 偶尔 stale（如返回数月前的价），优先用 bars[-2] 的收盘
    bars_prev_close = bars[-2]["c"] if len(bars) > 1 else last["o"]
    if prev_close is None or (prev_close > 0 and abs(prev_close - bars_prev_close) / prev_close > 0.05):
        prev_close = bars_prev_close
    change_pct = round((spot - prev_close) / prev_close * 100, 2) if prev_close else None

    return {
        "ticker": symbol,
        "market": "US",
        "name": meta.get("shortName", meta.get("longName", symbol)),
        "session": "Closed",
        "as_of": None,
        "spot": spot,
        "prev_close": prev_close,
        "open": last["o"], "high": last["h"], "low": last["l"], "volume": last["v"],
        "turnover": None,
        "change_pct": change_pct,
        "pe_ttm": None, "pb": None, "market_cap": None, "float_cap": None,
        "bars": bars,
        "source": "yahoo",
    }


def fetch_us_stooq(symbol):
    """stooq 日线兜底（仅日线，spot 取末根收盘）。"""
    bars = fetch_stooq_bars(symbol)
    if not bars:
        raise RuntimeError(f"stooq 未返回 {symbol} 日线")
    last = bars[-1]
    prev_close = bars[-2]["c"] if len(bars) > 1 else last["o"]
    change_pct = round((last["c"] - prev_close) / prev_close * 100, 2)
    return {
        "ticker": symbol,
        "market": "US",
        "name": symbol,
        "session": "Closed",
        "as_of": None,
        "spot": last["c"],
        "prev_close": prev_close,
        "open": last["o"], "high": last["h"], "low": last["l"], "volume": last["v"],
        "turnover": None,
        "change_pct": change_pct,
        "pe_ttm": None, "pb": None, "market_cap": None, "float_cap": None,
        "bars": bars,
        "source": "stooq",
    }


# ───────────────────────── 盘前盘后实时快照源（2026-12-21） ─────────────────────────
# 背景：Yahoo v8 本机 403、代理 502，夜盘/盘前价缺可靠来源。实测两个**免 key 本机连通**的源：
#   · CNBC restQuote：ExtendedMktQuote 给真实盘口成交（Last NASDAQ LS / NYSE Arca + CTA 量
#     + 秒级 ISO 时间戳），**可成交参考**，补 Tiingo「合成参考价非可成交盘口」的缺口。
#   · 腾讯 qt.gtimg.cn：日线快照（现价/昨收/开高低/PE/市值/52 周高低）+ 精确时间戳。
#     只做快照与估值字段，日线接口（ifzq）实测只返首尾 2 根，**不当 bars 源**。
# 两者都返回与 fetch_us 同构的 quote（bars 为空），由调用方决定怎么并入。
CNBC_QUOTE_URL = ("https://quote.cnbc.com/quote-html-webservice/restQuote/"
                  "symbolType/symbol?symbols={sym}&requestMethod=itv&noform=1"
                  "&partnerId=2&fund=1&exthrs=1&output=json")
TENCENT_QT_URL = "https://qt.gtimg.cn/q=us{sym}"


def _cnbc_num(s):
    """'$377.67' / '1,014,540' / '+2.68%' / 'UNCH' → float；占位符 → None。"""
    if s is None:
        return None
    t = str(s).strip().replace("$", "").replace(",", "").replace("%", "").replace("+", "")
    if t in ("", "--", "-", "UNCH", "NA", "N/A", "null", "None"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def parse_cnbc_quote(payload, symbol=None):
    """从 CNBC restQuote 返回体取盘前/盘后真实盘口快照。

    payload 形如 {"FormattedQuoteResult": {"FormattedQuote": [{
        "symbol": "PANW", "last": "487.45", "previous_day_closing": "487.45",
        "curmktstatus": "PRE_MKT",
        "ExtendedMktQuote": {"type": "PRE_MKT", "source": "Last NASDAQ LS, VOL From CTA",
            "last": "500.50", "last_timedate": "9:55 PM EST",
            "last_time": "2026-12-20T21:55:39.127-0500", "change_pct": "+2.68%",
            "volume": "37,910", "mktcapView": "410.911B"}}]}}
    ⚠ 扩展时段价取 ExtendedMktQuote.last（真实盘口），常规价取 last；
      昨收取 previous_day_closing（不是 ExtendedMkt 的 UNCH）。
    """
    d = payload or {}
    rows = (((d.get("FormattedQuoteResult") or {}).get("FormattedQuote") or []))
    if not rows or not isinstance(rows[0], dict):
        return None
    q = rows[0]
    ext = q.get("ExtendedMktQuote") or {}
    ext_last = _cnbc_num(ext.get("last"))
    reg_last = _cnbc_num(q.get("last"))
    px = ext_last if ext_last is not None else reg_last
    if px is None or px <= 0:
        return None
    prev = _cnbc_num(q.get("previous_day_closing"))
    if prev is None or prev <= 0:
        prev = reg_last
    chg = _cnbc_num(ext.get("change_pct"))
    if chg is None:
        chg = _cnbc_num(q.get("change_pct"))
    if chg is None and prev:
        chg = round((px - prev) / prev * 100, 2)
    return {
        "ticker": (q.get("symbol") or symbol or "").upper(),
        "market": "US",
        "name": (q.get("name") or q.get("symbol") or symbol or ""),
        "session": str(ext.get("type") or q.get("curmktstatus") or ""),
        "as_of": ext.get("last_time") or ext.get("last_timedate") or q.get("last_time"),
        "spot": px,
        "prev_close": prev,
        "extended": {
            "session": str(ext.get("type") or ""),
            "source": ext.get("source"),
            "last": ext_last,
            "volume": _cnbc_num(ext.get("volume")),
            "change_pct": _cnbc_num(ext.get("change_pct")),
            "last_time": ext.get("last_time"),
            "last_timedate": ext.get("last_timedate"),
        } if ext else None,
        "change_pct": chg,
        "pe_ttm": _cnbc_num(q.get("pe")),
        "pb": None, "market_cap": None, "float_cap": None,
        "open": None, "high": None, "low": None, "volume": None, "turnover": None,
        "bars": [],
        "source": "cnbc",
    }


def fetch_us_cnbc(symbol, timeout=15, opener=None, fetcher=None):
    """CNBC 盘前/盘后真实盘口快照。失败抛异常由上层降级链接。"""
    u = CNBC_QUOTE_URL.format(sym=urllib.parse.quote(str(symbol).upper()))
    op = opener or urllib.request.urlopen
    raw = (op(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0",
                                                 "Referer": "https://www.cnbc.com/"}),
              timeout=timeout).read())
    q = parse_cnbc_quote(json.loads(raw.decode("utf-8", "ignore")), symbol)
    if not q:
        raise RuntimeError(f"CNBC 未返回 {symbol} 盘口快照")
    return q


def parse_tencent_quote(text, symbol=None):
    """腾讯 qt.gtimg.cn 美股快照 → 与 fetch_us 同构 quote。

    字段下标按实测 73 段返回体（2026-12-21 LSCC/PANW）：
      [1]中文名 [3]现价 [4]昨收 [5]今开 [6]量 [30]时间戳 [31]涨跌 [32]涨跌%
      [33]52周高 [34]52周低 [37]成交额 [39]PE(TTM) [45]总市值(亿) [46]英文名
    ⚠ 这是**收盘快照**（时间戳停在最近收盘），不当实时价、不当 bars 源。
    """
    if not text or "=" not in text:
        return None
    val = text.split("=", 1)[1].strip().strip('";')
    p = val.split("~")
    if len(p) < 40:
        return None

    def fnum(i):
        try:
            return float(p[i])
        except (ValueError, IndexError):
            return None

    px = fnum(3)
    if px is None or px <= 0:
        return None
    prev = fnum(4)
    chg = fnum(32)
    if chg is None and prev:
        chg = round((px - prev) / prev * 100, 2)
    return {
        "ticker": (symbol or p[2].split(".")[0] or "").upper(),
        "market": "US",
        "name": p[46] if len(p) > 46 and p[46] else (p[1] if p[1] else symbol),
        "session": "Closed",
        "as_of": p[30] if len(p) > 30 else None,
        "spot": px,
        "prev_close": prev,
        "open": fnum(5), "high": None, "low": None, "volume": fnum(6),
        "turnover": fnum(37),
        "change_pct": chg,
        "pe_ttm": fnum(39), "pb": None,
        "market_cap": (fnum(45) * 1e8) if fnum(45) else None,  # 单位：亿（美元）
        "float_cap": None,
        "fifty_two_week_high": fnum(33), "fifty_two_week_low": fnum(34),
        "bars": [],
        "source": "tencent",
    }


def fetch_us_tencent(symbol, timeout=15, opener=None):
    """腾讯 qt 美股收盘快照。失败抛异常由上层降级链接。"""
    u = TENCENT_QT_URL.format(sym=urllib.parse.quote(str(symbol).upper()))
    op = opener or urllib.request.urlopen
    raw = op(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0",
                                                "Referer": "https://gu.qq.com/"}),
             timeout=timeout).read()
    text = raw.decode("gbk", "ignore")
    q = parse_tencent_quote(text, symbol)
    if not q:
        raise RuntimeError(f"腾讯 qt 未返回 {symbol} 快照")
    return q


def _fetch_text_fallback(url, timeout=20, retries=2):
    """文本拉取（东财域名自动 http 优先，与 fetch_json_fallback 同模式）。

    给 jsonp 类接口用 —— fetch_json 内部 json.loads，非 JSON 文本会直接炸。
    """
    primary, fallback = url, None
    if url.startswith("https://") and ".eastmoney.com/" in url:
        primary = "http://" + url[8:]
        fallback = url
    elif url.startswith("https://"):
        fallback = "http://" + url[8:]
    last = None
    for u in [primary] + ([fallback] if fallback else []):
        for n in range(retries):
            try:
                req = urllib.request.Request(u, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.read().decode("utf-8", "ignore")
            except Exception as e:
                last = e
                if n + 1 < retries:
                    time.sleep(0.3 * (n + 1))
    raise last


def fetch_us_sina(symbol):
    """新浪美股日K兜底（ETF/指数宽基专用，实测 2026-10-15）。

    背景：QQQ/SPY 在 nasdaq（官方 API 不返 ETF/指数历史）、Yahoo（本机 502）、
    stooq（无数据）、东财（secid 有效但 kline 接口对美股返空）四源全败；
    新浪 jsonp 接口返回 2001 年起完整历史，是宽基取数的可靠兜底。
    仅日线，spot 取末根收盘（与 stooq 源同口径）。
    """
    sym = symbol.strip().upper()
    # ⚠ 两处坑（2026-10-15 实测）：① 不用 % 格式化——URL 里的 %20（jsonp 变量名
    #   var%20_x）会被当成格式符吞掉；② 回调名在**路径段**不是 query——
    #   jsonp_v2.php/var%20_x=/US_MinKService.getDailyK?symbol=X&___qn=3，
    #   写成 ?var%20_x= 新浪只回 var _x=(null)。
    url = ("https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php"
           "/var%20_x=/US_MinKService.getDailyK?symbol=" + sym + "&___qn=3")
    t = _fetch_text_fallback(url).strip()
    i = t.find("=(")
    if i >= 0:
        t = t[i + 2:]
    for suffix in (");", ")", ";"):
        if t.endswith(suffix):
            t = t[:-len(suffix)]
            break
    bars = []
    for r in json.loads(t):
        try:
            bars.append({"d": r["d"], "o": float(r["o"]), "c": float(r["c"]),
                         "h": float(r["h"]), "l": float(r["l"]),
                         "v": float(r.get("v") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    if not bars:
        raise RuntimeError("sina 未返回 %s 日线" % symbol)
    last = bars[-1]
    prev_close = bars[-2]["c"] if len(bars) > 1 else last["o"]
    change_pct = round((last["c"] - prev_close) / prev_close * 100, 2) if prev_close else None
    return {
        "ticker": symbol,
        "market": "US",
        "name": symbol,
        "session": "Closed",
        "as_of": None,
        "spot": last["c"],
        "prev_close": prev_close,
        "open": last["o"], "high": last["h"], "low": last["l"], "volume": last["v"],
        "turnover": None,
        "change_pct": change_pct,
        "pe_ttm": None, "pb": None, "market_cap": None, "float_cap": None,
        "bars": bars,
        "source": "sina",
    }


# ─────────────── 美股拆股前复权（2026-12-04 老罗要求） ───────────────
# 为什么必须做：日线源（nasdaq/stooq/sina）返回的都是**未复权原始价**，
# 一旦标的拆股，跨拆股日的均线全部错得离谱。实测 SOXX（2024-03-07、2026-11-05 各 3:1）：
#   MA50 显示 381.50（真值 162.66，错 2.3 倍）、20 日涨跌显示 −69.64%（真值 −8.93%）、
#   距 250 日高显示 −78.48%（真值 −35.44%）⇒ 「涨回趋势」这种判断会被数据直接骗反。
#
# 检测口径（启发式，无拆股事件接口可用 —— Yahoo events 在本机 502 走不通）：
#   拆股在日线上表现为「开盘即按比例下调、当日真实波幅正常」，判据四条同时成立：
#     ① 前收/开盘 ≈ 整数 R（R ∈ {2..25} 且 |偏离| ≤ 10%）
#     ② 当日 收/开 在 ±20% 内（真实波幅正常，排除「暴跌+反弹」形态）
#     ③ R 属常见拆股比例白名单（2,3,4,5,6,7,8,10,15,20）
#     ④ 拆股后 20 个交易日收盘中位数 ≤ (前收/R)×1.7（拆股后不可能快速回到拆股前价位）
#   ⚠ 已知局限：真实单日暴跌 −50%/−67% 后继续阴跌的形态，与拆股在价格序列上不可区分，
#     会被误判并做前复权。这类误判对均线的影响（把历史价整体缩小 R 倍）远小于「完全不
#     复权」造成的跨拆股断层，故接受；但 notes 会明示「启发式」。
_SPLIT_WHITELIST = (2, 3, 4, 5, 6, 7, 8, 10, 15, 20)


def detect_us_splits(bars, lookahead=20):
    """检测 bars 里的拆股点 → [(date, ratio_integer), ...]（旧→新）。"""
    if not bars or len(bars) < 3:
        return []
    out = []
    n = len(bars)
    for i in range(1, n):
        prev_c = bars[i - 1].get("c")
        o = bars[i].get("o")
        if not prev_c or not o or prev_c <= 0 or o <= 0:
            continue
        ratio_f = prev_c / o
        if not (1.8 <= ratio_f <= 26.0):
            continue
        r = int(round(ratio_f))
        if r not in _SPLIT_WHITELIST:
            continue
        if abs(ratio_f / r - 1.0) > 0.10:
            continue
        c = bars[i].get("c")
        if not c or abs(c / o - 1.0) > 0.20:
            continue
        fwd = [x.get("c") for x in bars[i:i + lookahead] if x.get("c")]
        if fwd and max(fwd) > (prev_c / r) * 1.6:
            # 拆股后价格应稳定在新量级附近；若 20 日内就冲回旧量级的 60% 以上，
            # 那不是拆股，是「砸盘后 V 型反弹」（两者在价格序列上唯一可分的特征）。
            continue
        out.append((bars[i].get("d"), r))
    return out


def adjust_us_splits(bars, splits=None):
    """前复权：把拆股日**之前**的 OHLC ÷ 累计 R、成交量 × 累计 R（最新价不变）。

    返回 (adjusted_bars, splits)。splits 为空时原样返回（不拷贝）。
    """
    if splits is None:
        splits = detect_us_splits(bars)
    if not splits:
        return bars, []
    out = [dict(b) for b in bars]
    for date, r in splits:
        for b in out:
            if date and b.get("d") and b["d"] < date:
                for k in ("o", "h", "l", "c"):
                    if b.get(k):
                        b[k] = b[k] / r
                if b.get("v"):
                    b["v"] = b["v"] * r
    return out, splits


def _apply_us_split_adjust(q):
    """把 fetch_us 各源的原始日线统一做前复权，并写回 splits 标记。"""
    if not isinstance(q, dict):
        return q
    bars = q.get("bars") or []
    adj, splits = adjust_us_splits(bars)
    if splits:
        q["bars"] = adj
        q["splits"] = [{"date": d, "ratio": r} for d, r in splits]
        q["split_adjusted"] = True
    else:
        q["split_adjusted"] = False
    return q


def fetch_us(symbol):
    """美股日线取数：Nasdaq → stooq → 新浪，逐源降级并汇总失败原因。

    ⚑ 2026-12-21 剔除 Yahoo v8：本机直连 403、代理隧道 502（实测），留在链里
      只会每次白等超时。盘前盘后价改由 CNBC / 腾讯 qt 两个**快照源**补，
      它们不进本降级链（bars 为空，不能做拆股复权与结构判定）：
      需要盘口价时直接调 `fetch_us_cnbc()` / `fetch_us_tencent()`。

    每个源返回的日线都是**未复权**原始价，出源前统一做拆股前复权
    （见 `_apply_us_split_adjust`），否则跨拆股日的均线/R 全部失真。
    """
    errs = []
    for name, fn in (("nasdaq", fetch_us_nasdaq),
                     ("stooq", fetch_us_stooq),
                     ("sina", fetch_us_sina)):
        try:
            return _apply_us_split_adjust(fn(symbol))
        except Exception as e:
            errs.append(f"{name}={type(e).__name__}:{str(e)[:70]}")
    raise RuntimeError(f"美股 {symbol} 各源均失败 → " + " | ".join(errs))


def resolve_out_path(out_path, market):
    """若 --out 给的是裸文件名(无目录分隔)，按市场重定向到 out_cn/(ASH) 或 out_us/(其他)；
    若已带目录，则保持原样。"""
    if not out_path:
        return out_path
    if os.path.basename(out_path) != out_path:
        return out_path
    mdir = "out_cn" if market == "ASH" else "out_us"
    return os.path.join(mdir, out_path)


def main():
    if len(sys.argv) < 2:
        print("usage: python fetch_market.py <TICKER> [--out path.json]", file=sys.stderr)
        sys.exit(1)
    ticker = sys.argv[1]
    out_path = None
    if "--out" in sys.argv:
        out_path = sys.argv[sys.argv.index("--out") + 1]
    market, code, secid_or_sym = detect_market(ticker)
    out_path = resolve_out_path(out_path, market)
    try:
        data = fetch_ash(secid_or_sym) if market == "ASH" else fetch_us(secid_or_sym)
    except Exception as e:
        data = {"ticker": ticker, "market": market, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(data, ensure_ascii=False, indent=2))
    if out_path:
        dir_ = os.path.dirname(os.path.abspath(out_path))
        if dir_:
            os.makedirs(dir_, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"# written to {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
