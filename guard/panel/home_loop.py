"""Standalone home loop for the TID panel."""
import time,select,sqlite3,os,sys,runpy
from functools import lru_cache
from pathlib import Path
from approval import ApprovalError,ApprovalClient
from controls import Controls
from clockface import clock,transition
from hardware import TouchDevice,Framebuffer
from panel import Gesture
MENU_IDLE=4.8  # Leave a little headroom for drawing before the five-second mark.
JOURNAL_IDLE=60
WEB_INTERVAL=.19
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
def choose(focus,desk,sleeping=False):
    display=touch=None
    try:
        display=Framebuffer()
        touch=TouchDevice()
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
                try:return run(focus,desk,nav,display,touch,sleeping)
                except ReturnHome:
                    touch.rearm()
                    focus,sleeping=-1,False
    finally:
        if touch:touch.close()
        if display:display.close()

def run(focus,desk,nav,display,touch,sleeping):
    from touch_ui import Timeline
    from guard_history import FILE
    from panel import Screen,wrap
    from preferences import settings,account_count,load,level
    from wifi_panel import Wifi,networks
    cfg=load()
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
                    key=settings(nav,display,touch,screen,cfg,positions)
                    if key in ('guests','sessions'):
                        local_menu(key,nav,display,touch,screen)
                        continue
                    if key!='storage':break
                    from device_panel import manage
                    manage(desk,display,touch,nav,screen,settings_only=True)
                if key is not None:
                    journal=Timeline(FILE)
                    if key in journal.ids:journal.move(journal.ids.index(key))
                    desk.log=return_log=True
            elif section=='sessions':local_menu('sessions',nav,display,touch,screen)
            else:networks(nav,display,touch,screen,radio)
        except (OSError,ValueError,TimeoutError,sqlite3.Error):
            screen.feedback(display,'Настройки недоступны',(),seconds=1.2)
        idle=cfg['delay']-.2
        desk.animate=cfg['icons']
        focus=-1;last=None;refresh=home_refresh=0
        nav.last=time.monotonic()
    journal=None
    active=None
    from activity import Dissolve
    fade=Dissolve()
    animation=0
    def present(now,change=None):
        image=clock(minute,count,devices,tx) if show_clock else desk.paint(focus)
        just_icon=(change is None and fade.source is None and desk.card and
                   desk.card[0] in (1,2,4,6) and hasattr(display,'show_icon'))
        previous=fade.last
        image=fade.frame(image,now,change)
        if just_icon:
            if previous!=image:display.show_icon(image,previous)
        else:display.show(image)
        # Skip missed frames instead of accumulating work after a slow draw.
        # Back off dynamically on small boards, including conversion and write.
        cost=max(0,time.monotonic()-now)
        return now+max(1/24,cost*(3 if fade.source is not None else 7))
    def pick_transfer(rows):
        from touch_ui import choose_row
        if len(rows)==1:return rows[0]['uid']
        picked=choose_row(nav,display,touch,screen,'Передачи',
            [(r['uid'],r['path'].split('/')[-1],'disk',r['who']) for r in rows])
        return None if picked=='back' else picked
    focus=-1
    last=None
    refresh=0
    web=0
    wake=0
    if sleeping:
        # A fresh Desk has no cached account or device state. Draw the clock
        # before any local RPC, then refresh just the badges after the poll.
        nav.last-=idle
        minute=int(time.time()//60)
        initial=clock(minute,0,0,0)
        display.show(initial)
        fade.frame(initial,time.monotonic(),False)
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
        if not desk.card and not desk.log and (ended or now-nav.last>=idle):
            sleeping=True
        if desk.log and not desk.card and now-nav.last>=JOURNAL_IDLE:
            sleeping=True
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
        items=desk.transfers
        tx=(1 if any(not t['up'] and not t['finished'] for t in items) else 0)|(2 if any(t['up'] and not t['finished'] for t in items) else 0)
        if active:
            desk.present_transfer(active)
            active=None
        show_clock=sleeping and not desk.card
        if not (show_clock or desk.card or desk.log) and now>=home_refresh:
            desk.home_info=(account_count(desk.client),radio.home())
            home_refresh=now+3
        view=('clock',minute,count,devices,tx) if show_clock else desk.view()
        buttons=desk.buttons()
        if view!=last:
            if desk.card:focus=-1
            elif desk.log:focus=min(focus,len(buttons)-1)
            elif last and last[0] is not None:focus=-1
            if focus>=len(buttons):focus=-1
            if cfg['transition'] and show_clock and last and last[0]=='clock':
                transition(display,minute,last[2:],(count,devices,tx))
                fade.frame(clock(minute,count,devices,tx),now,False)
            else:
                old_card=last and last[0]=='card'
                # Never cross-fade a confirmation or a view from another menu.
                blend=bool(cfg['transition'] and last and (desk.card or old_card) and not desk.urgent()
                           and not (old_card and last[1][0] in (0,3)))
                animation=present(now,blend)
            touch.rearm()
            now=time.monotonic()
            delay=fade.duration if fade.source is not None else 0 if show_clock else .16 if desk.card else .05
            nav.reset(view,now,max(0,focus),focus>=0,delay)
            gesture=Gesture(now+delay)
            last=view
        elif (desk.card and desk.animate or fade.source is not None) and now>=animation:
            animation=present(now)
        wait=refresh-time.monotonic()
        if desk.live and desk.had_feed and not desk.offline:wait=min(wait,web-time.monotonic())
        if desk.card and desk.animate or fade.source is not None:wait=min(wait,animation-time.monotonic())
        if desk.card:wait=min(wait,desk.expires()-time.monotonic())
        if desk.card and desk.card[0]!=6 and desk.expires()<=time.monotonic():refresh=0
        if show_clock:wait=min(wait,60-time.time()%60)
        elif not desk.card:wait=min(wait,idle-(time.monotonic()-nav.last))
        events,turns=read_home(nav,touch,wait,desk.feed)
        if not (events or turns):continue
        if fade.source is not None:continue
        if show_clock:
            from clockface import layout
            hit=next(((x,y) for kind,x,y,_ in events if kind=='down'),None)
            if hit and 4<=hit[1]<=36:
                for i,(x,w) in enumerate(layout(count,devices,tx)):
                    if w and x<=hit[0]<x+w:
                        if i==0:
                            open_section('sessions')
                            break
                        if i==2:
                            active=pick_transfer(items)
                            last=None;refresh=0
                            break
                        from device_panel import directory
                        directory(desk,display,touch,nav,screen)
                        break
            if active:continue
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
            # A deliberate swipe from the left edge returns to User APP.
            kind,x,y,stamp=event
            if (not desk.card and not desk.log and kind=='up' and
                    getattr(gesture,'origin',(320,0))[0]<=24 and x>=196 and
                    abs(y-gesture.origin[1])<=44 and gesture.armed<=stamp<=time.monotonic()+.05):
                return 4
            targets=buttons
            if not desk.card and not desk.log and buttons:
                if 126<=x<=193 and 54<=y<=117:
                    targets=buttons[-1:]
                    if kind=='up' and gesture.press and gesture.press[0]!='settings':gesture.press=None
            action=gesture.event(*event,time.monotonic(),targets)
            if action is not None:break
        if not buttons:continue
        before=focus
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
            if not desk.card and action in ('settings','wifi','2'):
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
