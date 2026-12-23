"""MT5 KeyLevels desktop scanner with signal tickets and operator-confirmed execution."""
import argparse
import asyncio
import copy
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import alert_rules
import auto_signal
import chartdata
import chartimg
import journal
import link_status
import manual
import mcp_mt5
import trading
from local_mt5 import LocalMT5
from m1_strategy import detect_m1
from runtime_info import connection_order, device_info, state_path, webview_gui
from tickets import order_ticket

HERE = Path(__file__).resolve().parent
ARIA = Path(os.environ.get('ARIA_HOME', str(Path.home() / '.aria')))
STATE = state_path()
FRAMES = {'D1': 86400, 'H8': 28800, 'H4': 14400, 'H1': 3600, 'M15': 900, 'M5': 300, 'M1': 60}
# Signal confirmation: 'close' = only the fully closed candle is scanned (default),
# 'forming' = the still-open candle is scanned as if it had closed at the current price.
CONFIRM_MODES = ('close', 'forming')
TOOLS = {'get_account_info', 'get_all_positions', 'get_all_pending_orders', 'get_deals', 'get_symbols', 'get_candles_latest', 'get_price'}
RULES = {
    'FVG retest': 'A prior three-candle wick gap is touched and the close finishes beyond its near edge, on the original side.',
    'Order block retest': 'Last opposite candle before a displacement body (≥ 1.5× median of prior five bodies) that closes past its entire range; use that opposite candle’s full range.',
    'Breaker block retest': 'A close through the far edge of a detected order block flips its polarity; a later candle retests and rejects it from the flipped side.',
    'Keylevel sweep': 'Wick through the previous completed D1 high/low, then close back inside that level. For D1, this can also match the adjacent candle sweep.',
    'Structure inducement sweep': 'A confirmed higher pivot low after a bullish close through a prior pivot high (bearish mirror: lower pivot high after a close below a prior pivot low); wick through the inducement level and reclaim it.',
    'Swing point liquidity sweep': 'Wick through an unswept 2-left/2-right pivot and close back through it. The pivot must have been confirmed before the signal candle.',
    'CRT': 'Take only one side of the immediately preceding candle range, then close strictly back within the range (candle-range sweep proxy).',
    'Candle high/low sweep': 'Wick beyond the previous candle high/low and close back across that boundary; may flag both sides.',
    'M1 MSS/CHoCH + inducement + POI': 'M1 step only. Close beyond the most recent confirmed 2-left/2-right swing = CHoCH when it flips the last break, MSS when it continues it. The next break of structure in that same direction is the inducement. POI = breaker block first, order block second.',
    'Breaker block consumed': 'If the inducement leg trades into the breaker block, that breaker block may not be used as the entry again: the order block is the POI instead.',
}

@dataclass(frozen=True)
class Bar:
    t: int
    o: float
    h: float
    l: float
    c: float


def rows(text, required, allow_empty=False):
    if not isinstance(text, str):
        raise ValueError('Expected CSV from MT5')
    if not text.strip() and allow_empty:
        return []
    reader = csv.DictReader(io.StringIO(text))
    if not set(required).issubset(reader.fieldnames or []):
        raise ValueError('MT5 returned unexpected CSV headers')
    return list(reader)


def closed_candles(text, tf, now, keep_open=False):
    """Closed bars by default; keep_open=True also keeps the still-forming bar."""
    items = {}
    for r in rows(text, ('time','open','high','low','close')):
        d = datetime.fromisoformat(r['time'].replace('Z', '+00:00'))
        t = int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp())
        values = tuple(float(r[key]) for key in ('open','high','low','close'))
        o,h,l,c = values
        if not all(map(math.isfinite,values)) or not l <= min(o,c) <= max(o,c) <= h:
            raise ValueError('Invalid OHLC data')
        if keep_open or t + FRAMES[tf] <= now:
            items[t] = Bar(t,*values)
    return sorted(items.values(),key=lambda b:b.t)


