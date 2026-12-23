"""Manual "Enter now": market entry with operator-typed stop loss and take profit.

It reuses the very same maths, account gate and sender as the signal ticket
(trading.build -> execution.gate -> execution.send). The only difference is where the
stop and target come from: the operator's fields instead of the signal, so a trade can
still be entered after price has left the signal zone.
"""
import copy
import time

import execution
import trading

PATTERN = 'Manual entry (Enter now)'


def reason(exc):
    while getattr(exc, 'exceptions', ()):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def value(raw):
    try:
        out = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return out if out == out and abs(out) != float('inf') else 0.0


def link():
    """The same local MT5 bindings the signal ticket opens."""
    import tickets
    return tickets.mt5_link()


def spec(mt5, symbol):
    import tickets
    return tickets.symbol_spec(mt5, symbol)


def order(desk, symbol, side, lots, sl, tp, send=False):
    """Price one manual market entry from the live quote; with send=True push it to MT5."""
    try:
        symbol = str(symbol or '').strip()
        side = str(side or '').strip().upper()
        if not symbol:
            return {'ok': False, 'reasons': ['Choose the symbol for this manual entry.']}
        if side not in ('BUY', 'SELL'):
            return {'ok': False, 'reasons': ['Choose BUY or SELL for this manual entry.']}
        sl, tp = value(sl), value(tp)
        if sl <= 0 or tp <= 0:
            return {'ok': False, 'reasons': ['Type both a stop loss and a take profit price.']}
        with desk.lock:
            trade = trading.cleaned(desk.settings.get('trade'))
            ledger = copy.deepcopy(desk.ledger)
        if send and not trade.get('live', True):
            return {'ok': False, 'reasons': ['Live execution is switched off in the trade settings (preview only).']}
        mt5 = link()
        account = mt5.account_info()
        if account is None:
            return {'ok': False, 'reasons': ['MT5 account_info failed: %s' % (mt5.last_error(),)]}
        equity = float(account.equity)
        info = spec(mt5, symbol)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return {'ok': False, 'reasons': ['No tick available for %s' % symbol]}
        price = float(tick.ask if side == 'BUY' else tick.bid)
        info = dict(info, bid=float(getattr(tick, 'bid', 0) or 0), ask=float(getattr(tick, 'ask', 0) or 0))
        distance = abs(price - sl)
        rr = (abs(tp - price) / distance) if distance else 0.0
        hit = {'pattern': PATTERN, 'side': 'bullish' if side == 'BUY' else 'bearish',
               'stop': sl, 'note': 'Manual entry: stop and target typed by the operator.',
               'symbol': symbol}
        params = dict(trade, sl_mode='structure', tp_mode='rr', rr=rr, buffer_ticks=0.0)
        ticket = trading.build(params, hit, price, info, equity, lots)
        ticket['frame'] = 'manual'
        ticket['pattern'] = PATTERN
        ticket['manual'] = True
        ticket['currency'] = str(getattr(account, 'currency', '') or '')
        positions = mt5.positions_get() or ()
        check = execution.gate(trade, ledger, equity, time.time(), len(positions))
        ticket['gate'] = check
        ticket['reasons'] = list(ticket['reasons']) + [r for r in check['reasons'] if r not in ticket['reasons']]
        ticket['ok'] = not ticket['reasons']
        ticket['live'] = bool(trade.get('live', True))
        ticket['account'] = {'login': getattr(account, 'login', None), 'equity': equity,
                             'balance': float(getattr(account, 'balance', 0) or 0),
                             'currency': ticket['currency']}
        if not send or not ticket['ok']:
            return ticket
        result = execution.send(mt5, symbol, ticket['side'], ticket['lots'], price,
                                ticket['sl'], ticket['tp'], int(trade.get('deviation', 20)))
        ticket['result'] = result
        if result.get('ok'):
            entry = dict(time=int(time.time()), ticket=result.get('ticket'), symbol=symbol,
                         side=ticket['side'], lots=ticket['lots'], entry=result.get('price', price),
                         sl=ticket['sl'], tp=ticket['tp'], frame='manual', pattern=PATTERN,
                         risk=ticket['risk'], rr=ticket['rr'], verified=bool(result.get('sl_tp_verified')))
            desk.record_trade(entry)
            ticket['trade'] = entry
        else:
            ticket['ok'] = False
            ticket['reasons'] = list(ticket['reasons']) + [
                'broker: %s (retcode %s)' % (result.get('comment', 'rejected'), result.get('retcode'))]
        return ticket
    except Exception as exc:
        return {'ok': False, 'reasons': [reason(exc)]}
