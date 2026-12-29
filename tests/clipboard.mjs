import {readFileSync} from 'node:fs'
import {strict as assert} from 'node:assert'
const text=readFileSync(new URL('../guard/web/assets/tid-hotkeys.js',import.meta.url),'utf8')
globalThis.document=Object.assign(new EventTarget(),{createElement:()=>({}),head:{append(){}}})
globalThis.window=new EventTarget()
const api=await import('data:text/javascript;base64,'+Buffer.from(text+'\nexport {transferClipboard,webClipboard,clipBlock}').toString('base64'))
for (const size of [1,api.clipBlock,api.clipBlock+1,812004]) {
  const b=Buffer.alloc(size)
  for(let i=0;i<size;i++)b[i]=i%255
  for(const op of ['copy','paste']){
    let calls=0,id
    const post=async(path,m)=>{
      assert.equal(path,'/guard/clipboard')
      id??=m.id
      assert.equal(m.id,id)
      assert.equal(m.offset,calls++*api.clipBlock)
      const part=b.subarray(m.offset,m.offset+api.clipBlock).toString('base64')
      if(op==='paste')assert.equal(m.data,part)
      else assert.equal(m.data,undefined)
      return {code:0,data:{ok:true,total:size,next:Math.min(size,m.offset+api.clipBlock),format:'png',data:op==='copy'?part:''}}
    }
    const result=await api.transferClipboard(post,()=>true,op,op==='copy'?null:b,'png')
    assert.deepEqual(Buffer.from(result.bytes),b)
    assert.equal(calls,Math.ceil(size/api.clipBlock))
  }
}
await assert.rejects(api.transferClipboard(async()=>{throw Error('server')},()=>true,'copy'))
await assert.rejects(api.transferClipboard(async()=>assert.fail(),()=>false,'copy'))
await assert.rejects(api.transferClipboard(async()=>({code:0,data:{ok:true,next:1,total:2,data:'YQ==',format:'text'}}),()=>true,'copy'))
let events={}, released=0, calls=[], written=''
Object.defineProperty(globalThis,'navigator',{value:{clipboard:{writeText:s=>written=s}}})
const sample='Привет Z13\r\n🖱'
const b=Buffer.from(sample)
const bridge=api.webClipboard({rpc:{async post(path,m){calls.push(m);return {code:0,data:{ok:true,total:b.length,next:b.length,format:'text',data:m.op==='copy'?b.toString('base64'):''}}}},
 on:(el,key,fn)=>{events[key]=fn},live:()=>true,release:()=>released++})
const evt={isTrusted:true,type:'keydown',ctrlKey:true,stopImmediatePropagation(){},preventDefault(){}}
for(const option of [{isTrusted:false},{target:{isContentEditable:true}},{shiftKey:true},{metaKey:true},{altKey:true},{ctrlKey:false}]){
 assert.equal(bridge({...evt,code:'KeyC',...option}),false)
}
assert.equal(bridge({...evt,code:'KeyC'}),true)
await new Promise(r=>setImmediate(r))
assert.equal(written,sample)
const paste={...evt,type:'paste',clipboardData:{getData:()=>sample,files:[]}}
events.paste({...paste,isTrusted:false})
events.paste({...paste,target:{isContentEditable:true}})
assert.equal(calls.length,1)
assert.equal(bridge({...evt,code:'KeyV',preventDefault:()=>assert.fail()}),true)
events.paste(paste)
events.paste(paste)
await new Promise(r=>setImmediate(r))
assert.equal(calls.length,2)
assert.equal(released,2)
assert.equal(Buffer.from(calls[1].data,'base64').toString(),sample)
events.paste(paste)
await new Promise(r=>setImmediate(r))
assert.equal(calls.length,3)
assert.equal(calls[2].op,'paste')
events.copy({...evt,type:'copy'})
await new Promise(r=>setImmediate(r))
assert.equal(calls[3].op,'copy')
let reads=0
navigator.clipboard.readText=async()=>{reads++;return sample}
bridge.menu('paste',{isTrusted:false})
assert.equal(reads,0)
bridge.menu('paste',{isTrusted:true})
await new Promise(r=>setImmediate(r))
assert.equal(reads,1)
assert.equal(calls[4].op,'paste')
bridge.menu('copy',{isTrusted:true})
await new Promise(r=>setImmediate(r))
assert.equal(calls[5].op,'copy')
assert.equal(bridge.history().includes('Привет'),false)
assert.equal(bridge.history().includes(b.toString('base64')),false)
assert.match(bridge.history(),/TID Host/)
for(let i=0;i<20;i++){events.paste(paste);await new Promise(r=>setImmediate(r))}
assert.equal(bridge.history().split('\n').length,48)
const png=new Uint8Array([137,80,78,71,13,10,26,10])
let saved, permitted=true, copied=0, uploaded=0, actions={}
globalThis.ClipboardItem=class{ constructor(parts){this.parts=parts} }
navigator.clipboard.write=async items=>{saved=items[0].parts['image/png']}
navigator.clipboard.read=async()=>[{types:['image/png'],getType:async()=>new Blob([png],{type:'image/png'})}]
const picture=api.webClipboard({rpc:{async post(path,m){
 if(m.op==='copy')copied++
 if(m.op==='paste'){uploaded++;assert.equal(m.data,Buffer.from(png).toString('base64'))}
 return {code:0,data:{ok:true,total:8,next:8,format:'png',data:m.op==='copy'?Buffer.from(png).toString('base64'):''}}
}},on:(el,k,f)=>actions[k]=f,live:()=>permitted,release:()=>{}})
picture.menu('copy',{isTrusted:true})
await new Promise(r=>setImmediate(r))
assert.deepEqual(new Uint8Array(await saved.arrayBuffer()),png)
picture.menu('paste',{isTrusted:true})
await new Promise(r=>setImmediate(r))
permitted=false
picture.menu('paste',{isTrusted:true})
actions.copy({...evt,type:'copy'})
assert.equal(copied,1)
assert.equal(uploaded,1)
permitted=true
picture.menu('copy',{isTrusted:true})
actions.blur()
await new Promise(r=>setImmediate(r))
assert.equal(copied,1)
assert.match(picture.history(),/focus/)
console.log('OK trusted gestures, editable fields, 2 directions, UTF-8, block boundaries, refusal, duplicate paste')
