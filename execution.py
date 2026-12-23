"""Account-level risk gate and the MT5 order sender for AYTRADES KEYLEVELS."""
import time

from trading import MAGIC, number

FILLING = ('ORDER_FILLING_IOC', 'ORDER_FILLING_FOK', 'ORDER_FILLING_RETURN')

# Refusals that prove nothing reached the market - the quote simply moved.
RETRY_RETCODES = (10004, 10020, 10021)          # REQUOTE, PRICE_OFF, PRICE_CHANGED
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_INVALID_STOPS = 10016
SEND_ATTEMPTS = 3
RETRY_DELAY = 0.3


def fresh_price(mt5, symbol, side):
    """The live ask/bid after a requote, so the retry is priced at the current market."""
    try:
        tick = mt5.symbol_info_tick(symbol)
    except Exception:                                      # noqa: BLE001
        tick = None
    if tick is None:
        return None
    value = getattr(tick, 'ask' if side == 'BUY' else 'bid', 0)
    return float(value) if value else None


def gate(trade, ledger, equity, now=None, open_count=0):
    """Account rules. ledger = {'times': [...], 'peak_equity': x, 'day': 'YYYY-MM-DD', 'day_start_equity': y}."""
    now = time.time() if now is None else now
    reasons = []
    ledger = ledger if isinstance(ledger, dict) else {}
    times = [t for t in ledger.get('times', []) if isinstance(t, (int, float)) and now - t < 86400]
    today = time.strftime('%Y-%m-%d', time.gmtime(now))
    if open_count >= trade['max_open']:
        reasons.append('%d open position(s): the limit is %d' % (open_count, trade['max_open']))
    day_count = len([t for t in times if time.strftime('%Y-%m-%d', time.gmtime(t)) == today])
    if day_count >= trade['per_day']:
        reasons.append('%d trades today: the limit is %d' % (day_count, trade['per_day']))
    hour_count = len([t for t in times if now - t < 3600])
    if hour_count >= trade['per_hour']:
        reasons.append('%d trades in the last hour: the limit is %d' % (hour_count, trade['per_hour']))
    if times:
        last = max(times)
        if now - last < trade['cooldown_s']:
            reasons.append('cooldown: %d s of the %d s pause still to run' % (int(trade['cooldown_s'] - (now - last)), int(trade['cooldown_s'])))
    peak = number(ledger.get('peak_equity'))
    drawdown = ((peak - equity) / peak * 100.0) if (peak > 0 and equity > 0) else 0.0
    if peak > 0 and equity > 0 and drawdown >= trade['drawdown_pct']:
        reasons.append('drawdown %.1f%% from the equity peak: the %.1f%% stop is hit' % (drawdown, trade['drawdown_pct']))
    if ledger.get('day') == today:
        start = number(ledger.get('day_start_equity'))
        if start > 0 and equity > 0:
            loss = (start - equity) / start * 100.0
            if loss >= trade['daily_loss_pct']:
                reasons.append('daily loss %.1f%% of the day-start equity: the %.1f%% stop is hit' % (loss, trade['daily_loss_pct']))
    return {'ok': not reasons, 'reasons': reasons, 'day_count': day_count, 'hour_count': hour_count,
            'open': open_count, 'drawdown_pct': round(drawdown, 2)}


def flatten(mt5, symbol, side, ticket, lots, deviation=20):
    """Close a position the broker would not let us protect.  Returns (closed, why).

    On the ARIA MCP link the SL/TP are attached with a second request after the market
    order has filled, so a refused level leaves a live position with no stop.  A position
    this app opened is never left like that: it is closed again straight away.
    """
    closer = getattr(mt5, 'close_position', None)
    if callable(closer):
        try:
            closer(int(ticket))
            return True, ''
        except Exception as exc:                           # noqa: BLE001
            return False, str(exc) or type(exc).__name__
    try:
        opposite = 'SELL' if str(side).upper() == 'BUY' else 'BUY'
        request = {'action': mt5.TRADE_ACTION_DEAL, 'symbol': symbol, 'volume': float(lots),
                   'type': mt5.ORDER_TYPE_SELL if str(side).upper() == 'BUY' else mt5.ORDER_TYPE_BUY,
                   'position': int(ticket), 'deviation': int(deviation), 'magic': MAGIC,
                   'comment': 'AYTRADES KEYLEVELS unprotected close'}
        price = fresh_price(mt5, symbol, opposite)
        if price:
            request['price'] = price
        for name in FILLING:
            mode = getattr(mt5, name, None)
            if mode is not None:
                request['type_filling'] = mode
                break
        result = mt5.order_send(request)
        if getattr(result, 'retcode', None) == TRADE_RETCODE_DONE:
            return True, ''
        return False, 'retcode %s %s' % (getattr(result, 'retcode', None),
                                         getattr(result, 'comment', '') or '')
    except Exception as exc:                               # noqa: BLE001
        return False, str(exc) or type(exc).__name__


