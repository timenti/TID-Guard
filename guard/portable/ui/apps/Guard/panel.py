"""Touch controls shared by the two local NanoKVM applications."""
import time
from functools import lru_cache

from approval import ApprovalError, ARM_DELAY, inside
from hardware import Renderer, FONT_PATH

from touch_ui import BACK as EXIT, SECONDARY as LEFT, PRIMARY as RIGHT, FULL as BAR, header, button, deadline_line, request_frame
KNOB = (0, 109, 80, 172)
GREEN = '#60d69d'
RED = '#ff6467'
WHITE = '#f5f5f5'
MUTED = '#ababab'
DARK = '#060606'
PANEL = '#181818'
EDGE = '#363636'


def _tid_pen(image):
    from lcd_engine import pen
    return pen(image)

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


# Guard, Guests and Sessions may run outside the launcher.
import sys
from pathlib import Path
_PANEL=str(Path(__file__).resolve().parents[2])
if _PANEL not in sys.path:sys.path.insert(1,_PANEL)
class Screen(Renderer):
    def __init__(self):
        super().__init__()
        from PIL import ImageFont
        self.fonts = ImageFont
        self.font = self.face(17)

    from lcd_engine import face as _face
    face=staticmethod(_face)

    def label(self, pos, text, size, color=WHITE, bold=False, width=298, center=False):
        font = self.face(size, bold)
        while size > 14 and font.getlength(text) > width:
            size -= 1
            font = self.face(size, bold)
        if font.getlength(text) > width:
            raise ApprovalError('text_overflow')
        self.draw.text(pos, text, fill=color, font=font, anchor='mm' if center else 'lm')

    def button(self, rect, title, fill=PANEL, color=WHITE):
        if rect[1]==55:
            x,y,r,b=rect
            rect=(x+4,y,r-5,b-3)
        button(self,self.draw,rect,title,primary=fill in (GREEN,WHITE),danger=fill==RED)

    def base(self,title,back=False,accent=None,*,subtitle=None):
        self._title=title
        self.img,self.draw=header(self,title,subtitle=subtitle)
        return self.img

    def feedback(self,display,title,lines=(),seconds=1.):
        from activity import show
        show(display,self,title,lines,seconds)

    def notice(self, title, lines):
        from activity import notice
        return notice(self.face,title,lines)

    def slider(self,x,positive=False,subtitle='',remaining=None):
        from touch_ui import slide_frame
        self.img.paste(slide_frame(self,self._title,subtitle,x,positive,remaining))

    def session_pages(self, s):
        user = ''.join(c if c.isprintable() else '?' for c in s['user']) or '—'
        ip = str(s['ip'])
        rows = []
        for label, value in (('',user),('IP  ',ip)):
            if self.face(17,True).getlength(label+value)<=296:
                rows.append(label+value)
            elif label and ':' in value:
                # Do not split an IPv6 hextet. Keep the original value intact.
                cuts=[i+1 for i,c in enumerate(value) if c==':' and i+1<len(value)]
                if cuts:
                    cut=min(cuts,key=lambda i:abs(i*2+len(label)-len(value)))
                    for segment in (label+value[:cut],value[cut:]):
                        rows.extend(wrap(segment,self.face(17,True),296))
                else:rows.extend(wrap(label+value,self.face(17,True),296))
            else:
                rows.extend(wrap(label+value,self.face(17,True),296))
        return [rows[n:n+2] for n in range(0,len(rows),2)]

    def session(self, s, pages, page, confirm, progress, state):
        if not s:
            img = self.base('Сеансы',accent=MUTED)
            title,hint = {'pending':('Запрос на проверке','Дождитесь завершения'),
                          'offline':('Нет связи с Guard','Повторяю подключение…'),
                          'empty':('Нет активных сеансов','Ожидаю вход через Guard') }[state]
            self.label((160,88),title,22,WHITE,True,center=True)
            self.label((160,125),hint,17,MUTED,center=True)
            return img
        role = 'Владелец' if s['role']=='owner' else 'Разовый' if s.get('visit') else 'Гость'
        m = s['minutes']
        age = f'{m} мин' if m < 60 else f'{m//60} ч {m%60:02} мин'
        multi=s.get('total',1)>1
        number=f"{s.get('position',0)+1}/{s.get('total',1)}"
        title = 'Отключить?' if confirm else role if multi else f'{role} · {age}'
        img = self.base(title,confirm,RED if confirm else GREEN)
        if multi and not confirm and s.get('snapshot'):
            self.button((266,3,315,41),'Все',RED)
        address=False
        for i,part in enumerate(pages[:page+1]):
            for n,line in enumerate(part):
                address=address or line.startswith('IP  ')
                if i==page:
                    size=17 if address or len(pages)>1 else 20
                    self.label((12,69+27*n),line,size,MUTED if address else WHITE,not address,width=296)
        if confirm:
            self.slider(progress,False,s["user"]+" · "+s["ip"])
        elif len(pages)>1 or multi:
            self.button(LEFT,'Следующий' if multi and page+1==len(pages) else f'Далее  {page+1}/{len(pages)}')
            self.button(RIGHT,'Отключить',RED)
        else:
            self.button(BAR,'Отключить сеанс',RED)
        return img

    def identity_pages(self,request):
        pages=super().identity_pages(request)
        if request.purpose=='owner_enroll':pages.insert(0,('Сверьте код',[]))
        return pages

    def guard(self, request, pages, page, mode, remaining, progress):
        purpose = {'owner_enroll':'Владелец','password_reset':'Сброс пароля',
                   'owner_recover':'Сброс 2FA','guest_recover':'2FA гостя'}[request.purpose]
        if mode=='identity':
            label,lines=pages[page]
            if not lines:
                return request_frame(self,purpose,label,request.match_code,remaining,'Далее')
            if len(pages)>1:label+=f'  ·  {page+1}/{len(pages)}'
            img=self.base(purpose,subtitle=label)
            for i,line in enumerate(lines):
                self.label((10,80-11*(len(lines)-1)+22*i),line,17,width=300)
            deadline_line(self.draw,remaining)
            self.button(LEFT,'Отказать',RED)
            self.button(RIGHT,'Далее',WHITE)
            return img
        from touch_ui import slide_frame
        ok=mode=='approve'
        return slide_frame(self,purpose,request.email,progress,ok,remaining,'Разрешить' if ok else 'Отказать')


