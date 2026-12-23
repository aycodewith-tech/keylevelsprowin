"""Trade ticket maths for AYTRADES KEYLEVELS: settings, stop/target, lot sizing.

Nothing here sends an order. `build` returns the ticket plus every reason it must not
be sent. `execution.py` holds the account-level gate and the MT5 order sender.
"""
import math

MAGIC = 20261223

TRADE_DEFAULT = {
    'risk_pct': 5.0,          # sizing hint: % of equity to risk per trade
    'max_risk_pct': 20.0,     # hard ceiling the gate refuses to cross
    'sl_mode': 'structure',   # 'structure' (POI / sweep wick) or 'percent'
    'sl_pct': 15.0,
    'tp_mode': 'rr',          # 'rr' (R multiple) or 'percent'
    'rr': 3.0,
    'tp_pct': 40.0,
    'tp_pct_ceiling': 40.0,   # take profit may not sit further than this % from entry
    'min_rr': 1.5,
    'max_lot': 0.1,
    'max_open': 1,
    'per_day': 25,
    'per_hour': 5,
    'cooldown_s': 300,
    'daily_loss_pct': 50.0,
    'drawdown_pct': 40.0,
    'buffer_ticks': 0.0,      # extra distance beyond the structural stop, in points
    'live': True,             # False = preview only, SEND ORDER is refused
    'deviation': 20,
}

BOUNDS = {
    'risk_pct': (0.05, 100.0), 'max_risk_pct': (0.05, 100.0), 'sl_pct': (0.05, 90.0),
    'rr': (0.5, 50.0), 'tp_pct': (0.05, 99.0), 'tp_pct_ceiling': (0.5, 99.0),
    'min_rr': (0.5, 50.0), 'max_lot': (0.01, 100.0), 'max_open': (1, 50),
    'per_day': (1, 500), 'per_hour': (1, 100), 'cooldown_s': (0, 86400),
    'daily_loss_pct': (1.0, 100.0), 'drawdown_pct': (1.0, 100.0),
    'buffer_ticks': (0.0, 5000.0), 'deviation': (0, 500),
}


def number(value, default=0.0):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def cleaned(raw, base=None):
    """Validate an incoming trade-settings dict field by field."""
    out = dict(TRADE_DEFAULT if base is None else base)
    raw = raw if isinstance(raw, dict) else {}
    for key, (low, high) in BOUNDS.items():
        if key in raw:
            out[key] = min(max(number(raw[key], out[key]), low), high)
    if raw.get('sl_mode') in ('structure', 'percent'):
        out['sl_mode'] = raw['sl_mode']
    if raw.get('tp_mode') in ('rr', 'percent'):
        out['tp_mode'] = raw['tp_mode']
    if 'live' in raw:
        out['live'] = bool(raw['live'])
    return out


