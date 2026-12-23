import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
import auto_signal
import journal
import link_status


def row(symbol, frame, hits, candle=100, **extra):
    return dict(symbol=symbol, frame=frame, candle=candle, hits=hits, **extra)


def hit(pattern, side, level=1.0, stop=0.5):
    return dict(pattern=pattern, side=side, level=level, stop=stop)


M1_SETUP = 'CHoCH + inducement ' + auto_signal.ARROW + ' order block'


def full_rows(symbol, side='bullish', pattern='FVG retest'):
    """One row per step, the way app.collect() always returns them (M1 has its own names)."""
    return [row(symbol, tf, [hit(M1_SETUP if tf == 'M1' else pattern, side)]) for tf in app.FRAMES]


class AutoSignalTests(unittest.TestCase):
    def settings(self, **auto):
        out = {'steps': {tf: True for tf in app.FRAMES}, 'auto': auto_signal.defaults(app.FRAMES)}
        out['auto'].update(auto)
        return out

    def test_defaults_are_off_and_accept_every_pattern(self):
        d = auto_signal.defaults(app.FRAMES)
        self.assertFalse(d['enabled'])
        self.assertFalse(d['auto_trade'])
        self.assertEqual(d['lots'], 0.0)
        self.assertEqual(d['entry'], 'M1')
        self.assertEqual(d['requirements']['H1'], auto_signal.GENERIC)
        self.assertEqual(d['requirements']['M1'], auto_signal.M1_OPTIONS)
        self.assertNotEqual(auto_signal.options('M1'), auto_signal.options('H1'))

    def test_cleaned_clamps_and_keeps_shape(self):
        out = auto_signal.cleaned({'enabled': 1, 'auto_trade': 'yes', 'lots': 999, 'entry': 'H4',
                                   'requirements': {'H1': ['CRT', 'nonsense'], 'M1': []}}, app.FRAMES)
        self.assertTrue(out['enabled'] and out['auto_trade'])
        self.assertEqual(out['lots'], auto_signal.MAX_LOT)
        self.assertEqual(out['entry'], 'H4')
        self.assertEqual(out['requirements']['H1'], ['CRT'])
        self.assertEqual(out['requirements']['M1'], [])       # emptied step stays emptied, never re-ticked
        self.assertEqual(auto_signal.defaults(app.FRAMES)['size_mode'], 'lots')
        bad = auto_signal.cleaned({'entry': 'nope', 'lots': 'abc'}, app.FRAMES, out)
        self.assertEqual(bad['entry'], 'H4')
        self.assertEqual(bad['lots'], out['lots'])

    def test_needs_every_step_same_side_and_the_entry_step(self):
        s = self.settings(enabled=True, entry='H1', mode='multi')
        signals = full_rows('V75', pattern='FVG retest')
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['symbol'], 'V75')
        self.assertEqual(out[0]['entry_frame'], 'H1')
        self.assertEqual(out[0]['pattern'], 'FVG retest')
        self.assertEqual(out[0]['steps_on'], len(app.FRAMES))
        self.assertEqual(set(out[0]['steps']), set(app.FRAMES))
        self.assertEqual(out[0]['mode'], 'multi')
        # opposite direction on one step -> no signal
        flipped = [r if r['frame'] != 'H1' else row('V75', 'H1', [hit('CRT', 'bearish')]) for r in signals]
        self.assertEqual(auto_signal.evaluate(flipped, s, app.FRAMES), [])
        # a missing row (that step has no candle yet) blocks the symbol too
        missing = [r for r in signals if r['frame'] != 'M5']
        self.assertEqual(auto_signal.evaluate(missing, s, app.FRAMES), [])
        # the M1 step only accepts its own setup names
        wrong_m1 = [r if r['frame'] != 'M1' else row('V75', 'M1', [hit('CRT', 'bullish')]) for r in signals]
        self.assertEqual(auto_signal.evaluate(wrong_m1, s, app.FRAMES), [])

    def test_requirement_filter_and_switching_a_step_off(self):
        s = self.settings(enabled=True, entry='M1', mode='multi')
        m1 = 'CHoCH + inducement ' + auto_signal.ARROW + ' order block'
        signals = [row('Boom 550', tf, [hit('FVG retest', 'bullish')]) for tf in app.FRAMES if tf != 'M1']
        signals.append(row('Boom 550', 'M1', [hit(m1, 'bullish')]))
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)
        # ask the M1 step for a breaker-block setup only -> the order-block hit no longer counts
        s['auto']['requirements']['M1'] = ['MSS + inducement ' + auto_signal.ARROW + ' breaker block']
        self.assertEqual(auto_signal.evaluate(signals, s, app.FRAMES), [])
        # switching the M1 step off removes it from the alignment entirely
        s['auto']['requirements']['M1'] = auto_signal.M1_OPTIONS
        s['steps']['M1'] = False
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)          # the saved entry step is off -> the first
        self.assertEqual(out[0]['entry_frame'], 'D1')          # switched-on step takes over
        s['auto']['entry'] = 'H1'
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['entry_frame'], 'H1')
        self.assertEqual(out[0]['steps_on'], len(app.FRAMES) - 1)
        # a skipped or errored row blocks that symbol
        signals[0] = row('Boom 550', 'D1', [hit('FVG retest', 'bullish')], skipped=True)
        self.assertEqual(auto_signal.evaluate(signals, s, app.FRAMES), [])


    def test_single_step_mode_trades_on_the_entry_step_alone(self):
        s = self.settings(enabled=True, entry='H1')            # the default mode is single step
        self.assertEqual(s['auto']['mode'], auto_signal.SINGLE)
        # only H1 has a candidate: every other step is silent, missing or switched off
        signals = [row('V75', 'H1', [hit('CRT', 'bullish')])]
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['entry_frame'], 'H1')
        self.assertEqual(out[0]['pattern'], 'CRT')
        self.assertEqual(out[0]['steps_on'], 1)
        self.assertEqual(out[0]['alignment'], ['H1'])
        self.assertEqual(out[0]['mode'], 'single')
        # an emptied requirement list on any other step no longer blocks the trade
        s['auto']['requirements']['D1'] = []
        s['auto']['requirements']['M15'] = []
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)
        # ...but an emptied list on the entry step itself still accepts nothing
        s['auto']['requirements']['H1'] = []
        self.assertEqual(auto_signal.evaluate(signals, s, app.FRAMES), [])
        s['auto']['requirements']['H1'] = ['CRT']
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)
        # a skipped or errored scan on another step does not block it either
        signals.append(row('V75', 'D1', [hit('FVG retest', 'bullish')], skipped=True))
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)

    def test_a_single_switched_on_step_is_enough_even_when_the_entry_is_off(self):
        s = self.settings(enabled=True, entry='M1')
        s['steps'] = {tf: tf == 'H4' for tf in app.FRAMES}
        signals = [row('V75', 'H4', [hit('FVG retest', 'bearish')])]
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['entry_frame'], 'H4')      # falls back to the only step on
        self.assertEqual(out[0]['side'], 'bearish')
        self.assertEqual(auto_signal.entry_step(s, app.FRAMES), 'H4')
        s['steps'] = {tf: False for tf in app.FRAMES}      # nothing switched on -> nothing fires
        self.assertIsNone(auto_signal.entry_step(s, app.FRAMES))
        self.assertEqual(auto_signal.evaluate(signals, s, app.FRAMES), [])

    def test_multi_step_confirmation_requires_the_first_step_before_the_next(self):
        s = self.settings(enabled=True, entry='M1', mode='multi')
        signals = full_rows('V75', pattern='FVG retest')
        out = auto_signal.evaluate(signals, s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['alignment'], list(app.FRAMES))   # D1 first, M1 last
        self.assertEqual(out[0]['steps_on'], len(app.FRAMES))
        # the first step does not confirm -> the chain stops there and nothing fires
        first_blank = [r if r['frame'] != 'D1' else row('V75', 'D1', []) for r in signals]
        self.assertEqual(auto_signal.evaluate(first_blank, s, app.FRAMES), [])
        # the first step points the other way -> nothing fires either
        first_flip = [r if r['frame'] != 'D1' else row('V75', 'D1', [hit('FVG retest', 'bearish')]) for r in signals]
        self.assertEqual(auto_signal.evaluate(first_flip, s, app.FRAMES), [])
        # a middle step breaks the chain -> nothing fires
        mid_blank = [r if r['frame'] != 'H1' else row('V75', 'H1', []) for r in signals]
        self.assertEqual(auto_signal.evaluate(mid_blank, s, app.FRAMES), [])
        # the entry step missing -> nothing fires
        no_entry = [r for r in signals if r['frame'] != 'M1']
        self.assertEqual(auto_signal.evaluate(no_entry, s, app.FRAMES), [])
        # with the first step switched off the chain starts at the next switched-on step
        s['steps']['D1'] = False
        out = auto_signal.evaluate([r for r in signals if r['frame'] != 'D1'], s, app.FRAMES)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['alignment'][0], 'H8')
        self.assertEqual(out[0]['steps_on'], len(app.FRAMES) - 1)
        # single step with the same ticked-shut D1 fires anyway
        s['steps']['D1'] = True
        s['auto']['requirements']['D1'] = []
        self.assertEqual(auto_signal.evaluate(no_entry, s, app.FRAMES), [])
        s['auto']['mode'] = 'single'
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)

    def test_mode_is_validated_and_kept(self):
        self.assertEqual(auto_signal.defaults(app.FRAMES)['mode'], 'single')
        self.assertEqual(auto_signal.cleaned({'mode': 'multi'}, app.FRAMES)['mode'], 'multi')
        self.assertEqual(auto_signal.cleaned({'mode': 'nonsense'}, app.FRAMES)['mode'], 'single')
        self.assertEqual(auto_signal.cleaned({}, app.FRAMES, {'mode': 'multi'})['mode'], 'multi')
        self.assertEqual(auto_signal.cleaned({'mode': 'single'}, app.FRAMES, {'mode': 'multi'})['mode'], 'single')

    def test_emptied_step_is_kept_and_blocks_the_auto_signal(self):
        emptied = auto_signal.cleaned({'requirements': {'H4': []}}, app.FRAMES)
        self.assertEqual(emptied['requirements']['H4'], [])
        again = auto_signal.cleaned({}, app.FRAMES, emptied)          # the save round-trip must not re-tick it
        self.assertEqual(again['requirements']['H4'], [])
        s = self.settings(enabled=True, entry='H1', mode='multi', requirements=again['requirements'])
        signals = full_rows('V75', pattern='FVG retest')
        self.assertEqual(auto_signal.evaluate(signals, s, app.FRAMES), [])   # H4 empty -> nothing can fire
        s['auto']['requirements']['H4'] = auto_signal.GENERIC                # tick a box again -> fires
        self.assertEqual(len(auto_signal.evaluate(signals, s, app.FRAMES)), 1)

    def test_size_mode_is_validated(self):
        self.assertEqual(auto_signal.cleaned({'size_mode': 'risk'}, app.FRAMES)['size_mode'], 'risk')
        self.assertEqual(auto_signal.cleaned({'size_mode': 'nonsense'}, app.FRAMES)['size_mode'], 'lots')
        self.assertEqual(auto_signal.cleaned({}, app.FRAMES, {'size_mode': 'risk'})['size_mode'], 'risk')


