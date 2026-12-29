from pathlib import Path
from functools import lru_cache
from PIL import Image,ImageDraw
import math
from lcd_engine import next_tick,pen
from lcd_style import SPINNER_HZ
POS=(286,95)
@lru_cache(maxsize=SPINNER_HZ+2)
def badge(state,step=0):
    s=5
    im=Image.new('RGBA',(22*s,22*s))
    d=ImageDraw.Draw(im)
    if state=='fault':
        d.ellipse((1,1,109,109),fill='#ff514e')
        d.rounded_rectangle((48,23,62,61),radius=7,fill='white')
        d.ellipse((47,71,63,87),fill='white')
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
    def update(self,now,read,animate):
        if now>=self.poll:
            self.state=read()[2]
            self.poll=now+.45
        spinning=self.state=='wait' and animate
        step=int(now*SPINNER_HZ)%SPINNER_HZ if spinning else 0
        self.frame=min(self.poll,next_tick(now,SPINNER_HZ)) if spinning else self.poll
        key=self.state,step
        if key==self.visible:return False
        self.visible=key
        return True
    def paint(self,im):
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

