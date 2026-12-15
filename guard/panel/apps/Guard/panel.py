"""Touch controls shared by the two local NanoKVM applications."""
import time
from functools import lru_cache

from approval import ApprovalError, ARM_DELAY, inside
from hardware import Renderer, FONT_PATH

EXIT = (204, 0, 320, 52)
LEFT = (0, 112, 156, 172)
RIGHT = (164, 112, 320, 172)
BAR = (0, 112, 320, 172)
KNOB = (0, 109, 80, 172)
GREEN = '#60d69d'
RED = '#ff6467'
WHITE = '#f5f5f5'
MUTED = '#ababab'
DARK = '#060606'
PANEL = '#181818'
EDGE = '#363636'


class Gesture:
    """Only a continuous stroke starting on the handle may commit a slide."""
    def __init__(self, armed=0):
        self.armed = armed
        self.press = None
        self.x = 0
        self.mid = False

    def event(self, kind, x, y, at, now, buttons):
        if not self.armed <= at <= now + .05 or now - at > .85:
            self.press = None
            self.x = 0
            return
        if kind == 'down':
            self.origin = (x,y)
            self.x = 0
            self.mid = False
            self.press = next(((action, rect, at) for action, rect in buttons
                               if inside((x, y), rect)), None)
            return
        if not self.press:
            return
        action, rect, start = self.press
        slide = action == 'slide'
        if (kind not in ('move', 'up') or not 0 <= at-start <= 8 or
                (y < 94 if slide else (not inside((x, y), rect) or
                  abs(x-self.origin[0])>36 or abs(y-self.origin[1])>32))):
            self.press = None
            self.x = 0
            return
        if kind == 'move':
            if slide:
                self.mid |= 80 <= x <= 245
                self.x = min(248, max(0, x-36))
            return
        self.press = None
        done = self.mid and x >= 267 and self.x >= 226 and at-start >= .12
        self.x = 0
        if not slide or done:
            return action


def wrap(text, font, width):
    lines = []
    line = ''
    for char in text:
        if font.getlength(line+char) > width:
            lines.append(line)
            line = ''
        line += char
    return lines + [line]


