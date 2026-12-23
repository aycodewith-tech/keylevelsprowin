"""Candles and the live quote for the dashboard's Chart section.

The Chart section draws its own canvas chart, so it needs the bars as numbers rather
than a finished PNG. This module hands them over from the very same MetaTrader 5 link
the scanner and the View chart popup already use (local MetaTrader5 bindings on
Windows, the ARIA MCP link on macOS) through chartimg.fetch().

Read-only: nothing here can place or change an order, and no signal is computed.
"""
import threading
import time

import chartimg

COUNT = 240
MIN_COUNT = 40
MAX_COUNT = 1000

# The same bar lengths the scanner uses (app.FRAMES) - kept here so the Chart section
# can compute the candle-close countdown without importing the app.
FRAME_SECONDS = {'D1': 86400, 'H8': 28800, 'H4': 14400, 'H1': 3600,
                 'M15': 900, 'M5': 300, 'M1': 60}

_LOCK = threading.Lock()


def _clamp_count(count):
    try:
        n = int(count or COUNT)
    except (TypeError, ValueError):
        n = COUNT
    return max(MIN_COUNT, min(MAX_COUNT, n))


def _quote(link, symbol):
    """Best-effort live bid/ask; a missing tick never fails the whole chart."""
    try:
        tick = link.symbol_info_tick(symbol)
    except Exception:
        tick = None
    if tick is None:
        return {'bid': 0.0, 'ask': 0.0, 'time': 0}
    return {'bid': float(getattr(tick, 'bid', 0.0) or 0.0),
            'ask': float(getattr(tick, 'ask', 0.0) or 0.0),
            'time': int(getattr(tick, 'time', 0) or 0)}


def series(symbol, frame, count=COUNT):
    """Return {'ok', 'symbol', 'frame', 'digits', 'bars', 'price', 'now', ...}.

    bars is a list of [time, open, high, low, close] oldest first, ready for JSON.
    """
    symbol = str(symbol or '').strip()
    frame = str(frame or '').upper()
    try:
        if not symbol:
            raise ValueError('symbol is required')
        if frame not in chartimg.FRAME_NAMES:
            raise ValueError('Unknown timeframe %s' % frame)
        n = _clamp_count(count)
        with _LOCK:
            link = chartimg.link()
            try:
                rows, info = chartimg.fetch(link, symbol, frame, n)
            except Exception:
                time.sleep(0.3)                 # the scanner may be mid-reconnect
                rows, info = chartimg.fetch(link, symbol, frame, n)
            quote = _quote(link, symbol)
        bars = [[int(r['time']), float(r['open']), float(r['high']), float(r['low']), float(r['close'])]
                for r in rows]
        bars = [b for b in bars if b[2] >= b[3] and b[1] > 0]
        if not bars:
            raise ValueError('No candles for %s %s' % (symbol, frame))
        digits = int(getattr(info, 'digits', 2) or 2)
        seconds = FRAME_SECONDS[frame]
        bars.sort(key=lambda b: b[0])
        return {'ok': True, 'symbol': symbol, 'frame': frame, 'digits': digits, 'bars': bars,
                'price': quote, 'now': int(time.time()), 'frame_seconds': seconds,
                'closes_at': bars[-1][0] + seconds, 'count': len(bars),
                'note': '%s · %s · %d candles from MetaTrader 5' % (symbol, chartimg.FRAME_NAMES[frame], len(bars))}
    except Exception as exc:
        return {'ok': False, 'error': chartimg.reason(exc), 'symbol': symbol, 'frame': frame}
