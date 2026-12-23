'use strict';
/* Popups + Auto signal generator + Journal + Connection panel.
   Reads only from the snapshot the dashboard already polls; all sends go through
   the same window.pywebview.api calls the rest of the UI uses. */

let signalCurrent = null;
let autoSeeded = false;
let autoSaved = {size: null, mode: null};   // the values the dashboard last painted
let alertSaved = {mode: null};

/* ------------------------------------------------------------------ popups */
function openSignal(symbol, frame, hit) {
  signalCurrent = {symbol, frame, hit};
  const bull = hit.side === 'bullish';
  const rows = [
    ['Symbol', symbol],
    ['Timeframe step', names[frame] + ' · ' + frame],
    ['Direction', bull ? 'Bullish — BUY side' : 'Bearish — SELL side'],
    ['Pattern', hit.pattern || '—'],
    ['Level', hit.level === undefined || hit.level === null ? '—' : val(hit.level)],
    ['Stop reference (wick)', hit.stop === undefined || hit.stop === null ? 'no structural stop' : val(hit.stop)],
    ['Note', hit.note || '—']
  ];
  if (hit.poi_low !== undefined) rows.push(['POI zone', val(hit.poi_low) + ' – ' + val(hit.poi_high)]);
  if (hit.poi) rows.push(['POI used', hit.poi]);
  if (hit.shift && hit.shift.time) rows.push(['MSS / CHoCH', (hit.shift.kind || '') + ' at ' + fmt(hit.shift.time)]);
  if (hit.inducement && hit.inducement.time) rows.push(['Inducement break', fmt(hit.inducement.time)]);
  $('signalTitle').textContent = symbol + ' · ' + frame + ' · ' + (hit.side || '');
  table('signalTable', ['Field', 'Value'], rows.map(r => [r[0], String(r[1])]), 'No signal selected.');
  $('signalNote').textContent = 'Trade now prices this signal on the live MT5 quote in the trade entry popup: entry, stop, target, R:R and risk, then you type the lot size.';
  $('signalModal').hidden = false;
  $('signalTrade').focus();
}

$('closeSignal').onclick = () => { $('signalModal').hidden = true; signalCurrent = null; };
$('signalTrade').onclick = () => {
  if (!signalCurrent) return;
  const c = signalCurrent;
  $('signalModal').hidden = true;
  signalCurrent = null;
  openTicket(c.symbol, c.frame, c.hit);
};

document.querySelectorAll('.modal').forEach(m => m.addEventListener('click', e => {
  if (e.target !== m) return;
  if (m.id === 'ticketBox') { $('closeTicket').click(); } else { m.hidden = true; signalCurrent = null; }
}));
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  if (!$('signalModal').hidden) { $('signalModal').hidden = true; signalCurrent = null; }
  else if (!$('ticketBox').hidden) { $('closeTicket').click(); }
});

/* ------------------------------------------------- auto signal generator */
function autoOptions(s) { return (s.auto && s.auto.options) || {}; }

function seedAuto(a) {
  $('autoOn').checked = !!a.enabled;
  $('autoTrade').checked = !!a.auto_trade;
  $('autoSize').value = a.size_mode === 'risk' ? 'risk' : 'lots';
  $('autoMode').value = a.mode === 'multi' ? 'multi' : 'single';
  $('autoLots').value = a.lots > 0 ? a.lots : '';
  if (a.entry) $('autoEntry').value = a.entry;
  const req = a.requirements || {};
  Object.keys(req).forEach(tf => {
    const wrap = $('autoChecks_' + tf);
    if (!wrap) return;
    const on = new Set(req[tf] || []);
    wrap.querySelectorAll('input').forEach(cb => { cb.checked = on.has(cb.value); });
  });
}

