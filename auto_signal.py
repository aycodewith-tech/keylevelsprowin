"""Auto signal generator: one signal built from the requirements the user picks.

Each timeframe step already produces its own candidates (app.detect / m1_strategy.detect_m1).
This module NEVER changes how a candidate is detected. It only answers one question:

    "at this moment, which symbols have a candidate that satisfies the confirmation
     rule the operator chose, with the entry step among them?"

The operator chooses
  * per step, which pattern names count as that step's requirement
    (auto['requirements'][frame]),
  * which step is the entry step (auto['entry']),
  * the confirmation mode (auto['mode']):
      'single' - ONE step is enough: only the entry step has to produce a candidate.
                 This is the default, so switching a single step on can trade.
      'multi'  - multi-step confirmation: every switched-on step has to confirm, in
                 order. The first step (the highest timeframe that is switched on) must
                 be satisfied before the next step can confirm, that step before the
                 next one, and so on down the chain to the entry step. The chain stops
                 at the first step that does not confirm.

Pure functions: no I/O, no threads, no orders.
"""

ARROW = '\u2192'

# Pattern names produced by app.detect() for every frame except M1.
FVG = 'FVG retest'
ORDER_BLOCK = 'Order block retest'
BREAKER_BLOCK = 'Breaker block retest'
KEYLEVEL = 'Keylevel sweep'
INDUCEMENT = 'Structure inducement sweep'
SWING = 'Swing point liquidity sweep'
CRT = 'CRT'
CANDLE_SWEEP = 'Candle high/low sweep'

GENERIC = [FVG, ORDER_BLOCK, BREAKER_BLOCK, KEYLEVEL, INDUCEMENT, SWING, CRT, CANDLE_SWEEP]

# Pattern names produced by m1_strategy.detect_m1():
#   <CHoCH|MSS> + ' + inducement → ' + <breaker block|order block>
M1_OPTIONS = [
    'CHoCH + inducement ' + ARROW + ' breaker block',
    'CHoCH + inducement ' + ARROW + ' order block',
    'MSS + inducement ' + ARROW + ' breaker block',
    'MSS + inducement ' + ARROW + ' order block',
]

MIN_LOT = 0.0
MAX_LOT = 100.0

# How an auto-trade is sized: the lot size typed in the auto panel ('lots'), or the
# risk % of equity already saved in the Trade entry risk-management settings ('risk').
SIZE_MODES = ('lots', 'risk')

# How many steps have to confirm before a signal is produced.
#   'single' = one step is enough (the entry step alone)
#   'multi'  = multi-step confirmation, in order, first step first
MODES = ('single', 'multi')
SINGLE = 'single'
MULTI = 'multi'


def options(frame):
    """Every requirement name a step can be asked for."""
    return list(M1_OPTIONS if frame == 'M1' else GENERIC)


def defaults(frames):
    """A switched-off auto generator whose requirements accept every pattern."""
    frames = list(frames)
    preferred = next((f for f in ('M1', 'M5', 'M15', 'H1', 'H4', 'H8', 'D1') if f in frames), None)
    return {
        'enabled': False,        # auto signal generator on/off
        'entry': preferred,      # which step supplies the entry hit
        'mode': SINGLE,          # 'single' = one step is enough, 'multi' = multi-step confirmation
        'requirements': {tf: options(tf) for tf in frames},
        'auto_trade': False,     # send the order automatically when a signal fires
        'lots': 0.0,             # the lot size the operator typed (0 = not set yet)
        'size_mode': 'lots',     # 'lots' = the typed lot size, 'risk' = trade risk_pct of equity
    }


def cleaned(raw, frames, base=None):
    """Validate an incoming auto-setting dict field by field, never raising.

    A step's requirement list is stored exactly as ticked. An empty list is kept
    empty (it is NOT widened back to every pattern) so an operator who unticks a
    step is not silently given every pattern again after saving.
    """
    frames = list(frames)
    start = defaults(frames) if base is None else (base or {})
    old_req = start.get('requirements') or {}
    out = {
        'enabled': bool(start.get('enabled')),
        'entry': start.get('entry'),
        'mode': start.get('mode') if start.get('mode') in MODES else SINGLE,
        'requirements': {},
        'auto_trade': bool(start.get('auto_trade')),
        'lots': float(start.get('lots') or 0.0),
        'size_mode': start.get('size_mode') if start.get('size_mode') in SIZE_MODES else 'lots',
    }
    for tf in frames:
        kept = old_req.get(tf)
        if isinstance(kept, (list, tuple)):
            wanted = {str(x) for x in kept}
            out['requirements'][tf] = [name for name in options(tf) if name in wanted]
        else:
            out['requirements'][tf] = options(tf)
    raw = raw if isinstance(raw, dict) else {}
    if 'enabled' in raw:
        out['enabled'] = bool(raw['enabled'])
    if 'auto_trade' in raw:
        out['auto_trade'] = bool(raw['auto_trade'])
    if raw.get('mode') in MODES:
        out['mode'] = raw['mode']
    if raw.get('entry') in frames:
        out['entry'] = raw['entry']
    if out.get('entry') not in frames:
        out['entry'] = defaults(frames)['entry']
    if raw.get('size_mode') in SIZE_MODES:
        out['size_mode'] = raw['size_mode']
    if 'lots' in raw:
        try:
            lots = float(raw['lots'])
        except (TypeError, ValueError):
            lots = out['lots']
        if lots != lots:            # NaN
            lots = out['lots']
        out['lots'] = min(max(lots, MIN_LOT), MAX_LOT)
    req = raw.get('requirements')
    if isinstance(req, dict):
        for tf in frames:
            if tf in req and isinstance(req[tf], (list, tuple)):
                wanted = {str(x) for x in req[tf]}
                out['requirements'][tf] = [name for name in options(tf) if name in wanted]
    return out


