"""Tests for the Chart section data feed, the per-step alert filter and the new UI hooks.

Nothing here changes the signal detection, the ticket maths or the execution gate:
chartdata/alert_rules are read-only helpers and the UI tests only read the files.
"""
import json
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import alert_rules
import app
import auto_signal
import chartdata
import chartimg
from app import Bridge, Desk, FRAMES

HERE = Path(__file__).resolve().parent


def bars(n=80, start=100.0, step=0.5):
    out = []
    for i in range(n):
        o = start + i * step
        out.append(dict(time=1700000000 + i * 300, open=o, high=o + 1.5, low=o - 1.25, close=o + 0.25))
    return out


class ChartDataTests(unittest.TestCase):
    def test_frame_seconds_match_the_scanner_frames(self):
        self.assertEqual(chartdata.FRAME_SECONDS, app.FRAMES)

    def test_series_returns_json_ready_bars_and_the_countdown(self):
        info = types.SimpleNamespace(digits=2)
        tick = types.SimpleNamespace(bid=101.0, ask=101.5, time=1700020000)
        link = types.SimpleNamespace(symbol_info_tick=lambda s: tick)
        with patch.object(chartimg, 'link', return_value=link), \
             patch.object(chartimg, 'fetch', return_value=(bars(30), info)):
            out = chartdata.series('Volatility 75 Index', 'M5', 30)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['frame'], 'M5')
        self.assertEqual(out['digits'], 2)
        self.assertEqual(len(out['bars']), 30)
        self.assertEqual(out['bars'][0], [1700000000, 100.0, 101.5, 98.75, 100.25])
        self.assertEqual(out['frame_seconds'], 300)
        self.assertEqual(out['closes_at'], out['bars'][-1][0] + 300)
        self.assertEqual(out['price'], {'bid': 101.0, 'ask': 101.5, 'time': 1700020000})
        self.assertIn('Volatility 75 Index', out['note'])
        json.dumps(out)                            # the webview bridge must be able to serialise it

    def test_count_is_clamped_and_a_missing_tick_does_not_break_the_chart(self):
        info = types.SimpleNamespace(digits=3)
        link = types.SimpleNamespace(symbol_info_tick=lambda s: None)
        with patch.object(chartimg, 'link', return_value=link), \
             patch.object(chartimg, 'fetch', return_value=(bars(60), info)) as fetch:
            out = chartdata.series('X', 'M1', 99999)
        self.assertEqual(fetch.call_args[0][3], chartdata.MAX_COUNT)
        self.assertEqual(out['price'], {'bid': 0.0, 'ask': 0.0, 'time': 0})
        with patch.object(chartimg, 'link', return_value=link), \
             patch.object(chartimg, 'fetch', return_value=(bars(60), info)) as fetch:
            chartdata.series('X', 'M1', 1)
        self.assertEqual(fetch.call_args[0][3], chartdata.MIN_COUNT)

    def test_bad_frame_and_empty_symbol_are_reported_not_raised(self):
        bad = chartdata.series('Volatility 75 Index', 'NOPE')
        self.assertFalse(bad['ok'])
        self.assertIn('Unknown timeframe', bad['error'])
        self.assertFalse(chartdata.series('', 'M1')['ok'])

    def test_link_failure_is_reported_not_raised(self):
        with patch.object(chartimg, 'link', side_effect=RuntimeError('terminal closed')):
            out = chartdata.series('Volatility 75 Index', 'H1')
        self.assertFalse(out['ok'])
        self.assertIn('terminal closed', out['error'])