function autoBuild(s) {
  const box = $('autoGrid');
  const opts = autoOptions(s);
  if (!box.childElementCount) {
    s.frames.forEach((tf, i) => {
      const card = el('div', undefined, 'card');
      card.append(el('span', 'STEP ' + String(i + 1).padStart(2, '0'), 'eyebrow'), el('h3', names[tf] + ' · ' + tf));
      const wrap = el('div', undefined, 'checks');
      wrap.id = 'autoChecks_' + tf;
      (opts[tf] || []).forEach(name => {
        const lab = el('label');
        const cb = el('input');
        cb.type = 'checkbox';
        cb.value = name;
        lab.append(cb, el('span', name));
        wrap.append(lab);
      });
      card.append(wrap);
      box.append(card);
    });
    const sel = $('autoEntry');
    if (!sel.childElementCount) s.frames.forEach(tf => sel.append(Object.assign(el('option', names[tf] + ' · ' + tf), {value: tf})));
  }
  if (!autoSeeded && s.auto && Object.keys(opts).length) { seedAuto(s.auto); autoSeeded = true; }
}

function autoValues() {
  const req = {};
  document.querySelectorAll('#autoGrid .checks').forEach(wrap => {
    const tf = wrap.id.replace('autoChecks_', '');
    req[tf] = Array.from(wrap.querySelectorAll('input')).filter(c => c.checked).map(c => c.value);
  });
  return {
    enabled: $('autoOn').checked,
    auto_trade: $('autoTrade').checked,
    size_mode: $('autoSize').value,
    mode: $('autoMode').value,
    lots: Number($('autoLots').value) || 0,
    entry: $('autoEntry').value,
    requirements: req
  };
}

function renderAuto(a, s) {
  autoBuild(s);
  const risk = a.size_mode === 'risk';
  const multi = a.mode === 'multi';
  const ready = !!a.auto_trade && (risk || a.lots > 0);
  let label = a.enabled ? 'ON' : 'OFF';
  if (a.enabled) label += multi ? ' · multi-step' : ' · single step';
  if (a.enabled && a.auto_trade) label += ready ? (risk ? ' · auto-trade at ' + (a.risk_pct ?? '?') + '% risk of equity' : ' · auto-trade ' + a.lots + ' lot') : ' · auto-trade needs ' + (risk ? 'a risk % in the Trade entry settings' : 'a lot size');
  else if (a.enabled) label += ' · signals only';
  $('autoState').textContent = label;
  $('autoState').className = 'pill ' + (a.enabled ? (ready ? 'warn' : 'good') : '');
  // Only move a control when the SAVED value changed: the two-second poll must never
  // overwrite a choice the operator has made but not saved yet.
  const sizeSel = $('autoSize');
  if (autoSaved.size !== (risk ? 'risk' : 'lots')) { autoSaved.size = risk ? 'risk' : 'lots'; sizeSel.value = autoSaved.size; }
  const modeSel = $('autoMode');
  if (autoSaved.mode !== (multi ? 'multi' : 'single')) { autoSaved.mode = multi ? 'multi' : 'single'; modeSel.value = autoSaved.mode; }
  $('autoLots').disabled = risk;
  const blocked = a.blocked || [];
  const required = a.required || [];
  const entry = a.entry || '—';
  const moved = a.entry_setting && a.entry_setting !== a.entry
    ? '  Entry step ' + a.entry_setting + ' is switched off — using ' + a.entry + ' instead.' : '';
  $('autoRiskNote').textContent = 'Confirmation mode: ' + (multi
    ? 'multi-step — every switched-on step must confirm, in order, the first step before the next one: ' + (required.join(' \u2192 ') || '—') + '.'
    : 'single step — only the entry step (' + entry + ') has to produce a candidate; the other switched-on steps never block the auto-trade.')
    + moved
    + ' Auto-trade sizing: ' + (risk
    ? 'risk % per trade — every auto order is sized from the Trade entry risk settings: ' + (a.risk_pct ?? '—') + '% of equity per trade (ceiling ' + (a.max_risk_pct ?? '—') + '%), stop, target R:R, lot cap and the rest of the gate come from the same panel.'
    : 'the lot size typed above is used as-is; the Trade entry risk gate still applies.')
    + (!blocked.length ? '' : multi
      ? '  ⚠ Multi-step confirmation is ON and nothing is ticked for ' + blocked.join(', ') + ' — in this mode every switched-on step has to be ticked, so that step can never confirm and no auto signal can fire. Tick a pattern for it, switch the step off, or press "Use single step instead".'
      : '  ⚠ No pattern ticked for the entry step ' + blocked.join(', ') + ' — it can never be satisfied, so no auto signal can fire until you tick one of its patterns or pick another entry step.');
  $('autoFix').hidden = !(multi && blocked.length);
  table('autoSignals', ['Symbol', 'Side', 'Entry step', 'Pattern', 'Level', 'Stop', 'Closed candle', 'Steps aligned', ''],
    (a.signals || []).map(x => {
      const b = el('button', 'Trade now', 'mini');
      b.type = 'button';
      b.onclick = () => openTicket(x.symbol, x.entry_frame, {pattern: x.pattern, side: x.side});
      const steps = Object.entries(x.steps || {}).map(([tf, v]) => tf + ': ' + v.pattern).join(' · ');
      return [x.symbol, x.side === 'bullish' ? 'BUY' : 'SELL', x.entry_frame, x.pattern, val(x.level),
        x.stop === null || x.stop === undefined ? '—' : val(x.stop), fmt(x.candle), steps, b];
    }),
    a.enabled ? 'No symbol satisfies every switched-on step right now.' : 'Auto signal generator is off.');
  table('autoLog', ['Time (UTC)', 'Symbol', 'Side', 'Step', 'Pattern', 'Lots', 'Result', 'Ticket', 'Reasons'],
    (a.log || []).map(r => [fmt(r.time), r.symbol || '—', r.side || '—', r.frame || '—', r.pattern || '—',
      r.lots || '—', r.ok ? 'SENT' : 'REFUSED', r.ticket || '—', (r.reasons || []).join(' · ') || '—']),
    'No auto-trade attempts yet.');
}

