// Run the shipped function with deterministic React hooks and a local fake agent.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const bundle=fs.readFileSync('guard/web/assets/desktop-DDd5J7BG.js','utf8');
const start=bundle.indexOf('function TimentiDesktopMonitors(');
const body=bundle.slice(start,bundle.indexOf('\n}',start)+2);
let index,selected,interval,reply,posts=[],gets=[];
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
function render(){index=0;return Menu({selected,select:x=>{selected=x}})}
const buttons=()=>render().content.children.filter(x=>x?.type==='button');
const names=()=>buttons().map(x=>x.children[0].children[0].children);
const tick=()=>new Promise(ok=>setImmediate(ok));
const inventory={mode:2,revision:'a'.repeat(32),monitors:['One','Two','Three','Capture'].map((name,i)=>({name,id:i+1,hdmi:i===3}))};
(async()=>{
  render().onOpenChange(true);
  gets.shift()({code:0,data:inventory});await tick();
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
