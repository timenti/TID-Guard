"""Passive LCD events. No decision or control messages on this channel."""
import math
from pathlib import Path
import socket
import struct
import time
from PIL import Image,ImageDraw

from functools import lru_cache
LABELS={
    'in':'Сеанс начат','out':'Сеанс завершён','mouse':'Движение мыши',
    'click':'Нажатие мыши','keys':'Ввод с клавиатуры','shot':'Снимок экрана',
    'power':'Питание ПК','on':'Питание включено','off':'Питание выключено',
    'usb':'ПК подключён','lost':'ПК отключён','up':'Загрузка','down':'Скачивание',
    'done':'Завершено','stop':'Прервано','unlock':'Запрос на вход','open':'ПК разблокирован',
    'blocked':'Удалённый доступ заблокирован','restored':'Удалённый доступ восстановлен',
    'fault':'Удалённый доступ заблокирован',
    'request':'Запрос доступа','screen':'Смена монитора','view':'Просмотр экрана',
    'device':'Устройства','info':'Событие','media':'Образ диска','file':'Работа с файлами',
    'reset':'Перезапуск ПК','release':'Ввод завершён','wait':'Проверка','error':'Проверьте данные'}
LABELS.update({
    'archive':'Файл в архиве','restore':'Файл восстановлен','file':'Список файлов',
    'link':'Ссылка на файл','shutdown':'Выключение ПК','force':'Отключение питания',
    'start':'Включение ПК','eject':'Образ извлечён','media':'Образ подключён',
    'image':'Загрузка образа','verify':'Проверка образа','hid':'Сброс USB-ввода',
    'view_end':'Просмотр завершён','denied':'Вход не выполнен','deny':'Действие отклонено',
    'command':'Команда Windows','prepare':'Подготовка команды','result':'Ответ Windows',
    'run':'Окно «Выполнить»','windows':'Обзор окон','storage':'Хранилище открыто',
    'guest':'Запрос гостя','allow':'Доступ разрешён','s3':'Доступ к файлам',
    'rights':'Права изменены','block':'Доступ закрыт','revoke':'Доступ отозван',
    'erase':'Аккаунт удалён','expired':'Время истекло','login_fail':'Ошибка входа',
    'share':'Скачивание по ссылке','s3_deny':'Отказ в доступе','read':'Только чтение',
    's3_off':'Доступ выключен','full':'Полный доступ','approve':'Настройки приняты',
    'disconnect':'Устройство отключено','connect':'Новое устройство','access':'Диск подключён',
    'close':'Диск отключён','download':'Файл скачан','upload':'Файл загружен',
    'terminal':'Терминал открыт','network':'Настройки сети','monitor':'Настройки экрана',
    'stream':'Настройки видео','wol':'Пробуждение ПК','disk':'Права на диск',
    'registration':'Регистрация открыта','script':'Запуск сценария','claim':'Ключ выдан'})
LABELS.update({'pair':'Запрос подключения','trust':'ПК запомнен','forget':'Доверие отозвано',
    'security':'Настройки доступа','password':'Пароль изменён','invite':'Приглашение',
    'delete':'Файл удалён','purge':'Файл удалён навсегда','rename':'Файл переименован',
    'folder':'Папка создана','entry':'Изменение файлов','unlink':'Ссылка отключена',
    'preview':'Просмотр файла','cancel':'Загрузка отменена','settings':'Настройки KVM',
    'update':'Обновление KVM','reboot':'Перезапуск KVM','failure':'Ошибка операции',
    'offline':'Guard недоступен','online':'Guard на связи','hid_config':'Настройки ввода',
    'busy':'Подключение диска','approved':'Доступ подтверждён','rejected':'Запрос отклонён'})
MCP={'keys','mouse','click','shot','power','up','down','screen','unlock','open','view','reset',
     'release','media','file','archive','restore','link','shutdown','force','start','eject','image',
     'verify','hid','view_end','denied','deny','command','prepare','result','run','windows'}
