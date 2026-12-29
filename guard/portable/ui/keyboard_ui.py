"""Touch keyboard for all local text entry. No RPC, logging or persistent state."""
import time
import lcd_style as style
from PIL import Image, ImageDraw

ROWS = {
    'en': ('qwertyuiop', 'asdfghjkl', 'zxcvbnm'),
    'ru': ('йцукенгшщзхъ', 'фывапролджэ', 'ячсмитьбюё'),
    'sym': ('0123456789', '@#$_&-+()/', '!?:;.,=*"\''),
    'ext': (r'[]{}\|^~<>', '%'+chr(96)+'#@_=+-', '!:,.;?*/'),
    'num': ('123','456','789')
}
from lcd_engine import pen as _tid_pen,canvas,action_surface

class Editor:
    def __init__(self, prompt, masked=False, initial='', limit=128):
        self.prompt, self.masked, self.limit = prompt, masked, limit
        self.value, self.pos = initial, len(initial)
        self.lang = 'en'
        self.mode = 'num' if masked else 'en'
        self.shift = 0
        self.shift_at = -10

    def change(self, key, now):
        if key == 'erase':
            if self.pos:
                self.value = self.value[:self.pos-1] + self.value[self.pos:]
                self.pos -= 1
        elif key in ('left','right'):
            self.pos = max(0,min(len(self.value),self.pos + (1 if key=='right' else -1)))
        elif key == 'layout':
            self.mode = self.lang if self.mode not in ('en','ru') else 'sym'
        elif key == 'more':
            self.mode = 'ext' if self.mode=='sym' else 'sym'
        elif key == 'num':
            self.mode = 'num'
        elif key == 'lang':
            self.mode = self.lang = 'ru' if self.lang=='en' else 'en'
        elif key == 'upper':
            self.shift = (2 if now-self.shift_at < .42 else 0) if self.shift==1 else (0 if self.shift else 1)
            self.shift_at = now
        elif len(key)==1 and len(self.value)<self.limit:
            self.value = self.value[:self.pos]+key+self.value[self.pos:]
            self.pos += 1
            if self.shift==1 and key.isalpha():self.shift=0

    def frame(self,face,held=None):
        im=canvas()
        d=_tid_pen(im)
        keys=[]
        def key(tag,label,x,y,w,h,tool=False,primary=False):
            keys.append((tag,(x,y,x+w-1,y+h-1)))
            active=primary or (tag=='upper' and self.shift)
            pressed=held==tag and (not self.masked or len(tag)>1)
            bg=style.KEY_PRIMARY if active else style.KEY_PRESSED if pressed else style.CONTROL if tool else style.KEY
            if active and pressed:bg=style.KEY_PRIMARY_PRESSED
            fg='black' if active else 'white'
            action_surface(d,(x+1,y+1,x+w-2,y+h-2),radius=min(10,w//4),fill=bg)
            a,b=x+w//2,y+h//2
            def line(*points):
                d.line([(a+i,b+j) for i,j in points],fg,2,joint='curve')
            if tag=='back':
                line((-5,-5),(5,5));line((5,-5),(-5,5))
            elif tag in ('left','right'):
                s=1 if tag=='right' else -1
                line((-3*s,-6),(3*s,0),(-3*s,6))
            elif tag=='erase':
                line((-11,0),(-5,-7),(10,-7),(10,7),(-5,7),(-11,0))
                line((-1,-3),(5,3));line((5,-3),(-1,3))
            elif tag=='upper':
                line((-4,5),(-4,-1),(-9,-1),(0,-9),(9,-1),(4,-1),(4,5),(-4,5))
                if self.shift==2:line((-5,9),(5,9))
            elif tag=='_':
                line((-6,6),(6,6))
            elif tag==chr(96):
                line((-2,-7),(2,-3))
            elif tag==' ':
                line((-16,-2),(-16,3),(16,3),(16,-2))
            else:
                d.text((a,b-1),label,font=face(14 if tool else 20 if self.mode=='num' else 17,tool),
                       anchor='mm',fill=fg)
        key('back','',1,1,39,35,True)
        key('erase','',274,1,45,35,True)
        key('left','',41,1,28,35,True)
        key('right','',245,1,28,35,True)
        # Keep the caret on screen even in a 128-character value.
        f=face(16 if self.value else 14,False)
        s='•'*len(self.value) if self.masked else self.value
        l,r=s[:self.pos],s[self.pos:]
        while l and f.getlength(l)>150:l=l[1:]
        while r and f.getlength(l+r)>164:r=r[:-1]
        hint=self.prompt
        if not s and f.getlength(hint)>164:
            while hint and f.getlength(hint+'…')>164:hint=hint[:-1]
            hint+='…'
        d.text((74,17),l+r if s else hint,font=f,anchor='lm',fill='white' if s else '#bbbcc3')
        if s:
            x=round(75+f.getlength(l))
            d.line((x,9,x,26),'#e1e3e9',2)
        for i,row in enumerate(ROWS[self.mode]):
            if self.shift:row=row.upper()
            pad=2 if not i or self.mode=='num' else (16 if i==1 else 47) if self.mode=='en' else 3+i*8 if self.mode=='ru' else 2
            ends=[pad+round((320-2*pad)*j/len(row)) for j in range(len(row)+1)]
            for j,c in enumerate(row):key(c,c,ends[j],37+i*33,ends[j+1]-ends[j],33)
        if self.mode=='num':
            tools=[('layout','ABC',105),('0','0',106)]
        elif self.mode in ('sym','ext'):
            tools=[('layout','ABC',56),('more','#+=' if self.mode=='sym' else '123',53),
                   ('num','PIN',47),(' ','',66)]
        else:
            tools=[('upper','',42),('layout','123',48),('lang','RU' if self.lang=='en' else 'EN',45),
                   (' ','',53),('@','@',34)]
        x=2
        for tag,label,w in tools:
            key(tag,label,x,136,w,35,tag!='0')
            x+=w
        key('save','Готово',x,136,318-x,35,True,True)
        return im,keys

def edit(display,touch,nav,ui,prompt,masked=False,initial='',limit=128,*,cancel=TimeoutError,layout=None):
    from lcd_engine import Reveal
    from preferences import load
    enabled=load()['transition']
    editor=Editor(prompt,masked,initial,limit)
    if layout in ("en","num"):editor.mode=layout
    touch.rearm()
    now=time.monotonic()
    nav.reset(object(),now,delay=.12)
    start=now+.10
    reveal=Reveal(now,.095,enabled)
    last=now
    held=repeat=None
    dirty=True
    try:
        while time.monotonic()-last<60:
            if dirty or reveal.due(time.monotonic()):
                im,keys=editor.frame(ui.face,held)
                nav.index=min(nav.index,len(keys)-1)
                display.show(reveal.paint(nav.decorate(im,keys,ui) if nav.visible else im,time.monotonic()))
                dirty=False
            batch,dial=nav.read(touch,reveal.delay(time.monotonic(),.055 if repeat else .25))
            now=time.monotonic()
            if batch or dial:last=now
            for kind,x,y,stamp in batch:
                if not start<=stamp<=now+.05 or now-stamp>.85 or kind not in ('down','move','up'):
                    held=repeat=None
                    dirty=True
                    continue
                tag=next((k for k,(a,b,c,e) in keys if a<=x<=c and b<=y<=e),None)
                nav.visible=False
                if kind=='down':
                    held=tag
                    repeat=stamp+.48 if held in ('erase','left','right') else None
                    repeated=False
                elif held and tag!=held:
                    held=repeat=None
                elif kind=='up' and held:
                    held=repeat=None
                    if tag=='back':return None
                    if tag=='save':return editor.value if masked else editor.value.strip()
                    if not repeated:
                        previous=editor.mode,editor.shift
                        editor.change(tag,stamp)
                        if previous!=(editor.mode,editor.shift):im,keys=editor.frame(ui.face)
                dirty=True
            if repeat and now>=repeat:
                editor.change(held,now)
                repeat=now+.095
                dirty=repeated=True
            for turn in dial:
                held=repeat=None
                tag=nav.turn(turn,keys)
                if tag=='back':return None
                if tag=='save':return editor.value if masked else editor.value.strip()
                if tag:editor.change(tag,now)
                dirty=True
        raise cancel()
    finally:
        editor.value=''
        nav.image=None
        touch.rearm()

