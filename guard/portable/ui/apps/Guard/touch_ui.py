"""Shared touchscreen confirmation and read-only event timeline for the 320x172 LCD."""
from array import array
from functools import lru_cache
from contextlib import closing
from pathlib import Path
import sqlite3,time
from PIL import Image,ImageDraw

def _tid_pen(image):
    from lcd_engine import pen
    return pen(image)

def slide_frame(ui,title,subtitle,x,positive=False,remaining=None,action=None,icon=None):
    from tid_ui import confirmation
    return confirmation(ui,title,subtitle,x,positive,remaining,action)

def swipe(gesture,event,now):
    kind,x,y,at=event
    if not gesture.armed<=at<=now+.05 or now-at>.85:
        gesture.press=None
        gesture.x=0
        return
    if kind=='down':
        gesture.press=(x,y,at)
        gesture.mid=False
        gesture.x=0
        return
    if gesture.press is None:return
    sx,sy,start=gesture.press
    if kind not in ('move','up') or not 0<=at-start<=8:
        gesture.press=None
        gesture.x=0
        return
    valid=(sx-54)**2+(sy-107)**2<=40**2 and 48<=y<=162 and x>=sx-15
    if kind=='move':
        if not valid:
            gesture.press=(999,sy,start)
            gesture.x=0
        else:
            gesture.mid|=100<=x<=233
            gesture.x=max(0,min(212,x-54))
        return
    gesture.press=None
    ok=valid and gesture.mid and x>=264 and x-sx>=186 and gesture.x>=188 and at-start>=.14
    gesture.x=0
    return 'slide' if ok else 'back'

BACK=(4,3,53,41)
TOOLS=(266,3,315,41)
def short(ui,s,w,size=16,bold=False,*,tail=False):
    from lcd_style import fit
    return fit(ui.face,' '.join(str(s).split()),w,size,bold,tail=tail,minimum=size)[0]

def glyph(d,icon,x,y,c='white'):
    def path(*coords):d.line([(x+a,y+b) for a,b in coords],fill=c,width=2,joint='curve')
    def box(a,b,u,v,r=2):d.rounded_rectangle((x+a,y+b,x+u,y+v),r,outline=c,width=2)
    if icon=='back':path((4,-8),(-4,0),(4,8))
    elif icon=='right':path((-2,-5),(3,0),(-2,5))
    elif icon in ('pc','session'):
        box(-11,-9,11,5);path((0,5),(0,9));path((-5,9),(5,9))
        if icon=='session':path((-7,-2),(-4,-2),(-2,-5),(1,1),(3,-2),(7,-2))
    elif icon=='devices':
        # The transfer feed identifies the binding but not its hardware type.
        path((1,6),(-11,6),(-11,-9),(8,-9),(8,-5))
        path((-4,7),(-4,10));path((-9,10),(0,10))
        box(4,-2,12,11,2)
    elif icon=='laptop':
        box(-13,-10,13,7,3)
        path((-16,10),(-13,10),(13,10),(16,10))
    elif icon=='phone':
        box(-7,-11,7,11,3);path((-2,7),(2,7))
    elif icon=='disk':
        box(-11,0,11,9,3);path((-11,2),(-7,-8),(7,-8),(11,2));path((5,4),(7,4))
    elif icon=='clock':
        d.ellipse((x-10,y-10,x+10,y+10),outline=c,width=2);path((0,-6),(0,0),(5,3))
    elif icon=='add':
        d.ellipse((x-11,y-11,x+11,y+11),outline=c,width=2)
        path((0,-5),(0,5));path((-5,0),(5,0))
    elif icon=='exit':
        path((1,-9),(-9,-9),(-9,9),(1,9));path((-2,0),(11,0));path((5,-6),(11,0),(5,6))
    elif icon=='settings':
        for b,a in [(-6,-4),(1,5),(8,-2)]:
            path((-10,b),(10,b));d.ellipse((x+a-3,y+b-3,x+a+3,y+b+3),fill=c)
    elif icon=='trash':
        box(-7,-5,7,10);path((-10,-7),(10,-7));path((-4,-10),(4,-10))
        for a in (-2,2):path((a,-2),(a,7))
    elif icon=='ban':
        d.ellipse((x-10,y-10,x+10,y+10),outline=c,width=2);path((-7,-7),(7,7))
    elif icon=='edit':
        path((-9,9),(-7,3),(5,-9),(10,-4),(-2,8),(-9,9))
    elif icon=='key':
        d.ellipse((x-1,y-11,x+11,y+1),outline=c,width=2)
        path((1,-1),(-10,10),(-13,7))
        path((-6,6),(-9,3))
    else:
        d.ellipse((x-5,y-10,x+5,y),outline=c,width=2)
        d.arc((x-10,y+2,x+10,y+19),180,360,fill=c,width=2)

