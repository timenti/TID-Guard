"""Only the route is displayed. The LCD never receives a profile or bearer URL."""
from pathlib import Path
import time,os,net_scope
from tid_ui import ListPage,label,WHITE,MUTED,RED
STATES={'direct':('Напрямую',WHITE),'probe':('Проверка',MUTED),
        'vpn':('VPN','#79df9e'),'failed':('Сбой VPN',RED),'lost':('Нет связи',RED),
        'switch':('Запуск VPN',WHITE),'unknown':('Проверка',MUTED)}
FILE=Path('/run/tid-portable/route')
BOUNDARY=FILE.with_name('change')
_boundary=0
def changed(start):
    global _boundary
    _boundary=max(_boundary,int(start))
    try:
        # Root-controlled runtime directory. No SSID or IP address is written.
        tmp=BOUNDARY.with_suffix('.tmp')
        tmp.write_text(str(_boundary),'ascii')
        os.replace(tmp,BOUNDARY)
    except OSError:pass
def snapshot():
    try:
        info=FILE.stat()
        if info.st_size>64 or FILE.is_symlink() or not -.001<=time.time()-info.st_mtime<18:raise ValueError()
        key,mode,flag,epoch,scope=FILE.read_text('ascii').split()
        if scope not in ('0','1','2','3'):raise ValueError()
        if int(epoch)<_boundary:raise ValueError()
        if flag not in ('ok','wait','fault'):raise ValueError()
        if key not in STATES or mode not in MODES:raise ValueError()
        return key,mode,flag,int(scope)
    except (OSError,ValueError):return 'unknown','unknown','wait',0
# When the VPN service is deliberately dormant, reuse only the existing
# passive channel check. Never initiate a network repair from a paint call.
class DirectStatus:
    def __init__(self):
        self.thread=None
        self.last=None
    def _sample(self,epoch):
        from wifi_status import site,run_check
        from wifi_link import permitted
        flag='wait'
        try:
            if permitted():
                since=time.time()-(time.monotonic()-epoch/1_000_000) if epoch else 0.
                states=site.filter(run_check(since))
                if epoch==_boundary and permitted():
                    if states==('ok','ok'):flag='ok'
                    elif 'no' in states:flag='fault'
        except Exception:pass
        self.last=(epoch,time.monotonic(),flag)
    def read(self):
        import threading
        old=self.last
        age=time.monotonic()-old[1] if old and old[0]==_boundary else 999.
        if age>=(8 if age<15 and old and old[2]=='ok' else 3):
            if self.thread is None or not self.thread.is_alive():
                self.thread=threading.Thread(target=self._sample,args=(_boundary,),daemon=True)
                self.thread.start()
        return ('direct','off',old[2] if age<15 else 'wait')

_direct=DirectStatus()
def read_route():
    return _direct.read() if net_scope.held() else snapshot()[:3]
def summary():return read_route()[:2]

MODES={'off':'Выкл.','auto':'Авто','always':'Всегда','unknown':'Нет данных','empty':'Не настроен'}
def state():return summary()[0]
def menu_name():
    if not net_scope.read()[0]:return 'Выкл.'
    mode=summary()[1]
    return 'В Guard' if mode=='off' else MODES[mode]
def forget(raw):
    from wifi_link import permitted
    net_scope.set_network(raw,False,permitted)
def switch_network(raw):
    from wifi_link import permitted
    net_scope.set_network(raw,net_scope.token(raw) not in net_scope.read()[1],permitted)
def status_page(ui,names=(),pos=0,active=b'',settings=None,focus=None,available=True):
    master,allowed=net_scope.read() if settings is None else settings
    page=ListPage(ui,'Сети Wi-Fi',len(names),pos)
    if not names:
        label(page.d,ui.face,160,94,'Нет сохранённых сетей' if available else 'Список сетей недоступен',300,17,True,WHITE,'m')
        label(page.d,ui.face,160,119,'Откройте настройки Wi-Fi',294,15,False,MUTED,'m')
    for i,raw in enumerate(names[page.pos:page.pos+page.limit]):
        page.item(i,('profile',raw),raw.decode('utf-8','replace'),side=('scope',raw),
                  switch=net_scope.token(raw) in allowed,dim=not master)
    return page.finish(focus)

