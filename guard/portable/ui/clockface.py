"""Local clock and animated session, device and status indicators."""
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from PIL import Image,ImageDraw,ImageFont,ImageChops
import os,time
from lcd_engine import eased
from lcd_style import SIZE,CLOCK_STEPS,CLOCK_INTERVAL
ZONE=timezone(timedelta(hours=3))
DAYS='Понедельник Вторник Среда Четверг Пятница Суббота Воскресенье'.split()
MONTHS='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()

# Original 47 × 72 numeral skeletons. Points are either lines or cubic Béziers.
SHAPES=[
 [[(23,0),(7,0,0,14,0,36),(0,58,7,72,23,72),(39,72,46,58,46,36),(46,14,39,0,23,0)]],
 [[(2,15),(22,1),(24,1),(24,71)]],
 [[(1,19),(2,8,11,0,23,0),(36,0,44,8,44,19),(44,28,40,33,30,43),(1,70),(1,71),(46,71)]],
 [[(1,16),(4,5,12,0,24,0),(36,0,44,7,44,18),(44,28,36,34,25,34),(18,34)],
  [(25,34),(38,34,46,41,46,52),(46,64,36,72,22,72),(10,72,2,66,0,55)]],
 [[(37,71),(37,1),(33,1),(-1,49),(-1,51),(49,51)]],
 [[(42,1),(6,1),(4,33),(6,33),(10,28,16,25,23,25),(36,25,46,34,46,48),(46,62,36,72,22,72),(10,72,2,65,0,55)]],
 [[(44,14),(41,5,34,0,24,0),(8,0,0,14,0,39),(0,61,8,72,24,72),(37,72,46,62,46,49),(46,36,37,26,24,26),(12,26,2,35,1,47)]],
 [[(0,1),(45,1),(45,3),(13,71)]],
 [[(23,33),(11,33,3,26,3,17),(3,7,12,0,23,0),(34,0,43,7,43,17),(43,26,35,33,23,33),
   (9,33,0,41,0,52),(0,64,10,72,23,72),(36,72,46,64,46,52),(46,41,37,33,23,33)]],
 [[(2,58),(5,67,12,72,22,72),(38,72,46,58,46,33),(46,11,38,0,22,0),(9,0,0,10,0,23),(0,36,9,46,22,46),(34,46,44,37,45,25)]]
]
@lru_cache(maxsize=10)
def digit(i):
    im=Image.new('L',(248,344))
    draw=ImageDraw.Draw(im)
    for path in SHAPES[i]:
        points=[path[0]]
        for seg in path[1:]:
            if len(seg)==2:points.append(seg);continue
            a=points[-1]
            for j in range(1,29):
                t=j/28
                u=1-t
                points.append(tuple(u**3*a[k]+3*t*u*u*seg[k]+3*t*t*u*seg[k+2]+t**3*seg[k+4] for k in range(2)))
        pts=[(round((x+8)*4),round((y+7)*4)) for x,y in points]
        draw.line(pts,255,37,joint='curve')
        for x,y in pts:
            draw.ellipse((x-18,y-18,x+18,y+18),fill=255)
    return im.resize((62,86),Image.Resampling.LANCZOS)
