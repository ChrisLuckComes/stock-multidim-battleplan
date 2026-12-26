#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场 A 股日线数据层：baostock（免费·无 token·无限流）+ SQLite 增量缓存。

⚠ 源兜底（2026-10-19 老罗拍板）：本机出网不通 baostock 时，refresh 自动降级腾讯
前复权(qfq)源，不会被单源卡死。baostock 登录带 8s 超时探针，超时/失败即切腾讯。
源选择：--source auto(默认, baostock→腾讯) / baostock(强制) / tencent(强制) / akshare(强制)。

⚑ akshare 盘后源（2026-12-17 老罗「接入 akshare 作为 A 股盘后源，和 baostock 互补」）：
  适配层 `screener/ak_store.py`（东财 em → 腾讯 tx → 新浪 sina 自动降级；前复权与
  baostock adjustflag='2' 同口径）。互补点：① 北交所（baostock 无 bj）改走 akshare；
  ② baostock 登录超时/失败 → 先降 akshare 再落腾讯；③ 当日 bar 补齐（ensure_today_bars）
  腾讯合成仍失败的票，用 akshare 日线再试一次。
  开关 ASH_AK_FALLBACK：默认开，设 "0" 关掉上述「自动」互补；显式 --source akshare 不受限。

⚠ 轻量增量（2026-10-19 老罗拍板）：基础数据已存在时，腾讯源**不重拉 800 天历史**，
只复核最近 ~45 自然日 qfq 尾段（抓除权漂移）+ 分钟线合成「今日 1 根」补缺 →
全市场刷新从 ~8min 降到 ~2min。仅 --full / 基础缺失(末根距今天数>STALE_GUARD) /
检出除权漂移的票才走整票全量重拉（只重拉那只，不波及其他）。


为什么这么建（老罗 2026-10-19 拍板）
-----------------------------------
`scan_all/scanner.py` 原来逐只走新浪取日线 —— 全市场 ~5000 只批量抓取会触发
HTTP 456 限流，成片失败还被静默计入 skipped（结果缺票且看不出来）。改成本层后：

  universe（股票清单）: 东财 clist **一次性**拉取 → 落库（1 个请求，不逐只抓）
  日线数据           : baostock（免费、无需注册、无限流）→ SQLite 增量缓存

★ 复权口径（必须钉死，别照抄 Sequoia-X）
---------------------------------------
`adjustflag='2'` = **前复权**。⚠ 与 bars_source（sina 主力，**不复权**）口径
**刻意不同**（2026-10-19 纠错：原 docstring 误称「与东财/新浪口径一致」——东财路径
早已不存在、新浪亦钉死不复权）。本层服务全市场**横向排序**，必须消除除权断裂；
bars_source 服务**战术执行**，必须与实盘同口径。两个数据层各司其职，
**不许互相「统一」**（复权/不复权之争的完整论证见 AGENTS.md 1h 节）。
Sequoia-X 默认用**后复权**，照抄会让历史价位整体漂移，结构判定全错位。

⚠ 前复权的增量陷阱
------------------
前复权序列以「最新」为基准：个股一旦除权，**全历史价格都会变**。所以不能只追加
新 bar —— 这里用 `OVERLAP` 重叠校验：增量时多拉最近 N 根与库内重叠比对，差异超
阈值就整票全量重拉。

用法
----
  python screener/bao_store.py --refresh-universe       # 拉/更新全市场清单
  python screener/bao_store.py --refresh                # 增量更新全部日线（auto 源）
  python screener/bao_store.py --refresh --full         # 全量重拉（首次/修复）
  python screener/bao_store.py --refresh --limit 300    # 只更新前 300 只（试跑）
  python screener/bao_store.py --refresh --source tencent   # 强制腾讯前复权源
  python screener/bao_store.py --refresh --source akshare   # 强制 akshare 盘后源（沪深京）
  python screener/bao_store.py --stat                   # 库内统计

北交所（8xxxxx / 920）：baostock 没有这个市场。清单不再因「30% 未覆盖」丢掉；
日线走腾讯 newfqkline 前复权（web.ifzq 对 bj 只回当日 1 根）。沪深增量仍走 baostock。
"""
import os
import sys
import time
import json
import sqlite3
import datetime
import urllib.request
import urllib.parse
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import ash_market  # noqa: E402  A股代码→市场判定唯一真源（920=北交所 bj；指数按前缀）

DB_PATH = os.path.join(_ROOT, "data", "screener.db")

ADJUST = "2"            # 前复权（1=后复权 2=前复权 3=不复权）
# ⚠ 起始日直接决定回填耗时（实测 baostock 取数成本 ≈ 0.75ms/根，与数据量线性相关）：
#   2024-01-01 → ~670 根/只 = 2.56s/只（全市场 5225 只 ≈ 2.7 小时，不可用）
#   2025-07-01 → ~320 根/只 ≈ 0.30s/只（覆盖 MA50 + 250 日分位 + 结构判定，够用）
#   需要更长历史时用 --start 显式覆盖（如回测场景）。
DEFAULT_START = "2025-07-01"
OVERLAP_DAYS = 30       # 增量时回退的自然日 → 保证 ≥10 个交易日重叠用于校验
MIN_BARS = 60           # 少于此数的票视为数据不足（停牌/次新）
DIFF_TOL = 0.005        # 重叠校验容差 0.5%
# ⚠ 轻量增量（2026-10-19 老罗拍板）：基础数据已存在时，腾讯源不重拉 800 天历史，
#   只复核最近尾段 + 合成「今日 1 根」。下列两常量控制轻量模式的边界。
STALE_GUARD = 12        # 库末根距今天数 ≤ 此值 ⇒ 视为「基础已存在」→ 走轻量增量；否则降级全量
TAIL_CAL_DAYS = 45      # 轻量模式只复核最近 ~45 自然日（≈30 交易日）qfq 尾段，抓除权漂移
UA = "Mozilla/5.0"
# ⚠ 降频节流（2026-10-19 老罗拍板「降低频率避免被限流」）：腾讯 fqkline 主机对本机高频
#   并发极敏感（step① 全量 5000×800 曾把它打挂，连累 scr_chip 降级也 501）。每次取数后
#   强制节流，把有效速率压到 ~单线程 5~8 req/s，宁可慢也不触发封禁。
TENCENT_THROTTLE = 0.12
# 当日 bar 成片失败：先等再只重试失败的代码。第一轮并发失败后立刻重打，
# 源还在限流里，第二次同样空。扫描在本函数返回后才开始，所以这轮必须做完再返回。
FILL_BURST_MIN = 50
FILL_BURST_WAIT = 600
FILL_BURST_GAP = 0.3
# ⚑ 腾讯**日K**（第三级兜底）的全局限速：跨线程的最小请求间隔（秒）。
#   ⚠ 2026-10-28（老罗「换源」定案）实测：fqkline 主机对本机高频并发**极敏感** ——
#   8 并发打 372 只（≈124 req/s）能成，但**紧接着整片 501 封禁**（连 minute/query
#   路径一起挂，分钟线兜底随之失效）。⇒ 第三级必须走全局限速，无论几个 worker 在跑，
#   请求间隔恒 ≥ TENCENT_THROTTLE（≈8 req/s），宁可慢也不触发封禁。
TXDAY_THROTTLE_LOCK = threading.Lock()
TXDAY_LAST_TS = [0.0]
# 第三级日K 的取数窗口：target 前后各留几天，覆盖「停牌/非交易日」错位。
TXDAY_LOOKBACK = 15
TXDAY_LOOKAHEAD = 5
TXDAY_COUNT = 40
# ⚑ akshare 盘后源全局限速（2026-12-17）：跨线程的最小请求间隔（秒）。akshare 内部
#   无节流，东财/腾讯/新浪都对高频敏感 ⇒ 统一在这里压到 ~10 只/秒，宁可慢也不封。
AK_THROTTLE = float(os.environ.get("AK_THROTTLE", "0.10") or 0.10)
AK_THROTTLE_LOCK = threading.Lock()
AK_LAST_TS = [0.0]


def _ak_store():
    """惰性拿 akshare 适配模块（`screener/ak_store.py`，不 import akshare 本身）。"""
    try:
        from screener import ak_store as _m
        return _m
    except Exception:  # noqa: BLE001
        return None


def _ak_available():
    m = _ak_store()
    try:
        return bool(m is not None and m.available())
    except Exception:  # noqa: BLE001
        return False


def _ak_fallback_enabled():
    """自动互补开关（默认开）：baostock 挂了降 akshare、北交所走 akshare、当日 bar 兜底。"""
    return os.environ.get("ASH_AK_FALLBACK", "1") != "0"


def _ak_throttle():
    """akshare 全局限速（跨线程）：保证相邻两次取数间隔 ≥ AK_THROTTLE 秒。"""
    if AK_THROTTLE <= 0:
        return
    with AK_THROTTLE_LOCK:
        wait = AK_THROTTLE - (time.time() - AK_LAST_TS[0])
        if wait > 0:
            time.sleep(wait)
        AK_LAST_TS[0] = time.time()


# ────────────────────────────── 代码工具 ──────────────────────────────
def market_of(code):
    """裸代码 → sh / sz / bj。

    ⚑ 2026-10-21（老罗「彻底修复」）：委托唯一真源 `ash_market.split_code`。
    原实现用 `lstrip("sh.")` **字符集**剥离前缀 ⇒ 'sh000001'（上证指数）被剥成
    '000001' → 判成 **sz** ⇒ 腾讯/新浪源都拼错标的 ⇒ 指数当日 bar 永远补不上 ⇒
    宽基停在 T-3 ⇒ 扫描基准日陈旧 ⇒ 拿 T-1 数据判出「今日信号」（爱博医疗 W底误判）。
    """
    return ash_market.market_prefix(code)


def bscode(code):
    """裸代码 → baostock 带前缀代码（sh.600585）。"""
    m, d = ash_market.split_code(code)
    return "%s.%s" % (m, d)


def board_of(code):
    """裸代码 → 板块标签（与 gates/market_regime.BROAD_BY_BOARD 对齐）。"""
    m, d = ash_market.split_code(code)
    if d.startswith(("688", "689")):
        return "star"
    if d.startswith(("300", "301", "302")):
        return "cyb"
    return m if m in ("sh", "sz") else "bj"


def _today_bj():
    return datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))
    ).strftime("%Y-%m-%d")


def _latest_trade_day(day=None):
    """最近一个工作日（周六/周日回退到周五）—— 刷新与合成目标日的**唯一默认**。

    ⚑ 2026-12-26 修（周末刷新把周五分钟线错标成周六）：
      `_today_bj()` 是**日历日**；周六/周日直接跑刷新时 target=周末，
      合成层取到「周五分钟线」却贴上 target（周六）的日期入库，
      与 12-20 周日污染 3099 行同源。⇒ 默认目标日一律走本函数。
      只回退周末；法定节假日由「源端无当日 bar」+ 占位守卫 + 扫描 fail-closed 兜住。
    """
    d = day or _today_bj()
    if isinstance(d, str):
        d = datetime.date.fromisoformat(d)
    elif isinstance(d, datetime.datetime):
        d = d.date()
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.isoformat()


# ────────────────────────────── SQLite ──────────────────────────────
def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS stocks (
            code    TEXT PRIMARY KEY,
            name    TEXT,
            market  TEXT,
            board   TEXT,
            updated TEXT
        );
        CREATE TABLE IF NOT EXISTS bars (
            code TEXT NOT NULL,
            d    TEXT NOT NULL,
            o    REAL, h REAL, l REAL, c REAL, v REAL,
            PRIMARY KEY (code, d)
        );
        CREATE INDEX IF NOT EXISTS ix_bars_code_d ON bars(code, d);
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
        """
    )
    conn.commit()


