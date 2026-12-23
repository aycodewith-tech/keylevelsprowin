"""macOS MetaTrader 5 link: the MetaTrader5 module surface over the ARIA MCP server.

The official MetaTrader5 python package runs on Windows only.  On macOS this module
gives the rest of the app - tickets.py, manual.py, chartimg.py, execution.py - the very
same calls they make on the Windows module (account_info, symbol_info,
symbol_info_tick, positions_get, order_check, order_send, copy_rates_from_pos and the
trading constants), implemented with the ARIA `metatrader` stdio MCP server that the
scanner already uses.

No trade maths lives here.  trading.build / execution.gate / execution.send run exactly
as they do on Windows; they simply talk to this object instead of the MetaTrader5
package.

Session
-------
The desktop app opens one MCP session for the scanner (app.connect_mcp).  attach() lets
this module borrow that live session, so on macOS there is still only ONE MCP server
process.  Without an attached session (any other caller, tests) a private stdio session
is started on demand in its own event-loop thread.

Orders
------
The server's place_market_order tool takes symbol / volume / type only, so the stop loss
and take profit are attached with modify_position straight after the fill and the
position is then re-read with get_all_positions to prove they landed.

Broker symbol specs
-------------------
The MCP server does not expose symbol_info, so the contract size is learned from the
account's own closed deals (profit / (price move x volume)) and the price digits are
taken from the live quote.  Anything pinned in ~/.aytrades-keylevels/mcp_symbols.json
(AYTRADES_MT5_SPECS overrides the path) always wins over the learned values.
"""
import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import threading
import time
from types import SimpleNamespace

from runtime_info import state_path

# --- MetaTrader5 module constants (same values as the official package) ---------------
TRADE_ACTION_DEAL = 1
TRADE_ACTION_SLTP = 6
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_ERROR = 10011           # MT5 "error processing request" (10004 is REQUOTE)
TRADE_RETCODE_REQUOTE = 10004
TRADE_RETCODE_TIMEOUT = 10012
TRADE_RETCODE_INVALID = 10013
TRADE_RETCODE_INVALID_VOLUME = 10014
TRADE_RETCODE_INVALID_PRICE = 10015
TRADE_RETCODE_INVALID_STOPS = 10016
TRADE_RETCODE_MARKET_CLOSED = 10018
TRADE_RETCODE_NO_MONEY = 10019
TRADE_RETCODE_PRICE_OFF = 10020
TRADE_RETCODE_PRICE_CHANGED = 10021
TRADE_RETCODE_CLIENT_DISABLES_AT = 10027
TRADE_RETCODE_INVALID_FILL = 10030
TRADE_RETCODE_CONNECTION = 10031
TRADE_RETCODE_PLACED = 10008

# A refusal with one of these retcodes means the quote moved and nothing was executed:
# the order can be sent again as-is.
RETRY_RETCODES = frozenset({TRADE_RETCODE_REQUOTE, TRADE_RETCODE_PRICE_OFF, TRADE_RETCODE_PRICE_CHANGED})
# The MCP server drops the broker retcode from its answer, so a refusal that carries no
# ticket also gets a couple of retries - but only after proving no position was opened.
ORDER_ATTEMPTS = 3
ORDER_RETRY_DELAY = 0.35

# The MCP server speaks timeframe names; the app asks for TIMEFRAME_<frame>.
TIMEFRAME_M1 = 'M1'
TIMEFRAME_M2 = 'M2'
TIMEFRAME_M3 = 'M3'
TIMEFRAME_M4 = 'M4'
TIMEFRAME_M5 = 'M5'
TIMEFRAME_M6 = 'M6'
TIMEFRAME_M10 = 'M10'
TIMEFRAME_M12 = 'M12'
TIMEFRAME_M15 = 'M15'
TIMEFRAME_M20 = 'M20'
TIMEFRAME_M30 = 'M30'
TIMEFRAME_H1 = 'H1'
TIMEFRAME_H2 = 'H2'
TIMEFRAME_H3 = 'H3'
TIMEFRAME_H4 = 'H4'
TIMEFRAME_H6 = 'H6'
TIMEFRAME_H8 = 'H8'
TIMEFRAME_H12 = 'H12'
TIMEFRAME_D1 = 'D1'
TIMEFRAME_W1 = 'W1'
TIMEFRAME_MN1 = 'MN1'

