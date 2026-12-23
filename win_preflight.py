"""Windows preflight check for AYTRADES KEYLEVELS. Read-only: it never places an order.

    .venv-win\\Scripts\\python.exe win_preflight.py            setup check only
    .venv-win\\Scripts\\python.exe win_preflight.py --live     also one read-only MT5 scan

Prints one PASS / WARN / FAIL / SKIP line per check and exits 1 if any check FAILED.
The same file runs on macOS/Linux so it can be unit-tested off Windows: there the
Windows-only checks (WebView2, pythonnet, the MetaTrader5 bindings, terminal64.exe)
report SKIP and only the portable ones are evaluated.

--live uses app.connect(desk, once=True): the very scan `app.py --check` runs, which
never touches alert state and never reaches the order path (the auto-trader thread is
not started here).
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import struct
import sys

import link_status
import runtime_info

PASS, WARN, FAIL, SKIP = 'PASS', 'WARN', 'FAIL', 'SKIP'
MIN_PYTHON = (3, 10)
WEBVIEW2_CLIENT = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
WEBVIEW2_KEYS = (
    ('HKLM', r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_CLIENT),
    ('HKLM', r'SOFTWARE\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_CLIENT),
    ('HKCU', r'SOFTWARE\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_CLIENT),
)
PROGRAM_FILES = (r'C:\Program Files', r'C:\Program Files (x86)')


def found(module):
    """True when the module can be imported, without importing it."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def webview2_version():
    """Version string of the installed Edge WebView2 Runtime, or None."""
    if sys.platform != 'win32':
        return None
    try:
        import winreg
    except ImportError:
        return None
    for root, path in WEBVIEW2_KEYS:
        try:
            with winreg.OpenKey(getattr(winreg, root), path) as key:
                version = str(winreg.QueryValueEx(key, 'pv')[0]).strip()
            if version and version != '0.0.0.0':
                return version
        except (OSError, IndexError, ValueError):
            continue
    return None


def other_terminals():
    """terminal64.exe files sitting in a Program Files sub-folder (a hint for the operator)."""
    out = []
    if sys.platform != 'win32':
        return out
    for root in PROGRAM_FILES:
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    candidate = os.path.join(entry.path, 'terminal64.exe')
                    if entry.is_dir() and os.path.exists(candidate):
                        out.append(candidate)
        except OSError:
            continue
    return out


def checks():
    """Every row the report prints, as (status, label, detail)."""
    rows = []
    add = lambda status, label, detail: rows.append({'status': status, 'label': label, 'detail': detail})

    bits = struct.calcsize('P') * 8
    version = '%d.%d.%d' % sys.version_info[:3]
    ok = bits == 64 and sys.version_info >= MIN_PYTHON
    add(PASS if ok else FAIL, 'Python',
        '%s %d-bit%s' % (version, bits, '' if ok else ' - 64-bit Python %d.%d or newer is required' % MIN_PYTHON))

    windows = sys.platform == 'win32'
    add(PASS if windows else SKIP, 'Windows',
        '%s %s (%s)' % (platform.system(), platform.release(), platform.machine())
        + ('' if windows else ' - run this file on the Windows machine for the full check'))

    gui = runtime_info.webview_gui()
    add(PASS if found('webview') else FAIL, 'pywebview',
        'installed, WebView backend "%s"' % gui if found('webview')
        else 'missing - run: python -m pip install -r requirements.txt')
    if windows:
        add(PASS if found('clr') else FAIL, 'pythonnet',
            'installed (the Windows WebView2 bridge)' if found('clr')
            else 'missing - pywebview needs it on Windows: python -m pip install -r requirements.txt')
        version = webview2_version()
        add(PASS if version else FAIL, 'Edge WebView2 Runtime',
            'version %s' % version if version
            else 'not found - install "Microsoft Edge WebView2 Runtime" from microsoft.com/edge/webview2')
        add(PASS if found('MetaTrader5') else FAIL, 'MetaTrader5 package',
            'installed' if found('MetaTrader5')
            else 'missing - use 64-bit Python and run: python -m pip install -r requirements.txt')
        terminal = link_status.terminal_path()
        if terminal:
            add(PASS, 'terminal64.exe', terminal)
        else:
            extra = other_terminals()
            add(FAIL, 'terminal64.exe',
                'not found in the default folder%s - set AYTRADES_MT5_TERMINAL to the full path'
                % ('; found %s' % ', '.join(extra) if extra else ''))
    else:
        for label in ('pythonnet', 'Edge WebView2 Runtime', 'MetaTrader5 package', 'terminal64.exe'):
            add(SKIP, label, 'Windows only')

    probe = link_status.probe('auto')
    add(PASS if probe['ready'] else FAIL, 'MT5 transport',
        '%s (execution: %s)' % (probe['note'], probe['execution']['transport']))
    add(PASS if probe['execution']['transport'].startswith('Local') or not windows else WARN,
        'Order transport', probe['execution']['detail'])

    state = runtime_info.state_path()
    parent = state.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        writable = os.access(str(parent), os.W_OK)
    except OSError as exc:
        writable, parent = False, exc
    add(PASS if writable else FAIL, 'Settings file',
        '%s%s' % (state, '' if writable else ' - folder cannot be written'))
    return rows


def report(rows):
    print('AYTRADES KEYLEVELS - Windows preflight')
    for row in rows:
        print('  %-4s  %-22s %s' % (row['status'], row['label'], row['detail']))
    counts = {name: sum(r['status'] == name for r in rows) for name in (PASS, WARN, FAIL, SKIP)}
    print('Result: %d passed, %d warning(s), %d failed, %d skipped'
          % (counts[PASS], counts[WARN], counts[FAIL], counts[SKIP]))
    return counts[FAIL]


def live(mode):
    """One read-only MT5 scan, exactly what `app.py --check --connection <mode>` prints."""
    import asyncio
    import app
    desk = app.Desk()
    try:
        data = asyncio.run(app.connect(desk, once=True, mode=mode))
    except Exception as exc:
        return {'ok': False, 'error': app.root_error(exc)}
    frames = {tf: sum(r['frame'] == tf and r['candle'] is not None for r in data['signals']) for tf in app.FRAMES}
    return {'ok': data['status'] == 'Live', 'status': data['status'], 'transport': data['transport'],
            'account': bool(data['account']), 'equity': data['account'].get('equity'),
            'currency': data['account'].get('currency'), 'positions': len(data['positions']),
            'symbols': len(data['available']), 'frames': frames,
            'signals': sum(bool(r['hits']) for r in data['signals']), 'errors': data['errors']}


def main(argv=None):
    parser = argparse.ArgumentParser(description='AYTRADES KEYLEVELS - Windows preflight (read-only)')
    parser.add_argument('--live', action='store_true', help='also run one read-only MT5 scan')
    parser.add_argument('--connection', choices=('auto', 'local', 'mcp'),
                        default=os.environ.get('AYTRADES_MT5_CONNECTION', 'auto'))
    args = parser.parse_args(argv)
    failed = report(checks())
    if args.live:
        result = live(args.connection)
        print('\nRead-only MT5 scan:')
        print(json.dumps(result, ensure_ascii=False, indent=2))
        failed += 0 if result['ok'] else 1
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
