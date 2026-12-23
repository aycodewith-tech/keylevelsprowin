"""macOS / MCP execution link tests.

A FakeBridge stands in for the ARIA `metatrader` MCP server so the whole macOS order
path - tickets.order_ticket, manual.order (Enter now) and chartimg.chart - runs through
the real mcp_mt5 facade, trading.build, execution.gate and execution.send without a
terminal or a live order.
"""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import app
import chartimg
import manual
import mcp_mt5
import tickets

SYMBOL = 'Volatility 75 Index'
DEALS = (
    'time,ticket,order,time_msc,type,entry,magic,position_id,reason,volume,price,commission,swap,profit,fee,symbol,comment,external_id\n'
    '2026-12-20 21:55:43,1,1,1797803743520,1,0,770077,900,3,0.1,19414.99,0.0,0.0,0.0,0.0,Volatility Boom 750 Index,in,\n'
    '2026-12-23 09:28:59,2,2,1798018139659,0,1,770077,900,4,0.1,19510.43,0.0,0.0,-9.54,0.0,Volatility Boom 750 Index,out,\n'
    '2026-12-22 02:16:10,3,3,1797905770506,1,0,0,901,3,0.04,400.00,0.0,0.0,0.0,0.0,Volatility 50 Index,in,\n'
    '2026-12-22 02:25:47,4,4,1797906347663,0,1,0,901,4,0.04,390.00,0.0,0.0,0.40,0.0,Volatility 50 Index,out,\n'
)
CANDLES = (
    ',time,open,high,low,close,tick_volume,spread,real_volume\n'
    '2,2026-12-23 12:00:00+00:00,101.0,102.0,100.5,101.5,10,5,0\n'
    '1,2026-12-23 11:00:00+00:00,100.0,101.5,99.5,101.0,11,5,0\n'
    '0,2026-12-23 10:00:00+00:00,99.0,100.5,98.5,100.0,12,5,0\n'
)


class FakeBridge:
    """Stands in for the MCP stdio session: same payload shapes as the metatrader server."""

    def __init__(self, bid=100.0, ask=100.05, equity=1000.0, refuse=False):
        self.bid, self.ask, self.equity = bid, ask, equity
        self.refuse = refuse
        self.calls = []
        self.positions = []
        self.ticket = 777000

    # -- payload builders ------------------------------------------------------------
    def positions_csv(self):
        head = ',id,time,symbol,type,volume,open,stop_loss,take_profit,profit\n'
        rows = ''.join('%d,%d,2026-12-23 12:00:00,%s,%s,%s,%s,%s,%s,%s\n' % (
            i, p['id'], p['symbol'], 'buy' if p['type'] == 0 else 'sell', p['volume'],
            p['open'], p['sl'], p['tp'], p['profit']) for i, p in enumerate(self.positions))
        return head + rows

    def call(self, tool, timeout=None, **args):
        self.calls.append((tool, dict(args)))
        if tool == 'get_account_info':
            return {'balance': self.equity, 'equity': self.equity, 'profit': 0.0, 'margin_level': 0.0,
                    'free_margin': self.equity, 'account_type': 'contest', 'leverage': 1000,
                    'currency': 'USD'}
        if tool == 'get_symbol_price':
            return {'bid': self.bid, 'ask': self.ask, 'last': 0.0, 'volume': 0.0,
                    'time': '2026-12-23T12:00:00+00:00'}
        if tool == 'get_all_positions':
            return self.positions_csv()
        if tool == 'get_deals':
            return DEALS
        if tool == 'get_candles_latest':
            return CANDLES
        if tool == 'place_market_order':
            if self.refuse:
                return {'error': True, 'message': 'Invalid volume', 'data': None}
            self.ticket += 1
            side = args.get('type')
            price = self.ask if side == 'BUY' else self.bid
            self.positions.append({'id': self.ticket, 'symbol': args['symbol'],
                                   'type': 0 if side == 'BUY' else 1, 'volume': args['volume'],
                                   'open': price, 'sl': 0.0, 'tp': 0.0, 'profit': 0.0})
            return {'error': False, 'message': '%s %s %s LOT at %s success (Position ID: %d)' % (
                side, args['symbol'], args['volume'], price, self.ticket), 'data': None}
        if tool == 'modify_position':
            for p in self.positions:
                if p['id'] == int(args['id']):
                    p['sl'] = float(args.get('stop_loss') or 0)
                    p['tp'] = float(args.get('take_profit') or 0)
                    return {'error': False, 'message': 'Modify position %s success' % args['id'], 'data': None}
            return {'error': True, 'message': 'Invalid position ID %s' % args['id'], 'data': None}
        raise AssertionError('unexpected MCP tool %s' % tool)