$('saveAuto').onclick = async () => {
  try {
    const r = await window.pywebview.api.auto_settings(autoValues());
    $('autoMessage').textContent = 'Auto settings saved.';
    if (r && r.auto) { autoSeeded = false; seedAuto(r.auto); autoSeeded = true; }
    await poll();
  } catch (e) { $('autoMessage').textContent = String(e); }
};

/* One click out of a multi-step block: the same save the button below does, with mode = single. */
$('autoToSingle').onclick = () => { $('autoMode').value = 'single'; $('saveAuto').click(); };

/* ----------------------------------------------------------------- journal */
function journalCards(j) {
  const c = j.currency || '';
  const pct = x => (x === null || x === undefined) ? '—' : Number(x).toFixed(1) + '%';
  const ratio = x => (x === null || x === undefined) ? '—' : Number(x).toFixed(2);
  const money = x => (x === null || x === undefined) ? '—' : x;
  return [
    ['Winrate', pct(j.winrate)],
    ['Closed trades', String(j.closed ?? 0)],
    ['Wins / losses', (j.wins ?? 0) + ' / ' + (j.losses ?? 0)],
    ['Net P/L', money(val(j.closed ? j.net : null, c))],
    ['Profit factor', ratio(j.profit_factor)],
    ['Expectancy / trade', money(val(j.expectancy, c))],
    ['Average win', money(val(j.average_win, c))],
    ['Average loss', money(val(j.average_loss, c))],
    ['Largest win', money(val(j.largest_win, c))],
    ['Largest loss', money(val(j.largest_loss, c))],
    ['Sent by dashboard', String(j.sent ?? 0)],
    ['SL/TP verified', String(j.sent_verified ?? 0)]
  ];
}