class Screen(Renderer):
    def __init__(self):
        super().__init__()
        from PIL import ImageFont
        self.fonts = ImageFont
        self.font = self.face(17)

    @lru_cache(maxsize=24)
    def face(self, size, bold=False):
        path = FONT_PATH.replace('.ttf', '-Bold.ttf') if bold else FONT_PATH
        return self.fonts.truetype(path, size)

    def label(self, pos, text, size, color=WHITE, bold=False, width=298, center=False):
        font = self.face(size, bold)
        while size > 14 and font.getlength(text) > width:
            size -= 1
            font = self.face(size, bold)
        if font.getlength(text) > width:
            raise ApprovalError('text_overflow')
        self.draw.text(pos, text, fill=color, font=font, anchor='mm' if center else 'lm')

    def button(self, rect, title, fill=PANEL, color=WHITE):
        x,y,r,b = rect
        d = self.draw
        cy = (y+b)//2-1
        if rect == EXIT:
            d.rounded_rectangle((x+8,5,r-9,43),radius=10,fill=PANEL,outline=EDGE)
            if title=='Назад':
                d.line([(x+27,18),(x+21,24),(x+27,30)],fill=WHITE,width=2)
            else:
                d.line([(x+23,17),(x+17,17),(x+17,31),(x+23,31)],fill=WHITE,width=2)
                d.line([(x+21,24),(x+32,24)],fill=WHITE,width=2)
                d.line([(x+28,19),(x+33,24),(x+28,29)],fill=WHITE,width=2)
            self.label((x+68,24),title,17,WHITE,False,66,True)
            return
        danger=fill==RED
        primary=fill in (GREEN,WHITE)
        lo=x+(9 if x==0 else 0)
        hi=r-(10 if r==320 else 1)
        if y==55:
            lo,hi=x+4,r-5
        d.rounded_rectangle((lo,y+3,hi,b-9),radius=11,fill=WHITE if primary else PANEL,
                            outline=WHITE if primary else EDGE)
        cx=(lo+hi)//2
        if danger and rect==BAR:
            cx+=14
            px=cx-103
            d.arc((px-8,cy-8,px+8,cy+8),-61,241,fill=RED,width=2)
            d.line((px,cy-10,px,cy-1),fill=RED,width=2)
        self.label((cx,cy-1),title,17,DARK if primary else RED if danger and rect!=BAR else WHITE,
                   primary,hi-lo-10,True)

    def base(self, title, back=False, accent=None):
        self._title=title
        self.img = self.Image.new('RGB',(320,172),DARK)
        self.draw = self.ImageDraw.Draw(self.img)
        if accent:
            self.draw.ellipse((12,20,20,28),fill=accent)
        self.label((30 if accent else 12,24),title,17,WHITE,False,173 if accent else 188)
        self.draw.line((10,48,309,48),fill='#242424')
        self.button(EXIT,'Назад' if back else 'Выход')
        return self.img

    def notice(self, title, lines):
        self.img = self.Image.new('RGB',(320,172),DARK)
        self.draw = self.ImageDraw.Draw(self.img)
        self.label((160,38 if lines else 86),title,21 if lines else 24,WHITE,True,center=True)
        for n,line in enumerate(lines):
            self.label((160,78+n*26),line,18,WHITE,center=True)
        return self.img

    def slider(self,x,positive=False,subtitle=''):
        from touch_ui import slide_frame
        self.img.paste(slide_frame(self,self._title,subtitle,x,positive))

    def session_pages(self, s):
        user = ''.join(c if ' ' <= c <= '~' else '?' for c in s['user']) or '—'
        ip = str(s['ip'])
        rows = []
        for label, value in (('',user),('IP  ',ip)):
            if self.face(15,True).getlength(label+value)<=296:
                rows.append(label+value)
            else:
                rows.extend(wrap(label+value,self.face(17,True),296))
        return [rows[n:n+2] for n in range(0,len(rows),2)]

    def session(self, s, pages, page, confirm, progress, state):
        if not s:
            img = self.base('Сеансы',accent=MUTED)
            title,hint = {'pending':('Запрос в Guard','Откройте Guard на KVM'),
                          'offline':('Нет связи с Guard','Повторяю подключение…'),
                          'empty':('Нет подключений','Ожидаю вход через Guard') }[state]
            self.label((160,88),title,22,WHITE,True,center=True)
            self.label((160,125),hint,17,MUTED,center=True)
            return img
        role = 'Владелец' if s['role']=='owner' else 'Разовый' if s.get('visit') else 'Гость'
        m = s['minutes']
        age = f'{m} мин' if m < 60 else f'{m//60} ч {m%60:02}'
        multi=s.get('total',1)>1
        number=f"{s.get('position',0)+1}/{s.get('total',1)}"
        title = 'Отключить?' if confirm else role if multi else f'{role} · {age}'
        img = self.base(title,confirm,RED if confirm else GREEN)
        if multi and not confirm and s.get('snapshot'):
            self.button((132,0,202,48),'Все',RED)
        for n,line in enumerate(pages[page]):
            self.label((12,69+27*n),line,20 if n==0 else 17,WHITE if not n else MUTED,n==0,width=296)
        if confirm:
            self.slider(progress,False,s["user"]+" · "+s["ip"])
        elif len(pages)>1 or multi:
            self.button(LEFT,'Следующий' if multi and page+1==len(pages) else f'Далее  {page+1}/{len(pages)}')
            self.button(RIGHT,'Отключить',RED)
        else:
            self.button(BAR,'Отключить сеанс',RED)
        return img

    def guard(self, request, pages, page, mode, remaining, progress):
        purpose = {'owner_enroll':'Владелец','password_reset':'Сброс пароля',
                   'owner_recover':'Сброс 2FA','guest_recover':'2FA гостя'}[request.purpose]
        if mode=='identity':
            img = self.base(f'{purpose} · {remaining} с')
            label,lines = pages[page]
            self.label((10,60),f'{label}   {page+1} / {len(pages)}',14,MUTED)
            for i,line in enumerate(lines):
                self.label((10,80+21*i),line,17,width=300)
            self.button(LEFT,'Отклонить',RED)
            self.button(RIGHT,'Далее',GREEN,DARK)
        else:
            ok = mode=='approve'
            img = self.base('Подтвердить?' if ok else 'Отклонить?',True,GREEN if ok else RED)
            if request.purpose!='owner_enroll':
                self._title=('Разрешить' if ok else 'Отклонить')+' · '+purpose
                self.slider(progress,ok,request.email+' · '+str(remaining)+' с')
                return timed_outline(img,(3,32,316,59),remaining)
            self.label((160,63),f'{purpose} · Сверьте код · {remaining} с',15,MUTED,center=True)
            code = request.match_code
            self.label((160,91),code[:3]+' '+code[3:],29,WHITE,True,center=True)
            self.slider(progress,ok,purpose+'   '+code[:3]+' '+code[3:]+' · '+str(remaining)+' с')
            timed_outline(img,(4,32,315,59),remaining)
        return img


def timed_outline(image, rect, remaining):
    from PIL import ImageDraw
    from math import radians,cos,sin,hypot
    draw=ImageDraw.Draw(image)
    x,y,u,v=rect
    r=min(10,(v-y)//2)
    draw.rounded_rectangle(rect,r,outline='#34373e',width=2)
    points=[((x+u)/2,y)]
    for cx,cy,start in ((u-r,y+r,-90),(u-r,v-r,0),(x+r,v-r,90),(x+r,y+r,180)):
        for degree in range(start,start+91,10):
            a=radians(degree)
            points.append((cx+r*cos(a),cy+r*sin(a)))
    points.append(points[0])
    segments=[(p,q,hypot(q[0]-p[0],q[1]-p[1])) for p,q in zip(points,points[1:])]
    length=sum(n for _,_,n in segments)*max(0,min(1,remaining/60))
    for (x,y),(u,v),n in segments:
        if length<=0:break
        fraction=min(1,length/max(n,.001))
        draw.line((x,y,x+(u-x)*fraction,y+(v-y)*fraction),fill='#e5efff' if remaining>10 else '#ffc58f',width=2)
        length-=n
    return image