TOOLS = frozenset({
    'get_account_info', 'get_symbol_price', 'get_all_positions', 'get_all_pending_orders',
    'get_deals', 'get_candles_latest', 'get_symbols',
    # the write tools used to enter, protect and (only if protection is refused) flatten a trade
    'place_market_order', 'modify_position', 'close_position',
})

DEFAULT_CONTRACT = 1.0
DEFAULT_SPEC = {'volume_min': 0.01, 'volume_step': 0.01, 'volume_max': 100.0}
LEARN_DEALS_DAYS = 90
LEARN_TTL = 900.0

_LAST_ERROR = (0, '')
_SPEC_CACHE = None
_SPEC_LOADED_AT = 0.0
_LEARNED = None
_LEARNED_AT = 0.0
_PINS = {}


class ToolError(RuntimeError):
    """The MCP server answered, but the tool itself reported an error."""


def reason(exc):
    while getattr(exc, 'exceptions', ()):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


# ------------------------------------------------------------------ MCP transport ----
class Bridge:
    """One MCP stdio session driven from a private event-loop thread."""

    def __init__(self, timeout=60.0):
        self.timeout = timeout
        self._attached = None
        self._start_lock = threading.Lock()
        self._thread = None
        self._loop = None
        self._session = None
        self._stop_event = None
        self._ready = threading.Event()
        self._error = None

    # -- borrow the scanner's live session ------------------------------------------
    def attach(self, session, loop):
        self._attached = (session, loop)

    def detach(self, session=None):
        current = self._attached
        if current is not None and (session is None or current[0] is session):
            self._attached = None

    # -- private session -------------------------------------------------------------
    def _live(self):
        return (self._thread is not None and self._thread.is_alive()
                and self._session is not None and self._ready.is_set() and self._error is None)

    def _ensure(self):
        with self._start_lock:
            if self._live():
                return
            self._ready.clear()
            self._error = None
            self._session = None
            self._stop_event = None
            thread = threading.Thread(target=self._thread_main, name='mcp-mt5', daemon=True)
            self._thread = thread
            thread.start()
        if not self._ready.wait(90):
            raise RuntimeError('The MetaTrader MCP server did not start within 90 seconds.')
        if self._error is not None:
            raise RuntimeError('MetaTrader MCP server unavailable: %s' % reason(self._error))

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:                       # noqa: BLE001 - reported to the caller
            self._error = self._error or exc
            self._ready.set()
        finally:
            try:
                loop.close()
            except Exception:                              # noqa: BLE001
                pass

    async def _serve(self):
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client
        try:
            import link_status
            entry, why = link_status.mcp_entry()
            if entry is None:
                raise RuntimeError(why)
            server = StdioServerParameters(
                command=os.path.expanduser(os.path.expandvars(str(entry['command']))),
                args=[str(a) for a in (entry.get('args') or [])],
                env=entry.get('env') or None)
            stop = asyncio.Event()
            self._stop_event = stop
            with open(os.devnull, 'w') as log:
                async with stdio_client(server, errlog=log) as (read, write):
                    async with client_session(read, write, 60) as session:
                        await asyncio.wait_for(session.initialize(), 40)
                        self._session = session
                        self._ready.set()
                        try:
                            await stop.wait()
                        finally:
                            self._session = None
        except BaseException as exc:                       # noqa: BLE001
            self._error = exc
            self._ready.set()

    def close(self):
        event, loop = self._stop_event, self._loop
        if event is not None and loop is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except Exception:                              # noqa: BLE001
                pass
        self._attached = None

    # -- the one entry point ---------------------------------------------------------
    def call(self, tool, timeout=None, **args):
        if tool not in TOOLS:
            raise ValueError('MCP tool %s is not allowed by the AYTRADES link' % tool)
        timeout = self.timeout if timeout is None else timeout
        attached = self._attached
        if attached is not None:
            session, loop = attached
            try:
                return asyncio.run_coroutine_threadsafe(_invoke(session, tool, args), loop).result(timeout)
            except ToolError:
                raise
            except Exception as exc:                       # transport died - drop the borrow
                self.detach(session)
                raise RuntimeError('MCP session lost while calling %s: %s' % (tool, reason(exc))) from exc
        self._ensure()
        try:
            return asyncio.run_coroutine_threadsafe(
                _invoke(self._session, tool, args), self._loop).result(timeout)
        except ToolError:
            raise
        except Exception as exc:                           # noqa: BLE001
            self.close()
            raise RuntimeError('MCP call %s failed: %s' % (tool, reason(exc))) from exc


