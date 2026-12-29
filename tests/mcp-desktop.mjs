import assert from 'node:assert/strict';
import {awaitStartup,createScreenReader} from '../tools/mcp-desktop.mjs';
import { inspectDesktop, inspectShell, checkTunnel, desktopSnapshot, observedPower, awaitPower, visualSequence } from '../tools/mcp-desktop.mjs';

{
  const tag='e'.repeat(64), tools=[{name:'screenshot',inputSchema:{properties:{ifFrame:{type:'string'}}}}];
  const jpeg='Y'.repeat(24);
  const reply=(id,unchanged,token=tag)=>({
    structuredContent:{ok:true,captureId:id,width:1920,height:1080,sourceWidth:1920,sourceHeight:1080,
      size:18,capture:{left:0,top:0,width:1920,height:1080},
      transmission:{tag:token,unchanged,power_led_on:true,hdmi_signal:true,sampledAtMs:1000}},
    content:unchanged?[]:[{type:'image',mimeType:'image/jpeg',data:jpeg}]
  });
  let t=0;
  const calls=[];
  const shots=[reply('a',false),reply('b',true),reply('c',true,'d'.repeat(64)),reply('d',false),
               reply('e',false),reply('e',true),reply('f',true)];
  const reader=createScreenReader(async req=>{calls.push(req.arguments);return shots.shift();},
    {tools,clock:()=>t});
  const a=await reader.read();
  assert.equal(a.power.hdmi_signal,true);
  a.image.data='mutated';
  const b=await reader.read();
  assert.equal(b.unchanged,true);
  assert.equal(b.image.data,jpeg);
  assert.equal(b.frame.captureId,'b');
  assert.equal((await reader.read()).ok,false);
  assert.equal((await reader.read()).ok,true);
  t+=10001;
  assert.equal((await reader.read()).ok,true);
  assert.equal((await reader.read()).ok,false);
  assert.equal((await reader.read()).ok,false);
  assert.deepEqual(calls,[{},{ifFrame:tag},{ifFrame:tag},{},{},{ifFrame:tag},{}]);
  reader.close();
  assert.equal((await reader.read()).reason,'closed');
  const legacy=createScreenReader(async req=>{assert.deepEqual(req.arguments,{});return reply('a',false);});
  assert.ok((await legacy.read()).ok && (await legacy.read()).ok);
  legacy.close();
  let release;
  const active=createScreenReader(()=>new Promise(r=>{release=r;}),{tools});
  const pending=active.read();
  assert.equal((await active.read()).reason,'busy');
  active.close();
  release(reply('z',false));
  assert.equal((await pending).reason,'closed');
}
const stoppedHost = {power_led_on:false, hdmi_signal:false, matched:true, samples:12,
  state:'off_or_asleep', sampledAtMs:4500, firstMatchMs:995, observedMs:1100};
const runningHost = {...stoppedHost, state:'on', power_led_on:true, hdmi_signal:true};
const inline = await awaitPower(assert.fail,'off_or_asleep',{observation:stoppedHost});
assert.equal(inline.ok,true);
assert.equal(inline.reads,0);
for (const override of [{state:'off'}, {samples:1}, {power_led_on:true}, {hdmi_signal:true},
  {matched:1}, {firstMatchMs:null}, {observedMs:800}, {sampledAtMs:0}]) {
  assert.equal(observedPower({...stoppedHost,...override},'off_or_asleep'),false);
}
assert.equal(observedPower(stoppedHost, 'off'), false);
assert.equal(observedPower(stoppedHost, 'video'), false);
const waiting = {...runningHost, matched:false, hdmi_signal:false, firstMatchMs:null,
  observedMs:20000, sampledAtMs:2100};
const powerReceipt={structuredContent:{button_pressed:true}};
const booting={startup:'waiting_video',verified:false,console_verified:false,
  unlock_available:false,instance:'d'.repeat(32),next_sequence:7,video:waiting,code:'console_state_unverified'};
