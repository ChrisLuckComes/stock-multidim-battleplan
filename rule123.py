#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
方向感知结构判定（延续 vs 反转）
================================
七种买法（当日只给一种，由 plan_entry 输出 mode；第 7 种 2026-10-13 老罗增）：
  T1 内部顺序（2026-09-26 老罗改：**平台 ⟷ 牛旗 并列**，W底 退到第三）：
  1. platform_break 平台突破（优先T1）：近 3 根内收盘站上活平台沿，买突破位
     （活沿见 living_platform；123 的 R1 仍是 P0–P1 反应高，二者不是同一个东西）
  2. flag_tl_break 旗形/牛旗突破（优先T1，与平台并列）：大阳/爆量旗杆后的下降整理旗面，
     收盘站上旗面下降趋势线即买（「过牛旗即是买点」）。未过线时另给 pre_breakout 的
     buy-stop 埋伏单（触发价 = 下一根旗面线值 +0.05×ATR，硬止损线下 1.0×ATR）。
     单票独立出口：`python gates/bull_flag_check.py <code> [--us]`。
     ★ flag_len 是**旗面自身长度**（旗杆末端→突破前最后一根），**不含突破后站线根数**
     —— 否则旗面 ≥18 根的票会在突破后第二天整体消失（MRNA 2026-08/09）。
     ★★ 两条硬条件（老罗 2026-09-26：「旗形整理最好不要跌破大阳线的最低点，否则无效，
     然后整理天数不要太长（不超过 20 日）」）：
       ① **旗面收盘不得跌破旗杆「最后一根大阳」的最低点**（`bull_flag_anchor` +
          `yang_floor`：普通大阳=当日最低价，真一字/跳空=缺口下沿）。**收盘破才算破**
          —— 盘中插针破、收盘收回不判无效（实测该组表现与全程守住组无差别），
          只在报告里以 `undercut` 标注。
       ② **整理天数（旗面自身根数）≤ 20**（`FLAG_LEN_MAX`）。
  3. w_bottom_break W底颈线突破（优先T1）：双底后收盘站上颈线且放量，买颈线
  4. line_pullback 沿线回踩（优先T1）：沿着肉眼可见的线上升，回踩该线买；默认 P0→P1 上升趋势线，仅明显贴均线才改用该均线
  5. impulse_pause 大阳后缩量回踩（次优先T2）：大阳线之后回踩缩量找买点。
     ★ 与牛旗是**同一件事的两个阶段**（老罗 2026-09-26）：本档只说明「整理成立」
     （预测性·试错仓），**「缩量」不是买点**；确认买点 = 收盘站上整理段上沿
     （水平→platform_break / 下倾→flag_tl_break，均 T1，判定上排在前面）。
     买区带 confirm_edge / confirm_kind / confirm_tier 指明该盯哪条确认线。
  6. downtrend_tl_break 下降趋势线突破（次优先T2）：下跌段反转，近 3 根内站上下降高点连线；与旗形区分，无旗杆则才用本模式
  7. ma_bull_align 短线多头战法（优先T1·弱势行情专属·链尾补位，2026-10-13 老罗定稿）：
     收盘 > MA5 > MA7 > MA10（严格多头排列）且 > MA20 且 > MA60（长均托底；MA60 压价
     上方不成立，如上海机场 10-13 临界观察）⇒ 盘中排列成立即买、不要求过突破高点；
     主卖点（动态）= 三短均线多头排列一打乱（MA5<MA7 或 MA7<MA10）即卖出；兜底硬止损
     = MA20/MA60 中更近者。优先级（老罗裁决）：其他战法优先，本战法排链尾最后判断。
  8. 流星砸坑战法 meteor_pit（第8种买法，2026-10-16 老罗授权）：天量高点 → 圆弧浅坑回调
     （5日线下拐、10日线守住、坑底距天量高点回撤≤15%）→ 站上5日线即买（强确认=站上
     天量日5日线价位）。是上升趋势动能再入场（非底部反转），止损锚=坑底，盈亏比高；
     与出水芙蓉（ma_reclaim_break）并列、不混同。接管规则同 T0 家族（wait/自否/「大阳后」
     家族时接管；recommend=True 强形态不抢标，仅并列挂载）。★ 2026-10-16 老罗正式授权为第8种买法（非 AI 自拟）。
  wait = 没有可执行模式，或距买位 >2×ATR

HH 两两比较不作门控。cond2 = 自 P1 未再创新低。不用 MA60。

数据：A 股东财 / 美股 Yahoo / --data 喂 fetch_market.py JSON。
"""
import urllib.request, json, sys, datetime, re, time, os

HEADERS = {"User-Agent": "Mozilla/5.0"}
NASDAQ_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nasdaq.com/",
}

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
# 顶部标志 K 线（墓碑/上吊/射击之星/十字星/大阴线 + 次日确认制）。
# 只做**否决**：`apply_top_signal_gate` 挂在 plan_entry 出口，不回写任何买区/止损口径。
import top_judgment as TS_TOP    # noqa: E402  顶部形态判断（几何形态版）
import ash_market  # noqa: E402  涨跌幅唯一真源：北交所 30% / 双创 20% / 主板 10%


# ★ 2026-12-31（老罗：「调短，不要傻等」）：Nasdaq 超时 20s×2 重试 ⇒ 单票两档×historical+info
#   真断网时白等 160s+（us_short_watch 6 票 = 8 分半全挂）。改 8s / 1 次 + 连续 3 次失败熔断 300s。
NASDAQ_TIMEOUT = 8
NASDAQ_RETRIES = 1
NASDAQ_FAIL_LIMIT = 3
NASDAQ_COOLDOWN = 300
_NASDAQ_FAIL_STREAK = 0
_NASDAQ_DOWN_UNTIL = 0.0


def reset_nasdaq_breaker():
    """清熔断状态（单测用）。"""
    global _NASDAQ_FAIL_STREAK, _NASDAQ_DOWN_UNTIL
    _NASDAQ_FAIL_STREAK = 0
    _NASDAQ_DOWN_UNTIL = 0.0


def fetch_json_nasdaq(url, timeout=NASDAQ_TIMEOUT, retries=NASDAQ_RETRIES):
    """Nasdaq 官方 API 需要完整浏览器头 + Referer，否则 403。"""
    global _NASDAQ_FAIL_STREAK, _NASDAQ_DOWN_UNTIL
    if time.time() < _NASDAQ_DOWN_UNTIL:
        raise RuntimeError("nasdaq 熔断冷却中（跳过，直接交给下一源）")
    last = None
    for n in range(retries):
        try:
            req = urllib.request.Request(url, headers=NASDAQ_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8", "ignore"))
                _NASDAQ_FAIL_STREAK = 0          # 成功即清零
                return j
        except Exception as e:
            last = e
            if n + 1 < retries:
                time.sleep(0.3 * (n + 1))
    _NASDAQ_FAIL_STREAK += 1
    if _NASDAQ_FAIL_STREAK >= NASDAQ_FAIL_LIMIT:
        _NASDAQ_DOWN_UNTIL = time.time() + NASDAQ_COOLDOWN
    raise last


def _num_q(s):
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


def is_ash(ticker: str) -> bool:
    return bool(re.fullmatch(r"\d{6}", ticker.strip()))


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


def bars_from_yahoo(sym, range_="6mo"):
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={range_}&interval=1d"
        j = fetch_json(url)
        r = j["chart"]["result"][0]
        ts = r["timestamp"]
        q = r["indicators"]["quote"][0]
        bars = []
        for i, t in enumerate(ts):
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            if None in (o, h, l, c):
                continue
            bars.append({
                "d": datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc).strftime("%Y-%m-%d"),
                "o": o, "h": h, "l": l, "c": c, "v": q["volume"][i] or 0,
            })
        return bars, r["meta"].get("regularMarketPrice")
    except Exception:
        bars = fetch_stooq_bars(sym)
        if not bars:
            raise RuntimeError(f"Yahoo 与 stooq 均未返回 {sym} 数据")
        return bars, bars[-1]["c"]


def bars_from_em(secid, lmt=130):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid}&klt=101&fqt=1&end=20500101&lmt={lmt}"
        "&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
    )
    kd = fetch_json_fallback(url).get("data", {})
    bars = []
    for line in kd.get("klines", []):
        p = line.split(",")
        if len(p) < 6:
            continue
        bars.append({
            "d": p[0], "o": float(p[1]), "c": float(p[2]),
            "h": float(p[3]), "l": float(p[4]), "v": float(p[5]),
        })
    # 最新价取末根
    last_q = None
    try:
        q = fetch_json_fallback(
            "https://push2.eastmoney.com/api/qt/stock/get"
            f"?secid={secid}&ut=fa5fd1943c7b386f172d6893dbfba10b&invt=2&fltt=2"
            "&fields=f43,f57,f58"
        ).get("data", {})
        last_q = float(q.get("f43")) if q.get("f43") else None
    except Exception:
        pass
    return bars, last_q


def secid_of(ticker: str):
    ticker = ticker.strip()
    if ticker.startswith(("60", "68", "69")):
        return f"1.{ticker}"
    return f"0.{ticker}"


_US_AC_CACHE = {}          # sym -> "stocks" / "etf"（进程内；命中后仍只发一发）


def _assetclass_order(s):
    """Nasdaq assetclass 探测顺序：命中的档位优先，其余按 [stocks, etf]。

    ★ 2026-09-24：原实现所有 Nasdaq 调用都写死 `assetclass=stocks`，导致
    **ETF 全线取不到**（实测 assetclass=stocks 对 SNDQ/SOXS/MUZ/SKDD/SOXX/SMH
    的 primaryData 为空、tradesTable 为 0 行；而 assetclass=etf 对 SNDK/ILMN 为空）。
    两个口径各自只覆盖一半标的 —— 写死任一个都会丢掉另一半。
    做空工具（SOXS/MUZ/SNDQ/SKDD）与板块 ETF（SOXX/SMH）全是 ETF ⇒
    修复前「做空腿永远没有盘前价、也没有日线」。
    """
    order = ["stocks", "etf"]
    hit = _US_AC_CACHE.get(s)
    if hit in order:
        order = [hit] + [x for x in order if x != hit]
    return order


def _nasdaq_info_raw(s, assetclass):
    """Nasdaq /info 单发（指定 assetclass）。"""
    return (fetch_json_nasdaq(
        f"https://api.nasdaq.com/api/quote/{s}/info"
        f"?assetclass={assetclass}").get("data") or {})


def nasdaq_info(sym):
    """Nasdaq /info 单发 → (spot, meta)。

    meta = {"session": marketStatus, "as_of": lastTradeTimestamp, "prev_close": 昨收}。

    为什么单独拆出来（2026-09-21）：日线可以走 `bars_source` 从快照/缓存复用，
    但「实时价 + marketStatus + 成交时刻」**只能现取** —— 而 `intraday_bar()` 的
    盘中合成正是靠 session=="Open" 与 as_of 推美东交易日，缺了就退回昨收口径
    （即 INTC 2026-09-17「突破了平台却让我买 104.03」那个坑）。
    单发实测 2–4s，比整条历史链路（约 6s）便宜一半，且不动 bars。

    `assetclass` 自动探测（见 `_assetclass_order`）：**ETF 必须走 etf 档**，
    否则盘前价恒为 None。命中档位进程内缓存，常态仍只发一发。
    """
    s = sym.upper()
    last_err = None
    connected = False
    fb_meta = {"session": "", "as_of": None, "prev_close": None}
    for ac in _assetclass_order(s):
        try:
            info = _nasdaq_info_raw(s, ac)
        except Exception as e:            # 网络/403：换下一档再试
            last_err = e
            continue
        connected = True
        pdat = info.get("primaryData") or {}
        sdat = info.get("secondaryData") or {}
        meta = {"session": info.get("marketStatus") or "",
                "as_of": pdat.get("lastTradeTimestamp"),
                "prev_close": _num_q(sdat.get("lastSalePrice"))}   # ← 唯一可靠昨收
        spot = _num_q(pdat.get("lastSalePrice"))
        if spot is not None:              # 该 assetclass 认这个代码
            _US_AC_CACHE[s] = ac
            return spot, meta
        if meta["prev_close"] is not None or meta["session"]:
            fb_meta = meta                # 这一档不认代码，但留个底（保持原形状）
    if last_err is not None and not connected:
        raise last_err                    # 两档都是网络错 ⇒ 如实抛（调用方会回退）
    return None, fb_meta


def bars_from_nasdaq(sym, days=400):
    """Nasdaq 官方 API：历史日线 + 实时/盘前快照 → (bars, spot, meta)。

    实测要点（2026-09-16）：
      · historical 只含「已收盘交易日」，盘中不会出现当日 bar；
        故 spot 必须来自 /info 的 primaryData（盘前/盘中实时），不能取 bars[-1].c。
      · marketStatus 由 Nasdaq 直接给出（Pre-Market/Open/Closed/After-Hours），
        免去自行判断夏令时/冬令时。
      · 不要用 /chart 的 previousClose 当昨收——它会滞后一整天（实测停在 9/14）。
    """
    s = sym.upper()
    today = datetime.date.today()
    frm = today - datetime.timedelta(days=days)
    # ★ 2026-09-24：assetclass 探测。ETF（SOXX/SMH/SOXS/SNDQ…）在 stocks 档
    #   tradesTable 为 0 行、必须走 etf 档（实测 SOXX/SMH/SOXS 各 275 根、
    #   SNDQ 106 根=成立日至今）。正股仍第一档命中，取数口径与行为不变。
    rows, last_err = [], None
    for ac in _assetclass_order(s):
        try:
            j = fetch_json_nasdaq(
                f"https://api.nasdaq.com/api/quote/{s}/historical"
                f"?assetclass={ac}&fromdate={frm:%Y-%m-%d}"
                f"&todate={today:%Y-%m-%d}&limit=300")
        except Exception as e:
            last_err = e
            continue
        rows = ((j.get("data") or {}).get("tradesTable") or {}).get("rows") or []
        if rows:
            _US_AC_CACHE[s] = ac
            break
    if not rows and last_err is not None:
        raise last_err                     # 两档都是网络错 ⇒ 抛，让上层回退下一源
    bars = []
    for r in rows:
        try:
            mm, dd, yy = str(r.get("date", "")).split("/")
        except ValueError:
            continue
        o, h, l, c = (_num_q(r.get("open")), _num_q(r.get("high")),
                      _num_q(r.get("low")), _num_q(r.get("close")))
        if None in (o, h, l, c):
            continue
        bars.append({"d": f"{yy}-{mm}-{dd}", "o": o, "h": h, "l": l, "c": c,
                     "v": _num_q(r.get("volume")) or 0.0})
    bars.sort(key=lambda b: b["d"])                      # 旧 → 新
    if not bars:
        raise RuntimeError(f"Nasdaq 未返回 {sym} 日线")

    spot, meta = None, {"session": "", "as_of": None, "prev_close": None}
    try:
        spot, meta = nasdaq_info(s)
    except Exception:
        pass
    return bars, (spot if spot is not None else bars[-1]["c"]), meta


_EM_US_CACHE = {}


def em_us_secid(sym):
    """东财美股 secid 前缀探测：105=纳斯达克、106=纽交所（结果缓存）。"""
    s = sym.upper()
    if s in _EM_US_CACHE:
        return _EM_US_CACHE[s]
    for pre in ("105", "106"):
        try:
            j = fetch_json_fallback(
                f"http://push2his.eastmoney.com/api/qt/stock/kline/get"
                f"?secid={pre}.{s}&klt=101&fqt=1&end=20500101&lmt=2"
                f"&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56")
            if ((j.get("data") or {}).get("klines") or []):
                _EM_US_CACHE[s] = f"{pre}.{s}"
                return _EM_US_CACHE[s]
        except Exception:
            continue
    raise RuntimeError(f"东财未识别美股 {sym} 的交易所前缀（105/106 均无数据）")


def bars_from_em_us(sym, klt=101, lmt=130):
    """东财美股 K 线（走 http 通道，见 fetch_json_fallback）。

    实测（2026-09-16）：东财 HTTPS 被中间设备阻断、HTTP 明文可通；
    且这是目前唯一提供「美股分钟级带量 K 线」的可用源——
    Nasdaq /chart 只有稀疏价格点（无量），新浪/腾讯美股分钟线均已失效。
      · klt=101 日线（d 形如 2026-09-15）
      · klt=5   五分钟（d 形如 2026-09-16 04:00，**北京时间**）
    """
    secid = em_us_secid(sym)
    url = (f"http://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}"
           f"&klt={klt}&fqt=1&end=20500101&lmt={lmt}"
           f"&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58")
    d = (fetch_json_fallback(url).get("data") or {})
    kl = d.get("klines") or []
    if not kl:
        raise RuntimeError(f"东财美股未返回 {sym} klt={klt} 数据")
    bars = []
    for line in kl:
        p = line.split(",")
        if len(p) < 6:
            continue
        # f51 时间 / f52 开 / f53 收 / f54 高 / f55 低 / f56 量
        bars.append({"d": p[0], "o": float(p[1]), "c": float(p[2]),
                     "h": float(p[3]), "l": float(p[4]), "v": float(p[5])})
    return bars, None, {"session": "", "as_of": None, "prev_close": None}


def bars_from_sina_us(sym):
    """新浪美股日 K 兜底（2026-12-31 加）。

    背景：`bars_from_us` 原链 nasdaq → 东财 → Yahoo(+stooq) 三源会**同时全灭**
    —— 实测 2026-12-31 盘前：nasdaq 超时/断连、东财不识别美股前缀（105/106 均无）、
    Yahoo 403 且 stooq 无数据 ⇒ us_short_watch 6 只票跑 8.5 分钟 0 结果，
    输出「今日可做空（无）」是假的空。
    新浪 jsonp 日 K 当天可用，且 `fetch_market.fetch_us_sina` 已有实现、不重写第二份。
    """
    import fetch_market as _fm
    d = _fm.fetch_us_sina(sym)
    bars = d.get("bars") or []
    if len(bars) < 2:
        raise RuntimeError("sina 未返回 %s 日线" % sym)
    meta = {"session": d.get("session") or "", "as_of": d.get("as_of"),
            "prev_close": bars[-1]["c"], "source": "sina"}
    return bars, d.get("spot"), meta


# ── 代理（2026-09-21 重写：默认不探、不用）──
# ★ 原实现在 _proxy_list() 里硬编码去连 127.0.0.1:7897 / 7890 / 7891 / 10809 / 1080，
#   **且没有直连兜底**。这等于脚本反复去连代理客户端（Clash / Clash Verge 的默认端口
#   就是 7897 / 7890）自己的端口，每次都带 20s 超时 —— 用户 2026-09-21 反馈「干扰到了
#   我的 clash verge 代理」。现在改成：**只有显式配置才走代理，候选中恒有直连兜底**，
#   想恢复自动探端口得显式开 WB_US_PROXY_AUTOPROBE=1。
PROXY_ENV = "WB_US_PROXY"
PROXY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "us_proxy.txt")
PROXY_OFF = ("off", "none", "direct", "0", "false", "no")
_YAHOO_PROXY = None


def _proxy_list():
    """美股分钟线的代理候选。**默认 [None] = 只直连，绝不探测本机端口。**

    显式配置（按优先级）：
      1. 环境变量 `WB_US_PROXY=http://127.0.0.1:7897`（也可写多个，逗号分隔）
      2. 仓库根目录 `us_proxy.txt`：一行一个代理 URL，`#` 开头为注释
    关闭：`WB_US_PROXY=off` 或 `WB_NO_PROXY=1`（有配置文件也不读）。
    退回旧行为（会去连本机常见代理端口，可能干扰你的代理客户端）：
      `WB_US_PROXY_AUTOPROBE=1`

    返回的候选**最后一项恒为 None（直连兜底）**。
    """
    if os.environ.get("WB_NO_PROXY"):
        return [None]
    env = str(os.environ.get(PROXY_ENV) or "").strip()
    if env.lower() in PROXY_OFF:
        return [None]
    out = []

    def add(p):
        p = (p or "").strip()
        if p and p not in out:
            out.append(p)

    add(_YAHOO_PROXY)
    for part in env.split(","):
        add(part)
    if not env and os.path.isfile(PROXY_FILE):
        try:
            with open(PROXY_FILE, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        add(line)
        except OSError:
            pass
    if os.environ.get("WB_US_PROXY_AUTOPROBE"):
        for p in (7897, 7890, 7891, 10809, 1080):
            add(f"http://127.0.0.1:{p}")
    out.append(None)                       # 直连兜底
    return out


def fetch_json_proxy(url, proxy=None, timeout=20):
    """经代理（或直连）取 JSON。

    注意：`proxy=None` 时用默认 opener，**仍会读本机 HTTP_PROXY/HTTPS_PROXY 环境变量**
    （本沙箱注入了 127.0.0.1:5892 = sandbox-cli.exe 自己的代理，不是用户的代理客户端）。
    这里不改这个行为 —— 它是本机能出网的通道；要「彻底不走任何代理」请用 `WB_NO_PROXY`
    配合显式空代理，或在宿主侧清掉这两个变量。
    """
    if proxy:
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        op = urllib.request.build_opener()
    req = urllib.request.Request(url, headers=NASDAQ_HEADERS)
    with op.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def bars_from_yahoo_min(sym, interval="5m", range_="1d"):
    """Yahoo 美股分钟线（带量）——美股盘中的**第二源**。

    实测（2026-09-16）：直连 query1.finance.yahoo.com 返回 403；经代理可通，
    返回带量 OHLC（5 分钟 78/79 根带量）。东财美股分钟线是唯一另一源，一旦被限流
    （批量取数后实测整站拒连）就没得用，故此处保留降级链。

    ★ 代理**不自动探测**（2026-09-21 改，见 _proxy_list 注释）：默认只直连。
    要用代理请显式设 `WB_US_PROXY=http://127.0.0.1:<端口>`，或写 `us_proxy.txt`。

    时间戳统一转成**北京时间**字符串 "YYYY-MM-DD HH:MM"，与东财口径一致，
    以便 us_trade_date / us_offset_min 通用。
    """
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym.upper()}"
           f"?interval={interval}&range={range_}&includePrePost=false")
    global _YAHOO_PROXY
    errs = []
    cand = _proxy_list()
    for proxy in cand:
        try:
            j = fetch_json_proxy(url, proxy if proxy else None)
        except Exception as e:
            errs.append(f"{proxy or 'direct'}={type(e).__name__}")
            continue
        res = ((j.get("chart") or {}).get("result") or [])
        if not res:
            errs.append(f"{proxy or 'direct'}=empty")
            continue
        r0 = res[0]
        ts = r0.get("timestamp") or []
        if not ts:
            errs.append(f"{proxy or 'direct'}=no_ts")
            continue
        q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
        o_, h_, l_, c_, v_ = (q.get("open") or [], q.get("high") or [],
                              q.get("low") or [], q.get("close") or [],
                              q.get("volume") or [])
        bars = []
        for i, t in enumerate(ts):
            if i >= len(c_):
                break
            oo, hh, ll, cc = (o_[i] if i < len(o_) else None,
                              h_[i] if i < len(h_) else None,
                              l_[i] if i < len(l_) else None, c_[i])
            if None in (oo, hh, ll, cc):
                continue
            bars.append({
                "d": datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M"),
                "o": float(oo), "h": float(hh), "l": float(ll), "c": float(cc),
                "v": float(v_[i] if i < len(v_) and v_[i] else 0),
            })
        if not bars:
            errs.append(f"{proxy or 'direct'}=no_bars")
            continue
        _YAHOO_PROXY = proxy
        return bars, None, {"session": "", "as_of": None, "prev_close": None,
                            "source": "yahoo_min", "proxy": proxy}
    hint = ("（未配置代理 → 只试了直连，Yahoo 直连 403 属正常；"
            "要用代理设 WB_US_PROXY=http://127.0.0.1:<你的端口> 或写 us_proxy.txt）"
            if cand == [None] else "")
    raise RuntimeError(f"Yahoo 分钟线 {sym} 全部失败 → " + " | ".join(errs) + hint)



# ── 美股时段现价（2026-10-22 老罗纠正）──────────────────────────────
# 白天（上海）做空扫描曾把 Nasdaq session=Closed 的 lastSalePrice(=昨收) 当现价，
# 写成「现价=昨收」被骂。根因：正规盘/盘后结束后 Nasdaq 标 Closed，primaryData
# 退回正规收盘价；但致富等券商 24h 可交易，夜盘仍有 Yahoo fullday / 新浪扩展价。
# 铁律：夜盘≠盘前≠盘后≠盘中；什么时段就取什么时段的价，禁止用昨收冒充现价。
_US_SESS_PRE = "Pre-Market"
_US_SESS_OPEN = "Open"
_US_SESS_AH = "After-Hours"
_US_SESS_ON = "Overnight"
_US_SESS_LABEL = {
    _US_SESS_PRE: "盘前",
    _US_SESS_OPEN: "盘中",
    _US_SESS_AH: "盘后",
    _US_SESS_ON: "夜盘",
}


def us_clock_session(now=None):
    """按美东时钟切时段（与 Nasdaq marketStatus 对齐的墙钟口径）。

    Pre-Market 04:00–09:30 ET · Open 09:30–16:00 · After-Hours 16:00–20:00
    · 其余 = Overnight（夜盘）。周末/美股休市也归 Overnight（仍取扩展价，勿用昨收）。
    """
    try:
        from zoneinfo import ZoneInfo
        et = (now or datetime.datetime.now(ZoneInfo("America/New_York")))
        if et.tzinfo is None:
            et = et.replace(tzinfo=ZoneInfo("America/New_York"))
        else:
            et = et.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        # 无 zoneinfo 时按上海−12h 近似美东夏令（仅兜底）
        bj = now or datetime.datetime.now()
        et = bj - datetime.timedelta(hours=12)
    # 周末没有正规盘。休市日无交易所日历，仍由 refine_us_spot 在 Nasdaq=Closed 时改取扩展价。
    if et.weekday() >= 5:
        return _US_SESS_ON
    t = et.hour * 60 + et.minute
    if 4 * 60 <= t < 9 * 60 + 30:
        return _US_SESS_PRE
    if 9 * 60 + 30 <= t < 16 * 60:
        return _US_SESS_OPEN
    if 16 * 60 <= t < 20 * 60:
        return _US_SESS_AH
    return _US_SESS_ON


def _yahoo_fullday_spot(sym):
    """Yahoo chart meta：fulldayPrice（含盘前/盘后/夜盘扩展）+ regularMarketPrice。

    返回 (fullday|None, regular|None, as_of_str|None)。失败 → (None, None, None)。
    """
    s = sym.upper()
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{s}"
           f"?range=1d&interval=1m&includePrePost=true")
    try:
        j = fetch_json(url, timeout=15)
        r0 = ((j.get("chart") or {}).get("result") or [None])[0] or {}
        m = r0.get("meta") or {}
        fd = m.get("fulldayPrice")
        reg = m.get("regularMarketPrice")
        try:
            fd = float(fd) if fd is not None else None
        except (TypeError, ValueError):
            fd = None
        try:
            reg = float(reg) if reg is not None else None
        except (TypeError, ValueError):
            reg = None
        as_of = None
        # 末根扩展分钟线时间（若有）
        ts = r0.get("timestamp") or []
        q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
        closes = q.get("close") or []
        last_i = None
        for i in range(len(closes) - 1, -1, -1):
            if closes[i] is not None:
                last_i = i
                break
        if last_i is not None and last_i < len(ts):
            as_of = datetime.datetime.fromtimestamp(
                ts[last_i], tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return fd, reg, as_of
    except Exception:
        return None, None, None


def _sina_us_ext_spot(sym):
    """新浪美股 hq.sinajs.cn：字段[21]=扩展时段价（盘前/盘后/夜盘打印），[1]=正规价。

    返回 (ext|None, regular|None, as_of|None)。需 Referer。
    """
    s = sym.lower()
    url = f"https://hq.sinajs.cn/list=gb_{s}"
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0",
                          "Referer": "https://finance.sina.com.cn"})
        with urllib.request.urlopen(req, timeout=12) as r:
            raw = r.read().decode("gbk", "ignore")
        import re
        m = re.search(r'="([^"]*)"', raw)
        if not m:
            return None, None, None
        parts = m.group(1).split(",")
        if len(parts) < 22:
            return None, None, None
        def _f(i):
            try:
                return float(parts[i]) if parts[i] not in ("", "--", "N/A") else None
            except (TypeError, ValueError, IndexError):
                return None
        reg, ext = _f(1), _f(21)
        as_of = parts[24] if len(parts) > 24 and parts[24] else (parts[3] if len(parts) > 3 else None)
        return ext, reg, as_of
    except Exception:
        return None, None, None


def refine_us_spot(sym, bars, spot, meta):
    """按当前美东时段把 spot 校准为该时段价；Closed+昨收冒充现价时改用扩展价。

    meta 增补：
      session          墙钟时段名（Pre-Market/Open/After-Hours/Overnight），
                       覆盖 Nasdaq 在夜盘误报的 Closed（保留 nasdaq_session）
      nasdaq_session   原始 Nasdaq marketStatus
      session_label    中文：盘前/盘中/盘后/夜盘
      spot_source      nasdaq | yahoo_fullday | sina_ext | bars_close
    日线 bars 不动（结构止损锚仍用最近已完成日线）。
    """
    meta = dict(meta or {})
    nasdaq_sess = str(meta.get("session") or "").strip()
    meta["nasdaq_session"] = nasdaq_sess
    clock = us_clock_session()
    meta["session"] = clock
    meta["session_label"] = _US_SESS_LABEL.get(clock, clock)
    prev = meta.get("prev_close")
    if prev is None and bars:
        prev = bars[-1].get("c")
        meta["prev_close"] = prev

    def _near(a, b, tol=1e-6):
        if a is None or b is None:
            return False
        try:
            return abs(float(a) - float(b)) <= max(tol, abs(float(b)) * 1e-8)
        except (TypeError, ValueError):
            return False

    # 盘中：信任 Nasdaq Open 实时价
    if clock == _US_SESS_OPEN and nasdaq_sess.lower() == "open" and spot is not None:
        meta["spot_source"] = "nasdaq"
        return bars, float(spot), meta

    # 盘前/盘后：Nasdaq 若已标对应时段且报价≠昨收，直接用
    ns_l = nasdaq_sess.lower().replace(" ", "")
    if clock == _US_SESS_PRE and "pre" in ns_l and spot is not None and not _near(spot, prev):
        meta["spot_source"] = "nasdaq"
        return bars, float(spot), meta
    if clock == _US_SESS_AH and ("after" in ns_l or "post" in ns_l) and spot is not None and not _near(spot, prev):
        meta["spot_source"] = "nasdaq"
        return bars, float(spot), meta

    # 夜盘，或 Nasdaq Closed / 报价退回昨收：改取扩展价（Yahoo fullday → 新浪[21]）
    need_ext = (
        clock == _US_SESS_ON
        or ns_l in ("", "closed")
        or spot is None
        or _near(spot, prev)
    )
    if need_ext:
        fd, yreg, yas = _yahoo_fullday_spot(sym)
        if fd is not None and not _near(fd, prev):
            meta["spot_source"] = "yahoo_fullday"
            if yas:
                meta["as_of"] = yas
            if yreg is not None and meta.get("prev_close") is None:
                meta["prev_close"] = yreg
            return bars, float(fd), meta
        # fullday 若碰巧等于昨收，仍优先于「假实时」；再试新浪
        sext, sreg, sas = _sina_us_ext_spot(sym)
        if sext is not None and not _near(sext, prev):
            meta["spot_source"] = "sina_ext"
            if sas:
                meta["as_of"] = sas
            return bars, float(sext), meta
        if fd is not None:
            meta["spot_source"] = "yahoo_fullday"
            if yas:
                meta["as_of"] = yas
            return bars, float(fd), meta
        if sext is not None:
            meta["spot_source"] = "sina_ext"
            if sas:
                meta["as_of"] = sas
            return bars, float(sext), meta

    # 兜底：仍有 Nasdaq/原 spot 就用；再不行用日线末收（并标明）
    if spot is not None:
        meta["spot_source"] = meta.get("spot_source") or "nasdaq"
        return bars, float(spot), meta
    if bars:
        meta["spot_source"] = "bars_close"
        return bars, float(bars[-1]["c"]), meta
    return bars, spot, meta


def _us_split_adjust(bars):
    """美股拆股前复权（口径与 `fetch_market.adjust_us_splits` 完全一致）。

    2026-12-04：本条链路（Nasdaq→东财→Yahoo）与 `fetch_market.fetch_us`
    是**两条独立取数线**，两边都返回未复权原始价。只在 fetch_market 侧复权，
    这里的 MA50/威科夫/R 仍会跨拆股断层（SOXX 实测 MA50 差 2.3 倍）。
    返回 (bars, splits)；任何异常退化为原样返回，绝不阻断取数。
    """
    try:
        from fetch_market import adjust_us_splits
        return adjust_us_splits(bars)
    except Exception:
        return bars, []


def bars_from_us(sym):
    """美股取数：Nasdaq（带盘前/市场状态）→ 东财 http → Yahoo（含 stooq 兜底）→ 新浪日K。
    统一返回 (bars, spot, meta)。

    ★ 2026-10-22：返回前经 refine_us_spot —— 按美东墙钟取「当前时段」现价
      （夜盘/盘前/盘后/盘中互不混用），禁止 Closed 时段用昨收冒充现价。
    ★ 2026-12-04：返回前做拆股前复权（见 `_us_split_adjust`），
      否则跨拆股日的均线/R 全部失真。
    """
    errs = []
    for name, fn in (("nasdaq", bars_from_nasdaq),
                     ("eastmoney", bars_from_em_us),
                     ("yahoo", bars_from_yahoo),
                     ("sina", bars_from_sina_us)):
        try:
            out = fn(sym)
        except Exception as e:
            errs.append(f"{name}={type(e).__name__}:{str(e)[:60]}")
            continue
        if len(out) == 2:                       # yahoo 返回 (bars, spot)
            bars, spot = out
            meta = {"session": "", "as_of": None, "prev_close": None,
                    "source": name}
        else:
            bars, spot, meta = out
            meta = dict(meta or {})
            meta.setdefault("source", name)
        bars, splits = _us_split_adjust(bars)
        if splits:
            meta["splits"] = [{"date": d, "ratio": r} for d, r in splits]
            meta["split_adjusted"] = True
        return refine_us_spot(sym, bars, spot, meta)
    raise RuntimeError(f"美股 {sym} 全部数据源失败 → " + " | ".join(errs))


def get_bars(sym, data_file=None):
    """→ (bars, spot, meta)。meta 目前只有美股会填（session/as_of/prev_close）。"""
    if isinstance(data_file, dict):
        return [dict(b) for b in data_file["bars"]], data_file.get("spot"), None
    if data_file:
        with open(data_file, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("bars", []), d.get("spot"), None
    if is_ash(sym):
        bars, last_q = bars_from_em(secid_of(sym))
        return bars, last_q, None
    return bars_from_us(sym)


def pivots(bars, w=3):
    """摆动高低点。允许并列（<=/>=），同簇内只保留更极端的一根，避免一字连板导致 R1 空。"""
    Hs, Ls = [], []
    n = len(bars)
    for i in range(w, n - w):
        hh, ll = bars[i]["h"], bars[i]["l"]
        if all(bars[j]["h"] <= hh for j in range(i - w, i + w + 1) if j != i):
            Hs.append((i, hh))
        if all(bars[j]["l"] >= ll for j in range(i - w, i + w + 1) if j != i):
            Ls.append((i, ll))

    def _dedup(ps, higher_is_better):
        out = []
        for i, p in ps:
            if out and i - out[-1][0] < w:
                better = p > out[-1][1] if higher_is_better else p < out[-1][1]
                if better:
                    out[-1] = (i, p)
                continue
            out.append((i, p))
        return out

    return _dedup(Hs, True), _dedup(Ls, False)


def line_val(p_b, p_a, idx):
    i_b, y_b = p_b
    i_a, y_a = p_a
    if i_a == i_b:
        return y_a
    return y_b + (y_a - y_b) * (idx - i_b) / (i_a - i_b)


def sma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) / n


# ★ 均线/关键位「站上」判据的临界容差（2026-11-19 老罗定：「战法没有完美满足的，即将满足也是满足」）
#   全市场回测 scratch/bt_tolerance_all_modes_20261119.py：站上 MA5/10/20/60、均线排列这类
#   【价·位】连续量判据，临界态(差≤0.5%)的后续期望不劣于满足态(T+5 中位 +0.16~0.59pt、胜率还略高)
#   ⇒ 这一刀切无信息量，给 0.5% 容差。
#   ⚠ 只适用于【价·位】判据。方向类(当日收涨/过昨高)、防追高类(距MA5≤5%/距墙/不追高)不加容差
#   —— 回测证明防追高有信息量(临界态 T+5 −0.67pt/胜率−2.3pt)，放宽等于放行追高。
MA_STAND_TOL_PCT = 0.5


def stands_above(price, level, tol_pct=MA_STAND_TOL_PCT):
    """价格站上均线/关键位（带临界容差）：price >= level*(1-tol%)。
    仅用于【价·位】连续量判据；方向/防追高类不适用。"""
    if price is None or level is None:
        return False
    return price >= level * (1.0 - tol_pct / 100.0)


def ema(closes, n):
    if len(closes) < n:
        return None
    k = 2.0 / (n + 1)
    e = sum(closes[:n]) / n
    for i in range(n, len(closes)):
        e = closes[i] * k + e * (1 - k)
    return e


def typical_vwap(bars, n):
    sl = bars[-n:] if len(bars) >= n else bars
    num = 0.0
    den = 0.0
    for b in sl:
        v = float(b.get("v") or 0)
        num += (b["h"] + b["l"] + b["c"]) / 3.0 * v
        den += v
    if den <= 0:
        return None
    return num / den


def sma_at(closes, n, i):
    if i + 1 < n:
        return None
    return sum(closes[i + 1 - n:i + 1]) / n


def ema_series(closes, n):
    out = [None] * len(closes)
    if len(closes) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(closes[:n]) / n
    out[n - 1] = e
    for i in range(n, len(closes)):
        e = closes[i] * k + e * (1 - k)
        out[i] = e
    return out


def atr14(bars, n=14):
    """Wilder ATR（与通达信/东财口径一致）。首值用前 n 根 TR 简单均值，其后递推。"""
    if len(bars) < 2:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < n:
        return sum(trs) / len(trs) if trs else None
    atr = sum(trs[:n]) / n
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr


def avwap_from(bars, start_i):
    series = [None] * len(bars)
    num = 0.0
    den = 0.0
    for i in range(start_i, len(bars)):
        b = bars[i]
        v = float(b.get("v") or 0)
        num += (b["h"] + b["l"] + b["c"]) / 3.0 * v
        den += v
        if den > 0:
            series[i] = num / den
    return series


def _px(obj):
    if not obj:
        return None, None
    if isinstance(obj, dict):
        return obj.get("i"), obj.get("price")
    return obj[0], obj[1]


def days_above_level(bars, level):
    if level is None:
        return 0
    n = 0
    for b in reversed(bars):
        if b["c"] > level:
            n += 1
        else:
            break
    return n


def living_platform(bars, Hs, atr_v, lookback=60, press_atr=2.5):
    """活平台沿：正在顶的、或刚被收盘打穿的那条阻力，不是突破阳的最高价。

    经典 R1 只取 P0–P1 之间最高，会漏 P1 之后的新沿、P0 之前仍压着的前高。
    但也不能把刚突破那根的高点（睿创 185）当成新 R1：近 3 根窗口里沿仍是被破的那条（179）。

    规则：只用已确认摆动高点（不含近端未走完枢轴、不含当日上影）。
    该高点之后有过收盘站上，就不再当未破沿。
    若近 3 根刚破了一条更低的沿，突破窗口内的新高全部丢掉（那是冲高，不是平台）。
    有更高的未破沿（闰土 14.22 vs 内沿 13.34）仍用未破沿。
    否则近 3 根刚破的沿就是活沿。远处 ATH 用 press_atr 滤掉。
    """
    n = len(bars)
    if n < 5 or not atr_v or atr_v <= 0:
        return None
    last_c = bars[-1]["c"]
    start = max(0, n - lookback)
    cands = [(i, h) for i, h in Hs if i >= start]
    if not cands:
        return None

    pressing = []
    fresh = []
    for i, h in cands:
        n_ab = days_above_level(bars, h)
        closed_after = any(bars[j]["c"] > h for j in range(i + 1, n))
        if (not closed_after) and h >= last_c and (h - last_c) <= press_atr * atr_v:
            pressing.append((i, h, n_ab))
        elif last_c > h and 1 <= n_ab <= 3:
            fresh.append((i, h, n_ab))

    if fresh:
        top_h = max(h for _, h, _ in fresh)
        win_start = n - days_above_level(bars, top_h)
        pressing = [(i, h, n_ab) for i, h, n_ab in pressing if i < win_start]

    if pressing:
        first = min(h for _, h, _ in pressing)
        shelf = [(i, h, n_ab) for i, h, n_ab in pressing if h <= first + 0.35 * atr_v]
        i, h, n_ab = max(shelf, key=lambda x: x[1])
        return {"i": i, "price": h, "days_above": n_ab, "kind": "pressing"}

    if fresh:
        i, h, n_ab = max(fresh, key=lambda x: x[1])
        return {"i": i, "price": h, "days_above": n_ab, "kind": "fresh_break"}
    return None


def count_tags(bars, level_at, atr_v, lookback=12, k=0.5):
    if not atr_v or atr_v <= 0:
        return 0, None
    n = len(bars)
    start = max(0, n - lookback)
    hits = 0
    last_dist = None
    band = k * atr_v
    for i in range(start, n):
        lv = level_at(i)
        if lv is None:
            continue
        lo, c = bars[i]["l"], bars[i]["c"]
        if min(abs(lo - lv), abs(c - lv)) <= band:
            hits += 1
        if i == n - 1:
            last_dist = c - lv
    return hits, last_dist


ANCHOR_LABEL = {
    "hl_trendline": "上升趋势线",
    "ema10": "EMA10",
    "sma20": "SMA20",
    "ma5": "MA5",
    "avwap_p1": "锚定VWAP",
    "platform_lip": "活平台沿",
    "r1": "突破位R1",  # 兼容旧字段；平台突破请用 platform_lip
    "w_neckline": "W底颈线",
    "flag_tl": "旗形下降趋势线",
    "yang_digest": "大阳调整区",
    "yang_gap": "缺口下沿",
    "down_tl": "下降趋势线",
}

# 埋伏单候选的展示名。平台版 `pre_breakout_order` **不写 `anchor` 字段**
# （它只有一个水平沿）⇒ 必须把 None 映射成「活平台沿」，否则「另有…同样够格」
# 那行提示会退化成默认文案。
PRE_BREAKOUT_LABEL = {
    None: "活平台沿",
    "platform_lip": "活平台沿",
    "down_tl": "下降趋势线",
    "flag_tl": "牛旗面线",
}

# 「地量小实体（十字星）」阈值：实体/ATR ≤ 此值 ⇒ 变盘临界（老罗 2026-09-26 定）。
# 用**实体绝对值 / ATR**，不用实体占根幅比 —— 老罗否掉了 ±0.10 那类毫厘边界。
FLAG_DRY_BODY_ATR = 0.15
# 「贴线待突破」的放量门槛（倍数·近 5 日均量）。低于此倍数 = 廉价过线，不做。
KNIFE_EDGE_RVOL = 1.5

# A股开盘至收盘（含午休）：当日 K 线未走完，量能不可信
_ASH_LIVE = (9 * 60 + 30, 15 * 60)


def is_live_bar(bars, market="ASH", now=None):
    """末根是否为今日未收盘 K 线（盘中量能/RVOL 不可信）。"""
    if not bars:
        return False
    now = now or datetime.datetime.now()
    if str(bars[-1]["d"])[:10] != now.strftime("%Y-%m-%d"):
        return False
    if market != "ASH":
        # 美股：当日末根即视为 live（无时区库时保守拦截）
        return True
    t = now.hour * 60 + now.minute
    return _ASH_LIVE[0] <= t < _ASH_LIVE[1]


def in_ash_session(date_str=None, now=None):
    """现在是否处于 A 股交易时段（09:30–15:00，含午休）。

    与 `is_live_bar` 分工不同：后者问「日线末根要不要丢」，本函数问「现在是不是盘中」。
    新浪日线在盘中**不返回当日半根**（10:23 取到的末根仍是昨天），两者必然不一致；
    合成一个判断会把盘中误报成【已收盘】，从而跳过盘中确认、错给次日预案。
    `date_str` 传实时快照的日期，用来排除非交易日（休市时快照停在上一交易日）。
    """
    now = now or datetime.datetime.now()
    if date_str and str(date_str)[:10] != now.strftime("%Y-%m-%d"):
        return False
    t = now.hour * 60 + now.minute
    return _ASH_LIVE[0] <= t < _ASH_LIVE[1]


# 美股「未收盘」时段：只有常规盘中才把今日 bar 合成进结构。
# 盘前/盘后成交稀疏，用它们充当「收盘站上」会造出新的假突破 —— 不合成。
# Closed → 日线本身已完整，合成反而会造出重复的一根。
_US_INTRADAY_SESSION = ("open",)
_US_SESSION_MIN = 390                    # 常规时段 09:30–16:00 ET
_US_OPEN_MIN = 9 * 60 + 30
_MON = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def us_session_clock(meta):
    """从 Nasdaq 快照的 `as_of`（'Sep 17, 2026 12:19 PM ET'）解出 (ET 日期, ET 分钟)。

    无时区库时不去自己换算夏令时 —— Nasdaq 已经把 ET 算好写进字符串，
    直接解析它，比拿北京时间减固定偏移稳。返回 (None, None) 表示解不出。
    """
    if not meta:
        return None, None
    m = re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4}) (\d{1,2}):(\d{2}) (AM|PM)",
                  str(meta.get("as_of") or ""))
    if not m:
        return None, None
    mon, day, yr, hh, mi, ap = m.groups()
    mo = _MON.get(mon)
    if not mo:
        return None, None
    h = int(hh) % 12 + (12 if ap == "PM" else 0)
    return f"{int(yr):04d}-{mo:02d}-{int(day):02d}", h * 60 + int(mi)


def project_session_volume(v, meta):
    """盘中累计量 → 预计全日量（量比口径）。

    半天的累计量直接比整日均量必然偏低：INTC 2026-09-17 12:26 ET 已成交 85.5M，
    rvol20 却算出 0.94 被标成「非放量」，而按已走时段折算约 2.1× = 真放量。
    低标放量会错误地压低仓位，故按 A 股量比习惯折算。取不到时钟则原样返回。
    """
    _, clk = us_session_clock(meta)
    if not v or clk is None:
        return v
    elapsed = min(max(clk - _US_OPEN_MIN, 1), _US_SESSION_MIN)
    return v * _US_SESSION_MIN / float(elapsed)


def intraday_bar(sym, meta, bars, fetch=None):
    """合成「今日盘中未收盘」的一根 K 线（美股）。

    背景（2026-09-17 INTC）：Nasdaq historical **只含已收盘交易日**，盘中取到的
    末根仍是昨日。原实现把 spot 只当一个附带字段，结构依旧按昨收算 —— 于是突破
    当天引擎完全看不见突破：模式停在昨收的 line_pullback，买区（99.45~104.03）
    整段落在突破位 106.69 之下，输出只剩「等回踩」。用户实况：「突破了平台，
    却让我 104.03 买」＝ 这个口径错位。

    今日 o/h/l/c 用 5 分钟线聚合。`v_raw` = 当日累计量（与 Nasdaq primaryData 的
    volume 实测吻合，INTC 9/17 12:19 ET：84.57M vs 84.56M）；`v` = 按已走时段折算的
    预计全日量（量比口径），避免半天量比整日均量被误读成「缩量」。

    仅在「常规盘中（session=Open）+ 日线尚未含当日」时才合成。盘前/盘后成交稀疏，
    不参与；已收盘或拿不到数据也返回 None。
    """
    if not bars or not meta:
        return None
    if str(meta.get("session") or "").strip().lower() not in _US_INTRADAY_SESSION:
        return None
    d_et, _ = us_session_clock(meta)
    if not d_et or str(bars[-1]["d"])[:10] >= d_et:
        return None                     # 拿不到交易日，或日线已含当日
    fn = fetch or (lambda s: bars_from_yahoo_min(s)[0])
    try:
        m5 = fn(sym) or []
    except Exception:
        return None
    m5 = [x for x in m5 if x.get("o") is not None and x.get("c") is not None]
    if not m5:
        return None
    hs = [x["h"] for x in m5 if x.get("h") is not None]
    ls = [x["l"] for x in m5 if x.get("l") is not None]
    if not hs or not ls:
        return None
    v_raw = sum(x.get("v") or 0 for x in m5)
    return {
        "d": d_et,
        "o": m5[0]["o"],
        "h": max(hs),
        "l": min(ls),
        "c": m5[-1]["c"],
        "v": project_session_volume(v_raw, meta),   # 量比口径，见函数注释
        "v_raw": v_raw,
        "live": True,                   # 标记：未收盘，量能为折算值
    }


def merge_intraday_bar(sym, bars, meta, market="US", fetch=None, live_bar=None):
    """把今日盘中未收盘 bar 并入日线序列 → (bars2, live_bar|None)。

    并入后 build_ev / plan_entry 会自然地把「今日站上平台沿」算成 fresh_break，
    买区随之从昨收的回踩位刷到突破位 —— 这是「不再永远等回踩」的关键。

    2026-10-16（老罗拍板 A 方案）：market="ASH" **不再无条件 return**。
    原前提「东财日线盘中不返回当日半根、meta 为空」已过时（东财/腾讯实测
    均返回当日半根）。ASH 改由调用方（probe_intraday 实验开关
    ASH_MERGE_LIVE_BAR，默认关）用分钟线自行合成半根后经 `live_bar` 传入；
    不传 = 保持旧行为（不并入）。
    `fetch` 仅供测试注入 5 分钟线（美股路径），生产走默认取数。
    """
    if not bars:
        return bars, None
    if market == "ASH":
        if not live_bar:
            return bars, None
        return bars + [live_bar], live_bar
    b = intraday_bar(sym, meta, bars, fetch=fetch)
    if not b:
        return bars, None
    return bars + [b], b


def is_yizi(bar, prev_c, atr_v):
    """真一字/振幅极小跳空：有缺口 + 振幅 tiny + 实体≈0。光脚大阳天然排除。"""
    if prev_c is None:
        return False
    has_gap = bar["o"] > prev_c * 1.01
    y_range = bar["h"] - bar["l"]
    body = abs(bar["c"] - bar["o"])
    tiny = y_range <= max(bar["c"] * 0.003, 0.15 * (atr_v or bar["c"] * 0.01))
    return bool(has_gap and tiny and body <= 0.03 * bar["c"])


def too_far_from_zone(z, atr_v, last_c, limit=2.0):
    """现价高出买位（level/突破位）>limit×ATR → 不追。与 SKILL「离买位 >2×ATR」对齐，不随买区带宽漂移。"""
    if not atr_v or last_c is None or not z:
        return False
    lv = z.get("level")
    if lv is None:
        return False
    return (last_c - lv) / atr_v > limit


def living_demand(bars, ev):
    """沿线回踩的线：默认 = P0→P1 上升趋势线。
    当该上升趋势线不可用（加速线豁免或 P0/P1 点数不足）时，才以明显贴轨的均线（EMA10/MA5/SMA20，
    近 8 根至少 4 次触及）兜底；趋势线可用时优先趋势线。不用 VWAP/R1 抢默认买区。
    """
    atr_v = atr14(bars)
    if not atr_v:
        return None
    last_i = len(bars) - 1
    closes = [b["c"] for b in bars]
    p0i, p0p = _px(ev.get("P0"))
    p1i, p1p = _px(ev.get("P1"))

    def pack(name, level, hits, dist):
        if level is None or dist is None:
            return None
        if dist < -0.4 * atr_v:
            return None
        return {
            "anchor": name,
            "level": level,
            "hits": hits,
            "dist_atr": dist / atr_v,
            "atr": atr_v,
            "cluster_lo": level,
            "cluster_hi": level,
        }

    tl_res = None
    slope = tl_slope_atr(bars, ev, atr_v)
    tl_steep = slope is not None and slope > TL_SLOPE_MAX_ATR
    # 加速线不作回踩锚：斜率超过 TL_SLOPE_MAX_ATR 时，这条线外推后必然「追上」
    # 价格，把横盘误报成跌破（2026-09-18 BE）。此时直接跳过它，让均线锚有机会。
    if (
        not tl_steep
        and p0i is not None and p1i is not None
        and p1p is not None and p0p is not None
        and p1p > p0p and p1i != p0i
    ):
        def tl(i, _a=(p0i, p0p), _b=(p1i, p1p)):
            return line_val(_a, _b, i)
        hits, dist = count_tags(bars, tl, atr_v)
        tl_res = pack("hl_trendline", tl(last_i), hits, dist)

    walk = None
    e10 = ema_series(closes, 10)

    def try_walk(name, level_at):
        hits, dist = count_tags(bars, level_at, atr_v, lookback=8, k=0.5)
        if hits < 4:
            return None
        return pack(name, level_at(last_i), hits, dist)

    for name, fn in (
        ("ema10", lambda i: e10[i]),
        ("ma5", lambda i: sma_at(closes, 5, i)),
        ("sma20", lambda i: sma_at(closes, 20, i)),
    ):
        w = try_walk(name, fn)
        if w is None:
            continue
        if walk is None or w["hits"] > walk["hits"]:
            walk = w

    # 默认趋势线；趋势线不可用（加速线豁免/点数不足）时以均线锚兜底，不再用 1.5×ATR 归一化阈值卡切换
    out = tl_res if tl_res is not None else walk
    if out is not None:
        # 诊断字段：供 note 说明「为什么没用 P0→P1 线」
        out["tl_steep"] = tl_steep
        out["tl_slope_atr"] = slope
    return out


def rising_tl_level(bars, ev):
    p0i, p0p = _px(ev.get("P0"))
    p1i, p1p = _px(ev.get("P1"))
    if (
        p0i is None or p1i is None or p0p is None or p1p is None
        or p1p <= p0p or p1i == p0i
    ):
        return None
    return line_val((p0i, p0p), (p1i, p1p), len(bars) - 1)


def still_uptrend(bars, ev, last_c, c2, p1p):
    """大阳后缩量回踩的升势过滤：收盘须在 P1 之上且未跌破 P0→P1 线。

    加速线豁免（2026-09-18 BE）：斜率 > TL_SLOPE_MAX_ATR 的 P0→P1 线，每天自行
    抬升的幅度已接近标的日波动，外推后「追上」价格是必然，不代表升势走坏 ——
    此时不以该线作否决，升势只由 P1 与 c2 把关（宁松勿错杀）。
    """
    if p1p is None or last_c is None or last_c <= p1p or not c2:
        return False
    _slope = tl_slope_atr(bars, ev, atr14(bars))
    if _slope is not None and _slope > TL_SLOPE_MAX_ATR:
        return True
    tl = rising_tl_level(bars, ev)
    if tl is not None and last_c < tl:
        return False
    return True


# 短均线锚：弱票阴跌/横盘也会反复蹭 MA5，肉眼是下跌趋势，脚本却给 line_pullback。
MA_WALK_ANCHORS = frozenset({"ma5", "ema10", "sma20"})

# P0→P1 上升趋势线的斜率上限（单位：×ATR/根）。
# 超过此值的线是「加速轨迹线」而非「支撑线」：它每天自行抬升的幅度已接近标的的
# 正常日波动，外推时会「追上」价格 —— 只要价格横盘一两根就自动变成「跌破」，
# 与价格是否真的走弱无关。此时该线既不作回踩锚，也不作否决依据。
#
# 2026-09-18 BE 实例：P0=9/1 低 197.50 → P1=9/14 低 249.05，斜率 6.44 元/根
# = 0.341×ATR/天（34 只样本第 94 百分位）。外推到 9/18 = 274.83；而按昨线
# 268.38 看，价格 269.64 仍在线上方 —— 外推一天就翻转了「是否跌破」的结论。
# 当日「跌破」的 5.19 元里，6.44 元是线自己涨上去的。
#
# 阈值 0.25 取自实测分布的 90 分位（50%:0.008 / 75%:0.088 / 90%:0.242）。
TL_SLOPE_MAX_ATR = 0.25


def tl_slope_atr(bars, ev, atr_v):
    """P0→P1 上升趋势线的斜率，单位 ×ATR/根。无有效线时返回 None。"""
    if not atr_v or atr_v <= 0:
        return None
    p0i, p0p = _px(ev.get("P0"))
    p1i, p1p = _px(ev.get("P1"))
    if (
        p0i is None or p1i is None or p0p is None or p1p is None
        or p1p <= p0p or p1i == p0i
    ):
        return None
    return (p1p - p0p) / (p1i - p0i) / atr_v


def ma_anchor_trend_ok(bars, ev, demand):
    """短均线锚的沿线回踩趋势闸门（2026-09-17 科华数据 002335 反例）。

    hl_trendline（摆动上升趋势线）不受限——那才是肉眼可见的升势沿线。
    ma5 / ema10 / sma20 必须满足其一，否则 recommend 强制 False：
      1. regime == continuation；或
      2. 收盘 > SMA20。
    """
    if demand is None:
        return True
    if demand.get("anchor") not in MA_WALK_ANCHORS:
        return True
    if ev.get("regime") == "continuation":
        return True
    if not bars:
        return False
    closes = [b["c"] for b in bars]
    s20 = sma_at(closes, 20, len(bars) - 1)
    last_c = bars[-1]["c"]
    if s20 is not None and last_c > s20:
        return True
    return False


def reversal_yang_ok(bars, imp, p1p, last_c, atr_v):
    """反转态下仍允许「大阳后缩量回踩」的放宽门控（2026-09-16 决定松绑）。

    背景：原门控 still_uptrend 要求 c2（自 P1 以来未创新低）。但强势票最常见的
    启动形态恰恰是「先破位洗盘 → 一根放量大阳收复 P1」——此时 c2=False 却已站上
    P1，结果整套大阳回踩分支被跳过，真信号整段丢弃（ILMN 9/15：+6.76%、量 1.70 倍、
    收 222.29 站上 P1 206.82，却只得到 wait 且买区为空）。

    放宽必须带防护，四条同时成立才认（任一不满足就退回原门控，宁缺勿滥）：
      1. 基准日收盘站上 P1 —— 结构与 structure_ok 同口径，破位尚未修复的不认；
      2. 大阳当日放量 —— 量 ≥ 1.5× 其前 20 日均量，无量的阳线不认；
      3. 大阳实体足够强 —— body ≥ 1.2×ATR 或 涨幅 ≥ 4%（弱阳不足以扭转破位）；
      4. 未回吐到大阳体下半部 —— 守住「反转仍有效」，跌破中点即视为失败。
    """
    if p1p is None or last_c is None or last_c <= p1p:
        return False
    yi = imp.get("yang_i")
    if yi is None or yi < 0 or yi >= len(bars):
        return False
    y = bars[yi]
    # 2) 放量：相对大阳前的 20 日均量
    pre = [float(b.get("v") or 0) for b in bars[max(0, yi - 20):yi]]
    pre = [v for v in pre if v > 0]
    if not pre:
        return False
    avg = sum(pre) / len(pre)
    y_vol = float(y.get("v") or 0)
    if y_vol <= 0 or avg <= 0 or y_vol < 1.5 * avg:
        return False
    # 3) 实体强度
    body = y["c"] - y["o"]
    pct = body / y["o"] if y["o"] else 0.0
    if (not atr_v or body < 1.2 * atr_v) and pct < 0.04:
        return False
    # 4) 未回吐到大阳体下半部
    mid = (y["l"] + y["h"]) / 2.0
    if last_c < mid:
        return False
    return True


def is_yang_bar(bar, atr_v, prev=None):
    body = bar["c"] - bar["o"]
    rng = bar["h"] - bar["l"]
    # 一字涨停：实体≈0，且须相对前收跳空（SKILL.md）；无缺口的一字/准一字不算大阳
    if body <= 0:
        if prev is None or not prev.get("c"):
            return False
        tiny = rng <= max(bar["c"] * 0.003, 0.15 * (atr_v or bar["c"] * 0.01))
        if not tiny:
            return False
        return bool(bar["c"] >= prev["c"] * 1.03)
    pct = body / bar["o"] if bar["o"] else 0
    strong = pct >= 0.03 or (atr_v and (body >= 0.8 * atr_v or rng >= 1.0 * atr_v))
    if not strong:
        return False
    if rng > 0 and (bar["c"] - bar["l"]) / rng < 0.55:
        return False
    return True


def vol_at_recent_low(bars, yang_i):
    """缩量：大阳之后这波调整里，末根量已到近期最低（允许 10% 容差），且低于大阳当日量。"""
    y_vol = float(bars[yang_i].get("v") or 0)
    last_v = float(bars[-1].get("v") or 0)
    after = [float(b.get("v") or 0) for b in bars[yang_i + 1:]]
    pos = [v for v in after if v > 0]
    if last_v <= 0 or not pos:
        return False
    min_v = min(pos)
    if last_v > min_v * 1.1:
        return False
    if y_vol > 0 and last_v >= y_vol:
        return False
    return True


def held_lows_3d(bars, yang_i, atr_v):
    """最近 3 根收盘都不下破「窗口之前」的回调最低收盘（允许 0.1×ATR）。未满 3 根不算。
    基准固定在 n-3 之外，禁止棘轮把阴跌误判成控盘。用收盘而非最低价。
    """
    n = len(bars)
    if n - 1 - yang_i < 3:
        return False
    pad = 0.1 * atr_v if atr_v else bars[-1]["c"] * 0.002
    prior = [bars[j]["c"] for j in range(yang_i + 1, n - 3)]
    ref = min(prior) if prior else bars[yang_i]["c"]
    return min(bars[j]["c"] for j in range(n - 3, n)) >= ref - pad


def yang_floor(bars, yang_i, atr_v):
    """防守位：普通大阳=当日低点；真一字/振幅极小跳空=缺口下沿（前收）。"""
    y = bars[yang_i]
    y_lo, y_hi = y["l"], y["h"]
    prev_c = bars[yang_i - 1]["c"] if yang_i > 0 else None
    has_gap = prev_c is not None and y["o"] > prev_c * 1.01
    yi_zi = is_yizi(y, prev_c, atr_v)
    if yi_zi:
        return {
            "yi_zi": True,
            "has_gap": True,
            "floor": prev_c,
            "zone_lo": prev_c,
            "zone_hi": y_hi,
            "gap_lo": prev_c,
            "gap_hi": y["o"],
        }
    return {
        "yi_zi": False,
        "has_gap": bool(has_gap),
        "floor": y_lo,
        "zone_lo": y_lo,
        "zone_hi": y_hi,
        "gap_lo": prev_c if has_gap else None,
        "gap_hi": y["o"] if has_gap else None,
    }


def find_impulse_pause(bars, atr_v):
    """最近一根大阳线之后的缩量回踩。返回 state + 买区字段。"""
    n = len(bars)
    last = bars[-1]
    last_c = last["c"]
    start = max(0, n - 10)
    yang_i = None
    for i in range(n - 1, start - 1, -1):
        prev = bars[i - 1] if i > 0 else None
        if is_yang_bar(bars[i], atr_v, prev):
            yang_i = i
            break
    if yang_i is None:
        return {"state": "no_yang"}
    y = bars[yang_i]
    y_lo, y_hi = y["l"], y["h"]
    fl = yang_floor(bars, yang_i, atr_v)
    floor, zone_lo, zone_hi = fl["floor"], fl["zone_lo"], fl["zone_hi"]
    # 两件事必须分开：
    #   大阳体 [zone_lo, zone_hi]（普通大阳=低点~高点）是「未走坏的有效性边界」——
    #     用来判断现价是否还在调整区、是否已延伸；
    #   买区/下单带 [buy_lo, buy_hi] 是「贴防守位 floor 单边向上 1.0×ATR」，
    #     与突破类买区同构。大阳体常宽达 2~2.5×ATR，把它当买区等于没有买区
    #     （挂在 19.09 和挂在 20.90 是两笔完全不同的交易），无法执行。
    body_lo, body_hi = zone_lo, zone_hi
    band = 1.0 * atr_v if atr_v else (body_hi - body_lo)
    buy_lo = floor
    buy_hi = min(body_hi, floor + band) if band > 0 else body_hi
    if buy_hi < buy_lo:
        buy_hi = buy_lo
    pad = 0.15 * atr_v if atr_v else floor * 0.005

    def _z(extra=None):
        zz = _empty_zone()
        zz.update({
            "type": "大阳后缩量回踩(次优先T2)",
            "anchor": "yang_gap" if fl["yi_zi"] else "yang_digest",
            "level": round(floor, 2),
            "primary_lo": round(buy_lo, 2),
            "primary_hi": round(buy_hi, 2),
            "in_zone": bool((buy_lo - pad) <= last_c <= (buy_hi + pad)),
            "dist_atr": round((last_c - buy_hi) / atr_v, 2) if atr_v else None,
            "extended": bool(last_c > body_hi + (0.5 * atr_v if atr_v else 0)),
            "invalidation": round(floor - pad, 2),
            "yang_d": y["d"],
            "hits": n - 1 - yang_i,
            "yi_zi": fl["yi_zi"],
            "has_gap": fl["has_gap"],
            "gap_lo": round(fl["gap_lo"], 2) if fl["gap_lo"] is not None else None,
            "gap_hi": round(fl["gap_hi"], 2) if fl["gap_hi"] is not None else None,
            "body_lo": round(body_lo, 2),
            "body_hi": round(body_hi, 2),
        })
        if extra:
            zz.update(extra)
        return zz

    extra = {
        "yang_i": yang_i,
        "yang_d": y["d"],
        "yang_low": y_lo,
        "yang_high": y_hi,
        "floor": floor,
        "yi_zi": fl["yi_zi"],
    }
    if yang_i == n - 1:
        # 大阳当日也要带 zone：否则调用方只能回退到别的买区/大阳体，
        # 计划卡上会出现两个互相矛盾的买区。
        return {"state": "yang_today", "zone": _z(), **extra}
    lows_after = [bars[j]["c"] for j in range(yang_i + 1, n)]
    min_after = min(lows_after)
    if min_after < floor - pad:
        return {"state": "broke_yang_low", "zone": _z(), **extra}
    shrink = vol_at_recent_low(bars, yang_i)
    held = held_lows_3d(bars, yang_i, atr_v)
    days_after = n - 1 - yang_i
    z = _z({"held_3d": held})
    if z["extended"]:
        return {"state": "extended", "zone": z, **extra}
    if not shrink:
        return {"state": "no_shrink", "zone": z, **extra}
    # 进买区只看下单带（贴防守位 1.0×ATR），不再用大阳体 —— 否则回踩到大阳中部
    # 就算「到位」，等于在大阳体内任意价位都能买。
    if z["in_zone"]:
        if days_after < 3:
            return {"state": "need_3d", "zone": z, **extra}
        if not held:
            return {"state": "still_falling", "zone": z, **extra}
        return {"state": "digest", "zone": z, **extra}
    return {"state": "waiting_back", "zone": z, **extra}


def _empty_zone():
    return {
        "type": "非候选",
        "path": "wait",
        "anchor": None,
        "level": None,
        "base": None,
        "gap_hi": None,
        "primary_lo": None,
        "primary_hi": None,
        "body_lo": None,
        "body_hi": None,
        "in_zone": False,
        "dist_atr": None,
        "hits": 0,
        "extended": False,
        "chase_only": False,
        "invalid": False,
        "invalid_reason": None,
        "invalidation": None,
        "vwap5": None,
        "ma5": None,
        "fail_lo": None,
        "fail_hi": None,
    }


# 回踩买区下沿相对锚的容差（×ATR）。
#
# 2026-09-18 SNDK：旧版买区是「锚 ±1.0×ATR」双侧对称，下沿落在锚下方整整 1 个 ATR。
# 那是**破线之后**的区域，本不该挂买单；更要命的是它必然低于任何「锚 −0.10×ATR」的
# 硬止损，于是 stop_plan 每次都判「买区与止损锚冲突」→ 把买区下沿抬到硬止损之上。
# 当硬止损锚（MA5）本身高过现价时，抬完的买区整个飞到现价上方：
#   SNDK 9/16 收 1519.97，回踩锚=上升趋势线 1492.76，输出的买区却是 1580.16~1604.72
#   （在收盘上方 60 元），结构止损 1585.76 还高过次日开盘 1564.53 = 买入即止损。
# 下沿只留毛刺余量（0.05×ATR），让「锚 −0.10×ATR」的硬止损天然落在买区下沿之下，
# 不再触发那条抬买区的分支；上沿保留 1.0×ATR，与 in_zone 的贴线门槛一致。
PULLBACK_ZONE_PAD_LO_ATR = 0.05
PULLBACK_ZONE_PAD_HI_ATR = 1.0


def zone_from_demand(demand, bars, ev):
    """沿线回踩买区：下沿=锚 −0.05×ATR（毛刺），上沿=锚 +1.0×ATR（与贴线门槛一致）。"""
    closes = [b["c"] for b in bars]
    last_c = closes[-1]
    ma5 = sma(closes, 5)
    v5 = typical_vwap(bars, 5)
    ma20 = sma(closes, 20)
    r1 = ev.get("R1", {}).get("price") if isinstance(ev.get("R1"), dict) else None
    out = _empty_zone()
    out["vwap5"] = round(v5, 2) if v5 is not None else None
    out["ma5"] = round(ma5, 2) if ma5 is not None else None
    if not demand:
        return out
    atr_v = demand.get("atr") or atr14(bars)
    level = demand["level"]
    pad = 1.0 * atr_v if atr_v else level * 0.01
    # 下沿：只留毛刺余量（见 PULLBACK_ZONE_PAD_LO_ATR 注释）。cluster 只在锚之上时
    # 才可能抬高上沿，下沿恒以锚为基准，不再整体下探 1 个 ATR。
    lo = min(demand.get("cluster_lo", level), level) - PULLBACK_ZONE_PAD_LO_ATR * pad
    hi = max(demand.get("cluster_hi", level), level) + PULLBACK_ZONE_PAD_HI_ATR * pad
    if last_c and hi - lo < last_c * 0.002:
        mid = (lo + hi) / 2.0
        lo, hi = mid * 0.997, mid * 1.003
    tagging = demand["dist_atr"] <= 1.0
    extended = demand["dist_atr"] > 2.0
    label = ANCHOR_LABEL.get(demand["anchor"], demand["anchor"])
    kind = f"延伸等回踩·{label}" if extended else f"回踩(A)·{label}"
    out.update({
        "type": kind,
        "path": "wait" if (extended or not tagging) else "A",
        "anchor": demand["anchor"],
        "level": round(level, 2),
        "primary_lo": round(lo, 2),
        "primary_hi": round(hi, 2),
        "in_zone": bool(tagging and not extended),
        "dist_atr": round(demand["dist_atr"], 2),
        "hits": demand["hits"],
        "extended": extended,
        # invalidation 兼容旧字段：结构位=该线本身（收盘破）；硬止损见 stop_plan
        "invalidation": round(level, 2),
    })
    if ev.get("cond3_break_prior_high") and r1:
        out["fail_lo"] = round(r1 * 0.99, 2)
        out["fail_hi"] = round((ma20 * 1.01 if ma20 else r1 * 1.01), 2)
    return out


def days_above_line(bars, p_b, p_a):
    n = 0
    for i in range(len(bars) - 1, -1, -1):
        if bars[i]["c"] > line_val(p_b, p_a, i):
            n += 1
        else:
            break
    return n


def detect_w_bottom(bars, Hs, Ls, atr_v, lookback=55):
    """W 底：近端两个近似等深的摆动低点 + 中间反弹高作颈线。

    返回 {l1, l2, neckline, neck_i, span} 或 None。不负责判定是否已突破。
    """
    n = len(bars)
    if n < 15 or not atr_v or atr_v <= 0 or len(Ls) < 2:
        return None
    start = max(0, n - lookback)
    lows = [(i, p) for i, p in Ls if i >= start]
    if len(lows) < 2:
        return None
    best = None
    for a in range(len(lows) - 1):
        for b in range(a + 1, len(lows)):
            i1, p1 = lows[a]
            i2, p2 = lows[b]
            span = i2 - i1
            if span < 5 or span > 40:
                continue
            depth = abs(p2 - p1)
            if depth > max(0.5 * atr_v, p1 * 0.03):
                continue
            # 右底不低于左底太多（允许略低，但不能破成单边下跌）
            if p2 < p1 - 0.35 * atr_v:
                continue
            neck_i, neck = None, None
            for j in range(i1 + 1, i2):
                if neck is None or bars[j]["h"] > neck:
                    neck, neck_i = bars[j]["h"], j
            # 也允许用两底之间已确认摆动高
            mid_hs = [(i, h) for i, h in Hs if i1 < i < i2]
            if mid_hs:
                hi = max(mid_hs, key=lambda x: x[1])
                if neck is None or hi[1] >= neck:
                    neck_i, neck = hi[0], hi[1]
            if neck is None or neck_i is None:
                continue
            rise = neck - max(p1, p2)
            if rise < max(0.8 * atr_v, max(p1, p2) * 0.03):
                continue
            # 右底之后、突破前，价格应主要在颈线之下活动
            after = bars[i2 + 1: n]
            if not after:
                continue
            closed_above = sum(1 for x in after if x["c"] > neck)
            if closed_above > 3:
                continue
            score = rise / atr_v - depth / atr_v + min(span, 20) / 20.0
            cand = {
                "l1": {"i": i1, "price": p1, "d": bars[i1]["d"]},
                "l2": {"i": i2, "price": p2, "d": bars[i2]["d"]},
                "neckline": neck,
                "neck_i": neck_i,
                "neck_d": bars[neck_i]["d"],
                "span": span,
                "score": score,
            }
            if best is None or score > best["score"]:
                best = cand
    return best


def local_highs(bars, w=2):
    """±w 滚动窗内的局部高点（比 pivots 更宽松）。

    必须比 pivots(w=3) 宽松：**单调下移段内 w=3 根本不产生枢轴高**。
    TEM 2026-08-27 高 71.89 因左侧 08-24 高 72.02 更高而被 w=3 丢弃，于是
    「下降高点连线」取不到锚点 —— 而 71.89 正是肉眼那条斜线的起点之一。
    """
    n = len(bars)
    out = []
    for i in range(w, n - w):
        h = bars[i]["h"]
        if all(bars[j]["h"] <= h for j in range(i - w, i + w + 1) if j != i):
            out.append((i, h))
    ded = []
    for i, h in out:
        if ded and i - ded[-1][0] < w:
            if h > ded[-1][1]:
                ded[-1] = (i, h)
            continue
        ded.append((i, h))
    return ded


def detect_down_trendline(bars, atr_v, start_i=None, lookback=30, w=2,
                          touch_k=0.35, viol_w=1.5, min_touch=2, max_viol=3):
    """下降趋势线：近端高点依次下移，选「被最多触碰、被最少收盘穿越」的那条。

    为什么不能用「P1 之前的两个枢轴高」（旧口径）：TEM 2026-09 的 P1 是 09-02
    低 60.06，其前两个枢轴高是 08-12@57.03 与 08-21@72.96 —— 那是一条**上升**
    线，外推到末根得到 97.99→111.65（而当期价格只有 60-70），declining=False，
    于是 downtrend_tl_break 永不触发。该画的其实是 08-21@72.96 → 09-02@67.10
    （下移、9 次触碰），即肉眼那条斜线。

    本函数只负责把线画对；突破判定（last_c > tl_now 且 days_above_tl ≤ 3）与
    量能门控交给调用方。锚点不含末根（末根是待判突破的那根，不能当摆动高）。
    """
    n = len(bars)
    if n < 12 or not atr_v or atr_v <= 0:
        return None
    lo_i = max(start_i if start_i is not None else 0, n - lookback)
    cand = [(i, h) for i, h in local_highs(bars, w) if i >= lo_i and i <= n - w - 1]
    if len(cand) < 2:
        return None
    best = None
    for a in range(len(cand)):
        for b in range(a + 1, len(cand)):
            i1, y1 = cand[a]
            i2, y2 = cand[b]
            if y2 >= y1 or i2 - i1 < w:
                continue
            p_b, p_a = (i1, y1), (i2, y2)
            touch = sum(
                1 for k in range(i1, n)
                if abs(bars[k]["h"] - line_val(p_b, p_a, k)) <= touch_k * atr_v
            )
            # 突破前的收盘穿越（末根不算：末根正是要判突破的那一根）
            viol = sum(
                1 for k in range(i1, n - 1)
                if bars[k]["c"] > line_val(p_b, p_a, k)
            )
            score = touch - viol_w * viol
            if best is None or score > best["score"]:
                best = {
                    "i1": i1, "y1": y1, "i2": i2, "y2": y2,
                    "touch": touch, "viol": viol, "score": score,
                }
    if best is None:
        return None
    if best["touch"] < min_touch or best["viol"] > max_viol:
        return None
    # 线的右端必须够近：远期化石线即使统计好看也不是「当期」结构
    if best["i2"] < n - 20:
        return None
    pb, pa = (best["i1"], best["y1"]), (best["i2"], best["y2"])
    tl_now = line_val(pb, pa, n - 1)
    if tl_now is None:
        return None
    return {
        "pb": {"i": best["i1"], "price": round(best["y1"], 4), "d": bars[best["i1"]]["d"]},
        "pa": {"i": best["i2"], "price": round(best["y2"], 4), "d": bars[best["i2"]]["d"]},
        "tl_now": tl_now,
        "days_above_tl": days_above_line(bars, pb, pa),
        "touches": best["touch"],
        "viol": best["viol"],
        "score": best["score"],
        "dist_atr": (bars[-1]["c"] - tl_now) / atr_v,
    }


FLAG_LEN_MIN = 3      # 旗面自身根数下限：更短 = 整理还没成形就突破了
# 旗面自身根数上限 = **一个月**。老罗 2026-09-26：「整理天数不要太长（不超过 20 日）」，
# 同日晚定口径：**旗帜越长 = 动能越弱 = 有效性越差 —— 这才是设阈值的理由** ⇒ 它是
# **动能闸门**，不是「顺手加的格式限制」；且「**不能在长了，整理一个月了**」——
# 20 根就是「一个月」的量化（21 根 = 一个月零一根，已经不该再算旗形买点）。
# ⚠️ 曾提出放宽到 30，**已否**（30 根 ≈ 一个半月，动能上解释不通）。
# ⚠️ **不得绕过**：不许「把一波 K 线合并成一根」把超长旗面压进 20 根，也不许
#    「退而求其次去试一根更晚、更短的旗杆」—— 那等于把「动能弱」藏起来。
#    当日已就此否掉多旗杆回退方案；ANET 2026-09-25（旗面 28 根）**判无效、暂不考虑**。
FLAG_LEN_MAX = 20


def bull_flag_anchor(bars, pole_start, pole_end, atr_v):
    """旗杆里「最后一根大阳」的最低点 —— 牛旗的失效线。

    老罗 2026-09-26：「旗形整理最好不要跌破大阳线的最低点，否则无效」。
    · 「大阳」复用 `is_yang_bar`（与「大阳后缩量回踩」同一套定义，不另造一套）；
    · 「最低点」复用 `yang_floor` —— 普通大阳 = 当日最低价；真一字/振幅极小跳空 = 缺口
      下沿（前收）。对 MRNA 2026-08-19 那根跳空大阳（o=116.02 前收 62.96）两者同值，
      因为它是「大实体跳空」而非一字；
    · 取**最后一根**：紧贴旗面之前那根启动阳线，即旗形整理真正在回踩的那根大阳
      （老罗 2026-09-26 选定；与「实体最大那根」「旗杆末根 K 线」相比，
      实测过滤强度分别约 47% / 16% / 69%）；
    · 旗杆内一根大阳都没有（小阳堆叠）时退回整段旗杆最低点，此时该条件几乎不触发。

    返回 {i, d, price, kind, yang_low}；`i=None` 表示走的是「整段旗杆低点」兜底。
    """
    for i in range(pole_end, pole_start - 1, -1):
        if is_yang_bar(bars[i], atr_v, bars[i - 1] if i > 0 else None):
            fl = yang_floor(bars, i, atr_v)
            return {"i": i, "d": bars[i]["d"], "price": fl["floor"],
                    "kind": "gap" if fl["yi_zi"] else "low",
                    "yang_low": bars[i]["l"]}
    return {"i": None, "d": None,
            "price": min(bars[j]["l"] for j in range(pole_start, pole_end + 1)),
            "kind": "pole_lo", "yang_low": None}


def detect_bull_flag(bars, Hs, atr_v, lookback=45, diagnostic=False):
    """上升旗形：先有旗杆（短促大涨），再有下降高点连成的旗面。

    返回 {pole_start, pole_end, pb, pa, tl_now, days_above_tl, flag_len,
          flag_low, flag_min_close, undercut, anchor, valid} 或 None。

    `diagnostic=True` 时**不返回 None**，而是回一份
    `{"valid": False, "invalid_reason": <闸门名>, ...}`，供 CLI/Agent 解释
    「为什么这只票不算牛旗」（老罗 2026-09-26 的硬条件需要能说出被哪一条否掉）。
    """
    n = len(bars)

    def _fail(reason, **extra):
        if not diagnostic:
            return None
        d = {"valid": False, "invalid_reason": reason}
        d.update(extra)
        return d

    if n < 20 or not atr_v or atr_v <= 0:
        return _fail("history_short", bars=n)
    start = max(1, n - lookback)
    best_pole = None
    # 旗杆：3–12 根内净涨幅够大，终点是局部高点
    for end in range(start + 2, n - 3):
        for length in range(3, 13):
            s = end - length + 1
            if s < start:
                break
            lo = min(bars[j]["l"] for j in range(s, end + 1))
            hi = bars[end]["h"]
            # 终点应接近区间最高
            if hi < max(bars[j]["h"] for j in range(s, end + 1)) * 0.985:
                continue
            gain = hi - lo
            pct = gain / lo if lo else 0
            if gain < 2.0 * atr_v and pct < 0.08:
                continue
            # 旗杆后至少还剩 4 根做旗面
            if n - 1 - end < 4:
                continue
            score = gain / atr_v + pct * 10
            if best_pole is None or score > best_pole["score"]:
                best_pole = {
                    "start": s, "end": end, "lo": lo, "hi": hi,
                    "score": score, "d0": bars[s]["d"], "d1": bars[end]["d"],
                }
    if best_pole is None:
        return _fail("no_pole")
    pe = best_pole["end"]
    # 旗面高点：旗杆结束后的下降摆动高（至少两个，后高低于前高）
    flag_hs = [(i, h) for i, h in Hs if i > pe]
    pb = pa = None
    if len(flag_hs) >= 2:
        _cand = None
        for k in range(len(flag_hs) - 1, 0, -1):
            i2, p2 = flag_hs[k]
            i1, p1 = flag_hs[k - 1]
            if p2 < p1 and i2 > i1:
                _cand = ((i1, p1), (i2, p2))
                break
        # ★ 2026-09-26 新增守卫：旗面线的锚点必须落在**旗面内**。
        #   突破之后出现的新高也会进 Hs，一旦被选成 pa，线就被拖到突破价上
        #   —— 即 TEM 家族的「形态在突破当天自我消失」。判据用「该候选线自己的
        #   days_above」反推旗面末根，锚点不得晚于它。
        if _cand is not None:
            if _cand[1][0] <= n - 1 - days_above_line(bars, _cand[0], _cand[1]):
                pb, pa = _cand
    if pb is None or pa is None:
        # 枢轴不够（下移段内 w=3 不产生枢轴高）→ 用近端局部高点检出。
        # 旧实现取「旗杆后右半段最高点」近似，突破那根自己会成为右半段最高点，
        # 线被拖到突破价、days_above_tl 归零 —— 形态在突破当天自我消失
        # （TEM 2026-09-15：9/14 线=62.18 正确，9/15 跳到 68.94、days_above=0）。
        alt = detect_down_trendline(bars, atr_v, start_i=pe + 1)
        if alt is not None:
            pb = (alt["pb"]["i"], alt["pb"]["price"])
            pa = (alt["pa"]["i"], alt["pa"]["price"])
        else:
            seg = bars[pe + 1:]
            if len(seg) < 4:
                return _fail("flag_too_short", pole_start=best_pole["start"], pole_end=pe)
            mid = pe + 1 + len(seg) // 2
            hi_end = max(mid + 1, n - 1)        # 右段最高点候选不含末根
            h1 = max(range(pe + 1, mid + 1), key=lambda i: bars[i]["h"])
            h2 = max(range(mid, hi_end), key=lambda i: bars[i]["h"])
            if bars[h2]["h"] >= bars[h1]["h"]:
                return _fail("no_declining_high", pole_start=best_pole["start"], pole_end=pe)
            pb, pa = (h1, bars[h1]["h"]), (h2, bars[h2]["h"])
    if pb is None or pa is None:
        return _fail("no_flag_line", pole_start=best_pole["start"], pole_end=pe)
    # ★★ 2026-09-26：`flag_len` 是**旗面自身的长度**（旗杆末端 → 突破前最后一根），
    #   **不含突破之后连续站线的根数**。
    #
    #   旧口径 `flag_len = n - 1 - pe` 会随时间无限增长，于是「旗面 ≤20 根」这道
    #   闸门会在突破后**第二天**把整个形态判死：MRNA 2026-08/09 的旗面 19 根，
    #   09-17 过旗面线当天 flag_len=20 尚可 → 09-18 变 21 → detect_bull_flag
    #   直接返回 None，**形态在最该被看见的时候消失**。
    #   更要命的是这两道规则本来互相矛盾：下游 `flag_tl_break` 要求
    #   `days_above_tl ∈ [1,3]`（3 根新鲜窗口），而 flag_len≤20 使这个窗口对
    #   ≥18 根的旗面根本不可达（要在线上 3 根，flag_len 至少要 21）。
    #   改口径后：旗面长度稳定（MRNA 恒为 19），新鲜度只由 days_above_tl 管。
    days_above = days_above_line(bars, pb, pa)
    flag_end = n - 1 - days_above
    flag_len = flag_end - pe
    if flag_len < FLAG_LEN_MIN:
        return _fail("flag_too_short", flag_len=flag_len,
                     pole_start=best_pole["start"], pole_end=pe)
    if flag_len > FLAG_LEN_MAX:
        # 老罗 2026-09-26：「整理天数不要太长（不超过 20 日）」；同日晚定：
        # **旗帜越长 = 动能越弱 = 有效性越差**，且「**不能在长了，整理一个月了**」
        # —— 20 根 = 一个月，这才是设阈值的理由 ⇒ 它是**动能闸门**（放宽到 30 已否）。
        # ⚠️ 不得绕过：不许「合并 K 线缩短旗面」、也不许「改试一根更晚更短的旗杆」
        #    （2026-09-26 否掉多旗杆回退；ANET 28 根明确判无效、暂不考虑）。
        return _fail("flag_too_long", flag_len=flag_len, limit=FLAG_LEN_MAX,
                     pole_start=best_pole["start"], pole_end=pe)
    flag_bars = bars[pe + 1:flag_end + 1]
    if not flag_bars:
        return _fail("flag_empty", flag_len=flag_len)
    flag_low = min(x["l"] for x in flag_bars)
    if best_pole["hi"] - flag_low > 0.66 * (best_pole["hi"] - best_pole["lo"]):
        return _fail("retrace_too_deep", flag_len=flag_len, flag_low=flag_low,
                     pole_hi=best_pole["hi"], pole_lo=best_pole["lo"])
    # ★★ 硬条件 ①（老罗 2026-09-26）：旗面整理不得跌破旗杆大阳线的最低点，否则无效。
    #   **收盘破才算破** —— 盘中插针破、收盘收回不判无效（实测「盘中破收盘守」那组
    #   过线后 5 日表现与全程守住组无差别，砍它是白砍；与仓库既有的「结构止损=收盘破」
    #   口径也一致）。盘中插破记进 `undercut`，由报告/CLI 提示。
    anchor = bull_flag_anchor(bars, best_pole["start"], pe, atr_v)
    flag_min_close = min(x["c"] for x in flag_bars)
    undercut = bool(anchor["price"] is not None and flag_low < anchor["price"])
    break_anchor = bool(anchor["price"] is not None and flag_min_close < anchor["price"])
    if break_anchor:
        return _fail("flag_break_pole_low", flag_len=flag_len, flag_low=flag_low,
                     flag_min_close=flag_min_close, anchor=anchor, undercut=True,
                     pole_start=best_pole["start"], pole_end=pe)
    tl_now = line_val(pb, pa, n - 1)
    if tl_now is None:
        return _fail("no_tl")
    # 旗面期间多数收盘应在旗杆高点之下、旗杆中点之上（未彻底破位）
    mid_pole = (best_pole["lo"] + best_pole["hi"]) / 2.0
    below_pole_hi = sum(1 for x in flag_bars if x["c"] < best_pole["hi"]) / len(flag_bars)
    above_mid = sum(1 for x in flag_bars if x["l"] > mid_pole * 0.98) / len(flag_bars)
    if below_pole_hi < 0.6:
        return _fail("flag_not_below_pole_hi", flag_len=flag_len,
                     ratio=round(below_pole_hi, 3))
    if above_mid < 0.35:
        return _fail("flag_back_to_pole_mid", flag_len=flag_len, ratio=round(above_mid, 3))
    return {
        "pole_start": best_pole["start"],
        "pole_end": pe,
        "pole_lo": best_pole["lo"],
        "pole_hi": best_pole["hi"],
        "pole_d0": best_pole["d0"],
        "pole_d1": best_pole["d1"],
        "pb": {"i": pb[0], "price": pb[1], "d": bars[pb[0]]["d"]},
        "pa": {"i": pa[0], "price": pa[1], "d": bars[pa[0]]["d"]},
        "tl_now": tl_now,
        "days_above_tl": days_above,
        "mid_pole": mid_pole,
        "flag_len": flag_len,
        # 旗面末根索引（突破前最后一根）。报告/CLI 用来说清「过线是从哪根开始的」。
        "flag_end": flag_end,
        # 硬条件①：旗面低点 vs 旗杆大阳线最低点。undercut=盘中插破但收盘收回（仍有效）。
        "flag_low": flag_low,
        "flag_min_close": flag_min_close,
        "anchor": anchor,
        "undercut": undercut,
        "valid": True,
    }


def key_break_level(bars, atr_v, last_c, lo=0.20, hi=1.5):
    """上方最近的可突破位 K（供盘中「关键位突破」通道使用）。

    只回答「盘中站上哪个价算突破成立」，不回答「买区在哪」。

    候选一 近期整理上沿 —— bars[-4:-1] 的最高价（天然 ≥2 根之前形成，
           所以不会把「昨天刚创的高点」当成阻力，从而变成追加速段）。
           必要性：ILMN 2026-09-15 突破的正是 9/9 高点 212.18，
           而 9/9 左侧更高（9/8 的 219.45），进不了 pivots。
    候选二 摆动前高     —— pivots 上方最近的高点。

    过滤：距现价必须落在 [lo, hi]×ATR。太近（<0.2ATR）没有突破意义，
    太远（>1.5ATR）当日不可及。取**较低**者——更近的阻力才是先要打的位。
    """
    if not atr_v or atr_v <= 0:
        return None
    n = len(bars)
    out = []
    if n >= 4:
        seg = bars[-4:-1]
        best = max(seg, key=lambda b: b["h"])
        if best["h"] > last_c:
            out.append({"kind": "近期整理上沿", "level": best["h"], "date": best["d"]})
    try:
        Hs, _ = pivots(bars[:-1], 3)
        ups = sorted({h for _, h in Hs if h > last_c})
        if ups:
            out.append({"kind": "摆动前高", "level": ups[0], "date": None})
    except Exception:
        pass
    valid = [c for c in out if lo * atr_v <= (c["level"] - last_c) <= hi * atr_v]
    if not valid:
        return None
    k = min(valid, key=lambda x: x["level"])
    k["level"] = round(k["level"], 2)
    k["dist_atr"] = round((k["level"] - last_c) / atr_v, 2)
    return k


def zone_at_level(level, atr_v, last_c, kind, ev, bars):
    """突破类买区：自突破位【单边向上】，带宽 1.0×ATR。

    下沿不低于突破位——本模式的定义就是「收盘站上突破位」，在尚未突破的价位挂买单
    自相矛盾；同时保证硬止损（锚 −0.10×ATR）恒落在买区下沿之下，不会出现
    「按买区挂单成交，成交价却已在硬止损下方」。
    跳空突破例外：突破根跳空越过突破位时，买区基准上移到缺口上沿（= 突破根低点），
    买区不得落进缺口（SKILL「不买回补缺口」，石头科技 8/25 例）。
    dist / extended / 不追高闸门的基准恒为突破位本身，不随买区基准漂移。
    """
    z = _empty_zone()
    closes = [b["c"] for b in bars]
    v5 = typical_vwap(bars, 5)
    z["vwap5"] = round(v5, 2) if v5 is not None else None
    ma5 = sma(closes, 5)
    z["ma5"] = round(ma5, 2) if ma5 is not None else None
    if level is None:
        return z
    band = 1.0 * atr_v if atr_v else level * 0.01
    base = level
    gap_hi = None
    if len(bars) >= 2 and atr_v:
        y, prev_c = bars[-1], bars[-2]["c"]
        # 跳空越过突破位：缺口上沿（= 突破根低点）才是实际买点
        if y["o"] > prev_c + 0.2 * atr_v and y["l"] >= prev_c and y["l"] > level:
            gap_hi = round(y["l"], 2)
            base = y["l"]
    lo, hi = base, base + band
    if last_c and hi - lo < last_c * 0.002:
        mid = (lo + hi) / 2.0
        lo, hi = mid * 0.997, mid * 1.003
    if "W底" in kind or "颈线" in kind:
        anchor = "w_neckline"
    elif "旗形" in kind:
        anchor = "flag_tl"
    elif "平台" in kind:
        anchor = "platform_lip"
    else:
        anchor = "down_tl"
    dist = None
    if last_c is not None and atr_v:
        dist = (last_c - level) / atr_v
    z.update({
        "type": kind,
        "anchor": anchor,
        "level": round(level, 2),
        "base": round(base, 2),
        "gap_hi": gap_hi,
        "primary_lo": round(lo, 2),
        "primary_hi": round(hi, 2),
        "dist_atr": round(dist, 2) if dist is not None else None,
        "in_zone": bool(last_c is not None and lo <= last_c <= hi),
        "extended": bool(dist is not None and dist > 2.0),
        # 结构位=突破位本身；硬止损由 stop_plan 另给
        "invalidation": round(level, 2),
    })
    return z


# 大阳下沿落到突破位下方超过这么多 ATR，才改用中点。中点更窄，避免止损被放到过远的下沿。
WIDE_YANG_ATR = 1.0


def _broken_hard_cands(bars, y, level, atr_v, long_yang, z):
    """已突破时的硬止损候选。返回按「最窄优先」排好的列表，通常只留一条。"""
    raw = [("阳线下沿", y["l"])]
    if long_yang and atr_v and (level - y["l"]) > WIDE_YANG_ATR * atr_v:
        mid = (y["h"] + y["l"]) / 2.0
        raw.append(("大阳中点", mid))
    closes = [b["c"] for b in bars]
    ma5 = z.get("ma5")
    if ma5 is None:
        ma5 = sma(closes, 5)
    if ma5 is not None:
        raw.append(("MA5", ma5))
    ma10 = sma(closes, 10)
    if ma10 is not None:
        raw.append(("MA10", ma10))
    if len(bars) >= 8:
        _hs, lows = pivots(bars, w=2)
        if len(lows) >= 2:
            (i0, p0), (i1, p1) = lows[-2], lows[-1]
            if p1 > p0 and i1 != i0:
                tl = line_val((i0, p0), (i1, p1), len(bars) - 1)
                if tl is not None:
                    raw.append(("上升趋势线", tl))
    under_px = z.get("primary_lo")
    if under_px is None:
        under_px = level
    # 买区下沿本身可以当硬锚（跳空日阳线下沿 = 缺口下沿 = primary_lo）。
    # 硬止损再减 0.10×ATR，仍然落在买区之下。只认严格小于会把这根锚丢掉，
    # 退回去拿买区上方的均线，最后被判「技术锚不可用」落到 5% 成本兜底。
    under = [it for it in raw if it[1] is not None and it[1] <= under_px]
    pool = under or [it for it in raw if it[1] is not None]
    if not pool:
        return [("阳线下沿", y["l"])]
    pool.sort(key=lambda it: it[1], reverse=True)
    return [pool[0]]


HARD_STOP_TRIGGER = (
    "开盘已在硬止损下→开盘走；盘中破后3分钟仍在下或分钟线新低→市价走；"
    "1–2分钟收回且非放量加速阴→当毛刺"
)

# 硬止损距买区下沿不足这么多 ATR 时，等于把止损塞进单日噪声带：名义上有止损，
# 实际一次正常波动就被扫掉。此时若同族还有**更宽**的合法锚，降级过去（2026-09-18）。
NOISE_ROOM_ATR = 0.25

# 噪声带只在**突破类**成立（2026-09-18 收尾）。分家的理由是可执行价不同：
#   突破类：买区下沿 = 突破位本身，是真实成交价。硬止损塞在它下面 <0.25×ATR，
#           就是「一次正常波动即扫」= 名义止损。
#   回踩类（line_pullback / impulse_pause）：买区下沿只是理想成交价，实际成交在线上，
#           主风控是**收盘破线**的结构止损；硬止损本就是 0.10×ATR 的毛刺滤网。
#           用同一个阈值去量它，全市场 44 个候选里会误报 15 个（都是 line_pullback），
#           警告随即退化成噪声。故回踩类只报 hard_dist_atr，不报 hard_noise。
BREAKOUT_MODES = ("platform_break", "w_bottom_break",
                  "flag_tl_break", "downtrend_tl_break")

# 两档止损的执行口径。用户侧约束：不能盯整场 + 券商不支持条件单时，「盘中轨」根本
# 执行不了 —— 必须让输出自己说清楚哪条腿不需要盯盘，别让人以为有保护。
STRUCT_EXEC = "收盘口径 — 不需要盯盘：次日开盘/晨起按收盘价判定，收盘破即走"
HARD_EXEC = ("盘中口径 — 需要盯盘或券商条件单；两者都没有时此腿不可执行，"
             "届时保护只剩收盘轨（应改用更低限价买入，用买价替代止损）")

# SKILL 硬止损锚名；禁止静默改写成「买区下沿」
SKILL_HARD_ANCHORS = ("突破位", "阳线下沿", "大阳中点", "MA5", "缺口下沿")

# ★★ 止损的**成本口径**（2026-09-29 老罗纠正，推翻旧「买入即止损 = 无效档」）
#   ① **不存在无效档**。任何买价都配得出止损：技术锚能用就用，用不了就按成本给，
#      最差给一个浮亏上限比例。旧逻辑把**买价当常量**、让止损去迁就它，方向反了 ——
#      正确顺序是「止损先定（成本可承受）→ 买价贴着止损买」。
#   ② **止损首先是成本管理，其次才是技术点位**。打板买入的人不会把止损挂到涨停板
#      低点（−10%），而是改用大阳中点 —— 锚的选取服务于「这单最多亏多少」，
#      不是「图上哪个低点最近」。
#   ③ 收紧永远合法、放宽才需要理由 ⇒ 止损宽度一律 ≤ STOP_MAX_PCT。
STOP_MAX_PCT = 0.05
# 止损定好后，买价贴着线买所需的最小缓冲（防止「买在止损上」= 零风险假赔率）
STOP_HUG_ATR = 0.5


def cost_capped_stop(level, px, name):
    """把止损收敛到「成本可承受」：宽度 ≤ STOP_MAX_PCT。

    px 缺失或过宽时按 level×(1−STOP_MAX_PCT) 兜底。
    返回 (止损价, 锚名, 是否被成本上限收紧/兜底)。
    """
    if not level or level <= 0:
        return (round(px, 2) if px is not None else None), name, False
    floor = level * (1 - STOP_MAX_PCT)
    if px is None:
        return round(floor, 2), "成本兜底(浮亏≤%d%%)" % round(STOP_MAX_PCT * 100), True
    if px < floor:
        return (round(floor, 2),
                "%s→成本上限(原%.2f 宽%.1f%%＞%d%%)" % (
                    name, px, (level - px) / level * 100, round(STOP_MAX_PCT * 100)),
                True)
    return round(px, 2), name, False


def stop_plan(bars, mode, z, atr_v):
    """两档止损：结构（收盘破）+ 硬止损（SKILL 合法锚 − 0.10×ATR）。

    铁律一：锚名与数值严格绑定 —— hard 恒等于「锚价 − gap」。禁止为迁就买区把数值
            悄悄下移：那会让报告上「锚=大阳中点」配一个离中点好几个 ATR 的价。
    铁律二：硬止损必须落在买区下沿之下。若 SKILL 的合法锚都做不到（买区与锚冲突），
            如实挂 stop_warning，并把买区下沿抬到硬止损之上 —— 让路的是买区，
            不是止损数值，也不是锚名。
    铁律零（2026-09-18 SNDK，2026-09-29 老罗纠正后重写）：**任何止损锚都必须低于买价**
            —— 这是唯一不可让的。**「锚低于现价」不是判据**：向上突破档的买价本就在
            现价之上，其止损高于现价是正常形态，用现价判「买入即止损」会误杀所有突破档。
            锚不可用（缺失 / 在买价之上 / 宽于 STOP_MAX_PCT）时**不构成否决**：
            ① 止损先按成本定（技术锚 → 更紧的锚 → 浮亏上限 STOP_MAX_PCT 兜底，
               见 cost_capped_stop）；② 买价贴着止损买（买区下沿 ≥ 止损 +
               STOP_HUG_ATR×ATR）。老罗原话：「永远不会存在无效挡，止损除了技术点之外
               更多的是针对自己的成本……哪怕贴着线买，做大阳线也罢」。
            历史触发场景：SNDK 9/14~9/16，价格从 1764 跌到 1519，MA5=1676/1634/1586
            全在收盘价之上，旧代码仍拿它当「收盘破」的结构止损（锚本身选错，
            该换锚 / 走成本兜底，而不是判整单无效）。
    """
    if not bars or not atr_v or not z or z.get("level") is None:
        return None
    z.pop("stop_warning", None)
    z.pop("buy_lo_adjusted", None)
    y = bars[-1]
    body, rng = abs(y["c"] - y["o"]), y["h"] - y["l"]
    long_yang = (
        y["c"] > y["o"]
        and (body >= 0.8 * atr_v or rng >= 1.0 * atr_v or (y["o"] and body / y["o"] >= 0.03))
    )
    level = z["level"]
    buy_lo = z.get("primary_lo") if z.get("primary_lo") is not None else level
    gap = 0.10 * atr_v
    last_c = y["c"]

    def _usable(px):
        """2026-09-29 成本口径：锚价必须低于**买价 level**（不是现价）。
        向上突破档的锚可以介于现价与买价之间 —— 那是合法的贴线买形态。"""
        return px is not None and px < level

    def _rej_txt(rejected):
        return "、".join(f"{n}@{round(p, 2)}" for n, p in rejected)

    def _resolve(cands):
        """cands 已按 SKILL 优先级排序 [(锚名, 锚价)]。
        取第一个「锚价 − gap < 买区下沿」的锚；数值恒 = 锚价 − gap。
        返回 (锚名, 锚价, hard, warning, hard_note)。

        2026-09-18：在「已通过」的锚里，若首选那条距买区下沿 < NOISE_ROOM_ATR×ATR
        （止损被塞进单日噪声带，名义有止损、实际等于没有），且同族存在**更宽**的合法锚，
        就降级到更宽那条。铁律一不变（数值恒 = 该锚价 − gap）、铁律二不变（仍在买区下沿
        之下），只是把「先到先得」换成「噪声带内让位给更宽的合法锚」。
        触发场景：突破后隔夜/次日入场 —— 买区已上移，大阳中点算出的止损只距沿 0.03×ATR，
        等于没有止损（INTC 2026-09-17 实例）。

        2026-09-18 铁律零：进入本函数前先把「锚价 ≥ 现价」的候选剔除，并在 hard_note
        里写明剔除原因 —— 不让「买入即止损」的锚混进铁律一/二的取舍。
        """
        first = None
        ok = []
        rejected = []
        usable_n = 0
        # 硬锚要低于「实际会买的价」（买区下沿），不是只能低于突破位 level。
        # 跳空把买区抬离突破位之后，缺口下沿高于 level、却仍在买价之下，
        # 这是短线硬止损，不能因为「不低于 level」就整段丢掉、改走 5% 成本兜底。
        _fill = buy_lo if buy_lo is not None else level

        def _hard_anchor_ok(px):
            if px is None or _fill is None:
                return False
            if px < level:
                return True
            return px <= _fill and (px - gap) < _fill

        for name, px in cands:
            if px is None:
                continue
            h = px - gap
            if not _hard_anchor_ok(px):
                rejected.append((name, px))
                continue
            usable_n += 1
            if h < buy_lo:
                ok.append((name, px, h))
            # first 只在**可用**锚里取最低的那条：warn 分支要把买区抬到硬止损之上，
            # 若这里留着一个「买入即止损」的锚，抬完的买区会整个飞到现价上方
            # （SNDK 2026-09-16 就是这么来的）。
            if first is None or h < first[2]:
                first = (name, px, h)
        rej_note = (
            f"已剔除不低于买价 {round(_fill, 2)} 的锚 {_rej_txt(rejected)}（止损必须低于买价）"
            if rejected else None
        )
        if ok:
            name, px, h = ok[0]
            room = buy_lo - h
            if room >= NOISE_ROOM_ATR * atr_v or len(ok) == 1:
                return name, px, h, None, rej_note
            wname, wpx, wh = min(ok, key=lambda t: t[2])
            if wname == name:
                return name, px, h, None, rej_note
            return wname, wpx, wh, None, (
                (rej_note + "；" if rej_note else "")
                + f"首选锚 {name}@{round(px, 2)} − gap 得硬止损 {round(h, 2)}，距买区下沿 "
                f"{round(buy_lo, 2)} 仅 {round(room / atr_v, 2)}×ATR（落在单日噪声带内）"
                f"→ 按同族合法锚降级到更宽的 {wname}@{round(wpx, 2)}，硬止损 "
                f"{round(wh, 2)}（距买区下沿 {round((buy_lo - wh) / atr_v, 2)}×ATR）"
            )
        if first is None:
            # ⚠ 2026-10-10：原先硬return ...None，把 rej_note 丢掉 ⇒「为什么把 MA5
            #   剔了」在「全部候选锚都不可用」这条路径上完全静默。实测捕获：
            #   tests/report/test_review_fixes.py::
            #   test_pullback_struct_stop_is_the_line_not_lagging_ma5。
            #   全部候选被剔除时 rej_note 恰恰是唯一的信息，不能丢。
            return (None, None, None, None,
                    (rej_note + "；" if rej_note else "")
                    + "全部候选锚均不可用 ⇒ 回落成本兜底")
        name, px, h = first
        if usable_n == 0:
            # ⚠ 2026-10-10：此处原先只回 warn、丢掉 rej_note ⇒「为什么剔除 MA5」这条
            #   留痕在成本兜底路径上会丢（tests/report/test_review_fixes.py::
            #   test_pullback_struct_stop_is_the_line_not_lagging_ma5 实测捕获）。
            #   warn 走 sp["warning"]、note 走 sp["hard_note"]，两条路径都得能查到剔除原因，
            #   否则「锚被剔除」变成静默行为，无法复盘。
            return None, None, None, (
                f"SKILL 合法锚（{_rej_txt([(n, p) for n, p in cands if p is not None])}）"
                f"全不低于现价 {round(last_c, 2)} —— 技术锚此刻不可用；按成本口径回落"
                f"浮亏上限 {STOP_MAX_PCT:.0%} 兜底（**非否决**：止损先按成本定，买价贴着止损买）"
            ), ((rej_note + "；") if rej_note else "") + (
                f"全部候选锚均不低于买价 {round(level, 2)} ⇒ 回落成本兜底"
                f"（{STOP_MAX_PCT:.0%}）")
        return name, px, h, (
            f"SKILL 合法锚（{' / '.join(str(c[0]) for c in cands)}）中最低的 "
            f"{name}@{round(px, 2)} − gap = {round(h, 2)}，仍不低于买区下沿 "
            f"{round(buy_lo, 2)}；买区与止损锚冲突 —— 已把买区下沿上抬到硬止损之上"
            f"（可执行价位以 primary_lo 为准）"
        ), rej_note

    def _finish(struct_name, struct, hard_name, hard, warn, note=None):
        # ★★ 2026-09-29 老罗纠正：**不存在「买入即止损 = 无效档」**。
        #   旧逻辑把买价 level 当常量，要求止损必须同时低于买价与现价，做不到就
        #   不给止损、交总闸门撤销整单 —— 方向反了。**正确顺序是「止损先按成本定，
        #   买价贴着止损买」**：技术锚在买价之上 / 缺失 / 过宽，都不构成否决，
        #   只是改用成本兜底（浮亏 ≤ STOP_MAX_PCT）；买区下沿随之抬到止损之上。
        #   ⚑ 这条同时修掉了「向上突破档被误杀」：突破档买价本就在现价之上，
        #     其止损高于现价是**正常形态**，用 last_c 判「买入即止损」必误伤。
        _notes = []
        _fill = buy_lo if buy_lo is not None else level
        # 结构止损落在突破位/回踩线 level 上，是「收盘破这条线」的定义，不是锚缺失。
        # 用 >= 会把这条线改写成 level×(1−5%)，止损被放宽，短线 R 的分母被撑死。
        # 只有缺失，或严格高于买价，才没有技术结构位，才允许成本兜底。
        # 已有技术位但宽于 5%：收紧到成本上限（收紧合法），不许反过来放宽。
        if struct is None or struct > level:
            struct, struct_name, _ = cost_capped_stop(level, None, "结构锚")
            _notes.append(
                f"技术锚不可用（缺失或在买价 {round(level, 2)} 之上）⇒ 按成本口径兜底："
                f"浮亏上限 {STOP_MAX_PCT:.0%} ⇒ 结构止损 {struct}"
            )
        else:
            struct, struct_name, _c = cost_capped_stop(level, struct, struct_name or "结构锚")
            if _c:
                _notes.append(f"结构锚宽于 {STOP_MAX_PCT:.0%} ⇒ 按成本上限收紧到 {struct}")
        # 硬止损：买价下方有技术锚就留着（可以紧于结构位，收紧合法）。
        # 没有才按浮亏上限给盘中腿。不许把这条腿再拉宽到结构位或成本兜底上，
        # 否则跳空后的缺口下沿会被旧突破位吞掉。
        if hard is None or (_fill is not None and hard >= _fill):
            hard, hard_name, _hc = cost_capped_stop(level, None, "硬止损锚")
            if _hc:
                _notes.append(
                    f"买价下方无技术硬锚 ⇒ 盘中腿按浮亏上限 {STOP_MAX_PCT:.0%} "
                    f"记 {hard}（仓位口径，不覆盖结构止损）"
                )
        else:
            hard, hard_name, _c = cost_capped_stop(level, hard, hard_name or "硬止损锚")
            if _c:
                _notes.append(f"硬止损锚宽于 {STOP_MAX_PCT:.0%} ⇒ 按成本上限收紧到 {hard}")
        if (hard is not None and struct is not None and hard > struct
                and (_fill is None or hard >= _fill)):
            hard, hard_name = struct, struct_name
        # 贴线买：只在买区下沿已经落到硬止损上或之下时，才把下沿抬到止损之上。
        # 买区下沿本来就等于突破位/回踩线时不抬 —— 那是买区定义，不是「买在止损上」。
        # 抬整段 0.5×ATR 会把飞科这种「线下沿 = 平台」的买区上半段剪掉。
        _lo = z.get("primary_lo")
        if hard is not None and _lo is not None and _lo <= hard:
            _hug = round(hard + STOP_HUG_ATR * atr_v, 2)
            z["primary_lo"] = _hug
            if z.get("primary_hi") is not None and z["primary_hi"] <= _hug:
                z["primary_hi"] = round(_hug + 0.5 * atr_v, 2)
            # ⚑ 2026-10-10 置 buy_lo_adjusted：贴线抬升也是「买区被改过」，
            #   必须留痕。原先只写进 _notes（进 hard_note），room_and_cap 的回写判据
            #   看的是 buy_lo_adjusted / stop_warning ⇒ 两者都没有时回写会被跳过，
            #   601233 那个「止损落在买区之内」的缺陷就会复发。
            z["buy_lo_adjusted"] = True
            _notes.append(f"买区下沿贴线抬到 {_hug}（止损 {hard} + {STOP_HUG_ATR}×ATR）")
        if _notes:
            note = ((note + "；") if note else "") + "；".join(_notes)
        if warn:
            z["stop_warning"] = warn
            # last_c 用外层 stop_plan 的那个（此处不可再赋值，否则会把上面两个
            # 提前返回分支里的 last_c 变成未绑定的局部变量）
            new_lo = round(hard + 0.05 * atr_v, 2)
            hi = z.get("primary_hi")
            if hi is None or hi <= new_lo:
                hi = round(new_lo + 0.5 * atr_v, 2)
            z["primary_lo"], z["primary_hi"] = new_lo, hi
            z["buy_lo_adjusted"] = True
            z["in_zone"] = bool(new_lo <= last_c <= hi)
        lo_now = z.get("primary_lo")
        room = (lo_now - hard) if lo_now is not None else None
        # ⚠⚠ 2026-10-10 第三档「买入即止损」闸门（真实漏放修复，见 attach_stops_targets
        #   同名注释的长版）：非突破类模式下，止损 ≥ 现价 = 一买就死 —— 在本层就
        #   落warning 并把 hard 置 None，不靠调用方的总闸门兜。
        #   判据只对**非突破类**生效：突破档买价本就在现价之上，止损高于现价是
        #   正常形态（等的就是突破），用现价判会误杀全部突破档（9-29 已确认的坑）。
        #   回踩/低吸类的锚就是待回踩的那条线，止损高于现价 ⇒ 还没等到回踩就已破位。
        _above_px = last_c is not None and mode not in BREAKOUT_MODES and (
            (struct is not None and struct >= last_c)
            or (hard is not None and hard >= last_c)
        )
        warn_txt = ""
        if _above_px:
            _bad = [f"{nm} {round(v, 2)}"
                    for nm, v in (("结构止损", struct), ("硬止损", hard))
                    if v is not None and v >= last_c]
            warn_txt = (
                f"买入即止损：{'、'.join(_bad)} 未落在现价 {round(last_c, 2)} 之下 —— "
                f"回踩/低吸类的锚就是待回踩的那条线，止损高于现价即买入即止损（{mode}）"
            )
            warn = ((warn + "；") if warn else "") + warn_txt
            struct = hard = None
        out = {
            "struct_anchor": struct_name,
            "struct": round(struct, 2) if struct is not None else None,
            "hard_anchor": hard_name,
            "hard": round(hard, 2) if hard is not None else None,
            "trigger": HARD_STOP_TRIGGER,
            "struct_exec": STRUCT_EXEC,
            "hard_exec": HARD_EXEC,
            "hard_dist_atr": round(room / atr_v, 2) if room is not None else None,
            "hard_noise": bool(room is not None and room < NOISE_ROOM_ATR * atr_v
                               and mode in BREAKOUT_MODES),
        }
        if _above_px:
            out["stop_above_price"] = True
        if note:
            out["hard_note"] = note
        if z.get("stop_warning"):
            out["warning"] = z["stop_warning"]
        if _above_px:
            # 第三档的告警必须出现在 sp["warning"] 里（调用方与测试都看这个字段）。
            out["warning"] = ((out.get("warning") + "；") if out.get("warning")
                              else "") + warn_txt
            z["stop_warning"] = out["warning"]
        return out

    if mode == "line_pullback":
        # 结构锚 = 回踩锚本身（2026-09-18 SNDK 修正）。
        #
        # 旧代码在 anchor=hl_trendline 时把结构止损换成 MA5，出发点是「均线比外推的
        # 趋势线更实」。但 MA5 是**滞后**的：价格急跌时 MA5 还停在高处 —— SNDK 从
        # 9/9 的 1764 一路跌到 9/16 的 1519，MA5 依次是 1676 / 1634 / 1586，全都
        # **高过当日收盘**。拿它当「收盘破」的结构止损，等于买入那一刻就已触发
        # （买入即止损）；随后 stop_plan 还会把买区抬到硬止损之上，输出一个整个
        # 位于现价上方的买区（9/16：收 1519.97，买区 1580.16~1604.72）。
        # 回踩单的定义就是「回踩到这条线买、收盘破这条线走」，止损锚必须是这条线
        # 本身。MA5 只在该线已不可用（价格跌到线下）时作备选，且同样须过铁律零。
        _an = z.get("anchor")
        _label = ANCHOR_LABEL.get(_an, _an) if _an else "回踩线"
        struct_px, struct_name = level, f"{_label}(收盘破)"
        if not _usable(struct_px):
            _ma5 = z.get("ma5")
            if _usable(_ma5):
                struct_px, struct_name = _ma5, "MA5(收盘破)"
        # 硬止损：主锚 MA5。只有在 MA5 不可用（高过现价 = 买入即止损）或缺失时，
        # 才退到「阳线下沿」—— 不为了"更宽"而平白换锚：MA5 能用时回踩类的紧止损
        # 本来就是设计好的毛刺滤网（见 test_pullback_tight_stop_is_not_noise_flagged）。
        # MA5 不可用时仍把它一并传入，好让铁律零把剔除原因留在 hard_note 里。
        _cands = []
        _ma5 = z.get("ma5")
        if _ma5 is not None and _usable(_ma5):
            _cands.append(("MA5", _ma5))
        else:
            if _ma5 is not None:
                _cands.append(("MA5", _ma5))
            _cands.append(("阳线下沿", y["l"]))
        name, px, hard, warn, note = _resolve(_cands)
        return _finish(struct_name, struct_px, name or "MA5", hard, warn, note)

    if mode == "impulse_pause":
        floor = level
        if z.get("yi_zi"):
            name, px, hard, warn, note = _resolve([("缺口下沿", floor)])
            return _finish("缺口下沿/前收(收盘破)", floor, name or "缺口下沿", hard, warn, note)
        name, px, hard, warn, note = _resolve([("阳线下沿", floor)])
        return _finish("大阳低点(收盘破)", floor, name or "阳线下沿", hard, warn, note)

    if mode == "ma_reclaim_break":
        # T0（2026-09-20 补分支）：z 由 _apply_t0 构造 —— level 是**上方**的「过昨高」
        # 触发价，不是可当突破位/支撑位的水平位。走下面的通用分支会把 struct 设成
        # level（高于现价）→ 被铁律零剔除 → hard=None；调用方（probe_intraday.
        # room_and_cap）再兜底 level−0.10×ATR，就得到一个**高于现价**的「止损」
        # （301335 实测 25.72 > 现价 25.43，预案单因此打出「风险为负 / 不做」）。
        # T0 的结构止损与硬止损是同一个价（= 买区下沿 itself），锚名/数值已在
        # buy_zone 里算好，此处原样透传，不顺带做任何买区上抬。
        _hs = z.get("hard_stop")
        if _hs is None:
            _hs = z.get("hard")
        if _hs is None:
            _hs = z.get("struct_stop")
        if _hs is None:
            return None
        _an = z.get("hard_anchor") or z.get("struct_anchor") or "实体中点"
        return {
            "struct_anchor": z.get("struct_anchor") or f"{_an}@{round(_hs, 2)}（收盘破）",
            "struct": round(_hs, 2),
            "hard_anchor": _an,
            "hard": round(_hs, 2),
            "trigger": HARD_STOP_TRIGGER,
            "struct_exec": STRUCT_EXEC,
            "hard_exec": HARD_EXEC,
            "hard_dist_atr": z.get("hard_dist_atr"),
            # ★ 2026-09-23：原来是硬编码 False。T0 的硬止损在新增第 6 条锚后会收窄
            #   （东微 1.18 → 0.58×ATR），贴进噪声带必须报警，故真算。
            "hard_noise": bool((z.get("hard_dist_atr") or 9) < NOISE_ROOM_ATR),
            "stop_basis": z.get("stop_basis"),
            "t0": True,
        }

    if mode == "ma_bull_align":
        # T1 短均线多头排列（2026-10-13 老罗定）：买区由 ma_bull_align 构造，
        # level=现价（盘中排列成立即买，不要求过突破高点），止损锚=长均托底（MA20/MA60），
        # 已在 buy_zone 算好，此处原样透传，不顺带做任何买区上抬。
        # ★ 主卖点（动态）= 三短均线多头排列一打乱（MA5<MA7 或 MA7<MA10）即卖出，
        #   该规则在买区 exit_rule 字段与各层提示中表达，硬止损仅作兜底（ catastrophic floor）。
        _hs = z.get("hard_stop")
        if _hs is None:
            _hs = z.get("struct_stop")
        if _hs is None:
            _hs = z.get("hard")
        if _hs is None:
            return None
        _an = z.get("hard_anchor") or z.get("struct_anchor") or "长均托底"
        return {
            "struct_anchor": z.get("struct_anchor") or f"{_an}@{round(_hs, 2)}（收盘破）",
            "struct": round(_hs, 2),
            "hard_anchor": _an,
            "hard": round(_hs, 2),
            "trigger": HARD_STOP_TRIGGER,
            "struct_exec": STRUCT_EXEC,
            "hard_exec": HARD_EXEC,
            "hard_dist_atr": z.get("hard_dist_atr"),
            "hard_noise": bool((z.get("hard_dist_atr") or 9) < NOISE_ROOM_ATR),
            "stop_basis": z.get("stop_basis"),
            "t0": False,
        }

    # 平台 / W底 / 旗形 / 下降趋势线突破。
    # 结构止损仍是突破位（收盘跌破才算突破失败）。
    # 硬止损不拿突破位本身：回踩突破位是常态，挂在位上会被扫掉。
    # 候选：大阳下沿、下沿距突破位超过 1×ATR 时的大阳中点、MA5、MA10、上升趋势线。
    # 只留突破位下方的，再取其中最窄（最高）的一条。
    struct = round(level, 2)
    struct_name = f"{ANCHOR_LABEL.get(z.get('anchor'), z.get('anchor') or '突破位')}@{struct}(收盘破)"
    if last_c is not None and level is not None and last_c > level:
        cands = _broken_hard_cands(bars, y, level, atr_v, long_yang, z)
    elif long_yang:
        cands = [("大阳中点", (y["h"] + y["l"]) / 2.0), ("阳线下沿", y["l"])]
    else:
        cands = [("阳线下沿", y["l"])]
    name, px, hard, warn, note = _resolve(cands)
    return _finish(struct_name, struct, name or cands[0][0], hard, warn, note)


# 距入场 ≤0.5×ATR 的压力位是要穿过的门，不是盈亏比的天花板。
# 与 breakout_edge 的临近带同一宽度：一捅就到的位置，默认后面还有一段。
POKE_ATR = 0.5
# 创新高且上方无墙：空间已打开。6×ATR 是计算口径，不是预测能涨到这里。
# 若仍用 2×ATR，止损稍宽时现价 R 会掉到 1.5 以下，又变成等回踩。
OPEN_ATR = 6.0
# 突破买法选目标的最低赔率（2026-09-29 老罗：做盈亏比最高的事，风险用仓位控制，
# 而不是算出一个根本买不上的安全牌）。目标要能给出这个 R，否则那道阻力
# 只算「要穿过的门」、不算目标。与追价上限的赔率闸同一档 1.5。
from rr_core import MIN_RR as RR_GATE  # noqa: E402  单一真源（全修①）
# 买区内追价授权的前收盘容差（与 open_playbook.GAP_UP_MAX 同值，2026-11-05 A 方案）：
# 买区上沿的 R 不足时，次日开盘落在「挂单价 ~ 前收×1.02」这段即按半仓授权执行，
# 不再一律「0 股等回踩」。上限不超过买区上沿（那是结构闸，不放宽）。
ZONE_CHASE_GAP = 0.02

# ── 单日大涨后的空间衰减（2026-10-10，老罗「涨停了但报R 很高是虚假」实证）──
# 问题：`targets` 的 `upside_open` 分支只看「entry ≥ 窗口前高」就判空间打开，
#   目标直接给 `entry + OPEN_ATR×ATR`（6×ATR）。但涨停/大阳当天，**一根板已把
#   空间吃掉大半甚至全部** —— 此时再给 6×ATR 等于凭空假设「后面还有一大段」，
#   报出的rr_target1 是虚高的（实测构造形态：R 报到 9.64，实际空间已被涨停吃掉）。
#   根因是「创新高」被当成了「空间打开」，这两件事在高��停日被混为一谈。
# 口径：单日涨幅越大（越接近涨停），可给的空间按比例衰减；真涨停 = 空间归零。
LU_MAIN = 0.098      # 主板 60/00 涨停幅度（10%）
LU_GEM = 0.198       # 创业板 30 / 科创板 688 涨停幅度（20%）
LU_BJ = 0.298        # 北交所 8xx/92x 涨停幅度（30%），容涨停价四舍五入


def limit_up_frac(code):
    """封板比较用的涨幅（略低于名义板幅，容 0.01 取整）。

    名义板幅走 ash_market：北交所 30% / 双创 20% / 主板 10% / ST 5%。
    """
    ratio = ash_market.board_limit_ratio(code)
    if ratio >= 0.30 - 1e-9:
        return LU_BJ
    if ratio >= 0.20 - 1e-9:
        return LU_GEM
    if ratio <= 0.05 + 1e-9:
        return 0.048
    return LU_MAIN


def board_gap_cap_pct(code):
    """T0 头上空间上限（百分点）。主板 10 / 双创 20 / 北交所 30。"""
    return ash_market.board_limit_ratio(code) * 100.0
# ── 测幅 / 海阔天空辅助（2026-10-10，老罗「涨停/创新高报高盈亏比是虚假」终极口径）──
# 依据：Edwards & Magee《股市趋势技术分析》"MEASURING FORMULAE" 章 + Bulkowski
#      《图表形态百科全书》统计 + O'Neil《笑傲股市》。
#  · 有明确平台宽度 / 明确形态 ⇒ 按对应测幅法算（矩形高度 / 旗杆高度 / 双底深度）；
#  · 创历史新高（或阶段新高）且上方无历史阻力、无可量度形态 ⇒ 如实写「海阔天空」，
#    不预设目标价（O'Neil：买新高、让利润奔跑），绝不给凭空延伸的 6×ATR；
#  · 真涨停封死 ⇒ 标记「封死」，当日不可追（与海阔天空区分）。


def _last_chg_pct(bars):
    """末根相对昨收涨跌幅（%），无数据返 None。"""
    if not bars or len(bars) < 2:
        return None
    pc, c = bars[-2].get("c"), bars[-1].get("c")
    if not pc or pc <= 0 or c is None:
        return None
    return round((c - pc) / pc * 100, 2)


def _sealed_limit_up(bars, atr_v, ticker=""):
    """真涨停封死：收盘=最高=涨停价（主板 10% / 双创 20% / 北交所 30%）。

    封死当天一根板把空间吃完、且当日不可追 ⇒ 如实标记「封死」，与「海阔天空」
    （创新高但上方无阻力、让利润奔跑）是两回事。仅用于把「封死」从「海阔天空」里
    区分出来，不参与任何盈亏比计算。

    ⚠ 仅对 A 股生效：美股无涨跌停制度，"封死"概念不存在。美股强势日收在最高是常态
    （MDB/RVMD 等高 beta 票常见），若不作市场闸门会被误判成「⛔ 涨停封死不可追」——
    那是错误的。美股无涨停 ⇒ 一律返回 False，让其自然落到「海阔天空（创新高无阻力）」
    或「真墙」分支（见 targets()）。ticker 缺失时同样返回 False（宁可不判，不可误判）。
    """
    if not bars or len(bars) < 2 or not atr_v or atr_v <= 0:
        return False
    code = str(ticker or "").split(".")[0].strip()
    if not is_ash(code):          # 非 6 位 A 股代码（美股字母代码等）→ 无涨跌停，不判封死
        return False
    last, prev = bars[-1], bars[-2]
    c, h, o = last.get("c"), last.get("h"), last.get("o")
    pc = prev.get("c")
    if None in (c, h, o, pc) or pc <= 0 or c <= 0:
        return False
    lim = limit_up_frac(code)
    up_limit = round(pc * (1 + lim), 2)
    # 主判据：收在涨停价且收=最高（一字/缩量封板，浮筹封死）。
    if abs(c - up_limit) <= max(0.02, up_limit * 0.005) and abs(h - c) <= 1e-6:
        return True
    # 退一步：收盘封在当日最高、实体极厚（无上影）也视为封死。
    body = abs(c - o)
    if body > 0 and abs(h - c) <= max(1e-6, body * 0.02):
        return True
    return False


def measured_target(bars, mode, ev, entry, atr_v):
    """经典测幅法（E&M "MEASURING FORMULAE" + Bulkowski 统计）：有明确可量度形态时，
    用形态自身高度从突破点投射目标，把形态转成盈亏比。

    返回 {kind, target1, measure, breakout} 或 None（无可量度结构）：
      · platform_break → 矩形/平台测幅：target = 平台上沿 + (上沿−下沿)
      · flag_tl_break  → 旗形测幅：target = 突破点 + 旗杆高度（腿进=腿出）
      · w_bottom_break → 双底测幅：target = 颈线 + (颈线−底)
    其它模式（downtrend_tl_break 等反转类）无干净测幅 ⇒ None，交由 targets()
    走「真墙 / 海阔天空」口径。无 ev 或结构不全 ⇒ None（测试/缺数据时回落旧逻辑）。
    """
    if not bars or not atr_v or atr_v <= 0 or entry is None or not ev:
        return None
    n = len(bars)
    if mode == "platform_break":
        plat = (ev.get("platform") or {})
        top = plat.get("price")
        if top is None:
            return None
        # 平台下沿 = 突破前窗口内、低于上沿的摆动低点簇的支撑线（取最高低点=地板）。
        _, Ls = pivots(bars)
        win = [p for i, p in Ls if n - 60 <= i <= n - 3 and p < top - 0.3 * atr_v]
        if not win:
            return None
        bottom = max(win)                 # 区间下沿支撑线
        height = top - bottom
        if height < 0.5 * atr_v:          # 太薄的平台，测幅失真 ⇒ 不强行给
            return None
        return {"kind": "platform", "target1": round(top + height, 2),
                "measure": round(height, 2), "breakout": round(top, 2)}
    if mode == "flag_tl_break":
        fl = (ev.get("bull_flag") or {})
        pole_lo, pole_hi = fl.get("pole_lo"), fl.get("pole_hi")
        if pole_lo is None or pole_hi is None or pole_hi <= pole_lo:
            return None
        pole_h = pole_hi - pole_lo
        if pole_h < atr_v:
            return None
        brk = fl.get("tl_now")
        if not isinstance(brk, (int, float)):
            brk = entry
        return {"kind": "flag", "target1": round(brk + pole_h, 2),
                "measure": round(pole_h, 2), "breakout": round(brk, 2)}
    if mode == "w_bottom_break":
        wb = (ev.get("w_bottom") or {})
        neck = wb.get("neckline")
        l1 = (wb.get("l1") or {}).get("price")
        l2 = (wb.get("l2") or {}).get("price")
        if neck is None or l1 is None or l2 is None:
            return None
        bottom = min(l1, l2)
        height = neck - bottom
        if height < 0.5 * atr_v:
            return None
        return {"kind": "w_bottom", "target1": round(neck + height, 2),
                "measure": round(height, 2), "breakout": round(neck, 2)}
    return None


def targets(bars, mode, z, atr_v, entry, Hs, ev=None):
    """目标1 = 经典测幅（有形态时）/ 下一档真阻力（无形态但有墙）；
    创新高且上方无墙、无可量度形态 ⇒ 海阔天空（如实，不造假盈亏比）。

    ⚠ 2026-10-10 老罗「涨停/创新高报高盈亏比是虚假」终极口径（以经典技术分析为据）：
      · 有明确平台宽度 / 明确形态 ⇒ 按对应测幅法算（矩形高度 / 旗杆高度 / 双底深度）；
      · 创历史新高（或阶段新高）且上方无历史阻力、无可量度形态 ⇒ 如实写「海阔天空」，
        不预设目标价（O'Neil 口径：买新高、让利润奔跑），**绝不**给凭空延伸的 6×ATR；
      · 真涨停封死 ⇒ 标记「封死」，当日不可追（与海阔天空区分）。
    旧的 `upside_open`（创新高就给 6×ATR）已被废除——它把「创新高」与「后面还有
    一大段」混为一谈，正是虚假高盈亏比的病根。
    """
    if entry is None or not atr_v:
        return None
    z = z or {}
    door = entry + POKE_ATR * atr_v
    gate = z.get("through_gate")
    if gate is not None:
        door = max(door, gate + 0.15 * atr_v)
    resist = sorted({h for i, h in Hs if h > door})
    beyond = resist[0] if resist else None
    hard = z.get("hard_stop") or z.get("hard")
    if isinstance(hard, dict):
        hard = hard.get("hard")
    risk = (entry - hard) if hard is not None else None

    # ── 1) 经典测幅：有明确平台/形态 ⇒ 按对应方法算（文献依据）──
    mt = measured_target(bars, mode, ev, entry, atr_v)
    if mt is not None:
        tm = mt["target1"]
        # 若突破点与测幅目标之间横着更近的真墙，那面墙才是现实第一目标。
        nearer = min(resist) if resist else None
        t1 = nearer if (nearer is not None and nearer < tm) else tm
        above = [h for h in resist if h > t1 + 0.2 * atr_v]
        t2 = above[0] if above else round(t1 + 2.0 * atr_v, 2)
        rr = round((t1 - entry) / risk, 2) if risk and risk > 0 else None
        # 测幅不够 1.5R 也保留这面近墙。擦掉它会在后面被当成没有目标，再编一个更远的墙。
        # 赔率不够由 R 闸拒绝，不用换目标来凑。
        return {
            "target1": round(t1, 2) if t1 is not None else None,
            "target2": round(t2, 2) if t2 is not None else None,
            "rr_target1": rr if t1 is not None else None,
            "measured_kind": mt["kind"], "measure": mt["measure"],
            "breakout": mt["breakout"],
            "upside_open": False, "space_open": False,
            "sea_sky": False, "no_room_above": False,
            "last_chg_pct": _last_chg_pct(bars),
        }

    # ── 2) 无测幅结构：用下一档真阻力；无真墙则判封死 / 海阔天空 ──
    if beyond is not None:
        if mode in BREAKOUT_MODES:
            # 突破档只给「能给到 R>=RR_GATE 的墙」，不是「最近的墙」。
            need = entry + RR_GATE * risk if (risk and risk > 0) else None
            t1 = next((h for h in resist if need is None or h >= need), beyond)
        else:
            t1 = beyond
            if gate is not None and t1 <= gate:
                t1 = round(gate + 2.0 * atr_v, 2)
        hi_all = max(b["h"] for b in bars)
        t2 = hi_all if hi_all > t1 + 0.2 * atr_v else round(t1 + 2.0 * atr_v, 2)
        if abs(t2 - t1) < 0.15 * atr_v:
            t2 = round(t1 + 2.0 * atr_v, 2)
        rr = round((t1 - entry) / risk, 2) if risk and risk > 0 else None
        return {
            "target1": round(t1, 2), "target2": round(t2, 2), "rr_target1": rr,
            "measured_kind": None, "measure": None, "breakout": None,
            "upside_open": False, "space_open": False,
            "sea_sky": False, "no_room_above": False,
            "last_chg_pct": _last_chg_pct(bars),
        }

    # ── 3) 无测幅、无真墙：判封死 / 海阔天空 ──
    ticker = (ev or {}).get("ticker", "")
    if _sealed_limit_up(bars, atr_v, ticker):
        # 真涨停封死：当日不可追、空间归零（诚实状态，非虚假高盈亏比）。
        return {
            "target1": None, "target2": None, "rr_target1": None,
            "measured_kind": None, "measure": None, "breakout": None,
            "upside_open": False, "space_open": False,
            "sea_sky": False, "no_room_above": True,
            "last_chg_pct": _last_chg_pct(bars),
        }
    prior_high = max((b["h"] for b in bars[:-1]), default=float("inf"))
    if entry >= prior_high:
        # 创（阶段/历史）新高、上方无历史阻力、无可量度形态 ⇒ 海阔天空。
        # 经典测量公式不适用（E&M 仅对矩形/三角/头肩/旗形成立）；O'Neil：买新高、
        # 让利润奔跑、不预设目标价。如实标注，不造假盈亏比，也不因此降优先级。
        return {
            "target1": None, "target2": None, "rr_target1": None,
            "measured_kind": "sea_sky", "measure": None, "breakout": None,
            "upside_open": False, "space_open": False,
            "sea_sky": True, "no_room_above": False,
            "last_chg_pct": _last_chg_pct(bars),
        }
    # 非新高、无墙（极少见）：保守延伸，避免 None 被下游误读成「数据缺失」。
    extend = round(entry + 2.0 * atr_v, 2)
    t2 = round(extend + 2.0 * atr_v, 2)
    rr = round((extend - entry) / risk, 2) if risk and risk > 0 else None
    return {
        "target1": extend, "target2": t2, "rr_target1": rr,
        "measured_kind": None, "measure": None, "breakout": None,
        "upside_open": False, "space_open": False,
        "sea_sky": False, "no_room_above": False,
        "last_chg_pct": _last_chg_pct(bars),
    }


def rr_target1_with_entry(tg, entry, hard):
    """★ 深度 review P1 修（2026-11-05）：回踩/低吸类用实际挂单价 entry 当 RR 分母，
    重算 rr_target1（避免计划 RR 与挂单 R 两套分母；lo<现价时两套 R 不一致）。

    突破类（买价≈现价）不调用本函数，维持 targets() 用 last_c 的分母。
    返回是否发生了重算（测试用）。只在 entry>hard（分母为正）时改 rr_target1。
    """
    if not isinstance(tg, dict) or tg.get("target1") is None:
        return False
    if entry is not None and hard is not None and entry > hard:
        tg["rr_target1"] = round((tg["target1"] - entry) / (entry - hard), 2)
        tg["rr_entry"] = round(entry, 2)
        return True
    return False


def make_chase(limit, stop, src, note, issued, size_ratio=0.5):
    """★ 深度 review P1 修（2026-11-05）：两处 next_day_chase 生成端共用同一信封，保证
    「limit / stop / size_ratio / valid_for / issued / src / note」字段同源、格式一致
    （之前两处各自写一份 dict，易漂移，且 issued 时效闸常被忘写）。anchors 的具体算法
    仍各保留上下文（见两处调用点）。
    """
    return {
        "limit": limit, "size_ratio": size_ratio, "stop": stop,
        "valid_for": "仅次日", "issued": issued, "src": src, "note": note,
    }


def attach_stops_targets(plan, bars, atr_v, Hs, ev=None):
    """给 plan / buy_zone 挂上两档止损与目标。"""
    z = plan.get("buy_zone") or {}
    mode = plan.get("mode") or "wait"
    last_c = bars[-1]["c"] if bars else None
    # ★ 2026-09-29 规则 21：mode=wait 时也要给 buy_zone 挂止损。
    #   旧写法对 wait 一律不算 ⇒ 「向下档」只有价、没有止损，双向档位缺一半
    #   （麒麟 688152 基准 9/24：向下档 35.65 无止损；而 9/28 实盘高开 36.74 后
    #    回落至 35.21，那一档本可成交，却因缺止损无从评估风险 ⇒ 只能去追
    #    37.83 的 buy-stop，凭空多付 7%）。
    #   ⚠ 只补信息，**不改 mode/recommend 语义**：wait 仍是不推荐，
    #     此止损仅供「备用低吸档」评估风险用。
    sp = stop_plan(bars, mode, z, atr_v) if z.get("level") is not None else None
    if sp and mode == "wait":
        plan["stop_wait_note"] = (
            "mode=wait（未推荐）：本止损仅供「备用低吸档」评估风险，"
            "不构成买入建议；是否挂单仍按 wait 口径自行判断。"
        )
    if sp:
        z["struct_stop"] = sp["struct"]
        z["struct_anchor"] = sp["struct_anchor"]
        z["hard_stop"] = sp["hard"]
        z["hard_anchor"] = sp["hard_anchor"]
        z["hard_trigger"] = sp["trigger"]
        z["invalidation"] = sp["struct"]  # 兼容：结构止损
        z["hard"] = sp["hard"]
        # 执行口径与噪声带标记（2026-09-18）：让「哪条腿不需要盯盘」随买区一路带出去，
        # 否则 CLI/报表只有一个价，用户会以为硬止损随时生效。
        z["struct_exec"] = sp["struct_exec"]
        z["hard_exec"] = sp["hard_exec"]
        z["hard_dist_atr"] = sp["hard_dist_atr"]
        z["hard_noise"] = sp["hard_noise"]
        if sp.get("hard_note"):
            z["hard_note"] = sp["hard_note"]
            plan["hard_note"] = sp["hard_note"]
        if sp.get("warning"):
            z["stop_warning"] = sp["warning"]
            plan["stop_warning"] = sp["warning"]
        # ⚠ 2026-10-10：stop_plan 的第三档已把「止损 ≥ 现价」的锚置空（struct/hard=None），
        #   但**本函数的第一档判据只看 `v >=买价`，v 为 None 时全部跳过** ⇒ recommend
        #   不会被撤销。实测：line_pullback + 锚高于现价 ⇒ recommend 仍为 True。
        #   判据：stop_plan 已给出 stop_above_price 标记（它才是唯一同时看过现价的层），
        #   这里消费该标记，不重复推导，避免两处口径再漂。
        if plan.get("recommend") and sp.get("stop_above_price"):
            plan["recommend"] = False
            plan["stop_above_price"] = True
            plan["verdict"] = "买入即止损·锚高于现价·不接"
            _prev = plan.get("note") or ""
            plan["note"] = (_prev + "；" if _prev else "") + (
                f"止损未落在现价 {round(last_c, 2)} 之下（{mode}）—— "
                f"买入即止损，本单撤销"
            )
        # 总闸门（2026-09-29 重写）：止损严格高于买价 level 才是内部不一致。
        # ⚑ 旧判据用 last_c（现价）：向上突破档的买价本就在现价之上，其止损高于现价
        #   是**正常形态**，用现价判「买入即止损」会误杀全部突破档 —— 这正是
        #   「10 次有 9 次向上不能买」的一部分来源。改用买价 level 判；
        #   触发 = 成本兜底失效的内部不一致，如实撤销并留痕。
        # ⚑ 止损 == level 不是失效：突破位/回踩线本身就是「收盘破这条线」。
        #   用 >= 会把这条结构位整单撤销。买在线上的那一档由赔率表丢掉
        #   （止损不得 ≥ 买价），买在线上方的档风险是正的。
        #
        # ⚠⚠ 2026-10-10 补第三档（真实漏放，非测试过时）：换判据后留下一个真空 ——
        #   止损落在「高于现价、低于买价」这一区间时两个判据都不管。
        #   实测（tests/report/test_review_fixes.py::test_stop_above_price_cancels_recommend
        #   的case）：现价 100.8 / struct 103.0 / hard 102.9（**高于现价 2.2%**）/
        #   买价 level 104.0 ⇒ 闸门判 `103.0 >= 104.0` 为假放行，而 recommend 仍为
        #   True、stop_above_price=None、连warning 都不落 ⇒「买入即止损」悄悄通过。
        #   这正是该测试（SNDK 2026-09-16 实证）要拦的形态。
        #   修法**不回退**到判现价（会误杀突破档），而是按 mode 分口径补第三档：
        #     · 回踩/低吸类（买价 ≈ 现价）：止损 ≥ 现价 = 一买就死 ⇒ 撤销 recommend。
        #       依据：回踩单的定义就是「回踩到这条线买、收盘破这条线走」，锚就是那条线；
        #       止损高于现价意味着还没等到回踩就已经破位。
        #     · 突破类（买价 > 现价，stop_plan 走的是突破位下方锚）：止损高于现价是
        #       正常形态（等的就是突破），放行但必须落 stop_warning 留痕，不可静默。
        _lvl = z.get("level")
        # 买价用买区下沿。跳空后下沿高于突破位，硬止损可以落在两者之间
        # （缺口下沿），不能拿突破位 level 把这条腿判成「高于买价」。
        _fill = z.get("primary_lo")
        if not isinstance(_fill, (int, float)) or (
                _lvl is not None and _fill < _lvl):
            _fill = _lvl
        if plan.get("recommend") and _fill is not None:
            bad = [
                f"{nm} {round(v, 2)}"
                for nm, v in (("结构止损", sp.get("struct")), ("硬止损", sp.get("hard")))
                if v is not None and v > _fill
            ]
            if bad:
                plan["recommend"] = False
                plan["stop_above_price"] = True
                plan["verdict"] = "止损未落在买价之下·成本兜底失效·不接"
                _prev = plan.get("note") or ""
                plan["note"] = (_prev + "；" if _prev else "") + (
                    f"{'、'.join(bad)} 未落在买价 {round(_fill, 2)} 之下 —— "
                    f"成本兜底失效（内部不一致），本单撤销"
                )
            elif last_c is not None and mode not in BREAKOUT_MODES:
                # 第三档：非突破类 + 止损 ≥ 现价 = 买入即止损（锚没跟上涨跌/急跌形态）
                above_px = [
                    f"{nm} {round(v, 2)}"
                    for nm, v in (("结构止损", sp.get("struct")), ("硬止损", sp.get("hard")))
                    if v is not None and v >= last_c
                ]
                if above_px:
                    plan["recommend"] = False
                    plan["stop_above_price"] = True
                    plan["verdict"] = "买入即止损·锚高于现价·不接"
                    _prev = plan.get("note") or ""
                    plan["note"] = (_prev + "；" if _prev else "") + (
                        f"{'、'.join(above_px)} 未落在现价 {round(last_c, 2)} 之下 —— "
                        f"回踩/低吸类的锚就是待回踩的那条线，止损高于现价即买入即止损"
                        f"（{mode}），本单撤销"
                    )
                    z["stop_warning"] = (
                        f"买入即止损：{'、'.join(above_px)} ≥ 现价 {round(last_c, 2)}"
                    )
                    plan["stop_warning"] = z["stop_warning"]
    tg = targets(bars, mode, z, atr_v, last_c, Hs or [], ev) if mode != "wait" else None
    # ★ 深度 review P1 修（2026-11-05）：回踩/低吸类用买区下沿 primary_lo 当 RR 分母
    #   （实际挂单价），不用 last_c；否则 lo<现价 ⇒ 计划 rr_target1 与挂单 R 两套分母。
    #   突破类买价≈现价，维持 last_c（rr_target1_with_entry 不被调用）。
    #   RR_GATE 闸已在 targets() 内统一过，此处只换分母，不动 t1/t2 价位与闸。
    if tg and mode not in BREAKOUT_MODES:
        _lo = z.get("primary_lo")
        _hard = z.get("hard_stop")
        if _hard is None:
            _hard = z.get("hard")
        if isinstance(_hard, dict):
            _hard = _hard.get("hard")
        rr_target1_with_entry(tg, _lo, _hard)
    if tg:
        z["target1"] = tg["target1"]
        z["target2"] = tg["target2"]
        z["rr_target1"] = tg["rr_target1"]
        z["measured_kind"] = tg.get("measured_kind")
        z["sea_sky"] = tg.get("sea_sky")
        z["last_chg_pct"] = tg.get("last_chg_pct")
        z["no_room_above"] = tg.get("no_room_above")
        # ── 真涨停封死：当日不可追、上方空间归零（诚实状态，非虚假高盈亏比）──
        if tg.get("no_room_above"):
            _nr = (
                f"⛔ 涨停封死（当日涨 {tg.get('last_chg_pct')}%）⇒ 当日不可追、"
                f"上方空间归零；已在涨停板上的仓位按移动止损管理，不在板上加仓"
            )
            z["stop_warning"] = ((z.get("stop_warning") + "；") if z.get("stop_warning")
                                  else "") + _nr
            plan["stop_warning"] = z["stop_warning"]
            plan["no_room_above"] = True
            _prev_nr = plan.get("note") or ""
            plan["note"] = f"{_prev_nr}；{_nr}" if _prev_nr else _nr
            plan["verdict"] = ((plan.get("verdict") or "") + "·涨停封死不可追") \
                if plan.get("verdict") else "涨停封死不可追"
        # ── 🌊 海阔天空：创新高、上方无历史阻力、无可量度形态 ⇒ 不造假盈亏比，
        #    也不因此降优先级（O'Neil：买新高、让利润奔跑）。如实标注即可。──
        elif tg.get("sea_sky"):
            plan["sea_sky"] = True
            _ss = ("🌊 海阔天空：创新高、上方无历史阻力、无可量度形态 ⇒ 不预设目标价"
                   "（经典测幅公式不适用，O'Neil 口径：买新高、让利润奔跑）；"
                   "用移动止损（MA5 / 大阳中点）替代固定目标，让利润奔跑")
            prev = plan.get("note") or ""
            plan["note"] = f"{prev}；{_ss}" if prev else _ss
        # ── 经典测幅命中：标注用了哪种测幅法，便于报告/复盘核对 ──
        elif tg.get("measured_kind"):
            _mk = {"platform": "平台/矩形测幅", "flag": "旗形测幅（旗杆高度）",
                   "w_bottom": "双底测幅（颈线+深度）"}.get(
                tg["measured_kind"], tg["measured_kind"])
            _mz = (f"📐 经典测幅命中（{_mk}）：量度升幅 {tg.get('measure')}，"
                   f"突破点 {tg.get('breakout')} ⇒ 目标1 {tg.get('target1')}"
                   f"（盈亏比 rr_target1={tg.get('rr_target1')}）")
            prev = plan.get("note") or ""
            plan["note"] = f"{prev}；{_mz}" if prev else _mz
        if tg.get("rr_target1") is not None and tg["rr_target1"] < 1.0:
            # 突破类单：头顶最近的枢轴高会天然压低静态赔率（SDGR 2026-09-15
            # rr=0.17），这是结构失真，不代表机会变差。旧措辞「赔率差」会让
            # 人在趋势启动第一天就放弃，故单列口径。
            # ★ 2026-10-13：ma_bull_align 同理且更甚 —— 它的主卖点是**动态的**
            #   「三短均线排列打乱即卖」，静态 rr 只量到第一面墙，天然偏低；
            #   按「赔率差」否掉它等于用固定目标口径否决一个移动止损战法。
            if mode in ("platform_break", "w_bottom_break", "flag_tl_break",
                        "downtrend_tl_break", "ma_bull_align"):
                if mode == "ma_bull_align":
                    rr_note = (
                        f"静态赔率 rr_target1={tg['rr_target1']}<1.0 属趋势单失真"
                        f"（只量到第一面墙；本战法主卖点是动态的「三短均线排列"
                        f"打乱即卖」，用移动规则替代固定目标）—— 机会未变差"
                    )
                else:
                    rr_note = (
                        f"静态赔率 rr_target1={tg['rr_target1']}<1.0 属突破初期失真"
                        f"（头顶最近枢轴高天然压住赔率），机会未变差；"
                        f"趋势单用移动止损（MA5/大阳中点）替代固定目标"
                    )
            else:
                rr_note = f"盈亏比 rr_target1={tg['rr_target1']}<1.0，结构有效但赔率差"
            prev = plan.get("note") or ""
            plan["note"] = f"{prev}；{rr_note}" if prev else rr_note
            v = plan.get("verdict") or ""
            if v and "赔率" not in v and mode not in (
                "platform_break", "w_bottom_break", "flag_tl_break",
                "downtrend_tl_break", "ma_bull_align",
            ):
                plan["verdict"] = f"{v}·赔率偏弱"
    plan["buy_zone"] = z
    plan["stop_plan"] = sp
    plan["targets"] = tg
    return plan


def attach_zone_exec(plan, bars, atr_v):
    """买区可执行带 + 次日追价授权（2026-11-05 老罗拍板 A+B）。

    ⚠ 必须在 `plan_entry` **最后**调用，不能塞进 `attach_stops_targets`：
      T0 / 流星砸坑 / 沿线改道等接管分支会**整体替换** `plan["buy_zone"]`，
      attach 阶段写进去的字段会被静默丢掉（汇顶 603160 实测：attach 后
      z 里 target1 / hard_stop / invalidation 全部消失，只剩 line_pullback 自己的键）。

    实测（74 只 A 股池，2026-11-05 收盘）：
      · in_zone 只按 [lo,hi] 判，赔率却要 R≥1.5；买区上沿 = level+1.0×ATR，
        比「R≥1.5 的价」宽 ⇒ 现价落在上半部时挂单价被 (t1+1.5×hard)/2.5 压到
        现价之下：16/23，中位 −3.22%、最深 −6.07%；
      · 次日小高开即落进开盘 ③ 档，而 next_day_chase 只发给 in_zone=False 的票
        （0/23 有授权）⇒ 最该追的买区内票反而只能「0 股等回踩」；
      · 6/23 甚至被压到买区下沿之下，与「跌破买区下沿=突破未成立，不接」矛盾。

    A：capped 时补次日追价授权（锚 = min(hi, 前收×1.02)，半仓，止损按 R 反推收紧）。
    B：挂单价不得落到买区下沿之下 —— 钉在 lo 并如实标 R；只有 lo 处连 R=1.0 都
       够不上才是「买区内无赔率价」，撤 recommend。
       ⚠ 不无条件撤单：突破类「静态赔率失真」的既有口径优先（见上方 rr_target1<1.0 段）。
    """
    if not plan or not plan.get("recommend"):
        return plan
    z = plan.get("buy_zone") or {}
    tg = plan.get("targets") or {}
    sp = plan.get("stop_plan") or {}
    # ⚠ 部分接管分支重建 result 时会丢掉 targets（视涯 688781 实测：mode=line_pullback、
    #   recommend=True，但 plan["targets"] is None）⇒ 这里按同一口径补算一次，
    #   否则「海阔天空」判不出来、probe 会拿兜底枢轴高反推 cap 把挂价压低。
    if not (tg.get("target1") or tg.get("sea_sky") or tg.get("no_room_above")) and bars:
        _Hs, _ = pivots(bars, 3)
        tg = targets(bars, plan.get("mode") or "wait", z, atr_v,
                     bars[-1]["c"], _Hs, None) or tg
        plan["targets"] = tg
    # 海阔天空 / 涨停封死要一路带到 buy_zone —— probe.room_and_cap 靠它判「赔率闸无锚」，
    # 否则会拿兜底的最近枢轴高反推 cap、把挂单价压到现价之下（视涯 688781：−6.07%）。
    if tg.get("sea_sky"):
        z["sea_sky"] = True
        return plan
    if tg.get("no_room_above"):
        z["no_room_above"] = True
        return plan
    if not z.get("in_zone"):
        return plan
    # T0（均线收复+过昨高）是趋势单，probe.room_and_cap 对它一律不设买入上限
    # （目标空缺、靠移动止损管理）。这里必须同口径跳过，否则会生出一条
    # 「授权价 = 买区上沿」的假追价，让 ③ 档误写「按授权买入」。
    if (plan.get("mode") or "") == "ma_reclaim_break":
        return plan
    # 已有追价授权（强突破 next_day_chase / 流星砸坑自带）⇒ 不覆盖。
    if (z.get("next_day_chase") or {}).get("limit"):
        return plan
    t1 = tg.get("target1")
    hard = sp.get("hard") or z.get("hard_stop") or z.get("hard")
    lo, hi = z.get("primary_lo"), z.get("primary_hi")
    last_c = bars[-1]["c"] if bars else None
    if not (t1 and hard and lo is not None and hi is not None and last_c
            and t1 > hard and hi > hard):
        return plan
    # 把口径写回 buy_zone：probe.room_and_cap 用 z 里的 target1/hard_stop 复算，
    # 否则它会自己重跑 stop_plan 得到另一个 hard（汇顶 603160：59.68 vs 56.98），
    # 两边 cap 打架。
    z["target1"] = t1
    z["hard_stop"] = hard
    cap = (float(t1) + RR_GATE * float(hard)) / (1.0 + RR_GATE)
    if cap >= float(hi) - 0.005:
        return plan                      # 买区内全部合格，不动
    r_lo = ((float(t1) - float(lo)) / (float(lo) - float(hard))
            if float(lo) > float(hard) else None)
    if cap < float(lo) - 0.005 and (r_lo is None or r_lo < 1.0):
        plan["recommend"] = False
        plan["verdict"] = "买区内无合格赔率价·不接"
        _pv = plan.get("note") or ""
        plan["note"] = ((_pv + "；") if _pv else "") + (
            f"买区 {round(float(lo), 2)}~{round(float(hi), 2)} 内最低价 "
            f"{round(float(lo), 2)} 对应 R={r_lo:.2f}（<1.0），R≥{RR_GATE} 需回落到 "
            f"{round(cap, 2)}（已出买区下沿）—— 当前无合格赔率价，本单撤销"
            if r_lo is not None else
            f"买区 {round(float(lo), 2)}~{round(float(hi), 2)} 内无合格赔率价"
            f"（R≥{RR_GATE} 需 ≤{round(cap, 2)}），本单撤销")
        z["no_odds_in_zone"] = round(cap, 2)
        return plan
    tradable_hi = min(float(hi), max(float(lo), float(cap)))
    z["exec_lo"] = round(float(lo), 2)
    z["exec_hi"] = round(tradable_hi, 2)
    return plan


def pre_breakout_order(bars, ev, atr_v, plat, last_c, rvol):
    """预备突破单（buy-stop 埋伏）：价格逼近「未被收盘打穿」的活平台沿时给出。

    补 SDGR 2026-09-14 缺口：当日活平台沿 21.40 距收盘仅 0.64×ATR（kind=pressing），
    而 plan_entry 只输出了「大阳回踩 18.84-19.86」——该回踩从未发生，次日直接跳空
    越过买区，整段 +46% 被完整错过。买点就是突破位本身（不属追高），buy-stop 需
    触发才成交、假突破自动不成交，故与「不追高」闸门不冲突。

    只在：pressing 平台 / 距沿 ≤1.2×ATR / 非极度缩量 / 非下跌段且站上 MA20 时给出。

    ★ 2026-09-19 拓宽（用户「预判突破买」实证后定）：原闸门要求 kind == "pressing"，
    这只覆盖「价格正贴着沿」的形态。但用户要的是**T-1 就挂好、次日触发**，
    需要在「尚未贴近、但方向已明」时就给埋单位，否则 T-1 无单可挂 → 只能次日顶着买。
    实测（赛分 688758 / 康龙 688621 / TEM / ILMN / SDGR / INTC）：
      顶着买（T 日收盘）→ T+1 盘中破止损率 49~52%
      预判埋伏（T 触发价）→ T+1 盘中破止损率 2~13%
    → 故放宽为「kind ∈ {pressing, near, broken}」且距沿放宽到 1.2×ATR（不变），
      即：只要平台沿在头上且不太远，就给埋单位。极远端（>1.2×ATR）仍不给，
      因为埋伏单离触发太远=挂在那里长期不成交，占注意力无收益。
    """
    if not plat:
        return None
    if plat.get("kind") not in ("pressing", "near", "broken"):
        return None
    if not atr_v or atr_v <= 0 or last_c is None:
        return None
    lv = plat.get("price")
    if lv is None or lv <= last_c:
        return None
    dist_atr = (lv - last_c) / atr_v
    if dist_atr > 1.2:
        return None
    if rvol is not None and rvol < 0.8:
        return None
    # 结构守卫：不埋伏明确下跌段。此处**不能用 c2**（自 P1 未创新低）——
    # 反转初期 c2 必为 False（SDGR 9/14 正是如此，9/11 低 18.63 < P1 19.13），
    # 用它会把本信号要覆盖的场景整个挡掉。改用 regime + MA20。
    if ev.get("regime") == "downtrend":
        return None
    ma20 = sma([b["c"] for b in bars], 20)
    if ma20 is not None and last_c < ma20:
        return None
    trigger = round(lv + 0.05 * atr_v, 2)
    ma5 = sma([b["c"] for b in bars], 5)
    floors = [lv - 0.5 * atr_v]
    if ma5 is not None:
        floors.append(ma5 - 0.10 * atr_v)
    hard = round(max(f for f in floors if f < trigger), 2)
    from_d = bars[plat["i"]]["d"] if plat.get("i") is not None else None
    return {
        "order": "buy-stop",
        "level": round(lv, 2),
        "trigger": trigger,
        "hard_stop": hard,
        "risk_per_share": round(trigger - hard, 2),
        "dist_atr": round(dist_atr, 2),
        "platform_from": from_d,
        # 埋伏单 = 独立于当日 mode 的「优先 T1」入口（2026-09-19 用户定级）。
        # 机制：买价更低 → 1R 更小 → 同预算可开仓位更大（赛分 9-14 埋伏 vs 9-15 顶着买 = 1.46 倍）。
        # 实测优势集中在 T+1 市场：A 股顶着买 T+1 被扫 49~52%，埋伏买 2~13%。
        # 美股（T+0）优势小但仍不劣 → 全局 T1。
        "priority": 1,
        "tier": "T1",
        "setup_kind": "pre_breakout",
        "role": "primary_entry",
        "cushion_note": (
            "★ 买点低于突破确认日收盘价：触发成交后当日收盘多半已带浮盈垫，"
            "垫子就是次日（A股 T+1）低开的缓冲；这是「预判买」相对「顶着买」的核心优势"
        ),
        "note": (
            f"上方活平台沿 {round(lv, 2)}（{from_d}）未破，距收盘 {dist_atr:.2f}×ATR；"
            f"挂 buy-stop {trigger} 埋伏，触发即突破确认。硬止损 {hard}"
            f"（跌回平台沿下方=假突破）；突破后按移动止损管理，不设固定目标。"
            f"此为埋伏单，与当日回踩买点并存、先到先做"
        ),
    }


def pre_breakout_line_order(bars, ev, atr_v, last_c, rvol=None):
    """斜线预备突破单：价格贴在**下降趋势线**下方时，在线上方挂 buy-stop。

    补 ILMN / TEM 2026-09 缺口（用户 2026-09-17 指正：这两个都该按「画斜线突破
    下降趋势线」处理，而不是水平平台）。平台版挂水平沿，这里挂下移斜线 ——
    触发价必须取**下一根**的线值：线在下移，用当日线值会把单子挂高。

    买点仍是突破位本身（不是追高）：buy-stop 需真被触发才成交，假突破自动不成交，
    故与「不追高」闸门不冲突。

    止损给线下 1.0×ATR：ILMN 20 笔样本显示 0.55×ATR 的贴沿止损有 94% 在 10 日内
    被扫后又涨回（错杀），1.0×ATR 才是期望最优，故不沿用平台版的 0.5×ATR。
    """
    if not atr_v or atr_v <= 0 or last_c is None:
        return None
    dl = ev.get("down_tl") or {}
    if dl.get("src") != "local_highs":
        return None
    a, b = dl.get("a"), dl.get("b")
    if not a or not b or a["i"] == b["i"]:
        return None
    pb, pa = (b["i"], b["price"]), (a["i"], a["price"])
    if pa[1] >= pb[1]:                       # 必须是下移线
        return None
    nxt = len(bars)                          # 下一根的索引：触发价按下一根的线值
    line_next = line_val(pb, pa, nxt)
    if line_next is None or last_c >= line_next:
        return None                          # 已站上 → 交给突破类模式，不挂埋伏单
    dist_atr = (line_next - last_c) / atr_v
    if dist_atr > 1.2:                       # 离得太远，埋伏无意义
        return None
    if ev.get("regime") == "downtrend":
        return None                          # 明确下跌段不接飞刀（反转态才埋伏）
    trigger = round(line_next + 0.05 * atr_v, 2)
    if trigger <= last_c:
        return None
    hard = round(line_next - 1.0 * atr_v, 2)
    from_txt = (f"{bars[b['i']]['d']}高{b['price']:.2f}→"
                f"{bars[a['i']]['d']}高{a['price']:.2f}")
    return {
        "order": "buy-stop",
        "anchor": "down_tl",
        "level": round(line_next, 2),
        "trigger": trigger,
        "hard_stop": hard,
        "risk_per_share": round(trigger - hard, 2),
        "dist_atr": round(dist_atr, 2),
        "line_from": from_txt,
        "priority": 1,
        "tier": "T1",
        "setup_kind": "pre_breakout",
        "role": "primary_entry",
        "cushion_note": (
            "★ 买点低于突破确认日收盘价：触发成交后当日收盘多半已带浮盈垫，"
            "垫子就是次日（A股 T+1）低开的缓冲"
        ),
        "note": (
            f"下降趋势线（{from_txt}）下移中，下一根线值 {round(line_next, 2)}，"
            f"收盘在线下 {dist_atr:.2f}×ATR；挂 buy-stop {trigger} 于线上方埋伏，"
            f"触发即「画斜线突破」确认。硬止损 {hard}（线下1×ATR=假突破）；"
            f"突破后按移动止损管理，不设固定目标。此为埋伏单，与当日买点并存、先到先做"
        ),
    }


def _confirm_edge(plat_p, flag, last_c, bars=None, ev=None):
    """整理段上沿线 —— **过它才算确认买点**（老罗 2026-09-26 合并口径）。

    「大阳之后缩量不代表次日一定能涨，但是如果涨了过了牛旗就是买点」⇒
    整理段上沿有两种几何，都是同一件事：
      · 水平 → 活平台沿 → `platform_break`(T1)
      · 下倾 → 牛旗面线 → `flag_tl_break`(T1)
    取现价**上方最近**的一条作为「该盯的确认线」。返回 {level,label,tier} 或 None。

    注：旗面线用 `tl_now`（当根线值），与 `flag_tl_break` 的 `f_tl` 同口径 ——
    不要换成下一根线值，否则「确认线」与「模式触发线」会差一根。

    ★ 2026-09-26 追加**第三个候选：`ev["down_tl"]`（泛化下倾线）**。老罗：
    「下降趋势线突破没有问题，**牛旗一定是下降趋势线突破**」⇒ 当 `detect_bull_flag`
    判无效（`retrace_too_deep` / `no_declining_high`）时 `flag` 为 None，此前这条
    确认线就只剩「平台沿」可给 —— 而 ILMN 2026-09-14 的现价 **208.21** 上方最近
    那条恰恰是下倾线 **209.70**（次日 207.69），不是平台。漏掉它 ⇒ 报告会把人
    引向「等平台突破（231.81）」= 老罗说的「没有成本优势、盈亏比差很多」。
    """
    if last_c is None:
        return None
    cands = []
    if plat_p is not None and plat_p > last_c:
        cands.append({"level": round(plat_p, 2),
                      "label": "活平台沿（水平）", "tier": "平台突破·T1"})
    if flag and flag.get("tl_now") is not None and flag["tl_now"] > last_c:
        cands.append({"level": round(flag["tl_now"], 2),
                      "label": "牛旗面线（下倾）", "tier": "牛旗突破·T1"})
    if bars is not None and ev is not None:
        dl = (ev.get("down_tl") or {})
        if dl.get("src") == "local_highs":
            _a, _b = dl.get("a"), dl.get("b")
            if _a and _b and _a["i"] != _b["i"] and _b["price"] > _a["price"]:
                _lv = line_val((_b["i"], _b["price"]), (_a["i"], _a["price"]),
                               len(bars) - 1)
                # 与上面两条**同一条线**时不重复列（旗面线常与 down_tl 重合）
                if _lv is not None and _lv > last_c and not any(
                        abs(_lv - c["level"]) < 0.01 for c in cands):
                    cands.append({"level": round(_lv, 2),
                                  "label": "下降趋势线（牛旗面线·下倾）",
                                  "tier": "下降趋势线突破·T1"})
    if not cands:
        return None
    return min(cands, key=lambda x: x["level"])


def pre_breakout_flag_order(bars, flag, atr_v, last_c, rvol=None):
    """牛旗面线预备突破单：价格贴在**旗面下降线**下方时，在线上方挂 buy-stop。

    老罗 2026-09-26：「很多时候我们并不能第一时间买到突破，而且突破放量或爆量，
    自然回踩是非常正常的……过牛旗即是买点」。⇒「过牛旗」这个买点必须能**提前挂**，
    否则又变成顶着突破那一刻追高。触发价取**下一根**的线值 —— 线在下移，
    用当日线值会把单子挂高。

    与 `pre_breakout_line_order`（锚 `ev["down_tl"]` 的泛化斜线）的区别：这条锚的是
    **旗形自己的旗面线**。两者常常重合（MRNA 2026-09：旗面线 148.98 = down_tl 148.98），
    但旗面线由「旗杆之后的下降摆动高」定义、更贴形态，且往往**更低**（MRNA 09-16：
    旗面线 146.39 vs down_tl 148.16）—— 埋伏单越低，1R 越小、同预算仓位越大。
    不重合时由调用方按 `dist_atr` 取更近的那条，并列挂出。

    止损给线下 1.0×ATR（同斜线版口径；平台版是 0.5×ATR，因为平台沿是硬边）。
    """
    if not flag or not atr_v or atr_v <= 0 or last_c is None:
        return None
    if not flag.get("pb") or not flag.get("pa"):
        return None                          # 手工构造的 ev 可能只写 tl_now（测试桩）
    pb = (flag["pb"]["i"], flag["pb"]["price"])
    pa = (flag["pa"]["i"], flag["pa"]["price"])
    if pa[1] >= pb[1]:
        return None                          # 必须是下移线
    nxt = len(bars)
    line_next = line_val(pb, pa, nxt)
    if line_next is None or last_c >= line_next:
        # 线已下移到收盘价附近/下方（「贴线」）。**不在这里放宽**（老罗 2026-09-26 定）：
        # 这一档的过线整体是**负期望**（实测 n=213：次日过线率 71.8%，但过线后 5 日中位
        # −1.81%、胜率 43.8% —— 线自己贴上来，不需要价格涨），只有**放量**才翻正；
        # buy-stop 表达不了量能条件 ⇒ 改由 `flag_knife_edge` 给
        # 「次日开盘不低开 + 量 ≥1.5×近5日均量」的盯盘预警
        # （300569 2026-09-23：线 today 4.99 / 收 4.94 / 线 next 4.94，精确相等）。
        return None
    dist_atr = (line_next - last_c) / atr_v
    if dist_atr > 1.2:                       # 离得太远，埋伏无意义
        return None
    trigger = round(line_next + 0.05 * atr_v, 2)
    if trigger <= last_c:
        return None
    hard = round(line_next - 1.0 * atr_v, 2)
    from_txt = (f"{flag['pb']['d']}高{flag['pb']['price']:.2f}→"
                f"{flag['pa']['d']}高{flag['pa']['price']:.2f}")
    return {
        "order": "buy-stop",
        "anchor": "flag_tl",
        "level": round(line_next, 2),
        "trigger": trigger,
        "hard_stop": hard,
        "risk_per_share": round(trigger - hard, 2),
        "dist_atr": round(dist_atr, 2),
        "line_from": from_txt,
        "flag_len": flag.get("flag_len"),
        "priority": 1,
        "tier": "T1",
        "setup_kind": "pre_breakout",
        "role": "primary_entry",
        "cushion_note": (
            "★ 买点低于突破确认日收盘价：触发成交后当日收盘多半已带浮盈垫，"
            "垫子就是次日（A股 T+1）低开的缓冲"
        ),
        "note": (
            f"牛旗面线（{from_txt}，旗面 {flag.get('flag_len')} 根）下移中，"
            f"下一根线值 {round(line_next, 2)}，收盘在线下 {dist_atr:.2f}×ATR；"
            f"挂 buy-stop {trigger} 于线上方埋伏，触发即「过牛旗」确认。"
            f"硬止损 {hard}（线下1×ATR=假突破）；突破后按移动止损管理，不设固定目标。"
            f"此为埋伏单，与当日买点并存、先到先做"
        ),
    }


def dry_small_body(bars, atr_v, i=None):
    """「地量小实体（十字星）」= 变盘临界：末根实体 ≤0.15×ATR。

    老罗 2026-09-26（天能重工 300569）：「2026-09-23 收**地量十字星**，次日就有极大可能
    变盘，果然次日就画了 N 字，那么**次日过牛旗的点位就是买点**」。

    测出来的东西（153 组真实日线 / 1511 个「大阳后缩量」实例 / 次日与后 5 日）：
      · 实体 ≤0.15×ATR 那组：次日 P(涨≥+2%) **31.3%** vs 其余 **26.5%**；
        过线后 5 日中位 **+1.00%** vs **−0.18%**；滞后 5 日 t=+2.4（显著）。
      · 「小实体 ⇒ 偏多」在各档上**单调**（0.10 / 0.20 / 0.35 方向一致）
        ⇒ 不是某一条线的产物；老罗定口径取 **≤0.15×ATR**（比根幅口径更少毫厘边界，
        且收得进 300569 的 0.12×ATR）。
      · **与振幅无关**：再加「振幅 ≤0.5×ATR」反而变差（n=74、次日中位 0.00%）
        ⇒ 只留「小实体」一条，**不要**叠振幅条件。
      · ⚠ 这是**前兆标注**，不是闸门：实证只支持「方向一致」，且分档后样本小
        （贴线组内 n=40）⇒ 只进 note / 报告，**不改 recommend**。
    """
    if not bars or not atr_v or atr_v <= 0:
        return None
    b = bars[i] if i is not None else bars[-1]
    if not isinstance(b, dict) or "h" not in b:
        return None
    body = abs(b["c"] - b["o"])
    if body > FLAG_DRY_BODY_ATR * atr_v:
        return None
    rng = b["h"] - b["l"]
    return {
        "d": b.get("d"),
        "body": round(body, 3),
        "body_atr": round(body / atr_v, 2),
        "body_r": round(body / rng, 2) if rng > 0 else None,
        "rng_atr": round(rng / atr_v, 2),
        "limit_atr": FLAG_DRY_BODY_ATR,
        "cn": "地量小实体（十字星）· 变盘临界",
    }


def flag_knife_edge(bars, flag, atr_v, last_c, rvol=None):
    """「贴线待突破」预警 —— 旗面线已下移到收盘价附近/下方，**次日只需不低开**即成过线。

    老罗 2026-09-26（天能重工 300569，2026-09-23）：旗面线当日 **4.99 > 收 4.94**
    ⇒ 未站上（`days_above_tl = 0`）；但线每日下移 ⇒ **次日线值 4.94 恰好等于收盘价**。
    09-24 开盘 4.94（不低开）、量 2.74×近 5 日均量、收 5.28（+6.88%）
    ⇒「次日过牛旗的点位就是买点」。

    ⚠ **为什么这里不给 buy-stop**（实测 153 组 / 去重后旗面成型日 n=213）：
      这类「线自己贴上来」的过线，次日「过线率」高达 **71.8%**，但过线后 5 日中位
      **−1.81%**、胜率 **43.8%** —— **不需要价格涨就算过线，是廉价过线**（正常组
      「线还在上方、要涨上去才算过线」是 +1.30%/56.1%）。只有**放量**才翻正：

      | 组 | 量能 | n | 过线后 5 日中位 | 胜率 |
      |---|---|---|---|---|
      | 贴线 | ≥1.5×近5日均量 | 19 | **+2.76%** | 52.6% |
      | 贴线 | 缩量 | 134 | −1.83% | 42.5% |
      | 正常 | ≥1.5× | 28 | +3.65% | 67.9% |
      | 正常 | 缩量 | 95 | +0.70% | 52.6% |

      buy-stop 表达不了量能条件 ⇒ 只给「**次日开盘不低开 + 放量**」的盯盘条件。
      老罗 2026-09-26 定口径：**加预警 + 放量确认，不放宽守卫**。
    """
    if not flag or not atr_v or atr_v <= 0 or last_c is None:
        return None
    if not flag.get("pb") or not flag.get("pa"):
        return None
    if flag.get("days_above_tl"):           # 已站上 → 交给 flag_tl_break
        return None
    pb = (flag["pb"]["i"], flag["pb"]["price"])
    pa = (flag["pa"]["i"], flag["pa"]["price"])
    if pa[1] >= pb[1]:
        return None
    line_next = line_val(pb, pa, len(bars))
    if line_next is None or last_c < line_next:
        return None                          # 线仍在价上方 ⇒ 正常埋伏单那一档，不走这里
    gap_atr = (last_c - line_next) / atr_v
    if gap_atr > 1.0:                        # 线已明显掉到价下方 = 形态走完，不是「贴线」
        return None
    hard = round(line_next - 1.0 * atr_v, 2)
    dry = dry_small_body(bars, atr_v)
    from_txt = (f"{flag['pb']['d']}高{flag['pb']['price']:.2f}→"
                f"{flag['pa']['d']}高{flag['pa']['price']:.2f}")
    return {
        "kind": "knife_edge",
        "anchor": "flag_tl",
        "label": "牛旗面线",
        "line_from": from_txt,
        "level": round(line_next, 2),
        "gap_atr": round(gap_atr, 2),
        "rvol_min": KNIFE_EDGE_RVOL,
        "dry": dry,
        "hard_stop": hard,
        "flag_len": flag.get("flag_len"),
        "priority": 1,
        "tier": "T1",
        "setup_kind": "knife_edge",
        "role": "primary_entry",
        "note": (
            f"牛旗面线（{from_txt}，旗面 {flag.get('flag_len')} 根）**已下移到收盘价"
            f"{'（贴合）' if abs(gap_atr) < 0.02 else ('下方 %.2f×ATR' % gap_atr if gap_atr > 0 else '上方 %.2f×ATR' % abs(gap_atr))}**"
            f"（线值 {round(line_next, 2)}、今收 {round(last_c, 2)}）⇒ 未站上，但**次日只需不低开即算「过牛旗」**。"
            f"⚠ 这类廉价过线整体负期望（实测 n=213：5 日中位 −1.81%、胜率 43.8%）"
            f"⇒ **必须量能确认**：次日开盘 ≥{round(line_next, 2)} 且量 ≥{KNIFE_EDGE_RVOL}×近5日均量"
            f"才买（放量组 +2.76%、胜率 52.6%；缩量组 −1.83%、42.5%）；缩量 = 不成立，不追。"
            f"硬止损 {hard}（线下 1×ATR）。"
        ),
    }


def dtl_knife_edge(bars, ev, atr_v, last_c, rvol=None):
    """「贴线待突破」预警（**下降趋势线版** —— 老罗定的牛旗正落点）。

    老罗 2026-09-26：「**下降趋势线突破没有问题，牛旗一定是下降趋势线突破**」⇒
    这条线本身就是牛旗的面线，`detect_bull_flag` 的 `retrace_too_deep` /
    `no_declining_high` 等闸门**不否决牛旗买法**（它们只管「是不是标准旗形」，
    不管「下倾线上沿有没有被过」）。故本函数与 `flag_knife_edge` **同口径**，
    只是数据源换成 `ev["down_tl"]`（泛化下倾线），覆盖 `detect_bull_flag` 判无效
    但下倾线成立的票（ILMN / 赛分科技 2026-09 都是这一类）。

    ── ILMN 2026-09-14 实录（老罗：「0915 就是牛旗买点」）──────────────
      线锚 08-27@231.81 → 09-03@221.76（就是他截图里那条），线值每日下移 2.01：
        09-11 收 206.45 / 当日线 211.71 / 次日线 209.70 ⇒ 正常埋伏单 **@210.13** ✓
        09-14 收 208.21 / 当日线 209.70 / 次日线 **207.69** ⇒ 收盘已贴上次日线值
              （gap **+0.06×ATR**）⇒ 旧守卫 `last_c >= line_next` 静默吞掉 ⇒
              **看起来像「形态消失」**，这正是本函数要补的那一格。
        09-15 开 **208.95**（≥207.69）· 量 3.15M（**1.69×**近5日均量）· 收 222.29（+6.9%）
      ⇒ 「次日不低开 + 放量」两条都成立 ⇒ 买在 **208.95**。
      对比平台突破（09-17 `platform_break` 买位 **231.81**）：**便宜 9.9%**；
      到 09-24 高 277.95，208.95 买 +33.0% vs 231.81 买 +19.9%。

    ⚠ 与 `flag_knife_edge` 同样**不给 buy-stop**：贴线档的「过线」不需要价格上涨
      就算数（廉价过线，整体负期望），只有**放量**才翻正（见 `flag_knife_edge`
      docstring 里的四组实测表）⇒ 只给「次日开盘不低开 + 量 ≥1.5×近5日均量」条件。
    """
    if not atr_v or atr_v <= 0 or last_c is None:
        return None
    dl = (ev or {}).get("down_tl") or {}
    if dl.get("src") != "local_highs":
        return None
    a, b = dl.get("a"), dl.get("b")
    if not a or not b or a["i"] == b["i"]:
        return None
    pb, pa = (b["i"], b["price"]), (a["i"], a["price"])
    if pa[1] >= pb[1]:                       # 必须是下移线
        return None
    line_next = line_val(pb, pa, len(bars))
    if line_next is None or last_c < line_next:
        return None                          # 线仍在价上方 ⇒ 正常埋伏单那一档
    gap_atr = (last_c - line_next) / atr_v
    if gap_atr > 1.0:                        # 线已明显掉到价下方 = 形态走完
        return None
    hard = round(line_next - 1.0 * atr_v, 2)
    dry = dry_small_body(bars, atr_v)
    from_txt = (f"{bars[b['i']]['d']}高{b['price']:.2f}→"
                f"{bars[a['i']]['d']}高{a['price']:.2f}")
    _where = ("（贴合）" if abs(gap_atr) < 0.02
              else ("下方 %.2f×ATR" % gap_atr if gap_atr > 0
                    else "上方 %.2f×ATR" % abs(gap_atr)))
    return {
        "kind": "knife_edge",
        "anchor": "down_tl",
        "label": "下降趋势线（牛旗面线）",
        "line_from": from_txt,
        "level": round(line_next, 2),
        "gap_atr": round(gap_atr, 2),
        "rvol_min": KNIFE_EDGE_RVOL,
        "dry": dry,
        "hard_stop": hard,
        "priority": 1,
        "tier": "T1",
        "setup_kind": "knife_edge",
        "role": "primary_entry",
        "note": (
            f"下降趋势线（{from_txt}）**已下移到收盘价{_where}**"
            f"（线值 {round(line_next, 2)}、今收 {round(last_c, 2)}）⇒ 未站上，"
            f"但**次日只需不低开即算「过线」= 过牛旗**（老罗：「牛旗一定是下降趋势线突破」）。"
            f"⚠ 这类廉价过线整体负期望（实测 n=213：5 日中位 −1.81%、胜率 43.8%）"
            f"⇒ **必须量能确认**：次日开盘 ≥{round(line_next, 2)} 且量 ≥{KNIFE_EDGE_RVOL}×近5日均量"
            f"才买（放量组 +2.76%、胜率 52.6%；缩量组 −1.83%、42.5%）；缩量 = 不成立，不追。"
            f"硬止损 {hard}（线下 1×ATR）。★ 在上沿买而非等平台突破买："
            f"成本优势通常 5~10%（ILMN 09-15 208.95 vs 平台突破 231.81 = 便宜 9.9%）"
        ),
    }


def find_ma_reclaim_bar(bars):
    """★ 2026-09-20 新增：定位「**最近的突破均线的日K**」。

    ── 用户原话（德邦科技 688035 案例）──────────────────────────────
      「78.23 好像也没有比昨天收盘价低多少啊，而且 **9-18 这么小的 K 线实体，
        为啥要取它的中点，当然是取 9-16 的中点**，这是代码的问题，
        应该找**最近的突破均线的日K**。」
      「能买的低成本当然比追着买要强。」

    ── 旧实现为什么错（无条件下 `bars[-1]` 取 K 线锚）──────────────
    突破日之后若又跟了 1~2 根**小实体**，最后一根的中点就贴在收盘价上：

      | 德邦 688035 | 实体 | 实体/ATR | 中点 | 距收盘 |
      |---|---|---|---|---|
      | 09-16 真突破日 | 6.68 | **1.39×** | **74.32** | −5.3% |
      | 09-18 最后一根 | 0.52 | **0.11×** | 78.23 | **−0.33%** |

    ⇒ 用 78.23 当止损：距收盘仅 0.33%（0.05×ATR），一次正常波动就扫 = **等于没有止损**；
      用它当回踩买点：比收盘只便宜 0.33%，**根本不是「低成本」**，与用户
      「能买低成本就不追着买」的原则相悖。
    ⇒ 真正的结构锚在**把股价拉上全部均线的那根**（德邦 09-16，实体 1.39×ATR）。

    ── 定义 ──────────────────────────────────────────────────────
    从最后一根往回找，**当前这段「收盘 > MA5 且 > MA10 且 > MA20」连续段的启动根**，
    即最近一次「由下向上收复全部均线」的那根 K。要求该根 > 0（否则说明历史起点
    就在均线上方，定位不到突破日，此时退回旧口径 `bars[-1]`）。

    ⚠️ 与八案例的兼容性：赛分/纳微/成都/科泰/浩瀚/东富龙/康龙 的**信号日当天就是突破日**
    （`back == 0`），本函数返回最后一根 → 输出数值与旧实现**逐字相同**，回归不受影响。
    """
    n = len(bars)
    if n < 21:
        return None
    closes = [b["c"] for b in bars]

    def _above(i):
        if i < 20:
            return False
        c = closes[i]
        for w in (5, 10, 20):
            if c <= sum(closes[i - w + 1:i + 1]) / w:
                return False
        return True

    if not _above(n - 1):
        return None
    j = n - 1
    while j - 1 >= 0 and _above(j - 1):
        j -= 1
    if j <= 0:
        return None          # 定位不到突破日（历史全程在均线上方）
    return j


# ── ★ T0 突破「第一道墙」的经验概率（2026-09-29 全市场回测实测）────────────
# 来源 `bt_t0_reclaim_2026-09-29.py`：457 只本地缓存滚动扫描，**20,541 个 T0 信号**，
# 无未来函数（base=bars[:i+1]）。统计触发价上方第一道墙在 **10 日内被吃掉**的比例：
#     贴墙组（grade=贴墙，n=4394 已成交）: **87.9%**
#     半路组（grade=半路，n=12733 已成交）: **64.2%**
# ⇒ 这直接验证了用户口径「越贴墙越好」—— 贴墙的**胜率**确实更高。
# ⚠ 用途边界：只用于算期望值 E（放行与排序），**不是**承诺收益。
#   实测 T0 整体（无选股层）10 日收益中位 +0.0%、均值 +1.2% —— 那是抛硬币，
#   真收益来自基本面+板块+题材筛选层，回测系统性低估用户。
T0_P_BREAK = {"贴墙": 0.879, "半路": 0.642}


def _t0_ext_target(bars, trigger, hard, atr_v):
    """T0 第二段目标：能给 RR_GATE 的**最近真阻力**（在「要穿过的门」之上）。

    与突破类 `targets()` 的连续判据同一口径（2026-09-29 修）：
    目标不是「最近的墙」，而是「能给到 R>=RR_GATE 的最近那道墙」。

    ⚠ 为什么必须把 near_wall 从「天花板」降成「第一目标」：
      回测里贴墙组旧合格率仅 10.6%（半路 48.8%），根因就是贴墙时
      第一道墙就在头顶，拿它当天花板算 R 必然塌 —— 引擎在系统性否决
      用户认为最好的那一组。而实测那道墙 **87.9% 会被吃掉**，
      它是「要穿过的门」，不是盈亏比的天花板。

    返回 (price, date, space_open)。space_open=True 表示上方没有
    能给 RR_GATE 的真阻力、已回落远景口径 —— **远景不作买点依据**
    （实测远景组到目标率 0%、10 日收益中位 −0.7%）。
    """
    risk = trigger - hard
    if risk <= 0 or not atr_v or atr_v <= 0:
        return None, None, True
    door = trigger + POKE_ATR * atr_v
    resist = []
    seg = bars[:-1]
    for i in range(2, len(seg) - 2):
        b = seg[i]
        if b["h"] <= door:
            continue
        if (seg[i - 1]["h"] <= b["h"] and seg[i - 2]["h"] <= b["h"]
                and seg[i + 1]["h"] <= b["h"] and seg[i + 2]["h"] <= b["h"]):
            resist.append((b["h"], b["d"]))
    if not resist:
        return round(door + OPEN_ATR * atr_v, 2), None, True
    resist.sort()
    need = trigger + RR_GATE * risk
    for p, d in resist:
        if p >= need:
            return round(p, 2), d, False
    return round(door + OPEN_ATR * atr_v, 2), None, True


def _near_wall_above(bars, trigger, win=250):
    """触发价之上、**未被超越**的最近枢轴高（供 rr_near_wall 使用）。

    ⚠ 为什么必须单列这个函数（2026-09-23 修）：
      `ma_reclaim_break()` 里的 `resistance` 是相对**收盘价**找的墙
      （`seg = bars[-(res_win+1):-1]`，刻意排除 D0），而 `rr_near_wall`
      要的是「**触发价之上**的第一道墙」。当 **D0 自己创了窗口新高**
      （D0.high > 窗口最高）时两者错位：
        德邦 688035：trigger 86.0 > resistance 85.5（09-21 高）
        ⇒ R = (85.5 − 86.0) / (86.0 − 81.44) = **−0.11**
        ⇒ 把「刚过 1.5 门槛、勉强可做」误判成「R = 0、不可做」。
      **被自己超越的旧高不是墙**（85.5 已在 09-22 被 86.0 踩在脚下）。
      正确做法：顺延到更长历史里找「**≥ trigger 且价格最低**」的枢轴高，
      即触发价之上第一道**未被超越**的墙。
        德邦 → **92.87**（05-18 高，距触发价 2.01×ATR）⇒ R = (92.87−86.0)/4.56 = **1.51** ✓

    窗口内确实找不到（次新股刚上市、上方无历史高点）时返回 None，
    由调用方保留原 resistance 并靠 `near_wall_extended=False` 留痕。

    返回 (price, date) 或 None。
    """
    seg = bars[:-1]                       # 排除 D0
    if len(seg) > win:
        seg = seg[-win:]
    best = None
    for i in range(2, len(seg) - 2):
        b = seg[i]
        if b["h"] < trigger:
            continue
        # 枢轴高：左右各 2 根的最高价都不高于它
        if (seg[i - 1]["h"] <= b["h"] and seg[i - 2]["h"] <= b["h"]
                and seg[i + 1]["h"] <= b["h"] and seg[i + 2]["h"] <= b["h"]):
            if best is None or b["h"] < best[0]:   # 取 ≥ trigger 中**最低**的
                best = (b["h"], b["d"])
    return best


# ── 「均线刚收复」还是「已沿五日线上升一段」（2026-09-24 定稿）─────────────
#
# 用户 2026-09-24 指出：用「D0 收盘距 MA5 几个百分点」（旧 ④ 贴线度，4% 闸门）
# 区分 T0 与趋势跟随，**等于写死**，且统计上站不住 ——
#   ① 该阈值是在 4 只票、约 6 个月样本上拟合的；扩到 53 只 × 500 根、按「买入持有
#      5 日收盘」口径，>4% 与 ≤4% 的差只有 +1.50% vs +0.95%（旧表是 +1.75% vs +3.35%）； 
#      按**引擎真实触发价 + MA5 硬止损**回放，方向直接反过来（>4% 均R −0.032 /
#      止损出局 61%，≤4% 均R −0.196 / 止损出局 77%）—— 因为「离得近」意味着 MA5 锚
#      风险只有 2.3%，正常波动就扫掉了。
#   ② 2026-09-24 东材科技 601208 实测：距 MA5 +5.42% 落在「>4% 档」，但它确实是
#      用户说的「沿五日线上升」——真正该判的是**这条线已经向上走了多久**，不是今天离多远。
#
# 改用状态判别（全部自归一化，不含价格阈值）：
MA_RIDE_SLOPE_WIN = 20     # MA5 斜率窗口（根）
MA_RIDE_ABOVE_MIN = 12     # 近 20 根里站上 MA5 的根数下限（≥12 = 多数时间在线上）
# 「锚」的定义（2026-09-24 老罗定）：一条线只是「在收盘下方」还不够，必须**贴着**才算锚。
# 他原话：「没有锚点就代表是新高，不需要找锚」。
# 门槛取 1.5×ATR —— 实证落点（`research_ride_priority.py`，53 只 × 500 根，突破日样本）：
#   距锚线 0.5~1.0×ATR：5 日内回踩触及率 66%、触及后期望 +1.59%
#   距锚线 1.0~1.5×ATR：触及率 41%、期望 +1.99%
#   距锚线 >1.5×ATR  ：触及率跌到 **24%**、期望转负 **−0.22%** ⇒ 这条线已不是可用回踩锚
# 同日突破买（1.5×ATR 止损、持有 5 日）在远锚档反而最好（均R +0.278 / 收益 +1.68%），
# ⇒ 远锚不是「趋势中段危险」，而是「新高加速、根本没得回踩」。
MA_RIDE_ANCHOR_MAX_ATR = 1.5
# 日线标签保持原词。周线、月线只改称呼，判据不变。再高的级别不看。
RIDE_FRAME_NAMES = {
    "day": {"ma5": "五日线", "ema10": "EMA10", "sma20": "MA20", "ma5_note": "MA5"},
    "week": {"ma5": "5周线", "ema10": "周EMA10", "sma20": "20周线", "ma5_note": "5周线"},
    "month": {"ma5": "5月线", "ema10": "月EMA10", "sma20": "20月线", "ma5_note": "5月线"},
}


def _ride_line_stats(bars, closes, levels):
    """一条均线的 20 根斜率、近 20 根站上根数。levels[i] 为 None 表示还算不出。"""
    i = len(closes) - 1
    cur, prev = levels[i], levels[i - MA_RIDE_SLOPE_WIN]
    if not cur or not prev:
        return None
    slope20 = (cur / prev - 1) * 100
    win = [k for k in range(max(0, i - 19), i + 1) if levels[k]]
    above = sum(1 for k in win if closes[k] > levels[k])
    bounce = sum(1 for k in range(max(1, i - 19), i + 1)
                 if levels[k] and bars[k]["l"] <= levels[k] and closes[k] > levels[k])
    return {
        "slope20": slope20,
        "above": above,
        "bounce": bounce,
        "level": cur,
        "dist_pct": (closes[i] - cur) / cur * 100,
    }


def fold_bars(bars, frame):
    """日线收成周线或月线。一周按 ISO 周，一月按自然月。

    开盘取该组第一根，收盘取最后一根，高低取极值，量相加。
    未走完的当周、当月也保留为一根。
    日期不可解析的根直接跳过（造不出周/月归属），**不得抛异常** ——
    折叠是附加信息，不能因为一行脏日期把整个 plan_entry 打掉。
    """
    if frame not in ("week", "month"):
        raise ValueError("frame 只接受 week 或 month")
    groups = []
    cur = None
    key = None
    for b in bars or []:
        d = str(b.get("d") or "")[:10]
        if len(d) < 10:
            continue
        try:
            dt = datetime.date.fromisoformat(d)
        except ValueError:
            continue
        if frame == "week":
            iso = dt.isocalendar()
            k = (iso[0], iso[1])
        else:
            k = (dt.year, dt.month)
        if cur is None or k != key:
            if cur:
                groups.append(cur)
            key = k
            cur = {
                "d": d, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"],
                "v": b.get("v") or 0,
            }
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
            cur["d"] = d
            cur["v"] = (cur.get("v") or 0) + (b.get("v") or 0)
    if cur:
        groups.append(cur)
    return groups


def ma_ride_state(bars, atr_v=None, frame="day"):
    """判定最后一根是刚收复，还是已经沿着某一条均线上涨。

    线不写死五日线。MA5、EMA10、MA20 各自算「20 根斜率 > 0 且近 20 根 ≥12 根收在线上」。
    有多条同时成立时，取收盘下方、离现价最近的**且距现价 ≤ `MA_RIDE_ANCHOR_MAX_ATR`×ATR**
    的那条（价格贴着哪条，回踩就锚哪条）。

        line_ride      至少一条线已上行、价格多数时间在其上，且现价仍在可回踩距离内
                       （距该线 ≤ 1.5×ATR）⇒ 有回踩锚
        new_high       有线满足上行条件、但**一条都不在可回踩距离内** ⇒ 新高·无回踩锚
                       （老罗 2026-09-24：「没有锚点就代表是新高，不需要找锚」）
        fresh_reclaim  三条都不成立，且 MA5 尚未转头、价格多数时间在 MA5 下
        mixed          其余
        None           数据不足（< 26 根；另：MA20 要算 20 根斜率需 ≥ 40 根才开始参与）

    ⚠️ `line_ride` 是**趋势背景**，不是当日形态。它与「当日突破事件」的优先级见
    `SKILL.md` 条件工具「判 T0 还是沿线」：**客观突破（平台/W底/旗形/下降趋势线）优先**，
    `line_ride` 只在「当日别无买点」时提供回踩入口，否则仅作突破失败后的回踩锚。
    否则「沿均线走」几乎恒真，会把所有形态都吃掉。

    实测（53 只 A 股 × 500 根日线，引擎真实触发价/止损锚回放，2026-09-24）：

        | 持有 | line_ride | mixed | fresh_reclaim |
        |---|---|---|---|
        | 5 日  | −0.292 / 胜率 19% / 扫损 77% (n=2173) | −0.158 / 24% / 70% (n=1206) | **+0.160 / 26% / 68% (n=1015)** |
        | 10 日 | −0.196 / 15% / 83% | −0.181 / 19% / 78% | **+0.475 / 23% / 75%** |
        | 20 日 | +0.085 / 11% / 88% | −0.133 / 15% / 84% | **+0.731 / 20% / 79%** |

    稳健性：slope20 阈值 0 / +2 / +5 单调（−0.246 / −0.267 / −0.295），
    反向 ≤0 / ≤−2 为 +0.115 / +0.198；2025-10 前后各半样本排序一致。
    ⇒ 结论：line_ride 不是「不能做」，而是「**不该按 T0 的窄止损锚做过昨高**」。

    补证（`research_ride_priority.py`，突破日 n=1560，2026-09-24 二轮）：问题出在**止损锚**而非
    「追高」本身 —— 同一批突破日，突破买若用 1.5×ATR 止损，均R **+0.212** / 收益 +1.16% / 胜 44%；
    而「等回踩锚线」只有 31% 的日子等得到（每机会 +0.39%）。且**突破买在远锚档反而最好**
    （>1.5×ATR 档 +0.278R / +1.68%）⇒ 「价格远离均线」是新高加速，不是危险。
    ⇒ 所以 `line_ride` 只降为**背景**：不改道掉客观突破，只在当日无买点时提供回踩入口。

    返回字段口径（2026-09-24 晚统一，读取方别再取 `ma5`）：
        `line_*`  = **被选中的那条线**（无候选时回落 MA5）：line / line_label / anchor /
                    line_slope20_pct / line_above20 / line_bounce20 / line_dist_pct / line_dist_atr
        `ma5_*` / above20 / bounce20 / dist_ma5_pct / ma5 = 恒为 MA5 口径（历史字段，勿改语义）
    """
    if not bars or len(bars) < MA_RIDE_SLOPE_WIN + 6:
        return None
    closes = [b["c"] for b in bars]
    n = len(closes)
    e10 = ema_series(closes, 10)
    series = (
        ("ma5", "五日线", [sma_at(closes, 5, i) for i in range(n)]),
        ("ema10", "EMA10", e10),
        ("sma20", "MA20", [sma_at(closes, 20, i) for i in range(n)]),
    )
    stats = {}
    for key, _label, levels in series:
        st = _ride_line_stats(bars, closes, levels)
        if st:
            stats[key] = st
    ma = stats.get("ma5")
    if not ma:
        return None
    riding = [k for k, st in stats.items()
              if st["slope20"] > 0 and st["above"] >= MA_RIDE_ABOVE_MIN
              and st["level"] <= closes[-1]]
    # ★ 2026-09-24 老罗：「没有锚点就代表是新高，不需要找锚」。
    #   候选线都在收盘下方 ≠ 贴着它走。距现价 > MA_RIDE_ANCHOR_MAX_ATR 的线不是回踩锚
    #   （5 日内触及率仅 24%、触及后期望转负），此时按「新高·无回踩锚」处理，
    #   不把一条 2 个 ATR 外的均线当作「沿它上行」。无 ATR 时不做此闸门（保持旧行为）。
    def _near(k):
        return (not atr_v) or atr_v <= 0 or (closes[-1] - stats[k]["level"]) <= \
            MA_RIDE_ANCHOR_MAX_ATR * atr_v
    attached = [k for k in riding if _near(k)]
    # 贴着哪条算哪条：收盘下方、距离最近的那条。
    chosen_key = min(attached, key=lambda k: closes[-1] - stats[k]["level"]) if attached else None
    chosen = stats.get(chosen_key) if chosen_key else None
    far_key = (min(riding, key=lambda k: closes[-1] - stats[k]["level"])
               if (not chosen and riding) else None)
    far = stats.get(far_key) if far_key else None
    i = n - 1
    slope5 = ((ma["level"] / sma_at(closes, 5, i - 5) - 1) * 100
              if sma_at(closes, 5, i - 5) else None)
    if atr_v and atr_v > 0:
        levels = series[0][2]
        ride10 = sum(1 for k in range(max(0, i - 9), i + 1)
                     if levels[k] and 0 <= (closes[k] - levels[k]) <= 1.0 * atr_v)
    else:
        ride10 = None
    names = RIDE_FRAME_NAMES.get(frame) or RIDE_FRAME_NAMES["day"]
    labels = {"ma5": names["ma5"], "ema10": names["ema10"], "sma20": names["sma20"]}
    ma5_note = names["ma5_note"]
    if chosen:
        state = "line_ride"
        label = labels[chosen_key]
        note = (
            f"【沿{label}上升】{label} 已上行 {chosen['slope20']:+.1f}%（20 根），"
            f"且近 20 根有 {chosen['above']} 根收在线上"
            f"（回踩线上 {chosen['bounce']} 次）—— 这是趋势中段，不是均线刚收复。"
            f"首选改成回踩 {label}（{round(chosen['level'], 2)}）低吸，"
            f"过昨高只作次选，且须换更宽的止损锚（阳线下沿 / 大阳中点）。"
        )
    elif far:
        # 有「已上行、且在收盘下方」的线，但一条都不够近 ⇒ 无锚 ⇒ 新高。
        state = "new_high"
        label = labels[far_key]
        _gap = (closes[i] - far["level"]) / atr_v if atr_v else None
        note = (
            f"【新高·无回踩锚】{label} 虽已上行 {far['slope20']:+.1f}%（20 根）、"
            f"近 20 根 {far['above']} 根在线上，但现价已高出它 "
            f"{_gap:+.2f}×ATR（{round(far['level'], 2)}）—— 一条均线都不在可回踩距离内"
            f"（> {MA_RIDE_ANCHOR_MAX_ATR}×ATR）。距锚这么远，回踩买挂单 5 日内只有 ~24% 能成交、"
            f"成交后期望转负；当日按**突破/新高**处理，不设回踩锚。"
        )
    elif ma["slope20"] <= 0 and ma["above"] <= MA_RIDE_ABOVE_MIN - 1:
        state = "fresh_reclaim"
        note = (
            f"【均线刚收复】{ma5_note} 20 根斜率 {ma['slope20']:+.1f}%（尚未转头），近 20 根只有 "
            f"{ma['above']} 根收在线上。{labels['ema10']} / {labels['sma20']} 也没有形成沿线上行。"
            f"正是 T0 原定的「刚收复、贴墙蓄势」场景，过昨高成立。"
        )
    else:
        state = "mixed"
        note = (
            f"【中间态】{ma5_note} 20 根斜率 {ma['slope20']:+.1f}%、近 20 根 {ma['above']} 根收在线上"
            f"—— 既非刚收复，也没有一条均线达到沿线上行。"
        )
    # ★ 统一口径：`line*` 系列 = **被选中的那条线**（line_ride 时 = 回踩锚；new_high 时 =
    #   最近却仍够不着的候选线，仅供报告说明；其余态回落 MA5）。读取方（报告 / 改道 /
    #   t0_held_for_ride）一律用 `line*`，不要再取 `ma5`。
    #   `above20` / `bounce20` / `ma5*` 保留 MA5 口径，勿改语义（历史字段）。
    _pick = chosen or far or ma
    _d_close = closes[i] - _pick["level"]
    return {
        "state": state,
        "anchor": (chosen_key or far_key) if (chosen or far) else "ma5",
        "line": round(_pick["level"], 2),
        "line_label": labels[chosen_key or far_key] if (chosen or far) else labels["ma5"],
        "frame": frame if frame in RIDE_FRAME_NAMES else "day",
        "line_slope20_pct": round(_pick["slope20"], 2),
        "line_above20": _pick["above"],
        "line_bounce20": _pick["bounce"],
        "line_dist_pct": round(_d_close / _pick["level"] * 100, 2),
        "line_dist_atr": round(_d_close / atr_v, 2) if atr_v and atr_v > 0 else None,
        "anchor_max_atr": MA_RIDE_ANCHOR_MAX_ATR,
        "ma5_slope20_pct": round(ma["slope20"], 2),
        "ma5_slope5_pct": round(slope5, 2) if slope5 is not None else None,
        "above20": ma["above"],
        "bounce20": ma["bounce"],
        "ride10": ride10,
        "dist_ma5_pct": round(ma["dist_pct"], 2),
        "ma5": round(ma["level"], 2),
        "prefer": "line_pullback" if state == "line_ride" else "breakout",
        "note": note,
    }


def long_upper_shadow(bar):
    """★ 长上影判定（2026-10-22 老罗定）：出水芙蓉(T0) 的 D0 若冲高后被砸回、留长上影，
    说明上方抛压重、突破未遂，**不算数**。

    蜡烛图标准「长上影线」定义（实体为参照，避免被绝对价位/振幅误导）：
      upper = high - max(open, close)   # 上影线长度（收盘上方到最高）
      body  = |close - open|
    长上影 ⟺ upper >= 2 × body        （上影至少是实体两倍长）
      · 十字星特例（body≈0）：上影 >= 0.5 × 振幅 即判（无实体也要拦）
    ⚠ 与「昨高 = 最高价（含上影）」不冲突：那条定的是**次日触发价**，本谓词定的是
      「D0 本身够不够干净」——两件事。
    """
    o, h, l, c = bar.get("o"), bar.get("h"), bar.get("l"), bar.get("c")
    if h is None or o is None or c is None:
        return False
    body = abs(c - o)
    rng = (h - l) if (l is not None and h > l) else 0.0
    up = h - max(o, c)
    if body > 1e-9:
        return up >= 2.0 * body
    return rng > 0 and up >= 0.5 * rng


def ma_reclaim_break(bars, ev, atr_v, last_c, res_win=25):
    """★ T0 买法：均线收复后「过昨高」买（2026-09-20 用户定稿，优先级高于 T1 买突破）。

    用户自研战法，八个实证案例（均为真实走势）：
      赛分科技 688758 2026-09-15 信号 → 09-16 过昨高买
      纳微科技 688690 2026-09-08 信号 → 09-09 过昨高买（→ 9/18 收 47.20）
      康龙化成 300759 2026-08-04 信号 → 08-05 过昨高 / 08-06 回踩买（用户实盘买 40 卖 47）
              ⚠ 2026-09-20 用户澄清：「康龙这个买法买的是**缩量回踩**，不用纠结锚」
                 —— 康龙这道单属于「缩量回踩」体系，**不是** T0 过昨高体系。
                 故「康龙 42.66 的锚归属」不是待办，无需再审。
                 列在 T0 案例里只是因为 08-04 那天形态同时满足 T0 的判据。
      东富龙   300171 2026-09-17 信号 → 09-18 过昨高（演示，用户未入场）
      成都先导 688222 2026-09-16 信号 → 09-17 过昨高 37.19 买 → 09-18 收 +7.48%
      科泰电源 300153 2026-09-16 信号 → 09-17 **跳空高开直接买 26.01** → 09-18 收 +11.38%
              ★ 八案例中唯一「D1 开盘已在触发价之上」的样本（开盘买，无需等触发）
              ★ 也是唯一 ma_aligned=True（均线多头排列）的样本
              ★ 实体/ATR 仅 0.72x（很弱的小阳）照样成立 → **实体大小不是判据**
      浩瀚深度 688292 2026-09-16 信号 → 09-17 过昨高 18.50 买 → **09-18 收 23.02 = +20.02%（科创板 20cm 涨停）**
              ★ 最极致的一个：触发价 18.50 → 止损 18.24 只差 0.26（1.41%），两天走 +24.43% = **17.38R**
              ★ D0 涨幅仅 +0.66%（几乎平盘）却成立 → **再次证明「大阳」不是必要条件**
              ★ 平台度 100%、收盘位 94% —— 真正的判据是「贴着平台沿收强」
              ★ 用户自述是「回踩收绿跌回收盘价买 19.18」→ 实测那是**次优价**：
                比触发价 18.50 贵 +3.68%，R 从 17.38 掉到 4.09。**P1 触发价才是最优入场**。
      超频三   300647 2026-09-23 信号 → 09-24 过昨高 8.78 才买（用户 09-24 定为正确案例）
              D0 收 8.55，ATR14 0.492，止损锚 MA5 8.29（风险 5.58%），阻力 8.97（09-02）距墙 4.91%（半路）
              D1 开盘 8.67（昨收 +1.40%，落在 +1%~+3%「只挂不追」），低于触发价 8.78 → **集合竞价进场不合格**
              盘中最高 9.84 已过 8.78，低点 8.48 未打到止损 8.29。早盘约 10:01 现价 9.72（相对触发 +1.9R）
              ★ 高开但开盘仍在触发价下方 ≠ 开盘买。当日未收盘，只存执行对错，不把浮盈写成已落袋。
      美股 AI 制药共振 TEM / SDGR / ILMN（2026-09-14~15 同日给信号，用户未买到）
      ── 反面案例 ──
      联瑞新材 688300 2026-08-28 被平台度闸门拦下（见下 ①-B）

      ── ★ 港股（2026-09-20 用户提出，**最重要的「重复信号」样本**）───────────
      联想集团 00992.HK —— 同一条规则、同一只票、相隔 15 个交易日给出**两次**信号，
      第一次被扫、第二次吃到整段主升浪。**这是"一次成功不了得来几次"的实证**：

        · 第一次 D0=07-09  C24.040 (+7.71%)  mode=downtrend_tl_break  平台度 84%
          触发 24.30 / 止损 23.27（实体中点）/ 计划风险 4.24%
          D1=07-10 **跳空 +8.82%**（开 26.160 vs 昨收 24.040）→ 按规则用**开盘价 26.160** 入场
          ⇒ 止损距入场 = **11.05%**，1R = 2.890 元
          D1 当天从开盘往下杀 −6.57%，**07-13 一根 −4.82% 直接扫掉** → **−1.00R**

        · 第二次 D0=07-31  C23.860 (+9.75%)  mode=ma_reclaim_break     平台度 96%
          触发 24.32 / 止损 23.68（实体中点）/ 计划风险 2.63%
          D1=08-03 **平开**（开 23.880，+0.08%）→ 挂触发价成交在 **24.320**
          ⇒ 止损距入场 = **2.63%**，1R = 0.640 元（只有第一次的 22%）
          D1 日内最大回撤仅 −1.34% → 止损纹丝不动
          持有 30 根：**+32.15% = +12.22R**（峰值 08-14 达 **+18.50R**），
          含 **08-13 +20.18%**（29.040 → 34.900，量能 3.9 倍）

        ⇒ **两次合计 +11.22R。** 若因第一次被扫就放弃这只票/这条规则，
          第二次那 +12.22R 整段拿不到。

      ★★ 机制（本案例最重要的产出）：**跳空把入场价推高，止损线却不动**
         两次的触发价（24.30 / 24.32）与止损锚（都是实体中点）几乎一样，
         差别**全在 D1 怎么开盘**：
           · 07-09 跳空 +8.82% → 入场被抬到 26.160 → 1R 从计划的 3.20%
             被撑大到 **11.05%（4.20 倍）** → 同一条止损线从「保险」变成「随手被扫」
           · 07-31 平开 +0.08% → 入场就在触发价上 → 1R 保持 **2.63%**
         ⇒ **「挂触发价等触发」永远优于「跳空后追开盘价」**
           —— 与浩瀚深度案例（17.38R vs 4.09R）是同一个结论的再次验证。

      ★ 事前唯一可见的差异（**只能当人工复核项，不可写成硬闸门**）：
        **D0-1 的形态** —— 07-09 前面是 07-08 +6.90%（**连续第二天大涨**，
        两天累涨 15.1% = 情绪透支，D1 高开就是最后一口气）；
        07-31 前面是 07-30 −5.40% 且**收在振幅下沿 22%**（刚被砸过洗过，
        07-31 的 +9.75% 是「调整后第一根放量长阳」= 重新启动）。
        ⚠ 此模式在 8 个正案例里**无一致性证据** → 不设阈值、只提示人工复核。

      ★ 港股数据通道（**引擎目前不支持**）：`fetch_us` 对港股代码三源全失败；
        东财 `push2his` 港股（`secid=116.00992`）可用但**易触发限流 RemoteDisconnected**；
        新浪港股返回 `Service not valid`；Yahoo 隧道 502。
        **可用源 = 腾讯 `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00992,day,,,320,qfq`**
        （返回 `data.hk00992.qfqday|day`，字段顺序 日期/开/收/高/低/量）。

    ── ★★ 八案例的共性提炼（2026-09-20，这是规则的真正内核）──────
    八案例的「实体/ATR」从 **0.22x 到 2.43x**、「D0 涨幅」从 **+0.66% 到 +14.05%**，
    跨度极大 → **「大阳线」不是判据**，D0 是平盘小阳（浩瀚 +0.66%）照样成立。
    真正一致的只有三条：
      ① 收盘站上全部均线（八案例全中）
      ② 平台度 ≥50%（实测 60%~100%，反面案例联瑞仅 44%）
      ③ **收盘位置在当日振幅高位**（八案例除赛分 41% 外全部 ≥61%，
         浩瀚 94% / 科泰 90% / 成都 90% / 纳微 91%）
    ⇒ **内核 = 「贴着平台沿、收在当日最高附近」**，而不是「涨得多」。
       涨得多（成都 +14%）与涨得少（浩瀚 +0.66%）都能成立，
       因为两者都是「收盘贴在平台沿上、没有上影抛压」。

    ── 判据（2026-09-20 定稿）────────────────────────────────────────
    D0（信号日）：
      ① 收盘站上 **MA5、MA10、MA20 全部三条**
         ★ 用户定：「不做均线下方的股票」—— 均线下方=还有套牢盘压着，压力更大。
         实测（23 只 A 股全历史，P1 口径）：≥2 条 → 胜率 32.4% / 硬止损 12.7%；
         全部三条 → 胜率 37.2% / 硬止损 9.9%。C/D/E（加 MA60/120/250）无进一步改善。
         ★ 2026-09-20 用户再次强调：「收盘价格要站上所有均线，**跟排列无关**」
           —— 只判「站上/未站上」，MA5>MA10>MA20 的多头排列**不作条件**。
      ② 上方有阻力位：resistance = 近 res_win 根最高价（不含当日）
         要求 resistance >= D0.close（在上方）
         且 (resistance - D0.close)/D0.close <= 板块涨停上限
           主板（60/00 开头） 10% ／ 创业板(30)、科创板(68) 20%
         ★ 用户定：「0-20%，当然低一些更好」。实测**越贴墙越好**：
           0~2%（贴墙）  胜率 50.0% 均R +0.80 收益 +2.08% 硬止损  5.3%
           2~10%（半路） 胜率 29.1% 均R -0.05 收益 -0.21% 硬止损 12.6%
           → 故输出按距离分档标注，贴墙者标 T0-primary。
         ★ 2026-09-20 窗口 20 → **25** 根：成都先导 688222 的锚 41.78 在 08-13，
           距 09-16 信号日为 **24 个交易根**，20 根窗口刚好切掉它，引擎误抓 08-20 的
           40.57。25 根即可覆盖。用户原话「60根太多了」→ 仍未回到 60。

    D1（次日）：
      ★★ 「昨高」= **D0 的最高价 `D0.high`（含上影线插针）**，不是 D0 收盘价。
         （2026-09-20 用户提问「昨高指的是收盘价还是最高价」→ 已定稿为**最高价**。）
         判据也一致：P1 分支是 `D1.high > D0.high`，全程比的是 high，不是 close。
         为何必须是最高价：突破的定义是「越过昨天全部成交的价位」，
         D0 的上影线里挂着真实抛压；用收盘价当触发线等于把 2/3 的墙拆掉。
         实证七案例（`_yesterday_high.txt`）——若误用昨收，触发价会**全线大幅下移**：
           浩瀚 18.50 → 18.43（−0.38%）｜ 科泰 25.58 → 25.44（−0.55%）
           纳微 41.87 → 41.40（−1.12%）｜ 康龙 40.43 → 39.92（−1.26%）
           成都 37.19 → 36.62（−1.53%）｜ 赛分 29.02 → 28.30（**−2.48%**）
           东富龙 14.79 → 14.36（**−2.91%**）
         ⇒ 误用昨收 = 提前买入 = D0 那根上影线的抛压还没被消化就进场。
      P1 过昨高买   D1.high > D0.high  →  entry = max(D1.open, D0.high)
                    ★ 用户定：「不是开盘过高，而是次日任意时点过高都买」
                    开盘已过高则用开盘价，否则用触发价 D0.high（盯盘挂单）
      P3 尾盘买     D1.high <= D0.high →  entry = D1.close（尾盘定夺，破位不买）
                    ★ 用户定：「越不过昨日高点代表今天调整预期…尾盘买是最佳选择，破位就不买了」
                    ★ 注意 P3 的入场价是 **D1 收盘**，那是「没追到时的补救价」，
                      不是把「昨高」定义成收盘价 —— 两个 close 是不同的东西，别混。

    止损锚 ★ 2026-09-20 口径扩展（用户定：「取全部锚中离触发价最近」）：
      候选 = { MA5, MA10, MA20, **突破日均K** 实体中点 (o+c)/2, 突破日低点,
               **触发日前一根K低点** }
      取 **低于触发价且离触发价最近** 的一条。
      ★★ 2026-09-23 新增第 6 条（东微半导 688261 案例，用户定「修」）：
        前五条在 `kanchor_back ≥ 1` 时**全部落在突破日那根或均线上**，
        离触发价可能极远（东微：突破日 09-17 低点 67.41 / MA5 75.68，
        D0 触发 80.79 ⇒ 最近的 MA5 风险 **6.33%**、R→近端墙仅 **0.78**）
        ⇒ 报告给出「形式合规、实际不可执行」的 T0 方案。
        而突破前**最后一道支撑**其实是 D0（触发日前一根 K）的低点
        （东微 09-22 低 78.27，与 09-21 低 78.09 构成双底带；跌破＝突破失败）
        ⇒ 补入后同一张票：每股风险 2.52（3.12%）、R→84.79 = **1.59**，**变成可执行**。
        ⚠ 噪声带兜底：D0 低点离触发价 < `NOISE_ROOM_ATR`×ATR（一次正常波动即扫掉）时
          不纳入候选、回落到原五条，避免把止损设进噪声里。
        ⚠ `kanchor_back == 0`（当日即突破日）不加：那时 D0.low 与「大阳低点」同值，
          加了也是重复 ⇒ **八案例回归逐字不变**。
      ★★ 2026-09-20 二次修正（德邦科技 688035 案例，用户定）：
        K 线锚的**取K对象**从「最后一根 bars[-1]」改为「**最近的突破均线的日K**」
        （= 当前「收盘站上全部均线」连续段的启动根，见 `find_ma_reclaim_bar`）。
        理由：德邦 9-16 是真突破日（实体 1.39×ATR），9-17/9-18 只是跟涨，
        9-18 实体仅 0.11×ATR → 它的中点 78.23 距收盘只 0.33%，**既不是止损也不是低成本买点**。
        用户原话：「9-18 这么小的 K 线实体，为啥要取它的中点，当然是取 9-16 的中点，
        应该找最近的突破均线的日K。」「能买的低成本当然比追着买要强。」
        ⚠ 八案例（赛分/纳微/成都/科泰/浩瀚/东富龙/康龙）信号日**当天即突破日**，
           `back == 0` → 输出与旧口径逐字相同，不受影响。
      ── 为什么加入 K 线锚 ──
      成都先导 09-16 是一根 +14.05% 的大阳，把 MA5/MA10 远远甩在下方：
        MA20 33.26（风险 10.57%）< MA5 32.60（12.34%）< MA10 32.33（13.07%）
      均线锚全部偏宽、且被「>8% 做不了」闸门拦下。而 **D0 实体中点 34.40 只有 7.50%**：
        → 大阳的实体中点 = 「获利盘兑现压力」的分界，是比均线更贴切的结构锚。
      ── 为什么旧口径排除 MA5 而现在放开 ──
      旧注释说「MA5 长期贴价，必落在 0.25×ATR 噪声带内」。但在**大阳突破日**，
      恰恰相反：MA5 被大阳拉高后反而**离得远**，而它的方向仍是「最贴近价格」。
      以「离触发价最近」这一条单一规则统一处理，不再对 MA5 做先验排除
      —— 噪声带风险由 `NOISE_ROOM_ATR` 检查在更上层兜底。

    ── 为什么是 T0（用户 2026-09-20 定级）────────────────────────────
    与 T1「买突破」的区别：T1 在**位已破之后**追；本 setup 在**位未破之前**、均线已
    收复、贴着墙蓄势时进场。同一道墙，买点低一截、止损窄一截 → 盈亏比更高。
    即用户最早那条「预判埋伏优于顶着买」的同一逻辑，但锚更明确（昨日高点 + 前方阻力位）。
    执行提示：P1 触发价在现价上方，用户券商无 buy-stop/条件单 → **需盯盘手动触发**；
              P3 买点在下方 → 可预挂限价。两者用户都能执行（自述「我会盯盘，做好战术就行」）。

    ── ⚠️ 七案例 vs 全样本回测的背离（2026-09-20 实测，务必记住）──────
    976 笔 T0 成交样本分档（越界即止，20 根后收盘计浮盈，R 截断到 [-1,+5]）：
      D0 实体/ATR  0.7~1.0x（科泰地带）n=120 被扫 83.3% 均R **-0.16**
                   1.5~2.5x           n= 38 被扫 73.7% 均R **+0.24**
      单股风险     0~2%（赛分地带）   n=432 被扫 95.8% 均R **-0.75**
                   5~8%               n= 67 被扫 68.7% 均R **+0.24**
      D0 振幅      3~5%（科泰地带）   n=373 被扫 93.0% 均R **-0.63**
    「科泰特征」严格匹配样本 n=28 → 被扫 92.9%、均R **-0.57**，但它实际走出 +11.38%。
    ⇒ **两级推论（不可混淆）**：
       ① 对选股层：用户收益**不是**来自这些技术参数，而来自基本面+板块+题材筛选
          —— 这正是无选股层回测缺的那一层，**回测系统性低估用户**。
       ② 对参数调优：**禁止**照这批数据改规则（加实体门槛/放宽止损会得到另一个系统）。
          真正常态要盯的判据是 **止损不要太窄**（0~2% 被扫 95.8%），
          但对策是**主动放弃太窄的单子**，不是把止损改宽。
    """
    if not bars or len(bars) < 25 or not atr_v or atr_v <= 0 or last_c is None:
        return None

    closes = [b["c"] for b in bars]
    ma5, ma10, ma20 = sma(closes, 5), sma(closes, 10), sma(closes, 20)
    if ma5 is None or ma10 is None or ma20 is None:
        return None
    # ① 全部三条均线之上（用户定：不做均线下方的股票）
    #    ★ 2026-11-19 老罗定「即将满足也是满足」：改用 stands_above 带 0.5% 临界容差。
    #    临界差≤0.5% 视为站上（TENB 44.68 vs MA20 44.87 差0.43%、RPD 差0.39% 均放行）。
    #    回测 bt_tolerance_all_modes_20261119.py：临界态 T+5 −0.34% 不劣于满足态 −0.53%。
    if not (stands_above(last_c, ma5) and stands_above(last_c, ma10) and stands_above(last_c, ma20)):
        return None
    # ①-B ★ D0 必须**当日收涨**（2026-10-19 老罗纠错，C 口径）：
    #   出水芙蓉的形态本义是「一根 K 线从均线纠缠里**向上探出**」（README
    #   §七种买法 第 0 条）——**判的是「这一天有没有真正往上走一截」，不是 K 线颜色**。
    #   此前只判「收盘站上三均线」不判当日涨跌 ⇒ 全市场扫描 34 只里 10 只当日是
    #   下跌的（世龙实业 −5.49%、惠天热电 −3.59%、华阳新材 −1.92%、韶能股份
    #   −1.51%、中国中车 −0.93%…）被误挂成 T0，老罗当场指出判断错误。
    #
    #   ⚠ 为什么用「收涨」而不用「实体阳线」（c > o）—— 后者会误杀「高开大涨
    #   后收在开盘下方」的真案例：中科飞测 688361 2026-06-12 收 226.45 < 开
    #   230.01（阴线），但**相对昨收 +6.43%**（212.76 → 226.45），这正是
    #   「向上探出」；它的 245.00 当日高点即 T0 次日要过的触发价。该案例由
    #   tests/entry/test_momentum_follow.py 守护，抽掉它就倒。
    #   ⚠ 与「实体大小不是判据」「大阳不是必要条件」同样不冲突：那两条放宽的
    #     是**幅度**，本条定的是**方向**（当日必须往上），二者不同维度。
    #   ⇒ C 口径实测：34 只 → 保留 24 只（10 只下跌票全剔除），且误杀数 0。
    if len(bars) >= 2 and bars[-1]["c"] <= bars[-2]["c"]:
        return None

    # ①-C ★ 长上影剔除（2026-10-22 老罗定）：出水芙蓉本义是「收盘贴在平台沿、没有上影抛压」，
    #   D0 冲高后被砸回留长上影 = 突破未遂，不算数。判定见 long_upper_shadow()。
    #   ⚠ 守护：中科飞测 688361 2026-06-15（D0 close_pos 0.94、up/body 0.10）仍保留，
    #     只剔真正长上影的 D0。
    if long_upper_shadow(bars[-1]):
        return None

    # ② 阻力位 ★ 2026-09-20 双锚并列，**取更高者**（用户定）：
    #   锚1 = 近 res_win 根最高价（不含当日）—— 纯最高，含长上影插针
    #   锚2 = 同窗口内的**枢轴高**（左右各 2 根都低于它）中 ≥ 收盘价 的**最高**那个
    #   两者通常是**同一个日线平台上的两个测点** → 平台沿 = **更高者**。
    #   ── 为什么不是「取近者」（我 2026-09-20 一度按取近者实现，被用户纠正）──
    #   取近者会把「平台内一个较低的次级高点」当成墙，等于把墙画低了：
    #     康龙 08-04：枢轴高 40.96 vs 窗口最高 42.00 —— 两者同属 7~8 月那个平台，
    #     墙是 42.00（用户实盘认的锚），不是 40.96。
    #     赛分 09-15：枢轴高 28.33 vs 窗口最高 31.97 —— 同属平台，墙应取更高者。
    #   用户原话：「这两个高点应该取更高者，因为都是属于同一个日线平台」。
    #   ⇒ 取更高者同时解决两件事：① 不把墙画低（赔率不虚高）；
    #     ② 长上影插针若确实是平台的一部分，也自然被包含进来。
    seg = bars[-(res_win + 1):-1] if len(bars) >= res_win + 1 else bars[:-1]
    if not seg:
        return None
    res_i = max(range(len(seg)), key=lambda k: seg[k]["h"])
    res_max = seg[res_i]["h"]                 # 锚1：窗口内最高
    res_max_from = seg[res_i]["d"]

    # 锚2：枢轴高（左右各 2 根都 <= 它），取 >= last_c 的**最高**者
    _ph = []
    for _i in range(2, len(seg) - 2):
        _b = seg[_i]
        _okl = (seg[_i - 1]["h"] <= _b["h"] and seg[_i - 2]["h"] <= _b["h"])
        _okr = (seg[_i + 1]["h"] <= _b["h"] and seg[_i + 2]["h"] <= _b["h"])
        if _okl and _okr and _b["h"] >= last_c:
            _ph.append((_b["h"], _b["d"]))
    res_piv = res_piv_from = None
    if _ph:
        _ph.sort(key=lambda x: x[0])
        res_piv, res_piv_from = _ph[-1]        # 最高者

    # 两者取**更高者**作主锚（同一平台 → 平台沿是高那个）
    if res_piv is not None and res_piv > res_max:
        resistance, res_from, res_kind = res_piv, res_piv_from, "枢轴高"
        resistance_alt, resistance_alt_from = res_max, res_max_from
    else:
        resistance, res_from, res_kind = res_max, res_max_from, "窗口最高"
        resistance_alt, resistance_alt_from = (res_piv, res_piv_from) if res_piv is not None else (None, None)

    if resistance < last_c:
        return None
    # ③ ★ 2026-09-20 新增「左侧必须有锚（平台成形）」闸门 —— 用户定
    #   用户原话（联瑞新材 688300 案例）：
    #     「联瑞新材要看大阳线次日入场那一天左侧的锚，**根本就没有锚啊，平台都没有形成**，
    #       最高都跑到 297.31 了，这种肯定不能做了」
    #   背景：联瑞 08-27 是一根 +20% 涨停大阳（收 186.24），08-28/08-31 连续 PASS 全部均线，
    #     但**左侧是 6 月 297.31 崩塌到 8-03 的 98.78（−66.8%）后的报复性反弹**，
    #     08-28 当日已冲到左侧 25 根最高之上（距最高 −1.9%），头上没有任何可参照的阻力位
    #     —— 所谓「阻力位 202.88」是它自己那根反弹的高点，不是左侧的墙。
    #   ── 本质：T0 需要「左侧平台 → 前方前高 → 次日过昨高」三段结构 ──
    #     联瑞缺第一段（左侧无平台）。用户第 4 条原理：「这个规则成立的前提是买突破的前置
    #     setup，否则任意一个站上所有均线我都去试，没有意义」——联瑞就是那个反例。
    #   ── 判据：平台度 = 窗口内收盘落在「中位价 ±10%」的根数占比 ──
    #     实测六案例（`_plat2.txt`）：
    #       赛分 100% / 东富龙 100% / 纳微 76% / 成都先导 72% / 康龙 60%  ← 五个正案例
    #       联瑞 44%                                                  ← 用户判「不能做」
    #     阈值 **50%**（用户定）：高于联瑞 44%、低于正案例最低 60%，留余量。
    #   ── 与「距最高」的关系 ──
    #     联瑞距窗口最高 −1.9%（已冲出左侧区间）；五个正案例 +5.2%~+14.1%（头上有墙）。
    #     平台度已能区分两者，故「距最高 > 0」不单独设闸门，仅记录 `above_range` 供复盘。
    _seg33 = seg
    _cs33 = sorted(b["c"] for b in _seg33)
    _mid33 = _cs33[len(_cs33) // 2]
    _plat_deg = (sum(1 for b in _seg33 if abs(b["c"] - _mid33) / _mid33 <= 0.10)
                 / len(_seg33) * 100)
    _hi33 = max(b["h"] for b in _seg33)
    _above_range = last_c > _hi33          # 价格已冲出左侧窗口区间
    if _plat_deg < 50.0:
        return None

    gap_pct = (resistance - last_c) / last_c * 100
    # 板块涨跌幅上限：主板 10% / 创业板(30)、科创板(68) 20% / 北交所 30%。
    # 优先取 ev 里的 ticker（build_ev 调用方注入）；取不到再退回振幅推断。
    _tk = str(ev.get("ticker") or ev.get("symbol") or ev.get("code") or "")
    # ★ 市场判据（2026-09-20 新增，用于 note 的「尾盘」措辞分支）：
    #   A 股 6 位纯数字 → 有尾盘（14:57 集合竞价前定夺）
    #   美股/港股 → 无「尾盘 14:57」概念，措辞改为「收盘前定夺（ET 15:45–16:00）」
    #   ⚠ 用户 2026-09-20 已定：美股不做盘中盯守（致富证券无 buy-stop，且盘中在北京深夜），
    #     故美股措辞必须避免让人误以为要「守着盘到尾盘」。
    _is_cn = bool(re.fullmatch(r"\d{6}", _tk.strip())) if _tk.strip() else None
    if _tk:
        _c6 = _tk[-6:] if len(_tk) >= 6 else _tk
        cap = board_gap_cap_pct(_c6)
        board_src = f"code:{_c6}"
    else:
        cap = 20.0 if _is_dual_crea(bars) else 10.0
        board_src = "振幅推断"
    if gap_pct > cap:
        return None

    # D1 尚未发生 —— 本函数在 D0 收盘时给「次日执行方案」
    d0 = bars[-1]
    trigger = round(d0["h"], 2)          # ★ 触发价 = 昨日**最高价**（不是收盘价，2026-09-20 定稿）

    # 止损锚 ★ 2026-09-20 口径扩展（用户定：「取全部锚中离触发价最近」）：
    #   候选 = { MA5, MA10, MA20, D0 实体中点, D0.low }
    #   取「低于触发价且离触发价最近」的一条。
    #   ── 旧口径只取 MA10/MA20 且排除 MA5，在大阳突破日会失效 ──
    #   成都先导 09-16（+14.05% 大阳）实测：
    #     MA20 33.26（风险10.57%）< MA5 32.60（12.34%）< MA10 32.33（13.07%）
    #     → 均线锚全部偏宽（大阳把均线甩在下方），被 >8% 闸门拦下；
    #     而 **D0 实体中点 34.40 只有 7.50%**，是「获利盘兑现压力」的分界，更贴切。
    #   ── 为什么放开 MA5 ──
    #   旧注释称「MA5 长期贴价必落噪声带内」，但**在大阳日恰好相反**：MA5 被拉高后
    #   反而离得远。统一用「离触发价最近」单一规则处理，不再对 MA5 先验排除；
    #   噪声带风险由上层 `NOISE_ROOM_ATR` 检查兜底。
    # ★★ K 线锚取「**最近的突破均线的日K**」（2026-09-20 用户定，德邦科技 688035 案例）
    #   原实现无条件用 `bars[-1]`，当突破日之后又走 1~2 根**小实体**时，
    #   最后一根的中点会贴在收盘价上（德邦 9-18 实体仅 0.11×ATR → 中点 78.23
    #   vs 收 78.49，只差 0.33%）—— 既不是有意义的止损，也不是「低成本」买点。
    #   改为锚定「把股价拉上全部均线的那根」（德邦 9-16，实体 1.39×ATR）。
    #   `back == 0`（最后一根即突破日）时行为与旧实现**逐字相同**，八案例不受影响。
    _kb_i = find_ma_reclaim_bar(bars)
    kb = bars[_kb_i] if _kb_i is not None else d0
    kb_back = (len(bars) - 1 - _kb_i) if _kb_i is not None else 0
    st = None
    st_name = None
    _mid = (kb["o"] + kb["c"]) / 2.0
    _mid_nm = "实体中点" if kb_back == 0 else "突破日实体中点"
    _low_nm = "大阳低点" if kb_back == 0 else "突破日低点"
    _body_atr_kb = abs(kb["c"] - kb["o"]) / atr_v if atr_v else None
    _cands = [("MA5", ma5), ("MA10", ma10), ("MA20", ma20),
              (_mid_nm, _mid), (_low_nm, kb["l"])]
    # ★★ 第 6 条候选「触发日前一根K低点」（2026-09-23 新增，东微半导 688261）：
    #   触发日 = D1（次日），「触发日前一根 K」= D0 = bars[-1]。
    #   前五条在 kanchor_back ≥ 1 时全落在突破日那根或均线上，离触发价可能极远
    #   （东微：MA5 75.68 ⇒ 风险 6.33%、R→墙 0.78 = 不可执行），而真正「突破前
    #   最后的支撑」是 D0 低点 78.27（与 09-21 低 78.09 构成双底带）⇒ 补入后
    #   风险降到 3.12%、R→84.79 = 1.59，T0 从「形式合规」变成「可执行」。
    #   ⚠ 两道护栏（都不改变 kanchor_back == 0 的输出）：
    #     ① 只在 kb_back ≥ 1 时补入 —— back == 0 时 D0.low 与「大阳低点」同值；
    #     ② D0 低点离触发价不足 NOISE_ROOM_ATR×ATR 时**不补**（那是一次正常波动
    #        就能扫掉的噪声带止损），回落到原五条。
    _pk_low = d0.get("l")
    _pk_low_atr = None
    _pk_low_skip = None
    if kb_back >= 1 and atr_v and _pk_low is not None:
        _pk_low_atr = round((trigger - _pk_low) / atr_v, 2)
        if (trigger - _pk_low) / atr_v >= NOISE_ROOM_ATR:
            _cands.append(("触发日前一根K低点", _pk_low))
        else:
            _pk_low_skip = ("D0 低点 %s 距触发价仅 %s×ATR（< %s 噪声带）⇒ 不纳入候选"
                            % (round(_pk_low, 2), _pk_low_atr, NOISE_ROOM_ATR))
    for _nm, v in _cands:
        if v is None or v >= trigger:
            continue
        if st is None or v > st:
            st, st_name = v, _nm
    if st is None:
        return None
    _pk_low_used = (st_name == "触发日前一根K低点")
    hard = round(st, 2)
    risk_pct_v = (trigger - hard) / trigger * 100
    # 风险闸门：超 8% 的止损在小账户上做不了仓位管理（用户「小亏」框架）。
    # 保留信号但标注超限，由消费方决定半仓/放弃 —— 不静默丢弃。
    risk_over = risk_pct_v > 8.0

    # 分档：贴墙(≤2%) / 半路(>2%)
    close_to_wall = gap_pct <= 2.0
    tier = "T0" if close_to_wall else "T0"
    grade = "贴墙" if close_to_wall else "半路"
    dist_atr = (resistance - last_c) / atr_v
    # ★ 2026-09-23：**近端阻力位赔率**（T0 是趋势单、不设固定目标，但这个数才是
    #   「这单能不能做」的判据 —— 用户口径 R≥1.5）。之前只有矩阵按「远端墙」算的
    #   R，与近端墙差一个数量级，导致决策全靠手算。东微实测：锚 MA5 75.68 ⇒ 0.78
    #   （不可执行）；换锚 D0 低点 78.27 ⇒ 1.59（可执行）。显式给出，不让人手算。
    #   ★ 2026-09-23 口径修：墙必须相对 **trigger** 找，不能沿用「相对收盘价」的 resistance
    #   —— 否则 D0 创窗口新高时 R 会算成负数（德邦 85.5 vs 86.0 ⇒ −0.11 ⇒ 误判「不可做」）。
    #   详见 `_near_wall_above()` 的 docstring。
    _nw_price, _nw_from, _nw_kind, _nw_ext = resistance, res_from, res_kind, False
    if _nw_price < trigger:
        _nw = _near_wall_above(bars, trigger)
        if _nw is not None:
            _nw_price, _nw_from, _nw_kind, _nw_ext = _nw[0], _nw[1], "顺延枢轴高", True
    _rr_nw = (round((_nw_price - trigger) / (trigger - hard), 2)
              if trigger > hard else None)

    # ── ★ 2026-09-29 方案 A：T0 双目标 + 期望值判据 ────────────────────
    # 旧判据「rr_near_wall >= 1.5」的问题（回测 20,541 个信号实测）：
    #   贴墙组合格率 **10.6%** vs 半路 48.8% —— 而贴墙是用户定的优选，
    #   且实测「墙被吃掉」概率贴墙 **87.9%** > 半路 64.2%。
    #   ⇒ 用「离墙最近」当优点，同时又用「离墙近 ⇒ R 小」当否决理由，自相矛盾。
    # 改法（三条）：
    #   ① near_wall 降级为**第一目标 / 减仓参考**（到达率 87.9%，很好用），
    #      不再当盈亏比天花板；
    #   ② 真正的持仓目标 = `target_ext`（能给 RR_GATE 的最近真阻力）；
    #   ③ 旧期望值 E = 近墙概率 × 远目标R − (1−P) 已停用：两个事件不是同一件事。
    _ext_price, _ext_from, _ext_open = _t0_ext_target(bars, trigger, hard, atr_v)
    _rr_ext = (round((_ext_price - trigger) / (trigger - hard), 2)
               if (_ext_price and trigger > hard) else None)
    # 远景不作买点依据 ⇒ 不给期望值（实测到目标率 0%、收益中位 −0.7%）
    _p_break = None if _ext_open else T0_P_BREAK.get(grade)
    # 近墙触达率不是远目标兑现率，不能再乘成准入期望。字段保留为空，避免旧消费方误用。
    _exp_r = None

    # 买点前置幅度：过昨高买 vs 现价
    prem_pct = (trigger - last_c) / last_c * 100

    exec_hint = (
        f"★ 需盯盘：触发价 {trigger} 在现价 {round(last_c, 2)} 上方 {prem_pct:.2f}%，"
        f"券商无 buy-stop/条件单，只能盘中手动打（A股 T+0 买入当日不可卖，"
        f"但 A 股本身 T+1 交割，买入即锁定至次日）"
    )

    # ★ 2026-09-24：「均线刚收复」还是「已沿五日线上升一段」—— 决定这一单该不该按
    #   T0 过昨高做（line_ride ⇒ 应改回踩**被选中的那条线**，可能是 EMA10/MA20）。
    #   见 `ma_ride_state()`。
    _ride = ma_ride_state(bars, atr_v)

    return {
        "setup_kind": "ma_reclaim_break",
        "mode": "ma_reclaim_break",
        "tier": tier,
        "priority": 1,
        "role": "primary_entry",
        "path": "B",
        "grade": grade,                    # 贴墙 / 半路
        "order": "buy-on-break",
        "level": trigger,                  # 触发价 = 昨日**最高价** D0.high
        "trigger": trigger,
        "hard_stop": hard,
        "risk_per_share": round(trigger - hard, 2),
        "risk_pct": round(risk_pct_v, 2),
        "risk_atr": round((trigger - hard) / atr_v, 2) if atr_v else None,
        "stop_anchor": st_name,
        # ★ K 线锚溯源（2026-09-20 新增）：K 线锚取自哪一根、距今几根、那根的实体有多大。
        #   消费方（报表/probe/复盘）据此判断「这个止损是不是贴在小实体上」。
        "kanchor_date": kb["d"],
        "kanchor_back": kb_back,
        "kanchor_mid": round(_mid, 2),
        "kanchor_low": round(kb["l"], 2),
        "kanchor_body_atr": round(_body_atr_kb, 2) if _body_atr_kb is not None else None,
        "last_bar_body_atr": round(abs(d0["c"] - d0["o"]) / atr_v, 2) if atr_v else None,
        # ★ 触发日前一根 K（D0）低点 —— 第 6 条止损锚候选的溯源（2026-09-23 新增）。
        #   消费方（报表/复盘）据此判断「这个追突破单的止损是不是贴住了突破前最后的支撑」。
        "prior_k_low": round(_pk_low, 2) if _pk_low is not None else None,
        "prior_k_low_atr": _pk_low_atr,
        "prior_k_low_used": _pk_low_used,
        "prior_k_low_skip": _pk_low_skip,
        "risk_over_limit": risk_over,
        "resistance": round(resistance, 2),
        "resistance_from": res_from,
        "resistance_kind": res_kind,          # 枢轴高 / 窗口最高（双锚取近者）
        # ★ 近端墙赔率（2026-09-23 新增）：锚定「上方第一道墙」而非 250 日远端墙。
        "near_wall": round(_nw_price, 2),
        # ★ 顺延留痕（2026-09-23 新增）：触发价之上窗口内无阻力时，已顺延到更长历史的枢轴高
        "near_wall_from": _nw_from,
        "near_wall_kind": _nw_kind,           # 枢轴高 / 窗口最高 / 顺延枢轴高
        "near_wall_extended": _nw_ext,
        "rr_near_wall": _rr_nw,
        # ★ 2026-09-29 方案 A：双目标 + 期望值判据
        #   rr_near_wall 是「第一道墙」的赔率 —— 到达率高（贴墙 87.9%/半路 64.2%），
        #   但贴墙时它就在头顶，R 天然小 ⇒ **只作减仓/移动止损参考，不作否决依据**。
        #   rr_ext 是「持仓目标」的赔率；expected_r 是准入判据（E>0 即可做）。
        "target_ext": _ext_price,
        "target_ext_from": _ext_from,
        "rr_ext": _rr_ext,
        "p_break": _p_break,
        "expected_r": _exp_r,
        "ext_space_open": _ext_open,
        "resistance_alt": round(resistance_alt, 2) if resistance_alt else None,
        "resistance_alt_from": resistance_alt_from,
        # ★ 左侧平台质量（2026-09-20 新增，联瑞新材案例）：< 50% 直接不出 T0
        "plateau_degree": round(_plat_deg, 1),
        "above_range": bool(_above_range),
        "dist_to_wall_pct": round(gap_pct, 2),
        "dist_to_wall_atr": round(dist_atr, 2),
        "board_cap_pct": cap,
        "board_src": board_src,
        # ★ 均线排列**不作闸门**（2026-09-20 用户定）：纳微 9-08 突破时均线也未走顺
        #   （MA10/MA20 仍纠缠），后面还调了几天，但不影响最终结果。仅记录供复盘。
        "ma_aligned": bool(ma5 > ma10 > ma20),
        # ★ 2026-09-24 新增：「均线刚收复」还是「已沿线上行一段」——见
        #   `ma_ride_state()` 的 docstring（旧「距 MA5 ≤4%」闸门已作废）。
        #   line_ride ⇒ 过昨高是趋势中段追高，首选应改回踩**被选中的那条线**。
        "ride_state": (_ride or {}).get("state"),
        "ride": _ride,
        "entry_redirect": (
            {
                "to": "line_pullback",
                "level": (_ride.get("line") if _ride.get("line") is not None
                          else _ride["ma5"]),
                "why": "line_ride 态下过昨高属趋势中段追高，实测均R 最差、"
                       "77% 被短均线锚扫掉",
                "alt": "若仍走 T0，须把硬止损锚换成更宽的「阳线下沿 / 大阳中点」",
            }
            if _ride and _ride.get("state") == "line_ride" else None
        ),
        # ★ 板块共振（用户 2026-09-20 指出：这是真正提高胜率的维度）：
        #   「对板块强度有要求，能提高胜率，大部分是同时启动的」。
        #   实证：TEM/SDGR/ILMN（AI制药）+ 赛分/纳微 于 2026-09-14~15 同日共振。
        #   引擎单票无法判定板块 —— 该字段由批处理层（watch_cn / scanner 聚合）注入，
        #   此处只占位，避免消费方 KeyError。
        "sector_resonance": None,
        "ma_state": {
            "ma5": round(ma5, 2), "ma10": round(ma10, 2), "ma20": round(ma20, 2),
        },
        "exec": exec_hint,
        # ★ 市场分支（2026-09-20 新增）：A 股才有「尾盘 14:57」；美股/港股措辞改写。
        #   且用户已定美股不做盘中盯守 → 明说「睡前挂单 / 次日补判」，不写「守到尾盘」。
        "alt_tail_entry": (
            {
                "condition": "D1.high <= D0.high（未过昨高）",
                "entry": "D1 收盘价（尾盘 14:57 定夺，破位不买）",
                "note": (
                    "越不过昨日高点 = 今日调整预期，尾盘买最佳，破位就不买。"
                    "买点在下方 → 可预挂限价单；无执行难度"
                ),
            }
            if _is_cn is not False else
            {
                "condition": "D1.high <= D0.high（未过昨高）",
                "entry": "D1 收盘价（收盘前定夺，破位不买）",
                "note": (
                    "越不过昨日高点 = 今日调整预期，收盘前买最佳，破位就不买。"
                    "★ 美股无「尾盘 14:57」概念，且盘中在北京深夜 → "
                    "按用户口径【不熬夜】：睡前把单子处理完，或只记录、次日按实际走势补判，"
                    "不做盘中盯守。"
                ),
            }
        ),
        "note": (
            f"【T0·均线收复+过昨高】站上全部均线（MA5 {round(ma5,2)} / "
            f"MA10 {round(ma10,2)} / MA20 {round(ma20,2)}），"
            f"上方阻力位 {round(resistance,2)}（{res_from}·{res_kind}）距收盘 "
            f"{gap_pct:.2f}%（{dist_atr:.2f}×ATR，{grade}）"
            + (f"，另锚 {round(resistance_alt,2)}（{resistance_alt_from}）"
               if resistance_alt else "")
            + f"，左侧平台度 {_plat_deg:.0f}%"
            + f"—— 距墙分档仅作**参考**（贴墙≤2% / 半路2~10% / 远端>10%）："
            f"用户五个实证案例的距墙为 5.2%~14.1%（多数在 10%~14%），"
            f"而无选股层的全样本回测里「半路」期望≈0 —— 差距来自板块/题材/基本面筛选，"
            f"故**不因距墙远而否定信号**，只标注位置供人工取舍。"
            f"次日过昨高 {trigger} 即买（开盘已过高用开盘价）；"
            + ("不过则尾盘定夺。" if _is_cn is not False else
               "不过则【收盘前定夺】（美股无尾盘 14:57；按用户口径不熬夜——"
               "睡前处理完或次日补判）。")
            + f"止损锚 {st_name} {hard}"
            f"（风险 {risk_pct_v:.2f}%"
            + (f"，R→近端墙 {round(_nw_price, 2)} = {_rr_nw:.2f}"
               + (f"（触发价之上窗口内无阻力，已顺延至 {_nw_from} 枢轴）"
                  if _nw_ext else "")
               if _rr_nw is not None else "")
            + "）。"
            # ★ 2026-09-29 方案 A：双目标 —— 第一目标(近端墙)作减仓参考，
            #   持仓目标取能给 R>=1.5 的真阻力，判据用期望值 E。
            + (f" ★双目标：第一目标(减仓参考) {round(_nw_price, 2)}"
               f" R={_rr_nw:.2f}"
               f"／持仓目标 {_ext_price}"
               + (f"（{_ext_from}）" if _ext_from else "")
               + (f" R={_rr_ext:.2f}" if _rr_ext is not None else "")
               + (" ⇒ 近墙历史触达率不作为远目标兑现概率，expected_r 停用"
                  if _exp_r is None else
                  f" ⇒ 期望值 E={_exp_r:+.2f}R（突破概率 {_p_break:.0%}）")
               if _ext_price and _rr_nw is not None else "")
            + (f" ★ 止损锚取自**触发日前一根K低点 {round(_pk_low, 2)}**"
               f"（{d0['d']} 低点，距触发价 {_pk_low_atr}×ATR）—— "
               f"它才是突破前最后一道支撑；前五条锚（均线/突破日）离触发价更远，"
               f"会把 T0 做成「形式合规、实际不可执行」。"
               if _pk_low_used else "")
            + (f" ⚠ {_pk_low_skip}" if _pk_low_skip else "")
            + (f" ★ K线锚取自**突破均线那天 {kb['d']}**"
               f"（实体中点 {round(_mid, 2)} / 低点 {round(kb['l'], 2)}，"
               f"实体 {_body_atr_kb:.2f}×ATR），不是最后一根 —— 突破日之后第 {kb_back} 根"
               f"的实体只有 {abs(d0['c'] - d0['o']) / atr_v:.2f}×ATR，"
               f"其中点贴在收盘价上、不构成结构位。"
               if kb_back > 0 else "")
            + (f" ⚠ 风险 {risk_pct_v:.2f}%>8%，小账户难做仓位管理，"
               f"建议降为半仓或改做更贴墙的标的" if risk_over else "")
            # ★ 2026-09-24：模式判别结论必须进 note —— 渲染层只印 note，不印 ride 字段。
            + (f" ｜ {_ride['note']}" if _ride else "")
        ),
    }


def ma_bull_align(bars, ev, atr_v, last_c):
    """★ T1 买法：短均线多头排列 + 长均托底（2026-10-13 老罗定稿，弱势行情专属）。

    老罗原话：「20，60天均线在下面支撑，5，7，10三短均线组多头排列就买进，
    不要去等突破形态高点。三短均线多头排列一打乱就卖出。」

    与 T0 出水芙蓉（ma_reclaim_break）的本质区别（这是单列独立 T1、非 T0 子分支的理由）：
      · 买点触发：T0 等「过昨高」才算（位置更高）；本战法排列成立即买、不要求过任何
        突破高点（位置更低、不追突破）。
      · 均线组：T0 用 MA5/10/20（不含 MA7）且只判「站上/未站上」、与排列无关；
        本战法用 MA5>MA7>MA10（含 MA7 的短均线组多头排列），MA20/MA60 降为下方支撑闸门。
      · 趋势位置：T0 = 底部转势（fresh_reclaim，均线刚收复）；本战法 = 多头排列已立、
        长均托底的趋势中继（不抢突破、不抄底）。
      · 卖点：T0 = 固定止损锚（六选一离触发价最近者）；本战法 = **动态跟踪**——
        三短均线多头排列一打乱（MA5<MA7 或 MA7<MA10）即卖出，硬止损（MA20/MA60 托底位）
        仅作兜底。
      · 适用行情：T0 通用；本战法针对「弱势行情」—— 假突破多，故不要求过突破高点，
        只认已成立的多头排列 + 长均托底，等回踩/突破反而容易踏空或接飞刀。

    判据（老罗定）：
      ① 短均线组严格多头排列：last_c > MA5 > MA7 > MA10
         （价格在最上、短均按 5→7→10 升序 —— 教科书式「多头排列」；
          上海机场 2026-10-13 失效即因 MA7<MA10 未理顺）
      ② 长均托底（支撑在下方）：last_c > MA20 且 last_c > MA60
         ★ MA60 在价格上方压制（如上海机场 MA60=23.20 > 收23.18）⇒ 不成立，判 wait/暂不买。
      ③ 触发 = 盘中排列成立即买（老罗拍板「盘中即触发」），不要求过任何突破高点。
      ④ 主卖点（动态） = 三短均线多头排列一打乱：MA5<MA7 或 MA7<MA10 ⇒ 立即卖出。
      ⑤ 兜底硬止损 = 长均托底位（MA20，趋势线；MA60 为更深支撑参考）。

    边界：
      · 本战法**不要求**平台度/阻力墙（与 T0 根本区别）。
      · ★ 优先级位置（2026-10-13 老罗裁决：「如果优先符合其他战法，那就是其他，
        最后再来判断是否符合短线多头战法」）：排在整个 mode 链**末端**——
        突破类（平台/W底/旗形/下降趋势线）、沿线回踩、大阳后缩量回踩等**有效买点**
        全部优先；仅当其他战法都没有给出可执行买点（走到链尾的空等/等待段）时，
        才评估本战法。这样它既不抢标客观突破，又能在弱势行情「等回踩等到踏空」
        的场景下补位（中车/神华/海控 10-13 当日另有 W 底突破 ⇒ 按裁决走突破类，
        本战法状态仍挂 result["ma_bull_align"] 供参考/卖出跟踪）。
      · 老罗拍板「直接实施」，列为独立 T1（非 T0 子分支）；中文名**短线多头战法**
        （老罗 2026-10-13 取名），内部 mode 字符串沿用 ma_bull_align。
    """
    if not bars or len(bars) < 60 or not atr_v or atr_v <= 0 or last_c is None:
        return None
    closes = [b["c"] for b in bars]
    if len(closes) < 60:
        return None
    ma5, ma7, ma10 = sma(closes, 5), sma(closes, 7), sma(closes, 10)
    ma20, ma60 = sma(closes, 20), sma(closes, 60)
    if None in (ma5, ma7, ma10, ma20, ma60):
        return None
    # ① 短均线组多头排列（价格在最上）——2026-11-19 临界容差：逐级带 0.5%
    aligned = (stands_above(last_c, ma5) and stands_above(ma5, ma7) and stands_above(ma7, ma10))
    # ② 长均托底：价格必须在 MA20、MA60 之上（支撑在下方）——同样带 0.5% 容差
    supported = (stands_above(last_c, ma20) and stands_above(last_c, ma60))
    _ma_state = {
        "ma5": round(ma5, 2), "ma7": round(ma7, 2), "ma10": round(ma10, 2),
        "ma20": round(ma20, 2), "ma60": round(ma60, 2),
    }
    if not aligned or not supported:
        # 记录原因，供回调解读（上海机场 = 临界观察、暂不买）
        _why = []
        if not (last_c > ma5 > ma7 > ma10):
            _why.append(
                f"短均线未严格多头排列（收{last_c:.2f} > MA5 {ma5:.2f} > MA7 {ma7:.2f} "
                f"> MA10 {ma10:.2f} 不成立）")
        if not (last_c > ma20):
            _why.append(f"价格{last_c:.2f}未站上MA20({ma20:.2f})")
        if not (last_c > ma60):
            _why.append(f"MA60({ma60:.2f})在价格上方压制（长均未托底）")
        return {
            "setup_kind": "ma_bull_align",
            "mode": None,            # 尚未成立
            "tier": "T1",
            "priority": 1,
            "role": "primary_entry",
            "aligned": aligned,
            "supported": supported,
            "ma_state": _ma_state,
            "recommend": False,
            "why": "；".join(_why) if _why else "暂不满足",
            "exit_rule": {
                "condition": "MA5<MA7 或 MA7<MA10（带0.5%容差，与买入对称）",
                "ma5_lt_ma7": bool(not stands_above(ma5, ma7)),
                "ma7_lt_ma10": bool(not stands_above(ma7, ma10)),
                "triggered": bool(not stands_above(ma5, ma7) or not stands_above(ma7, ma10)),
            },
        }
    # 成立：计算买区与止损
    # 触发价 = 现价（盘中排列成立即买，不要求过突破高点）
    trigger = round(last_c, 2)
    # 容差只用于识别排列。止损锚必须严格低于买价，不能把仍压在价格上的均线当止损。
    _below = [(ma20, "MA20"), (ma60, "MA60")]
    _below = [(px, name) for px, name in _below if px < last_c]
    if not _below:
        return {
            "setup_kind": "ma_bull_align",
            "mode": None,
            "tier": "T1",
            "priority": 1,
            "role": "primary_entry",
            "aligned": aligned,
            "supported": supported,
            "ma_state": _ma_state,
            "recommend": False,
            "why": "长均线没有落在买价下方，不能给出有效止损",
            "exit_rule": {
                "condition": "MA5<MA7 或 MA7<MA10（带0.5%容差，与买入对称）",
                "ma5_lt_ma7": bool(not stands_above(ma5, ma7)),
                "ma7_lt_ma10": bool(not stands_above(ma7, ma10)),
                "triggered": bool(not stands_above(ma5, ma7) or not stands_above(ma7, ma10)),
            },
        }
    _hard, _hard_name = max(_below, key=lambda item: item[0])
    hard = round(_hard, 2)
    risk_pct_v = (last_c - hard) / last_c * 100
    risk_atr = round((last_c - hard) / atr_v, 2) if atr_v else None
    risk_over = risk_pct_v > 8.0
    # 主卖点（动态跟踪，非固定止损锚）：三短均线多头排列一打乱即卖出
    #   ★ 2026-11-19 与买入口径对称：买入端用 stands_above 带 0.5% 容差，
    #   卖出端也须用同一容差判「打乱」，否则容差内买入后会被立刻判打乱卖出（自相矛盾）。
    exit_break = {
        "condition": "MA5<MA7 或 MA7<MA10（带0.5%容差，与买入对称）",
        "ma5_lt_ma7": bool(not stands_above(ma5, ma7)),
        "ma7_lt_ma10": bool(not stands_above(ma7, ma10)),
        "triggered": bool(not stands_above(ma5, ma7) or not stands_above(ma7, ma10)),
    }
    _note = (
        f"【T1·短均线多头排列】价格在最上、短均升序：收{last_c:.2f} > MA5 {ma5:.2f} "
        f"> MA7 {ma7:.2f} > MA10 {ma10:.2f}（严格多头排列）；长均托底：MA20 {ma20:.2f} "
        f"< 价、MA60 {ma60:.2f} < 价。弱势行情不追突破高点，排列成立即买（盘中触发）。"
        f"★ 主卖点（动态）：三短均线多头排列一打乱（MA5<MA7 或 MA7<MA10）即卖出；"
        f"兜底硬止损 {hard}（{_hard_name}·长均托底），风险 {risk_pct_v:.2f}%"
        + (f"（>8% 偏宽 → 实际离场以排列打乱为准，勿死等 MA{_hard_name}）" if risk_over else "")
    )
    return {
        "setup_kind": "ma_bull_align",
        "mode": "ma_bull_align",
        "tier": "T1",
        "priority": 1,
        "role": "primary_entry",
        "path": "A",
        "aligned": aligned,
        "supported": supported,
        "level": trigger,
        "trigger": trigger,
        "hard_stop": hard,
        "stop_anchor": _hard_name,
        "struct_stop": hard,
        "struct_anchor": f"{_hard_name}(收盘破)",
        "risk_per_share": round(last_c - hard, 2),
        "risk_pct": round(risk_pct_v, 2),
        "risk_atr": risk_atr,
        "risk_over_limit": risk_over,
        "exit_rule": exit_break,
        "ma_state": _ma_state,
        "recommend": True,
        "note": _note,
        "buy_zone": {
            "level": trigger,
            "primary_lo": round(last_c - 0.20 * atr_v, 2),
            "primary_hi": round(last_c + 0.30 * atr_v, 2),
            "in_zone": True,
            "type": "短均线多头排列·长均托底（MA5>MA7>MA10 且 价>MA20>MA60）",
            "anchor": "ma_bull_align",
            "counter": None,
            "struct_stop": hard,
            "struct_anchor": f"{_hard_name}(收盘破)",
            "hard_stop": hard,
            "hard_anchor": _hard_name,
            "invalidation": hard,
            "hard": hard,
            "stop_basis": (
                "三短均线多头排列一打乱（MA5<MA7 或 MA7<MA10）即卖出；"
                f"{_hard_name}({hard}) 为兜底硬止损（长均托底位）"
            ),
            "struct_exec": STRUCT_EXEC,
            "hard_exec": HARD_EXEC,
            "hard_dist_atr": risk_atr,
            "hard_noise": bool(risk_atr is not None and risk_atr < NOISE_ROOM_ATR),
            "exit_rule": exit_break,
        },
    }


METEOR_PIT_MAX_DEPTH = 25.0  # ★ 2026-10-16 A方向放宽：浅坑上限 15%→25%（老罗指定~22%，但实测正例金禄电子坑深24.2%，取25%覆盖；如需更严可回退22%但金禄落空）


def meteor_pit(bars, ev, atr_v, last_c):
    """★ 第8种战法：流星砸坑战法（meteor_pit，2026-10-16 老罗授权，图例四段结构量化）。

    老罗原话：「增加 T0 模式分支，和出水芙蓉有点类似但不完全一样，流星砸坑，
    很容易抓到主升浪，盈亏比高，买点仅需要站上五日线。」

    与 T0 出水芙蓉（ma_reclaim_break）的区别（单列分支的理由）：
      · 出水芙蓉 = 底部转势，一次性收复全部均线 + 过昨高（阻力墙在上方）；
        本战法 = **天量坑回收**——拉升途中放天量见短期高点 → 圆弧浅坑回调
        （5日下拐但 10 日线守住）→ 站回 5 日线即买。是**上升趋势中的动能再入场**，
        不是底部反转。
      · 买点更低、更早：出水芙蓉要过昨高（位置高）；本战法站上 5 日线即触发，
        止损锚是**坑底**（圆弧坑最低点）——买点贴 MA5、止损在坑底，盈亏比天然高。
      · 天量是本战法的灵魂：没有天量高点就没有「坑」——量能在这里是**结构要件**
        （不是 T0 那种可降级的确认提示）。

    判据（图例四段量化）：
      ① 天量日（量尖峰）：存在量尖峰日 i（距今 4~15 根），v[i] ≥ 1.8×前20日均量 且为
         局部窗口（前25~后5根）最大量（区域放量要件）；
         ★ 放宽（2026-10-16 A）：坑顶高点锚定到以 i 为中心扩展窗口（前12~后12根）内最高价，
         不再苛求「量尖峰日=价格最高点」（量价峰值可解耦，如金禄电子09-16/09-29放量、
         价格高点却落在09-23/24）；坑顶仍需有拉升背景（较5日前净涨）。
      ② 回调坑：天量日后至少 2 根回调；5 日线在回调中下拐（较天量日 MA5 回落 ≥0.5%）。
      ③ 未有效跌破 10 日线：回调段收盘跌破 MA10 ≤ 1 根且 2 日内收回；
         现价回到 MA10 上方（坑守住）；圆弧浅坑：坑底距坑顶回撤 ≤ 25%（★ 2026-10-16 A 放宽：原15%→25%，覆盖金禄电子 24.2% 这类深坑急拉型）。
      ④ 确认（买点）：今日收盘站上 5 日线 且 高于昨日收盘（回升动能）；
         强确认 = 站上天量日的 5 日线价位（图例「天量处5日线高点」）。
      防追高：现价距 5 日线 ≤ 5%（买点=站上五日线，远离 5 日线即追高，不再给入场）；
         且现价 ≤ 天量日最高点 ×1.05（形态已走完的不追）。

    卖点：主卖 = 收盘跌回 5 日线下方（动能再衰竭）；硬止损 = 坑底（收盘破）。
    优先级：第8种战法——复用 T0 家族接管机制（mode==wait / 原买法自否 / 「大阳后」家族
    时接管；recommend==True 的强形态不抢标，仅并列挂载 result["meteor_pit"]）。
    市场状态闸门：登记进 ALL_MODES（宽基 down 且 RS 弱时同样全禁），不进
    REGIME_SENSITIVE_MODES（与 ma_reclaim_break/ma_bull_align 同为 T0/T1 动能族）。
    """
    if not bars or len(bars) < 40 or not atr_v or atr_v <= 0 or last_c is None:
        return None
    n = len(bars)
    closes = [b["c"] for b in bars]
    highs = [b["h"] for b in bars]
    lows = [b["l"] for b in bars]
    vols = [float(b.get("v") or 0) for b in bars]
    if min(closes) is None or n < 40:
        return None

    def ma_at(arr_len, i):
        return sma_at(closes, arr_len, i)

    # ① 找天量日（量尖峰）：距今 4~15 根（形态要新鲜）
    # ★ 2026-10-16 A方向放宽：不再苛求「量尖峰日 = 价格最高点」（解决量价峰值解耦型，如金禄电子
    #   09-16/09-29 放量尖峰、价格高点却落在 09-23/24）。改为：量尖峰日 i 提供「天量」要件，坑顶高点
    #   锚定到以 i 为中心的扩展价格窗口（前12~后12根）内最高价；该坑顶仍需有拉升背景（净涨）。
    cand = None
    peak_i = None
    for i in range(max(20, n - 15), n - 3):
        v_i = vols[i]
        if v_i <= 0:
            continue
        w0, w1 = max(0, i - 25), min(n, i + 6)
        pre = vols[w0:i]
        if not pre:
            continue
        pre_avg = sum(pre) / len(pre)
        if pre_avg <= 0 or v_i < 1.8 * pre_avg or v_i != max(vols[w0:w1]):
            continue  # 仍是「天量尖峰」要件（区域放量而非单日孤量）
        # 放宽：坑顶高点 = 以量尖峰日为中心、扩展价格窗口内最高价（允许量价峰值解耦）
        hi_lo, hi_hi = max(0, i - 12), min(n - 2, i + 12)  # 坑顶不含今日确认日
        win = highs[hi_lo:hi_hi]
        peak_hi_val = max(win)
        pidx = hi_lo + win.index(peak_hi_val)
        if pidx < 5 or closes[pidx] <= closes[pidx - 5]:
            continue  # 坑顶无拉升背景（净涨）
        cand = i
        peak_i = pidx
        break  # 取最近的天量日
    if cand is None:
        return None
    i = cand
    peak_hi = highs[peak_i]          # 坑顶（价格高点，可能 ≠ 量尖峰日）
    ma5_at_vol = ma_at(5, i)         # 天量处5日线（图例锚点，用天量日 i）
    ma5_now = ma_at(5, n - 1)
    ma10_now = ma_at(10, n - 1)
    if None in (ma5_at_vol, ma5_now, ma10_now):
        return None

    # ②③ 回调坑质量
    pb = range(i + 1, n)          # 回调段（含今日）
    pullback_days = n - 1 - i     # 天量日次日起至今日的根数
    # 5日线下拐：天量大阳会把 MA5 抬很高，浅坑里 MA5 难跌破「天量日 MA5」；
    # 故改用「MA5 自坑后峰值回落 ≥0.5%」（MA5 见顶拐头），贴合图例弧顶拐弯。
    _ma5_after = [ma_at(5, k) for k in range(i, n) if ma_at(5, k) is not None]  # 起点=天量日（尖峰抬MA5）
    _peak_ma5 = max(_ma5_after) if _ma5_after else None
    ma5_now = ma_at(5, n - 1)
    ma5_down = (_peak_ma5 is not None and ma5_now is not None
                and ma5_now < _peak_ma5 * 0.995)
    breaks = [k for k in pb if closes[k] < ma_at(10, k)]
    recovered = True
    if len(breaks) > 1:
        recovered = False
    elif len(breaks) == 1:
        k = breaks[0]
        # 破后 2 日内收盘收回 MA10
        recovered = any(
            closes[j] > ma_at(10, j) for j in range(k + 1, min(k + 3, n))
        )
    pit_low = min(lows[peak_i + 1:])   # 坑底：从坑顶日次日起算（放宽后坑顶可能 ≠ 天量日）
    depth_pct = (peak_hi - pit_low) / peak_hi * 100 if peak_hi else 99.0
    vol_ratio = round(vols[i] / (sum(vols[max(0, i - 20):i]) / 20), 2) \
        if sum(vols[max(0, i - 20):i]) > 0 else None

    # ④ 确认信号
    #   ★ 2026-11-19 均线站上类带 0.5% 临界容差（同 T0/ma_bull）；
    #   rising（当日收涨）是方向类、not_chase（防追高）回测证明有信息量，均不加容差。
    above_ma5 = stands_above(last_c, ma5_now)
    rising = n >= 2 and last_c > closes[-2]
    above_ma10 = stands_above(last_c, ma10_now)
    strong_confirm = stands_above(last_c, ma5_at_vol)
    # 防追高：买点 = 站上五日线；远离 5 日线（>5%）或已越过天量高点 5% 不追
    dist_ma5_pct = (last_c - ma5_now) / ma5_now * 100
    not_chase = dist_ma5_pct <= 5.0 and last_c <= peak_hi * 1.05

    recommend = bool(above_ma5 and rising and above_ma10 and ma5_down
                     and recovered and not_chase and depth_pct <= METEOR_PIT_MAX_DEPTH)

    hard = round(pit_low, 2)
    risk_pct = (last_c - hard) / last_c * 100 if last_c else None
    risk_atr = round((last_c - hard) / atr_v, 2) if last_c else None
    _why = []
    if not above_ma5:
        _why.append(f"收{last_c:.2f}未站上MA5({ma5_now:.2f})")
    if not rising:
        _why.append("收盘未高于昨日（无回升动能）")
    if not above_ma10:
        _why.append(f"现价仍在MA10({ma10_now:.2f})下方（坑未守住）")
    if not ma5_down:
        _why.append("5日线未下拐（无回调坑结构）")
    if not recovered:
        _why.append("回调收盘有效跌破MA10（坑破位）")
    if depth_pct > 15.0:
        _why.append(f"坑太深（回撤{depth_pct:.1f}%>15%，非圆弧浅坑）")
    if not not_chase:
        _why.append(f"距MA5 {dist_ma5_pct:+.1f}% 或已越过天量高点（追高，不接）")

    _note = (
        f"【T0·流星砸坑】天量日 {bars[i]['d']}（量 {vol_ratio}×前20日均量）"
        + (f"·坑顶日 {bars[peak_i]['d']}" if peak_i != i else "")
        + f" 拉升见高点 {peak_hi:.2f} → 圆弧回调 {pullback_days} 根（坑底 {pit_low:.2f}，"
        f"回撤 {depth_pct:.1f}%，10日线{'守住' if recovered else '未守住'}）→ "
        f"今日收 {last_c:.2f} 站上5日线 {ma5_now:.2f}"
        + ("（强确认：已过天量日5日线高点 %.2f）" % ma5_at_vol if strong_confirm
           else f"（弱确认：天量日5日线高点 {ma5_at_vol:.2f} 在上方，进一步空间锚）")
        + f"。硬止损=坑底 {hard}（收盘破），风险 "
        + (f"{risk_pct:.2f}%（{risk_atr:.2f}×ATR）" if risk_pct is not None
           else "—%（—×ATR，末价缺失无法计量）")
        + "；"
        f"主卖=收盘跌回5日线下方。很容易抓到主升浪，盈亏比高（老罗 2026-10-16 定）。"
    )
    return {
        "setup_kind": "meteor_pit",
        "mode": "meteor_pit" if recommend else None,
        "tier": "T0",
        "priority": 1,
        "role": "primary_entry",
        "recommend": recommend,
        "why": "；".join(_why) if _why else "四段结构齐备",
        "vol_bar": {"d": bars[i]["d"], "i": i, "high": round(peak_hi, 2),
                    "vol_ratio": vol_ratio},
        "pullback_days": pullback_days,
        "pit_low": round(pit_low, 2),
        "depth_pct": round(depth_pct, 1),
        "ma5_at_vol": round(ma5_at_vol, 2),
        "strong_confirm": strong_confirm,
        "ma_state": {"ma5": round(ma5_now, 2), "ma10": round(ma10_now, 2)},
        "hard_stop": hard,
        "stop_anchor": "坑底",
        "risk_pct": round(risk_pct, 2) if risk_pct is not None else None,
        "risk_atr": risk_atr,
        "note": _note,
        "buy_zone": {
            "level": round(last_c, 2),
            "primary_lo": hard,
            "primary_hi": round(ma5_at_vol if strong_confirm else ma5_now, 2),
            # ★ 2026-10-18 老罗选 A 方案：流星砸坑的**定义性买点**是「站上5日线」，
            #   故通用选档器必须拿得到 live MA5 与坑顶两个锚 —— 之前只带了坑底和
            #   天量日 MA5（陈旧锚），导致推荐档被压到最深的 MA20 档。详见
            #   battle_analyze._pick_recommend_meteor 的注释。
            "peak_hi": round(peak_hi, 2),       # 坑顶 = 主升浪目标锚
            "ma5_now": round(ma5_now, 2),       # live MA5 = 买点锚
            "in_zone": True,
            "type": (f"T0·流星砸坑（天量坑回撤{depth_pct:.1f}%·"
                     f"{'强' if strong_confirm else '弱'}确认）"),
            "anchor": "meteor_pit",
            "struct_stop": hard,
            "struct_anchor": f"坑底@{hard}（收盘破）",
            "hard_stop": hard,
            "hard_anchor": "坑底",
            "invalidation": hard,
            "hard": hard,
            "stop_basis": (
                "圆弧坑最低点（天量日后回调段含今日的最低价）——收盘跌破即离场；"
                "主卖（动态）= 收盘跌回5日线下方"
            ),
            "struct_exec": STRUCT_EXEC,
            "hard_exec": HARD_EXEC,
            "hard_dist_atr": risk_atr,
            "hard_noise": bool(risk_atr is not None and risk_atr < NOISE_ROOM_ATR),
        },
    }


def _is_dual_crea(bars):
    """判断是否创业板/科创板（20% 涨跌幅）—— 用代码前缀兜底。

    真实代码由调用方在 ev/scan 层注入；此处无法从 bars 拿到代码时，
    退化为按振幅判断：近 60 根最大单日涨幅 >10.5% 即视为 20% 板。
    """
    try:
        code = (bars[0].get("code") or bars[-1].get("code") or "")
        if isinstance(code, str) and code:
            c = code[-6:] if len(code) >= 6 else code
            return c.startswith(("30", "68"))
    except Exception:
        pass
    # 兜底：按历史单日涨幅推断
    seg = bars[-60:] if len(bars) >= 60 else bars
    for k in range(1, len(seg)):
        pc = seg[k - 1]["c"]
        if pc and (seg[k]["h"] - pc) / pc > 0.105:
            return True
    return False


def _plan_entry_core(bars, ev):
    """当日只给一种 mode（含 W底/旗形突破）。"""
    last_c = bars[-1]["c"] if bars else None
    atr_v = atr14(bars)
    rvol = ev.get("rvol20")
    vol_ok = rvol is None or rvol > 1.5   # 2026-09-17 起不再作突破类闸门（仅保留供参考/提示）
    vol_shrink = rvol is None or rvol <= 1.2
    # 价格型突破确认（2026-09-17 用户定：RVOL 不是硬闸门，「价格说明一切」）。
    # 站上关键位的确认改看价格本身：收盘落在当日振幅上半区（排除上影插针式站上），
    # 且收盘不低于前收（非下跌日）。量能降级为提示，不再一票否决。
    _lb = bars[-1] if bars else {}
    _prev_c = bars[-2]["c"] if len(bars) > 1 else None
    _rng = (_lb.get("h", 0) - _lb.get("l", 0)) if bars else 0
    price_conf = bool(
        bars and _lb.get("c") is not None
        and (_rng <= 0 or (_lb["c"] - _lb["l"]) / _rng >= 0.5)
        and (_prev_c is None or _lb["c"] >= _prev_c)
    )

    def vol_note():
        """量能降级为提示：放量=加分项；无量只说明「非放量突破」，按价格结构确认。"""
        if rvol is None:
            return "；无量能数据，确认打折"
        if rvol > 1.5:
            return f"；放量确认 RVOL={round(rvol, 2)}"
        return (f"；无量（RVOL={round(rvol, 2)}≤1.5）——按价格结构确认（阳线、收盘上半区），"
                f"属非放量突破，仓位打折")

    # 宽幅强阳：实体 ≥1.2×ATR 且收盘落在振幅上半区。无量时的**价格替代确认**，
    # 用于平台/W底突破（下降趋势线家族已完全按价格确认，不设量能闸门）。
    strong_bar = bool(
        price_conf and atr_v and _lb.get("o") is not None
        and (_lb["c"] - _lb["o"]) >= 1.2 * atr_v
    )
    r1p = _px(ev.get("R1"))[1]
    plat = ev.get("platform")  # 不回落旧 R1；无活平台沿则不做平台突破
    plat_p = _px(plat)[1]
    n_above = days_above_level(bars, plat_p)
    n_above_r1 = days_above_level(bars, r1p)
    c2 = bool(ev.get("c2") if ev.get("c2") is not None else ev.get("cond2_no_new_low"))
    p1p = _px(ev.get("P1"))[1]
    structure_ok = p1p is not None and c2 and last_c is not None and last_c > p1p
    demand = living_demand(bars, ev)
    bz_line = zone_from_demand(demand, bars, ev)
    bz_line["days_above_r1"] = n_above_r1
    bz_line["days_above_platform"] = n_above
    uptrend = still_uptrend(bars, ev, last_c, c2, p1p)
    imp = find_impulse_pause(bars, atr_v)
    # 大阳回踩门控（2026-09-16 松绑）：原只认 uptrend，导致「反转态中放量大阳收复 P1」
    # 这一典型启动形态被整段丢弃。放宽为 uptrend 或 reversal_yang_ok（后者自带四条防护）。
    gate_imp, gate_src = uptrend, ("uptrend" if uptrend else None)
    if not gate_imp and imp.get("state") != "no_yang":
        if reversal_yang_ok(bars, imp, p1p, last_c, atr_v):
            gate_imp, gate_src = True, "reversal_yang"
    Hs_all, Ls_all = pivots(bars, w=3)

    dtl = ev.get("down_tl")
    tl_now = None
    declining = False
    days_above_tl = 0
    pb = pa = None
    if dtl and dtl.get("a") and dtl.get("b"):
        pb = (dtl["b"]["i"], dtl["b"]["price"])
        pa = (dtl["a"]["i"], dtl["a"]["price"])
        if pb[0] != pa[0]:
            declining = pa[1] < pb[1]
            tl_now = line_val(pb, pa, len(bars) - 1)
            days_above_tl = days_above_line(bars, pb, pa)

    breakout_modes = (
        "platform_break", "w_bottom_break", "flag_tl_break", "downtrend_tl_break",
    )
    # 旗形只解一次，供「牛旗面线埋伏单」与后续模式块共用（避免在 pack 闭包里重算）。
    _flag_ev = ev.get("bull_flag")
    if "bull_flag" not in ev:
        _flag_ev = detect_bull_flag(bars, Hs_all, atr_v)

    def pack(mode, priority, setup, verdict, recommend, note, buy_zone=None, path=None):
        z = buy_zone if buy_zone is not None else bz_line
        # 标注放宽来源，避免「反转态买点」被误当成常规升势回踩
        if gate_src == "reversal_yang" and "大阳" in str(note):
            note = "【反转态·放量大阳·已放宽】" + note
        if path is None:
            if mode in ("line_pullback", "impulse_pause"):
                path = "A"
            elif mode in breakout_modes:
                path = "B"
            else:
                path = "wait"
        if recommend and mode in breakout_modes and too_far_from_zone(z, atr_v, last_c):
            lv = z.get("level")
            hi = z.get("primary_hi")
            d = (last_c - lv) / atr_v if (atr_v and lv is not None and last_c is not None) else None
            # ⚑ 2026-11-19 修（伟测 688372）：`level` 是**突破位/结构失效线**，不是「买位」。
            #   原文案「等回踩到买位 77.97」把距现价 −15% 的破位价当成回踩目标 ——
            #   等不到的价 = 0，等于告诉用户「永远别买」。突破已延伸时唯一可执行的是
            #   **活均线回踩**（MA5/MA10），level 只承担失效线职责。
            _cl = [b["c"] for b in bars]
            _refs = []
            for _n, _lab in ((5, "MA5"), (10, "MA10")):
                if len(_cl) >= _n:
                    _m = sum(_cl[-_n:]) / float(_n)
                    if last_c is not None and _m < last_c:
                        _refs.append("%s %.2f" % (_lab, _m))
            tail = ("回踩参考 " + " / ".join(_refs) + "（活均线）"
                    if _refs else "回踩最近均线")
            note = (
                f"收盘 {last_c:.2f} 已高出突破位 {lv} 共 {d:.1f}×ATR（突破段走完），"
                f"不追；{tail}；结构失效线 {lv}（收盘破即出，不是买位）"
            )
            mode, priority, setup, verdict, recommend, path = (
                "wait", None, "wait", "突破已延伸·等回踩", False, "wait",
            )
        elif (
            recommend
            and mode in breakout_modes
            and atr_v
            and last_c is not None
            and z.get("level") is not None
            and z.get("in_zone") is False
        ):
            # 现价出买区、但仍在「不追高」闸门（2×ATR）之内。三档语义分开：
            #   上沿之上（出买区 ≤2×ATR）→ 仍可执行，但只能挂回踩单，禁止市价追（recommend 保持 True）
            #   下沿之下                 → 突破未成立，不接（recommend=False）
            # 买区位（≤1.0×ATR）与可执行闸门（≤2.0×ATR）是两件事，不得用前者卡死后者。
            lv = z["level"]
            lo = z.get("primary_lo")
            hi = z.get("primary_hi")
            d = (last_c - lv) / atr_v
            if hi is not None and last_c > hi:
                note = (
                    f"现价 {last_c:.2f} 高出买位 {lv} 已 {d:.1f}×ATR，已出买区上沿 {hi}（≤2×ATR 仍可执行）；"
                    f"只能挂回踩单在 {hi} 一带，禁止市价追"
                )
                verdict = f"突破已延伸·只挂回踩单 {hi}"
                z["chase_only"] = True
                # 强突破次日多不给回踩：SDGR 2026-09-15 RVOL=3.85，次日
                # 23.29 跳空越过买区上沿 22.59，之后再未回落 —— 只挂回踩单＝整段吃不到
                # （原回踩单 22.59 从未成交）。故对强突破额外开一条**次日限价**次优路径，
                # 代价用「半仓＋更紧止损」对冲，且不越「不追高」那条线：
                #   上限 = 闸门边界 level+2×ATR（与不追高同一条线，不越线）
                #   止损 = 突破阳 (H+L)/2（比结构止损紧）
                #   仅次日有效，不成交即作废
                # 触发口径（2026-09-17 用户定 RVOL 不作硬闸门）：放量 **或** 价格型
                # 宽幅强阳（实体≥1.2ATR、收盘上半区，见 strong_bar）—— 无量强突破同样
                # 不给回踩机会，只认 RVOL 会系统性错过它们。
                _vol_strong = rvol is not None and rvol >= 2.5
                if atr_v and (_vol_strong or strong_bar):
                    yang = bars[-1]
                    chase_stop = round((yang["h"] + yang["l"]) / 2, 2)
                    if chase_stop >= last_c:
                        chase_stop = round(last_c - 0.5 * atr_v, 2)
                    chase_cap = round(lv + 2.0 * atr_v, 2)
                    # 2026-09-27 老罗裁定（★锚点迁移）：旗形突破完成、价格延伸后，
                    # 原旗形线不再是锚 —— 突破之上已形成「新结构」
                    # （through_gate = 平台高点/前高「要穿过的门」），次日追价上限
                    # 锚迁移到新结构上沿；越过新结构顶才算「追高」。
                    # 佐证：万向德农 600371 08-25 剧本（次日跳空 +3.81%）会被
                    # 买位+2×ATR 的旧锚系统性错过（601218 旧 cap 5.59 = 仅 +1.64%）。
                    # 平台突破类 mode 的 level 本身就是平台沿（through_gate 多为
                    # None），不受本条影响。
                    # ⚑ 口径（老罗 2026-09-27 复核纠正）：旧公式 lv+2×ATR 本身没有
                    # 计算问题（单锚 + 固定容差，与「不追高」同一条线，内部自洽）；
                    # 本条改的不是算法，是**锚的时效** —— 突破完成后结构迁移，
                    # 旧锚（旗形线）失效，改挂新结构锚（through_gate）。
                    # 实证对照（老罗提供）：ILMN 09-15 突破完成 → 锚=08-27 高
                    # 231.81；TEM 同日突破 → 锚=08-24 高 72.96；601218 → 锚=5.89。
                    _gate = z.get("through_gate")
                    if _gate is not None and _gate > chase_cap and _gate > last_c:
                        chase_cap = round(float(_gate), 2)
                    why = (f"RVOL={rvol:.2f}≥2.5" if _vol_strong
                           else f"实体{(yang['c'] - yang['o']) / atr_v:.2f}ATR 宽幅强阳")
                    z["next_day_chase"] = make_chase(
                        chase_cap, chase_stop, "强突破·追价授权",
                        (f"强突破（{why}）次日多不回踩："
                         f"若次日开盘 ≤{chase_cap}，可**半仓**限价执行，"
                         f"止损收紧到突破阳中点 {chase_stop}；只此一天，不成交即作废"),
                        (bars[-1]["d"] if bars else None))
                    note += (
                        f"；**强突破例外**（{why}）：次日开盘 ≤{chase_cap} "
                        f"可半仓限价执行，止损收紧至突破阳中点 {chase_stop}，仅次日有效"
                    )
                    verdict = f"突破已延伸·只挂回踩单 {hi} 或次日半仓追（强突破）"
            elif lo is not None and last_c < lo:
                note = (
                    f"现价 {last_c:.2f} 低于买位 {lv} {abs(d):.1f}×ATR，已跌破买区下沿 {lo}；"
                    f"突破未成立，不接"
                )
                verdict = f"跌破买区下沿 {lo}·不接"
                recommend = False
            else:
                note = f"现价 {last_c:.2f} 未落入买区 {lo}-{hi}（距买位 {d:+.1f}×ATR）"
                verdict = "未进买区"
                recommend = False
        z["path"] = path
        z["mode"] = mode
        z["priority"] = priority
        z["days_above_r1"] = n_above_r1
        z["days_above_platform"] = n_above
        result = {
            "path": path,
            "mode": mode,
            "priority": priority,
            "setup": setup,
            "verdict": verdict,
            "recommend": recommend,
            "note": note,
            "buy_zone": z,
            "days_above_r1": n_above_r1,
            "days_above_platform": n_above,
        }
        result = attach_stops_targets(result, bars, atr_v, Hs_all, ev)
        # 收盘正顶未破的位 → 附「预备突破单」，与当日 mode 独立并存。
        # 两种挂法：水平平台沿（平台版）/ 下移斜线（下降趋势线版）；同时够格取更近的。
        pb_plat = pre_breakout_order(bars, ev, atr_v, plat, last_c, rvol)
        pb_line = pre_breakout_line_order(bars, ev, atr_v, last_c, rvol)
        # ★ 2026-09-26：牛旗面线版埋伏单。与斜线版同族，但锚的是**旗形自己的旗面线**。
        #   两者常常重合、旗面线往往更低（MRNA 09-16：146.39 vs 148.16）⇒ 埋伏价更好。
        pb_flag = pre_breakout_flag_order(bars, _flag_ev, atr_v, last_c, rvol)
        cands = [x for x in (pb_plat, pb_line, pb_flag) if x]
        if cands:
            result["pre_breakout"] = min(cands, key=lambda x: x["dist_atr"])
            # 埋伏单是独立 T1 入口，须与当日买点争夺「先成交者」。按成交价高低定先后：
            # 买点在上方（突破/追高类）而埋伏单在下方 → 埋伏单先触发，它才是实际首选。
            if mode in breakout_modes:
                pb_px = result["pre_breakout"].get("trigger")
                zz = z.get("level") if isinstance(z, dict) else None
                if pb_px is not None and zz is not None and pb_px <= zz:
                    result["pre_breakout"]["beats_current_mode"] = True
            if len(cands) > 1:
                _picked = result["pre_breakout"]
                _plv = _picked.get("level")
                for other in cands:
                    if other is _picked:
                        continue
                    # 同一条线（旗面线常与 down_tl 重合，MRNA 09-15 两者都是 148.98）
                    # 不重复播报，否则提示里会出现两个一模一样的埋伏价。
                    if _plv is not None and other.get("level") is not None \
                            and abs(other["level"] - _plv) < 0.01:
                        continue
                    result["pre_breakout"]["note"] += (
                        f"；另有{PRE_BREAKOUT_LABEL.get(other.get('anchor'), '备选线')}"
                        f" {other['level']} 的埋伏单同样够格（距 {other['dist_atr']}×ATR），先到先做"
                    )
        # ★ 2026-09-26：「贴线待突破」预警。与埋伏单**几何互斥** —— 埋伏单要求线仍在价上方，
        #   这一档是线已下移到收盘价附近（未站上，但次日只需不低开即算过线）。
        #   老罗 2026-09-26 定：加预警 + **放量确认**，不放宽守卫（该档整体负期望）。
        if not cands:
            ke = flag_knife_edge(bars, _flag_ev, atr_v, last_c, rvol) if _flag_ev else None
            if not ke:
                # ★ 2026-09-26：**下降趋势线版**（老罗：「牛旗一定是下降趋势线突破」）。
                #   旗面线与 down_tl 常常是**同一条**（MRNA 两者都 148.98），但旗面回撤
                #   过深（>66% ⇒ retrace_too_deep）或小高点成不了枢轴（no_declining_high）
                #   时 `detect_bull_flag` 判无效、`_flag_ev` 为 None —— 此时**下倾线依然
                #   是牛旗的买法通道**，不能因此把「贴线待突破」整个丢掉。
                #   ILMN 2026-09-14（收 208.21 / 次日线 207.69 / gap +0.06×ATR）
                #   与赛分科技 2026-09-14（收 28.56 / 次日线 27.69 / gap +0.46×ATR）
                #   都是这一类：线已贴上来，却因为没有「标准旗形」而静默无声。
                ke = dtl_knife_edge(bars, ev, atr_v, last_c, rvol)
            if ke:
                result["knife_edge"] = ke
        # ★ T0 均线收复+过昨高：**总是**计算并挂在结果上（供股池复盘/盯盘方案消费）。
        # 纯增量，不改变当日 mode —— 它回答「次日怎么挂单」，不回答「在哪买」。
        # 提升规则（2026-09-20，用户在 pack() 出口统一做，不再打分支补丁）：
        #   mode=="wait"               → T0 接管（原本无买点，它是唯一入口）
        #   recommend==False           → T0 接管（原买法自身已否，T0 仍有独立方案；
        #                                如东富龙 9-17 line_pullback「赔率偏弱」）
        #   mode=="impulse_pause" 等
        #     「大阳后」家族（赛分 9-15「大阳后未满三日」/ 纳微 9-08「大阳当日不追」）
        #                              → T0 接管。★ 这两条是 T1 的纪律，与 T0 天然冲突：
        #                                T0 要的正是「大阳次日的过昨高」，不是等回踩。
        #   其他 recommend==True 的形态  → 保留原 mode，T0 仅并列挂载（先到先做）
        if _ride_any:
            result["ma_ride"] = _ride_any
        # ★ 2026-10-16 老罗授权第8种战法「流星砸坑战法」：复用 T0 同族接管（特异性更高故先于 T0）。
        #   仅当原 mode 无可执行买点（wait / 自否 / 「大阳后」家族）时接管；
        #   recommend==True 的强形态不抢标，仅并列挂载 result["meteor_pit"]。
        if mp and mp.get("recommend"):
            _mp_tk = (
                result.get("mode") == "wait"
                or not result.get("recommend")
                or result.get("mode") in ("impulse_pause",)
                or "大阳" in str(result.get("verdict") or "")
            )
            if _mp_tk:
                result = _meteor_pit_takeover(result, mp)
                # ⚑ 2026-10-19 补：接管把 buy_zone / 止损锚整块换成了流星砸坑的，
                #   但 targets 仍是**原 mode** 算的 —— 而接管只发生在原 mode 为
                #   wait / 自否 / 大阳后家族，这些情形 `_plan_entry_core` 的
                #   targets 分支（mode=="wait" 直接不进）压根没产出 ⇒ 目标位为空、
                #   盈亏比缺失（实证 002244 滨江集团 / 301286 侨源股份因此无 R）。
                #   这里用新 zone 重算，与其它 mode 保持同一目标口径。
                try:
                    _tg2 = targets(bars, "meteor_pit", result["buy_zone"], atr_v,
                                   last_c, Hs_all or [], ev)
                except Exception:
                    _tg2 = None
                if _tg2:
                    result["targets"] = _tg2
                    for _k in ("target1", "target2", "rr_target1"):
                        if _tg2.get(_k) is not None:
                            result["buy_zone"][_k] = _tg2[_k]
        if t0:
            result["ma_reclaim"] = t0
            result["tier_t0"] = "T0"
            _takeover = (
                result.get("mode") == "wait"
                or not result.get("recommend")
                or result.get("mode") in ("impulse_pause",)
                or "大阳" in str(result.get("verdict") or "")
            )
            # ★ 2026-09-24：`line_ride` 态**不接管** —— 用户 09-24 定「东材是沿五日线
            #   上升的，不是突破」，全池回放也证明此态过昨高追买最差（均R −0.29、
            #   77% 被 MA5 锚扫掉）。此时把入口让给回踩（若当日已有 line_pullback 买点
            #   则原样保留；若原本是 wait，则保持 wait 并写明「等回踩 MA5」）。
            _ride_state = (t0.get("ride") or {}).get("state")
            if _ride_state == "line_ride":
                # ★ 2026-09-24 晚：这里的 line / 文案必须跟 `ma_ride_state` 选中的那条线
                #   走 —— 锚可能是 EMA10 / MA20（全池 83 只里 42 只 line_ride，其中
                #   21 只锚非 MA5）。写死 `ride["ma5"]` 会让 50% 的票报错价位。
                _rd = t0["ride"]
                _rd_line = _rd.get("line") if _rd.get("line") is not None else _rd.get("ma5")
                _rd_label = (_rd.get("line_label")
                              or ANCHOR_LABEL.get(_rd.get("anchor")) or "均线")
                result["t0_held_for_ride"] = {
                    "reason": f"line_ride（沿{_rd_label}上升，非均线刚收复）",
                    "preferred": "line_pullback",
                    "line": _rd_line,
                    "line_label": _rd_label,
                    "anchor": _rd.get("anchor") or "ma5",
                    "line_dist_pct": _rd.get("line_dist_pct"),
                    "note": _rd["note"],
                }
                if _takeover:
                    # 改道而不是否决：把入口从「过昨高追」换成「回踩 MA5 挂限价」。
                    result = _t0_ride_redirect(result, t0, atr_v, last_c)
                    _takeover = False
            if _takeover:
                result = _t0_takeover(result, t0)
        # ★ 2026-10-13：T1 短均线多头排列状态（含「临界观察·暂不买」）始终挂载，供报告消费。
        if mab:
            result["ma_bull_align"] = mab
        # ★ 2026-10-16：第8种战法「流星砸坑战法」状态始终挂载，供报告/盯盘方案消费。
        if mp:
            result["meteor_pit"] = mp
        # ★ 2026-09-24（老罗三轮）：「沿线」是趋势背景，当日形态是事件 —— 定优先级。
        #   他原话：「振华 603067 翻成 line_ride 后，但平台突破是客观存在的，这个优先级，
        #   你要想想到底怎么判定。否则所有股大部分时间都是沿均线走的。」
        #   判据（实证见 research_ride_priority.py）：
        #     · 当日有 fresh 突破形态（平台/W底/旗形/下降趋势线）⇒ **突破优先**，
        #       沿线的意义只剩「突破失败后回踩到锚线的次选」；
        #       依据：同日突破买（1.5×ATR 止损）均R +0.21 / 收益 +1.16%，而等回踩只有
        #       31% 的日子等得到（每机会 +0.39%），且远锚档突破买反而最好（+0.278R）。
        #     · 当日无买点（wait）而 line_ride 在 ⇒ 回踩锚接管（此时不牺牲任何突破机会）。
        #     · `new_high`（无锚）⇒ 不给回踩锚，按突破/新高执行。
        _rp = None
        _rs = (result.get("ma_ride") or {}).get("state")
        _rm = result.get("mode")
        _mrd = result.get("ma_ride") or {}
        if _rs == "line_ride" and _rm in breakout_modes and result.get("recommend"):
            _rp = {
                "winner": "breakout", "mode": _rm,
                "why": ("当日已有新鲜突破形态（事件），优先级高于「沿均线上行」（趋势背景）。"
                        "全池实测：突破买（1.5×ATR 止损）均R +0.21 / 收益 +1.16%，"
                        "而「等回踩」只有 31% 的日子等得到 ⇒ 不拿沿线去改道客观突破。"),
                "ride_role": "仅作突破失败、回踩到锚线时的次选",
                "line": _mrd.get("line"), "line_label": _mrd.get("line_label"),
            }
        elif _rs == "new_high":
            _rp = {
                "winner": "breakout", "mode": _rm,
                "why": ("现价距最近候选线（%s %s）已 %s×ATR，超过可回踩距离 %.1f×ATR "
                        "⇒ 无回踩锚 = 新高，不按沿线回踩处理。"
                        % (_mrd.get("line_label"), _mrd.get("line"),
                           _mrd.get("line_dist_atr"), MA_RIDE_ANCHOR_MAX_ATR)),
                "ride_role": "无（不给回踩锚）",
                "line": None, "line_label": None,
            }
        elif _rs == "line_ride" and _rm == "line_pullback":
            if result.get("ride_redirected"):
                _rp = {
                    "winner": "ride", "mode": _rm,
                    "why": "当日别无买点，沿线回踩锚是唯一入口（不牺牲任何突破机会）",
                    "ride_role": "首选（由 T0 改道而来）",
                    "line": _mrd.get("line"), "line_label": _mrd.get("line_label"),
                }
            else:
                _rp = {
                    "winner": "pullback", "mode": _rm,
                    "why": ("当日原有回踩买区为主（非沿线改道），T0 未接管；"
                            "沿线上行的锚仅作并列的第二个回踩位"),
                    "ride_role": "并列参考（非改道）",
                    "line": _mrd.get("line"), "line_label": _mrd.get("line_label"),
                }
        if _rp:
            result["ride_priority"] = _rp
        return result

    # ★★ T0 入口：均线收复 + 过昨高（2026-09-20 用户定级，优先级**高于** T1 买突破）
    #
    # 设计（2026-09-20 修正）：T0 是「**执行方案**」，不是「形态」。它回答的是
    # 「次日怎么挂单」，而形态回答「在哪买」。故它**不抢标**其他 mode：
    #   ① 无条件计算，挂在 result["ma_reclaim"]（股池复盘/盯盘方案用，纯增量）
    #   ② 仅当其他所有 mode 都判为 wait（当日无买点）时，才把 mode 提升为
    #      ma_reclaim_break —— 此时它是**唯一入口**，按用户定级给 T0。
    #
    # 为什么不能无条件抢标（2026-09-20 回归发现）：T0 判据（站上全部均线 + 上方
    # 有阻力位）比「反转态大阳」「平台突破」宽，放在最前面 return 会吃掉大量本该
    # 走其他路径的样本 —— test_review_fixes::test_reversal_yang_gate_relaxes
    # 断言 gate=="reversal_yang" 却拿到 T0 即为实证。
    #
    # T0 自带的买区：触发价 = 昨日高点，止损锚 = MA10/MA20 中更近的那条。
    # ★ 不能传 bz_line（那是「回踩(A)·上升趋势线」买区）—— 会把趋势线位
    #   （常高于现价）喂给 stop_plan，触发「止损锚在现价之上·买入即止损」误判
    #   （2026-09-20 康龙 8-04 实测：结构止损被算成趋势线 40.44 > 现价 39.92）。
    t0 = ma_reclaim_break(bars, ev, atr_v, last_c)
    # ★ 2026-10-13 老罗定：T1 短均线多头排列（独立战法，与 T0 并行计算、纯增量、不改 mode）。
    #   无论当日 mode 是谁，都把它的状态挂到结果（含上海机场式「临界观察·暂不买」），
    #   供报告/盯盘方案消费 —— 与 T0 的 `ma_reclaim` 同处理。
    mab = ma_bull_align(bars, ev, atr_v, last_c)
    # ★ 2026-10-16 老罗授权：第8种战法「流星砸坑战法」（独立 mode，与七种买法及 T0 出水芙蓉并列、不混同）。
    #   天量坑回收：拉升放天量见高点 → 圆弧浅坑（5日下拐、10日线守住）→ 站回5日线买。
    #   始终计算并挂载；复用 T0 同族接管机制（见 pack() 内 `_meteor_pit_takeover`）。
    mp = meteor_pit(bars, ev, atr_v, last_c)
    # ★ 2026-09-24：`ma_ride` **与 T0 是否成立无关** —— 状态本身就要能给报告看。
    #   东材 601208 09-24 收 56.44 已创 25 日新高（头上无墙）⇒ T0 不成立，但它就是
    #   `line_ride`；只在 T0 成立时才算 ride，等于老罗问的那只票恰恰看不到答案。
    _ride_any = (t0 or {}).get("ride") or ma_ride_state(bars, atr_v)
    _t0z = None
    if t0:
        _t0z = {
            "level": t0["trigger"],
            "primary_lo": round(t0["hard_stop"], 2),
            "primary_hi": t0["trigger"],
            "in_zone": True,
            "type": f"T0·均线收复+过昨高（{t0['grade']}·距墙{t0['dist_to_wall_pct']}%）",
            "anchor": "ma_reclaim",
            "counter": t0["resistance"],
            "struct_stop": t0["hard_stop"],
            "struct_anchor": f"{t0['stop_anchor']}@{t0['hard_stop']}（收盘破）",
            "hard_stop": t0["hard_stop"],
            "hard_anchor": t0["stop_anchor"],
            "invalidation": t0["hard_stop"],
            "hard": t0["hard_stop"],
            # ★ 2026-09-20 口径同步（同上）：不再是「MA10/MA20 排除 MA5」。
            "stop_basis": (
                "{MA5, MA10, MA20, 突破日均K 实体中点, 突破日低点, 触发日前一根K低点} 中"
                "「< 触发价且离触发价最近」的一条"
                "（K 线锚取「最近的突破均线的日K」，非最后一根；"
                "触发日前一根K低点仅在 kanchor_back≥1 且不落在噪声带内时参与）"
            ),
            "struct_exec": STRUCT_EXEC,
            # ★ 2026-09-23：把「硬止损距触发价几个 ATR」带进 buy_zone —— 新增第 6 条
            #   止损锚后它会明显收窄（东微 1.18 → 0.58），而渲染层/摘要读的是 z，
            #   不补就显示 None、也看不出是否落进噪声带。
            "hard_dist_atr": t0.get("risk_atr"),
            "hard_noise": bool((t0.get("risk_atr") or 9) < NOISE_ROOM_ATR),
        }

    plat_txt = f"{round(plat_p, 2)}" if plat_p is not None else "N/A"
    fresh_plat = plat_p is not None and last_c is not None and last_c > plat_p and n_above <= 3
    # 2026-09-17 用户定「价格说明一切」：突破类不再以量能作一票否决闸门。
    # 放量（vol_ok）/宽幅强阳（strong_bar）都只是加分确认，最终一律要过价格确认
    # price_conf —— 收盘落在当日振幅上半区且不低于前收，排除长上影插针式站上。
    if fresh_plat and not price_conf:
        return pack(
            "wait", None, "wait", "平台突破·价格未确认", False,
            f"近{n_above}根站上活平台沿 {plat_txt}，但收盘落在当日振幅下半区"
            f"（或收低于前收）= 上影插针式站上，不算突破" + vol_note(),
            _empty_zone(),
        )
    if fresh_plat and (vol_ok or strong_bar):
        note = ""
        if declining and days_above_tl <= 3:
            note = "下降趋势线同步突破，按平台突破（优先T1）执行"
        if r1p is not None and abs(plat_p - r1p) > 0.01:
            extra = f"活平台沿 {plat_txt}（123 R1={round(r1p, 2)} 已不作突破位）"
            note = (note + "；" if note else "") + extra
        note = (note + "；" if note else "") + vol_note().lstrip("；")
        z = zone_at_level(plat_p, atr_v, last_c, "平台突破(优先T1)", ev, bars)
        return pack("platform_break", 1, "breakout", "平台突破(优先T1)", True, note, z)
    if fresh_plat and not (vol_ok or strong_bar):
        # 量能不足且非宽幅强阳 = 疑似假突破。但老罗 2026-09-17 定「强上加强」：
        # 平台破位与沿线主升两结构互证 —— 优先级高于单独任何一路，
        # 直接按沿线回踩给出买点。收盘已跌破该线（dist_atr<0）则不豁免，仍 wait。
        boost = (
            structure_ok
            and demand is not None
            and demand["hits"] >= 4
            and 0.0 <= demand["dist_atr"] <= 1.0
            and ma_anchor_trend_ok(bars, ev, demand)
        )
        if boost:
            label = ANCHOR_LABEL.get(demand["anchor"], demand["anchor"])
            lv = round(demand["level"], 2)
            rec = bool(vol_shrink)
            note = (
                f"【强上加强】近{n_above}根站上活平台沿 {plat_txt} 但 RVOL="
                f"{round(rvol, 2) if rvol is not None else 'N/A'}≤1.5 且非宽幅强阳；"
                f"同时沿{label}@{lv}主升（触及{demand['hits']}次、"
                f"距线 {demand['dist_atr']:.2f}×ATR）→ 两结构互证，按沿线回踩买"
            )
            if not vol_shrink:
                note += f"；量能偏大 RVOL={round(rvol, 2)}，等缩量尾盘"
            bz_line["type"] = f"强上加强·沿线回踩·{label}"
            return pack("line_pullback", 1, "pullback", "强上加强(平台+沿线主升)", rec, note, bz_line)
        # 上面 price_conf 闸门已过 → 价格本身成立，只是「未放量」。
        # 2026-09-17 用户定「价格说明一切」：非放量突破不再判假突破「不买」
        # —— 那正是 ILMN 踏空的成因。给买区，但明确打折为半仓/试错仓。
        z = zone_at_level(plat_p, atr_v, last_c, "平台突破(优先T1)", ev, bars)
        note = (
            f"近{n_above}根站上活平台沿 {plat_txt}；价格已确认（收盘在当日振幅上半区、"
            f"不低于前收），但量能未放（RVOL="
            f"{round(rvol, 2) if rvol is not None else 'N/A'}）→ 非放量突破："
            f"半仓/试错仓，次日不破当日低点再加"
            + vol_note()
        )
        return pack("platform_break", 1, "breakout", "平台突破(优先T1)·非放量", True, note, z)

    # ★ 2026-09-26 老罗定：**牛旗突破与平台突破并列 T1**，排在 W底 之前。
    #   理由 ①「同一件事的两种几何」—— 平台与牛旗都是「大阳/爆量 → 自然回踩整理
    #   → 过整理上沿」的第二买点，区别只在整理段上沿是「水平」（平台沿）还是
    #   「下倾」（旗面下降线），不该分两等。
    #   理由 ②「形态尺度」—— MRNA 2026-09-17 的 W底（08-28~09-10，9 根）是**嵌在
    #   旗面内部**的小结构（旗面 08-19~09-16，19 根），大结构应压小结构。
    #   当日按旧序取了 W底颈线 156.42，而「过牛旗」的真实触发位是旗面线 145.28
    #   —— 低的那个才是牛旗给的位置，也更贴近「不追高」。
    flag = _flag_ev
    if flag and last_c is not None:
        f_tl = flag["tl_now"]
        f_days = flag["days_above_tl"]
        fresh_flag = last_c > f_tl and 1 <= f_days <= 3
        if fresh_flag and price_conf:
            tl_txt = round(f_tl, 2)
            z = zone_at_level(f_tl, atr_v, last_c, "旗形下降趋势线突破(优先T1)", ev, bars)
            z["anchor"] = "flag_tl"
            if plat_p is not None and plat_p > last_c:
                z["through_gate"] = round(plat_p, 2)
            note = (
                f"旗形突破：旗杆 {flag['pole_d0']}→{flag['pole_d1']} "
                f"({round(flag['pole_lo'], 2)}→{round(flag['pole_hi'], 2)})，"
                f"旗面下降趋势线 @{tl_txt}；结构止损看该线下"
                + (f"；平台高点 {z['through_gate']} 是要穿过的门，不是目标"
                   if z.get("through_gate") else "")
                + vol_note()
            )
            return pack(
                "flag_tl_break", 1, "breakout", "旗形下降趋势线突破(优先T1)", True, note, z,
            )

    wpat = ev.get("w_bottom")
    if "w_bottom" not in ev:
        wpat = detect_w_bottom(bars, Hs_all, Ls_all, atr_v)
    if wpat and last_c is not None:
        neck = wpat["neckline"]
        n_neck = days_above_level(bars, neck)
        fresh_w = last_c > neck and 1 <= n_neck <= 3
        if fresh_w and wpat["l2"]["i"] < len(bars) - 1:
            neck_txt = round(neck, 2)
            if price_conf:
                z = zone_at_level(neck, atr_v, last_c, "W底颈线突破(优先T1)", ev, bars)
                z["anchor"] = "w_neckline"
                if plat_p is not None and plat_p > last_c:
                    z["through_gate"] = round(plat_p, 2)
                note = (
                    f"W底颈线 {neck_txt}："
                    f"左底 {wpat['l1']['d']}@{round(wpat['l1']['price'], 2)} / "
                    f"右底 {wpat['l2']['d']}@{round(wpat['l2']['price'], 2)}；"
                    f"结构止损看颈线下"
                + (f"；平台高点 {z['through_gate']} 是要穿过的门，不是目标"
                   if z.get("through_gate") else "")
                + vol_note()
                )
                return pack(
                    "w_bottom_break", 1, "breakout", "W底颈线突破(优先T1)", True, note, z,
                )
            return pack(
                "wait", None, "wait", "W底颈线突破·价格未确认", False,
                f"近{n_neck}根站上颈线 {neck_txt}，但收盘落在当日振幅下半区"
                f"（或收低于前收）= 上影插针式站上，不算突破" + vol_note(),
                _empty_zone(),
            )

    # 下降趋势线突破（与旗形同族：都是斜线突破）。必须放在「回踩类」分支之前 ——
    # 2026-09-17 用户指正 TEM / ILMN：线已被收盘站上是**已发生的突破事实**，
    # 不该被「等回踩」的预案（大阳当日不追 / 调整未缩量 / 等回调整区）覆盖掉。
    # ILMN 9/15 RVOL=1.70 本已过量能闸门，却被「大阳当日不追」抢先返回，
    # 线突破根本没被评估 → 9/15 开盘 208.95 直接跳过整条旗面线（踏空）。
    # 有旗形时不用泛化 downtrend_tl_break 抢标（test_flag_blocks_generic_dtl 明确此规则）：
    # 旗形与斜线同族，旗形已在上面优先评估；此处只在「无旗形」时才由泛化斜线出手。
    # TEM 9/15 那种「旗面线已离价过远」的情形，由 9/10-9/11 的斜线预备突破单
    # 与 9/14 的旗形信号覆盖，不靠抢标解决。
    if flag is None:
        fresh_dtl = (
            declining and tl_now is not None and last_c is not None
            and last_c > tl_now and days_above_tl <= 3
        )
        if fresh_dtl and price_conf:
            z = zone_at_level(tl_now, atr_v, last_c, "下降趋势线突破(次优先T2)", ev, bars)
            z["anchor"] = "down_tl"
            tgt_lv = plat_p if plat_p is not None else r1p
            if tgt_lv is not None:
                z["through_gate"] = round(tgt_lv, 2)
                gate_txt = f"前高 {z['through_gate']} 是要穿过的门，不是目标；过了这道门升级为平台突破"
            else:
                gate_txt = "过前高升级为平台突破"
            note = f"次优先T2，试错仓。{gate_txt}" + vol_note()
            return pack(
                "downtrend_tl_break", 2, "breakout", "下降趋势线突破(次优先T2)", True, note, z,
            )

    line_wait_verdict = None
    line_wait_note = None
    if structure_ok and demand is not None:
        label = ANCHOR_LABEL.get(demand["anchor"], demand["anchor"])
        lv = round(demand["level"], 2)
        d_atr = demand["dist_atr"]
        # 加速线透明度：引擎跳过了 P0→P1 线（斜率超限），必须说明原因，
        # 否则用户会问「为什么没提那条趋势线」——2026-09-18 BE 的诉求点。
        _acc = ""
        if demand.get("tl_steep"):
            _s = demand.get("tl_slope_atr") or 0.0
            _acc = (
                f"；P0→P1 线斜率 {_s:.2f}×ATR/根（>{TL_SLOPE_MAX_ATR}，加速线）"
                f"外推会追上价格，已不作锚"
            )
        if d_atr < 0:
            line_wait_verdict = "已跌破该线"
            line_wait_note = f"{label}@{lv}，收盘已在线下 {abs(d_atr):.2f}×ATR，不买" + _acc
        elif d_atr <= 1.0:
            rec = bool(vol_shrink)
            note = f"沿线回踩{label}@{lv}（近12根触及{demand['hits']}次）"
            if not ma_anchor_trend_ok(bars, ev, demand):
                rec = False
                note += (
                    f"；短均线锚·趋势偏弱（regime={ev.get('regime')}，"
                    f"非continuation且收盘未站上SMA20），不做"
                )
            elif not vol_shrink:
                rec = False
                note += f"；量能偏大 RVOL={round(rvol, 2)}，等缩量尾盘"
            note += _acc
            bz_line["type"] = f"沿线回踩(优先T1)·{label}"
            return pack("line_pullback", 1, "pullback", "沿线回踩(优先T1)", rec, note, bz_line)
        elif d_atr > 2.0:
            line_wait_verdict = "主升延伸·等回踩"
            line_wait_note = (
                f"沿{label}主升，现价距线 {d_atr:.1f}×ATR（>2），不追。"
                f"等回踩 {lv} 或等下一次放量新高"
            )
        else:
            line_wait_verdict = "沿线靠近未到位"
            line_wait_note = (
                f"距{label} {d_atr:.1f}×ATR，未落入 "
                f"{bz_line.get('primary_lo')}-{bz_line.get('primary_hi')}"
            )

    if gate_imp and imp.get("state") != "no_yang":
        st = imp.get("state")
        y_lo = imp.get("yang_low")
        y_hi = imp.get("yang_high")
        y_d = imp.get("yang_d")
        floor = imp.get("floor") if imp.get("floor") is not None else y_lo
        yi_zi = bool(imp.get("yi_zi"))
        z = imp.get("zone") or _empty_zone()
        z["gate"] = gate_src
        z["state"] = st
        z["yang_i"] = imp.get("yang_i")
        if gate_src == "reversal_yang":
            z["relaxed"] = True
            z["relaxed_reason"] = (
                f"反转态（自 P1 曾创新低、c2=False）中 {y_d} 放量大阳收复 P1，"
                f"已按放宽门控放行"
            )
        # 不允许回退到大阳体：那会把「未走坏的有效性边界」印成买区，
        # 宽度可达 2.5×ATR，人无从下单。无买区就如实写 N/A。
        if z.get("primary_lo") is not None and z.get("primary_hi") is not None:
            zone_txt = f"{round(z['primary_lo'], 2)}-{round(z['primary_hi'], 2)}"
        else:
            zone_txt = "N/A"
        floor_txt = f"一字缺口下沿 {round(floor, 2)}" if yi_zi else f"大阳低点 {round(floor, 2)}"
        # ★ 2026-09-26（天能重工 300569）：末根「地量小实体（十字星）」= 变盘临界。
        #   老罗：「09-23 收地量十字星，次日就有极大可能变盘」。**标注不改 recommend**
        #   —— 这是前兆，不是闸门（见 dry_small_body 的实测口径）。
        _dry = dry_small_body(bars, atr_v)
        _dry_note = (
            f"；★ 末根（{_dry['d']}）是**{_dry['cn']}**（实体 {_dry['body']} = "
            f"{_dry['body_atr']}×ATR ≤ {_dry['limit_atr']}）⇒ 次日方向选择概率偏向单边"
            f"（实测 P(次日涨≥2%) 31.3% vs 26.5%）—— 等次日**过整理上沿**再动手，别在临界日猜方向"
            if _dry else ""
        )
        if st == "yang_today":
            return pack(
                "wait", None, "wait", "大阳当日不追", False,
                f"{y_d} 大阳，等缩到近期最低量、回踩进 {zone_txt} 再买，防守看{floor_txt}",
                z,
            )
        if st == "broke_yang_low":
            z["invalid"] = True
            z["invalid_reason"] = f"{y_d} 大阳后收盘跌破防守位 {round(floor, 2)}"
            # 作废态必须清空下单带：留着 primary_lo/primary_hi 会让消费方
            # （probe 打印、扫描表「买区」列）原样显示一个区间，看上去像挂单价位，
            # 而 verdict 其实是「作废」—— 这正是「看到买区、实际没有买点」的误判源。
            # invalidation（防守位）保留：次级观察位/复盘仍需知道防线在哪。
            z["primary_lo"] = None
            z["primary_hi"] = None
            z["in_zone"] = False
            return pack(
                "wait", None, "wait", "大阳低点已破·作废", False,
                f"{y_d} 大阳后收盘跌破防守位 {round(floor, 2)}，本笔大阳设置作废",
                z,
            )
        if st == "extended":
            return pack(
                "wait", None, "wait", "大阳后仍在延伸", False,
                f"{y_d} 大阳高 {round(y_hi, 2)}，现价尚未缩量回到调整区，不追",
                z,
            )
        if st == "no_shrink":
            return pack(
                "wait", None, "wait", "调整未缩量", False,
                f"{y_d} 大阳后仍在调整区，但量能未缩到这波调整的近期最低",
                z,
            )
        if st == "need_3d":
            return pack(
                "wait", None, "wait", "大阳后未满三日", False,
                f"{y_d} 大阳后不足 3 根，先看低点是否稳住、量是否缩到近期最低",
                z,
            )
        if st == "still_falling":
            return pack(
                "wait", None, "wait", "回踩仍在创新低", False,
                f"{y_d} 大阳后缩量了，但近 3 根仍在创新低，偏自由落体，等连续三日低点不再下移"
                + _dry_note,
                z,
            )
        if st == "waiting_back":
            return pack(
                "wait", None, "wait", "等回调整区", False,
                f"等价格回到 {y_d} 买区 {zone_txt}，防守看{floor_txt}",
                z,
            )
        if st == "digest":
            gap_note = ""
            if z.get("has_gap") and not yi_zi:
                gap_note = (
                    f"；有跳空 {z.get('gap_lo')}-{z.get('gap_hi')}，"
                    f"买缺口上沿/大阳低点，不买回补缺口"
                )
            elif yi_zi:
                gap_note = f"；一字板，买回踩缺口，防守缺口下沿 {round(floor, 2)}"
            # ★★ 2026-09-26 老罗口径（把「大阳后缩量回踩」与「牛旗突破」合并成一件事）：
            #   「很多时候我们并不能第一时间买到突破，而且突破放量或爆量，自然回踩是非常
            #    正常的……大阳之后缩量不代表次日一定能涨，但是如果涨了过了牛旗就是买点」。
            #   ⇒ 本档只是**整理成立**（预测性买点，试错仓）；**确认买点**是收盘站上整理段
            #   的上沿线 —— 上沿水平走 platform_break、下倾走 flag_tl_break，两条都已是 T1，
            #   且在本分支**之前**就会被评估（真过沿了根本走不到这里）。此处把「该盯哪条线」
            #   写进买区，避免把「缩量到位」误当成「可以买」。
            _edge = _confirm_edge(plat_p, _flag_ev, last_c, bars=bars, ev=ev)
            if _edge:
                z["confirm_edge"] = _edge["level"]
                z["confirm_kind"] = _edge["label"]
                z["confirm_tier"] = _edge["tier"]
                confirm_note = (
                    f"；【确认线】收盘站上{_edge['label']} {_edge['level']}"
                    f"（{_edge['tier']}）才是确认买点 —— 缩量到位只说明整理成立"
                )
            else:
                confirm_note = (
                    "；【确认线】上沿不可画，改为等收盘站上整理段上沿"
                    "（水平→平台突破 / 下倾→牛旗突破，均 T1）才算确认买点"
                )
            note = (
                f"大阳后缩量回踩：{y_d} 阳线 {round(y_lo, 2)}-{round(y_hi, 2)}（大阳体），"
                f"现价在买区 {zone_txt} 内、量已到近期最低，且近 3 根不再创新低。防守{floor_txt}。"
                f"次优先T2，试错仓"
                f"{confirm_note}"
                f"{gap_note}"
                f"{_dry_note}"
            )
            return pack(
                "impulse_pause", 2, "pullback", "大阳后缩量回踩(次优先T2)", True, note, z,
            )

    # ★★ 2026-10-13 老罗定稿：短线多头战法（T1·短均线多头排列，独立战法，弱势行情专属）。
    #   原话：「20，60天均线在下面支撑，5，7，10三短均线组多头排列就买进，
    #   不要去等突破形态高点。三短均线多头排列一打乱就卖出。」
    #   优先级裁决（老罗 10-13 补齐）：「如果优先符合其他战法，那就是其他，
    #   最后再来判断是否符合短线多头战法」⇒ 本段排在 mode 链**末端**：
    #     · 上方所有**有效买点**（平台/W底/旗形/下降趋势线突破、沿线回踩、
    #       大阳后缩量回踩）全部优先 —— 不抢标客观突破；
    #     · 上方所有**反追高纪律**（大阳当日不追/突破已延伸等回踩/调整未缩量）
    #       同样优先 —— 本战法不用于追刚爆量的大阳；
    #     · 仅当其他战法都没有给出可执行买点、链尾只剩「等回踩/等待」类空转时，
    #       才由本战法补位 —— 这正是弱势行情「等回踩等到踏空」的对症解。
    #   path="A"（趋势延续入场族，与 line_pullback/impulse_pause 同族）—— 必须显式传，
    #     否则 pack() 会把未知 mode 的 path 降级成 "wait"。
    if mab and mab.get("recommend"):
        _mz = dict(mab["buy_zone"])
        _mz["days_above_r1"] = n_above_r1
        _mz["days_above_platform"] = n_above
        _mz["mode"] = "ma_bull_align"
        _mz["priority"] = 1
        return pack(
            "ma_bull_align", 1, "align", "短均线多头排列(优先T1·弱势行情)", True,
            mab["note"], _mz, "A",
        )

    if line_wait_note:
        return pack(
            "wait", None, "wait", line_wait_verdict, False, line_wait_note, bz_line,
        )
    if not structure_ok:
        # 结构不成立（未站上 P1，或自 P1 曾创新低）→ 没有任何买法。
        # 此处原先不传 buy_zone，pack() 便回退到 bz_line（活平台沿线位），
        # 于是「等待」的票照样打印出一个可挂单区间 —— 与 note「未形成任何买法」
        # 自相矛盾，也是「看到买区、其实没有买点」的误判源。
        # 与下方「近端找不到线」分支保持同口径：无买法就给空区。
        return pack(
            "wait", None, "wait", "等待", False,
            "未形成平台/W底/旗形突破、沿线回踩、大阳后缩量回踩或下降趋势线突破",
            _empty_zone(),
        )
    return pack(
        "wait", None, "wait", "等待", False,
        "近端找不到被尊重的线，也没有大阳后缩量买点", _empty_zone(),
    )


# ---------------------------------------------------------------------------
# 顶部标志 K 线闸门（2026-09-25）
# ---------------------------------------------------------------------------
# 为什么要做成**出口包装**而不是改各个 return：`_plan_entry_core` 内部有 25 个
# 出口（含 T0 接管、W底/旗形/平台各分支），逐处打补丁必然漏。而且闸门必须落在
# **T0 接管之后** —— 否则 `_t0_takeover` 会把 recommend 重新写成 True，
# 于是「顶部确认了但 T0 照样叫你过昨高追」这种自相矛盾的结果就出来了。
#
# 口径（回测见 top_signals 模块 docstring，393 只随机全 A / 169,247 根日线）：
#   · 默认 `veto="confirmed"`：只有「这一波最高点 + 长影标志 K 线 + **次日走弱**」
#     才否决。该组从次根收盘起后 5 日 −6.64%、胜率 12.1%、−5% 概率 53%。
#   · 信号当日**不否决** —— 形态当日无预测力（相对同位置对照 +0.70、t=1.64），
#     且巨量组是双向放大（±5% 概率各约 55%）。只写进 top_signal 供降仓参考。
_TOP_VETO = "confirmed"


def _top_for(bars, ev):
    """取/算顶部信号。build_ev 已算好就复用，否则就地从 bars 现算（兼容老调用方）。

    `ev["bars_live"]`：末根是否未走完的当日 K 线 —— 交盘中 probe 传 True 时，
    不许拿半日 bar 的收盘价去判「次日走弱」（会误报顶部确认）。
    """
    if not bars:
        return None
    cached = (ev or {}).get("top_signals")
    if isinstance(cached, dict):
        return cached
    return TS_TOP.analyze_top_shapes(bars, atr_v=(ev or {}).get("atr_v"),
                                      live_last=bool((ev or {}).get("bars_live")))


def apply_top_signal_gate(result, bars, ev=None, veto=None):
    """在 plan_entry 出口套一层顶部标志 K 线闸门。

    只做三件事：① 挂 `result["top_signal"]`（报告/池表消费）；
    ② 命中「已确认」时把 recommend 压成 False 并改写 verdict/note；
    ③ 同步作废 `pre_breakout` 埋伏单（否则会出现「已否决买入、却还挂着一个突破触发价」）。
    """
    if not isinstance(result, dict):
        return result
    top = _top_for(bars, ev)
    if not top or not top.get("ok"):
        return result
    b = top.get("best")
    result["top_signal"] = {
        "state": top["state"],
        "block": top["block"],
        "prob": (b or {}).get("prob"),
        "pattern": (b or {}).get("pattern"),
        "pattern_cn": top.get("pattern_cn") or (b or {}).get("pattern_cn"),
        "variant_cn": (b or {}).get("variant_cn"),
        "d": (b or {}).get("d"),
        "vol_cn": (b or {}).get("vol_cn"),
        "rvol": top.get("rvol"),
        "is_top": bool(b and b.get("is_top")),
        "invalidation": top.get("invalidation"),
        "size_factor": top.get("size_factor"),
        "block_reason": top.get("block_reason") or "",
        "summary": top.get("summary"),
        "note": (b or {}).get("note"),
        "warn": list((b or {}).get("warn") or []),
        # ⚑ C 口径（老罗 2026-11-05 批）：已确认但非「强拉≥15% + 无旗形结构」⇒ 只缩仓不禁买
        "veto_downgraded": bool(top.get("veto_downgraded")),
        "veto_downgrade_reason": top.get("veto_downgrade_reason") or "",
        "gain20": top.get("gain20"),
        "flag_seen": bool(top.get("flag_seen")),
    }
    if not top.get("block"):
        if top.get("veto_downgraded"):
            # 不许静默放行：把「已确认、但降级为缩仓」写进 note，报告与终端都能看见
            result["top_signal_downgraded"] = True
            result["note"] = (
                "【顶部已确认·按 C 口径降级为缩仓 0.5，不禁买】"
                f"{top.get('veto_downgrade_reason') or ''}｜{result.get('note') or ''}")
        return result

    result["recommend"] = False
    result["top_signal_veto"] = True
    reason = top.get("block_reason") or top.get("summary") or "顶部形态已确认"
    result["verdict"] = f"顶部确认·否决｜{result.get('verdict') or ''}"
    result["note"] = f"【顶部形态已确认】{reason}。当日不出买点。｜{result.get('note') or ''}"
    pb = result.get("pre_breakout")
    if isinstance(pb, dict):
        pb["suppressed_by"] = "top_signal"
        pb["status"] = "已作废（顶部形态确认）"
        pb["note"] = "【已作废·顶部形态确认】" + str(pb.get("note") or "")
    ke = result.get("knife_edge")
    if isinstance(ke, dict):                 # 「贴线待突破」同属买点预告，一并作废
        ke["suppressed_by"] = "top_signal"
        ke["status"] = "已作废（顶部形态确认）"
    return result


def attach_higher_ride(result, bars):
    """周线、月线沿线上涨。判据与日线相同，不改日线 mode / recommend / 止损。"""
    if not isinstance(result, dict):
        return result
    for frame in ("week", "month"):
        folded = fold_bars(bars, frame)
        atr = atr14(folded) if len(folded) >= 2 else None
        result["ma_ride_" + frame] = ma_ride_state(folded, atr, frame=frame)
    return result


def plan_entry(bars, ev, sym=None, *, market_regime_enabled=False, regime_index=None,
               ma_lifecycle_enabled=True, pullback_bars_15m=None):
    """公开入口：`_plan_entry_core` 的结果再套各层闸门。

    ★ `sym` 用于永久黑名单的**出口兜底**（CLI 已在 player入口拦截，这里防的是
    有人绕过 CLI 直接调本函数——回测脚本 / probe / 其他编排入口）。
    ★ `market_regime_enabled`（默认关，老罗 2026-12-16 拍板「关闭该闸门，A股确实不适用」）：
    原市场状态闸门（宽基 MA10/MA20 三态 + 个股 RS 脱钩豁免）。补全 8 个宽基历史日线后
    800只×60截点回测：开/关 avgR −0.2058 vs −0.2065（PF 均 0.775），被拦组反而略好于
    放行组（t=0.58 不显著）⇒ A 股无筛选力，默认关闭。模块保留，传 True 可临时启用验证。
    `regime_index` 仅在启用时有效（如已知属中证1000→sh000852）。
    ★ `ma_lifecycle_enabled`（默认开，老罗 2026-12-01 拍板·冲突以新规则为主）：
    均线生命周期四阶段方向主闸 —— 日线 MA50/150/200 + 周线 MA10/30/40 双确认阶段2
    才放行做多；阶段1/3观望、阶段4空仓/做空一律禁开新多。战法买点仍要给，但被压 recommend。
    样本不足/取数失败 ⇒ unknown 放行（不误杀）。回测/对照可用本开关关闭。
    """
    result = apply_top_signal_gate(_plan_entry_core(bars, ev), bars, ev, _TOP_VETO)
    result = TS_TOP.apply_month_blacklist(result, bars)
    try:  # 黑名单缺失/未部署也不该让主流程崩
        import blacklist as BL
        result = BL.apply_user_blacklist(result, sym)
    except Exception:
        pass
    result = attach_higher_ride(result, bars)
    # ★ VCP 低切增强档（老罗 2026-12-19）：挂 `result["vcp_pullback"]` 字段，
    #   不改 mode / recommend / 主买区。A股 PF2.02 vs 经典突破 1.258（n=2218），
    #   但区内低切（图注 212）已证伪，故只实现「突破后回踩 MA10」这一档。
    try:  # 形态模块异常不影响主链
        from gates.vcp_pullback import attach as _vcp_attach
        result = _vcp_attach(result, bars)
    except Exception:
        pass
    # ⚑ 买区区间归一化（2026-10-19）：各买法给 buy_zone 时直接取
    #   primary_lo=止损锚 / primary_hi=均线锚，**没有 min/max 保护**。
    #   当均线锚低于止损锚（如 002244 流星砸坑：MA5 9.02 < 坑底 9.21）会出现
    #   primary_lo > primary_hi 的倒置区间 —— 报告/选股器据此显示的「买区
    #   9.21~9.02」会直接误导挂单。这里在出口统一纠正，原值留 raw 备查。
    _z = result.get("buy_zone")
    if isinstance(_z, dict):
        _lo, _hi = _z.get("primary_lo"), _z.get("primary_hi")
        if isinstance(_lo, (int, float)) and isinstance(_hi, (int, float)) and _lo > _hi:
            _z["primary_lo_raw"], _z["primary_hi_raw"] = _lo, _hi
            _z["primary_lo"], _z["primary_hi"] = _hi, _lo
            _z["zone_swapped"] = True
    # Martin Luk 回踩接管旧「回踩到哪条均线」战法。突破 / T0 不抢标。
    try:
        from gates.pullback_setup import apply_to_plan as _ml_pullback, market_of_sym
        result = _ml_pullback(result, bars, market=market_of_sym(sym), sym=sym,
                              bars_15m=pullback_bars_15m)
    except Exception:
        pass
    try:  # 市场状态闸门（取数失败/非A股/开关关 → 自然豁免，不阻断主流程）
        from gates.market_regime import compute_market_regime, apply_market_regime_gate
        mkt = compute_market_regime(sym, bars, enabled=market_regime_enabled,
                                    regime_index=regime_index)
        result = apply_market_regime_gate(result, mkt, enabled=market_regime_enabled)
    except Exception:
        pass
    # ★ 均线生命周期方向主闸（老罗 2026-12-01：日线+周线双确认，冲突以新规则为主）
    #   放在 regime 之后、可执行带之前：战法买点照常算，但被方向闸压 recommend/mode。
    #   独立取 330 根（主链只给 60~140），样本不足 unknown 自然放行。
    try:  # 闸异常不该让主流程崩（fail-open）
        from gates.ma_lifecycle import apply_lifecycle_gate
        result = apply_lifecycle_gate(result, bars, sym=sym, enabled=ma_lifecycle_enabled)
    except Exception:
        pass
    # ★ A+B（2026-11-05）：所有接管/改道/regime 闸门都跑完之后再挂可执行带与追价授权，
    #   否则会被后续整体替换 buy_zone 的分支抹掉。
    #   `plan_entry` 是薄壳，作用域里没有 atr_v（_plan_entry_core 内的局部量），故此处现算。
    result = attach_zone_exec(result, bars, atr14(bars))
    if result.get("mode") == "w_bottom_break" and result.get("recommend"):
        result["recommend"] = False
        result["execution_block"] = (
            "W底自动主推暂停：2026-12回放中有成交的信号日全部跑输同期其他战法，仅保留形态观察")
        prev = result.get("note") or ""
        result["note"] = result["execution_block"] + ("｜" + prev if prev else "")
    if (sym and str(sym).isdigit() and len(str(sym)) == 6 and bars
            and result.get("recommend")):
        try:
            from gates.ash_breadth import apply_tactic_payoff_gate
            apply_tactic_payoff_gate(result, bars[-1].get("d"))
        except Exception:
            pass
    return result


def _meteor_pit_takeover(result, mp):
    """★ 第8种战法「流星砸坑战法」接管（2026-10-16 老罗授权）：复用 _t0_takeover 同族机制 —— 当日原买法为
    wait / 不推荐 / 「大阳后」家族时，由「天量坑回收·站上5日线」接管为首选入口。

    recommend==True 的强形态（平台/W底/旗形/下降趋势线突破、沿线回踩）不抢标，
    流星砸坑仅并列挂载 result["meteor_pit"]（已在其计算处完成）。
    接管后 mode=meteor_pit、优先级 T0（1）、path=A（趋势延续入场族）、setup=pullback，
    止损锚改为坑底（圆弧坑最低点），与主升浪前的最佳盈亏比节点对齐。
    """
    z = dict(mp["buy_zone"])
    _prev_z = result.get("buy_zone") or {}
    _prev_mode = result.get("mode")
    _prev_verdict = result.get("verdict")
    result["mode"] = "meteor_pit"
    result["priority"] = 1
    result["setup"] = "pullback"
    result["path"] = "A"
    result["tier"] = "T0"
    result["verdict"] = "T0·流星砸坑（天量坑回收·站上5日线）"
    result["recommend"] = True
    result["prev_verdict"] = _prev_verdict
    result["meteor_pit_superseded_mode"] = _prev_mode
    result["note"] = mp["note"]
    result["exec"] = None
    result["buy_zone"] = z
    result["stop_plan"] = {
        "struct": mp["hard_stop"],
        "struct_anchor": f"坑底@{mp['hard_stop']}（收盘破）",
        "hard": mp["hard_stop"],
        "hard_anchor": "坑底",
        "trigger": None,
        "struct_exec": STRUCT_EXEC,
        "hard_exec": HARD_EXEC,
        "hard_dist_atr": mp.get("risk_atr"),
        "hard_noise": bool((mp.get("risk_atr") or 9) < NOISE_ROOM_ATR),
        "stop_basis": z["stop_basis"],
        "meteor_pit": True,
    }
    for _k in ("gate", "relaxed", "relaxed_reason", "state"):
        if _prev_z.get(_k) is not None:
            z[f"prev_{_k}"] = _prev_z[_k]
    result.pop("stop_above_price", None)
    result.pop("stop_warning", None)
    return result


def _t0_takeover(result, t0):
    """★ T0 接管（2026-09-20）：当日原买法为 wait / 不推荐 / 「大阳后」家族时，
    由 T0「均线收复+过昨高」接管为首选入口。

    用户定级：T0 优先于 T1 买突破（盈亏比最高）。但 T0 是**执行方案**不是形态，
    故只在原买法「本身没给出可执行买点」时才接管 mode —— 不抢平台突破/W底/旗形
    等 recommend=True 的强形态的标（抢标会破坏既有判定，见 test_review_fixes 回归）。

    为何「大阳后」家族必须让位：`impulse_pause`/「大阳当日不追」/「大阳后未满三日」
    都是 T1 的纪律（等缩量回踩），而 T0 要的正是「大阳次日过昨高即买」——
    两者对同一根大阳给出相反指令，T0 优先级更高故须覆盖。
    实证：赛分 9-15（大阳后未满三日）、纳微 9-08（大阳当日不追），若不让位则
    T0 全部被压成 wait，用户举的两个案例都出不来。
    """
    z = {
        "level": t0["trigger"],
        "primary_lo": round(t0["hard_stop"], 2),
        "primary_hi": t0["trigger"],
        "in_zone": True,
        "type": f"T0·均线收复+过昨高（{t0['grade']}·距墙{t0['dist_to_wall_pct']}%）",
        "anchor": "ma_reclaim",
        "counter": t0["resistance"],
        "struct_stop": t0["hard_stop"],
        "struct_anchor": f"{t0['stop_anchor']}@{t0['hard_stop']}（收盘破）",
        "hard_stop": t0["hard_stop"],
        "hard_anchor": t0["stop_anchor"],
        "invalidation": t0["hard_stop"],
        "hard": t0["hard_stop"],
        # ★ 2026-09-20 口径同步：止损锚已从「MA10/MA20 排除 MA5」放宽为
        #   「{MA5, MA10, MA20, 实体中点, D0.low} 中 < 触发价且最近者」。
        #   此处原为旧口径文本，会让渲染层与 t0["stop_anchor"] 自相矛盾（正帆/成都实测踩到）。
        "stop_basis": (
            "{MA5, MA10, MA20, 突破日均K 实体中点, 突破日低点, 触发日前一根K低点} 中"
            "「< 触发价且离触发价最近」的一条"
            "（K 线锚取「最近的突破均线的日K」，非最后一根；"
            "触发日前一根K低点仅在 kanchor_back≥1 且不落在噪声带内时参与）"
        ),
        "struct_exec": STRUCT_EXEC,
        # ★ 2026-09-23 与 plan_entry 的 _t0z 保持同一口径：把「硬止损距触发价几个 ATR」
        #   和噪声带标记带进 buy_zone（新增第 6 条止损锚后该距离明显收窄：
        #   东微 1.18 → 0.58×ATR），否则摘要/报表这一行是 None。
        "hard_dist_atr": t0.get("risk_atr"),
        "hard_noise": bool((t0.get("risk_atr") or 9) < NOISE_ROOM_ATR),
    }
    # ★ 保留被接管路径的元数据（不丢信息）：原「反转态大阳」「大阳后未满三日」等
    #   判定仍是事实，只是执行方案换成 T0。report/scanner 若按旧 key 读取不会 KeyError。
    _prev_z = result.get("buy_zone") or {}
    _prev_mode = result.get("mode")
    _prev_verdict = result.get("verdict")
    result["mode"] = "ma_reclaim_break"
    result["priority"] = 1
    result["setup"] = "breakout"
    result["path"] = "B"
    result["verdict"] = (f"T0·均线收复+过昨高（贴墙·距墙{t0['dist_to_wall_pct']}%）"
                         if t0["grade"] == "贴墙"
                         else f"T0·均线收复+过昨高（半路·距墙{t0['dist_to_wall_pct']}%）")
    result["recommend"] = True
    result["prev_verdict"] = _prev_verdict
    result["t0_superseded_mode"] = _prev_mode
    result["note"] = t0["note"]
    result["exec"] = t0["exec"]
    result["alt_tail_entry"] = t0["alt_tail_entry"]
    # ★ 2026-09-26：T0 尾盘补救腿做成可成交单（中科飞测 688361 06-15）。
    #   规则正文 alt_tail_entry 早已写「不过昨高 → 尾盘定夺」，但从未进订单表；
    #   过前高摸不到时整段主升前仓落空。只挂在 T0 接管（非 line_ride 改道）上。
    result["t0_tail"] = {
        "trigger": t0["trigger"],
        "hard_stop": t0["hard_stop"],
        "fill": "d1_close",
        "require": "d1_high < trigger && above_all_ma && close > hard",
        "note": ("次日未过昨高、收盘仍站上 MA5/MA10/MA20 且高于硬止损"
                 "⇒ 尾盘按收盘价成交（站上均线买，不必等墙）"),
    }
    result["tier"] = "T0"
    result["grade"] = t0["grade"]
    result["buy_zone"] = z
    # ★ 同步覆盖 stop_plan 对象：渲染层（watch_cn / scan_all 报表）读的是
    #   plan["stop_plan"]，只改 buy_zone 会让「止损」那一行仍显示 stop_plan 按
    #   未知 mode 算出的锚（正帆 9-18 实测：T0 说 MA20 65.5，渲染层却显示 63.40·锚MA5）。
    result["stop_plan"] = {
        "struct": t0["hard_stop"],
        "struct_anchor": f"{t0['stop_anchor']}@{t0['hard_stop']}（收盘破）",
        "hard": t0["hard_stop"],
        "hard_anchor": t0["stop_anchor"],
        "trigger": None,
        "struct_exec": STRUCT_EXEC,
        "hard_exec": HARD_EXEC,
        "hard_dist_atr": t0.get("risk_atr"),
        # ★ 2026-09-23：原来是硬编码 False —— 新增第 6 条止损锚（触发日前一根K低点）
        #   会显著收窄硬止损距离（东微 1.18 → 0.58×ATR），必须真算，否则贴进噪声带也不报警。
        "hard_noise": bool((t0.get("risk_atr") or 9) < NOISE_ROOM_ATR),
        "stop_basis": z["stop_basis"],
        "t0": True,
    }
    # 把被接管路径的 gate/relaxed/state 透传到 T0 买区，供测试与复盘追溯
    for _k in ("gate", "relaxed", "relaxed_reason", "state", "yang_i", "gate_src"):
        if _prev_z.get(_k) is not None:
            z[f"prev_{_k}"] = _prev_z[_k]
    result.pop("stop_above_price", None)
    result.pop("stop_warning", None)
    return result


def _t0_ride_redirect(result, t0, atr_v, last_c):
    """★ `line_ride` 态的买法改道（2026-09-24）：T0 让位给「回踩被选中的那条线低吸」。

    触发：T0 条件成立（站上三条均线 + 左侧平台 + 上方有墙），但 `ma_ride_state`
    判为 `line_ride`（某条均线已上行一段、价格多数时间在线上，且现价距它 ≤ 1.5×ATR），
    **且当日别无 recommend=True 的买点**（`_takeover` 为真）。后者是硬前提 ——

    ⚠️ 优先级（2026-09-24 老罗三轮定）：「沿线上行」是**趋势背景**，「平台/W底/旗形突破」
    是**当日事件**。事件优先。若当日已有客观突破，本函数**不会被调用**（`_takeover` 为假），
    沿线只作为突破失败后的次选锚。理由：否则「沿均线走」几乎恒真（全池 83 只里 42 只成立），
    会把所有形态都吃掉。

    用户原话（2026-09-24）：「我是判断出东材是走五日线上升的……我想提高判断 T0 和
    沿趋势上升的模式准确度」。全池回放（53 只 × 500 根）证实此态按 T0 过昨高 + 窄止损锚
    最差：5 日均R −0.292 / 胜率 19% / 77% 被 MA5 锚扫掉，而「刚收复」态 +0.160 / 26% / 68%。

    ⚠ 这不是「不允许开仓」（用户定：只有钱不够 / 涨停买不到 / 结构已坏 能否决交易）
    —— 是把**入口**从「过昨高追」改成「回踩锚线挂限价」。买区通常整体在现价下方
    （ride 态下收盘已离线上行），因此是**可预挂的限价单**，不需要盯盘。
    """
    ride = t0.get("ride") or {}
    line = ride.get("line") if ride.get("line") is not None else ride.get("ma5")
    # ★ 2026-09-29 老罗：「T0 最近的一根均线不一定是 MA5，写死 MA5 是不正确的」。
    #   被选中的回踩线可能是 EMA10/MA20，原写法把 label 兜底成「五日线」、anchor
    #   兜底成 "ma5" ⇒ 显示与实质不符；更糟的是 stop_plan 的 line_pullback 分支
    #   只读 z["ma5"]（真 MA5）当硬止损锚，造成「回踩锚用选中线、止损锚用真 MA5」
    #   两条线打架。故：label 按 anchor 如实映射、兜底称「均线」不冒充五日线。
    _an = ride.get("anchor")
    label = ride.get("line_label") or ANCHOR_LABEL.get(_an) or "均线"
    anchor = _an or "ma5"
    if line is None or not atr_v or atr_v <= 0:
        return result
    lo = round(line - 0.05 * atr_v, 2)      # 下沿只留毛刺（与 line_pullback 同口径）
    hi = round(line + 1.0 * atr_v, 2)
    hard = round(line - 0.10 * atr_v, 2)
    z = _empty_zone()
    z.update({
        "type": f"沿线回踩·{label} {round(line, 2)}（line_ride 改道）",
        "path": "A",
        "anchor": anchor,
        "level": round(line, 2),
        "base": round(line, 2),
        "line": round(line, 2),
        "line_label": label,
        "primary_lo": lo,
        "primary_hi": hi,
        # ★ `ma5` 字段保持「真的 MA5」语义 —— 被选中的线可能是 EMA10/MA20，
        #   池表（watch_cn / pool_us / scanner）拿它当「MA5」列显示，写成 line 会串价。
        "ma5": ride.get("ma5"),
        # ★ 被选中那条线的**真实价格与标签**，供 stop_plan 取硬止损锚 —— 它原本只读
        #   z["ma5"]（真 MA5），在选中 EMA10/MA20 时会配出另一条线的止损。
        "ride_line": round(line, 2),
        "ride_line_label": label,
        "in_zone": bool(last_c is not None and lo <= last_c <= hi),
        "dist_atr": (round((last_c - line) / atr_v, 2) if last_c is not None else None),
        # ★ 命中数取**被选中那条线**的回踩次数（line_bounce20），不是 MA5 的。
        "hits": (ride.get("line_bounce20") if ride.get("line_bounce20") is not None
                 else ride.get("bounce20")),
        "invalidation": round(line, 2),
    })
    _prev_mode, _prev_verdict = result.get("mode"), result.get("verdict")
    result["mode"] = "line_pullback"
    result["priority"] = 1
    result["setup"] = "pullback"
    result["path"] = "A"
    result["verdict"] = (
        f"沿{label}上升（20 根斜率 {ride.get('line_slope20_pct'):+.1f}%）"
        f"·回踩 {label} {round(line, 2)} 低吸"
    )
    result["recommend"] = True
    result["tier"] = "T1"
    result["grade"] = "沿线上行"
    result["prev_verdict"] = _prev_verdict
    result["t0_superseded_mode"] = _prev_mode
    # ★ 2026-09-24 三轮：显式标记「这次真是由沿线改道而来」—— 单看 `t0_held_for_ride`
    #   不够：当日若有**原有**的 line_pullback 买区（东材 601208 09-24：demand 锚 EMA10），
    #   也会带 `t0_held_for_ride` 但并未改道，报告写「T0 已改道」就是误标。
    result["ride_redirected"] = True
    _below = last_c is not None and last_c > hi
    _ldp, _lda = ride.get("line_dist_pct"), ride.get("line_dist_atr")
    _dist_txt = (f"锚线距现价 {_ldp:+.1f}%"
                 + (f"（{_lda:+.2f}×ATR）" if _lda is not None else "") + "；"
                 ) if _ldp is not None else ""
    result["note"] = (
        ride.get("note", "") + f" 【改道执行】买区 {lo}~{hi}（{label}−0.05×ATR ~ {label}+1.0×ATR）"
        + _dist_txt
        + ("整体在现价下方 ⇒ **可预挂限价单、不需盯盘**；" if _below else
           "与现价重叠 ⇒ 回踩已在进行，按现价/限价在区内成交；")
        + f"结构止损 = 收盘破 {label} {round(line, 2)}，硬止损 {hard}（{label}−0.10×ATR）。"
        f"原 T0 过昨高方案降为次选（水平 {t0.get('trigger')}）：若仍要走，须把硬止损锚"
        f"从 {t0.get('stop_anchor') or 'MA5'} 换成更宽的「阳线下沿 / 大阳中点」，否则"
        f"{t0.get('risk_pct')}% 的短均线锚"
        f"在 ride 态下会被毛刺反复扫掉（全池实测 77% 止损出局）。"
    )
    result["exec"] = ("回踩类可预挂限价单（买区在现价下方），不需要盘中盯守" if _below
                      else "回踩买区与现价重叠，按限价单在区内成交")
    # ★ 2026-09-26：沿线改道按限价回升成交（兆易 603986 04-29）。
    #   旧口径「昨收在区内 ⇒ 次日开盘必须落在区内才算买中」会丢掉低开后回升摸到线的单。
    #   限价挂在线上：开盘已在买区内按开盘成交；否则日内触及限价成交；
    #   开盘已破硬止损且全天未回到限价 ⇒ 不成交。
    z["fills_policy"] = "limit_reclaim"
    z["limit_px"] = round(line, 2)
    result["buy_zone"] = z
    result["stop_plan"] = {
        "struct": round(line, 2),
        "struct_anchor": f"{label}@{round(line, 2)}（收盘破）",
        "hard": hard,
        "hard_anchor": label,
        "trigger": None,
        "struct_exec": STRUCT_EXEC,
        "hard_exec": HARD_EXEC,
        "hard_dist_atr": round((line - hard) / atr_v, 2),
        "hard_noise": False,
        "stop_basis": f"沿线回踩：结构止损 = 收盘破回踩线（{label}）；硬止损 = {label} −0.10×ATR",
        "t0": False,
    }
    result.pop("stop_above_price", None)
    result.pop("stop_warning", None)
    return result


def buy_zone(ev, bars):
    """兼容扫描器：买区由 plan_entry 的活需求给出，禁止硬编码均线底座。"""
    if not bars:
        return _empty_zone()
    return plan_entry(bars, ev)["buy_zone"]


def classify_regime(last_c, ema10, sma20, sma50, sma20_up, hh, hl, c2, p1_px):
    # hh/hl 保留参数兼容扫描器旧调用，不参与门控
    _ = (hh, hl)
    above20 = sma20 is not None and last_c > sma20
    bull_stack = (
        ema10 is not None and sma20 is not None and sma50 is not None
        and ema10 > sma20 > sma50
    )
    up_ma = bull_stack or bool(sma20_up)
    structure_ok = (p1_px is not None and last_c > p1_px) and c2
    if above20 and up_ma and structure_ok:
        return "continuation"
    if (sma20 is not None and last_c < sma20) or (not c2):
        return "reversal"
    return "mixed"


def build_ev(bars, drop_live=False, ticker=None):
    """从日线构造 plan_entry 所需 ev（扫描器与 evaluate 共用）。

    drop_live=True 时丢弃今日未收盘末根。
    无有效活平台沿时不回落旧 R1（避坑）。
    ticker：可选，标的代码（如 '300171'）。用于判断板块涨跌幅上限
            （主板 10% / 创业板·科创板 20%），T0 的阻力位距离闸门需要它。
            不传则由 T0 内部按历史振幅推断（不可靠，仅为兼容旧调用）。
    """
    if drop_live and bars and is_live_bar(bars):
        bars = bars[:-1]
    if not bars or len(bars) < 30:
        return None, bars, {"reason": "K线不足"}
    Hs, Ls = pivots(bars, w=3)
    if len(Ls) < 2 or len(Hs) < 2:
        return None, bars, {"reason": "枢轴点不足，无法判定"}
    P1 = Ls[-1]
    P0 = next((p for p in reversed(Ls[:-1]) if P1[0] - p[0] >= 3), None)
    if P0 is None:
        return None, bars, {"reason": "摆动低点过于密集，结构不可判"}
    R1_cands = [h for h in Hs if P0[0] < h[0] < P1[0]]
    R1 = max(R1_cands, key=lambda x: x[1]) if R1_cands else None
    Hs_before = [h for h in Hs if h[0] < P1[0]]
    h_a = Hs_before[-1] if Hs_before else None
    h_b = Hs_before[-2] if len(Hs_before) >= 2 else None
    last_i = len(bars) - 1
    last_c = bars[-1]["c"]
    closes = [b["c"] for b in bars]
    vols = [float(b.get("v") or 0) for b in bars]
    atr_v = atr14(bars)
    ema10 = ema(closes, 10)
    sma20 = sma(closes, 20)
    sma50 = sma(closes, 50)
    sma20_prev = sma(closes[:-5], 20) if len(closes) >= 25 else None
    sma20_up = sma20 is not None and sma20_prev is not None and sma20 > sma20_prev
    hh = Hs[-1][1] > Hs[-2][1]
    hl = P1[1] > P0[1]
    vol_base = sma(vols[:-1], 20) if len(vols) > 20 else None
    last_v = vols[-1] if vols else 0
    rvol20 = (last_v / vol_base) if vol_base else None
    p1_px = P1[1]
    lows_since_p1 = [b["l"] for b in bars[P1[0]:]]
    c2 = min(lows_since_p1) >= p1_px - 1e-9
    c3 = (R1 is not None) and (last_c > R1[1])
    c1 = False
    tl_note = "N/A"
    # 下降趋势线：条件1（站上下降趋势线）与 downtrend_tl_break 共用此来源。
    # 旧口径取「P1 之前两个枢轴高」：TEM 2026-09 取到 08-12@57.03 与 08-21@72.96
    # —— 那是一条**上升**线，外推到末根 97.99→111.65（当期价格仅 60-70），
    # 于是 declining=False、c1 永远 False。优先用近端下移局部高点检出
    # （见 detect_down_trendline），检出失败才退回旧口径。
    dline = detect_down_trendline(bars, atr_v)
    if dline is not None:
        tl_at_last = dline["tl_now"]
        c1 = last_c > tl_at_last
        tl_note = (
            f"下降趋势线@末根≈{round(tl_at_last, 2)}"
            f"（连 {dline['pb']['d']}高{dline['pb']['price']:.2f}→"
            f"{dline['pa']['d']}高{dline['pa']['price']:.2f}，"
            f"触及{dline['touches']}次/线上收盘{dline['viol']}根）"
        )
    elif h_a and h_b:
        tl_at_last = line_val(h_b, h_a, last_i)
        c1 = last_c > tl_at_last
        tl_note = (
            f"下跌段趋势线@末根≈{round(tl_at_last, 2)}"
            f"（连 {bars[h_b[0]]['d']}高{bars[h_b[0]]['h']:.2f}→{bars[h_a[0]]['d']}高{h_a[1]:.2f}）"
        )
    regime = classify_regime(last_c, ema10, sma20, sma50, sma20_up, hh, hl, c2, p1_px)
    passed = sum([c1, c2, c3])
    plat = living_platform(bars, Hs, atr_v)
    w_bottom = detect_w_bottom(bars, Hs, Ls, atr_v)
    bull_flag = detect_bull_flag(bars, Hs, atr_v)
    # 顶部标志 K 线（墓碑/上吊/射击/十字星/大阴线 + 次日确认制）。纯**否决**用，不改买区。
    _mkt = "ASH" if (ticker and is_ash(str(ticker).split(".")[0])) else "US"
    try:
        _bars_live = bool(is_live_bar(bars, market=_mkt))
    except Exception:
        _bars_live = False
    top_sig = TS_TOP.analyze_top_shapes(bars, atr_v=atr_v, live_last=_bars_live)
    ev = {
        "regime": regime,
        "passed": passed,
        "rvol20": rvol20,
        "ticker": ticker,          # T0 判定板块涨跌幅上限用（主板10%/双创20%）
        "top_signals": top_sig,
        "bars_live": _bars_live,
        "cond3_break_prior_high": c3,
        "c2": c2,
        "cond2_no_new_low": c2,
        "P0": {"i": P0[0], "price": P0[1]},
        "P1": {"i": P1[0], "price": P1[1]},
        "R1": {"i": R1[0], "price": R1[1]} if R1 else None,
        "platform": plat,
        "w_bottom": w_bottom,
        "bull_flag": bull_flag,
        "down_tl": (
            {
                "b": {"i": dline["pb"]["i"], "price": dline["pb"]["price"]},
                "a": {"i": dline["pa"]["i"], "price": dline["pa"]["price"]},
                "src": "local_highs",
                "touches": dline["touches"],
                "viol": dline["viol"],
            }
            if dline is not None else (
                {
                    "b": {"i": h_b[0], "price": h_b[1]},
                    "a": {"i": h_a[0], "price": h_a[1]},
                    "src": "pivots_before_p1",
                } if (h_a and h_b) else None
            )
        ),
    }
    meta = {
        "Hs": Hs, "Ls": Ls, "P0": P0, "P1": P1, "R1": R1,
        "h_a": h_a, "h_b": h_b, "last_c": last_c, "last_i": last_i,
        "ema10": ema10, "sma20": sma20, "sma50": sma50, "sma20_up": sma20_up,
        "hh": hh, "hl": hl, "rvol20": rvol20, "atr_v": atr_v,
        "c1": c1, "c2": c2, "c3": c3, "tl_note": tl_note,
        "regime": regime, "passed": passed,
        "plat": plat, "w_bottom": w_bottom, "bull_flag": bull_flag,
    }
    return ev, bars, meta


def evaluate(sym, data_file=None, eod=False, *, market_regime_enabled=False, regime_index=None,
             pullback_bars_15m=None):
    bars, last_q, qmeta = get_bars(sym, data_file)
    _us = qmeta or {}                       # 美股：session/as_of/prev_close
    sym_code = str(sym).split(".")[0] if sym else ""
    market = "ASH" if (is_ash(sym_code) or (data_file and sym_code.isdigit())) else "US"
    # 盘中：先把今日未收盘 bar 并入再判结构。不并的话突破当天引擎仍按昨收算，
    # 模式/买区整体滞后一天 —— 就是「已破平台却只给回踩价」的成因（INTC 9/17）。
    bars_closed = bars
    bars, live_bar = (bars, None) if eod else merge_intraday_bar(
        sym, bars, qmeta, market)
    stale_plan = None
    if live_bar is not None:
        ev_stale, _, _ = build_ev(bars_closed, ticker=sym_code)
        if ev_stale is not None:
            stale_plan = plan_entry(bars_closed, ev_stale, sym,
                                    market_regime_enabled=market_regime_enabled,
                                    regime_index=regime_index,
                                    pullback_bars_15m=pullback_bars_15m)
    # 盘中未收盘：默认禁止 recommend（量能不可判）；--eod 丢弃末根
    live = is_live_bar(bars, market=market)
    drop_live = bool(eod or False)
    ev, bars, meta = build_ev(bars, drop_live=drop_live, ticker=sym_code)
    if ev is None:
        return {"sym": sym, "verdict": "N/A", "reason": meta.get("reason", "无法判定"), "last": last_q}

    if live and not drop_live and live_bar is None:
        # 仍算出结构，但强制不买。注意：能吃上真实盘中 OHLC 时（live_bar 非空）
        # 不走这里 —— 那条路径给得出可执行结构，见下方「盘中口径」段。
        plan = plan_entry(bars, ev, sym,
                           market_regime_enabled=market_regime_enabled,
                           regime_index=regime_index,
                           pullback_bars_15m=pullback_bars_15m)
        plan["recommend"] = False
        plan["verdict"] = "盘中数据未收盘，量能不可判"
        plan["note"] = (
            "末根为未走完的当日 K 线：缩量/RVOL 全部不可信。"
            "请在 14:57 后重跑，或加 --eod 只吃到昨日收盘。"
        )
        out_live = {
            "sym": sym,
            "last": round(bars[-1]["c"], 2),
            "last_date": bars[-1]["d"],
            "intraday": True,
            "mode": plan["mode"],
            "verdict": plan["verdict"],
            "recommend": False,
            "note": plan["note"],
            "buy_zone": plan["buy_zone"],
            "stop_plan": plan.get("stop_plan"),
            "targets": plan.get("targets"),
            "spot_quote": last_q,
            "session": _us.get("session") or None,
            "as_of": _us.get("as_of"),
        }
        # ★ 2026-12-01：本分支同样是「重建」，均线闸结论必须一起带出，
        #   否则盘中重跑的报告与 plan_entry 给出两套口径。
        for _k in ("ma_lifecycle", "ma_lifecycle_veto", "ma_lifecycle_tier2",
                   "size_scale_lifecycle", "mode_before_lifecycle", "short_allowed"):
            if plan.get(_k) is not None:
                out_live[_k] = plan[_k]
        return out_live

    plan = plan_entry(bars, ev, sym,
                       market_regime_enabled=market_regime_enabled,
                       regime_index=regime_index,
                       pullback_bars_15m=pullback_bars_15m)
    setup = plan["setup"]
    recommend = plan["recommend"]
    note = plan["note"]
    verdict = plan["verdict"]
    plat = meta["plat"]
    last_c = meta["last_c"]
    if (
        plat and plat.get("kind") == "pressing"
        and last_c is not None and last_c <= plat["price"]
        and plan["mode"] == "wait"
    ):
        prefix = f"活平台沿 {round(plat['price'], 2)} 未破"
        if prefix not in (note or ""):
            note = f"{prefix}。{note}" if note else prefix
    if plat is None:
        extra = "无有效活平台沿（不回落旧 R1 作突破位）"
        if extra not in (note or ""):
            note = f"{extra}。{note}" if note else extra

    def rnd(v):
        if v is None:
            return None
        return round(v, 2)

    P0, P1, R1 = meta["P0"], meta["P1"], meta["R1"]
    h_a, h_b = meta["h_a"], meta["h_b"]
    w_bottom, bull_flag = meta["w_bottom"], meta["bull_flag"]
    out = {
        "sym": sym,
        "last": rnd(last_c),
        "last_date": bars[-1]["d"],
        "spot_quote": last_q,
        "session": _us.get("session") or None,
        "as_of": _us.get("as_of"),
        "P0": {"i": P0[0], "d": bars[P0[0]]["d"], "price": rnd(P0[1])},
        "P1": {"i": P1[0], "d": bars[P1[0]]["d"], "price": rnd(P1[1])},
        "regime": meta["regime"],
        "setup": setup,
        "path": plan["path"],
        "mode": plan["mode"],
        "priority": plan["priority"],
        "hh": meta["hh"],
        "hl": meta["hl"],
        "ema10": rnd(meta["ema10"]),
        "sma20": rnd(meta["sma20"]),
        "sma50": rnd(meta["sma50"]),
        "sma20_up": meta["sma20_up"],
        "rvol20": rnd(meta["rvol20"]),
        "atr14": rnd(meta["atr_v"]),
        "days_above_r1": plan["days_above_r1"],
        "days_above_platform": plan["days_above_platform"],
        "cond1_trendline_break": meta["c1"],
        "cond1_note": meta["tl_note"],
        "cond2_no_new_low": meta["c2"],
        "cond3_break_prior_high": meta["c3"],
        "passed": meta["passed"],
        "verdict": verdict,
        "recommend": recommend,
        "note": note,
        "intraday": False,
        "stop_plan": plan.get("stop_plan"),
        "targets": plan.get("targets"),
    }
    if R1:
        out["R1"] = {"i": R1[0], "d": bars[R1[0]]["d"], "price": rnd(R1[1])}
    if plat:
        out["platform"] = {
            "i": plat["i"],
            "d": bars[plat["i"]]["d"],
            "price": rnd(plat["price"]),
            "kind": plat.get("kind"),
            "days_above": plat.get("days_above"),
        }
    if w_bottom:
        out["w_bottom"] = {
            "l1": {**w_bottom["l1"], "price": rnd(w_bottom["l1"]["price"])},
            "l2": {**w_bottom["l2"], "price": rnd(w_bottom["l2"]["price"])},
            "neckline": rnd(w_bottom["neckline"]),
            "neck_d": w_bottom.get("neck_d"),
            "span": w_bottom.get("span"),
        }
    if bull_flag:
        out["bull_flag"] = {
            "pole_d0": bull_flag.get("pole_d0"),
            "pole_d1": bull_flag.get("pole_d1"),
            "pole_lo": rnd(bull_flag.get("pole_lo")),
            "pole_hi": rnd(bull_flag.get("pole_hi")),
            "tl_now": rnd(bull_flag.get("tl_now")),
            "days_above_tl": bull_flag.get("days_above_tl"),
            "pb": bull_flag.get("pb"),
            "pa": bull_flag.get("pa"),
            # 硬条件①的取证：旗面低点 vs 旗杆「最后一根大阳」的最低点
            "flag_len": bull_flag.get("flag_len"),
            "flag_low": rnd(bull_flag.get("flag_low")),
            "anchor": ({k: (rnd(v) if k == "price" else v)
                        for k, v in (bull_flag.get("anchor") or {}).items()} or None),
            "undercut": bull_flag.get("undercut"),
        }
    if h_a and h_b:
        out["trendline_at_last"] = rnd(line_val(h_b, h_a, meta["last_i"]))
    out["buy_zone"] = plan["buy_zone"]
    # ★ T0 并行入口必须透传（2026-09-22 修）。
    #   plan_entry() 一直在算 `ma_reclaim` / `tier_t0`，但本函数是**重建** out（只挑字段），
    #   漏了这两个键 —— 于是 watch_cn / pool_us（直接调 plan_entry）看得到 T0，
    #   而 battle_analyze（调 evaluate）写出的报告**看不到**。实测 688428 诺诚健华：
    #   09-21 收复全部均线、09-22 过昨高，T0 早已成立，报告里却只有 T2 回踩单，
    #   用户直接反问「为什么我觉得像 T0 的变种」。
    #   纯透传，不改 mode / recommend 语义（T0 是并行执行方案，先到先做）。
    #   ★ 2026-09-24 追加 `t0_held_for_ride`：line_ride 态下 T0 不接管，若这个
    #     标记被 rebuild 丢掉，报告就看不出「T0 条件成立但不该追」的原因。
    for _k in ("execution_block", "vcp_pullback", "pullback_setup", "pullback_authority", "pullback_legacy",
               "pullback_legacy_superseded", "pullback_skipped_for_breakout",
               "exit_plan", "near_wall", "near_wall_r", "pullback_target",
               "ma_reclaim", "tier_t0", "t0_held_for_ride", "t0_tail",
               "meteor_pit", "meteor_pit_superseded_mode",
               "ma_ride", "ride_priority",
               "ride_redirected", "ma_ride_week", "ma_ride_month",
               "top_signal", "top_signal_veto",
               "month_super_yin", "month_one_star", "month_star_pair",
               "month_merged_star", "blacklist",
               "market_regime", "market_regime_veto",
               # ★ 2026-12-01：均线生命周期主闸（老罗定的方向闸）也必须透传。
               #   本函数是重建 out（只挑字段），漏一次就等于报告层看不到闸门结论 ——
               #   实测 688072 拓荆：plan_entry 已判 P2 次级档，battle_analyze 写出的
               #   analysis.json 里 plan 无 ma_lifecycle，报告只能显示「第三条判据未参与」。
               #   与 ma_reclaim/tier_t0 漏传同一类 bug，白名单漏键是老毛病。
               "ma_lifecycle", "ma_lifecycle_veto", "ma_lifecycle_tier2",
               "size_scale_lifecycle", "mode_before_lifecycle", "short_allowed"):
        if plan.get(_k) is not None:
            out[_k] = plan[_k]

    # ---- 盘中（未收盘）口径 -------------------------------------------------
    # live_bar 非空 = 今日未收盘 K 线已并入结构。买区/模式随之刷到突破位，
    # 不再是昨收口径的回踩位；但仍要声明「盘中价非收盘价」并给出尾盘复核时点。
    if live_bar is not None:
        _clk = us_session_clock(_us)[1]
        _tail = _clk is not None and _clk >= 15 * 60 + 45
        out["intraday"] = True
        out["intraday_bar"] = {
            "d": live_bar["d"], "o": rnd(live_bar["o"]), "h": rnd(live_bar["h"]),
            "l": rnd(live_bar["l"]), "c": rnd(live_bar["c"]), "v": live_bar.get("v"),
        }
        out["confirm_at"] = "尾盘（北京时间 03:45–04:00 / ET 15:45–16:00）"
        out["verdict"] = "盘中·" + str(out.get("verdict") or "")
        out["note"] = (
            f"【盘中口径·未收盘】{_us.get('as_of') or ''} 现价 {rnd(live_bar['c'])}"
            f"（今日 {rnd(live_bar['o'])}/{rnd(live_bar['h'])}/{rnd(live_bar['l'])}）；"
            f"已并入今日未收盘 K 线，结构/买区按盘中刷新（非昨收口径）。"
            + ("已到尾盘时段，可按现价定夺。" if _tail else
               "盘中价非收盘价：以尾盘复核为准，收盘仍成立才动手。")
            + "今日量为盘中累计按已走时段折算的预计全日量（量比口径），含外推成分。"
            f" ｜ {note or ''}"
        )

    _pbsrc = (stale_plan or plan).get("pre_breakout")
    if _pbsrc:
        pb = dict(_pbsrc)
        if live_bar is not None:
            _trig = pb.get("trigger")
            _h, _o = live_bar.get("h"), live_bar.get("o")
            if _trig is not None and _h is not None and _h >= _trig:
                pb["triggered"] = True
                pb["fill_px"] = rnd(_o if (_o is not None and _o >= _trig) else _trig)
                pb["status"] = (
                    f"已触发（今日最高 {rnd(_h)} ≥ 触发价 {_trig}）→ 该埋伏单已成交，"
                    f"按计划持有，不再回头等回踩")
            elif _trig is not None:
                pb["triggered"] = False
                pb["status"] = f"未触发（今日最高 {rnd(_h)} < 触发价 {_trig}）→ 继续挂着"
        out["pre_breakout"] = pb
        _t = pb.get("trigger")
        if pb.get("triggered"):
            out["verdict"] = f"命中预案单 {pb.get('fill_px')}｜{out.get('verdict')}"
        elif _t is not None and "预备突破单" not in str(out.get("verdict") or ""):
            out["verdict"] = f"预备突破单 {_t}｜{out.get('verdict')}"
    # ★ 2026-09-26：「贴线待突破」预警透传（与 prep break 同族，但条件含量能）
    _kesrc = (stale_plan or plan).get("knife_edge")
    if _kesrc:
        ke = dict(_kesrc)
        _lv = ke.get("level")
        if live_bar is not None and _lv is not None:
            _o = live_bar.get("o")
            _ok = _o is not None and _o >= _lv
            ke["open_ok"] = bool(_ok)
            ke["status"] = (
                f"今日开盘 {rnd(_o)} {'≥' if _ok else '<'} 线值 {_lv} ⇒ "
                + ("不低开，条件一成立；" if _ok else "低开 ⇒ 本档不成立；")
                + f"条件二：量需 ≥{ke.get('rvol_min')}×近5日均量才买（缩量不追）"
            )
        out["knife_edge"] = ke
    return out


def _market_dir_for_sym(sym):
    """按标的判定市场子目录：首字符为数字(含北交所/科创板/主板6位代码)→out_cn，字母→out_us。"""
    if sym is None:
        return None
    s = str(sym).strip()
    if not s:
        return None
    return "out_cn" if s[0].isdigit() else "out_us"


def resolve_out_path(out_path, syms):
    """若 --out 给的是裸文件名(无目录分隔)，按市场自动重定向到 out_cn/ 或 out_us/；
    若已带目录或无法判定市场，则保持原样。"""
    if not out_path:
        return out_path
    if os.path.basename(out_path) != out_path:
        return out_path  # 已含目录，不重定向
    # 裸文件名优先从文件名解析 sym（约定 out_<SYM>[_eod].json）
    base = out_path
    name = os.path.splitext(base)[0]
    cand = name[len("out_"):] if name.startswith("out_") else name
    for suf in ("_eod2", "_eod"):
        if cand.endswith(suf):
            cand = cand[: -len(suf)]
            break
    mdir = _market_dir_for_sym(cand)
    if mdir is None and syms:
        mdir = _market_dir_for_sym(syms[0])  # 回退：用首个标的判定
    if mdir is None:
        return out_path
    return os.path.join(mdir, base)


if __name__ == "__main__":
    args = sys.argv[1:]
    syms, data_map = [], {}
    eod = False
    out_path = None
    market_regime_enabled = False          # 2026-12-16 起默认关闭（A股回测无筛选力）
    regime_index = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--data":
            spec = args[i + 1]
            i += 2
            if "=" in spec:
                k, v = spec.split("=", 1)
                data_map[k.upper()] = v
            else:
                if syms:
                    data_map[syms[-1].upper()] = spec
            continue
        if a == "--eod":
            eod = True
            i += 1
            continue
        if a == "--market-regime":
            market_regime_enabled = True
            i += 1
            continue
        if a == "--no-market-regime":
            market_regime_enabled = False
            i += 1
            continue
        if a == "--regime-index":
            regime_index = args[i + 1]
            i += 2
            continue
        if a == "--out":
            out_path = args[i + 1]
            i += 2
            continue
        syms.append(a)
        i += 1
    if not syms:
        syms = ["CF", "LLY", "MU", "TEM", "RVMD"]

    res = []
    for s in syms:
        df = data_map.get(s.upper())
        try:
            r = evaluate(s, df, eod=eod, market_regime_enabled=market_regime_enabled,
                         regime_index=regime_index)
        except Exception as e:
            r = {"sym": s, "verdict": "ERR", "reason": f"{type(e).__name__}: {e}"}
        res.append(r)
        print(f"=== {s} ===")
        for k, v in r.items():
            if k in ("buy_zone", "stop_plan", "targets", "w_bottom", "bull_flag", "P0", "P1", "R1", "platform", "pre_breakout", "knife_edge"):
                print(f"  {k}: {v}")
            elif k not in ("note",) and not isinstance(v, (dict, list)):
                print(f"  {k}: {v}")
        if r.get("note"):
            print(f"  note: {r['note']}")
        print(f"  verdict: {r.get('verdict')}")

    out_path = resolve_out_path(out_path, syms)
    if out_path:
        mdir = os.path.dirname(out_path)
        if mdir:
            os.makedirs(mdir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res if len(res) > 1 else res[0], f, ensure_ascii=False, indent=2, default=str)
        print(f"-> {out_path} written")
