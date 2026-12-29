// TID Guard · local desktop controls and permission-scoped keyboard.
const chromeStyle=document.createElement('style')
chromeStyle.textContent=`
  .tid-controls{pointer-events:auto;cursor:default}
  .tid-bar-trigger{position:absolute;inset:-10px 0 0;pointer-events:auto}
  .tid-controls .tid-controls-strip{max-width:calc(100vw - 12px);overflow-x:auto;scrollbar-width:none;
    transition:opacity .12s!important}
  .tid-controls .tid-bar-hidden{opacity:0;pointer-events:none}
  .tid-controls:hover .tid-controls-strip,
  .tid-controls:has([aria-expanded=true].tid-windows-btn) .tid-controls-strip{
    opacity:1;pointer-events:auto;transition:none!important}
  .tid-controls-strip>*{flex-shrink:0}
  .tid-windows-btn[aria-expanded=true]{background:#404040cc!important;color:white!important}
  button.timenti-storage-button{
    appearance:none;background:transparent;border:none;box-shadow:none;
    color:#d4d4d4;cursor:pointer;border-radius:4px;line-height:inherit}
  button.timenti-storage-button{display:inline-flex;align-items:center;justify-content:center;
    height:30px;width:30px;padding:0}
  button.timenti-storage-button:hover{
    color:white;background:rgb(64 64 64/.8)}
  button.timenti-storage-button:focus-visible{
    outline:1px solid #d4d4d4;outline-offset:-1px}`
document.head.append(chromeStyle)
const presets = [
  ['Ctrl+Alt+Del', 'Экран безопасности'], ['Alt+Tab', 'Сменить окно'],
  ['Win+Tab', 'Обзор задач'], ['Ctrl+Shift+Esc', 'Диспетчер задач'],
  ['Win+L', 'Заблокировать ПК'], ['Alt+F4', 'Закрыть окно'],
  ['Win+D', 'Рабочий стол'], ['Win+E', 'Проводник'],
  ['Win+R', 'Выполнить'], ['Win+I', 'Параметры'],
  ['Win+Shift+S', 'Снимок области'], ['PrintScreen', 'Снимок экрана'],
  ['Win+Space', 'Смена раскладки'], ['Win+V', 'Буфер обмена'],
  ['Win+Ctrl+Left', 'Стол слева'], ['Win+Ctrl+Right', 'Стол справа'],
  ['Win+Shift+Left', 'На левый монитор'], ['Win+Shift+Right', 'На правый монитор'],
  ['Ctrl+W', 'Закрыть вкладку'], ['Ctrl+T', 'Новая вкладка'],
  ['Ctrl+Shift+T', 'Вернуть вкладку'], ['F11', 'На весь экран'],
  ['Ctrl+C','Копировать'], ['Ctrl+V','Вставить'],
  ['Win+Left','Окно слева'], ['Win+Right','Окно справа'],
  ['Win+Up','Развернуть'], ['Win+Down','Свернуть'], ['Esc','Отправить Esc']
]
const aliases = {Win:'MetaLeft', Ctrl:'ControlLeft', Alt:'AltLeft', Shift:'ShiftLeft',
  Del:'Delete', Esc:'Escape', Left:'ArrowLeft', Right:'ArrowRight',Up:'ArrowUp',Down:'ArrowDown'}
const resolve = key => aliases[key] || (/^[A-Z]$/.test(key) ? 'Key'+key : key)
const label = key => Object.keys(aliases).find(k=>aliases[k]===key) ||
  key.replace(/^Key|^Digit/,'').replace(/^(Control|Meta|Shift|Alt)Right$/, (_,n)=>
    ({Control:'Ctrl',Meta:'Win',Shift:'Shift',Alt:'Alt'})[n]+' пр.')
const local = e => e.target?.isContentEditable || e.target?.closest?.(
  'input,textarea,select,[role="textbox"],[role="dialog"],dialog,[contenteditable="true"]')