def on_steps(settings, frames):
    """The steps the operator has switched on, highest timeframe first."""
    steps = (settings or {}).get('steps') or {}
    return [tf for tf in frames if steps.get(tf, True)]


def entry_step(settings, frames, chosen=None):
    """The step that supplies the entry hit right now.

    The chosen entry step when it is switched on; otherwise the first switched-on step.
    That way switching a single step on is always enough for a signal, even when the
    saved entry step is a different (switched-off) timeframe.
    """
    frames = list(frames)
    on = on_steps(settings, frames)
    if not on:
        return None
    chosen = chosen if chosen in frames else ((settings or {}).get('auto') or {}).get('entry')
    return chosen if chosen in on else on[0]


def step_hits(row, allowed):
    """Hits on one row that satisfy the requirement filter for that step."""
    return [h for h in (row.get('hits') or []) if h.get('pattern') in allowed]


def chain(settings, frames, rule=None):
    """The steps that have to confirm, in order, for one signal.

    'single' -> the entry step alone.  'multi' -> every switched-on step, highest first.
    """
    frames = list(frames)
    settings = settings or {}
    rule = rule if isinstance(rule, dict) else (settings.get('auto') or {})
    mode = rule.get('mode') if rule.get('mode') in MODES else SINGLE
    on = on_steps(settings, frames)
    entry = entry_step(settings, frames, rule.get('entry'))
    if not on or entry is None:
        return [], entry
    return (list(on) if mode == MULTI else [entry]), entry


def evaluate(signals, settings, frames, rule=None):
    """Return the auto signals that satisfy the confirmation rule right now.

    signals  the scan matrix rows: {symbol, frame, candle, hits[], skipped?, error?}
    settings the desk settings dict (needs 'steps' and 'auto')
    frames   the ordered timeframe list, highest first
    rule     optional override for the auto dict ('requirements', 'mode', 'entry') -
             used by the alert filter to run the same confirmation against its own ticks
    """
    frames = list(frames)
    settings = settings or {}
    rule = rule if isinstance(rule, dict) else (settings.get('auto') or {})
    req = rule.get('requirements') or {}
    mode = rule.get('mode') if rule.get('mode') in MODES else SINGLE
    order, entry = chain(settings, frames, rule)
    if not order:
        return []

    by_symbol = {}
    for row in signals or []:
        if not isinstance(row, dict):
            continue
        by_symbol.setdefault(row.get('symbol'), {})[row.get('frame')] = row

    found = []
    for symbol, rows in by_symbol.items():
        if not symbol:
            continue
        picks, blocked = {}, False
        for tf in order:
            row = rows.get(tf)
            if row is None or row.get('skipped') or row.get('error'):
                blocked = True
                break
            # A step with nothing ticked accepts nothing (it blocks the signal)
            # instead of silently widening to every pattern.
            picked = req.get(tf)
            allowed = set(options(tf) if picked is None else picked)
            picks[tf] = step_hits(row, allowed)
        if blocked:
            continue
        for side in ('bullish', 'bearish'):
            chosen = {}
            for tf in order:
                # First step first: a step only counts once the step before it confirmed.
                hit = next((h for h in picks[tf] if h.get('side') == side), None)
                if hit is None:
                    break
                chosen[tf] = hit
            if len(chosen) != len(order):
                continue
            hit = chosen[entry]
            found.append({
                'key': '|'.join(str(x) for x in (symbol, side, entry, hit.get('pattern'),
                                                 rows[entry].get('candle'))),
                'symbol': symbol,
                'side': side,
                'mode': mode,
                'entry_frame': entry,
                'pattern': hit.get('pattern'),
                'level': hit.get('level'),
                'stop': hit.get('stop'),
                'note': hit.get('note', ''),
                'candle': rows[entry].get('candle'),
                'steps': {tf: {'pattern': chosen[tf].get('pattern'),
                               'level': chosen[tf].get('level'),
                               'candle': rows[tf].get('candle')} for tf in order},
                'steps_on': len(order),
                'alignment': [tf for tf in order],
            })
    return found
