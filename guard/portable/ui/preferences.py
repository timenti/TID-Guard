"""Local panel preferences. Never edits the vendor's recovery or access settings."""
import json,os,tempfile,time
from pathlib import Path
from tid_ui import header,label,group,rule,put,arrow,toggle,WHITE,MUTED,BACK
from lcd_engine import bar_segment
from touch_ui import choose_row,check_alert
from panel import Gesture

PATH=Path('/var/lib/tid-panel/prefs.json')
LIGHT=Path('/sys/class/backlight/backlight')
DEFAULT={'delay':5,'transition':True,'icons':True}

def load():
    values=dict(DEFAULT)
    try:
        cfg=json.loads(PATH.read_text())
        for key in values:
            if type(cfg.get(key)) is type(values[key]):values[key]=cfg[key]
        if values['delay'] not in (3,4,5):values['delay']=5
        if type(cfg.get('level')) is int and 5<=cfg['level']<=100:values['level']=cfg['level']
    except (OSError,ValueError,AttributeError):pass
    return values

def save(cfg,key,val):
    data=dict(cfg,**{key:val})
    PATH.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    f=tempfile.NamedTemporaryFile(dir=PATH.parent,delete=False)
    try:
        with f:
            f.write(json.dumps(data).encode());f.flush();os.fsync(f.fileno())
        os.replace(f.name,PATH)
    except BaseException:
        Path(f.name).unlink(missing_ok=True)
        raise
    cfg.update(data)

def level(value=None):
    cap=int((LIGHT/'max_brightness').read_text())
    if value is not None:
        (LIGHT/'brightness').write_text(str(max(1,round(cap*max(5,min(100,value))/100))))
    return round(int((LIGHT/'brightness').read_text())*100/max(cap,1))

def account_count(client):
    # This read-only visitor operation never arms an invitation.
    try:
        with client._checked_socket() as s:
            s.settimeout(.18)
            s.sendall(b'{"op":"visitors"}\n{"op":"accounts"}\n')
            with s.makefile('rb') as r:
                reply=json.loads(r.readline(131073))
            if reply.get('ok') and isinstance(reply.get('rows'),list):return len(reply['rows'])+1
    except Exception:pass
    return None

TRACK_START,TRACK_END=52,263

def surface(ui,title,value,seconds):
    im,d=header(ui,title)
    group(d,41,116)
    label(d,ui.face,22,61,'Яркость',180)
    label(d,ui.face,296,61,str(value)+' %',84,15,False,MUTED,'r')
    put(im,'sun',27,92);put(im,'sun',292,92)
    bar_segment(d,(TRACK_START,90,TRACK_END,94),2,fill='#464649')
    x=TRACK_START+round((TRACK_END-TRACK_START)*value/100)
    bar_segment(d,(TRACK_START,90,x,94),2,fill=WHITE)
    d.ellipse((x-11,81,x+11,103),fill=WHITE)
    group(d,121,169)
    label(d,ui.face,22,145,'Возврат к часам',208)
    label(d,ui.face,278,145,str(seconds)+' с',60,15,False,MUTED,'r')
    arrow(d,296,145)
    return im

def brightness(nav,display,touch,ui,cfg):
    from lcd_engine import PassivePage
    page=PassivePage(nav,('brightness',),'Экран',cfg['transition'])
    if page.skip:return 'back'
    press=page.press
    value=level()
    nav.last=time.monotonic()
    touch.rearm()
    now=time.monotonic()
    armed=now+.045
    nav.reset('light',now,delay=.045)
    g=Gesture(armed);drag=False;dirty=True
    while time.monotonic()-nav.last<60:
        if page.due(time.monotonic()) or dirty:
            display.show(page.paint(surface(ui,'Экран',value,cfg['delay']),time.monotonic(),ui.face))
            dirty=False
        if not drag:check_alert(nav)
        events,turns=nav.read(touch,page.delay(time.monotonic()))
        before=value;done=False
        for e in events:
            k,x,y,stamp=e
            if stamp<armed:continue
            capture,pick=page.event(e,time.monotonic(),armed,g)
            if pick:return pick
            if capture:
                drag=False;dirty=True
                continue
            if k=='down':drag=68<=y<=115
            if drag:
                if k in ('move','down','up'):value=max(5,min(100,round((x-TRACK_START)*100/(TRACK_END-TRACK_START))))
                if k not in ('move','down'):drag=False;done=True
            else:
                hit=g.event(*e,time.monotonic(),[('back',BACK),('delay',(2,121,317,169))])
                press.track(g,e,time.monotonic())
                if hit:return hit
        for turn in turns:
            capture,pick=page.turn(turn,time.monotonic())
            if pick:return pick
            if capture:
                dirty=True
                continue
            if turn=='click':return 'back'
            value=max(5,min(100,value+5*turn));done=True
        if value!=before:value=level(value);dirty=True
        if done and cfg.get('level')!=value:save(cfg,'level',value)
    return 'back'

