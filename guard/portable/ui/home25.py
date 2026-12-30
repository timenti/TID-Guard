from pathlib import Path
from functools import lru_cache
from PIL import Image,ImageDraw
import math
from lcd_engine import next_tick,pen
from lcd_style import SPINNER_HZ
POS=(286,95)

@lru_cache(maxsize=10)
def status_mask(size,kind):
    """Same silhouettes on the LCD clock and the launcher."""
    im=Image.new('L',(200,200))
    pen=ImageDraw.Draw(im)
    def line(a,b,r,fill):
        pen.line((a,b),fill,width=2*r)
        for x,y in (a,b):pen.ellipse((x-r,y-r,x+r,y+r),fill)
    if kind=='vpn':
        points=[(100,9),(175,36),(175,82),(172,103),(165,123),(154,141),
                (140,157),(121,174),(100,188),(79,174),(60,157),(46,141),
                (35,123),(28,103),(25,82),(25,36),(100,9)]
        pen.line(points,255,16,joint='curve')
        for x,y in points:pen.ellipse((x-8,y-8,x+8,y+8),255)
        line((100,55),(100,96),10,255)
        pen.ellipse((89,115,111,137),255)
    elif kind=='time':
        pen.ellipse((4,4,195,195),outline=255,width=18)
        line((100,48),(100,100),10,255)
        line((100,100),(135,121),10,255)
    elif kind=='error':
        line((100,35),(100,110),15,255)
        pen.ellipse((83,139,117,173),255)
    else:return _wifi(im,pen,line,size)
    return im.resize((size,size),Image.Resampling.LANCZOS)

def _wifi(im,pen,line,size):
    for r in (126,88,50):
        points=[(round(100+r*math.sin(math.radians(a))),round(162-r*math.cos(math.radians(a))))
                for a in range(-43,44)]
        pen.line(points,255,width=19,joint='curve')
        for x,y in (points[0],points[-1]):pen.ellipse((x-9,y-9,x+9,y+9),255)
    pen.ellipse((87,149,113,175),255)
    line((30,24),(174,168),20,0)
    line((30,24),(174,168),9,255)
    return im.resize((size,size),Image.Resampling.LANCZOS)

@lru_cache(maxsize=2)
def marker(kind):
    im=Image.new('RGBA',(160,160))
    d=ImageDraw.Draw(im)
    if kind=='error':
        d.ellipse((0,0,159,159),'#111113')
        d.ellipse((12,12,147,147),'#ff514e')
        d.rounded_rectangle((71,36,88,87),radius=8,fill='white')
        d.ellipse((69,100,90,121),'white')
    else:
        d.ellipse((17,17,142,142),'#111113')
        d.ellipse((31,31,128,128),'white')
    return im.resize((16,16),Image.Resampling.LANCZOS)

@lru_cache(maxsize=SPINNER_HZ+2)
def badge(state,step=0):
    s=5
    im=Image.new('RGBA',(22*s,22*s))
    d=ImageDraw.Draw(im)
    if state in ('fault','vpn','time'):
        im.paste('#ff514e',(0,0,110,110),status_mask(110,state))
    elif state=='wait':
        for i in range(8):
            a=math.pi*(i-2)/4
            x,y=math.cos(a),math.sin(a)
            level=(step*8/SPINNER_HZ-i)%8
            if level>7:level=7*(8-level)
            lum=round(250-183*(level/7)**.8)
            for r in range(21,44):
                xx,yy=round(54.5+r*x),round(54.5+r*y)
                d.ellipse((xx-6,yy-6,xx+6,yy+6),fill=(lum,lum,lum,255))
    return im.resize((22,22),Image.Resampling.LANCZOS)

class Indicator:
    """Refresh independently of touch navigation. Never invalidate the gesture or inactivity timer."""
    def __init__(self):
        self.state='wait'
        self.poll=self.frame=0
        self.visible=None
        self.mark=None
    def update(self,now,read,animate,notices=None):
        if now>=self.poll:
            route=read()
            if notices is not None:notices.refresh(route)
            self.state='fault' if notices is not None and notices.network else route[2]
            self.poll=now+.45
        mark=notices.slot() if notices is not None else None
        spinning=self.state=='wait' and animate and not mark
        step=int(now*SPINNER_HZ)%SPINNER_HZ if spinning else 0
        self.frame=min(self.poll,next_tick(now,SPINNER_HZ)) if spinning else self.poll
        key=self.state,step
        if key==self.visible and mark==self.mark:return False
        self.mark=mark
        self.visible=key
        return True
    def paint(self,im):
        if self.mark in ('vpn','time'):
            symbol=badge(self.mark)
            im.paste(symbol,POS,symbol)
            return im
        if self.mark in ('info','error'):
            symbol=marker(self.mark)
            im.paste(symbol,(POS[0]+3,POS[1]+3),symbol)
            return im
        if self.state=='ok':return im
        symbol=badge(*(self.visible or ('wait',0)))
        im.paste(symbol,POS,symbol)
        return im
RECT=((2,2,157,83),(162,2,317,83),(2,88,157,169),(162,88,317,169))
@lru_cache(maxsize=1)
def _blank():
    with Image.open(Path(__file__).with_name('menu25.png')) as im:return im.convert('RGB')
@lru_cache(maxsize=6)
def launcher(face,focus,counts,network=None):
    from tid_ui import label,WHITE,rim
    im=_blank().copy()
    draw=pen(im)
    for (x,y,r,b),n in zip(RECT[:3],counts):
        value='—' if n is None else str(n) if n<100 else '99+'
        label(draw,face,r-9,y+16,value,40,19,True,WHITE,'r')
    if focus in range(len(RECT)):rim(im,RECT[focus],15,WHITE)
    return im

