// No network, physical devices or OS hotkeys. Exercise the shipped HID encoder.
import {readFileSync} from 'node:fs'
import {strict as assert} from 'node:assert'
import vm from 'node:vm'
const read=name=>readFileSync(new URL('../guard/web/assets/'+name,import.meta.url),'utf8')
const desktop=read('desktop-DDd5J7BG.js')
const moduleText=read('tid-hotkeys.js')
assert(desktop.includes('can("keyboard")&&Q.jsx(kC,{})'))
assert.equal(desktop.match(/void tidFull\(\)/g)?.length,2)
const hardware=desktop.slice(desktop.indexOf('var rC={LeftCtrl'),desktop.indexOf(';new uC;var dC='))
const opts=vm.runInNewContext(hardware+';({Report:uC,mods:iC,keys:aC})')
const source=moduleText+'\nexport {presets,resolve}'
globalThis.document={createElement:()=>({}),head:{append(){}}}
const api=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'))
globalThis.window=new EventTarget()
globalThis.document=Object.assign(new EventTarget(),{fullscreenElement:null})
let locks=0,unlocks=0
Object.defineProperty(globalThis,'navigator',{value:{keyboard:{
  async lock(codes){
    assert(document.fullscreenElement)
    assert(!codes.includes('Escape'))
    for (const k of ['Tab','AltLeft','MetaRight','KeyC','KeyV','ArrowUp'])assert(codes.includes(k))
    locks++
  },
  unlock(){unlocks++}
}},configurable:true})
const frames=[]
let enabled=true
const transport={isConnected:true,send(data){frames.push([...data]);return true},
  onClose(){return ()=>{}},onOpen(){return ()=>{}}}
const dispose=api.desktopKeys({...opts,transport,enabled:()=>enabled,kind:1,reset:()=>{}})
function key(type,code,extra={}) {
  window.dispatchEvent(Object.assign(new Event(type,{cancelable:true}),{code,...extra}))
}
function full(on) {
  document.fullscreenElement=on?document:null
  document.dispatchEvent(new Event('fullscreenchange'))
}
key('keydown','KeyD')
assert.equal(frames.length,0)
full(true)
await Promise.resolve()
assert.equal(locks,1)
let count=0
const empty=[1,0,0,0,0,0,0,0,0]
for(const [combo] of api.presets) {
  const codes=combo.split('+').map(api.resolve)
  assert(codes.every(k=>opts.mods[k] || opts.keys[k]),combo)
}
for(const [modifier,mask] of Object.entries(opts.mods)){
  for(const [code,hid] of Object.entries(opts.keys)){
    frames.length=0
    key('keydown',modifier)
    const flags={ctrlKey:!!(mask&17),shiftKey:!!(mask&34),altKey:!!(mask&68),metaKey:!!(mask&136)}
    key('keydown',code,flags)
    key('keydown',code,{...flags,repeat:true})
    key('keyup',code)
    key('keyup',modifier)
    assert.equal(frames.length,4)
    assert.deepEqual(frames[1],[1,mask,0,hid,0,0,0,0,0])
    assert.deepEqual(frames.at(-1),empty)
    count++
  }
}
key('keydown','KeyC',{ctrlKey:true})
assert.deepEqual(frames.at(-1),[1,1,0,6,0,0,0,0,0])
key('keyup','KeyC')
assert.deepEqual(frames.at(-1),empty)
key('keydown','AltLeft')
window.dispatchEvent(new Event('blur'))
assert.deepEqual(frames.at(-1),empty)
frames.length=0
enabled=false
key('keydown','KeyD')
enabled=true
key('keydown','KeyD',{isComposing:true})
assert.equal(frames.length,0)
let pointerExits=0,exits=0
document.pointerLockElement=document
document.exitPointerLock=()=>{pointerExits++;document.pointerLockElement=null}
document.exitFullscreen=()=>{exits++;full(false)}
key('keydown','MetaLeft')
key('keydown','Escape')
assert.equal(pointerExits,1)
assert.equal(exits,1)
full(false)
assert.deepEqual(frames.at(-1),empty)
assert.equal(unlocks,1)
dispose()
const size=frames.length
full(true)
key('keydown','KeyD')
assert.equal(frames.length,size)
assert.equal(locks,1)
// Local exit must work even when the guest has no keyboard permission.
assert(!desktop.includes('requestPointerLock('))
assert(desktop.includes('tid-bar-trigger'))
assert(!moduleText.includes(':fullscreen .tid-controls-strip'))
document.createElement=()=>({setAttribute(){},style:{},remove(){}})
document.body={append(){}}
let releases=0, restores=0, moves=0
const timer=globalThis.setTimeout
globalThis.setTimeout=()=>0
const freePointer=api.desktopPointer(()=>releases++,()=>restores++)
window.closest=sel=>sel==='#screen'
window.addEventListener('mousemove',()=>moves++)
key('keydown','Escape')
assert.equal(exits,2)
assert.equal(releases,1)
window.dispatchEvent(new Event('mousemove'))
assert.equal(moves,0)
window.dispatchEvent(new Event('mousedown'))
window.dispatchEvent(new Event('mousemove'))
assert.equal(moves,1)
key('keydown','Home',{ctrlKey:true,altKey:true})
assert.equal(restores,1)
assert.equal(frames.length,size)
freePointer()
globalThis.setTimeout=timer
console.log(count,'HID combinations and',api.presets.length,'presets checked')