class Base(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'AYTRADES_MT5_SPECS': str(Path(self.tmp.name) / 'mcp_symbols.json')}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(mcp_mt5, 'BRIDGE', self.bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        mcp_mt5.reset_cache()

    def desk(self):
        return app.Desk(Path(self.tmp.name) / 'state.json')


class LinkSelectionTests(unittest.TestCase):
    def test_macos_uses_the_mcp_link(self):
        with patch.object(tickets.sys, 'platform', 'darwin'):
            self.assertIs(tickets.mt5_link(), mcp_mt5)

    def test_windows_keeps_the_local_bindings(self):
        fake = types.SimpleNamespace(initialize=lambda *a, **k: True, last_error=lambda: (0, 'ok'))
        with patch.object(tickets.sys, 'platform', 'win32'), \
                patch.dict(os.environ, {'AYTRADES_MT5_EXEC': ''}), \
                patch.dict(sys.modules, MetaTrader5=fake):
            self.assertIs(tickets.mt5_link(), fake)

    def test_explicit_exec_override_uses_mcp_everywhere(self):
        with patch.object(tickets.sys, 'platform', 'win32'), \
                patch.dict(os.environ, {'AYTRADES_MT5_EXEC': 'mcp'}):
            self.assertIs(tickets.mt5_link(), mcp_mt5)

    def test_execution_link_reports_mcp_on_macos(self):
        import link_status
        with patch.object(link_status.sys, 'platform', 'darwin'):
            self.assertEqual(link_status.execution_link()['transport'], 'ARIA MCP')


class ParsingTests(Base):
    def test_account_info(self):
        info = mcp_mt5.account_info()
        self.assertEqual((info.equity, info.balance, info.currency), (1000.0, 1000.0, 'USD'))
        self.assertIsNone(info.login)                       # the MCP server does not expose a login

    def test_quote_and_digits(self):
        tick = mcp_mt5.symbol_info_tick(SYMBOL)
        self.assertEqual((tick.bid, tick.ask), (100.0, 100.05))
        self.assertEqual(mcp_mt5.symbol_info(SYMBOL).digits, 2)
        self.assertEqual(mcp_mt5._decimals(3010.827), 3)

    def test_positions_parse_the_csv(self):
        self.bridge.positions.append({'id': 42, 'symbol': SYMBOL, 'type': 0, 'volume': 0.1,
                                      'open': 99.0, 'sl': 95.0, 'tp': 110.0, 'profit': 1.5})
        got = mcp_mt5.positions_get()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0].ticket, got[0].sl, got[0].tp, got[0].volume), (42, 95.0, 110.0, 0.1))

    def test_candles_come_back_oldest_first_with_epoch_times(self):
        bars = mcp_mt5.copy_rates_from_pos(SYMBOL, mcp_mt5.TIMEFRAME_H1, 0, 3)
        self.assertEqual(len(bars), 3)
        self.assertEqual([b['close'] for b in bars], [100.0, 101.0, 101.5])
        self.assertTrue(all(isinstance(b['time'], int) for b in bars))
        self.assertEqual(bars[0]['time'] % 3600, 0)

    def test_contract_size_is_learned_from_the_accounts_own_deals(self):
        learned = mcp_mt5._learn_contracts()
        self.assertAlmostEqual(learned['Volatility Boom 750 Index'], 1.0, delta=0.01)   # 9.54 / (95.44 x 0.1)
        self.assertAlmostEqual(learned['Volatility 50 Index'], 1.0, delta=0.01)         # 0.40 / (10 x 0.04) short from 400 to 390
        spec = mcp_mt5.symbol_info('Volatility Boom 750 Index')
        self.assertAlmostEqual(spec.trade_contract_size, 1.0, delta=0.01)
        self.assertAlmostEqual(spec.trade_tick_value, spec.trade_tick_size, delta=0.0001)   # value = tick x contract

    def test_pinned_spec_wins_over_learning(self):
        path = Path(os.environ['AYTRADES_MT5_SPECS'])
        path.write_text('{"%s": {"contract": 2.5, "digits": 3, "volume_min": 1.0, "volume_step": 0.1, "source": "manual"}}' % SYMBOL)
        mcp_mt5.reset_cache()
        spec = mcp_mt5.symbol_info(SYMBOL)
        self.assertEqual((spec.trade_contract_size, spec.digits), (2.5, 3))
        self.assertEqual((spec.volume_min, spec.volume_step), (1.0, 0.1))