SECONDARY=(5,119,156,167)
PRIMARY=(163,119,314,167)
FULL=(5,119,314,167)


def button(ui,d,rect,label,primary=False,danger=False,focus=False):
    from tid_ui import action_button
    action_button(ui,d,rect,label,primary,danger,focus)


SAVE=(219,3,315,41)


def back_button(d,focus=False,rect=BACK):
    from tid_ui import draw_back
    draw_back(d,rect,focus)


def alert_frame(ui,title,who,detail,action,focus=-1,danger=False):
    from activity import render
    return render(ui.face,'error' if danger else 'info',title,time.monotonic(),
                  title=who,detail=detail,button=action,back=True,focus=focus)


def editor_heading(ui,d,title,action='Сохранить',active=True,focus=None,remaining=None):
    d.rectangle((0,0,319,45),fill='black')
    back_button(d,focus==0)
    d.text((136 if action else 160,21),short(ui,title,155 if action else 204,16,True,tail=True),anchor='mm',font=ui.face(16,True),fill='white')
    if action:
        from tid_ui import action_button
        action_button(ui,d,SAVE,action,primary=True,focus=focus==1,enabled=active)
    if remaining is not None:deadline_line(d,remaining,44)


def deadline_line(draw,remaining,y=114):
    left=max(0,min(60,remaining))
    draw.line((8,y,311,y),fill='#343439',width=2)
    if left:draw.line((8,y,8+round(303*left/60),y),fill='#bfc0c4',width=2)


def heading(ui,d,title,subtitle=None,icon=None):
    back_button(d)
    width=204 if icon else 246
    if subtitle:
        primary,secondary=(subtitle,title) if icon else (title,subtitle)
        for label,y,size,bold,col in [(primary,13,18,True,'white'),(secondary,35,14,False,'#b1b1b8')]:
            while size>13 and ui.face(size,bold).getlength(label)>width:size-=1
            d.text((65,y),short(ui,label,width,size,bold,tail=bool(icon and bold)),anchor='lm',font=ui.face(size,bold),fill=col)
        if icon:glyph(d,icon,292,23,'#d7d7da')
    else:
        size=18
        while size>14 and ui.face(size,True).getlength(title)>204:size-=1
        d.text((160,21),short(ui,title,204,size,True),anchor='mm',font=ui.face(size,True),fill='white')


@lru_cache(maxsize=3)
def _code_track(left):
    from panel import timed_outline
    track=Image.new('RGB',(960,198),'black')
    rect=(16,13,943,187)
    _tid_pen(track).rounded_rectangle(rect,48,fill='#111114')
    timed_outline(track,rect,left,radius=48,width=6)
    return track.resize((320,66),Image.Resampling.LANCZOS)


def request_frame(ui,title,subject,code,remaining,next_label,icon=None):
    image,draw=header(ui,title,subtitle=subject,icon=icon)
    if remaining is not None and remaining<=0:
        image.info['request_expired']=True
        draw.text((160,103),'Время истекло',anchor='mm',font=ui.face(19,True),fill='#bfc0c6')
        return image
    code_panel(ui,image,code,remaining)
    button(ui,draw,SECONDARY,'Отказать',danger=True)
    button(ui,draw,PRIMARY,next_label,primary=True)
    return image


def code_panel(ui,image,code,remaining):
    image.paste(_code_track(max(0,min(60,int(remaining)))),(0,48))
    d=_tid_pen(image)
    code=str(code or '')
    if len(code)==6 and code.isdigit():
        for x,digit in zip((86,112,138,182,208,234),code):
            d.text((x,80),digit,anchor='mm',font=ui.face(33,True),fill='white')
    else:d.text((160,80),'Запрос',anchor='mm',font=ui.face(21,True),fill='white')


def header(ui,title,tool=None,*,subtitle=None,icon=None):
    from lcd_engine import surface,action_surface
    im,d=surface()
    heading(ui,d,title,subtitle,icon)
    if tool:
        action_surface(d,TOOLS)
        glyph(d,tool,291,22,'#ff938a' if tool=='exit' else 'white')
    return im,d

def menu_frame(ui,title,rows,pos=0,tool=None,empty='Список пуст',focus=None):
    from tid_ui import rows as render
    return render(ui,title,rows,pos,tool,empty,focus)

class ReturnHome(Exception):
    """Stop only a passive list. No editor or decision reads this signal."""

def check_alert(nav):
    import os,select
    if getattr(nav,'pending_alert',None) and nav.pending_alert():
        raise ReturnHome()
    if os.environ.get('TID_PANEL_LISTENER')=='1' and select.select([0],[],[],0)[0]:
        if os.read(0,1)==b'!':raise SystemExit(25)

