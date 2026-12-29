"""Only reachable on the physical touch panel."""
from functools import partial
import time,threading
from tid_ui import list_focus,header,label,group,rule,put,toggle,WHITE,RED,MUTED,BACK,TOGGLE
from touch_ui import choose_row,confirm
from wifi_link import Wifi,MARK,Unavailable,permitted
from keyboard_ui import edit
from wifi_status import Live,compact,indicators,valid_host,site
from wifi_check import EMPTY
import wifi_reconnect

def grouped(networks,profiles,prior=()):
    # Keep the radio scan (one entry per raw SSID). Disabled profiles are
    # still saved: SELECT_NETWORK disables every other profile temporarily.
    known=frozenset(name for name,enabled in profiles.values())
    ranks={n.raw:i for i,n in enumerate(prior)}
    rows=sorted(networks,key=lambda n:(not n.active,n.raw not in known,
                ranks.get(n.raw,len(prior)),-n.level,n.name.casefold()))
    return rows,known

def network_name(d,ui,x,y,text,width,bold=False):
    # Bound ellipsis before layout so even long SSIDs keep a readable size.
    f=ui.face(17,bold)
    if f.getlength(text)>width:
        end='…'+text[-4:]
        text=text[:-4]
        while text and f.getlength(text+end)>width:text=text[:-1]
        text+=end
    label(d,ui.face,x,y,text,width,18 if bold else 19,bold,WHITE,'m' if bold else 'l')

