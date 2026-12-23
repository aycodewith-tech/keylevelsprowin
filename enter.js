'use strict';
/* Enter now: manual market entry with operator-typed SL and TP.
   Used by the trade-entry tab card and by the signal ticket popup. */

function showTab(panelId) {
  document.querySelectorAll('[role=tab]').forEach(t => {
    const active = t.getAttribute('aria-controls') === panelId;
    t.setAttribute('aria-selected', String(active));
    const panel = $(t.getAttribute('aria-controls'));
    if (panel) panel.hidden = !active;
  });
}

function enterValues() {
  return {
    symbol: $('enterSymbol').value.trim(),
    side: $('enterSide').value,
    lots: Number($('enterLots').value) || 0,
    sl: Number($('enterSl').value) || 0,
    tp: Number($('enterTp').value) || 0
  };
}

function enterMessageText(t) {
  if (t.result) {
    return t.result.ok
      ? 'FILLED — ticket ' + t.result.ticket + ' · SL/TP verified: ' + (t.result.sl_tp_verified ? 'yes' : 'NO')
      : 'Broker: ' + (t.result.comment || 'no comment') + ' (retcode ' + t.result.retcode + ')';
  }
  if (t.ok) return 'Priced from the live MT5 quote. Tick the confirm box and press ENTER NOW to send.';
  return (t.reasons || ['Refused.']).join(' · ');
}

function showEnterTicket(t) {
  t = t || {};
  const rows = [
    ['Symbol', t.symbol || '—'],
    ['Side', t.side || '—'],
    ['Entry (live)', val(t.entry)],
    ['Stop loss', val(t.sl)],
    ['Take profit', val(t.tp)],
    ['R:R', val(t.rr)],
    ['Stop distance %', val(t.sl_pct)],
    ['Target distance %', val(t.tp_pct)],
    ['Lot size', val(t.lots)],
    ['Risk', val(t.risk) + (t.currency ? ' ' + t.currency : '')],
    ['Risk % of equity', val(t.risk_pct)],
    ['Reward', val(t.reward)],
    ['Equity', val(t.equity)],
    ['Note', t.note || '—']
  ];
  table('enterTable', ['Field', 'Value'], rows.map(r => [r[0], String(r[1])]), 'No manual ticket yet.');
  $('enterMessage').textContent = enterMessageText(t);
}

async function sendManual(send) {
  const v = enterValues();
  if (!v.symbol) { $('enterMessage').textContent = 'Type the symbol to trade.'; return; }
  if (!(v.sl > 0) || !(v.tp > 0)) { $('enterMessage').textContent = 'Type both a stop loss price and a take profit price.'; return; }
  if (send) {
    if (!(v.lots > 0)) { $('enterMessage').textContent = 'Type the lot size before sending.'; return; }
    if (!$('enterConfirm').checked) { $('enterMessage').textContent = 'Tick "I confirm this market order" before sending.'; return; }
  }
  $('enterNow').disabled = true;
  $('enterPreview').disabled = true;
  $('enterMessage').textContent = send ? 'Sending to MetaTrader 5…' : 'Reading the live quote for ' + v.symbol + '…';
  try {
    const t = await window.pywebview.api.trade_manual(v.symbol, v.side, v.lots, v.sl, v.tp, !!send);
    showEnterTicket(t);
    if (send) { $('enterConfirm').checked = false; await poll(); }
  } catch (e) {
    $('enterMessage').textContent = String(e);
  } finally {
    $('enterNow').disabled = false;
    $('enterPreview').disabled = false;
  }
}

$('enterPreview').onclick = () => sendManual(false);
$('enterNow').onclick = () => sendManual(true);

function enterFromChart(symbol) {
  $('enterSymbol').value = symbol || '';
  $('enterSide').value = 'BUY';
  $('enterLots').value = '';
  $('enterSl').value = '';
  $('enterTp').value = '';
  $('enterConfirm').checked = false;
  showTab('trade');
  $('enterMessage').textContent = 'No live signal on that step — type the lot size, stop loss and take profit, then press ENTER NOW.';
  $('enterSymbol').focus();
}

$('ticketEnterNow').onclick = async () => {
  if (!ticket) return;
  const lots = Number($('lots').value);
  const sl = Number($('ticketSl').value);
  const tp = Number($('ticketTp').value);
  if (!(lots > 0)) { $('ticketMessage').textContent = 'Type the lot size before sending.'; return; }
  if (!(sl > 0) || !(tp > 0)) { $('ticketMessage').textContent = 'Type both a stop loss and a take profit price.'; return; }
  if (!$('confirmOrder').checked) { $('ticketMessage').textContent = 'Tick the Confirm box before sending.'; return; }
  $('ticketEnterNow').disabled = true;
  $('ticketMessage').textContent = 'Sending ENTER NOW…';
  try {
    const r = await window.pywebview.api.trade_manual(ticket.symbol, ticket.side, lots, sl, tp, true);
    r.symbol = r.symbol || ticket.symbol;
    r.frame = ticket.frame;
    r.pattern = r.pattern || ticket.pattern;
    showTicket(r);
    $('confirmOrder').checked = false;
    await poll();
  } catch (e) {
    $('ticketMessage').textContent = String(e);
  } finally {
    $('ticketEnterNow').disabled = false;
  }
};
