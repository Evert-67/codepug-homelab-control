'use strict';
let csrf = '';
const targetActions=['restart_container','docker_logs','docker_health_logs','docker_image_check','docker_update','service_status','service_restart','schedule_reboot','file_inventory','start_container','stop_container','schedule_shutdown'];
let detailNode='';
let current = {nodes:{}, jobs:[],events:[]};
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, a => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[a]));
const time = t => t ? new Date(t*1000).toLocaleString('nl-NL') : '—';
const ago = t => !t ? 'nog niet gezien' : Math.max(0,Math.floor((Date.now()/1000-t)/60)) + ' min geleden';
const pct = (used,total) => total > 0 ? Math.max(0,Math.min(100,Math.round(used/total*100))) : 0;
const fmtGB = b => Number.isFinite(+b) ? (+b/1073741824).toFixed(1)+' GB' : '—';
async function api(path,payload) {
  const opts = {credentials:'same-origin',headers:{}};
  if(payload !== undefined){opts.method='POST';opts.headers['Content-Type']='application/json';opts.headers['X-CSRF-Token']=csrf;opts.body=JSON.stringify(payload);}
  const res=await fetch(path,opts); const value=await res.json();
  if(!res.ok) throw new Error(value.error || 'Verzoek mislukt');
  return value;
}
function error(msg){$('error').textContent=msg;$('error').classList.remove('hidden');setTimeout(()=>$('error').classList.add('hidden'),7000);}
function metric(label, n){return `<div class="stat"><div class="label">${esc(label)}</div><div class="number">${esc(n)}</div><div class="note">Laatste status van verbonden agents</div></div>`;}
function renderInventory(){
  const q=$('docker-search').value.toLowerCase(), filter=$('docker-filter').value, sort=$('docker-sort').value;
  const rows=Object.entries(current.nodes||{}).flatMap(([name,n])=>(n.docker?.containers||[]).map(c=>({...c,node:name,offline:n.offline})));
  const issue=c=>c.state!=='running'||/unhealthy/i.test(c.status||'');
  const shown=rows.filter(c=>[c.node,c.name,c.image,c.compose?.project,c.compose?.service].join(' ').toLowerCase().includes(q)&&(filter==='all'||(filter==='issues'?issue(c):c.state==='running'))).sort((a,b)=>String(a[sort==='server'?'node':sort]||'').localeCompare(String(b[sort==='server'?'node':sort]||'')));
  const groups=new Map();
  for(const c of shown){
    const project=c.compose?.project||'Losse containers';
    const key=JSON.stringify([c.node,project]);
    if(!groups.has(key))groups.set(key,{node:c.node,project,items:[]});
    groups.get(key).items.push(c);
  }
  const actions=c=>[['start_container','Starten'],['stop_container','Stoppen'],['restart_container','Herstarten'],['docker_logs','Logs'],['docker_image_check','Update controleren']].map(([a,label])=>{
    const blocked=c.offline||((current.profiles?.[c.node]||'read')==='read'&&['start_container','stop_container','restart_container'].includes(a))||(a==='start_container'&&c.state==='running')||(['stop_container','restart_container'].includes(a)&&!['running','restarting'].includes(c.state));
    return `<button type="button" class="smallbtn" data-container-action="${a}" data-node="${esc(c.node)}" data-container="${esc(c.name)}" ${blocked?'disabled':''}>${label}</button>`;
  }).join(' ');
  $('inventory').innerHTML=`<p class="muted">${shown.length} / ${rows.length} containers · laatst ontvangen status</p><p class="muted">Kies een actie bij een container. Lokale agentrechten blijven gelden. Verwijderen is nog niet beschikbaar.</p>${[...groups.values()].map(g=>`<section class="docker-project"><h3>${esc(g.project)} <small>· ${esc(g.node)}</small></h3><p class="muted">${g.items.filter(c=>c.state==='running').length}/${g.items.length} actief (huidig filter)</p><div class="scroll"><table><thead><tr><th>Container</th><th>Status</th><th>Acties</th></tr></thead><tbody>${g.items.map(c=>`<tr><td><b>${esc(c.name)}</b><br><small>${esc(c.image)}</small><details><summary>Afhankelijkheden en netwerken</summary><p>${esc(c.compose?.depends_on||'Onbekend')}</p><p>${esc((c.networks||[]).join(', '))}</p><p>${esc(c.compose?.['project.working_dir']||'')}</p></details></td><td>${esc(c.status)}${c.offline?' (verouderd)':''}</td><td><div class="docker-actions">${actions(c)}</div></td></tr>`).join('')}</tbody></table></div></section>`).join('')||'<p>Geen containers gevonden.</p>'}`;
}
function renderDetail(){
  const n=current.nodes[detailNode]; $('server-detail').classList.toggle('hidden',!n); $('server-cards').classList.toggle('hidden',!!n); if(!n)return;
  $('server-detail').innerHTML=`<a href="#servers">← Alle servers</a><h3>${esc(detailNode)}</h3><p>${esc(n.platform)} · agent ${esc(n.agent_version)} · uptime ${Math.floor((n.uptime_s||0)/86400)} dagen · load ${esc((n.load||[]).join(' / '))}</p><p>RAM beschikbaar ${fmtGB(n.memory?.available)} · opslag vrij ${fmtGB(n.disk?.free)}</p><p>Docker: ${esc(n.docker?.error|| (n.docker?.truncated?'Inventaris begrensd':'Laatste inventaris'))}</p><details><summary>${esc(n.packages?.count??'?')} pakketupdates (cache)</summary><p>${esc(n.packages?.note||'')} · ${time(n.packages?.checked_at)}</p><pre>${esc((n.packages?.details||n.packages?.packages||[]).join('\n'))}</pre></details><button class="ghost" id="detail-docker">Docker bekijken</button>`;
}
function renderAlerts(){
 const alerts=[];for(const [name,n] of Object.entries(current.nodes||{})){if(n.offline)alerts.push(name+' offline');if(n.docker?.error||n.docker?.truncated)alerts.push(name+' Docker-inventaris onvolledig');for(const c of n.docker?.containers||[])if(c.state==='restarting'||/unhealthy/i.test(c.status||''))alerts.push(name+' · '+c.name+' · '+c.status);for(const [key,free] of [['memory','available'],['disk','free']])if(n[key]?.total&&n[key][free]/n[key].total<.15)alerts.push(name+' · '+key+' minder dan 15% vrij');}
 $('alert-list').innerHTML=alerts.length?alerts.map(a=>`<p>${esc(a)}</p>`).join(''):'Geen acute meldingen in de ontvangen snapshots.';
}
function renderCapabilities(){ $('capabilities').innerHTML=`<h3>Hub ${esc(current.version||'onbekend')}</h3><p>Dashboardverbinding actief. Verwachte MCP-catalogus (geen bewijs dat ChatGPT alle tools heeft geladen):</p><ul>${(current.mcp_tools||[]).map(t=>`<li>${esc(t)}</li>`).join('')}</ul><p>Nieuwe acties vereisen lokale opt-in en dashboardgoedkeuring.</p>`; }
function legacyRoute(){const raw=location.hash.slice(1)||'overview'; const [page,encoded]=raw.split('/');const valid=['overview','servers','docker','requests','activity','prompts','settings','releases'];const active=valid.includes(page)?page:'overview';try{detailNode=active==='servers'&&encoded?decodeURIComponent(encoded):'';}catch{detailNode='';}for(const id of [...valid,'stats','alerts'])$(id).classList.toggle('hidden',!(id===active||(active==='overview'&&['stats','servers','alerts'].includes(id))));document.querySelectorAll('.nav-item').forEach(a=>a.classList.toggle('selected',a.hash==='#'+active));renderDetail();window.scrollTo(0,0);}
function renderAudit(){
  $('events').innerHTML=(current.events||[]).filter(e=>JSON.stringify(e).toLowerCase().includes($('audit-search').value.toLowerCase())).map(e=>`<div class="event"><div class="event-icon">${e.kind==='failed'?'!':e.kind==='completed'?'✓':'↳'}</div><div class="event-main"><strong>${esc(e.kind)} ${esc(e.node)}</strong><small>${esc(e.detail)}</small></div><span class="event-time">${time(e.at)}</span></div>`).join('') || '<div class="empty">Nog geen gebeurtenissen.</div>';
}