def meta_get(conn, k, default=None):
    r = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def meta_set(conn, k, v):
    conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, v))
    conn.commit()


# ────────────────────────────── baostock 取数 ──────────────────────────────
def _rows(rs):
    """baostock Result → list[dict]。

    ⚠ 不用 rs.get_data()：baostock 老库内部用 DataFrame.append，在 pandas ≥2.0
      已移除，会抛 AttributeError（query_all_stock / query_stock_basic 实测踩到）。
      这里直接读 rs.fields + rs.data 自己组装，绕开兼容性问题。
    """
    if rs is None or getattr(rs, "error_code", "-1") != "0":
        return []
    fields = list(rs.fields or [])
    return [dict(zip(fields, row)) for row in (rs.data or [])]


def bao_login():
    import baostock as bs
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError("baostock login 失败: %s %s" % (lg.error_code, lg.error_msg))
    return bs


def bao_login_safe(timeout=8):
    """带超时探针：baostock 在本机出网不通时会**挂死**，必须限时。

    返回已登录的 bs 模块；超时（线程未结束）或登录失败返回 None —— 交由腾讯源兜底，
    绝不让整条刷新卡在 baostock 登录上（2026-10-19 本机出网不通，原 refresh 挂 50min）。
    baostock 是可选依赖：没装同样返 None（2026-12-17，交给 akshare/腾讯互补），不抛错。
    """
    try:
        import baostock as _bs
    except ImportError:
        return None
    holder = {}

    def _do():
        try:
            lg = _bs.login()
            if getattr(lg, "error_code", "-1") == "0":
                holder["bs"] = _bs
            else:
                holder["err"] = getattr(lg, "error_msg", "login!=0")
        except Exception as e:  # noqa: BLE001
            holder["err"] = e

    th = threading.Thread(target=_do, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return None  # 超时 → 视为不可用
    return holder.get("bs")


def fetch_daily(bs, code, start=DEFAULT_START, end=None):
    """拉单只前复权日线，返回 bars=[{d,o,h,l,c,v}]（旧→新）。"""
    end = end or _today_bj()
    rs = bs.query_history_k_data_plus(
        bscode(code),
        "date,open,high,low,close,volume",
        start_date=start, end_date=end, frequency="d", adjustflag=ADJUST,
    )
    bars = []
    for row in _rows(rs):
        try:
            bars.append({
                "d": str(row["date"]),
                "o": float(row["open"]),
                "h": float(row["high"]),
                "l": float(row["low"]),
                "c": float(row["close"]),
                "v": float(row["volume"]),
            })
        except (TypeError, ValueError, KeyError):
            continue
    return bars


def _parse_tencent_rows(arr, code, start, end):
    """腾讯 qfq 行 → bars。顺序 [date, open, close, high, low, vol]。

    ⚠⚑ **成交量单位按板块分两种（2026-10-28 根因修复）**：
       · 科创板(688/689)：腾讯 fqkline 直接返回「股」（与 baostock 的 v 同口径，
         无需 ×100；已对 688781/688050 等实证，长历史 2025→2026 一致）；
       · 主板/创业板/北交所：返回「手」，需 ×100 对齐 baostock。
    此前无条件 `float(row[5]) * 100` ⇒ 565 只科创板历史量被放大 100 倍，换手率
    虚高 86%~453% ⇒ SCR/主成本/RVOL 全线失真。该问题在 scr_chip._resolve_vol_scale
    (2026-10-26) 已实证并修了**分析侧**，**入库侧漏改**直到本次才一并修。
    """
    mk, d = ash_market.split_code(code)
    is_star = d.startswith(("688", "689"))
    scale = 1.0 if is_star else 100.0
    bars = []
    for row in arr or []:
        try:
            d_ = str(row[0])
            if d_ < start or d_ > end:
                continue
            bars.append({
                "d": d_,
                "o": float(row[1]),
                "c": float(row[2]),
                "h": float(row[3]),
                "l": float(row[4]),
                "v": float(row[5]) * scale,
            })
        except (TypeError, ValueError, IndexError):
            continue
    return bars


def _tencent_kline_urls(tcode, start, end, count, bj, fq="qfq"):
    """沪深只用 web.ifzq。北交所这条接口只回当日 1 根，历史前复权在 newfqkline。

    ⚑ fq：复权口径。默认 qfq（前复权，与库内 baostock adjustflag='2' 同口径）；
      传 "0" = 不复权（当日 bar 取值与 qfq 相同，但部分 host 上更不易被限流）。
    """
    primary = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,%s,%s,%d,%s"
               % (tcode, start, end, int(count), fq))
    urls = [primary]
    if bj:
        urls.append(
            "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
            "?param=%s,day,%s,%s,%d,%s" % (tcode, start, end, int(count), fq)
        )
    return urls


def fetch_daily_tencent(code, start=DEFAULT_START, end=None, count=800):
    """腾讯前复权(qfq)日线兜底源 → [{d,o,h,l,c,v}](旧→新)，v 由「手」换算成「股」。

    ⚑ 与 baostock(adjustflag='2' 前复权)同口径；成交量腾讯是「手」，×100 对齐 baostock
      的 v 字段（2026-10-19 对拍 600000：腾讯 922942 手 = 库内 92294209 股，正好 ×100）。
    ⚑ 解析路径 data[code].qfqday；腾讯数组顺序为 [date, open, **close**, high, low, vol]
      （close 在 high/low 之前，是腾讯的怪序，别照抄成 [o,h,l,c]）。
    ⚑ 用于本机 baostock 出网不通时的兜底（grok 那台盒子也是腾讯拉前复权日线）。
    ⚑ 北交所：web.ifzq 只回 1 根，根数不足时改打 newfqkline（沪深不走这条）。
    """
    end = end or _today_bj()
    bj = market_of(code) == "bj"
    tcode = "".join(ash_market.split_code(code))   # ⚑ 2026-10-21：带前缀代码按前缀（指数不误判）
    best = []
    for url in _tencent_kline_urls(tcode, start, end, count, bj):
        for _ in range(2):
            try:
                txt = _http_get(url, timeout=20, referer="https://gu.qq.com/")
                js = json.loads(txt)
                node = (js.get("data") or {}).get(tcode)
                if not node:
                    break
                arr = node.get("qfqday") or node.get("day") or []
                bars = _parse_tencent_rows(arr, code, start, end)
                if len(bars) > len(best):
                    best = bars
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        if not bj or len(best) >= MIN_BARS:
            break
    return best


def _resolve_intraday_volume(cum, ref_v=None, ref_max_v=None):
    """腾讯分钟线累计量 → 「股」。

    ⚑ 腾讯分钟线 cum 的单位**因票而异**（实测 688050 已是「股」、600000 是「手」）。
    固定 ×100 会把部分票放大 100 倍 → 直接毁掉 RVOL 闸门（老罗 2026-10-21 实证：
    DB v=280599500 vs 真实 ~280 万）。故用库内参照量**自适应**，并加历史极值硬保护。
    """
    v = float(cum)
    if ref_v and ref_v > 0:
        r = v / ref_v
        # ⚑ 2026-10-28 修（339 只科创板成交量被放大 100 倍的真凶）：
        #   原判据 `0.2 <= r <= 5.0` **区间太窄** —— 真实放量 5 倍以上就被判成「手」
        #   再 ×100（当天 688783 真实放量 9.0 倍 → 库里写成 899 倍，RVOL 闸门全线失真）。
        #   「手→股」的错位必然是 **~0.01 量级**（正好差 100 倍），不可能落在 0.1~30；
        #   而真实单日放量到 9 倍、20 倍都很常见 ⇒ 上界必须放宽到 30。
        if 0.08 <= r <= 30.0:
            return v                    # 与库内同量级 ⇒ 已是「股」
        v = v * 100.0                    # 差约 100 倍 ⇒ cum 是「手」
    else:
        v = v * 100.0
    # 放大后若超过历史极值 30 倍 ⇒ 说明原值才是「股」，宁可退回原值也不写错量纲
    if ref_max_v and ref_max_v > 0 and v > ref_max_v * 30.0:
        return float(cum)
    return v


def _txday_throttle():
    """全局限速：保证腾讯 fqkline 的**相邻请求间隔** ≥ TENCENT_THROTTLE（跨线程）。

    ⚑ 2026-10-28 实证：fqkline 主机对本机高频极敏感 —— 8 并发 ≈124 req/s 能成，
    但**紧接着整片 501 封禁**（连 minute/query 路径一起挂）。故第三级日K 的
    所有线程共用一把锁，把有效速率压到 ~8 req/s。
    """
    with TXDAY_THROTTLE_LOCK:
        now = time.time()
        gap = now - TXDAY_LAST_TS[0]
        if gap < TENCENT_THROTTLE:
            time.sleep(TENCENT_THROTTLE - gap)
        TXDAY_LAST_TS[0] = time.time()


def _tx_day_rows(code, count=TXDAY_COUNT):
    """腾讯 **日K** 原始行 → {d: (o,c,h,l,v_raw)} 或 None。

    ⚑ v_raw **原样返回、不换算** —— 腾讯 fqkline 的 v 单位在本仓库两处文档结论相反
      （bao_store 600000 实测「手」×100 / scr_chip 688781 实测「股」），
      绝不断言，由 `_resolve_tx_day_volume` 与库内同日 bar **对拍**定夺。

    ⚑ 取数变体：**qfq**（前复权，与库内同口径）优先，失败再试**不复权**（fqt=0）
      —— 当日 bar 在两种口径下取值相同（复权因子在最新日为 1），
      但不复权变体在某些 host 上更不容易被限流（2026-10-28 实测）。
    """
    mk, digits = ash_market.split_code(code)
    tcode = mk + digits
    bj = (mk == "bj")
    urls = []
    for fq in ("qfq", "0"):
        urls.extend(_tencent_kline_urls(tcode, "", "", count, bj, fq=fq))
    for url in urls:
        for _ in range(2):
            _txday_throttle()
            try:
                txt = _http_get(url, timeout=20, referer="https://gu.qq.com/")
                js = json.loads(txt)
                node = (js.get("data") or {}).get(tcode) or {}
                arr = node.get("qfqday") or node.get("day") or []
                rows = {}
                for row in arr:
                    try:
                        rows[str(row[0])] = (float(row[1]), float(row[2]), float(row[3]),
                                             float(row[4]), float(row[5]))
                    except (TypeError, ValueError, IndexError):
                        continue
                if rows:
                    return rows
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        if not bj:
            break
    return None


