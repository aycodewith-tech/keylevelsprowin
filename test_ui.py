"""Tests for the View-chart renderer and the manual "Enter now" order path."""
import base64
import io
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import chartimg
import manual


def bars(n=60, start=100.0, step=0.25):
    out = []
    for i in range(n):
        o = start + i * step
        out.append(dict(time=1700000000 + i * 3600, open=o, high=o + 1.5, low=o - 1.25,
                        close=o + (0.4 if i % 2 == 0 else -0.4)))
    return out


class ChartImageTests(unittest.TestCase):
    def test_render_draws_a_png_with_candles(self):
        png = chartimg.render(bars(), title='SYNTHETIC · H1', subtitle='unit test', level=103.0)
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        from PIL import Image
        img = Image.open(io.BytesIO(png))
        self.assertEqual(img.size, (1120, 620))
        colours = dict((c, n) for n, c in img.convert('RGB').getcolors(maxcolors=1000000))
        self.assertGreater(colours.get(chartimg.UP, 0), 100)       # bullish bodies drawn
        self.assertGreater(colours.get(chartimg.DOWN, 0), 100)     # bearish bodies drawn
        self.assertGreater(colours.get(chartimg.ACCENT, 0), 100)   # last-price marker
        self.assertGreater(colours.get(chartimg.GOLD, 0), 100)     # signal level marker

    def test_render_refuses_empty_input(self):
        with self.assertRaises(ValueError):
            chartimg.render([])

    def test_chart_payload_is_a_data_uri(self):
        info = types.SimpleNamespace(digits=2, select=True)
        with patch.object(chartimg, 'link', return_value=object()), \
             patch.object(chartimg, 'fetch', return_value=(bars(30), info)):
            out = chartimg.chart('Volatility 75 Index', 'H1')
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['image'].startswith('data:image/png;base64,'))
        self.assertEqual(out['bars'], 30)
        self.assertIn('Volatility 75 Index', out['note'])
        raw = base64.b64decode(out['image'].split(',', 1)[1])
        self.assertEqual(raw[:8], b'\x89PNG\r\n\x1a\n')

    def test_bad_frame_and_bad_symbol_are_reported_not_raised(self):
        self.assertFalse(chartimg.chart('Volatility 75 Index', 'X9')['ok'])
        self.assertFalse(chartimg.chart('', 'H1')['ok'])
        with patch.object(chartimg, 'link', side_effect=RuntimeError('no terminal')):
            out = chartimg.chart('Volatility 75 Index', 'H1')
        self.assertFalse(out['ok'])
        self.assertIn('no terminal', out['error'])


class FakeMT5:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    TRADE_RETCODE_DONE = 10009
    ORDER_TIME_GTC = 0
    ORDER_FILLING_IOC = 1

    def __init__(self, bid=100.0, ask=100.05, equity=1000.0):
        self.bid, self.ask, self.equity = bid, ask, equity
        self.sent, self.checks = [], []
        self.position = None

    def last_error(self):
        return (1, 'Success')

    def account_info(self):
        return types.SimpleNamespace(login=101888799, equity=self.equity, balance=self.equity, currency='USD')

    def symbol_info(self, name):
        return types.SimpleNamespace(select=True, digits=2, point=0.01, trade_tick_size=0.01,
                                     trade_tick_value=0.1, volume_min=0.01, volume_max=100.0,
                                     volume_step=0.01, trade_stops_level=0, spread=0)

    def symbol_info_tick(self, name):
        return types.SimpleNamespace(bid=self.bid, ask=self.ask, time=1700000000)

    def positions_get(self):
        return (self.position,) if self.position else ()

    def order_check(self, req):
        self.checks.append(dict(req))
        return types.SimpleNamespace(retcode=0, comment='Done')

    def order_send(self, req):
        self.sent.append(dict(req))
        self.position = types.SimpleNamespace(ticket=555, sl=req.get('sl'), tp=req.get('tp'))
        return types.SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=555, price=req['price'], comment='Done')


