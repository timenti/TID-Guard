"""Local panel preferences. Never edits the vendor's recovery or access settings."""
import json,os,tempfile,time
from functools import lru_cache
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

RELEASE='v0.9.5'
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

@lru_cache(maxsize=1)
def _ribbon():
    # One cross-section per quarter pixel of spread. Interpolating this small
    # table avoids line joints, flicker and a supersampled full-screen redraw.
    from math import exp
    from PIL import Image
    profile=Image.new('L',(97,544))
    levels=(63,96,152,247,187,115,82,55)
    for x in range(profile.width):
        for i,peak in enumerate(levels):
            y=272+x*(i-3.5)/3.5
            for j in range(int(y)-7,int(y)+8):
                gray=round(peak*exp(-((j-y)**2)/(10 if i==3 else 6)))
                if gray:profile.putpixel((x,j),max(gray,profile.getpixel((x,j))))
    def fade(x):
        t=max(0.,min(1.,(x-55)/36))
        return round(255*t*t*(3-2*t))
    row=bytes(map(fade,range(92)))
    return profile,Image.frombytes('L',(92,88),row*88)


# This renderer lives in the signed panel, including on devices that keep the
# original updater. It only observes the existing status file. The manager
# remains the sole authority for checks, writes, confirmation and rollback.
class UpdateView:
    titles={'starting':'Запуск обновления','checking':'Проверка обновлений',
            'loading':'Загрузка обновления','backup':'Резервная копия',
            'applying':'Установка обновления','verifying':'Проверка служб',
            'returning':'Восстановление','installed':'Обновление завершено',
            'failed':'Ошибка обновления'}
    def __init__(self,module):
        self.module=module
        self.poll=self.end=0
        self.stage=self.base=self.logo=None
        self.active=False
        self.last_good=0.

    def observe(self,now):
        if self.module is None:return None
        if now>=self.poll:
            import re
            try:item=self.module.read_result()
            except (OSError,ValueError,TypeError):item={}
            if not isinstance(item,dict):item={}
            state,tag=item.get('state'),item.get('tag','')
            if not isinstance(state,str):state=''
            if type(item.get('stamp')) is int and time.time()-item['stamp'] < -5:state=''
            if not isinstance(tag,str) or not re.fullmatch(r'v[0-9]{1,4}(?:\.[0-9]{1,4}){2}',tag):tag=''
            if not state and self.active and 0<=now-self.last_good<.65:
                # A transient read cannot end the animation or signal success.
                self.poll=now+.10
                return self.stage
            if state in self.titles and state in self.module.LABELS:
                self.stage=state,tag
                self.last_good=now
                self.active=True
            elif self.active:
                self.active=False
                self.end=now+2.4
                self.stage=(state,tag) if state in ('installed','failed') else None
            self.poll=now+(.20 if self.active else .75)
        return self.stage if self.active or now<self.end else None

    # Milestones, not a byte estimate. Completion requires the manager's
    # installed event. Interruptions never advance the bar to the end.
    milestones={'starting':0,'checking':1,'loading':2,'backup':3,
                'applying':4,'verifying':5,'installed':6}

    @staticmethod
    def _wordmark():
        # Guard's tid-shell.js home() on the 320 x 172 display. Render the
        # vector mark once, including the open stem on D and its cubic curves.
        from PIL import Image,ImageDraw
        mask=Image.new('L',(800,288))
        pen=ImageDraw.Draw(mask)
        def poly(points):
            pen.polygon([(round(x*8),round(y*8)) for x,y in points],fill=255)
        def bezier(a,b,c,d):
            def pos(t,i):
                r=1-t
                return a[i]*r**3+3*b[i]*r*r*t+3*c[i]*r*t*t+d[i]*t**3
            return [(pos(i/32,0),pos(i/32,1)) for i in range(33)]
        poly([(3,0),(41,0),(38,8),(25,8),(25,36),(15,36),(15,8),(0,8)])
        poly([(44,0),(54,0),(54,36),(44,36)])
        poly([(61,0)]+bezier((79,0),(92,0),(100,6),(100,18))+
             bezier((100,18),(100,30),(92,36),(79,36))+
             [(61,36),(61,14),(71,14),(71,28)]+
             bezier((79,28),(86,28),(90,25),(90,18))+
             bezier((90,18),(90,11),(86,8),(79,8))+[(58,8)])
        glyph=Image.new('L',(320,172))
        glyph.paste(mask.resize((124,45),Image.Resampling.LANCZOS),(98,54))
        face=Image.new('RGB',glyph.size)
        face.paste('#f6f8fc',mask=glyph)
        return face

    # Render only the margins. The field behind the wordmark stays RGB zero.
    # Shared by the foreground launcher, the updater and the artwork exporter.
    period=4.
    @staticmethod
    def _waves(frame,now,center=76):
        from math import sin,cos,tau
        from PIL import Image
        profile,fade=_ribbon()
        phase=tau*(now%UpdateView.period)/UpdateView.period
        for right in (False,True):
            # One moving spine with a strictly positive width. The strands
            # never cross, even when the two sides change direction.
            mesh=[]
            angle=phase+(.72 if right else 0)
            for x in range(0,93,2):
                t=x/92
                a=5.1*t-angle
                spine=sin(a)*14+cos(3.2*t+angle)*4
                width=13+6*cos(a-1.6)+1.5*sin(4*t+2*angle)
                u=width*4+.5
                v=272.5-176+(4 if right else -4)*spine
                if x:
                    mesh.append(((x-2,0,x,88),(px,py,px,py+352,u,v+352,u,v)))
                px,py=u,v
            mask=profile.transform((92,88),Image.Transform.MESH,mesh,Image.Resampling.BILINEAR)
            mask.paste(0,mask=fade)
            if right:mask=mask.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            x=228 if right else 0
            frame.paste('#e6efff',(x,center-44,x+92,center+44),mask)

    def splash(self,now,service=False):
        # The service artwork is export-only. It must not be inferred from
        # connectivity, failed startup or an update error.
        if self.logo is None:self.logo=self._wordmark()
        center=72 if service else 86
        frame=self.logo.crop((0,76-center,320,248-center))
        self._waves(frame,now,center)
        if service:
            from lcd_ink import pen
            from lcd_engine import face
            label(pen(frame),face,160,127,'Сервисный режим',306,17,False,'#c7c9cf','m')
        return frame

    def frame(self,stage,now,animate):
        from PIL import ImageDraw
        import lcd_engine as lcd
        from lcd_ink import pen
        from lcd_style import RED
        state,tag=stage
        if self.logo is None:self.logo=self._wordmark()
        if self.base is None or self.base[0]!=stage:
            frame=self.logo.copy()
            d=pen(frame)
            caption=self.titles[state]
            if tag and state in ('applying','installed'):caption+=' '+tag
            tone=RED if state in ('failed','returning') else MUTED
            label(d,lcd.face,160,127,caption,306,15,False,tone,'m')
            self.base=stage,frame
            self.began=now
            self.target=self.milestones.get(state,0)/6
            # A process rejoining an install must not start its bar at zero.
            self.origin=min(getattr(self,'value',self.target),self.target)
        frame=self.base[1].copy()
        elapsed=max(0.,now-self.began)
        if animate and state!='failed':
            self._waves(frame,now)
            if elapsed<.15 and state not in ('applying','verifying'):
                # Fade only the changing caption. Keep the mark and bar fixed.
                frame.paste(frame.crop((0,114,320,143)).point(
                    [round(i*(.32+.68*elapsed/.15)) for i in range(256)]*3),(0,114))
        # Interpolate only up to the last stage actually reported by TID.
        weight=min(1,elapsed/.42) if animate else 1
        self.value=self.origin+(self.target-self.origin)*(1-(1-weight)**3)
        d=ImageDraw.Draw(frame)
        d.rounded_rectangle((36,147,283,150),radius=2,fill='#303035')
        w=round(248*self.value)
        if w:d.rounded_rectangle((36,147,35+w,150),radius=min(w//2,2),fill=WHITE)
        if state in ('returning','failed'):
            d.rounded_rectangle((36,147,283,150),radius=2,fill='#673733')
        if animate and self.end and not self.active and state in ('installed','failed'):
            from lcd_engine import eased
            remaining=max(0.,self.end-now)
            if remaining<.18:
                gain=eased(remaining/.18)
                frame=frame.point([round(i*gain) for i in range(256)]*3)
        return frame


def update_settings(module,options,nav,display,touch,animate):
    from lcd_engine import frame_delay
    motion=UpdateView(module)
    def show(title,items,**kwargs):
        refresh=kwargs.get('refresh',0)
        if not refresh and not (motion.active or motion.end>time.monotonic()):
            return options(title,items,**kwargs)
        start=time.monotonic()
        motion.poll=0
        initial=motion.observe(start)
        finishing=not refresh and initial and not motion.active
        if not refresh and not initial:return options(title,items,**kwargs)
        until=motion.end if finishing else start+(refresh or .20)
        if not initial:motion.poll=start+.10
        touch.rearm()
        while True:
            now=time.monotonic()
            if now>=until or motion.observe(now)!=initial:
                if finishing:return options(title,items,**kwargs)
                return 'refresh'
            check_alert(nav)
            display.show(motion.frame(initial or ('starting',''),now,animate))
            cost=time.monotonic()-now
            delay=max(.002,frame_delay(cost,False)-cost) if animate else .12
            events,turns=nav.read(touch,min(delay,max(0,until-time.monotonic())))
            if 'click' in turns or any(k=='down' and t>=start for k,x,y,t in events):
                return 'back'
    module.run(show,RELEASE,UPDATER)


def settings_rows(cfg,ssid,route,brightness):
    # This same definition drives both the controller and the offline review.
    enabled=int(cfg['transition'])+int(cfg['icons'])
    return [('wifi','Wi-Fi','wifi3',ssid),
            ('vpn','VPN','vpn',route),
            ('screen','Экран','sun',str(brightness)+' %'),
            ('motion','Анимации','motion',('Выкл.','Частично','Вкл.')[enabled]),
            ('time','Дата и время','clock'),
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
        if res=='time':
            time_settings(nav,display,touch,ui,pos)
            continue
        if res=='updates':
            update_settings(updates_module(),options,nav,display,touch,cfg['icons'])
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


# The management action stays on the physical panel. Only Chrony's own
# configured sources are used. No new server, clock step or network route.
def _time_allowed():
    permit=Path('/run/tid-usr/permit')
    state=Path('/var/lib/tid-usr/isolation')
    try:
        return (not permit.is_symlink() and permit.is_file() and not state.is_symlink()
                and state.read_bytes()==b'local-open-v1\n')
    except OSError:
        return False

def _chrony(measure=False):
    import subprocess
    binary=next((p for p in ('/usr/bin/chronyc','/usr/sbin/chronyc') if os.access(p,os.X_OK)),None)
    if not binary:raise FileNotFoundError('chronyc')
    args=['burst','4/4'] if measure else ['-n','-c','tracking']
    if measure and not _time_allowed():raise PermissionError('isolation')
    result=subprocess.run([binary,*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=2,check=True,env={'LC_ALL':'C'})
    line=result.stdout.decode('ascii').strip()
    if measure:
        if line!='200 OK':raise ValueError('request refused')
        return
    return _clock_sample(line)

def _clock_sample(line):
    # chronyc -c tracking uses epoch seconds and an unscaled clock correction.
    # The refid and server address are never stored or shown.
    import math
    fields=line.split(',')
    if len(fields)!=14 or '\n' in line:raise ValueError('tracking format')
    stratum=int(fields[2])
    ref,offset,delay,dispersion=map(float,(fields[3],fields[4],fields[10],fields[11]))
    if not all(map(math.isfinite,(ref,offset,delay,dispersion))) or dispersion<0:
        raise ValueError('tracking values')
    if (fields[13]!='Normal' or not 1<=stratum<=15 or ref<=0 or
            fields[0].upper() in ('00000000','7F7F0101')):
        return None
    return ref,abs(offset)+abs(delay)/2+dispersion

def _valid_clock(sample,now,window):
    return sample is not None and -1<=now-sample[0]<=window and sample[1]<1

def _measure_clock(before,stop,progress):
    import subprocess
    if not _time_allowed():return 'blocked'
    if stop.is_set():return 'cancelled'
    _chrony(True)
    end=time.monotonic()+24
    waiting='timeout'
    while not stop.wait(.8) and time.monotonic()<end:
        if not _time_allowed():return 'blocked'
        try:sample=_chrony()
        except (OSError,ValueError,subprocess.SubprocessError):continue
        if sample is None or (before and sample[0]==before[0]):continue
        if time.monotonic()>=end:break
        if _valid_clock(sample,time.time(),30):return 'updated'
        if sample[1]>=1:
            waiting='adjusting'
            progress('adjusting')
    return waiting

_CLOCK_LOCK=None
def time_settings(nav,display,touch,ui,pos):
    import subprocess,threading
    from queue import SimpleQueue,Empty
    global _CLOCK_LOCK
    if _CLOCK_LOCK is None:_CLOCK_LOCK=threading.Lock()
    stop=threading.Event()
    events=SimpleQueue()
    state='checking'
    busy=True
    def worker(sync):
        if not _CLOCK_LOCK.acquire(blocking=False):
            events.put(('busy',False))
            return
        try:
            before=_chrony()
            if sync:
                status=_measure_clock(before,stop,lambda msg:events.put((msg,True)))
            elif not _time_allowed():status='blocked'
            elif _valid_clock(before,time.time(),3600):status='ok'
            elif before and before[1]>=1:status='adjusting'
            else:status='unknown'
        except (OSError,ValueError,subprocess.SubprocessError):
            status='unavailable'
        finally:
            _CLOCK_LOCK.release()
        events.put((status,False))
    def start(sync):
        try:threading.Thread(target=worker,args=(sync,),daemon=True).start()
        except RuntimeError:events.put(('unavailable',False))
    def changes(anchor,offset):
        nonlocal state,busy
        was_enabled=not busy and state!='blocked'
        try:
            while True:state,busy=events.get_nowait()
        except Empty:pass
        enabled=not busy and state!='blocked'
        if enabled!=was_enabled:return ([('sync',)] if enabled else []),0
    def tick():
        return int(time.time()),state,busy
    def paint(*args):
        return time_frame(ui,time.time(),state,busy)
    try:
        start(False)
        while True:
            result=choose_row(nav,display,touch,ui,'Дата и время',[],position=pos,
                              compact=True,painter=paint,repaint=tick,updates=changes)
            if result!='sync':return
            if not busy and state!='blocked':
                state,busy='waiting',True
                start(True)
    finally:
        stop.set()

def time_frame(ui,stamp,state,busy):
    from datetime import datetime
    from clockface import ZONE
    from lcd_engine import action_button
    from lcd_style import RED
    dt=datetime.fromtimestamp(stamp,ZONE)
    im,d=header(ui,'Дата и время')
    group(d,42,120)
    label(d,ui.face,17,65,dt.strftime('%H:%M:%S'),151,26,True)
    label(d,ui.face,300,65,dt.strftime('%d.%m.%Y'),126,18,False,WHITE,'r')
    rule(d,86,17)
    label(d,ui.face,17,104,'МСК · UTC+3',111,15,False,MUTED)
    value={'checking':'Проверка…','ok':'Синхронизировано','unknown':'Нет свежих данных',
           'waiting':'Ждём ответ…','updated':'Время обновлено','timeout':'Нет ответа',
           'adjusting':'Идёт коррекция','unavailable':'Служба недоступна',
           'blocked':'Доступ закрыт','busy':'Проверка занята'}[state]
    tone=RED if state in ('timeout','unavailable','blocked') else MUTED
    label(d,ui.face,300,104,value,168,15,False,tone,'r')
    box=(3,127,316,169)
    enabled=not busy and state!='blocked'
    text='Синхронизировать' if enabled else 'Синхронизация…' if busy else 'Недоступно'
    if state=='checking':text='Проверяем время…'
    action_button(ui,d,box,text,primary=enabled,enabled=enabled)
    return im,[('back',BACK)]+([('sync',box)] if enabled else [])

