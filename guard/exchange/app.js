'use strict';
/* NanoKVM Explorer. No third-party runtime, secrets or file contents in storage/logs. */
const $ = id => document.getElementById(id);
const BASE = new URL('./', location.href);
const CHUNK = 1024 * 1024;
const SVG_NS = 'http://www.w3.org/2000/svg';
const viewLabels = {drives:'Portable KVM',files:'Файлы',trash:'Корзина',transfers:'Передачи',links:'Мои ссылки',connections:'Подключения',phone:'Устройства',windows:'ПК с КВМ'};
const state = {
  active:false, owner:false, csrf:null, view:'drives', volume:'builtin', generation:null, volumes:[], defaultVolume:'builtin', previewCapabilities:null, path:'', search:'', entries:[], total:0,
  selected:new Set(), anchor:null, focused:null, sort:'name', order:'asc', mode:'details',
  history:[{view:'drives',path:'',volume:'builtin'}], historyIndex:0, clipboard:null, pendingAction:null, busy:false, epoch:0,
  capacity:null, uploads:[], transferOffset:0, s3:null, s3Secret:null, secretTimer:null,
  queue:[], uploading:false, paused:false, upload:null, uploadController:null, uploadDestination:'',
  uploadInputDestination:'', uploadInputContext:null, uploadInputTab:null, uploadContext:null, uploadTarget:null, lastUploadReport:null, windowsStatus:null,
  recentTransfers:[], favorites:[], sources:[], tabs:[], activeTab:null
};
let toastTimer, searchTimer, menuAnchor, menuTrigger, modalResolve, dragDepth=0;
const previewCache=new Map(), previewPending=new Map();
const PREVIEW_CACHE_BYTES=8*1024*1024, PREVIEW_CACHE_ENTRIES=64;
let volumesPromise=null, navigationEpoch=0, internalDrag=null, tabHoverTimer=null, tabHoverId=null, devicePollPromise=null;
let previewBytes=0, previewEpoch=0, previewQueue=[], previewRunning=false, thumbnailObserver=null;
let detailsController=null, detailsReturnFocus=null, viewerReturnFocus=null, viewerEntry=null;
const nativeBridge={present:false,available:false,pending:null,version:null,helloPending:false,helloSentAt:0,checkedAt:0};
let folderPickerPending=false;
const uuid = () => crypto.randomUUID();
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
function el(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; }
function icon(name, cls='') {const s=document.createElementNS(SVG_NS,'svg');s.setAttribute('class','icon'+(cls?' '+cls:''));s.dataset.glyph=name;s.setAttribute('aria-hidden','true');const u=document.createElementNS(SVG_NS,'use');u.setAttribute('href','#i-'+name);s.append(u);return s;}
function initializeIcons(root=document) {root.querySelectorAll('[data-icon]').forEach(n=>{const s=icon(n.dataset.icon,n.className);if(n.id)s.id=n.id;n.replaceWith(s);});}
function bytes(n) {n=Number(n)||0;if(n<1024)return n.toLocaleString('ru-RU')+' Б';const a=['КиБ','МиБ','ГиБ','ТиБ'];let u=-1;do{n/=1024;u++;}while(n>=1024&&u<a.length-1);return n.toLocaleString('ru-RU',{maximumFractionDigits:n>=100?0:1})+' '+a[u];}
function countLabel(n) {const t=n%100,k=n%10;return n.toLocaleString('ru-RU')+' '+(t>=11&&t<=14?'элементов':k===1?'элемент':k>=2&&k<=4?'элемента':'элементов');}
function dateValue(value) {if(!value)return null;let n=Number(value);if(!Number.isFinite(n))return new Date(value);if(n>1e16)n/=1e6;else if(n>1e13)n/=1000;else if(n<1e12)n*=1000;return new Date(n);}
function dateText(value) {const d=dateValue(value);return d&&Number.isFinite(d.getTime())?d.toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}):'—';}
function key(entry) {return (entry.volume||state.volume)+':'+(entry.generation||'')+':'+(entry.type==='directory'?'d:':'f:')+(entry.id||entry.path);}
function descriptor(entry) {return {id:entry.id,path:entry.path,type:entry.type};}
function volumeInfo(id=state.volume) {return state.volumes.find(x=>x.id===id);}
function volumeName(id=state.volume) {return volumeInfo(id)?.name||(id==='sd'?'SD-карта':id==='builtin'?'Встроенный накопитель':'Диск подключённого ПК');}
function volumeContext(entry) {return {volume:entry?.volume||state.volume,generation:entry?.volume?entry.generation||null:state.generation};}
function sameVolume(a,b=volumeContext()) {return a.volume===b.volume&&(a.volume==='builtin'||(a.generation||null)===(b.generation||null));}
function validVolumeId(id) {return typeof id==='string'&&/^(?:builtin|sd|host_[a-f0-9]{32}_[A-Za-z0-9_-]+)$/.test(id);}
function section(name){return state.owner||state.sections?.[name]===true;}
function can(action,id=state.volume) {if(action==='share'&&!section('links'))return false;if(!state.owner&&!['read','list','browse','download','preview','upload','mkdir','rename','copy','move','trash','restore','purge','share'].includes(action))return false;const volume=volumeInfo(id);return !!volume?.available&&volume.capabilities?.[action]===true;}
function requireVolume(context,action) {
  const volume=volumeInfo(context.volume);
  if(!volume?.available){const e=Error(volume?.reason||'Накопитель недоступен. Откройте раздел «Portable KVM» и проверьте подключение.');e.code='volume_unavailable';throw e;}
  if(context.volume!=='builtin'&&(!context.generation||context.generation!==volume.generation)){const e=Error('Подключение накопителя изменилось. Откройте «'+volumeName(context.volume)+'» заново.');e.code='volume_changed';throw e;}
  if(action&&!can(action,context.volume))throw Error('Доступ запрещён.');
  return volume;
}
function storagePath(path,volume=state.volume) {if(!validVolumeId(volume))throw Error('Неизвестный накопитель.');return '/api/volumes/'+encodeURIComponent(volume)+path.slice(4);}
function storageRequest(path) {return /^\/api\/(?:explorer|capacity|files|trash|uploads|owner\/uploads|folders|entries\/action)(?:[/?]|$)/.test(path);}
function volumeHeaders(context) {return context.volume!=='builtin'?{'X-Volume-Generation':context.generation||''}:{};}
function invalidateVolume(id,reason) {
  const affected=state.volume===id||viewerEntry?.volume===id||state.clipboard?.volume===id||
    state.pendingAction?.context?.volume===id||state.uploadInputContext?.volume===id||state.uploadContext?.volume===id;
  if(state.volume===id){navigationEpoch++;state.epoch++;}
  for(const tab of state.tabs){if(tab.id===state.activeTab)continue;tab.history=tab.history.filter(x=>x.volume!==id);tab.historyIndex=Math.max(0,Math.min(tab.historyIndex,tab.history.length-1));if(tab.volume===id){const fresh=blankTab();Object.assign(tab,{...fresh,id:tab.id});}}
  if(state.clipboard?.volume===id)state.clipboard=null;
  if(state.pendingAction?.context?.volume===id)state.pendingAction=null;
  if(state.uploadInputContext?.volume===id)state.uploadInputContext=null;
  if(state.uploadContext?.volume===id){state.paused=true;state.uploadController?.abort();}
  if(state.volume===id||viewerEntry?.volume===id)clearPreviews();
  else{for(const [cacheKey,value] of previewCache)if(cacheKey.startsWith(id+':')){previewBytes-=value.cost;previewCache.delete(cacheKey);}for(const job of previewPending.values())if(job.entry.volume===id)job.controller.abort();}
  const current=state.history[state.historyIndex];state.history=state.history.filter(x=>x.volume!==id);state.historyIndex=Math.max(0,state.history.indexOf(current));
  if(state.volume===id){
    state.volume='builtin';state.generation=null;state.capacity=null;state.view='drives';state.path='';state.search='';$('search').value='';state.entries=[];state.selected.clear();state.focused=null;state.anchor=null;state.total=0;state.uploads=[];state.epoch++;
    if(!state.history.length||state.history[state.historyIndex]?.view!=='drives'){state.history.push({view:'drives',path:'',volume:'builtin',generation:null});state.historyIndex=state.history.length-1;}
    closeMenu();renderNavigation();renderFiles();renderTransfers();
  }
  renderTabs();renderPendingAction();if(affected)message(reason||'Накопитель отключён или заменён. Незавершённые действия остановлены; откройте его заново.',true);
}
function invalidateSD(reason) {invalidateVolume('sd',reason);}
const TAB_FIELDS=['view','volume','generation','path','search','entries','total','selected','anchor','focused','sort','order','mode','history','historyIndex','capacity','uploads','transferOffset'];
function navigationTicket() {return {tab:state.activeTab,epoch:navigationEpoch};}
function ticketCurrent(ticket) {return state.active&&ticket.tab===state.activeTab&&ticket.epoch===navigationEpoch;}
function tabSnapshot() {
  const value={};for(const field of TAB_FIELDS)value[field]=state[field];
  value.selected=new Set(state.selected);value.entries=state.entries.slice();value.uploads=state.uploads.slice();value.history=state.history.map(x=>({...x}));
  value.scroll=$('files-pane').scrollTop;value.details=!$('details-pane').hidden;
  return value;
}
function saveActiveTab() {const tab=state.tabs.find(x=>x.id===state.activeTab);if(tab)Object.assign(tab,tabSnapshot());}
function blankTab() {return {id:uuid(),view:'drives',volume:'builtin',generation:null,path:'',search:'',entries:[],total:0,selected:new Set(),anchor:null,focused:null,sort:state.sort,order:state.order,mode:state.mode,history:[{view:'drives',path:'',volume:'builtin',generation:null}],historyIndex:0,capacity:null,uploads:[],transferOffset:0,scroll:0,details:false};}
function tabBase(tab) {return tab.view==='files'?(tab.path?basename(tab.path):volumeName(tab.volume)):viewLabels[tab.view]||'Portable KVM';}
function tabLabel(tab) {
  const title=tabBase(tab);
  if(tab.view!=='files'||!tab.path||!state.tabs.some(other=>
    other.view==='files'&&other.path&&other.volume!==tab.volume&&tabBase(other)===title))return title;
  const source=tab.volume==='builtin'?'KVM':tab.volume==='sd'?'SD':volumeName(tab.volume);
  return source+' · '+title;
}
function tabIcon(tab) {return tab.view==='files'?(tab.path?'folder':tab.volume==='sd'?'sd':'drive'):{drives:'drive',trash:'trash',transfers:'transfer',connections:'link',phone:'phone',windows:'computer',links:'link',settings:'settings'}[tab.view]||'folder';}
function renderTabs() {
  saveActiveTab();const host=$('explorer-tabs');host.replaceChildren();
  for(const tab of state.tabs){
    const active=tab.id===state.activeTab,wrap=el('div',undefined,'explorer-tab'+(active?' active':''));wrap.dataset.tabId=tab.id;
    const button=el('button',undefined,'explorer-tab-button');button.type='button';button.setAttribute('role','tab');button.setAttribute('aria-selected',String(active));button.setAttribute('aria-controls','main-pane');button.tabIndex=active?0:-1;button.dataset.tabId=tab.id;button.id='explorer-tab-'+tab.id;button.title=tabLabel(tab)+(tab.path?' · /'+tab.path:'');
    const label=el('span',tabLabel(tab),'explorer-tab-label');if(active)label.id='tab-title';button.append(icon(tabIcon(tab)),label);button.addEventListener('click',()=>invoke(()=>switchTab(tab.id)));
    button.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();const index=state.tabs.findIndex(x=>x.id===tab.id),next=e.key==='Home'?0:e.key==='End'?state.tabs.length-1:(index+(e.key==='ArrowRight'?1:-1)+state.tabs.length)%state.tabs.length;invoke(async()=>{await switchTab(state.tabs[next].id);host.querySelector('[aria-selected=true]')?.focus();});});
    button.addEventListener('auxclick',e=>{if(e.button===1){e.preventDefault();invoke(()=>closeTab(tab.id));}});
    const close=iconButton('close','Закрыть вкладку «'+tabLabel(tab)+'»',()=>closeTab(tab.id));close.classList.add('explorer-tab-close');close.disabled=state.tabs.length===1;
    wrap.append(button,close);wrap.addEventListener('dragover',e=>hoverTab(e,tab.id,wrap));wrap.addEventListener('dragleave',e=>{if(!wrap.contains(e.relatedTarget)){wrap.classList.remove('drag-hover');clearTabHover(tab.id);}});
    wrap.addEventListener('drop',e=>{if(!hasInternalEntries(e.dataTransfer)&&!hasFiles(e.dataTransfer))return;const target=tab.id===state.activeTab?tabSnapshot():tab;wrap.classList.remove('drag-hover');receiveDrop(e,{tabId:tab.id,view:target.view,path:target.path,volume:target.volume,generation:target.generation});});host.append(wrap);
  }
  $('new-tab-button').disabled=state.tabs.length>=12;$('main-pane').setAttribute('aria-labelledby','explorer-tab-'+state.activeTab);requestAnimationFrame(()=>host.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest',inline:'nearest'}));
}
async function switchTab(id) {
  if(id===state.activeTab)return;const next=state.tabs.find(x=>x.id===id);if(!next)return;
  saveActiveTab();const nextDetails=next.details,nextScroll=next.scroll||0;clearTimeout(searchTimer);hideSecret();closeMenu();closeSidebar();clearPreviews({cache:false});state.activeTab=id;navigationEpoch++;state.epoch++;
  for(const field of TAB_FIELDS)state[field]=next[field];state.selected=new Set(next.selected);state.history=next.history.map(x=>({...x}));
  if(state.volume!=='builtin'&&(!volumeInfo()?.available||state.generation!==volumeInfo()?.generation)){resetCurrentToDevice();}
  $('search').value=state.search;renderNavigation();renderFiles();renderTransfers();setDetails(!!nextDetails&&['files','trash'].includes(state.view));const ticket=navigationTicket(),scroll=nextScroll;
  await refresh({quiet:true});if(ticketCurrent(ticket))$('files-pane').scrollTop=scroll;
}
async function newExplorerTab(location=null) {
  if(state.tabs.length>=12){message('Открыто 12 вкладок. Закройте ненужную, чтобы открыть новую.');return;}
  saveActiveTab();const tab=blankTab();state.tabs.push(tab);await switchTab(tab.id);
  if(location&&state.activeTab===tab.id)await navigate(location.view||'files',location.path||'',{volume:location.volume,generation:location.generation});
  return tab.id;
}
async function closeTab(id) {
  if(state.tabs.length<=1)return;const index=state.tabs.findIndex(x=>x.id===id);if(index<0)return;
  clearTabHover(id);const active=state.activeTab===id,next=state.tabs[index+1]||state.tabs[index-1];state.tabs=state.tabs.filter(x=>x.id!==id);if(active)await switchTab(next.id);renderTabs();
}
function resetCurrentToDevice() {state.view='drives';state.volume='builtin';state.generation=null;state.path='';state.search='';state.entries=[];state.total=0;state.selected=new Set();state.anchor=null;state.focused=null;state.uploads=[];state.transferOffset=0;state.history=[{view:'drives',path:'',volume:'builtin',generation:null}];state.historyIndex=0;}
function resetExplorerTabs() {clearTabHover();finishInternalDrag();state.tabs=[blankTab()];state.activeTab=state.tabs[0].id;resetCurrentToDevice();navigationEpoch++;state.epoch++;renderTabs();}
function hasFiles(transfer) {return Array.from(transfer?.types||[]).includes('Files');}
function hasInternalEntries(transfer) {return Array.from(transfer?.types||[]).includes('application/x-nanokvm-entries')||!!(nativeBridge.pending?.phase==='active'&&hasFiles(transfer));}
function readDraggedEntries(transfer) {
  if(nativeBridge.pending?.phase==='active'&&hasFiles(transfer)&&!Array.from(transfer?.types||[]).includes('application/x-nanokvm-entries'))return nativeBridge.pending.entries.map(x=>({...x}));
  let entries;try{entries=JSON.parse(transfer.getData('application/x-nanokvm-entries'));}catch{return [];}
  if(!Array.isArray(entries)||!entries.length||entries.length>1000||entries.some(x=>!x||!validVolumeId(x.volume)||!['file','directory'].includes(x.type)||typeof x.path!=='string'||x.path.length>4096))return [];
  return entries.map(x=>({...descriptor(x),volume:x.volume,generation:x.generation||null}));
}
function clearTabHover(id=null) {if(id&&tabHoverId!==id)return;clearTimeout(tabHoverTimer);tabHoverTimer=null;tabHoverId=null;}
function hoverTab(e,id,wrap) {
  if(!hasInternalEntries(e.dataTransfer)&&!hasFiles(e.dataTransfer))return;const tab=id===state.activeTab?state:state.tabs.find(x=>x.id===id);if(!tab)return;
  e.preventDefault();wrap.classList.add('drag-hover');e.dataTransfer.dropEffect=tab.view==='files'&&(hasInternalEntries(e.dataTransfer)?can('copy',tab.volume)&&(!internalDrag||sameVolume(internalDrag.context,tab)):can('upload',tab.volume))?'copy':'none';
  if(id===state.activeTab||id===tabHoverId)return;clearTabHover();tabHoverId=id;tabHoverTimer=setTimeout(()=>{clearTabHover();invoke(()=>switchTab(id));},350);
}
function finishInternalDrag() {clearTabHover();if(internalDrag?.element?.classList.contains('drag-source-retained'))internalDrag.element.remove();internalDrag=null;document.querySelectorAll('.drag-hover,.drag-target').forEach(x=>x.classList.remove('drag-hover','drag-target'));}
async function dropEntries(entries,target,action) {
  if(!entries.length)return;if(target.view!=='files')throw Error('Для переноса откройте нужную папку во вкладке.');
  if(!state.tabs.some(x=>x.id===target.tabId))throw Error('Вкладка назначения уже закрыта.');
  const context={volume:target.volume,generation:target.generation};requireVolume(context,action);
  if(entries.some(x=>!sameVolume(x,context)))throw Error('Перенос между накопителями недоступен. Выберите папку на исходном накопителе.');
  if(action==='move'&&entries.every(x=>parentPath(x.path)===target.path)){message('Файлы уже находятся в этой папке.');return;}
  if(entries.some(x=>x.type==='directory'&&(target.path===x.path||target.path.startsWith(x.path+'/'))))throw Error('Папку нельзя перенести или скопировать внутрь самой себя.');
  if(state.busy)throw Error('Дождитесь завершения текущей операции.');
  if(state.pendingAction)throw Error('Сначала проверьте результат незавершённой операции.');
  await performEntryAction({action,entries:entries.map(descriptor),request_id:uuid(),destination:target.path},context);
  message(action==='move'?'Файлы перемещены.':'Копирование завершено.');
}
async function pollDevices() {
  if(!state.active||document.hidden)return;requestNativeCapabilities();if(devicePollPromise)return devicePollPromise;
  devicePollPromise=(async()=>{await refreshVolumes();if(!state.active)return;if(state.view==='drives'){await Promise.all(state.volumes.filter(x=>x.available&&(!x.capacity||x.id===state.volume&&!state.capacity)).map(x=>refreshCapacity({volume:x.id,generation:x.generation||null})));renderDrives();}})();
  try{await devicePollPromise;}finally{devicePollPromise=null;}
}
function selectedEntries() {return state.entries.filter(x=>state.selected.has(key(x)));}
function joinPath(base,name) {return [base,name].filter(Boolean).join('/');}
function parentPath(path) {return path.includes('/')?path.slice(0,path.lastIndexOf('/')):'';}
function basename(path) {return path.split('/').filter(Boolean).pop()||'Хранилище';}
function cleanPath(path) {return String(path||'').replace(/\\/g,'/').replace(/^\/+|\/+$/g,'').split('/').filter(x=>x&&x!=='.').reduce((a,x)=>{if(x==='..')a.pop();else a.push(x);return a;},[]).join('/');}
async function loadPreviewCapabilities() {
  try{const data=await api('/api/preview/capabilities');state.previewCapabilities=data;}
  catch(e){state.previewCapabilities=null;if(e.status===401)throw e;message('Возможности предпросмотра не удалось получить. Файлы доступны для скачивания.',true);}
}
function previewCandidate(entry) {
  if(!entry||entry.type!=='file'||state.view==='trash'||!can('preview',entry.volume||state.volume))return {kind:null};
  const ext=entry.name.includes('.')?'.'+entry.name.split('.').pop().toLowerCase():'';
  const caps=state.previewCapabilities;
  for(const format of ['images','text','pdf','video','heif']){
    const group=caps?.[format];if(!Array.isArray(group?.extensions)||!group.extensions.includes(ext))continue;
    if(!group.enabled)return {kind:null,reason:'Предпросмотр этого формата не установлен на KVM. Файл можно скачать.'};
    if(group.max_input_bytes&&Number(entry.size)>group.max_input_bytes)return {kind:null,reason:'Для этого формата предпросмотр доступен до '+bytes(group.max_input_bytes)+'. Файл можно скачать.'};
    return {kind:format==='text'?'text':'image',format,thumbnail:format!=='text'||group.thumbnail===true,note:format==='pdf'?'Первая страница PDF':format==='video'?'Кадр из видео':''};
  }
  return {kind:null,reason:'Для этого формата предпросмотр недоступен. Файл можно скачать.'};
}
function previewKey(entry,kind) {return [entry.volume||state.volume,entry.generation||'',entry.id,entry.sha||entry.mtime||'',entry.size||0,kind].join(':');}
function currentThumbnail(entry) {const key=previewKey(entry,'thumbnail');return state.active&&state.view==='files'&&state.entries.some(x=>previewKey(x,'thumbnail')===key);}
function abortPreviewError() {return new DOMException('Предпросмотр закрыт','AbortError');}
function cachePreview(key,value) {
  const cost=2*((value.dataUrl||value.text||value.error?.message||'').length);
  if(cost>PREVIEW_CACHE_BYTES)return;
  const prior=previewCache.get(key);if(prior)previewBytes-=prior.cost;
  previewCache.delete(key);previewCache.set(key,{value,cost});previewBytes+=cost;
  while(previewCache.size>PREVIEW_CACHE_ENTRIES||previewBytes>PREVIEW_CACHE_BYTES){const oldest=previewCache.keys().next().value;previewBytes-=previewCache.get(oldest).cost;previewCache.delete(oldest);}
}
async function limitedPreviewBody(response,maximum) {
  const declared=Number(response.headers.get('Content-Length'));
  if(declared>maximum){await response.body?.cancel();throw Error('Предпросмотр превышает допустимый размер. Скачайте файл.');}
  if(!response.body?.getReader){const data=await response.arrayBuffer();if(data.byteLength>maximum)throw Error('Предпросмотр превышает допустимый размер.');return new Blob([data]);}
  const reader=response.body.getReader(),parts=[];let total=0;
  try{for(;;){const {done,value}=await reader.read();if(done)break;total+=value.byteLength;if(total>maximum){await reader.cancel();throw Error('Предпросмотр превышает допустимый размер. Скачайте файл.');}parts.push(value);}}
  finally{reader.releaseLock();}
  return new Blob(parts);
}
async function previewDataURL(blob) {const data=new Uint8Array(await blob.arrayBuffer()),parts=[];for(let i=0;i<data.length;i+=16384)parts.push(String.fromCharCode(...data.subarray(i,i+16384)));return 'data:image/jpeg;base64,'+btoa(parts.join(''));}
async function fetchPreview(entry,kind,signal) {
  const context=volumeContext(entry);requireVolume(context,'preview');
  const url=new URL(storagePath('/api/files/'+encodeURIComponent(entry.id)+'/preview?kind='+kind,context.volume).slice(1),BASE);
  for(let attempt=0;attempt<3;attempt++){
    if(signal.aborted||(kind==='thumbnail'&&!currentThumbnail(entry)))throw abortPreviewError();
    let response;try{response=await window.guardStorageFetch(url,{credentials:'same-origin',cache:'no-store',signal,headers:volumeHeaders(context)});}catch(e){if(e.name==='AbortError')throw e;throw Error('Не удалось загрузить предпросмотр. Проверьте соединение и повторите.');}
    if(response.status===429&&attempt<2){const delay=Math.max(1,Math.min(3,Number(response.headers.get('Retry-After'))||1));await response.body?.cancel();await wait(delay*1000);continue;}
    if(!response.ok){let data;try{data=await response.json();}catch{}const e=Error(data?.error?.message||'Предпросмотр недоступен. Файл можно скачать.');e.code=data?.error?.code;e.status=response.status;if(context.volume!=='builtin'&&['volume_changed','volume_unavailable'].includes(e.code)){if(volumeInfo(context.volume)?.generation===context.generation){
      if(e.code==='volume_changed') invalidateVolume(context.volume,e.message);
      refreshVolumes().catch(()=>{});
    }}if(response.status===401&&state.active){state.active=false;hideSecret();clearPreviews();closeMenu();$('workspace').hidden=true;$('login').hidden=false;}throw e;}
    const mime=(response.headers.get('Content-Type')||'').split(';')[0].trim().toLowerCase();
    if(kind==='text'){
      if(mime!=='text/plain'){await response.body?.cancel();throw Error('Сервер не вернул безопасный текстовый предпросмотр.');}
      const body=await limitedPreviewBody(response,65536);return {kind:'text',text:await body.text(),truncated:response.headers.get('X-Preview-Truncated')==='1'};
    }
    if(mime!=='image/jpeg'){await response.body?.cancel();throw Error('Сервер не вернул безопасный предпросмотр изображения.');}
    const body=await limitedPreviewBody(response,kind==='thumbnail'?1024*1024:4*1024*1024);
    const dataUrl=await previewDataURL(new Blob([body],{type:'image/jpeg'}));
    return {kind:'image',dataUrl,width:Number(response.headers.get('X-Preview-Width'))||0,height:Number(response.headers.get('X-Preview-Height'))||0};
  }
  throw Error('Предпросмотр занят. Повторите немного позже.');
}
async function runPreviewQueue() {
  if(previewRunning)return;previewRunning=true;
  try{while(previewQueue.length&&!document.hidden){
    const job=previewQueue.shift();
    if(job.epoch!==previewEpoch||job.controller.signal.aborted||(job.kind==='thumbnail'&&!currentThumbnail(job.entry))){job.reject(abortPreviewError());if(previewPending.get(job.key)===job)previewPending.delete(job.key);job.externalSignal?.removeEventListener('abort',job.abort);continue;}
    try{const result=await fetchPreview(job.entry,job.kind,job.controller.signal);if(job.epoch!==previewEpoch||job.controller.signal.aborted)throw abortPreviewError();cachePreview(job.key,result);job.resolve(result);}
    catch(e){if(job.epoch===previewEpoch&&['preview_unsupported','preview_too_large','preview_failed'].includes(e.code))cachePreview(job.key,{error:{message:e.message,code:e.code}});job.reject(e);}
    finally{if(previewPending.get(job.key)===job)previewPending.delete(job.key);job.externalSignal?.removeEventListener('abort',job.abort);}
  }}finally{previewRunning=false;}
}
function requestPreview(entry,kind,{signal,priority=false}={}) {
  const key=previewKey(entry,kind),cached=previewCache.get(key);
  if(signal?.aborted)return Promise.reject(abortPreviewError());
  if(cached){previewCache.delete(key);previewCache.set(key,cached);return cached.value.error?Promise.reject(Object.assign(Error(cached.value.error.message),cached.value.error)):Promise.resolve(cached.value);}
  const pending=previewPending.get(key);if(pending&&!pending.controller.signal.aborted)return pending.promise;
  const controller=new AbortController(),job={key,entry,kind,controller,epoch:previewEpoch,externalSignal:signal};
  job.promise=new Promise((resolve,reject)=>{job.resolve=resolve;job.reject=reject;});job.abort=()=>controller.abort();signal?.addEventListener('abort',job.abort,{once:true});
  previewPending.set(key,job);if(priority)previewQueue.unshift(job);else previewQueue.push(job);runPreviewQueue();return job.promise;
}
function clearPreviews({cache=true}={}) {
  previewEpoch++;thumbnailObserver?.disconnect();detailsController?.abort();detailsController=null;
  for(const job of previewPending.values()){job.controller.abort();job.reject(abortPreviewError());job.externalSignal?.removeEventListener('abort',job.abort);}
  previewPending.clear();previewQueue=[];if(cache){previewCache.clear();previewBytes=0;}
  document.querySelectorAll('.file-thumbnail').forEach(img=>img.remove());document.querySelectorAll('.file-visual').forEach(box=>box.classList.remove('has-thumbnail'));
  $('details-content').replaceChildren();delete $('details-content').dataset.signature;closeFilePreview(false);
}
function attachThumbnail(entry,box) {
  const epoch=previewEpoch;
  requestPreview(entry,'thumbnail').then(data=>{if(epoch!==previewEpoch||!state.active||!box.isConnected)return;const img=el('img',undefined,'file-thumbnail');img.alt='';img.decoding='async';img.draggable=false;img.addEventListener('load',()=>{if(box.isConnected)box.classList.add('has-thumbnail');});img.addEventListener('error',()=>{img.remove();box.classList.remove('has-thumbnail');});img.src=data.dataUrl;box.append(img);}).catch(()=>{});
}
function fileVisual(entry,kind) {
  const box=el('div',undefined,'file-visual');box.append(icon(kind.icon,kind.cls));
  const candidate=previewCandidate(entry);if(candidate.kind&&candidate.thumbnail){
    if(candidate.format==='text'||candidate.format==='pdf')box.classList.add('document-visual');
    if(!thumbnailObserver&&'IntersectionObserver' in window)thumbnailObserver=new IntersectionObserver(entries=>{for(const observed of entries)if(observed.isIntersecting){thumbnailObserver.unobserve(observed.target);const item=observed.target.previewEntry;delete observed.target.previewEntry;if(item)attachThumbnail(item,observed.target);}}, {root:$('files-pane'),rootMargin:'120px'});
    if(thumbnailObserver){box.previewEntry=entry;thumbnailObserver.observe(box);}else queueMicrotask(()=>{if(box.isConnected)attachThumbnail(entry,box);});
  }
  return box;
}
function fileKind(entry) {
  if(entry.type==='directory'){
    const volume=volumeInfo(entry.volume||state.volume);
    const match=volume?.kind==='host'&&Object.entries(volume.folders||{}).find(([k,path])=>path===entry.path&&Object.hasOwn(shortcuts,k));
    return {icon:match?shortcuts[match[0]][1]:'folder',cls:'type-folder',label:'Папка'};
  }
  const ext=entry.name.includes('.')?entry.name.split('.').pop().toLowerCase():'';
  if(/^(png|jpe?g|gif|webp|heic|heif|avif|bmp|tiff?|svg)$/.test(ext))return {icon:'image',cls:'type-image',label:ext.toUpperCase()+' · изображение'};
  if(/^(mp4|mov|mkv|avi|webm|m4v|mpeg|mpg)$/.test(ext))return {icon:'video',cls:'type-video',label:ext.toUpperCase()+' · видео'};
  if(/^(mp3|wav|flac|m4a|aac|ogg|opus|aiff)$/.test(ext))return {icon:'audio',cls:'type-audio',label:ext.toUpperCase()+' · аудио'};
  if(/^(zip|rar|7z|tar|gz|xz|bz2|iso)$/.test(ext))return {icon:'archive',cls:'type-archive',label:ext.toUpperCase()+' · архив'};
  if(/^(py|js|ts|json|html|css|sh|ps1|yaml|yml|xml|sql|md)$/.test(ext))return {icon:'code',cls:'type-code',label:ext.toUpperCase()+' · документ'};
  const known={pdf:'Документ PDF',doc:'Документ Word',docx:'Документ Word',xls:'Таблица Excel',xlsx:'Таблица Excel',txt:'Текстовый документ',exe:'Приложение',msi:'Установщик Windows'};
  return {icon:'file',cls:'type-file',label:known[ext]||(ext?'Файл '+ext.toUpperCase():'Файл')};
}
function message(text,error=false) {clearTimeout(toastTimer);if(!text){$('message').hidden=true;return;}$('message-text').textContent=text;$('message').classList.toggle('error',error);$('message').hidden=false;if(!error)toastTimer=setTimeout(()=>{$('message').hidden=true;},6500);}
function connection(ok) {$('connection').hidden=ok;$('connection-label').textContent=ok?'':'Нет связи';}
async function api(path,{method='GET',body,signal,volume=state.volume,generation=volume===state.volume?state.generation:null}={}) {
  const scoped=storageRequest(path),context={volume,generation};
  if(scoped){requireVolume(context);path=storagePath(path,volume);}
  const headers=scoped?volumeHeaders(context):{};if(method!=='GET'&&method!=='HEAD'&&state.csrf)headers['X-CSRF-Token']=state.csrf;
  let raw=body;if(body!==undefined&&!(body instanceof Blob)){headers['Content-Type']='application/json';raw=JSON.stringify(body);}else if(body instanceof Blob)headers['Content-Type']='application/octet-stream';
  let response;try{response=await window.guardStorageFetch(new URL(path.replace(/^\//,''),BASE),{method,headers,body:raw,signal,credentials:'same-origin',cache:'no-store'});}catch(e){if(e.name==='AbortError')throw e;if(e.status===403||e.code==='forbidden'||/нет доступа|доступ запрещён/i.test(e.message))throw Error('Для этого действия нет доступа.');connection(false);const error=Error('Соединение с NanoKVM прервалось. Обновите список, чтобы проверить результат операции.');error.code='connection_lost';throw error;}
  let data;try{data=await response.json();}catch{connection(false);throw Error('Сервер не ответил в ожидаемом формате. Обновите страницу и проверьте состояние файлов.');}
  if(!response.ok||!data.ok){const e=Error(data.error?.message||'Операция не выполнена');e.code=data.error?.code;e.status=response.status;e.result=data.result;if(scoped&&volume!=='builtin'&&['volume_changed','volume_unavailable'].includes(e.code)){if(volumeInfo(context.volume)?.generation===context.generation){
      if(e.code==='volume_changed') invalidateVolume(context.volume,e.message);
      refreshVolumes().catch(()=>{});
    }}if(response.status===401&&state.active){state.active=false;hideSecret();clearPreviews();closeMenu();$('workspace').hidden=true;$('login').hidden=false;}throw e;}
  connection(true);return data;
}
function invoke(fn) {return Promise.resolve().then(fn).catch(e=>{if(e.name!=='AbortError')message(e.message||'Операция не выполнена',true);});}
function actionButton(label,action,{iconName,cls='secondary',disabled=false}={}) {const b=el('button',undefined,cls);b.type='button';b.disabled=disabled;if(iconName)b.append(icon(iconName));if(label)b.append(el('span',label));b.addEventListener('click',()=>invoke(async()=>{b.disabled=true;try{await action();}finally{if(b.isConnected)b.disabled=disabled;}}));return b;}
function livePC(){return state.volumes.filter(v=>v.kind==='host'&&v.available);}
function hostName(){
  const v=livePC()[0];
  return v?.computer||v?.host_label||'Этот компьютер';
}
function renderWindowsStatus(){
  const online=livePC().length>0;
  $('windows-status').textContent=online?hostName():'Нет связи с ПК';
  $('usb-hint').textContent=online?'Выберите диск или откройте все накопители.':'Проверьте USB и запустите TID Host на подключённом ПК.';
  $('windows-open').disabled=!online;$('usb-install').hidden=online||!state.owner;
  $('host-connect-button').hidden=!state.owner||online;
  $('windows-hosts').replaceChildren(...livePC().map(v=>{
    const button=actionButton(v.name,()=>openVolume(v.id),{iconName:'drive'});
    const cap=v.capacity;
    if(cap&&cap.filesystem_bytes){
      const bar=el('progress');bar.max=cap.filesystem_bytes;bar.value=cap.filesystem_bytes-cap.free_bytes;
      bar.classList.toggle('low',bar.value/bar.max>=.9);
      button.append(bar,el('small',bytes(cap.free_bytes)+' свободно из '+bytes(cap.filesystem_bytes)));
    }
    return button;
  }));
  renderNativeStatus();
}
async function connectUSB(){
  if(!state.owner)return;
  if(state.view!=='windows')await navigate('windows','',{volume:'builtin'});
  else await refreshVolumes();
  if(state.view!=='windows')return;
  renderWindowsStatus();
  if(livePC().length)await navigate('drives','',{volume:'builtin'});

}
function renderNativeStatus() {
  $('native-drag-status').textContent=nativeBridge.available?'Это окно KVM Storage поддерживает перетаскивание файлов и папок прямо на рабочий стол. Всегда создаётся копия.':nativeBridge.present?'Сетевой диск KVM пока не подключён. После подключения перетаскивание на рабочий стол станет доступно автоматически.':'В браузере сохраняйте файлы кнопкой «Скачать». Файлы и папки можно перетаскивать в хранилище; перенос на рабочий стол доступен уже подключённому приложению KVM Storage.';
}
function ownerBridge() {
  try{
    const user=parent.guardSession?.();
    if(parent===window||parent.location.origin!==location.origin||user?.state!=='authorized'||user.role!=='owner')return null;
    return parent.chrome?.webview;
  }catch{return null;}
}
function initializeNativeBridge() {
  const bridge=ownerBridge();if(!bridge?.postMessage||!bridge?.addEventListener)return;
  nativeBridge.present=true;
  bridge.addEventListener('message',event=>{
    const data=event.data;if(!data||data.protocol!==1)return;
    if(data.type==='portable-kvm.capabilities'){nativeBridge.helloPending=false;nativeBridge.checkedAt=Date.now();nativeBridge.available=data.copyDragOut===true;nativeBridge.version=data.version||null;renderNativeStatus();}
    if(data.type==='portable-kvm.drag-result'&&nativeBridge.pending?.requestId===data.requestId){nativeBridge.pending=null;finishInternalDrag();if(data.error)message(data.error,true);}
  });
  renderNativeStatus();requestNativeCapabilities(true);
}
function requestNativeCapabilities(force=false) {
  if(!nativeBridge.present||nativeBridge.pending||document.hidden)return;
  const now=Date.now();
  if(nativeBridge.helloPending){
    if(now-nativeBridge.helloSentAt<10000)return;
    nativeBridge.helloPending=false;nativeBridge.available=false;renderNativeStatus();
  }
  if(!force&&nativeBridge.checkedAt&&now-nativeBridge.checkedAt<5000)return;
  nativeBridge.helloPending=true;nativeBridge.helloSentAt=now;
  try{ownerBridge().postMessage({type:'portable-kvm.hello',protocol:1});}
  catch{nativeBridge.helloPending=false;nativeBridge.available=false;nativeBridge.checkedAt=now;renderNativeStatus();}
}
function namespacePath(volume) {return volume?.namespace_path||(volume?.id==='builtin'?'Portable KVM/KVM/Встроенный накопитель':volume?.id==='sd'?'Portable KVM/KVM/SD-карта':null);}
async function dispatchNativeDrag(payload) {
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),3000);
  if(nativeBridge.pending?.requestId!==payload.requestId){clearTimeout(timeout);return;}
  nativeBridge.pending.controller=controller;
  const progress=setTimeout(()=>{if(nativeBridge.pending?.requestId===payload.requestId&&nativeBridge.pending.phase==='checking')message('Удерживайте кнопку мыши — проверяем подключение…');},350);
  try{
    // Do not share an older polling promise: re-read identities for this selection.
    const data=await api('/api/volumes',{signal:controller.signal});
    if(nativeBridge.pending?.requestId!==payload.requestId)return;
    for(const entry of payload.entries){
      const current=(data.volumes||[]).find(x=>x.id===entry.volume);
      if(!current?.available||current.capabilities?.download!==true)throw Error('«'+volumeName(entry.volume)+'» недоступен. Откройте накопитель заново.');
      if(!sameVolume(entry,{volume:current.id,generation:current.generation||null})||String(namespacePath(current)).replace(/\/$/,'')!==String(entry.namespace_path).replace(/\/$/,''))throw Error('Подключение накопителя изменилось. Обновите список и выберите файлы заново.');
    }
    nativeBridge.pending.phase='active';ownerBridge().postMessage(payload);
  }catch(error){
    if(nativeBridge.pending?.requestId!==payload.requestId)return;nativeBridge.pending=null;finishInternalDrag();message(error.name==='AbortError'?'Не удалось быстро проверить накопитель. Повторите перетаскивание после проверки связи.':error.message,true);
  }finally{clearTimeout(timeout);clearTimeout(progress);}
}
function cancelNativeCheck() {if(nativeBridge.pending?.phase==='checking'){const pending=nativeBridge.pending;nativeBridge.pending=null;pending.controller?.abort();finishInternalDrag();message('Перетаскивание отменено. Чтобы скопировать файлы, удерживайте кнопку мыши до появления значка копирования.');}}
function beginEntryDrag(e,item,row) {
  if(state.view!=='files'||state.busy||!(can('copy')||can('download'))){e.preventDefault();return;}
  if(!state.selected.has(key(item))){state.selected=new Set([key(item)]);syncSelection();}
  const selected=selectedEntries(),entries=selected.map(x=>({...descriptor(x),...volumeContext(x)}));
  internalDrag={context:volumeContext(),entries,element:row};e.dataTransfer.effectAllowed='copy';e.dataTransfer.setData('application/x-nanokvm-entries',JSON.stringify(entries));
  if(nativeBridge.available){
    try{
      for(const entry of selected)requireVolume(volumeContext(entry),'download');
      const requestId=uuid(),nativeEntries=entries.map(x=>({...x,namespace_path:namespacePath(volumeInfo(x.volume))}));
      if(nativeEntries.some(x=>!x.namespace_path))throw Error('Этот диск ещё не подключён к Проводнику Windows.');
      const payload={type:'portable-kvm.drag',protocol:1,requestId,entries:nativeEntries};if(JSON.stringify(payload).length>1024*1024)throw Error('Для одного перетаскивания выбрано слишком много длинных путей. Скопируйте их несколькими частями.');
      e.preventDefault();nativeBridge.pending={requestId,entries,phase:'checking'};dispatchNativeDrag(payload);
    }catch(error){e.preventDefault();nativeBridge.pending=null;finishInternalDrag();message(error.message,true);}
    return;
  }
  // Browser drag-out cannot carry a replayable direct HTTP download URL.

}
function iconButton(name,label,action) {const b=actionButton('',action,{iconName:name,cls:'icon-button'});b.title=label;b.setAttribute('aria-label',label);return b;}
function preference(name,fallback) {try{return JSON.parse(localStorage.getItem('nanokvm.explorer.'+name))??fallback;}catch{return fallback;}}
function savePreference(name,value) {try{localStorage.setItem('nanokvm.explorer.'+name,JSON.stringify(value));}catch{/* Preferences are optional. */}}
function persistView() {savePreference('view',{mode:state.mode,sort:state.sort,order:state.order});}
function setBusy(value) {state.busy=value;$('workspace').classList.toggle('busy',value);updateCommands();renderPendingAction();}
async function session() {
  $('loading').hidden=false;
  try {
    const j=window.guardStorageSession();state.csrf=null;state.owner=j.role==='owner';state.active=true;$('login').hidden=true;$('workspace').hidden=false;$('logout').hidden=false;
    if(window.frameElement?.dataset.screen==='yes'){
      $('logout').title='Вернуться к экрану';
      $('logout').setAttribute('aria-label',$('logout').title);
    }
    document.querySelectorAll('.owner-only').forEach(n=>n.hidden=!state.owner);
    await Promise.all([refreshVolumes(),loadPreviewCapabilities()]);renderFavorites();renderNavigation();await refresh({volumes:false});
  }catch(e){if(!state.active){$('login').hidden=false;$('workspace').hidden=true;}if(e.status!==401)message(e.message,true);}
  finally{$('loading').hidden=true;}
}
async function refreshVolumes() {
  if(volumesPromise)return volumesPromise;
  volumesPromise=(async()=>{
    let data=await api('/api/volumes');if(!state.active)return;
    state.sections=data.sections||{};
    $('connect-windows').hidden=!state.owner;
    for(const n of document.querySelectorAll('.nav-item[data-view]')){
      if(['connections','links','transfers'].includes(n.dataset.view))n.hidden=!section(n.dataset.view);
    }
    const previous=state.volumes;
    // Confirm only a transient status. Never retry file operations or reuse a generation.
    const sd=data.volumes?.find(v=>v.id==='sd');
    if(sd&&!sd.available&&previous.some(v=>v.id==='sd'&&v.available)&&
       ['broker_unavailable','mount_preparing','card_check_failed'].includes(sd.reason_code)){
      await wait(350);if(!state.active)return;
      try{data=await api('/api/volumes');}catch{ /* keep the first, unavailable response */ }
      if(!state.active)return;
    }
    const volumes=(data.volumes||[]).filter(x=>validVolumeId(x.id)&&(x.id==='builtin'||x.id==='sd'||x.kind==='host')).map(x=>({...x,available:x.available===true,writable:x.writable===true,capabilities:x.capabilities||{},capacity:x.capacity||(x.generation===volumeInfo(x.id)?.generation?volumeInfo(x.id)?.capacity:undefined)}));
    if(!volumes.some(x=>x.id==='builtin'))throw Error('Сервер не вернул встроенный накопитель. Повторите обновление.');
    state.volumes=volumes;state.defaultVolume=['builtin','sd'].includes(data.default_volume)?data.default_volume:'builtin';
    for(const old of previous){
      if(old.id==='builtin'||!old.available||!old.generation)continue;
      const current=volumeInfo(old.id);
      if(!current?.available)invalidateVolume(old.id,'«'+old.name+'» сейчас недоступна. '+(current?.reason||'Проверьте подключение.'));
      else if(current.generation!==old.generation)invalidateVolume(old.id,'«'+old.name+'» подключена заново. Откройте её ещё раз.');
    }
    renderDrives();renderVolumeNavigation();updateCommands();
  })();
  try{await volumesPromise;}finally{volumesPromise=null;}
}
function renderDrives() {
  if(state.view==='drives')$('status-count').textContent=countLabel(state.volumes.length);
  const host=$('drives'),pcHost=$('host-drives'),signature=JSON.stringify(state.volumes);
  if(host.dataset.signature===signature)return;
  host.dataset.signature=signature;host.replaceChildren();pcHost.replaceChildren();
  $('pc-title').textContent=hostName();
  renderWindowsStatus();
  $('drives-notice').hidden=state.volumes.length>0;$('drives-notice').textContent='Не удалось получить список накопителей. Нажмите «Обновить».';
  for(const volume of state.volumes){
    if(volume.kind==='host'&&!volume.available||volume.id==='sd'&&volume.state==='absent')continue;
    const button=el('button',undefined,'drive-tile'+(!volume.available?' unavailable':''));button.type='button';button.dataset.volume=volume.id;button.disabled=!volume.available;button.title=volume.available?'Открыть '+volume.name:volume.reason||'Накопитель недоступен';
    const visual=el('span',undefined,'drive-visual'+(volume.kind==='removable'?' removable':''));visual.append(icon(volume.kind==='removable'?'sd':volume.kind==='host'?'drive':'memory'));
    const body=el('span',undefined,'drive-tile-body');body.append(el('span',volume.name,'drive-name'));if(volume.kind==='host')body.append(el('span',volume.host_label||'Подключённый ПК','drive-host-name'));
    if(volume.available){
      const cap=volume.capacity;
      if(cap){const meter=el('progress');meter.max=100;meter.value=cap.filesystem_bytes?Math.min(100,(1-cap.free_bytes/cap.filesystem_bytes)*100):0;meter.classList.toggle('low',meter.value>=90);meter.setAttribute('aria-label','Использовано на '+volume.name);body.append(meter,el('span',bytes(cap.free_bytes)+' свободно из '+bytes(cap.filesystem_bytes),'drive-capacity'));}
      else body.append(el('span','Доступен','drive-capacity'));
      if(!volume.writable)body.append(el('span','Только чтение','drive-state'));
    }else{
      const labels={absent:'Не подключена',unmounted:'Не подключена',read_only:'Только чтение',unsupported:'Формат не поддерживается',blocked:'Недоступна',busy:'Используется KVM',error:'Недоступна'};
      body.append(el('span',labels[volume.state]||'Недоступен','drive-state'));
      if(volume.reason)body.append(el('span',volume.reason,'drive-reason'));
    }
    button.append(visual,body);button.addEventListener('click',()=>invoke(()=>openVolume(volume.id)));(volume.kind==='host'?pcHost:host).append(button);
  }
  $('host-drives-empty').hidden=!!livePC().length;
}
const shortcuts={desktop:['Рабочий стол','desktop'],downloads:['Загрузки','downloads'],documents:['Документы','documents'],pictures:['Изображения','pictures'],music:['Музыка','audio'],videos:['Видео','video']};
function folderShortcut(v,k,path){
  if(!Object.hasOwn(shortcuts,k)||typeof path!=='string'||!path||path!==cleanPath(path)||path.includes(':'))return;
  const [label,glyph]=shortcuts[k],ctx={volume:v.id,generation:v.generation};
  const item=actionButton(label,async()=>{
    const ticket=navigationTicket();await refreshVolumes();
    if(ticketCurrent(ticket)){requireVolume(ctx);await navigate('files',path,ctx);}
  },{iconName:glyph,cls:'nav-item quick-path'});
  item.dataset.folder=path;item.dataset.volume=v.id;
  item.title=v.name+' / '+path;
  return item;
}
// Old USB bridges have no known-folder metadata. Only offer a verified,
// unambiguous shell directory on a permitted disk, within this generation.
async function legacyFolders(v,serial){
  const ctx={volume:v.id,generation:v.generation};
  const current=()=>state.active&&$('volume-nav').dataset.signature===serial;
  async function dirs(path){
    const res=await api('/api/explorer?'+new URLSearchParams({path,trash:'0',offset:'0',search:'',sort:'name',order:'asc'}),ctx);
    if(!current()||!Array.isArray(res.entries)||res.total>res.entries.length)return [];
    return res.entries.filter(e=>e.type==='directory'&&e.name&&cleanPath(e.name)===e.name&&!e.name.includes('/')).map(e=>e.name);
  }
  const profiles=(await dirs('Users')).filter(x=>! /^(default( user)?|public|all users|defaultuser0|wdagutilityaccount)$/i.test(x));
  if(!current()||profiles.length!==1)return;
  const base='Users/'+profiles[0],local=await dirs(base);
  if(!current())return;
  const quick=$('known-folders');
  for(const key of Object.keys(shortcuts)){
    const name=local.find(n=>n.toLowerCase()===key);
    if(name)quick.append(folderShortcut(v,key,base+'/'+name));
  }
  highlightFolders();
}
function highlightFolders(){
  for(const b of $('tree-children').querySelectorAll('[data-volume]')){
    b.classList.toggle('active',state.view==='files'&&b.dataset.volume===state.volume&&(b.dataset.folder?state.path===b.dataset.folder:!state.path));
  }
}
function renderVolumeNavigation() {
  const local=$('volume-nav'),pc=$('host-volume-nav'),quick=$('known-folders');
  const signature=JSON.stringify(state.volumes.map(x=>[x.id,x.name,x.host_id,x.host_label,x.computer,x.disk_label,x.available,x.generation,x.folders,x.state]));
  if(local.dataset.signature!==signature){
    local.dataset.signature=signature;
    local.replaceChildren();pc.replaceChildren();quick.replaceChildren();
    $('pc-label').textContent=hostName();
    const crumb=$('breadcrumbs').querySelector('.breadcrumb');if(crumb){crumb.textContent=hostName();crumb.title=hostName();}
    for(const v of state.volumes){
      if(v.kind==='host'&&!v.available||v.id==='sd'&&v.state==='absent')continue;
      const name=v.id==='builtin'?'Память KVM':v.name;
      const b=actionButton(name,()=>openVolume(v.id),{iconName:v.id==='sd'?'sd':v.id==='builtin'?'memory':'drive',cls:'nav-item volume-nav-item',disabled:!v.available});
      b.dataset.volume=v.id;b.title=v.available?v.name:v.reason||'Накопитель недоступен';
      (v.kind==='host'?pc:local).append(b);
    }
    const hosts=livePC();
    for(const k of Object.keys(shortcuts))for(const v of hosts){
      const b=folderShortcut(v,k,v.folders?.[k]);if(b)quick.append(b);
    }
    const system=hosts.filter(v=>/^C:?$/i.test(v.disk_label));
    if(state.owner&&system.length===1&&!hosts.some(v=>v.folders))legacyFolders(system[0],signature).catch(()=>{});
    if(!hosts.length)pc.append(el('span','Нет связи','host-volume-empty'));
  }
  highlightFolders();
}
async function openVolume(id) {
  const ticket=navigationTicket();await refreshVolumes();if(!ticketCurrent(ticket))return;const volume=volumeInfo(id);if(!volume?.available)throw Error(volume?.reason||'Накопитель недоступен.');
  await navigate('files','',{volume:id,generation:volume.generation||null});
}
async function refresh({quiet=false,volumes=true}={}) {
  if(!state.active)return;const ticket=navigationTicket();if(volumes)await refreshVolumes();if(!ticketCurrent(ticket))return;
  const context=volumeContext(),tasks=[];
  if(state.view==='drives'){
    for(const volume of state.volumes)if(volume.available)tasks.push(refreshCapacity({volume:volume.id,generation:volume.generation||null}));
  }else if(['files','trash','transfers'].includes(state.view)&&volumeInfo()?.available){tasks.push(refreshCapacity(context));if(state.owner ? volumeInfo()?.kind!=='host'||can('upload') : state.view==='transfers'&&section('transfers'))tasks.push(refreshTransfers());}
  if(state.view==='files'||state.view==='trash')tasks.push(loadEntries(false,quiet));
  if(state.view==='links')tasks.push(loadLinks());

  if(state.view==='phone'&&!state.s3&&!document.hidden&&!$('phone-pane').hasAttribute('aria-busy'))tasks.push(loadS3());
  if(state.view==='windows')renderWindowsStatus();
  const results=await Promise.allSettled(tasks);if(!ticketCurrent(ticket))return;renderDrives();const failed=results.find(x=>x.status==='rejected');if(failed)throw failed.reason;
}
async function refreshCapacity(context=volumeContext()) {
  const ticket=navigationTicket(),j=await api('/api/capacity',context),volume=volumeInfo(context.volume);
  if(!volume||context.volume!=='builtin'&&volume.generation!==context.generation)return;
  if(!state.active)return;const c=j.capacity;volume.capacity=c;if(!ticketCurrent(ticket)||!sameVolume(context))return;state.capacity=c;
  $('capacity-volume-name').textContent=volumeName();$('space').textContent=bytes(c.available_for_new_upload_bytes)+' доступно';
  $('reserve').textContent=(context.volume==='builtin'?'Резерв '+bytes(c.reserve_bytes)+' · ':'')+'корзина '+bytes(c.trash_bytes);
  $('storage-meter').value=c.filesystem_bytes?Math.min(100,(1-c.free_bytes/c.filesystem_bytes)*100):0;
  if(j.clock_ok!==undefined){$('clock').hidden=!!j.clock_ok;$('clock').textContent='Время NanoKVM требует синхронизации. Общие ссылки временно недоступны.';}

}
async function loadEntries(append=false,quiet=false) {
  const epoch=++state.epoch,ticket=navigationTicket(),view=state.view,path=state.path,context=volumeContext();
  if(!['files','trash'].includes(view))return;
  const q=new URLSearchParams({path:view==='trash'?'':path,trash:view==='trash'?'1':'0',offset:String(append?state.entries.length:0),search:state.search,sort:state.sort,order:state.order});
  if(!quiet&&!append)$('status-message').textContent='Обновление…';
  let data;try{data=await api('/api/explorer?'+q,context);}catch(e){if(!ticketCurrent(ticket))return;if(epoch===state.epoch){$('status-message').textContent='Не удалось обновить';if(!state.entries.length){$('empty-state').hidden=false;$('empty-state').classList.add('error-state');$('empty-title').textContent='Не удалось открыть папку';$('empty-description').textContent=e.message;$('empty-upload').hidden=true;}}throw e;}
  if(!ticketCurrent(ticket)||epoch!==state.epoch||state.view!==view||state.path!==path||!sameVolume(context))return;
  const incoming=(data.entries||[]).map(x=>({...x,...context,type:x.type==='directory'?'directory':'file',path:x.path??joinPath(path,x.name),name:x.name??basename(x.path)}));
  state.entries=append?[...state.entries,...incoming.filter(x=>!state.entries.some(y=>key(y)===key(x)))]:incoming;state.total=Number(data.total??state.entries.length);
  const known=new Set(state.entries.map(key));state.selected=new Set([...state.selected].filter(k=>known.has(k)));
  renderFiles();$('status-message').textContent='';if(view==='trash')$('trash-count').textContent=state.total?String(state.total):'';
}
async function navigate(view,path='',{history=true,volume=state.volume,generation=volume===state.volume?state.generation:null}={}) {
  if(!viewLabels[view])view='drives';if(view==='windows'&&!state.owner)view='drives';if(['transfers','links','connections','phone','windows'].includes(view)&&!section(['phone','windows'].includes(view)?'connections':view))view='drives';
  if(['files','trash','transfers'].includes(view)){requireVolume({volume,generation});if(view==='trash'&&!volumeInfo(volume)?.browse_trash&&!can('trash',volume))throw Error('Корзина недоступна на этом накопителе.');}
  if(state.view==='phone'&&view!=='phone'){hideSecret();state.s3=null;}
  clearTimeout(searchTimer);navigationEpoch++;state.view=view;state.volume=volume;state.generation=generation;state.path=view==='files'?cleanPath(path):'';state.search='';$('search').value='';state.selected.clear();state.focused=null;state.anchor=null;state.entries=[];state.total=0;state.uploads=[];state.transferOffset=0;state.epoch++;
  if(history){const last=state.history[state.historyIndex];if(!last||last.view!==view||last.path!==state.path||!sameVolume(last)){state.history=state.history.slice(0,state.historyIndex+1);state.history.push({view,path:state.path,volume,generation});state.historyIndex=state.history.length-1;}}
  closeMenu();closeSidebar();renderNavigation();renderFiles();
  await refresh({volumes:!state.owner||!['connections','links','phone'].includes(view)});
}
function renderNavigation() {
  $('workspace').dataset.view=state.view;$('workspace').dataset.volume=state.volume;
  renderTabs();document.title=state.view==='drives'?'Portable KVM':tabLabel(state)+' — Portable KVM';
  document.querySelectorAll('.nav-item[data-view]').forEach(b=>{b.classList.toggle('active',b.dataset.view===state.view||(b.dataset.view==='connections'&&['phone','windows'].includes(state.view)));if(b.dataset.view==='trash')b.disabled=!(volumeInfo()?.browse_trash||can('trash')||can('restore'));if(b.dataset.view==='transfers')b.disabled=!volumeInfo()?.available||(volumeInfo()?.kind==='host'&&!can('upload'));});renderVolumeNavigation();
  $('files-pane').hidden=!['files','trash'].includes(state.view);
  for(const name of ['drives','transfers','links','connections','phone','windows' ])$(name+'-pane').hidden=state.view!==name;
  const crumbs=[{label:hostName(),view:'drives',path:''}];
  if(['files','trash','transfers'].includes(state.view))crumbs.push({label:volumeName(),view:'files',path:''});
  if(state.view==='files')state.path.split('/').filter(Boolean).forEach((part,i,a)=>crumbs.push({label:part,view:'files',path:a.slice(0,i+1).join('/')}));
  else if(state.view!=='drives'){if(['phone','windows'].includes(state.view))crumbs.push({label:viewLabels.connections,view:'connections',path:''});crumbs.push({label:viewLabels[state.view],view:null,path:''});}
  $('breadcrumbs').replaceChildren();crumbs.forEach((crumb,i)=>{if(i)$('breadcrumbs').append(icon('chevron','breadcrumb-separator'));const b=el('button',crumb.label,'breadcrumb');b.type='button';b.title=crumb.label;if(crumb.view)b.addEventListener('click',()=>invoke(()=>navigate(crumb.view,crumb.path)));else b.disabled=true;$('breadcrumbs').append(b);});
  $('breadcrumbs').hidden=false;$('address-input').hidden=true;$('address-edit').disabled=state.view!=='files';requestAnimationFrame(()=>{$('breadcrumbs').scrollLeft=$('breadcrumbs').scrollWidth;});
  $('back-button').disabled=state.historyIndex===0;$('forward-button').disabled=state.historyIndex>=state.history.length-1;$('up-button').disabled=!['files','trash','transfers'].includes(state.view);
  $('search').disabled=!['files','trash'].includes(state.view);$('search').placeholder=state.view==='trash'?'Поиск в корзине':state.view==='drives'?'Выберите накопитель':'Поиск в этой папке';
  $('sort-button').disabled=!['files','trash'].includes(state.view);$('view-button').disabled=!['files','trash'].includes(state.view);$('more-button').disabled=!['files','trash'].includes(state.view);
  $('details-view-button').disabled=!['files','trash'].includes(state.view);$('icons-view-button').disabled=!['files','trash'].includes(state.view);
  $('details-button').disabled=!['files','trash'].includes(state.view);if(!['files','trash'].includes(state.view))setDetails(false);
  $('restore-button').hidden=state.view!=='trash'||!can('restore');$('share-button').hidden=!can('share');
  $('select-all').checked=false;$('select-all').indeterminate=false;$('transfers-volume-label').textContent=volumeName()+' · незавершённые передачи';$('transfers-upload').disabled=!can('upload');
  updateCommands();
}
async function upOneLevel() {if(state.view==='files'&&state.path)await navigate('files',parentPath(state.path));else if(['files','trash','transfers'].includes(state.view))await navigate('drives');}
async function travel(delta) {const i=state.historyIndex+delta;if(i<0||i>=state.history.length)return;const target=state.history[i];if(['files','trash','transfers'].includes(target.view))requireVolume(target);state.historyIndex=i;await navigate(target.view,target.path,{history:false,volume:target.volume,generation:target.generation});}
function renderFiles() {
  thumbnailObserver?.disconnect();
  const host=$('files');host.className='files '+(state.mode==='icons'?'icons-view':'details-view')+(state.selected.size?' has-selection':'');if(internalDrag?.element?.parentNode===host){for(const node of [...host.children])if(node!==internalDrag.element)node.remove();internalDrag.element.classList.add('drag-source-retained');internalDrag.element.setAttribute('aria-hidden','true');}else host.replaceChildren();
  $('list-header').hidden=state.mode==='icons';$('details-view-button').setAttribute('aria-pressed',String(state.mode==='details'));$('icons-view-button').setAttribute('aria-pressed',String(state.mode==='icons'));
  document.querySelectorAll('[data-sort]').forEach(b=>{b.classList.toggle('sorted',b.dataset.sort===state.sort);b.setAttribute('aria-sort',b.dataset.sort===state.sort?(state.order==='asc'?'ascending':'descending'):'none');b.querySelector('.sort-arrow').textContent=b.dataset.sort===state.sort?(state.order==='asc'?'⌃':'⌄'):'';});
  for(const item of state.entries) {
    const k=key(item), kind=fileKind(item), row=el('div',undefined,'file-row'+(state.view==='trash'?' trash-row':''));
    row.dataset.key=k;row.setAttribute('role','row');row.tabIndex=-1;row.draggable=state.view==='files'&&(can('copy')||can('download'));row.title=item.path;
    const label=el('label',undefined,'select-cell'), cb=el('input');cb.type='checkbox';cb.checked=state.selected.has(k);cb.setAttribute('aria-label','Выбрать «'+item.name+'»');cb.addEventListener('click',e=>e.stopPropagation());cb.addEventListener('change',()=>{if(cb.checked)state.selected.add(k);else state.selected.delete(k);state.focused=k;state.anchor=k;syncSelection();});label.addEventListener('click',e=>e.stopPropagation());label.append(cb);
    const name=el('div',undefined,'file-name');name.append(fileVisual(item,kind));const nameBody=el('div',undefined,state.view==='trash'?'trash-name':'');nameBody.append(el('span',item.name,'file-label'));if(state.view==='trash')nameBody.append(el('span','/'+item.path,'row-path'));name.append(nameBody);
    row.append(label,name,el('div',dateText(item.mtime),'file-modified'),el('div',kind.label,'file-type'),el('div',item.type==='directory'?'—':bytes(item.size),'file-size'));
    const more=iconButton('more','Действия с «'+item.name+'»',()=>{if(!state.selected.has(k)){state.selected=new Set([k]);syncSelection();}showFileMenu(more.getBoundingClientRect(),more);});more.className='row-mobile-menu';more.setAttribute('aria-haspopup','menu');more.setAttribute('aria-controls','menu');more.setAttribute('aria-expanded','false');more.addEventListener('click',e=>e.stopPropagation());row.append(more);
    row.addEventListener('click',e=>{const touch=matchMedia('(pointer:coarse)').matches&&!e.ctrlKey&&!e.metaKey&&!e.shiftKey;if(item.type==='directory'&&state.view==='files'&&touch){invoke(()=>openEntry(item));return;}selectEntry(item,e);host.focus({preventScroll:true});if(item.type==='file'&&state.view==='files'&&touch)setDetails(true);});
    row.addEventListener('dblclick',e=>{if(e.target.closest('input,button'))return;invoke(()=>openEntry(item));});
    row.addEventListener('contextmenu',e=>{e.preventDefault();e.stopPropagation();if(!state.selected.has(k)){state.selected=new Set([k]);state.focused=k;syncSelection();}showFileMenu({left:e.clientX,bottom:e.clientY});});
    row.addEventListener('dragstart',e=>beginEntryDrag(e,item,row));
    if(item.type==='directory'&&state.view==='files'&&(can('copy')||can('upload'))){
      row.addEventListener('dragover',e=>{const internal=hasInternalEntries(e.dataTransfer);if(internal||hasFiles(e.dataTransfer)){e.preventDefault();e.stopPropagation();const allowed=internal?can('copy')&&(!internalDrag||sameVolume(internalDrag.context,volumeContext(item))):can('upload');row.classList.toggle('drag-target',allowed);e.dataTransfer.dropEffect=allowed?'copy':'none';}});
      row.addEventListener('dragleave',()=>row.classList.remove('drag-target'));
      row.addEventListener('drop',e=>{row.classList.remove('drag-target');if(!hasInternalEntries(e.dataTransfer)&&!hasFiles(e.dataTransfer))return;receiveDrop(e,{tabId:state.activeTab,view:state.view,path:item.path,...volumeContext(item)});});
    }
    host.append(row);
  }
  $('more-files').hidden=state.entries.length>=state.total;
  $('empty-state').hidden=state.entries.length>0||!['files','trash'].includes(state.view);$('empty-state').classList.remove('error-state');
  if(state.search){$('empty-title').textContent='Ничего не найдено';$('empty-description').textContent='Попробуйте другое имя или очистите поиск.';$('empty-upload').hidden=true;}
  else if(state.view==='trash'){$('empty-title').textContent='Корзина пуста';$('empty-description').textContent='Удалённые файлы будут появляться здесь.';$('empty-upload').hidden=true;}
  else {$('empty-title').textContent='В этой папке пока пусто';$('empty-description').textContent='Загрузите файлы или создайте папку.';$('empty-upload').hidden=!can('upload');}
  syncSelection();
}
function selectEntry(item,e={}) {
  const k=key(item);if(e.shiftKey&&state.anchor){const a=state.entries.findIndex(x=>key(x)===state.anchor),b=state.entries.findIndex(x=>key(x)===k);if(a>=0&&b>=0){if(!e.ctrlKey&&!e.metaKey)state.selected.clear();for(const x of state.entries.slice(Math.min(a,b),Math.max(a,b)+1))state.selected.add(key(x));}}
  else if(e.ctrlKey||e.metaKey){if(state.selected.has(k))state.selected.delete(k);else state.selected.add(k);state.anchor=k;}
  else {state.selected=new Set([k]);state.anchor=k;}
  state.focused=k;syncSelection();
}
function syncSelection() {
  $('files').classList.toggle('has-selection',state.selected.size>0);
  $('files').querySelectorAll('.file-row:not(.drag-source-retained)').forEach(row=>{const selected=state.selected.has(row.dataset.key);row.classList.toggle('selected',selected);row.classList.toggle('focused',row.dataset.key===state.focused);row.setAttribute('aria-selected',String(selected));row.querySelector('input').checked=selected;row.classList.toggle('cut',state.clipboard?.action==='move'&&state.clipboard.entries.some(x=>key(x)===row.dataset.key));});
  $('select-all').checked=state.entries.length>0&&state.selected.size===state.entries.length;$('select-all').indeterminate=state.selected.size>0&&state.selected.size<state.entries.length;
  const selected=selectedEntries(),size=selected.filter(x=>x.type!=='directory').reduce((a,x)=>a+Number(x.size||0),0);
  $('status-count').textContent=state.view==='drives'?countLabel(state.volumes.length):['files','trash'].includes(state.view)?countLabel(state.total):viewLabels[state.view];
  $('status-selection').textContent=selected.length?'Выбрано: '+selected.length+(size?' · '+bytes(size):''):'';
  $('selection-mobile').hidden=selected.length===0||!['files','trash'].includes(state.view);$('mobile-selected').textContent='Выбрано: '+selected.length;
  updateCommands();renderDetails();
}
function pasteAvailable() {return !!state.clipboard&&state.view==='files'&&sameVolume(state.clipboard)&&can(state.clipboard.action);}
function mutationCapability(action) {return action==='delete'?'trash':action;}
function updateCommands() {
  const items=selectedEntries(),has=items.length>0,one=items.length===1,files=state.view==='files',trash=state.view==='trash',disabled=state.busy;
  for(const command of ['cut','copy','rename','share','delete','restore','paste']){
    const b=$(command+'-button');if(!b)continue;
    const enabled=command==='paste'?pasteAvailable():command==='restore'?trash&&has&&can('restore'):command==='delete'?(files||trash)&&has&&can(trash?'purge':'trash'):command==='rename'?files&&one&&can('rename'):command==='share'?files&&one&&items[0].type==='file'&&can('share'):files&&has&&can(command==='cut'?'move':'copy');
    b.disabled=disabled||!enabled;
  }
  $('new-button').disabled=disabled||!files||!(can('mkdir')||can('upload'));$('upload-button').disabled=disabled||!files||!can('upload');$('transfers-upload').disabled=disabled||!can('upload');
  $('delete-button').title=trash?'Удалить навсегда':'В корзину (Delete)';$('share-button').hidden=!can('share');
  document.querySelectorAll('.nav-item[data-view]').forEach(b=>{if(b.dataset.view==='trash')b.disabled=!(volumeInfo()?.browse_trash||can('trash')||can('restore'));if(b.dataset.view==='transfers')b.disabled=!volumeInfo()?.available||(volumeInfo()?.kind==='host'&&!can('upload'));});
  $('clipboard-banner').hidden=!state.clipboard||!files;
  if(state.clipboard)$('clipboard-label').textContent=!sameVolume(state.clipboard)?'Выбрано в «'+volumeName(state.clipboard.volume)+'». Перенос между накопителями недоступен.':(state.clipboard.action==='move'?'Перемещение':'Копирование')+': '+countLabel(state.clipboard.entries.length)+'. Откройте нужную папку и нажмите «Вставить».';
}
function setViewMode(mode) {state.mode=mode==='icons'?'icons':'details';persistView();renderFiles();}
async function setSort(sort,order) {state.order=order||((state.sort===sort&&state.order==='asc')?'desc':'asc');state.sort=sort;persistView();await loadEntries();}
function closeSidebar() {document.body.classList.remove('sidebar-open');$('sidebar-shade').hidden=true;$('sidebar-toggle').setAttribute('aria-expanded','false');}
function renderFavorites() {
  $('favorites').replaceChildren();$('favorites-group').hidden=!state.favorites.length;
  for(const favorite of state.favorites){const wrapper=el('div',undefined,'favorite-item');const b=actionButton(basename(favorite.path),async()=>{const ticket=navigationTicket();await refreshVolumes();if(!ticketCurrent(ticket))return;const volume=volumeInfo(favorite.volume);await navigate('files',favorite.path,{volume:favorite.volume,generation:volume?.generation||null});},{iconName:'folder',cls:'nav-item'});b.title=volumeName(favorite.volume)+' /'+favorite.path;const remove=iconButton('close','Убрать из быстрого доступа',()=>{state.favorites=state.favorites.filter(x=>x!==favorite);savePreference('favorites',state.favorites);renderFavorites();});remove.classList.add('favorite-remove');wrapper.append(b,remove);$('favorites').append(wrapper);}
}
function pinFolder(entry) {const path=entry?.path??state.path,volume=entry?.volume||state.volume;if(!path)return;if(!state.favorites.some(x=>x.path===path&&x.volume===volume)){state.favorites.push({path,volume});savePreference('favorites',state.favorites);renderFavorites();message('Папка добавлена в быстрый доступ');}}
function sourceAddress(value) {
  let url;try{url=new URL(value);}catch{throw Error('Введите полный адрес, начинающийся с https://.');}
  if(url.protocol!=='https:'||!url.hostname)throw Error('Для источника нужен адрес https://.');
  if(url.username||url.password||url.search||url.hash)throw Error('Укажите адрес сервера без пароля, параметров и части после #.');
  return url.href;
}
function renderSources() {
  const host=$('saved-sources');host.replaceChildren();$('sources-empty').hidden=state.sources.length>0;
  for(const source of state.sources){
    const tab=el('div',undefined,'saved-source-row'),link=el('a',source.name,'saved-source-link');link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';link.title=source.name+' · '+new URL(source.url).hostname+' · открыть отдельно';
    const remove=iconButton('close','Убрать источник «'+source.name+'»',()=>{state.sources=state.sources.filter(x=>x.url!==source.url);savePreference('sources',state.sources);renderSources();});remove.classList.add('source-remove');const main=el('div',undefined,'saved-source-main');main.append(link,el('div',new URL(source.url).hostname,'saved-source-host'));tab.append(icon('drive'),main,remove);host.append(tab);
  }
}
async function addSource() {
  const fields=el('div',undefined,'source-fields'),nameLabel=el('label','Название'),name=el('input'),addressLabel=el('label','Адрес'),address=el('input');
  name.id='source-name';name.type='text';name.maxLength=40;name.autocomplete='off';name.placeholder='Например, домашний KVM';nameLabel.htmlFor=name.id;
  address.id='source-address';address.type='url';address.autocomplete='url';address.placeholder='https://storage.example.com';address.spellcheck=false;addressLabel.htmlFor=address.id;fields.append(nameLabel,name,addressLabel,address);
  let source;const valid=()=>{
    try{const label=name.value.trim();if(!label){name.focus();return 'Укажите название источника.';}const url=sourceAddress(address.value.trim());if(url.replace(/\/$/,'')===BASE.href.replace(/\/$/,''))return 'Этот источник уже открыт.';if(state.sources.some(x=>x.url===url))return 'Этот адрес уже добавлен.';if(state.sources.some(x=>x.name.toLocaleLowerCase()===label.toLocaleLowerCase()))return 'Источник с таким названием уже есть.';if(state.sources.length>=8)return 'Можно сохранить до восьми источников.';source={name:label,url};return null;}catch(e){address.focus();return e.message;}
  };
  const accepted=await ask({title:'Добавить источник',iconName:'plus',text:'Сохраните адрес другого KVM или веб-хранилища. Он откроется в отдельной вкладке браузера и использует свой вход.',extra:fields,confirm:'Добавить',validate:valid});
  if(accepted&&source){state.sources.push(source);savePreference('sources',state.sources);renderSources();message('Источник добавлен в «Подключения».');}
}
function editAddress() {if(state.view!=='files')return;$('breadcrumbs').hidden=true;$('address-input').hidden=false;$('address-input').value='/'+state.path;$('address-input').focus();$('address-input').select();}
function closeMenu() {$('menu').hidden=true;if(menuTrigger){menuTrigger.setAttribute('aria-expanded','false');menuTrigger.classList.remove('menu-open');}menuAnchor=null;menuTrigger=null;}
function showMenu(items,position,trigger=null) {
  if(trigger&&menuTrigger===trigger&&!$('menu').hidden){closeMenu();return;}
  closeMenu();const menu=$('menu');menu.replaceChildren();menuAnchor=trigger||document.activeElement;menuTrigger=trigger;
  if(trigger){trigger.setAttribute('aria-expanded','true');trigger.classList.add('menu-open');}
  for(const item of items){if(item==='-'){menu.append(el('div',undefined,'menu-divider'));continue;}if(item.caption){menu.append(el('div',item.caption,'menu-caption'));continue;}const b=el('button',undefined,'menu-item'+(item.danger?' danger':'')+(item.active?' active':''));b.type='button';b.disabled=!!item.disabled;b.setAttribute('role','menuitem');b.append(icon(item.icon||'file'),el('span',item.label,'menu-label'));if(item.shortcut)b.append(el('kbd',item.shortcut));b.addEventListener('click',()=>{closeMenu();invoke(item.action);});menu.append(b);}
  menu.hidden=false;const box=menu.getBoundingClientRect();menu.style.left=Math.max(8,Math.min(position.left,innerWidth-box.width-8))+'px';menu.style.top=Math.max(8,Math.min(position.bottom??position.top,innerHeight-box.height-8))+'px';
}
function fileMenuItems() {
  const items=selectedEntries(),one=items.length===1,any=items.length>0,trash=state.view==='trash';if(trash)return [
    {label:'Восстановить',icon:'restore',disabled:!any||!can('restore'),action:()=>restoreEntries()},
    {label:'Удалить навсегда',icon:'trash',danger:true,disabled:!any||!can('purge'),action:()=>deleteEntries(true)},'-',
    {label:'Свойства',icon:'info',disabled:!any,action:()=>showProperties()}
  ];
  return [
    {label:one&&items[0].type==='directory'?'Открыть папку':'Предпросмотр',icon:one&&items[0].type==='directory'?'folder':'eye',disabled:!one,action:()=>openEntry(items[0])},
    ...(one&&items[0].type==='file'?[{label:'Скачать',icon:'download',disabled:!can('download'),action:()=>downloadEntry(items[0])}]:[]),
    ...(can('share')?[{label:'Поделиться',icon:'share',disabled:!one||items[0]?.type!=='file',action:()=>shareFile(items[0])}]:[]),
    {label:'Переименовать',icon:'rename',shortcut:'F2',disabled:!one||!can('rename'),action:()=>renameEntry()},'-',
    {label:'Вырезать',icon:'cut',shortcut:'Ctrl+X',disabled:!any||!can('move'),action:()=>clipboard('move')},
    {label:'Копировать',icon:'copy',shortcut:'Ctrl+C',disabled:!any||!can('copy'),action:()=>clipboard('copy')},
    {label:'Вставить',icon:'paste',shortcut:'Ctrl+V',disabled:!pasteAvailable(),action:()=>paste()},
    ...(one&&items[0].type==='directory'?[{label:'Открыть в новой вкладке',icon:'plus',action:()=>newExplorerTab({view:'files',path:items[0].path,...volumeContext(items[0])})},{label:'Закрепить в быстром доступе',icon:'pin',action:()=>pinFolder(items[0])}]:[]),'-',
    {label:'В корзину',icon:'trash',shortcut:'Delete',danger:true,disabled:!any||!can('trash'),action:()=>deleteEntries(false)},
    {label:'Свойства',icon:'info',shortcut:'Alt+Enter',disabled:!any,action:()=>showProperties()}
  ];
}
function showFileMenu(position,trigger=null) {showMenu(fileMenuItems(),position,trigger);}
function backgroundMenu(position,trigger=null) {showMenu([
  {label:'Новая папка',icon:'folder',disabled:state.view!=='files'||!can('mkdir'),action:createFolder},
  {label:'Загрузить файлы',icon:'upload',disabled:state.view!=='files'||!can('upload'),action:()=>pickFiles(false)},
  {label:'Вставить',icon:'paste',disabled:!pasteAvailable(),action:paste},'-',
  {label:'Выделить всё',icon:'check',shortcut:'Ctrl+A',disabled:!state.entries.length,action:selectAll},
  {label:'Обновить',icon:'refresh',action:()=>refresh()},
  {label:state.mode==='details'?'Крупные значки':'Таблица',icon:state.mode==='details'?'grid':'list',action:()=>setViewMode(state.mode==='details'?'icons':'details')},
  ...(state.path&&state.view==='files'?[{label:'Закрепить эту папку',icon:'pin',action:()=>pinFolder()}]:[])
],position,trigger);}
function ask({title,text,iconName='info',label,value='',confirm='Сохранить',danger=false,inputType='text',extra,validate}) {
  closeMenu();const d=$('modal');if(d.open)finishDialog(null);$('modal-title').textContent=title;$('modal-icon').replaceChildren(icon(iconName));$('modal-content').replaceChildren();$('modal-actions').replaceChildren();$('modal-error').hidden=true;
  if(text)$('modal-content').append(el('p',text));let input;
  if(label){const l=el('label',label);input=el('input');input.type=inputType;input.value=value;input.id='modal-input';input.autocomplete='off';l.htmlFor=input.id;$('modal-content').append(l,input);}
  if(extra)$('modal-content').append(extra);
  const cancel=actionButton('Отмена',()=>finishDialog(null));cancel.type='button';const submit=el('button',confirm,danger?'secondary danger':'primary');submit.type='submit';$('modal-actions').append(cancel,submit);
  return new Promise(resolve=>{modalResolve=resolve;$('modal-form').onsubmit=e=>{e.preventDefault();if(input&&!input.value.trim()){$('modal-error').textContent='Введите значение.';$('modal-error').hidden=false;input.focus();return;}const error=validate?.();if(error){$('modal-error').textContent=error;$('modal-error').hidden=false;return;}finishDialog(input?input.value.trim():true);};d.showModal();requestAnimationFrame(()=>{if(input){input.focus();if(inputType==='text'){const dot=input.value.lastIndexOf('.');input.setSelectionRange(0,dot>0?dot:input.value.length);}}else if(extra?.querySelector('input'))extra.querySelector('input').focus();else submit.focus();});});
}
function finishDialog(value) {const resolve=modalResolve;modalResolve=null;$('modal').close();$('modal-form').onsubmit=null;if(resolve)resolve(value);}
function renderPendingAction() {$('operation-banner').hidden=!state.pendingAction?.error;$('retry-operation').disabled=state.busy;$('discard-operation').disabled=state.busy;}
async function performEntryAction(body,context=volumeContext()) {
  requireVolume(context,mutationCapability(body.action));const origin=navigationTicket(),pending={body,context,error:null};state.pendingAction=pending;setBusy(true);
  try{const j=await api('/api/entries/action',{method:'POST',body,...context});if(j.result?.completed===false||j.result?.partial)throw Error(j.result?.message||'Операция выполнена частично. Проверьте обновлённый список.');if(state.pendingAction===pending)state.pendingAction=null;if(ticketCurrent(origin))state.selected.clear();if(body.action==='move'&&state.clipboard&&sameVolume(state.clipboard,context))state.clipboard=null;if(['delete','purge'].includes(body.action))clearPreviews();return j;}
  catch(e){if(state.pendingAction===pending){if(['volume_changed','volume_unavailable'].includes(e.code))state.pendingAction=null;else pending.error=e.message;}throw e;}
  finally{setBusy(false);await refresh().catch(e=>message(e.message,true));}
}
async function mutateEntries(action,entries=selectedEntries(),extra={}) {
  if(!Array.isArray(entries)||!entries.length||state.busy)return;
  const context=volumeContext(entries[0]);requireVolume(context,mutationCapability(action));
  if(entries.some(x=>!x.volume||!sameVolume(x,context))||(['copy','move'].includes(action)&&!sameVolume(context)))throw Error('Перенос между накопителями недоступен. Выберите папку на исходном накопителе.');
  if(state.pendingAction)throw Error('Сначала повторите незавершённую операцию через кнопку над списком или выберите «Не повторять». Перед новой операцией проверьте список файлов.');
  return performEntryAction({action,entries:entries.map(descriptor),request_id:uuid(),...extra},context);
}
async function createFolder() {
  if(state.view!=='files'||state.busy)return;const context=volumeContext(),path=state.path;requireVolume(context,'mkdir');
  const name=await ask({title:'Новая папка',iconName:'folder',label:'Имя папки',value:'Новая папка',confirm:'Создать'});if(name===null)return;if(/[\\/]/.test(name))throw Error('Укажите имя папки без разделителей пути.');
  setBusy(true);try{await api('/api/folders',{method:'POST',body:{path:joinPath(path,name),request_id:uuid()},...context});}finally{setBusy(false);await refresh();}
}
async function renameEntry() {const items=selectedEntries();if(items.length!==1||state.view!=='files')return;const item=items[0],name=await ask({title:'Переименовать',iconName:'rename',label:'Новое имя',value:item.name,confirm:'Сохранить'});if(name===null||name===item.name)return;if(/[\\/]/.test(name))throw Error('Новое имя не должно содержать разделители пути.');await mutateEntries('rename',[item],{name});}
async function deleteEntries(permanent=state.view==='trash') {const items=selectedEntries();if(!items.length)return;const subject=items.length===1?'«'+items[0].name+'»':countLabel(items.length),hasFolders=items.some(x=>x.type==='directory');const confirmed=await ask({title:permanent?'Удалить навсегда?':'Переместить в корзину?',iconName:'trash',text:permanent?'Будет окончательно удалено: '+subject+'. Восстановить файлы из хранилища будет невозможно.':subject+' будет перемещено в корзину. Файлы можно восстановить позже.'+(hasFolders?' Пустые папки в корзине не сохраняются.':''),confirm:permanent?'Удалить':'В корзину',danger:permanent});if(confirmed)await mutateEntries(permanent?'purge':'delete',items);}
async function restoreEntries() {const items=selectedEntries();if(!items.length)return;await mutateEntries('restore',items);}
function clipboard(action) {const items=selectedEntries();if(!items.length||state.view!=='files')return;const context=volumeContext();if(!can(action))return;state.clipboard={action,...context,entries:items.map(x=>({...descriptor(x),name:x.name,...volumeContext(x)}))};syncSelection();}
async function paste() {if(!state.clipboard||state.view!=='files'||state.busy)return;if(!sameVolume(state.clipboard))throw Error('Перенос между накопителями недоступен. Вернитесь на исходный накопитель.');const {action,entries}=state.clipboard;requireVolume(state.clipboard,action);if(action==='move'&&entries.every(x=>parentPath(x.path)===state.path)){message('Файлы уже находятся в этой папке.');return;}await mutateEntries(action,entries,{destination:state.path});if(action==='copy')message('Копирование завершено');else message('Файлы перемещены');}
function fileDownloadURL(entry) {const context=volumeContext(entry);requireVolume(context,'download');const url=new URL(storagePath('/api/files/'+encodeURIComponent(entry.id)+'/download',context.volume).slice(1),BASE);if(context.volume!=='builtin')url.searchParams.set('volume_generation',context.generation);return url;}
async function downloadEntry(entry) {
  if(!entry||entry.type!=='file')return;
  const context=volumeContext(entry);let lastProgress=0;
  await window.guardStorageDownload(fileDownloadURL(entry),{name:entry.name,size:entry.size,headers:volumeHeaders(context),onProgress:(received,total)=>{if(Date.now()-lastProgress>1500){lastProgress=Date.now();message('Скачиваем «'+entry.name+'»: '+bytes(received)+' из '+bytes(total)+'. Оставьте вкладку открытой.');}}});
  message('«'+entry.name+'» передан браузеру для сохранения.');
}
async function openEntry(entry) {if(!entry)return;if(entry.type==='directory'&&state.view!=='trash')await navigate('files',entry.path,volumeContext(entry));else if(state.view!=='trash'){state.selected=new Set([key(entry)]);state.focused=key(entry);syncSelection();setDetails(true);}}
function selectAll() {state.selected=new Set(state.entries.map(key));syncSelection();}
function propertiesNodes(entries) {const wrap=el('div'),dl=el('dl',undefined,'properties-list'),one=entries.length===1;if(!entries.length)return wrap;if(one){const x=entries[0],kind=fileKind(x);[['Имя',x.name],['Тип',kind.label],['Накопитель',volumeName(x.volume)],['Расположение','/'+x.path],['Размер',x.type==='directory'?'Папка':bytes(x.size)+' ('+Number(x.size).toLocaleString('ru-RU')+' байт)'],['Изменён',dateText(x.mtime)]].forEach(([a,b])=>dl.append(el('dt',a),el('dd',b)));if(x.sha){dl.append(el('dt','SHA-256'),el('dd',x.sha,'hash-value'));}}else{dl.append(el('dt','Выбрано'),el('dd',countLabel(entries.length)),el('dt','Размер файлов'),el('dd',bytes(entries.filter(x=>x.type==='file').reduce((n,x)=>n+Number(x.size||0),0))),el('dt','Папок'),el('dd',String(entries.filter(x=>x.type==='directory').length)));}wrap.append(dl);return wrap;}
async function showProperties() {const items=selectedEntries();if(!items.length)return;await ask({title:'Свойства',iconName:'info',extra:propertiesNodes(items),confirm:'Готово'});}
function restorePreviewFocus(target) {const visible=target?.isConnected&&!target.closest('[hidden],dialog:not([open])');const next=visible?target:$('files');if(state.active)next.focus({preventScroll:true});}
function setDetails(open,{restoreFocus=false}={}) {
  const wasOpen=!$('details-pane').hidden;if(open&&!wasOpen)detailsReturnFocus=document.activeElement;
  $('details-pane').hidden=!open;$('main-pane').classList.toggle('with-details',open);$('details-button').setAttribute('aria-pressed',String(open));
  if(open)renderDetails();else{detailsController?.abort();detailsController=null;delete $('details-content').dataset.signature;if(restoreFocus)restorePreviewFocus(detailsReturnFocus);detailsReturnFocus=null;}
}
function closeFilePreview(restoreFocus=true) {
  const viewer=$('file-preview');if(!viewer)return;const wasOpen=viewer.open;if(wasOpen)viewer.close();$('file-preview-content').replaceChildren();$('file-preview-status').textContent='';viewerEntry=null;
  if(wasOpen&&restoreFocus)restorePreviewFocus(viewerReturnFocus);viewerReturnFocus=null;
}
function openFilePreview(entry,data,trigger) {
  closeMenu();const viewer=$('file-preview');if(viewer.open)closeFilePreview(false);viewerReturnFocus=trigger||document.activeElement;viewerEntry=entry;
  $('file-preview-title').textContent=entry.name;$('file-preview-content').replaceChildren();
  if(data.kind==='image'){const img=el('img',undefined,'full-image-preview');img.src=data.dataUrl;img.alt=entry.name;img.draggable=false;$('file-preview-content').append(img);$('file-preview-status').textContent=(previewCandidate(entry).note||'Предпросмотр')+(data.width&&data.height?' · '+data.width+' × '+data.height:'')+' · исходный файл доступен через «Скачать»';}
  else{const pre=el('pre',data.text,'full-text-preview');$('file-preview-content').append(pre);$('file-preview-status').textContent=data.truncated?'Показаны первые 64 КиБ. Полный текст доступен через «Скачать».':'Текст файла';}
  viewer.showModal();$('file-preview-close').focus({preventScroll:true});
}
function renderDetails() {
  if($('details-pane').hidden)return;
  const host=$('details-content'),items=selectedEntries(),signature=JSON.stringify([state.view,state.volume,state.generation,items.map(x=>[x.id,x.path,x.name,x.type,x.size,x.mtime,x.sha])]);
  if(host.dataset.signature===signature)return;host.dataset.signature=signature;detailsController?.abort();detailsController=null;host.replaceChildren();
  if(!items.length){const p=el('div',undefined,'details-preview');p.append(icon('drive'));host.append(p,el('p','Выберите файл или папку, чтобы посмотреть сведения и доступные действия.','details-hint'));return;}
  const preview=el('div',undefined,'details-preview'),one=items.length===1,entry=items[0],kind=one?fileKind(entry):null,candidate=one?previewCandidate(entry):{kind:null};
  if(one)preview.append(icon(kind.icon,kind.cls));else preview.append(el('span',String(items.length),'details-multi'));
  host.append(preview);const note=el('p','', 'preview-note');host.append(note,el('h3',one?entry.name:countLabel(items.length),'details-name'),el('p',one?kind.label:'Выбрано в этой папке','details-subtitle'),propertiesNodes(items));
  const actions=el('div',undefined,'details-actions');
  if(one&&state.view==='files'){
    actions.append(actionButton(entry.type==='directory'?'Открыть':'Скачать',()=>entry.type==='directory'?openEntry(entry):downloadEntry(entry),{iconName:entry.type==='directory'?'folder':'download'}));
    if(entry.type==='file'&&can('share',entry.volume))actions.append(actionButton('Поделиться',()=>shareFile(entry),{iconName:'share'}));
  }
  if(state.view==='trash')actions.append(actionButton('Восстановить',restoreEntries,{iconName:'restore',disabled:!can('restore')}));host.append(actions);
  if(!candidate.kind){if(candidate.reason)note.textContent=candidate.reason;else note.hidden=true;return;}
  const controller=new AbortController();detailsController=controller;note.textContent='';note.append(el('span',undefined,'load-orbit'));preview.classList.add('preview-loading');
  requestPreview(entry,candidate.kind,{signal:controller.signal,priority:true}).then(data=>{
    if(controller.signal.aborted||!state.active||!preview.isConnected)return;preview.classList.remove('preview-loading');preview.replaceChildren();
    if(data.kind==='image'){
      preview.classList.add('details-image-preview');const button=el('button',undefined,'preview-image-open');button.type='button';button.title='Увеличить изображение';button.setAttribute('aria-label','Увеличить изображение');
      const img=el('img',undefined,'details-image');img.src=data.dataUrl;img.alt=entry.name;img.decoding='async';img.draggable=false;button.append(img,icon('eye','preview-expand-icon'));button.addEventListener('click',()=>openFilePreview(entry,data,button));preview.append(button);note.textContent=(candidate.note?candidate.note+'. ':'')+'Нажмите на изображение, чтобы увеличить.';
    }else{
      preview.classList.add('details-text-preview');preview.append(el('pre',data.text,'preview-text'));note.textContent=data.truncated?'Показаны первые 64 КиБ.':'Текст файла';
      let button;button=actionButton('Открыть текст',()=>openFilePreview(entry,data,button),{iconName:'eye'});actions.prepend(button);
    }
  }).catch(e=>{if(e.name==='AbortError'||controller.signal.aborted||!preview.isConnected)return;preview.classList.remove('preview-loading');note.textContent=e.message;
    if([429,502,503,504].includes(e.status)||(e.status===undefined&&!e.code)){
      const retry=actionButton('Повторить',()=>{if(!preview.isConnected||controller.signal.aborted)return;delete host.dataset.signature;renderDetails();},{iconName:'refresh'});retry.id='preview-retry';actions.prepend(retry);
    }
  });
}
async function copyText(value) {try{await navigator.clipboard.writeText(value);}catch{const t=el('textarea');t.value=value;t.setAttribute('readonly','');t.style.position='fixed';t.style.opacity='0';document.body.append(t);t.select();const ok=document.execCommand('copy');t.remove();if(!ok)throw Error('Не удалось скопировать. Выделите значение и скопируйте вручную.');}message('Скопировано');}
async function shareFile(entry) {if(!section('links')||!entry||entry.type!=='file'||entry.volume!=='builtin'||!can('share','builtin'))return;const opt=el('label'),once=el('input');once.type='checkbox';opt.append(once,document.createTextNode(' Одно скачивание'));
  const hours=await ask({extra:opt,title:'Поделиться файлом',iconName:'share',text:'«'+entry.name+'». По ссылке будет доступен только этот файл, без входа.',label:'Срок действия, часов',value:'24',inputType:'number',confirm:'Создать ссылку'});if(hours===null)return;const n=Number(hours);if(!Number.isFinite(n)||n<=0)throw Error('Укажите положительный срок действия.');const j=await api('/api/grants',{method:'POST',body:{file_id:entry.id,once:once.checked,request_id:uuid(),expires_at:Math.floor(Date.now()/1000+n*3600)}});const content=el('div'),p=el('p','Ссылка действует до '+dateText(j.grant.expires_at));const t=el('textarea');t.value=j.grant.url;t.readOnly=true;t.setAttribute('aria-label','Ссылка для скачивания');const b=actionButton('Скопировать ссылку',()=>copyText(j.grant.url),{iconName:'copy'});content.append(p,t,b);await ask({title:'Ссылка готова',iconName:'link',extra:content,confirm:'Готово'});if(state.view==='links')await loadLinks();}
async function loadLinks(){
  if(!section('links'))return;
  const ticket=navigationTicket(),j=await api('/api/grants');
  if(!ticketCurrent(ticket))return;
  const host=$('links'),now=Date.now()/1000;
  const active=j.grants.filter(g=>!g.revoked&&!g.used&&g.expires>now);
  const closed=j.grants.filter(g=>g.revoked||g.used||g.expires<=now);
  const expanded=host.querySelector('details')?.open;
  host.replaceChildren();
  if(!active.length){
    const blank=el('div',undefined,'usb-card');blank.append(icon('link'),el('h2','Нет активных ссылок'),el('p','Выберите файл в памяти KVM и нажмите «Поделиться».'));host.append(blank);
  }else host.append(el('h2','Активные · '+active.length));
  function linkRow(g,dead){
    const row=el('div',undefined,'management-row'),main=el('div',undefined,'management-main');
    main.append(el('div',g.name,'management-name'),el('div',dead?(g.used?'Использована':g.revoked?'Отозвана':'Срок истёк'):(g.once?'Одно скачивание · до ':'До ')+dateText(g.expires),'management-meta'));
    row.append(icon(dead?'lock':'link'),main);
    if(!dead)row.append(actionButton('Отозвать',async()=>{
      if(await ask({title:'Отозвать ссылку?',text:g.name,iconName:'lock',confirm:'Отозвать',danger:true})){
        await api('/api/grants/revoke',{method:'POST',body:{request_id:g.request_id}});await loadLinks();
      }
    },{cls:'secondary danger'}));
    return row;
  }
  for(const g of active)host.append(linkRow(g,false));
  if(closed.length){
    const history=el('details',undefined,'guide');history.open=!!expanded;
    history.append(el('summary','Закрытые · '+closed.length),...closed.map(g=>linkRow(g,true)));host.append(history);
  }
}
let nextDevice=null;
// Keep the grant key private to the form. A legacy @generation that is
// no longer advertised cannot identify a replacement disk by its letter.
function deviceDisks(available,selected=[]) {
  const choices=Object.create(null);
  const offline=[];
  let expired=false;
  for(const [key,label] of Object.entries(available)){
    const name=typeof label==='string'?label.trim():'';
    choices[key]=name&&!/^host_[a-f0-9]{32}_/i.test(name)?name:'Диск ПК';
  }
  for(const key of selected){
    if(Object.hasOwn(choices,key))continue;
    if(/^host_.*@[a-f0-9]{32}$/i.test(key)){expired=true;continue;}
    if(key==='sd')choices[key]='SD-карта · не в сети';
    else if(key==='builtin')choices[key]='Память KVM · не в сети';
    else offline.push(key);
  }
  offline.forEach((key,i)=>{choices[key]='Диск ПК'+(offline.length>1?' '+(i+1):'')+' · не в сети';});
  return {choices,expired};
}
async function deviceSetup(kind){
  nextDevice=kind;state.s3=null;
  await navigate('phone','',{volume:'builtin',generation:null});
}
async function renderDevices(fields,config) {
  const box=el('section',undefined,'tid-devices');
  fields.prepend(box);
  const call=body=>api('/api/devices',{method:'POST',body});
  const data=await call({action:'list'});
  if(!box.isConnected||state.view!=='phone')return;
  const labels={download:'Скачивать',upload:'Загружать',mkdir:'Создавать папки',delete:'Удалять'};
  const names={pending:'На подтверждении',ready:'Получите ключ',active:'Не в сети',blocked:'На паузе',pair:'Ждём ноутбук'};
  const note=text=>el('p',text,'setup-note');
  const reload=()=>{nextDevice=null;return loadS3();};
  const button=(label,fn)=>actionButton(label,fn,{cls:'connection-option'+(['Подключить','Сохранить','Скопировать','Получить код','Получить ключ','Запросить снова'].includes(label)?' main-action':'')});
  function showSecret(value,host=box){
    const area=el('textarea');area.value=value;area.readOnly=true;
    area.className='device-secret';area.setAttribute('aria-label','Данные подключения');
    area.onclick=()=>area.select();area.autocomplete='off';area.spellcheck=false;area.wrap='soft';
    const copy=button('Скопировать',async()=>{
      if(!area.value)return;
      await copyText(area.value);
      copy.textContent='Скопировано';
    });
    const manual=el('details',undefined,'pairing-manual');
    manual.append(el('summary','Скопировать вручную'),area);
    const pairing=value.startsWith('{');
    if(pairing)copy.textContent='Скопировать код';
    const controls=el('div',undefined,'secret-tools');
    controls.append(copy,manual);
    host.append(controls);
    if(!pairing)host.append(button('Готово',reload));
    state.secretTimer=setTimeout(()=>{area.value='';controls.remove();if(!pairing&&box.isConnected)box.prepend(note('Данные скрыты.'));},120000);
  }
  function waitForApproval(kind,result,request){
    const editing=request.action==='edit';
    async function repeat(){
      if(!alive()||document.hidden)return;
      const latest=await call({action:'list'});
      if(!alive()||document.hidden)return;
      const previous=latest.devices.find(item=>item.id===result.id);
      if(editing){
        if(previous?.state!=='blocked'||previous.version!==request.version+2)return reload();
      }else if(previous)return reload();
      const next=editing?{...request,version:previous.version}:request;
      const fresh=await call(next);
      if(!alive()||document.hidden)return;
      waitForApproval(kind,{...fresh,id:fresh.id||next.id,mode:next.mode},next);
    }
    const laptop=kind==='windows'&&!editing;
    let phase=laptop?'pair':'pending',end=Date.now()+1000*(result.until-(result.server_time||Date.now()/1000)|| (laptop?120:60));
    const badge=el('div',undefined,'verify-code'),time=el('strong'),heading=el('h3'),help=note('');
    const outline=document.createElementNS(SVG_NS,'svg');
    outline.setAttribute('aria-hidden','true');
    const line=document.createElementNS(SVG_NS,'rect');
    line.setAttribute('pathLength','100');line.setAttribute('rx','17');
    outline.append(line.cloneNode(),line);
    const digits=el('span',laptop?'••• •••':(result.code||'').replace(/^(...)/,'$1 '));
    badge.append(digits,outline);
    const left=el('div',undefined,'approval-visual'),right=el('div',undefined,'approval-copy');
    box.replaceChildren(left,right);box.classList.add('approval-stage');
    const caption=el('div',undefined,'verify-time');caption.setAttribute('role','timer');
    const label=el('span');caption.append(label,time);
    left.append(el('strong','Код сверки','setup-title'),badge,caption);
    right.append(heading,help);
    if(laptop)showSecret(JSON.stringify({endpoint:config.endpoint,region:config.region,id:result.id,ticket:result.ticket,mode:result.mode}),right);
    right.append(button('Мои устройства',reload));
    const alive=()=>left.isConnected&&state.view==='phone'&&state.active;
    const scrub=()=>{clearTimeout(state.secretTimer);const area=box.querySelector('.device-secret');if(area)area.value='';box.querySelector('.secret-tools')?.remove();};
    function draw(){
      if(!alive()){clearInterval(clock);return;}
      const remaining=Math.max(0,Math.ceil((end-Date.now())/1000));
      time.textContent=String(Math.floor(remaining/60)).padStart(2,'0')+':'+String(remaining%60).padStart(2,'0');
      line.style.strokeDasharray=(100*Math.min(1,remaining/(phase==='pair'?120:60)))+' 100';
      badge.classList.toggle('soon',remaining<=10);
      label.textContent=phase==='pair'?'На перенос кода':'На подтверждение';
      heading.textContent=phase==='pair'?'Перенесите код':'Ждём подтверждения';
      help.textContent=phase==='pair'?'Вставьте код в Tid Drive и подтвердите проверку TPM в Windows.':laptop?'Сверьте цифры в Tid Drive и на KVM. Если они совпали, подтвердите запрос на KVM.':'Сверьте цифры и подтвердите запрос на KVM.';
    }
    function finish(ok,text,explanation,retry=false){
      clearInterval(clock);scrub();
      left.replaceChildren(icon(ok?'hardware':kind==='phone'?'mobile':'laptop','product'));
      heading.textContent=text;help.textContent=explanation;
      right.replaceChildren(heading);
      if(explanation)right.append(help);
      if(ok&&kind==='phone'&&!editing){
        right.append(button('Получить ключ',async()=>{
          const key=await call({action:'claim',id:result.id,ticket:result.ticket});
          if(!alive()||document.hidden)return;
          right.replaceChildren(el('strong','Подключение S3','setup-title'),note(config.endpoint+' · '+config.region+' · Bucket kvm'),note('Access Key ID · '+key.access),note('Secret Access Key · будет скрыт через 2 минуты'));
          showSecret(key.secret,right);
        }));
      }else if(retry){
        const again=button('Запросить снова',repeat);
        right.append(again);
      }
      right.append(button('Мои устройства',reload));
    }
    const clock=setInterval(draw,250);
    draw();
    async function poll(){
      if(!alive())return;
      try{
        const list=await call({action:'list'});
        if(!alive())return;
        const row=list.devices.find(item=>item.id===result.id);
        if(row&&['active','ready'].includes(row.state)){
          finish(true,'Подтверждено',row.state==='ready'?'Заберите ключ в течение двух минут.':'Разрешения сохранены.');return;
        }
        if(!row||['blocked','revoked'].includes(row.state)){
          const expired=Date.now()>=end-1250||list.server_time>=result.until;
          finish(false,expired?'Время истекло':'Запрос завершён',expired?'':'Доступ не предоставлен.',expired);return;
        }
        if(row.state==='pending'||row.state==='pair'){
          if(laptop&&row.check_code)digits.textContent=row.check_code.replace(/^(...)/,'$1 ');
          const next=(row.approval_until||row.until)-list.server_time;
          if(row.state!==phase){phase=row.state;result.until=row.approval_until||row.until;scrub();end=Date.now()+1000*Math.max(0,next);draw();}
          else if(Number.isFinite(next))end=Math.min(end,Date.now()+1000*Math.max(0,next));
        }
      }catch{if(Date.now()>=end&&alive()){finish(false,'Время истекло','Проверьте статус в «Моих устройствах».',true);return;}}
      if(alive())setTimeout(poll,1200);
    }
    setTimeout(poll,1200);
  }
  function editor(kind,old){
    $('devices-title').textContent=old?'Права устройства':kind==='windows'?'Диск в Проводнике':'iPhone и S3';
    box.replaceChildren();
    box.className='tid-devices pair-editor';
    if(old)box.append(el('h3',old.name));
    const setup=el('div',undefined,'drive-step');
    if(!old){
      const windows=kind==='windows';
      setup.append(icon(windows?'laptop':'mobile','product'),el('strong',windows?'1. Установите Tid Drive':'Подключите iPhone'));
      if(windows){
        const download=el('a','Скачать для Windows','drive-download');
        download.href='https://github.com/timenti/TID-Guard/releases/download/v0.8.4/TIDDrive.exe';
        download.target='_blank';download.rel='noopener noreferrer';
        download.prepend(icon('download'));
        setup.append(note('Откройте TIDDrive.exe на ноутбуке и нажмите «Установить».'),download);
      }else setup.append(note('Создайте ключ для приложения S3. Подтвердите его на экране KVM.'));
      box.append(setup,el('strong',windows?'2. Настройте Tid Drive':'Доступ к файлам','setup-title'));
    }
    const name=el('input');name.placeholder='Название устройства';name.maxLength=32;
    if(!old){
      name.value=kind==='phone'?'iPhone':'Ноутбук';
      name.setAttribute('aria-label','Название устройства');
      const title=el('label','Название устройства','device-name');
      title.append(name);box.append(title);
    }
    const extra=el(old?'div':'details',undefined,'guide');
    if(!old)extra.append(el('summary','Диски и права'));
    if(kind==='windows'&&!old){
      box.append(note('Нужен Microsoft Pluton на AMD. Подтвердите проверку Windows и сверьте код на KVM.'));
    }
    const grid=el('div',undefined,'access-grid');extra.append(grid);
    function checks(title,choices,defaults){
      const group=el('fieldset');group.append(el('legend',title));
      const inputs=Object.entries(choices).map(([v,t])=>{
        const item=el('label'),c=el('input');c.type='checkbox';c.checked=defaults.includes(v);c.value=v;
        item.append(c,icon(({builtin:'memory',sd:'sd',download:'downloads',upload:'upload',mkdir:'folder',delete:'trash',overwrite:'refresh'})[v]||'drive'),el('span',t.replace(/^Portable KVM\//,'')));group.append(item);return c;
      });
      group.className='device-choices';grid.append(group);return ()=>inputs.filter(c=>c.checked).map(c=>c.value);
    }
    const disks=deviceDisks(data.volumes,old?.volumes);
    if(disks.expired)extra.insertBefore(note('Старая привязка истекла. Выберите диски ПК заново.'),grid);
    const volumes=checks('Диски',disks.choices,old?.volumes||['builtin']);
    const rights=checks('Разрешения',state.owner?labels:Object.fromEntries(Object.entries(labels).filter(([id])=>data.ceiling?.includes(id))),old?.rights||['download']);
    grid.append(note('Для замены файла нужны загрузка и удаление.'));
    if(old)box.append(note('После сохранения доступ приостановится до подтверждения на KVM.'));
    const actions=el('div',undefined,'pair-actions');
    box.append(extra,actions);actions.append(
      button(old?'Сохранить':kind==='windows'?'Получить код':'Подключить',async()=>{
        if(!volumes().length||(!old&&!name.value.trim()))throw Error('Укажите название и выберите диск.');
        const grants=rights();
        if(grants.includes('upload')&&grants.includes('delete'))grants.push('overwrite');
        const req={mode:kind==='phone'?'auto':'confirm',volumes:volumes(),rights:grants};
        if(old){
          const answer=await call({...req,action:'edit',id:old.id,version:old.version});
          if(box.isConnected&&state.view==='phone')waitForApproval(kind,{...answer,id:old.id},{...req,action:'edit',id:old.id,version:old.version});
          return;
        }
        const request={...req,action:'create',kind,name:name.value.trim()};
        const result=await call(request);
        if(!box.isConnected||state.view!=='phone'||document.hidden)return;
        waitForApproval(kind,{...result,mode:req.mode},request);
      }),button('Назад',()=>navigate('connections','',{volume:'builtin'})));
  }
  $('devices-title').textContent='Мои устройства';
  if(nextDevice){const kind=nextDevice;nextDevice=null;editor(kind);return;}
  box.className='tid-devices device-list';
  const tools=el('div',undefined,'device-tools');
  tools.append(button('Диск в Проводнике',()=>editor('windows')),button('iPhone и S3',()=>editor('phone')),button('Обновить',reload));
  box.append(tools);
  const rows=data.devices.filter(row=>row.state!=='revoked');
  if(!rows.length)box.append(note('Подключите ноутбук или телефон, чтобы управлять его доступом здесь.'));
  for(const row of rows){
    const card=el('article'),description=el('div',undefined,'device-description'),controls=el('div',undefined,'device-actions');
    const status=el('span',row.connected?(row.kind==='phone'?'Недавно активно':'В сети'):names[row.state],'device-status');
    if(row.connected)status.classList.add('online');
    const mode=row.kind==='usb'?'Диск по USB · Права на KVM':row.kind==='phone'?'S3':row.tpm_pinned?(row.ek_verified?(row.remembered?'Автоподключение · TPM':'TPM подтверждён'):'Проверьте TPM в Tid Drive'):row.state==='active'?'Подключите заново для проверки TPM':'Свайп на KVM';
    const title=el('div',undefined,'device-title');title.append(el('strong',row.name),status);
    description.append(title,note([mode,row.ip,row.last_seen?new Date(row.last_seen*1000).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'}):''].filter(Boolean).join(' · ')));
    const scope=el('details',undefined,'device-scope');
    const disks=deviceDisks(data.volumes,row.volumes);
    const granted=row.volumes.map(x=>disks.choices[x]).filter(Boolean);
    scope.append(el('summary','Диски и права'));
    if(granted.length)scope.append(note(granted.join(', ')));
    if(disks.expired)scope.append(note('Нужно заново выбрать диски ПК.'));
    scope.append(note(row.rights.map(x=>labels[x]).join(', ')||'Просмотр списка'));
    description.append(scope);
    card.append(icon(row.kind==='phone'?'mobile':'laptop','product'),description,controls);
    function paint(){
      controls.replaceChildren();
      const act=(label,action)=>button(label,()=>{
        controls.replaceChildren(button('Отмена',paint),button(label+'?',async()=>{await call({action,id:row.id,version:row.version});await reload();}));
      });
      if(state.owner&&row.kind!=='usb'&&['active','blocked'].includes(row.state))controls.append(button('Настроить',()=>editor(row.kind,row)));
      if(row.state==='active')controls.append(act('Заблокировать','block'));
      if(row.state==='blocked')controls.append(note('Возобновить на KVM'));
      controls.append(act('Отозвать','revoke'));
    }
    paint();box.append(card);
  }
  if(data.legacy)box.append(note('Общий ключ S3 включён. Управление на экране KVM.'));
  const history=el('details');history.append(el('summary','Последние события'));
  const actions={settings_request:'Новые настройки',settings_approve:'Настройки применены',settings_reject:'Изменения отклонены',create:'Заявка',pair:'Привязка',access:'Подключение',approve:'Разрешено',claim:'Ключ выдан',reject:'Отказ',revoke:'Отзыв',lease:'Временный доступ',block:'Пауза',close:'Отключение',edit:'Изменение прав',request:'Запрос',disable:'Старый ключ отключён'};
  for(const e of data.events)history.append(note([new Date(e.stamp*1000).toLocaleString(),data.devices.find(d=>d.id===e.device)?.name,actions[e.action],e.ip].filter(Boolean).join(' · ')));
  box.append(history);
}
function hideSecret() {if(state.view==='phone'){state.s3=null;nextDevice=null;$('s3-fields').replaceChildren();}document.querySelectorAll('.device-secret').forEach(x=>{x.value='';x.remove();});clearTimeout(state.secretTimer);state.secretTimer=null;state.s3Secret=null;if($('s3-secret-value'))$('s3-secret-value').textContent='••••••••••••••••••••••••';if($('s3-secret-copy'))$('s3-secret-copy').disabled=true;if($('s3-reveal')){$('s3-reveal').title='Показать секретный ключ';$('s3-reveal').setAttribute('aria-label','Показать секретный ключ');}}
async function loadingPane(name,work){
  const pane=$(name+'-pane'),spin=el('div',undefined,'pane-progress');
  spin.append(el('span',undefined,'load-orbit'));
  spin.setAttribute('role','status');spin.setAttribute('aria-label','Загрузка');
  pane.querySelector('.pane-progress')?.remove();
  pane.append(spin);pane.setAttribute('aria-busy','true');
  try{return await work();}
  finally{spin.remove();if(!pane.querySelector('.pane-progress'))pane.removeAttribute('aria-busy');}
}
async function loadS3(){return loadingPane('phone',loadConnectionSettings);}
async function loadConnectionSettings() {
  if(!section('connections'))return;const ticket=navigationTicket(),intent=nextDevice;hideSecret();nextDevice=intent;$('s3-setup').hidden=true;$('s3-unavailable').hidden=true;$('s3-unavailable').textContent='';
  let config;try{config=await api('/api/s3/config');}catch(e){if(!ticketCurrent(ticket))return;$('s3-unavailable').hidden=false;$('s3-unavailable').textContent=e.status===404?'Подключение S3 на NanoKVM ещё не настроено. Параметры появятся здесь после настройки.':e.message;return;}
  if(!ticketCurrent(ticket)||state.view!=='phone')return;state.s3=config;if(!config.configured){$('s3-unavailable').hidden=false;$('s3-unavailable').textContent='Подключение S3 на NanoKVM ещё не настроено. Параметры появятся здесь после настройки.';return;}
  $('s3-unavailable').hidden=true;$('s3-setup').hidden=false;const fields=$('s3-fields');fields.replaceChildren();
  const modes={full:'Полный доступ',read:'Только чтение',off:'Выключено'};
  if(config.policy&&config.policy.mode!=='full')fields.append(el('p','S3 · '+modes[config.policy.mode]+' · управление на экране KVM','notice-card'));
  try{await renderDevices(fields,config);}
  catch(e){if(ticketCurrent(ticket)){state.s3=null;$('s3-unavailable').hidden=false;$('s3-unavailable').textContent=e.message;}throw e;}
}
async function refreshTransfers(append=false) {
  if(!section('transfers'))return;
  const context=volumeContext(),ticket=navigationTicket(),j=await api(state.owner?'/api/owner/uploads?offset='+(append?state.transferOffset:0):'/api/uploads',context);
  if(!ticketCurrent(ticket)||!sameVolume(context))return;
  const uploads=(j.uploads||[]).map(x=>({...x,...context}));state.uploads=append?[...state.uploads,...uploads]:uploads;state.transferOffset=state.uploads.length;$('transfer-count').textContent=state.uploads.length?String(state.uploads.length):'';renderTransfers();$('transfers-more').hidden=!state.owner||uploads.length<200;
}
function renderTransfers() {
  const host=$('transfers');host.replaceChildren();const pending=state.uploads,recent=state.recentTransfers.filter(x=>sameVolume(x));
  renderUploadReport(host);
  if(!pending.length&&!recent.length&&!state.uploading&&!state.lastUploadReport)host.append(el('p','Передач пока нет. Загрузите файлы на этот накопитель.','panel-empty'));
  if(pending.length)host.append(el('h2','Незавершённые','transfer-heading'));
  for(const t of pending){const context=volumeContext(t),row=el('div',undefined,'management-row'),main=el('div',undefined,'management-main'),actions=el('div',undefined,'management-actions'),names={receiving:'Можно продолжить',verifying:'Проверяем файл',verified:'Публикуем файл',failed:'Требуется проверка'};main.append(el('div',t.path||t.name,'management-name'),el('div',bytes(t.offset)+' из '+bytes(t.size)+' · '+(names[t.state]||t.state),'management-meta'));if(t.source_label)main.append(el('div',t.source_label+(t.source_revoked?' · доступ отозван':''),'management-meta'));if(t.error_message)main.append(el('div',t.error_message,'management-meta danger'));const p=el('progress',undefined,'management-progress');p.max=100;p.value=t.size?t.offset/t.size*100:100;main.append(p);row.append(icon('transfer'),main);
    if(t.own!==false&&t.state==='receiving'&&can('upload',context.volume))actions.append(actionButton('Продолжить',()=>{requireVolume(context,'upload');message('Выберите исходный файл «'+t.name+'». Загрузка продолжится с сохранённого места.');state.uploadInputDestination=parentPath(t.path||t.name);state.uploadInputContext=context;state.uploadInputTab=state.activeTab;$('file-input').click();},{iconName:'upload'}));
    if(t.own!==false&&t.error_code&&t.offset===t.size&&['receiving','verifying','verified'].includes(t.state)&&can('upload',context.volume))actions.append(actionButton('Завершить',async()=>{await api('/api/uploads/'+t.id+'/commit',{method:'POST',body:{},...context});await refreshTransfers();}));
    if(['receiving','failed'].includes(t.state)&&can('upload',context.volume))actions.append(actionButton('Отменить',async()=>{if(await ask({title:'Отменить передачу?',iconName:'trash',text:'Неполная копия «'+t.name+'» будет удалена с накопителя. Исходный файл сохранится.',confirm:'Отменить передачу',danger:true})){await api((state.owner?'/api/owner/uploads/':'/api/uploads/')+t.id+'/abort',{method:'POST',body:{},...context});await refresh();}},{cls:'secondary danger'}));
    if(actions.children.length)row.append(actions);host.append(row);
  }
  if(recent.length){host.append(el('h2','Завершены в этом окне','transfer-heading'));for(const t of recent.slice().reverse()){const row=el('div',undefined,'management-row'),main=el('div',undefined,'management-main');main.append(el('div',t.path,'management-name'),el('div',bytes(t.size)+' · '+dateText(t.at)+' · файл проверен','management-meta'));row.append(icon('check'),main);host.append(row);}}
}
function updateUpload(text,percent=null) {$('upload-strip').hidden=false;$('upload-state').textContent=text;$('upload-percent').textContent=percent===null?'':Math.floor(percent)+'%';$('progress').value=percent===null?0:percent;$('progress').classList.toggle('progress-indeterminate',percent===null);}
function renderUploadReport(host) {
  const report=state.lastUploadReport;if(!report)return;const card=el('section',undefined,'upload-result');card.append(el('h2',report.finished?'Последняя загрузка':'Загрузка файлов и папок'),el('p',volumeName(report.target.volume)+' / '+(report.target.path||'')+' · '+uploadSummary(report),'muted'));
  if(report.note)card.append(el('p',report.note,'muted'));
  if(report.interrupted)card.append(el('p',report.interrupted,'upload-result-error'));
  if(report.failures.length){const details=el('details');details.open=true;details.append(el('summary','Не удалось скопировать: '+report.failures.length));const list=el('ul');for(const error of report.failures){const li=el('li');li.append(el('strong',error.path||'Выбранный объект'),el('span',error.message));list.append(li);}details.append(list);card.append(details);}
  host.append(card);
}
function uploadSummary(report) {return 'файлов загружено и проверено: '+report.files+', папок обработано: '+report.directories+(report.failures.length?', ошибок: '+report.failures.length:'');}
function stopRequested() {if(state.paused){const e=Error('Передача приостановлена. Для продолжения откройте исходный накопитель и выберите тот же файл.');e.code='paused';throw e;}if(state.uploadContext)requireVolume(state.uploadContext,'upload');}
async function hashFile(file) {const h=new StreamingSHA256();if(!file.size)updateUpload('Проверяем «'+file.name+'»',100);for(let start=0;start<file.size;start+=CHUNK){stopRequested();h.update(await file.slice(start,Math.min(file.size,start+CHUNK)).arrayBuffer());updateUpload('Проверяем «'+file.name+'»',Math.min(file.size,start+CHUNK)/file.size*100);await wait(0);}return h.hex();}
async function ensureDirectory(path,known,context) {const parts=path.split('/').filter(Boolean);for(let i=1;i<=parts.length;i++){stopRequested();const p=parts.slice(0,i).join('/');if(known.has(p))continue;requireVolume(context,'mkdir');try{await api('/api/folders',{method:'POST',body:{path:p,request_id:uuid()},...context});}catch(e){if(!['name_exists','already_exists','folder_exists'].includes(e.code))throw e;const check=await api('/api/explorer?'+new URLSearchParams({path:p,offset:'0'}),context);if(check.path!==undefined&&check.path!==p)throw e;}known.add(p);}}
async function ensureFolders(path,known,context) {await ensureDirectory(parentPath(path),known,context);}
async function sendFile(file,path,context) {
  stopRequested();state.upload=null;const sha=await hashFile(file);stopRequested();const candidates=(section('transfers')?(await api('/api/uploads',context)).uploads:[]).filter(u=>(u.path||u.name)===path&&u.size===file.size&&u.sha===sha&&u.state==='receiving');
  if(candidates.length>1)throw Error('Для «'+file.name+'» найдены несколько передач. Отмените лишние в разделе «Передачи».');
  let current=candidates[0];
  const begin=(key,extra={})=>api('/api/uploads',{method:'POST',body:{request_id:uuid(),name:basename(key),path:key,size:file.size,sha256:sha,...extra},...context}).then(r=>r.upload);
  if(!current){
    try{current=await begin(path)}
    catch(error){
      if(error.code!=='name_exists')throw error;
      const original=state.entries.find(x=>x.type==='file'&&x.path===path&&sameVolume(x,context));
      const replace=original?.id&&can('upload',context.volume)&&can('trash',context.volume)&&(['builtin','sd'].includes(context.volume)||volumeInfo(context.volume)?.capabilities?.replace===true);
      const result=ask({title:'Файл с таким названием уже существует',text:path,iconName:'file',confirm:'Сохранить копию'});
      if(replace){
        const button=actionButton('Заменить',()=>finishDialog('replace'));
        button.type='button';$('modal-actions').insertBefore(button,$('modal-actions').lastElementChild);
      }
      const actions=$('modal-actions');actions.classList.add('file-conflict');
      const choice=await result.finally(()=>actions.classList.remove('file-conflict'));
      if(!choice)return false;
      stopRequested();requireVolume(context,'upload');
      if(choice==='replace'){
        requireVolume(context,'trash');
        current=await begin(path,{replace_id:original.id});
      }else{
        const base=basename(path),dot=base.lastIndexOf('.');
        const split=dot>0?path.length-base.length+dot:path.length;
        for(let i=1;i<=100;i++){
          stopRequested();
          const copy=path.slice(0,split)+' ('+i+')'+path.slice(split);
          if(state.entries.some(x=>x.path===copy&&sameVolume(x,context)))continue;
          try{current=await begin(copy);path=copy;break}
          catch(e){if(e.code!=='name_exists')throw e}
        }
        if(!current)throw Error('Выберите другое имя файла.');
      }
    }
  }
  state.upload=current;
  while(current.offset<file.size){stopRequested();const end=Math.min(current.offset+CHUNK,file.size);state.uploadController=new AbortController();try{current=(await api('/api/uploads/'+current.id+'?offset='+current.offset,{method:'PUT',body:file.slice(current.offset,end),signal:state.uploadController.signal,...context})).upload;}catch(error){if(state.paused)stopRequested();if(['volume_changed','volume_unavailable','volume_read_only'].includes(error.code))throw error;const after=(await api('/api/uploads/'+current.id,context)).upload;if(after.offset===end)current=after;else throw Error(error.message+' Выберите этот же файл для продолжения с '+bytes(after.offset)+'.');}finally{state.uploadController=null;}state.upload=current;updateUpload('Загружаем «'+file.name+'»',file.size?current.offset/file.size*100:100);}
  stopRequested();$('pause-upload').disabled=true;updateUpload('Проверяем загруженный файл «'+file.name+'»',null);await api('/api/uploads/'+current.id+'/commit',{method:'POST',body:{},...context});
  for(;;){await wait(900);stopRequested();current=(await api('/api/uploads/'+current.id,context)).upload;if(current.state==='committed')break;if(current.state==='failed'||current.error_code)throw Error(current.error_message||'Проверка прервалась. Состояние сохранено в разделе «Передачи».');}
  state.recentTransfers.push({path,size:file.size,at:Date.now(),...context});if(state.recentTransfers.length>50)state.recentTransfers.shift();state.upload=null;updateUpload('«'+file.name+'» загружен',100);await refresh();
}
// Capture drop capabilities in the event tick; the browser clears DataTransfer after it.
function captureDroppedItems(transfer) {
  const items=Array.from(transfer.items||[]).filter(item=>item.kind==='file');
  if(!items.length)return Array.from(transfer.files||[]).map(file=>({file}));
  return items.map(item=>{
    const source={};
    try{if(typeof item.getAsFileSystemHandle==='function')source.handle=Promise.resolve(item.getAsFileSystemHandle()).then(handle=>({handle}),error=>({error}));}catch(error){source.error=error;}
    try{source.entry=item.webkitGetAsEntry?.()||null;}catch(error){source.error=source.error||error;}
    try{source.file=item.getAsFile?.()||null;}catch(error){source.error=source.error||error;}
    return source;
  });
}
function uploadRelativePath(value) {
  const path=String(value||'').normalize('NFC');
  if(!path||path.length>4096||path.startsWith('/')||/[\\\u0000-\u001f]/.test(path)||path.split('/').some(part=>!part||part==='.'||part==='..'))throw Error('Недопустимое имя файла или папки.');
  return path;
}
function uploadName(value) {const name=uploadRelativePath(value);if(name.includes('/'))throw Error('Недопустимое имя файла или папки.');return name;}
async function* walkDroppedHandle(handle,parent='',depth=0) {
  let path=parent;
  try{
    if(depth>128)throw Error('Слишком много вложенных папок.');path=uploadRelativePath(joinPath(parent,uploadName(handle.name)));
    if(handle.kind==='directory'){yield {type:'directory',path};for await(const child of handle.values()){stopRequested();yield* walkDroppedHandle(child,path,depth+1);}}
    else if(handle.kind==='file')yield {type:'file',path,readFile:()=>handle.getFile()};
    else throw Error('Браузер не смог прочитать этот объект.');
  }catch(error){yield {type:'error',path:path||handle?.name||'Папка',error};}
}
async function* walkDroppedEntry(entry,parent='',depth=0) {
  let path=parent;
  try{
    if(depth>128)throw Error('Слишком много вложенных папок.');path=uploadRelativePath(joinPath(parent,uploadName(entry.name)));
    if(entry.isDirectory){
      yield {type:'directory',path};const reader=entry.createReader();
      // Chromium returns at most 100 entries per read; the same reader must be drained.
      for(;;){stopRequested();const batch=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));if(!batch.length)break;for(const child of batch)yield* walkDroppedEntry(child,path,depth+1);}
    }else if(entry.isFile)yield {type:'file',path,readFile:()=>new Promise((resolve,reject)=>entry.file(resolve,reject))};
    else throw Error('Браузер не смог прочитать этот объект.');
  }catch(error){yield {type:'error',path:path||entry?.name||'Папка',error};}
}
async function* droppedEntries(sources) {
  for(const source of sources){
    stopRequested();const result=source.handle?await source.handle:null;
    if(result?.handle){yield* walkDroppedHandle(result.handle);continue;}
    if(source.entry){yield* walkDroppedEntry(source.entry);continue;}
    if(source.file){yield {type:'file',path:source.file.name,readFile:async()=>source.file};continue;}
    yield {type:'error',path:'Выбранный объект',error:result?.error||source.error||Error('Не удалось прочитать файл. Перетащите его ещё раз.')};
  }
}
async function* pickedEntries(files,folder) {for(const file of files)yield {type:'file',path:folder&&file.webkitRelativePath?file.webkitRelativePath:file.name,readFile:async()=>file};}
function uploadTarget(destination,context=volumeContext(),tabId=state.activeTab) {return {tabId,volume:context.volume,generation:context.generation||null,path:destination};}
function uploadedFolderCount(knownFolders,destination) {
  // ensureDirectory records only checked paths, including implicit parents.
  // Never count the destination, its ancestors, or a failed directory.
  const prefix=destination?destination.normalize('NFC')+'/':'';
  let count=0;
  for(const path of knownFolders)if(path&&path.startsWith(prefix)&&path.length>prefix.length)count++;
  return count;
}
async function enqueueEntries(entries,target,{note=null}={}) {
  if(state.uploading){message('Дождитесь текущей загрузки или приостановите её.');return;}
  const context={volume:target.volume,generation:target.generation};requireVolume(context,'upload');
  state.uploadContext={...context};state.uploadTarget={...target};state.uploading=true;state.paused=false;
  const report={target:{...target},files:0,directories:0,failures:[],interrupted:null,finished:false,note};state.lastUploadReport=report;
  $('pause-upload').disabled=false;$('file-input').disabled=true;$('folder-input').disabled=true;
  const knownFolders=new Set(['',target.path]),seen=new Set();let currentPath='';
  updateUpload('Читаем файлы и папки…');
  try{
    // One consumer, one file in memory and one upload in flight, regardless of tree size.
    for await(const entry of entries){
      currentPath=entry.path||'';stopRequested();state.queue=[entry];
      try{
        if(entry.type==='error')throw entry.error;
        const relative=uploadRelativePath(entry.path),path=uploadRelativePath(joinPath(target.path,relative));currentPath=path;
        if(seen.has(relative))throw Error('В выбранных файлах повторяется этот путь. Вторая копия пропущена.');seen.add(relative);
        if(entry.type==='directory'){updateUpload('Создаём папку «'+relative+'»');await ensureDirectory(path,knownFolders,context);}
        else{const file=await entry.readFile();stopRequested();await ensureFolders(path,knownFolders,context);$('pause-upload').disabled=false;if(await sendFile(file,path,context)!==false)report.files++;}
      }catch(error){
        if(state.paused||['paused','volume_changed','volume_unavailable','volume_read_only','connection_lost'].includes(error.code)||error.status===401)throw error;
        report.failures.push({path:currentPath,message:error.message||'Не удалось скопировать объект.'});
        if(report.failures.length>=1000){report.interrupted='Загрузка остановлена после 1000 ошибок. Остальные объекты не обработаны.';break;}
      }finally{state.queue=[];}
      if(state.view==='transfers')renderTransfers();
    }
  }catch(error){report.interrupted=state.paused?'Загрузка приостановлена. Необработанные файлы и папки остались на исходном устройстве.':error.message||'Загрузка прервалась.';if(currentPath&&!state.paused)report.failures.push({path:currentPath,message:report.interrupted});}
  finally{
    report.directories=uploadedFolderCount(knownFolders,target.path);
    report.finished=true;state.uploading=false;state.queue=[];state.upload=null;state.uploadContext=null;state.uploadTarget=null;state.uploadController=null;
    $('file-input').disabled=false;$('folder-input').disabled=false;$('pause-upload').disabled=false;$('upload-strip').hidden=true;
    message(uploadSummary(report)+'.'+(report.interrupted?' '+report.interrupted:'')+(report.note?' '+report.note:'')+(report.failures.length?' Подробности — в разделе «Передачи».':''),!!report.failures.length||!!report.interrupted);
    await refresh().catch(error=>message(uploadSummary(report)+'. Список не обновлён: '+error.message,true));if(state.view==='transfers')renderTransfers();
  }
}
async function enqueueFiles(files,destination,{folder=false,context=volumeContext(),tabId=state.activeTab}={}) {if(!files.length)return;
  if(folder){
    requireVolume(context,'upload');requireVolume(context,'mkdir');
    // Validate the entire selection before creating anything. A missing relative
    // path must never silently flatten a tree into the current directory.
    for(const f of files){
      const path=uploadRelativePath(f.webkitRelativePath);
      if(!path.includes('/')||basename(path)!==uploadName(f.name))throw Error('Браузер не передал путь файла. Выберите папку повторно.');
    }
  }
  return enqueueEntries(pickedEntries(files,folder),uploadTarget(destination,context,tabId),{note:folder?'Браузер передал только файлы. Пустые папки не включены; их можно скопировать перетаскиванием папки целиком.':null});}
function receiveDrop(e,target) {
  e.preventDefault();e.stopPropagation();dragDepth=0;$('drop-overlay').hidden=true;clearTabHover();
  if(target.view!=='files'){message('Откройте папку назначения на нужном накопителе.',true);return;}
  if(hasInternalEntries(e.dataTransfer)){const entries=readDraggedEntries(e.dataTransfer);invoke(()=>dropEntries(entries,target,'copy'));return;}
  if(!hasFiles(e.dataTransfer))return;
  // Everything below is pinned before any promise runs; changing tabs cannot redirect it.
  const sources=captureDroppedItems(e.dataTransfer),destination=uploadTarget(target.path,{volume:target.volume,generation:target.generation},target.tabId);
  invoke(()=>enqueueEntries(droppedEntries(sources),destination));
}
async function pickFiles(folder=false, filesOnly=false) {
  if(state.view!=='files'&&state.view!=='transfers')return;
  if(state.uploading||folderPickerPending){message('Дождитесь текущей загрузки или выбора папки.');return;}
  const context=volumeContext();requireVolume(context,'upload');if(folder)requireVolume(context,'mkdir');
  const destination=state.view==='files'?state.path:'',tabId=state.activeTab;
  if(folder&&!filesOnly&&typeof window.showDirectoryPicker==='function'){
    folderPickerPending=true;
    try{
      // Request the handle while this click still has user activation. Unlike
      // webkitdirectory's FileList, walking a handle preserves empty folders.
      const handle=await window.showDirectoryPicker({id:'nanokvm-upload-folder',mode:'read'});
      requireVolume(context,'upload');requireVolume(context,'mkdir');
      return await enqueueEntries(walkDroppedHandle(handle),uploadTarget(destination,context,tabId));
    }catch(error){if(error.name!=='AbortError')throw error;}
    finally{folderPickerPending=false;}
    return;
  }
  state.uploadInputDestination=destination;state.uploadInputContext=context;state.uploadInputTab=tabId;$(folder?'folder-input':'file-input').click();
}
function command(name) {const selected=selectedEntries();if(state.busy)return;switch(name){case'cut':clipboard('move');break;case'copy':clipboard('copy');break;case'paste':return paste();case'rename':return renameEntry();case'share':return shareFile(selected[0]);case'delete':return deleteEntries();case'restore':return restoreEntries();}}
initializeIcons();
const savedView=preference('view',{});if(['details','icons'].includes(savedView.mode))state.mode=savedView.mode;if(['name','size','mtime','type'].includes(savedView.sort))state.sort=savedView.sort;if(['asc','desc'].includes(savedView.order))state.order=savedView.order;
state.favorites=preference('favorites',[]);if(!Array.isArray(state.favorites))state.favorites=[];state.favorites=state.favorites.map(x=>typeof x==='string'?{volume:'builtin',path:x}:x).filter(x=>validVolumeId(x?.volume)&&typeof x.path==='string'&&x.path.length<1024).slice(0,30);
state.sources=preference('sources',[]);if(!Array.isArray(state.sources))state.sources=[];state.sources=state.sources.filter(x=>{try{return typeof x?.name==='string'&&x.name.trim().length>0&&x.name.length<=40&&sourceAddress(x.url)===x.url;}catch{return false;}}).filter((x,i,a)=>a.findIndex(y=>y.url===x.url)===i).slice(0,8);renderSources();
$('add-source-button').addEventListener('click',()=>invoke(addSource));
$('new-tab-button').addEventListener('click',()=>invoke(()=>newExplorerTab()));
$('tree-toggle').onclick=()=>{
  const hidden=$('tree-children').hidden=!$('tree-children').hidden;
  $('tree-toggle').setAttribute('aria-expanded',String(!hidden));
  $('tree-toggle').setAttribute('aria-label',hidden?'Развернуть дерево':'Свернуть дерево');
};
$('link-select').onclick=()=>invoke(()=>openVolume('builtin'));
$('connect-iphone').onclick=()=>invoke(()=>deviceSetup('phone'));
$('manage-devices').onclick=()=>invoke(()=>deviceSetup(null));
$('connect-remote').onclick=()=>invoke(()=>deviceSetup('windows'));
$('connect-windows').onclick=()=>invoke(()=>loadingPane('windows',()=>navigate('windows','',{volume:'builtin',generation:null})));
for(const id of ['host-connect-button','windows-open'])$(id).onclick=()=>invoke(connectUSB);
$('windows-refresh').onclick=()=>invoke(()=>loadingPane('windows',async()=>{await refreshVolumes();renderWindowsStatus();}));

resetExplorerTabs();initializeNativeBridge();
$('logout').addEventListener('click',()=>invoke(async()=>{hideSecret();clearPreviews();closeMenu();state.active=false;state.csrf=null;state.s3=null;state.clipboard=null;state.pendingAction=null;
  if(window.frameElement?.dataset.screen==='yes'){parent.location.hash='#/';return;}
  window.guardStorageLogout();$('workspace').hidden=true;$('login').hidden=false;}));
document.querySelectorAll('.nav-item[data-view]').forEach(b=>b.addEventListener('click',()=>invoke(()=>navigate(b.dataset.view))));
document.querySelectorAll('[data-command]').forEach(b=>b.addEventListener('click',()=>invoke(()=>command(b.dataset.command))));
$('back-button').addEventListener('click',()=>invoke(()=>travel(-1)));$('forward-button').addEventListener('click',()=>invoke(()=>travel(1)));$('up-button').addEventListener('click',()=>invoke(upOneLevel));
$('refresh-button').addEventListener('click',()=>invoke(async()=>{if(state.view==='phone'){state.s3=null;hideSecret();}await refresh();}));
$('address-edit').addEventListener('click',editAddress);$('address-bar').addEventListener('dblclick',editAddress);
$('address-input').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();invoke(()=>navigate('files',cleanPath(e.target.value)));}else if(e.key==='Escape'){e.preventDefault();renderNavigation();}});
$('address-input').addEventListener('blur',()=>{if(!$('address-input').hidden){$('address-input').hidden=true;$('breadcrumbs').hidden=false;}});
$('search').addEventListener('input',()=>{clearTimeout(searchTimer);state.search=$('search').value.trim();const ticket=navigationTicket();searchTimer=setTimeout(()=>{if(!ticketCurrent(ticket))return;state.selected.clear();invoke(()=>loadEntries());},240);});
$('select-all').addEventListener('change',()=>{state.selected=$('select-all').checked?new Set(state.entries.map(key)):new Set();syncSelection();});
$('more-files').addEventListener('click',()=>invoke(()=>loadEntries(true)));
$('details-view-button').addEventListener('click',()=>setViewMode('details'));$('icons-view-button').addEventListener('click',()=>setViewMode('icons'));
document.querySelectorAll('[data-sort]').forEach(b=>b.addEventListener('click',()=>invoke(()=>{const sort=b.dataset.sort,order=state.sort===sort&&state.order==='asc'?'desc':'asc';return setSort(sort,order);})));
$('new-button').addEventListener('click',()=>showMenu([{label:'Папка',icon:'folder',disabled:!can('mkdir'),action:createFolder},{label:'Загрузить файлы',icon:'upload',disabled:!can('upload'),action:()=>pickFiles(false)},{label:'Загрузить папку',icon:'folder',disabled:!can('upload')||!can('mkdir'),action:()=>pickFiles(true)},
  ...(typeof window.showDirectoryPicker==='function'&&'webkitdirectory' in $('folder-input')
    ?[{label:'Файлы из папки',icon:'upload',disabled:!can('upload')||!can('mkdir'),action:()=>pickFiles(true,true)}]:[])
],$('new-button').getBoundingClientRect(),$('new-button')));
$('upload-button').addEventListener('click',()=>invoke(()=>pickFiles(false)));$('empty-upload').addEventListener('click',()=>invoke(()=>pickFiles(false)));$('transfers-upload').addEventListener('click',()=>invoke(()=>pickFiles(false)));
$('sort-button').addEventListener('click',()=>showMenu([{caption:'Сортировать по'},...Object.entries({name:'Имени',mtime:'Дате изменения',type:'Типу',size:'Размеру'}).map(([sort,label])=>({label,icon:state.sort===sort?'check':'sort',active:state.sort===sort,action:()=>setSort(sort,state.order)})),'-',{label:'По возрастанию',icon:state.order==='asc'?'check':'up',active:state.order==='asc',action:()=>setSort(state.sort,'asc')},{label:'По убыванию',icon:state.order==='desc'?'check':'down',active:state.order==='desc',action:()=>setSort(state.sort,'desc')}],$('sort-button').getBoundingClientRect(),$('sort-button')));
$('view-button').addEventListener('click',()=>showMenu([{label:'Таблица',icon:'list',active:state.mode==='details',action:()=>setViewMode('details')},{label:'Крупные значки',icon:'grid',active:state.mode==='icons',action:()=>setViewMode('icons')}],$('view-button').getBoundingClientRect(),$('view-button')));
$('more-button').addEventListener('click',()=>state.selected.size?showFileMenu($('more-button').getBoundingClientRect(),$('more-button')):backgroundMenu($('more-button').getBoundingClientRect(),$('more-button')));
$('mobile-actions').addEventListener('click',()=>showFileMenu($('mobile-actions').getBoundingClientRect(),$('mobile-actions')));
$('details-button').addEventListener('click',()=>setDetails($('details-pane').hidden));$('details-close').addEventListener('click',()=>setDetails(false,{restoreFocus:true}));
$('file-preview-close').addEventListener('click',()=>closeFilePreview());$('file-preview-download').addEventListener('click',()=>invoke(()=>downloadEntry(viewerEntry)));
$('file-preview').addEventListener('cancel',e=>{e.preventDefault();closeFilePreview();});$('file-preview').addEventListener('click',e=>{if(e.target===$('file-preview'))closeFilePreview();});
$('clear-clipboard').addEventListener('click',()=>{state.clipboard=null;syncSelection();});
$('retry-operation').addEventListener('click',()=>invoke(async()=>{if(!state.pendingAction||state.busy)return;await performEntryAction(state.pendingAction.body,state.pendingAction.context);message('Операция завершена. Список файлов обновлён.');}));
$('discard-operation').addEventListener('click',()=>{if(state.busy)return;state.pendingAction=null;renderPendingAction();message('Повтор снят. Уже выполненные изменения сохранены.');});
$('sidebar-toggle').addEventListener('click',()=>{const open=!document.body.classList.contains('sidebar-open');document.body.classList.toggle('sidebar-open',open);$('sidebar-shade').hidden=!open;$('sidebar-toggle').setAttribute('aria-expanded',String(open));});$('sidebar-shade').addEventListener('click',closeSidebar);
$('message-close').addEventListener('click',()=>message(''));$('modal-close').addEventListener('click',()=>finishDialog(null));$('modal').addEventListener('cancel',e=>{e.preventDefault();finishDialog(null);});
for(const [id,folder] of [['file-input',false],['folder-input',true]])$(id).addEventListener('change',e=>{const files=Array.from(e.target.files),destination=state.uploadInputDestination,context=state.uploadInputContext,tabId=state.uploadInputTab;e.target.value='';state.uploadInputContext=null;state.uploadInputTab=null;if(!context){if(files.length)message('Накопитель изменился. Откройте нужный диск и выберите файл ещё раз.',true);return;}invoke(()=>enqueueFiles(files,destination,{folder,context,tabId}));});
$('pause-upload').addEventListener('click',()=>{state.paused=true;state.uploadController?.abort();$('pause-upload').disabled=true;});
$('transfers-more').addEventListener('click',()=>invoke(()=>refreshTransfers(true)));
$('files-pane').addEventListener('contextmenu',e=>{if(e.target.closest('.file-row'))return;e.preventDefault();state.selected.clear();syncSelection();backgroundMenu({left:e.clientX,bottom:e.clientY});});
$('files-pane').addEventListener('click',e=>{if(e.target===e.currentTarget||e.target===$('files')){state.selected.clear();state.focused=null;syncSelection();}});
document.addEventListener('pointerdown',e=>{if(!$('menu').hidden&&!$('menu').contains(e.target)&&!e.target.closest('#new-button,#sort-button,#view-button,#more-button,#mobile-actions,.row-mobile-menu'))closeMenu();});
window.addEventListener('resize',closeMenu);$('files-pane').addEventListener('scroll',closeMenu);
$('main-pane').addEventListener('dragenter',e=>{if(state.view==='files'&&can('upload')&&hasFiles(e.dataTransfer)&&!hasInternalEntries(e.dataTransfer)){e.preventDefault();dragDepth++;$('drop-overlay').hidden=false;}});
$('main-pane').addEventListener('dragover',e=>{if(state.view!=='files')return;const internal=hasInternalEntries(e.dataTransfer);if(internal||hasFiles(e.dataTransfer)){e.preventDefault();e.dataTransfer.dropEffect=(internal?can('copy'):can('upload'))?'copy':'none';}});
$('main-pane').addEventListener('dragleave',e=>{if(hasFiles(e.dataTransfer)){dragDepth=Math.max(0,dragDepth-1);if(!dragDepth)$('drop-overlay').hidden=true;}});
$('main-pane').addEventListener('drop',e=>{dragDepth=0;$('drop-overlay').hidden=true;if(!hasInternalEntries(e.dataTransfer)&&!hasFiles(e.dataTransfer))return;receiveDrop(e,{tabId:state.activeTab,view:state.view,path:state.path,...volumeContext()});});
document.addEventListener('dragover',e=>{if(hasFiles(e.dataTransfer)&&!e.defaultPrevented){e.preventDefault();e.dataTransfer.dropEffect='none';}});
document.addEventListener('drop',e=>{if(hasFiles(e.dataTransfer)&&!e.defaultPrevented){e.preventDefault();message('Откройте папку назначения на нужном накопителе.',true);}});
document.addEventListener('dragend',finishInternalDrag);
document.addEventListener('drop',()=>setTimeout(finishInternalDrag,0));
window.addEventListener('mouseup',cancelNativeCheck,true);
window.addEventListener('blur',cancelNativeCheck);
document.addEventListener('keydown',e=>{
  if(e.key==='Escape')cancelNativeCheck();
  if($('file-preview').open){if(e.key==='Escape'){e.preventDefault();closeFilePreview();}return;}
  if(!$('menu').hidden){const options=[...$('menu').querySelectorAll('button:not(:disabled)')];const index=options.indexOf(document.activeElement);if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();options[(index+(e.key==='ArrowDown'?1:-1)+options.length)%options.length]?.focus();return;}if(e.key==='Escape'){e.preventDefault();const anchor=menuAnchor;closeMenu();anchor?.focus();return;}return;}
  if($('modal').open||!state.active)return;const typing=e.target.closest('input,textarea,select,[contenteditable=true]');
  if(e.key==='Escape'){closeMenu();closeSidebar();if(!$('details-pane').hidden){e.preventDefault();setDetails(false,{restoreFocus:true});return;}if(!typing){state.selected.clear();state.focused=null;syncSelection();}return;}
  if(typing)return;
  if(e.ctrlKey&&e.altKey&&e.key.toLowerCase()==='t'){e.preventDefault();invoke(()=>newExplorerTab());return;}
  if(e.ctrlKey&&e.altKey&&e.key.toLowerCase()==='w'){e.preventDefault();invoke(()=>closeTab(state.activeTab));return;}
  if(e.target.closest('button,a')&&(e.key==='Enter'||e.key===' '))return;
  if(e.altKey&&e.key==='ArrowLeft'){e.preventDefault();invoke(()=>travel(-1));return;}if(e.altKey&&e.key==='ArrowRight'){e.preventDefault();invoke(()=>travel(1));return;}if(e.altKey&&e.key==='ArrowUp'){e.preventDefault();invoke(upOneLevel);return;}
  if(e.key==='F4'){e.preventDefault();editAddress();return;}
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='f'){e.preventDefault();$('search').focus();return;}
  if(!['files','trash'].includes(state.view))return;
  if((e.ctrlKey||e.metaKey)&&['a','c','x','v'].includes(e.key.toLowerCase())){e.preventDefault();const c=e.key.toLowerCase();if(c==='a')selectAll();if(c==='c'&&state.view==='files')clipboard('copy');if(c==='x'&&state.view==='files')clipboard('move');if(c==='v')invoke(paste);return;}
  if(e.key==='F2'){e.preventDefault();invoke(renameEntry);return;}
  if(e.key==='Delete'){e.preventDefault();invoke(()=>deleteEntries());return;}
  if(e.altKey&&e.key==='Enter'){e.preventDefault();invoke(showProperties);return;}
  if(e.key==='Enter'){const items=selectedEntries();if(items.length===1){e.preventDefault();invoke(()=>openEntry(items[0]));}return;}
  if((e.key==='ArrowDown'||e.key==='ArrowUp')&&state.entries.length){e.preventDefault();let index=state.entries.findIndex(x=>key(x)===state.focused);index=Math.max(0,Math.min(state.entries.length-1,index+(e.key==='ArrowDown'?1:-1)));selectEntry(state.entries[index],e);const row=[...$('files').children].find(x=>x.dataset.key===state.focused);row?.scrollIntoView({block:'nearest'});return;}
  if(e.key===' '&&state.focused){e.preventDefault();if(state.selected.has(state.focused))state.selected.delete(state.focused);else state.selected.add(state.focused);syncSelection();}
});
document.addEventListener('visibilitychange',()=>{if(document.hidden){const secret=document.querySelector('.device-secret');
    if(secret&&secret.closest('.approval-stage')?.querySelector('.verify-code')){
      secret.value='';secret.closest('.secret-tools').remove();clearTimeout(state.secretTimer);
    }else if(secret)hideSecret();closeMenu();}else if(state.active){runPreviewQueue();pollDevices().catch(()=>{});if(!state.uploading&&!$('file-preview').open&&!internalDrag)invoke(()=>refresh({quiet:true}));}});
window.addEventListener('beforeunload',e=>{hideSecret();if(state.uploading){e.preventDefault();e.returnValue='';}});
window.addEventListener('focus',()=>pollDevices().catch(()=>{}));
window.addEventListener('pageshow',()=>pollDevices().catch(()=>{}));
setInterval(()=>pollDevices().catch(()=>{}),2000);
setInterval(()=>{if(state.active&&!document.hidden&&!state.uploading&&!state.busy&&!internalDrag&&!$('modal').open&&!$('file-preview').open)refresh({quiet:true}).catch(()=>{});},15000);
session();