WEB={'in','out','mouse','keys','click','power','shot','screen','view','media','hid','stream',
     'terminal','network','monitor','wol','script','storage','security','password','invite','revoke',
     'delete','purge','rename','folder','entry','link','unlink','restore','preview','cancel',
     'settings','update','reboot','failure','hid_config','deny','image','verify','eject','up'}
SHORTCUTS={'copy':'Копирование','paste':'Вставка','cut':'Вырезание','undo':'Отмена действия',
           'redo':'Повтор действия','select_all':'Выделить всё','find':'Поиск',
           'save':'Сохранение','shortcut':'Сочетание клавиш','sequence':'Серия команд'}
LABELS.update(SHORTCUTS)
MCP.update(SHORTCUTS)
WEB.update(('copy','paste'))
HISTORY={'Ошибка входа':'login_fail','Гостевой отказ':'deny','Отказ':'deny',
    'Регистрация разрешена':'registration','Аккаунт удалён':'erase','Гость заблокирован':'block',
    'Гость разблокирован':'allow','Права изменены':'rights'}
STORAGE={'Отказ в доступе':'s3_deny','Скачивание по ссылке':'share','Доступ выключен':'s3_off',
         'Только чтение':'read','Полный доступ':'full','Открытие хранилища':'storage'}
DEVICE={'claim':'claim','block':'block','revoke':'revoke','rights':'rights','volume_rights':'disk',
        'settings_approve':'approve','close':'close','restore':'access','remember':'trust',
        'forget_trust':'forget','approve':'approved','reject':'rejected','settings_reject':'rejected',
        'disconnect':'close','create':'connect','edit':'security','settings_request':'pair'}
SENSORS=(('/sys/class/gpio/gpio75/value','on','off','0'),
         ('/sys/class/net/usb0/carrier','usb','lost','1'))

from lcd_engine import pen as _tid_pen,canvas

class Activity:
    def __init__(self,emit):
        self.socket=None
        self.signals={}
        self.add=emit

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

    def drain(self,now):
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
                    stamp=float(when)
                    if code in MCP and 0<=now-stamp<4:
                        self.add(code,'MCP',None,stamp)
                except (ValueError,UnicodeError):continue
    def poll(self,now):
        self.drain(now)
        for path,yes,no,level in SENSORS:
            try:raw=Path(path).read_text().strip()
            except OSError:continue
            if raw not in ('0','1'):continue
            code=yes if raw==level else no
            if self.signals.setdefault(path,code)!=code:
                self.signals[path]=code
                self.add(code,'ПК с KVM',None,now)


from motion import glyph,link_icon,isolation_edge
from lcd_style import MAX_FPS,FRAME

def display_name(font,who,width):
    name=' '.join(''.join(c for c in str(who) if c.isprintable()).split())[:64]
    first,_,last=name.partition(' ')
    if first.istitle() and last.istitle() and first.isalpha() and last.isalpha() and font(14,True).getlength(name)>width:
        brief=first+' '+last[0]+'.'
        if font(12,True).getlength(brief)<width+10:name=brief
    return name

def pill(font,who,center=235,y=40):
    name=display_name(font,who,102)
    if font(12,True).getlength(name)>112:
        while name and font(14,True).getlength(name+'…')>102:name=name[:-1]
        name+='…'
    width=max(103,min(150,44+round(font(14,True).getlength(name))))
    x=center-width//2
    return name,width,(x,y-20,x+width-1,y+19)


# Cyclic motion is sampled directly. Gestures have a dwell and a soft
# dissolve back to their first pose, so e.g. a download never runs backwards.
from lcd_engine import CONTINUOUS,PERIOD,cycle,Dissolve,bar_segment,focus_border
VERBS={'keys':'Печатает','mouse':'Двигает мышью','click':'Клик мышью',
       'shot':'Снимок экрана','view':'Смотрит экран','release':'Ввод завершён'}
def animated_icon(code,t,kind,size):
    return cycle(glyph,code,t,kind,size)

