'use strict';
/* View chart popup: pulls the live chart image for one symbol + timeframe from MT5. */
let chartCurrent = null;

function chartClose() {
  $('chartModal').hidden = true;
  chartCurrent = null;
  $('chartImg').removeAttribute('src');
}

async function chartLoad() {
  const c = chartCurrent;
  if (!c) return;
  $('chartNote').textContent = 'Fetching the live ' + names[c.frame] + ' chart for ' + c.symbol + ' from MetaTrader 5…';
  $('chartRefresh').disabled = true;
  try {
    const r = await window.pywebview.api.chart_image(c.symbol, c.frame, c.level === undefined ? null : c.level);
    if (chartCurrent !== c) return;
    if (!r || !r.ok) {
      $('chartImg').removeAttribute('src');
      $('chartNote').textContent = 'Chart unavailable — ' + ((r && r.error) || 'no answer from the terminal');
      return;
    }
    $('chartImg').src = r.image;
    $('chartNote').textContent = r.note || '';
  } catch (e) {
    $('chartNote').textContent = 'Chart unavailable — ' + String(e);
  } finally {
    $('chartRefresh').disabled = false;
  }
}

function openChart(symbol, frame, level) {
  chartCurrent = {symbol: symbol, frame: frame, level: (level === undefined ? null : level)};
  $('chartTitle').textContent = symbol + ' · ' + names[frame] + ' · ' + frame;
  $('chartImg').removeAttribute('src');
  $('chartModal').hidden = false;
  chartLoad();
}

$('closeChart').onclick = chartClose;
$('chartTab').onclick = () => {
  const c = chartCurrent;
  if (!c) return;
  chartClose();
  if (typeof showTab === 'function') showTab('chartSection');
  if (window.ChartPro) window.ChartPro.show(c.symbol, c.frame);
};
$('chartRefresh').onclick = chartLoad;
$('chartTrade').onclick = () => {
  const c = chartCurrent;
  if (!c) return;
  const snap = lastSnap || {};
  const row = (snap.signals || []).find(r => r.symbol === c.symbol && r.frame === c.frame) || null;
  const hit = row && row.hits && row.hits[0];
  chartClose();
  if (hit) openTicket(c.symbol, c.frame, hit);
  else enterFromChart(c.symbol);
};
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('chartModal').hidden) chartClose();
});