const pcReady={...booting,startup:'verified',verified:true,console_verified:true,
  state:'ready',code:'v5_card_ready',provisioned:true,agent_online:true,console_state:'logon',
  unlock_available:true,video:runningHost};
for (const [series,ok] of [
    [[booting,pcReady],true],[[pcReady],true],[[booting,booting],false],
    [[booting,{...pcReady,next_sequence:8}],false],[[{...pcReady,console_verified:false}],false],
    [[{...pcReady,video:waiting}],false],[[{...pcReady,agent_online:false}],false],
    [[{...pcReady,console_state:'unknown'}],false],[[{...booting,code:'profile_required'}],false]]) {
  const pending=[...series];
  const observation=await awaitStartup(async req=>{
    assert.deepEqual(req,{name:'pc_status',arguments:{}});
    return {structuredContent:pending.shift()};
  },powerReceipt);
  assert.equal(observation.ok,ok);
  assert.equal('status' in observation,ok);
  assert.equal(observation.reads,series.length);
}
assert.equal((await awaitStartup(assert.fail,{})).reads,0);
const bootProof=n=>({...runningHost,sampledAtMs:1000+100*n});
let observations=0;
const fourth=await awaitStartup(async req=>{
  assert.equal(req.name,'pc_status');
  observations++;
  return {structuredContent:{...(observations===4 ? pcReady : {...booting,startup:'waiting_console'}),
    video:bootProof(observations)}};
},powerReceipt);
assert.equal(fourth.ok,true);
assert.equal(fourth.reads,4);
assert.equal(observations,4);
let never=0;
assert.equal((await awaitStartup(async()=>({structuredContent:{
  ...booting,startup:'waiting_console',video:bootProof(++never)
}}),powerReceipt)).reason,'not_ready');
assert.equal(never,6);
for (const [responses,ok] of [
  [[waiting,runningHost],true], [[runningHost],true], [[waiting,waiting],false],
  [[waiting,{...runningHost,sampledAtMs:2000}],false], [[{...waiting,observedMs:5}],false],
  [[{...runningHost,hdmi_signal:false}],false], [[{}],false]
]) {
  const queue = [...responses];
  const out = await awaitPower(async req => {
    assert.deepEqual(req,{name:'host_power_status',arguments:{waitFor:'video',timeoutMs:20000}});
    return {structuredContent:queue.shift()};
  }, 'video');
  assert.equal(out.ok,ok);
  assert.equal(out.reads,responses.length);
}
assert.equal((await awaitPower(async()=>({isError:true,structuredContent:runningHost}),'video')).ok,false);
await assert.rejects(awaitPower(assert.fail,'off'), RangeError);
let simulatedTime = 0;
const slow = await awaitPower(async()=>{ simulatedTime = 29000; return {structuredContent:runningHost}; },
  'video',{clock:()=>simulatedTime});
assert.equal(slow.reason,'timeout');

const valid = {
  host_power_status: { power_led_on: true, hdmi_signal: true },
  monitor_list: { mode: 2, revision: 'a'.repeat(32), monitors: [{ id: 2 }] },
  pc_status: { console_verified: true, console_state: 'unlocked', instance: 'private' }
};
const pending = new Map();
const running = inspectDesktop(({ name, arguments: args }) => {
  assert.deepEqual(args, {});
  return new Promise(resolve => pending.set(name, resolve));
});
assert.deepEqual([...pending.keys()], Object.keys(valid));
for (const name of [...pending.keys()].reverse())
  pending.get(name)({ content: [{ type: 'text', text: JSON.stringify(valid[name]) }] });