def build(trade, hit, price, info, equity, lots=None):
    """Turn a signal hit plus the live price into a checked trade ticket."""
    side = 'BUY' if hit.get('side') == 'bullish' else 'SELL'
    buy = side == 'BUY'
    reasons = []
    digits = int(number(info.get('digits'), 2))
    point = number(info.get('point'))
    tick_size = number(info.get('trade_tick_size')) or point
    tick_value = number(info.get('trade_tick_value'))
    step = number(info.get('volume_step'))
    vmin = number(info.get('volume_min'))
    vmax = number(info.get('volume_max'))
    price = number(price)
    if price <= 0 or tick_size <= 0 or tick_value <= 0:
        reasons.append('symbol price or tick value unavailable')

    stop = number(hit.get('stop'))
    if trade.get('sl_mode') == 'percent':
        sl = price * (1 - trade['sl_pct'] / 100.0) if buy else price * (1 + trade['sl_pct'] / 100.0)
    elif stop > 0:
        room = number(trade.get('buffer_ticks')) * point
        sl = stop - room if buy else stop + room
    else:
        sl = 0.0
        reasons.append('signal has no structural stop and the stop mode is not percent')
    if sl and ((buy and sl >= price) or (not buy and sl <= price)):
        reasons.append('stop loss is on the wrong side of the entry price')

    distance = abs(price - sl) if sl else 0.0
    sl_pct_actual = (distance / price * 100.0) if (distance and price) else 0.0
    if distance and sl_pct_actual > trade['sl_pct'] + 1e-9:
        reasons.append('stop is %.2f%% from entry, above the %.2f%% ceiling' % (sl_pct_actual, trade['sl_pct']))

    if trade.get('tp_mode') == 'percent':
        tp = price * (1 + trade['tp_pct'] / 100.0) if buy else price * (1 - trade['tp_pct'] / 100.0)
    elif distance:
        tp = price + trade['rr'] * distance if buy else price - trade['rr'] * distance
    else:
        tp = 0.0
        reasons.append('take profit cannot be placed without a stop distance')

    rr_actual = (abs(tp - price) / distance) if (distance and tp) else 0.0
    if rr_actual and rr_actual < trade['min_rr'] - 1e-9:
        reasons.append('reward:risk %.2f is below the %.2f minimum' % (rr_actual, trade['min_rr']))
    tp_dist_pct = (abs(tp - price) / price * 100.0) if (tp and price) else 0.0
    if tp and tp_dist_pct > trade['tp_pct_ceiling'] + 1e-9:
        reasons.append('take profit is %.2f%% from entry, above the %.2f%% ceiling' % (tp_dist_pct, trade['tp_pct_ceiling']))

    # The broker refuses a stop or a target that sits closer to the price than its own
    # minimum stop distance (SYMBOL_TRADE_STOPS_LEVEL): retcode 10016 Invalid stops.
    # MetaTrader 5 measures it against the price the position is closed at - Bid for a
    # BUY, Ask for a SELL - and the check happens when the level is attached, which is
    # after the market order has already filled.  Refuse the ticket up front instead of
    # opening a position the broker will not let us protect.
    stops_level = number(info.get('trade_stops_level'))
    if stops_level > 0 and point > 0:
        need = stops_level * point
        bid, ask = number(info.get('bid')), number(info.get('ask'))
        reference = (bid if buy else ask) or price
        for label, level in (('stop loss', sl), ('take profit', tp)):
            gap = abs(reference - level) if level else 0.0
            if level and gap + 1e-12 < need:
                reasons.append('%s is %.3f from the price: the broker needs at least %d points (%.3f) '
                               'or it refuses the level as Invalid stops' % (label, gap, int(stops_level), need))

    per_lot = (distance / tick_size * tick_value) if distance else 0.0
    cap = min(vmax or trade['max_lot'], trade['max_lot'])
    if vmin and vmin > cap + 1e-12:
        reasons.append('broker minimum lot %.2f is above the %.2f lot cap' % (vmin, cap))
    want = number(lots)
    if want <= 0:
        want = (equity * trade['risk_pct'] / 100.0 / per_lot) if per_lot > 0 else 0.0
        if step > 0:
            want = math.floor(want / step + 1e-9) * step
        want = round(min(want, cap), 2)
    else:
        if step > 0 and abs(round(want / step) * step - want) > 1e-6:
            reasons.append('lot size %.2f is not a multiple of the %.2f step' % (want, step))
        if vmin and want < vmin - 1e-12:
            reasons.append('lot size %.2f is below the broker minimum %.2f' % (want, vmin))
        if want > cap + 1e-12:
            reasons.append('lot size %.2f is above the %.2f lot cap' % (want, cap))
    if want <= 0:
        reasons.append('lot size is zero: the risk budget does not buy the broker minimum lot')

    risk = per_lot * want if want > 0 else 0.0
    risk_pct_actual = (risk / equity * 100.0) if equity else 0.0
    if risk_pct_actual > trade['max_risk_pct'] + 1e-9:
        reasons.append('this order risks %.2f%% of equity, above the %.2f%% ceiling' % (risk_pct_actual, trade['max_risk_pct']))

    return {
        'ok': not reasons,
        'reasons': reasons,
        'symbol': hit.get('symbol'),
        'side': side,
        'entry': round(price, digits),
        'sl': round(sl, digits) if sl else 0.0,
        'tp': round(tp, digits) if tp else 0.0,
        'risk': round(risk, 2),
        'risk_pct': round(risk_pct_actual, 2),
        'reward': round(abs(tp - price) * want / tick_size * tick_value, 2) if (tp and want) else 0.0,
        'rr': round(rr_actual, 2),
        'sl_pct': round(sl_pct_actual, 2),
        'tp_pct': round(tp_dist_pct, 2),
        'lots': want,
        'suggested': round(min(((equity * trade['risk_pct'] / 100.0 / per_lot) if per_lot > 0 else 0.0), cap), 2),
        'equity': round(equity, 2),
        'pattern': hit.get('pattern'),
        'note': hit.get('note', ''),
    }