let active
function flash(message) {
  const box=document.createElement('div')
  box.setAttribute('role','status')
  box.style.cssText='position:fixed;z-index:2147483647;left:50%;bottom:6%;transform:translateX(-50%);background:#19191bf5;color:#eee;border:1px solid #444;border-radius:14px;padding:12px 18px;font:14px/1.45 system-ui;pointer-events:none;width:max-content;max-width:85vw'
  box.textContent=message
  document.body.append(box)
  setTimeout(()=>box.remove(),4200)
}

const fallbackKeys={F8:8,F9:4}
const pref='tid.keyboard.f8f9'
function readPref(){
  try{return localStorage.getItem(pref)==='on'}catch{return false}
}
const systemKeys=['ControlLeft','ControlRight','ShiftLeft','ShiftRight','AltLeft','AltRight','MetaLeft','MetaRight',
  'Tab','Space','Enter','Backspace','Delete','Insert','Home','End','PageUp','PageDown','CapsLock','ContextMenu',
  'ArrowLeft','ArrowUp','ArrowDown','ArrowRight','Backquote','Minus','Equal','BracketLeft','BracketRight',
  'Backslash','Semicolon','Quote','Comma','Period','Slash','PrintScreen','Pause','ScrollLock','NumLock',
  ...Array.from('ABCDEFGHIJKLMNOPQRSTUVWXYZ',c=>'Key'+c),
  ...Array.from('0123456789',c=>'Digit'+c),
  ...Array.from({length:24},(_,i)=>'F'+(i+1))]
// Keep Escape available to the browser even when the page cannot process events.
function releasePointer(){
  if(document.pointerLockElement)document.exitPointerLock?.()
}
async function leave(){
  active?.clear()
  active?.reset()
  active?.release()
  releasePointer()
  if(document.fullscreenElement) {
    try{await document.exitFullscreen()}catch{
      if(document.fullscreenElement)flash('Захват снят. Нажмите Esc для выхода.')
    }
  }
}

// Mounted independently of keyboard permission, including for view-only guests.
export function desktopPointer(resetMouse, restoreBar) {
  const life=new AbortController()
  const capture={capture:true,signal:life.signal}
  let paused=false, wasFull=!!document.fullscreenElement
  function free() {
    releasePointer()
    resetMouse()
    if(paused)return
    paused=true
    flash('Мышь свободна. Для управления нажмите на видео.')
  }
  function change() {
    const full=!!document.fullscreenElement
    if(wasFull&&!full)free()
    wasFull=full
  }
  function rescue(e) {
    if((e.code==='Escape'||e.key==='Escape')&&e.type==='keydown'&&
        !(e.ctrlKey||e.altKey||e.shiftKey||e.metaKey)&&document.fullscreenElement){
      e.stopImmediatePropagation()
      active?.dialog?.close()
      void leave()
      return
    }
    if(e.code!=='Home'||!e.ctrlKey||!e.altKey||e.shiftKey||e.metaKey)return
    e.preventDefault()
    e.stopImmediatePropagation()
    if(e.type==='keyup'||e.repeat)return
    free()
    active?.dialog?.close()
    void leave()
    restoreBar()
  }
  function gate(e) {
    if(!paused||!e.target?.closest?.('#screen'))return
    if(e.type==='mousedown'){paused=false;return}
    e.stopImmediatePropagation()
    if(e.type==='wheel')e.preventDefault()
  }
  document.addEventListener('fullscreenchange',change,capture)
  document.addEventListener('pointerlockchange',releasePointer,capture)
  window.addEventListener('keydown',rescue,capture)
  window.addEventListener('keyup',rescue,capture)
  for(const name of ['mousemove','mousedown','wheel'])
    window.addEventListener(name,gate,{...capture,passive:name!=='wheel'})
  return ()=>{life.abort();releasePointer()}
}

export async function toggleFullscreen() {
  if(document.fullscreenElement)return leave()
  try{await document.documentElement.requestFullscreen()}
  catch{flash('Браузер не разрешил полноэкранный режим')}
}

