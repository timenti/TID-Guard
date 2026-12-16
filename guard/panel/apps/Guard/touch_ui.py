"""Shared touchscreen confirmation and read-only event timeline for the 320x172 LCD."""
from array import array
from functools import lru_cache
from contextlib import closing
from pathlib import Path
import sqlite3,time
from PIL import Image,ImageDraw

@lru_cache(maxsize=3)
def _rail(left):
    # Supersample only the rail. Reuse it for all movement within a second.
    from panel import timed_outline
    track=Image.new('RGB',(960,270),'black')
    rect=(16,13,946,259)
    ImageDraw.Draw(track).rounded_rectangle(rect,123,fill='#19191c',outline='#39393e',width=3)
    if left is not None:timed_outline(track,rect,left,radius=123,width=6)
    return track.resize((320,90),Image.Resampling.LANCZOS)


@lru_cache(maxsize=2)
def _thumb(positive):
    thumb=Image.new('RGBA',(210,210))
    d=ImageDraw.Draw(thumb)
    d.ellipse((2,2,207,207),fill='#f6f6f7' if positive else '#ff938a')
    d.line([(69,105),(135,105)],fill='black',width=10)
    d.line([(105,72),(138,105),(105,138)],fill='black',width=10,joint='curve')
    return thumb.resize((70,70),Image.Resampling.LANCZOS)


def slide_frame(ui,title,subtitle,x,positive=False,remaining=None,action=None,icon=None):
    im,d=header(ui,title,subtitle=subtitle,icon=icon)
    def center(y,s,size,heavy=False,color='white',at=160,w=304):
        while size>12 and ui.face(size,heavy).getlength(s)>w:size-=1
        face=ui.face(size,heavy)
        while s and face.getlength(s)>w:s=s[:-2]+'…'
        d.text((at,y),s,anchor='mm',font=face,fill=color)
    left=None if remaining is None else max(0,min(60,int(remaining)))
    im.paste(_rail(left),(0,59))
    travel=min(226,max(0,int(x)))
    cx=47+travel
    if travel<28:
        shade=round(25+(245-25)*(28-travel)/28)
        center(103,action or 'Подтвердить',21,True,(shade,shade,shade),193,204)
    if travel:
        d.rounded_rectangle((12,69,cx+34,139),35,fill='#303035' if positive else '#412626')
    thumb=_thumb(positive)
    im.paste(thumb,(cx-35,69),thumb)
    return im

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
    valid=sx<=87 and 61<=sy<=150 and 48<=y<=162 and x>=sx-15
    if kind=='move':
        if not valid:
            gesture.press=(999,sy,start)
            gesture.x=0
        else:
            gesture.mid|=100<=x<=233
            gesture.x=max(0,min(226,x-47))
        return
    gesture.press=None
    ok=valid and gesture.mid and x>=264 and gesture.x>=195 and at-start>=.14
    gesture.x=0
    return 'slide' if ok else 'back'