def client_session(read, write, seconds=60):
    """A ClientSession that works with both mcp 1.x (timedelta) and 2.x (number) timeouts."""
    import inspect
    from datetime import timedelta
    from mcp import ClientSession
    try:
        annotation = inspect.signature(ClientSession.__init__).parameters['read_timeout_seconds'].annotation
    except (KeyError, ValueError, TypeError):
        annotation = None
    value = timedelta(seconds=seconds) if 'timedelta' in str(annotation) else seconds
    try:
        return ClientSession(read, write, read_timeout_seconds=value)
    except TypeError:
        return ClientSession(read, write, read_timeout_seconds=seconds)


async def _invoke(session, tool, args):
    result = await session.call_tool(tool, args)
    return unwrap(result, tool)


def unwrap(result, tool):
    """Pull the payload out of an MCP CallToolResult (same rules as app.call)."""
    content = [getattr(b, 'text', '') for b in getattr(result, 'content', []) or []
               if getattr(b, 'type', None) == 'text']
    if getattr(result, 'is_error', getattr(result, 'isError', False)):
        raise ToolError(' '.join(content).strip()[:300] or ('MCP tool %s returned an error' % tool))
    data = getattr(result, 'structured_content', getattr(result, 'structuredContent', None))
    if data is not None:
        if isinstance(data, dict) and set(data) == {'result'}:
            data = data['result']
        return data if data is not None else '\n'.join(content)
    text = '\n'.join(content)
    if tool in ('get_account_info', 'get_symbol_price'):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


BRIDGE = None


def bridge():
    global BRIDGE
    if BRIDGE is None:
        BRIDGE = Bridge()
    return BRIDGE


def attach(session, loop):
    """Give this module the scanner's live MCP session (app.connect_mcp)."""
    bridge().attach(session, loop)


def detach(session=None):
    if BRIDGE is not None:
        BRIDGE.detach(session)


def close():
    if BRIDGE is not None:
        BRIDGE.close()


def link():
    """The MetaTrader5-module lookalike handed to tickets.py / manual.py / chartimg.py."""
    return sys.modules[__name__]


def _call(tool, **args):
    global _LAST_ERROR
    try:
        out = bridge().call(tool, **args)
        _LAST_ERROR = (0, '')
        return out
    except ToolError as exc:
        _LAST_ERROR = (-1, str(exc))
        raise
    except Exception as exc:                               # noqa: BLE001
        _LAST_ERROR = (-1, reason(exc))
        raise RuntimeError(reason(exc)) from exc


def last_error():
    return _LAST_ERROR


# ------------------------------------------------------------------ value helpers ----
def _num(value, default=0.0):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and abs(out) != float('inf') else default


def _epoch(value):
    text = str(value if value is not None else '').strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _csv_rows(text):
    if not isinstance(text, str):
        return []
    text = text.strip('\r\n')
    if not text:
        return []
    try:
        reader = csv.DictReader(io.StringIO(text))
        return [{(k or '').strip(): (v if v is not None else '') for k, v in row.items()}
                for row in reader]
    except csv.Error:
        return []


def _rows(payload):
    """MCP answers are CSV text or an already-parsed list of dicts."""
    if isinstance(payload, str):
        return _csv_rows(payload)
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    return []


def _decimals(value):
    text = ('%.8f' % abs(float(value))).rstrip('0')
    return len(text.split('.')[1]) if '.' in text else 0


