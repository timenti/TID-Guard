"""TID LCD. Only local accountless server metadata, never a subscription or server address."""
import json,socket,stat,struct,re,time,select,threading
from contextlib import contextmanager
from pathlib import Path
from functools import lru_cache
from PIL import Image,ImageDraw
from tid_ui import label,WHITE,MUTED,RED
from lcd_engine import bar_segment
from touch_ui import choose_row,check_alert
from tid_ui import sprites,ListPage
import lcd_route,net_scope,catalogue
from wifi_link import Wifi,permitted
from wifi_panel import progress
SOCKET=Path('/run/tid-portable/panel.sock')
from lcd_style import HEADER_ACTIONS
REFRESH=HEADER_ACTIONS['renew'][0]
PING=HEADER_ACTIONS['ping'][0]
ERRORS={'scope':'Включите VPN для сети','timeout':'Проверка прервана','busy':'Уже идёт проверка','offline':'Служба VPN недоступна','locked':'Доступ заблокирован',
        'empty':'Нет доступных серверов','server':'Проверка не пройдена','fetch':'Не удалось обновить',
        'stale':'Список изменился','disabled':'VPN выключен в Guard','invalid':'Проверьте подписку'}
def checked(obj):
    if not isinstance(obj,dict):raise ValueError()
    if obj.get('error') in ERRORS:return {'error':obj['error']}
    if set(obj)!={'revision','servers','selection','mode','updated'}:raise ValueError()
    if not re.fullmatch('[a-f0-9]{32}',obj['revision']) or obj['mode'] not in ('off','auto','always'):raise ValueError()
    if type(obj['updated']) is not int or not re.fullmatch('auto|[a-f0-9]{24}',obj['selection']):raise ValueError()
    rows=obj['servers']
    if type(rows) is not list or len(rows)>64:raise ValueError()
    seen=set()
    for item in rows:
        if set(item) not in ({'kind','country','id'},{'kind','country','id','title'}) or item['kind'] not in catalogue.TYPES:raise ValueError()
        if 'title' in item and (not item['title'] or catalogue.safe_title(item['title'])!=item['title']):raise ValueError()
        if item['country']!='' and item['country'] not in catalogue.COUNTRIES:raise ValueError()
        if not re.fullmatch('[a-f0-9]{24}',item['id']) or item['id'] in seen:raise ValueError()
        seen.add(item['id'])
    return obj

@contextmanager
def channel(timeout):
    folder=SOCKET.parent.stat()
    st=SOCKET.lstat()
    if (SOCKET.parent.resolve()!=SOCKET.parent or folder.st_uid!=0 or folder.st_mode&0o022 or
            not stat.S_ISSOCK(st.st_mode) or st.st_uid!=0 or st.st_mode&0o077):raise ValueError()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(str(SOCKET))
        if struct.unpack('3i',conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]!=0:raise ValueError()
        yield conn

def call(action,data=None,value=None):
    if not permitted():return dict(error='locked')
    if net_scope.held():return dict(error='disabled')
    req=dict(action=action)
    if data is not None:req['revision']=data['revision']
    if value is not None:req['value']=value
    try:
        with channel(17 if action=='refresh' else .75) as conn:
            conn.sendall(json.dumps(req,separators=(',',':')).encode()+b'\n')
            with conn.makefile('rb') as f:raw=f.readline(65537)
            if len(raw)>65536 or not raw.endswith(b'\n'):raise ValueError()
            if not permitted():return dict(error='locked')
            return checked(json.loads(raw))
    except (OSError,ValueError,TypeError,KeyError,RecursionError):return dict(error='offline')

@contextmanager
def recover_list(data,replace):
    """Wait for a restarting local service. Only repeat read-only list calls."""
    if data.get('error')!='offline':
        yield None
        return
    done=threading.Event()
    result=[]
    def worker():
        delay=.3
        while not done.wait(delay):
            if not permitted():return
            fresh=call('list')
            if fresh.get('error')!='offline':
                result.append(fresh)
                return
            delay=min(2.,delay*2)
    def update(anchor,offset):
        if not result or not permitted():return None
        return replace(result.pop()),0
    threading.Thread(target=worker,daemon=True).start()
    try:yield update
    finally:done.set()

