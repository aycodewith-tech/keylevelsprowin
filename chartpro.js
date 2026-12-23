'use strict';
/* Chart section — a canvas candlestick chart for any pair / timeframe.
   Bars come from window.pywebview.api.chart_series(symbol, frame, count), the same
   read-only MetaTrader 5 link the View chart popup uses. While the Chart tab is open
   the series is pulled once a second so the forming candle never goes stale.
   Drawings (trend line, horizontal line, zone, fib) are kept per pair+timeframe. */
(() => {
  const canvas = $('chartCanvas');
  const wrap = canvas.parentElement;
  const ctx = canvas.getContext('2d');
  const FRS = ['D1', 'H8', 'H4', 'H1', 'M15', 'M5', 'M1'];
  const UP = '#3ddc97', DOWN = '#ff6b81', GRID = 'rgba(36,52,80,.8)', MUTED = '#93a6c4',
        GOLD = '#ffce87', BLUE = '#8ab9ff', TXT = '#eef4ff';
  const PAD = {left: 10, right: 90, top: 30, bottom: 26};
  const FIB = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
  const TOOL_HINT = {
    cursor: 'Drag to pan · wheel to zoom · double-click resets the view',
    trend: 'Click two points to draw a trend line · Esc = crosshair',
    hline: 'Click a price to draw a horizontal line · Esc = crosshair',
    rect: 'Click two corners to draw a zone · Esc = crosshair',
    fib: 'Click swing start then swing end · Esc = crosshair'
  };

  const st = {
    symbol: '', frame: 'M1', key: '', bars: [], digits: 2, want: 240,
    secs: 60, closesAt: 0, clock: 0, quote: null, note: '', ok: false, error: '',
    zoom: 140, right: 0, tool: 'cursor', drawings: [], draft: null,
    hover: null, pan: null, busy: false, seeded: false, built: false, lastPull: 0
  };

  const px = (p) => Number(p).toLocaleString(undefined, {minimumFractionDigits: st.digits, maximumFractionDigits: st.digits});
  const pad2 = (n) => String(n).padStart(2, '0');

  function timeLabel(t) {
    const d = new Date(t * 1000);
    const day = pad2(d.getUTCDate());
    const mon = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][d.getUTCMonth()];
    const hm = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
    if (st.frame === 'D1') return day + ' ' + mon;
    if (st.frame === 'H8' || st.frame === 'H4') return day + ' ' + mon + ' ' + pad2(d.getUTCHours()) + 'h';
    return hm;
  }
  function fullTime(t) {
    const d = new Date(t * 1000);
    return d.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
  }

  /* ------------------------------------------------------------ geometry */
  function geom() {
    const w = canvas.clientWidth || 900, h = canvas.clientHeight || 460;
    const plot = {x: PAD.left, y: PAD.top, w: Math.max(60, w - PAD.left - PAD.right),
                  h: Math.max(60, h - PAD.top - PAD.bottom)};
    const n = st.bars.length;
    const zoom = Math.max(10, Math.min(Math.round(st.zoom), Math.max(10, n)));
    const end = Math.max(zoom, Math.min(n, n - Math.round(st.right)));
    const start = end - zoom;
    const vis = st.bars.slice(start, end);
    let lo = Infinity, hi = -Infinity;
    for (const b of vis) { if (b[3] < lo) lo = b[3]; if (b[2] > hi) hi = b[2]; }
    if (!isFinite(lo) || !isFinite(hi)) { lo = 0; hi = 1; }
    const span = (hi - lo) || Math.abs(hi) * 0.01 || 1;
    lo -= span * 0.08; hi += span * 0.08;
    const bw = plot.w / zoom;
    const X = (i) => plot.x + (i - start + 0.5) * bw;
    const Y = (p) => plot.y + (hi - p) / (hi - lo) * plot.h;
    const P = (y) => hi - (y - plot.y) / plot.h * (hi - lo);
    const I = (x) => Math.floor(start + (x - plot.x) / bw);
    return {w, h, plot, bw, start, end, zoom, lo, hi, n, X, Y, P, I};
  }

  /* ---------------------------------------------------------- drawings io */
  function storeKey() { return 'aytrades.chart.' + st.symbol + '|' + st.frame; }
  function loadDrawings() {
    st.drawings = [];
    try {
      const raw = localStorage.getItem(storeKey());
      const list = raw ? JSON.parse(raw) : [];
      if (Array.isArray(list)) st.drawings = list.filter(d => d && d.type);
    } catch (e) { st.drawings = []; }
  }
  function saveDrawings() {
    try {
      if (st.drawings.length) localStorage.setItem(storeKey(), JSON.stringify(st.drawings));
      else localStorage.removeItem(storeKey());
    } catch (e) { /* storage unavailable — drawings stay for this session only */ }
  }

  /* ---------------------------------------------------------------- draw */
  function draw() {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 900, h = canvas.clientHeight || 460;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#0d1420'; ctx.fillRect(0, 0, w, h);
    ctx.font = '12px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
    ctx.textBaseline = 'middle';

    if (!st.bars.length) {
      ctx.fillStyle = MUTED;
      ctx.textAlign = 'center';
      ctx.fillText(st.error ? ('Chart unavailable — ' + st.error) : 'Loading candles from MetaTrader 5…', w / 2, h / 2);
      ctx.textAlign = 'left';
      return;
    }
    const g = geom(), p = g.plot;
    ctx.save();
    ctx.beginPath(); ctx.rect(p.x, p.y, p.w, p.h); ctx.clip();

    // horizontal grid + right price axis
    ctx.font = '11px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
    for (let k = 0; k <= 6; k++) {
      const price = g.lo + (g.hi - g.lo) * k / 6;
      const y = g.Y(price);
      ctx.strokeStyle = GRID; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(p.x, Math.round(y) + .5); ctx.lineTo(p.x + p.w, Math.round(y) + .5); ctx.stroke();
      ctx.fillStyle = MUTED; ctx.textAlign = 'left';
      ctx.fillText(px(price), p.x + p.w + 8, y);
    }
    // vertical grid + time axis
    const every = Math.max(1, Math.ceil(g.zoom / 8));
    for (let i = g.start; i < g.end; i++) {
      if ((i - g.start) % every) continue;
      const x = Math.round(g.X(i)) + .5;
      ctx.strokeStyle = 'rgba(36,52,80,.45)';
      ctx.beginPath(); ctx.moveTo(x, p.y); ctx.lineTo(x, p.y + p.h); ctx.stroke();
      ctx.fillStyle = MUTED; ctx.textAlign = 'center';
      ctx.fillText(timeLabel(st.bars[i][0]), x, p.y + p.h + 14);
    }
    ctx.textAlign = 'left';

    // candles
    const bodyW = Math.max(1, Math.min(22, g.bw * 0.62));
    for (let i = g.start; i < g.end; i++) {
      const b = st.bars[i], x = g.X(i);
      const up = b[4] >= b[1];
      const col = up ? UP : DOWN;
      const yh = g.Y(b[2]), yl = g.Y(b[3]), yo = g.Y(b[1]), yc = g.Y(b[4]);
      ctx.strokeStyle = col; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(Math.round(x) + .5, yh); ctx.lineTo(Math.round(x) + .5, yl); ctx.stroke();
      const top = Math.min(yo, yc), bot = Math.max(yo, yc);
      ctx.fillStyle = col;
      ctx.fillRect(x - bodyW / 2, top, bodyW, Math.max(1, bot - top));
      if (i === st.bars.length - 1) {                       // forming candle marker
        ctx.strokeStyle = 'rgba(255,255,255,.35)'; ctx.lineWidth = 1;
        ctx.strokeRect(x - bodyW / 2 - 1.5, top - 1.5, bodyW + 3, Math.max(1, bot - top) + 3);
      }
    }

    // drawings
    st.drawings.concat(st.draft ? [st.draft] : []).forEach(d => drawShape(d, g, !!st.draft && d === st.draft));

    // signal level of this pair+frame (from the scanner snapshot), if any
    const sig = signalLevel();
    if (sig !== null && sig > g.lo && sig < g.hi) {
      const y = g.Y(sig);
      ctx.save(); ctx.strokeStyle = GOLD; ctx.setLineDash([6, 5]); ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(p.x, y); ctx.lineTo(p.x + p.w, y); ctx.stroke(); ctx.restore();
      ctx.fillStyle = GOLD; ctx.textAlign = 'left';
      ctx.fillText('signal ' + px(sig), p.x + 6, y - 9);
    }

    // last price line + badge
    const last = st.bars[st.bars.length - 1][4];
    const ly = g.Y(last);
    ctx.save(); ctx.strokeStyle = BLUE; ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(p.x, ly); ctx.lineTo(p.x + p.w, ly); ctx.stroke(); ctx.restore();
    ctx.fillStyle = last >= st.bars[st.bars.length - 1][1] ? UP : DOWN;
    const label = px(last);
    const tw = ctx.measureText(label).width + 12;
    ctx.fillRect(p.x + p.w + 2, ly - 9, Math.min(tw, PAD.right - 4), 18);
    ctx.fillStyle = '#07131f';
    ctx.fillText(label, p.x + p.w + 8, ly);

    // crosshair
    if (st.hover) {
      const hx = st.hover.x, hy = st.hover.y;
      ctx.save(); ctx.strokeStyle = 'rgba(138,185,255,.55)'; ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(hx, p.y); ctx.lineTo(hx, p.y + p.h); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(p.x, hy); ctx.lineTo(p.x + p.w, hy); ctx.stroke(); ctx.restore();
      const hp = g.P(hy);
      ctx.fillStyle = '#1b2a41'; ctx.fillRect(p.x + p.w + 2, hy - 9, PAD.right - 6, 18);
      ctx.fillStyle = BLUE; ctx.fillText(px(hp), p.x + p.w + 8, hy);
    }
    ctx.restore();

    // frame border
    ctx.strokeStyle = 'rgba(36,52,80,.9)'; ctx.lineWidth = 1;
    ctx.strokeRect(p.x + .5, p.y + .5, p.w, p.h);

    // header line
    ctx.fillStyle = MUTED;
    ctx.fillText(st.symbol + '  ·  ' + names[st.frame] + '  ·  ' + st.frame + '  ·  ' + st.bars.length + ' candles', p.x + 2, 14);
    if (st.quote && st.quote.bid) {
      ctx.textAlign = 'right'; ctx.fillStyle = TXT;
      ctx.fillText('bid ' + px(st.quote.bid) + '   ask ' + px(st.quote.ask), p.x + p.w, 14);
      ctx.textAlign = 'left';
    }
  }

  function signalLevel() {
    const s = (typeof lastSnap !== 'undefined' && lastSnap) ? lastSnap : null;
    if (!s || !s.signals) return null;
    const row = s.signals.find(r => r.symbol === st.symbol && r.frame === st.frame);
    const hit = row && row.hits && row.hits[0];
    return hit && hit.level !== undefined && hit.level !== null ? Number(hit.level) : null;
  }

  function drawShape(d, g, draft) {
    const p = g.plot;
    ctx.save();
    ctx.globalAlpha = draft ? 0.65 : 1;
    ctx.lineWidth = draft ? 1.5 : 1.75;
    if (d.type === 'hline') {
      const y = g.Y(d.p);
      ctx.strokeStyle = GOLD;
      ctx.beginPath(); ctx.moveTo(p.x, y); ctx.lineTo(p.x + p.w, y); ctx.stroke();
      ctx.fillStyle = GOLD;
      ctx.fillText(px(d.p), p.x + 6, y - 9);
    } else if (d.type === 'trend') {
      const x1 = g.X(g.n - 1 - d.a1), y1 = g.Y(d.p1);
      const x2 = g.X(g.n - 1 - d.a2), y2 = g.Y(d.p2);
      ctx.strokeStyle = BLUE;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.fillStyle = BLUE;
      ctx.beginPath(); ctx.arc(x1, y1, 3, 0, 6.3); ctx.fill();
      ctx.beginPath(); ctx.arc(x2, y2, 3, 0, 6.3); ctx.fill();
    } else if (d.type === 'rect') {
      const x1 = g.X(g.n - 1 - d.a1), y1 = g.Y(d.p1);
      const x2 = g.X(g.n - 1 - d.a2), y2 = g.Y(d.p2);
      const rx = Math.min(x1, x2), ry = Math.min(y1, y2), rw = Math.abs(x2 - x1), rh = Math.abs(y2 - y1);
      ctx.fillStyle = 'rgba(138,185,255,.13)'; ctx.fillRect(rx, ry, rw, rh);
      ctx.strokeStyle = BLUE; ctx.strokeRect(rx, ry, rw, rh);
      ctx.fillStyle = TXT;
      ctx.fillText(px(Math.max(d.p1, d.p2)) + ' – ' + px(Math.min(d.p1, d.p2)), rx + 5, ry + 11);
    } else if (d.type === 'fib') {
      const x1 = g.X(g.n - 1 - d.a1), x2 = g.X(g.n - 1 - d.a2);
      const xa = Math.min(x1, x2), xb = Math.max(x1, x2), wide = Math.max(xb, xa + 60);
      const hi = Math.max(d.p1, d.p2), lo = Math.min(d.p1, d.p2);
      FIB.forEach((f, k) => {
        const price = hi - (hi - lo) * f;
        const y = g.Y(price);
        ctx.strokeStyle = k % 2 ? 'rgba(255,206,135,.7)' : GOLD;
        ctx.beginPath(); ctx.moveTo(xa, y); ctx.lineTo(wide, y); ctx.stroke();
        ctx.fillStyle = GOLD;
        ctx.fillText(f.toFixed(3) + '  ' + px(price), xa + 4, y - 8);
      });
      ctx.strokeStyle = 'rgba(255,206,135,.45)';
      ctx.beginPath(); ctx.moveTo(x1, g.Y(d.p1)); ctx.lineTo(x2, g.Y(d.p2)); ctx.stroke();
    }
    ctx.restore();
  }

  /* -------------------------------------------------------------- helpers */
  function pills() {
    const live = $('chartLive');
    live.textContent = st.error ? 'Chart error' : (st.ok ? 'Live · 1s refresh' : 'Connecting…');
    live.className = 'pill ' + (st.error ? 'bad' : (st.ok ? 'good' : 'warn'));
    $('chartMsg').textContent = st.error ? ('Chart unavailable — ' + st.error) : (st.note || '');
  }

  function countdownText() {
    if (!st.closesAt) return '—';
    const now = Math.floor(Date.now() / 1000) + st.clock;
    const left = Math.max(0, st.closesAt - now);
    const h = Math.floor(left / 3600), m = Math.floor(left % 3600 / 60), s = left % 60;
    const txt = (h ? h + ':' + pad2(m) : pad2(m)) + ':' + pad2(s);
    return st.frame + ' candle closes in ' + txt;
  }
  function tickCountdown() {
    $('chartCountdown').textContent = countdownText();
  }

  function readout() {
    const box = $('chartReadout');
    const h = st.hover;
    if (!h || !st.bars.length) {
      const b = st.bars[st.bars.length - 1];
      box.textContent = b ? ('Last candle  O ' + px(b[1]) + '  H ' + px(b[2]) + '  L ' + px(b[3]) + '  C ' + px(b[4]) + '  ·  ' + fullTime(b[0]) + (st.bars.length ? '  ·  forming' : '')) : '—';
      return;
    }
    const b = st.bars[h.i];
    box.textContent = 'O ' + px(b[1]) + '  H ' + px(b[2]) + '  L ' + px(b[3]) + '  C ' + px(b[4])
      + '  ·  ' + fullTime(b[0]) + '  ·  cursor ' + px(h.price);
  }

  /* ------------------------------------------------------------ interaction */
  function pointFromEvent(e) {
    const r = canvas.getBoundingClientRect();
    return {x: e.clientX - r.left, y: e.clientY - r.top};
  }
  function setTool(tool) {
    st.tool = tool;
    document.querySelectorAll('#chartTools [data-tool]').forEach(b => b.classList.toggle('on', b.dataset.tool === tool));
    $('chartHint').textContent = TOOL_HINT[tool] || '';
    st.draft = null;
    canvas.style.cursor = tool === 'cursor' ? 'crosshair' : 'cell';
    draw();
  }

  function commitDraft() {
    if (!st.draft) return;
    if (st.draft.a1 === st.draft.a2 && st.draft.p1 === st.draft.p2) { st.draft = null; return; }
    st.drawings.push(st.draft);
    st.draft = null;
    saveDrawings();
  }

  function onDown(e) {
    if (!st.bars.length) return;
    const pt = pointFromEvent(e), g = geom();
    if (e.button === 2) { st.draft = null; setTool('cursor'); return; }
    if (st.tool === 'cursor') {
      st.pan = {x: pt.x, right: st.right};
      canvas.style.cursor = 'grabbing';
      return;
    }
    const i = Math.max(g.start, Math.min(g.end - 1, g.I(pt.x)));
    const price = g.P(pt.y);
    if (st.tool === 'hline') {
      st.drawings.push({type: 'hline', p: price}); saveDrawings(); draw(); return;
    }
    if (!st.draft) {
      const ago = st.bars.length - 1 - i;
      st.draft = {type: st.tool, a1: ago, p1: price, a2: ago, p2: price, moved: false};
    } else {
      // second click also finishes the shape (click-click as well as press-drag-release)
      st.draft.a2 = st.bars.length - 1 - i;
      st.draft.p2 = price;
      commitDraft();
    }
    draw();
  }
  function onMove(e) {
    if (!st.bars.length) return;
    const pt = pointFromEvent(e);
    const g = geom();
    if (st.pan) {
      const shift = (pt.x - st.pan.x) / g.bw;
      st.right = Math.max(0, Math.min(Math.max(0, st.bars.length - g.zoom), st.pan.right + shift));
      draw(); return;
    }
    if (pt.x < g.plot.x || pt.x > g.plot.x + g.plot.w || pt.y < g.plot.y || pt.y > g.plot.y + g.plot.h) {
      if (st.hover) { st.hover = null; draw(); readout(); }
      return;
    }
    st.hover = {x: pt.x, y: pt.y, i: Math.max(g.start, Math.min(g.end - 1, g.I(pt.x))), price: g.P(pt.y)};
    if (st.draft) {
      const i = Math.max(g.start, Math.min(g.end - 1, g.I(pt.x)));
      st.draft.a2 = st.bars.length - 1 - i; st.draft.p2 = g.P(pt.y); st.draft.moved = true;
    }
    draw(); readout();
  }
  function onUp() {
    if (st.pan) { st.pan = null; if (st.tool === 'cursor') canvas.style.cursor = 'crosshair'; }
    if (st.draft && st.draft.moved) commitDraft();
  }
  function onLeave() { st.pan = null; if (st.hover) { st.hover = null; draw(); readout(); } }
  function onWheel(e) {
    if (!st.bars.length) return;
    e.preventDefault();
    const dir = e.deltaY > 0 ? 1 : -1;
    st.zoom = Math.max(12, Math.min(Math.max(12, st.bars.length), Math.round(st.zoom * (dir > 0 ? 1.18 : 0.85))));
    draw();
  }

  /* ---------------------------------------------------------------- data */
  function resetView() {
    st.zoom = Math.min(st.want, Math.max(12, st.bars.length || st.want));
    st.right = 0; draw();
  }

  async function pull() {
    if (st.busy || !st.symbol || !st.frame) return;
    const api = window.pywebview && window.pywebview.api;
    if (!api || !api.chart_series) return;
    st.busy = true;
    const asked = st.key;
    try {
      const r = await api.chart_series(st.symbol, st.frame, st.want);
      if (asked !== st.key) return;                 // the operator switched pair/frame meanwhile
      if (!r || !r.ok) { st.ok = false; st.error = (r && r.error) || 'no answer from the terminal'; }
      else {
        st.ok = true; st.error = ''; st.bars = r.bars || []; st.digits = r.digits || 2;
        st.secs = r.frame_seconds || 60; st.closesAt = r.closes_at || 0;
        const qt = (r.price && r.price.time) ? r.price.time : r.now;
        st.clock = qt - r.now;
        st.quote = r.price || null; st.note = r.note || '';
        if (!st.seeded) {
          st.seeded = true;
          st.zoom = Math.min(st.want, Math.max(12, st.bars.length || st.want));
          st.right = 0;
        }
      }
    } catch (err) { st.ok = false; st.error = String(err); }
    finally { st.busy = false; }
    st.lastPull = Date.now();
    draw(); pills(); readout(); tickCountdown();
  }

  function setPair(symbol, frame) {
    const sym = String(symbol || '').trim();
    if (!sym) return;
    st.symbol = sym;
    if (frame && FRS.includes(frame)) st.frame = frame;
    st.key = st.symbol + '|' + st.frame;
    st.bars = []; st.seeded = false; st.right = 0; st.hover = null; st.draft = null;
    st.ok = false; st.error = ''; st.quote = null;
    loadDrawings();
    document.querySelectorAll('#chartFrames [data-frame]').forEach(b => b.classList.toggle('on', b.dataset.frame === st.frame));
    $('chartCountdown').textContent = '—';
    draw();
    pull();
  }

  /* ----------------------------------------------------------------- init */
  function build() {
    if (st.built) return;
    st.built = true;
    const frames = $('chartFrames');
    FRS.forEach(tf => {
      const b = el('button', tf, 'tfbtn');
      b.type = 'button'; b.dataset.frame = tf;
      b.title = names[tf] + ' chart';
      b.onclick = () => setPair(st.symbol, tf);
      frames.append(b);
    });
    document.querySelectorAll('#chartTools [data-tool]').forEach(b => {
      b.onclick = () => setTool(b.dataset.tool);
    });
    $('chartUndo').onclick = () => { st.drawings.pop(); saveDrawings(); draw(); };
    $('chartClear').onclick = () => { st.drawings = []; st.draft = null; saveDrawings(); draw(); };
    $('chartFit').onclick = () => { st.right = 0; resetView(); };
    $('chartBars').onchange = () => { st.want = Number($('chartBars').value) || 240; resetView(); pull(); };
    $('chartSymbol').onchange = () => setPair($('chartSymbol').value, st.frame);

    canvas.addEventListener('mousedown', onDown);
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    canvas.addEventListener('mouseleave', onLeave);
    canvas.addEventListener('wheel', onWheel, {passive: false});
    canvas.addEventListener('dblclick', () => { st.right = 0; resetView(); });
    canvas.addEventListener('contextmenu', e => e.preventDefault());
    window.addEventListener('keydown', e => {
      if ($('chartSection').hidden) return;
      if (e.key === 'Escape') { setTool('cursor'); }
    });
    if (window.ResizeObserver) new ResizeObserver(() => draw()).observe(wrap);
    window.addEventListener('resize', draw);
    setTool('cursor');
  }

  function fillPairs(s) {
    const sel = $('chartSymbol');
    const watch = (s.settings && s.settings.symbols) || [];
    const all = (s.available || []).slice();
    const key = watch.join('\n') + '##' + all.length;
    if (sel.dataset.key !== key) {
      sel.dataset.key = key;
      const prev = sel.value || st.symbol;
      sel.replaceChildren();
      const g1 = el('optgroup'); g1.label = 'Watchlist';
      watch.forEach(sym => g1.append(Object.assign(el('option', sym), {value: sym})));
      sel.append(g1);
      const extra = all.filter(x => !watch.includes(x));
      if (extra.length) {
        const g2 = el('optgroup'); g2.label = 'Broker symbols (' + extra.length + ')';
        extra.forEach(sym => g2.append(Object.assign(el('option', sym), {value: sym})));
        sel.append(g2);
      }
      if (watch.length) sel.value = watch.includes(prev) ? prev : watch[0];
      else if (all.length) sel.value = prev || all[0];
    }
    if (!st.symbol) {
      const first = sel.value || watch[0] || all[0];
      if (first) setPair(first, st.frame);
    } else if (document.activeElement !== sel) {
      sel.value = st.symbol;
    }
  }

  let lastVisible = false;
  function tick() {
    const visible = !$('chartSection').hidden;
    tickCountdown();
    if (!visible) { lastVisible = false; return; }
    if (!lastVisible) { lastVisible = true; build(); draw(); }
    if (st.symbol) pull();
  }

  function onSnap(s) {
    build();
    fillPairs(s);
    if (!$('chartSection').hidden) draw();
  }

  window.ChartPro = {
    show(symbol, frame) {
      build();
      const sel = $('chartSymbol');
      if (symbol && sel && Array.from(sel.options).some(o => o.value === symbol)) sel.value = symbol;
      setPair(symbol || st.symbol || sel.value, frame || st.frame);
    },
    refresh() { pull(); },
    pairs(s) { onSnap(s); }
  };

  if (document.readyState !== 'loading') { build(); }
  else document.addEventListener('DOMContentLoaded', build);
  setInterval(tick, 1000);
  setInterval(() => { if (!$('chartSection').hidden) tickCountdown(); }, 250);
})();
