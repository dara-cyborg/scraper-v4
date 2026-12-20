const $ = id => document.getElementById(id);
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const use = document.createElementNS(svg.namespaceURI,'use');
  use.setAttribute('href','#'+name);
  svg.append(use);
  return svg;
}
function button(label, fn, symbol, cls) {
  const b = el('button', label, cls);
  b.type = 'button';
  if (symbol) b.prepend(icon(symbol));
  b.onclick = () => act(fn);
  return b;
}
let noticeTimer;
function notice(text) {
  $('notice').textContent=text;
  $('notice').hidden=false;
  clearTimeout(noticeTimer);
  noticeTimer=setTimeout(()=>$('notice').hidden=true,4000);
}
async function act(fn) {
  try {await fn()} catch(error) {
    if ($('drawer').open) {
      $('error')?.remove();
      const p=el('p',error.message,'badge warn');
      p.id='error'; $('content').prepend(p); p.scrollIntoView();
    } else notice(error.message);
  }
}
let socket, retry, logged=false, state, offset=0, requestId=0, dirty=false, busy=false, toastJob;
let frozen=false, deferred=[], pendingCount=0, cursor=null, pages=1, searchTimer;
const intents=new Map(), locked=new Set();
function signIn() {
  logged=false;
  $('toast').hidden=true;
  socket?.close(); clearTimeout(retry);
  $('drawer').close(); $('dashboard').hidden=true; $('login').hidden=false;
}
async function api(path,body,method=body?'POST':'GET') {
  const r=await fetch('/api/v1/'+path,{method,headers:{'X-Hub-Client':'dashboard','Content-Type':'application/json'},
    body:body?JSON.stringify({schema_version:1,...body}):undefined});
  if (r.status===401) signIn();
  if (!r.ok) {
    const error=await r.json().catch(()=>({}));
    throw new Error((error.error?.code || 'Request failed').replaceAll('_',' '));
  }
  if(r.headers.get('content-type')==='image/png')return createImageBitmap(await r.blob());
  return path==='admin/export'?r.blob():r.json();
}
$('access').onsubmit=async e=>{
  e.preventDefault();
  try {
    await api('auth/login',{token:$('token').value});
    $('token').value=''; $('loginError').textContent='';
    await start();
  } catch { $('loginError').textContent='Could not sign in. Check your token and try again.' }
};
function connect() {
  if (!logged) return;
  const ws=new WebSocket('ws://'+location.host+'/api/v1/ws');
  socket=ws;
  ws.onopen=()=>{
    ws.send(JSON.stringify({type:'auth',client:'dashboard'}));
    $('connection').textContent='Connected';
    refresh();
  };
  ws.onmessage=e=>{
    const event=JSON.parse(e.data);
    if (event.type==='comment.created' && (!stream() || event.data.stream_id===stream())) pendingCount++;
    if (event.type!=='preflight.request') refresh();
  };
  ws.onclose=()=>{
    if (!logged || ws!==socket) return;
    $('connection').textContent='Reconnecting';
    retry=setTimeout(connect,1800);
  };
}
async function start() {
  await api('dashboard');
  logged=true; $('login').hidden=true; $('dashboard').hidden=false;
  connect(); refresh();
}
const stream=()=>$('streams').value;
const now=()=>Date.now()/1000+offset;
const paused=()=>state?.global_pause;
const human=s=>s.toLowerCase().replaceAll('_',' ');
const label=s=>s.label||'Video '+s.post_id;
const statuses={
  EXT_OFFLINE:'Extension disconnected. Waiting for a heartbeat.',
  SELECTORS_BROKEN:'No comment nodes found. Check the capture tab.',
  SELECTOR_DRIFT:'Some comments are using fallback selectors.',
  CAPTURE_STALLED:'No new comments recently. Check whether the stream is quiet.',
  TAB_DISCARDED:'Capture tab is inactive. Keep it open and visible.',
  SORT_NOT_NEWEST:'Switch the comment sort order to Newest.'
};
function summary(data) {
  state=data;
  offset=data.server_time-Date.now()/1000;
  const selected=stream();
  const options=[new Option('All streams',''),...state.streams.map(s=>new Option(label(s),s.id))];
  const sig=JSON.stringify(state.streams.map(s=>[s.id,s.label]));
  if ($('streams').dataset.sig!==sig) {
    $('streams').replaceChildren(...options); $('streams').dataset.sig=sig;
    $('streams').value=state.streams.some(s=>s.id===selected)?selected:'';
  }
  const active=state.streams.find(s=>s.status==='ACTIVE');
  const warning=paused()?'Paused. New actions are on hold.':statuses[state.health];
  $('health').textContent=warning || (active?label(active)+(state.health==='OK'?' · Capture healthy':' · Waiting for heartbeat'):'No active stream. Start monitoring from the extension.');
  $('health').className=warning?'warn':'';
  $('pause').querySelector('span').textContent=paused()?'Resume':'Pause all';
  $('count').hidden=!state.open_alerts; $('count').textContent=state.open_alerts;
  renderJobs();
}
async function loadFeed() {
  const version=requestId;
  const rows=[];
  let next;
  for(let i=0;i<pages;i++) {
    const params=new URLSearchParams({q:$('query').value});
    if(stream()) params.set('stream_id',stream());
    if(next) params.set('cursor',next);
    const data=await api('comments?'+params);
    rows.push(...data.comments);
    next=data.next_cursor;
    if(!next) break;
  }
  if(version!==requestId) return;
  cursor=next;
  const previous=[...$('cards').children].filter(n=>n.dataset.id);
  if(frozen && previous.length) {
    const known=new Set(previous.map(n=>Number(n.dataset.id)));
    const count=rows.filter(r=>!known.has(r.id)&&r.id>Number(previous[0].dataset.id)).length;
    const total=$('query').value?count:Math.max(count,pendingCount);
    deferred=rows;
    $('fresh').hidden=!total; $('fresh').textContent='↑ '+total+' new';
    const latest=new Map(rows.map(r=>[r.id,r]));
    for(const n of previous) {
      const item=latest.get(Number(n.dataset.id)) || n.item;
      if(n.signature!==signature(item)) n.replaceWith(card(item));
    }
  } else renderFeed(rows);
}
async function refresh() {
  if(!logged) return;
  if(busy){dirty=true;return}
  busy=true;
  try {
    const data=await api('dashboard');
    if(!logged) return;
    summary(data);
    await loadFeed();
  } catch(e){if(logged)notice(e.message)}
  finally {busy=false;if(dirty){dirty=false;refresh()}}
}
function empty(title,detail,symbol='tray'){
  const box=el('div',null,'empty');
  box.append(icon(symbol),el('b',title),el('small',detail));
  return box;
}
function renderFeed(rows) {
  $('cards').replaceChildren(...(rows.length?rows.map(card):[empty($('query').value?'No matching comments':'Waiting for comments',
    $('query').value?'Try another name or phrase.':'New comments will appear here as they arrive.','chat')]));
  $('more').hidden=!cursor;
  $('fresh').hidden=true;pendingCount=0;deferred=[];
}
function reset() {
  pages=1;requestId++;frozen=false;deferred=[];pendingCount=0;
  $('cards').replaceChildren();$('fresh').hidden=true;
  window.scrollTo(0,0);refresh();
}
$('cards').onpointerenter=()=>{frozen=true};
document.querySelector('.feed').onpointerleave=()=>{frozen=scrollY>0; if(!frozen&&deferred.length)renderFeed(deferred)};
window.onscroll=()=>{frozen=scrollY>0||$('cards').matches(':hover');if(!frozen&&deferred.length)renderFeed(deferred)};
$('fresh').onclick=()=>{window.scrollTo(0,0);renderFeed(deferred);frozen=false;refresh()};
$('more').onclick=()=>{pages++;frozen=false;loadFeed().catch(e=>notice(e.message))};
$('streams').onchange=reset;
$('query').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(reset,200)};
function dmReason(r) {
  const active=r.actions.filter(a=>a.action_type==='dm');
  if(r.dm_state==='replied'||active.some(a=>a.status==='DONE'))return 'Already replied';
  if(r.dm_state==='none') return 'No message button';
  if(active.some(a=>a.status==='UNKNOWN'))return 'Review uncertain DM';
  if(paused()) return 'Paused';
  if(r.stream_status!=='ACTIVE'||r.last_heartbeat_at==null||now()-r.last_heartbeat_at>15||state.health==='EXT_OFFLINE')return 'Extension offline';
  if(r.deleted_at||!r.current_session)return 'Node not on page';
  if(state.cap_reached)return 'Daily cap reached';
  if(!state.dm_enabled)return 'DM profile not approved';
  if(active.some(a=>['PENDING','CLAIMED'].includes(a.status)))return 'DM queued';
  return '';
}
function signature(r){return JSON.stringify([r,dmReason(r),paused(),locked.has(r.id)])}
function card(r) {
  const article=el('article');article.dataset.id=r.id;article.item=r;article.signature=signature(r);
  const body=el('div',null,'body'),who=el('div',null,'who'),actions=el('div',null,'actions');
  const initials=r.author_name.trim().split(/\s+/).slice(0,2).map(x=>Array.from(x)[0]).join('').toUpperCase();
  article.append(el('div',initials,'avatar'),body);
  const offset=r.video_offset_sec;
  const video=offset==null?'':' · '+Math.floor(offset/60)+':'+String(offset%60).padStart(2,'0');
  const stamp=new Date(r.captured_at);
  const time=el('time',stamp.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})+video);
  time.title=stamp.toLocaleString();
  who.append(el('b',r.author_name),el('span','#'+r.seq,'seq'),time);
  const badges=el('div',null,'who');
  const badge=(s,warn=false)=>badges.append(el('span',s,'badge'+(warn?' warn':'')));
  if(r.capture_mode==='snapshot')badge('Snapshot');
  if(r.possible_duplicate_of)badge('Possible duplicate',true);
  if(r.edited_text!=null)badge('Edited');
  if(r.deleted_at)badge('Removed',true);
  if(r.parent_external_comment_id)badge('Reply');
  const completed=r.actions.filter(a=>a.action_type==='print'&&a.status==='DONE');
  const previews=completed.filter(a=>a.printer_kind==='html');
  const printed=completed.length-previews.length;
  if(printed)badge('Printed ×'+printed);
  if(previews.length)badges.append(button('Preview ×'+previews.length,()=>showReceipt(previews[0].id)));
  const dm=r.actions.find(a=>a.action_type==='dm');
  if(dm)badge('DM: '+(dm.status==='DONE'?'sent':human(dm.status)),['FAILED','UNKNOWN','EXPIRED'].includes(dm.status));
  if(r.dm_state==='replied')badge(r.actions.some(a=>a.action_type==='dm'&&a.status==='DONE')?'Messaged':'Messaged externally');
  if(r.previous_dm)badge('DM’d '+r.previous_dm+' comment'+(r.previous_dm===1?'':'s')+' ago');
  const reason=dmReason(r);
  const pending=r.actions.some(a=>a.action_type==='print'&&['PENDING','CLAIMED'].includes(a.status));
  const unavailable=locked.has(r.id);
  const print=button(printed?'Reprint':'Print',()=>trigger(r,true,false),'printer','primary');
  const message=button('DM',()=>trigger(r,false,true),'chat');
  const both=button('Print + DM',()=>trigger(r,true,true));
  print.disabled=paused()||pending||unavailable;
  message.disabled=!!reason||unavailable;both.disabled=print.disabled||message.disabled;
  message.title=both.title=reason;
  actions.append(print,message,both);
  body.append(who,badges,el('p',r.edited_text??(r.text||'Attachment')),actions);
  if(reason)body.append(el('small','DM · '+reason,'reason'));
  return article;
}
async function trigger(r,print,dm) {
  if(locked.has(r.id))return;
  locked.add(r.id);
  const key=[r.id,print,dm].join('-');
  if(!intents.has(key))intents.set(key,crypto.randomUUID());
  try{
    const job=await api('comments/'+r.id+'/trigger',{do_print:print,do_dm:dm,idempotency_key:intents.get(key)});
    intents.delete(key);
    offset=job.server_time-Date.now()/1000;
    toastJob=job.job_id;
  }finally{locked.delete(r.id);refresh()}
}
$('pause').onclick=()=>act(async()=>{await api(paused()?'resume':'pause',{});refresh()});
function timers(){
  document.querySelectorAll('[data-run]').forEach(n=>{
    const left=Math.ceil(Number(n.dataset.run)-now());
    n.textContent=paused()?'Paused':left>0?'Starts in '+left+'s':'Waiting for worker';
  });
}
setInterval(timers,200);
function renderJobs(){
  const queue=[],history=[];
  $('toast').hidden=true;
  for(const job of state.jobs){
    const pending=job.actions.some(a=>a.status==='PENDING');
    const active=job.actions.some(a=>['UNKNOWN','PENDING','CLAIMED'].includes(a.status));
    const row=el('div',null,'entry'), line=el('div',null,'line');
    line.append(el('b','#'+job.seq+' · '+job.author_name));
    if(pending){const t=el('span',null,'timer');t.dataset.run=job.run_at;line.append(t)}
    row.append(line);
    if(active&&job.dm_preview)row.append(el('p',job.dm_preview,'preview'));
    for(const a of job.actions){
      const kind=a.action_type==='dm'?'DM':a.printer_kind==='html'?'Preview':'Print';
      row.append(el('div',kind+' · '+human(a.status)+(a.error_code?' · '+human(a.error_code):''),'muted'));
      if(a.printer_kind==='html'&&a.status==='DONE')row.append(button('View receipt',()=>showReceipt(a.id)));
      if(a.status==='UNKNOWN'&&a.action_type==='dm')row.append(button('Review DM',()=>review(job,a)));
      if(a.status==='PENDING'&&job.actions.length>1)row.append(button('Cancel '+a.action_type,()=>cancel('actions/'+a.id)));
    }
    if(pending){
      row.append(button('Cancel',()=>cancel('jobs/'+job.job_id)));
      if(job.job_id===toastJob && matchMedia('(max-width:800px)').matches && scrollY>100){
        $('toast').replaceChildren(row);
        $('toast').hidden=false;
        continue;
      }
    }
    (active?queue:history).push(row);
  }
  $('queued').textContent=queue.length+Number(!$('toast').hidden);
  $('jobs').replaceChildren(...(queue.length?queue:[empty('Queue is empty','Scheduled actions will appear here.')]));
  $('history').replaceChildren(...(history.length?history:[el('div','No recent actions','empty')]));
  timers();
}
async function cancel(path){
  const result=await api(path+'/cancel',{});
  notice(result.cancelled.length?'Cancelled pending work':'Already started');
  refresh();
}
function open(title){
  $('title').textContent=title;$('content').replaceChildren();
  if(!$('drawer').open)$('drawer').showModal();
  return $('content');
}
$('close').onclick=()=>$('drawer').close();
function review(job,a){
  const box=open('Review uncertain DM');
  box.append(el('p','Delivery could not be confirmed. Check the conversation before marking the result. This message will not be retried automatically.'),
    el('p',job.dm_preview,'preview'));
  const options=el('div',null,'actions');
  for(const [name,decision] of [['Mark sent','mark_sent'],['Mark not sent','mark_not_sent']]){
    options.append(button(name,async()=>{await api('actions/'+a.id+'/resolve',{decision});$('drawer').close();refresh()}));
  }
  const link=button('Open conversation',()=>{});link.disabled=true;
  box.append(options,link,el('small',' Conversation access is unavailable in local mode.'));
}
async function showReceipt(id){
  const box=open('Receipt preview');
  const bitmap=await api('actions/'+id+'/preview');
  const canvas=el('canvas',null,'ticket');
  canvas.width=bitmap.width;canvas.height=bitmap.height;
  canvas.setAttribute('role','img');canvas.setAttribute('aria-label','Receipt');
  canvas.getContext('2d').drawImage(bitmap,0,0);bitmap.close();
  box.append(canvas,el('small','Preview only. No paper was printed.'));
}
async function showAlerts(cursor){
  const box=cursor?$('content'):open('Alerts');
  const data=await api('alerts'+(cursor?'?cursor='+encodeURIComponent(cursor):''));
  if(!data.alerts.length)box.append(el('p','No alerts.'));
  $('older')?.remove();
  for(const a of data.alerts){
    const row=el('div',null,'entry');
    row.append(el('b',a.code.replaceAll('_',' ')+' ×'+a.count),el('p',a.message),el('small',new Date(a.last_seen_at).toLocaleString()));
    if(!a.acknowledged)row.append(button('Acknowledge',async()=>{await api('alerts/'+a.id+'/ack',{});await showAlerts();refresh()}));
    else row.append(el('small',' · Acknowledged'));
    box.append(row);
  }
  if(data.next_cursor){const more=button('Older alerts',()=>showAlerts(data.next_cursor));more.id='older';box.append(more)}
}
$('alerts').onclick=()=>act(()=>showAlerts());
$('settings').onclick=()=>act(async()=>{
  const box=open('Settings'),cfg=(await api('settings')).settings;
  const fields={},form=el('form');
  const text=el('textarea');text.rows=4;text.value=cfg.dm_template;
  const preview=el('p',null,'preview');
  let version=0;
  text.oninput=async()=>{
    const v=++version;
    try{const data=await api('settings/preview',{template:text.value});if(v===version)preview.textContent=data.preview}
    catch{if(v===version)preview.textContent='Invalid template'}
  };
  const title=el('label','DM template');title.append(text);
  form.append(title,el('small','{author_name} · {author_first_name} · {comment_text} · {receipt_no}'),preview);
  text.oninput();
  for(const [key,title] of Object.entries({cancel_window_sec:'Cancel window (seconds)',dm_min_gap_sec:'Minimum DM gap (seconds)',dm_gap_jitter_sec:'Random delay (seconds)',dm_daily_cap:'Daily DM cap',auto_pause_after_failures:'Pause after failures',retention_days:'Retention days (0 keeps all)',stall_warn_sec:'Stall warning (seconds)','action_expiry_sec.dm':'DM expiry (seconds)','action_expiry_sec.print':'Print expiry (seconds)'})){
    const input=el('input');input.type='number';input.min=0;input.step='any';input.required=true;input.value=cfg[key];fields[key]=input;
    const label=el('label',title);label.append(input);form.append(label);
  }
  const current=state.streams.find(s=>s.id===stream())||state.streams.find(s=>s.status==='ACTIVE');
  const name=el('input');
  if(current){const l=el('label','Stream label');name.value=current.label||'';name.maxLength=80;l.append(name);form.append(l)}
  const save=el('button','Save settings','primary');form.append(save);
  form.onsubmit=e=>{e.preventDefault();act(async()=>{
    const settings={dm_template:text.value};
    for(const [key,input] of Object.entries(fields))settings[key]=input.valueAsNumber;
    await api('settings',{settings},'PUT');
    if(current&&name.value!==(current.label||''))await api('streams/'+current.id+'/label',{label:name.value},'PUT');
    $('drawer').close();notice('Settings saved');refresh();
  })};
  const sheet=el('div');
  const printer=(await api('printers')).printers[0];
  box.append(el('h3','Printer · '+printer.name),button('Test sheet',async()=>{
    const data=await api('printers/'+printer.id+'/test',{});
    const canvas=el('canvas',null,'ticket');
    canvas.width=data.width;canvas.height=data.height;
    canvas.setAttribute('role','img');
    canvas.setAttribute('aria-label','Multilingual thermal test sheet');
    canvas.getContext('2d').drawImage(data,0,0);data.close();
    sheet.replaceChildren(canvas);
  },'printer'),sheet,el('h3','Message and timing'),form);
});
$('export').onclick=()=>act(async()=>{
  const url=URL.createObjectURL(await api('admin/export'));
  const a=el('a');a.href=url;a.download='comments.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
});
setInterval(()=>{if(logged&&!document.hidden)refresh()},10000);
start().catch(()=>signIn());

