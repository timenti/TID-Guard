"""R24 shared drawing for the 320 x 172 local panel."""
import json
from functools import lru_cache
from pathlib import Path
from PIL import Image,ImageDraw

WHITE='#f6f6f7'
MUTED='#b4b4ba'
GROUP='#19191b'
RULE='#343436'
RED='#ff847c'
BACK=(0,0,50,39)
TOGGLE=(254,0,319,39)
# Settings first in hit testing, last in wheel order.
GEAR=(130,58,189,113)
RECT=((2,2,157,83),(162,2,317,83),(2,88,157,169),(162,88,317,169),GEAR)
@lru_cache(maxsize=1)
def sprites():
    with Image.open(Path(__file__).parent/'art'/'tid24.png') as sheet:
        return {k:sheet.crop(tuple(box)) for k,box in json.loads(sheet.info['rects']).items()}

def put(im,name,x,y,alpha=1.):
    icon=sprites()[name]
    pos=(int(x-icon.width//2),int(y-icon.height//2))
    im.paste(icon,pos,icon if alpha==1. else icon.getchannel('A').point(lambda a:int(a*alpha)))

def label(d,face,x,y,value,width,size=17,bold=False,tone=WHITE,align='l',tail=False):
    s=''.join(c for c in str(value) if c.isprintable())[:180]
    while size>13 and face(size,bold).getlength(s)>width:size-=1
    f=face(size,bold)
    if f.getlength(s)>width:
        end=s[-4:] if tail else ''
        s=s[:-len(end)] if end else s
        while s and f.getlength(s+'…'+end)>width:s=s[:-1]
        s=s+'…'+end
    d.text((x,y-1),s,anchor=align+'m',font=f,fill=tone)

@lru_cache(maxsize=1)
def _launcher_base(face,counts,network):
    im=sprites()['main'].convert('RGB')
    d=ImageDraw.Draw(im)
    for i,(name,count) in enumerate(zip(('Сеансы','Устройства','Аккаунты'),counts)):
        label(d,face,255 if i==1 else 65,148 if i==2 else 62,name,114,17,True,WHITE,'m')
        label(d,face,186 if i==1 else 134,145 if i==2 else 28,
              '—' if count is None else count if count<=99 else '99+',40,25,True,WHITE,'m')
    name,level=network
    put(im,'home'+str(max(0,level)),225,114)
    if level<0:
        for w,c in [(5,'black'),(2,WHITE)]:d.line((214,103,236,125),fill=c,width=w)
    label(d,face,273,114,'Wi-Fi',67,17,True,WHITE,'m')
    label(d,face,240,149,name,138,16,False,WHITE,'m',True)
    return im

def launcher(face,focus,counts,network):
    im=_launcher_base(face,tuple(counts),tuple(network)).copy()
    if focus in range(5):
        x,y=RECT[focus][:2]
        edge=sprites()['focus'+str(focus)]
        im.paste(edge,(x,y),edge)
    return im

# Visual bounds are smaller than the forgiving hit boxes on the touch screen.
# Shared by the list header, Wi-Fi, device dialogs and the encoder controller.
@lru_cache(maxsize=24)
def _focus_mask(w,h,radius):
    scale=4
    mask=Image.new('L',(w*scale,h*scale))
    d=ImageDraw.Draw(mask)
    d.rounded_rectangle((1,1,w*scale-2,h*scale-2),radius*scale,
                        outline=255,width=2*scale)
    return mask.resize((w,h),Image.Resampling.LANCZOS)
def rim(im,box,radius,tone=WHITE):
    x,y,r,b=box
    if not (0<=x<r<im.width and 0<=y<b<im.height):return
    mask=_focus_mask(r-x+1,b-y+1,radius)
    im.paste(tone,(x,y,r+1,b+1),mask)
def list_focus(im,buttons,index,tool=False):
    if index is None or not 0<=index<len(buttons):return
    key,rect=buttons[index]
    if key=='back':rim(im,(4,2,40,38),18)
    elif key=='power' and rect==TOGGLE:rim(im,(263,8,312,31),12)
    elif tool and index==1:rim(im,(278,2,314,38),18)
    elif isinstance(key,tuple) and key[0]=='info':
        y=(rect[1]+rect[3]+1)//2
        rim(im,(283,y-11,304,y+10),11)
    else:
        x,y,r,b=rect
        rim(im,(max(4,x+1),y+1,min(315,r-1),b-1),12,'#85858a' if key=='join' else WHITE)
def header(ui,title):
    im=Image.new('RGB',(320,172));d=ImageDraw.Draw(im)
    put(im,'back',25,20)
    label(d,ui.face,160,20,title,205,19,True,WHITE,'m',True)
    return im,d

def group(d,y,end):
    d.rounded_rectangle((2,y,317,end),13,fill=GROUP)
def rule(d,y,x=50):
    d.line((x,y,316,y),fill=RULE)
def toggle(im,x,y,on):
    put(im,'on' if on else 'off',x,y)
def bar(d,pos,n,slots=3):
    if n<=slots:return
    h=max(8,114*slots//n)
    y=48+(114-h)*pos//(n-slots)
    d.rounded_rectangle((312,y,314,y+h),1,fill='#737379')
def arrow(d,x,y):
    d.line([(x-3,y-5),(x+2,y),(x-3,y+5)],fill='#8b8b91',width=2,joint='curve')
def badge(im,d,kind,x,y,tone=WHITE):
    k={'session':'sessions','settings':'motion','clock':'log'}.get(kind,kind)
    if 'b'+k in sprites():put(im,'b'+k,x,y)
    else:
        from touch_ui import glyph
        d.rounded_rectangle((x-15,y-15,x+15,y+15),8,fill='#2d2d30',outline='#39393e')
        glyph(d,kind,x,y,tone)
def rows(ui,title,data,pos=0,tool=None,empty='Список пуст',focus=None,compact=False):
    from touch_ui import TOOLS,glyph
    im,d=header(ui,title)
    buttons=[('back',BACK)]
    if tool:
        buttons.append((tool[0],TOOLS))
        d.ellipse((278,2,314,38),fill=GROUP)
        glyph(d,tool[1],296,20,RED if tool[1]=='exit' else WHITE)
    if not data:label(d,ui.face,160,104,empty,294,17,False,MUTED,'m')
    slots=3 if compact else 2
    h=43 if compact else 64
    if data:group(d,41,40+h*min(slots,len(data)))
    for i,row in enumerate(data[pos:pos+slots]):
        key,title,kind,*rest=row
        detail=rest[0] if rest else ''
        start=41+h*i;y=start+h//2
        if i:rule(d,start)
        buttons.append((key,(3,start,315,start+h-1)))
        tone=RED if kind in ('ban','trash','exit') else WHITE
        badge(im,d,kind,27,y,tone)
        if compact:
            width=224
            if type(detail) is bool:toggle(im,278,y,detail);width=195
            else:
                arrow(d,296,y)
                if detail:
                    label(d,ui.face,279,y,detail,86,15,False,MUTED,'r')
                    width-=int(ui.face(15,False).getlength(str(detail)))+8
            label(d,ui.face,51,y,title,width,17,False,tone)
        else:
            label(d,ui.face,53,y-10 if detail else y,title,228,17,True,tone,tail=True)
            if detail:label(d,ui.face,53,y+12,detail,228,14,False,MUTED)
            arrow(d,296,y)
    bar(d,pos,len(data),slots)
    list_focus(im,buttons,focus,bool(tool))
    return im,buttons

def confirmation(ui,title,subtitle,x,positive,remaining,action):
    im=Image.new('RGB',(320,172));d=ImageDraw.Draw(im)
    target='' if subtitle in ('Включая сеанс владельца',title,None) else subtitle
    title=title.rstrip('?')
    if action and action not in ('Подтвердить',title):
        if title=='Подключение' and action=='Разрешить':title='Подключить'
        elif title=='Подключение' and action=='Отказать':title='Отклонить'
        else:title=action+' · '+title
    question=title+(' '+target if target else '')+'?'
    if target and ui.face(15,True).getlength(question)>298:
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

