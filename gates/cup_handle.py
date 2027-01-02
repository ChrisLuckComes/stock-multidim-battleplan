"""日线杯柄候选。仅标注形态，不更改交易权限。"""


def cup_handle(bars):
    if len(bars) < 21:
        return None
    last = bars[-1]
    avg = sum(b["v"] for b in bars[-21:-1]) / 20
    if avg <= 0:
        return None
    for size in range(3, 11):
        handle = bars[-size-1:-1]
        base = bars[-size-66:-size-1]
        if len(base) < 7:
            break
        right = base[-1]["h"]
        edge = max(b["h"] for b in handle)
        floor = min(b["l"] for b in handle)
        if not 0 < floor < right or edge > right or last["l"] < floor:
            continue
        left = max(range(len(base)-6), key=lambda i: base[i]["h"])
        cup = base[left:]
        rim = cup[0]["h"]
        if rim <= 0 or abs(right/rim - 1) > .05:
            continue
        bottom = min(range(len(cup)), key=lambda i: cup[i]["l"])
        if not 2 <= bottom <= len(cup)-3:
            continue
        low = cup[bottom]["l"]
        depth = 1 - low/rim
        if not .12 <= depth <= .33 or 1-floor/right > min(.12, depth/3):
            continue
        if floor <= low or max(b["h"] for b in cup[1:-1]) > max(rim, right):
            continue
        if sum(b["v"] for b in handle)/size >= sum(b["v"] for b in cup)/len(cup):
            continue
        if last["c"] > right and last["v"] < 1.5*avg:
            continue
        return dict(advisory_only=True, breakout=last["c"] > right,
                    rim=right, handle_low=floor, handle_days=size,
                    cup_days=len(cup), depth_pct=round(depth*100, 1),
                    rvol=round(last["v"]/avg, 2))
    return None
