'use strict';
const $ = id => document.getElementById(id);
const el = (tag,text,cls) => {const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n;};
const fmt = t => typeof t==='number' ? new Date(t*1000).toISOString().replace('T',' ').slice(0,16)+' UTC' : (t||'—');
const names={D1:'Daily',H8:'8-hour',H4:'4-hour',H1:'1-hour',M15:'15-minute',M5:'5-minute',M1:'1-minute'};
const val=(x,c)=>x===null||x===undefined||x===''||!Number.isFinite(Number(x))?'—':(c?c+' ':'')+Number(x).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
function tag(hit){const direction=hit.side==='bullish'?'↑':'↓';const n=el('span',direction+' '+hit.pattern,'tag '+hit.side);n.title=hit.side+' · level '+hit.level+(hit.note?' · '+hit.note:'');return n;}
function hits(list){const n=el('div');list.forEach(h=>n.append(tag(h)));return n;}
function table(id,headers,lines,empty){const dest=$(id), t=el('table'), head=el('thead'), tr=el('tr'), body=el('tbody');if(!lines.length){dest.replaceChildren(el('p',empty,'muted'));return;}headers.forEach(title=>tr.append(Object.assign(el('th',title),{scope:'col'})));head.append(tr);lines.forEach(line=>{const r=el('tr');line.forEach(x=>{const td=el('td');if(x instanceof Node)td.append(x);else td.textContent=x===undefined||x===null||x===''?'—':x;r.append(td);});body.append(r);});t.append(head,body);const left=dest.scrollLeft,top=dest.scrollTop;dest.replaceChildren(t);dest.scrollLeft=left;dest.scrollTop=top;}
function field(r,key){return r[key]??r[key.toUpperCase()];}
const type=v=>({0:'Buy',1:'Sell',2:'Buy limit',3:'Sell limit',4:'Buy stop',5:'Sell stop',6:'Buy stop limit',7:'Sell stop limit'})[v]??v;
let seeded=false, tradeSeeded=false, busy=false, directoryKey='', rulesKey='', dataKey='', ticket=null, lastSnap=null;
function render(s){
 lastSnap=s;
 const a=s.account||{}, c=a.currency; const pending=s.alerts.filter(x=>x.pending).length;const snoozed=s.snooze>Date.now()/1000;
 $('connection').textContent=s.status;$('connection').className='pill '+(s.status==='Live'?'good':s.status==='Disconnected'?'bad':'warn');
 const d=s.device; $('runtime').textContent=[d.os+' '+d.version,d.model,d.architecture,s.transport].filter(Boolean).join(' · ');
 $('asof').textContent=s.updated?'Last scan '+fmt(s.updated):'Waiting for first scan';
 $('alarm').textContent=pending?pending+' unacknowledged signal alert'+(pending===1?'':'s'):'No unacknowledged alerts';
 $('alarm').className=pending&&!snoozed?'warn':'';
 $('alarmDetail').textContent=snoozed?'Sound snoozed until '+fmt(s.snooze)+'. New alerts still accumulate.':pending?'Sound repeats until snoozed or acknowledged.':'Monitoring for new closed-candle candidates. Sound: '+s.sound;
 $('resume').hidden=!snoozed;$('ack').disabled=!pending;
 $('errors').textContent=s.errors.join('\n')+(s.status!=='Live'&&s.updated?'\nLast available account/trade data may be stale.':'');
 if(!seeded){$('symbols').value=s.settings.symbols.join('\n');$('interval').value=s.settings.interval;seeded=true;}
 seedTrade(s.settings.trade||{});
 const dkey=s.available.join('\n');if(directoryKey!==dkey){directoryKey=dkey;$('brokerSymbols').replaceChildren(...s.available.map(x=>Object.assign(el('option'),{value:x})));}
 const rkey=JSON.stringify(s.rules);if(rulesKey!==rkey){rulesKey=rkey;$('rules').replaceChildren(...Object.entries(s.rules).flatMap(([k,v])=>[el('dt',k),el('dd',v)]));}
 if(typeof renderPanels==='function')renderPanels(s);
 const key=JSON.stringify([s.updated,s.status,s.settings,s.confirm,s.alerts,s.trades]);if(dataKey===key)return;dataKey=key;
 $('scope').textContent=s.settings.symbols.length+' symbols · every '+s.settings.interval+' s';
 $('metrics').replaceChildren(...[['Balance',val(a.balance,c)],['Equity',val(a.equity,c)],['Floating P/L',val(a.profit,c)],['Free margin',val(a.free_margin,c)]].map(([k,v])=>{const box=el('div',undefined,'card');box.append(el('div',k,'eyebrow'),el('div',v,'value'));return box;}));
 const map=new Map(s.signals.map(row=>[row.symbol+'|'+row.frame,row]));
 const stepOn=(s.settings.steps||{}), secs=s.frame_seconds||{};
 const onFrames=s.frames.filter(tf=>stepOn[tf]!==false), offFrames=s.frames.filter(tf=>stepOn[tf]===false);
 $('stepCount').textContent=onFrames.length+' of '+s.frames.length+' steps on';
 const toggleStep=async(tf,on)=>{try{await window.pywebview.api.step(tf,on);await poll();}catch(e){$('transport').textContent=String(e);}};
 $('steps').replaceChildren(...onFrames.map(tf=>{const i=s.frames.indexOf(tf);const list=s.signals.filter(x=>x.frame===tf),n=list.filter(x=>x.hits.length).length;const box=el('div',undefined,'card step');box.append(el('span','STEP '+String(i+1).padStart(2,'0'),'eyebrow'),el('h3',names[tf]+' · '+tf),el('div',n+' with candidates','value'),el('small',list.filter(r=>r.candle!==null).length+' / '+s.settings.symbols.length+' scanned'));const bar=(list.find(x=>x.candle!==null)||{}).candle;if(bar&&secs[tf]){const k=el('small','','cd muted');k.dataset.close=bar+secs[tf];box.append(k);}const b=el('button','ON','mini on');b.type='button';b.title='Click to switch this step off — it disappears from the scanner';b.onclick=async()=>{b.disabled=true;await toggleStep(tf,false);};box.append(b);const who=(list.find(x=>x.hits.length)||list.find(x=>x.candle!==null)||list[0]||{}).symbol;if(who){const c=el('button','\u{1F4C8} Chart','mini');c.type='button';c.dataset.chart='1';c.title='View the live '+names[tf]+' chart for '+who;c.onclick=()=>openChart(who,tf);box.append(c);}return box;}));
 const offBar=$('offSteps');
 offBar.hidden=!offFrames.length;
 offBar.replaceChildren(...(offFrames.length?[el('small','Switched off — hidden from the scanner and skipped by the signal generator: ','muted'),...offFrames.map(tf=>{const b=el('button',names[tf]+' · '+tf+' — turn on','mini off');b.type='button';b.onclick=async()=>{b.disabled=true;await toggleStep(tf,true);};return b;})]:[]));
 $('scannerNote').textContent='Latest '+(s.confirm==='forming'?'still-forming':'closed')+' candle per timeframe'+(s.confirm==='forming'?' (evaluated while the candle is open — '+ '\u26a0 not yet closed)':'')+'. Only the steps switched on are scanned and shown here. The chart icon on a step or a cell opens the live MT5 chart for that timeframe.';
 table('matrix',['Symbol',...onFrames],s.settings.symbols.map(symbol=>[symbol,...onFrames.map(tf=>{const r=map.get(symbol+'|'+tf);if(!r)return el('small','Waiting');if(r.skipped)return el('small','Step switched off','muted');if(r.error)return el('small',r.error,'warn');const n=el('div');const head=el('div');head.style.cssText='display:flex;align-items:flex-start;justify-content:space-between;gap:6px';head.append(r.hits.length?hitList(symbol,tf,r.hits):el('span','No candidate','muted'));const cb=el('button','\u{1F4C8}','iconbtn');cb.type='button';cb.dataset.chart='1';cb.title='View the live '+names[tf]+' chart for '+symbol;cb.setAttribute('aria-label','View chart '+symbol+' '+tf);cb.onclick=()=>openChart(symbol,tf,r.hits.length?r.hits[0].level:null);head.append(cb);n.append(head);n.append(el('div',(s.confirm==='forming'?'Forming bar open: ':'Bar open: ')+fmt(r.candle),'muted'));if(r.candle&&secs[tf]){const k=el('div','','cd muted');k.dataset.close=r.candle+secs[tf];n.append(k);}if(r.price)n.append(el('div','Live '+val(r.price.bid)+' / '+val(r.price.ask),'muted'));else if(r.note)n.append(el('small',r.note,'warn'));return n;})]),'No watchlist symbols.');
 table('positions',['Symbol','Ticket','Side','Lots','Open','SL','TP','P/L'],s.positions.map(r=>[r.symbol,r.id??r.ticket,type(r.type),r.volume,r.open??r.price_open,r.stop_loss??r.sl,r.take_profit??r.tp,val(r.profit,c)]),s.updated?(s.errors.some(e=>e.startsWith('positions:'))?'Position data unavailable.':'No open positions in the last response.'):'Waiting for MT5.');
 table('orders',['Symbol','Ticket','Type','Lots','Price','SL','TP'],s.orders.map(r=>[r.symbol,r.id??r.ticket,type(r.type),r.volume??r.volume_current,r.price??r.open??r.price_open,r.stop_loss??r.sl,r.take_profit??r.tp]),s.updated?(s.errors.some(e=>e.startsWith('orders:'))?'Order data unavailable.':'No pending orders in the last response.'):'Waiting for MT5.');
 table('deals',['Time (UTC)','Symbol','Ticket','Deal type','Lots','Price','P/L','Commission','Swap','Fee'],s.deals.map(r=>[r.time,r.symbol,r.ticket,({0:'Buy',1:'Sell',2:'Balance',3:'Credit',4:'Charge',5:'Correction',6:'Bonus'})[r.type]??r.type,r.volume,r.price,val(r.profit,c),val(r.commission,c),val(r.swap,c),val(r.fee,c)]),s.updated?(s.errors.some(e=>e.startsWith('deals:'))?'History unavailable.':'No deals in the selected period.'):'Waiting for MT5.');
 table('alertLog',['Detected (UTC)','Status','Symbol','Step','Candidates'],s.alerts.map(r=>[fmt(r.created),r.pending?'Unacknowledged':'Acknowledged',r.symbol,r.frame+(r.confirmation==='multi'?' \u00b7 multi-step confirmed':''),hitList(r.symbol,r.frame,r.hits)]),'No new closed-candle alerts since the baseline.');
 table('tradeLog',['Sent (UTC)','Ticket','Symbol','Side','Lots','Entry','SL','TP','Risk','R:R','SL/TP verified'],(s.trades||[]).map(r=>[fmt(r.time),r.ticket,r.symbol,r.side,r.lots,r.entry,r.sl,r.tp,r.risk,r.rr,r.verified?'yes':'no']),'No orders sent from this dashboard yet.');
}
async function poll(){if(busy||!window.pywebview?.api)return;busy=true;try{render(await window.pywebview.api.snapshot());}catch(e){$('transport').textContent='Dashboard bridge error: '+e;}finally{busy=false;}}
function cdText(at){const left=Math.round(at-Date.now()/1000);if(!(left>0))return 'Closes now';const h=Math.floor(left/3600),m=Math.floor(left%3600/60),x=left%60;return 'Closes in '+(h?h+':'+String(m).padStart(2,'0')+':':'')+String(m).padStart(2,'0')+':'+String(x).padStart(2,'0');}
function tickCountdowns(){document.querySelectorAll('[data-close]').forEach(n=>{n.textContent=cdText(Number(n.dataset.close));});}
setInterval(tickCountdowns,500);
