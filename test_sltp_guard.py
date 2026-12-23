"""The stop loss / take profit guard: a ticket the broker will not let us protect is
never sent, and a position whose stop is refused is closed again instead of being
left unprotected.

Evidence behind these tests (MT5 server log, 23 Dec 2026):
    failed modify #1339944534 sell 0.78 Volatility 10 Index sl: 0.000, tp: 0.000
        -> sl: 4978.398, tp: 4974.918 [Invalid stops]
The levels were correct and the app did send them: the distance (0.636) was below the
symbol's minimum stop distance (trade_stops_level 720 points = 0.720).  The refusal
was only visible in the OrderSendResult inside the MCP answer's data block, which the
app used to ignore, so the position stayed open with no stop.
"""
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import app
import execution
import mcp_mt5
import tickets
from test_mcp_mt5 import Base as McpBase
from test_mcp_mt5 import FakeBridge, SYMBOL
from test_trading import FakeBroker, HIT, INFO
from trading import TRADE_DEFAULT, build

# Volatility 10 Index as the terminal reports it: point 0.001, 720 points minimum
INFO_V10 = dict(INFO, digits=3, point=0.001, trade_tick_size=0.001, trade_tick_value=0.001,
                bid=4976.362, ask=4976.550, trade_stops_level=720)


class BrokerStopDistanceTests(unittest.TestCase):
    """trading.build refuses a level the broker would refuse with 10016 Invalid stops."""

    def test_sell_stop_inside_the_minimum_is_refused_before_sending(self):
        # the exact ticket that came back [Invalid stops]: 0.636 from the ask, needs 0.720
        hit = {'pattern': 'demo', 'side': 'bearish', 'stop': 4977.186, 'note': ''}
        t = build(dict(TRADE_DEFAULT), hit, 4976.362, INFO_V10, 4000.0, '')
        self.assertFalse(t['ok'])
        self.assertTrue(any('stop loss is 0.636 from the price' in r and '720 points' in r
                            for r in t['reasons']), t['reasons'])

    def test_sell_stop_at_the_minimum_is_accepted(self):
        hit = {'pattern': 'demo', 'side': 'bearish', 'stop': 4977.270, 'note': ''}   # ask + 0.720
        t = build(dict(TRADE_DEFAULT), hit, 4976.362, INFO_V10, 4000.0, '')
        self.assertTrue(t['ok'], t['reasons'])

    def test_buy_distance_is_measured_from_the_bid(self):
        hit = {'pattern': 'demo', 'side': 'bullish', 'stop': 4975.800, 'note': ''}   # bid - 0.562
        t = build(dict(TRADE_DEFAULT), hit, 4976.550, INFO_V10, 4000.0, '')
        self.assertFalse(t['ok'])
        self.assertTrue(any('stop loss is 0.562 from the price' in r for r in t['reasons']), t['reasons'])
        hit['stop'] = 4975.640                                                         # bid - 0.722
        self.assertTrue(build(dict(TRADE_DEFAULT), hit, 4976.550, INFO_V10, 4000.0, '')['ok'])

    def test_take_profit_is_held_to_the_same_minimum(self):
        hit = {'pattern': 'demo', 'side': 'bearish', 'stop': 4985.0, 'note': ''}
        trade = dict(TRADE_DEFAULT, tp_mode='percent', tp_pct=0.005)                   # 0.49 away
        t = build(trade, hit, 4976.362, INFO_V10, 4000.0, '')
        self.assertTrue(any('take profit is' in r for r in t['reasons']), t['reasons'])

    def test_without_a_stops_level_nothing_changes(self):
        hit = {'pattern': 'demo', 'side': 'bearish', 'stop': 100.5, 'note': ''}
        plain = dict(INFO, digits=2, point=0.01, trade_tick_size=0.01, trade_tick_value=0.1)
        self.assertTrue(build(dict(TRADE_DEFAULT), hit, 100.0, plain, 1000.0, '')['ok'])