function route(){
  const [page,encoded]=location.hash.slice(1).split('/');
  const active=['servers','docker','requests','settings','releases','activity','network'].includes(page)?page:'overview';
  for(const id of ['overview','servers','docker','requests','activity','prompts','settings','releases','stats','alerts','network']) $(id).classList.toggle('hidden',!(id===active||(active==='overview'&&['stats','servers','alerts'].includes(id))));
  try{detailNode=active==='servers'&&encoded?decodeURIComponent(encoded):'';}catch{detailNode='';}
  renderDetail();
  document.querySelectorAll('.nav-item').forEach(a=>a.classList.toggle('selected',a.hash==='#'+(active==='servers'||active==='docker'?'overview':active)));
}
async function checkServers(name){
  const entries=Object.entries(current.nodes||{}).filter(([key,n])=>(!name||name===key)&&!n.offline);
  const result=await Promise.allSettled(entries.map(([node])=>api('/api/requests',{node,action:'snapshot',target:'',reason:'Actuele statuscontrole vanuit dashboard'})));
  await refresh();
  checkPrompts(name);
  const note=document.createElement('p');
  note.textContent=result.filter(x=>x.status==='fulfilled').length+' actuele controles aangevraagd; resultaten verschijnen na uitvoering door de agents. Prompts gebruiken de laatst ontvangen metingen.';
  $('simple-prompts').prepend(note);
  if(result.some(x=>x.status==='rejected'))error('Niet alle controles konden worden aangevraagd.');
}
function checkPrompts(name){
  const items=Object.entries(current.nodes||{}).filter(([key])=>!name||name===key);
  const output=[];
  for(const [key,n] of items){
    const issues=[];
    if(n.offline) issues.push('offline heartbeat');
    if(n.disk?.total&&n.disk.free/n.disk.total<.15)issues.push('onvoldoende vrije schijfruimte');
    if(n.diagnostics?.expected_mounts?.some(m=>!String(n.diagnostics.mounts||'').split('\n').some(l=>l.split(/\s+/)[0]===m.target)))issues.push('ontbrekende NAS-koppeling');
    for(const c of n.docker?.containers||[])if(c.state==='restarting'||/unhealthy/i.test(c.status||''))issues.push(c.name+' '+c.status);
    if(n.packages?.count)issues.push(n.packages.count+' gecachete pakketupdates');
    output.push('Controleer '+key+' via CodePug Homelab. '+(issues.length?'Onderzoek: '+issues.join('; ')+'. ':'Controleer de algemene gezondheid. ')+'Verifieer actuele metingen, stel veilig onderhoud voor en voer wijzigingen alleen na goedkeuring uit.');
  }
  $('simple-prompts').replaceChildren(...output.map(prompt=>{
    const p=document.createElement('p'), b=document.createElement('button'), a=document.createElement('a');
    p.textContent=prompt+' ';b.className='ghost';b.textContent='Kopieer prompt';b.onclick=async()=>{try{await navigator.clipboard.writeText(prompt);b.textContent='Gekopieerd';}catch{error('Kopiëren mislukt');}};
    a.href='https://chatgpt.com/';a.target='_blank';a.rel='noopener noreferrer';a.textContent=' ChatGPT openen';p.append(b,a);return p;
  }));
}
async function requestPower(name,action){
  try{await api('/api/requests',{node:name,action,target:'5',reason:'Dashboard server power'});location.hash='requests';await refresh();}catch(e){error(e.message);}
}
function simpleControls(){
  const cards=$('server-cards').querySelectorAll('article');
  Object.keys(current.nodes||{}).forEach((name,i)=>{
    const card=cards[i];if(!card)return;
    const row=document.createElement('div');row.className='actions';
    for(const [label,fn] of [['Controleren',()=>checkServers(name)],['Herstarten',()=>requestPower(name,'schedule_reboot')],['Uitschakelen',()=>requestPower(name,'schedule_shutdown')]]){
      const b=document.createElement('button');b.className='ghost';b.textContent=label;b.onclick=fn;row.append(b);
    }card.append(row);
  });
}