def _side_code(value):
    text = str(value if value is not None else '').strip().lower()
    if text in ('0', 'buy', 'buy limit', 'buy stop'):
        return ORDER_TYPE_BUY
    if text in ('1', 'sell', 'sell limit', 'sell stop'):
        return ORDER_TYPE_SELL
    try:
        return int(float(text))
    except ValueError:
        return ORDER_TYPE_BUY


# ------------------------------------------------------------------ symbol specs -----
def spec_file():
    override = os.environ.get('AYTRADES_MT5_SPECS')
    if override:
        return Path(override).expanduser()
    return Path(state_path()).parent / 'mcp_symbols.json'


def _load_specs(force=False):
    global _SPEC_CACHE, _SPEC_LOADED_AT
    now = time.time()
    if _SPEC_CACHE is not None and not force and now - _SPEC_LOADED_AT < 30:
        return _SPEC_CACHE
    try:
        data = json.loads(spec_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    _SPEC_CACHE = data if isinstance(data, dict) else {}
    _SPEC_LOADED_AT = now
    return _SPEC_CACHE


def _save_specs():
    if _SPEC_CACHE is None:
        return
    try:
        path = spec_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_SPEC_CACHE, indent=1, sort_keys=True), encoding='utf-8')
    except OSError:
        pass


def reset_cache():
    """Forget learned specs and the cached deal scan (used by tests)."""
    global _SPEC_CACHE, _SPEC_LOADED_AT, _LEARNED, _LEARNED_AT, _LAST_ERROR
    _SPEC_CACHE, _SPEC_LOADED_AT, _LEARNED, _LEARNED_AT = None, 0.0, None, 0.0
    _LAST_ERROR = (0, '')


def _learn_contracts(max_age=LEARN_TTL):
    """Contract size per symbol from the account's own closed deals."""
    global _LEARNED, _LEARNED_AT
    now = time.time()
    if _LEARNED is not None and now - _LEARNED_AT < max_age:
        return _LEARNED
    _LEARNED_AT = now
    try:
        end = datetime.now(timezone.utc).date()
        raw = _call('get_deals', from_date=str(end - timedelta(days=LEARN_DEALS_DAYS)),
                    to_date=str(end), symbol=None)
    except Exception:                                      # noqa: BLE001 - read-only hint
        _LEARNED = {}
        return _LEARNED
    pairs = {}
    for row in _rows(raw)[:5000]:
        pid = str(row.get('position_id') or '').strip()
        if not pid:
            continue
        try:
            entry = int(float(row.get('entry') or 0))
        except ValueError:
            continue
        pairs.setdefault(pid, {})[entry] = row
    samples = {}
    for pair in pairs.values():
        if 0 not in pair or 1 not in pair:
            continue
        opened, closed = pair[0], pair[1]
        symbol = str(opened.get('symbol') or '').strip()
        volume = _num(closed.get('volume'))
        if not symbol or symbol != str(closed.get('symbol') or '').strip() or volume <= 0:
            continue
        entry_price, exit_price = _num(opened.get('price')), _num(closed.get('price'))
        move = (exit_price - entry_price) if _side_code(opened.get('type')) == ORDER_TYPE_BUY \
            else (entry_price - exit_price)
        profit = _num(closed.get('profit'))
        if abs(move) * volume <= 0 or abs(profit) < 0.01:
            continue
        implied = profit / (move * volume)
        if implied > 0:
            samples.setdefault(symbol, []).append(implied)
    _LEARNED = {name: round(statistics.median(values), 6) for name, values in samples.items() if values}
    return _LEARNED


def _quote(symbol):
    raw = _call('get_symbol_price', symbol_name=symbol)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise RuntimeError('Unreadable quote for %s' % symbol) from exc
    if not isinstance(raw, dict):
        raise RuntimeError('No quote available for %s' % symbol)
    bid, ask = _num(raw.get('bid')), _num(raw.get('ask'))
    if bid <= 0 and ask <= 0:
        raise RuntimeError('No quote available for %s' % symbol)
    return {'bid': bid, 'ask': ask, 'last': _num(raw.get('last')), 'volume': _num(raw.get('volume'))}