def detect(bars, daily):
    """Return independent latest closed-bar candidates; never reads future pivots."""
    from statistics import median
    if len(bars) < 12:
        return []
    prev, cur = bars[-2:]
    past = bars[:-1]
    hits = {}

    def add(kind, side, level, stop=None):
        hits[kind,side] = {'pattern':kind,'side':side,'level':level,'stop':stop}

    def sweep(kind, lo, hi):
        if lo is not None and cur.l < lo < cur.c:
            add(kind,'bullish',lo,cur.l)
        if hi is not None and cur.h > hi > cur.c:
            add(kind,'bearish',hi,cur.h)

    sweep('Candle high/low sweep', prev.l, prev.h)
    if prev.l < cur.c < prev.h:
        if cur.l < prev.l and cur.h <= prev.h:
            add('CRT','bullish',prev.l,cur.l)
        elif cur.h > prev.h and cur.l >= prev.l:
            add('CRT','bearish',prev.h,cur.h)
    ref = next((b for b in reversed(daily) if b.t + FRAMES['D1'] <= cur.t), None)
    if ref:
        sweep('Keylevel sweep',ref.l,ref.h)

    pivots = {'bullish': [], 'bearish': []}
    for i in range(2,len(past)-2):
        b = past[i]
        others = past[i-2:i]+past[i+1:i+3]
        if all(b.l < x.l for x in others):
            pivots['bullish'].append((i,b.l))
        if all(b.h > x.h for x in others):
            pivots['bearish'].append((i,b.h))
    for side,lst in pivots.items():
        bull = side == 'bullish'
        wick = cur.l if bull else cur.h
        opposite = pivots['bearish' if bull else 'bullish']
        for j in range(1,len(lst)):
            old_i, old = lst[j-1]
            i, level = lst[j]
            if not (level > old if bull else level < old):
                continue
            refs = [(k,v) for k,v in opposite if k+2 < i]
            if not refs:
                continue
            k,v = refs[-1]
            broken = any(b.c > v if bull else b.c < v for b in past[max(old_i,k+2)+1:i+1])
            untouched = all(b.l >= level if bull else b.h <= level for b in past[i+1:])
            if broken and untouched and (cur.l < level < cur.c if bull else cur.h > level > cur.c):
                add('Structure inducement sweep',side,level,wick)
        for i,level in lst:
            if all(b.l >= level if bull else b.h <= level for b in past[i+1:]) and (cur.l < level < cur.c if bull else cur.h > level > cur.c):
                add('Swing point liquidity sweep',side,level,wick)

    def zone(kind, side, low, high):
        if cur.l <= high and cur.h >= low and (cur.c > high if side=='bullish' else cur.c < low):
            add(kind,side,high if side=='bullish' else low,low if side=='bullish' else high)

    def invalid(b, side, low, high):
        return b.c < low if side=='bullish' else b.c > high

    for i in range(max(2,len(past)-40),len(past)):
        a,m,b = past[i-2:i+1]
        gap = ('bullish',a.h,b.l) if a.h < b.l and m.c > m.o else ('bearish',b.h,a.l) if b.h < a.l and m.c < m.o else None
        tail = past[i+1:]
        if gap and not any(invalid(x,*gap) for x in tail):
            zone('FVG retest',*gap)
        if i < 5:
            continue
        a = past[i-1]
        typical = median(abs(x.c-x.o) for x in past[i-5:i])
        if not typical or abs(b.c-b.o) < typical*1.5:
            continue
        side = 'bullish' if a.c < a.o and b.c > a.h and b.c > b.o else 'bearish' if a.c > a.o and b.c < a.l and b.c < b.o else None
        if not side:
            continue
        flip_idx = next((k for k,x in enumerate(tail) if invalid(x,side,a.l,a.h)),None)
        if flip_idx is None:
            zone('Order block retest',side,a.l,a.h)
        else:
            flipped = 'bearish' if side=='bullish' else 'bullish'
            if not any(invalid(x,flipped,a.l,a.h) for x in tail[flip_idx+1:]):
                zone('Breaker block retest',flipped,a.l,a.h)
    return list(hits.values())


def configs():
    try:
        data = json.loads((ARIA/'mcp_servers.json').read_text(encoding='utf-8-sig'))
    except FileNotFoundError as exc:
        raise RuntimeError('No ARIA MetaTrader MCP config found. See README.md for setup.') from exc
    entries = data.get('servers', data.get('mcpServers', {}))
    if isinstance(entries,dict):
        entries = [dict(v,name=k) for k,v in entries.items()]
    cfg = next((x for x in entries if x.get('name')=='metatrader' and x.get('enabled',True)), None)
    if not cfg or not cfg.get('command'):
        raise RuntimeError('Enable the existing MetaTrader stdio MCP server in ARIA or install its local MT5 launcher.')
    return cfg


