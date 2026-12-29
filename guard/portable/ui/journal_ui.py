"""Read-only local journal. Snapshot IDs and times, fetch three titles at a time."""
from array import array
from bisect import bisect_left
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import sqlite3
import time

import tid_ui as ui
import lcd_style as style
from touch_ui import choose_row
from lcd_engine import toolbar,action_surface

MONTHS='Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь'.split()
GENITIVE='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
WEEKDAY='пн вт ср чт пт сб вс'.split()
ZONE=timezone(timedelta(hours=3))


@lru_cache(maxsize=128)
def day_number(value):
    if value[2:3]==value[5:6]=='.':
        y,m,d=value[6:],value[3:5],value[:2]
    elif value[4:5]==value[7:8]=='-':
        y,m,d=value[:4],value[5:7],value[8:]
    else:return 0
    if not (y+m+d).isascii() or not (y+m+d).isdigit():return 0
    try:datetime(int(y),int(m),int(d))
    except ValueError:return 0
    return int(y+m+d)


def moment(stamp):
    # Guard writes DD.MM.YYYY HH:MM:SS in Moscow time. Never use the
    # collector's insertion time to order deferred Storage events.
    if not isinstance(stamp,str) or len(stamp)!=19 or stamp[10]!=' ':return 0
    day=day_number(stamp[:10])
    h,m,s=stamp[11:13],stamp[14:16],stamp[17:]
    if not (day and stamp[13]==stamp[16]==':' and (h+m+s).isascii()
            and (h+m+s).isdigit() and h<'24' and m<'60' and s<'60'):return 0
    return day*1000000+int(h+m+s)


class Journal:
    def __init__(self,file):
        self.file=Path(file).resolve()
        self.stamps=array('q')
        self.ids=array('q')
        self.failed=False
        self.busy=False
        self.page_error=''
        self.retry_at=0.
        self.generation=0
        self.reload()

    def open(self):
        return closing(sqlite3.connect(self.file.as_uri()+'?mode=ro',uri=True,timeout=.025))

    def reload(self):
        try:
            with self.open() as db:
                rows=[(moment(ts),i) for i,ts in db.execute('SELECT id,stamp FROM events')]
            rows.sort()
            self.stamps=array('q',(t for t,i in rows))
            self.ids=array('q',(i for t,i in rows))
            self.failed=False
            self.busy=False
            self.page_error=''
        except sqlite3.Error as error:
            # A transient writer must not erase the user's snapshot or scroll position.
            self.failed=True
            self.busy=(getattr(error,'sqlite_errorcode',0)&255) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)

    def bounds(self,prefix):
        if prefix=='?':return 0,bisect_left(self.stamps,1)
        if not prefix:return 0,len(self.ids)
        step=10**(14-len(prefix))
        start=int(prefix)*step
        return bisect_left(self.stamps,start),bisect_left(self.stamps,start+step)

    def buckets(self,prefix,ascending=False):
        a,b=self.bounds(prefix)
        step=10**(14-(len(prefix)+2 if prefix else 4))
        groups=[]
        while a<b:
            v=self.stamps[a]//step
            stop=min(b,bisect_left(self.stamps,(v+1)*step,a+1,b))
            groups.append((str(v).zfill(4 if not prefix else len(prefix)+2) if v else '?',stop-a))
            a=stop
        if not ascending:groups.reverse()
        return groups

    def selection(self,prefix,ascending=False):
        a,b=self.bounds(prefix)
        rows=self.ids[a:b]
        if not ascending:rows.reverse()
        return rows

    def visible(self,ids):
        if not ids:return {}
        if len(ids)>3:raise ValueError('only visible rows')
        try:
            with self.open() as db:
                page={i:(ts,kind) for i,ts,kind in db.execute(
                    'SELECT id,stamp,kind FROM events WHERE id IN (?,?,?)',
                    (list(ids)+[None]*3)[:3])}
        except sqlite3.Error as error:
            code=getattr(error,'sqlite_errorcode',0) & 255
            busy=code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)
            self.page_error='Журнал занят' if busy else 'Ошибка чтения'
            self.retry_at=time.monotonic()+(.45 if busy else 3.)
            return {}
        self.page_error=''
        return page

    def redraw(self):
        # choose_row invalidates the cached page only outside an active gesture.
        if self.page_error and time.monotonic()>=self.retry_at:
            self.generation+=1
            self.retry_at=time.monotonic()+3.
        return self.generation


