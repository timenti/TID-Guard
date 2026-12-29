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

def pill(font,who,center=235,y=40):
    name=' '.join(''.join(c for c in str(who) if c.isprintable()).split())[:64]
    if font(14,True).getlength(name)>102:
        while name and font(14,True).getlength(name+'…')>102:name=name[:-1]
        name+='…'
    width=max(103,min(150,44+round(font(14,True).getlength(name))))
    x=center-width//2
    return name,width,(x,y-20,x+width-1,y+19)


# Cyclic motion is sampled directly. Gestures have a dwell and a soft
# dissolve back to their first pose, so e.g. a download never runs backwards.
CONTINUOUS={'mouse','keys','view','stream','busy','up','down','wait',
            'guest','request','unlock','shot','terminal','power','on','click',
            'network','settings','monitor','hid_config','screen','in','deny'}
CONTINUOUS.update(('copy','paste','cut','find','select_all','shortcut','sequence'))
VERBS={'keys':'Печатает','mouse':'Двигает мышью','click':'Клик мышью',
       'shot':'Снимок экрана','view':'Смотрит экран','release':'Ввод завершён'}
PERIOD={'mouse':1.72,'keys':1.45,'view':2.65,'stream':1.9,'up':1.36,'down':1.36,
        'power':2.3,'network':2.2,'click':1.48,'shot':1.95}
PERIOD.update(copy=1.84,paste=2.1,cut=1.6,find=2.35,select_all=2.25,shortcut=1.65,sequence=2.08)
def animated_icon(code,t,kind,size):
    t=max(0.,t)
    if code in CONTINUOUS:
        # A camera shutter and click rest between cycles.
        period=PERIOD.get(code,2.)
        pos=min(1.,(t%period)/(period-(.42 if code=='shot' else .28 if code=='click' else 0)))
        return glyph(code,round(48*pos)%48,kind,size)
    play=1.36 if code in ('open','out','shutdown','reset','force','off') else 1.16
    phase=t%(play+.64)
    if phase<play:return glyph(code,min(47,int(48*phase/play)),kind,size)
    end=glyph(code,47,kind,size)
    if phase<=play+.32:return end
    mix=(phase-play-.32)/.32
    return Image.blend(end,glyph(code,0,kind,size),mix*mix*(3-2*mix))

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
    ImageDraw.Draw(mask).text((368,52),text,font=font(64,True),anchor='mm',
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
    image=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(image)
    ink='#f7f7f8'
    def label(x,y,s,w,size,bold=False,tone=ink,anchor='lm',minimum=14):
        s=''.join(c for c in str(s)[:180] if c.isprintable()).strip()
        while size>minimum and font(size,bold).getlength(s)>w:size-=1
        d.text((x,y),short(ui,s,w,size,bold),font=font(size,bold),anchor=anchor,fill=tone)
    title=title or LABELS.get(code,'Событие')
    if emergency:
        frame=max(0,int(t*24))
        if progress and progress[0]=='opening':frame=max(24,frame)
        icon=link_icon(code,frame if frame<24 else 24+frame%24)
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
                    d.rounded_rectangle((x,131,r,134),2,fill=color)
            elif action=='restored':
                d.rounded_rectangle((131,131,294,134),2,fill='#21392b')
                w=round(163*max(0,1-t/step))
                if w>2:d.rounded_rectangle((131,131,131+w,134),2,fill='#78e8a6')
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
        if focus==0:d.rounded_rectangle((x-3,actor_y-18,u+3,actor_y+17),17,outline='white',width=1)
    else:
        label(center,actor_y,who,210 if compact else 148,17,True,'#bfc0c6','mm')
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
        base,sep,ext=detail.rpartition('.')
        if base and sep and 1<=len(ext)<=8:
            detail=short(ui,base,175-font(16,True).getlength('.'+ext),16,True)+'.'+ext
        label(center,top+26,detail,175,16,True,ink,'mm')
        if path:label(center,top+50,path,174,14,False,'#b6b7bd','mm',12)
    elif lines:
        label(96,62,title,215,17,True)
        for n,line in enumerate(lines[:4]):label(96,87+n*20,line,215,14,False,'#bfc0c6',minimum=12)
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
        d.rounded_rectangle((12,147,307,154),4,fill='#292a30')
        done,total=progress
        x=12 if total else 12+round(108*(1-math.cos(t*4)))
        end=12+round(295*max(0,min(1,done/total))) if total else x+79
        if end>x:d.rounded_rectangle((x,147,end,154),min(4,(end-x)//2),fill=ink)
    if button:control(ui,d,FULL,button,primary=True,focus=focus==int(back or link))
    return image

_still=lru_cache(maxsize=1)(_layout)


class Dissolve:
    # Called by the panel's normal event loop. There is no timer thread or sleep.
    duration=.18
    def __init__(self):
        self.last=self.source=None
        self.start=0

    def frame(self,new,now,change=None):
        if change is not None:
            self.source=self.last if change else None
            self.start=now
        if new.mode!='RGB':new=new.convert('RGB')
        if self.source is not None:
            t=.23+.77*max(0.,(now-self.start)/self.duration)
            if t>=1:self.source=None
            else:new=Image.blend(self.source,new,t*t*(3-2*t))
        self.last=new
        return new


def transfer(font,row,t,multiple=False,focus=-1):
    path=row['path'].replace('\\','/')
    folder,_,name=path.rpartition('/')
    kind='up' if row['up'] else 'down'
    if row['finished']:kind='stop' if row['total'] and row['done']<row['total'] else ('upload' if row['up'] else 'download')
    return render(font,kind,row['who'],t,detail=name,path=folder or '/',progress=(row['done'],row['total']) if row['total'] or not row['finished'] else None,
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
    for i in range(max(1,round(seconds*16))):
        display.show(notice(ui.face,title,lines,time.monotonic()-start))
        wait=start+(i+1)/16-time.monotonic()
        if wait>0:time.sleep(min(wait,1/16))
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


