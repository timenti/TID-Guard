"""On-device decisions. A swipe is always bound to the displayed revision."""
import time
from PIL import Image, ImageDraw
from approval import ApprovalError
from desk import text, GRAY
from panel import Gesture
from touch_ui import (BACK, PRIMARY, SECONDARY, SAVE, button, deadline_line, editor_heading,
                      heading, request_frame, slide_frame, swipe)

LABELS={'rights':'Сохранить','approve':'Разрешить','block':'Блокировать','revoke':'Забыть','reject':'Отказать'}
RIGHTS={'download':'Скачать','upload':'Записать','delete':'Удалить','mkdir':'Папки'}
MODES={'confirm':'Свайп на KVM','auto':'iPhone · S3'}
DEVICE_GROUPS=[('hosts','ПК по USB','pc','К нему подключена KVM'),
               ('files','Доступ к файлам','devices','TID Drive и телефоны')]
OWNER_HELP={'password':('Пароль Guard','Забыли пароль?','key'),
            'factor':('Код 2FA','Нет доступа к 2FA?','phone')}


def recovery_guide(nav,display,touch,screen,kind):
    from touch_ui import FULL, alert_frame, check_alert
    title,link,_=OWNER_HELP[kind]
    touch.rearm()
    view=('recovery',kind)
    start=time.monotonic()
    nav.reset(view,start,delay=.16)
    gesture=Gesture(start+.16)
    image=alert_frame(screen,title,'На сайте нажмите','«'+link+'»','Понятно')
    while time.monotonic()-start<60:
        check_alert(nav)
        if nav.action(display,touch,gesture,[('back',BACK),('done',FULL)],screen,view,image,.25,False):return
        image=None