class AlertRuleTests(unittest.TestCase):
    def test_defaults_alert_on_every_pattern(self):
        d = alert_rules.defaults(FRAMES)
        self.assertFalse(d['filter'])
        self.assertEqual(d['requirements']['H1'], alert_rules.options('H1'))
        self.assertEqual(len(d['requirements']['M1']), 4)
        self.assertEqual(sorted(d['requirements']), sorted(FRAMES))

    def test_cleaned_validates_and_keeps_an_emptied_step_empty(self):
        out = alert_rules.cleaned({'filter': True, 'requirements': {'H1': ['CRT', 'bogus'], 'M1': []}}, FRAMES)
        self.assertTrue(out['filter'])
        self.assertEqual(out['requirements']['H1'], ['CRT'])
        self.assertEqual(out['requirements']['M1'], [])
        self.assertEqual(out['requirements']['D1'], alert_rules.options('D1'))
        again = alert_rules.cleaned({}, FRAMES, out)
        self.assertTrue(again['filter'])
        self.assertEqual(again['requirements']['H1'], ['CRT'])
        self.assertEqual(alert_rules.cleaned('nonsense', FRAMES, out)['filter'], True)

    def test_mode_defaults_to_single_step_and_is_validated(self):
        self.assertEqual(alert_rules.defaults(FRAMES)['mode'], 'single')
        self.assertEqual(alert_rules.cleaned({'mode': 'multi'}, FRAMES)['mode'], 'multi')
        self.assertEqual(alert_rules.cleaned({'mode': 'nonsense'}, FRAMES)['mode'], 'single')
        kept = alert_rules.cleaned({'mode': 'multi'}, FRAMES)
        self.assertEqual(alert_rules.cleaned({}, FRAMES, kept)['mode'], 'multi')

    def test_allows_and_select(self):
        hits = [{'pattern': 'CRT', 'side': 'bullish'}, {'pattern': 'FVG retest', 'side': 'bearish'}]
        self.assertEqual(alert_rules.select({'filter': False}, 'H1', hits), hits)
        rule = {'filter': True, 'requirements': {'H1': ['CRT']}}
        self.assertEqual(alert_rules.select(rule, 'H1', hits), [hits[0]])
        self.assertEqual(alert_rules.select({'filter': True, 'requirements': {'H1': []}}, 'H1', hits), [])
        self.assertEqual(alert_rules.select(rule, 'M5', hits), hits)      # a step with no rule is untouched