def date_label(p):
    if p=='?':return 'Без даты'
    if not p:return 'По дате'
    if len(p)==4:return p
    month=int(p[4:6])-1
    if len(p)==6:return MONTHS[month]+' '+p[:4]
    if len(p)==8:return str(int(p[6:8]))+' '+GENITIVE[month]+' '+p[:4]
    title=p[6:8]+'.'+p[4:6]+'.'+p[2:4]+' · '+p[8:10]+':'
    if len(p)>10:return title+p[10:12]
    return p[6:8]+'.'+p[4:6]+' · '+p[8:10]+':00–'+p[8:10]+':59'


def name(p):
    if p=='?' or len(p)==4:return date_label(p)
    if len(p)==6:return MONTHS[int(p[4:6])-1]
    if len(p)==8:
        d=datetime(int(p[:4]),int(p[4:6]),int(p[6:8]))
        return str(d.day)+' '+GENITIVE[d.month-1]+' · '+WEEKDAY[d.weekday()]
    if len(p)==10:return p[8:]+':00 – '+p[8:]+':59'
    return p[8:10]+':'+p[10:]


def periods(index,prefix,ascending,today=None):
    rows=[]
    if not prefix:
        now=today or datetime.now(ZONE)
        for day,title in ((now,'Сегодня'),(now-timedelta(days=1),'Вчера')):
            p=day.strftime('%Y%m%d')
            a,b=index.bounds(p)
            if a<b:rows.append((('group',p),title,b-a))
    elif len(prefix)>=8:
        a,b=index.bounds(prefix)
        if a<b:rows.append((('events',prefix),'Весь день' if len(prefix)==8 else 'Весь час',b-a))
    for p,n in index.buckets(prefix,ascending):
        leaf=p=='?' or len(p)==12 or (len(p)==10 and n<=60)
        rows.append((('events' if leaf else 'group',p),name(p),n))
    return rows


@lru_cache(maxsize=2)
def sort_icon(ascending):
    from PIL import Image,ImageDraw
    if ascending:return sort_icon(False).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    icon=Image.new('L',(144,144))
    pen=ImageDraw.Draw(icon)
    def stroke(x,y,r,b):
        pen.line((x,y,r,b),fill=255,width=12)
        for a,c in ((x,y),(r,b)):
            pen.ellipse((a-6,c-6,a+5,c+5),255)
    for i in range(3):stroke(14,32+40*i,74-18*i,32+40*i)
    stroke(105,27,105,117)
    stroke(105,117,80,92)
    stroke(105,117,130,92)
    return icon.resize((24,24),Image.Resampling.LANCZOS)


