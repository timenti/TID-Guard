"""Local panel preferences. Never edits the vendor's recovery or access settings."""
import json,os,tempfile,time
from pathlib import Path
from tid_ui import header,label,group,rule,put,arrow,toggle,WHITE,MUTED,BACK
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
    with tempfile.NamedTemporaryFile(dir=PATH.parent,delete=False) as f:
        f.write(json.dumps(data).encode());f.flush();os.fsync(f.fileno())
    os.replace(f.name,PATH)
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

def surface(ui,title,value,seconds):
    im,d=header(ui,title)
    group(d,41,116)
    label(d,ui.face,22,61,'Яркость',180)
    label(d,ui.face,296,61,str(value)+' %',84,15,False,MUTED,'r')
    put(im,'sun',27,92);put(im,'sun',292,92)
    d.rounded_rectangle((48,90,268,94),2,fill='#464649')
    x=48+round(2.2*value)
    d.rounded_rectangle((48,90,x,94),2,fill=WHITE)
    d.rounded_rectangle((x-14,82,x+14,102),10,fill=WHITE)
    group(d,121,169)
    label(d,ui.face,22,145,'Возврат к часам',208)
    label(d,ui.face,278,145,str(seconds)+' с',60,15,False,MUTED,'r')
    arrow(d,296,145)
    return im

def brightness(nav,display,touch,ui,cfg):
    value=level()
    nav.last=time.monotonic()
    touch.rearm()
    now=time.monotonic()
    armed=now+.045
    nav.reset('light',now,delay=.045)
    g=Gesture(armed);drag=False;dirty=True
    while time.monotonic()-nav.last<60:
        if dirty:display.show(surface(ui,'Экран',value,cfg['delay']));dirty=False
        if not drag:check_alert(nav)
        events,turns=nav.read(touch,.25)
        before=value;done=False
        for e in events:
            k,x,y,stamp=e
            if stamp<armed:continue
            if k=='down':drag=68<=y<=115
            if drag:
                if k in ('move','down','up'):value=max(5,min(100,round((x-48)/2.2)))
                if k not in ('move','down'):drag=False;done=True
            else:
                hit=g.event(*e,time.monotonic(),[('back',BACK),('delay',(2,121,317,169))])
                if hit:return hit
        for turn in turns:
            if turn=='click':return 'back'
            value=max(5,min(100,value+5*turn));done=True
        if value!=before:value=level(value);dirty=True
        if done and cfg.get('level')!=value:save(cfg,'level',value)
    return 'back'

SECURITY=[('guests','Вход и права гостей','people'),
          ('storage','Доступ к дискам','devices'),
          ('sessions','Активные сеансы','sessions')]

def settings(nav,display,touch,ui,cfg,position=None):
    # Only list offsets, stable row keys and the parent page survive a child.
    # No dialog, approval, gesture or user data is resumed.
    pos={} if position is None else position
    parent=pos.pop('return_page',None)
    def options(title,items,painter=None,empty='Список пуст',tool=None):
        return choose_row(nav,display,touch,ui,title,items,position=pos,compact=True,painter=painter,empty=empty,tool=tool)
    while True:
        enabled=cfg['transition']+cfg['icons']
        res=parent or options('Настройки',[('screen','Экран','sun',str(level())+' %'),
            ('motion','Анимации','motion',['Выкл.','Частично','Вкл.'][enabled]),
            ('security','Безопасность','shield'),('log','Журнал','log')])
        parent=None
        if res=='back':return
        if res=='screen':
            while brightness(nav,display,touch,ui,cfg)=='delay':
                val=options('Возврат к часам',[(n,str(n)+' с','clock','Выбрано' if n==cfg['delay'] else '') for n in (3,4,5)])
                if val!='back':save(cfg,'delay',val)
        if res=='motion':
            while True:
                k=options('Анимации',[('transition','Переходы между экранами','motion',cfg['transition']),
                    ('icons','Значки уведомлений','devices',cfg['icons'])])
                if k=='back':break
                save(cfg,k,not cfg[k])
        if res=='security':
            k=options('Безопасность',SECURITY)
            if k!='back':
                pos['return_page']='security'
                return k
        if res=='log':
            from guard_history import page as history
            before=pos.pop('pages',[None])
            while True:
                batch=history(before=before[-1],limit=61)
                entries=[(row[0],row[2],'log',row[1].partition(' ')[2][:5]) for row in batch[:60]]
                if len(batch)>60:entries.append(('older','Более ранние','clock'))
                key=options('Журнал',entries,empty='Пока нет событий',tool=('newest','clock'))
                if key=='back':break
                if key=='newest':before=[None];pos['Журнал']=0;continue
                if key=='older':before.append(batch[59][0]);pos['Журнал']=0;continue
                pos['return_page']='log'
                pos['pages']=before
                return key