def send(mt5, symbol, side, lots, price, sl, tp, deviation=20):
    """Send one market order with SL and TP attached, then prove they landed."""
    info = getattr(mt5, 'terminal_info', None)
    try:
        terminal = info() if callable(info) else None
    except Exception:                                      # noqa: BLE001
        terminal = None
    if terminal is not None and getattr(terminal, 'trade_allowed', True) is False:
        return {'ok': False, 'stage': 'terminal', 'retcode': 10027,
                'comment': "MetaTrader 5 has 'Algo Trading' switched off - press the Algo Trading button "
                           "in the terminal (it turns itself off when the account is changed)"}
    req = {'action': mt5.TRADE_ACTION_DEAL, 'symbol': symbol, 'volume': float(lots),
           'type': mt5.ORDER_TYPE_BUY if side == 'BUY' else mt5.ORDER_TYPE_SELL,
           'price': float(price), 'sl': float(sl), 'tp': float(tp), 'deviation': int(deviation),
           'magic': MAGIC, 'comment': 'AYTRADES KEYLEVELS', 'type_time': mt5.ORDER_TIME_GTC}
    checked, probe = None, None
    for name in FILLING:
        mode = getattr(mt5, name, None)
        if mode is None:
            continue
        req['type_filling'] = mode
        probe = mt5.order_check(req)
        if probe is not None and getattr(probe, 'retcode', -1) == 0:
            checked = mode
            break
    if checked is None:
        return {'ok': False, 'stage': 'order_check', 'retcode': getattr(probe, 'retcode', None),
                'comment': str(getattr(probe, 'comment', '') or mt5.last_error())}
    result = None
    for attempt in range(SEND_ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY * attempt)
        result = mt5.order_send(req)
        if result is None:
            return {'ok': False, 'stage': 'order_send', 'comment': str(mt5.last_error())}
        retcode = getattr(result, 'retcode', None)
        if retcode == getattr(mt5, 'TRADE_RETCODE_DONE', 10009):
            break
        if retcode in RETRY_RETCODES and attempt + 1 < SEND_ATTEMPTS:
            fresh = fresh_price(mt5, symbol, side)
            if fresh:
                req['price'] = fresh
            continue
        return {'ok': False, 'stage': 'order_send', 'retcode': retcode,
                'comment': str(getattr(result, 'comment', '') or 'broker refused the order')}
    retcode = getattr(result, 'retcode', None)
    ticket = getattr(result, 'order', 0) or getattr(result, 'deal', 0)
    position = None
    for _ in range(15):
        for pos in (mt5.positions_get() or ()):
            if getattr(pos, 'ticket', None) == ticket:
                position = pos
                break
        if position is not None:
            break
        time.sleep(0.2)
    verified = False
    refused = None
    if position is not None:
        verified = (abs(number(getattr(position, 'sl', 0)) - float(sl)) < 1e-6
                    and abs(number(getattr(position, 'tp', 0)) - float(tp)) < 1e-6)
        if not verified and number(getattr(position, 'sl', 0)) == 0 and number(getattr(position, 'tp', 0)) == 0:
            retry = mt5.order_send({'action': mt5.TRADE_ACTION_SLTP, 'symbol': symbol, 'position': ticket,
                                    'sl': float(sl), 'tp': float(tp), 'magic': MAGIC})
            refused = (getattr(retry, 'retcode', None), str(getattr(retry, 'comment', '') or ''))
            for pos in (mt5.positions_get() or ()):
                if getattr(pos, 'ticket', None) == ticket:
                    verified = (abs(number(getattr(pos, 'sl', 0)) - float(sl)) < 1e-6
                                and abs(number(getattr(pos, 'tp', 0)) - float(tp)) < 1e-6)
    if position is not None and not verified:
        # The broker refused the levels: never leave the position without its stop.
        closed, why = flatten(mt5, symbol, side, ticket,
                              number(getattr(position, 'volume', lots)) or lots, deviation)
        detail = ('retcode %s%s' % (refused[0], ', ' + refused[1] if refused[1] else '')
                  if refused and refused[0] else (why or 'the levels did not land'))
        return {'ok': False, 'stage': 'sltp', 'ticket': ticket, 'found': True, 'closed': closed,
                'retcode': (refused[0] if refused and refused[0] else TRADE_RETCODE_INVALID_STOPS),
                'price': number(getattr(result, 'price', 0)) or float(price),
                'sl': float(sl), 'tp': float(tp), 'sl_tp_verified': False,
                'comment': ('the order filled (ticket %s) but the broker refused the stop loss / take profit '
                            '(%s); %s' % (ticket, detail,
                                          'the position was closed again so it is not left unprotected'
                                          if closed else
                                          'closing it also failed (%s) - close it in MetaTrader 5 now'
                                          % (why or 'unknown')))}
    return {'ok': True, 'ticket': ticket, 'retcode': retcode,
            'price': number(getattr(result, 'price', 0)) or float(price),
            'sl': float(sl), 'tp': float(tp), 'sl_tp_verified': verified,
            'found': position is not None, 'comment': str(getattr(result, 'comment', ''))}