def display_title(name):
    # The appliance has no colour emoji font. Preserve regional indicators as
    # country codes and omit unsupported decorative pictographs on the LCD.
    def flag(m):
        return ''.join(chr(ord(c)-0x1f1e6+65) for c in m[0])+' '
    plain=re.sub('[\U0001f1e6-\U0001f1ff]{2}',flag,name)
    plain=re.sub('[\U0001f000-\U0001faff\ufe0e\ufe0f]','',plain)
    return ' '.join(plain.split())

def selection(data):
    if data.get('error')=='disabled':return 'Выкл.'
    if data.get('error')=='offline':return 'Ожидание…'
    if 'error' in data:return 'Нет данных'
    if not data['servers']:return 'Нет подписки'
    if data['selection']=='auto':return 'Автовыбор'
    names=catalogue.friendly(data['servers'])
    return next((display_title(name) for row,name in zip(data['servers'],names) if row['id']==data['selection']),'Нужен выбор')
def menu(ui,data,counts=None,settings=None,focus=None):
    master,chosen=net_scope.read() if settings is None else settings
    page=ListPage(ui,'VPN',3,power=master)
    if data.get('servers') and data.get('mode') in ('auto','always'):
        page.item(0,'strategy','Авторежим',switch=data['mode']=='auto',dim=not master)
    else:
        text='Выкл.' if data.get('error')=='disabled' else 'Нет данных' if 'error' in data else 'Выкл. в Guard' if data.get('servers') else 'Нет подписки'
        page.item(0,'strategy','Авторежим',value='—' if data.get('error')=='offline' else text)
    server=selection(data)
    page.item(1,'servers','Сервер',value=server,redirect=True,
              value_tone=RED if server=='Нужен выбор' else MUTED)
    page.item(2,'networks','Сети Wi-Fi',value='—' if counts is None else f'{counts[0]} из {counts[1]}',redirect=True)
    return page.finish(focus)

@lru_cache(maxsize=2)
def control(symbol):
    k=8
    width=74 if symbol=='ping' else 38
    size=(width*k,38*k)
    im=Image.new('RGBA',size)
    d=ImageDraw.Draw(im)
    # Use the same neutral graphite edge and soft light as the native back disc.
    box=(8,8,size[0]-1,303)
    mask=Image.new('L',size)
    ImageDraw.Draw(mask).rounded_rectangle(box,148,fill=255)
    for y in range(size[1]):
        level=round(34+9*(y/303))
        d.line((0,y,size[0],y),fill=(level,level,level,255))
    im.putalpha(mask)
    d.rounded_rectangle(box,148,outline='#3c3c3c',width=6)
    if symbol=='ping':return im.resize((width,38),Image.Resampling.LANCZOS)
    # Stock Google Material Icons / navigation / refresh, Apache 2.0. Preserve the full viewBox.
    disc=im.resize((38,38),Image.Resampling.LANCZOS)
    with Image.open(Path(__file__).with_name('material-refresh.png')) as mask:
        disc.paste(WHITE,(4,4,35,35),mask)
    return disc
