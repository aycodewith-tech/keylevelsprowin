"""Signal ticket: price one scanner hit against the live MT5 quote and, on request, send it."""
import copy
import os
import sys
import time

import execution
import trading

LINK_TIMEOUT = 12000      # ms the terminal gets to answer initialize()

RETCODE_HINTS = {
    10004: 'the broker requoted the price',
    10011: "the terminal refused the order - check that 'Algo Trading' is switched on in MetaTrader 5",
    10006: 'the broker rejected the request',
    10012: 'the request timed out',
    10014: 'the volume is not valid for this symbol',
    10016: 'the stop loss / take profit was refused (too close to price or on the wrong side)',
    10018: 'the market is closed',
    10019: 'not enough free margin',
    10020: 'no quotes to price the order',
    10021: 'the price changed before the order could be filled',
    10027: "trading is switched off in MetaTrader 5 - press the 'Algo Trading' button in the terminal",
    10030: 'the broker does not accept this filling mode',
    10031: 'the terminal is not connected to the broker',
}


def reason(exc):
    while getattr(exc, 'exceptions', ()):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def broker_reason(result):
    """One line that names what the broker refused with and what it means."""
    result = result if isinstance(result, dict) else {}
    comment = str(result.get('comment') or 'rejected')
    code = result.get('retcode')
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    hint = RETCODE_HINTS.get(code)
    return 'broker: %s%s (retcode %s)' % (comment, (' - ' + hint) if hint else '', code)


def find_hit(desk, symbol, frame, pattern, side):
    with desk.lock:
        matrix = copy.deepcopy(desk.data.get('signals') or [])
    for row in matrix:
        if row.get('symbol') == symbol and row.get('frame') == frame:
            for hit in row.get('hits') or []:
                if hit.get('pattern') == pattern and hit.get('side') == side:
                    return copy.deepcopy(hit)
    return None


def terminal():
    """The terminal64.exe the scanner attaches to (the same lookup the Connection panel uses)."""
    import link_status
    return link_status.terminal_path()


def mt5_link():
    """The MetaTrader 5 link used for orders: local bindings on Windows, ARIA MCP on macOS."""
    if sys.platform != 'win32' or os.environ.get('AYTRADES_MT5_EXEC', '').strip().lower() == 'mcp':
        import mcp_mt5
        return mcp_mt5.link()
    import MetaTrader5
    # Attach to the very terminal the scan reads (AYTRADES_MT5_TERMINAL, MT5_PATH or the
    # default install folder). Without the path a terminal installed anywhere else scans
    # fine but the ticket, Enter now and View chart time out against it.
    path = terminal()
    ready = MetaTrader5.initialize(path, timeout=LINK_TIMEOUT) if path else MetaTrader5.initialize(timeout=LINK_TIMEOUT)
    if not ready:
        raise RuntimeError('MetaTrader5 initialize failed: %s' % (MetaTrader5.last_error(),))
    return MetaTrader5


def symbol_spec(mt5, symbol):
    info = mt5.symbol_info(symbol)
    if info is None:
        raise RuntimeError('Symbol %s is not in the terminal' % symbol)
    if not getattr(info, 'select', True) and not mt5.symbol_select(symbol, True):
        raise RuntimeError('Cannot subscribe to %s: %s' % (symbol, mt5.last_error()))
    keys = ('digits', 'point', 'trade_tick_size', 'trade_tick_value', 'volume_min',
            'volume_max', 'volume_step', 'trade_stops_level', 'spread')
    return {key: getattr(info, key, None) for key in keys}


def order_ticket(desk, symbol, frame, pattern, side, lots, send=False):
    """Build the ticket for one signal; with send=True push it to MT5 once the gate passes."""
    try:
        hit = find_hit(desk, symbol, frame, pattern, side)
        if hit is None:
            return {'ok': False, 'reasons': ['That signal is no longer in the latest scan - press Scan now and try again.']}
        with desk.lock:
            trade = trading.cleaned(desk.settings.get('trade'))
            ledger = copy.deepcopy(desk.ledger)
        if send and not trade.get('live', True):
            return {'ok': False, 'reasons': ['Live execution is switched off in the trade settings (preview only).']}
        mt5 = mt5_link()
        account = mt5.account_info()
        if account is None:
            return {'ok': False, 'reasons': ['MT5 account_info failed: %s' % (mt5.last_error(),)]}
        equity = float(account.equity)
        spec = symbol_spec(mt5, symbol)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return {'ok': False, 'reasons': ['No tick available for %s' % symbol]}
        price = float(tick.ask if hit.get('side') == 'bullish' else tick.bid)
        # trading.build checks the broker's minimum stop distance against the live quote
        spec = dict(spec, bid=float(getattr(tick, 'bid', 0) or 0), ask=float(getattr(tick, 'ask', 0) or 0))
        hit['symbol'] = symbol
        ticket = trading.build(trade, hit, price, spec, equity, lots)
        ticket['frame'] = frame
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
                         sl=ticket['sl'], tp=ticket['tp'], frame=frame, pattern=pattern,
                         risk=ticket['risk'], rr=ticket['rr'], verified=bool(result.get('sl_tp_verified')))
            desk.record_trade(entry)
            ticket['trade'] = entry
        else:
            ticket['ok'] = False
            ticket['reasons'] = list(ticket['reasons']) + [broker_reason(result)]
        return ticket
    except Exception as exc:
        return {'ok': False, 'reasons': [reason(exc)]}
