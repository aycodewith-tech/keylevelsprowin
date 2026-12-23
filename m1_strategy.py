"""M1 step: market structure shift (MSS) or change of character (CHoCH) + inducement + POI.

Everything here runs on CLOSED M1 candles only. Swing pivots are 2-left / 2-right.

    CHoCH       the first close beyond the most recent confirmed opposite swing after the
                previous structure break ran the other way (character of the market changes).
    MSS         a close beyond the most recent confirmed swing that continues the direction
                the previous break already set (structure shift / continuation).
    Inducement  the break of structure that comes AFTER that CHoCH/MSS. The setup is not
                valid until that second break has printed - the inducement is the trap.
    POI         breaker block first, order block second. If the inducement leg has already
                traded into the breaker block then that breaker block is consumed and may
                not be used as the entry again: the order block is the POI.

A hit is returned only when the latest closed M1 candle is retesting the chosen POI and
closing back out of it on the side of the shift.
"""
from statistics import median


def pivots(bars):
    """Confirmed 2-left / 2-right swing highs and lows as (index, price)."""
    highs, lows = [], []
    for i in range(2, len(bars) - 2):
        b = bars[i]
        if all(b.h > x.h for x in bars[i - 2:i]) and all(b.h >= x.h for x in bars[i + 1:i + 3]):
            highs.append((i, b.h))
        if all(b.l < x.l for x in bars[i - 2:i]) and all(b.l <= x.l for x in bars[i + 1:i + 3]):
            lows.append((i, b.l))
    return highs, lows


def events(bars, highs, lows):
    """Chronological (index, side, kind) close-through-structure events."""
    out, hi_done, lo_done, last = [], set(), set(), None
    for i in range(3, len(bars)):
        c = bars[i].c
        broke_hi = broke_lo = False
        for k, p in highs:
            if k <= i - 3 and k not in hi_done and c > p:
                hi_done.add(k)
                broke_hi = True
        for k, p in lows:
            if k <= i - 3 and k not in lo_done and c < p:
                lo_done.add(k)
                broke_lo = True
        side = 'bullish' if broke_hi and not broke_lo else 'bearish' if broke_lo and not broke_hi else None
        if side is None and broke_hi and broke_lo:
            side = 'bullish' if c >= bars[i].o else 'bearish'
        if side is None:
            continue
        out.append((i, side, 'CHoCH' if last not in (None, side) else 'MSS'))
        last = side
    return out


def blocks(bars):
    """Order blocks and flipped breaker blocks in the last 60 closed candles.

    Each block: side (the trade direction it now serves), low, high, index (the block candle)
    and flip (index of the candle whose close flipped it into a breaker block).
    """
    order, breaker = [], []
    for i in range(max(5, len(bars) - 61), len(bars) - 1):
        a, b = bars[i - 1], bars[i]
        typical = median(abs(x.c - x.o) for x in bars[i - 5:i])
        if not typical or abs(b.c - b.o) < typical * 1.5:
            continue
        side = ('bullish' if a.c < a.o and b.c > a.h and b.c > b.o
                else 'bearish' if a.c > a.o and b.c < a.l and b.c < b.o else None)
        if side is None:
            continue
        tail = bars[i + 1:]
        flip = next((k for k, x in enumerate(tail)
                     if (x.c < a.l if side == 'bullish' else x.c > a.h)), None)
        if flip is None:
            order.append({'side': side, 'low': a.l, 'high': a.h, 'index': i - 1, 'flip': None})
        else:
            flipped = 'bearish' if side == 'bullish' else 'bullish'
            if not any((x.c > a.h if flipped == 'bullish' else x.c < a.l) for x in tail[flip + 1:]):
                breaker.append({'side': flipped, 'low': a.l, 'high': a.h,
                                'index': i - 1, 'flip': i + 1 + flip})
    return order, breaker


def detect_m1(bars):
    """MSS/CHoCH + inducement + POI hits on the latest closed M1 candle."""
    if len(bars) < 30:
        return []
    cur = bars[-1]
    highs, lows = pivots(bars)
    ev = events(bars, highs, lows)
    order, breaker = blocks(bars)
    hits = []
    for side in ('bullish', 'bearish'):
        own = [e for e in ev if e[1] == side]
        if len(own) < 2:
            continue
        i0, _, kind = own[-2]
        i1 = own[-1][0]
        if not i0 < i1 <= len(bars) - 2:
            continue
        bull = side == 'bullish'
        bb = [x for x in breaker if x['side'] == side and i0 - 8 <= x['index'] <= i1]
        ob = [x for x in order if x['side'] == side and i0 - 8 <= x['index'] <= i1]
        brk = bb[-1] if bb else None
        touched = bool(brk) and any(x.h >= brk['low'] and x.l <= brk['high'] for x in bars[i0:i1 + 1])
        if brk and not touched:
            poi, name, note = brk, 'breaker block', 'inducement has not touched the breaker block'
        elif brk and touched and ob:
            poi, name, note = ob[-1], 'order block', 'inducement touched the breaker block - it is consumed, order block used'
        elif ob:
            poi, name, note = ob[-1], 'order block', 'no breaker block in play'
        else:
            continue
        low, high = poi['low'], poi['high']
        start = (poi['flip'] if poi.get('flip') is not None else poi['index']) + 1
        if any((x.c < low) if bull else (x.c > high) for x in bars[start:-1]):
            continue
        if not (cur.l <= high and cur.h >= low and ((cur.c > high) if bull else (cur.c < low))):
            continue
        hits.append({
            'pattern': kind + ' + inducement \u2192 ' + name,
            'side': side,
            'level': high if bull else low,
            'stop': min(low, cur.l) if bull else max(high, cur.h),
            'poi_low': low,
            'poi_high': high,
            'poi': name,
            'shift': {'kind': kind, 'index': i0, 'time': bars[i0].t},
            'inducement': {'index': i1, 'time': bars[i1].t},
            'note': note,
        })
    return hits