@lru_cache(maxsize=2)
def ping_label(face):
    mask=Image.new('L',(292,148))
    draw=ImageDraw.Draw(mask)
    f=face(64,False)
    x,y,r,b=f.getbbox('Пинг')
    draw.text(((292-x-r)//2,(148-y-b)//2),'Пинг',font=f,fill=255)
    text=Image.new('RGBA',(73,37),WHITE)
    text.putalpha(mask.resize(text.size,Image.Resampling.LANCZOS))
    return text

def ping_value(value):
    return value['ms'] if isinstance(value,dict) else value

def ping_network(data):
    """Local identity only. Do not retain SSIDs, server names or credentials."""
    try:
        if not data.get('servers') or not permitted():return None
        policy=net_scope.read()
        if not policy[0]:return None
        raw,state=Wifi().current()
        token=net_scope.token(raw)
        profile=state.get(b'id',b'')
        if not profile.isdigit() or net_scope.effective(data.get('mode'),token,policy)=='off':return None
        return token,profile
    except (OSError,ValueError):return None

class PingHistory:
    """Bounded panel memory. Historical readings never participate in routing."""
    def __init__(self):
        self.samples={}
    def save(self,key,data,times):
        ids={s['id'] for s in data['servers']}
        if key is None or not ids or set(times)!=ids|{'auto'}:return
        self.samples.pop(key,None)
        self.samples[key]={k:dict(v) if isinstance(v,dict) else v for k,v in times.items()}
        if len(self.samples)>4:self.samples.pop(next(iter(self.samples)))
    def load(self,key,data):
        if key not in self.samples:return None
        times=self.samples[key]
        # Selection, mode, sorting and renamed titles can change without
        # changing the actual endpoints. Only stable profile IDs match.
        ids={s['id'] for s in data.get('servers',())}
        matched=ids.intersection(times)
        if not matched:return None
        if ids|{'auto'}==set(times):matched.add('auto')
        return {k:times[k] for k in matched}

_history=PingHistory()

def server_page(ui,data,pos=0,focus=None,ms=None,busy=False):
    rows=data.get('servers',[])
    page=ListPage(ui,'',len(rows)+1 if rows else 0,pos)
    im,d,buttons=page.im,page.d,page.buttons
    if busy:
        total=len(data['servers'])+1
        label(d,ui.face,160,20,f'Проверка {len(ms)} из {total}',223,18,True,WHITE,'m')
        bar_segment(d,(45,36,275,37),1,fill='#262629')
        if ms:bar_segment(d,(45,36,45+round(230*len(ms)/total),37),1,fill=WHITE)
    else:
        label(d,ui.face,118,20,'Серверы',142,19,True,WHITE,'m')
        for key,x in [('ping',231),('renew',296)]:
            icon=control(key)
            im.paste(icon,(x-icon.width//2,1),icon)
        # Center the actual glyphs, independent of the font's ascender and baseline.
        im.paste(ping_label(ui.face),(195,2),ping_label(ui.face))
        buttons.extend([('ping',PING),('renew',REFRESH)])
    if not rows and data.get('error')=='offline':
        label(d,ui.face,160,91,'Ожидание службы VPN',304,18,True,WHITE,'m')
        label(d,ui.face,160,119,'Список обновится сам',294,16,False,MUTED,'m')
    elif not rows:
        label(d,ui.face,160,91,'Нет подписки' if 'error' not in data else 'Нет данных',292,18,True,WHITE,'m')
        label(d,ui.face,160,119,'Добавьте её в Guard' if 'error' not in data else 'Попробуйте обновить',286,16,False,MUTED,'m')
    else:
        items=[('auto','Автовыбор','')]
        # During a measurement keep the rows still. Only rank a complete result.
        pairs=list(zip(rows,catalogue.friendly(rows)))
        if ms is not None and not busy:
            def sort_key(pair):
                sample=ms.get(pair[0]['id'])
                return (type(sample) is not int,ping_value(sample) or 10000)
            pairs.sort(key=sort_key)
        else:pairs.sort(key=lambda pair:pair[0]['id']!=data['selection'])
        items.extend((r['id'],display_title(title),catalogue.TYPES[r['kind']]) for r,title in pairs)
        visible=items[page.pos:page.pos+page.limit]
        for i,(identifier,title,kind) in enumerate(visible):
            y=page.cell(i,('node',identifier),indent=39)
            if identifier==data['selection']:
                # Share Wi-Fi's approved checkmark, in the monochrome server palette.
                d.bitmap((6,y-15),sprites()['check'].getchannel('A'),fill=WHITE)
            if ms is not None:
                if kind:
                    label(d,ui.face,39,y-8,title,176,16,False,WHITE,'l',True)
                    label(d,ui.face,39,y+10,kind,157,13,False,MUTED)
                else:label(d,ui.face,39,y,title,176,17,False,WHITE)
                sample=ms.get(identifier)
                delay=ping_value(sample)
                mark=f'{delay} мс' if delay else ('Нет ответа' if identifier in ms else '…' if busy else '—')
                label(d,ui.face,299,y-8 if isinstance(sample,dict) else y,mark,92,16,False,WHITE if delay else MUTED,'r')
                if isinstance(sample,dict):
                    label(d,ui.face,299,y+10,'Сайт '+str(sample['http']),92,13,False,MUTED,'r')
            else:
                label(d,ui.face,39,y,title,166,17,False,WHITE,'l',True)
                if kind:label(d,ui.face,299,y,kind,91,14,False,MUTED,'r')
    return page.finish(focus)

def probe_list(nav,display,touch,ui,data):
    expected={row['id'] for row in data['servers']}
    expected.add('auto')
    measured={}
    limit=max(0,len(expected)-3)
    offset=0
    touch.rearm()
    nav.reset(('ping',data['revision']),time.monotonic(),0,False,.055)
    shown=None
    paint_at=0
    start_y=None
    complete=False
    end=time.monotonic()+86
    try:
        if not permitted():return None
        with channel(.8) as conn:
            conn.sendall(json.dumps(dict(action='ping',revision=data['revision'])).encode()+b'\n')
            buf=b''
            while permitted():
                check_alert(nav)
                events,turns=nav.read(touch,0)
                for kind,x,y,_ in events:
                    if kind=='down':start_y=y
                    if kind=='up':
                        if start_y is not None and start_y<40 and x<=50 and y<40:return None
                        if start_y is not None and start_y>=41 and abs(start_y-y)>22:
                            offset=max(0,min(limit,offset+(1 if start_y>y else -1)))
                        start_y=None
                for delta in turns:
                    if delta=='click':return None
                    offset=max(0,min(limit,offset+delta))
                now=time.monotonic()
                if now>end:return {'error':'timeout'}
                if complete:
                    if start_y is None:return {'times':measured}
                    time.sleep(.025)
                    continue
                if shown!=(offset,len(measured)) and now>=paint_at:
                    display.show(server_page(ui,data,offset,ms=measured,busy=True)[0])
                    shown=(offset,len(measured))
                    paint_at=now+.10
                if b'\n' not in buf:
                    if not select.select([conn],[],[],.08)[0]:continue
                    chunk=conn.recv(1024)
                    if not chunk:raise ValueError()
                    buf+=chunk
                    if len(buf)>2048:raise ValueError()
                    continue
                raw,buf=buf.split(b'\n',1)
                entry=json.loads(raw)
                if not isinstance(entry,dict):raise ValueError()
                if entry.get('error') in ERRORS:return dict(error=entry['error'])
                if entry=={'done':True} and set(measured)==expected:
                    complete=True
                    continue
                if set(entry) not in ({'id','ms'},{'id','ms','http'}):raise ValueError()
                uid,delay=entry['id'],entry['ms']
                if uid in measured or uid not in expected:raise ValueError()
                if delay is not None and (type(delay) is not int or not 1<=delay<=3500):raise ValueError()
                if 'http' in entry:
                    if delay is None or type(entry['http']) is not int or not 400<=entry['http']<=599:raise ValueError()
                    measured[uid]=dict(ms=delay,http=entry['http'])
                else:measured[uid]=delay
    except (OSError,ValueError,TypeError,KeyError,RecursionError):return dict(error='offline')
    finally:touch.rearm()

def count_networks():
    try:
        state=net_scope.read()
        names=net_scope.ordered(Wifi().profiles(),b'',state)
        enabled=state[1]
        return sum(net_scope.token(raw) in enabled for raw in names),len(names)
    except OSError:return None

def pick(nav,display,touch,ui,data):
    args=nav,display,touch,ui
    pos={}
    timings=_history.load(ping_network(data),data)
    while permitted():
        def draw(_ui,title,rows,offset,tool,empty,focus,compact):
            return server_page(ui,data,offset,focus,timings)
        rows=data.get('servers',[])
        items=['auto',*rows] if rows else []
        def restored(fresh):
            nonlocal data,rows,timings
            data=fresh
            rows=data.get('servers',[])
            timings=_history.load(ping_network(data),data)
            return ['auto',*rows] if rows else []
        with recover_list(data,restored) as update:
            k=choose_row(*args,'Серверы',items,painter=draw,position=pos,compact=True,tool=['ping','renew'],updates=update)
        if k=='back' or not permitted():return
        if k=='ping':
            if not rows:
                ui.feedback(display,'Нет серверов',(),seconds=1.2)
                continue
            before=ping_network(data)
            result=probe_list(*args,data)
            if not permitted():return
            after=ping_network(data)
            if before!=after:
                timings=_history.load(after,data)
                pos.clear()
                continue
            if result is None:continue
            if 'times' in result:
                timings=result['times']
                _history.save(after,data,timings)
                pos.clear()
                continue
        elif k=='renew':
            if 'error' in data or not rows:
                data=call('list')
                timings=_history.load(ping_network(data),data)
                if not data.get('servers'):
                    ui.feedback(display,'Нет подписки' if 'error' not in data else 'Нет связи со службой',(),seconds=1.2)
                continue
            result=progress(*args,'Серверы','Обновляю подписку…',lambda data=data:call('refresh',data))
        elif isinstance(k,tuple) and k[0]=='node':
            result=call('select',data,k[1])
        else:continue
        if not permitted():return
        if 'error' in result:
            error=result['error']
            ui.feedback(display,ERRORS.get(error,'Не удалось сохранить'),(),seconds=1.3)
            if error in ('stale','offline','scope'):
                data=call('list')
                timings=_history.load(ping_network(data),data)
                pos.clear()
            continue
        data=result
        if k!='renew':return
        timings=_history.load(ping_network(data),data)
        if selection(data)=='Нужен выбор':
            ui.feedback(display,'Сервер исчез',('Выберите другой сервер',),seconds=1.7)
        else:
            ui.feedback(display,'Список обновлён',('Серверов — '+str(len(data['servers'])),),seconds=1.1)
        pos.clear()
def show(nav,display,touch,ui):
    args=nav,display,touch,ui
    pos={}
    while permitted():
        data=call('list')
        counts=count_networks()
        def render(_ui,title,rows,offset,tool,empty,focus,compact):
            return menu(ui,data,counts,focus=focus)
        items=['strategy','servers','networks']
        def restored(fresh):
            nonlocal data
            data=fresh
            return items
        with recover_list(data,restored) as update:
            k=choose_row(*args,'VPN',items,painter=render,
                         position=pos,tool=('power','settings'),compact=True,updates=update)
        if k=='back' or not permitted():return
        if net_scope.held() and k!='networks':
            ui.feedback(display,'VPN выключен',('Ожидает активации',),seconds=1.2)
            continue
        if k=='power':
            try:net_scope.toggle_master(permitted)
            except OSError:
                if permitted():ui.feedback(display,'Не удалось сохранить',(),seconds=1.2)
        elif k=='networks':lcd_route.show(*args)
        elif k=='servers':pick(*args,data)
        elif k=='strategy':
            if not data.get('servers') or data['mode']=='off':
                ui.feedback(display,'Проверьте Guard',(),seconds=1.1)
                continue
            mode='always' if data['mode']=='auto' else 'auto'
            result=call('strategy',data,mode)
            if 'error' in result:ui.feedback(display,ERRORS[result['error']],(),seconds=1.2)
            else:ui.feedback(display,'VPN при сбое связи' if mode=='auto' else 'VPN постоянно',
                             ('В выбранных сетях',),seconds=1.15)