class OrderTests(Base):
    def test_order_check_refuses_bad_volume_and_wrong_side_stops(self):
        info = mcp_mt5.symbol_info(SYMBOL)
        self.assertEqual(mcp_mt5.order_check({'action': 1, 'symbol': SYMBOL, 'volume': 0.1,
                                              'type': 0, 'price': 100.0, 'sl': 95.0, 'tp': 110.0}).retcode, 0)
        self.assertEqual(mcp_mt5.order_check({'action': 1, 'symbol': SYMBOL, 'volume': 0.0, 'type': 0,
                                              'price': 100.0}).retcode, mcp_mt5.TRADE_RETCODE_INVALID_VOLUME)
        self.assertEqual(mcp_mt5.order_check({'action': 1, 'symbol': SYMBOL, 'volume': 0.1, 'type': 0,
                                              'price': 100.0, 'sl': 105.0}).retcode, mcp_mt5.TRADE_RETCODE_INVALID_STOPS)
        self.assertEqual(mcp_mt5.order_check({'action': 1, 'symbol': SYMBOL, 'volume': 0.1, 'type': 1,
                                              'price': 100.0, 'tp': 105.0}).retcode, mcp_mt5.TRADE_RETCODE_INVALID_STOPS)
        self.assertEqual(mcp_mt5._volume_problem(info, 0.015), 'volume 0.015 is not a multiple of the 0.010 step')

    def test_market_order_then_modify_position_attaches_sl_and_tp(self):
        sent = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_DEAL, 'symbol': SYMBOL, 'volume': 0.1,
                                   'type': mcp_mt5.ORDER_TYPE_BUY, 'price': 100.05, 'sl': 95.0, 'tp': 115.0})
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        self.assertEqual(sent.order, self.bridge.ticket)
        self.assertAlmostEqual(sent.price, 100.05)
        names = [c[0] for c in self.bridge.calls]
        self.assertEqual(names, ['get_all_positions', 'place_market_order', 'modify_position', 'get_all_positions'])
        self.assertEqual(self.bridge.calls[1][1], {'symbol': SYMBOL, 'volume': 0.1, 'type': 'BUY'})
        self.assertEqual(self.bridge.calls[2][1], {'id': self.bridge.ticket, 'stop_loss': 95.0, 'take_profit': 115.0})
        pos = mcp_mt5.positions_get()[0]
        self.assertEqual((pos.sl, pos.tp), (95.0, 115.0))

    def test_sell_side_sends_sell(self):
        sent = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_DEAL, 'symbol': SYMBOL, 'volume': 0.05,
                                   'type': mcp_mt5.ORDER_TYPE_SELL, 'price': 100.0, 'sl': 105.0, 'tp': 90.0})
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        placed = [c for c in self.bridge.calls if c[0] == 'place_market_order']
        self.assertEqual(placed[0][1]['type'], 'SELL')

    def test_server_refusal_is_reported(self):
        self.bridge.refuse = True
        sent = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_DEAL, 'symbol': SYMBOL, 'volume': 0.1,
                                   'type': mcp_mt5.ORDER_TYPE_BUY, 'price': 100.05, 'sl': 95.0, 'tp': 115.0})
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_ERROR)
        self.assertIn('Invalid volume', sent.comment)
        self.assertEqual(self.bridge.positions, [])
        self.assertEqual(len([c for c in self.bridge.calls if c[0] == 'place_market_order']), 1)   # not retried

    def test_answer_without_a_ticket_is_reported(self):
        class NoTicket(FakeBridge):
            def call(self, tool, timeout=None, **args):
                if tool == 'place_market_order':
                    self.calls.append((tool, dict(args)))
                    return {'error': False, 'message': 'Market order success.', 'data': None}
                return FakeBridge.call(self, tool, timeout=timeout, **args)
        bridge = NoTicket()
        with patch.object(mcp_mt5, 'BRIDGE', bridge), patch.object(mcp_mt5, 'ORDER_RETRY_DELAY', 0):
            sent = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_DEAL, 'symbol': SYMBOL, 'volume': 0.1,
                                       'type': mcp_mt5.TRADE_ACTION_DEAL, 'price': 100.05, 'sl': 95.0, 'tp': 115.0})
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_ERROR)
        self.assertIn('no position ticket', sent.comment)
        self.assertIn('after 3 attempts', sent.comment)
        self.assertNotIn('modify_position', [c[0] for c in bridge.calls])
        self.assertEqual(len([c for c in bridge.calls if c[0] == 'place_market_order']), 3)   # bounded retries


