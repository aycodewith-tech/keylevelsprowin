"""Per-step alert filter and confirmation mode.

The scanner raises an alert whenever a closed candle produces a candidate. This module
lets the operator narrow that down step by step - exactly like the auto signal
generator does - by choosing which pattern names are allowed to alert on each
timeframe. Detection itself is NOT touched: the same candidates are computed, they are
only filtered before an alert is raised or a sound is played.

It also carries the same confirmation mode the auto signal generator uses:

  'single' - any switched-on step alerts on its own candidate (the original behaviour,
             narrowed per step by the ticked patterns when 'filter' is on).
  'multi'  - multi-step confirmation: an alert only rings when every switched-on step
             confirms, in order (first step first, exactly like auto_signal.evaluate),
             in the same direction as the entry step.

Pure functions: no I/O, no threads, no orders.
"""
import auto_signal

MODES = auto_signal.MODES
SINGLE = auto_signal.SINGLE
MULTI = auto_signal.MULTI


def options(frame):
    """Every pattern name that step can produce."""
    return auto_signal.options(frame)


def defaults(frames):
    """Filter off (every pattern alerts, the original behaviour) with every box ticked."""
    frames = list(frames)
    return {'filter': False, 'mode': SINGLE, 'requirements': {tf: options(tf) for tf in frames}}


def cleaned(raw, frames, base=None):
    """Validate an incoming alert-filter setting field by field, never raising."""
    frames = list(frames)
    start = defaults(frames) if base is None else (base or {})
    old = start.get('requirements') or {}
    out = {'filter': bool(start.get('filter')),
           'mode': start.get('mode') if start.get('mode') in MODES else SINGLE,
           'requirements': {}}
    for tf in frames:
        kept = old.get(tf)
        if isinstance(kept, (list, tuple)):
            wanted = {str(x) for x in kept}
            out['requirements'][tf] = [name for name in options(tf) if name in wanted]
        else:
            out['requirements'][tf] = options(tf)
    raw = raw if isinstance(raw, dict) else {}
    if 'filter' in raw:
        out['filter'] = bool(raw['filter'])
    if raw.get('mode') in MODES:
        out['mode'] = raw['mode']
    req = raw.get('requirements')
    if isinstance(req, dict):
        for tf in frames:
            if tf in req and isinstance(req[tf], (list, tuple)):
                wanted = {str(x) for x in req[tf]}
                out['requirements'][tf] = [name for name in options(tf) if name in wanted]
    return out


def allows(rule, frame, hit):
    """True when this candidate may raise an alert under the operator's settings."""
    rule = rule if isinstance(rule, dict) else {}
    if not rule.get('filter'):
        return True
    allowed = (rule.get('requirements') or {}).get(frame)
    if allowed is None:
        return True
    return hit.get('pattern') in set(allowed)


def select(rule, frame, hits):
    """The candidates of one step that are allowed to alert."""
    return [h for h in (hits or []) if allows(rule, frame, h)]


def rule_for_confirmation(rule, frames):
    """The confirmation spec a multi-step alert runs.

    With the pattern filter on, each step only confirms through its ticked patterns;
    with it off every pattern counts (so the mode alone decides).
    """
    rule = rule if isinstance(rule, dict) else {}
    req = rule.get('requirements') or {}
    if not rule.get('filter'):
        req = {tf: options(tf) for tf in frames}
    return {'mode': MULTI, 'requirements': req}


def confirmed(rule, settings, frames, signals):
    """Multi-step confirmation for alerts: the chains confirmed right now.

    Returns [] in single-step mode, where every step alerts on its own candidate.
    The chain is the same one the auto signal generator uses: switched-on steps,
    highest timeframe first, the first step required before the next one can confirm.
    """
    rule = rule if isinstance(rule, dict) else {}
    if rule.get('mode') != MULTI:
        return []
    return auto_signal.evaluate(signals, settings, frames, rule=rule_for_confirmation(rule, frames))