def timed_outline(image, rect, remaining, radius=10, width=2):
    from PIL import ImageDraw
    from math import radians,cos,sin,hypot
    draw=_tid_pen(image)
    x,y,u,v=rect
    r=min(radius,(v-y)//2,(u-x)//2)
    draw.rounded_rectangle(rect,r,outline='#343439',width=width)
    # The outline is drawn inward. Centre the animated stroke on the same path.
    inset=(width-1)/2
    x,y,u,v=x+inset,y+inset,u-inset,v-inset
    r=max(0,r-inset)
    points=[((x+u)/2,y)]
    for cx,cy,start in ((u-r,y+r,-90),(u-r,v-r,0),(x+r,v-r,90),(x+r,y+r,180)):
        for degree in range(start,start+91,5):
            a=radians(degree)
            points.append((cx+r*cos(a),cy+r*sin(a)))
    points.append(points[0])
    segments=[(p,q,hypot(q[0]-p[0],q[1]-p[1])) for p,q in zip(points,points[1:])]
    length=sum(n for _,_,n in segments)*max(0,min(1,remaining/60))
    line=[points[0]]
    for (x,y),(u,v),n in segments:
        if length<=0:break
        fraction=min(1,length/max(n,.001))
        line.append((x+(u-x)*fraction,y+(v-y)*fraction))
        length-=n
    if len(line)>1:draw.line(line,fill='#ececef' if remaining>10 else '#ffc58f',width=width,joint='curve')
    return image
