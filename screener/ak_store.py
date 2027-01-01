#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股盘后日线源：akshare（https://github.com/akfamily/akshare）—— 与 baostock 互补。

为什么再接一层（2026-12-17 老罗「接入 akshare 作为 A 股盘后源，和 baostock 互补」）
------------------------------------------------------------------------------
baostock 是 `screener/bao_store.py` 的主源，但有几个结构性缺口（本仓库都踩过）：
  1. **没有北交所**（8xxxxx / 920）—— 只能改走腾讯 newfqkline；
  2. **并发 login 限流** —— workers=6 直接被判「黑名单用户」（10001011），
     本机出网不通时 login 会挂死（所以才有 `bao_login_safe` 8s 超时探针）；
  3. **盘后更新有延迟 / 偶发缺日** —— 例如 2026-12-04/07/08/09 当时整段缺失。

akshare 做什么：
  · 复用同一套 SQLite **前复权**日线库（`adjustflag='2'` 同口径）：实测 601208 与
    baostock 重叠 357 根，收盘价逐日 diff = 0.0；600519 2026-12-16 O/H/L/C/V 一致
    （成交量腾讯按手取整，差 ~0.001%，可接受）。
  · 后端自动降级：**em（东财 push2his，单请求，沪深京）→ tx（腾讯 newfqkline，
    支持北交所）→ sina（新浪，兜底）**。
    东财对高频请求会限流（`Push2RateLimitError`）：命中后本进程冷却 `AK_EM_COOLDOWN`
    秒（默认 300s），期间直接跳过 em、走 tx，不反复冲击。
  · 支持 `--adjust qfq/hfq/none`，默认 `qfq`（与 baostock 库内口径一致）；
    输出统一 `bars=[{d,o,h,l,c,v}]`（d=YYYY-MM-DD，旧→新，v 单位=股，c>0 且 v>0）。

用法（批量刷新走 `python screener/bao_store.py --refresh --source akshare`）：
  python screener/ak_store.py 600519 920522 --start 2026-12-01     # 快速看某几只
  python screener/ak_store.py 600519 --backend tx --json           # 指定后端/输出 JSON

环境变量：
  AK_BACKEND=em|tx|sina   强制后端顺序（默认 auto：em→tx→sina）
  AK_EM_COOLDOWN=300      东财限流后的冷却秒数