class JournalTests(unittest.TestCase):
    deals = [
        {'time': '2026-12-18 11:54:47', 'symbol': 'Volatility 10 Index', 'type': '1', 'entry': '0',
         'volume': '9.11', 'price': '4928', 'profit': '0.0', 'commission': '0', 'swap': '0', 'fee': '0'},
        {'time': '2026-12-18 11:55:30', 'symbol': 'Volatility 10 Index', 'type': '0', 'entry': '1',
         'volume': '9.11', 'price': '4929', 'profit': '10.0', 'commission': '-0.5', 'swap': '0', 'fee': '0'},
        {'time': '2026-12-18 12:00:00', 'symbol': 'Volatility 75 Index', 'type': '1', 'entry': '1',
         'volume': '0.1', 'price': '40000', 'profit': '-4.0', 'commission': '0', 'swap': '-0.25', 'fee': '0'},
        {'time': '2026-12-18 12:05:00', 'symbol': 'Volatility 75 Index', 'type': '0', 'entry': '1',
         'volume': '0.1', 'price': '40010', 'profit': '6.0', 'commission': '0', 'swap': '0', 'fee': '0'},
        {'time': '2026-12-18 09:16:13', 'symbol': '', 'type': '2', 'entry': '0', 'profit': '49.91'},
        {'time': '2026-12-18 09:16:14', 'symbol': '', 'type': '6', 'entry': '0', 'profit': '9.98'},
    ]

    def test_winrate_net_and_breakdowns(self):
        out = journal.summarize(self.deals, trades=[{'verified': True}, {'verified': False}],
                                account={'balance': 100.0, 'equity': 120.0, 'currency': 'USD',
                                         'profit': 20.0, 'free_margin': 90.0, 'leverage': 1000},
                                ledger={'peak_equity': 150.0, 'day_start_equity': 110.0, 'times': []})
        self.assertEqual(out['closed'], 3)            # balance events and entry deals excluded
        self.assertEqual((out['wins'], out['losses']), (2, 1))
        self.assertEqual(out['winrate'], 66.7)
        self.assertAlmostEqual(out['net'], 9.5 + 6.0 - 4.25, places=2)
        self.assertAlmostEqual(out['gross_profit'], 15.5, places=2)
        self.assertAlmostEqual(out['gross_loss'], 4.25, places=2)
        self.assertEqual(out['profit_factor'], round(15.5 / 4.25, 2))
        self.assertEqual(out['largest_win'], 9.5)
        self.assertEqual(out['largest_loss'], -4.25)
        self.assertEqual(out['sent'], 2)
        self.assertEqual(out['sent_verified'], 1)
        self.assertEqual(out['currency'], 'USD')
        self.assertEqual(out['account_detail']['equity'], 120.0)
        self.assertEqual(out['risk']['drawdown_from_peak_pct'], 20.0)
        self.assertEqual(out['risk']['day_change_pct'], 9.09)
        self.assertEqual([x['symbol'] for x in out['by_symbol']][0], 'Volatility 10 Index')
        self.assertEqual(sum(x['trades'] for x in out['by_symbol']), 3)
        self.assertEqual(len(out['by_day']), 1)
        json.dumps(out)                                # the snapshot must stay JSON-serialisable

    def test_empty_history_and_local_adapter_rows(self):
        out = journal.summarize([], None, {}, {})
        self.assertEqual(out['closed'], 0)
        self.assertIsNone(out['winrate'])
        self.assertIsNone(out['profit_factor'])
        self.assertEqual(out['by_symbol'], [])
        # the local adapter returns no 'entry' column: a non-zero profit marks the closing deal
        local = [{'time': 't', 'symbol': 'X', 'type': '0', 'profit': '2.5'},
                 {'time': 't', 'symbol': 'X', 'type': '1', 'profit': '0.0'}]
        self.assertEqual(journal.summarize(local)['closed'], 1)