def _stored(symbol):
    cache = _load_specs()
    entry = cache.get(symbol)
    return entry if isinstance(entry, dict) else {}


def _digits(symbol, quote=None):
    """Price digits: pinned > previously observed > read off the live quote."""
    stored = _stored(symbol)
    observed = int(_num(stored.get('digits'), 0))
    if observed >= 2 and observed <= 8 and quote is None:
        return observed
    quote = quote or _quote(symbol)
    seen = max(_decimals(quote['bid']), _decimals(quote['ask']), 2)
    if seen > observed:
        cache = _load_specs()
        entry = dict(cache.get(symbol) or {})
        entry['digits'] = seen
        entry.setdefault('source', 'learned')
        cache[symbol] = entry
        _save_specs()
        return seen
    return observed or seen


def _spec(symbol):
    stored = _stored(symbol)
    pinned = str(stored.get('source') or '').lower() == 'manual'
    learned = {} if pinned else _learn_contracts()
    contract = _num(stored.get('contract')) or 0.0
    fresh = _num(learned.get(symbol)) or 0.0
    if fresh > 0 and (not pinned) and abs(fresh - contract) > 1e-9:
        cache = _load_specs()
        entry = dict(cache.get(symbol) or {})
        entry['contract'] = fresh
        entry['source'] = 'learned'
        cache[symbol] = entry
        _save_specs()
        contract = fresh
    if contract <= 0:
        contract = DEFAULT_CONTRACT
    digits = _digits(symbol)
    point = round(10.0 ** -digits, 12)
    limit = dict(DEFAULT_SPEC)
    for key in DEFAULT_SPEC:
        if _num(stored.get(key)) > 0:
            limit[key] = _num(stored.get(key))
    return SimpleNamespace(
        name=symbol, select=True, digits=digits, point=point,
        trade_tick_size=point, trade_tick_value=point * contract,
        trade_contract_size=contract,
        volume_min=limit['volume_min'], volume_max=limit['volume_max'],
        volume_step=limit['volume_step'], spread=0,
        # the server exposes no symbol_info: the minimum stop distance is learned from
        # the broker's own refusal (see _remember_stops_level) and is 0 until then
        trade_stops_level=_num(stored.get('stops_level_points'), 0.0),
        currency_profit='', currency_margin='')


# ------------------------------------------------------------------ read tools ------
def account_info():
    raw = _call('get_account_info')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise RuntimeError('Unreadable account info from the MCP server') from exc
    if not isinstance(raw, dict) or 'equity' not in raw or 'balance' not in raw:
        raise RuntimeError('The MCP server returned no usable account info')
    return SimpleNamespace(
        login=raw.get('login'), name=raw.get('name'), server=raw.get('server'),
        balance=_num(raw.get('balance')), equity=_num(raw.get('equity')),
        profit=_num(raw.get('profit')), margin=_num(raw.get('margin')),
        margin_free=_num(raw.get('free_margin')), free_margin=_num(raw.get('free_margin')),
        margin_level=_num(raw.get('margin_level')), leverage=raw.get('leverage'),
        currency=str(raw.get('currency') or ''), trade_mode=None, trade_allowed=True,
        account_type=raw.get('account_type'))


def symbol_info(symbol):
    try:
        return _spec(str(symbol))
    except Exception:                                      # noqa: BLE001
        return None


def symbol_select(symbol, enable=True):
    return bool(symbol)


def symbol_info_tick(symbol):
    quote = _quote(str(symbol))
    _digits(str(symbol), quote)                            # keep the digits cache warm
    return SimpleNamespace(bid=quote['bid'], ask=quote['ask'], last=quote['last'],
                           volume=quote['volume'], time=int(time.time()))


def positions_get(symbol=None):
    rows = _rows(_call('get_all_positions'))
    out = []
    for row in rows:
        name = str(row.get('symbol') or '').strip()
        if symbol and name != str(symbol):
            continue
        out.append(SimpleNamespace(
            ticket=int(_num(row.get('id'))), symbol=name, type=_side_code(row.get('type')),
            volume=_num(row.get('volume')), price_open=_num(row.get('open')),
            sl=_num(row.get('stop_loss')), tp=_num(row.get('take_profit')),
            profit=_num(row.get('profit'))))
    return tuple(out)


