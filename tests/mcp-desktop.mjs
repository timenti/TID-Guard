import assert from 'node:assert/strict';
import { inspectDesktop, checkTunnel, desktopSnapshot } from '../tools/mcp-desktop.mjs';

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
