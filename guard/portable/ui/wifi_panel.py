"""Only reachable on the physical touch panel."""
from functools import partial
import time,threading
from tid_ui import list_focus,header,label,group,rule,put,toggle,WHITE,RED,MUTED,BACK,TOGGLE
from touch_ui import choose_row,confirm
from wifi_link import Wifi,MARK,Unavailable,AccessPointBusy,permitted
from keyboard_ui import edit
import lcd_route,net_scope
from wifi_status import Live,compact,indicators,valid_host,site
from wifi_check import EMPTY
import wifi_reconnect
from lcd_engine import action_surface,scroll_thumb
from lcd_style import FRAME

def grouped(networks,profiles,prior=()):
    # Keep the radio scan (one entry per raw SSID). Disabled profiles are
    # still saved: SELECT_NETWORK disables every other profile temporarily.
    known=frozenset(name for name,enabled in profiles.values())
    ranks={n.raw:i for i,n in enumerate(prior)}
    rows=sorted(networks,key=lambda n:(not n.active,n.raw not in known,
                ranks.get(n.raw,len(prior)),-n.level,n.name.casefold()))
    return rows,known

class ScanFeed:
    """Keep the newest complete scan while this list is open. No UI from the worker."""
    def __init__(self,wifi,rows,known):
        self.wifi=wifi
        self.snapshot=(rows,known)
        self.started=time.monotonic()
        self.closed=threading.Event()
        self.thread=threading.Thread(target=self.worker,daemon=True)

    def worker(self):
        # SCAN only schedules a scan. The first SCAN_RESULTS often has just
        # the connected station. Poll quickly at first, then leave the radio idle.
        errors=0
        while True:
            for step,delay in enumerate((.1,.2,.3,.45,.65,1.1,1.5,2.4,2.8,2.5)):
                if self.closed.wait(delay):return
                try:
                    if not permitted():return
                    # The native service can decline the first SCAN while
                    # associating. Retry once early if only the AP is visible.
                    if step==9 or (step==5 and not any(not n.active for n in self.snapshot[0])):
                        if not self.wifi.enabled() or self.closed.is_set():return
                        rows=self.wifi.scan()
                        self.started=time.monotonic()
                    else:rows=self.wifi.results()
                    if self.closed.is_set():return
                    self.snapshot=grouped(rows,self.wifi.profiles(),self.snapshot[0])
                    errors=0
                except (OSError,ValueError):
                    errors+=1
                    if errors>=3:
                        self.snapshot=None
                        return

def scan_offset(rows,anchor,offset):
    if isinstance(anchor,tuple) and anchor[0]=='info':
        selected=next((i for i,row in enumerate(rows) if row.raw==anchor[1].raw),None)
        if selected is not None:return max(selected-1,min(offset,selected))
    return offset

def network_name(d,ui,x,y,text,width,bold=False):
    # Bound ellipsis before layout so even long SSIDs keep a readable size.
    f=ui.face(17,bold)
    if f.getlength(text)>width:
        end='…'+text[-4:]
        text=text[:-4]
        while text and f.getlength(text+end)>width:text=text[:-1]
        text+=end
    label(d,ui.face,x,y,text,width,18 if bold else 19,bold,WHITE,'m' if bold else 'l')

