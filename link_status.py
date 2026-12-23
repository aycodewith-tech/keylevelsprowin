"""MetaTrader 5 link diagnostics for the Connection panel.

Read-only: it only looks at what is installed / configured on this machine so the
dashboard can tell the operator which of the two transports will be used and why.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys

from runtime_info import connection_order

MODES = ('auto', 'local', 'mcp')
ARIA_HOME = Path(os.environ.get('ARIA_HOME', str(Path.home() / '.aria')))
MCP_FILE = ARIA_HOME / 'mcp_servers.json'


def terminal_path():
    for candidate in (os.environ.get('AYTRADES_MT5_TERMINAL'),
                      os.environ.get('MT5_PATH'),
                      r'C:\Program Files\MetaTrader 5\terminal64.exe'):
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def mcp_entry(path=None):
    """The enabled MetaTrader entry of the ARIA MCP config, or why there is none."""
    file = Path(path) if path else MCP_FILE
    try:
        data = json.loads(file.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return None, 'No ARIA MCP config at %s' % file
    except (OSError, ValueError) as exc:
        return None, 'Cannot read %s: %s' % (file, exc)
    entries = data.get('servers', data.get('mcpServers', {}))
    if isinstance(entries, dict):
        entries = [dict(v, name=k) for k, v in entries.items()]
    found = next((x for x in entries if isinstance(x, dict)
                  and str(x.get('name', '')).lower() == 'metatrader'), None)
    if found is None:
        return None, 'No "metatrader" entry in %s' % file
    if not found.get('enabled', True):
        return None, 'The "metatrader" MCP entry is disabled in %s' % file
    if not found.get('command'):
        return None, 'The "metatrader" MCP entry has no command'
    return found, ''


def local_entry():
    """Can this Python drive the terminal directly?"""
    info = {'bindings': False, 'terminal': terminal_path(), 'usable': False, 'reason': ''}
    if sys.platform != 'win32':
        info['reason'] = 'Direct terminal access is Windows only; use the MCP transport here.'
        return info
    try:
        info['bindings'] = importlib.util.find_spec('MetaTrader5') is not None
    except (ImportError, ValueError):
        info['bindings'] = False
    if not info['bindings']:
        info['reason'] = 'The MetaTrader5 python package is not installed for this interpreter.'
    elif not info['terminal']:
        info['reason'] = 'terminal64.exe was not found; set AYTRADES_MT5_TERMINAL to its path.'
    else:
        info['usable'] = True
        info['reason'] = 'Ready: MetaTrader5 bindings and terminal64.exe found.'
    return info


def execution_link():
    """Which transport orders, Enter now and View chart use (same switch as tickets.mt5_link)."""
    if sys.platform != 'win32' or os.environ.get('AYTRADES_MT5_EXEC', '').strip().lower() == 'mcp':
        return {'transport': 'ARIA MCP',
                'detail': 'Orders, Enter now and View chart run over the metatrader MCP server '
                          '(place_market_order, then modify_position for SL/TP).'}
    return {'transport': 'Local MT5',
            'detail': 'Orders, Enter now and View chart use the local MetaTrader5 python bindings.'}


def probe(mode='auto'):
    """Everything the Connection panel shows."""
    mode = mode if mode in MODES else 'auto'
    local = local_entry()
    entry, why = mcp_entry()
    mcp = {
        'configured': entry is not None,
        'command': (entry or {}).get('command'),
        'args': len((entry or {}).get('args') or []),
        'config_file': str(MCP_FILE),
        'reason': why or ('Ready: %s' % (entry or {}).get('command')),
    }
    order = list(connection_order(mode))
    usable = {'local': local['usable'], 'mcp': mcp['configured']}
    return {
        'mode': mode,
        'order': order,
        'platform': sys.platform,
        'local': local,
        'mcp': mcp,
        'usable': usable,
        'execution': execution_link(),
        'ready': any(usable[x] for x in order),
        'note': ('; '.join('%s: %s' % (k, 'ready' if usable[k] else 'not available')
                           for k in order)) or 'No transport available',
    }