def paint(screen,title,rows,offset,tool,empty,focus,compact,*,index,ascending):
    entries=not rows or isinstance(rows,array)
    latest='dates' in tool
    page=ui.ListPage(screen,'' if latest else title,len(rows),offset)
    im,d=page.im,page.d
    if latest:
        ui.label(d,screen.face,110,20,title,112,19,True,ui.WHITE,'m')
        action_surface(d,style.HEADER_ACTIONS['dates'][1],fill=style.TOOL,radius=18,outline=style.TOOL_EDGE,width=1)
        ui.label(d,screen.face,221,20,'По дате',79,16,False,ui.WHITE,'m')
        page.buttons.append(('dates',style.HEADER_ACTIONS['dates'][0]))
    toolbar(d)
    d.bitmap((284,8),sort_icon(ascending),fill=ui.WHITE)
    page.buttons.append(('sort',style.HEADER_ACTIONS['sort'][0]))
    if not rows:
        ui.label(d,screen.face,160,103,empty,294,17,False,ui.MUTED,'m')
    parts=rows[page.pos:page.pos+3]
    values=index.visible(parts) if entries else {}
    for i,row in enumerate(parts):
        if entries:
            y=page.cell(i,row,indent=17)
            if index.page_error:
                if i==0:ui.label(d,screen.face,17,y,index.page_error,280,17,False,ui.MUTED)
                continue
            stamp,kind=values.get(row,('','Запись недоступна'))
            stamp=str(stamp)
            valid=moment(stamp)
            day=str(valid).zfill(14) if valid else ''
            left=day[6:8]+'.'+day[4:6]+'.'+day[2:4] if day else 'Без даты'
            event=kind or 'Событие'
            font=screen.face(15,False)
            if font.getlength(event)>185:
                lines=style.wrap_words(event,font,185)
                for n,line in enumerate(lines[:2]):
                    # Indicate continuation even when the last visible word fits.
                    if n and len(lines)>2:line+='…'
                    ui.label(d,screen.face,17,y-9+18*n,line,185,15,False,ui.WHITE)
            else:ui.label(d,screen.face,17,y,event,185,16,False,ui.WHITE)
            if latest:ui.label(d,screen.face,279,y-8,left,70,13,False,ui.MUTED,'r')
            ui.label(d,screen.face,279,y+8 if latest else y,stamp[11:] if valid else '—',
                     72,15,False,ui.WHITE if latest else ui.MUTED,'r')
        else:
            key,label,count=row
            y=page.cell(i,key,indent=17)
            ui.label(d,screen.face,17,y,label,195,17,False,ui.WHITE)
            ui.label(d,screen.face,279,y,format(count,',').replace(',',' '),62,16,False,ui.MUTED,'r')
        ui.arrow(d,295,y)
    return page.finish(focus)


class Browser:
    # Each parent keeps only its own list offset and encoder selection.
    def __init__(self,file):
        self.index=Journal(file)
        self.stack=[('events','',{})]
        self.ascending=False

    def view(self):
        mode,prefix,pos=self.stack[-1]
        if mode=='group':
            return date_label(prefix),periods(self.index,prefix,self.ascending),['sort']
        tools=['dates','sort'] if not prefix else ['sort']
        return date_label(prefix) if prefix else 'Журнал',self.index.selection(prefix,self.ascending),tools

    def run(self,nav,display,touch,screen):
        from touch_ui import Timeline
        from time import monotonic
        # An empty first read gets one idle retry. A persistent writer must
        # not keep resetting the menu's 60 second timeout.
        first_retry=True
        while self.stack:
            mode,prefix,pos=self.stack[-1]
            title,rows,tools=self.view()
            retry=first_retry and self.index.busy and not rows and len(self.stack)==1
            first_retry=False
            def draw(*args):
                return paint(*args,index=self.index,ascending=self.ascending)
            # Tool count is also the number of encoder stops before a row.
            pick=choose_row(nav,display,touch,screen,title,rows,tool=tools,
                empty='Журнал занят' if self.index.busy else ('Ошибка чтения' if self.index.failed else 'Пока нет событий'),
                refresh=.45 if retry else 0,
                position=pos,compact=True,painter=draw,pull_reload=len(self.stack)==1,
                repaint=self.index.redraw if mode=='events' else None)
            if pick=='back':
                if monotonic()-nav.last>=60:return
                self.stack.pop()
                if len(self.stack)==1:self.index.reload()
            elif pick=='refresh':
                self.index.reload()
                if not self.index.failed:pos.clear()
            elif pick=='sort':
                self.ascending=not self.ascending
                for _,_,saved in self.stack:saved.clear()
                if not prefix:self.index.reload()
            elif pick=='dates':
                self.stack.append(('group','',{}))
            elif isinstance(pick,tuple):
                self.stack.append((*pick,{}))
            elif isinstance(pick,int) and pick in rows and not self.index.page_error:
                return Timeline(self.index.file,rows,rows.index(pick))