class LinkTests(unittest.TestCase):
    def test_probe_reports_both_transports(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / 'mcp_servers.json'
            cfg.write_text(json.dumps({'servers': [
                {'name': 'metatrader', 'command': 'C:/mt5-server.exe', 'args': ['--stdio'], 'enabled': True}]}))
            entry, why = link_status.mcp_entry(cfg)
            self.assertEqual(entry['command'], 'C:/mt5-server.exe')
            self.assertEqual(why, '')
            cfg.write_text(json.dumps({'servers': [{'name': 'metatrader', 'command': 'x', 'enabled': False}]}))
            self.assertIsNone(link_status.mcp_entry(cfg)[0])
            self.assertIn('disabled', link_status.mcp_entry(cfg)[1])
            self.assertIsNone(link_status.mcp_entry(Path(d) / 'missing.json')[0])

    def test_probe_shape_and_modes(self):
        out = link_status.probe('mcp')
        self.assertEqual(out['mode'], 'mcp')
        self.assertEqual(out['order'], ['mcp'])
        self.assertIn('usable', out['local'])
        self.assertIn('configured', out['mcp'])
        self.assertEqual(link_status.probe('nonsense')['mode'], 'auto')
        json.dumps(out)


class DeskFeatureTests(unittest.TestCase):
    def test_snapshot_carries_auto_journal_connection_and_is_json(self):
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            snap = desk.snapshot()
            self.assertIn('auto', snap)
            self.assertIn('journal', snap)
            self.assertIn('connection', snap)
            self.assertEqual(snap['auto']['entry'], 'M1')
            self.assertIn('options', snap['auto'])
            self.assertEqual(len(snap['auto']['options']), len(app.FRAMES))
            self.assertEqual(snap['connection']['mode'], 'auto')
            json.dumps(snap)                           # webview bridge must be able to serialise it

    def test_auto_settings_persist_and_auto_cycle_only_sends_when_armed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.json'
            desk = app.Desk(path)
            out = app.Bridge(desk).auto_settings({'enabled': True, 'entry': 'H1', 'auto_trade': True,
                                                  'lots': 0.05, 'requirements': {'H1': ['CRT']}})
            self.assertTrue(out['auto']['enabled'])
            self.assertEqual(out['auto']['requirements']['H1'], ['CRT'])
            again = app.Desk(path)
            self.assertEqual(again.settings['auto']['lots'], 0.05)
            self.assertEqual(again.settings['auto']['entry'], 'H1')

            signals = full_rows('V75', pattern='CRT')
            with desk.lock:
                desk.data['signals'] = signals
            sent = {'ok': True, 'result': {'ticket': 4242}, 'reasons': []}
            with patch('app.order_ticket', return_value=sent) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 1)
                self.assertEqual(order.call_args[0][1:6], ('V75', 'H1', 'CRT', 'bullish', 0.05))
                self.assertEqual(desk.auto_log[0]['ok'], True)
                self.assertEqual(desk.auto_log[0]['ticket'], 4242)
                desk.auto_cycle()                      # same signal -> not sent twice
                self.assertEqual(order.call_count, 1)
            desk.settings['auto']['auto_trade'] = False
            before = len(desk.auto_log)
            with patch('app.order_ticket', return_value=sent) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 0)
                self.assertEqual(len(desk.auto_log), before)

    def test_auto_trade_can_size_by_the_trade_risk_percent(self):
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            app.Bridge(desk).trade_settings({'risk_pct': 12.5})
            out = app.Bridge(desk).auto_settings({'enabled': True, 'entry': 'H1', 'auto_trade': True,
                                                  'size_mode': 'risk', 'lots': 0})
            self.assertEqual(out['auto']['size_mode'], 'risk')
            self.assertEqual(out['auto']['lots'], 0.0)
            view = desk.snapshot()['auto']
            self.assertEqual(view['size_mode'], 'risk')
            self.assertEqual(view['risk_pct'], 12.5)               # the risk % comes from the trade settings
            with desk.lock:
                desk.data['signals'] = full_rows('V75', pattern='FVG retest')
            sent = {'ok': True, 'lots': 0.02, 'result': {'ticket': 909}, 'reasons': []}
            with patch('app.order_ticket', return_value=sent) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 1)
                self.assertEqual(order.call_args[0][5], 0.0)      # lots 0 -> trading.build sizes from risk_pct
            self.assertEqual(desk.auto_log[0]['lots'], 0.02)       # the log shows the lot that was actually used
            self.assertTrue(desk.auto_log[0]['ok'])

    def test_one_switched_on_step_auto_trades(self):
        M1 = 'CHoCH + inducement ' + auto_signal.ARROW + ' order block'
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.json'
            desk = app.Desk(path)
            bridge = app.Bridge(desk)
            for tf in app.FRAMES:                      # the single step the operator enabled
                bridge.step(tf, tf == 'M1')
            out = bridge.auto_settings({'enabled': True, 'entry': 'M1', 'auto_trade': True, 'lots': 0.01,
                                        'requirements': {'M1': [M1], 'D1': [], 'M15': []}})
            self.assertEqual(out['auto']['mode'], 'single')         # single step is the default
            view = desk.snapshot()['auto']
            self.assertEqual(view['required'], ['M1'])              # only the entry step has to confirm
            self.assertEqual(view['blocked'], [])                   # the emptied D1/M15 steps no longer block
            self.assertEqual([x['entry_frame'] for x in view['signals']], [])   # nothing scanned yet in this test
            with desk.lock:
                desk.data['signals'] = [row('V75', 'M1', [hit(M1, 'bullish')])]
            sent = {'ok': True, 'result': {'ticket': 4242}, 'reasons': []}
            with patch('app.order_ticket', return_value=sent) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 1)
                self.assertEqual(order.call_args[0][1:6], ('V75', 'M1', M1, 'bullish', 0.01))
            self.assertEqual(desk.auto_log[0]['ticket'], 4242)
            self.assertEqual(app.Desk(path).settings['auto']['mode'], 'single')

    def test_multi_step_confirmation_blocks_an_emptied_step_but_single_step_does_not(self):
        M1 = 'CHoCH + inducement ' + auto_signal.ARROW + ' order block'
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            bridge = app.Bridge(desk)
            for tf in app.FRAMES:
                bridge.step(tf, tf in ('D1', 'M1'))
            bridge.auto_settings({'enabled': True, 'mode': 'multi', 'entry': 'M1', 'auto_trade': True,
                                  'lots': 0.01, 'requirements': {'D1': [], 'M1': [M1]}})
            view = desk.snapshot()['auto']
            self.assertEqual(view['mode'], 'multi')
            self.assertEqual(view['required'], ['D1', 'M1'])        # the first step, then the entry
            self.assertEqual(view['blocked'], ['D1'])
            with desk.lock:
                desk.data['signals'] = [row('V75', 'D1', [hit('FVG retest', 'bullish')]),
                                        row('V75', 'M1', [hit(M1, 'bullish')])]
            with patch('app.order_ticket', return_value={'ok': True}) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 0)               # D1 ticked shut -> no chain, no trade
            bridge.auto_settings({'mode': 'single'})                # the same settings, single step
            view = desk.snapshot()['auto']
            self.assertEqual(view['required'], ['M1'])
            self.assertEqual(view['blocked'], [])
            with patch('app.order_ticket', return_value={'ok': True}) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 1)               # one step is enough -> trades

    def test_auto_trade_risk_mode_without_typed_lot_sends_and_lot_mode_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            with desk.lock:
                desk.data['signals'] = full_rows('V75', pattern='FVG retest')
            app.Bridge(desk).auto_settings({'enabled': True, 'entry': 'H1', 'auto_trade': True,
                                            'size_mode': 'lots', 'lots': 0})
            with patch('app.order_ticket', return_value={'ok': True}) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 0)              # lot mode with no lot -> nothing sent
            app.Bridge(desk).auto_settings({'size_mode': 'risk'})
            with patch('app.order_ticket', return_value={'ok': True, 'lots': 0.01}) as order:
                desk.auto_cycle()
                self.assertEqual(order.call_count, 1)              # risk mode sizes from the trade settings

    def test_confirm_mode_persists_and_forces_a_rescan(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.json'
            desk = app.Desk(path)
            self.assertEqual(desk.settings['confirm'], 'close')
            self.assertEqual(desk.snapshot()['confirm'], 'close')
            self.assertEqual(desk.snapshot()['frame_seconds'], dict(app.FRAMES))
            with desk.lock:
                desk.data['signals'] = full_rows('V75')
                rev = desk.rev
            out = app.Bridge(desk).confirm_settings('forming')
            self.assertEqual(out['confirm'], 'forming')
            self.assertEqual(desk.rev, rev + 1)
            self.assertEqual(desk.data['signals'], [])
            self.assertEqual(app.Desk(path).settings['confirm'], 'forming')
            self.assertEqual(app.Bridge(desk).confirm_settings('nonsense')['confirm'], 'close')

    def test_connection_switch_persists_and_asks_for_reconnect(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.json'
            desk = app.Desk(path)
            view = app.Bridge(desk).set_connection('mcp')
            self.assertEqual(view['mode'], 'mcp')
            self.assertTrue(desk.reconnect.is_set())
            self.assertEqual(app.Desk(path).settings['connection']['mode'], 'mcp')
            self.assertEqual(app.Bridge(desk).set_connection('nope')['mode'], 'auto')


class RiskSizingTests(unittest.TestCase):
    def test_lots_zero_sizes_from_the_trade_risk_percent(self):
        import trading
        trade = trading.cleaned({'risk_pct': 10.0, 'max_risk_pct': 100.0, 'max_lot': 100.0})
        hit = {'side': 'bullish', 'stop': 99.0, 'pattern': 'CRT', 'symbol': 'X'}
        info = {'digits': 2, 'point': 0.01, 'trade_tick_size': 0.01, 'trade_tick_value': 1.0,
                'volume_min': 0.01, 'volume_max': 100.0, 'volume_step': 0.01}
        auto = trading.build(trade, hit, 100.0, info, 1000.0, 0.0)      # what auto-trade risk mode sends
        default = trading.build(trade, hit, 100.0, info, 1000.0)        # the manual risk sizing
        self.assertTrue(auto['ok'], auto['reasons'])
        self.assertEqual(auto['lots'], default['lots'])
        self.assertGreater(auto['lots'], 0)
        self.assertLessEqual(auto['risk_pct'], 10.0 + 1e-9)


class ReconnectTests(unittest.TestCase):
    def test_poll_raises_reconnect_when_the_setting_changed(self):
        import asyncio
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            desk.settings['interval'] = 0.05
            desk.reconnect.set()
            live = {'status': 'Live', 'errors': [], 'account': {'balance': 1}, 'signals': []}
            with patch('app.collect', AsyncMock(return_value=live)):
                with self.assertRaises(app.Reconnect):
                    asyncio.run(app.poll(object(), desk, once=False, transport='test'))
            self.assertFalse(desk.reconnect.is_set())      # cleared before the raise

    def test_poll_does_not_reconnect_when_the_flag_is_clear(self):
        import asyncio
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as d:
            desk = app.Desk(Path(d) / 'state.json')
            desk.settings['interval'] = 0.01
            desk.stop.set()                                 # stop before the first pass ends
            live = {'status': 'Live', 'errors': [], 'account': {'balance': 1}, 'signals': []}
            with patch('app.collect', AsyncMock(return_value=live)):
                self.assertIsNone(asyncio.run(app.poll(object(), desk, once=False, transport='test')))


class BootTests(unittest.TestCase):
    def test_main_starts_the_auto_loop_thread(self):
        import sys
        import threading
        import types
        with tempfile.TemporaryDirectory() as d:
            handlers = []

            class Ev:
                def __iadd__(self, handler):
                    handlers.append(handler)
                    return self

            class Win:
                def __init__(self):
                    self.events = types.SimpleNamespace(closed=Ev())

            fake = types.ModuleType('webview')
            fake.create_window = lambda *a, **k: Win()
            started = threading.Event()
            real_desk = app.Desk
            box = {}

            def factory(*a, **k):
                desk = real_desk(Path(d) / 'state.json')
                def loop():                      # stand-in for Desk.auto_loop
                    started.set()
                    desk.stop.wait(2)
                desk.auto_loop = loop
                box['desk'] = desk
                return desk

            def start(func, gui=None):
                func()
                self.assertTrue(started.wait(2))  # the auto-loop thread is alive
                for handler in handlers:          # simulate the window closing
                    handler()

            fake.start = start
            with patch.dict(sys.modules, webview=fake), patch.object(app, 'Desk', factory), \
                 patch.object(app, 'worker', lambda *a, **k: None), patch.object(sys, 'argv', ['app.py']):
                self.assertEqual(app.main(), 0)
            self.assertTrue(box['desk'].stop.is_set())   # close() stopped the desk


if __name__ == '__main__':
    unittest.main()