def listing(ui,data,pos=0,focus=None,enabled=True,channels=EMPTY,known=(),fault=False,search=None):
    im,d=header(ui,'Wi-Fi')
    buttons=[('back',BACK)]
    if enabled is not None:
        toggle(im,288,20,enabled)
        buttons.append(('power',TOGGLE))
    if fault:
        label(d,ui.face,160,79,'Нет ответа от Wi-Fi' if enabled is None else 'Не удалось получить сети',300,18,True,WHITE,'m')
        rect=(15,111,304,159)
        action_surface(d,rect,radius=18,fill=WHITE)
        label(d,ui.face,160,135,'Повторить',260,18,True,'black','m')
        buttons.append(('retry',rect))
    elif not data:
        put(im,'scan0',160,85)
        label(d,ui.face,160,139,('Нет доступных сетей' if search is False else 'Поиск сетей…') if enabled else 'Wi-Fi выключен',290,17,False,MUTED,'m')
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
            if n.security!='Открытая':put(im,'lock',231,cy)
            put(im,'wifi'+str(n.level),256,cy)
            put(im,'info',291,cy)
            buttons.extend([(('net',n),(2,top,274,top+height-1)),(('info',n),(275,top,317,top+height-1))])
            top+=height
        im.info['row_bounds']=tuple((rect[1],rect[3]) for _,rect in buttons[2::2])
        if len(data)==1 and data[0].active and search is not None:
            label(d,ui.face,160,142,'Поиск сетей…' if search else 'Других сетей нет',290,16,False,MUTED,'m')
    if len(data)>2:
        height=max(9,216//len(data))
        y=61+(108-height)*pos//(len(data)-2)
        scroll_thumb(im,313,y+3,height-6,'#8a8a91')
    list_focus(im,buttons,focus)
    return im,buttons

def details(ui,n,ip='',auto=False,saved=False,channels=EMPTY,settings=None):
    if n.active:return lcd_route.network_page(ui,n.name,ip,auto,channels,0)
    im,d=header(ui,n.name)
    group(d,41,124);rule(d,83,22)
    label(d,ui.face,20,61,'Защита',130,16)
    buttons=[('back',BACK)]
    if saved:
        master,nets=net_scope.read() if settings is None else settings
        label(d,ui.face,256,61,n.security,116,15,False,MUTED,'r')
        put(im,'wifi'+str(n.level),282,61)
        label(d,ui.face,20,104,'VPN',202)
        toggle(im,277,104,net_scope.token(n.raw) in nets,dim=not master)
        buttons.append(('vpn_permission',(3,84,315,124)))
    else:
        label(d,ui.face,296,61,n.security,160,15,False,MUTED,'r')
        label(d,ui.face,20,103,'Уровень сигнала',202)
        put(im,'wifi'+str(n.level),282,103)
    action_surface(d,(3,128,316,169),radius=15,fill=WHITE)
    label(d,ui.face,160,149,'Подключиться' if not saved else 'Подключить снова',272,17,True,'black','m')
    return im,buttons+[('join',(3,128,316,169))]

def wait_screen(ui,title,desc,phase):
    im,d=header(ui,title)
    d.rectangle((0,0,50,40),fill='black')
    # Interpolate just the four signal sprites, not the title or the text.
    from tid_ui import sprites
    from PIL import Image
    fraction=phase-int(phase)
    idx=int(phase)%4
    a,b=(sprites()['scan'+str(j)] for j in (idx,(idx+1)%4))
    icon=Image.blend(a,b,fraction*fraction*(3-2*fraction))
    im.paste(icon,(160-icon.width//2,82-icon.height//2),icon)
    label(d,ui.face,160,141,desc,306,17,False,WHITE,'m')
    return im

def progress(nav,display,touch,ui,title,desc,work):
    # No WLAN command is issued on a timer from a prior request. The worker
    # owns just one transaction, never the framebuffer, input or Guard.
    result=[]
    def execute():
        try:result.append((True,work()))
        except AccessPointBusy:result.append((False,AccessPointBusy))
        except Exception:result.append((False,None))
    thread=threading.Thread(target=execute,daemon=True)
    thread.start()
    try:
        # A short scan often completes before even one progress frame.
        # Wake on transaction completion, not the next input poll.
        thread.join(.025)
        while thread.is_alive():
            now=time.monotonic()
            display.show(wait_screen(ui,title,desc,(now%1)*4))
            thread.join(max(.001,now+FRAME-time.monotonic()))
            nav.read(touch,0)
    finally:
        thread.join()
        touch.rearm()
    if result and result[0][1] is AccessPointBusy:raise AccessPointBusy()
    if not result or not result[0][0]:raise Unavailable()
    return result[0][1]

def networks(nav,display,touch,ui,wifi,*,target=None):
    live=Live(wifi)
    live.thread.start()
    try:return _networks(nav,display,touch,ui,wifi,live,target)
    finally:live.closed.set()

def _networks(nav,display,touch,ui,wifi,live,target=None):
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
        saved=n.raw in {name for name,_ in wifi.profiles().values()}
        if not saved and n.raw in known:
            # The radio may still be reloading its list. Do not treat a
            # temporarily missing profile as consent to replace it.
            live.invalidate()
            ui.feedback(display,'Обновляем список сетей',('Повторите подключение',),seconds=1.45)
            return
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
                if previous!=n.raw:site.changed(start);lcd_route.changed(start)
            except Unavailable:
                live.invalidate()
                if saved and n.security!='Открытая':
                    # A DHCP timeout or a missing AP is not a password verdict.
                    ui.feedback(display,'Нет подключения',('Сеть уже сохранена',),seconds=1.45)
                    if not confirm(*args,'Ввести другой пароль?',n.name,True):return
                    if not permitted():return
                    matches=[name for name,_ in wifi.profiles().values() if name==n.raw]
                    if len(matches)!=1:return
                    saved=False
                else:
                    ui.feedback(display,'Нет подключения',('Проверьте сеть и пароль',),seconds=1.45)
                    if n.security=='Открытая':return
                continue
            finally:password=None
            live.invalidate()
            if previous!=n.raw:wifi_reconnect.after_join(wifi,n.raw,handover)
            return
    def show_profile(n,known):
        network_position={}
        while True:
            address='';auto=False
            if n.active:
                _,state=wifi.identify(n.raw)
                address=state.get(b'ip_address','—'.encode()).decode('utf8','replace')
                auto=wifi.auto(n.raw)
                if not valid_host(address):address='Нет рабочего IP-адреса'
                act=lcd_route.choose_network(*args,n,address,auto,live,network_position)
            else:
                act=choose(n.name,lambda:details(ui,n,saved=n.raw in known))
            if act=='vpn_permission':
                if not permitted():return
                if net_scope.held():
                    ui.feedback(display,'VPN выключен',(),seconds=1.1)
                    continue
                if n.active:wifi.identify(n.raw)
                elif n.raw not in {raw for raw,_ in wifi.profiles().values()}:return
                lcd_route.switch_network(n.raw)
                continue
            if act=='auto':
                wifi.identify(n.raw)
                wifi.pin(b'' if auto else n.raw)
                continue
            if act=='forget':
                if not confirm(*args,'Забыть сеть?',n.name):continue
                wifi.identify(n.raw)
                wifi_reconnect.cancel()
                wifi.forget(n.raw)
                lcd_route.forget(n.raw)
            if act=='join':join(n)
            return act
    if target is not None:
        from wifi_link import Network
        if not permitted():return
        known={raw for raw,_ in wifi.profiles().values()}
        if target not in known:return
        disabled=not wifi.enabled()
        if not disabled and wifi.current()[0]==target:
            return show_profile(Network(target,0,'',True),known)
        row=None
        if not disabled:
            try:row=next((r for r in wifi.results() if r.raw==target),None)
            except Unavailable:pass
        if row is not None:return show_profile(row,known)
        while permitted():
            action=choose('Wi-Fi',lambda:lcd_route.unavailable(ui,target,disabled))
            if action!='vpn_permission':return
            if net_scope.held():
                ui.feedback(display,'VPN выключен',(),seconds=1.1)
                continue
            if target not in {raw for raw,_ in wifi.profiles().values()}:return
            lcd_route.switch_network(target)
        return
    data=[]
    known=()
    from_card=False
    def refresh(scan):
        return grouped(scan(),wifi.profiles(),data)
    while time.monotonic()-last<60:
        if not permitted():return
        try:enabled=bool(wifi.enabled())
        except (OSError,ValueError):enabled=None
        fault=enabled is None
        # A plain Back is not a request for a new scan. Read the latest
        # cached radio results and keep the selected SSID in view.
        reuse,from_card=from_card,False
        if enabled:
            if reuse:
                try:data,known=refresh(wifi.results)
                except (OSError,ValueError):reuse=False
            if not reuse:
                try:data,known=progress(*args,'Wi-Fi','Поиск сетей…',lambda:refresh(wifi.scan))
                except (OSError,ValueError):
                    data,known,fault=[],(),True
                    live.invalidate()
            resume=pos.get(('wheel','Wi-Fi'))
            pos['Wi-Fi']=scan_offset(data,resume,pos.get('Wi-Fi',0))
        else:data,known=[],()
        feed=ScanFeed(wifi,data,known) if enabled and not fault else None
        def updates(anchor,offset):
            nonlocal data,known,fault
            snapshot=feed.snapshot
            if snapshot is None:
                if fault:return None
                data,known,fault=[],(),True
                live.invalidate()
            elif snapshot==(data,known):return None
            else:data,known=snapshot
            return data,scan_offset(data,anchor,offset)
        def searching():
            if not feed or fault or any(not n.active for n in data):return None
            return time.monotonic()-feed.started<3.0
        def repaint():
            return searching(),live.repaint(data[0].raw) if data and data[0].active else None
        def render(_ui,_title,networks,offset,_tool,_empty,focus,_compact):
            return listing(ui,networks,offset,focus,enabled,live.values(networks[0].raw) if networks else EMPTY,known,fault,searching())
        if feed:feed.thread.start()
        try:
            res=choose_row(*args,'Wi-Fi',data,position=pos,compact=False,painter=render,
                           tool=('power','settings') if enabled is not None else None,
                           updates=updates if feed else None,repaint=repaint)
        finally:
            if feed:
                feed.closed.set()
                feed.thread.join(.25)
        if res=='back':return
        if res=='refresh':continue
        last=time.monotonic()
        if res=='retry':continue
        if res=='power':
            if enabled is None:continue
            if not enabled or confirm(*args,'Отключить Wi-Fi?','Связь по Wi-Fi прервётся'):
                wifi_reconnect.cancel()
                start=time.monotonic_ns()//1000
                try:
                    progress(*args,'Wi-Fi','Отключение…' if enabled else 'Включение…',partial(wifi.power,not enabled))
                except AccessPointBusy:
                    ui.feedback(display,'Активна точка доступа',('Завершите её на NanoKVM',),seconds=2)
                except (OSError,ValueError):
                    if not permitted():return
                    ui.feedback(display,'Не удалось выключить Wi-Fi' if enabled else 'Не удалось включить Wi-Fi',
                                ('Проверьте состояние сети',),seconds=1.8)
                else:
                    if not enabled:site.changed(start);lcd_route.changed(start)
                finally:live.invalidate()
            continue
        key,n=res
        try:
            if key=='info' or n.active:
                from_card=show_profile(n,known)=='back'
            else:
                join(n)
                pos['Wi-Fi']=0
        except OSError:
            if not permitted():return
            live.invalidate()
            ui.feedback(display,'Проверьте Wi-Fi',('Список сетей изменился',),seconds=1.4)
        last=time.monotonic()