// Native browser paste events supply data for this action only. Never read the
// client clipboard in the background. Keep local form fields and dialogs local.
const clipBlock=384*1024, clipLimit=8*1024*1024
async function transferClipboard(post, current, op, bytes, format) {
  const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')
  let total=bytes?.length, offset=0
  if(op==='paste' && (!total || total>clipLimit))throw Error()
  do {
    if(!current())throw Error()
    const msg={op,id,offset}
    if(op==='paste'){
      const chunk=bytes.subarray(offset,offset+clipBlock)
      let raw=''
      for(let i=0;i<chunk.length;i+=16384)raw+=String.fromCharCode(...chunk.subarray(i,i+16384))
      Object.assign(msg,{format,total,data:btoa(raw)})
    }
    const result=await post('/guard/clipboard',msg)
    if(!current() || result?.code!==0 || result.data?.ok!==true)throw Error()
    const v=result.data
    if(!Number.isInteger(v.total) || v.total<=offset || v.total>clipLimit ||
       !['text','png'].includes(v.format) || v.next!==Math.min(offset+clipBlock,v.total))throw Error()
    if(!bytes){total=v.total;format=v.format;bytes=new Uint8Array(total)}
    if(total!==v.total || format!==v.format)throw Error()
    if(op==='copy'){
      const chunk=atob(v.data)
      if(chunk.length!==v.next-offset)throw Error()
      for(let i=0;i<chunk.length;i++)bytes[offset+i]=chunk.charCodeAt(i)
    }
    offset=v.next
  } while(offset<total)
  return {bytes,format}
}
// No clipboard content, keys, file names, URLs, exception messages or account IDs in diagnostics.
// The journal lives in this desktop tab only and is discarded on exit.
function webClipboard({rpc,on,live,release}){
  let pending=false, epoch=0, armed=0
  const log=[]
  const stop=()=>{epoch++;armed=0}
  const record=(op,stage,start,format,size)=>{
    const stamp=new Date().toISOString().slice(11,23)
    const info=['png','text'].includes(format)&&Number.isSafeInteger(size)?' '+format+' '+size+' Б':''
    log.push(stamp+' '+(op==='copy'?'ПК → браузер':'Браузер → ПК')+' · '+stage+info+' · '+Math.round(performance.now()-start)+' мс')
    if(log.length>48)log.shift()
  }
  const reasons={
    busy:'Предыдущий обмен ещё не завершён',input:'Браузер не передал данные',focus:'Окно потеряло фокус',
    denied:'Нет доступа к управлению экраном',agent:'TID Host не подтвердил операцию',
    host:'Не подтверждена привязка TID Host',network:'Нет ответа Guard',unavailable:'Нет связи с TID Host',
    large:'Размер превышает 8 МБ',format:'Нужен текст или PNG. Для файлов используйте «Хранилище»',
    write:'Браузер не разрешил запись',read:'Браузер не разрешил чтение',encoding:'Неверный формат ответа',
    wait:'Браузер не передал вставку',unsupported:'Браузер не поддерживает эту операцию'
  }
  const fail=(op,code,start)=>{
    record(op,code,start)
    if(live())flash((reasons[code]||reasons.network)+' · '+code)
  }
  const run=async(op,get,via)=>{
    const start=performance.now()
    if(pending){fail(op,'busy',start);return}
    pending=true
    const serial=epoch
    const active=()=>serial===epoch && live()
    let stage='read'
    record(op,via,start)
    try{
      const data=await get()
      if(!active()){record(op,'focus',start);return}
      if(op==='paste' && !data?.bytes?.length){fail(op,'format',start);return}
      if(data?.bytes?.length>clipLimit){fail(op,'large',start);return}
      stage='network'
      record(op,'Guard',start,data?.format,data?.bytes?.length)
      const post=async(path,m)=>{
        try{
          const reply=await rpc.post(path,m)
          stage=reply?.code===0?'encoding':'agent'
          return reply
        }catch(e){
          const status=e?.response?.status
          stage=({403:'denied',409:'agent',413:'large',502:'unavailable',503:'unavailable'})[status]||'network'
          throw Error()
        }
      }
      const {format,bytes}=await transferClipboard(post,active,op,data?.bytes,data?.format)
      if(!active()){record(op,'focus',start);return}
      record(op,'TID Host',start,format,bytes.length)
      if(op==='copy'){
        stage='write'
        if(format==='text')await navigator.clipboard.writeText(new TextDecoder('utf-8',{fatal:true}).decode(bytes))
        else await navigator.clipboard.write([new ClipboardItem({'image/png':new Blob([bytes],{type:'image/png'})})])
      }
      record(op,op==='copy'?'записано':'Ctrl+V отправлен',start)
    }catch{
      if(active())fail(op,stage,start)
      else record(op,'focus',start)
    } finally {pending=false}
  }
  const textData=value=>{
    if(!value || value.includes('\0'))return null
    if(value.length>clipLimit)return {bytes:{length:clipLimit+1}}
    return {format:'text',bytes:new TextEncoder().encode(value)}
  }
  const pngData=async file=>{
    if(file?.type!=='image/png')return null
    if(file.size>clipLimit)return {bytes:{length:file.size}}
    return {format:'png',bytes:new Uint8Array(await file.arrayBuffer())}
  }
  function keyboardTarget(e){
    return !!(e.isTrusted && live() && !local(e) && !e.isComposing)
  }
  function copy(via){
    if(!navigator.clipboard?.writeText){fail('copy','unsupported',performance.now());return}
    void run('copy',()=>null,via)
  }
  on(window,'blur',stop)
  on(window,'pagehide',stop)
  on(document,'visibilitychange',stop)
  on(window,'copy',e=>{
    if(!keyboardTarget(e) || window.getSelection?.()?.toString())return
    e.preventDefault()
    e.stopImmediatePropagation()
    if(!pending){release();copy('copy')}
  },true)
  on(window,'paste',e=>{
    // A native Paste command may come from the browser menu or an IME, without keydown.
    if(!keyboardTarget(e))return
    const via=armed?'Ctrl+V':'paste'
    const released=!!armed
    armed=0
    e.preventDefault()
    e.stopImmediatePropagation()
    if(pending)return
    if(!released)release()
    const data=e.clipboardData
    if(!data){fail('paste','input',performance.now());return}
    const files=Array.from(data.files||[])
    if(files.length){
      void run('paste',()=>files.length===1?pngData(files[0]):null,via)
    }else{
      const text=data.getData('text/plain')
      void run('paste',()=>textData(text),via)
    }
  },true)
  function key(e){
    if(!rpc || e.type!=='keydown' || !e.ctrlKey || e.shiftKey || e.altKey || e.metaKey ||
        !['KeyC','KeyV'].includes(e.code) || !keyboardTarget(e))return false
    e.stopImmediatePropagation()
    if(e.repeat || pending){e.preventDefault();return true}
    release()
    if(e.code==='KeyC'){
      e.preventDefault()
      copy('Ctrl+C')
    }else{
      const deadline=armed=performance.now()
      setTimeout(()=>{if(armed===deadline){armed=0;if(live())fail('paste','wait',deadline)}},1400)
    }
    return true
  }
  key.history=()=>log.join('\n')
  // Only an explicit, trusted press of the clipboard button may request a browser read.
  key.menu=(op,click)=>{
    if(!click.isTrusted || !live() || pending || !['copy','paste'].includes(op))return
    release()
    if(op==='copy'){copy('меню');return}
    void run('paste',async()=>{
      if(!navigator.clipboard?.read)return textData(await navigator.clipboard.readText())
      const items=await navigator.clipboard.read()
      if(items.length!==1)return null
      const item=items[0]
      if(item.types.includes('image/png'))return pngData(await item.getType('image/png'))
      if(item.types.includes('text/plain'))return textData(await (await item.getType('text/plain')).text())
      return null
    },'меню')
  }
  return key
}