@lru_cache(maxsize=1)
def date_font():
    return ImageFont.truetype('C:/Windows/Fonts/segoeui.ttf' if os.name=='nt' else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',18)
def caption(n,device=False):
    if not n:return ''
    forms=('устройство','устройства','устройств') if device else ('сеанс','сеанса','сеансов')
    index=2 if 11<=n%100<=14 else 0 if n%10==1 else 1 if 2<=n%10<=4 else 2
    return str(n)+' '+forms[index]

@lru_cache(maxsize=32)
def _measure(title,width):
    s=2
    path='C:/Windows/Fonts/segoeuib.ttf' if os.name=='nt' else '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
    for size in (28,26,24,22,20):
        f=ImageFont.truetype(path,size)
        if f.getlength(title)<width*s-66:break
    x=round((width*s-f.getlength(title)-42)/2)
    return x,f

@lru_cache(maxsize=20)
def badge(title,width,device):
    s=2
    im=Image.new('L',(width*s,60))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((0,0,width*s-1,59),radius=29,fill=248)
    x,f=_measure(title,width)
    if device=='user':
        d.ellipse((x+8,12,x+24,28),outline=8,width=3)
        d.arc((x,31,x+32,55),180,360,fill=8,width=3)
    elif device:
        d.rounded_rectangle((x+5,14,x+26,45),radius=5,outline=8,width=3)
        d.line((x+12,39,x+19,39),fill=8,width=3)
    else:
        d.rounded_rectangle((x,16,x+31,38),radius=5,outline=8,width=3)
        d.line((x+16,38,x+16,44),fill=8,width=3)
        d.line((x+8,44,x+23,44),fill=8,width=3)
    d.text((x+42,28),title,font=f,anchor='lm',fill=8)
    return im.resize((width,30),Image.Resampling.LANCZOS)

def layout(a,b,notice=None):
    width=132 if a and b and notice else 138
    sizes=(width if a else 0,width if b else 0,30 if notice else 0)
    x=(320-sum(sizes)-6*max(0,sum(bool(w) for w in sizes)-1))//2
    result=[]
    for w in sizes:
        result.append((x,w))
        if w:x+=w+6
    return tuple(result)

@lru_cache(maxsize=5)
def symbol(kind):
    im=Image.new('L',(240,240))
    d=ImageDraw.Draw(im)
    d.ellipse((0,0,239,239),fill=248)
    if kind in ('network','vpn','time','error'):
        from home25 import status_mask
        im.paste(4,(32,32,208,208),status_mask(176,kind))
    else:
        d.ellipse((103,42,136,75),fill=8)
        d.rounded_rectangle((105,96,134,193),radius=13,fill=8)
    return im.resize((30,30),Image.Resampling.LANCZOS)

DURATION=max(.26,CLOCK_INTERVAL*CLOCK_STEPS)
def _ease(value):
    return eased(max(0.,min(1.,value)))

@lru_cache(maxsize=24)
def _parts(count,width,device):
    title=caption(count,device)
    x,_=_measure(title,width)
    im=badge(title,width,device)
    split=(x+37)//2
    # Keep the outline and pictogram fixed. Only the caption rolls inside.
    icon=im.crop((x//2-1,4,split,26))
    _,font=_measure(title,width)
    digit_end=round((x+42+font.getlength(str(count)))/2)+1
    digits=im.crop((split,4,digit_end,26))
    text=im.crop((digit_end,4,width-6,26))
    return x//2,icon,digits,text

def _roll(a,b,width,device,t):
    x,icon,old,label0=_parts(a,width,device)
    y,_,new,label1=_parts(b,width,device)
    pill=Image.new('L',(width*2,60))
    ImageDraw.Draw(pill).rounded_rectangle((0,0,width*2-1,59),29,fill=248)
    pill=pill.resize((width,30),Image.Resampling.LANCZOS)
    left=round(x+(y-x)*t)-1
    pill.paste(icon,(left,4))
    dx=left+icon.width
    direction=1 if b>a else -1
    span=round(old.width+(new.width-old.width)*t)
    change=caption(a,device).split()[1]!=caption(b,device).split()[1]
    label=label0 if t<.5 else label1
    if change:
        # Keep the noun readable while the plural suffix changes.
        label=label.point(lambda c:248+(c-248)*(.74+.26*_ease(abs(2*t-1))))
    pill.paste(label.crop((0,0,min(label.width,width-5-dx-span),22)),(dx+span,4))
    for part,offset,opacity in ((old,-t,1-t),(new,1-t,t)):
        dy=round(direction*offset*11)
        region=part.crop((0,max(0,-dy),part.width,22-max(0,dy)))
        region=region.point(lambda c:248+(c-248)*_ease(opacity))
        pos=(dx+round((span-region.width)/2),4+max(0,dy))
        box=(*pos,pos[0]+region.width,pos[1]+region.height)
        pill.paste(ImageChops.darker(pill.crop(box),region),pos)
    return pill

@lru_cache(maxsize=5)
def _circle(kind):
    red=symbol(kind)
    if kind=='info':return red.convert('RGB')
    muted=red.point(lambda c:round(c*.34))
    return Image.merge('RGB',(red,muted,muted))

def _draw_row(rgb,old,new,t):
    # Reserve space before a fade-in. On removal release it in reverse order.
    add=any(y and not x for x,y in zip(old,new))
    drop=any(x and not y for x,y in zip(old,new))
    keep=any(x and y for x,y in zip(old,new))
    start=.37 if drop else 0.
    stop=.63 if add else 1.
    move=_ease((t-start)/(stop-start))
    for i,((x0,w0),(x1,w1)) in enumerate(zip(layout(*old),layout(*new))):
        if not w0 and not w1:continue
        opacity=1.
        if not w0 or not w1:
            phase=t if w1 else 1.-t
            opacity=_ease((phase-.49)/.51) if keep or (drop and add) else _ease((phase-.28)/.72)
            if opacity<=0:continue
            x,w=(x1,w1) if w1 else (x0,w0)
        else:
            x=round(x0+(x1-x0)*move)
            w=round(w0+(w1-w0)*move)
        n=new[i] or old[i]
        if i==2:
            if w0 and w1 and old[i]!=new[i]:
                # One physical slot, even on an error-to-information transition.
                n=old[i] if t<.5 else new[i]
                opacity=_ease(abs(2*t-1))
            pill=_circle(n)
        elif w0 and w1 and old[i]!=new[i] and 0<t<1:
            pill=_roll(old[i],new[i],w,i==1,_ease(t)).convert('RGB')
        else:
            if t==0:n=old[i]
            pill=badge(caption(n,i==1),w,i==1).convert('RGB')
        y=5
        if opacity<1:
            scale=.82+.18*opacity
            size=round(w*scale),round(30*scale)
            x+=round((w-size[0])/2)
            y+=round((30-size[1])/2)+round(1-opacity)
            pill=pill.resize(size,Image.Resampling.LANCZOS).point(lambda c:c*opacity)
        rgb.paste(pill,(x,y))

def frame(minute,count,devices,notice=None,old=(0,0,0),t=1):
    dt=datetime.fromtimestamp(minute*60,ZONE)
    im=Image.new('L',SIZE)
    d=ImageDraw.Draw(im)
    old=(*old,0)[:3]
    new=(count,devices,notice)
    if t>=1:old=new
    if t<=0:new=old
    if any(old)==any(new):shift=18 if any(new) else 0
    else:shift=round(18*_ease((t if any(new) else 1-t)/.45))
    digits=dt.strftime('%H%M')
    widths=[44 if c=='1' else 62 for c in digits]
    x=(320-sum(widths)-28)//2
    for j,c in enumerate(digits):
        im.paste(digit(int(c)).crop((0,0,widths[j],86)),(x,24+shift))
        x+=widths[j]
        if j==1:
            cx=x+14
            x+=28
    dot=Image.new('L',(56,56))
    ImageDraw.Draw(dot).ellipse((5,5,50,50),fill=255)
    dot=dot.resize((14,14),Image.Resampling.LANCZOS)
    for y in (44,77):im.paste(dot,(cx-7,y+shift))
    label=f'{DAYS[dt.weekday()]}, {dt.day} {MONTHS[dt.month-1]}'
    d.text((160,134+shift),label,font=date_font(),anchor='mm',fill=185)
    rgb=im.convert('RGB')
    _draw_row(rgb,old,new,t)
    return rgb

@lru_cache(maxsize=3)
def clock(minute,count=0,devices=0,notice=None):
    return frame(minute,count,devices,notice)

class ClockMotion:
    """The home loop schedules frames without blocking touch or incoming cards."""
    def __init__(self):
        self.old=None
        self.start=0.
    def begin(self,old,new,now):
        self.old=old if old!=new else None
        self.start=now
    def render(self,minute,new,now):
        t=(now-self.start)/DURATION
        if self.old is None or t>=1:
            self.old=None
            return clock(minute,*new)
        return frame(minute,*new,old=self.old,t=max(0.,t))

def transfer_frame(ui,row,multiple=False):
    from activity import transfer
    return transfer(ui.face,row,time.monotonic(),multiple)