def copy_rates_from_pos(symbol, timeframe, start=0, count=100):
    frame = timeframe if isinstance(timeframe, str) else str(timeframe)
    raw = _call('get_candles_latest', symbol_name=str(symbol), timeframe=frame, count=int(count))
    bars = []
    for row in _rows(raw):
        moment = _epoch(row.get('time'))
        if moment is None:
            continue
        bars.append({'time': moment, 'open': _num(row.get('open')), 'high': _num(row.get('high')),
                     'low': _num(row.get('low')), 'close': _num(row.get('close')),
                     'tick_volume': int(_num(row.get('tick_volume'))),
                     'spread': int(_num(row.get('spread'))),
                     'real_volume': int(_num(row.get('real_volume')))})
    bars.sort(key=lambda bar: bar['time'])
    return bars[int(start or 0):int(start or 0) + int(count)]


# ------------------------------------------------------------------ orders ----------
def _volume_problem(info, volume):
    if volume <= 0:
        return 'volume must be greater than zero'
    step = _num(info.volume_step)
    if step > 0 and abs(round(volume / step) * step - volume) > 1e-6:
        return 'volume %.3f is not a multiple of the %.3f step' % (volume, step)
    if volume < _num(info.volume_min) - 1e-12:
        return 'volume %.3f is below the %.3f minimum' % (volume, _num(info.volume_min))
    if volume > _num(info.volume_max) + 1e-12:
        return 'volume %.3f is above the %.3f maximum' % (volume, _num(info.volume_max))
    return ''


def order_check(request):
    """MCP has no order_check tool: run the same sanity checks the request needs."""
    req = request if isinstance(request, dict) else {}
    action = req.get('action')
    symbol = str(req.get('symbol') or '')
    volume = _num(req.get('volume'))
    price = _num(req.get('price'))
    sl, tp = _num(req.get('sl')), _num(req.get('tp'))
    if action == TRADE_ACTION_SLTP:
        if not int(_num(req.get('position'))):
            return SimpleNamespace(retcode=TRADE_RETCODE_INVALID, comment='No position ticket to modify')
        return SimpleNamespace(retcode=0, comment='')
    if action != TRADE_ACTION_DEAL:
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID, comment='Unsupported trade action')
    if not symbol:
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID, comment='No symbol in the request')
    info = _spec(symbol)
    problem = _volume_problem(info, volume)
    if problem:
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID_VOLUME, comment=problem)
    if price <= 0:
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID_PRICE, comment='Invalid price')
    buy = int(_num(req.get('type'))) == ORDER_TYPE_BUY
    if sl and ((buy and sl >= price) or (not buy and sl <= price)):
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID_STOPS, comment='Stop loss is on the wrong side of the price')
    if tp and ((buy and tp <= price) or (not buy and tp >= price)):
        return SimpleNamespace(retcode=TRADE_RETCODE_INVALID_STOPS, comment='Take profit is on the wrong side of the price')
    return SimpleNamespace(retcode=0, comment='')


def _ticket_from(message):
    import re
    match = re.search(r'position\s*id\s*[:=]?\s*(\d+)', message or '', re.I)
    return int(match.group(1)) if match else 0


def _price_from(message):
    import re
    match = re.search(r'\bat\s+([0-9]*\.?[0-9]+)', message or '', re.I)
    return _num(match.group(1)) if match else 0.0


def _result(retcode, comment='', order=0, deal=0, price=0.0, volume=0.0):
    return SimpleNamespace(retcode=retcode, comment=comment, order=order, deal=deal,
                           price=price, volume=volume, bid=0.0, ask=0.0, request_id=0)


def _payload(out):
    if isinstance(out, str):
        try:
            out = json.loads(out)
        except ValueError:
            return {'error': False, 'message': out}
    return out if isinstance(out, dict) else {'error': False, 'message': str(out)}