export function desktopKeys({transport, rpc, Report, mods, keys, enabled, reset, kind}) {
  const state={locked:false, pending:false, alternates:readPref(), dialog:null, enabled, keys, mods}
  let epoch=0, disposed=false, needsRelease=false
  const report=new Report(), held=new Set()
  const send=bytes=>transport.send(new Uint8Array([kind,...bytes]))
  function clear() {
    if (held.size || needsRelease) needsRelease=!send(report.reset())
    held.clear()
  }
  function release() {
    epoch++
    if (state.locked || state.pending) navigator.keyboard?.unlock?.()
    state.locked=state.pending=false
  }
  async function lock() {
    if (disposed || !document.fullscreenElement || state.locked || state.pending) return
    if (!navigator.keyboard?.lock) {
      flash('Системные сочетания доступны по кнопке «Сочетания Windows»')
      return
    }
    const run=++epoch
    state.pending=true
    try {
      await navigator.keyboard.lock(systemKeys)
      if (run!==epoch || disposed || !document.fullscreenElement) {
        if (!active || !document.fullscreenElement) navigator.keyboard.unlock()
        return
      }
      state.locked=true
    } catch {
      if (run===epoch) flash('Захват клавиш недоступен. Используйте «Сочетания Windows»')
    } finally {
      if (run===epoch) state.pending=false
      state.refresh?.()
    }
  }
  function change() {
    clear()
    reset()
    if (document.fullscreenElement) lock()
    else { release();releasePointer();state.dialog?.close() }
    state.refresh?.()
  }
  function key(e) {
    if(bridge(e))return
    const down=e.type==='keydown'
    const plainEscape=(e.code==='Escape'||e.key==='Escape') &&
      !(e.altKey||e.shiftKey||e.ctrlKey||e.metaKey)
    if(plainEscape && down && (state.dialog||document.fullscreenElement||document.pointerLockElement)){
      if(state.dialog)state.dialog.close()
      if(document.fullscreenElement||document.pointerLockElement)void leave()
      e.stopImmediatePropagation()
      return
    }
    if (!document.fullscreenElement || !enabled() || document.hidden) return
    const code=({OSLeft:'MetaLeft',OSRight:'MetaRight'})[e.code] || e.code
    if(state.dialog && down && !e.target?.closest?.('input,textarea,select') &&
       (e.ctrlKey||e.altKey||e.metaKey||['MetaLeft','MetaRight','AltLeft','AltRight','ControlLeft','ControlRight'].includes(code)||
        (state.alternates&&fallbackKeys[code])))state.dialog.close()
    if (state.dialog || (((!e.target?.closest || e.target.isConnected!==false) && local(e) || e.isComposing || e.keyCode===229) && (down || !held.has(code)))) return
    if (!Object.hasOwn(keys,code) && !Object.hasOwn(mods,code)) return
    e.preventDefault()
    e.stopImmediatePropagation()
    const proxy=state.alternates && Object.hasOwn(fallbackKeys,code)
    if (down) {
      if (held.has(code) || e.repeat || !transport.isConnected) return
      if (!proxy && !Object.hasOwn(mods,code) && report.getPressedKeyCount()>=6) return
      held.add(code)
      if(!proxy)report.keyDown(code)
    } else {
      if (!held.delete(code)) return
      if(!proxy)report.keyUp(code)
      if (code==='MetaLeft' || code==='MetaRight' || (proxy&&code==='F8')) {
        for (const k of held) if (!Object.hasOwn(mods,k) && !(state.alternates && fallbackKeys[k])) {
          held.delete(k)
          report.keyUp(k)
        }
      }
    }
    const bytes=report.buildReport()
    if (state.alternates) for(const k of held)bytes[0]|=fallbackKeys[k]||0
    // A modifier may already be down when the browser regains focus.
    // Infer it for this stroke only, keeping left/right codes when available.
    if(down&&!proxy&&!Object.hasOwn(mods,code)){
      for(const [flag,mask] of [['ctrlKey',1],['shiftKey',2],['altKey',4],['metaKey',8]])
        if(e[flag] && !(bytes[0]&(mask*17)))bytes[0]|=mask
    }
    if(!send(bytes))needsRelease=true
  }
  function chord(codes) {
    if (!enabled() || !transport.isConnected || disposed || document.hidden) return false
    if (!codes.length || codes.some(k=>!Object.hasOwn(mods,k) && !Object.hasOwn(keys,k)) ||
        codes.filter(k=>!Object.hasOwn(mods,k)).length>6) return false
    clear()
    const out=new Report()
    let last
    for (const k of codes) last=out.keyDown(k)
    // An atomic HID chord prevents a stray Win press or intermediate shortcut.
    const sent=send(last)
    needsRelease=!send(out.reset())
    return !needsRelease && sent
  }
  const listen=new AbortController()
  const on=(el,event,handler,capture=false)=>el.addEventListener(event,handler,{capture,signal:listen.signal})
  const bridge=rpc ? webClipboard({rpc,on,release:()=>{clear();reset()},
    live:()=>!disposed && !state.dialog && enabled() && transport.isConnected && !document.hidden &&
      document.hasFocus() && !local({target:document.activeElement})}) : ()=>false
  on(document,'fullscreenchange',change)
  on(window,'keydown',key,true)
  on(window,'keyup',key,true)
  on(window,'blur',()=>clear())
  on(window,'pagehide',()=>{clear();release()})
  on(document,'focusin',e=>{if(local(e)){clear();reset()}})
  on(document,'visibilitychange',()=>{if(document.hidden)clear()})
  const offClose=transport.onClose(()=>{clear();state.dialog?.close()})
  const offOpen=transport.onOpen(()=>{if(needsRelease)clear()})
  active=Object.assign(state,{lock,chord,clear,reset,release,bridge})
  if (document.fullscreenElement) lock()
  return ()=>{
    disposed=true
    listen.abort()
    offClose()
    offOpen()
    clear()
    release()
    state.dialog?.close()
    if (active===state) active=null
  }
}
export function localKeys(e) {
  return !!(active?.dialog || document.fullscreenElement || local(e))
}

