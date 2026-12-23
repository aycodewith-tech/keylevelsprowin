import time
import unittest

from app import Bar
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


if __name__ == '__main__':
    unittest.main()