const result = await running;
assert.equal(result.ok, true);
assert.equal(result.monitor, 2);
assert.equal(result.revision, valid.monitor_list.revision);
assert.equal(JSON.stringify(result).includes('private'), false);
const fromPublic = await inspectDesktop(async ({ name }) => ({
  structuredContent: name === 'pc_status' ? { verified: true, console_state: 'unlocked' } : valid[name]
}));
assert.equal(fromPublic.ok, true);
let elapsed = 0;
const late = await inspectDesktop(async ({ name }) => {
  elapsed = 14148;
  return { structuredContent: valid[name] };
}, { clock: () => elapsed });
assert.equal(late.reason, 'stale');
assert.equal('revision' in late, false);

for (const [tool, override] of [
  ['host_power_status', { hdmi_signal: false }],
  ['host_power_status', { power_led_on: 1 }],
  ['pc_status', { console_verified: false }],
  ['pc_status', { console_verified: null, verified: true }],
  ['pc_status', { console_state: 'locked' }],
  ['monitor_list', { monitors: [] }],
  ['monitor_list', { monitors: [{id:2},{id:2}] }],
  ['monitor_list', { revision: 'invalid' }],
  ['monitor_list', 'rejected'], ['pc_status', 'denied'], ['pc_status', 'missing']
]) {
  const names = [];
  const response = await inspectDesktop(async ({ name }) => {
    names.push(name);
    if (name !== tool) return { structuredContent: valid[name] };
    if (override === 'rejected') throw Error('private');
    if (override === 'denied') return { isError: true, structuredContent: valid[name] };
    if (override === 'missing') return {};
    return { structuredContent: { ...valid[name], ...override } };
  });
  assert.deepEqual(names, Object.keys(valid));
  assert.equal(response.ok, false);
  assert.equal('revision' in response, false);
  assert.equal(JSON.stringify(response).includes('private'), false);
}
const frame = {captureId:'fresh', width:1920, height:1080};
const metadata = {...valid.host_power_status,...valid.monitor_list,...valid.pc_status,screenshot_ok:true,frame};
const jpeg = {type:'image', mimeType:'image/jpeg', data:'fixture'};
const sequenceOptions = {
  tools:[{name:'hid_key_sequence',inputSchema:{properties:{visual:{}}}},
         {name:'monitor_list',inputSchema:{properties:{desktop:{}}}}],
  previous:{ok:true,monitor:2,revision:metadata.revision,frame:{...frame,captureId:'before'}},
  focusVerified:true, steps:[{keys:['ArrowLeft']}]
};
const completion = {all_completed:true, shortcuts_completed:1, screenshot_ok:true,
  frame,monitor:2,revision:metadata.revision};
