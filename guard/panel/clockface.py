"""Monochrome minute face. Time matches Guard's Moscow log."""
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from PIL import Image,ImageDraw,ImageFont
import os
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
def connected(n):
    if not n:return ''
    suffix='й' if 11<=n%100<=14 else 'е' if n%10==1 else 'я' if 2<=n%10<=4 else 'й'
    return str(n)+' подключени'+suffix
@lru_cache(maxsize=1)
def caption_font():
    return ImageFont.truetype('C:/Windows/Fonts/segoeuib.ttf' if os.name=='nt' else '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',14)
@lru_cache(maxsize=3)
def badge(count):
    s=3
    title=connected(count)
    font=ImageFont.truetype(caption_font().path,14*s)
    width=round(font.getlength(title)/s)+54
    im=Image.new('L',(width*s,30*s))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((0,0,width*s-1,30*s-1),radius=15*s,fill=248)
    d.rounded_rectangle((13*s,8*s,30*s,20*s),radius=3*s,outline=8,width=5)
    d.line((21*s,20*s,21*s,22*s),fill=8,width=5)
    d.line((17*s,22*s,26*s,22*s),fill=8,width=5)
    d.text((37*s,14*s),title,font=font,anchor='lm',fill=8)
    return im.resize((width,30),Image.Resampling.LANCZOS)
@lru_cache(maxsize=2)
def clock(minute,count=0):
    dt=datetime.fromtimestamp(minute*60,ZONE)
    im=Image.new('L',(320,172))
    d=ImageDraw.Draw(im)
    shift=18 if count else 0
    if count:
        pill=badge(count)
        im.paste(pill,((320-pill.width)//2,5))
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
