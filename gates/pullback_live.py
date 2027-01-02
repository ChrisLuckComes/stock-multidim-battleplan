"""Live pullback plans and confirmation of pre-priced plans."""
import datetime as dt
import json
import math
from decimal import Decimal, ROUND_FLOOR

from gates.pullback_setup import trend_alignment, fetch_us_15m_bars_ex, _exit_targets
from rule123 import atr14
from gates.us_overnight import _et_datetime


def minute(t):
    h, m = map(int, t[-5:].split(":"))
    return 60*h + m


def completed(day, market, now):
    rows = day["minutes"]
    clock = minute(rows[-1]["t"])
    today = now.date().isoformat()
    if not 0 <= now.hour*60 + now.minute - clock <= 3:
        raise ValueError("报价时间不匹配")
    if market == "CN":
        if day["date"][:10] != today:
            raise ValueError("非当日行情")
        points = {minute(r["t"]): r for r in rows}
        for start in list(range(570, 690, 15)) + list(range(780, 900, 15)):
            if start+15 >= clock:
                break
            block = [points[i] for i in range(start+1, start+16)]
            if start in (570, 780) and start in points:
                block.insert(0, points[start])
            yield start+15, min(float(r["l"]) for r in block), max(
                float(r["h"]) for r in block), float(block[-1]["c"])
    else:
        bars, source, _ = fetch_us_15m_bars_ex(day["code"])
        if source not in ("yahoo", "xueqiu"):
            raise ValueError("缺少起始时间标记的原生15分钟线")
        for b in bars:
            bj = dt.datetime.fromisoformat(b["d"][:16])
            et = _et_datetime(bj - dt.timedelta(hours=8))
            end = et.hour*60 + et.minute + 15
            if et.date() == now.date() and end < clock:
                yield end, float(b["l"]), float(b["h"]), float(b["c"])


def reclaim(bars, fast, slow, ema=None, projected=False):
    signal = None
    touched = set()
    previous = -1
    for end, low, high, close in bars:
        if end <= previous or not 0 < low <= close <= high or not math.isfinite(high):
            raise ValueError("15分钟数据异常")
        previous = end
        if signal:
            if low <= signal[2]:
                raise ValueError("确认K低点已失守")
            continue
        for line, level in ((21, slow), (9, fast)):
            if ema is not None and ema != line:
                continue
            # Every intraday estimate starts from yesterday's EMA, never the prior 15m estimate.
            if projected:
                level += (close - level) * 2 / (line + 1)
            if low <= level:
                touched.add(line)
            if line in touched and close > level:
                signal = (end, line, low, high)
                break
    if not signal:
        raise ValueError("未见已完成15分钟K触线并收回")
    return signal


def confirm(bars, fast, slow, price, entry, stop, target, cap, ema=None):
    if target is None:
        raise ValueError("缺少止盈目标，无法计算赔率")
    if not all(math.isfinite(x) and x > 0 for x in
               (fast, slow, price, entry, stop, target)) or fast < slow:
        raise ValueError("趋势或计划无效")
    end, line, low, high = reclaim(bars, fast, slow, ema)
    if price <= high:
        trigger = Decimal(str(high)).quantize(Decimal(".01"), rounding=ROUND_FLOOR) + Decimal(".01")
        ceiling = (target + 1.5 * stop) / 2.5
        if cap is not None:
            ceiling = min(cap, ceiling)
        if float(trigger) > ceiling:
            raise ValueError("突破价已超过计划或赔率上限")
        raise ValueError("等突破至 %.2f 再判" % trigger)
    if price < entry or price <= stop or (cap is not None and not price <= cap):
        raise ValueError("现价不在原计划范围")
    if target-price < 1.5*(price-stop):
        raise ValueError("按原止损目标，现价不足1.5R")
    return "EMA%d %02d:%02d 高%.4f 低%.4f | 原止损%.4f 目标%.4f" % (
        line, end//60, end%60, high, low, stop, target)


def live_check(day, daily, market, entry, stop, target, cap, ema=None):
    now = _et_datetime() if market == "US" else dt.datetime.utcnow()+dt.timedelta(hours=8)
    history = [b for b in daily if b["d"][:10] < now.date().isoformat()]
    trend = trend_alignment(history)
    if not trend["aligned"] or trend["ema50"] is None:
        raise ValueError("已完成日线不足或趋势不符")
    return confirm(completed(day, market, now), trend["ema9"], trend["ema21"],
                   float(day["minutes"][-1]["c"]), entry, stop, target, cap, ema)


def setup_plan(history, bars, market, ema=None, cap=None):
    trend = trend_alignment(history)
    if not trend["aligned"] or trend["ema50"] is None:
        raise ValueError("已完成日线不足或趋势不符")
    end, line, low, high = reclaim(bars, trend["ema9"], trend["ema21"], ema, projected=True)
    # Normalize vendor float32 noise before advancing to the next cent.
    entry = float(Decimal(str(round(high, 4))).quantize(
        Decimal(".01"), rounding=ROUND_FLOOR) + Decimal(".01"))
    atr = atr14(history)
    if not atr or not math.isfinite(atr):
        raise ValueError("缺少有效ATR")
    stop = min(low, entry - atr) if market == "CN" else low
    stop = round(stop, 2)
    if not 0 < stop < entry:
        raise ValueError("止损不在入场价下方")
    target, wall, _, _ = _exit_targets(history, entry, stop, atr)
    target = round(target, 2)
    ceiling = (target + 1.5 * stop) / 2.5
    if cap is not None:
        ceiling = min(ceiling, cap)
    if not math.isfinite(ceiling) or ceiling < entry:
        raise ValueError("突破价超过上限")
    return dict(entry=entry, stop=stop, target=target, cap=cap, atr=atr,
                high=high, low=low, end=end, ema=line, near_wall=wall,
                rr_ceiling=math.floor(ceiling*100 + 1e-8)/100)


def auto_live(day, daily, market, args):
    """Return a frozen trigger plan. Pending signals cannot reach the order decision."""
    plan = None
    try:
        if args.asof or getattr(args, "asof_date", None):
            raise ValueError("15m确认仅实时使用")
        if any(x is not None for x in (args.entry, args.stop, args.target)):
            raise ValueError("显式计划需完整三价")
        now = _et_datetime() if market == "US" else dt.datetime.utcnow()+dt.timedelta(hours=8)
        history = [b for b in daily if b["d"][:10] < now.date().isoformat()]
        plan = setup_plan(history, completed(day, market, now), market, args.ema, args.cap)
        rows = day["minutes"]
        if any(float(r["l"]) <= plan["low"] for r in rows if minute(r["t"]) > plan["end"]):
            plan = None
            raise ValueError("确认K低点已失守")
        price = float(rows[-1]["c"])
        if not math.isfinite(price) or price <= 0:
            raise ValueError("报价无效")
        if price < plan["entry"]:
            raise ValueError("等突破至 %.2f 再判" % plan["entry"])
        if price > plan["rr_ceiling"]:
            raise ValueError("已超买入上限")
        return plan
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        if args.json:
            print(json.dumps(dict(action="不买", reason=str(exc), pullback15=plan), ensure_ascii=False))
        elif args.brief:
            if str(exc).startswith("等突破"):
                print("不买，" + str(exc))
            elif plan and str(exc) == "已超买入上限":
                print("不买，突破参考价 %.2f" % plan["entry"])
            else:
                print("不买")
        else:
            print("不买 ·", exc)
            if plan:
                print("候选突破 %.2f 止损 %.2f 目标 %.2f" %
                      (plan["entry"], plan["stop"], plan["target"]))
        return None
