import time
import types
import unittest
from unittest.mock import patch

from app import Bar
import execution
from execution import gate
from m1_strategy import detect_m1, pivots
from trading import TRADE_DEFAULT, build, cleaned

INFO = {'digits': 2, 'point': 0.01, 'trade_tick_size': 0.01, 'trade_tick_value': 0.1,
        'volume_min': 0.01, 'volume_max': 100.0, 'volume_step': 0.01}
HIT = {'pattern': 'demo', 'side': 'bullish', 'stop': 95.0, 'note': ''}


class TicketTests(unittest.TestCase):
    def test_structure_ticket_sizes_to_the_cap(self):
        t = build(dict(TRADE_DEFAULT), HIT, 100.0, INFO, 1000.0, '')
        self.assertTrue(t['ok'], t['reasons'])
        self.assertEqual((t['side'], t['sl'], t['tp']), ('BUY', 95.0, 115.0))
        self.assertEqual(t['lots'], 0.1)
        self.assertAlmostEqual(t['risk'], 5.0)
        self.assertAlmostEqual(t['rr'], 3.0)

    def test_lot_above_cap_and_wrong_side_are_refused(self):
        self.assertFalse(build(dict(TRADE_DEFAULT), HIT, 100.0, INFO, 1000.0, 0.5)['ok'])
        self.assertFalse(build(dict(TRADE_DEFAULT), dict(HIT, stop=101.0), 100.0, INFO, 1000.0, '')['ok'])

    def test_min_rr_and_tp_ceiling(self):
        self.assertFalse(build(dict(TRADE_DEFAULT, rr=1.0, min_rr=1.5), HIT, 100.0, INFO, 1000.0, '')['ok'])
        self.assertFalse(build(dict(TRADE_DEFAULT, tp_mode='percent', tp_pct=50.0), HIT, 100.0, INFO, 1000.0, '')['ok'])

    def test_gate_blocks_open_cooldown_and_drawdown(self):
        now = time.time()
        trade = dict(TRADE_DEFAULT)
        self.assertFalse(gate(trade, {'times': []}, 100.0, now, open_count=1)['ok'])
        self.assertFalse(gate(trade, {'times': [now - 10]}, 100.0, now, 0)['ok'])
        self.assertFalse(gate(trade, {'times': [], 'peak_equity': 1000.0}, 500.0, now, 0)['ok'])
        self.assertTrue(gate(trade, {'times': [], 'peak_equity': 1000.0}, 990.0, now, 0)['ok'])

    def test_cleaned_clamps(self):
        out = cleaned({'risk_pct': 999, 'sl_mode': 'nonsense', 'max_lot': -5})
        self.assertEqual(out['risk_pct'], 100.0)
        self.assertEqual(out['sl_mode'], TRADE_DEFAULT['sl_mode'])
        self.assertEqual(out['max_lot'], 0.01)


class M1Tests(unittest.TestCase):
    def test_flat_market_has_no_signal(self):
        bars = [Bar(i, 10, 12, 8, 10) for i in range(40)]
        self.assertEqual(detect_m1(bars), [])

    def test_pivots_need_two_bars_confirmation(self):
        bars = [Bar(i, 10, 12, 8, 10) for i in range(6)]
        bars += [Bar(6, 10, 20, 9, 19)]
        bars += [Bar(i, 19, 20, 18, 19) for i in range(7, 12)]
        highs, lows = pivots(bars)
        self.assertIn((6, 20), highs)


class FakeBroker:
    """Minimal MetaTrader5 surface for execution.send: one scripted answer per order_send."""

    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    TRADE_RETCODE_DONE = 10009

    def __init__(self, retcodes=(), bid=100.0, ask=100.05):
        self.retcodes = list(retcodes)
        self.bid, self.ask = bid, ask
        self.sent, self.positions = [], []

    def order_check(self, req):
        return types.SimpleNamespace(retcode=0, comment='Done')

    def symbol_info_tick(self, symbol):
        return types.SimpleNamespace(bid=self.bid, ask=self.ask, time=1700000000)

    def positions_get(self):
        return tuple(self.positions)

    def last_error(self):
        return (0, 'ok')

    def order_send(self, req):
        self.sent.append(dict(req))
        code = self.retcodes.pop(0) if self.retcodes else self.TRADE_RETCODE_DONE
        if code != self.TRADE_RETCODE_DONE:
            return types.SimpleNamespace(retcode=code, comment='Requote', order=0, deal=0, price=0.0)
        self.positions.append(types.SimpleNamespace(ticket=900, sl=req['sl'], tp=req['tp'],
                                                    price_open=req['price'], volume=req['volume']))
        return types.SimpleNamespace(retcode=code, order=900, price=req['price'], comment='Done')


class BrokerReasonTests(unittest.TestCase):
    def test_reason_names_the_retcode_and_what_to_do(self):
        import tickets
        self.assertIn('Algo Trading', tickets.broker_reason({'comment': 'refused', 'retcode': 10027}))
        self.assertIn('requote', tickets.broker_reason({'comment': 'refused', 'retcode': 10004}))
        self.assertEqual(tickets.broker_reason({'comment': 'nope', 'retcode': 12345}),
                         'broker: nope (retcode 12345)')


class SendRetryTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(execution, 'RETRY_DELAY', 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_requote_is_retried_and_then_fills(self):
        broker = FakeBroker(retcodes=[10004, 10009])          # REQUOTE, then done
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['ticket'], 900)
        self.assertTrue(out['sl_tp_verified'])
        self.assertEqual(len(broker.sent), 2)
        self.assertEqual(broker.sent[0]['price'], 100.05)      # first try at the original price
        self.assertEqual((broker.sent[1]['sl'], broker.sent[1]['tp']), (95.0, 115.0))

    def test_retry_uses_the_live_tick_after_a_requote(self):
        class Moving(FakeBroker):
            def order_send(self, req):
                out = FakeBroker.order_send(self, req)
                if len(self.sent) == 1:
                    self.ask = 100.40                          # quote moves after the first refusal
                return out
        broker = Moving(retcodes=[10004, 10009])
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertTrue(out['ok'], out)
        self.assertEqual([r['price'] for r in broker.sent], [100.05, 100.40])

    def test_other_refusals_are_not_retried(self):
        broker = FakeBroker(retcodes=[10016])                  # invalid stops: permanent
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertFalse(out['ok'])
        self.assertEqual(out['retcode'], 10016)
        self.assertEqual(len(broker.sent), 1)

    def test_terminal_with_algo_trading_off_is_refused_with_the_reason(self):
        broker = FakeBroker()
        broker.terminal_info = lambda: types.SimpleNamespace(trade_allowed=False)
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertFalse(out['ok'])
        self.assertEqual(out['retcode'], 10027)
        self.assertIn('Algo Trading', out['comment'])
        self.assertEqual(broker.sent, [])

    def test_retries_are_bounded(self):
        broker = FakeBroker(retcodes=[10004, 10004, 10004, 10009])
        out = execution.send(broker, 'V75', 'BUY', 0.1, 100.05, 95.0, 115.0)
        self.assertFalse(out['ok'])
        self.assertEqual(out['retcode'], 10004)
        self.assertEqual(len(broker.sent), execution.SEND_ATTEMPTS)
        self.assertEqual(broker.positions, [])


if __name__ == '__main__':
    unittest.main()
