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
 window.guardStorageSession=()=>({role:location.search.includes('guest')?'guest':'owner'});
 window.online= !location.search.includes('offline');
 window.guardStorageFetch=async(url,o)=>{
 const cap={filesystem_bytes:1024**3*512,free_bytes:1024**3*360,available_for_new_upload_bytes:1024**3*358,trash_bytes:0,reserve_bytes:0},host='host_'+'a'.repeat(32)+'_';
 function volume(id,name,kind,fields={}){return {id,name,kind,available:true,writable:true,generation:'b'.repeat(32),capacity:cap,capabilities:{read:true,download:true,upload:true,share:true,trash:true,mkdir:true},...fields}}
 let result={ok:true,entries:[],total:0,capacity:cap,volumes:[volume('builtin','Встроенный накопитель','builtin'),volume('sd','SD-карта','removable')],grants:[{name:'Договор.pdf',expires:Date.now()/1000+3600},{name:'Тест.txt',revoked:true,expires:1000}],configured:true,policy:{mode:'full'}};
 if(window.online)for(let d of ['C','D'])result.volumes.push(volume(host+d.toLowerCase(),d+':','host',{computer:'HOME-PC',host_label:'Windows PC',disk_label:d,folders:d==='C'?{desktop:'Users/test/Desktop',downloads:'Users/test/Downloads',documents:'Users/test/Documents',pictures:'Users/test/Pictures'}:{}}));
 if(url.pathname.endsWith('/devices')){
 const r=JSON.parse(o.body);
 if(r.action==='list')Object.assign(result,{volumes:{builtin:'Память KVM',sd:'SD-карта'},devices:[],events:[],legacy:true});
 else if(r.action==='create')Object.assign(result,{code:'010101',ticket:'sample',id:'example'});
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
await click('.tid-devices .main-action');
await p.locator('.device-secret').waitFor();
await click('button[data-view="connections"]');
assert.equal(await p.locator('.device-secret').count(),0);
await click('#connect-iphone');
await p.locator('.tid-devices .main-action').waitFor();
await p.goto('https://fixture.invalid/exchange/?offline');
await click('#host-connect-button');
await p.getByText('Ожидаем Windows').waitFor();
await p.evaluate(()=>{window.online=true});
// Periodic refresh runs every 15 seconds. Wait for the connected view, not a hidden tile.
await p.locator('#windows-hosts button').first().waitFor({timeout:22000});
assert.equal(await p.locator('#windows-hosts button').count(),2);
await click('#windows-refresh');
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
assert.deepEqual(errs,[]);
console.log('PASS');
}finally{await b.close()}})().catch(e=>{console.error(e);process.exit(1)})