export function showWindowsKeys(event) {
  const s=active
  if(!s || !s.enabled())return
  if(s.dialog){s.dialog.close();return}
  s.clear()
  s.reset()
  releasePointer()
  const anchor=event.currentTarget
  const dlg=document.createElement('dialog')
  dlg.className='tid-windows'
  dlg.setAttribute('aria-label','Сочетания Windows')
  anchor.setAttribute('aria-expanded','true')
  s.dialog=dlg
  function add(parent,tag,text='',cls=''){
    const el=document.createElement(tag)
    el.className=cls
    el.textContent=text
    parent.append(el)
    return el
  }
  function button(parent,text,action,cls=''){
    const el=add(parent,'button',text,cls)
    el.type='button'
    el.onclick=action
    return el
  }
  add(dlg,'style',`
    .tid-windows{color-scheme:dark;box-sizing:border-box;position:fixed;inset:auto;z-index:2000;margin:0;
      width:min(402px,calc(100vw - 16px));max-width:none;overflow:auto;overscroll-behavior:contain;
      border-radius:12px;border:1px solid #ffffff12;background:#202020;color:#eee;padding:0;
      font:14px/1.35 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
      box-shadow:0 12px 40px #0006,0 2px 6px #0004;scrollbar-width:thin}
    .tid-windows *{box-sizing:border-box}
    .tid-windows header,.tid-windows .bar,.tid-windows footer,.tid-windows .entry{display:flex;align-items:center;justify-content:space-between;gap:8px}
    .tid-windows header{padding:14px 14px 12px 17px}
    .tid-windows h2{color:#fafafa;font:600 16px/1.4 "Segoe UI",sans-serif;letter-spacing:-.25px;margin:0}
    .tid-windows button,.tid-windows select{font:inherit;appearance:none;color:#ddd;cursor:pointer;background:transparent;
      border:0;border-radius:5px;min-height:31px;padding:5px 8px;line-height:1.35}
    .tid-windows button:hover,.tid-windows select:hover{background:#404040cc;color:white}
    .tid-windows :focus-visible{outline:1px solid #ccc;outline-offset:-1px}
    .tid-windows .dismiss{font:22px/1 system-ui;height:32px;width:32px;color:#ccc;padding:0}
    .tid-windows .tabs{display:flex;background:#141414;padding:3px;border-radius:8px;gap:2px;margin:0 11px 8px}
    .tid-windows .tabs button{padding:4px;flex:1;font-size:13px;font-weight:500;min-height:28px;color:#bbb}
    .tid-windows .tabs button[aria-pressed=true],.tid-windows .mods [aria-pressed=true]{background:#404040;color:#fff;box-shadow:0 1px 3px #0004}
    .tid-windows .view{padding:0 9px 8px}
    .tid-windows .entry{width:100%;text-align:left;padding:7px 8px;min-height:38px;font-size:13px}
    .tid-windows .chord,.tid-windows .picked{display:flex;gap:4px;align-items:center;flex-wrap:wrap;justify-content:flex-end}
    .tid-windows kbd,.tid-windows .picked button{border:1px solid #ffffff13;border-bottom-color:#ffffff20;
      background:#303030;border-radius:5px;padding:3px 6px;min-width:24px;
      text-align:center;color:#eee;font:500 12px/1.25 "Segoe UI",sans-serif}
    .tid-windows .mods{display:grid;grid-template-columns:repeat(4,1fr);gap:4px;margin:10px 0}
    .tid-windows .mods button,.tid-windows select{background:#2b2b2b}
    .tid-windows .mods button:hover{background:#444}
    .tid-windows .picked{justify-content:flex-start;padding:8px 0}
    .tid-windows .picked button{min-height:28px}
    .tid-windows select{flex:1;min-width:0;width:100%;appearance:auto;font-size:13px}
    .tid-windows .main-action{background:#e5e5e5;color:#181818;font-weight:600;width:100%;min-height:34px}
    .tid-windows .main-action:hover{background:white;color:black}
    .tid-windows :disabled{opacity:.42;cursor:default}
    .tid-windows small{display:block;color:#a8a8a8;font-size:12px;margin-top:3px}
    .tid-windows .retry{font-size:12px;background:#303030;margin:0 12px 10px}
    .tid-windows footer{border-top:1px solid #ffffff14;padding:9px 11px}
    .tid-windows .switch{display:flex;align-items:center;justify-content:space-between;width:100%;font-size:13px;text-align:left;gap:8px}
    .tid-windows .switch i{border-radius:14px;background:#494949;display:block;width:32px;height:19px;padding:3px;flex:none}
    .tid-windows .switch i:after{content:'';display:block;width:13px;height:13px;background:#eee;border-radius:50%}
    .tid-windows .switch[aria-checked=true] i{background:#eee}
    .tid-windows .switch[aria-checked=true] i:after{transform:translateX(13px);background:#222}
    @media(pointer:coarse){.tid-windows button,.tid-windows select,.tid-windows .entry{min-height:40px}}
  `)
  const header=add(dlg,'header'),title=add(header,'div')
  add(title,'h2','Сочетания Windows')
  const status=add(title,'small')
  status.setAttribute('role','status')
  button(header,'×',()=>dlg.close(),'dismiss').setAttribute('aria-label','Закрыть')
  const retry=button(dlg,'Разрешить захват клавиш',()=>s.lock(),'retry')
  const tabs=add(dlg,'div','','tabs')
  const view=add(dlg,'div','','view')
  const footer=add(dlg,'footer')
  if(s.bridge?.history){
    footer.style.cssText='display:grid;grid-template-columns:minmax(0,1fr)'
    const audit=add(footer,'details')
    audit.style.cssText='width:100%;font-size:12px;cursor:pointer;color:#bbb;padding:4px 8px'
    add(audit,'summary','Буфер обмена · R23')
    const lines=add(audit,'pre')
    lines.style.cssText='max-height:142px;overflow:auto;white-space:pre-wrap;font:11px/1.5 monospace;user-select:text'
    audit.ontoggle=()=>{
      if(audit.open){lines.textContent=s.bridge.history()||'Операций пока нет';lines.scrollTop=lines.scrollHeight;place()}
    }
  }
  const alternate=button(footer,'',()=>{
    s.clear()
    s.alternates=!s.alternates
    try{localStorage.setItem(pref,s.alternates?'on':'off')}catch{}
    s.refresh()
  },'switch')
  alternate.setAttribute('role','switch')
  const legend=add(alternate,'span','Дублировать Win и Alt')
  add(legend,'small','F8 вместо Win  ·  F9 вместо Alt  ·  На весь экран')
  add(alternate,'i')
  s.refresh=()=>{
    status.textContent=!document.fullscreenElement?'Оконный режим':
      s.locked?'Захват включён  ·  Esc для выхода':s.pending?'Ожидание разрешения':'Ограниченный захват клавиш'
    alternate.setAttribute('aria-checked',String(s.alternates))
    retry.hidden=!document.fullscreenElement||s.locked||s.pending||!navigator.keyboard?.lock
  }
  function run(codes){
    if(s.chord(codes))dlg.close()
    else status.textContent='Не удалось отправить. Проверьте подключение.'
  }
  const groups=[
    ['Частые',[1,2,22,23,3,7,10,0]],
    ['Окна',[24,25,26,27,16,17,14,15,6,5]],
    ['Система',[8,9,12,13,11,4,18,19,20,21,28]],
    ['Свои',[]]
  ]
  const selected=new Set()
  function custom(){
    const mods=add(view,'div','','mods')
    for(const k of Object.keys(s.mods)){
      const btn=button(mods,label(k),()=>{if(!selected.delete(k))selected.add(k);render()})
      btn.title=k.endsWith('Right')?'Правая клавиша':'Левая клавиша'
      btn.setAttribute('aria-pressed',String(selected.has(k)))
    }
    const row=add(view,'div','','bar')
    const picker=add(row,'select')
    picker.setAttribute('aria-label','Добавить клавишу')
    add(picker,'option','Добавить клавишу…').value=''
    for(const code of Object.keys(s.keys))add(picker,'option',label(code)).value=code
    picker.onchange=()=>{if(picker.value)selected.add(picker.value);render()}
    button(row,'Сбросить',()=>{selected.clear();render()})
    const picked=add(view,'div','','picked')
    const base=[...selected].filter(k=>!Object.hasOwn(s.mods,k))
    for(const k of base)button(picked,label(k)+' ×',()=>{selected.delete(k);render()})
    picker.disabled=base.length>=6
    button(view,'Отправить',()=>run([...selected]),'main-action').disabled=!selected.size
  }
  let index=0
  function render(){
    view.replaceChildren()
    Array.from(tabs.children).forEach((el,i)=>el.setAttribute('aria-pressed',String(i===index)))
    if(!groups[index][1].length)custom()
    for(const id of groups[index][1]){
      const [combo,hint]=presets[id]
      const parts=combo.split('+')
      const row=button(view,'',e=>{
        if(s.bridge?.menu && (combo==='Ctrl+C'||combo==='Ctrl+V')){
          if(!e.isTrusted)return
          dlg.close()
          s.bridge.menu(combo==='Ctrl+C'?'copy':'paste',e)
        }else run(parts.map(resolve))
      },'entry')
      add(row,'span',hint)
      const keys=add(row,'span','','chord')
      for(const k of parts)add(keys,'kbd',({Left:'←',Right:'→',Up:'↑',Down:'↓'})[k]||k)
      row.setAttribute('aria-label',hint+' · '+combo)
    }
    place()
  }
  function place(){
    const rect=anchor.getBoundingClientRect()
    const above=rect.top>innerHeight-rect.bottom
    const top=above?8:Math.max(8,rect.bottom+10)
    const bottom=above?Math.max(8,innerHeight-rect.top+10):8
    dlg.style.maxHeight=Math.max(80,innerHeight-top-bottom)+'px'
    dlg.style.top=above?'auto':top+'px'
    dlg.style.bottom=above?bottom+'px':'auto'
    dlg.style.left=Math.max(8,Math.min(innerWidth-dlg.offsetWidth-8,rect.left+(rect.width-dlg.offsetWidth)/2))+'px'
  }
  for(const [i,[name]] of groups.entries())button(tabs,name,()=>{index=i;render()})
  const controller=new AbortController()
  const outside=e=>{
    if(!dlg.contains(e.target)&&!anchor.contains(e.target))dlg.close()
  }
  const finish=()=>{
    controller.abort()
    anchor.setAttribute('aria-expanded','false')
    if(s.dialog===dlg){s.dialog=null;s.refresh=null}
    dlg.remove()
  }
  dlg.addEventListener('close',finish,{once:true})
  const close=dlg.close.bind(dlg)
  dlg.close=()=>{dlg.removeEventListener('close',finish);close();finish()}
  document.addEventListener('pointerdown',outside,{capture:true,signal:controller.signal})
  window.addEventListener('resize',place,{signal:controller.signal})
  document.body.append(dlg)
  s.refresh()
  dlg.show()
  render()
}
