"""Standalone home loop for the TID panel."""
import time,select,sqlite3,os,sys,runpy
from functools import lru_cache
from pathlib import Path
from approval import ApprovalError,ApprovalClient
from controls import Controls
from clockface import clock,ClockMotion
from lcd_engine import frame_delay,Dissolve,PressMotion
from lcd_style import FRAME,MAX_FPS
from hardware import TouchDevice,Framebuffer
from panel import Gesture
MENU_IDLE=4.8  # Leave a little headroom for drawing before the five-second mark.
JOURNAL_IDLE=60
WEB_INTERVAL=.19
STARTUP_SECONDS=1.6
_first_open=True


@lru_cache(maxsize=1)
def _radii():
    # A reusable distance map. Animation only changes a 256-entry opacity table.
    from PIL import Image
    return Image.radial_gradient('L')


class HoldExit:
    """One continuous physical contact on the clock or launcher."""
    duration=5.
    tap_limit=.30
    frames=round(duration*MAX_FPS)
    rewind=.24

    def __init__(self):
        self.reset()

    def reset(self):
        self.start=self.origin=self.point=self.contact=self.return_at=None
        self.frame=-1
        self.next=0.
        self.amount=0.
        self.background=None
        self.levels={}

    @property
    def active(self):
        return self.start is not None or self.return_at is not None

    def cancel(self,now):
        if self.start is None:return
        self.start=self.contact=None
        if self.frame<0:
            self.reset()
            return
        self.return_at=self.next=now
        self.reverse_from=self.amount

    def inside(self,x,y):
        return (0<=x<320 and 0<=y<172 and (self.origin is None or
                max(abs(x-self.origin[0]),abs(y-self.origin[1]))<=14))

    def event(self,event,armed,now,contact):
        kind,x,y,stamp=event
        fresh=armed<=stamp<=now+.05 and now-stamp<=.85
        if self.start is None:
            if kind!='down' or not fresh:return None
            self.reset()
            if not self.inside(x,y):return None
            self.start=stamp
            self.origin=self.point=x,y
            self.contact=contact
            # Short taps only depress the tile. The exit overlay must never
            # flash while a normal menu activation is still possible.
            self.next=stamp+self.tap_limit
            return 'begin'
        if fresh and stamp>=self.start and self.inside(x,y):
            if kind=='move' and contact==self.contact:
                self.point=x,y
                return 'hold'
            if kind=='up' and stamp-self.start<self.tap_limit:
                self.cancel(now)
                return 'tap'
        self.cancel(now)
        return 'cancel'

    def tick(self,now):
        if not self.active or now<self.next:return False
        from lcd_engine import eased
        if self.return_at is not None:
            t=(now-self.return_at)/self.rewind
            if t>=1:
                self.reset()
            else:
                self.amount=self.reverse_from*(1-eased(max(0,t)))
                self.next=now+FRAME
            return True
        elapsed=now-self.start
        if elapsed>self.duration+.35:
            self.cancel(now)
            return True
        self.frame=min(self.frames,int(elapsed*MAX_FPS+1e-8))
        self.amount=eased(max(0.,min(1.,(elapsed-self.tap_limit)/.27)))
        self.next=self.start+self.duration*min(1,(self.frame+1)/self.frames)
        if self.next<=now and self.frame<self.frames:self.next=now+.005
        return True

    def confirmed(self,touch,now):
        from hardware import physical_to_logical
        if self.frame!=self.frames or self.contact is None or not self.duration<=now-self.start<=self.duration+.35:
            return False
        try:
            pressed,ids,xy,_=touch._state()
            active=[(i,n) for i,n in enumerate(ids) if n>=0]
            if not pressed or active!=[self.contact] or touch.parser.contact_interrupted:return False
            return self.inside(*physical_to_logical(*xy[self.contact[0]]))
        except (OSError,ValueError,ApprovalError,IndexError):
            return False

    def paint(self,image,face,animate=True):
        if self.frame<0 or not self.amount:return
        from PIL import Image,ImageFilter
        import lcd_style as style
        from lcd_engine import pen,bar_segment
        from tid_ui import label
        if self.background is None:self.background=image.copy()
        # Blur only while entering/leaving. Reuse the six small LCD surfaces.
        level=round(self.amount*6)
        if level not in self.levels:
            self.levels[level]=self.background.filter(ImageFilter.GaussianBlur(level*.92))
        backdrop=self.levels[level]
        layer=Image.blend(backdrop,Image.new('RGB',image.size,'black'),.50)
        elapsed=max(0.,self.duration*self.frame/self.frames-self.tap_limit)
        phase=elapsed/(self.duration-self.tap_limit)
        # Keep the existing ripple speed and caption timing independent of
        # the safety hold. Only the progress bar follows the full deadline.
        motion=elapsed/1.70
        if animate:
            from math import exp
            x,y=self.point
            def alpha(i):
                radius=i*.708
                delta=(radius-motion*135+14.7)%29.4-14.7
                fade=max(0.,1-radius/106)**1.5
                return round(fade*(148*exp(-delta*delta/2.5)+49*exp(-delta*delta/31)))
            mask=_radii().point([alpha(i) for i in range(256)])
            layer.paste((225,229,238),(x-128,y-128,x+128,y+128),mask)
        d=pen(layer)
        t=(motion-.36)/.065
        title='Выход из TID' if t<.5 else 'Отпустите для отмены'
        shade=round(246-178*max(0,1-abs(2*t-1))) if animate else 246
        label(d,face,160,22,title,295,22 if t<.5 else 19,True,(shade,)*3,'m')
        bar_segment(d,(46,41,273,46),3,'#454549')
        bar_segment(d,(46,41,46+round(227*phase),46),3,style.WHITE)
        if self.amount<1:
            layer=Image.blend(backdrop,layer,self.amount)
            layer=Image.blend(image,layer,min(1.,self.amount*2))
        image.paste(layer)


