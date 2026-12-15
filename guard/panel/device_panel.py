"""On-device decisions. A swipe is always bound to the displayed revision."""
import time
from PIL import Image, ImageDraw
from approval import ApprovalError
from desk import key, text, GRAY
from panel import Gesture,timed_outline
from touch_ui import slide_frame, swipe

LABELS={'rights':'Сохранить','approve':'Разрешить','block':'Пауза','revoke':'Отозвать','reject':'Отказать'}
RIGHTS={'download':'Скачать','upload':'Записать','delete':'Удалить','overwrite':'Заменить','mkdir':'Папки'}
MODES={'confirm':'Свайп','auto':'Без свайпа','hello':'Hello'}


def manage(desk,display,touch,nav,screen):
    index=page=focus=0
    decision=None
    editing=False
    storage=False
    modes={'full':'Полный','read':'Чтение','off':'Выкл.'}
    def rpc(action,**args):
        reply=desk.client._rpc(dict(op='devices',action=action,**args))
        if not reply.get('ok'): raise ApprovalError('devices')
        return reply
    while True:
        try:
            if storage and not decision:
                settings=rpc('storage_info')
            if not storage and not decision and not editing and not page:
                result=rpc('show',index=index)
                index=result.get('index',0)
            row=result.get('device')
            im=Image.new('RGB',(320,172),'black')
            d=ImageDraw.Draw(im)
            buttons=[('back',(222,1,317,42),'Назад')]
            if storage:
                current=settings['policy']['mode']
                text(d,8,21,'Доступ S3',207,20,bold=True)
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
                    buttons.append((tag,(x,y,x+151,y+38),('✓ ' if tag in rights else '')+label))
                if row['kind']=='windows':
                    buttons.append(('mode',(162,129,313,167),MODES[mode]))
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
                    selected=change or row
                    text(d,8,21,row['name'],205,20,bold=True)
                    if page:
                        text(d,9,54,'Вход · '+MODES[selected['mode']],202,17,bold=True)
                        for i,(tag,label) in enumerate(RIGHTS.items()):
                            x,y=9+102*(i%3),79+24*(i//3)
                            enabled=tag in selected['rights']
                            text(d,x,y,('+ ' if enabled else '− ')+label,99,15,'#99f1ce' if enabled else '#aaaeb7',enabled)
                        buttons=[('review_back',(220,1,316,41),'Назад'),
                                 ('volumes',(4,120,155,168),'Диски'),
                                 ('approve',(161,120,316,168),'Применить' if change or result.get('editing') else 'Разрешить')]
                        if page>1:
                            d.rectangle((0,43,319,118),fill='black')
                            volume=row['volumes'][page-2]
                            text(d,8,62,'Диск %d / %d'%(page-1,len(row['volumes'])),300,16,GRAY)
                            text(d,8,94,{'builtin':'Встроенная память','sd':'SD-карта'}.get(volume,volume),300,18,bold=True)
                            buttons[-1]=('review',(161,120,316,168),'Права')
                    else:
                        text(d,18,79,result.get('code') or 'Вход',160,31,bold=True)
                        text(d,190,66,'Настройки' if change or result.get('editing') else 'Подключение',123,16,GRAY)
                        buttons.extend([('reject' if result['request'] or result.get('editing') else 'revoke',(4,120,155,168),'Отказать'),
                                        ('review',(161,120,316,168),'Проверить')])
                else:
                    primary='block' if row['state']=='active' else 'approve'
                    buttons.extend([('next',(3,1,100,42),f"{index+1} / {result['count']}  ›"),
                                    ('storage',(105,1,217,42),'Доступ S3'),
                                    (primary,(4,121,155,168),LABELS[primary]),
                                    ('revoke',(162,121,315,168),'Отозвать'),
                                    ('edit',(3,44,216,118),''),
                                    ('page',(220,54,316,108),'Диски')])
                    text(d,8,65,row['name'],205,20,bold=True)
                    text(d,8,96,MODES[row['mode']]+'   ·   Права  ›',205,16,GRAY)
                    if page:
                        d.rectangle((2,44,218,118),fill='black')
                        volume=row['volumes'][page-1]
                        text(d,7,65,{'builtin':'Встроенная память','sd':'SD-карта'}.get(volume,volume),206,18,bold=True)
                        text(d,7,96,str(page)+' / '+str(len(row['volumes']))+'   ·   '+(row.get('ip') or 'Нет сети'),206,15,GRAY)
            end=0 if storage or not row else row.get('approval_until',0)
            controls=[(a,r) for a,r,_ in buttons]
            touch.rearm()
            now=time.monotonic()
            nav.reset('devices',now,focus,False,.16)
            gesture=Gesture(now+.16)
            gesture.x=0
            def draw_controls():
                if storage and decision:
                    return slide_frame(screen,'Изменить S3' if decision in modes else 'Отключить','Режим · '+modes[decision] if decision in modes else 'Общий ключ',gesture.x,False)
                if decision:
                    label=result.get('code') or row['name']
                    if end:label+='   ·   '+str(max(0,int(end-time.time()+.999)))+' с'
                    return slide_frame(screen,LABELS[decision],label,gesture.x,decision in ('approve','rights'))
                for i,(a,r,label) in enumerate(buttons):
                    if label:key(d,r,label,nav.visible and nav.index==i)
                    elif nav.visible and nav.index==i:d.rounded_rectangle(r,radius=9,outline='#96e8c1')
                if storage:
                    x=4+105*list(modes).index(current)
                    d.rounded_rectangle((x+27,98,x+73,101),radius=1,fill='white')
                return im
            def paint():
                base=draw_controls()
                if not end or (editing and not decision):return base
                card=base.copy()
                pen=ImageDraw.Draw(card)
                left=max(0,min(60,int(end-time.time()+.999)))
                if decision:
                    return timed_outline(card,(4,32,315,59),left)
                if page:
                    text(pen,239,54,f'{left} с',70,15,GRAY)
                else:
                    text(pen,191,91,f'{left//60}:{left%60:02}',100,21,bold=True)
                    timed_outline(card,(5,47,181,111),left)
                return card
            display.show(paint())
            action=None
            refresh_at=time.monotonic()+1
            last_second=None
            while action is None:
                events,turns=nav.read(touch,.2 if end else .75)
                if end and time.time()>=end:
                    display.show(screen.notice('Время истекло',()))
                    time.sleep(2)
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
                elif action=='back':storage=False
                elif (action in modes and action!=current) or action=='disable_legacy':decision=action
                continue
            if decision:
                if action=='slide':
                    extra=dict(mode=mode,rights=sorted(rights)) if decision=='rights' else {}
                    rpc(decision,id=row['id'],version=row['version'],**extra)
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
            elif action=='cancel':editing=False
            elif action in RIGHTS:
                rights.symmetric_difference_update([action])
                if action=='overwrite' and action in rights:rights.add('upload')
                if 'upload' not in rights:rights.discard('overwrite')
            elif action=='mode':
                choices=list(MODES)
                mode=choices[(choices.index(mode)+1)%len(choices)]
            elif action=='back':return
            elif action=='next':index+=1;page=0
            elif action=='page':page=(page+1)%(len(row['volumes'])+1)
            elif action in LABELS:decision=action
        except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
            im=Image.new('RGB',(320,172),'black')
            text(ImageDraw.Draw(im),10,84,'Обновите список устройств',300,19)
            display.show(im)
            time.sleep(1)
            return