def _refusal_of(answer, message=''):
    """(retcode, broker comment) out of an MCP answer: the data block first, then the text.

    The server hands back the raw MT5 OrderSendResult - a dict, or the tuple
    (retcode, deal, order, volume, price, bid, ask, comment, ...) - even though its own
    message line always says "success".
    """
    data = answer.get('data') if isinstance(answer, dict) else None
    code, comment = 0, ''
    if isinstance(data, dict):
        code = data.get('retcode') or 0
        comment = str(data.get('comment') or '')
    elif isinstance(data, (list, tuple)) and data and isinstance(data[0], (int, float)):
        code = data[0]
        comment = str(data[7] or '') if len(data) > 7 else ''
    if not code:
        match = re.search(r'retcode\D{0,4}(\d{2,6})', message or '', re.I)
        code = match.group(1) if match else 0
    try:
        code = int(code or 0)
    except (TypeError, ValueError):
        code = 0
    return code, comment if isinstance(comment, str) else str(comment)


def _retcode_of(answer, message=''):
    """Just the MT5 retcode buried in an MCP answer (0 when there is none)."""
    return _refusal_of(answer, message)[0]


def _open_tickets(symbol):
    """Tickets of the positions open on this symbol right now (never raises)."""
    try:
        return {p.ticket for p in positions_get() if getattr(p, 'symbol', '') == symbol}
    except Exception:                                      # noqa: BLE001
        return set()


def _attach_stops(ticket, sl, tp):
    """Attach SL/TP to a filled position and read the broker's real answer.

    modify_position always answers "Modify position N success ..." in its message; the
    OrderSendResult the broker actually returned is in the data block, so a refusal such
    as 10016 Invalid stops has to be read from there - exactly like place_market_order.
    """
    values = {}
    if _num(sl) > 0:
        values['stop_loss'] = float(_num(sl))
    if _num(tp) > 0:
        values['take_profit'] = float(_num(tp))
    if not values:
        return {'ok': False, 'retcode': TRADE_RETCODE_INVALID_STOPS,
                'comment': 'no stop loss or take profit in the request'}
    try:
        answer = _payload(_call('modify_position', id=int(ticket), **values))
    except Exception as exc:                               # noqa: BLE001 - reported to the caller
        return {'ok': False, 'retcode': TRADE_RETCODE_ERROR, 'comment': reason(exc)}
    message = str(answer.get('message') or '')
    retcode, broker = _refusal_of(answer, message)
    if answer.get('error'):
        return {'ok': False, 'retcode': retcode or TRADE_RETCODE_ERROR,
                'comment': broker or message or 'the MCP server refused the SL/TP change'}
    if retcode and retcode not in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
        return {'ok': False, 'retcode': retcode, 'comment': broker or message}
    return {'ok': True, 'retcode': retcode or TRADE_RETCODE_DONE, 'comment': broker}


def _remember_stops_level(symbol, sl, tp, side):
    """Learn the broker's minimum stop distance from the refusal it just gave.

    The server exposes no symbol_info, so SYMBOL_TRADE_STOPS_LEVEL cannot be read.  A
    refused level was, by definition, closer than the broker allows, so requiring at
    least that distance for this symbol can never reject a level the broker accepts.
    """
    try:
        quote = _quote(symbol)
        reference = quote['ask'] if str(side).upper() == 'SELL' else quote['bid']
        point = round(10.0 ** -_digits(symbol, quote), 12)
        gaps = [abs(reference - float(level)) for level in (sl, tp) if _num(level) > 0]
        if reference <= 0 or point <= 0 or not gaps:
            return
        points = int(math.ceil(min(gaps) / point - 1e-9))
        cache = _load_specs()
        entry = dict(cache.get(symbol) or {})
        if points > _num(entry.get('stops_level_points'), 0):
            entry['stops_level_points'] = points
            cache[symbol] = entry
            _save_specs()
    except Exception:                                      # noqa: BLE001 - a hint, never fatal
        pass