BACK=(4,3,53,41)
TOOLS=(266,3,315,41)
def short(ui,s,w,size=16,bold=False):
    f=ui.face(size,bold)
    s=' '.join(str(s).split())
    if f.getlength(s)>w:
        while s and f.getlength(s+'…')>w:s=s[:-1]
        s+='…'
    return s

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
    x,y,u,v=rect
    fill='#f4f4f6' if primary else '#1b1c1f'
    fg='black' if primary else '#ff948e' if danger else 'white'
    stroke=('#939398' if primary else 'white') if focus else None
    d.rounded_rectangle(rect,13,fill=fill,outline=stroke,width=2)
    size=16
    while size>12 and ui.face(size,True).getlength(label)>u-x-10:size-=1
    d.text(((x+u)//2,(y+v)//2-1),short(ui,label,u-x-10,size,True),
           anchor='mm',font=ui.face(size,True),fill=fg)


SAVE=(219,3,315,41)


def back_button(d,focus=False,rect=BACK):
    d.rounded_rectangle(rect,13,fill='#1b1c1f',outline='white' if focus else None,width=2)
    glyph(d,'back',(rect[0]+rect[2])//2,(rect[1]+rect[3])//2)


def alert_frame(ui,title,who,detail,action,focus=-1,danger=False):
    im,d=header(ui,title)
    if focus==0:back_button(d,True)
    for label,y,size,bold,col in ((who,66,19,True,'white'),(detail,94,16,False,'#ff948e' if danger else '#b6b7bd')):
        d.text((160,y),short(ui,label,300,size,bold),font=ui.face(size,bold),anchor='mm',fill=col)
    button(ui,d,FULL,action,primary=True,focus=focus==1)
    return im


def editor_heading(ui,d,title,action='Сохранить',active=True,focus=None,remaining=None):
    d.rectangle((0,0,319,45),fill='black')
    back_button(d,focus==0)
    d.text((136,21),short(ui,title,155,16,True),anchor='mm',font=ui.face(16,True),fill='white')
    if action:button(ui,d,SAVE,action,primary=active,focus=focus==1)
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
            d.text((65,y),short(ui,label,width,size,bold),anchor='lm',font=ui.face(size,bold),fill=col)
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
    ImageDraw.Draw(track).rounded_rectangle(rect,48,fill='#111114')
    timed_outline(track,rect,left,radius=48,width=6)
    return track.resize((320,66),Image.Resampling.LANCZOS)


def request_frame(ui,title,subject,code,remaining,next_label,icon=None):
    image,draw=header(ui,title,subtitle=subject,icon=icon)
    code_panel(ui,image,code,remaining)
    button(ui,draw,SECONDARY,'Отказать',danger=True)
    button(ui,draw,PRIMARY,next_label,primary=True)
    return image


def code_panel(ui,image,code,remaining):
    image.paste(_code_track(max(0,min(60,int(remaining)))),(0,48))
    d=ImageDraw.Draw(image)
    code=str(code or '')
    if len(code)==6 and code.isdigit():
        for x,digit in zip((86,112,138,182,208,234),code):
            d.text((x,80),digit,anchor='mm',font=ui.face(33,True),fill='white')
    else:d.text((160,80),'Запрос',anchor='mm',font=ui.face(21,True),fill='white')


def header(ui,title,tool=None,*,subtitle=None,icon=None):
    im=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(im)
    heading(ui,d,title,subtitle,icon)
    if tool:
        d.rounded_rectangle(TOOLS,13,fill='#1b1c1f')
        glyph(d,tool,291,22,'#ff938a' if tool=='exit' else 'white')
    return im,d

def menu_frame(ui,title,rows,pos=0,tool=None,empty='Список пуст',focus=None):
    im,d=header(ui,title,tool and tool[1])
    buttons=[('back',BACK)]
    if tool:buttons.append((tool[0],TOOLS))
    if not rows:d.text((160,102),empty,anchor='mm',font=ui.face(17),fill='#b9bbc1')
    for i,r in enumerate(rows[pos:pos+2]):
        key,label,icon,*detail=r
        sub=detail[0] if detail else ''
        y=47+62*i
        rect=(5,y,311 if len(rows)>2 else 314,y+56)
        buttons.append((key,rect))
        d.rounded_rectangle(rect,14,fill='#1b1c1f')
        col='#ff948e' if icon in ('ban','trash','exit') else 'white'
        glyph(d,icon,31,y+28,col)
        size=16
        while size>14 and ui.face(size,True).getlength(label)>223:size-=1
        d.text((56,y+(18 if sub else 27)),short(ui,label,223,size,True),anchor='lm',font=ui.face(size,True),fill=col)
        if sub:d.text((56,y+39),short(ui,sub,224,13),anchor='lm',font=ui.face(13),fill='#b6b7bd')
        glyph(d,'right',292,y+28,'#adb0b8')
    if len(rows)>2:
        y=47+round(84*pos/(len(rows)-2))
        d.rounded_rectangle((315,y,318,y+34),2,fill='#95969e')
    if focus is not None and 0<=focus<len(buttons):
        d.rounded_rectangle(buttons[focus][1],13,outline='white',width=2)
    return im,buttons

class ReturnHome(Exception):
    """Stop only a passive list. No editor or decision reads this signal."""

def check_alert(nav):
    import os,select
    if getattr(nav,'pending_alert',None) and nav.pending_alert():
        raise ReturnHome()
    if os.environ.get('TID_PANEL_LISTENER')=='1' and select.select([0],[],[],0)[0]:
        if os.read(0,1)==b'!':raise SystemExit(25)

def choose_row(nav,display,touch,ui,title,rows,*,tool=None,empty='Список пуст',position=None,refresh=0,pulse=None):
    from panel import Gesture
    count=len(rows)
    limit=max(0,count-2)
    pos=min(limit,position.get(title,0) if position is not None else 0)
    head=1+int(bool(tool))
    armed=time.monotonic()+.16
    touch.rearm()
    nav.reset(('rows',title),time.monotonic(),0,False,.16)
    focus=None
    gesture=Gesture(armed)
    started=last=time.monotonic()
    dirty=True
    origin=None
    while True:
        if dirty:
            im,buttons=menu_frame(ui,title,rows,pos,tool,empty,focus)
            display.show(im)
            if position is not None:position[title]=pos
            dirty=False
        now=time.monotonic()
        if pulse:pulse()
        if now-last>=60:return 'back'
        if origin is None and gesture.press is None and now-last>.4:
            check_alert(nav)
        if refresh and now-started>=refresh and origin is None and focus is None:return 'refresh'
        events,turns=nav.read(touch,.25)
        if events or turns:last=time.monotonic()
        for ev in events:
            kind,x,y,stamp=ev
            if kind=='down':
                origin=y if stamp>=armed and y>=45 else None
                if focus is not None:focus=None;dirty=True
            if kind=='up' and origin is not None:
                dy=origin-y;origin=None
                if abs(dy)>22:
                    pos=max(0,min(limit,pos+(1 if dy>0 else -1)))
                    gesture.press=None;dirty=True;break
            action=gesture.event(*ev,time.monotonic(),buttons)
            if action is not None:return action
        for turn in turns:
            gesture.press=None;origin=None
            if turn=='click':
                if focus is not None:return buttons[focus][0]
                # Always let the controller resolve the selected action.
                nav.index=head if count else 0
                return nav.turn(turn,buttons)
            if focus is None:focus=head if count else 0
            elif turn==1 and focus==len(buttons)-1 and pos<limit:pos+=1
            elif turn==-1 and focus==head and pos:pos-=1
            else:focus=(focus+turn)%len(buttons)
            dirty=True
            if dirty:break

def confirm(nav,display,touch,ui,title,subtitle,positive=False,pulse=None):
    from panel import Gesture
    touch.rearm()
    now=time.monotonic()
    gesture=Gesture(now+.25)
    nav.reset(('confirm',title),now,0,False,.25)
    last=None
    while time.monotonic()<now+20:
        if pulse:pulse()
        if gesture.x!=last:
            display.show(slide_frame(ui,title,subtitle,gesture.x,positive))
            last=gesture.x
        events,turns=nav.read(touch,.25)
        if turns:return False
        for e in events:
            act=swipe(gesture,e,time.monotonic())
            if act:return act=='slide' and time.monotonic()<now+20
    return False

class Timeline:
    def __init__(self,file):
        self.file=Path(file).resolve()
        self.ids=array('q')
        self.cursor=self.part=0
        self.row=self.stroke=None
        self.failed=False
        self.last=0.
        self.reload()
    def open(self):
        return closing(sqlite3.connect(self.file.as_uri()+'?mode=ro',uri=True,timeout=.12))
    def reload(self):
        try:
            with self.open() as db:
                self.ids=array('q',(r[0] for r in db.execute('SELECT id FROM events ORDER BY id DESC')))
            self.failed=False
        except sqlite3.Error:
            self.ids=array('q')
            self.failed=True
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
        img,d=header(ui,date or 'Журнал')
        def text(x,y,s,size=15,tone='white',bold=False,anchor='lm'):
            d.text((x,y),s,font=ui.face(size,bold),anchor=anchor,fill=tone)
        text(312,22,clock[:8],14,'#b7b7bd',anchor='rm')
        if self.row:
            _,_,kind,who,role,ip,note=self.row
            items=[kind,who+(' · '+role if role and role!='—' else '') if who!='—' else '',ip,note]
            lines=[s for item in items if item and item!='—' for s in wrap(item,ui.face(16,True),296)]
            pages=max(1,(len(lines)+2)//3)
            self.part%=pages
            for i,line in enumerate(lines[self.part*3:self.part*3+3]):
                text(12,58+24*i,line,16,'white' if not i else '#bfc0c6',not i)
            if pages>1:
                for i in range(min(pages,16)):
                    x=160+8*i-4*(min(pages,16)-1)
                    d.ellipse((x-2,122,x+2,126),fill='white' if i==self.part else '#535457')
        else:
            text(160,88,'Ошибка чтения' if self.failed else 'Пока нет событий',17,'#bfc0c6',anchor='mm')
        if self.ids:
            for i in range(31):
                x=10+i*10;r=5 if i%5==0 else 2
                d.rounded_rectangle((x-1,150-r,x+1,150+r),1,fill='#89898e')
            x=10+round(300*self.cursor/max(1,len(self.ids)-1))
            d.rounded_rectangle((x-4,135,x+4,165),4,fill='white')
        return img