function renderJournal(j) {
  const c = j.currency || '';
  const pct = x => (x === null || x === undefined) ? '—' : Number(x).toFixed(1) + '%';
  $('journalCards').replaceChildren(...journalCards(j).map(([k, v]) => {
    const box = el('div', undefined, 'card');
    box.append(el('div', k, 'eyebrow'), el('div', String(v), 'value'));
    return box;
  }));
  const a = j.account_detail || {};
  const r = j.risk || {};
  table('journalAccount', ['Field', 'Value'], [
    ['Login', a.login ?? '—'],
    ['Name', a.name || '—'],
    ['Server', a.server || '—'],
    ['Account type', a.account_type || '—'],
    ['Currency', a.currency || '—'],
    ['Leverage', a.leverage ?? '—'],
    ['Balance', val(a.balance, c)],
    ['Equity', val(a.equity, c)],
    ['Floating P/L', val(a.floating, c)],
    ['Free margin', val(a.free_margin, c)],
    ['Margin level', a.margin_level === undefined ? '—' : Number(a.margin_level).toFixed(2)],
    ['Peak equity', val(r.peak_equity, c)],
    ['Drawdown from peak', pct(r.drawdown_from_peak_pct)],
    ['Day start equity', val(r.day_start_equity, c)],
    ['Day change', pct(r.day_change_pct)],
    ['Trades sent today', r.trades_today ?? 0]
  ], 'No account data yet.');
  const w = x => (x === null || x === undefined) ? '—' : Number(x).toFixed(1) + '%';
  table('journalSymbols', ['Symbol', 'Trades', 'Wins', 'Losses', 'Winrate', 'Net P/L'],
    (j.by_symbol || []).map(x => [x.symbol, x.trades, x.wins, x.losses, w(x.winrate), val(x.net, c)]),
    'No closed deals in the deal history yet.');
  table('journalDays', ['Day (UTC)', 'Trades', 'Wins', 'Losses', 'Winrate', 'Net P/L'],
    (j.by_day || []).map(x => [x.day, x.trades, x.wins, x.losses, w(x.winrate), val(x.net, c)]),
    'No closed deals in the deal history yet.');
}

/* -------------------------------------------------------------- connection */
function renderConnection(conn) {
  if (document.activeElement !== $('connMode')) $('connMode').value = conn.mode || 'auto';
  const l = conn.local || {};
  const m = conn.mcp || {};
  table('connTable', ['Check', 'Value'], [
    ['Scanner status', conn.status || '—'],
    ['Transport in use', conn.transport || '—'],
    ['Order execution link', (conn.execution ? (conn.execution.transport + ' — ' + (conn.execution.detail || '')) : '—')],
    ['Connection setting', conn.mode || 'auto'],
    ['Tries in this order', (conn.order || []).join(' → ') || '—'],
    ['Local terminal (MetaTrader5 python API)', (l.usable ? 'ready' : 'not available') + (l.reason ? ' — ' + l.reason : '')],
    ['MetaTrader5 bindings installed', l.bindings ? 'yes' : 'no'],
    ['terminal64.exe', l.terminal || 'not found'],
    ['ARIA MCP metatrader server', (m.configured ? 'ready' : 'not available') + (m.command ? ' — ' + m.command : '')],
    ['MCP config file', m.config_file || '—'],
    ['MCP detail', m.reason || '—']
  ], 'Connection details unavailable.');
}

$('applyConn').onclick = async () => {
  try {
    const r = await window.pywebview.api.set_connection($('connMode').value);
    $('connMessage').textContent = 'Connection set to ' + r.mode + ' — ' + r.note;
    await poll();
  } catch (e) { $('connMessage').textContent = String(e); }
};

/* ------------------------------------------------------------ poll bridge */
function renderPanels(s) {
  renderJournal(s.journal || {});
  renderConnection(s.connection || {});
  renderAuto(s.auto || {}, s);
  renderAlertFilter(s);
  if (window.ChartPro) window.ChartPro.pairs(s);
  if (document.activeElement !== $('confirmMode')) $('confirmMode').value = s.confirm === 'forming' ? 'forming' : 'close';
}

$('saveConfirm').onclick = async () => {
  try {
    const r = await window.pywebview.api.confirm_settings($('confirmMode').value);
    $('confirmMessage').textContent = r.confirm === 'forming'
      ? 'Signals are now evaluated on the still-forming candle (the live bar).'
      : 'Signals are now confirmed on the closed candle only.';
    await poll();
  } catch (e) { $('confirmMessage').textContent = String(e); }
};

/* ------------------------------------------ per-step alert filters */
let alertSeeded = false;