function render(){
  const nodes=Object.entries(current.nodes || {}); const online=nodes.filter(([,n])=>!n.offline);
  const containers=online.flatMap(([,n])=>n.docker?.containers||[]);
  const problems=containers.filter(c=>c.state!=='running'||/unhealthy/i.test(c.status||''));
  const updates=online.reduce((s,[,n])=>s+(n.packages?.count||0),0);
  $('stats').innerHTML=metric('Servers bereikbaar',`${online.length} / ${nodes.length}`)+metric('Docker-containers',containers.length)+metric('Aandacht vereist',problems.length)+metric('Mogelijke updates',updates);
  $('server-cards').innerHTML=nodes.map(([name,n])=>{
    const c=n.docker?.containers||[], running=c.filter(x=>x.state==='running').length;
    const mm=n.memory||{}, dd=n.disk||{};
    const mu=pct(mm.total-mm.available,mm.total),du=pct(dd.total-dd.free,dd.total);
    return `<article class="server-card ${n.offline?'offline':''}"><div class="server-head"><div class="server-name"><button class="linkbtn" data-server="${esc(name)}">${esc(name)}</button></div><span class="pill ${n.offline?'bad':(c.some(x=>/unhealthy/i.test(x.status))?'warn':'')}">${n.offline?'Offline':'● Online'}</span></div><div class="server-sub">${esc(n.platform||'Linux')+' · agent '+esc(n.agent_version||'1.0 / onbekend')} · ${ago(n.last_seen)}</div><div class="metric-row"><div><div class="metric-head"><span>RAM</span><b>${mu}%</b></div><progress class="meter ${mu>85?'warning':''}" max="100" value="${mu}"></progress></div><div><div class="metric-head"><span>Opslag</span><b>${du}%</b></div><progress class="meter ${du>85?'warning':''}" max="100" value="${du}"></progress></div></div><div class="server-footer"><span>◫ Docker ${running}/${c.length} actief</span><span>↑ ${n.packages?.count??'?'} updates*</span></div></article>`;
  }).join('') || '<div class="empty">Nog geen servers geconfigureerd.</div>';
  simpleControls(); renderProfiles(); renderPlans(); renderNetwork(); renderInventory(); renderDetail(); renderAlerts(); renderCapabilities(); renderReleases();
  const nodeSelect=$('node'),sel=nodeSelect.value; nodeSelect.innerHTML=nodes.map(([name])=>`<option value="${esc(name)}">${esc(name)}</option>`).join('');
  if(current.nodes[sel]) nodeSelect.value=sel;
  const pending=(current.jobs||[]).filter(j=>j.status==='pending');
  $('pending').innerHTML=pending.map(j=>`<div class="request"><div class="request-head"><b>${esc(j.action)} ${esc(j.target)}</b><span class="pill warn">Goedkeuring vereist</span></div><span class="muted">${esc(j.node)} · ${time(j.created_at)} · ${esc(j.created_by)}</span><small>${esc(j.reason)}</small><div class="actions"><button class="smallbtn" data-decision="approve" data-id="${esc(j.id)}">✓ Goedkeuren</button><button class="smallbtn deny" data-decision="deny" data-id="${esc(j.id)}">× Weigeren</button></div></div>`).join('') || '<div class="empty">Geen opdrachten die goedkeuring nodig hebben.</div>';
  $('jobrows').innerHTML=(current.jobs||[]).slice(0,30).map(j=>`<tr><td>${esc(j.node)}</td><td>${esc(j.action)} ${esc(j.target)}</td><td>${time(j.created_at)}</td><td><span class="pill ${j.status==='failed'||j.status==='denied'?'bad':j.status==='pending'||j.status==='approved'?'warn':''}">${esc(j.status)}</span></td><td >${j.result?`<details><summary>Bekijk resultaat</summary><pre>${esc(j.result)}</pre></details>`:esc(j.reason||'—')}</td></tr>`).join('') || '<tr><td colspan="5" class="empty">Nog geen opdrachten.</td></tr>';
  renderAudit();
  $('last-refresh').textContent='Bijgewerkt '+new Date().toLocaleTimeString('nl-NL');
  $('hub-state').textContent='online';
}
async function refresh(){try{current=await api('/api/dashboard');render();}catch(e){if(e.message==='Niet ingelogd'){$('login-layer').classList.remove('hidden');}else error(e.message);}}
async function auth(){try{const a=await api('/api/auth');if(a.authenticated){csrf=a.csrf;$('login-layer').classList.add('hidden');await refresh();}else $('login-layer').classList.remove('hidden');}catch(e){error(e.message);}}
$('login-form').addEventListener('submit',async ev=>{ev.preventDefault();try{const r=await api('/api/login',{password:$('password').value});csrf=r.csrf;$('password').value='';$('login-error').textContent='';$('login-layer').classList.add('hidden');await refresh();}catch(e){$('login-error').textContent=e.message;}});
$('logout').addEventListener('click',async()=>{try{await api('/api/logout',{});}catch(e){}csrf='';$('login-layer').classList.remove('hidden');});
$('refresh').addEventListener('click',refresh);
$('action').addEventListener('change',()=>{$('target-field').classList.toggle('hidden',!targetActions.includes($('action').value));});$('action').addEventListener('change',()=>{$('target-label').textContent=['schedule_reboot','schedule_shutdown'].includes($('action').value)?'Minuten vanaf uitvoering (5–120)':$('action').value.startsWith('service_')?'Exacte servicenaam (.service)':$('action').value==='file_inventory'?'Absolute directory (bijv. /var/lib/docker)':'Exacte containernaam';});$('action').dispatchEvent(new Event('change'));
$('submit-request').addEventListener('click',async()=>{const action=$('action').value;if(['start_container','stop_container','restart_container','docker_update'].includes(action)&&!confirm('Controleer server '+$('node').value+' en container '+$('target').value+'. Deze actie kan direct starten afhankelijk van het serverprofiel. Doorgaan?'))return;try{await api('/api/requests',{node:$('node').value,action,target:targetActions.includes(action)?$('target').value.trim():'',reason:$('reason').value.trim()});$('reason').value='';await refresh();}catch(e){error(e.message);}});
$('pending').addEventListener('click',async e=>{const b=e.target.closest('button[data-decision]');if(!b)return;const yes=b.dataset.decision==='approve';if(yes&&!confirm('Deze opdracht echt goedkeuren? De agent kan direct beginnen.'))return;try{await api('/api/requests/'+b.dataset.id+'/'+b.dataset.decision,{});await refresh();}catch(e){error(e.message);}});
const prompts=[
  ['Controle registreren','Voer een gezondheidscontrole uit en registreer een korte samenvatting met homelab_report_check. Wijzig geen servers.'],
  ['Containerlogs','Vraag de logs van de genoemde container ter goedkeuring aan. Analyseer het resultaat pas nadat ik heb goedgekeurd.'],
  ['Gezondheidscheck','Controleer de gezondheid van al mijn homelabservers via CodePug Homelab MCP. Geef RAM, opslag, uptime, Docker-status en top-3 risico’s. Verander niets.'],
  ['Docker-problemen','Bekijk alle gestopte en unhealthy containers. Maak onderscheid tussen bewust gestopt en vermoedelijk defect. Onderzoek eerst; vraag goedkeuring voor acties.'],
  ['Beschikbare updates','Controleer de beschikbare Ubuntu-updates op mijn servers. Geef prioriteit aan beveiligingsupdates en adviseer een veilige volgorde. Voer niets uit zonder dashboardgoedkeuring.'],
  ['Onderhoud voorstellen','Stel een veilig onderhoudsplan op voor EB-UBU-HOME, EB-UBU-MEDIA, EB-UBU-ARR en EB-RASP1. Maak zo nodig afzonderlijke verzoeken aan die ik in het dashboard kan goedkeuren.'],
  ['Docker-herstart','Onderzoek waarom een specifieke container faalt; toon eerst relevante status en afhankelijkheden. Dien een herstartverzoek in, maar voer niet zelf een goedkeuring uit.'],
  ['Wat is er gebeurd?','Lees het activiteitenlogboek van CodePug Homelab MCP en vat samen welke controles en onderhoudsopdrachten zijn aangevraagd, goedgekeurd, mislukt of uitgevoerd.']
];
$('prompt-cards').innerHTML=prompts.map(([title,prompt],i)=>`<button class="prompt" data-prompt="${i}"><span class="symbol">✦</span><b>${esc(title)}</b><small>${esc(prompt)}</small></button>`).join('');
$('prompt-cards').addEventListener('click',async e=>{const b=e.target.closest('[data-prompt]');if(!b)return;try{await navigator.clipboard.writeText(prompts[+b.dataset.prompt][1]);b.querySelector('b').textContent='Gekopieerd ✓';setTimeout(()=>b.querySelector('b').textContent=prompts[+b.dataset.prompt][0],1700);}catch(e){error('Kopiëren werkt alleen via HTTPS of localhost; selecteer de prompt handmatig.');}});
for(const id of ['docker-search','docker-filter','docker-sort'])$(id).addEventListener('input',renderInventory);
$('server-cards').addEventListener('click',e=>{const b=e.target.closest('[data-server]');if(b)location.hash='servers/'+encodeURIComponent(b.dataset.server);});
$('server-detail').addEventListener('click',e=>{if(e.target.id==='detail-docker'){$('docker-search').value=detailNode;renderInventory();location.hash='docker';}});
$('inventory').addEventListener('click',e=>{
  const b=e.target.closest('[data-container-action]');if(!b||b.disabled)return;
  const {node,container,containerAction:action}=b.dataset;
  const n=current.nodes?.[node];if(!n||n.offline||!n.docker?.containers?.some(c=>c.name===container)){error('Containerstatus verouderd. Vernieuw eerst.');return;}
  $('node').value=node;$('action').value=action;$('action').dispatchEvent(new Event('change'));$('target').value=container;
  $('reason').value='';location.hash='requests';
});
$('audit-search').addEventListener('input',renderAudit);
$('audit-export').addEventListener('click',()=>{const blob=new Blob([JSON.stringify({generated_at:current.generated_at,events:current.events,jobs:current.jobs},null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='codepug-audit.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
window.addEventListener('hashchange',route);route();
const savedTheme=localStorage.getItem('cp-theme')||'dark';document.documentElement.dataset.theme=savedTheme;
$('theme').addEventListener('click',()=>{const t=document.documentElement.dataset.theme==='dark'?'light':'dark';document.documentElement.dataset.theme=t;localStorage.setItem('cp-theme',t);});
auth();setInterval(()=>{if($('autorefresh').checked && $('login-layer').classList.contains('hidden') && !document.querySelector('details[open] pre'))refresh();},60000);

function renderReleases(){
  $('release-ready').innerHTML=Object.entries(current.nodes||{}).map(([name,n])=>`<p>${esc(name)} — ${esc(n.agent_version||'onbekend')} · ${n.updater_ready&&!n.offline?'Lokaal gereed (gemeld)':'Niet gereed'}</p>`).join('');
  $('release-plans').innerHTML=(current.rollouts||[]).map(r=>`<div class="panel"><h3>${esc(r.target.split('@')[0])} · ${esc(r.status)}</h3><p class="release-hash">Manifest SHA256: ${esc(r.target.split('@')[1])}</p><p>${esc(r.reason)}</p>${r.steps.map(j=>`<p>${esc(j.node)} / ${esc(j.action)} — ${esc(j.status)} ${j.result?`<details><summary>Resultaat</summary><pre>${esc(j.result)}</pre></details>`:''}</p>`).join('')}${r.status==='pending'?`<button class="primary" data-release="${esc(r.id)}" data-choice="approve">Deze release goedkeuren</button> <button class="ghost" data-release="${esc(r.id)}" data-choice="deny">Weigeren</button>`:r.status==='running'?`<button class="ghost" data-release="${esc(r.id)}" data-choice="stop">Stop na huidige stap</button>`:''}</div>`).join('')||'<p class="muted">Nog geen releaseplannen.</p>';
}
$('release-request').addEventListener('click',async()=>{try{await api('/api/releases',{target:$('release-target').value.trim(),reason:'Dashboard releaseplan'});await refresh();}catch(e){error(e.message);}});
$('release-plans').addEventListener('click',async e=>{const b=e.target.closest('[data-release]');if(!b)return;const r=(current.rollouts||[]).find(x=>x.id===b.dataset.release);if(!r)return;if(b.dataset.choice==='stop'&&!confirm('Stop de uitrol na de eventuele lopende stap?'))return;if(b.dataset.choice==='approve'&&!confirm('Controleer lokaal de ondertekende manifestchecksum. Installeer '+r.target+' op vier agents en de hub?'))return;try{await api('/api/releases/'+r.id+'/'+b.dataset.choice,{});await refresh();}catch(e){error(e.message);}});

$('check-all').addEventListener('click',()=>checkServers(''));

$('enroll-agent').addEventListener('click',async()=>{
  const b=$('enroll-agent');b.disabled=true;
  try{
    if(location.protocol!=='https:')throw new Error('Gebruik het HTTPS-dashboard voor registratie');
    const r=await api('/api/enroll',{node:$('enroll-node').value.trim(),device_id:$('enroll-device').value,role:$('enroll-role').value,origin:location.origin});
    const url=URL.createObjectURL(new Blob([r.installer],{type:'text/x-python'}));
    const a=document.createElement('a');a.href=url;a.download='install-'+r.node+'.py';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    $('enroll-node').value='';await refresh();
  }catch(e){error(e.message);}finally{b.disabled=false;}
});

function renderNetwork(){
 const devices=current.devices||[];
 const sync=document.createElement('p');
 sync.textContent=(current.netalertx||[]).map(x=>x.instance+': '+(x.ok?'Gesynchroniseerd ('+x.count+' apparaten)':'Synchronisatie mislukt; vorige gegevens behouden')).join(' · ')||'NetAlertX: niet geconfigureerd of nog geen synchronisatie';
 const select=$('enroll-device'),selected=select.value;
 select.replaceChildren(new Option('Nieuw apparaat',''),...devices.filter(d=>!d.ignored).map(d=>new Option(d.label,d.id)));
 if([...select.options].some(o=>o.value===selected))select.value=selected;
 const rows=devices.map(d=>{
   const card=document.createElement('article');card.className='panel';
   const heading=document.createElement('h3');heading.textContent=d.label;
   const info=document.createElement('p');info.textContent=[d.ip,d.mac,d.seen_at?'Gezien '+time(d.seen_at):'Geen netwerkmeting',d.source].filter(Boolean).join(' · ');
   const agents=document.createElement('p');agents.textContent='Agents: '+((d.agents||[]).map(a=>a.node+' ('+a.role+')').join(', ')||'Geen');
   const name=document.createElement('input');name.value=d.label;name.maxLength=100;name.setAttribute('aria-label','Apparaatnaam');
   const kind=document.createElement('select');for(const k of ['unknown','linux','nas','router','switch','windows','other'])kind.add(new Option(k,k));kind.value=d.kind;
   const candidate=document.createElement('input');candidate.type='checkbox';candidate.checked=!!d.candidate;
   const ignored=document.createElement('input');ignored.type='checkbox';ignored.checked=!!d.ignored;
   const cLabel=document.createElement('label');cLabel.append(candidate,' Geschikt voor agent ');
   const iLabel=document.createElement('label');iLabel.append(ignored,' Negeren ');
   const save=document.createElement('button');save.className='ghost';save.textContent='Opslaan';
   save.onclick=async()=>{try{await api('/api/devices/update',{id:d.id,label:name.value,kind:kind.value,candidate:candidate.checked,ignored:ignored.checked});await refresh();}catch(e){error(e.message);}};
   const link=document.createElement('select');link.add(new Option('Bestaande agent koppelen',''));for(const node of Object.keys(current.nodes||{}))link.add(new Option(node,node));
   const role=document.createElement('select');for(const k of ['linux','nas','monitor','service'])role.add(new Option(k,k));
   const attach=document.createElement('button');attach.className='ghost';attach.textContent='Koppelen';attach.onclick=async()=>{if(!link.value)return;try{await api('/api/devices/link',{id:d.id,node:link.value,role:role.value});await refresh();}catch(e){error(e.message);}};
   const observations=document.createElement('div');
   for(const x of d.netalertx||[]){
     const p=document.createElement('p');
     p.textContent=['NetAlertX: '+x.instance,x.name,x.ip,x.vendor,x.kind,x.status,'Import: '+new Date(x.synced_at*1000).toLocaleString()].filter(Boolean).join(' · ');
     observations.append(p);
   }
   card.append(heading,info,observations,agents,name,kind,cLabel,iLabel,save,document.createElement('hr'),link,role,attach);
   const hardware=(d.agents||[]).flatMap(a=>(current.nodes?.[a.node]?.wol_interfaces||[]));
   if(hardware.length){
     const p=document.createElement('p');
     p.textContent='WoL hardware: '+hardware.map(x=>x.interface+': '+(x.magic_enabled?'actief':x.magic_supported?'ondersteund, niet actief':'niet ondersteund')).join(', ');
     card.append(p);
   }
   const senders=Object.entries(current.nodes||{}).filter(([node,n])=>!n.offline&&(n.wol_targets||[]).includes(d.mac)&&['standard','extended'].includes(current.profiles?.[node]));
   const online=(d.agents||[]).some(a=>current.nodes?.[a.node]&&!current.nodes[a.node].offline);
   if(!d.ignored&&!online&&senders.length){
     const sender=document.createElement('select');
     for(const [node] of senders)sender.add(new Option(node,node));
     const wake=document.createElement('button');wake.className='ghost';wake.textContent='Wake-on-LAN aanvragen';
     wake.onclick=async()=>{wake.disabled=true;try{await api('/api/requests',{node:sender.value,action:'wake_on_lan',target:d.mac,reason:'Inschakelen '+d.label});await refresh();}catch(e){error(e.message);}finally{wake.disabled=false;}};
     card.append(sender,wake);
   }
   return card;
 });
 $('network-devices').replaceChildren(sync,...rows);
}

function renderProfiles(){
 const root=$('server-profiles');
 root.replaceChildren(...Object.entries(current.nodes||{}).map(([name,n])=>{
  const row=document.createElement('p'),label=document.createElement('strong'),sel=document.createElement('select'),save=document.createElement('button');
  label.textContent=name+' ';for(const [v,t] of [['read','Alleen uitlezen'],['standard','Standaard beheer'],['extended','Uitgebreid beheer']])sel.add(new Option(t,v));
  sel.value=current.profiles?.[name]||'read';save.textContent='Opslaan';save.className='ghost';
  save.onclick=async()=>{if(!confirm('Beheerprofiel aanpassen voor '+name+'? Dit bepaalt welke opdrachten zonder extra goedkeuring mogen starten.'))return;try{await api('/api/profiles',{node:name,profile:sel.value});await refresh();}catch(e){error(e.message);}};
  row.append(label,sel,save);return row;
 }));
}
function renderPlans(){
 const root=$('maintenance-plans');
 root.replaceChildren(...(current.plans||[]).map(plan=>{
  const card=document.createElement('div');card.className='panel';
  const heading=document.createElement('h4');heading.textContent=plan.node+' · '+plan.status;
  const reason=document.createElement('p');reason.textContent=plan.reason;
  const steps=document.createElement('ol');
  for(const step of plan.steps||[]){const li=document.createElement('li');li.textContent=step.action+' '+step.target+' — '+step.status;steps.append(li);}
  card.append(heading,reason,steps);
  if(plan.status==='pending')for(const [choice,label] of [['approve','Plan goedkeuren'],['deny','Weigeren']]){
    const b=document.createElement('button');b.className='ghost';b.textContent=label;
    b.onclick=async()=>{if(choice==='approve'&&!confirm('Alle getoonde stappen in dit plan toestaan?'))return;try{await api('/api/plans/'+plan.id+'/'+choice,{});await refresh();}catch(e){error(e.message);}};
    card.append(b);
  }return card;
 }));
}