def permission_summary(draw,rights):
    # Fixed slots make a missing permission visible even with just one grant.
    for i,(tag,label) in enumerate((('download','Скачивание'),('upload','Загрузка'),
                                    ('mkdir','Новые папки'),('delete','Удаление'))):
        x,y=18+153*(i%2),68+31*(i//2)
        allowed=tag in rights
        if allowed:
            draw.ellipse((x-9,y-9,x+9,y+9),fill='#f2f2f4')
            draw.line([(x-5,y),(x-1,y+4),(x+5,y-4)],fill='black',width=2,joint='curve')
        else:
            draw.ellipse((x-9,y-9,x+9,y+9),outline='#545459',width=2)
            draw.line((x-4,y,x+4,y),fill='#a2a2a8',width=2)
        text(draw,x+16,y,label,127,16,'white' if allowed else '#99999f')


def directory(desk,display,touch,nav,screen,section='devices'):
    """Hosts are USB sources. Only clients have a revocable Storage binding."""
    def call(action,**args):
        r=desk.client._rpc(dict(op='devices',action=action,**args))
        if not r.get('ok'):raise ApprovalError('directory')
        return r
    from touch_ui import choose_row
    positions={}
    def choose(title,items,tool=None):
        return choose_row(nav,display,touch,screen,title,items,position=positions,tool=tool,empty='Нет подключений')
    def profile(host):
        while True:
            label=host['alias'] or host['name']
            action=choose(label,[('names','Вход в Windows','key','Имя и пароль на KVM'),('alias','Имя ПК','edit','Только подпись на KVM')])
            if action=='back':return
            from local_cards import accounts, edit_alias
            if action=='names':
                accounts(host,display,touch,nav,screen)
                continue
            alias=edit_alias(host['alias'],display,touch,nav,screen)
            if alias is None or alias==host['alias']:continue
            rows=call('label_host',host=host['id'],alias=alias,revision=host['revision'])['hosts']
            host=next(r for r in rows if r['id']==host['id'])

    def hosts_menu():
        while True:
            hosts=call('hosts')['hosts']
            pick=choose('ПК по USB',[(str(i),r['alias'] or r['name'],'pc','Подключён' if r.get('disks') else 'Нет связи') for i,r in enumerate(hosts)])
            if pick=='back':return
            index=int(pick)
            profile(hosts[index])

    files=False
    try:
        while True:
            if section in ('accounts','owner'):
                role='owner' if section=='owner' else choose('Аккаунты',[('owner','Владелец','person','Восстановление доступа'),('guests','Гости','person','Гостевые аккаунты')])
                if role=='back':return
                if role=='guests':return 'guests'
                while True:
                    item=choose('Владелец',[(k,title,icon,'Как восстановить') for k,(title,_,icon) in OWNER_HELP.items()])
                    if item=='back':break
                    recovery_guide(nav,display,touch,screen,item)
                if section=='owner':return
                continue
            if not files:
                category=choose('Устройства',DEVICE_GROUPS,('settings','settings'))
                if category=='back':return
                if category=='settings':
                    manage(desk,display,touch,nav,screen,settings_only=True)
                    continue
                if category=='hosts':
                    hosts_menu()
                    continue
                files=True
            rows=call('directory')['clients']
            def count(kind,rows=rows):
                n=sum(1 for r in rows if r['kind']==kind and r['connected'])
                return str(n)+' в сети' if n else 'Нет активных'
            groups=[('windows','TID Drive','laptop',count('windows')),('phone','Телефоны','phone',count('phone'))]
            if any(r['kind']=='usb' for r in rows):
                groups.append(('usb','Диск по USB','laptop',count('usb')))
            group=choose('Доступ к файлам',groups)
            if group=='back':
                files=False
                continue
            def clients(saved=False,group=group):
                title='Сохранённые' if saved else {'windows':'TID Drive','usb':'Диск по USB','phone':'Телефоны'}[group]
                while True:
                    subset=[r for r in call('directory')['clients'] if r['kind']==group]
                    items=[]
                    for r in subset:
                        if bool(r['connected'])==saved:continue
                        status='Заблокировано' if r['state']=='blocked' else 'В сети' if r['connected'] else 'Вне сети'
                        if sum(t['name']==r['name'] and bool(t['connected'])==bool(r['connected']) for t in subset)>1:
                            status+=' · '+(r['ip'] if r.get('ip') and r['ip']!='127.0.0.1' and sum(t.get('ip')==r['ip'] for t in subset)==1 else r['id'][-4:])
                        items.append((r['id'],r['name'],'phone' if group=='phone' else 'laptop',status))
                    if not saved and any(not r['connected'] for r in subset):
                        items.append(('saved','Сохранённые','clock','Устройства вне сети'))
                    choice=choose(title,items)
                    if choice=='back':return
                    if choice=='saved':clients(True)
                    else:manage(desk,display,touch,nav,screen,selected=choice)
            clients()
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
        screen.feedback(display,'Нет связи со Storage',(),seconds=1)

def volume_frame(ui,label,rights,focus=None):
    from editor import switch
    im=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(im)
    caption='Память KVM' if label=='Встроенная память' else label
    controls=[('back',BACK),('save',SAVE)]
    editor_heading(ui,d,caption,focus=focus)
    for i,(tag,caption) in enumerate([('download','Скачивать'),('upload','Загружать'),('mkdir','Папки'),('delete','Удалять')]):
        x,y=5+158*(i%2),47+62*(i//2)
        r=(x,y,x+151,y+56)
        controls.append((tag,r))
        d.rounded_rectangle(r,14,fill='#1b1c1f')
        d.text((x+10,y+28),caption,font=ui.face(15),fill='white',anchor='lm')
        im.paste(switch(tag in rights),(x+106,y+17))
    if focus is not None and focus>=2:d.rounded_rectangle(controls[focus][1],14,outline='white',width=2)
    return im,controls

def edit_volume(nav,display,touch,screen,rpc,row,volume,label):
    rights=set(row.get('volume_rights',{}).get(volume,row['rights']))
    touch.rearm()
    now=time.monotonic()
    gesture=Gesture(now+.18)
    nav.reset(('volume',volume),now,0,False,.18)
    focus=None
    dirty=True
    while time.monotonic()-now<60:
        if dirty:
            im,buttons=volume_frame(screen,label,rights,focus)
            display.show(im);dirty=False
        events,turns=nav.read(touch,.25)
        act=None
        if events:
            focus=None;dirty=True
            for event in events:
                act=gesture.event(*event,time.monotonic(),buttons)
                if act:break
        for turn in turns:
            if act:break
            gesture.press=None
            if turn=='click' and focus is not None:
                act=buttons[focus][0];break
            if turn=='click':
                focus=2;dirty=True;continue
            focus=2 if focus is None else (focus+turn)%len(buttons)
            dirty=True
        if act=='back':return
        if act=='save':
            if {'upload','delete'}<=rights:rights.add('overwrite')
            else:rights.discard('overwrite')
            rpc('volume_rights',id=row['id'],version=row['version'],volume=volume,rights=sorted(rights))
            return
        if act in RIGHTS:
            rights.symmetric_difference_update([act]);dirty=True

def client_menu(rpc,selected,display,touch,nav,screen):
    from touch_ui import choose_row,confirm
    pos={}
    while True:
        reply=rpc('show')
        row=reply.get('device')
        if not row or row['id']!=selected:return
        if reply.get('request') or row['state']=='pending':return 'pending'
        active=row['state']=='active'
        actions=[('drives','Диски и права','disk','Доступ по накопителям')]
        if active and row.get('remembered'):
            actions.append(('forget_trust','Отключить диск' if reply.get('connected') else 'Убрать автосвязь',
                            'exit','Далее только со свайпом'))
        elif active and row.get('can_remember'):
            actions.append(('remember','Запомнить ПК','laptop','Подключать без свайпа'))
        if reply.get('connected') and row['kind']=='windows':
            if not row.get('remembered'):
                actions.append(('disconnect','Отключить диск','exit','Привязка останется'))
        actions.extend([('block' if active else 'approve','Заблокировать' if active else 'Разблокировать','ban' if active else 'person','Привязка останется'),
                        ('revoke','Забыть устройство','trash','Удалить привязку')])
        act=choose_row(nav,display,touch,screen,row['name'],actions,position=pos)
        if act=='back':return
        if act=='drives':
            while True:
                result=rpc('show')
                device=result.get('device')
                if not device or device['id']!=selected or result.get('request') or device['state']=='pending':break
                labels=result.get('labels',{})
                options=[]
                for v in device['volumes']:
                    title=labels.get(v,{'builtin':'Встроенная память','sd':'SD-карта'}.get(v,'Диск ПК вне сети'))
                    options.append((v,title,'disk'))
                key=choose_row(nav,display,touch,screen,'Диски и права',options,position=pos)
                if key=='back':break
                name=next(label for v,label,_ in options if v==key)
                edit_volume(nav,display,touch,screen,rpc,device,key,name.split(' · ')[-1])
            continue
        prompt={'block':'Заблокировать?','approve':'Разблокировать?','disconnect':'Отключить диск?',
                'remember':'Подключать без свайпа?','forget_trust':'Отключить автосвязь?','revoke':'Забыть устройство?'}[act]
        if confirm(nav,display,touch,screen,prompt,row['name'],act in ('approve','remember')):
            rpc(act,id=row['id'],version=row['version'])
            if act=='revoke':return

def manage(desk,display,touch,nav,screen,selected=None,settings_only=False,request_only=False):
    index=page=focus=0
    decision=None
    editing=False
    storage=settings_only
    result={}
    modes={'full':'Полный','read':'Чтение','off':'Выкл.'}
    def rpc(action,**args):
        if selected and action=='show':args['selected']=selected
        reply=desk.client._rpc(dict(op='devices',action=action,**args))
        if not reply.get('ok'): raise ApprovalError('devices')
        return reply
    mode=rights=None

    # These synchronous painters read the current view, never an old loop callback.
    def draw_controls():
        if storage and decision:
            return slide_frame(screen,'Диски устройств' if decision in modes else 'Отключить','Режим · '+modes[decision] if decision in modes else 'Общий ключ',gesture.x,False,action='Применить' if decision in modes else 'Отключить')
        if decision:
            if end:
                left=max(0,min(60,int(end-time.time()+.999)))
                action='Применить' if decision=='approve' and (change or result.get('editing')) else LABELS[decision]
                if decision=='approve' and row.get('initial_pair'):action='Запомнить ПК'
                if decision=='revoke':action='Отказать'
                return slide_frame(screen,purpose,row['name'],gesture.x,decision=='approve',left,action,icon)
            return slide_frame(screen,LABELS[decision],row['name'],gesture.x,decision in ('approve','rights'))
        frame=im.copy()
        d=ImageDraw.Draw(frame)
        for i,(a,r,label) in enumerate(buttons):
            if label:
                button(screen,d,r,label,primary=r==PRIMARY,danger=label=='Отказать',focus=nav.visible and nav.index==i)
            elif nav.visible and nav.index==i:
                if r==BACK:
                    from touch_ui import back_button
                    back_button(d,True)
                else:d.rounded_rectangle(r,radius=9,outline='white',width=2)
        if editing:
            for tag,(x,y,u,v),_ in buttons:
                if tag in rights:
                    d.ellipse((x+10,y+15,x+18,y+23),fill='white')
        if storage:
            x=4+105*list(modes).index(current)
            d.rounded_rectangle((x+27,98,x+73,101),radius=1,fill='white')
        return frame
    def paint():
        if end and not editing and not decision and not page:
            left=max(0,int(end-time.time()+.999))
            frame=request_frame(screen,purpose,row['name'],result.get('code'),left,'Проверить',icon)
            if nav.visible and 0<=nav.index<len(controls):
                from touch_ui import back_button
                pen=ImageDraw.Draw(frame)
                if controls[nav.index][1]==BACK:back_button(pen,True)
                else:pen.rounded_rectangle(controls[nav.index][1],13,outline='#95959a' if nav.index==2 else 'white',width=2)
            return frame
        base=draw_controls()
        if not end or editing or decision:return base
        card=base.copy()
        pen=ImageDraw.Draw(card)
        left=max(0,min(60,int(end-time.time()+.999)))
        deadline_line(pen,left)
        return card

    while True:
        try:
            if selected and not storage and not decision and not page and not editing:
                if client_menu(rpc,selected,display,touch,nav,screen)!='pending':return
            if storage and not decision:
                settings=rpc('storage_info')
            if not storage and not decision and not editing and not page:
                result=rpc('show',index=index)
                index=result.get('index',0)
            row=result.get('device')
            pending=False
            change=purpose=icon=current=None
            if request_only and not (row and (result.get('request') or row['state']=='pending')):
                return
            im=Image.new('RGB',(320,172),'black')
            d=ImageDraw.Draw(im)
            buttons=[('back',(222,1,317,42),'Назад')]
            if storage:
                current=settings['policy']['mode']
                buttons=[('back',BACK,'')]
                heading(screen,d,'Диски устройств')
                for i,(tag,label) in enumerate(modes.items()):
                    x=4+105*i
                    buttons.append((tag,(x,47,x+100,104),label))
                if settings['legacy'] and settings['migrated']:
                    buttons.append(('disable_legacy',(4,115,316,168),'Отключить общий ключ'))
                else:
                    text(d,8,140,'Сначала подключите устройство' if settings['legacy'] else 'Общий ключ отключён',304,16,GRAY)
            elif editing:
                buttons=[('cancel',(4,1,100,41),'Назад'),('rights',(202,1,316,41),'Сохранить')]
                text(d,105,22,row['name'],93,16,bold=True)
                for i,(tag,label) in enumerate(RIGHTS.items()):
                    x,y=4+158*(i%2),45+42*(i//2)
                    buttons.append((tag,(x,y,x+151,y+38),label))
                if row['kind']=='windows':
                    text(d,10,148,'Свайп при каждом подключении',300,15,GRAY)
            elif not row:
                text(d,10,22,'Устройства',205,21,bold=True)
                text(d,10,78,'Нет подключений',300,18)
                text(d,10,104,'Добавьте устройство в Storage',300,16,GRAY)
                buttons.append(('refresh',(5,121,155,168),'Обновить'))
                buttons.append(('storage',(162,121,315,168),'Доступ S3'))
            else:
                pending=result['request'] or row['state']=='pending'
                change=result.get('change')
                if pending:
                    proposed=change or row
                    purpose='Изменение прав' if change or result.get('editing') else 'Подключение'
                    if row.get('initial_pair'):purpose='Автоподключение'
                    if row['kind']=='usb':purpose='TID Host' if row.get('usb_host') else 'Диск по USB'
                    icon='phone' if row['kind']=='phone' else 'laptop'
                    if page:
                        heading(screen,d,purpose,row['name'],icon)
                        if page==1 and row.get('usb_host'):
                            text(d,8,90,'Мониторы и диски ПК',300,18,bold=True)
                        elif page==1:permission_summary(d,proposed['rights'])
                        buttons=[('review_back',BACK,''),
                                 ('volumes',SECONDARY,'Диски'),
                                 ('approve',PRIMARY,'Применить' if change or result.get('editing') else 'Разрешить')]
                        if row.get('initial_pair'):buttons[-1]=('approve',PRIMARY,'Запомнить ПК')
                        if row.get('usb_host'):buttons=[b for b in buttons if b[0]!='volumes']
                        if page>1:
                            volume=row['volumes'][page-2]
                            text(d,8,70,'Диск %d / %d'%(page-1,len(row['volumes'])),300,16,GRAY)
                            text(d,8,94,result.get('labels',{}).get(volume,{'builtin':'Встроенная память','sd':'SD-карта'}.get(volume,'Диск ПК вне сети')),300,18,bold=True)
                            buttons[-1]=('review',PRIMARY,'Права')
                    else:
                        buttons=[('back',BACK,'')]
                        buttons.extend([('reject' if result['request'] or result.get('editing') else 'revoke',SECONDARY,'Отказать'),
                                        ('review',PRIMARY,'Проверить')])
                else:
                    primary='block' if row['state']=='active' else 'approve'
                    buttons.extend([('next',(3,1,100,42),f"{index+1} / {result['count']}  ›"),
                                    ('storage',(105,1,217,42),'Доступ S3'),
                                    (primary,(4,121,155,168),LABELS[primary]),
                                    ('revoke',(162,121,315,168),'Отозвать'),
                                    ('edit',(3,44,216,118),''),
                                    ('page',(220,54,316,108),'Диски')])
                    if selected:
                        buttons=[b for b in buttons if b[0] not in ('storage','next')]
                        text(d,8,22,'Права доступа',205,18,bold=True)
                    text(d,8,65,row['name'],205,20,bold=True)
                    if row.get('usb_host'):
                        buttons=[b for b in buttons if b[0] not in ('edit','page')]
                        text(d,8,96,'TID Host · USB',205,16,GRAY)
                    else:text(d,8,96,('Без свайпа' if row.get('remembered') else MODES[row['mode']])+'   ·   Права  ›',205,16,GRAY)
                    if page:
                        d.rectangle((2,44,218,118),fill='black')
                        volume=row['volumes'][page-1]
                        text(d,7,65,result.get('labels',{}).get(volume,{'builtin':'Встроенная память','sd':'SD-карта'}.get(volume,'Диск ПК вне сети')),206,18,bold=True)
                        text(d,7,96,str(page)+' / '+str(len(row['volumes']))+'   ·   '+(row.get('ip') or 'Нет сети'),206,15,GRAY)
            end=(row.get('approval_until') or 0) if row and not storage else 0
            if end and not pending:return  # refuse inconsistent approval metadata
            controls=[(a,r) for a,r,_ in buttons]
            touch.rearm()
            now=time.monotonic()
            nav.reset('devices',now,focus,False,.16)
            gesture=Gesture(now+.16)
            gesture.x=0
            display.show(paint())
            action=None
            refresh_at=time.monotonic()+1
            last_second=None
            while action is None:
                events,turns=nav.read(touch,.2 if end else .75)
                if end and time.time()>=end:
                    screen.feedback(display,'Время истекло',(),seconds=2)
                    if request_only:return
                    decision=None
                    page=0;editing=False
                    action='refresh'
                    break
                if end and int(time.time())!=last_second:
                    last_second=int(time.time())
                    display.show(paint())
                if not end and not decision and not editing and not storage and time.monotonic()>=refresh_at:
                    refresh_at=time.monotonic()+1
                    latest=rpc('show',index=0)
                    if not (latest.get('request') or (latest.get('device') or {}).get('state')=='pending') and index:latest=rpc('show',index=index)
                    if latest.get('request') or latest.get('device')!=row or latest.get('count')!=result.get('count'):
                        page=0;index=latest.get('index',0)
                        action='refresh'
                        break
                if not end and time.monotonic()-now>75:return
                for ev in events:
                    action=swipe(gesture,ev,time.monotonic()) if decision else gesture.event(*ev,time.monotonic(),controls)
                    if action:break
                if not decision and not action:
                    for turn in turns:
                        action=nav.turn(turn,controls)
                        if action:break
                if not action and (events or turns):display.show(paint())
            if storage:
                if decision:
                    if action=='slide':
                        if decision in modes:
                            rpc('storage_mode',mode=decision,revision=settings['policy']['revision'])
                        else:
                            rpc('disable_legacy')
                    decision=None
                elif action=='back':
                    if settings_only:return
                    storage=False
                elif (action in modes and action!=current) or action=='disable_legacy':decision=action
                continue
            if decision:
                if action=='slide':
                    if decision=='rights' and (not editing or rights is None or mode is None):
                        return
                    extra=dict(mode=mode,rights=sorted(rights)) if decision=='rights' else {}
                    if decision=='approve' and row.get('initial_pair'):extra['remember']=True
                    rpc(decision,id=row['id'],version=row['version'],**extra)
                    if request_only or (selected and decision=='revoke'):return
                    editing=False
                    page=0
                decision=None
            elif action=='storage':storage=True;page=0
            elif action=='review':page=1
            elif action=='review_back':page=0
            elif action=='volumes':page=2 if page>len(row['volumes']) else page+1
            elif action=='edit':
                page=0
                rights=set(row['rights'])
                mode=row['mode']
                editing=True
            elif action=='cancel':
                editing=False
                rights=mode=None
            elif action in RIGHTS:
                if not editing or rights is None:return
                rights.symmetric_difference_update([action])
                if {'delete','upload'}<=rights:rights.add('overwrite')
                else:rights.discard('overwrite')
            elif action=='back':return
            elif action=='next':index+=1;page=0
            elif action=='page':page=(page+1)%(len(row['volumes'])+1)
            elif action in LABELS:decision=action
        except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
            screen.feedback(display,'Обновите список устройств')
            return
