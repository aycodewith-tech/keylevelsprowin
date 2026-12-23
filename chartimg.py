"""Live MT5 chart renderer for the dashboard's View chart popup.

The MetaTrader 5 Python API exposes no screenshot call, so the chart is drawn here from
the terminal's own candles (copy_rates_from_pos) - the same bars the scanner reads.
Read-only: nothing in this module can place or change an order.
"""
import base64
import io
import threading
import time

COUNT = 120
FRAME_NAMES = {'D1': 'Daily', 'H8': '8-hour', 'H4': '4-hour', 'H1': '1-hour',
               'M15': '15-minute', 'M5': '5-minute', 'M1': '1-minute'}

BG = (13, 20, 32)
GRID = (30, 44, 66)
TEXT = (238, 244, 255)
MUTED = (158, 175, 199)
UP = (61, 220, 151)
DOWN = (255, 107, 129)
ACCENT = (138, 185, 255)
GOLD = (255, 206, 135)

_LOCK = threading.Lock()


def reason(exc):
    while getattr(exc, 'exceptions', ()):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def link():
    """Open the same MT5 link the order ticket uses (Windows bindings or the macOS MCP link)."""
    import tickets
    return tickets.mt5_link()


def _font(size):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                      # Pillow < 10.1 has no sized default font
        return ImageFont.load_default()


def _decimals(value):
    value = abs(float(value))
    if value >= 100:
        return 2
    if value >= 1:
        return 4
    return 5


def render(rows, title='', subtitle='', level=None, width=1120, height=620):
    """Draw OHLC rows (dicts with time/open/high/low/close, oldest first) to PNG bytes."""
    from PIL import Image, ImageDraw
    rows = list(rows or [])
    if not rows:
        raise ValueError('no candles to draw')
    img = Image.new('RGB', (width, height), BG)
    d = ImageDraw.Draw(img)
    f_title, f_sub, f_axis = _font(22), _font(14), _font(12)

    left, right, top, bottom = 22, width - 100, 68, height - 46
    highs = [float(r['high']) for r in rows]
    lows = [float(r['low']) for r in rows]
    hi, lo = max(highs), min(lows)
    span = (hi - lo) or (abs(hi) or 1.0) * 0.01
    hi += span * 0.06
    lo -= span * 0.06
    dec = _decimals(hi)
    money = lambda p: f'{p:,.{dec}f}'

    def y(p):
        return bottom - (float(p) - lo) / (hi - lo) * (bottom - top)

    d.text((left + 4, 12), title or '', font=f_title, fill=TEXT)
    if subtitle:
        d.text((left + 4, 42), subtitle, font=f_sub, fill=MUTED)

    for i in range(6):
        p = lo + (hi - lo) * i / 5
        yy = y(p)
        d.line([(left, yy), (right, yy)], fill=GRID, width=1)
        d.text((right + 10, yy - 7), money(p), font=f_axis, fill=MUTED)

    n = len(rows)
    slot = (right - left) / float(n)
    body = max(1.0, slot - max(2.0, slot * 0.36))
    last_x = left
    for i, r in enumerate(rows):
        cx = left + slot * (i + 0.5)
        last_x = cx
        o, h, l, c = float(r['open']), float(r['high']), float(r['low']), float(r['close'])
        col = UP if c >= o else DOWN
        d.line([(cx, y(h)), (cx, y(l))], fill=col, width=1)
        y1, y2 = y(max(o, c)), y(min(o, c))
        if y2 - y1 < 1:
            y2 = y1 + 1
        d.rectangle([cx - body / 2, y1, cx + body / 2, y2], fill=col)

    step = max(1, n // 6)
    for i in range(0, n, step):
        t = rows[i].get('time')
        if t:
            label = time.strftime('%d %b %H:%M', time.gmtime(int(t)))
            d.text((max(left, left + slot * (i + 0.5) - 26), bottom + 14), label, font=f_axis, fill=MUTED)

    if level:
        ly = y(float(level))
        if top <= ly <= bottom:
            for x in range(left, right, 14):
                d.line([(x, ly), (min(x + 8, right), ly)], fill=GOLD, width=2)
            d.text((left + 8, ly - 16), 'signal level ' + money(level), font=f_axis, fill=GOLD)

    last = float(rows[-1]['close'])
    ly = y(last)
    for x in range(left, right, 12):
        d.line([(x, ly), (min(x + 6, right), ly)], fill=ACCENT, width=1)
    d.rectangle([right + 4, ly - 10, right + 96, ly + 10], fill=ACCENT)
    d.text((right + 10, ly - 7), money(last), font=f_axis, fill=(12, 32, 45))
    d.rectangle([left, top, right, bottom], outline=GRID)

    buf = io.BytesIO()
    img.save(buf, 'PNG', optimize=True)
    return buf.getvalue()


def fetch(mt5, symbol, frame, count=COUNT):
    """Read the latest bars for one symbol/timeframe straight from the terminal."""
    info = mt5.symbol_info(symbol)
    if info is None:
        raise RuntimeError('%s is not in the terminal' % symbol)
    if not getattr(info, 'select', True) and not mt5.symbol_select(symbol, True):
        raise RuntimeError('Cannot subscribe to %s: %s' % (symbol, mt5.last_error()))
    tf = getattr(mt5, 'TIMEFRAME_' + frame, None)
    if tf is None:
        raise ValueError('Unknown timeframe %s' % frame)
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, int(count))
    if rates is None or len(rates) == 0:
        raise RuntimeError('No candles for %s %s: %s' % (symbol, frame, mt5.last_error()))
    rows = [dict(time=int(r['time']), open=float(r['open']), high=float(r['high']),
                 low=float(r['low']), close=float(r['close'])) for r in rates]
    return rows, info


def chart(symbol, frame, level=None, count=COUNT):
    """Return {'ok', 'image': data URI, 'bars', 'note'} for one symbol + timeframe."""
    try:
        symbol = str(symbol or '').strip()
        frame = str(frame or '').upper()
        if not symbol:
            raise ValueError('symbol is required')
        if frame not in FRAME_NAMES:
            raise ValueError('Unknown timeframe %s' % frame)
        with _LOCK:
            try:
                rows, info = fetch(link(), symbol, frame, count)
            except Exception:
                time.sleep(0.4)                      # the scanner may be mid-reconnect
                rows, info = fetch(link(), symbol, frame, count)
        last = rows[-1]
        stamp = time.strftime('%Y-%m-%d %H:%M', time.gmtime(int(last['time'])))
        digits = int(getattr(info, 'digits', 2) or 2)
        shown = '{:,.{d}f}'.format(last['close'], d=digits)
        title = '%s  ·  %s  ·  %s' % (symbol, FRAME_NAMES[frame], frame)
        subtitle = '%d candles from MetaTrader 5 · last close %s · last bar %s UTC' % (len(rows), shown, stamp)
        png = render(rows, title=title, subtitle=subtitle, level=level)
        return {'ok': True, 'image': 'data:image/png;base64,' + base64.b64encode(png).decode('ascii'),
                'bars': len(rows), 'symbol': symbol, 'frame': frame, 'last': last['close'],
                'note': title + ' · ' + subtitle}
    except Exception as exc:
        return {'ok': False, 'error': reason(exc)}