def choose_row(nav,display,touch,ui,title,rows,*,tool=None,empty='Список пуст',position=None,refresh=0,pulse=None,compact=False,painter=None,repaint=None,pull_reload=False,updates=None):
    from panel import Gesture
    from lcd_engine import Menu,PassivePage
    from preferences import load
    from tid_ui import rows as render
    menu=Menu(title,len(rows),compact,tool,position)
    effects=load()['transition']
    page=PassivePage(nav,('list',id(position),title),title,effects)
    if page.skip:return 'back'
    press=page.press
    def show(now):
        image=menu.draw(painter or render,ui,rows,empty,compact)
        display.show(page.paint(image,now,ui.face,menu.pos,43 if compact else 64))
    # Only passive lists use the short debounce. Keep the decision handlers,
    # credential editors and gestures on their dedicated arm intervals.
    touch.rearm()
    now=time.monotonic()
    delay=.16 if pulse else .045
    armed=now+delay
    nav.reset(('rows',title),now,0,False,delay)
    gesture=Gesture(armed)
    started=last=time.monotonic()
    dirty=True
    origin=None
    generation=None
    while True:
        # Live passive status only. Keep the current gesture, wheel and idle
        # deadline intact; never change a target during a press.
        if (updates and not dirty and origin is None and gesture.press is None
                and not page.back.visible and not page.block_touch):
            anchor=menu.stops[menu.focus][0] if menu.focus is not None else None
            change=updates(anchor,menu.pos)
            if change is not None:
                rows,offset=change
                header=menu.focus is not None and menu.focus<menu.head
                replacement=Menu(title,len(rows),compact,tool,position)
                replacement.pos=max(0,min(replacement.limit,offset))
                if header:replacement.focus=menu.focus
                else:replacement.resume=anchor
                menu=replacement
                dirty=True
        if repaint and origin is None and gesture.press is None and not page.back.visible:
            current=repaint()
            if generation!=current:
                generation=current
                menu.invalidate()
                dirty=True
        now=time.monotonic()
        if page.due(now) or dirty:
            show(now)
            dirty=False
        now=time.monotonic()
        if pulse:pulse()
        if now-last>=60:return 'back'
        if page.back.visible or (origin is None and gesture.press is None and now-last>.4):
            check_alert(nav)
        if refresh and now-started>=refresh and origin is None and gesture.press is None and not page.back.visible:
            if menu.focus is None:return 'refresh'
            # Only opted-in progress views. Keep focus by action, never by
            # index: an arriving update must not inherit the check button.
            if getattr(painter,'refresh_with_focus',False) and position is not None and menu.focus>=menu.head:
                position[('wheel',title)]=menu.stops[menu.focus][0]
                return 'refresh'
        # A just-opened list can acquire its first rows while the dial is idle.
        # Poll only the view, never the radio or service on this thread.
        until_input=page.delay(time.monotonic())
        if updates and now-started<3:until_input=min(until_input,.06)
        events,turns=nav.read(touch,until_input)
        if events or turns:last=time.monotonic()
        for ev in events:
            kind,x,y,stamp=ev
            capture,pick=page.event(ev,time.monotonic(),armed,gesture)
            if pick:return pick
            if capture:
                origin=None;dirty=True
                continue
            if kind=='down':
                origin=y if stamp>=armed and y>=41 else None
                if menu.focus is not None:menu.focus=None;dirty=True
            if kind=='up' and origin is not None:
                dy=origin-y;origin=None
                if pull_reload and menu.pos==0 and dy < -36 and gesture.press is not None:
                    return 'refresh'
                if abs(dy)>22:
                    press.clear()
                    menu.scroll(1 if dy>0 else -1)
                    gesture.press=None;dirty=True;break
            action=gesture.event(*ev,time.monotonic(),menu.taps)
            if effects:
                if kind=='down' and gesture.press:
                    press.push(gesture.press,time.monotonic(),menu.stops)
                    if len(events)>1 and press.tick(time.monotonic()):
                        show(time.monotonic())
                elif not gesture.press or (origin is not None and abs(y-origin)>12):
                    press.release(time.monotonic())
            if action is not None:return action
        for turn in turns:
            capture,pick=page.turn(turn,time.monotonic())
            if pick:return pick
            gesture.press=None;origin=None
            if capture:
                dirty=True
                continue
            if turn=='click':
                if dirty:break  # Do not activate a target that has not been drawn yet.
                return menu.select(nav)
            menu.turn(turn)
            dirty=True

