"""Guests: listen for one-time requests or revoke a guest on the physical LCD."""
import os,sys,time,json,signal
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'Guard'))
from main import lock_app,check_only
from hardware import Framebuffer,TouchDevice
from approval import ApprovalClient,ApprovalError,ARM_DELAY
from panel import timed_outline,Screen,Gesture,EXIT,LEFT,RIGHT,BAR,KNOB,RED,GREEN,MUTED,WHITE,wrap


class Panel:
    def __init__(self):
        self.socket=ApprovalClient()._checked_socket()
        self.reader=self.socket.makefile('rb')
        self.socket.sendall(b'{"op":"visitors"}\n')

    def call(self,op,**args):
        self.socket.sendall(json.dumps(dict(op=op,**args)).encode()+b'\n')
        line=self.reader.readline(131073)
        if not line.endswith(b'\n'):
            raise ApprovalError('panel_offline')
        return json.loads(line)

    def close(self):
        self.reader.close()
        self.socket.close()


DURATION=[('h-',(0,55,78,112)),('m-',(80,55,158,112)),('m+',(162,55,240,112)),('h+',(242,55,320,112))]

def duration(minutes):
    h,m=divmod(minutes,60)
    return (f'{h} ч ' if h else '')+(f'{m} мин' if m else '')

TOGGLE=(0,52,320,109)


