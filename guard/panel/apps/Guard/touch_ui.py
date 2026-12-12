"""Shared touchscreen confirmation and read-only event timeline for the 320x172 LCD."""
from array import array
from contextlib import closing
from pathlib import Path
import sqlite3,time
from PIL import Image,ImageDraw

def slide_frame(ui,title,subtitle,x,positive=False):
    im=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(im)
    fg='#c5c5c8'
    def center(y,s,size,heavy=False,color='white',at=160,w=304):
        while size>12 and ui.face(size,heavy).getlength(s)>w:size-=1
        face=ui.face(size,heavy)
        while s and face.getlength(s)>w:s=s[:-2]+'…'
        d.text((at,y),s,anchor='mm',font=face,fill=color)
    center(19,title,21,True)
    center(45,subtitle,16,False,fg)
    d.rounded_rectangle((5,63,314,146),41,fill='#1d1d20',outline='#39393e')
    color='#96e8c1' if positive else '#ff938a'
    if x<12:center(104,'Проведите вправо',18,True,'white',194,205)
    cx=min(273,47+int(x))
    if cx>47:d.rounded_rectangle((10,68,cx+36,141),36,fill='#343739' if positive else '#3d2c2d')
    d.ellipse((cx-36,68,cx+36,140),fill=color)
    d.line([(cx-11,104),(cx+10,104)],fill='black',width=4)
    d.line([(cx,93),(cx+11,104),(cx,115)],fill='black',width=4,joint='curve')
    center(159,'Коснитесь экрана, чтобы вернуться',13,False,fg)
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
                if sy<44:return 'exit' if sx>=205 else 'reload'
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
        img=Image.new('RGB',(320,172),'black')
        d=ImageDraw.Draw(img)
        def label(x,y,s,size=15,ink='white',bold=False,anchor='lm'):
            d.text((x,y),s,font=ui.face(size,bold),anchor=anchor,fill=ink)
        label(10,21,str(self.row[1]) if self.row else 'Журнал',15,'#bebec2')
        d.rounded_rectangle((209,2,317,42),20,fill='#202023')
        label(263,21,'Назад',16,'white',True,'mm')
        if self.row:
            _,_,kind,who,role,ip,note=self.row
            lines=[s for item in (kind,who+' · '+role if who!='—' else '',ip,note)
                   if item and item!='—' for s in wrap(item,ui.face(15,True),298)]
            pages=max(1,(len(lines)+2)//3)
            self.part%=pages
            for i,line in enumerate(lines[self.part*3:self.part*3+3]):
                label(10,54+i*21,line,15,'white' if not i else '#c6c6c9',not i)
            if pages>1:label(10,117,f'Ещё  {self.part+1}/{pages}',13,'#c6c6c9')
        else:
            msg='Ошибка чтения' if self.failed else 'Обновите журнал' if self.ids else 'Пока нет событий'
            label(160,77,msg,18,'white',True,'mm')
        n=len(self.ids)
        if n:
            label(310,117,f'{self.cursor+1:,} / {n:,}'.replace(',',' '),14,'white',True,'rm')
            count=min(n,31)
            for i in range(count):
                x=12+round(295*i/max(1,count-1))
                r=2 if i%5==0 else 1
                d.ellipse((x-r,146-r,x+r,146+r),fill='#89898e')
            x=12+round(self.cursor*295/max(1,n-1))
            d.rounded_rectangle((x-5,132,x+5,161),5,fill='white')
        return img
