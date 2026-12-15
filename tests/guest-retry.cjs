// Browser fixture for the guest portal. Serve local scripts only and replace the network API with expiring requests.
const {chromium}=require('playwright'),fs=require('fs'),assert=require('node:assert/strict');
(async()=>{const b=await chromium.launch({channel:process.env.USE_EDGE?'msedge':undefined});
try{
 const p=await b.newPage({viewport:{width:1250,height:770}}); p.setDefaultTimeout(7500);
 p.on('pageerror',e=>console.log(e.message.slice(0,100)));
 await p.route('**/*',r=>{
   let u=new URL(r.request().url()),f='guard/web'+(u.pathname==='/'?'/index.html':u.pathname);
   if(u.origin!=='https://test.invalid'||!fs.existsSync(f))return r.abort();
   if(f.endsWith('login-DLSUI3a3.js')){
    let source=fs.readFileSync(f,'utf8');
    source=source.slice(0,source.indexOf('var _=()=>'))+ `
window.testVisits=[];
const api={connect:async()=>{},getSnapshot:()=>({visitCode:"00010"+window.testVisits.length}),authCommand:async r=>{
 if(r.type==="visit"){
 window.testVisits.push(r);
 await new Promise(done=>setTimeout(done,550));
 throw new Error("Время подтверждения на устройстве истекло.");
 }
},close:()=>{}};
function Login(){const [form]=c.useForm(),[busy,setBusy]=h.useState(false),[error,setError]=h.useState("");
 return el(Portal,{api,route:{},state:{state:'challenge'},form,busy,setBusy,error,setError})}
export {Login};`;
    return r.fulfill({contentType:'text/javascript',body:source})}
   return r.fulfill({path:f});
 });
 for(const signup of [false,true]){
 await p.goto('https://test.invalid/?signup='+signup+'#/auth/login');
 const click=name=>p.getByRole('button',{name}).first().click();
 await click('Запросить доступ');
 if(signup){await click('Создать гостевой аккаунт');await p.locator('input').first().fill('guest@example.org');await click('Запросить регистрацию')}
 else await click('Разовый доступ');
 const again=p.getByRole('button',{name:'Запросить снова'});
 await again.waitFor();await p.waitForTimeout(600);
 if(process.env.TID_SHOTS)await p.screenshot({path:process.env.TID_SHOTS+'/guest-expired.png'});
 await again.click();
 await p.waitForFunction(()=>window.testVisits.length===2);
 await again.waitFor();
 const sent=await p.evaluate(()=>window.testVisits);assert.equal(sent[1].email,signup?'guest@example.org':undefined);assert.deepEqual(sent[0],sent[1]);console.log('PASS',signup);
 }
}finally{await b.close()}
})().catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1});