@lru_cache(maxsize=1)
def _menus():
    # The same installed modules and singleton lock as the standalone apps.
    # Cache only their code. Channels, models, and decisions are per opening.
    import loop
    guests=Path(loop.__file__).resolve().parents[1]/'Guests/main.py'
    path=sys.path[:]
    try:
        guest=runpy.run_path(str(guests))
        return guest['lock_app'],guest['Panel'],guest['account_menu'],loop._sessions
    finally:
        sys.path[:]=path

def local_menu(key,nav,display,touch,ui):
    try:
        lock,Peer,account,sessions=_menus()
        fd=lock()
        try:
            if key=='guests':
                peer=Peer()
                try:account(peer,ui,touch,display,nav)
                finally:peer.close()
            elif key=='sessions':
                sessions(nav,ApprovalClient(),display,touch,ui,guard=False)
            else:raise ValueError('unknown local menu')
        finally:os.close(fd)
    except (OSError,ValueError,KeyError,ApprovalError,ImportError):
        ui.feedback(display,'Связь прервана',('Повторите попытку',),seconds=1.2)
    finally:
        touch.rearm()
        nav.last=time.monotonic()

def read_home(nav,touch,timeout,feed):
    if feed.socket is None:return nav.read(touch,timeout)
    # Wake from the same wait as touch and encoder. No thread, idle polling
    # or background redrawing. Never use this path inside a working submenu.
    ready=select.select([feed.socket,touch.fd,*nav.fds],[],[],max(0.,timeout))[0]
    if feed.socket in ready:feed.drain(time.monotonic())
    return nav.read(touch,0) if touch.fd in ready or any(fd in ready for fd in nav.fds) else ([],[])

BOOT_COVER=Path('/run/tid-panel-boot-cover')

_prepared_view=None

def prepare_boot():
    # Pure imports and CPU work during the driver's start. Use the same
    # renderer for the first frame and its continuation in the normal loop.
    global _prepared_view
    from preferences import UpdateView
    from hardware import encode_physical
    import wifi_panel,home25,lcd_route
    view=UpdateView(None)
    initial=view.splash(0.)
    encode_physical(initial,16)
    _prepared_view=view,initial

def early_splash(visible,playing):
    # No touch, menu, network calls or second renderer before vendor startup.
    from preferences import load,_time_allowed
    if not _prepared_view or not _time_allowed() or not load()['icons']:return
    view,initial=_prepared_view
    display=Framebuffer()
    try:
        display.show(initial)
        time.sleep(.06)
        if not visible():return
        start=time.monotonic()
        while playing():
            now=time.monotonic()
            image=view.splash(now-start)
            if not playing():break
            display.show(image)
            time.sleep(max(.002,FRAME-(time.monotonic()-now)))
    finally:display.close()

def first_light():
    if not BOOT_COVER.is_file():return False
    from screen import reveal
    time.sleep(.06)
    reveal()
    return not BOOT_COVER.exists()