function alertBuild(s) {
  const box = $('alertGrid');
  const opts = (s.alert_filter && s.alert_filter.options) || {};
  if (!box.childElementCount) {
    s.frames.forEach((tf, i) => {
      const card = el('div', undefined, 'card');
      card.append(el('span', 'STEP ' + String(i + 1).padStart(2, '0'), 'eyebrow'), el('h3', names[tf] + ' · ' + tf));
      const wrap = el('div', undefined, 'checks');
      wrap.id = 'alertChecks_' + tf;
      (opts[tf] || []).forEach(name => {
        const lab = el('label');
        const cb = el('input');
        cb.type = 'checkbox';
        cb.value = name;
        lab.append(cb, el('span', name));
        wrap.append(lab);
      });
      card.append(wrap);
      box.append(card);
    });
  }
  if (!$('alertState')) {
    const note = el('p', '', 'muted');
    note.id = 'alertState';
    box.before(note);
  }
  if (!alertSeeded && s.alert_filter && Object.keys(opts).length) {
    seedAlertFilter(s.alert_filter);
    alertSeeded = true;
  }
}

function seedAlertFilter(a) {
  $('alertFilterOn').checked = !!a.filter;
  $('alertMode').value = a.mode === 'multi' ? 'multi' : 'single';
  const req = a.requirements || {};
  Object.keys(req).forEach(tf => {
    const wrap = $('alertChecks_' + tf);
    if (!wrap) return;
    const on = new Set(req[tf] || []);
    wrap.querySelectorAll('input').forEach(cb => { cb.checked = on.has(cb.value); });
  });
}

function alertValues() {
  const req = {};
  document.querySelectorAll('#alertGrid .checks').forEach(wrap => {
    const tf = wrap.id.replace('alertChecks_', '');
    req[tf] = Array.from(wrap.querySelectorAll('input')).filter(c => c.checked).map(c => c.value);
  });
  return {filter: $('alertFilterOn').checked, mode: $('alertMode').value, requirements: req};
}

function renderAlertFilter(s) {
  alertBuild(s);
  const a = s.alert_filter || {};
  const req = a.requirements || {};
  const steps = (s.settings && s.settings.steps) || {};
  const multi = a.mode === 'multi';
  const on = (s.frames || []).filter(tf => steps[tf] !== false);
  const silent = on.filter(tf => (req[tf] || []).length === 0);
  const modeSel = $('alertMode');
  if (modeSel && alertSaved.mode !== (multi ? 'multi' : 'single')) {
    alertSaved.mode = multi ? 'multi' : 'single';
    modeSel.value = alertSaved.mode;
  }
  let line = multi
    ? 'Alert mode: multi-step confirmation — an alert only rings when every switched-on step confirms, in order (the first step before the next one) and the entry step (' + (a.entry || '—') + ') closes the new candle. Chain: ' + (on.join(' \u2192 ') || '—') + '.'
    : 'Alert mode: single step — any switched-on step raises an alert on its own candidate.';
  line += a.filter
    ? ' Filter is ON — only the patterns ticked above raise an alert (and ring) on each step. Everything else is still scanned and still shown in the matrix.'
    : ' Filter is OFF — every candidate on every switched-on step raises an alert, the original behaviour. Tick the switch above and pick patterns per step to narrow it.';
  if (a.filter && silent.length) {
    line += (multi
      ? '  ⚠ Nothing ticked for ' + silent.join(', ') + ' — the multi-step chain can never complete until you tick a pattern for those steps (or switch the filter off, or choose Single step).'
      : '  ⚠ Nothing ticked for ' + silent.join(', ') + ' — those steps will never alert until you tick a pattern (or switch the filter off).');
  }
  $('alertState').textContent = line;
}

$('saveAlerts').onclick = async () => {
  try {
    const r = await window.pywebview.api.alert_settings(alertValues());
    $('alertMessage').textContent = 'Alert filters saved.';
    if (r && r.alert_filter) { alertSeeded = false; seedAlertFilter(r.alert_filter); alertSeeded = true; }
    await poll();
  } catch (e) { $('alertMessage').textContent = String(e); }
};