async def call(session, method, **args):
    if method not in TOOLS:
        raise ValueError('Only read-only MT5 calls are permitted')
    if isinstance(session, LocalMT5):
        return await session.read(method,args)
    result = await session.call_tool(method,args)
    content = [getattr(b,'text','') for b in result.content if getattr(b,'type',None)=='text']
    if getattr(result,'is_error',getattr(result,'isError',False)):
        raise RuntimeError(' '.join(content).strip()[:170] or 'MT5 tool returned an error')
    data = getattr(result,'structured_content',getattr(result,'structuredContent',None))
    if data is not None:
        return data.get('result',data) if isinstance(data,dict) else data
    if method=='get_symbols':
        if len(content)==1 and content[0].lstrip().startswith('['):
            return json.loads(content[0])
        return content
    if method=='get_account_info':
        return json.loads('\n'.join(content))
    return '\n'.join(content)


DEFAULT = {'symbols':['Volatility 10 Index','Volatility 25 Index','Volatility 50 Index','Volatility 75 Index','Volatility 100 Index'], 'interval':60, 'steps':{tf:True for tf in FRAMES}, 'trade':dict(trading.TRADE_DEFAULT),
         'auto':auto_signal.defaults(FRAMES), 'connection':{'mode':'auto'}, 'confirm':'close',
         'alerts':alert_rules.defaults(FRAMES)}


