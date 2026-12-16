// Run from the repository root with Playwright and Chromium. Set USE_EDGE=1 for Edge.
// The only responses are local assets and simulated Storage data.
const {chromium}=require("playwright"),fs=require("fs"),assert=require("node:assert/strict"),path=require('path');
(async()=>{const b=await chromium.launch({channel:process.env.USE_EDGE?'msedge':undefined,headless:true});
try{
const p=await b.newPage({viewport:{width:1200,height:740}});
p.setDefaultTimeout(8000);
const errs=[];
p.on('pageerror',e=>{errs.push(e.message);
console.log(String(e.stack).slice(0,320))});
await p.route('**/*',route=>{
 let f=new URL(route.request().url()).pathname.split('/').pop()||'index.html';
 if(!['index.html','app.js','style.css','sha256.js','guard-bridge.js'].includes(f))return route.abort();
 return route.fulfill({contentType:f.endsWith('.html')?'text/html; charset=utf-8':f.endsWith('.js')?'application/javascript; charset=utf-8':'text/css',body:f==='guard-bridge.js'?'':fs.readFileSync('guard/exchange/'+f)})
});
await p.addInitScript(()=>{
 window.guardStorageLogout=()=>{window.loggedOut=true};
 window.guardStorageSession=()=>({role:location.search.includes('guest')?'guest':'owner'});
 window.online= !location.search.includes('offline');
 window.guardStorageFetch=async(url,o)=>{
 const cap={filesystem_bytes:1024**3*512,free_bytes:1024**3*360,available_for_new_upload_bytes:1024**3*358,trash_bytes:0,reserve_bytes:0},host='host_'+'a'.repeat(32)+'_';
 function volume(id,name,kind,fields={}){return {id,name,kind,available:true,writable:true,generation:'b'.repeat(32),capacity:cap,capabilities:{read:true,download:true,upload:true,share:true,trash:true,mkdir:true},...fields}}
 let result={ok:true,entries:[],total:0,capacity:cap,volumes:[volume('builtin','Встроенный накопитель','builtin'),volume('sd','SD-карта','removable')],grants:[{name:'Договор.pdf',expires:Date.now()/1000+3600},{name:'Тест.txt',revoked:true,expires:1000}],configured:true,policy:{mode:'full'}};
 if(url.pathname.endsWith('/volumes')){
   if(window.checking){window.checking--;Object.assign(result.volumes[1],{available:false,reason_code:'mount_preparing'});}
   if(window.changed)result.volumes[1].generation=window.changed;
 }
 if(window.online)for(let d of ['C','D'])result.volumes.push(volume(host+d.toLowerCase(),d+':','host',{computer:'HOME-PC',host_label:'Windows PC',disk_label:d,folders:d==='C'?{desktop:'Users/test/Desktop',downloads:'Users/test/Downloads',documents:'Users/test/Documents',pictures:'Users/test/Pictures'}:{}}));
 if(url.pathname.endsWith('/devices')){
 const r=JSON.parse(o.body);
 if(r.action==='list')Object.assign(result,{volumes:{builtin:'Память KVM',sd:'SD-карта',...window.fixtureVolumes},devices:[],events:[],legacy:true});
 else if(r.action==='edit'){
   window.fixtureEdit=r;
   Object.assign(result,{code:'010101',until:Math.floor(Date.now()/1000)+60,server_time:Math.floor(Date.now()/1000)});
 }
 else if(r.action==='create'){
   (window.fixtureRequests??=[]).push(r);
   window.fixtureDevice={id:'example'+window.fixtureRequests.length,state:r.kind==='windows'?'pair':'pending',until:Math.floor(Date.now()/1000)+(r.kind==='windows'?120:60)};
   Object.assign(result,{code:'010101',ticket:'sample',id:window.fixtureDevice.id,until:window.fixtureDevice.until,server_time:Math.floor(Date.now()/1000)});
 }
 if(window.fixtureExpired)result.server_time=Date.now()/1000+180;
 if(r.action==='list'&&window.fixtureDevice){result.devices=[window.fixtureDevice];result.server_time=Math.floor(Date.now()/1000);}
 }
 return Response.json(result);
 };
});
const shot=async n=>process.env.TID_SHOTS && p.screenshot({path:path.join(process.env.TID_SHOTS,n+'.png')});
const click=s=>p.locator(s).click();
await p.goto('https://fixture.invalid/exchange/');
await p.locator('#host-drives button').first().waitFor();
await p.waitForTimeout(300);
await shot('desk');
assert.equal(await p.locator('#pc-state').count(),0);
for(const glyph of ['downloads','documents','pictures'])assert.equal(await p.locator('#known-folders [data-glyph="'+glyph+'"]').count(),1);
await p.evaluate(async()=>{
 window.changed='c'.repeat(32);await refreshVolumes();
 if(document.body.innerText.includes('подключена заново'))throw Error('idle SD notice');
 await openVolume('sd');window.checking=1;await refreshVolumes();
 if(state.volume!=='sd'||!volumeInfo('sd').available)throw Error('temporary SD status');
 window.changed='d'.repeat(32);await refreshVolumes();
 if(state.volume==='sd'||state.view!=='drives')throw Error('real SD replacement');
});
await p.reload();
await p.locator('#host-drives button').first().waitFor();
assert.equal(await p.locator('#host-drives button').count(),2);
await click('#known-folders button:first-child');
await p.locator('[data-view="files"]#workspace').waitFor();
await click('button[data-view="links"]');
await p.getByText('Договор.pdf').waitFor();
await click('button[data-view="connections"]');
await p.waitForTimeout(300);
await shot('connect');
await click('#connect-remote');
await p.locator('.tid-devices input').first().waitFor();
await p.waitForTimeout(300);
await shot('remote');
assert.equal(await p.locator('.mode-tabs').count(),0);
await p.getByText('Нужен Microsoft Pluton на AMD. При привязке подтвердите запрос Windows, затем сверяйте код на KVM.').waitFor();
const version=fs.readFileSync('windows/TIDDrive.cs','utf8').match(/AssemblyVersion\("([0-9.]+)\.0"\)/)[1];
assert.equal(await p.locator('.drive-download').getAttribute('href'),'https://github.com/timenti/TID-Guard/releases/download/v'+version+'/TIDDrive.exe');
await click('.pair-editor .guide summary');
await shot('rights');
await click('.pair-editor .guide summary');
await click('.tid-devices .main-action');
await p.locator('.device-secret').waitFor({state:'attached'});
assert.equal(await p.locator('.device-secret').isVisible(),false);
assert.equal(await p.locator('.verify-code span').textContent(),'••• •••');
await shot('code');
await click('.pairing-manual summary');
await p.locator('.device-secret').waitFor();
await shot('manual');
await p.evaluate(()=>{window.fixtureDevice.state='pending';window.fixtureDevice.check_code='019872';window.fixtureDevice.approval_until=Math.floor(Date.now()/1000)+38});
await p.getByText('Ждём подтверждения',{exact:true}).waitFor();
assert.equal(await p.locator('.verify-code span').textContent(),'019 872');
assert.equal(await p.locator('.device-secret').count(),0);
await p.waitForFunction(()=>parseFloat(document.querySelector('.verify-code rect+rect').style.strokeDasharray)<68);
await p.waitForTimeout(1000);await shot('waiting');
await p.evaluate(()=>{window.fixtureDevice.state='active'});
await p.getByText('Подтверждено',{exact:true}).waitFor();
await click('button[data-view="connections"]');
assert.equal(await p.locator('.device-secret').count(),0);
await p.evaluate(()=>{window.fixtureDevice={id:'fixture',kind:'windows',name:'Ноутбук Z13',state:'active',connected:true,tpm_pinned:true,ek_verified:true,volumes:['builtin'],rights:['download'],mode:'auto'}});
await click('#manage-devices');
await p.locator('.device-description').waitFor();
await p.getByText('TPM подтверждён',{exact:false}).waitFor();
await shot('mydevices');
await p.evaluate(()=>{
  const host='host_'+'a'.repeat(32)+'_';
  window.fixtureVolumes={[host+'v2'+'1'.repeat(24)]:'HOME-PC / C',[host+'v2'+'2'.repeat(24)]:'HOME-PC / D'};
  window.fixtureDevice.volumes=['builtin','sd',host+'c@'+'a'.repeat(32),host+'d@'+'b'.repeat(32)];
});
await click('.device-tools button:last-child');
await p.locator('.device-scope summary').click();
await p.getByText('Нужно заново выбрать диски ПК.').waitFor();
assert.doesNotMatch(await p.locator('.device-scope').innerText(),/host_|Диск не в сети/);
await p.getByRole('button',{name:'Настроить',exact:true}).click();
const disks=p.getByRole('group',{name:'Диски',exact:true});
assert.doesNotMatch(await p.locator('.tid-devices').innerText(),/Microsoft Pluton|host_/);
assert.equal(await disks.getByRole('checkbox').count(),4);
assert.doesNotMatch(await disks.innerText(),/host_|@/);
for(const name of ['HOME-PC / C','HOME-PC / D']){
 const box=disks.getByRole('checkbox',{name});
 assert.equal(await box.isChecked(),false);
 await box.check();
}
await shot('disk-migration');
await click('.tid-devices .main-action');
await p.waitForFunction(()=>window.fixtureEdit);
assert.deepEqual(await p.evaluate(()=>fixtureEdit.volumes),await p.evaluate(()=>['builtin','sd',...Object.keys(fixtureVolumes)]));
assert.deepEqual(await p.evaluate(()=>fixtureEdit.rights),['download']);
const offline=await p.evaluate(()=>{
 const [c,d]=Object.keys(fixtureVolumes);
 const offline=deviceDisks({[c]:'HOME-PC / C'},['sd',c,d]);
 const stable=deviceDisks(fixtureVolumes,[c,d]);
 if(stable.expired||Object.keys(stable.choices).length!==2)throw Error('unexpected disk migration');
 const legacy='host_'+'a'.repeat(32)+'_c@'+'b'.repeat(32);
 if(deviceDisks({[legacy]:'HOME-PC / C'},[legacy]).choices[legacy]!=='HOME-PC / C')throw Error('live legacy drive missing');
 window.fixtureVolumes={};
 return [offline.choices[d],offline.choices.sd,offline.expired];
});
assert.deepEqual(offline,['Диск ПК · не в сети','SD-карта · не в сети',false]);
await click('button[data-view="connections"]');
await click('#connect-iphone');
await click('.tid-devices .main-action');
await p.locator('.verify-code').waitFor();
await p.evaluate(()=>{window.fixtureDevice=null;window.fixtureExpired=true});
await p.getByText('Время истекло',{exact:true}).waitFor();
assert.equal(await p.locator('.verify-code').count(),0);
await shot('expired');
assert.equal(await p.locator('.approval-copy p').count(),0);
for(const width of [1200,390,320,1200]){
 await p.setViewportSize({width,height:740});
 const actions=await p.locator('.approval-copy button').evaluateAll(nodes=>nodes.map(el=>{
   const b=el.getBoundingClientRect(),t=el.querySelector('span').getBoundingClientRect();
   return [b.width,b.height,b.left,Math.abs((b.left+b.right-t.left-t.right)/2),Math.abs((b.top+b.bottom-t.top-t.bottom)/2)];
 }));
 assert.equal(actions.length,2);
 for(const [w,h,x,dx,dy] of actions){
   assert.deepEqual([w,h,x],actions[0].slice(0,3));
   assert.ok(dx<=1&&dy<=2,JSON.stringify(actions));
 }
}
assert.equal(await p.locator('.approval-copy>.main-action').evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(244, 246, 251)');
assert.equal(await p.locator('.approval-visual use').getAttribute('href'),'#i-mobile');
await p.evaluate(()=>{window.fixtureExpired=false});
await p.getByRole('button',{name:'Запросить снова'}).click();
await p.locator('.verify-code').waitFor();
const sent=await p.evaluate(()=>window.fixtureRequests);
assert.equal(sent.length,3);assert.deepEqual(sent[2],sent[1]);
await click('button[data-view="connections"]');
await click('#connect-iphone');
await p.locator('.tid-devices .main-action').waitFor();
await p.goto('https://fixture.invalid/exchange/?offline');
await click('#host-connect-button');
await p.getByText('Нет связи с ПК',{exact:true}).waitFor();await shot('off');
await p.evaluate(()=>{window.online=true});
// Periodic refresh runs every 15 seconds. Wait for the connected view, not a hidden tile.
await p.locator('#windows-hosts button').first().waitFor({timeout:22000});
assert.equal(await p.locator('#windows-hosts button').count(),2);
await shot('host');await click('#windows-refresh');
await p.locator('#windows-open').waitFor();await click('#windows-open');
await p.locator('#host-drives button').first().waitFor();
await p.goto('https://fixture.invalid/exchange/?guest');
await p.locator('#host-drives button').first().waitFor();
assert.equal(await p.locator('.owner-only:visible').count(),0);
for(let width of [320,390,680,768,1024]){
 await p.setViewportSize({width,height:740});
await p.goto('https://fixture.invalid/exchange/');
await p.locator('#host-drives button').first().waitFor();
await p.waitForTimeout(250);
if(width===390)await shot('mobile');
 if(width<=720)await click('#sidebar-toggle');
await click('button[data-view="connections"]');
await click('#connect-remote');
await p.locator('.tid-devices .main-action').waitFor();
await p.waitForTimeout(250);
 if(width===390)await shot('device');
 const over=await p.evaluate(()=>[...document.querySelectorAll('body,.section-pane:not([hidden]),.tid-devices,.main-pane')].filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.id||n.className));
console.log(width,over);
assert.equal(over.length,0);
}
await p.setViewportSize({width:1150,height:760});
// Upload without the Transfers permission must never enumerate the queue.
await p.goto('https://fixture.invalid/exchange/?guest');
await p.locator('#host-drives button').first().waitFor();
await p.evaluate(async()=>{
  await openVolume('sd');
  if(state.owner||section('transfers'))throw Error('wrong guest fixture');
  const ctx=volumeContext();
  const original=api;
  state.entries=[{...ctx,type:'file',id:'1'.repeat(32),path:'отчёт.txt'}];
  window.requests=[];
  api=async(path,options={})=>{
    if(path==='/api/uploads'){
      if(options.method!=='POST')throw Error('unexpected transfer list');
      const body=options.body;
      requests.push(body);
      if(!body.replace_id&&!body.path.endsWith('(2).txt'))throw Object.assign(Error('conflict'),{code:'name_exists'});
      return {upload:{id:'2'.repeat(32),offset:0}};
    }
    if(path.startsWith('/api/uploads/'))return {upload:{id:'2'.repeat(32),offset:1,state:'committed'}};
    return original(path,options);
  };
  window.startConflict=deletion=>{
    volumeInfo('sd').capabilities.trash=deletion;
    window.sent=sendFile(new File(['x'],'отчёт.txt'),'отчёт.txt',ctx);
  };
  startConflict(false);
});
const conflict=p.locator('#modal-actions');
await conflict.waitFor();
assert.equal(await conflict.getByText('Заменить').count(),0);
await conflict.getByText('Сохранить копию').click();
await p.evaluate(()=>window.sent);
assert.deepEqual(await p.evaluate(()=>requests.map(x=>x.path)),['отчёт.txt','отчёт (1).txt','отчёт (2).txt']);
await p.evaluate(()=>{
  state.entries=[{...volumeContext(),type:'file',id:'1'.repeat(32),path:'отчёт.txt'}];
  startConflict(true);
});
await conflict.getByText('Заменить').click();
await p.evaluate(()=>window.sent);
assert.equal(await p.evaluate(()=>requests.at(-1).replace_id),'1'.repeat(32));
await p.route('**/shell',r=>r.fulfill({contentType:'text/html',body:'<iframe data-screen="yes" width="1000" height="660" src="/exchange/"></iframe>'}));
await p.goto('https://fixture.invalid/shell#/storage');
const app=p.frameLocator('iframe');
await app.locator('#host-drives button').first().waitFor();
await app.locator('#logout').click();
await p.waitForURL('**/shell#/');
assert.equal(await app.locator('body').evaluate(()=>!!window.loggedOut),false);
await p.goto('https://fixture.invalid/exchange/');
await p.locator('#host-drives button').first().waitFor();
await click('#logout');
await p.waitForFunction(()=>window.loggedOut);
assert.deepEqual(errs,[]);
console.log('PASS');
}finally{await b.close()}})().catch(e=>{console.error(e);process.exit(1)})