class ManualEntryTests(unittest.TestCase):
    def desk(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        desk = app.Desk(Path(d.name) / 'state.json')
        return desk

    def test_preview_and_send_use_the_typed_sl_and_tp(self):
        desk, fake = self.desk(), FakeMT5()
        with patch.object(manual, 'link', return_value=fake):
            preview = manual.order(desk, 'Volatility 75 Index', 'BUY', 0.1, 95.0, 115.0, send=False)
            self.assertTrue(preview['ok'], preview['reasons'])
            self.assertEqual((preview['side'], preview['entry'], preview['sl'], preview['tp']), ('BUY', 100.05, 95.0, 115.0))
            self.assertAlmostEqual(preview['rr'], 2.96, places=2)   # 14.95 / 5.05 from the live ask
            self.assertTrue(preview['manual'])
            self.assertEqual(fake.sent, [])                     # preview never sends
            sent = manual.order(desk, 'Volatility 75 Index', 'BUY', 0.1, 95.0, 115.0, send=True)
        self.assertTrue(sent['ok'], sent['reasons'])
        self.assertTrue(sent['result']['ok'])
        self.assertTrue(sent['result']['sl_tp_verified'])
        self.assertEqual(sent['result']['ticket'], 555)
        self.assertEqual(len(fake.checks), 1)                   # order_check ran first
        req = fake.sent[0]
        self.assertEqual((req['sl'], req['tp'], req['volume'], req['price']), (95.0, 115.0, 0.1, 100.05))
        self.assertEqual(req['type'], fake.ORDER_TYPE_BUY)
        self.assertEqual(desk.trades[0]['ticket'], 555)
        self.assertTrue(desk.trades[0]['verified'])
        self.assertEqual(desk.trades[0]['pattern'], manual.PATTERN)
        self.assertEqual(desk.ledger['times'], [desk.trades[0]['time']])

    def test_sell_side_uses_bid_and_sell_type(self):
        desk, fake = self.desk(), FakeMT5()
        with patch.object(manual, 'link', return_value=fake):
            out = manual.order(desk, 'Volatility 75 Index', 'SELL', 0.1, 105.0, 85.0, send=True)
        self.assertTrue(out['ok'], out['reasons'])
        self.assertEqual(out['entry'], 100.0)
        self.assertEqual(fake.sent[0]['type'], fake.ORDER_TYPE_SELL)
        self.assertEqual((fake.sent[0]['sl'], fake.sent[0]['tp']), (105.0, 85.0))

    def test_gate_still_refuses_bad_stops_targets_and_lots(self):
        desk, fake = self.desk(), FakeMT5()
        with patch.object(manual, 'link', return_value=fake):
            wrong = manual.order(desk, 'V75', 'BUY', 0.1, 101.0, 120.0)      # stop above the ask
            self.assertFalse(wrong['ok'])
            self.assertTrue(any('wrong side' in r for r in wrong['reasons']), wrong['reasons'])
            cheap = manual.order(desk, 'V75', 'BUY', 0.1, 99.0, 101.0)       # ~2R but below min_rr? 1R
            self.assertFalse(cheap['ok'])
            self.assertTrue(any('reward:risk' in r for r in cheap['reasons']), cheap['reasons'])
            fat = manual.order(desk, 'V75', 'BUY', 5.0, 95.0, 115.0)         # above the lot cap
            self.assertFalse(fat['ok'])
            self.assertTrue(any('lot cap' in r for r in fat['reasons']), fat['reasons'])
            self.assertEqual(manual.order(desk, 'V75', 'BUY', 0.1, '', 115.0)['ok'], False)
            self.assertEqual(manual.order(desk, '', 'BUY', 0.1, 95.0, 115.0)['ok'], False)
            self.assertEqual(manual.order(desk, 'V75', 'HOLD', 0.1, 95.0, 115.0)['ok'], False)
            desk.settings['trade']['live'] = False
            off = manual.order(desk, 'V75', 'BUY', 0.1, 95.0, 115.0, send=True)
            self.assertFalse(off['ok'])
            self.assertIn('preview only', off['reasons'][0])
        self.assertEqual(fake.sent, [])                          # nothing ever reached the broker
        self.assertEqual(desk.trades, [])

    def test_broker_refusal_is_reported(self):
        desk, fake = self.desk(), FakeMT5()
        fake.order_send = lambda req: types.SimpleNamespace(retcode=10016, comment='Invalid stops')
        with patch.object(manual, 'link', return_value=fake):
            out = manual.order(desk, 'V75', 'BUY', 0.1, 95.0, 115.0, send=True)
        self.assertFalse(out['ok'])
        self.assertTrue(any('Invalid stops' in r for r in out['reasons']), out['reasons'])
        self.assertEqual(desk.trades, [])


class BridgeContractTests(unittest.TestCase):
    def test_bridge_exposes_chart_and_manual_entry(self):
        with tempfile.TemporaryDirectory() as d:
            bridge = app.Bridge(app.Desk(Path(d) / 'state.json'))
            self.assertTrue(callable(getattr(bridge, 'chart_image', None)))
            self.assertTrue(callable(getattr(bridge, 'trade_manual', None)))
            fake = {'ok': True, 'image': 'data:image/png;base64,AA'}
            with patch('app.chartimg.chart', return_value=fake) as chart:
                out = bridge.chart_image('Volatility 75 Index', 'H1', 1.5)
            self.assertEqual(out, fake)
            chart.assert_called_once_with('Volatility 75 Index', 'H1', 1.5)
            with patch('app.manual.order', return_value={'ok': True}) as order:
                bridge.trade_manual('V75', 'BUY', 0.1, 95.0, 115.0)
            self.assertEqual(order.call_args[0][1:6], ('V75', 'BUY', 0.1, 95.0, 115.0))
            self.assertTrue(order.call_args[1]['send'])


class MarkupContractTests(unittest.TestCase):
    """The dashboard must keep every id the scripts rely on, plus the new popup ids."""
    IDS = ['connection', 'asof', 'scan', 'alarm', 'alarmDetail', 'duration', 'snooze', 'resume', 'ack',
           'test', 'transport', 'metrics', 'steps', 'matrix', 'rules', 'tradeGrid', 'saveTrade',
           'tradeMessage', 'tradeLog', 'positions', 'orders', 'deals', 'alertLog', 'symbols', 'directory',
           'brokerSymbols', 'add', 'interval', 'save', 'settingMessage', 'errors', 'runtime', 'autoState',
           'autoOn', 'autoTrade', 'autoLots', 'autoEntry', 'autoGrid', 'saveAuto', 'autoMessage',
           'autoSignals', 'autoLog', 'journalCards', 'journalAccount', 'journalSymbols', 'journalDays',
           'connMode', 'applyConn', 'connMessage', 'connTable', 'signalModal', 'signalTitle', 'closeSignal',
           'signalTable', 'signalNote', 'signalTrade', 'ticketBox', 'ticketTitle', 'ticketState',
           'closeTicket', 'ticketTable', 'ticketReasons', 'lots', 'confirmOrder', 'sendOrder',
           'ticketMessage', 'chartModal', 'chartTitle', 'closeChart', 'chartImg', 'chartNote',
           'chartRefresh', 'chartTrade', 'ticketSl', 'ticketTp', 'enterNow', 'enterSymbol', 'enterSide',
           'enterLots', 'enterSl', 'enterTp', 'enterConfirm', 'enterPreview', 'enterTable', 'enterMessage',
           'stepCount', 'scannerNote', 'offSteps', 'confirmMode', 'saveConfirm', 'confirmMessage',
           'autoSize', 'autoRiskNote', 'autoMode', 'alertMode']

    def test_dashboard_keeps_every_id_and_loads_the_new_scripts(self):
        html = (Path(__file__).resolve().parent / 'dashboard.html').read_text(encoding='utf-8')
        missing = [i for i in self.IDS if ('id="%s"' % i) not in html]
        self.assertEqual(missing, [])
        for script in ('dashboard.js', 'trade.js', 'panel.js', 'chart.js', 'enter.js'):
            self.assertIn('src="%s"' % script, html)
        self.assertIn('role="tab"', html)

    def test_step_visibility_countdown_and_sizing_wiring(self):
        here = Path(__file__).resolve().parent
        dash = (here / 'dashboard.js').read_text(encoding='utf-8')
        panel = (here / 'panel.js').read_text(encoding='utf-8')
        html = (here / 'dashboard.html').read_text(encoding='utf-8')
        # scanner renders only the steps that are on, and lists the off ones separately
        self.assertIn('onFrames', dash)
        self.assertIn("$('offSteps')", dash)
        self.assertIn("$('stepCount')", dash)
        self.assertIn('data-close', dash)                 # countdown target on cards and cells
        self.assertIn('frame_seconds', dash)
        self.assertIn('setInterval(tickCountdowns', dash)
        # confirmation mode select + handler
        self.assertIn('confirm_settings', panel)
        self.assertIn('id="confirmMode"', html)
        # auto-trade sizing mode + emptied-step warning
        self.assertIn('size_mode', panel)
        self.assertIn('id="autoSize"', html)
        self.assertIn('blocked', panel)
        # confirmation mode: single step vs multi-step confirmation, for auto and for alerts
        self.assertIn('id="autoMode"', html)
        self.assertIn('id="alertMode"', html)
        self.assertIn("$('autoMode').value", panel)
        self.assertIn("$('alertMode').value", panel)
        self.assertIn('multi', panel)


if __name__ == '__main__':
    unittest.main()