def show(nav,display,touch,ui):
    from touch_ui import choose_row
    from wifi_link import Wifi,permitted
    wifi=Wifi()
    try:
        active=wifi.current()[0]
        names=net_scope.ordered(wifi.profiles(),active,net_scope.read())
    except OSError:active=b'';names=None
    position={}
    def draw(_ui,_name,_items,pos,_tool,_empty,focus,_compact):
        return status_page(ui,names or [],pos,active,focus=focus,available=names is not None)
    while permitted():
        key=choose_row(nav,display,touch,ui,'Сети Wi-Fi',names or [],painter=draw,repaint=net_scope.read,
                       position=position,compact=True)
        if key=='back':return
        if isinstance(key,tuple) and key[1] in names:
            from wifi_panel import networks
            raw=key[1]
            try:
                current={v[0] for v in wifi.profiles().values()}
                if raw in current and key[0]=='scope':
                    if net_scope.held():
                        ui.feedback(display,'VPN выключен',(),seconds=1.1)
                        continue
                    switch_network(raw)
                    continue
                if raw in current and key[0]=='profile':
                    networks(nav,display,touch,ui,wifi,target=raw)
                    if not permitted():return
                    current={v[0] for v in wifi.profiles().values()}
                # Reuse the same order and scroll position even if VPN changed.
                names[:]=[v for v in names if v in current]
                if raw not in current:position.pop(('wheel','Сети Wi-Fi'),None)
            except OSError:
                if not permitted():return
                ui.feedback(display,'Сеть недоступна',(),seconds=1.2)

def unavailable(ui,raw,disabled):
    from tid_ui import header,group,rule,BACK,toggle
    im,d=header(ui,raw.decode('utf-8','replace'))
    group(d,43,168)
    label(d,ui.face,18,74,'Wi-Fi выключен' if disabled else 'Сеть вне зоны доступа',284,17,False,MUTED)
    rule(d,105,17)
    label(d,ui.face,18,137,'VPN',220,18)
    master,nets=net_scope.read()
    toggle(im,277,137,net_scope.token(raw) in nets,dim=not master)
    return im,[('back',BACK),('vpn_permission',(3,106,315,168))]

ROWS=('address','auto','vpn_permission','vpn','site','mcp','forget')

def route_text(record,channels,enabled):
    key,mode,flag,scope=record
    if not enabled or mode in ('empty','off'):return 'Напрямую',MUTED
    # Scope is the installed route mask, not proof of connectivity. Keep
    # individual channel status visible and never turn a failed peer green.
    if key in ('vpn','switch','failed','lost') and scope:
        live=[i for i in range(2) if scope&(1<<i) and channels[i]=='ok']
        if len(live)==1:
            return ('VPN · сайт' if live[0]==0 else 'VPN · MCP'),MUTED
        if key=='vpn' and (not live or flag!='ok'):return 'Проверка…',MUTED
    text={'direct':'Напрямую','probe':'Проверка…','switch':'Подключение…','unknown':'Нет данных',
          'failed':'Сбой VPN','lost':'Нет связи','vpn':'Через VPN'}[key]
    return text,RED if key=='failed' else MUTED

def network_page(ui,name,ip,auto,channels,offset,focus=None,settings=None):
    """Fixed row slots keep swipe and rotary targets still when link state changes."""
    from lcd_style import PER_PAGE
    import ipaddress
    try:address=str(ipaddress.IPv4Address(ip))
    except ValueError:address='Нет адреса'
    pos=max(0,min(len(ROWS)-PER_PAGE,offset))
    keys=ROWS[pos:pos+PER_PAGE]
    split=next((i for i,k in enumerate(keys) if i and k in ('vpn','forget')),None)
    page=ListPage(ui,name,len(ROWS),pos,split=split)
    master,allowed=net_scope.read() if settings is None else settings
    try:enabled=net_scope.token(name.encode('utf-8')) in allowed
    except ValueError:enabled=False
    title={'vpn_permission':'VPN','site':'Сайт KVM','mcp':'Канал MCP','vpn':'Маршрут','address':'IP-адрес','auto':'Автоподключение'}
    vpn,tone=route_text(snapshot(),channels,master and enabled)
    for i,k in enumerate(keys):
        if k=='forget':
            page.item(i,k,'Забыть сеть',danger=True)
        elif k in ('auto','vpn_permission'):
            page.item(i,k,title[k],switch=auto if k=='auto' else enabled,dim=k=='vpn_permission' and not master)
        elif k in ('site','mcp'):
            page.item(i,k,title[k],status=channels[0 if k=='site' else 1])
        else:
            page.item(i,k,title[k],value=vpn if k=='vpn' else address,
                      value_tone=tone if k=='vpn' else MUTED)
    return page.finish(focus)

def choose_network(nav,display,touch,ui,n,ip,auto,live,position):
    from touch_ui import choose_row
    def render(_ui,title,rows,pos,tool,empty,focus,compact):
        return network_page(ui,n.name,ip,auto,live.values(n.raw),pos,focus)
    def repaint():return live.values(n.raw),snapshot()
    while True:
        action=choose_row(nav,display,touch,ui,n.name,ROWS,compact=True,position=position,painter=render,repaint=repaint)
        if action in ('back','auto','vpn_permission','forget'):return action