class AlertFilterDeskTests(unittest.TestCase):
    def desk(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return Desk(Path(d.name) / 'state.json'), Path(d.name) / 'state.json'

    def row(self, t, *patterns):
        return [{'symbol': 'Ex', 'frame': 'H1', 'candle': t,
                 'hits': [{'pattern': p, 'side': 'bullish', 'level': 2} for p in patterns]}]

    def test_snapshot_carries_the_alert_filter_and_is_json(self):
        desk, _ = self.desk()
        snap = desk.snapshot()
        view = snap['alert_filter']
        self.assertFalse(view['filter'])
        self.assertEqual(sorted(view['options']), sorted(FRAMES))
        self.assertEqual(view['requirements']['M1'], alert_rules.options('M1'))
        json.dumps(snap)

    def test_filter_off_alerts_on_every_candidate_like_before(self):
        desk, _ = self.desk()
        desk.apply(self.row(100, 'CRT'), desk.settings, 0)
        desk.apply(self.row(200, 'CRT'), desk.settings, 0)
        self.assertEqual(len(desk.alerts), 1)
        self.assertEqual(len(desk.alerts[0]['hits']), 1)

    def test_filter_on_only_alerts_for_the_ticked_patterns(self):
        desk, path = self.desk()
        out = Bridge(desk).alert_settings({'filter': True, 'requirements': {'H1': ['FVG retest']}})
        self.assertTrue(out['ok'])
        self.assertTrue(desk.settings['alerts']['filter'])
        desk.apply(self.row(100, 'CRT'), desk.settings, 0)             # not ticked -> no alert
        self.assertEqual(desk.alerts, [])
        self.assertEqual(desk.seen['Ex|H1'], 100)                      # ...but the candle was still seen
        desk.apply(self.row(200, 'FVG retest', 'CRT'), desk.settings, 0)
        self.assertEqual(len(desk.alerts), 1)
        self.assertEqual([h['pattern'] for h in desk.alerts[0]['hits']], ['FVG retest'])
        again = Desk(path)                                             # the filter persists
        self.assertTrue(again.settings['alerts']['filter'])
        self.assertEqual(again.settings['alerts']['requirements']['H1'], ['FVG retest'])
        self.assertEqual(len(again.alerts), 1)

    def matrix(self, t, side='bullish', miss=None, opposite=None):
        """One scan matrix row per step, the way app.collect() returns them."""
        out = []
        for tf in FRAMES:
            pattern = ('CHoCH + inducement ' + auto_signal.ARROW + ' order block') if tf == 'M1' else 'FVG retest'
            hits = [] if tf == miss else [{'pattern': pattern,
                                           'side': 'bearish' if tf == opposite else side,
                                           'level': 2, 'stop': 1}]
            out.append({'symbol': 'Ex', 'frame': tf, 'candle': t, 'hits': hits})
        return out

    def test_multi_step_alert_only_rings_when_every_step_confirms(self):
        desk, path = self.desk()
        out = Bridge(desk).alert_settings({'mode': 'multi'})
        self.assertEqual(out['alert_filter']['mode'], 'multi')
        self.assertEqual(desk.snapshot()['alert_filter']['mode'], 'multi')
        desk.apply(self.matrix(100), desk.settings, 0)               # baseline: no alert
        self.assertEqual(desk.alerts, [])
        desk.apply(self.matrix(200, miss='D1'), desk.settings, 0)    # first step silent -> no chain
        self.assertEqual(desk.alerts, [])
        desk.apply(self.matrix(300, opposite='D1'), desk.settings, 0)   # first step fights the rest
        self.assertEqual(desk.alerts, [])
        desk.apply(self.matrix(400, miss='M1'), desk.settings, 0)    # the entry step is silent -> no chain
        self.assertEqual(desk.alerts, [])
        desk.apply(self.matrix(500), desk.settings, 0)               # every step confirms -> one alert
        self.assertEqual(len(desk.alerts), 1)
        self.assertEqual(desk.alerts[0]['frame'], 'M1')              # it triggers on the entry step
        self.assertEqual(desk.alerts[0]['confirmation'], 'multi')
        self.assertEqual(Desk(path).settings['alerts']['mode'], 'multi')   # the mode persists
        desk.apply(self.matrix(500), desk.settings, 0)               # same candle -> not repeated
        self.assertEqual(len(desk.alerts), 1)

    def test_multi_step_alert_uses_the_per_step_ticks(self):
        desk, _ = self.desk()
        Bridge(desk).alert_settings({'mode': 'multi', 'filter': True, 'requirements': {
            'M1': ['MSS + inducement ' + auto_signal.ARROW + ' breaker block']}})
        desk.apply(self.matrix(100), desk.settings, 0)               # baseline
        desk.apply(self.matrix(200), desk.settings, 0)               # M1 pattern is not ticked -> no chain
        self.assertEqual(desk.alerts, [])
        Bridge(desk).alert_settings({'requirements': {'M1': auto_signal.M1_OPTIONS}})
        desk.apply(self.matrix(300), desk.settings, 0)               # ticked again -> confirms
        self.assertEqual(len(desk.alerts), 1)
        self.assertEqual(desk.alerts[0]['confirmation'], 'multi')

    def test_single_step_alert_mode_is_the_old_per_step_behaviour(self):
        desk, _ = self.desk()
        self.assertEqual(desk.snapshot()['alert_filter']['mode'], 'single')
        desk.apply(self.matrix(100), desk.settings, 0)               # baseline
        desk.apply(self.matrix(200, miss='D1'), desk.settings, 0)    # D1 is silent, the rest still alert
        self.assertEqual(len(desk.alerts), len(FRAMES) - 1)
        self.assertTrue(all(a['confirmation'] == 'single' for a in desk.alerts))

    def test_bridge_chart_series_uses_the_chartdata_feed(self):
        desk, _ = self.desk()
        with patch('app.chartdata.series', return_value={'ok': True, 'bars': []}) as feed:
            out = Bridge(desk).chart_series('V75', 'M5')
            self.assertTrue(out['ok'])
            self.assertEqual(feed.call_args[0][0:3], ('V75', 'M5', chartdata.COUNT))
            Bridge(desk).chart_series('V75', 'M5', 400)
            self.assertEqual(feed.call_args[0][2], 400)


class ChartUiTests(unittest.TestCase):
    SCRIPTS = ('dashboard.js', 'trade.js', 'panel.js', 'chart.js', 'enter.js', 'chartpro.js')

    def setUp(self):
        self.html = (HERE / 'dashboard.html').read_text(encoding='utf-8')

    def test_chart_tab_and_section_exist(self):
        self.assertIn('id="tab-chart"', self.html)
        self.assertIn('aria-controls="chartSection"', self.html)
        self.assertIn('id="chartSection"', self.html)
        for ident in ('chartCanvas', 'chartSymbol', 'chartFrames', 'chartBars', 'chartTools', 'chartCountdown',
                      'chartLive', 'chartReadout', 'chartUndo', 'chartClear', 'chartFit', 'chartHint',
                      'chartMsg', 'chartTab'):
            self.assertIn('id="%s"' % ident, self.html)

    def test_every_charting_tool_and_the_alert_grid_are_in_the_page(self):
        for tool in ('cursor', 'trend', 'hline', 'rect', 'fib'):
            self.assertIn('data-tool="%s"' % tool, self.html)
        for ident in ('alertGrid', 'alertFilterOn', 'saveAlerts', 'alertMessage'):
            self.assertIn('id="%s"' % ident, self.html)

    def test_confirmation_mode_selectors_are_in_the_page(self):
        self.assertIn('id="autoMode"', self.html)
        self.assertIn('id="alertMode"', self.html)
        self.assertIn('Single step', self.html)
        self.assertIn('Multi-step confirmation', self.html)

    def test_every_referenced_script_exists_and_is_loaded(self):
        srcs = re.findall(r'<script src="([^"]+)"', self.html)
        self.assertEqual(srcs, list(self.SCRIPTS))
        for src in srcs:
            self.assertTrue((HERE / src).is_file(), src)

    def test_chart_engine_refreshes_every_second_and_keeps_drawings(self):
        js = (HERE / 'chartpro.js').read_text(encoding='utf-8')
        self.assertIn('api.chart_series', js)
        self.assertIn('setInterval(tick, 1000)', js)
        for word in ('trend', 'hline', 'rect', 'fib', 'localStorage', 'tickCountdown'):
            self.assertIn(word, js)

    def test_every_element_the_scripts_look_up_exists_in_the_page(self):
        ids = set(re.findall(r'\bid="([^"]+)"', self.html))
        created = {'alertState', 'tr_sl_mode', 'tr_tp_mode', 'tr_live'}   # built by panel.js / trade.js at run time
        missing = []
        for name in self.SCRIPTS:
            js = (HERE / name).read_text(encoding='utf-8')
            for ref in re.findall(r"\$\('([A-Za-z0-9_ -]+)'\)", js):
                if ref not in ids and ref not in created:
                    missing.append((name, ref))
        self.assertEqual(missing, [])

    def test_single_step_escape_button_is_in_the_page_and_wired(self):
        # a switched-on step with nothing ticked blocks multi-step confirmation; the
        # Auto tab says so in those words and offers a one-click switch to single step
        self.assertIn('id="autoToSingle"', self.html)
        self.assertIn('id="autoFix"', self.html)
        self.assertIn('Use single step instead', self.html)
        js = (HERE / 'panel.js').read_text(encoding='utf-8')
        for word in ("$('autoFix').hidden = !(multi && blocked.length)",
                     "$('autoToSingle').onclick",
                     "$('autoMode').value = 'single'",
                     'Multi-step confirmation is ON'):
            self.assertIn(word, js)

    def test_alert_filter_panel_is_wired_in_panel_js(self):
        js = (HERE / 'panel.js').read_text(encoding='utf-8')
        for word in ('alertGrid', 'alert_settings', 'renderAlertFilter', 'alertFilterOn', 'alertMode'):
            self.assertIn(word, js)
        self.assertIn('renderAlertFilter(s)', js)


if __name__ == '__main__':
    unittest.main()
