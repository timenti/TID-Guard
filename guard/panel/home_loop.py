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
            from touch_ui import ReturnHome
            next_check=0
            def pending():
                nonlocal next_check
                now=time.monotonic()
                if now<next_check:return False
                next_check=now+1
                desk.alerts_enabled=True
                try:desk.poll()
                finally:desk.alerts_enabled=False
                return bool(desk.card)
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
    screen=Screen()
    journal=None
    active=None
    known=set()
    def pick_transfer(rows):
        from touch_ui import choose_row
        if len(rows)==1:return rows[0]['uid']
        picked=choose_row(nav,display,touch,screen,'Передачи',
            [(r['uid'],r['path'].split('/')[-1],'disk',r['who']) for r in rows])
        return None if picked=='back' else picked
    focus=-1
    last=None
    refresh=0
    wake=0
    if sleeping:nav.last-=IDLE
    while True:
        now=time.monotonic()
        if now>=refresh:
            desk.alerts_enabled=not sleeping
            desk.poll()
            desk.alerts_enabled=False
            now=time.monotonic()
            if desk.card:nav.last=now
            refresh=now+(.65 if desk.transfers else 2.0 if now-nav.last>=IDLE else 1.0)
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
        if desk.card:sleeping=False
        elif now-nav.last>=IDLE:
            sleeping=True
            if desk.log:
                desk.log=False
                desk.rows=[]
                focus=-1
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
        items=desk.transfers
        tx=(1 if any(not t['up'] and not t['finished'] for t in items) else 0)|(2 if any(t['up'] and not t['finished'] for t in items) else 0)
        known.intersection_update(t['uid'] for t in items)
        if sleeping and items:
            fresh=[t for t in items if t['uid'] not in known]
            known.update(t['uid'] for t in items)
            if fresh and not active:active=fresh[0]['uid']
            shown=next((t for t in items if t['uid']==active),None)
            if shown:
                from clockface import transfer_frame
                if not last or last[0]!='transfer' or last[1]!=active:
                    touch.rearm();nav.reset('transfer',now,0,False,.16)
                    armed=now+.16
                frame=('transfer',active,shown['done'],len(items),shown['finished'])
                if frame!=last or not shown['total']:display.show(transfer_frame(screen,shown,len(items)>1))
                last=frame
                events,turns=nav.read(touch,.25 if not shown['total'] else .55)
                press=next(((x,y) for kind,x,y,stamp in events if kind=='down' and stamp>=armed),None)
                if not (press or turns):continue
                active=None
                if press and press[1]<=44:
                    if shown['device']:
                        from device_panel import manage
                        manage(desk,display,touch,nav,screen,selected=shown['device'])
                    else:return 2
                elif len(items)>1 and (turns or (press and press[0]>=235 and press[1]<=84)):
                    active=pick_transfer(items)
                last=None
                refresh=0
                continue
            active=None
        elif not sleeping or not items:active=None
        view=('clock',minute,count,devices,tx) if sleeping else desk.view()
        buttons=desk.buttons()
        if view!=last:
            if desk.card:focus=-1
            elif desk.log:focus=min(focus,len(buttons)-1)
            elif last:focus=-1
            if focus>=len(buttons):focus=0
            if sleeping and last and last[0]=='clock':
                transition(display,minute,last[2:],(count,devices,tx))
            else:display.show(clock(minute,count,devices,tx) if sleeping else desk.paint(focus))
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
                for i,(x,w) in enumerate(layout(count,devices,tx)):
                    if w and x<=hit[0]<x+w:
                        if i==0:return 2
                        if i==2:
                            active=pick_transfer(items)
                            last=None;refresh=0
                            break
                        from device_panel import directory
                        directory(desk,display,touch,nav,screen)
                        break
            if active:continue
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
        elif before!=focus:display.show(desk.paint(focus))