class RequoteTests(Base):
    """A refused order that never reached the market is retried; one that did is never doubled."""

    def setUp(self):
        super().setUp()
        patcher = patch.object(mcp_mt5, 'ORDER_RETRY_DELAY', 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def order(self):
        return {'action': mcp_mt5.TRADE_ACTION_DEAL, 'symbol': SYMBOL, 'volume': 0.1,
                'type': mcp_mt5.ORDER_TYPE_BUY, 'price': 100.05, 'sl': 95.0, 'tp': 115.0}

    def test_requote_answer_is_retried_and_the_next_attempt_fills(self):
        class Once(FakeBridge):
            places = 0

            def call(self, tool, timeout=None, **args):
                if tool == 'place_market_order':
                    Once.places += 1
                    if Once.places == 1:
                        self.calls.append((tool, dict(args)))
                        return {'error': False, 'data': None, 'message':
                                'BUY %s 0.0 LOT at 0.0 success (Position ID: 0) (retcode 10004)' % args['symbol']}
                return FakeBridge.call(self, tool, timeout=timeout, **args)

        bridge = Once()
        with patch.object(mcp_mt5, 'BRIDGE', bridge):
            sent = mcp_mt5.order_send(self.order())
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        self.assertEqual(sent.order, bridge.ticket)
        self.assertEqual(Once.places, 2)
        self.assertEqual(len(bridge.positions), 1)

    def test_requote_reported_in_the_data_block_is_retried_too(self):
        class DataRetcode(FakeBridge):
            places = 0

            def call(self, tool, timeout=None, **args):
                if tool == 'place_market_order':
                    DataRetcode.places += 1
                    if DataRetcode.places == 1:
                        self.calls.append((tool, dict(args)))
                        return {'error': True, 'message': 'order refused',
                                'data': {'retcode': 10021, 'comment': 'Price changed'}}
                return FakeBridge.call(self, tool, timeout=timeout, **args)

        bridge = DataRetcode()
        with patch.object(mcp_mt5, 'BRIDGE', bridge):
            sent = mcp_mt5.order_send(self.order())
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        self.assertEqual(DataRetcode.places, 2)

    def test_ticketless_answer_that_did_open_a_position_is_adopted_not_doubled(self):
        class SilentFill(FakeBridge):
            def call(self, tool, timeout=None, **args):
                if tool == 'place_market_order':
                    self.calls.append((tool, dict(args)))
                    self.ticket += 1
                    self.positions.append({'id': self.ticket, 'symbol': args['symbol'], 'type': 0,
                                           'volume': args['volume'], 'open': self.ask, 'sl': 0.0, 'tp': 0.0,
                                           'profit': 0.0})
                    return {'error': False, 'data': None, 'message': 'Market order success.'}
                return FakeBridge.call(self, tool, timeout=timeout, **args)

        bridge = SilentFill()
        with patch.object(mcp_mt5, 'BRIDGE', bridge):
            sent = mcp_mt5.order_send(self.order())
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        self.assertEqual(sent.order, bridge.ticket)
        self.assertEqual(len(bridge.positions), 1)                                   # no second order
        self.assertEqual(len([c for c in bridge.calls if c[0] == 'place_market_order']), 1)
        self.assertEqual((bridge.positions[0]['sl'], bridge.positions[0]['tp']), (95.0, 115.0))

    def test_algo_trading_refusal_is_reported_with_the_broker_code_and_not_retried(self):
        class Disabled(FakeBridge):
            places = 0

            def call(self, tool, timeout=None, **args):
                if tool == 'place_market_order':
                    Disabled.places += 1
                    self.calls.append((tool, dict(args)))
                    return {'error': False, 'message': 'BUY %s 0.0 LOT at 0.0 success (Position ID: 0)' % args['symbol'],
                            'data': [10027, 0, 0, 0.0, 0.0, 0.0, 0.0, 'AutoTrading disabled by client', 0, 0, []]}
                return FakeBridge.call(self, tool, timeout=timeout, **args)

        bridge = Disabled()
        with patch.object(mcp_mt5, 'BRIDGE', bridge):
            sent = mcp_mt5.order_send(self.order())
        self.assertEqual(sent.retcode, mcp_mt5.TRADE_RETCODE_ERROR)
        self.assertIn('retcode 10027', sent.comment)
        self.assertIn('AutoTrading disabled by client', sent.comment)
        self.assertEqual(Disabled.places, 1)                                      # a terminal refusal is final

    def test_refusal_tuple_yields_retcode_and_broker_comment(self):
        answer = {'error': False, 'message': 'BUY X 0.0 LOT at 0.0 success (Position ID: 0)',
                  'data': [10027, 0, 0, 0.0, 0.0, 0.0, 0.0, 'AutoTrading disabled by client', 0, 0, []]}
        self.assertEqual(mcp_mt5._refusal_of(answer), (10027, 'AutoTrading disabled by client'))
        self.assertEqual(mcp_mt5._refusal_of({'error': True, 'message': 'order refused',
                                              'data': {'retcode': 10021, 'comment': 'Price changed'}}),
                         (10021, 'Price changed'))

    def test_retcode_helper_reads_data_and_message(self):
        self.assertEqual(mcp_mt5._retcode_of({'data': {'retcode': 10027}}, ''), 10027)
        self.assertEqual(mcp_mt5._retcode_of({'data': [10004]}, ''), 10004)
        self.assertEqual(mcp_mt5._retcode_of({}, 'refused (retcode 10019)'), 10019)
        self.assertEqual(mcp_mt5._retcode_of({}, 'no code here'), 0)
        self.assertNotEqual(mcp_mt5.TRADE_RETCODE_ERROR, 10004)                      # 10004 is REQUOTE

    def test_sltp_request_modifies_the_position(self):
        self.bridge.positions.append({'id': 55, 'symbol': SYMBOL, 'type': 0, 'volume': 0.1,
                                      'open': 100.0, 'sl': 0.0, 'tp': 0.0, 'profit': 0.0})
        out = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_SLTP, 'position': 55, 'sl': 95.0, 'tp': 115.0})
        self.assertEqual(out.retcode, mcp_mt5.TRADE_RETCODE_DONE)
        self.assertEqual(self.bridge.calls[-1], ('modify_position', {'id': 55, 'stop_loss': 95.0, 'take_profit': 115.0}))


