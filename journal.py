"""Journal: winrate and account statistics computed from the MT5 deal history.

Read-only and pure: it takes the deal rows the scanner already fetched
(app.collect -> data['deals']), the trades this dashboard sent (desk.trades) and
the account snapshot, and returns the numbers shown on the Journal tab.
It never places, modifies or closes anything.
"""
import math
import time


def num(value, default=0.0):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _kind(row, key):
    """Deal 'type'/'entry' come back as '0', '1', 0 or 1.0 depending on the transport."""
    raw = row.get(key)
    if raw is None or raw == '':
        return None
    try:
        return str(int(float(raw)))
    except (TypeError, ValueError):
        return str(raw).strip().lower()


def closed_deals(deals):
    """Deals that closed a position, as (row, net) pairs.

    MT5 marks a closing deal with entry=1 (DEAL_ENTRY_OUT). The local adapter does not
    return the entry column, so there a buy/sell deal with a non-zero profit stands in.
    """
    out = []
    for row in deals or []:
        if not isinstance(row, dict):
            continue
        if _kind(row, 'type') not in ('0', '1'):
            continue                      # balance, credit, charge ... not trades
        entry = _kind(row, 'entry')
        profit = num(row.get('profit'))
        if entry is not None and entry != '1':
            continue
        if entry is None and profit == 0:
            continue
        net = profit + num(row.get('commission')) + num(row.get('swap')) + num(row.get('fee'))
        out.append((row, net))
    return out


def _ratio(top, bottom):
    if not bottom:
        return None
    return round(top / bottom, 2)


def _bucket(rows):
    wins = [n for _, n in rows if n > 0]
    losses = [n for _, n in rows if n < 0]
    count = len(rows)
    return {
        'trades': count,
        'wins': len(wins),
        'losses': len(losses),
        'flat': count - len(wins) - len(losses),
        'winrate': round(100.0 * len(wins) / count, 1) if count else None,
        'net': round(sum(n for _, n in rows), 2),
    }


def summarize(deals, trades=None, account=None, ledger=None, now=None):
    """Winrate plus account details. Every field is safe to render as-is."""
    now = time.time() if now is None else now
    rows = closed_deals(deals)
    nets = [n for _, n in rows]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    count = len(nets)
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    net = sum(nets)

    by_symbol, by_day = {}, {}
    for row, value in rows:
        symbol = str(row.get('symbol') or '').strip() or '(no symbol)'
        by_symbol.setdefault(symbol, []).append((row, value))
        day = str(row.get('time') or '')[:10] or '(unknown)'
        by_day.setdefault(day, []).append((row, value))

    best = max(rows, key=lambda item: item[1]) if rows else None
    worst = min(rows, key=lambda item: item[1]) if rows else None

    account = account if isinstance(account, dict) else {}
    ledger = ledger if isinstance(ledger, dict) else {}
    equity = num(account.get('equity'))
    balance = num(account.get('balance'))
    peak = num(ledger.get('peak_equity'))
    day_start = num(ledger.get('day_start_equity'))
    drawdown = ((peak - equity) / peak * 100.0) if (peak > 0 and equity > 0) else None
    day_change = ((equity - day_start) / day_start * 100.0) if (day_start > 0 and equity > 0) else None

    return {
        'closed': count,
        'wins': len(wins),
        'losses': len(losses),
        'flat': count - len(wins) - len(losses),
        'winrate': round(100.0 * len(wins) / count, 1) if count else None,
        'gross_profit': round(gross_profit, 2),
        'gross_loss': round(gross_loss, 2),
        'net': round(net, 2),
        'profit_factor': round(gross_profit / gross_loss, 2) if gross_loss else None,
        'average_win': round(gross_profit / len(wins), 2) if wins else None,
        'average_loss': round(gross_loss / len(losses), 2) if losses else None,
        'expectancy': round(net / count, 2) if count else None,
        'largest_win': round(max(wins), 2) if wins else None,
        'largest_loss': round(min(losses), 2) if losses else None,
        'best_trade': ({'symbol': best[0].get('symbol'), 'time': best[0].get('time'),
                        'net': round(best[1], 2)} if best else None),
        'worst_trade': ({'symbol': worst[0].get('symbol'), 'time': worst[0].get('time'),
                         'net': round(worst[1], 2)} if worst else None),
        'by_symbol': [dict(_bucket(v), symbol=k) for k, v in
                      sorted(by_symbol.items(), key=lambda kv: -sum(n for _, n in kv[1]))],
        'by_day': [dict(_bucket(v), day=k) for k, v in sorted(by_day.items(), reverse=True)],
        'account': dict(account),
        'account_detail': {
            'balance': round(balance, 2), 'equity': round(equity, 2),
            'floating': round(num(account.get('profit')), 2),
            'free_margin': round(num(account.get('free_margin')), 2),
            'margin_level': num(account.get('margin_level')),
            'leverage': account.get('leverage'), 'currency': account.get('currency'),
            'account_type': account.get('account_type'), 'login': account.get('login'),
            'server': account.get('server'), 'name': account.get('name'),
        },
        'risk': {
            'peak_equity': round(peak, 2) if peak else None,
            'drawdown_from_peak_pct': round(drawdown, 2) if drawdown is not None else None,
            'day_start_equity': round(day_start, 2) if day_start else None,
            'day_change_pct': round(day_change, 2) if day_change is not None else None,
            'trades_today': len([t for t in (ledger.get('times') or [])
                                 if isinstance(t, (int, float)) and now - t < 86400]),
        },
        'sent': len(trades or []),
        'sent_verified': len([t for t in (trades or []) if isinstance(t, dict) and t.get('verified')]),
        'currency': account.get('currency') or '',
        'updated': int(now),
    }
