"""Passive LCD events. No decision or control messages on this channel."""
import math
from pathlib import Path
import socket
import struct
import time
from PIL import Image,ImageDraw

LABELS={
    'in':'Вход', 'out':'Выход', 'mouse':'Мышь', 'keys':'Клавиатура',
    'shot':'Снимок экрана', 'power':'Питание ПК', 'on':'Питание есть',
    'off':'Нет питания', 'usb':'USB подключён', 'lost':'USB отключён',
    'up':'Загрузка', 'down':'Скачивание', 'done':'Завершено', 'stop':'Прервано',
    'blocked':'Связь закрыта','restored':'Связь открыта','fault':'Ошибка защиты',
}
MCP={'keys','mouse','shot','power','up','down'}
SENSORS=(('/sys/class/gpio/gpio75/value','on','off','0'),
         ('/sys/class/net/usb0/carrier','usb','lost','1'))

class Activity:
    def __init__(self):
        self.socket=None
        self.queue={}
        self.last={}
        self.signals={}
        self.current=None
        self.until=0
        self.active_id=None

    def listen(self):
        try:
            import pwd
            self.uid=pwd.getpwnam('timenti-mcp').pw_uid
            sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
            sock.setblocking(False)
            sock.bind('\0tid.lcd.activity.v1')
            self.socket=sock
        except (ImportError,KeyError,AttributeError,OSError):
            return

    def poll(self,now):
        if self.socket:
            for _ in range(16):
                try:
                    raw,anc,flags,_=self.socket.recvmsg(48,socket.CMSG_SPACE(12))
                except OSError:break
                if flags or len(anc)!=1:continue
                level,kind,creds=anc[0]
                if (level,kind)!=(socket.SOL_SOCKET,socket.SCM_CREDENTIALS) or len(creds)!=12:continue
                if struct.unpack('3i',creds)[1]!=self.uid:continue
                try:
                    code,when=raw.decode('ascii').split(':')
                    if code in MCP and 0<=now-float(when)<4:
                        self.add(code,'MCP',None,now)
                except (ValueError,UnicodeError):continue
        for path,yes,no,level in SENSORS:
            try:raw=Path(path).read_text().strip()
            except OSError:continue
            if raw not in ('0','1'):continue
            code=yes if raw==level else no
            if self.signals.setdefault(path,code)!=code:
                self.signals[path]=code
                self.add(code,'ПК с KVM',None,now)

    def add(self,code,who,target,now):
        if code not in LABELS:return
        key=(code,target)
        if now-self.last.get(key,-100)<(6 if code in ('mouse','keys') else .45):return
        self.last[key]=now
        if len(self.last)>64:self.last.pop(next(iter(self.last)))
        self.queue[key]=(now,code,who,target)
        if len(self.queue)>12:self.queue.pop(next(iter(self.queue)))

    def next(self,now):
        if self.current and now>=self.until:self.current=None
        while self.queue and not self.current:
            key=next(iter(self.queue))
            item=self.queue.pop(key)
            if 0<=now-item[0]<6:
                self.current=item
                self.until=now+2.6
        return self.current

def render(font,code,who,t,*,detail='',path='',progress=None,link=False,multiple=False):
    """320 x 172. One surface. Text stays still while the glyph animates."""
    image=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(image)
    def label(x,y,s,w,size,bold=False,ink='white',anchor='lm'):
        s=''.join(c for c in str(s)[:150] if c.isprintable()).strip()
        f=font(size,bold)
        if f.getlength(s)>w:
            while s and f.getlength(s+'…')>w:s=s[:-1]
            s+='…'
        d.text((x,y),s,font=f,anchor=anchor,fill=ink)
    red=code in ('blocked','fault','stop','lost','off')
    tone='#ff615d' if red else '#73edb7' if code in ('restored','done','on','in','usb') else '#8abaff'
    label(157,22,who,241,16,True,anchor='mm')
    if link:d.line([(292,17),(297,22),(292,27)],'#b9bcc2',2)
    d.line((16,44,303,44),'#25272c')
    ico=Image.new('RGB',(288,288))
    p=ImageDraw.Draw(ico)
    wave=math.sin(t*5)
    def points(*a):return tuple(round(4*n) for n in a)
    def stroke(*a):p.line(points(*a),tone,10,joint='curve')
    def box(a,b,c,e,r=4):p.rounded_rectangle(points(a,b,c,e),4*r,outline=tone,width=10)
    if code in ('blocked','restored','fault','usb','lost'):
        gap=6+3*wave if red else 1+wave
        box(7-gap,24,30-gap,48,6);box(42+gap,24,65+gap,48,6)
        for y in (32,40):stroke(30-gap,y,39-gap,y)
        if red:stroke(41,12,31,60)
        else:stroke(39-gap,36,42+gap,36)
    elif code=='mouse':
        box(18,9,54,63,16);stroke(36,18+wave*3,36,29+wave*3)
    elif code=='keys':
        box(4,16,68,56,6)
        for j in range(2):
            for i in range(6):
                x,y=12+i*9,24+j*9
                p.rounded_rectangle(points(x,y,x+5,y+5),4,fill='white' if int(t*6)%12==j*6+i else tone)
        stroke(21,48,51,48)
    elif code=='shot':
        box(6,18,66,59,8);stroke(21,18,26,10,46,10,51,18)
        r=11+wave*2
        p.ellipse(points(36-r,38-r,36+r,38+r),outline=tone,width=10)
    elif code in ('on','off','power'):
        p.arc(points(11,12,61,62),-58,238,fill=tone,width=12)
        stroke(36,6+wave*2,36,34)
    else:
        a=round(4*wave)
        if code in ('in','out'):
            box(9,10,32,62,5)
            if code=='out':stroke(37+a,36,62+a,36,51+a,25);stroke(62+a,36,51+a,47)
            else:stroke(62+a,36,37+a,36,48+a,25);stroke(37+a,36,48+a,47)
        elif code=='done':stroke(11,37,29,53,60,19)
        elif code=='stop':stroke(18,18,54,54);stroke(54,18,18,54)
        else:
            sign=-1 if code=='up' else 1
            y=33+a+sign*17
            stroke(36,33+a-sign*17,36,y);stroke(23,y-sign*12,36,y,49,y-sign*12)
            stroke(11,51,11,60,61,60,61,51)
    image.paste(ico.resize((72,72),Image.Resampling.LANCZOS),(9,63 if detail else 72))
    label(95,69 if detail else 107,LABELS[code],160 if multiple else 216,15 if detail else 20,True)
    if multiple:label(287,68,'Все',50,14,True,tone,'mm')
    if detail:label(95,96,detail,215,16,True)
    if path:label(95,121,path,215,13,False,'#a9adb5')
    if progress is not None:
        d.rounded_rectangle((14,148,305,154),3,fill='#25272c')
        done,total=progress
        left=14 if total else 14+round(211*abs(t%2-1))
        right=14+round(291*max(0,min(1,done/total))) if total else left+80
        if right>left:d.rounded_rectangle((left,148,right,154),3,fill=tone)
    return image
