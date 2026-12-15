"""Standalone home loop for the TID panel."""
import time
from controls import Controls
from clockface import clock,transition
from hardware import TouchDevice,Framebuffer
from panel import Gesture
IDLE=60
def choose(focus,desk,sleeping=False):
    display=touch=None
    try:
        display=Framebuffer()
        touch=TouchDevice()
        with Controls() as nav:
            return run(focus,desk,nav,display,touch,sleeping)
    finally:
        if touch:touch.close()
        if display:display.close()

def run(focus,desk,nav,display,touch,sleeping):
    from touch_ui import Timeline
    from guard_history import FILE
    from panel import Screen,wrap
    screen=Screen()
    journal=None
    focus=-1
    last=None
    refresh=0
    wake=0
    if sleeping:nav.last-=IDLE
    while True:
        now=time.monotonic()
        if now>=refresh:
            desk.poll()
            now=time.monotonic()
            if desk.card:nav.last=now
            refresh=now+(2.0 if now-nav.last>=IDLE else 1.0)
        if desk.card and desk.card[0]==3:
            from device_panel import manage
            desk.card=None
            sleeping=False
            manage(desk,display,touch,nav,screen)
            last=None
            focus=-1
            refresh=0
            nav.last=time.monotonic()
            continue
        if desk.card:sleeping=False
        elif now-nav.last>=IDLE:
            sleeping=True
            if desk.log:
                desk.log=False
                desk.rows=[]
                focus=3
        if desk.log and not desk.card and not sleeping:
            if journal is None:
                journal=Timeline(FILE)
            if last!='journal':
                touch.rearm()
                nav.reset('journal',now,0,False,.14)
                armed=now+.14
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
        view=('clock',minute,count,devices) if sleeping else desk.view()
        buttons=desk.buttons()
        if view!=last:
            if desk.card:focus=-1
            elif desk.log:focus=min(focus,len(buttons)-1)
            elif last:focus=-1
            if focus>=len(buttons):focus=0
            if sleeping and last and last[0]=='clock':
                transition(display,minute,last[2:],(count,devices))
            else:display.show(clock(minute,count,devices) if sleeping else desk.paint(focus))
            touch.rearm()
            now=time.monotonic()
            delay=0 if sleeping else .30 if desk.card else .14
            nav.reset(view,now,max(0,focus),focus>=0,delay)
            gesture=Gesture(now+delay)
            last=view
        wait=refresh-time.monotonic()
        if sleeping:wait=min(wait,60-time.time()%60)
        elif not desk.card:wait=min(wait,IDLE-(time.monotonic()-nav.last))
        events,turns=nav.read(touch,wait)
        if not (events or turns):continue
        if sleeping:
            from clockface import layout
            hit=next(((x,y) for kind,x,y,_ in events if kind=='down'),None)
            if hit and 4<=hit[1]<=36:
                for i,(x,w) in enumerate(layout(count,devices)):
                    if w and x<=hit[0]<x+w:
                        if i==0:return 2
                        from device_panel import directory
                        directory(desk,display,touch,nav,screen)
                        break
            sleeping=False
            wake=time.monotonic()+.32
            nav.last=time.monotonic()
            nav.dial.reset(nav.last,.32)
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
            action=gesture.event(*event,time.monotonic(),buttons)
            if action is not None:break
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
            if action in ('accounts','devices'):
                from device_panel import directory
                if directory(desk,display,touch,nav,screen,action)=='guests':return 5
                focus=-1
                last=None
                refresh=0
                nav.last=time.monotonic()
                continue
            waslog=desk.log
            if not desk.card and action=='3':
                desk.log=True
                desk.rows=[]
                last=None
                continue
            selected=desk.pick(action)
            if selected is not None:return selected
            if waslog and not desk.log:
                focus=3
                desk.rows=[]
            elif not waslog:focus=-1
            last=None
            refresh=0
        elif before!=focus:display.show(desk.paint(focus))
