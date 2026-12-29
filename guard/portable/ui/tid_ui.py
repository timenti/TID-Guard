"""TID · shared components for the 320 x 172 local panel."""
import json
from functools import lru_cache
from pathlib import Path
from PIL import Image,ImageDraw

import lcd_style as style
from lcd_style import WHITE, MUTED, GROUP, RULE, RED, BACK, TOGGLE
from lcd_engine import pen as _tid_pen,canvas,scroll_thumb
from home25 import RECT,launcher

@lru_cache(maxsize=1)
def sprites():
    with Image.open(Path(__file__).parent/'art'/'tid24.png') as sheet:
        return {k:sheet.crop(tuple(box)) for k,box in json.loads(sheet.info['rects']).items()}

def put(im,name,x,y,alpha=1.):
    icon=sprites()[name]
    pos=(int(x-icon.width//2),int(y-icon.height//2))
    im.paste(icon,pos,icon if alpha==1. else icon.getchannel('A').point(lambda a:int(a*alpha)))

from lcd_engine import (label,rim,switch_rim,list_focus,dial_targets,dial_id,
                        action_button,control_focus,surface,toolbar,_focus_mask)

def draw_back(d,rect,focus=False):
    cx=(rect[0]+rect[2])//2
    cy=(rect[1]+rect[3])//2
    icon=sprites()['back']
    d.rectangle((cx-18,cy-18,cx+18,cy+18),fill=style.CANVAS)
    d.bitmap((cx-18,cy-18),icon.crop((4,2,41,39)).convert('L'),fill='white')
    if focus:d.bitmap((cx-18,cy-18),_focus_mask(37,37,18),fill=style.FOCUS)

def header(ui,title):
    im,d=surface()
    im.info['back_disc']=True
    put(im,'back',25,20)
    label(d,ui.face,160,20,title,205,style.HEADING,True,WHITE,'m',True)
    return im,d

@lru_cache(maxsize=24)
def _smooth_rect(width,height,radius):
    # Only supersample a corner, then reflect its exact alpha for the other three.
    r=min(radius,width//2,height//2)
    mask=Image.new('L',(width,height),255)
    if not r:return mask
    if width<=10:
        small=Image.new('L',(width*8,height*8))
        _tid_pen(small).rounded_rectangle((0,0,width*8-1,height*8-1),width*4,fill=255)
        return small.resize((width,height),Image.Resampling.LANCZOS)
    side=r*16
    source=Image.new('L',(side,side))
    _tid_pen(source).ellipse((0,0,side-1,side-1),fill=255)
    corner=source.resize((2*r,2*r),Image.Resampling.LANCZOS).crop((0,0,r,r))
    mask.paste(corner,(0,0))
    mask.paste(corner.transpose(Image.Transpose.FLIP_LEFT_RIGHT),(width-r,0))
    mask.paste(corner.transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,height-r))
    mask.paste(corner.transpose(Image.Transpose.ROTATE_180),(width-r,height-r))
    return mask
def group(d,y,end):
    d.bitmap((style.GROUP_LEFT,y),_smooth_rect(style.GROUP_RIGHT-style.GROUP_LEFT+1,end-y+1,style.GROUP_RADIUS),fill=GROUP)
def rule(d,y,x=50):
    d._image.info['rule_left']=x
    d.line((x,y,305,y),fill=RULE)
@lru_cache(maxsize=4)
def _switch(on,dim):
    icon=sprites()['on' if on else 'off']
    if dim:icon=icon.convert('RGB').point(lambda v:round(v*.56))
    w,h=icon.size
    mask=Image.new('L',(4*w,4*h))
    _tid_pen(mask).rounded_rectangle((0,0,4*w-1,4*h-1),2*h,fill=255)
    return icon,mask.resize(icon.size,Image.Resampling.LANCZOS)
def toggle(im,x,y,on,dim=False):
    im.info['switches']=im.info.get('switches',())+((x,y,bool(on),bool(dim)),)
    icon,mask=_switch(bool(on),bool(dim))
    im.paste(icon,(x-icon.width//2,y-icon.height//2),mask)
@lru_cache(maxsize=2)
def small_toggle(on):
    im=Image.new('RGB',(144,88),style.CELL)
    d=_tid_pen(im)
    d.rounded_rectangle((4,4,139,83),40,fill=style.ON if on else style.OFF)
    x=99 if on else 44
    d.ellipse((x-29,14,x+29,72),fill=style.WHITE)
    return im.resize((36,22),Image.Resampling.LANCZOS)

def bar(d,pos,n,slots=style.PER_PAGE):
    if n<=slots:return
    h=max(10,106*slots//n)
    y=52+(106-h)*pos//(n-slots)
    scroll_thumb(d._image,311,y,h,'#737379')
@lru_cache(maxsize=1)
def vpn_badge():
    # Keep the same box and grayscale as the neighbouring settings icons.
    tile=Image.new('RGBA',(240,240))
    p=_tid_pen(tile)
    p.rounded_rectangle((14,14,225,225),55,fill='#232325',outline='#39393e',width=7)
    p.ellipse((48,48,192,192),outline='#ebebed',width=10)
    p.ellipse((89,48,151,192),outline='#ebebed',width=9)
    p.line((53,120,187,120),fill='#ebebed',width=9)
    p.rounded_rectangle((118,110,211,213),24,fill='#232325')
    p.rounded_rectangle((144,120,186,170),21,outline='#f4f4f6',width=11)
    p.rounded_rectangle((130,151,200,202),11,fill='#f4f4f6')
    return tile.resize((30,30),Image.Resampling.LANCZOS)
def status_dot(d,face,x,y,text,size,tone):
    _,top,_,bottom=face(size,False).getbbox(text,anchor='lm')
    center=y-1+round((top+bottom)/2)
    d.bitmap((x,center-4),_smooth_rect(8,8,4),fill=tone)
def arrow(d,x,y):
    d.line([(x-3,y-5),(x+2,y),(x-3,y+5)],fill='#8b8b91',width=2,joint='curve')
@lru_cache(maxsize=2)
def pref_badge(kind):
    icon=Image.new('RGBA',(180,180))
    d=ImageDraw.Draw(icon)
    d.rounded_rectangle((12,12,167,167),44,fill='#252527',outline='#39393e',width=6)
    if kind=='clock':
        d.ellipse((34,34,145,145),outline=WHITE,width=10)
        d.line([(89,54),(89,90),(114,105)],fill=WHITE,width=10,joint='curve')
    else:
        d.ellipse((80,34,99,53),fill=WHITE)
        d.rounded_rectangle((52,44,127,116),37,fill=WHITE)
        d.polygon([(52,76),(127,76),(130,100),(141,113),(141,119),
                   (38,119),(38,113),(49,100)],fill=WHITE)
        d.pieslice((74,109,105,141),0,180,fill=WHITE)
    return icon.resize((30,30),Image.Resampling.LANCZOS)

def badge(im,d,kind,x,y,tone=WHITE):
    if kind in ('clock','notifications'):
        tile=pref_badge(kind)
        im.paste(tile,(x-15,y-15),tile)
        return
    if kind=='vpn':
        tile=vpn_badge()
        im.paste(tile,(x-15,y-15),tile)
        return
    k={'session':'sessions','settings':'shield'}.get(kind,kind)
    if 'b'+k in sprites():put(im,'b'+k,x,y)
    else:
        from touch_ui import glyph
        d.rounded_rectangle((x-15,y-15,x+15,y+15),8,fill='#2d2d30',outline='#39393e')
        glyph(d,kind,x,y,tone)
class ListPage:
    """One layout for a titled list, its controls, indicators and selection."""
    __slots__=('im','d','ui','buttons','pos','count','limit','tracks','split','tool','next_row')

    def __init__(self,ui,title,count,pos=0,*,compact=True,split=None,tool=None,power=None):
        if tool and power is not None:
            raise ValueError('only one title action fits')
        self.next_row=0
        self.im,self.d=header(ui,title)
        self.ui,self.tool=ui,tool
        self.limit=style.PER_PAGE if compact else style.DETAIL_COUNT
        self.pos=max(0,min(pos,count-self.limit))
        self.count=count
        self.split=split
        self.buttons=[('back',BACK)]
        if power is not None:
            toggle(self.im,288,20,power)
            self.buttons.append(('power',TOGGLE))
        if tool:
            from touch_ui import glyph,TOOLS
            self.buttons.append((tool[0],TOOLS))
            toolbar(self.d)
            glyph(self.d,tool[1],296,20,RED if tool[1]=='exit' else WHITE)
        self.tracks=style.tracks(min(count,self.limit),compact,split)
        if self.tracks:
            group(self.d,self.tracks[0][0],self.tracks[(split or len(self.tracks))-1][1])
            if split:group(self.d,self.tracks[split][0],self.tracks[-1][1])

    def cell(self,i,key,*,indent=17,side=None):
        if i!=self.next_row or not 0<=i<len(self.tracks):
            raise ValueError('paint visible cells once, in order')
        self.next_row+=1
        top,end=self.tracks[i]
        if i and i!=self.split:rule(self.d,top,indent)
        if side is None:
            self.buttons.append((key,(3,top,315,end)))
        else:
            self.buttons.extend([(key,(3,top,242,end)),(side,(245,top,315,end))])
        return (top+end+1)//2

    def item(self,i,key,title,*,value='',switch=None,dim=False,side=None,redirect=False,
             status=None,danger=False,value_tone=MUTED):
        """Standard single-line rows. Components never perform a command."""
        if (sum((status is not None,switch is not None,danger,redirect))>1
                or (side is not None and switch is None)
                or (value and (status is not None or switch is not None or danger))):
            raise ValueError('conflicting row accessories')
        if status is not None and status not in LINK:
            raise ValueError('unknown channel state')
        y=self.cell(i,key,side=side)
        d,face=self.d,self.ui.face
        if danger:
            label(d,face,160,y,title,280,style.BODY,False,RED,'m')
            return
        if side is not None:
            label(d,face,style.LEFT,y,title,197,18,False,WHITE,'l',True)
            arrow(d,230,y)
        else:
            width=222 if switch is not None else 126 if redirect else 148
            if switch is None:
                # Reserve the space which the actual right-hand text can occupy.
                amount=LINK[status][0] if status else value
                right=275 if redirect else style.VALUE_RIGHT
                block=min(145 if redirect else 151,round(face(style.VALUE).getlength(str(amount))))
                if status in ('ok','no'):block+=15
                width=min(width,right-block-style.LEFT-10)
            label(d,face,style.LEFT,y,title,width,style.BODY)
        if switch is not None:
            toggle(self.im,style.SWITCH_X,y,switch,dim)
        elif status is not None:
            text,tone=LINK[status]
            ready=status in ('ok','no')
            if ready:
                left=face(style.VALUE,False).getbbox(text,anchor='rm')[0]
                status_dot(d,face,style.VALUE_RIGHT+left-15,y,text,style.VALUE,tone)
            label(d,face,style.VALUE_RIGHT,y,text,146,style.VALUE,False,WHITE if ready else MUTED,'r')
        elif redirect:
            label(d,face,275,y,value,145,style.VALUE,False,value_tone,'r',True)
            arrow(d,296,y)
        else:
            label(d,face,style.VALUE_RIGHT,y,value,151,style.VALUE,False,value_tone,'r')

    def finish(self,focus=None):
        self.im.info['row_bounds']=self.tracks
        if self.next_row!=len(self.tracks):
            raise ValueError('missing visible LCD row')
        bar(self.d,self.pos,self.count,self.limit)
        list_focus(self.im,self.buttons,focus,bool(self.tool))
        return self.im,self.buttons


LINK={'ok':('На связи',style.CONNECTED),'no':('Нет связи',RED),
      'wait':('Проверка…',MUTED),'unknown':('Нет данных',style.PENDING)}

def rows(ui,title,data,pos=0,tool=None,empty='Список пуст',focus=None,compact=False):
    page=ListPage(ui,title,len(data),pos,compact=compact,tool=tool)
    im,d=page.im,page.d
    if not data:label(d,ui.face,160,104,empty,294,17,False,MUTED,'m')
    for i,row in enumerate(data[page.pos:page.pos+page.limit]):
        key,title,kind,*rest=row
        detail=rest[0] if rest else ''
        y=page.cell(i,key,indent=50)
        tone=RED if kind in ('ban','trash','exit') else WHITE
        badge(im,d,kind,27,y,tone)
        if compact:
            width=224
            if type(detail) is bool:toggle(im,278,y,detail);width=195
            else:
                arrow(d,296,y)
                if detail:
                    available=max(78,min(147,217-round(ui.face(15).getlength(str(title)))))
                    label(d,ui.face,279,y,detail,available,15,False,MUTED,'r',True)
                    width=217-min(available,round(ui.face(15).getlength(str(detail))))
            label(d,ui.face,51,y,title,width,17,False,tone)
        else:
            if kind=='ban' and not detail and ':' in title and ui.face(14,True).getlength(title)>228:
                cut=min((j+1 for j,c in enumerate(title) if c==':'),key=lambda j:abs(j*2-len(title)))
                title,detail=title[:cut],title[cut:]
                size=17
                while size>13 and max(ui.face(size,True).getlength(s) for s in (title,detail))>228:size-=1
                for dy,part in ((-10,title),(12,detail)):
                    label(d,ui.face,53,y+dy,part,228,size,True,tone,tail=True)
                arrow(d,296,y)
                continue
            label(d,ui.face,53,y-10 if detail else y,title,228,17,True,tone,tail=True)
            if detail:label(d,ui.face,53,y+12,detail,228,14,False,MUTED)
            arrow(d,296,y)
    return page.finish(focus)

def confirmation(ui,title,subtitle,x,positive,remaining,action):
    im,d=surface()
    target='' if subtitle in ('Включая сеанс владельца',title,None) else subtitle
    title=title.rstrip('?')
    if action and action not in ('Подтвердить',title):
        if title=='Подключение' and action=='Разрешить':title='Подключить'
        elif title=='Подключение' and action=='Отказать':title='Отклонить'
        else:
            known={'Сброс пароля':'сброс пароля','Сброс 2FA':'сброс 2FA','2FA гостя':'сброс 2FA гостя',
                   'Владелец':'регистрацию владельца','Регистрация':'регистрацию','Вход гостя':'вход гостя',
                   'Разовый доступ':'разовый доступ','Изменение прав':'изменение прав',
                   'Автоподключение':'автоподключение','Диск по USB':'диск по USB','TID Host':'подключение TID Host'}
            if title in known and action in ('Разрешить','Отказать'):
                title=('Разрешить' if action=='Разрешить' else 'Отклонить')+' '+known[title]
            elif action=='Отключить' and title=='Завершить сеанс':title='Завершить сеанс'
            elif action=='Запомнить ПК' and title=='Автоподключение':title='Запомнить ПК'
            elif action=='Применить' and title=='Изменение прав':title='Применить изменения прав'
            elif action=='Применить' and title=='Диски устройств':title='Применить доступ к дискам'
            else:title=action+' · '+title
    question=title+(' '+target if target else '')+'?'
    if target and ui.face(18,True).getlength(question)>298:
        label(d,ui.face,160,18,title,302,18,True,WHITE,'m')
        label(d,ui.face,160,43,target+'?',301,16,False,WHITE,'m',True)
    else:label(d,ui.face,160,32,question,298,19,True,WHITE,'m',True)
    put(im,'track',160,107)
    if remaining is not None:
        from panel import timed_outline
        timed_outline(im,(12,65,307,148),remaining,41,2)
    travel=min(212,max(0,int(x)))
    if travel:d.rounded_rectangle((18,71,90+travel,143),36,fill='#343437')
    if travel<99:put(im,'hint',198,107,max(0.,1-travel/99))
    put(im,'ok' if positive else 'deny',54+travel,107)
    return im