class MacFlowTests(Base):
    """The whole macOS path: the app's own ticket / Enter now / chart code on mcp_mt5."""

    def hit(self):
        return {'pattern': 'FVG retest', 'side': 'bullish', 'stop': 95.0, 'note': 'test gap'}

    def seed(self, desk):
        desk.data['signals'] = [{'symbol': SYMBOL, 'frame': 'H1', 'hits': [self.hit()]}]

    def test_signal_ticket_preview_and_send_on_macos(self):
        desk = self.desk()
        self.seed(desk)
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            preview = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=False)
            self.assertTrue(preview['ok'], preview['reasons'])
            self.assertEqual((preview['side'], preview['entry'], preview['sl']), ('BUY', 100.05, 95.0))
            self.assertAlmostEqual(preview['tp'], 115.2, places=6)      # 3R from the 100.05 ask
            self.assertEqual(preview['lots'], 0.1)
            self.assertEqual([c[0] for c in self.bridge.calls if c[0].startswith(('place', 'modify'))], [])
            sent = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        self.assertTrue(sent['ok'], sent['reasons'])
        self.assertTrue(sent['result']['ok'])
        self.assertTrue(sent['result']['sl_tp_verified'])
        self.assertEqual(sent['trade']['ticket'], self.bridge.ticket)
        self.assertEqual(desk.trades[0]['ticket'], self.bridge.ticket)
        self.assertEqual(desk.trades[0]['pattern'], 'FVG retest')
        self.assertTrue(desk.trades[0]['verified'])
        placed = [c for c in self.bridge.calls if c[0] == 'place_market_order']
        attached = [c for c in self.bridge.calls if c[0] == 'modify_position']
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0][1], {'symbol': SYMBOL, 'volume': 0.1, 'type': 'BUY'})
        self.assertEqual(attached[0][1], {'id': self.bridge.ticket, 'stop_loss': 95.0, 'take_profit': 115.2})
        self.assertEqual(self.bridge.positions[0]['sl'], 95.0)
        self.assertEqual(self.bridge.positions[0]['tp'], 115.2)

    def test_position_limit_still_refuses_a_second_trade(self):
        desk = self.desk()
        self.seed(desk)
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
            second = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        self.assertFalse(second['ok'])
        self.assertTrue(any('open position' in r for r in second['reasons']), second['reasons'])

    def test_enter_now_manual_entry_on_macos(self):
        desk = self.desk()
        with patch.object(manual, 'link', return_value=mcp_mt5):
            out = manual.order(desk, SYMBOL, 'SELL', 0.05, 105.0, 85.0, send=True)
        self.assertTrue(out['ok'], out['reasons'])
        self.assertTrue(out['result']['sl_tp_verified'])
        self.assertEqual(out['side'], 'SELL')
        self.assertAlmostEqual(out['entry'], 100.0)                    # bid for a sell
        self.assertEqual(desk.trades[0]['pattern'], manual.PATTERN)
        placed = [c for c in self.bridge.calls if c[0] == 'place_market_order']
        self.assertEqual(placed[0][1]['type'], 'SELL')
        self.assertEqual(placed[0][1]['volume'], 0.05)
        self.assertEqual(self.bridge.positions[0]['sl'], 105.0)
        self.assertEqual(self.bridge.positions[0]['tp'], 85.0)

    def test_chart_renders_from_mcp_candles(self):
        with patch.object(chartimg, 'link', return_value=mcp_mt5):
            out = chartimg.chart(SYMBOL, 'H1', level=100.0)
        self.assertTrue(out['ok'], out.get('note'))
        self.assertTrue(out['image'].startswith('data:image/png;base64,'))
        self.assertEqual(out['bars'], 3)

    def test_missing_server_is_a_clean_reason(self):
        class Dead:
            def call(self, tool, timeout=None, **args):
                raise RuntimeError('MetaTrader MCP server unavailable: no config')
        desk = self.desk()
        self.seed(desk)
        with patch.object(mcp_mt5, 'BRIDGE', Dead()), patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            out = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=False)
        self.assertFalse(out['ok'])
        self.assertIn('unavailable', out['reasons'][0])

    def test_unknown_tool_is_refused(self):
        with self.assertRaises(ValueError):
            mcp_mt5.Bridge.call(mcp_mt5.Bridge(), 'close_all_positions')


class UnwrapTests(unittest.TestCase):
    class Result:
        def __init__(self, content, structured=None, error=False):
            self.content = [types.SimpleNamespace(type='text', text=content)]
            self.structuredContent = structured
            self.isError = error

    def test_text_payload(self):
        self.assertEqual(mcp_mt5.unwrap(self.Result('hello'), 'get_symbols'), 'hello')

    def test_structured_dict_is_returned(self):
        payload = {'balance': 1, 'equity': 2}
        self.assertEqual(mcp_mt5.unwrap(self.Result('', structured=payload), 'get_account_info'), payload)

    def test_wrapped_result_key_is_unpacked(self):
        self.assertEqual(mcp_mt5.unwrap(self.Result('', structured={'result': [1, 2]}), 'get_symbols'), [1, 2])

    def test_tool_error_becomes_ToolError(self):
        with self.assertRaises(mcp_mt5.ToolError):
            mcp_mt5.unwrap(self.Result('boom', error=True), 'get_account_info')

    def test_json_text_account_info(self):
        out = mcp_mt5.unwrap(self.Result('{"balance": 5, "equity": 6}'), 'get_account_info')
        self.assertEqual(out['equity'], 6)


if __name__ == '__main__':
    unittest.main()