@lru_cache(maxsize=128)
def title_lines(font,title,width=154):
    words=title.split()
    options=[(title,)]+[(' '.join(words[:i]),' '.join(words[i:])) for i in range(1,len(words))]
    for size in range(24,12,-1):
        face=font(size,True)
        lines=min(options,key=lambda pair:max(face.getlength(s) for s in pair))
        if face.getlength(title)<=width:return size,(title,)
        if max(face.getlength(s) for s in lines)<=width:return size,lines
    return 13,lines

@lru_cache(maxsize=2)
def _topic(font,text):
    # A fractional stroke preserves the counters in small bold Cyrillic type.
    mask=Image.new('L',(184*4,26*4))
    _tid_pen(mask).text((368,52),text,font=font(64,True),anchor='mm',
                              fill=255,stroke_width=1,stroke_fill=255)
    return mask.resize((184,26),Image.Resampling.LANCZOS)


def render(font,code,who,t,*,title=None,detail='',path='',progress=None,link=False,
           multiple=False,button='',back=False,focus=-1,lines=(),device_kind=''):
    if code in ('blocked','restored','fault'):
        return _layout(font,code,who,t,title,detail,path,progress,link,button,back,focus,())
    # Only the indeterminate progress bar moves without new byte counts.
    pulse=t if progress and not progress[1] else 0
    base=_still(font,code,who,pulse,title,detail,path,tuple(progress) if progress else None,
                link,button,back,focus,tuple(lines))
    image=base.copy()
    image.info['lcd_activity']=True
    compact=bool(button or lines)
    size=64 if button else 82 if lines else 120 if detail or path or progress is not None else 150
    icon=animated_icon(code,t,device_kind if code in ('pair','connect','disconnect') else '',size)
    y=80 if button else 101 if lines else 76 if progress is not None else 86
    x=(49 if compact else 67 if size==120 else 78)-icon.width//2
    image.paste(icon,(x,y-icon.height//2))
    return image

def _layout(font,code,who,t,title,detail,path,progress,link,button,back,focus,lines):
    from types import SimpleNamespace
    from touch_ui import short,button as control,back_button,FULL
    ui=SimpleNamespace(face=font)
    emergency=code in ('blocked','restored','fault')
    image=canvas()
    d=_tid_pen(image)
    ink='#f7f7f8'
    def label(x,y,s,w,size,bold=False,tone=ink,anchor='lm',minimum=14):
        from lcd_style import fit
        text,face=fit(font,' '.join(str(s).split()),w,size,bold,minimum=minimum)
        d.text((x,y),text,font=face,anchor=anchor,fill=tone)
    def middle(value,w,size,bold):
        if len(value)>360:value=value[:180]+'…'+value[-180:]
        text=' '.join(''.join(c for c in value if c.isprintable()).split())
        f=font(size,bold)
        if len(text)<=180 and f.getlength(text)<=w:return text
        lo,hi=0,min(len(text)-1,178)
        def part(n):
            tail=(n+1)//2
            return text[:n-tail]+'…'+text[len(text)-tail:]
        while lo<hi:
            n=(lo+hi+1)//2
            if f.getlength(part(n))<=w:lo=n
            else:hi=n-1
        return part(lo)
    title=title or LABELS.get(code,'Событие')
    if emergency:
        frame=max(0,int(t*MAX_FPS))
        if progress and progress[0] in ('opening','blocked'):frame=max(MAX_FPS,frame)
        pose=frame if frame<MAX_FPS else MAX_FPS+frame%MAX_FPS
        icon=link_icon(code,pose*24/MAX_FPS)
        image.paste(icon,(0,28))
        topic,_,state=title.rpartition(' ')
        y=53 if progress else 56 if code=='fault' else 68
        image.paste('white',(122,y-13,306,y+13),_topic(font,topic))
        label(214,y+30,state.capitalize(),166,19,True,
              '#78e8a6' if code=='restored' else '#ff8582','mm')
        if code=='fault':label(214,116,detail,166,14,False,'#bfc0c6','mm')
        elif progress:
            action,step,count=progress
            label(214,111,detail,184,14,False,'#c7c8ce','mm',12)
            if count:
                # Completed phases stay lit. Only the current segment breathes.
                for i in range(count):
                    x=131+i*168//count
                    r=131+(i+1)*168//count-5
                    color='#37373e'
                    if i<step-1:color='#f4f4f6'
                    elif i==step-1:
                        v=round(184-55*math.cos(t*math.tau))
                        color=(v,v,v)
                    bar_segment(d,(x,131,r,134),2,fill=color)
            elif action=='restored':
                bar_segment(d,(131,131,294,134),2,fill='#21392b')
                w=round(163*max(0,1-t/step))
                if w>2:bar_segment(d,(131,131,131+w,134),2,fill='#78e8a6')
        isolation_edge(image,t,code)
        return image
    if back:back_button(d,focus==0)
    compact=bool(button or lines)
    detailed=bool(detail or path or progress is not None)
    center=160 if compact else 225 if detailed else 235
    actor_y=20 if compact else 26 if detailed else 40
    if link:
        from clockface import badge
        name,width,(x,_,u,_)=pill(font,who,center,actor_y)
        image.paste(badge(name,width,'user'),(x,actor_y-15))
        if focus==0:focus_border(d,(x-4,actor_y-19,u+4,actor_y+18),19)
    else:
        width=210 if compact else 148
        label(center,actor_y,display_name(font,who,width),width,17,True,'#bfc0c6','mm')
    y=80 if button else 92 if progress is not None else 101
    if not compact and not detailed:
        caption=VERBS.get(code,title) if title==LABELS.get(code) else title
        size,rows=title_lines(font,caption)
        for i,row in enumerate(rows):
            label(center,103+round((i-(len(rows)-1)/2)*(size+5)),row,154,size,True,ink,'mm',13)
        return image
    if not compact and detailed:
        top=67 if path else 75
        label(center,top,title,177,20,True,ink,'mm')
        label(center,top+26,middle(detail,175,16,True),175,16,True,ink,'mm')
        if path:label(center,top+50,middle(path,174,14,False),174,14,False,'#b6b7bd','mm',12)
    elif lines:
        top=88-10*(min(4,len(lines))-1)
        label(96,top,title,215,17,True)
        for n,line in enumerate(lines[:4]):label(96,top+25+n*20,line,215,14,False,'#bfc0c6',minimum=12)
    elif code=='guest' and button and ':' in detail and font(13).getlength(detail)>214:
        split=min((i+1 for i,c in enumerate(detail) if c==':'),key=lambda i:abs(2*i-len(detail)))
        label(96,54,title,214,17,True)
        for n,row in enumerate((detail[:split],detail[split:])):
            label(96,78+19*n,row,214,14,False,'#b6b7bd',minimum=12)
    elif detail or path:
        top=y-(25 if path else 14)
        label(96,top,title,214,17 if button or path else 19,True)
        if detail:
            base,sep,ext=detail.rpartition('.')
            if progress is not None and base and sep and 1<=len(ext)<=8:
                detail=short(ui,base,220-font(16,True).getlength('.'+ext),16,True)+'.'+ext
            label(96,y if path else y+14,detail,214,16,progress is not None,
                  ink if progress is not None else '#b6b7bd',minimum=13)
        if path:label(96,y+24,path,214,14,False,'#a6a7ae',minimum=13)
    else:label(92,y,title,222,20,True)
    if progress is not None:
        bar_segment(d,(12,147,307,154),4,fill='#292a30')
        done,total=progress
        x=12 if total else 12+round(108*(1-math.cos(t*4)))
        end=12+round(295*max(0,min(1,done/total))) if total else x+79
        if total and 0<done<total:end=max(x+7,min(304,end))
        if end>x:bar_segment(d,(x,147,end,154),min(4,(end-x)//2),fill=ink)
    if button:control(ui,d,FULL,button,primary=True,focus=focus==int(back or link))
    return image

_still=lru_cache(maxsize=1)(_layout)


def transfer(font,row,t,multiple=False,focus=-1):
    path=row['path'].replace('\\','/')
    folder,_,name=path.rpartition('/')
    kind='up' if row['up'] else 'down'
    if row['finished']:kind='stop' if row['total'] and row['done']<row['total'] else ('upload' if row['up'] else 'download')
    return render(font,kind,row['who'],t,detail=name,path=folder,progress=(row['done'],row['total']) if row['total'] or not row['finished'] else None,
                  link=bool(row.get('lcd_ref') or row.get('device')),focus=focus)

LOCAL_ICONS={
    'Права сохранены':'rights','Доступ восстановлен':'allow','Вход разрешён':'approved',
    'Подтверждено':'done','Вход настроен':'trust','Сохранено':'done','Время истекло':'expired',
    'Вход заблокирован':'block','Аккаунт удалён':'erase','Запрос отклонён':'rejected',
    'Отклонено':'deny','Сеанс недоступен':'out','Проверка прервана':'stop',
    'Связь прервана':'offline','Записи недоступны':'denied','Проверяем вход':'wait',
    'Имя уже есть':'login_fail','Привязка не выполнена':'forget',
    'Заполните оба поля':'error','До 48 символов':'keys','Записи не открыты':'security',
    'Проверьте сенсор':'failure','Список изменился':'file','Данные изменились':'info'}

def notice(font,title,lines=(),elapsed=0):
    code=LOCAL_ICONS.get(title)
    if not code:
        issue=any(s in title.lower() for s in ('ошиб','истек','отклон','нет связ','не ','прерва','недоступ'))
        code='error' if issue else 'wait' if title.startswith('Провер') else 'info'
    return render(font,code,'Система',elapsed,title=title,lines=lines)
    
def show(display,ui,title,lines=(),seconds=1.):
    # Reuse the pre-existing local acknowledgement interval. No sleeps in producers.
    start=time.monotonic()
    while True:
        now=time.monotonic()
        display.show(notice(ui.face,title,lines,now-start))
        wait=min(start+seconds,now+FRAME)-time.monotonic()
        if wait>0:time.sleep(wait)
        if time.monotonic()-start>=seconds:break


OPENING={
    'RV':(1,'Проверка доступа'),'US':(1,'Проверка доступа'),'LS':(1,'Проверка доступа'),
    'NS':(2,'Запуск KVM'),'NV':(2,'Запуск KVM'),'UA':(2,'Подключение USB'),
    'DG':(3,'Запуск сети'),'BS':(3,'Запуск служб'),'PG':(3,'Запуск панели'),
    'LG':(4,'Проверка служб'),'FC':(4,'Проверка связи'),'TN':(5,'Подключение')}

def isolation(font,mode,t,stage='',duration=2.):
    if mode=='fault':return render(font,mode,'NanoKVM Pro',t,detail='Проверьте KVM')
    if mode in ('opening','closing'):
        opening=mode=='opening'
        if opening:step,what=OPENING.get(stage,(1,'Подготовка'))
        else:step,what={'QS':(2,'Закрытие сеансов'),'RV':(3,'Отзыв доступа')}.get(stage,(1,'Отключение сети'))
        # A service timeout is an upper bound and never an ETA.
        elapsed=f'{int(t)//60:02}:{int(t)%60:02}'
        return render(font,'blocked','NanoKVM Pro',t,
            title='Удалённый доступ '+('восстановление' if opening else 'блокировка'),
            detail=what+' · '+elapsed,progress=(mode,step,5 if opening else 3))
    detail='Нажмите USR для связи' if mode=='blocked' else 'Часы через '+str(max(1,math.ceil(duration-t)))+' с'
    return render(font,mode,'NanoKVM Pro',t,detail=detail,progress=(mode,duration,0))