def startup_touch(display):
    """Only before the clock. Never retry a gesture, approval or input session."""
    try:
        return TouchDevice()
    except ApprovalError as exc:
        if exc.args!=('uncertain_touch_state',):raise

    # A cold sensor can disagree on BTN_TOUCH and active slots. Reopen with
    # all hardware checks intact. Discard the whole interval until two clean
    # released samples with no intervening input. Never manufacture a release.
    start=time.monotonic()
    deadline=start+6
    shown=False
    while time.monotonic()+.16<deadline:
        time.sleep(.08)
        if not shown and time.monotonic()-start>=.4:
            from lcd_engine import surface,face
            from lcd_style import WHITE,MUTED
            image,draw=surface()
            draw.text((160,69),'Отпустите экран',font=face(23,True),anchor='mm',fill=WHITE)
            draw.text((160,104),'Проверка сенсора',font=face(17),anchor='mm',fill=MUTED)
            display.show(image)
            first_light()
            shown=True
        candidate=None
        try:
            candidate=TouchDevice()
            if candidate.parser.touching or select.select([candidate.fd],[],[],.08)[0]:continue
            candidate.rearm()
            if candidate.parser.touching or time.monotonic()>=deadline:continue
            if select.select([candidate.fd],[],[],0)[0]:continue
            ready,candidate=candidate,None
            return ready
        except ApprovalError as exc:
            if exc.args!=('uncertain_touch_state',):raise
        finally:
            if candidate is not None:candidate.close()
    raise ApprovalError('uncertain_touch_state')