def listing(ui,data,pos=0,focus=None,enabled=True,channels=EMPTY,known=()):
    im,d=header(ui,'Wi-Fi')
    toggle(im,288,20,enabled)
    buttons=[('back',BACK),('power',TOGGLE)]
    if not data:
        put(im,'scan0',160,85)
        label(d,ui.face,160,139,'Поиск сетей…' if enabled else 'Wi-Fi выключен',290,17,False,MUTED,'m')
    page=data[pos:pos+2]
    if page:
        flags=[n.active or n.raw in known for n in page]
        split=flags.index(False) if flags[0] and not all(flags) else None
        def caption(y,saved):
            label(d,ui.face,16,y,'Известные сети' if saved else 'Другие сети',279,15,True,'#a8a8ae')
        caption(51,flags[0])
        top=61
        sizes=[45,43] if split else [54,54]
        for j,n in enumerate(page):
            if j==split:
                caption(top+10,False)
                top+=21
            if j==0 or j==split:
                stop=split if j==0 and split else len(page)
                group(d,top,top+sum(sizes[j:stop])-1)
            else:rule(d,top,19)
            height=sizes[j]
            cy=top+height//2
            if n.active:
                put(im,'check',22,cy)
                network_name(d,ui,42,cy-10,n.name,180)
                compact(d,ui,cy+11,channels)
            else:network_name(d,ui,18,cy,n.name,203)
            if n.security!='Открытая':put(im,'lock',235,cy)
            put(im,'wifi'+str(n.level),261,cy)
            put(im,'info',294,cy)
            buttons.extend([(('net',n),(2,top,274,top+height-1)),(('info',n),(275,top,317,top+height-1))])
            top+=height
    if len(data)>2:
        height=max(9,216//len(data))
        y=61+(108-height)*pos//(len(data)-2)
        d.rounded_rectangle((318,y,319,y+height-1),1,fill='#8a8a91')
    list_focus(im,buttons,focus)
    return im,buttons

def details(ui,n,ip='',auto=False,saved=False,channels=EMPTY):
    im,d=header(ui,'' if n.active else n.name);group(d,41,124);rule(d,83,22)
    if n.active:
        network_name(d,ui,160,12,n.name,214,True)
        label(d,ui.face,160,31,ip or 'Нет IP-адреса',220,15,False,MUTED,'m')
        indicators(d,ui,channels)
    else:
        label(d,ui.face,20,61,'Защита',130,16)
        label(d,ui.face,296,61,n.security,160,15,False,MUTED,'r')
    buttons=[('back',BACK)]
    if n.active:
        label(d,ui.face,20,103,'Автоподключение',223)
        toggle(im,279,103,auto)
        buttons.append(('auto',(6,84,316,123)))
    else:
        label(d,ui.face,20,103,'Уровень сигнала',202)
        put(im,'wifi'+str(n.level),282,103)
    group(d,128,169)
    if n.active:label(d,ui.face,160,149,'Забыть сеть',280,18,False,RED,'m')
    else:
        d.rounded_rectangle((3,128,316,169),15,fill=WHITE)
        label(d,ui.face,160,149,'Подключиться' if not saved else 'Подключить снова',272,17,True,'black','m')
    buttons.append(('forget' if n.active else 'join',(3,128,316,169)))
    return im,buttons

def wait_screen(ui,title,desc,phase):
    im,d=header(ui,title)
    d.rectangle((0,0,50,40),fill='black')
    put(im,'scan'+str(phase%4),160,82)
    label(d,ui.face,160,141,desc,306,17,False,WHITE,'m')
    return im

def progress(nav,display,touch,ui,title,desc,work):
    # No WLAN command is issued on a timer from a prior request. The worker
    # owns just one transaction, never the framebuffer, input or Guard.
    result=[]
    def execute():
        try:result.append((True,work()))
        except Exception:result.append((False,None))
    thread=threading.Thread(target=execute,daemon=True)
    thread.start()
    try:
        # A short scan often completes before even one progress frame.
        # Wake on transaction completion, not the next input poll.
        thread.join(.025)
        while thread.is_alive():
            display.show(wait_screen(ui,title,desc,int(time.monotonic()*4)))
            thread.join(.20)
            nav.read(touch,0)
    finally:
        thread.join()
        touch.rearm()
    if not result or not result[0][0]:raise Unavailable()
    return result[0][1]

def networks(nav,display,touch,ui,wifi):
    live=Live(wifi)
    live.thread.start()
    try:return _networks(nav,display,touch,ui,wifi,live)
    finally:live.closed.set()

def _networks(nav,display,touch,ui,wifi,live):
    args=nav,display,touch,ui
    pos={}
    last=time.monotonic()
    def choose(title,render,repaint=None):
        def draw(_ui,_title,_rows,_pos,_tool,_empty,focus,_compact):
            im,buttons=render()
            list_focus(im,buttons,focus)
            return im,buttons
        return choose_row(*args,title,[],painter=draw,repaint=repaint)
    def join(n):
        if n.security not in ('WPA2','WPA3','Открытая'):
            ui.feedback(display,'Тип сети не поддержан',(),seconds=1.6);return
        saved=n.raw in [name for name,_ in wifi.profiles().values()]
        while True:
            if n.security=='Открытая':
                if not confirm(*args,'Подключиться без пароля?',n.name,True):return
                password=None
            elif saved:password=None
            else:
                try:password=edit(display,touch,nav,ui,'Пароль · '+n.name,True,limit=63,layout='en')
                except TimeoutError:return
                if password is None:return
                if not 8<=len(password.encode())<=63:
                    ui.feedback(display,'Проверьте длину',('От 8 до 63 байт',),seconds=1.1);continue
            try:
                previous=wifi.current()[0]
                handover=wifi_reconnect.cancel()
                start=time.monotonic_ns()//1000
                progress(*args,n.name,'Подключение…',partial(wifi.join,n,password))
                if previous!=n.raw:site.changed(start)
            except Unavailable:
                saved=False
                ui.feedback(display,'Нет подключения',('Проверьте сеть и пароль',),seconds=1.45)
                if n.security=='Открытая':return
                continue
            finally:password=None
            live.invalidate()
            if previous!=n.raw:wifi_reconnect.after_join(wifi,n.raw,handover)
            return
    data=[]
    known=()
    def refresh(scan):
        return grouped(scan(),wifi.profiles(),data)
    while time.monotonic()-last<60:
        if not permitted():return
        enabled=not MARK.exists()
        if enabled:
            data,known=progress(*args,'Wi-Fi','Поиск сетей…',lambda:refresh(wifi.scan))
        else:data=[]
        until=time.monotonic()+12
        while True:
            def render(_ui,_title,networks,offset,_tool,_empty,focus,_compact,enabled=enabled,known=known):
                return listing(ui,networks,offset,focus,enabled,live.values(networks[0].raw) if networks else EMPTY,known)
            res=choose_row(*args,'Wi-Fi',data,position=pos,compact=False,painter=render,
                           tool=('power','settings'),refresh=2 if enabled else 0,
                           repaint=partial(live.repaint,data[0].raw) if data and data[0].active else None)
            if res!='refresh':break
            if time.monotonic()>=until or time.monotonic()-last>=60:break
            data,known=refresh(wifi.results)
        if res=='back':return
        if res=='refresh':continue
        last=time.monotonic()
        if res=='power':
            if not enabled or confirm(*args,'Отключить Wi-Fi?','Связь по Wi-Fi прервётся'):
                wifi_reconnect.cancel()
                start=time.monotonic_ns()//1000
                progress(*args,'Wi-Fi','Отключение…' if enabled else 'Включение…',partial(wifi.power,not enabled))
                if not enabled:site.changed(start)
                live.invalidate()
            continue
        key,n=res
        if key=='info' or n.active:
            while True:
                address='';auto=False
                if n.active:
                    _,state=wifi.identify(n.raw)
                    address=state.get(b'ip_address','—'.encode()).decode('utf8','replace')
                    auto=wifi.auto(n.raw)
                    if not valid_host(address):address='Нет рабочего IP-адреса'
                act=choose(n.name,lambda n=n,address=address,auto=auto,known=known:details(ui,n,address,auto,saved=n.raw in known,channels=live.values(n.raw)),
                           partial(live.repaint,n.raw) if n.active else None)
                if act=='auto':
                    wifi.identify(n.raw)
                    wifi.pin(b'' if auto else n.raw)
                    continue
                if act=='forget' and confirm(*args,'Забыть сеть?',n.name):
                    wifi_reconnect.cancel()
                    wifi.forget(n.raw)
                if act=='join':join(n)
                break
        else:join(n)
        pos['Wi-Fi']=0
        last=time.monotonic()
