"""Monochrome minute face. Time matches Guard's Moscow log."""
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from PIL import Image,ImageDraw,ImageFont
import os,time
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

@lru_cache(maxsize=20)
def badge(title,width,device):
    s=2
    im=Image.new('L',(width*s,60))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((0,0,width*s-1,59),radius=29,fill=248)
    path='C:/Windows/Fonts/segoeuib.ttf' if os.name=='nt' else '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
    for size in (28,26,24,22,20):
        f=ImageFont.truetype(path,size)
        if f.getlength(title)<width*s-66:break
    x=round((width*s-f.getlength(title)-42)/2)
    if device:
        d.rounded_rectangle((x+5,14,x+26,45),radius=5,outline=8,width=3)
        d.line((x+12,39,x+19,39),fill=8,width=3)
    else:
        d.rounded_rectangle((x,16,x+31,38),radius=5,outline=8,width=3)
        d.line((x+16,38,x+16,44),fill=8,width=3)
        d.line((x+8,44,x+23,44),fill=8,width=3)
    d.text((x+42,28),title,font=f,anchor='lm',fill=8)
    return im.resize((width,30),Image.Resampling.LANCZOS)

def layout(a,b,tx=0):
    width=125 if a and b and tx else 138
    sizes=(width if a else 0,width if b else 0,44 if tx else 0)
    x=(320-sum(sizes)-6*max(0,sum(bool(w) for w in sizes)-1))//2
    result=[]
    for w in sizes:
        result.append((x if w else 160,w))
        if w:x+=w+6
    return tuple(result)

@lru_cache(maxsize=3)
def arrows(tx):
    im=Image.new('L',(88,60))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((0,0,87,59),29,fill=248)
    for n in (1,2):
        if not (tx&n):continue
        x=44 if tx!=3 else (30 if n==1 else 58)
        a,b=(14,45) if n==1 else (45,14)
        y=b+(-11 if n==1 else 11)
        d.line((x,a,x,b),8,4)
        d.line([(x-11,y),(x,b),(x+11,y)],8,4,joint='curve')
    return im.resize((44,30),Image.Resampling.LANCZOS)

def frame(minute,count,devices,tx=0,old=(0,0,0),t=1):
    dt=datetime.fromtimestamp(minute*60,ZONE)
    im=Image.new('L',(320,172))
    d=ImageDraw.Draw(im)
    mix=lambda a,b:round(a+(b-a)*t)
    old=(*old,0)[:3]
    new=(count,devices,tx)
    shift=mix(18 if any(old) else 0,18 if any(new) else 0)
    for i,((x0,w0),(x1,w1)) in enumerate(zip(layout(*old),layout(*new))):
        x,w=mix(x0,x1),mix(w0,w1)
        if w<2:continue
        n=new[i] or old[i]
        full=max(w0,w1)
        pill=arrows(n) if i==2 else badge(caption(n,i==1),full,i==1)
        if w<full:
            pill=pill.crop(((full-w)//2,0,(full-w)//2+w,30)).point(lambda c:c*w/full)
        im.paste(pill,(x,5))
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
    return im.convert('RGB')

@lru_cache(maxsize=3)
def clock(minute,count=0,devices=0,tx=0):
    return frame(minute,count,devices,tx)

def transition(display,minute,old,new):
    import time
    if tuple(map(bool,old))!=tuple(map(bool,new)):
        start=time.monotonic()
        for i in range(1,8):
            t=i/8
            display.show(frame(minute,*new,old=old,t=t*t*(3-2*t)))
            time.sleep(max(0,start+.023*i-time.monotonic()))
    display.show(clock(minute,*new))

def transfer_frame(ui,row,multiple=False):
    from touch_ui import short,glyph
    im=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((5,4,314,42),18,fill='#1b1c1f')
    glyph(d,'devices' if row['device'] else 'person',28,23)
    d.text((53,22),short(ui,row['who'],220,16,True),anchor='lm',font=ui.face(16,True),fill='white')
    glyph(d,'right',292,23,'#b3b4ba')
    up=row['up']
    path=row['path'].replace('\\','/')
    folder,_,name=path.rpartition('/')
    d.line([(17,63),(48,63),(62,77),(62,121),(17,121),(17,63)],fill='white',width=3,joint='curve')
    d.line([(47,64),(47,78),(61,78)],fill='white',width=2)
    a,b=(109,86) if up else (86,109)
    d.line((39,a,39,b),'white',3)
    y=b+(9 if up else -9)
    d.line([(30,y),(39,b),(48,y)],fill='white',width=3)
    status='Загрузка' if up else 'Скачивание'
    if row['finished']:status='Прервано' if row['total'] and row['done']<row['total'] else 'Завершено'
    d.text((80,63),status,anchor='lm',font=ui.face(14),fill='#aaaab1')
    if multiple:
        d.rounded_rectangle((245,49,314,80),12,fill='#242427')
        d.text((280,64),'Все',anchor='mm',font=ui.face(14,True),fill='white')
    shown=short(ui,name,230,18,True)
    stem,sep,suffix=name.rpartition('.')
    if shown!=name and stem and sep and 1<=len(suffix)<=8:
        width=230-ui.face(18,True).getlength(sep+suffix)
        if width>60:shown=short(ui,stem,width,18,True)+sep+suffix
    d.text((80,91),shown,anchor='lm',font=ui.face(18,True),fill='white')
    d.text((80,118),short(ui,folder,230,14),anchor='lm',font=ui.face(14),fill='#c5c6cb')
    d.rounded_rectangle((13,145,306,153),4,fill='#303136')
    if row['total']:
        end=min(306,13+round(293*row['done']/row['total']))
        if end>13:d.rounded_rectangle((13,145,end,153),4,fill='white')
    else:
        x=13+round(213*abs(time.monotonic()%2-1))
        d.rounded_rectangle((x,145,x+80,153),4,fill='white')
    return im