class Desk:
    def __init__(self, file=STATE):
        self.file = file
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.audio_wake = threading.Event()
        self.check_audio = threading.Event()
        self.settings = copy.deepcopy(DEFAULT)
        self.seen = {}
        self.alerts = []
        self.snooze_until = 0
        self.rev = 0
        self.trades = []
        self.ledger = {'times':[], 'peak_equity':0.0, 'day':'', 'day_start_equity':0.0}
        self.data = {'status':'Connecting','account':{},'positions':[],'orders':[],'deals':[], 'signals':[], 'errors':[], 'available':[], 'updated':None}
        self.sound = 'Ready'
        self.device = device_info()
        self.auto_done = []
        self.auto_log = []
        self.reconnect = threading.Event()
        self.auto_wake = threading.Event()
        try:
            data = json.loads(file.read_text())
            self.settings.update(data['settings']); self.seen = data.get('seen',{}); self.alerts = data.get('alerts',[]); self.snooze_until = data.get('snooze_until',0)
            self.trades = data.get('trades',[]); self.ledger.update(data.get('ledger',{}))
            self.auto_done = data.get('auto_done',[]); self.auto_log = data.get('auto_log',[])
        except FileNotFoundError:
            pass
        except (ValueError, OSError, KeyError, TypeError):
            self.data['errors'] = ['Saved settings could not be loaded; using defaults.']
        self.settings['steps'] = {tf: bool((self.settings.get('steps') or {}).get(tf, True)) for tf in FRAMES}
        self.settings['trade'] = trading.cleaned(self.settings.get('trade'))
        self.settings['auto'] = auto_signal.cleaned(self.settings.get('auto'), FRAMES)
        self.settings['alerts'] = alert_rules.cleaned(self.settings.get('alerts'), FRAMES)
        self.settings['connection'] = {'mode': (self.settings.get('connection') or {}).get('mode') if (self.settings.get('connection') or {}).get('mode') in link_status.MODES else 'auto'}
        self.settings['confirm'] = self.settings.get('confirm') if self.settings.get('confirm') in CONFIRM_MODES else 'close'

    def save(self):
        self.file.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        temp = self.file.with_suffix('.tmp')
        fd = os.open(temp, os.O_WRONLY|os.O_TRUNC|os.O_CREAT, 0o600)
        with os.fdopen(fd,'w') as f:
            json.dump(dict(settings=self.settings,seen=self.seen,alerts=self.alerts,snooze_until=self.snooze_until,trades=self.trades,ledger=self.ledger,auto_done=self.auto_done,auto_log=self.auto_log),f)
        temp.replace(self.file)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(dict(self.data, settings=self.settings, rules=RULES, frames=list(FRAMES), frame_seconds=dict(FRAMES), confirm=self.settings.get('confirm', 'close'), alerts=self.alerts, snooze=self.snooze_until, sound=self.sound, device=self.device, trades=self.trades, ledger=self.ledger, alert_filter=self.alert_view(), auto=self.auto_view(), journal=journal.summarize(self.data.get('deals'), self.trades, self.data.get('account'), self.ledger), connection=self.connection_view()))

    def apply(self, matrix, settings, rev):
        with self.lock:
            if rev != self.rev:
                return False
            rule = settings.get('alerts') or {}
            multi = rule.get('mode') == alert_rules.MULTI
            entry = auto_signal.entry_step(settings, FRAMES) if multi else None
            # Multi-step confirmation: only a chain that every switched-on step confirmed,
            # in order and all pointing the same way, may alert. It alerts once, on the
            # entry step, when that step closes a new candle (single-step mode alerts on
            # every switched-on step exactly as before).
            chains = {}
            if multi:
                for item in alert_rules.confirmed(rule, settings, FRAMES, matrix):
                    chains.setdefault(item['symbol'], set()).add(item['side'])
            for row in matrix:
                t = row.get('candle')
                if t is None:
                    continue
                key = row['symbol']+'|'+row['frame']
                last = self.seen.get(key)
                if last is not None and t <= last:
                    continue
                self.seen[key] = t
                if last is None or not row['hits']:
                    continue
                if multi:
                    sides = chains.get(row['symbol']) or set()
                    if row['frame'] != entry or not sides:
                        continue
                    row = dict(row, hits=[h for h in row['hits'] if h.get('side') in sides])
                # Per-step alert filter: only the patterns ticked for this step alert.
                hits = alert_rules.select(rule, row['frame'], row['hits'])
                if hits:
                    self.alerts.insert(0,dict(row, hits=hits, created=int(time.time()), pending=True,
                                              confirmation='multi' if multi else 'single'))
                    self.audio_wake.set()
            if len(self.alerts) > 250:
                # Never discard an unacknowledged alert merely to enforce the history cap.
                self.alerts = [a for i,a in enumerate(self.alerts) if i<250 or a['pending']]
            self.save()
            return True

    def note_equity(self, equity):
        if not equity or equity <= 0:
            return
        with self.lock:
            day = time.strftime('%Y-%m-%d', time.gmtime())
            if self.ledger.get('day') != day:
                self.ledger['day'] = day
                self.ledger['day_start_equity'] = equity
            if equity > (self.ledger.get('peak_equity') or 0):
                self.ledger['peak_equity'] = equity
            self.ledger['times'] = [t for t in self.ledger.get('times', []) if time.time() - t < 86400]

    def set_step(self, frame, on):
        with self.lock:
            steps = dict(self.settings.get('steps') or {})
            steps[frame] = bool(on)
            self.settings['steps'] = {tf: bool(steps.get(tf, True)) for tf in FRAMES}
            self.rev += 1
            self.data['signals'] = []
            self.save()
            self.wake.set()
            return self.settings['steps']

    def set_confirm(self, mode):
        """Choose whether a signal is confirmed on the closed candle or while it forms."""
        with self.lock:
            self.settings['confirm'] = mode if mode in CONFIRM_MODES else 'close'
            self.rev += 1
            self.data['signals'] = []
            self.save()
            self.wake.set()
            return self.settings['confirm']

    def set_trade(self, values):
        with self.lock:
            self.settings['trade'] = trading.cleaned(values, self.settings.get('trade'))
            self.save()
            return self.settings['trade']

    def set_auto(self, values):
        with self.lock:
            self.settings['auto'] = auto_signal.cleaned(values, FRAMES, self.settings.get('auto'))
            self.save()
            self.auto_wake.set()
            return self.settings['auto']

    def set_alerts(self, values):
        """Per-step alert filter: which patterns may raise an alert on each timeframe."""
        with self.lock:
            self.settings['alerts'] = alert_rules.cleaned(values, FRAMES, self.settings.get('alerts'))
            self.save()
            return self.settings['alerts']

    def alert_view(self):
        rule = self.settings.get('alerts') or alert_rules.defaults(FRAMES)
        return {'filter': bool(rule.get('filter')),
                'mode': rule.get('mode') if rule.get('mode') in alert_rules.MODES else alert_rules.SINGLE,
                'requirements': copy.deepcopy(rule.get('requirements') or {}),
                'options': {tf: alert_rules.options(tf) for tf in FRAMES},
                'entry': auto_signal.entry_step(self.settings, FRAMES),
                'steps_on': auto_signal.on_steps(self.settings, FRAMES)}

    def auto_view(self):
        with self.lock:
            settings = copy.deepcopy(self.settings)
            signals = copy.deepcopy(self.data.get('signals') or [])
            log = copy.deepcopy(self.auto_log[:20])
            done = list(self.auto_done)
        auto = settings.get('auto') or {}
        found = auto_signal.evaluate(signals, settings, FRAMES) if auto.get('enabled') else []
        for item in found:
            item['taken'] = item['key'] in done
        trade = settings.get('trade') or {}
        req = auto.get('requirements') or {}
        steps_on = auto_signal.on_steps(settings, FRAMES)
        mode = auto.get('mode') if auto.get('mode') in auto_signal.MODES else auto_signal.SINGLE
        entry = auto_signal.entry_step(settings, FRAMES, auto.get('entry'))
        # The steps that have to confirm: the entry step alone in single-step mode, every
        # switched-on step (highest first) in multi-step confirmation.
        required = auto_signal.chain(settings, FRAMES, auto)[0]
        blocked = [tf for tf in required if not req.get(tf)]
        return {'enabled': bool(auto.get('enabled')), 'entry': entry, 'entry_setting': auto.get('entry'),
                'mode': mode,
                'auto_trade': bool(auto.get('auto_trade')), 'lots': auto.get('lots'),
                'size_mode': auto.get('size_mode') if auto.get('size_mode') in auto_signal.SIZE_MODES else 'lots',
                'risk_pct': trade.get('risk_pct'), 'max_risk_pct': trade.get('max_risk_pct'),
                'requirements': copy.deepcopy(req), 'blocked': blocked, 'required': required,
                'confirm': settings.get('confirm', 'close'),
                'steps_on': steps_on,
                'options': {tf: auto_signal.options(tf) for tf in FRAMES},
                'signals': found, 'log': log}

    def auto_cycle(self):
        """One pass of the auto signal generator: evaluate every switched-on step, then
        (only when auto-trade is on and a lot size was typed) send the order."""
        with self.lock:
            settings = copy.deepcopy(self.settings)
            signals = copy.deepcopy(self.data.get('signals') or [])
        auto = settings.get('auto') or {}
        if not auto.get('enabled'):
            return []
        found = auto_signal.evaluate(signals, settings, FRAMES)
        lots = float(auto.get('lots') or 0.0)
        by_risk = auto.get('size_mode') == 'risk'      # size from trade['risk_pct'] of equity
        if not (auto.get('auto_trade') and (by_risk or lots > 0)):
            return found
        for item in found:
            if item['key'] in self.auto_done:
                continue
            result = order_ticket(self, item['symbol'], item['entry_frame'], item['pattern'],
                                  item['side'], 0.0 if by_risk else lots, send=True)
            with self.lock:
                if item['key'] not in self.auto_done:
                    self.auto_done.append(item['key'])
                    self.auto_done = self.auto_done[-500:]
                self.auto_log.insert(0, dict(time=int(time.time()), key=item['key'], symbol=item['symbol'],
                                             side=item['side'], frame=item['entry_frame'],
                                             pattern=item['pattern'],
                                             lots=float(result.get('lots') or 0.0) if by_risk else lots,
                                             ok=bool(result.get('ok')),
                                             ticket=(result.get('result') or {}).get('ticket'),
                                             reasons=list(result.get('reasons') or [])[:6]))
                self.auto_log = self.auto_log[:100]
                self.save()
        return found

    def auto_loop(self):
        while not self.stop.is_set():
            self.auto_wake.clear()
            try:
                self.auto_cycle()
            except Exception as exc:
                with self.lock:
                    self.auto_log.insert(0, dict(time=int(time.time()), key='error', symbol='', side='',
                                                 frame='', pattern='', lots=0.0, ok=False, ticket=None,
                                                 reasons=[str(exc)[:200]]))
                    self.auto_log = self.auto_log[:100]
            self.auto_wake.wait(5)

    def connection_view(self):
        with self.lock:
            mode = (self.settings.get('connection') or {}).get('mode', 'auto')
            out = link_status.probe(mode)
            out['transport'] = self.data.get('transport')
            out['status'] = self.data.get('status')
        return out

    def set_connection(self, mode):
        with self.lock:
            self.settings['connection'] = {'mode': mode if mode in link_status.MODES else 'auto'}
            self.save()
        self.reconnect.set()
        self.wake.set()
        return self.connection_view()

    def record_trade(self, entry):
        with self.lock:
            self.trades.insert(0, entry)
            self.trades = self.trades[:200]
            self.ledger.setdefault('times', []).append(entry['time'])
            self.save()

    def ring_due(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            return now >= self.snooze_until and any(a['pending'] for a in self.alerts)

    def audio(self):
        while not self.stop.is_set():
            self.audio_wake.clear()
            test = self.check_audio.is_set()
            self.check_audio.clear()
            if test or self.ring_due():
                msg = 'Native sound played'
                try:
                    if sys.platform=='darwin':
                        subprocess.run(['/usr/bin/afplay','/System/Library/Sounds/Glass.aiff'],check=True,timeout=5,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    elif sys.platform=='win32':
                        import winsound
                        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    else:
                        subprocess.run(['paplay','/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga'],check=True,timeout=5,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                except (OSError,subprocess.SubprocessError,RuntimeError):
                    msg = 'Sound unavailable — check output/system audio'
                with self.lock:
                    self.sound = msg
            self.audio_wake.wait(4)

    def update_settings(self, symbols, interval):
        with self.lock:
            self.settings = dict(self.settings, symbols=symbols, interval=interval)
            self.rev += 1
            self.data['signals'] = []
            self.save()
            self.wake.set()

    def snooze(self, minutes):
        with self.lock:
            self.snooze_until = int(time.time())+minutes*60 if minutes else 0
            self.save()
            self.audio_wake.set()

    def acknowledge(self):
        with self.lock:
            for alert in self.alerts:
                alert['pending'] = False
            self.save()
            self.audio_wake.set()


async def collect(session, desk, persist=True, transport=None):
    now = time.time()
    with desk.lock:
        settings, rev = copy.deepcopy(desk.settings), desk.rev
        previous = copy.deepcopy(desk.data)
    data = dict(previous, status='Live',errors=[],signals=[],transport=transport)
    end = datetime.now(timezone.utc).date()
    reads = [('account','get_account_info',{},None),('positions','get_all_positions',{},('symbol',)),('orders','get_all_pending_orders',{},('symbol',)),('deals','get_deals',{'from_date':str(end-timedelta(days=30)), 'to_date':str(end+timedelta(days=1)), 'symbol':None},('time','profit'))]
    for key, method, params, fields in reads:
        try:
            raw = await call(session,method,**params)
            if fields:
                raw = rows(raw,fields,allow_empty=True)
                if key=='deals':
                    raw = sorted(raw,key=lambda r:r.get('time_msc') or r['time'],reverse=True)[:500]
            elif not isinstance(raw,dict) or not {'balance','equity'}.issubset(raw):
                raise ValueError('Account schema missing balance/equity')
            data[key] = raw
        except Exception as exc:
            data['errors'].append(f'{key}: {exc}')
    try:
        desk.note_equity(float(data['account'].get('equity')))
    except (TypeError, ValueError, KeyError, AttributeError):
        pass
    if not previous['available']:
        try:
            available = await call(session,'get_symbols',group='*')
            if isinstance(available,dict):
                available = available.get('symbols',[])
            data['available'] = sorted({x.strip() for x in available if isinstance(x,str) and x.strip()})
        except Exception as exc:
            data['errors'].append(f'Symbol directory: {exc}')
    steps = settings.get('steps') or {}
    forming = settings.get('confirm') == 'forming'
    for symbol in settings['symbols']:
        daily = []
        spot = None
        try:
            if isinstance(session, LocalMT5):
                quote = rows(await call(session,'get_price',symbol_name=symbol), ('time','bid','ask'))[0]
                spot = {'bid':float(quote['bid']), 'ask':float(quote['ask']), 'time':quote['time']}
        except Exception:
            spot = None
        for tf in FRAMES:
            row = dict(symbol=symbol,frame=tf,candle=None,hits=[],price=spot)
            if not steps.get(tf, True):
                row['skipped'] = True
                data['signals'].append(row)
                continue
            try:
                bars = closed_candles(await call(session,'get_candles_latest',symbol_name=symbol,timeframe=tf,count=125),tf,now,keep_open=forming)
                if len(bars)<12:
                    raise ValueError('Fewer than 12 closed candles')
                if tf=='D1':
                    daily = bars
                row.update(candle=bars[-1].t, hits=detect_m1(bars) if tf=='M1' else detect(bars,daily))
                if not daily:
                    row['note'] = 'D1 reference unavailable; prior-day sweep not evaluated.'
            except Exception as exc:
                row['error'] = str(exc)[:200]
            data['signals'].append(row)
    if data['errors'] or any(r.get('error') for r in data['signals']):
        data['status'] = 'Partial data' if data['account'] or any(r['candle'] for r in data['signals']) else 'Disconnected'
    data['updated'] = int(time.time())
    with desk.lock:
        if desk.rev == rev:
            if persist:
                desk.apply(data['signals'],settings,rev)
            desk.data = data
    return data


async def poll(session, desk, once, transport):
    while not desk.stop.is_set():
        desk.wake.clear()
        data = await collect(session, desk, persist=not once, transport=transport)
        if once:
            return data
        if data['status']=='Disconnected' or any(e.startswith('account:') for e in data['errors']):
            detail = next((e for e in data['errors'] if e.startswith('account:')), 'No MT5 data')
            raise RuntimeError(detail + '; reconnecting')
        await asyncio.to_thread(desk.wake.wait,desk.settings['interval'])
        if not once and desk.reconnect.is_set():
            desk.reconnect.clear()
            raise Reconnect('connection setting changed; reconnecting')


async def connect_mcp(desk, once):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    cfg = configs()
    server = StdioServerParameters(command=os.path.expanduser(os.path.expandvars(cfg['command'])),args=cfg.get('args') or [],env=cfg.get('env') or None)
    with open(os.devnull,'w') as log:
        async with stdio_client(server,errlog=log) as (r,w), mcp_mt5.client_session(r,w,15) as session:
            await asyncio.wait_for(session.initialize(),20)
            # macOS order entry (tickets / Enter now / View chart) borrows this live
            # session instead of spawning a second MCP server process.
            mcp_mt5.attach(session, asyncio.get_running_loop())
            try:
                return await poll(session, desk, once, 'ARIA MCP')
            finally:
                mcp_mt5.detach(session)


async def connect_local(desk, once):
    if sys.platform != 'win32':
        raise RuntimeError('Direct MT5 terminal access requires Windows; use ARIA MCP on macOS.')
    try:
        import MetaTrader5
    except ImportError as exc:
        raise RuntimeError('MetaTrader5 Python bindings are unavailable. Use 64-bit Windows Python and install requirements.txt.') from exc
    with LocalMT5(MetaTrader5) as session:
        return await poll(session, desk, once, 'Local MT5')


class Reconnect(Exception):
    """The operator changed the connection setting; drop the session and reconnect."""


async def connect(desk, once=False, mode='auto'):
    errors, partial = [], None
    for method in connection_order(mode):
        if desk.stop.is_set():
            return None
        try:
            data = await {'local': connect_local, 'mcp': connect_mcp}[method](desk, once)
            if not once or (data and data['account']):
                return data
            partial = data if partial is None or any(r['candle'] for r in data['signals']) else partial
            errors.extend(f'{method}: {msg}' for msg in data['errors'])
        except Reconnect:
            raise
        except Exception as exc:
            errors.append(f'{method}: {root_error(exc)}')
    if partial and len(connection_order(mode)) == 1:
        return partial
    raise RuntimeError(' | '.join(errors) or 'No MT5 connection available.')


def root_error(e):
    while getattr(e,'exceptions',()):
        e = e.exceptions[0]
    return str(e) or type(e).__name__


def worker(desk, mode):
    while not desk.stop.is_set():
        mode = (desk.settings.get('connection') or {}).get('mode') or mode
        try:
            asyncio.run(connect(desk, mode=mode))
        except Reconnect:
            continue
        except Exception as exc:
            with desk.lock:
                desk.data.update(status='Disconnected',errors=[root_error(exc)],transport=None)
            if not desk.stop.is_set():
                desk.wake.wait(12)
                desk.wake.clear()


class Bridge:
    def __init__(self,desk):
        self._desk = desk

    def snapshot(self):
        return self._desk.snapshot()

    def scan(self):
        self._desk.wake.set()
        return True

    def settings(self,text,interval):
        symbols = list(dict.fromkeys(s.strip() for s in text.replace(',', '\n').splitlines() if s.strip()))
        if not 1<=len(symbols)<=32 or any(len(s)>100 for s in symbols) or not 20<=int(interval)<=900:
            return 'Use 1–32 MT5 symbols and an interval from 20 to 900 seconds.'
        self._desk.update_settings(symbols,int(interval))
        return ''

    def snooze(self,minutes):
        if minutes in (0,5,15,30,60):
            self._desk.snooze(minutes)
        return True

    def acknowledge(self):
        self._desk.acknowledge()
        return True

    def test_sound(self):
        self._desk.check_audio.set()
        self._desk.audio_wake.set()
        return True

    def step(self, frame, on):
        if frame not in FRAMES:
            return {'ok': False, 'reasons': ['Unknown step %s' % frame]}
        return {'ok': True, 'steps': self._desk.set_step(frame, bool(on))}

    def trade_settings(self, values):
        return {'ok': True, 'trade': self._desk.set_trade(values if isinstance(values, dict) else {})}

    def confirm_settings(self, mode):
        return {'ok': True, 'confirm': self._desk.set_confirm(mode)}

    def preview(self, symbol, frame, pattern, side, lots=None):
        return order_ticket(self._desk, symbol, frame, pattern, side, lots, send=False)

    def trade(self, symbol, frame, pattern, side, lots):
        return order_ticket(self._desk, symbol, frame, pattern, side, lots, send=True)

    def trade_manual(self, symbol, side, lots, sl, tp, send=True):
        return manual.order(self._desk, symbol, side, lots, sl, tp, send=bool(send))

    def chart_image(self, symbol, frame, level=None):
        return chartimg.chart(symbol, frame, level)

    def chart_series(self, symbol, frame, count=None):
        return chartdata.series(symbol, frame, chartdata.COUNT if count in (None, '') else count)

    def alert_settings(self, values):
        return {'ok': True, 'alert_filter': self._desk.set_alerts(values if isinstance(values, dict) else {})}

    def auto_settings(self, values):
        return {'ok': True, 'auto': self._desk.set_auto(values if isinstance(values, dict) else {})}

    def auto_scan(self):
        self._desk.auto_wake.set()
        return True

    def connection_status(self):
        return self._desk.connection_view()

    def set_connection(self, mode):
        return self._desk.set_connection(mode)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check',action='store_true',help='Run a single read-only MT5 integration scan and print counts')
    parser.add_argument('--device', action='store_true', help='Print the detected device and native WebView without connecting')
    parser.add_argument('--connection', choices=('auto','local','mcp'), default=os.environ.get('AYTRADES_MT5_CONNECTION', 'auto'))
    args = parser.parse_args()
    if args.connection not in ('auto','local','mcp'):
        parser.error('AYTRADES_MT5_CONNECTION must be auto, local or mcp')
    if args.device:
        print(json.dumps(dict(device=device_info(), webview=webview_gui(), connections=connection_order(args.connection)), ensure_ascii=False))
        return 0
    if webview_gui() is None:
        parser.error('This app supports macOS and Windows.')
    desk = Desk()
    if args.check:
        try:
            data = asyncio.run(connect(desk,once=True,mode=args.connection))
        except Exception as exc:
            print('MT5 check failed:',root_error(exc),file=sys.stderr)
            return 1
        frames = {tf:sum(r['frame']==tf and r['candle'] is not None for r in data['signals']) for tf in FRAMES}
        print(json.dumps(dict(status=data['status'],device=desk.device,transport=data['transport'],currency=data['account'].get('currency'),account=bool(data['account']),positions=len(data['positions']),orders=len(data['orders']),deals=len(data['deals']),symbols=len(data['available']),frames=frames,signals=sum(bool(r['hits']) for r in data['signals']),errors=data['errors'],frame_errors=[(r['symbol'],r['frame'],r['error']) for r in data['signals'] if 'error' in r]),ensure_ascii=False))
        return 0 if data['status']=='Live' else 1
    import webview
    win = webview.create_window('AYTRADES KEYLEVELS',url=(HERE/'dashboard.html').as_uri(),js_api=Bridge(desk),width=1340,height=900,min_size=(840,640),background_color='#0b101b')
    def start():
        threading.Thread(target=worker,args=(desk,args.connection),daemon=True).start()
        threading.Thread(target=desk.audio,daemon=True).start()
        threading.Thread(target=desk.auto_loop,daemon=True).start()
    def close():
        desk.stop.set(); desk.wake.set(); desk.audio_wake.set(); desk.auto_wake.set()
    win.events.closed += close
    webview.start(start, gui=webview_gui())
    return 0


if __name__=='__main__':
    raise SystemExit(main())