"""
import argparse
import importlib.util
import json
import math
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import ash_market  # noqa: E402

BACKENDS = ("em", "tx", "sina")
ADJUSTS = ("qfq", "hfq", "none", "")
EM_COOLDOWN = float(os.environ.get("AK_EM_COOLDOWN", "300") or 300)
_EM_BLOCKED_UNTIL = 0.0


class AkshareUnavailable(RuntimeError):
    pass


def available():
    """akshare 是否已装（可选依赖：没装静默禁用、不抛错）。"""
    try:
        return importlib.util.find_spec("akshare") is not None
    except Exception:  # noqa: BLE001
        return False


def _ak():
    if not available():
        raise AkshareUnavailable("akshare 未安装（pip install akshare）")
    # 批量拉取时不刷 tqdm 进度条（akshare 的 tx 接口每次调用会打一条）
    os.environ.setdefault("TQDM_DISABLE", "1")
    import akshare
    return akshare


def _is_rate_limit(exc):
    """东财 push2 限流（akshare.utils.http.Push2RateLimitError，ConnectionError 子类）。"""
    if "RateLimit" in type(exc).__name__:
        return True
    return "限流" in str(exc)


def _em_cooling():
    return time.time() < _EM_BLOCKED_UNTIL


def _trip_em_cooldown(seconds=None):
    global _EM_BLOCKED_UNTIL
    _EM_BLOCKED_UNTIL = time.time() + (EM_COOLDOWN if seconds is None else float(seconds))


def _norm_date(v):
    """akshare 的日期列 → 'YYYY-MM-DD'（pandas 给的可能是 date / Timestamp / str）。"""
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        try:
            return v.strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            pass
    s = str(v).strip().replace("/", "-")
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return s[:10]


def _ymd8(s):
    return str(s)[:10].replace("-", "")


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def _adj_key(adjust):
    a = (adjust or "").lower()
    if a in ("", "none", "bfq"):
        return ""
    return a


def _norm_records(records, start, end, kind):
    """akshare 记录 → [{d,o,h,l,c,v}]（旧→新；v 单位=股）。

    ⚑ 量纲：em（东财）成交量单位是「手」→ ×100；tx（akshare 已按板块换算成股，
      科创板 ×1 / 其余 ×100）、sina 已是「股」→ 不再乘。
    ⚑ 过滤：v<=0 的占位行（停牌/未开盘）直接丢 —— 库内 `is_flat_placeholder_bar`
      同口径，宁可缺一天也不写零成交假 bar。
    """
    out = {}
    for row in records or []:
        try:
            if kind == "em":
                d = _norm_date(row.get("日期"))
                o = _num(row.get("开盘")); c = _num(row.get("收盘"))
                h = _num(row.get("最高")); l = _num(row.get("最低"))
                v = _num(row.get("成交量"))
            else:  # tx / sina 列名为英文
                d = _norm_date(row.get("date"))
                o = _num(row.get("open")); c = _num(row.get("close"))
                h = _num(row.get("high")); l = _num(row.get("low"))
                # akshare 1.18.39 的 stock_zh_a_hist_tx 成交量列名为 amount（单位已换算成股）
                v = _num(row.get("volume"))
                if v is None:
                    v = _num(row.get("amount"))
        except Exception:  # noqa: BLE001
            continue
        if not d or not (start <= d <= end):
            continue
        if None in (o, h, l, c, v):
            continue
        if kind == "em":
            v = v * 100.0
        if min(o, h, l, c) <= 0 or v <= 0:
            continue
        out[d] = {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}
    return [out[k] for k in sorted(out)]


# ────────────────────────────── 三个后端 ──────────────────────────────
def _raw_em(ak, code, start, end, adjust):
    """东财 push2his（单请求、前复权、沪深京）。只接受 6 位裸股票代码。"""
    s_code = str(code)
    if not (len(s_code) == 6 and s_code.isdigit()):
        # 带前缀的是指数（sh000001/sz399001…）：akshare 按 symbol 首位判市场
        # （6→1，其余→0）会把它拼成 0.000001 = 平安银行 —— 绝不能让指数走 em。
        raise ValueError("em 后端只支持 6 位股票代码：%s" % s_code)
    # akshare 1.18.39 起东财日线接口名为 stock_zh_a_hist（旧名 stock_zh_a_hist_em）
    fn = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist")
    df = fn(
        symbol=s_code, period="daily",
        start_date=_ymd8(start), end_date=_ymd8(end), adjust=_adj_key(adjust))
    if df is None or not len(df):
        return []
    return _norm_records(df.to_dict("records"), start, end, "em")


def _raw_tx(ak, code, start, end, adjust):
    """腾讯 newfqkline（akshare 封装；支持北交所 bj、指数带前缀代码）。"""
    mk, digits = ash_market.split_code(str(code))
    sym = mk + digits
    df = ak.stock_zh_a_hist_tx(
        symbol=sym, start_date=_ymd8(start), end_date=_ymd8(end), adjust=_adj_key(adjust))
    if df is None or not len(df):
        return []
    return _norm_records(df.to_dict("records"), start, end, "tx")


def _raw_sina(ak, code, start, end, adjust):
    """新浪日线（akshare 封装；带前缀 symbol、已是股；需 JS 解码，较慢，仅兜底）。"""
    mk, digits = ash_market.split_code(str(code))
    sym = mk + digits
    df = ak.stock_zh_a_hist_sina(
        symbol=sym, start_date=_ymd8(start), end_date=_ymd8(end), adjust=_adj_key(adjust))
    if df is None or not len(df):
        return []
    return _norm_records(df.to_dict("records"), start, end, "sina")


_RAW = {"em": _raw_em, "tx": _raw_tx, "sina": _raw_sina}


def _backend_order(backend=None):
    """后端顺序：显式指定 > 环境变量 AK_BACKEND > 默认 em→tx→sina。"""
    if backend and backend != "auto":
        b = str(backend).lower()
        if b not in _RAW:
            raise ValueError("未知 backend：%s（可选 em/tx/sina）" % backend)
        return [b]
    env = (os.environ.get("AK_BACKEND") or "").strip().lower()
    if env in _RAW:
        return [env]
    return list(BACKENDS)


def fetch_daily_meta(code, start, end, adjust="qfq", backend=None):
    """拉单只日线 → (bars, used_backend, notes)。全部后端失败/无数据 → ([], None, notes)。"""
    ak = _ak()
    start = _norm_date(start)
    end = _norm_date(end)
    notes = []
    for b in _backend_order(backend):
        if b == "em" and (backend in (None, "auto", "")) and _em_cooling():
            notes.append("em: 限流冷却中，跳过")
            continue
        try:
            bars = _RAW[b](ak, code, start, end, adjust)
        except Exception as e:  # noqa: BLE001
            if b == "em" and _is_rate_limit(e):
                _trip_em_cooldown()
                notes.append("em: 限流（冷却 %.0fs）" % EM_COOLDOWN)
            else:
                notes.append("%s: %s: %s" % (b, type(e).__name__, str(e)[:90]))
            continue
        if bars:
            return bars, b, notes
        notes.append("%s: 空" % b)
    return [], None, notes


def fetch_daily_ak(code, start, end, adjust="qfq", backend=None):
    """拉单只日线 → [{d,o,h,l,c,v}]（旧→新，v=股）；拿不到返回 []，不抛错。"""
    bars, _b, _n = fetch_daily_meta(code, start, end, adjust=adjust, backend=backend)
    return bars


def reset_em_cooldown():
    """清空东财限流冷却（测试/手工重试用）。"""
    global _EM_BLOCKED_UNTIL
    _EM_BLOCKED_UNTIL = 0.0


# ────────────────────────────── CLI ──────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(description="akshare A 股盘后日线源（baostock 互补）")
    ap.add_argument("codes", nargs="+", help="股票代码（600519 / 920522 …）")
    ap.add_argument("--start", default=None, help="开始日期（默认 end 前 30 自然日）")
    ap.add_argument("--end", default=None, help="结束日期（默认今日）")
    ap.add_argument("--adjust", default="qfq", choices=["qfq", "hfq", "none"])
    ap.add_argument("--backend", default="auto", choices=["auto", "em", "tx", "sina"])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    import datetime as _dt
    end = a.end or _dt.datetime.now(
        _dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    start = a.start or (_dt.date.fromisoformat(end[:10]) - _dt.timedelta(days=30)).isoformat()
    if not available():
        print("akshare 未安装：pip install akshare")
        return 2
    out = {}
    for code in a.codes:
        bars, used, notes = fetch_daily_meta(code, start, end, adjust=a.adjust,
                                             backend=a.backend)
        out[code] = {"n": len(bars), "backend": used, "notes": notes,
                     "first": bars[0] if bars else None, "last": bars[-1] if bars else None}
        if not a.json:
            print("%s  区间 %s ~ %s  根数=%d  后端=%s%s"
                  % (code, start, end, len(bars), used or "-",
                     ("  备注: " + "; ".join(notes)) if notes else ""))
            for b in bars[-3:]:
                print("   ", b)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if any(v["n"] for v in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