def _return_to_service():
    """Only User APP re-entry hands the LCD back to the managed launcher."""
    if sys.platform!='linux':return False
    try:
        scopes=Path('/proc/self/cgroup').read_text('ascii').splitlines()
    except (OSError,ValueError):
        return False
    if not any(row in ('0::/system.slice/kvmcomm.service',
                       '1:name=systemd:/system.slice/kvmcomm.service') for row in scopes):
        return False
    # A standalone User APP without the TID unit still runs in place.
    if not Path('/etc/systemd/system/tid-panel.service').is_file():return False
    import subprocess
    from preferences import _time_allowed
    # The first Desk setup is a native User App until the owner finishes
    # provisioning. Only a verified panel session gets a managed display later.
    from wifi_link import desk_station
    if desk_station():
        if not Path('/etc/tid-suite/desk.active').is_file():return False
    elif not _time_allowed():return True
    # screen.ready_display waits for the stock child to exit and free the
    # desk lock. Queue one normal start, never wait for the LCD or replace
    # a shutdown job. A rejected or ambiguous request must not open a second UI.
    try:
        subprocess.run(['/usr/bin/systemctl','--no-block','--job-mode=fail',
            '--no-ask-password','start','tid-panel.service'],check=True,timeout=2,
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except (OSError,subprocess.SubprocessError):
        print('TID panel start unavailable',flush=True)
    return True


def choose(focus,desk,sleeping=False):
    # A resumed desktop (USR), child app or ReturnHome is not a new launch.
    global _first_open
    launch,_first_open=_first_open and sleeping,False
    if launch and _return_to_service():return 4
    display=touch=None
    try:
        display=Framebuffer()
        touch=startup_touch(display) if sleeping else TouchDevice()
        with Controls() as nav:
            from touch_ui import ReturnHome
            next_check=0
            def pending():
                nonlocal next_check
                now=time.monotonic()
                if now<next_check:return False
                next_check=now+1
                desk.alerts_enabled=False
                desk.poll()
                return desk.urgent()
            nav.pending_alert=pending
            while True:
                try:return run(focus,desk,nav,display,touch,sleeping,launch=launch)
                except ReturnHome:
                    touch.rearm()
                    focus,sleeping,launch=-1,False,False
    finally:
        if touch:touch.close()
        if display:display.close()

class UpdateIdle:
    """Revoke idle permission on the edge, including before blocking menus."""
    def __init__(self,module,tag,updater):
        self.module=module
        self.tag,self.updater=tag,updater
        self.last=None
        self.clear=None

    def report(self,now,clear):
        if self.module is None:return
        elapsed=None if self.last is None else now-self.last
        if self.clear==clear and elapsed is not None and 0<=elapsed<3:return
        try:
            # A paused panel cannot vouch for the intervening time. Clear the
            # old marker even when running with the original 0.9.2 updater.
            if clear and (elapsed is None or elapsed<0 or elapsed>=10):
                self.module.idle(now,False,self.tag,self.updater)
            self.module.idle(now,clear,self.tag,self.updater)
        except Exception:
            self.clear=self.last=None
            return
        self.clear,self.last=clear,now


def run(focus,desk,nav,display,touch,sleeping,*,launch=False):
    from touch_ui import Timeline
    from guard_history import FILE
    from panel import Screen,wrap
    from preferences import settings,account_count,load,level,updates_module,RELEASE,UPDATER
    try:maintenance=updates_module()
    except Exception:maintenance=None
    from preferences import UpdateView
    global _prepared_view
    prepared,_prepared_view=_prepared_view,None
    if launch and prepared is not None:
        progress,prepared_image=prepared
        progress.module=maintenance
    else:
        progress=UpdateView(maintenance)
        prepared_image=None
    update_idle=UpdateIdle(maintenance,RELEASE,UPDATER)
    update_idle.report(time.monotonic(),False)
    import lcd_route
    from wifi_panel import Wifi,networks
    cfg=load()
    from preferences import apply_zone,start_clock_watch,NoticeBook
    notices=NoticeBook(cfg,maintenance)
    apply_zone(cfg)
    desk.animate=cfg['icons']
    if 'level' in cfg:
        try:level(cfg['level'])
        except (OSError,ValueError):pass
    radio=Wifi()
    home_refresh=0
    positions={}
    return_log=False
    idle=cfg['delay']-.2
    screen=Screen()
    def open_section(section):
        nonlocal idle,journal,return_log,focus,last,refresh,home_refresh
        return_log=False
        try:
            if section=='settings':
                while True:
                    key=settings(nav,display,touch,screen,cfg,positions,notices)
                    if key in ('guests','sessions'):
                        local_menu(key,nav,display,touch,screen)
                        continue
                    if key=='wifi':
                        networks(nav,display,touch,screen,radio)
                        continue
                    if key=='vpn':
                        import vpn_menu
                        vpn_menu.show(nav,display,touch,screen)
                        continue
                    if key!='storage':break
                    from device_panel import manage
                    manage(desk,display,touch,nav,screen,settings_only=True)
                if key is not None:
                    journal=key
                    desk.log=return_log=True
            elif section=='sessions':local_menu('sessions',nav,display,touch,screen)
        except (OSError,ValueError,TimeoutError,sqlite3.Error):
            screen.feedback(display,'Настройки недоступны',(),seconds=1.2)
        idle=cfg['delay']-.2
        desk.animate=cfg['icons']
        indicator.poll=0
        focus=-1;last=None;refresh=home_refresh=0
        nav.last=time.monotonic()
    journal=None
    fade=Dissolve()
    from home25 import Indicator
    indicator=Indicator()
    clock_motion=ClockMotion()
    leave=HoldExit()
    press=PressMotion()
    from lcd_engine import navigation,_HOME
    flow=navigation(nav)
    flow.clear()
    animation=0
    def present(now,change=None):
        if update_stage:image=progress.frame(update_stage,now,cfg['icons'])
        elif splashing:
            image=progress.splash(now-started)
            if cfg['transition'] and until-now<fade.duration:
                from lcd_engine import eased
                gain=eased((until-now)/fade.duration)
                image=image.point([round(i*gain) for i in range(256)]*3)
        else:image=clock_motion.render(minute,(count,devices,notice),now) if show_clock else desk.paint(focus)
        if home_visible:
            indicator.paint(image)
            image=flow.paint(image,now).copy()
            if leave.start is not None and leave.background is None:
                leave.background=image.copy()
            press.paint(image)
            leave.paint(image,screen.face,cfg['icons'])
        elif clock_exit and leave.active:
            # The idle clock is cached. Never paint a gesture into its source.
            image=image.copy()
            leave.paint(image,screen.face,cfg['icons'])
        just_icon=(change is None and fade.source is None and desk.card and
                   desk.card[0] in (1,2,4,6) and hasattr(display,'show_icon'))
        previous=fade.last
        image=fade.frame(image,now,change)
        if just_icon:
            if previous!=image:display.show_icon(image,previous)
        else:display.show(image)
        # Signal readiness once per transition, after writing the full
        # verification frame. No persistent state or writes on idle ticks.
        if change is not None and update_stage==('verifying',RELEASE):
            try:
                Path('/run/tid-panel/verified-frame').write_text(RELEASE+' '+str(os.getpid()),'ascii')
            except OSError:pass
        # Skip missed frames instead of accumulating work after a slow draw.
        # Back off dynamically on small boards, including conversion and write.
        cost=max(0,time.monotonic()-now)
        return now+frame_delay(cost,fade.source is not None)
    focus=-1
    last=None
    refresh=0
    web=0
    wake=0
    cold=False
    started=until=0.
    if sleeping:
        from preferences import _time_allowed
        # Paint before the first local RPC. No sleeps, no extra render loop.
        nav.last-=idle
        minute=int(time.time()//60)
        trial=Path('/run/tid-panel/wlan-r265d1.trial')
        opening=(launch and not desk.card and not desk.log and not trial.exists()
                 and _time_allowed())
        stage=progress.observe(time.monotonic()) if opening else None
        if stage:
            initial=progress.frame(stage,time.monotonic(),cfg['icons'])
        elif opening and cfg['icons']:
            initial=prepared_image if prepared_image is not None else progress.splash(0.)
        else:
            initial=clock(minute)
        display.show(initial)
        # Light the actual first frame before the first potentially slow RPC.
        # Only a cold, uncovered splash can outlive a temporarily offline desk.
        cold=first_light()
        if opening and not stage and cfg['icons']:
            started=time.monotonic()
            until=started+STARTUP_SECONDS
            if cold:print('TID boot splash visible',flush=True)
        if not (stage or until):
            # A first-boot update is healthy only after the actual clock frame.
            try:trial.replace(trial.with_suffix('.frame'))
            except OSError:pass
        fade.frame(initial,time.monotonic(),False)
    start_clock_watch()
    while True:
        now=time.monotonic()
        if now>=refresh:
            desk.alerts_enabled=not desk.log
            desk.poll()
            desk.alerts_enabled=False
            now=time.monotonic()
            refresh=now+(.52 if desk.transfers else .78)
            web=min(refresh,now+WEB_INTERVAL)
        elif not desk.log:
            if now>=web and desk.live and desk.had_feed and not desk.offline:
                desk.poll_web_events()
                now=time.monotonic()
                web=now+WEB_INTERVAL
                if refresh-web<.055:web=refresh
            desk.schedule(now)
        if desk.card or desk.log or desk.offline or desk.live:
            update_idle.report(now,False)
        if desk.card and desk.card[0]==3:
            from device_panel import manage
            desk.card=None
            sleeping=False
            manage(desk,display,touch,nav,screen,request_only=True)
            last=None
            focus=-1
            refresh=0
            nav.last=time.monotonic()
            continue
        # An informational card always fades back to the clock, even if it
        # arrived over the launcher. Explicit navigation resets last below.
        ended=last and last[0]=='card' and last[1][0] not in (0,3)
        if not desk.card and not desk.log and (ended or (now-nav.last>=idle and not leave.active)):
            sleeping=True
        if desk.log and not desk.card and now-nav.last>=JOURNAL_IDLE:
            sleeping=True
            if return_log:
                positions.pop('browse_log',None)
                positions.pop('return_page',None)
                return_log=False
            desk.log=False
            desk.rows=[]
            focus=-1
        if desk.log and not desk.card and not sleeping:
            if journal is None:
                journal=Timeline(FILE)
            if last!='journal':
                touch.rearm()
                nav.reset('journal',now,0,False,.045)
                armed=now+.045
                display.show(journal.paint(screen,wrap))
                last='journal'
            events,turns=nav.read(touch,min(1.,refresh-time.monotonic()))
            prev=(journal.cursor,journal.part)
            dirty=False
            a=None
            for event in events:
                if event[3]<armed:continue
                a=journal.touch(event,time.monotonic())
                if a:break
            for turn in turns:
                if turn=='click':
                    a='exit'
                    break
                journal.move(journal.cursor+turn)
            if a=='exit':
                desk.log=False
                desk.rows=[]
                journal=None
                nav.last=time.monotonic()
                if return_log:open_section('settings')
                focus=-1
                last=None
                continue
            if a=='reload':
                journal.reload()
                dirty=True
            if a=='more':journal.part+=1
            if dirty or prev!=(journal.cursor,journal.part):display.show(journal.paint(screen,wrap))
            continue
        if not desk.log:journal=None
        if last=='journal':last=None
        minute=int(time.time()//60)
        count=0 if desk.offline else int(desk.live)
        devices=0 if desk.offline else desk.device_count
        transferring=any(not item['finished'] for item in desk.transfers)
        show_clock=sleeping and not desk.card
        update_idle.report(now,bool(show_clock and not leave.active and not desk.log and not count and not transferring and not desk.offline))
        update_stage=progress.observe(now) if show_clock and not desk.log else None
        if not show_clock or desk.log or update_stage or (desk.offline and not cold) or count or transferring:
            until=0.
        splashing=now<until
        if not show_clock or splashing or update_stage:clock_motion.old=None
        moving=splashing or bool(update_stage and cfg['icons']) or clock_motion.old is not None
        home_visible=not (show_clock or desk.card or desk.log)
        visible=home_visible or show_clock
        if not visible:indicator.poll=0
        changed=visible and indicator.update(now,lcd_route.read_route,home_visible and cfg['icons'],notices)
        notice=indicator.mark
        if home_visible and now>=home_refresh:
            desk.home_info=(account_count(desk.client),None)
            home_refresh=now+3
        view=('clock',minute,count,devices,notice) if show_clock else desk.view()
        if update_stage:view=('update',update_stage)
        elif splashing:view=('splash',)
        clock_exit=show_clock and not (update_stage or splashing or desk.log)
        # Keep the contact across minute changes. A real foreground event
        # (approval, notification, update) must still interrupt the gesture.
        if clock_exit and leave.active and last and last[0]=='clock':
            view=last
        buttons=desk.buttons()
        if view!=last:
            leave.reset()
            press.clear()
            if home_visible:flow.go(_HOME,'Главное меню',cfg['transition'])
            else:flow.clear()
            if desk.card:focus=-1
            elif desk.log:focus=min(focus,len(buttons)-1)
            elif last and last[0] is not None:focus=-1
            if focus>=len(buttons):focus=-1
            if cfg['transition'] and view[0]=='clock' and last and last[0]=='clock':
                clock_motion.begin(last[2:],view[2:],now)
                moving=clock_motion.old is not None
                animation=present(now,False)
            else:
                old_card=last and last[0]=='card'
                # Never cross-fade a confirmation or a view from another menu.
                blend=bool(cfg['transition'] and last and (desk.card or old_card) and not desk.urgent()
                           and not (old_card and last[1][0] in (0,3)))
                if last==('splash',) or (last and last[0]=='update' and last[1][0] in ('installed','failed')):
                    blend=bool(cfg['transition'] and view[0]=='clock' and not (count or transferring or (desk.offline and not cold)))
                    if blend:
                        # Fade through black even if a slow first poll skipped
                        # the tail of the animation. No extra presented frame.
                        from PIL import Image
                        fade.frame(Image.new('RGB',fade.last.size),now,False)
                animation=present(now,blend)
            # Do not discard a wake event that arrived during the first poll.
            if not splashing:touch.rearm()
            now=time.monotonic()
            delay=fade.duration if fade.source is not None else 0 if show_clock else .16 if desk.card else .05
            nav.reset(view,now,max(0,focus),focus>=0,delay)
            gesture=Gesture(now+delay)
            last=view
        elif clock_exit and leave.tick(now):
            animation=present(now,False)
        elif (moving or desk.card and desk.animate or fade.source is not None) and now>=animation:
            animation=present(now)
        elif home_visible:
            redrawing=leave.tick(now)
            if press.tick(now) or redrawing or changed or (flow.next is not None and now>=flow.next):
                animation=present(now,False)
        wait=refresh-time.monotonic()
        if home_visible:wait=flow.delay(time.monotonic(),min(wait,indicator.frame-time.monotonic()))
        if desk.live and desk.had_feed and not desk.offline:wait=min(wait,web-time.monotonic())
        if moving or desk.card and desk.animate or fade.source is not None:wait=min(wait,animation-time.monotonic())
        if desk.card:wait=min(wait,desk.expires()-time.monotonic())
        if desk.card and desk.card[0]!=6 and desk.expires()<=time.monotonic():refresh=0
        if show_clock:wait=min(wait,60-time.time()%60)
        if leave.active:wait=min(wait,leave.next-time.monotonic())
        elif not (show_clock or desk.card):wait=min(wait,idle-(time.monotonic()-nav.last))
        if press.next is not None:wait=min(wait,press.next-time.monotonic())
        events,turns=read_home(nav,touch,wait,desk.feed)
        if events or turns:update_idle.report(time.monotonic(),False)
        if (home_visible or clock_exit) and leave.start is not None and leave.frame==leave.frames:
            # Drain a queued release/move before consulting the kernel. A held
            # stationary finger produces no new events at the deadline.
            clean=not turns
            for event in events:
                if leave.event(event,gesture.armed,time.monotonic(),touch.parser.previous_contact)!='hold':
                    clean=False
                    break
            if clean and not desk.urgent() and leave.confirmed(touch,time.monotonic()):
                return 4
            leave.cancel(time.monotonic())
            nav.last=time.monotonic()
            press.clear()
            gesture.press=None
            continue
        if not (events or turns):continue
        if fade.source is not None:continue
        if home_visible and flow.blocked:continue
        if home_visible and flow.next is not None:flow.stop()
        if show_clock:
            from clockface import layout
            hit=next(((x,y) for kind,x,y,_ in events if kind=='down'),None)
            badge=False
            if clock_exit and not leave.active and hit and 4<=hit[1]<=36:
                if clock_motion.old is not None:continue
                for i,(x,w) in enumerate(layout(count,devices,notice)):
                    if w and x<=hit[0]<x+w:
                        badge=True
                        if i==0:
                            open_section('sessions')
                            break
                        if i==2:
                            notices.locate(positions)
                            open_section('settings')
                            break
                        from device_panel import directory
                        directory(desk,display,touch,nav,screen)
                        break
            if clock_exit and not badge:
                if turns:
                    if leave.active:
                        leave.cancel(time.monotonic())
                        continue
                else:
                    tap=False
                    for event in events:
                        result=leave.event(event,gesture.armed,time.monotonic(),touch.parser.previous_contact)
                        if result=='tap':
                            tap=True
                            break
                        if result=='cancel':break
                    if not tap:continue
            sleeping=False
            wake=time.monotonic()+.065
            nav.last=time.monotonic()
            nav.dial.reset(nav.last,.065)
            refresh=0
            last=None
            continue
        if time.monotonic()<wake:
            nav.dial.reset(time.monotonic(),wake-time.monotonic())
            gesture=Gesture(wake)
            continue
        action=None
        for event in events:
            if home_visible:
                held=leave.event(event,gesture.armed,time.monotonic(),touch.parser.previous_contact)
                if held=='cancel':
                    gesture.press=None
                    press.release(time.monotonic())
                    continue
            targets=buttons
            action=gesture.event(*event,time.monotonic(),targets)
            if home_visible and cfg['transition']:
                if event[0]=='down' and gesture.press:
                    press.push(gesture.press,time.monotonic())
                    if len(events)>1 and press.tick(time.monotonic()):
                        animation=present(time.monotonic(),False)
                elif not gesture.press:
                    press.release(time.monotonic())
            if action is not None:break
        if not buttons:continue
        before=focus
        if turns:
            leave.cancel(time.monotonic())
            press.release(time.monotonic())
        for ev in turns:
            gesture.press=None
            if focus<0:
                nav.index=len(buttons)-1 if ev==-1 else 0
                nav.visible=True
                focus=nav.index
                continue
            action=nav.turn(ev,buttons)
            focus=nav.index
            if action is not None:break
        if action is not None:
            if not desk.card and action in ('settings','2'):
                open_section('sessions' if action=='2' else action)
                continue
            if action in ('accounts','devices'):
                from device_panel import directory
                while directory(desk,display,touch,nav,screen,action)=='guests':
                    local_menu('guests',nav,display,touch,screen)
                focus=-1
                last=None
                refresh=0
                nav.last=time.monotonic()
                continue
            waslog=desk.log
            selected=desk.pick(action)
            if isinstance(selected,tuple) and selected[0]=='profile':
                from loop import open_profile
                open_profile(desk.client,selected[1],display,touch,nav,screen)
                last=None
                refresh=0
                continue
            if isinstance(selected,tuple) and selected[0]=='activity':
                if selected[2]=='Доступ отозван':
                    desk.log=True
                elif selected[1]:
                    from device_panel import manage
                    manage(desk,display,touch,nav,screen,selected=selected[1])
                else:return 2
                last=None
                refresh=0
                continue
            if selected is not None:return selected
            if waslog and not desk.log:
                focus=-1
                desk.rows=[]
            elif not waslog:focus=-1
            last=None
            refresh=0
        elif before!=focus:animation=present(time.monotonic(),False)