def paint(ui,mode,row,progress,info,idx,count,lines,part,minutes=15,section=0,mail=None):
    request=info.get('request')
    if mode=='listen':
        busy=info.get('busy') or info.get('blocked')
        img=ui.base('Доступ',accent=MUTED if busy else GREEN)
        ui.label((12,69),'Идёт проверка' if info.get('blocked') else 'Разовый вход занят' if busy else 'Ожидание запроса',20,WHITE,True)
        ui.label((12,96),'Откройте защиту' if info.get('blocked') else 'По аккаунту войти можно' if busy else 'Оставьте этот экран открытым',16,MUTED)
        ui.button(BAR,'Гостевые аккаунты')
    elif mode=='settings':
        img=ui.base(f'Гость {idx+1} / {count}',True)
        ui.label((12,80),'Вход без свайпа',19,WHITE)
        enabled=row.get('auto',False)
        ui.draw.rounded_rectangle((241,63,306,96),17,fill=GREEN if enabled else '#404040')
        x=289 if enabled else 258
        ui.draw.ellipse((x-13,67,x+13,93),fill='#101010' if enabled else WHITE)
        ui.button(BAR,'Запретить доступ',RED)
    elif mode in ('accounts','disable','automatic'):
        confirm=mode!='accounts'
        enabling=mode=='automatic' and not row.get('auto')
        title='Запретить вход?' if mode=='disable' else ('Без свайпа?' if enabling else 'Нужен свайп?') if confirm else f'Гость {idx+1} / {count}' if count else 'Гости'
        img=ui.base('Блокировка · '+str(idx+1) if row and row.get('enabled') is False else title,True,RED if confirm else None)
        if row:
            for j,line in enumerate(lines[part]):
                ui.label((10,65+j*25),line,18,WHITE,True)
            if confirm:
                ui.slider(progress,mode=='automatic' and not enabling)
            else:
                ui.button(LEFT,'Далее' if part+1<len(lines) else 'Следующий' if count>1 else 'Обновить')
                ui.button(RIGHT,'Настроить' if part+1==len(lines) else 'Далее',WHITE)
        else:
            ui.label((160,88),'Нет гостевых аккаунтов',19,WHITE,True,center=True)
            ui.button(BAR,'Обновить')
    elif mode=='duration':
        img=ui.base('Срок  ·  '+duration(minutes),True)
        for (_,rect),text in zip(DURATION,('−1 ч','−1 м','+1 м','+1 ч')):
            ui.button(rect,text)
        ui.button(BAR,'Выбрать права',WHITE)
    elif mode=='mail':
        img=ui.base(('Вход' if request.get('member') else 'Аккаунт')+f' · {section+1}/{len(mail)}',True)
        for n,line in enumerate(mail[section]):
            ui.label((10,63+n*24),line,17,WHITE,True)
        ui.button(BAR,'Далее' if section+1<len(mail) else 'Разрешить вход' if request.get('member') else 'Разрешить регистрацию',WHITE)
    else:
        confirm=mode!='request'
        member=request.get('member')
        signup=request.get('email') and not member
        title={'request':'Аккаунт' if signup else 'Вход','allow':'Аккаунт?' if signup else 'Вход?','deny':'Отказ?'}[mode]
        img=ui.base(title+'   '+str(request['seconds']//60)+':'+str(request['seconds']%60).zfill(2),confirm,(GREEN if mode=='allow' else RED) if confirm else None)
        ip=request['ip']
        rows=wrap('IP  '+ip,ui.face(15),296)
        for j,line in enumerate(rows):
            ui.label((160,58+j*16 if len(rows)>1 else 63),line,15 if len(rows)>1 else 17,MUTED,center=True)
        caption='Гость' if member else 'Регистрация' if signup else duration(minutes) if confirm else 'Разовый'
        ui.label((160,97 if len(rows)>1 else 92),request['code'][:3]+' '+request['code'][3:]+'   ·   '+caption,20,WHITE,True,center=True)
        if confirm:
            ui.slider(progress,mode=='allow')
        else:
            timed_outline(img,(13,81 if len(rows)>1 else 77,306,110),request['seconds'])
            ui.button(LEFT,'Отказать',RED)
            ui.button(RIGHT,'Аккаунт' if member else 'Почта' if signup else 'Выбрать срок',WHITE)
    return img


from controls import Controls
from touch_ui import slide_frame
from editor import Editor,LABELS,STANDARD

def account_menu(peer,ui,touch,display,nav,user=None):
    from touch_ui import choose_row,confirm
    position={}
    last=0
    def pulse():
        nonlocal last
        if time.monotonic()-last>.65:
            if not peer.call('pause').get('ok'):raise ApprovalError('panel_offline')
            last=time.monotonic()
    def choose(title,options,tool=None):
        return choose_row(nav,display,touch,ui,title,options,position=position,pulse=pulse,
                          empty='Нет гостевых аккаунтов',tool=tool)
    selected=user
    while True:
        pulse()
        rows=peer.call('directory')['rows']
        if selected is None:
            selected=choose('Гости',[(r['id'],r['name'],'person','Постоянный гость' if r['enabled'] else 'Заблокирован') for r in rows],tool=('bans','ban'))
            if selected=='bans':
                selected=None
                while True:
                    ips=peer.call('bans')['rows']
                    ip=choose_row(nav,display,touch,ui,'Блокировки',[(ip,ip,'ban') for ip in ips],
                                  empty='Нет блокировок',pulse=pulse)
                    if ip=='back':break
                    if ip in ips and confirm(nav,display,touch,ui,'Снять блокировку?',ip,True,pulse=pulse):
                        peer.call('unban',id=ip)
                continue
            if selected=='back':return
        row=next((r for r in rows if r['id']==selected),None)
        if row is None:
            if user:return
            selected=None;continue
        title=row['name'].split('@')[0]
        options=[('rights','Разрешения','settings','Панель KVM и Storage'),
                 ('verify','Подтверждение входа','person','Нет' if row['auto'] else 'Да'),
                 ('block','Заблокировать','ban','Аккаунт останется')] if row['enabled'] else [('restore','Разблокировать','person')]
        options.append(('erase','Удалить аккаунт','trash','Без восстановления'))
        action=choose(title,options)
        if action=='back':
            if user:return
            selected=None;continue
        extra={}
        caption={'block':'Заблокировать вход?','restore':'Разблокировать?','erase':'Удалить аккаунт?'}.get(action)
        if action=='verify':
            answer=choose('Запрашивать свайп?',[(k,label,'person','Выбрано' if (k=='no')==row['auto'] else '')
                         for k,label in [('yes','Да'),('no','Нет')]])
            if answer=='back' or (answer=='no')==row['auto']:continue
            extra=dict(tools=row['tools'],auto=answer=='no')
            caption='Вход без свайпа?' if extra['auto'] else 'Вход со свайпом?'
            action='tools'
        if action=='rights':
            ed=Editor(row,permissions=True)
            nav.reset(('rights',selected),time.monotonic())
            nav.last=time.monotonic();touch.rearm()
            armed=nav.last+.18
            while True:
                pulse()
                act=ed.step(nav,ui,1,display,touch,armed,.2)
                if act:break
            if act!='tools':continue
            caption='Сохранить права?'
            action='tools'
            extra=dict(auto=row['auto'],tools=sorted(ed.draft))
        if confirm(nav,display,touch,ui,caption,row['name'],action in ('restore','tools'),pulse):
            if not peer.call(action,id=row['id'],version=row['version'],**extra).get('ok'):
                display.show(ui.notice('Данные изменились',()));time.sleep(.8)
            if action=='erase':
                if user:return
                selected=None

def run(peer,ui,touch,display):
    with Controls() as nav:
        directory='--accounts' in sys.argv
        if directory:return account_menu(peer,ui,touch,display,nav)
        mode='accounts' if directory else 'listen'
        info={}
        idx=part=section=0
        minutes=15
        rows=peer.call('directory')['rows'] if directory else []
        mail=[]
        editor=None
        poll=0
        last=frame=None
        action_at=0
        wait_until=0
        confirms={'block':'Заблокировать','restore':'Разблокировать',
                  'erase':'Удалить аккаунт','tools':'Сохранить права','deny':'Отклонить запрос','allow':'Разрешить'}
        editing={'accounts','settings','tools','block','restore','erase'}
        expiry=float("inf")
        def notify(ok,msg):
            display.show(ui.notice(msg if ok else 'Данные изменились',('Доступ проверен' if ok else 'Повторите выбор',)))
            time.sleep(.65)
        while True:
            now=time.monotonic()
            if now>=poll:
                info=peer.call('pause' if mode in editing else 'listen')
                if not info.get('ok'):raise ApprovalError('panel_offline')
                poll=now+.45
            req=info.get('request') or {}
            if mode not in editing:
                if not req:
                    if last and last[1] and mode not in ('listen','accounts') and now>=expiry-.6:
                        display.show(ui.notice('Время истекло',()))
                        time.sleep(2)
                        last=frame=None
                    mode='listen'
                elif last is None or req['id']!=last[1]:
                    expiry=now+req['seconds']
                    mode='request'
                    section=0
                    minutes=15
                    editor=None if req.get('email') else Editor.visit()
                    pieces=wrap(req.get('email') or '',ui.face(17,True),296)
                    mail=[pieces[i:i+2] for i in range(0,len(pieces),2)]
            row=rows[idx] if rows else None
            if row:
                pieces=wrap(row['name'],ui.face(17,True),296)
                lines=[pieces[i:i+2] for i in range(0,len(pieces),2)]
            else:lines=[]
            view=(mode,req.get('id'),idx,part,row and (row['id'],row['version']),section,info['busy'],info['blocked'])
            if view!=last:
                touch.rearm()
                gesture=Gesture(time.monotonic()+ARM_DELAY)
                action_at=now
                last=view
                if mode in ('settings','visit_rights'):
                    nav.reset(view,now)
                    nav.last=now
                    editor.last=None
                    editor.stroke=None
            if mode in confirms and now-action_at>19:
                mode=back
                continue
            stamp=(view,req.get('seconds'),minutes,gesture.x,int(now<wait_until))
            image=None
            if mode in ('settings','visit_rights'):
                frame=None
            elif stamp!=frame:
                frame=stamp
                buttons=[('back',EXIT)]
                if mode in confirms:
                    title=confirms[mode]
                    positive=mode in ('allow','restore','tools')
                    if mode in ('allow','deny'):
                        if mode=='allow':
                            title='Разрешить вход' if req.get('member') else 'Только регистрация' if req.get('email') else 'Доступ · '+duration(minutes)
                        detail='Код  '+req['code'][:3]+' '+req['code'][3:]+'    ·    '+str(req['seconds'])+' с'
                        if mode=='allow' and not req.get('email'):
                            choice=('Все права' if len(editor.draft)==len(LABELS) else
                                    'Стандарт' if editor.draft==set(STANDARD) else
                                    f'Прав · {len(editor.draft)}' if editor.draft else 'Просмотр')
                            title=choice+'  /  '+duration(minutes)
                            if 'storage' in editor.draft:detail+=('  ·  Удаление' if 'storage_delete' in editor.draft else '  ·  Файлы')
                    elif mode=='erase':detail='Без возврата · '+row['name']
                    elif mode=='tools':
                        positive=not editor.auto
                        title='Сохранить · без свайпа' if editor.auto else 'Сохранить · со свайпом'
                        detail=('Просмотр' if not editor.draft else ('С удалением' if 'storage_delete' in editor.draft else f'Прав · {len(editor.draft)}'))+'   /   '+row['name']
                    else:detail=row['name']
                    image=slide_frame(ui,title,detail,gesture.x,positive)
                    if mode in ('allow','deny'):timed_outline(image,(3,32,316,59),req['seconds'])
                    buttons.append(('slide',KNOB))
                else:
                    image=paint(ui,mode,row,0,info,idx,len(rows),lines,part,minutes,section,mail)
                    if mode=='listen':
                        buttons=[('exit',EXIT),('list',BAR)]
                        if now<wait_until:
                            image=ui.base('Регистрация')
                            ui.label((12,72),'Жду первый вход',20,WHITE,True)
                            ui.label((12,96),'Вход только после свайпа',16,MUTED)
                            ui.button(BAR,'Гостевые аккаунты')
                    elif mode=='accounts':
                        buttons+=[('next',LEFT),('settings',RIGHT)] if row else [('list',BAR)]
                    elif mode=='request':buttons=[('exit',EXIT),('deny',LEFT),('mail' if req.get('email') else 'duration',RIGHT)]
                    elif mode=='duration':buttons+=[('visit_rights',BAR)]+DURATION
                    elif mode=='mail':buttons+=[('more' if section+1<len(mail) else 'allow',BAR)]
            if mode in ('settings','visit_rights'):
                if mode=='visit_rights':editor.seconds=req['seconds']
                action=editor.step(nav,ui,idx+1,display,touch,gesture.armed,poll-time.monotonic())
            else:action=nav.action(display,touch,gesture,buttons,ui,view,image,poll-time.monotonic(),
                              mode not in ('request','duration','allow','mail','deny') and now>=wait_until)
            if not action:continue
            if action=='exit':return
            if action=='back':
                if directory and mode=='accounts':return
                mode=back if mode in confirms else {'accounts':'listen','settings':'accounts','duration':'request','visit_rights':'duration','mail':'request'}[mode]
                section=0
            elif action in confirms:
                back,mode=mode,action
            elif action in ('m-','m+','h-','h+'):
                minutes=max(1,min(720,minutes+{'m-':-1,'m+':1,'h-':-60,'h+':60}[action]))
            elif action=='more':section+=1
            elif action in ('settings','next') and part+1<len(lines):part+=1
            elif action in ('list','next'):
                peer.call('pause')
                rows=peer.call('directory')['rows']
                idx=(idx+1)%len(rows) if action=='next' and rows else 0
                part=0
                mode='accounts'
                frame=None
            elif action=='settings':
                editor=Editor(row)
                mode='settings'
            elif action=='slide':
                if mode in ('allow','deny'):
                    extra={'minutes':minutes,'tools':sorted(editor.draft)} if mode=='allow' and not req.get('email') else {}
                    ok=peer.call(mode,id=req['id'],**extra)['ok']
                    if ok and mode=='allow' and req.get('email') and not req.get('member'):
                        wait_until=time.monotonic()+180
                        mode='listen'
                        poll=0
                        continue
                    notify(ok,'Вход разрешён' if mode=='allow' else 'Запрос отклонён')
                    return
                extra={'tools':sorted(editor.draft),'auto':editor.auto} if mode=='tools' else {}
                ok=peer.call(mode,id=row['id'],version=row['version'],**extra)['ok']
                notify(ok,{'tools':'Права сохранены','block':'Вход заблокирован',
                           'restore':'Доступ восстановлен','erase':'Аккаунт удалён'}[mode])
                rows=peer.call('directory')['rows']
                idx=max(0,min(idx,len(rows)-1))
                part=0
                mode='accounts' if mode!='tools' or not ok or not rows or rows[idx]['id']!=row['id'] else 'settings'
                if mode=='settings':editor=Editor(rows[idx])
            else:mode=action
            poll=0

def main():
    if os.geteuid()!=0:
        return 1
    if '--check-only' in sys.argv:
        return 0 if check_only()['result']=='PASS_METADATA_ONLY' else 1
    def stop(*args):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    lock=lock_app()
    display=touch=peer=None
    try:
        ui=Screen()
        display=Framebuffer()
        touch=TouchDevice()
        peer=Panel()
        run(peer,ui,touch,display)
    except KeyboardInterrupt:
        pass
    except (OSError,ValueError,KeyError,ApprovalError):
        if display:
            display.show(ui.notice('Связь прервана',('Откройте «Гости» ещё раз',)))
            time.sleep(2)
    finally:
        if peer: peer.close()
        if touch: touch.close()
        if display: display.close()
        os.close(lock)
    return 0

if __name__=='__main__':
    raise SystemExit(main())
