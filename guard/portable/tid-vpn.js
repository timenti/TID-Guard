// The form lives in a separate browsing context. Its paste/keyboard events
// do not reach desktopKeys, the terminal, the video page or clipboard RPCs.
const shield='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2 21 5v6c0 5-4 9-9 11-5-2-9-6-9-11V5z"/><path d="m8 12 3 3 5-6"/></svg>'
const page=`<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>
*{box-sizing:border-box}body{margin:0;color:#f6f6f7;background:#0b0b0d;font:15px/1.35 -apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;color-scheme:dark}
main{padding:21px 22px 18px}button,input{font:inherit;color:inherit}button{border:none;cursor:pointer;background:none;padding:0;min-height:36px;font-weight:600}button:disabled{opacity:.5;cursor:default}
h1{font-size:25px;line-height:34px;margin:0;letter-spacing:-.7px}header,.row,.title,.chip,footer{display:flex;align-items:center;justify-content:space-between}
.title{gap:10px}.title svg{width:26px;height:26px}#close{background:#27272b;border-radius:50%;width:34px;height:34px;min-height:34px;display:grid;place-items:center}
p{color:#aaaab1;font-size:14px;line-height:20px;margin:9px 0 17px}
section{padding:0 15px;background:#1a1a1d;border-radius:16px;margin:0 0 16px}.row{height:48px;gap:7px}.row+.row{border-top:1px solid #323235}.chip{gap:7px;color:#d9d9df}.chip:before{content:"";width:7px;height:7px;border-radius:50%;background:#a6a6af}.chip.live:before{background:#56cd7c}.chip.bad:before{background:#fd877c}
.modes{display:flex;gap:3px;background:#212125;border-radius:12px;padding:4px;margin:6px 0 9px}.modes button{min-width:0;flex:1;border-radius:9px;font-size:14px}.modes button[aria-pressed=true]{background:#49494f;color:white;box-shadow:0 1px 5px #0005}
label{display:block;color:#f5f5f6;font-weight:600;font-size:15px;margin-bottom:7px}.field{margin-top:16px}input{appearance:none;display:block;padding:0 14px;line-height:46px;height:46px;width:100%;border:1px solid #333337;background:#1a1a1e;border-radius:12px;font-size:16px}
input:focus{border-color:#b4b4ba;outline:none}input::placeholder{color:#9999a2;letter-spacing:normal;font-size:14px}input::-ms-reveal{display:none}#code{letter-spacing:5px}
#save{width:100%;color:#0a0a0a;background:#fafafa;font-weight:650;font-size:16px;min-height:48px;border-radius:14px;margin-top:18px}
#note{margin:0 0 4px;min-height:20px}#msg{color:#ff9790;overflow-wrap:anywhere;margin:10px 0 0}#msg:empty{display:none}#msg.ok{color:#7be29c}
footer{margin-top:8px}#remove{color:#ff938e;font-weight:500}#replace{color:#dedee4}small{font-size:13px;color:#aaaab2}
#protocols,#issues{display:block;color:#b9b9be;line-height:1.45;margin:-6px 0 16px}#issues{color:#eac18a}#risk{font-size:13px;font-weight:400;line-height:1.4;margin-top:12px;color:#eac18a}#consent{appearance:auto;width:17px;height:17px;vertical-align:middle;accent-color:#eee;margin:0 6px 0 0}
[hidden]{display:none!important}@media(max-width:375px){main{padding:16px}.modes button{font-size:13px}.row{font-size:14px}}
#enroll{display:flex;align-items:flex-start;gap:10px;font-weight:500;line-height:20px;margin-top:12px}
#device{appearance:auto;flex:none;width:19px;height:19px;margin:1px 0 0;accent-color:#eee;cursor:pointer}
#enroll small{display:block;color:#b9b9be;line-height:18px;margin-top:3px;font-weight:400}
</style>
<main><header><div class="title">${shield}<h1>VPN</h1></div><button id="close" aria-label="Закрыть"><svg width="16" height="16" viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3 3l10 10M13 3 3 13"/></svg></button></header>
<p>Резервное подключение для KVM</p>
<section><div class="row"><span>Подключение</span><span id="route" class="chip">Проверка…</span></div>
<div class="row"><span>Принято серверов</span><span id="count">—</span></div></section>
<small hidden id="protocols"></small><small hidden id="issues"></small>
<label>Режим</label><div class="modes" role="group" aria-label="Режим VPN"><button data-mode="off">Выкл.</button><button data-mode="auto">Авто</button><button data-mode="always">Всегда</button></div>
<p id="note">При сбое связи в сетях, выбранных на KVM.</p>
<div class="field" id="linkrow"><label for="link">Ссылка на подписку</label><input id="link" type="password" maxlength="2048" placeholder="Вставьте HTTPS-ссылку из Happ" autocapitalize="off" autocomplete="off" spellcheck="false" data-1p-ignore data-lpignore="true"><label id="risk" hidden><input type="checkbox" id="consent">Разрешить для этой подписки SOCKS5 с паролем. Сервер получит данные входа SOCKS5 без шифрования, в том числе при обновлениях.</label></div>
<label id="enroll" for="device"><input type="checkbox" id="device" autocomplete="off"><span>Зарегистрировать КВМ (HWID)<small>При импорте и обновлениях провайдер получит постоянный ID КВМ. Это может занять одно место в подписке.</small></span></label>
<div class="field"><label for="code">Код Guard</label><input id="code" type="password" maxlength="6" placeholder="6 цифр из приложения" inputmode="numeric" autocomplete="off" data-1p-ignore data-lpignore="true"></div>
<div id="msg" role="status" aria-live="polite"></div><button id="save" disabled>Сохранить и проверить</button>
<footer hidden><button id="replace">Заменить ссылку</button><button id="remove">Удалить подписку</button></footer></main></html>`
const states={direct:'Напрямую',vpn:'Через VPN',switch:'Запуск VPN',probe:'Проверка…',failed:'Сбой VPN',lost:'Нет связи',unknown:'Нет данных'}
const errors={auth:'Нужен новый код Guard.',invalid:'Нужна обычная HTTPS-ссылка на подписку.',fetch:'Не удалось получить подписку. Проверьте ссылку и сеть.',busy:'Дождитесь завершения проверки.',offline:'Служба VPN недоступна.',locked:'Устройство изолировано.',server:'Не удалось проверить серверы. Сохранённые настройки не изменены.',stale:'Настройки изменились. Откройте окно заново.'}
const refused={
 html:'По ссылке открылась веб-страница. Нужна ссылка на список серверов для приложения.',
 yaml:'Получен файл YAML. Выбери у провайдера подписку в формате ссылок или JSON.',
 json:'Не удалось разобрать JSON. Проверь формат подписки у провайдера.',
 json_shape:'В JSON нет знакомого списка серверов. Выбери экспорт ссылок или профилей Xray.',
 encoding:'Ответ не удалось прочитать как список ссылок, Base64 или JSON.',
 no_records:'Провайдер вернул пустой список. Проверь срок действия подписки.',
 oversize:'В списке больше 2048 записей. Выбери меньшую группу серверов.',
 chain:'В списке есть связанные прокси. Нужны независимые серверы без цепочек.',
 xhttp:'В списке есть XHTTP. Этот транспорт пока не поддерживается. Нужен профиль TCP, WebSocket или gRPC.',
 profile:'В списке есть несовместимые настройки профилей. Попробуй экспорт обычных ссылок.',
 transport:'Транспорт из подписки пока не поддерживается.',
 security:'В списке есть несовместимые параметры защиты. Проверь наличие профилей TLS или REALITY.',
 device_required:'Провайдер требует ID устройства. Отметь «Зарегистрировать КВМ (HWID)» при импорте.',
 device_rejected:'Провайдер не принял ID КВМ. Уточни у провайдера поддержку других приложений.',
 device_limit:'Провайдер сообщил, что лимит устройств исчерпан. Проверь список устройств в личном кабинете.',
 device_local:'Недоступен сохранённый ID КВМ. Регистрация остановлена, новый ID не отправлен.',
 placeholder:'Вместо рабочих серверов пришла служебная запись. Если подписка привязана к устройству, отметь «Зарегистрировать КВМ (HWID)».',
 placeholder_device:'ID КВМ передан. Вместо рабочих серверов получена служебная запись. Проверь статус подписки и доступ для других приложений.',
 no_tls:'В профиле не указана защита TLS или REALITY. Запроси у провайдера защищённый профиль.',
 encryption:'Этот вариант шифрования профиля не поддерживается движком КВМ.',
 unsafe:'Есть профили с отключённой проверкой сертификата или небезопасным шифрованием. Защита сохранена.',
 unsupported:'Ни один профиль не принят. Проверь протокол и транспорт серверов.',
 invalid:'Список получен, но параметры серверов не прошли проверку.',
 socks:'Получены профили SOCKS5 с открытой передачей пароля. Лучше использовать защищённый профиль.'
}
function importMessage(result){
 if(result?.error!=='empty')return Object.hasOwn(errors,result?.error)?errors[result.error]:errors.offline
 const keys=['socks','unsafe','unsupported','invalid']
 const reason=typeof result.reason==='string'&&Object.hasOwn(refused,result.reason)?result.reason:keys.find(k=>result.issues?.[k]>0)
 return refused[reason]||'Ответ получен, но импортировать список не удалось. Проверь формат подписки.'
}
export function vpnButton(Q,Z,client){
 const handle=Z.useRef(null)
 Z.useEffect(()=>()=>handle.current?.close(),[])
 return Q.jsxs('button',{className:'timenti-storage-button',type:'button',title:'Настройки VPN',style:{width:52,gap:4,fontSize:12,fontWeight:600},'aria-haspopup':'dialog',onClick:()=>{if(!handle.current?.open)handle.current=openVpn(client)},children:[Q.jsx('svg',{width:16,height:16,viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',strokeWidth:1.75,children:Q.jsx('path',{d:'M12 2 21 5v6c0 5-4 9-9 11-5-2-9-6-9-11V5z M8 12l3 3 5-6'})}),'VPN']})
}
export function openVpn(client){
 const dialog=document.createElement('dialog'),frame=document.createElement('iframe')
 dialog.setAttribute('aria-label','Настройки VPN')
 dialog.style.cssText='width:min(418px,calc(100vw - 20px));max-width:none;max-height:94dvh;padding:0;border:1px solid #353539;border-radius:24px;overflow:hidden;background:#0b0b0d;box-shadow:0 18px 90px #0009;margin:auto;position:fixed;inset:0'
 frame.title='Настройки VPN';frame.style.cssText='border:0;display:block;width:100%;height:min(610px,92dvh)'
 frame.sandbox='allow-same-origin'
 const abort=new AbortController(),close=()=>dialog.close()
 let resize,interval,wait=false
 dialog.onclose=()=>{abort.abort();resize?.disconnect();clearInterval(interval);frame.remove();dialog.remove()}
 window.addEventListener('pagehide',close,{signal:abort.signal})
 window.addEventListener('hashchange',close,{signal:abort.signal})
 frame.onload=()=>{
   const doc=frame.contentDocument,el=id=>doc.getElementById(id)
   if(!el('save'))return
   let data,mode='auto',remove=false,gen=0
   function linkVisible(on){
     el('linkrow').hidden=!on;el('enroll').hidden=!on
     el('device').checked=false;el('consent').checked=false
   }
   const msg=(s,ok=false)=>{el('msg').textContent=s;el('msg').className=ok?'ok':''}
   const buttons=[...doc.querySelectorAll('[data-mode]')]
   function choose(next){
     if(!['auto','off','always'].includes(next))return
     mode=next
     buttons.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===mode)))
     el('note').textContent={auto:'При сбое связи в сетях, выбранных на KVM.',off:'KVM будет подключаться напрямую.',always:'VPN включится только в выбранных на KVM сетях.'}[mode]
   }
   const names={vless:'VLESS',vmess:'VMess',trojan:'Trojan',socks:'SOCKS5',shadowsocks:'Shadowsocks',hysteria2:'Hysteria 2'}
   function report(d){
     const why={unsupported:'параметры не поддерживаются',unsafe:'небезопасные настройки',invalid:'неверные данные',limit:'сверх лимита 64',socks:'SOCKS5 с открытым паролем'}
     const warnings=Object.entries(d.issues||{}).filter(([k,v])=>why[k]&&v>0).map(([k,v])=>why[k]+' ('+v+')')
     el('issues').textContent=warnings.length?'Пропущено — '+warnings.join(', '):''
     el('issues').hidden=!warnings.length
     el('risk').hidden=!d.issues?.socks
     if(!d.issues?.socks)el('consent').checked=false
   }
   function paint(d,reset){
     el('route').textContent=states[d.route]||states.unknown
     el('route').className='chip '+(['direct','vpn'].includes(d.route)?'live':['failed','lost'].includes(d.route)?'bad':'')
     el('count').textContent=d.count?String(d.count):'Нет подписки'
     el('protocols').textContent=(d.types||[]).map(k=>names[k]).filter(Boolean).join(' · ')
     el('protocols').hidden=!el('protocols').textContent
     if(reset||el('linkrow').hidden)report(d)
     if(!reset)return
     el('consent').checked=false
     data=d;remove=false;choose(d.count?d.mode:'off')
     linkVisible(!d.count);doc.querySelector('footer').hidden=!d.count
     el('replace').textContent='Заменить ссылку';el('remove').textContent='Удалить подписку'
     el('save').textContent=d.count?'Сохранить режим':'Сохранить и проверить'
     el('save').disabled=false
   }
   async function load(){
     if(wait||!dialog.open)return
     const seq=gen
     try{
       const r=await client.get('/guard/portable')
       if(seq!==gen||!dialog.open)return
       if(r.code===0&&r.data?.standby===true&&r.data.mode==='off'){
         data=null;choose('off')
         el('route').textContent='VPN выключен';el('route').className='chip'
         el('count').textContent='—';el('link').value='';el('code').value=''
         linkVisible(false);el('code').parentElement.hidden=true
         doc.querySelector('footer').hidden=true
         for(const b of doc.querySelectorAll('input,button:not(#close)'))b.disabled=true
         el('save').hidden=true
         msg('Модуль установлен. Первое включение выполняется рядом с KVM.')
         clearInterval(interval)
         return
       }
       if(r.code!==0||!r.data||r.data.error||!states[r.data.route])throw Error()
       if(!data)msg('')
       paint(r.data,!data)
     }catch{if(seq!==gen||!dialog.open)return
       data=null;el('save').disabled=true;el('link').value='';el('code').value='';el('device').checked=false
       msg(errors.offline);el('route').textContent=states.unknown;el('route').className='chip'}
   }
   for(const b of buttons)b.onclick=()=>{if(!wait&&!remove)choose(b.dataset.mode)}
   el('close').onclick=close
   el('replace').onclick=()=>{
     if(wait||remove)return
     el('consent').checked=false
     el('link').value='';linkVisible(el('linkrow').hidden);msg('')
     el('replace').textContent=el('linkrow').hidden?'Заменить ссылку':'Отмена'
     el('save').textContent=el('linkrow').hidden?'Сохранить режим':'Сохранить и проверить'
     if(!el('linkrow').hidden)el('link').focus()
   }
   el('remove').onclick=()=>{
     if(wait)return
     if(remove){paint(data,true);msg('');return}
     remove=true;choose('off');el('link').value='';linkVisible(false)
     el('replace').textContent='';el('remove').textContent='Отмена';el('code').value=''
     msg('Подписка и серверы будут удалены. Соединение через VPN прервётся.')
     el('save').textContent='Подтвердить удаление';el('code').focus()
   }
   el('save').onclick=async()=>{
     if(wait||!data)return
     const link=el('linkrow').hidden?'':el('link').value.trim()
     if(!el('linkrow').hidden&&!/^https:\/\/[^\s]+$/i.test(link))return msg(errors.invalid)
     if(!/^\d{6}$/.test(el('code').value))return msg(errors.auth)
     const req={action:remove?'delete':link?'import':'mode',mode,revision:data.revision,code:el('code').value}
     if(link)req.url=link
     if(link&&!el('enroll').hidden&&el('device').checked)req.register_device='confirm'
     el('device').checked=false
     if(link&&!el('risk').hidden&&el('consent').checked)req.plain_socks='confirm'
     el('consent').checked=false
     el('link').value='';el('code').value=''
     wait=true;gen++;msg('Проверка…',true)
     for(const b of doc.querySelectorAll('input,button:not(#close)'))b.disabled=true
     try{
       const r=await client.post('/guard/portable',req)
       if(!dialog.open)return
       if(r.data?.error&&req.action==='import')report(r.data)
       if(r.code!==0||!r.data||r.data.error)return msg(importMessage(r.data))
       paint(r.data,true);msg(req.action==='delete'?'Подписка удалена.':'Настройки сохранены.',true)
     }catch{msg('Ответ не получен. Проверьте состояние подключения.')}
     finally{delete req.url;delete req.code;wait=false;for(const b of doc.querySelectorAll('input,button'))b.disabled=false}
   }
   doc.addEventListener('keydown',e=>{if(e.key==='Escape')close()})
   resize=new ResizeObserver(()=>{frame.style.height='min('+(doc.querySelector('main').offsetHeight+2)+'px,92dvh)'})
   resize.observe(doc.querySelector('main'))
   choose('off');void load();interval=setInterval(load,10000)
 }
 frame.srcdoc=page
 dialog.append(frame);(document.fullscreenElement||document.body).append(dialog);dialog.showModal()
 return dialog
}

