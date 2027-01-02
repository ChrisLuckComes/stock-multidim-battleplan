"""One-line snapshot for the intraday question. No new trade authorization."""
from decimal import Decimal, ROUND_FLOOR


def brief(d, market, chase_pct=None, limit_near=None):
    plan = d.get("pullback15")
    wait = "不买，突破参考价 %.2f" % plan["entry"] if plan else "不买"
    if d.get("action") != "能买":
        return wait
    if (d.get("size") or {}).get("qty") == 0 or d.get("stale_quote_authorized"):
        return "不买"
    channel = d.get("channel_source") is not None
    price = d.get("price")
    stop = d.get("channel_stop") if channel else d.get("stop_exec") or d.get("stop")
    target = d.get("channel_target") if channel else d.get("target")
    cap = d.get("limit_buy") if channel else d.get("cap")
    if not all((price, stop, target, cap)) or not 0 < stop < price < target:
        return "不买"
    rr = max(1.5, d.get("rr_min_effective") or 1.5)
    ceiling = min(cap, (target + rr * stop) / (1 + rr))
    if plan:
        ceiling = min(ceiling, plan["rr_ceiling"])
    if market == "US" and d.get("hang_px") is not None:
        ceiling = min(ceiling, d["hang_px"] + .01)
    if market == "CN":
        if d.get("vwap"):
            ceiling = min(ceiling, d["vwap"] * (1 + chase_pct/100))
        if d.get("limit_up"):
            ceiling = min(ceiling, d["limit_up"] * (1-limit_near) - .01)
    high = Decimal(str(round(ceiling, 9))).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
    low = Decimal(str(price))
    if low > high or low != low.quantize(Decimal(".01")):
        return wait
    unit = "元" if market == "CN" else "美元"
    band = f"{low:.2f}" if low == high else f"{low:.2f}–{high:.2f}"
    return f"能买，{band} {unit}"
