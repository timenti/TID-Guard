"""Tiny cached alpha masks for the LCD. Never resize a framebuffer or modify PIL globals."""
from functools import lru_cache
from math import ceil,floor
from PIL import Image,ImageDraw
from lcd_style import SIZE,CANVAS

def canvas():
    return Image.new('RGB',SIZE,CANVAS)

S=6
@lru_cache(maxsize=112)
def shape(w,h,radius,width,kind):
    if radius and kind=='rect' and w>=2*radius and h>=2*radius and min(w,h)>5 and width<radius:
        r=int(radius)
        corner=shape(2*r,2*r,0,width,'ellipse').crop((0,0,r,r))
        a=Image.new('L',(w,h),255)
        if width:ImageDraw.Draw(a).rectangle((width,width,w-1-width,h-1-width),fill=0)
        a.paste(corner,(0,0))
        a.paste(corner.transpose(Image.Transpose.FLIP_LEFT_RIGHT),(w-r,0))
        a.paste(corner.transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,h-r))
        a.paste(corner.transpose(Image.Transpose.ROTATE_180),(w-r,h-r))
        return a
    a=Image.new('L',(w*S,h*S))
    d=ImageDraw.Draw(a)
    args=dict(outline=255,width=width*S) if width else dict(fill=255)
    bounds=(0,0,w*S-1,h*S-1)
    if kind=='ellipse':d.ellipse(bounds,**args)
    else:d.rounded_rectangle(bounds,radius*S,**args)
    return a.resize((w,h),Image.Resampling.LANCZOS)
@lru_cache(maxsize=120)
def stroke(points,width,w,h):
    a=Image.new('L',(w*S,h*S))
    d=ImageDraw.Draw(a)
    path=[(round((x+.5)*S-.5),round((y+.5)*S-.5)) for x,y in points]
    d.line(path,fill=255,width=width*S,joint='curve')
    r=width*S//2
    for x,y in path:d.ellipse((x-r,y-r,x+r-1,y+r-1),fill=255)
    return a.resize((w,h),Image.Resampling.LANCZOS)
@lru_cache(maxsize=12)
def curve(w,h,start,end,width):
    a=Image.new('L',(w*S,h*S))
    ImageDraw.Draw(a).arc((0,0,w*S-1,h*S-1),start,end,fill=255,width=width*S)
    return a.resize((w,h),Image.Resampling.LANCZOS)

class LCDPen(ImageDraw.ImageDraw):
    def _shape(self,xy,radius,fill,outline,width,kind):
        x,y,b,c=map(round,xy)
        w,h=b-x+1,c-y+1
        if w<1 or h<1:return
        if fill is not None:self.bitmap((x,y),shape(w,h,radius,0,kind),fill=fill)
        if outline is not None and width:self.bitmap((x,y),shape(w,h,radius,width,kind),fill=outline)
    def rounded_rectangle(self,xy,radius=0,fill=None,outline=None,width=1,**kw):
        if kw or not radius or len(xy)!=4:return super().rounded_rectangle(xy,radius,fill,outline,width,**kw)
        self._shape(xy,round(radius),fill,outline,width,'rect')
    def ellipse(self,xy,fill=None,outline=None,width=1):
        if len(xy)!=4:return super().ellipse(xy,fill,outline,width)
        self._shape(xy,0,fill,outline,width,'ellipse')
    def arc(self,xy,start,end,fill=None,width=1):
        if len(xy)!=4:return super().arc(xy,start,end,fill,width)
        x,y,b,c=map(round,xy)
        self.bitmap((x,y),curve(b-x+1,c-y+1,start,end,width),fill=fill)
    def line(self,xy,fill=None,width=1,joint=None):
        if len(xy)==4 and isinstance(xy[0],(int,float)):
            if xy[0]==xy[2] or xy[1]==xy[3]:return super().line(xy,fill,width,joint)
            xy=[xy[:2],xy[2:]]
        if not xy or not isinstance(xy[0],(tuple,list)) or (len(xy)==2 and
            (xy[0][0]==xy[1][0] or xy[0][1]==xy[1][1])):return super().line(xy,fill,width,joint)
        width=max(1,width)
        xx,yy=zip(*xy)
        x=floor(min(xx))-width
        y=floor(min(yy))-width
        w=ceil(max(xx))-x+width+1
        h=ceil(max(yy))-y+width+1
        mask=stroke(tuple((a-x,b-y) for a,b in xy),width,w,h)
        self.bitmap((x,y),mask,fill=fill)
def pen(im):
    if im.mode=='RGB' and im.size==SIZE:return LCDPen(im)
    return ImageDraw.Draw(im)