def close_position(ticket):
    """Close a position by ticket (used only when the broker refused its SL/TP)."""
    answer = _payload(_call('close_position', id=int(ticket)))
    message = str(answer.get('message') or '')
    retcode, broker = _refusal_of(answer, message)
    if answer.get('error'):
        raise RuntimeError(message or 'the MCP server refused to close the position')
    if retcode and retcode not in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
        raise RuntimeError('the broker refused to close it (retcode %d%s)'
                           % (retcode, ', ' + broker if broker else ''))
    return True


def _send_deal(req):
    symbol = str(req.get('symbol') or '')
    volume = float(_num(req.get('volume')))
    side = 'BUY' if int(_num(req.get('type'))) == ORDER_TYPE_BUY else 'SELL'
    sl, tp = _num(req.get('sl')), _num(req.get('tp'))
    before = _open_tickets(symbol)
    message, ticket, price, retcode, broker = '', 0, 0.0, 0, ''
    for attempt in range(ORDER_ATTEMPTS):
        if attempt:
            time.sleep(ORDER_RETRY_DELAY * attempt)
        answer = _payload(_call('place_market_order', symbol=symbol, volume=volume, type=side))
        message = str(answer.get('message') or '')
        retcode, broker = _refusal_of(answer, message)
        if answer.get('error'):
            if retcode in RETRY_RETCODES and attempt + 1 < ORDER_ATTEMPTS:
                continue
            return _result(TRADE_RETCODE_ERROR, message or 'the MCP server refused the order', volume=volume)
        ticket = _ticket_from(message)
        price = _price_from(message)
        if ticket:
            break
        # No ticket in the answer: normally nothing was sent, but look for a position
        # that appeared anyway before deciding whether a retry is safe.
        opened = sorted(_open_tickets(symbol) - before)
        if opened:
            ticket = opened[0]
            break
        if (not retcode or retcode in RETRY_RETCODES) and attempt + 1 < ORDER_ATTEMPTS:
            continue
        refused = ('the broker refused it (retcode %d%s); ' % (retcode, ', ' + broker if broker else '')
                   if retcode else '')
        return _result(TRADE_RETCODE_ERROR,
                       '%sthe MCP server returned no position ticket%s: %s'
                       % (refused, (' after %d attempts' % (attempt + 1)) if attempt else '',
                          message or 'no message'),
                       price=price, volume=volume)
    if sl or tp:
        attached = _attach_stops(ticket, sl, tp)
        if not attached['ok']:
            # The deal itself is done, so the result stays DONE: execution.send re-reads
            # the position, sees the missing stop and either attaches it or flattens it.
            if attached['retcode'] == TRADE_RETCODE_INVALID_STOPS:
                _remember_stops_level(symbol, sl, tp, side)
            message = ('%s; attaching SL/TP was refused (retcode %d%s)'
                       % (message, attached['retcode'],
                          ', ' + attached['comment'] if attached['comment'] else ''))
    position = None
    for attempt in range(6):
        try:
            position = next((p for p in positions_get() if p.ticket == ticket), None)
        except Exception:                                  # noqa: BLE001
            position = None
        if position is not None:
            break
        time.sleep(0.25)
    if position is None:
        return _result(TRADE_RETCODE_PLACED,
                       'the broker accepted %s (ticket %s) but the position is not listed yet' % (side, ticket),
                       order=ticket, price=price, volume=volume)
    return _result(TRADE_RETCODE_DONE, message, order=ticket, price=position.price_open or price,
                   volume=position.volume or volume)


def _send_sltp(req):
    ticket = int(_num(req.get('position') or req.get('ticket')))
    attached = _attach_stops(ticket, _num(req.get('sl')), _num(req.get('tp')))
    if not attached['ok']:
        return _result(attached['retcode'], attached['comment'] or 'the SL/TP change was refused', order=ticket)
    return _result(TRADE_RETCODE_DONE, attached['comment'], order=ticket)


def order_send(request):
    req = request if isinstance(request, dict) else {}
    action = req.get('action')
    if action == TRADE_ACTION_DEAL:
        return _send_deal(req)
    if action == TRADE_ACTION_SLTP:
        return _send_sltp(req)
    return _result(TRADE_RETCODE_INVALID, 'Unsupported trade action %s' % (action,))