def _resolve_tx_day_volume(rows, db_bars, v_raw, target):
    """腾讯日K 的 v → 「股」（对齐库内 baostock 口径）→ float 或 None。

    ★ **绝不断言单位**（仓库两处文档结论相反）⇒ 与**库内同日 bar 对拍**定夺：
      取最近若干重叠日算相对误差 |tx*scale − db| / db，scale ∈ {1(已是股), 100(是手)}，
      选误差最小的那档；**最佳误差仍 >10% ⇒ 弃用（None）** ——
      宁可缺一根 bar，也不写错量纲（错 100 倍 ⇒ RVOL 闸门全线失真且静默）。

    无重叠日时退回 `_resolve_intraday_volume` 自适应（ref_v / ref_max_v 兜底）。
    """
    if not db_bars:
        return None
    db_by_d = {}
    for b in db_bars:
        try:
            db_by_d[str(b["d"])] = float(b["v"])
        except (TypeError, ValueError, KeyError):
            continue
    # 取最近 5 个重叠日做对拍（越近越代表当前口径；**含 target 同日** —— 同一根 bar
    # 的量直接比，是最硬的校准）
    pairs = []
    for d in sorted(db_by_d, reverse=True):
        if d in rows:
            tv = rows[d][4]
            dv = db_by_d[d]
            if dv > 0 and tv > 0:
                pairs.append((tv, dv))
        if len(pairs) >= 5:
            break
    if not pairs:
        return None
    best, best_err = None, None
    for scale in (1.0, 100.0):
        errs = []
        for tv, dv in pairs:
            errs.append(abs(tv * scale - dv) / dv)
        err = sorted(errs)[len(errs) // 2]        # 中位数抗单点异常
        if best_err is None or err < best_err:
            best, best_err = scale, err
    if best_err is None or best_err > 0.10:
        return None                                  # 对不上 ⇒ 弃用，不写错量纲
    return v_raw * best


def synth_today_bar_txday(code, target=None, db_bars=None):
    """腾讯 **日K**（第三级兜底）→ {d,o,h,l,c,v} 或 None。

    ⚑ 2026-10-28（老罗「换源」定案）：新浪日K 会**整段限流**（沪市 600/601/603 排在
      队列末段、整段撞上限流窗口，实测 372 只全挂），而腾讯**分钟线**在本机也被墙(501)
      ⇒ 两级兜底同时失效 ⇒ 当日 bar 补不上 → 扫描层 fail-closed 把这批票全拦下。
      ⇒ 加第三级：**腾讯日K**（fqkline/get，qfq）—— 该端点通、0.1s/只、直接给完整日K。

    ⚑ 口径（★ 与库内自洽）：
      · 库内 = baostock **前复权**(ADJUST='2')，腾讯取 **qfq** ⇒ 同为前复权；
      · 当日那根本身在两种复权下都是**原始成交价**（前复权因子在最新日为 1），
        故当日 bar 的 OHLC 与库内基准自洽（历史段的复权差异由刷新层的重叠校验兜）。

    db_bars: 库内该票近期 bars（旧→新，v 为「股」）—— 供成交量单位**对拍**用。
    """
    target = target or _latest_trade_day()
    rows = _tx_day_rows(code)
    if not rows:
        return None
    row = rows.get(target)
    if not row:
        return None
    o, c, h, l, v_raw = row
    # 结构自检：high/low 必须包住 open/close（挡掉畸形行）
    if not (h >= max(o, c) - 1e-9 and l <= min(o, c) + 1e-9 and l <= h and h > 0):
        return None
    v = _resolve_tx_day_volume(rows, db_bars, v_raw, target)
    if v is None or v <= 0:
        return None
    return {"d": target, "o": o, "c": c, "h": h, "l": l, "v": v}


def _synth_today_bar_raw(code, target=None, ref_v=None, ref_max_v=None, db_bars=None):
    """合成「今日(收盘)日 K」→ {d,o,h,l,c,v} 或 None（未过占位守卫的原始层）。

    ⚑ 2026-10-21（老罗「彻底修复」· 数据时效）源优先级 **新浪日K（主）→ 腾讯分钟线（兜底）**：
      · 新浪 `fetch_ashare`：官方日K、volume 已是「股」（实拍量比=1.0 vs baostock），
        且**宽基指数也支持**（sina_symbol 已支持带前缀透传 ⇒ 上证/深成/创业板指能取到数）。
      · 腾讯分钟线 `web.ifzq.gtimg.cn`：本机常 501/被墙；即便通，cum 单位因票而异
        ⇒ 必须量纲自适应（见 _resolve_intraday_volume），否则 RVOL 闸门被毁。

    ⚑ 2026-10-28（老罗「换源」定案）加**第三级：腾讯日K**（qfq）——
      新浪整段限流 + 分钟线被墙时会同时失效（当日 bar 补不上 → 扫描层 fail-closed）。
      腾讯日K 走 fqkline（与分钟线 minute/query **不同路径**）、且带全局限速。

    target: 目标交易日（默认今日）。传「宽基末根」可覆盖周末/节假日（新浪末根即最近交易日）。
    db_bars: 库内近期 bars —— 供第三级的成交量单位**对拍**（见 synth_today_bar_txday）。
    """
    target = target or _latest_trade_day()
    # ① 优先新浪日K（可出网；官方日K，比分钟线合成更准）
    try:
        from fetch import fetch_ashare as _fa
        arr = _fa.fetch_kline(code, n=3)
        if arr:
            # ⚑ 2026-10-28 修复（盘中 hang 根因）：只接受「恰好 d == target」的那根，
            #   绝不能取 arr[-1]（盘中 新浪会把「今日半根」当作最新日K 返回，d=今日
            #   满足 >= target，但它是半根 → 写进日线库污染基准日、触发全市场串行重试 hang）。
            #   · target=今日（收盘）：取到今日完整收盘 bar；
            #   · target=昨日（盘中）：取到昨日完整 bar，忽略今日半根；
            #   · target=历史日：取到该历史日 bar（仍在 n=3 窗口内时）。
            last = next((x for x in arr if x.get("d") == target), None)
            if last:
                # 新浪 getKLineData 的 volume 已是「股」（实拍量比=1.0 vs baostock），
                # 与库内口径一致，直接采用、勿乘 100（×100 是腾讯分钟线手→股才需要）。
                return {"d": last["d"], "o": last["o"], "c": last["c"],
                        "h": last["h"], "l": last["l"], "v": float(last["v"])}
    except Exception:  # noqa: BLE001
        pass  # 新浪不可达 → 落到腾讯分钟线兜底
    # ② 兜底：腾讯分钟线合成（只有最近交易日的分钟线；target 非该日则无解）
    #    ⚑ 2026-12-26：分钟线只到「最近交易日」，故 target 用 _latest_trade_day 比对，
    #      且日期标 **target**（周末时 = 周五），绝不用 _today_bj() 贴成周六。
    if target == _latest_trade_day():
        mk, digits = ash_market.split_code(code)
        tcode = mk + digits
        url = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s" % tcode
        try:
            txt = _http_get(url, timeout=20, referer="https://gu.qq.com/")
            js = json.loads(txt)
            node = (js.get("data") or {}).get(tcode) or {}
            arr = (node.get("data") or {}).get("data") or []
            if arr:
                rows = []
                for s in arr:
                    parts = str(s).split()
                    if len(parts) < 3:
                        continue
                    try:
                        rows.append((parts[0], float(parts[1]), float(parts[2])))
                    except ValueError:
                        continue
                if rows:
                    o = rows[0][1]
                    c = rows[-1][1]
                    hi = max(r[1] for r in rows)
                    lo = min(r[1] for r in rows)
                    cum = rows[-1][2]  # 累计量（单位因票而异 → 自适应换算）
                    v = _resolve_intraday_volume(cum, ref_v=ref_v, ref_max_v=ref_max_v)
                    return {"d": target, "o": o, "c": c, "h": hi, "l": lo, "v": v}
        except Exception:  # noqa: BLE001
            pass  # 分钟线不可达 → 落到第三级
    # ③ 第三级兜底：腾讯日K（qfq，全局限速；成交量单位与库内对拍）
    tb = synth_today_bar_txday(code, target=target, db_bars=db_bars)
    if tb:
        return tb
    # ④ 末级兜底：无库内参照可对拍时，用量纲自适应（ref_v / ref_max_v）反推
    rows = _tx_day_rows(code)
    if rows and target in rows:
        o, c, h, l, v_raw = rows[target]
        if h >= max(o, c) - 1e-9 and l <= min(o, c) + 1e-9 and h > 0:
            v = _resolve_intraday_volume(v_raw, ref_v=ref_v, ref_max_v=ref_max_v)
            if v and v > 0:
                return {"d": target, "o": o, "c": c, "h": h, "l": l, "v": v}
    return None


def is_flat_placeholder_bar(bar):
    """★ 全修⑥：识别数据源对「停牌/退市/无成交」票返回的**平盘占位行**。

    实测（2026-11-05 补一周日线）：新浪日K 对停牌、退市或长期无成交的票，
    会返回一根 `o == h == l == c == 前收, v == 0` 的占位行，日期却写成 target。
    写进日线库的后果：
      ① MA / ATR / RVOL 被零波动、零成交的假 bar 污染（ATR 被压小 ⇒ 止损距失真）；
      ② 更致命 —— 末根日期「看起来」已到 target，**骗过扫描层 fail-closed**，
         让一只停牌票带着陈旧价格继续参与选股。
    ⇒ 判据：零成交（v<=0）即视为非交易日占位；OHLC 全等只是它的典型长相，
      一并记在 why 里便于排查。宁可让该票 fail-closed 拦下，也不写假 bar。
    """
    if not bar:
        return False
    try:
        v = float(bar.get("v") or 0)
        o, h, l, c = (float(bar[k]) for k in ("o", "h", "l", "c"))
    except (TypeError, ValueError, KeyError):
        return True                       # 字段残缺/非数值 ⇒ 同样不可落库
    if v > 0:
        return False                      # 有成交 ⇒ 真交易日（含一字板 v>0）
    # v<=0 一律拒；OHLC 全等（平盘）只是它最常见的长相，不是必要条件。
    return True


def synth_today_bar_tencent(code, target=None, ref_v=None, ref_max_v=None, db_bars=None):
    """合成「今日(收盘)日 K」→ {d,o,h,l,c,v} 或 None（**对外入口，带占位守卫**）。

    ⚑ 全修⑥：把守卫收口在这一层，所有调用点（ensure_today_bars 并发/串行/burst
      三条补数路径、append_today_bar_if_missing、refresh 尾部补拉）自动生效，
      不用在每个 save_bars 前各写一遍，也不会漏掉将来新增的写入点。
    """
    tb = _synth_today_bar_raw(code, target=target, ref_v=ref_v,
                              ref_max_v=ref_max_v, db_bars=db_bars)
    if is_flat_placeholder_bar(tb):
        return None
    return tb


def append_today_bar_if_missing(conn, code, bars, target=None):
    """若 bars 末根早于 target，用单拉源补齐该 bar 落库（只写一根，不动历史）。"""
    target = target or _latest_trade_day()
    if not bars or bars[-1]["d"] >= target:
        return
    tb = synth_today_bar_tencent(code, target=target,
                                  ref_v=bars[-1]["v"] if bars else None,
                                  ref_max_v=max((b["v"] for b in bars[-60:]), default=None),
                                  db_bars=bars[-60:])
    if tb:
        save_bars(conn, code, [tb])


def _sina_hq_vol(codes, timeout=15):
    """批量取新浪 hq 的当日成交量（**股**，交易所口径）→ {code: v}。

    ⚑ 用 hq.sinajs.cn 的实时快照（第 9 字段=成交量·股、第 10 字段=成交额）。
      收盘后它就是当日最终值，且**与内部补齐链路完全独立** ⇒ 适合当量纲真值。

    ⚑⚑⚑ 2026-10-30 修**key 撞号**（老罗「RS 斜率 -99.6% 是不是 bug」追出来的同源问题）：
      原实现用 `head[-6:]` 取后 6 位当 key ⇒ 新浪返回的 `hq_str_sh000001`（上证指数）
      与 `hq_str_sz000001`（平安银行）**后 6 位都是 000001** ⇒ 后者覆盖前者
      ⇒ 量纲复核把**上证指数的成交量写进了平安银行 000001**（库内 1.86 亿 → 真值 4.98 亿）。
      ⇒ 改为**保留完整市场前缀**作 key（`sh000001` / `sz000001`），调用方按前缀精确匹配。
    """
    out = {}
    for i in range(0, len(codes), 120):
        part = codes[i:i + 120]
        syms = []
        for c in part:
            try:
                mk, digits = ash_market.split_code(str(c))
            except Exception:  # noqa: BLE001
                continue
            syms.append(mk + digits)
        if not syms:
            continue
        url = "https://hq.sinajs.cn/list=" + ",".join(syms)
        try:
            req = urllib.request.Request(url, headers={
                "Referer": "https://finance.sina.com.cn",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            txt = urllib.request.urlopen(req, timeout=timeout).read().decode("gbk", "ignore")
        except Exception:  # noqa: BLE001
            continue
        for line in txt.split("\n"):
            line = line.strip()
            if not line.startswith("var hq_str_"):
                continue
            head, sep, rest = line.partition('="')
            if not sep:
                continue
            body = rest.rsplit('"', 1)[0]
            a = body.split(",")
            if len(a) < 10:
                continue
            try:
                v = float(a[8])
            except (TypeError, ValueError):
                continue
            if v > 0:
                # ⚑ 保留完整市场前缀（2026-10-30 修撞号：sh000001 与 sz000001
                #   后 6 位相同，截断会让上证指数的量覆盖平安银行的量）
                sym = head[len("var hq_str_"):]
                if sym:
                    out[sym] = v
    # ⚑ 2026-12-26 再修裸 key 撞号：`sh000001`(上证指数) 与 `sz000001`(平安银行)
    #   后 6 位相同 ⇒ 原 `setdefault("000001")` 让先到的上证指数占住裸 key，
    #   复核层 `real.get("000001")` 直接命中错量。⇒ 裸 key 只在该 6 位**唯一**
    #   对应一个带前缀符号时才写；有歧义一律不写。
    bare_count = {}
    for sym in out:
        bare_count[sym[-6:]] = bare_count.get(sym[-6:], 0) + 1
    for sym, v in list(out.items()):
        bare = sym[-6:]
        if bare_count.get(bare) == 1 and bare not in out:
            out[bare] = v
    return out


def verify_today_volume(conn, target=None, codes=None, verbose=True, tol=0.02):
    """用新浪 hq 的当日成交量复核当日 bar 的 v —— 修正量纲错（静默污染的解药）。

    ⚑ 2026-10-28 立（起因：迪安诊断可买那天做数据体检）：
      收盘扫描后发现 **339 只科创板票**当日成交量被放大 **正好 100 倍**
      （688783 库内写 161 亿股、真实 1.61 亿股；688781 视涯 3.66 亿 vs 365 万股）。
      抽样 14/14 用「库内 ÷100」精确等于新浪真值 ⇒ 是**量纲错、不是真放量**。

      链路里判量的位置有四处（新浪日K / 腾讯分钟线 / 腾讯日K对拍 / 自适应兜底），
      任一处判错都会**静默**污染 RVOL 与「放量突破」判定 —— 而这直接决定买不买。
      ⇒ 补齐之后再回**交易所口径**核对一遍，偏差 >tol 就用新浪值覆盖，并报出只数。

    ⚠ 只在 target == 最近交易日时有效（新浪 hq 只给最新交易日）；历史日不动，避免误伤复权口径。
    ⚑⚑ 2026-12-26 修：
      ① **只复核个股（6 位数字裸码）**，跳过宽基指数（sh000001 等）：
         新浪 hq 的**指数成交量是「手」**、个股是「股」，混在一起复核会把
         8 个指数当日量统一缩小 100 倍（上证指数 3.78 亿手照写成 378 万股量级）。
      ② 裸码先按 split_code 映射带前缀（000001 → sz000001），不再回落到裸 key
         （此前 `real.get("000001")` 命中上证指数占住的裸 key ⇒ 平安银行被写错量）。
    """
    target = target or _latest_trade_day()
    if target != _latest_trade_day():
        return {"checked": 0, "fixed": 0,
                "note": "target 非最近交易日，跳过量纲复核"}

    def _is_stock(c):
        c = str(c)
        return len(c) == 6 and c.isdigit()

    if codes is None:
        rows = conn.execute("SELECT code, v FROM bars WHERE d=?", (target,)).fetchall()
    else:
        rows = []
        for c in codes:
            r = conn.execute("SELECT v FROM bars WHERE code=? AND d=?", (c, target)).fetchone()
            if r and r[0]:
                rows.append((c, r[0]))
    cur = {str(c): float(v) for c, v in rows if v and _is_stock(c)}
    if not cur:
        return {"checked": 0, "fixed": 0}
    real = _sina_hq_vol(list(cur))
    fixed = []
    for c, v in cur.items():
        # ⚑ 2026-10-30 修撞号：优先按「带前缀」精确匹配，其次才用裸 6 位。
        #   否则 sh000001(上证指数) 的量会串给 000001(平安银行)。
        # ⚑ 2026-12-26：裸码**先映射带前缀**（000001→sz000001）再查，避免直接命中裸 key。
        try:
            mk, digits = ash_market.split_code(str(c))
            sym = mk + digits
        except Exception:  # noqa: BLE001
            sym = None
        r = real.get(sym) if sym else None
        if (r is None or r <= 0) and len(str(c)) == 6:
            r = real.get(str(c))
        if not r or r <= 0:
            continue
        if abs(v - r) / r > tol:
            conn.execute("UPDATE bars SET v=? WHERE code=? AND d=?", (r, c, target))
            fixed.append((c, v, r))
    if fixed:
        conn.commit()
    if verbose:
        print("  当日量纲复核：核对 %d 只（新浪真值 %d 只），修正 %d 只"
              % (len(cur), len(real), len(fixed)), flush=True)
        for c, v, r in fixed[:6]:
            print("    ⚠ %s 库内 %.0f → 真实 %.0f（差 %.0f 倍）"
                  % (c, v, r, (v / r if r else 0)), flush=True)
    return {"checked": len(cur), "fixed": len(fixed),
            "codes": [c for c, _, _ in fixed]}


def ensure_today_bars(conn, target=None, codes=None, workers=6, verbose=True,
                       progress=200, sleep=0.0, retry=1):
    """把库内日线补到 **target 日** —— 收盘扫描前的**必经步骤**。

    ⚑ 2026-10-21（老罗「彻底修复」· 数据时效）：
    本机 baostock 不通、腾讯 ifzq 501 ⇒ **日线源结构性给不出当日 bar**。
    此前补齐只挂在 `tencent_light` 的第③步（且只覆盖「本次刷新过的 code」），
    宽基指数在腾讯/新浪又都取错标的 ⇒ 1989/5004 只停在 T-1 ⇒
    扫描拿 T-1 数据判出「今日信号」（爱博医疗 688050 被误判 W底突破）。

    ⇒ 补齐必须是**独立、可复用、可被扫描流程直接调用**的一步：
      ① target 默认今日；调用方一般传「宽基末根」（= 最近交易日，自动规避周末/假日）。
      ② 只补「末根 < target」的票；源 新浪日K（主）→ 腾讯分钟线（兜底，量纲自适应）。
      ③ 补不成的**明确报出**（返回清单 + 写 meta），绝不静默 —— 扫描层的
         fail-closed 陈旧闸会把这批票拦下，不会用陈旧数据出信号。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    target = target or _latest_trade_day()
    if codes is None:
        todo = [r[0] for r in conn.execute(
            "SELECT code FROM bars GROUP BY code HAVING MAX(d) < ?", (target,)).fetchall()]
    else:
        todo = [c for c in codes if (max_date(conn, c) or "") < target]
    if not todo:
        if verbose:
            print("日线已全部到 %s，无需补齐" % target)
        meta_set(conn, "today_bar_target", target)
        meta_set(conn, "today_bar_filled", "0")
        meta_set(conn, "today_bar_failed", "0")
        vf = verify_today_volume(conn, target, verbose=verbose)
        meta_set(conn, "today_vol_fixed", str(vf.get("fixed", 0)))
        return {"target": target, "checked": 0, "filled": 0, "failed": 0,
                "failed_codes": [], "vol_fixed": vf.get("fixed", 0)}

    # 参照量（用于分钟线量纲自适应）必须在**主线程**取：sqlite 连接不可跨线程共享
    # ⚑ 2026-10-28：同时留 db_bars（近 60 根）供**第三级腾讯日K**做成交量单位**对拍**
    #   —— 腾讯 fqkline 的 v 单位因票而异（手/股），绝不断言，用库内同日 bar 反解。
    refs = {}
    db_refs = {}
    for code in todo:
        b = load_bars(conn, code, n=60)
        refs[code] = (b[-1]["v"] if b else None,
                      max((x["v"] for x in b), default=None))
        if b:
            db_refs[code] = b

    def _fetch(code):
        ref_v, ref_max = refs[code]
        try:
            return code, synth_today_bar_tencent(code, target=target,
                                                  ref_v=ref_v, ref_max_v=ref_max,
                                                  db_bars=db_refs.get(code))
        except Exception:  # noqa: BLE001
            return code, None

    filled, failed = 0, []
    t0 = time.time()
    nw = max(1, int(workers or 1))
    with ThreadPoolExecutor(max_workers=nw) as ex:
        futs = [ex.submit(_fetch, c) for c in todo]
        done = 0
        for fut in as_completed(futs):
            code, tb = fut.result()
            done += 1
            if tb and tb.get("d") == target:
                save_bars(conn, code, [tb])
                filled += 1
            else:
                failed.append(code)
            if done % progress == 0:
                conn.commit()
                if verbose:
                    print("  补齐当日bar %d/%d  已补%d 失败%d  用时%.0fs"
                          % (done, len(todo), filled, len(failed), time.time() - t0),
                          flush=True)
            if sleep:
                time.sleep(sleep)
    conn.commit()

    # 失败重试（串行，降级：源可能只是瞬时限流）
    # ⚑ 2026-10-28 修复（盘中 hang 根因）：加全局截止时间，绝不允许挂死。
    #   此前成片失败会进入下面 600s 限流等待 + 全市场串行重试 → 一次扫描卡十几分钟。
    if failed and retry:
        deadline = time.time() + 90
        still = []
        for code in failed:
            if time.time() > deadline:
                if verbose:
                    print("  ⚠ 补齐重试超过 90s 截止，剩余 %d 只放弃（交扫描层 fail-closed）"
                          % (len(failed) - len(still)), flush=True)
                still.extend(failed[len(still):])
                break
            ref_v, ref_max = refs.get(code, (None, None))
            try:
                tb = synth_today_bar_tencent(code, target=target,
                                              ref_v=ref_v, ref_max_v=ref_max,
                                              db_bars=db_refs.get(code))
            except Exception:  # noqa: BLE001
                tb = None
            if tb and tb.get("d") == target:
                save_bars(conn, code, [tb])
                filled += 1
            else:
                still.append(code)
        failed = still
        conn.commit()

    # ── akshare 兜底（2026-12-17）：腾讯合成仍补不到的，用 akshare 日线再试一次 ──
    # 互补点：baostock/腾讯分钟线对新股、北交所、源端抖动漏票时，akshare 日线（前复权，
    # 当日 bar 与实价一致）可直接补出该日 1 根；仍补不到的继续走原「成片失败等待」逻辑。
    if failed and _ak_fallback_enabled():
        ak = _ak_store()
        if ak is not None and ak.available():
            before = filled
            still = []
            deadline = time.time() + 60
            for code in failed:
                if time.time() > deadline:
                    still.extend(failed[len(still):])
                    break
                try:
                    _ak_throttle()
                    bars = ak.fetch_daily_ak(code, start=target, end=target)
                    tb = bars[-1] if bars and bars[-1].get("d") == target else None
                except Exception:  # noqa: BLE001
                    tb = None
                if tb and not is_flat_placeholder_bar(tb):
                    save_bars(conn, code, [tb])
                    filled += 1
                else:
                    still.append(code)
            failed = still
            conn.commit()
            if verbose:
                print("  akshare 兜底当日 bar：补到 %d 只，仍缺 %d 只"
                      % (filled - before, len(failed)), flush=True)

    # 仍成片失败：仅「补今日 bar（收盘会话）」才值得等限流窗口；盘中补历史日等也白等。
    if len(failed) > FILL_BURST_MIN and target == _latest_trade_day():
        if verbose:
            print("  补齐失败 %d 只，等 %d 秒后只重试这批（仅收盘会话补今日 bar 走此路）"
                  % (len(failed), min(FILL_BURST_WAIT, 30)), flush=True)
        time.sleep(min(FILL_BURST_WAIT, 30))   # ⚑ 2026-10-28 防御：最长等 30s，不睡 600s
        still = []
        deadline = time.time() + 60
        for code in failed:
            if time.time() > deadline:
                still.extend(failed[len(still):])
                break
            ref_v, ref_max = refs.get(code, (None, None))
            try:
                tb = synth_today_bar_tencent(code, target=target,
                                              ref_v=ref_v, ref_max_v=ref_max,
                                              db_bars=db_refs.get(code))
            except Exception:  # noqa: BLE001
                tb = None
            if tb and tb.get("d") == target:
                save_bars(conn, code, [tb])
                filled += 1
            else:
                still.append(code)
            time.sleep(FILL_BURST_GAP)
        failed = still
        conn.commit()
    elif len(failed) > FILL_BURST_MIN:
        if verbose:
            print("  ⚠ 补齐失败 %d 只（盘中补历史日，不等限流窗口，直接交扫描层 fail-closed）"
                  % len(failed), flush=True)

    meta_set(conn, "today_bar_target", target)
    meta_set(conn, "today_bar_filled", str(filled))
    meta_set(conn, "today_bar_failed", str(len(failed)))
    # ⚑ 2026-10-28：补完之后**必须**回交易所口径核对成交量（当天 339 只科创板被放大 100 倍）
    vf = verify_today_volume(conn, target, verbose=verbose)
    meta_set(conn, "today_vol_fixed", str(vf.get("fixed", 0)))
    if verbose:
        print("当日bar补齐（目标 %s）：待补%d 已补%d 仍缺%d  用时%.0fs"
              % (target, len(todo), filled, len(failed), time.time() - t0), flush=True)
        if failed:
            print("  ⚠ 补不到当日bar（将被扫描层 fail-closed 拦下，不出信号）：%d 只，例：%s"
                  % (len(failed), ", ".join(failed[:10])), flush=True)
    return {"target": target, "checked": len(todo), "filled": filled,
            "failed": len(failed), "failed_codes": failed,
            "vol_fixed": vf.get("fixed", 0)}


def _finalize_today_bars(conn, result, verbose=True):
    """刷新收尾：**补齐当日 bar**（所有源路径统一走这里）。

    ⚑ 2026-10-21（老罗「彻底修复」· 漏洞 C）：此前只有 `tencent_light` 的第③步
    会补，且只覆盖「本次刷新过的 code」；baostock / mp 路径**从不补** ⇒
    库里停在 T-1，扫描便拿 T-1 数据判出「今日信号」（爱博医疗 W底误判的根因之一）。
    """
    fill = ensure_today_bars(conn, target=_latest_trade_day(), verbose=verbose)
    if isinstance(result, dict):
        result["today_bar"] = fill
    return result


# ────────────────────────────── 宽基指数写入守卫 ──────────────────────────────
# ⚑⚑⚑ 2026-10-30（老罗「RS 斜率 -99.6% 是不是 bug」查出来的真 bug）：
#   `sh000001`（上证指数）这个 key 下，2025-07-01~2026-10-16 共 **314 根**装的是
#   **平安银行 000001 的行情**（o/h/l/c/v 逐字段与 000001 完全一致），只有 2026-10-21
#   之后 8 根是真上证指数（3600+）。
#   ⇒ 20 日 RS 窗口正好覆盖污染段 ⇒ rs_now/rs_prev ≈ 0.0036 ⇒ **rs_slope ≈ -99.6%**
#   ⇒ 所有**沪市主板**票（600/601/603/605 等）被判「RS 走弱」→ 强度档被压成 NEUTRAL
#   （迎驾贡酒/今世缘/山西汾酒/皇台酒业…全部中招）。
#   根因是历史遗留的代码撞号（早期 market_of 把 sh000001 判成 sz → 拼出 sz000001），
#   已被 2026-10-21 的 ash_market 修好，但**历史污染段没人冲**（INSERT OR REPLACE
#   只覆盖同名同日期的根）。
#   ⇒ 这里加**量级守卫**：宽基指数的收盘价必须落在该指数的合理区间，否则
#     **拒绝写入**（宁可当天补不上，也不能把别的标的写进来）。
BROAD_INDEX_RANGE = {
    # code: (合理收盘下限, 合理收盘上限) —— 越界即「标的被换了」
    "sh000001": (1500.0, 6000.0),      # 上证指数
    "sh000300": (1500.0, 8000.0),      # 沪深300
    "sh000016": (1000.0, 8000.0),      # 上证50
    "sz399001": (4000.0, 30000.0),     # 深证成指
    "sz399006": (800.0, 8000.0),       # 创业板指
    "bj899050": (500.0, 5000.0),        # 北证50
}


def _broad_range_ok(code, bars):
    """宽基指数量级校验：全部 bar 的收盘都在合理区间才放行。

    返回 (ok, bad_sample) —— bad_sample 给第一条越界样本便于报错定位。
    """
    rng = BROAD_INDEX_RANGE.get(code)
    if not rng:
        return True, None
    lo, hi = rng
    for b in bars:
        try:
            c = float(b["c"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (lo <= c <= hi):
            return False, (b.get("d"), c)
    return True, None


def save_bars(conn, code, bars):
    """覆盖写（INSERT OR REPLACE）某票的全部 bars。

    ⚑ 宽基指数走**量级守卫**（BROAD_INDEX_RANGE）：收盘越界即判定「标的被换」，
      直接拒绝写入并告警 —— 宁可当天 bar 补不上（扫描层 fail-closed），
      也不能把平安银行写进上证指数（2026-10-30 实测污染 314 根 ⇒ RS 斜率 -99.6%）。
    """
    if not bars:
        return 0
    ok, bad = _broad_range_ok(code, bars)
    if not ok:
        print("⚠ 拒绝写入宽基 %s：收盘 %s 越界（合理区间 %s）⇒ 源取错了标的"
              % (code, bad[1], BROAD_INDEX_RANGE.get(code)), flush=True)
        return 0
    conn.executemany(
        "INSERT OR REPLACE INTO bars(code,d,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)",
        [(code, b["d"], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bars],
    )
    return len(bars)


def load_bars(conn, code, n=260):
    """从 SQLite 读最近 n 根（旧→新）。"""
    rows = conn.execute(
        "SELECT d,o,h,l,c,v FROM bars WHERE code=? ORDER BY d DESC LIMIT ?", (code, n)
    ).fetchall()
    rows.reverse()
    return [{"d": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5]} for r in rows]


def max_date(conn, code):
    r = conn.execute("SELECT MAX(d) FROM bars WHERE code=?", (code,)).fetchone()
    return r[0] if r and r[0] else None


# ────────────────────────────── universe（东财一次性） ──────────────────────────────
def is_st(name):
    """ST / *ST / 退市 票判定（老罗 2026-10-19：这类票**不拉数据、不进扫描**）。

    为什么在数据层就剔除：ST 涨跌幅 5%、流动性差、随时退市，既不符合老罗的战法
    前提，又会白占全市场回填的时间（几千只里 ST 是一大块）。扫描层也保留同一
    判据做双保险 —— 名称在两次刷新之间可能变 ST。
    """
    n = (name or "").upper().replace(" ", "")
    return ("ST" in n) or ("退" in (name or ""))


def _http_get(url, timeout=25, referer="https://finance.sina.com.cn/"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def accept_universe_code(code, mk, include_bj=True):
    """清单里这只留不留。

    北交所默认留下（涨跌停 30% 已接入）。``include_bj=False`` 才是显式剔除，
    不再因为「rule123 口径未覆盖」静默丢掉。沪深过滤口径不变。
    """
    if len(code) != 6 or not str(code).isdigit():
        return False
    if mk == "bj":
        return bool(include_bj)
    return code[0] in "03689"


def fetch_universe_sina(max_pages=80, page_size=100, sleep=0.12, include_bj=True):
    """新浪 Market_Center 分页拉全 A 股清单 → [(code, name, market)]。

    ⚠ 实测：东财 clist 在本机被拒（RemoteDisconnected），新浪这个节点可用。
    ⚠ 每页**硬上限 100**（传 num=1000/5000 都只回 100），所以要翻 ~55 页；
      仍是「几十个请求」量级，不是「逐只抓 5000 次」，不会触发限流。
    ⚠ ``node=hs_a`` 已含北交所（symbol 以 bj 开头，按代码排序时排在最前）。
    """
    base = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "Market_Center.getHQNodeData?page=%d&num=%d&sort=symbol&asc=1&node=hs_a"
            "&symbol=&_s_r_a=page")
    out = []
    for p in range(1, max_pages + 1):
        try:
            data = json.loads(_http_get(base % (p, page_size)))
        except Exception:
            break
        if not data:
            break
        for it in data:
            code = str(it.get("code", "")).strip()
            name = str(it.get("name", "")).strip()
            sym = str(it.get("symbol", "")).strip()
            if len(code) != 6:
                continue
            mk = sym[:2] if sym[:2] in ("sh", "sz", "bj") else market_of(code)
            if not accept_universe_code(code, mk, include_bj=include_bj):
                continue
            out.append((code, name, mk))
        if len(data) < page_size:
            break
        time.sleep(sleep)
    return out


def fetch_universe_em():
    """东财 clist 一次性拉全 A 股清单 → [(code, name, market)]（备用源）。

    只发 1 个请求（不逐只抓），因此不会触发限流。返回空列表表示失败。
    """
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
    url = (
        "https://push2.eastmoney.com/api/qt/clist/get?"
        + urllib.parse.urlencode({
            "pn": "1", "pz": "6000", "po": "1", "np": "1", "fltt": "2", "invt": "2",
            "fid": "f12", "fs": fs, "fields": "f12,f13,f14",
        })
    )
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        js = json.loads(r.read().decode("utf-8"))
    data = (js.get("data") or {}).get("diff") or []
    out = []
    for it in data:
        code = str(it.get("f12", "")).strip()
        name = str(it.get("f14", "")).strip()
        mk = it.get("f13")
        if len(code) != 6:
            continue
        if ash_market.is_bj(code):
            out.append((code, name, "bj"))
            continue
        if code[0] in "0368":
            out.append((code, name, "sh" if mk == 1 else "sz"))
    return out


def refresh_universe(conn, verbose=True, include_bj=True):
    """拉全市场清单并 upsert 进 stocks 表（新浪分页为主，东财为备用）。"""
    rows = fetch_universe_sina(include_bj=include_bj)
    src = "sina"
    if not rows:
        rows = fetch_universe_em()
        src = "eastmoney"
    if not rows:
        raise RuntimeError("universe 拉取为空（新浪/东财均失败），未覆盖库内清单")
    if verbose:
        print("universe 来源：%s" % src)

    # ── ST / 退市：拉清单时就剔除，并清掉库里已有的（老罗 2026-10-19）──
    st_new = {c for c, n, _m in rows if is_st(n)}
    st_old = {r[0] for r in conn.execute("SELECT code,name FROM stocks").fetchall()
              if is_st(r[1])}
    drop = st_new | st_old
    keep = [(c, n, m) for c, n, m in rows if c not in st_new]
    if drop:
        conn.executemany("DELETE FROM bars WHERE code=?", [(c,) for c in drop])
        conn.executemany("DELETE FROM stocks WHERE code=?", [(c,) for c in drop])
        conn.commit()
        if verbose:
            print("ST/退市剔除：%d 只（新拉 %d + 库内旧 %d），已清 stocks/bars"
                  % (len(drop), len(st_new), len(st_old - st_new)))

    now = _today_bj()
    conn.executemany(
        "INSERT OR REPLACE INTO stocks(code,name,market,board,updated) VALUES(?,?,?,?,?)",
        [(c, n, m, board_of(c), now) for c, n, m in keep],
    )
    conn.commit()
    meta_set(conn, "universe_updated", now)
    if verbose:
        print("universe：写入 %d 只（%s）" % (len(keep), now))
    return len(keep)


def all_codes(conn):
    return [(r[0], r[1]) for r in conn.execute("SELECT code,name FROM stocks ORDER BY code")]


# ────────────────────────────── 日线增量刷新 ──────────────────────────────
def _overlap_mismatch(conn, code, new_bars):
    """重叠区校验：库内已有同日 bar 与新拉的差超容差 → True（需全量重拉）。"""
    old = {b["d"]: b for b in load_bars(conn, code, n=400)}
    for b in new_bars:
        o = old.get(b["d"])
        if not o:
            continue
        base = abs(o["c"]) or 1.0
        if abs(o["c"] - b["c"]) / base > DIFF_TOL:
            return True
    return False


def _worker_fetch(tasks):
    """多进程 worker：独立 login baostock，拉一批 [(code, start)] → [(code, bars, ok)]。

    ⚠ baostock 是模块级全局 socket，多线程不安全；多进程各自 login 自己的连接
      才能真并行（Windows spawn 下子进程会重新 import 本模块，安全）。
    ⚠ 实测 8 进程并发时约 1/3 的 chunk 整批失败（服务端并发 login 限制，表现为
      连续代码段缺失）。所以这里 login / 取数都重试，并把「是否真拿到」回传主
      进程 —— 主进程据此**串行补拉缺失票**，保证不静默丢数据。
    """
    import baostock as _bs
    ok_login = False
    for _ in range(3):
        try:
            if _bs.login().error_code == "0":
                ok_login = True
                break
        except Exception:
            pass
        time.sleep(0.5)
    out = []
    if not ok_login:
        return [(c, [], False) for c, _ in tasks]
    for code, start in tasks:
        bars = []
        for _ in range(2):
            try:
                bars = fetch_daily(_bs, code, start=start)
                if bars:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        out.append((code, bars, bool(bars)))
    try:
        _bs.logout()
    except Exception:
        pass
    return out


def refresh_bars(conn, codes=None, full=False, limit=None, start=DEFAULT_START,
                 sleep=0.0, verbose=True, progress=200, workers=1, source="auto"):
    """增量（或全量）刷新日线。

    full=False 时：从「库内末根 − OVERLAP_DAYS」开始拉，覆盖写重叠区；
    重叠校验不一致（个股除权导致前复权全历史漂移）→ 该票自动全量重拉。
    workers>1 走多进程（每个进程独立 login baostock），首次回填提速约 N 倍。

    source:
      auto     → 优先 baostock；登录超时/失败自动降级 akshare（装了且 ASH_AK_FALLBACK≠0），
                 再落腾讯前复权（默认，避免单源卡死）
      baostock → 强制 baostock，不可用直接报错
      tencent  → 强制腾讯前复权（本机出网不通 baostock 时用；见 AGENTS.md 1h）
      akshare  → 强制 akshare 盘后源（screener/ak_store.py：em→tx→sina；沪深京全覆盖）
    """
    if codes is None:
        codes = all_codes(conn)
    # ST/退市**不拉数据**（老罗 2026-10-19）：universe 层已剔除，这里再兜一次，
    # 防的是「清单刷新前就已是 ST、但库内还有旧记录」的时间窗。
    codes = [it for it in codes if not is_st(it[1] if isinstance(it, tuple) else "")]
    if limit:
        codes = codes[:int(limit)]
    end = _latest_trade_day()
    t0 = time.time()
    workers = max(1, int(workers or 1))
    source0 = source

    # ── 源选择：baostock 不可用时自动降级 akshare → 腾讯前复权源（避免单源卡死）──
    bs_module = None
    if source in ("auto", "baostock"):
        bs_module = bao_login_safe()
        if bs_module is None:
            if source == "baostock":
                raise RuntimeError("baostock 不可用且已强制 --source baostock")
            if _ak_available() and _ak_fallback_enabled():
                source = "akshare"
                if verbose:
                    print("⚠ baostock 登录超时/失败（本机出网不通）→ 自动降级 akshare 盘后源",
                          flush=True)
            else:
                source = "tencent"
                if verbose:
                    print("⚠ baostock 登录超时/失败（本机出网不通）→ 自动降级腾讯前复权源",
                          flush=True)
    if source == "akshare" and source0 == "akshare" and not _ak_available():
        raise RuntimeError("akshare 未安装或不可用（pip install akshare）且已强制 --source akshare")
    if verbose:
        print("刷新源：%s" % source)

    if source == "tencent":
        return _finalize_today_bars(
            conn, _refresh_bars_tencent(conn, codes, full=full, start=start, end=end,
                                        verbose=verbose, progress=progress, workers=workers),
            verbose=verbose)

    if source == "akshare":
        res = _refresh_bars_akshare(conn, codes, full=full, start=start, end=end,
                                    verbose=verbose, progress=progress, workers=workers)
        failed = list(res.pop("failed_codes", None) or [])
        # 仅 auto 降级来的才把仍失败的票再交腾讯（显式 --source akshare 如实报缺不越俎）
        if failed and source0 == "auto":
            if verbose and failed:
                print("  akshare 仍缺 %d 只 → 腾讯前复权兜底" % len(failed), flush=True)
            res = _merge_refresh_stat(res, _refresh_bars_tencent(
                conn, [(c, "") for c in failed], full=full, start=start, end=end,
                verbose=verbose, progress=progress, workers=min(workers, 4),
                mark_source=False))
        return _finalize_today_bars(conn, res, verbose=verbose)

    # 北交所不进 baostock（该源无 bj）。有 akshare 时优先 akshare（支持 bj、与 baostock
    # 同前复权口径），仍失败或没装 akshare 才落腾讯 newfqkline。
    bj_codes, codes = _partition_bj(codes)
    bj_stat = {"ok": 0, "skip": 0, "refetch": 0}
    if bj_codes:
        if _ak_available() and _ak_fallback_enabled():
            if verbose:
                print("北交所 %d 只：baostock 无该市场，改走 akshare 前复权源" % len(bj_codes),
                      flush=True)
            bj_res = _refresh_bars_akshare(conn, bj_codes, full=full, start=start, end=end,
                                           verbose=verbose, progress=progress,
                                           workers=min(workers, 4), mark_source=False)
            failed_bj = list(bj_res.pop("failed_codes", None) or [])
            bj_stat = {"ok": bj_res.get("ok", 0), "skip": bj_res.get("skip", 0),
                       "refetch": bj_res.get("refetch", 0)}
            if failed_bj:
                if verbose:
                    print("  akshare 仍缺 %d 只北交所 → 腾讯前复权兜底" % len(failed_bj),
                          flush=True)
                bj_stat = _merge_refresh_stat(bj_stat, _refresh_bars_tencent(
                    conn, [(c, "") for c in failed_bj], full=full, start=start, end=end,
                    verbose=verbose, progress=progress, workers=min(workers, 4),
                    mark_source=False))
            bj_stat["bj"] = len(bj_codes)
        else:
            if verbose:
                print("北交所 %d 只：baostock 无该市场，改走腾讯前复权" % len(bj_codes),
                      flush=True)
            bj_stat = _refresh_bars_tencent(
                conn, bj_codes, full=full, start=start, end=end,
                verbose=verbose, progress=progress, workers=min(workers, 4),
                mark_source=False)
            bj_stat = dict(bj_stat, bj=len(bj_codes))
    if not codes:
        try:
            import baostock as _bs
            _bs.logout()
        except Exception:
            pass
        meta_set(conn, "bars_updated", _today_bj())
        if verbose:
            print("日线刷新完成：仅北交所 写入%d 跳过%d"
                  % (bj_stat.get("ok", 0), bj_stat.get("skip", 0)), flush=True)
        return _finalize_today_bars(conn, bj_stat, verbose=verbose)

    if workers > 1 and len(codes) > workers:
        return _finalize_today_bars(
            conn, _merge_refresh_stat(
                _refresh_bars_mp(conn, codes, full=full, start=start,
                                 workers=workers, verbose=verbose),
                bj_stat),
            verbose=verbose)

    bs = bs_module or bao_login()
    ok = skip = refetch = 0
    try:
        for i, item in enumerate(codes, 1):
            code, name = (item if isinstance(item, tuple) else (item, ""))
            try:
                if full:
                    bars = fetch_daily(bs, code, start=start, end=end)
                    if len(bars) < MIN_BARS:
                        skip += 1
                        continue
                    save_bars(conn, code, bars)
                    ok += 1
                else:
                    md = max_date(conn, code)
                    if md is None:
                        bars = fetch_daily(bs, code, start=start, end=end)
                        if len(bars) < MIN_BARS:
                            skip += 1
                            continue
                        save_bars(conn, code, bars)
                        ok += 1
                    else:
                        s = (datetime.date.fromisoformat(md)
                             - datetime.timedelta(days=OVERLAP_DAYS)).isoformat()
                        if s < start:
                            s = start
                        new = fetch_daily(bs, code, start=s, end=end)
                        if not new:
                            skip += 1
                            continue
                        if _overlap_mismatch(conn, code, new):
                            bars = fetch_daily(bs, code, start=start, end=end)
                            save_bars(conn, code, bars)
                            refetch += 1
                            ok += 1
                        else:
                            save_bars(conn, code, new)
                            ok += 1
                conn.commit()
            except Exception as e:
                skip += 1
                if verbose:
                    print("ERR %s %r" % (code, e))
            if sleep:
                time.sleep(sleep)
            if verbose and i % progress == 0:
                print("  进度 %d/%d  写入%d 跳过%d 重拉%d  用时%.0fs"
                      % (i, len(codes), ok, skip, refetch, time.time() - t0), flush=True)
    finally:
        try:
            import baostock as _bs
            _bs.logout()
        except Exception:
            pass
    meta_set(conn, "bars_updated", _today_bj())
    if verbose:
        print("日线刷新完成：写入%d 跳过%d 全量重拉%d  用时%.0fs"
              % (ok, skip, refetch, time.time() - t0), flush=True)
    return _finalize_today_bars(
        conn, _merge_refresh_stat({"ok": ok, "skip": skip, "refetch": refetch}, bj_stat),
        verbose=verbose)


def _refresh_bars_mp(conn, codes, full=False, start=DEFAULT_START, workers=6,
                     verbose=True, rounds=5):
    """多进程刷新：主进程算 start / 写库，子进程只负责拉数。

    ★ 多轮并发（2026-10-19）：baostock 服务端对**并发 login 有上限**（实测
      8 进程 ~30% chunk 整批失败，表现为 login 失败的 worker 整块丢）。
      旧版把失败丢主进程**串行**补拉 → 千余只票拖 40 分钟。
      改法：失败的 chunk 重新打包，用**全新进程池**（全新 login 竞争）再跑，
      最多 rounds 轮；服务端会话配额每轮竞争结果不同 ⇒ 快速收敛。
      轮次用尽仍失败的才走串行兜底（正常应 <1%）。
    """
    import multiprocessing as mp

    tasks = []
    need_full = set()
    for item in codes:
        code = item[0] if isinstance(item, tuple) else item
        if full:
            tasks.append((code, start))
            need_full.add(code)
            continue
        md = max_date(conn, code)
        if md is None:
            tasks.append((code, start))
            need_full.add(code)
        else:
            s = (datetime.date.fromisoformat(md) - datetime.timedelta(days=OVERLAP_DAYS)).isoformat()
            tasks.append((code, max(start, s)))
    if not tasks:
        return {"ok": 0, "skip": 0, "refetch": 0}

    # 块数 = workers×4：块足够多才能负载均衡 + 单块失败损失小
    def _chunkify(ts):
        n_chunk = max(workers * 4, workers)
        size = max(1, (len(ts) + n_chunk - 1) // n_chunk)
        return [ts[i:i + size] for i in range(0, len(ts), size)]

    t0 = time.time()
    ok = skip = done = 0
    refetch_list = []
    got_ok = set()
    start_map = {c: s for c, s in tasks}

    def _save_one(code, bars):
        """入库一票。返回 True=入库；False=本票确认无数据/太短（不再重试）；
        由「是否进 got_ok」驱动下轮 pending（None 异常同 False 处理）。"""
        nonlocal ok, skip
        try:
            if not bars or (code in need_full and len(bars) < MIN_BARS):
                skip += 1
                return False
            if code not in need_full and _overlap_mismatch(conn, code, bars):
                # 除权 → 前复权全历史漂移，先覆盖写增量，最后整票重拉
                refetch_list.append(code)
            save_bars(conn, code, bars)
            ok += 1
            got_ok.add(code)
            return True
        except Exception as e:
            skip += 1
            if verbose:
                print("ERR %s %r" % (code, e))
            return False

    pending = list(tasks)
    for rnd in range(1, rounds + 1):
        if not pending:
            break
        n_before = len(pending)
        if verbose and rnd > 1:
            print("  ─ 第 %d 轮并发重试：%d 只（全新 login 会话）─"
                  % (rnd, n_before), flush=True)
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=workers) as pool:
            # ⚑ 用有序 imap 即可：结果按块顺序回来，块内自带 (code,bars,got)，
            #   入库与「是否成功」判定按 code 走，不依赖块序。
            for res in pool.imap(_worker_fetch, _chunkify(pending)):
                for code, bars, got in res:
                    done += 1
                    _save_one(code, bars if got else [])
        conn.commit()
        pending = [(c, s) for (c, s) in pending if c not in got_ok]
        if len(pending) >= n_before:
            # 整轮零进展 → 服务端此刻不可用，别空转，交给串行兜底
            if verbose:
                print("  ⚠ 第 %d 轮零进展（%d 只），提前结束轮次" % (rnd, len(pending)),
                      flush=True)
            break

    # ★ 最终兜底：轮次用尽仍失败的，串行补拉（正常应只剩极少量）
    missing = [c for c, _ in tasks if c not in got_ok]
    if missing:
        if verbose:
            print("  多轮后仍缺 %d 只 → 串行兜底" % len(missing), flush=True)
        bs = bao_login()
        for code in missing:
            try:
                b2 = fetch_daily(bs, code, start=start_map.get(code, start))
                if not b2:
                    continue
                if code in need_full and len(b2) < MIN_BARS:
                    continue
                if code not in need_full and _overlap_mismatch(conn, code, b2):
                    refetch_list.append(code)
                save_bars(conn, code, b2)
                ok += 1
                got_ok.add(code)
            except Exception:
                pass
        conn.commit()
        try:
            import baostock as _b
            _b.logout()
        except Exception:
            pass

    # 除权漂移的票：串行整票全量重拉（数量少，且必须做，否则历史与新增复权口径不一致）
    if refetch_list:
        bs = bao_login()
        for code in refetch_list:
            try:
                b2 = fetch_daily(bs, code, start=start)
                if len(b2) >= MIN_BARS:
                    save_bars(conn, code, b2)
            except Exception:
                pass
        conn.commit()
        try:
            import baostock as _b
            _b.logout()
        except Exception:
            pass
    meta_set(conn, "bars_updated", _today_bj())
    refetch = len(refetch_list)
    if verbose:
        print("日线刷新完成(多进程×%d)：写入%d 跳过%d  用时%.0fs"
              % (workers, ok, skip, time.time() - t0), flush=True)
    return {"ok": ok, "skip": skip, "refetch": refetch}


def _refresh_bars_akshare(conn, codes, full=False, start=DEFAULT_START, end=None,
                          verbose=True, progress=200, workers=3, mark_source=True):
    """akshare 盘后源刷新（前复权 = baostock adjustflag='2' 同口径，沪深京全覆盖）。

    ⚑ 2026-12-17 接入（老罗「akshare 作为 A 股盘后源，和 baostock 互补」）：
      · 增量语义与 baostock 路径一致：从「库内末根 − OVERLAP_DAYS」起拉；
        重叠区收盘差 > DIFF_TOL ⇒ 除权导致前复权漂移 ⇒ 该票整票全量重拉；
      · 并发：线程池（akshare 是纯 HTTP + pandas，I/O 密集）；全局限速 `_ak_throttle`；
      · 返回 dict 带 `failed_codes`（取不到/重拉失败的票），供 auto 模式落腾讯兜底。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    ak = _ak_store()
    if ak is None:
        raise RuntimeError("akshare 适配模块不可用（screener/ak_store.py 缺失）")
    end = end or _latest_trade_day()
    t0 = time.time()
    nw = max(1, int(workers or 1))
    plan = []          # [(code, fetch_start, need_full)]
    for item in codes:
        code = item[0] if isinstance(item, tuple) else item
        md = max_date(conn, code)
        if full or md is None:
            plan.append((code, start, True))
        else:
            s = (datetime.date.fromisoformat(md)
                 - datetime.timedelta(days=OVERLAP_DAYS)).isoformat()
            plan.append((code, max(start, s), False))
    ok = skip = refetch = 0
    failed_codes = []
    if not plan:
        return {"ok": 0, "skip": 0, "refetch": 0, "failed_codes": [], "source": "akshare"}

    def _fetch(code, s):
        _ak_throttle()
        try:
            return code, ak.fetch_daily_ak(code, start=s, end=end)
        except Exception:  # noqa: BLE001
            return code, []

    results = {}
    done = 0
    try:
        with ThreadPoolExecutor(max_workers=nw) as ex:
            futs = [ex.submit(_fetch, c, s) for c, s, _ in plan]
            for fut in as_completed(futs):
                try:
                    code, bars = fut.result()
                except Exception:  # noqa: BLE001
                    code, bars = None, []
                if code:
                    results[code] = bars
                done += 1
                if verbose and progress and done % progress == 0:
                    print("  拉取(akshare) %d/%d  用时%.0fs"
                          % (done, len(plan), time.time() - t0), flush=True)
    except Exception as e:  # noqa: BLE001
        if verbose:
            print("⚠ akshare 并发拉取异常 %r，已尽力入库" % e, flush=True)

    for code, s, need_full in plan:
        bars = results.get(code) or []
        try:
            if not bars:
                skip += 1
                failed_codes.append(code)
                continue
            if not need_full and _overlap_mismatch(conn, code, bars):
                # 除权 → 前复权全历史漂移：整票全量重拉（只重拉这一只）
                full_bars = ak.fetch_daily_ak(code, start=start, end=end)
                if full_bars and len(full_bars) >= MIN_BARS:
                    save_bars(conn, code, full_bars)
                    refetch += 1
                    ok += 1
                else:
                    skip += 1
                    failed_codes.append(code)
                continue
            if need_full and len(bars) < MIN_BARS:
                # 次新/长期停牌：源端本就不到 60 根，不算源故障（不交腾讯兜底）
                skip += 1
                continue
            save_bars(conn, code, bars)
            ok += 1
        except Exception as e:  # noqa: BLE001
            skip += 1
            if verbose:
                print("ERR %s %r" % (code, e))
    conn.commit()
    meta_set(conn, "bars_updated", _today_bj())
    if mark_source:
        meta_set(conn, "bars_source", "akshare")
    if verbose:
        print("日线刷新完成(akshare 前复权·并发%d)：写入%d 跳过%d 全量重拉%d 仍缺%d  用时%.0fs"
              % (nw, ok, skip, refetch, len(failed_codes), time.time() - t0), flush=True)
        if failed_codes:
            print("  ⚠ akshare 取不到（例）：%s" % ", ".join(failed_codes[:10]), flush=True)
    return {"ok": ok, "skip": skip, "refetch": refetch,
            "failed_codes": failed_codes, "source": "akshare"}


def _partition_bj(codes):
    """北交所与沪深分开。baostock 没有北交所，不能跟沪深增量混在同一条登录里拉。"""
    bj, rest = [], []
    for item in codes:
        code = item[0] if isinstance(item, tuple) else item
        if ash_market.is_bj(code):
            bj.append(item)
        else:
            rest.append(item)
    return bj, rest


def _merge_refresh_stat(base, extra):
    out = dict(base or {})
    if not extra:
        return out
    for k in ("ok", "skip", "refetch"):
        out[k] = out.get(k, 0) + extra.get(k, 0)
    if extra.get("bj"):
        out["bj"] = extra["bj"]
    return out


def _refresh_bars_tencent(conn, codes, full=False, start=DEFAULT_START, end=None,
                          verbose=True, progress=200, workers=2, mark_source=True):
    """腾讯前复权源刷新（无 baostock 依赖，永远不会被单源卡死）。

    自动拆分轻量/全量（2026-10-19 老罗拍板「轻量版」）：
      · full=True 或某票基础数据缺失/过旧(末根距今天数>STALE_GUARD)
        → 走 _refresh_bars_tencent_full（整票 800 天覆盖写）。
      · 基础已存在 → 走 _refresh_bars_tencent_light：只复核最近 ~45 自然日 qfq 尾段
        （抓除权漂移）+ 分钟线合成「今日 1 根」补缺，不重拉全历史。
    前者把全市场刷新从 ~8min 降到 ~2min（仅增量），且仍不被单源卡死。
    """
    end = end or _latest_trade_day()
    today = end
    light_codes, full_codes = [], []
    for item in codes:
        code = item[0] if isinstance(item, tuple) else item
        if full:
            full_codes.append(item)
            continue
        md = max_date(conn, code)
        if md is None:
            full_codes.append(item)
            continue
        try:
            gap = (datetime.date.fromisoformat(today)
                   - datetime.date.fromisoformat(md)).days
        except Exception:
            gap = 999
        if gap > STALE_GUARD:
            full_codes.append(item)
        else:
            light_codes.append(item)
    if verbose:
        print("腾讯刷新拆分：轻量(只补增量) %d 只 / 全量 %d 只"
              % (len(light_codes), len(full_codes)), flush=True)

    stats = {"ok": 0, "skip": 0, "refetch": 0, "no_tail": 0,
             "light": len(light_codes)}
    if full_codes:
        s = _refresh_bars_tencent_full(conn, full_codes, start=start, end=end,
                                       verbose=verbose, progress=progress, workers=workers)
        stats["ok"] += s.get("ok", 0)
        stats["skip"] += s.get("skip", 0)
        stats["refetch"] += s.get("refetch", 0)
    if light_codes:
        s = _refresh_bars_tencent_light(conn, light_codes, start=start, end=end,
                                        verbose=verbose, progress=progress, workers=workers)
        stats["ok"] += s.get("ok", 0)
        stats["skip"] += s.get("skip", 0)
        stats["refetch"] += s.get("refetch", 0)
        stats["no_tail"] += s.get("no_tail", 0)
    meta_set(conn, "bars_updated", _today_bj())
    if mark_source:
        meta_set(conn, "bars_source", "tencent")
    if verbose:
        print("日线刷新完成(腾讯前复权)：轻量%d只 全量%d只 跳过%d只 尾段缺失%d只"
              % (stats["light"], len(full_codes), stats["skip"],
                 stats["no_tail"]), flush=True)
    return dict(stats, source="tencent")


def _refresh_bars_tencent_full(conn, codes, start=DEFAULT_START, end=None,
                               verbose=True, progress=200, workers=2):
    """腾讯前复权「整票全量」刷新（被 --full 或基础缺失票调用）。

    并发拉取（I/O 密集，线程池安全；SQLite 写入回主线程避免并发写）。
    每只全窗口拉取（start→end），整票覆盖写；不足 MIN_BARS 跳过（停牌/次新）。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    end = end or _latest_trade_day()
    t0 = time.time()
    nw = max(1, int(workers or 1))
    ok = skip = 0
    results = {}

    def _fetch(item):
        code = item[0] if isinstance(item, tuple) else item
        try:
            return code, fetch_daily_tencent(code, start=start, end=end)
        finally:
            time.sleep(TENCENT_THROTTLE)

    try:
        with ThreadPoolExecutor(max_workers=nw) as ex:
            futs = [ex.submit(_fetch, it) for it in codes]
            done = 0
            for fut in as_completed(futs):
                try:
                    code, bars = fut.result()
                except Exception:  # noqa: BLE001
                    code, bars = None, []
                results[code] = bars
                done += 1
                if verbose and done % progress == 0:
                    print("  拉取(腾讯) %d/%d  用时%.0fs" % (done, len(codes), time.time() - t0),
                          flush=True)
    except Exception as e:  # noqa: BLE001
        if verbose:
            print("⚠ 腾讯并发拉取异常 %r，已尽力入库" % e, flush=True)

    # 入库（单线程，避免 SQLite 并发写）
    for code, bars in results.items():
        if not code:
            continue
        try:
            if not bars or len(bars) < MIN_BARS:
                skip += 1
                continue
            save_bars(conn, code, bars)
            append_today_bar_if_missing(conn, code, bars)  # 日线缺今日则补分钟线合成K
            ok += 1
            conn.commit()
        except Exception as e:  # noqa: BLE001
            skip += 1
            if verbose:
                print("ERR %s %r" % (code, e))
    if verbose:
        print("日线刷新完成(腾讯前复权·全量·并发%d)：写入%d 跳过%d  用时%.0fs"
              % (nw, ok, skip, time.time() - t0), flush=True)
    return {"ok": ok, "skip": skip, "refetch": 0, "source": "tencent"}


def _refresh_bars_tencent_light(conn, codes, start=DEFAULT_START, end=None,
                                verbose=True, progress=200, workers=2):
    """腾讯前复权「轻量增量」刷新（基础数据已存在时）。

    每只只做两件事，整体不重拉 800 天历史：
      ① 拉最近 ~TAIL_CAL_DAYS 自然日的 qfq 尾段，与库内重叠区做除权漂移校验；
         → 命中漂移则**就地降级全量重拉这 1 只**（不影响其他票）。
      ② 用分钟线合成「今日 1 根」补缺（日线源未含当日的情形）。
    耗时从全量 ~8min 降到 ~2min（仅增量），仍不被单源卡死。

    ⚑ 老罗 2026-12-10：显式 --start（≠DEFAULT_START）时按指定日期作轻量窗口
    起点，用于精确补齐中间缺失交易日；此前 --start 只作用于全量分支，
    轻量模式写死今日−45 天，导致指定日期补数无效。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    end = end or _latest_trade_day()
    today = end
    if start and start != DEFAULT_START:
        tail_start = start
    else:
        tail_start = (datetime.date.fromisoformat(today)
                      - datetime.timedelta(days=TAIL_CAL_DAYS)).isoformat()
    t0 = time.time()
    nw = max(1, int(workers or 1))
    ok = skip = refetch = no_tail = 0

    def _fetch(item):
        code = item[0] if isinstance(item, tuple) else item
        try:
            tail = fetch_daily_tencent(code, start=tail_start, end=end, count=800)
            tb = synth_today_bar_tencent(code)
            return code, tail, tb
        finally:
            time.sleep(TENCENT_THROTTLE)

    results = {}
    try:
        with ThreadPoolExecutor(max_workers=nw) as ex:
            futs = [ex.submit(_fetch, it) for it in codes]
            done = 0
            for fut in as_completed(futs):
                try:
                    code, tail, tb = fut.result()
                except Exception:  # noqa: BLE001
                    code, tail, tb = None, [], None
                results[code] = (tail, tb)
                done += 1
                if verbose and done % progress == 0:
                    print("  轻量拉取(腾讯) %d/%d  用时%.0fs"
                          % (done, len(codes), time.time() - t0), flush=True)
    except Exception as e:  # noqa: BLE001
        if verbose:
            print("⚠ 腾讯轻量并发拉取异常 %r，已尽力入库" % e, flush=True)

    for code, (tail, tb) in results.items():
        if not code:
            continue
        try:
            # ① 除权漂移检测：尾段与库内重叠区差超容差 → 该票降级全量重拉
            if tail and _overlap_mismatch(conn, code, tail):
                full_bars = fetch_daily_tencent(code, start=start, end=end, count=800)
                if full_bars and len(full_bars) >= MIN_BARS:
                    save_bars(conn, code, full_bars)
                    append_today_bar_if_missing(conn, code, full_bars)
                    ok += 1
                    refetch += 1
                    conn.commit()
                    continue
                skip += 1          # 全量也拉不到 → 跳过
                conn.commit()
                continue
            # ② 尾段覆盖写（刷新最近 ~30 交易日，保持 qfq 口径最新）
            if tail:
                save_bars(conn, code, tail)
            # ③ 合成今日 1 根补缺（日线源未含当日时）
            md = max_date(conn, code)
            added = False
            if md != today and tb:
                save_bars(conn, code, [tb])
                added = True
            if not tail:
                # ⚑ 老罗 2026-12-10：尾段没拉到必须单独计数 —— 此前只要「今日 bar
                # 合成成功」就记 ok，源端 501 限流时 2800 只票静默没补到指定日期，
                # 日志却显示「5023 只成功」。指定日期补数场景尤其不能被这个数骗。
                no_tail += 1
                if not added:
                    #   · 今日 bar 本就在库（md==today）→ 数据已最新 → 记 ok；
                    #   · 真缺今日 bar 又取不到 → 记 skip（网络全断，无法补齐）。
                    if max_date(conn, code) == today:
                        ok += 1
                    else:
                        skip += 1
                    conn.commit()
                    continue
            ok += 1
            conn.commit()
        except Exception as e:  # noqa: BLE001
            skip += 1
            if verbose:
                print("ERR %s %r" % (code, e))
    if verbose:
        print("轻量增量完成(腾讯)：%d 只（含除权降级全量 %d）跳过%d  尾段缺失%d  用时%.0fs"
              % (ok, refetch, skip, no_tail, time.time() - t0), flush=True)
    return {"ok": ok, "skip": skip, "refetch": refetch,
            "no_tail": no_tail, "source": "tencent"}


def stat(conn):
    n_s = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
    n_b = conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0]
    n_c = conn.execute("SELECT COUNT(DISTINCT code) FROM bars").fetchone()[0]
    last = conn.execute("SELECT MAX(d) FROM bars").fetchone()[0]
    return dict(stocks=n_s, bars=n_b, codes_with_bars=n_c, last_bar=last,
                universe_updated=meta_get(conn, "universe_updated"),
                bars_updated=meta_get(conn, "bars_updated"))


def main():
    args = sys.argv[1:]
    conn = connect()
    init_db(conn)
    if "--refresh-universe" in args:
        refresh_universe(conn)
    elif "--refresh" in args:
        codes = None
        if "--code" in args:
            i = args.index("--code")
            codes = [(c, "") for c in args[i + 1].split(",")]
        if not conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]:
            refresh_universe(conn)
        refresh_bars(
            conn, codes=codes,
            full=("--full" in args),
            limit=(args[args.index("--limit") + 1] if "--limit" in args else None),
            start=(args[args.index("--start") + 1] if "--start" in args else DEFAULT_START),
            workers=int(args[args.index("--workers") + 1]) if "--workers" in args else 6,
            source=(args[args.index("--source") + 1] if "--source" in args else "auto"),
        )
    elif "--stat" in args:
        print(json.dumps(stat(conn), ensure_ascii=False, indent=2))
    else:
        print(__doc__)
    conn.close()


if __name__ == "__main__":
    main()