def confirm(nav,display,touch,ui,title,subtitle,positive=False,pulse=None):
    from panel import Gesture
    from lcd_engine import Reveal
    from preferences import load
    enabled=load()['transition']
    touch.rearm()
    now=time.monotonic()
    gesture=Gesture(now+.25)
    reveal=Reveal(now,.16,enabled)
    nav.reset(('confirm',title),now,0,False,.25)
    last=None
    while time.monotonic()<now+20:
        if pulse:pulse()
        if gesture.x!=last or reveal.due(time.monotonic()):
            image=slide_frame(ui,title,subtitle,gesture.x,positive)
            display.show(reveal.paint(image,time.monotonic()))
            last=gesture.x
        events,turns=nav.read(touch,reveal.delay(time.monotonic(),.25))
        if turns:return False
        for e in events:
            act=swipe(gesture,e,time.monotonic())
            if act:return act=='slide' and time.monotonic()<now+20
    return False

class Timeline:
    def __init__(self,file,ids=None,cursor=0):
        self.file=Path(file).resolve()
        self.scoped=ids is not None
        self.ids=ids if self.scoped else array('q')
        self.cursor=cursor
        self.part=0
        self.row=self.stroke=None
        self.failed=False
        self.last=0.
        self.reload()
    def open(self):
        return closing(sqlite3.connect(self.file.as_uri()+'?mode=ro',uri=True,timeout=.12))
    def reload(self):
        if self.scoped:
            self.fetch()
            return
        from journal_ui import Journal
        journal=Journal(self.file)
        self.ids=journal.selection('')
        self.failed=journal.failed
        self.cursor=self.part=0
        self.fetch()
    def fetch(self):
        self.row=None
        if not self.ids:return
        try:
            with self.open() as db:
                self.row=db.execute('SELECT id,stamp,kind,who,role,ip,note FROM events WHERE id=?',(self.ids[self.cursor],)).fetchone()
            self.failed=False
        except sqlite3.Error:self.failed=True
    def move(self,i):
        i=max(0,min(int(i),len(self.ids)-1))
        if i!=self.cursor:
            self.cursor=i
            self.part=0
            self.fetch()
    def touch(self,event,now):
        k,x,y,at=event
        if not -.05<=now-at<=.8:
            self.stroke=None
            return
        if k=='down':
            self.stroke=(x,y,self.cursor,at)
            return
        if self.stroke is None:return
        sx,sy,start,ts=self.stroke
        if k=='up':self.stroke=None
        if at<ts or k not in ('move','up'):return
        if sy<112:
            if k=='up' and abs(x-sx)<20 and abs(y-sy)<20:
                if sy<44:return 'exit' if sx<=58 else 'reload'
                return 'more'
            return
        if not self.ids or (k=='move' and now-self.last<.045):return
        self.last=now
        if y<95:
            self.move(start+round((x-sx)/13))
        elif k=='up' and abs(x-sx)<6 and at-ts<.5:
            self.move(self.cursor+(-1 if sx<160 else 1))
        elif abs(x-sx)>=5 or k=='up':
            self.move(round((len(self.ids)-1)*max(0,min(1,(x-12)/295))))
    def paint(self,ui,wrap):
        stamp=str(self.row[1]) if self.row else ''
        date,_,clock=stamp.partition(' ')
        if len(date)==10 and date[4]==date[7]=='-' and date.replace('-','').isdigit():
            date='.'.join(reversed(date.split('-')))
        img,d=header(ui,date or 'Журнал')
        def text(x,y,s,size=15,tone='white',bold=False,anchor='lm'):
            d.text((x,y),s,font=ui.face(size,bold),anchor=anchor,fill=tone)
        text(312,22,clock[:8],14,'#b7b7bd',anchor='rm')
        if self.row:
            _,_,kind,who,role,ip,note=self.row
            items=[kind,who+(' · '+role if role and role!='—' else '') if who!='—' else '',ip,note]
            from lcd_style import wrap_words
            lines=[(s,n==0) for n,item in enumerate(items) if item and item!='—'
                   for s in wrap_words(item,ui.face(16,n==0),296)]
            pages=max(1,(len(lines)+2)//3)
            self.part%=pages
            for i,(line,heading) in enumerate(lines[self.part*3:self.part*3+3]):
                text(12,58+24*i,line,16,'white' if heading else '#bfc0c6',heading)
            if pages>1:
                for i in range(min(pages,16)):
                    x=160+8*i-4*(min(pages,16)-1)
                    active=min(15,self.part*16//pages) if pages>16 else self.part
                    d.ellipse((x-2,122,x+2,126),fill='white' if i==active else '#737379')
        else:
            text(160,88,'Ошибка чтения' if self.failed else 'Запись недоступна' if self.ids else 'Пока нет событий',17,'#bfc0c6',anchor='mm')
        if self.ids:
            for i in range(31):
                x=10+i*10;r=5 if i%5==0 else 2
                d.rounded_rectangle((x-1,150-r,x+1,150+r),1,fill='#89898e')
            x=10+round(300*self.cursor/max(1,len(self.ids)-1))
            d.rounded_rectangle((x-4,135,x+4,165),4,fill='white')
        return img