SECURITY=[('guests','Вход и права гостей','people'),
          ('storage','Доступ к дискам','devices'),
          ('sessions','Активные сеансы','sessions')]

RELEASE='v0.9.0'
UPDATER=Path('/usr/local/libexec/tid-release.pyz')
def updates_module():
    if not UPDATER.is_file() or UPDATER.is_symlink():return None
    st=UPDATER.stat()
    if st.st_uid or st.st_mode & 0o022:return None
    import sys
    if str(UPDATER) not in sys.path:sys.path.append(str(UPDATER))
    import tid_update_ui
    tid_update_ui.install_icon()
    return tid_update_ui

def settings_rows(cfg,ssid,route,brightness):
    # This same definition drives both the controller and the offline review.
    enabled=int(cfg['transition'])+int(cfg['icons'])
    return [('wifi','Wi-Fi','wifi3',ssid),
            ('vpn','VPN','vpn',route),
            ('screen','Экран','sun',str(brightness)+' %'),
            ('motion','Анимации','motion',('Выкл.','Частично','Вкл.')[enabled]),
            ('security','Безопасность','shield'),('log','Журнал','log')]+([('updates','Обновления','updates')] if updates_module() else [])

def delay_rows(seconds):
    return [(n,str(n)+' с','clock','Выбрано' if n==seconds else '') for n in (3,4,5)]

def motion_rows(cfg):
    return [('transition','Переходы экранов','motion',cfg['transition']),
            ('icons','Значки уведомлений','notifications',cfg['icons'])]

def settings(nav,display,touch,ui,cfg,position=None):
    # Only list offsets, stable row keys and the parent page survive a child.
    # No dialog, approval, gesture or user data is resumed.
    pos={} if position is None else position
    parent=pos.pop('return_page',None)
    def options(title,items,painter=None,empty='Список пуст',tool=None,refresh=0):
        return choose_row(nav,display,touch,ui,title,items,position=pos,compact=True,painter=painter,empty=empty,tool=tool,refresh=refresh)
    while True:
        import lcd_route
        from wifi_link import Wifi
        res=parent or options('Настройки',settings_rows(cfg,Wifi().home()[0],lcd_route.menu_name(),level()))
        parent=None
        if res=='back':return
        if res=='updates':
            updates_module().run(options,RELEASE,UPDATER)
            continue
        if res in ('wifi','vpn'):return res
        if res=='screen':
            while brightness(nav,display,touch,ui,cfg)=='delay':
                val=options('Возврат к часам',delay_rows(cfg['delay']))
                if val!='back':save(cfg,'delay',val)
        if res=='motion':
            while True:
                k=options('Анимации',motion_rows(cfg))
                if k=='back':break
                save(cfg,k,not cfg[k])
        if res=='security':
            k=options('Безопасность',SECURITY)
            if k!='back':
                pos['return_page']='security'
                return k
        if res=='log':
            from guard_history import FILE
            from journal_ui import Browser
            journal=pos.pop('browse_log',None) or Browser(FILE)
            selected=journal.run(nav,display,touch,ui)
            if selected is not None:
                pos['return_page']='log'
                pos['browse_log']=journal
                return selected

