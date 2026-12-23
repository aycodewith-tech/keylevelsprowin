"""End-to-end proof of the Windows path: the local MetaTrader5 bindings, no MCP.

This Mac cannot run the Windows terminal, so the ONLY fake object here is the
MetaTrader5 module itself, speaking the official bindings API. Everything above it is
the real code the Windows build runs:

    app.connect(mode='local') -> LocalMT5 adapter -> app.collect -> app.detect
        -> Desk.auto_cycle -> auto_signal.evaluate -> tickets.order_ticket
        -> trading.build -> execution.gate -> execution.send -> order_send

so the scan, the signal, the ticket maths, the account gate, the order and the
stop-loss/take-profit verification are all exercised as Windows would run them.
"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

import app
import manual
import tickets
import trading
import win_preflight

SYMBOL = 'Volatility 75 Index'
EQUITY = 10000.0
BID, ASK = 102.90, 103.10
SWEEP = 'Candle high/low sweep'
# The last two synthetic candles: the close sweeps the previous low (99.0) and closes
# back above it (103.0), so app.detect reports a bullish 'Candle high/low sweep' whose
# structural stop is the sweep wick (97.0).
STOP, LEVEL = 97.0, 99.0

Account = namedtuple('Account', 'login balance equity currency')
Position = namedtuple('Position', 'symbol ticket type volume price_open sl tp profit')
Sym = namedtuple('Sym', 'name')
Info = namedtuple('Info', 'select digits point trade_tick_size trade_tick_value volume_min '
                          'volume_max volume_step trade_stops_level spread')
Tick = namedtuple('Tick', 'time bid ask')
Check = namedtuple('Check', 'retcode comment')
Result = namedtuple('Result', 'retcode order deal price comment')


def candles(step, count, now):
    """Flat history plus the two crafted candles above; the last bar is already closed."""
    out = []
    for i in range(count):
        if i == count - 2:
            o, h, l, c = 100.0, 105.0, 99.0, 102.0
        elif i == count - 1:
            o, h, l, c = 102.0, 104.0, 97.0, 103.0
        else:
            o, h, l, c = 100.0, 100.5, 99.5, 100.0
        out.append({'time': int(now - (count - i) * step), 'open': o, 'high': h, 'low': l, 'close': c})
    return out


class FakeMT5:
    """The official MetaTrader5 bindings surface, in memory."""

    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    TRADE_RETCODE_DONE = 10009

    def __init__(self, now=None):
        self.now = now or time.time()
        self.positions = []
        self.sent = []
        self.checks = []
        self.init = []
        self.shutdowns = 0
        self.ticket = 500001
        for tf, seconds in app.FRAMES.items():
            setattr(self, 'TIMEFRAME_' + tf, seconds)

    def initialize(self, *args, **kwargs):
        self.init.append((args, kwargs))
        return True

    def shutdown(self):
        self.shutdowns += 1

    def last_error(self):
        return (0, 'ok')

    def account_info(self):
        return Account(12345678, EQUITY, EQUITY, 'USD')

    def positions_get(self):
        return tuple(self.positions)

    def orders_get(self):
        return ()

    def history_deals_get(self, start, end, **kwargs):
        return ()

    def symbols_get(self, group=None):
        return (Sym(SYMBOL),)

    def symbol_info(self, symbol):
        return Info(True, 2, 0.01, 0.01, 0.1, 0.01, 100.0, 0.01, 0, 0)

    def symbol_select(self, symbol, on=True):
        return True

    def symbol_info_tick(self, symbol):
        return Tick(int(self.now), BID, ASK)

    def copy_rates_from_pos(self, symbol, frame, offset, count):
        return candles(frame, count, self.now)

    def order_check(self, request):
        self.checks.append(dict(request))
        return Check(0, 'done')

    def order_send(self, request):
        self.sent.append(dict(request))
        self.ticket += 1
        self.positions.append(Position(request['symbol'], self.ticket, request['type'],
                                       request['volume'], request['price'], request['sl'],
                                       request['tp'], 0.0))
        return Result(self.TRADE_RETCODE_DONE, self.ticket, self.ticket, request['price'], 'done')


class WindowsEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.terminal = str(Path(self.tmp.name) / 'terminal64.exe')
        Path(self.terminal).write_bytes(b'MZ')        # stands in for the real terminal64.exe
        self.mt5 = FakeMT5()
        env = patch.dict(os.environ, {'AYTRADES_MT5_TERMINAL': self.terminal, 'AYTRADES_MT5_EXEC': ''})
        env.start()
        self.addCleanup(env.stop)

    def windows(self):
        """Report this process as Windows and hand out the fake bindings."""
        return patch.multiple(sys, platform='win32'), patch.dict(sys.modules, MetaTrader5=self.mt5)

    def desk(self):
        return app.Desk(Path(self.tmp.name) / 'state.json')

    def scan(self, desk):
        win, mods = self.windows()
        with win, mods:
            return asyncio.run(app.connect(desk, once=True, mode='local'))

    def test_1_the_scan_reads_every_timeframe_through_the_local_terminal(self):
        desk = self.desk()
        desk.update_settings([SYMBOL], 60)
        data = self.scan(desk)
        self.assertEqual(data['status'], 'Live')
        self.assertEqual(data['transport'], 'Local MT5')
        self.assertEqual(data['errors'], [])
        self.assertEqual(float(data['account']['equity']), EQUITY)
        self.assertEqual(data['available'], [SYMBOL])
        self.assertEqual([(r['frame'], r['candle']) for r in data['signals']],
                         [(tf, int(self.mt5.now - app.FRAMES[tf])) for tf in app.FRAMES])
        self.assertEqual([r['frame'] for r in data['signals'] if r['hits']].count('H1'), 1)
        hit = next(h for r in data['signals'] if r['frame'] == 'H1' for h in r['hits'] if h['pattern'] == SWEEP)
        self.assertEqual((hit['side'], hit['level'], hit['stop']), ('bullish', LEVEL, STOP))
        self.assertEqual(self.mt5.init[0], ((self.terminal,), {'timeout': 12000}))
        self.assertEqual(self.mt5.shutdowns, 1)

    def test_2_one_step_is_enough_and_the_auto_trade_sends_a_real_order(self):
        desk = self.desk()
        bridge = app.Bridge(desk)
        desk.update_settings([SYMBOL], 60)
        for tf in app.FRAMES:
            bridge.step(tf, tf == 'H1')                     # exactly ONE step switched on
        self.scan(desk)
        out = bridge.auto_settings({'enabled': True, 'entry': 'H1', 'mode': 'single', 'auto_trade': True,
                                    'lots': 0.01, 'size_mode': 'lots',
                                    'requirements': {'H1': [SWEEP]}})
        self.assertEqual(out['auto']['mode'], 'single')
        self.assertEqual(desk.auto_view()['blocked'], [])
        win, mods = self.windows()
        with win, mods:
            found = desk.auto_cycle()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['pattern'], SWEEP)
        self.assertEqual(found[0]['entry_frame'], 'H1')

        self.assertEqual(len(self.mt5.checks), 1)           # order_check proved the request first
        self.assertEqual(len(self.mt5.sent), 1)             # exactly one order reached the terminal
        req = self.mt5.sent[0]
        self.assertEqual(req['action'], self.mt5.TRADE_ACTION_DEAL)
        self.assertEqual(req['symbol'], SYMBOL)
        self.assertEqual(req['type'], self.mt5.ORDER_TYPE_BUY)
        self.assertEqual(req['volume'], 0.01)
        self.assertEqual(req['price'], ASK)                 # bullish ticket buys at the ask
        self.assertEqual(req['sl'], STOP)
        self.assertAlmostEqual(req['tp'], round(ASK + 3.0 * (ASK - STOP), 2), places=2)
        self.assertEqual(req['magic'], trading.MAGIC)
        self.assertEqual(req['comment'], 'AYTRADES KEYLEVELS')
        self.assertEqual(req['type_filling'], self.mt5.ORDER_FILLING_IOC)

        trade = desk.trades[0]
        self.assertTrue(trade['verified'])                  # SL and TP found on the live position
        self.assertEqual((trade['symbol'], trade['side'], trade['lots']), (SYMBOL, 'BUY', 0.01))
        self.assertEqual(trade['sl'], STOP)
        self.assertTrue(desk.auto_log[0]['ok'])
        self.assertEqual(desk.auto_log[0]['ticket'], trade['ticket'])
        self.assertEqual(self.mt5.init[-1][0][0], self.terminal)   # order link used the same terminal

        with win, mods:                                     # the same signal is never sent twice
            desk.auto_cycle()
        self.assertEqual(len(self.mt5.sent), 1)

    def test_3_the_account_gate_still_blocks_a_second_position(self):
        desk = self.desk()
        bridge = app.Bridge(desk)
        desk.update_settings([SYMBOL], 60)
        for tf in app.FRAMES:
            bridge.step(tf, tf == 'H1')
        self.scan(desk)
        bridge.auto_settings({'enabled': True, 'entry': 'H1', 'mode': 'single', 'auto_trade': True,
                              'lots': 0.01, 'size_mode': 'lots', 'requirements': {'H1': [SWEEP]}})
        win, mods = self.windows()
        with win, mods:
            desk.auto_cycle()
            self.assertEqual(len(self.mt5.sent), 1)
            ticket = tickets.order_ticket(desk, SYMBOL, 'H1', SWEEP, 'bullish', 0.01, send=True)
        self.assertFalse(ticket['ok'])
        self.assertTrue(any('open position' in reason for reason in ticket['reasons']), ticket['reasons'])
        self.assertEqual(len(self.mt5.sent), 1)

    def test_4_manual_enter_now_uses_the_same_local_link(self):
        desk = self.desk()
        win, mods = self.windows()
        with win, mods:
            out = manual.order(desk, SYMBOL, 'BUY', 0.01, STOP, round(ASK + 3.0 * (ASK - STOP), 2), send=True)
        self.assertTrue(out['ok'], out['reasons'])
        self.assertEqual(len(self.mt5.sent), 1)
        self.assertEqual(self.mt5.sent[0]['sl'], STOP)
        self.assertTrue(desk.trades[0]['verified'])

    def test_5_view_chart_and_chart_tab_render_from_the_local_terminal(self):
        desk = self.desk()
        bridge = app.Bridge(desk)
        win, mods = self.windows()
        with win, mods:
            image = bridge.chart_image(SYMBOL, 'H1')
            series = bridge.chart_series(SYMBOL, 'H1', 60)
        self.assertTrue(image['ok'], image.get('error'))
        self.assertTrue(image['image'].startswith('data:image/png;base64,'))
        self.assertGreaterEqual(image['bars'], 12)
        self.assertTrue(series['ok'], series.get('error'))
        self.assertEqual(len(series['bars']), 60)
        self.assertEqual(series['bars'][-1][4], 103.0)      # the crafted close
        self.assertEqual(series['digits'], 2)

    def test_6_the_order_link_follows_the_configured_terminal_even_before_a_scan(self):
        win, mods = self.windows()
        with win, mods:
            link = tickets.mt5_link()
        self.assertIs(link, self.mt5)
        self.assertEqual(self.mt5.init[-1], ((self.terminal,), {'timeout': 12000}))

    def test_7_windows_preflight_reports_a_ready_machine(self):
        registry = type('FakeWinReg', (), {
            'HKLM': 'HKLM', 'HKCU': 'HKCU',
            'OpenKey': staticmethod(lambda root, path: type('Key', (), {
                '__enter__': lambda self: self, '__exit__': lambda self, *a: False})()),
            'QueryValueEx': staticmethod(lambda key, name: ('124.0.2478.67', 1)),
        })
        probe = {'ready': True, 'note': 'local: ready; mcp: not available',
                 'execution': {'transport': 'Local MT5', 'detail': 'local MetaTrader5 bindings'}}
        with patch.multiple(sys, platform='win32'), \
                patch.dict(sys.modules, {'winreg': registry, 'MetaTrader5': self.mt5, 'clr': object()}), \
                patch.object(win_preflight, 'found', lambda module: True), \
                patch.object(win_preflight.link_status, 'terminal_path', lambda: self.terminal), \
                patch.object(win_preflight.link_status, 'probe', lambda mode='auto': probe), \
                patch.object(win_preflight.runtime_info, 'webview_gui', lambda: 'edgechromium'), \
                patch.object(win_preflight.runtime_info, 'state_path',
                             lambda: Path(self.tmp.name) / 'state.json'):
            rows = win_preflight.checks()
        failed = [r for r in rows if r['status'] == win_preflight.FAIL]
        self.assertEqual(failed, [], failed)
        statuses = {r['label']: r['status'] for r in rows}
        self.assertEqual(statuses['Edge WebView2 Runtime'], win_preflight.PASS)
        self.assertEqual(statuses['terminal64.exe'], win_preflight.PASS)
        self.assertEqual(statuses['MetaTrader5 package'], win_preflight.PASS)
        self.assertEqual(statuses['pythonnet'], win_preflight.PASS)


if __name__ == '__main__':
    unittest.main()