for (const options of [{focusVerified:false},{previous:null},{tools:[]},{steps:[]},{settleMs:500}]) {
  assert.equal((await visualSequence(assert.fail,{...sequenceOptions,...options})).action,'not_sent');
}
for (const [changes,photos,success,reads] of [
    [{},[jpeg],true,0], [{screenshot_ok:false},[],true,1],
    [{screenshot_ok:null},[],false,0], [{monitor:1},[jpeg],false,0],
    [{revision:'b'.repeat(32)},[jpeg],false,0], [{frame:{...frame,captureId:'before'}},[jpeg],false,0],
    [{frame:{...frame,width:960}},[jpeg],false,0], [{all_completed:false},[],false,0],
    [{shortcuts_completed:2},[jpeg],false,0], [{},[jpeg,jpeg],false,0], [{},[],false,0]]) {
  const requests=[];
  const check=await visualSequence(async req=>{
    requests.push(req.name);
    if(req.name==='monitor_list') return {structuredContent:metadata,content:[jpeg]};
    assert.deepEqual(req.arguments.visual,{monitor:2,revision:metadata.revision,focus_verified:true,settleMs:80});
    return {structuredContent:{...completion,...changes},content:photos};
  },sequenceOptions);
  assert.equal(check.ok,success);
  assert.equal('image' in check,success);
  assert.deepEqual(requests,reads ? ['hid_key_sequence','monitor_list'] : ['hid_key_sequence']);
}
let sent=0;
const failed = await visualSequence(async()=>{ sent++; throw Error('uncertain'); },sequenceOptions);
assert.equal(sent,1);
assert.equal(failed.action,'uncertain');
assert.equal(failed.replay,false);
const crop = {x:700,y:1020,w:1100,h:50};
for (const [status,shot,ok] of [
  [{},{},true], [{console_state:'logon'},{},false], [{agent_online:false},{},false],
  [{console_verified:false},{},false], [{},{captureId:''},false], [{},{width:1},false],
  [{},{capture:{left:1}},false], [{},{ok:false},false]
]) {
  const queue = [];
  const observed = await inspectShell(async req => {
    queue.push(req.name);
    if (req.name==='pc_status') return {structuredContent:{...valid.pc_status,agent_online:true,...status}};
    assert.deepEqual(req.arguments,crop);
    return {structuredContent:{ok:true,captureId:'new',width:1100,height:50,
      capture:{left:700,top:1020,width:1100,height:50},...shot},content:[jpeg]};
  },crop);
  assert.deepEqual(queue,['pc_status','screenshot']);
  assert.equal(observed.ok,ok);
  assert.equal('image' in observed,ok);
  assert.equal(JSON.stringify(observed).includes('private'),false);
}
await assert.rejects(inspectShell(assert.fail,{...crop,w:-1}),RangeError);
for (const [changes, content, ok] of [
  [{},[jpeg],true], [{console_state:'locked'},[jpeg],false],
  [{frame:null},[jpeg],false], [{},[jpeg,jpeg],false], [{},[],false],
  [{screenshot_ok:false},[jpeg],false], [{revision:'!'},[jpeg],false]
]) {
  let count = 0;
  const shot = await desktopSnapshot(async request => {
    count++;
    assert.deepEqual(request,{name:'monitor_list',arguments:{desktop:true}});
    return {structuredContent:{...metadata,...changes},content};
  });
  assert.equal(shot.ok,ok);
  assert.equal('image' in shot,ok);
  assert.equal('revision' in shot,ok);
  assert.equal(count,1);
}
const power = { structuredContent: { power_led_on: false, hdmi_signal: false, sampledAtMs: 42 } };
const fast = await checkTunnel(async () => power);
assert.equal(fast.ok, true);
assert.equal(fast.reads, 1);
const denied = await checkTunnel(async () => ({isError:true}));
assert.equal(denied.ok, false);
assert.equal(denied.reads, 1);
let calls = 0;
const recovered = await checkTunnel(async request => {
  assert.deepEqual(request, {name:'host_power_status', arguments:{}});
  if (++calls === 1) return new Promise(() => {});
  return power;
}, { delayMs:3000 });
assert.equal(recovered.ok, true);
assert.equal(recovered.reads, 2);
assert.equal(calls, 2);
const stalled = [];
const stall = request => new Promise(resolve => stalled.push({request,resolve}));
const [noTunnel, noDesktop, noInventory] = await Promise.all([
  checkTunnel(stall, {delayMs:3000}), desktopSnapshot(stall), inspectDesktop(stall),
]);
assert.equal(noTunnel.ok, false);
assert.equal(noTunnel.reads, 2);
assert.equal(noDesktop.reason, 'timeout');
assert.equal(noInventory.reason, 'timeout');
assert.equal(stalled.length, 6);
const stopped = JSON.stringify([noTunnel, noDesktop, noInventory]);
for (const {request,resolve} of stalled) {
  assert.ok(Object.hasOwn(valid, request.name));
  resolve(request.arguments.desktop ? {structuredContent:metadata, content:[jpeg]}
                                    : {structuredContent:valid[request.name]});
}
await new Promise(resolve => setImmediate(resolve));
assert.equal(JSON.stringify([noTunnel, noDesktop, noInventory]), stopped);
console.log('MCP desktop reads OK');