class RefusingBridge(FakeBridge):
    """The broker refuses every SL/TP with 10016 - the real answer of 23 Dec."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.closed = []

    def call(self, tool, timeout=None, **args):
        if tool == 'modify_position':
            self.calls.append((tool, dict(args)))
            return {'error': False,
                    'message': 'Modify position %s success, SL at %s, TP at %s, current price 0.0'
                               % (args.get('id'), args.get('stop_loss'), args.get('take_profit')),
                    'data': [mcp_mt5.TRADE_RETCODE_INVALID_STOPS, 0, 0, 0.0, 0.0, 0.0, 0.0,
                             'Invalid stops', 0]}
        if tool == 'close_position':
            self.calls.append((tool, dict(args)))
            self.closed.append(int(args['id']))
            self.positions = [p for p in self.positions if p['id'] != int(args['id'])]
            return {'error': False, 'message': 'Close position %s success at price 100.0' % args['id'],
                    'data': [mcp_mt5.TRADE_RETCODE_DONE, 0, 0, 0.1, 100.0, 100.0, 100.05, 'done', 0]}
        return super().call(tool, timeout=timeout, **args)


class RefusedAttachTests(McpBase):
    def setUp(self):
        super().setUp()
        self.bridge = RefusingBridge()
        patcher = patch.object(mcp_mt5, 'BRIDGE', self.bridge)
        patcher.start()
        self.addCleanup(patcher.stop)

    def hit(self, stop=95.0):
        return {'pattern': 'FVG retest', 'side': 'bullish', 'stop': stop, 'note': 'test gap'}

    def desk(self, stop=95.0):
        desk = super().desk()
        desk.data['signals'] = [{'symbol': SYMBOL, 'frame': 'H1', 'hits': [self.hit(stop)]}]
        return desk

    def test_refused_stops_are_read_from_the_answer(self):
        out = mcp_mt5.order_send({'action': mcp_mt5.TRADE_ACTION_SLTP, 'position': 55,
                                  'sl': 95.0, 'tp': 115.0})
        self.assertEqual(out.retcode, mcp_mt5.TRADE_RETCODE_INVALID_STOPS)
        self.assertIn('Invalid stops', out.comment)

    def test_position_whose_stop_is_refused_is_closed_again(self):
        desk = self.desk()
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            sent = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        self.assertFalse(sent['ok'])
        self.assertTrue(sent['result']['closed'], sent['result'])
        self.assertEqual(self.bridge.closed, [self.bridge.ticket])          # flattened, not left naked
        self.assertEqual(self.bridge.positions, [])
        self.assertEqual(desk.trades, [])                                   # nothing recorded as open
        joined = ' '.join(sent['reasons'])
        self.assertIn('the order filled', joined)
        self.assertIn('Invalid stops', joined)
        self.assertIn('closed again', joined)

    def test_the_refusal_teaches_the_symbol_its_minimum_distance(self):
        desk = self.desk()
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        stored = mcp_mt5.symbol_info(SYMBOL)
        self.assertGreater(stored.trade_stops_level, 0)                     # learned from the refusal
        placed = len([c for c in self.bridge.calls if c[0] == 'place_market_order'])
        self.assertEqual(placed, 1)
        # the next signal whose stop is inside what was learned never reaches the broker
        desk.data['signals'] = [{'symbol': SYMBOL, 'frame': 'H1', 'hits': [self.hit(stop=98.0)]}]
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            again = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        self.assertFalse(again['ok'])
        self.assertIsNone(again.get('result'))
        self.assertTrue(any('the broker needs at least' in r for r in again['reasons']), again['reasons'])
        self.assertEqual(len([c for c in self.bridge.calls if c[0] == 'place_market_order']), 1)

    def test_a_working_attach_is_still_verified_and_recorded(self):
        bridge = FakeBridge()                                               # stops accepted again
        patcher = patch.object(mcp_mt5, 'BRIDGE', bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        mcp_mt5.reset_cache()
        desk = self.desk()
        with patch.object(tickets, 'mt5_link', return_value=mcp_mt5):
            sent = tickets.order_ticket(desk, SYMBOL, 'H1', 'FVG retest', 'bullish', 0.1, send=True)
        self.assertTrue(sent['ok'], sent.get('reasons'))
        self.assertTrue(sent['result']['sl_tp_verified'])
        self.assertEqual(len(desk.trades), 1)
        self.assertEqual(bridge.positions[0]['sl'], 95.0)
        self.assertNotIn('close_position', [c[0] for c in bridge.calls])


class ModuleBroker(FakeBroker):
    """A local MetaTrader5-style module whose broker drops the stops on the deal."""

    def __init__(self):
        super().__init__()
        self.closes = []

    def order_send(self, req):
        if req.get('action') == self.TRADE_ACTION_SLTP:
            self.sent.append(dict(req))
            return types.SimpleNamespace(retcode=10016, comment='Invalid stops', order=0, deal=0, price=0.0)
        if req.get('position'):                                             # the flattening deal
            self.closes.append(dict(req))
            self.positions = []
            return types.SimpleNamespace(retcode=10009, comment='done', order=req['position'],
                                         deal=1, price=self.ask)
        self.sent.append(dict(req))
        self.positions.append(types.SimpleNamespace(ticket=900, sl=0.0, tp=0.0,
                                                    price_open=req['price'], volume=req['volume']))
        return types.SimpleNamespace(retcode=10009, order=900, price=req['price'], comment='Done')


class FlattenTests(unittest.TestCase):
    def test_unprotected_position_is_closed_with_an_opposite_deal(self):
        broker = ModuleBroker()
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertFalse(out['ok'])
        self.assertTrue(out['closed'], out)
        self.assertEqual(out['retcode'], 10016)
        self.assertIn('Invalid stops', out['comment'])
        self.assertEqual(len(broker.closes), 1)
        self.assertEqual(broker.closes[0]['type'], broker.ORDER_TYPE_SELL)   # opposite of the BUY
        self.assertEqual(broker.closes[0]['position'], 900)
        self.assertEqual(broker.positions, [])

    def test_flatten_failure_is_reported_not_hidden(self):
        class Stuck(ModuleBroker):
            def order_send(self, req):
                if req.get('position'):
                    self.closes.append(dict(req))
                    return types.SimpleNamespace(retcode=10027, comment='AutoTrading disabled by client',
                                                 order=0, deal=0, price=0.0)
                return ModuleBroker.order_send(self, req)
        out = execution.send(Stuck(), 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertFalse(out['ok'])
        self.assertFalse(out['closed'])
        self.assertIn('close it in MetaTrader 5 now', out['comment'])

    def test_mcp_close_position_is_used_when_available(self):
        class Link:
            closed = []

            def close_position(self, ticket):
                self.closed.append(ticket)
                return True
        link = Link()
        ok, why = execution.flatten(link, 'V75', 'SELL', 1234, 0.1)
        self.assertTrue(ok, why)
        self.assertEqual(link.closed, [1234])


if __name__ == '__main__':
    unittest.main()
