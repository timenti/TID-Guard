// TID Guard · desktop keyboard. Only mounted with the keyboard permission.
const chromeStyle=document.createElement('style')
chromeStyle.textContent=`
  button.timenti-storage-button, button.tid-combo-row{
    appearance:none;background:transparent;border:none;box-shadow:none;
    color:#d4d4d4;cursor:pointer;border-radius:4px;line-height:inherit}
  button.timenti-storage-button{display:inline-flex;align-items:center;justify-content:center;
    height:30px;width:30px;padding:0}
  button.timenti-storage-button:hover,button.tid-combo-row:hover{
    color:white;background:rgb(64 64 64/.8)}
  button.timenti-storage-button:focus-visible,button.tid-combo-row:focus-visible{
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
  ['Ctrl+Shift+T', 'Вернуть вкладку'], ['F11', 'На весь экран']
]
const aliases = {Win:'MetaLeft', Ctrl:'ControlLeft', Alt:'AltLeft', Shift:'ShiftLeft',
  Del:'Delete', Esc:'Escape', Left:'ArrowLeft', Right:'ArrowRight'}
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

export async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await document.documentElement.requestFullscreen()
  } catch {
    flash('Браузер не разрешил полноэкранный режим')
  }
}

export function desktopKeys({transport, Report, mods, keys, enabled, reset, kind}) {
  const state={locked:false, pending:false, dialog:null, enabled, keys, mods}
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
      flash('Системные сочетания доступны в меню «Клавиатура → Сочетания Windows»')
      return
    }
    const run=++epoch
    state.pending=true
    try {
      await navigator.keyboard.lock()
      if (run!==epoch || disposed || !document.fullscreenElement) {
        if (!active || !document.fullscreenElement) navigator.keyboard.unlock()
        return
      }
      state.locked=true
    } catch {
      if (run===epoch) flash('Захват клавиш недоступен. Используйте «Клавиатура → Сочетания Windows»')
    } finally {
      if (run===epoch) state.pending=false
      state.refresh?.()
    }
  }
  function change() {
    clear()
    reset()
    if (document.fullscreenElement) lock()
    else release()
    state.refresh?.()
  }
  function key(e) {
    if (!document.fullscreenElement || !enabled() || state.dialog || document.hidden) return
    const code=({OSLeft:'MetaLeft',OSRight:'MetaRight'})[e.code] || e.code
    const down=e.type==='keydown'
    if ((local(e) || e.isComposing || e.keyCode===229) && (down || !held.has(code))) return
    if (!Object.hasOwn(keys,code) && !Object.hasOwn(mods,code)) return
    e.preventDefault()
    e.stopImmediatePropagation()
    if (down) {
      if (held.has(code) || e.repeat || !transport.isConnected) return
      if (!Object.hasOwn(mods,code) && report.getPressedKeyCount()>=6) return
      held.add(code)
      send(report.keyDown(code))
    } else {
      if (!held.delete(code)) return
      // Some platforms omit keyup for the key used together with Meta.
      if (code==='MetaLeft' || code==='MetaRight') {
        for (const k of held) if (!Object.hasOwn(mods,k)) {
          held.delete(k)
          report.keyUp(k)
        }
      }
      send(report.keyUp(code))
    }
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
  on(document,'fullscreenchange',change)
  on(window,'keydown',key,true)
  on(window,'keyup',key,true)
  on(window,'blur',()=>clear())
  on(window,'pagehide',()=>{clear();release()})
  on(document,'focusin',e=>{if(local(e)){clear();reset()}})
  on(document,'visibilitychange',()=>{if(document.hidden)clear()})
  const offClose=transport.onClose(()=>{clear();state.dialog?.close()})
  const offOpen=transport.onOpen(()=>{if(needsRelease)clear()})
  active=Object.assign(state,{lock,chord,clear,reset})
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

export function showWindowsKeys() {
  const s=active
  if (!s || s.dialog || !s.enabled()) return
  s.clear()
  s.reset()
  const dlg=document.createElement('dialog')
  dlg.className='tid-windows'
  dlg.setAttribute('aria-label','Сочетания Windows')
  s.dialog=dlg
  function add(parent,tag,text='',cls='') {
    const node=document.createElement(tag)
    node.textContent=text
    node.className=cls
    parent.append(node)
    return node
  }
  function button(parent,text,action,cls='') {
    const btn=add(parent,'button',text,cls)
    btn.type='button'
    btn.onclick=action
    return btn
  }
  add(dlg,'style',`
    .tid-windows{box-sizing:border-box;color-scheme:dark;position:fixed;inset:0;margin:auto;padding:0;
      width:min(500px,94vw);max-width:94vw;max-height:min(690px,91dvh);background:#202020;color:#e5e5e5;
      font:14px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;border:none;border-radius:8px;box-shadow:0 8px 26px #0007;overflow:auto;overscroll-behavior:contain}
    .tid-windows::backdrop{background:#0006}
    .tid-windows header,.tid-windows footer,.tid-windows .bar{display:flex;align-items:center;gap:8px;justify-content:space-between}
    .tid-windows header,.tid-windows footer{padding:10px 14px;background:#202020;position:sticky;z-index:1}
    .tid-windows header{top:0;border-bottom:1px solid #333}
    .tid-windows footer{bottom:0;border-top:1px solid #333;flex-wrap:wrap}
    .tid-windows h2{color:#f5f5f5;font:600 16px/1.4 "Segoe UI",sans-serif;margin:0}
    .tid-windows button,.tid-windows select{font:inherit;min-height:30px;padding:5px 9px;color:#d4d4d4;
      border-radius:4px;border:0;background:transparent;cursor:pointer}
    .tid-windows select,.tid-windows option,.tid-windows .mods button,.tid-windows .picked button{background:#2b2b2b}
    .tid-windows button:hover,.tid-windows .mods button:hover,.tid-windows .picked button:hover{background:#404040cc;color:white}
    .tid-windows button:focus-visible,.tid-windows select:focus-visible{outline:2px solid #fff;outline-offset:1px}
    .tid-windows :disabled{opacity:.42;cursor:default}
    .tid-windows .grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:3px 6px}
    .tid-windows .grid button{text-align:left;overflow-wrap:anywhere;padding:6px 9px}
    .tid-windows .mods{grid-template-columns:repeat(4,1fr);margin:4px 0 10px;gap:4px}
    .tid-windows .mods button{text-align:center;padding:5px 3px}
    .tid-windows .primary,.tid-windows .mods [aria-pressed=true]{background:#444;color:white;font-weight:600}
    .tid-windows .mods [aria-pressed=true]{box-shadow:inset 0 -2px #e5e5e5}
    .tid-windows small{display:block;color:#aaa;font-size:12px;margin-top:2px}
    .tid-windows .wrap{padding:10px 12px}
    .tid-windows .picked{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px}
    .tid-windows select{flex:1;min-width:0;width:100%}
    .tid-windows .line{flex:1;min-width:120px;overflow-wrap:anywhere}
    .tid-windows .title{margin:10px 0 3px;padding:10px 9px 3px;color:#aaa;font-size:12px;border-top:1px solid #333}
    @media(pointer:coarse){.tid-windows button,.tid-windows select{min-height:42px}}
    @media(max-width:440px){.tid-windows .wrap{padding:12px}.tid-windows .grid button{font-size:12px}}
  `)
  const header=add(dlg,'header'), title=add(header,'div')
  add(title,'h2','Сочетания Windows')
  const status=add(title,'small')
  button(header,'Закрыть',()=>dlg.close())
  const wrap=add(dlg,'div','','wrap')
  const retry=button(wrap,'Разрешить захват клавиш',()=>{dlg.close();s.lock()})
  s.refresh=()=>{
    status.textContent=!document.fullscreenElement?'Захват клавиш доступен на весь экран':
      s.locked?'Захват клавиш включён':s.pending?'Ожидание разрешения':'Ограниченный захват клавиш'
    retry.hidden=!document.fullscreenElement || s.locked || s.pending || !navigator.keyboard?.lock
  }
  s.refresh()
  const selected=new Set(), modButtons=new Map()
  const mods=add(wrap,'div','','grid mods')
  for (const k of Object.keys(s.mods)) {
    const btn=button(mods,label(k),()=>{if(!selected.delete(k))selected.add(k);render()})
    btn.title=k.endsWith('Right')?'Правая клавиша':'Левая клавиша'
    modButtons.set(k,btn)
  }
  const row=add(wrap,'div','','bar')
  const picker=add(row,'select')
  picker.setAttribute('aria-label','Добавить клавишу')
  add(picker,'option','Добавить клавишу…').value=''
  for (const code of Object.keys(s.keys)) add(picker,'option',label(code)).value=code
  picker.onchange=()=>{
    if (picker.value) selected.add(picker.value)
    picker.value=''
    render()
  }
  button(row,'Сбросить',()=>{selected.clear();render()})
  const picked=add(wrap,'div','','picked')
  add(wrap,'div','Быстрая отправка','title')
  const grid=add(wrap,'div','','grid')
  const footer=add(dlg,'footer')
  const line=add(footer,'div','','line')
  line.setAttribute('role','status')
  const submit=button(footer,'Отправить',()=>run([...selected]),'primary')
  function render() {
    picked.replaceChildren()
    const base=[...selected].filter(k=>!modButtons.has(k))
    for (const [k,b] of modButtons) b.setAttribute('aria-pressed',String(selected.has(k)))
    for (const k of base) button(picked,label(k)+' ×',()=>{selected.delete(k);render()})
    picker.disabled=base.length>=6
    line.textContent=[...selected].map(label).join(' + ') || 'Выберите сочетание'
    submit.disabled=!selected.size
  }
  function run(codes) {
    if (s.chord(codes)) dlg.close()
    else line.textContent='Не удалось отправить. Проверьте подключение.'
  }
  for (const [combo,hint] of presets) {
    const btn=button(grid,combo.replaceAll('+',' + '),()=>run(combo.split('+').map(resolve)))
    add(btn,'small',hint)
  }
  render()
  dlg.addEventListener('close',()=>{
    s.dialog=null
    s.refresh=null
    dlg.remove()
  },{once:true})
  document.body.append(dlg)
  dlg.showModal()
}
