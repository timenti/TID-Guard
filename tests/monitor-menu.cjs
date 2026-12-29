// Run the shipped function with deterministic React hooks and a local fake agent.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const bundle=fs.readFileSync('guard/web/assets/desktop-DDd5J7BG.js','utf8');
const start=bundle.indexOf('function TimentiDesktopMonitors(');
const body=bundle.slice(start,bundle.indexOf('\n}',start)+2);
// The HDMI image is sideways. Windows expects pointer positions in its upright desktop.
const coords=bundle.slice(bundle.indexOf('function R(e,t){let n=x.getBoundingClientRect()')).split('return()=>{j(),S()')[0];
const helpers=bundle.slice(bundle.indexOf('function QN(e)'),bundle.indexOf('function iP(e,t,n)'));
const point=new Function('x','oP','i','tidAuto','tidFit',helpers+coords+';return R');
for(const angle of [0,90,180,270]){
  for(const manual of [0,90,180,270]){
    const tall=(angle+manual)%180!==0;
    const rect={left:0,top:0,width:1280,height:720};
    const width=tall?405:1280, margin=(1280-width)/2;
    const cursor=point({getBoundingClientRect:()=>rect},()=>({width:1920,height:1080}),{rotation:manual},angle);
    const expected=[[.25,.125],[.125,.75],[.75,.875],[.875,.25]][manual/90];
    const actual=cursor(margin+width/4,90);
    assert.deepEqual([actual.x,actual.y],expected);
  }
}
// Recreate the decoder and its input listeners once per confirmed source change.
const choose=bundle.slice(bundle.indexOf('function selectMonitor(id,angle=0,size)'), bundle.indexOf('}(0,Z.useEffect)',bundle.indexOf('function selectMonitor(id,angle=0,size)'))+1);
let stream=0,turn,ratio;
const change=new Function('tidSource','restartTidStream','VD','setMonitor','setTidTurn','setTidProjection',choose+';return selectMonitor')(
  {current:null},next=>stream=next(stream),()=>{},()=>{},v=>turn=v,v=>ratio=v);
change(2,0);change(2,0);assert.equal(stream,0);
change(1,90);change(1,90);assert.equal(stream,1);assert.equal(turn,90);
change(2,0);assert.equal(stream,2);assert.equal(turn,0);
// On the paired board WebRTC handles its own input. Both paths must
// still recreate the decoder and the applicable listener as one group.
const input=process.env.TID_TEST_SHIPPED==='R26'?'!n.endsWith("webrtc")&&':'';
assert.ok(bundle.includes('Q.jsxs(Q.Fragment,{children:[Q.jsx(xP,{}),'+input+'Q.jsx(cP,{})]},tidStream)'));
change(1,0,[1080,1920]);assert.equal(ratio,9/16);
const projected=point({getBoundingClientRect:()=>({left:100,top:0,width:405,height:720})},()=>({width:1920,height:1080}),{rotation:0},0,ratio);
assert.deepEqual(projected(201.25,90),{x:.25,y:.125});
const fit=new Function(helpers+';return tP')();
assert.equal(fit(0,ratio).objectFit,'fill');
assert.equal(fit(90,ratio).maxHeight,'100vw');
change(3,0);assert.equal(ratio,0);
let index,selected,rotation,interval,reply,posts=[],gets=[];
const cells=[];
const hooks={
  useState(initial){const i=index++; if(!(i in cells))cells[i]=initial;return [cells[i],v=>{cells[i]=v}]},
  useRef(current){const i=index++;return cells[i]??={current}},
  useEffect(cb){cb()}
};
const jsx=(type,props)=>props;
const api={
  get(path){assert.equal(path,'/guard/monitors/topology');return new Promise(ok=>gets.push(ok))},
  post(path,data){assert.equal(path,'/guard/monitors/topology');posts.push(data);return reply}
};
const Menu=new Function('Z','Q','VT','Cr','VD','TimentiMonitorIcon','setInterval','document',body+';return TimentiDesktopMonitors')(
  hooks,{jsx,jsxs:jsx},null,api,()=>{},null,fn=>{interval=fn},{addEventListener(){}});
function render(){index=0;return Menu({selected,select:(x,angle)=>{selected=x;rotation=angle}})}
const buttons=()=>render().content.children.filter(x=>x?.type==='button');
const names=()=>buttons().map(x=>x.children[0].children[0].children);
const tick=()=>new Promise(ok=>setImmediate(ok));
const inventory={mode:2,revision:'a'.repeat(32),monitors:['One','Two','Three','Capture'].map((name,i)=>({name,id:i+1,hdmi:i===3}))};
(async()=>{
  render();
  gets.shift()({code:0,data:{...inventory,rotation:90}});await tick();
  assert.equal(rotation,90);
  interval();gets.shift()({code:0,data:{...inventory,rotation:270}});await tick();
  assert.equal(rotation,270);
  render().onOpenChange(true);
  assert.equal(buttons().length,4); // no empty menu on a slow channel
  gets.shift()({code:0,data:inventory});await tick();
  assert.equal(rotation,0);
  assert.deepEqual(names(),['1. One','2. Two','3. Three','4. Capture']);
  assert.equal(buttons().filter(x=>x['aria-pressed']).length,1);
  interval(); // now a poll is in flight
  reply={code:0,data:{...inventory,revision:'b'.repeat(32),mode:1,monitors:[{id:1,name:'Dock',hdmi:true}]}};
  const old=buttons()[3];old.onClick();old.onClick();
  gets.shift()({code:0,data:inventory});await tick();
  assert.deepEqual(posts,[{mode:4,revision:inventory.revision}]);
  assert.deepEqual(names(),['1. Dock']);
  assert.match(JSON.stringify(render().content),/изменился/);
  interval();gets.shift()({code:503});await tick();
  assert.deepEqual(names(),['Вход HDMI']);assert.ok(buttons()[0].disabled);
  buttons()[0].onClick();assert.equal(posts.length,1);
  interval();gets.shift()({code:0,data:inventory});await tick();
  assert.equal(buttons().length,4);
  interval();render().onOpenChange(false);gets.shift()({code:503});await tick();
  assert.equal(buttons().length,4);
  console.log('Monitor menu OK');
})().catch(err=>{console.error(err);process.exitCode=1});

// Execute the actual client stream adapter against both gateway versions.
const transportSource=fs.readFileSync('guard/web/assets/useSession-BZ166Wm9.js','utf8');
const Adapter=new Function('return '+transportSource.slice(transportSource.indexOf('bf=class')+3,transportSource.indexOf(',xf=`')) )();
for(const enabled of [false,true]){
  const feedback=[];
  const channel=new Adapter({sendJson:m=>feedback.push(m)},7,'/api/stream/h264/direct');
  channel.binaryType='arraybuffer';
  let frames=0;
  channel.onmessage=()=>frames++;
  channel.acceptOpen(enabled);
  for(let n=0;n<40;n++)channel.acceptBinary(new ArrayBuffer(16));
  assert.equal(frames,40);
  assert.equal(feedback.length,enabled?40:0);
  if(enabled)assert.deepEqual(feedback.at(-1),{type:'video_ack',id:7,frame:40});
}
