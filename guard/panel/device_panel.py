"""On-device decisions. A swipe is always bound to the displayed revision."""
import time
from PIL import Image, ImageDraw
from approval import ApprovalError
from desk import key, text, GRAY
from panel import Gesture
from touch_ui import slide_frame, swipe

LABELS={'rights':'Сохранить','approve':'Разрешить','block':'Пауза','revoke':'Отозвать','reject':'Отказать'}
RIGHTS={'download':'Скачать','upload':'Записать','delete':'Удалить','overwrite':'Заменить','mkdir':'Папки'}
MODES={'confirm':'Свайп','auto':'Авто','hello':'Hello'}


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
            if not storage and not decision and not editing:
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
                pending=result['request'] or row['state']!='active'
                primary='approve' if pending else 'block'
                other='reject' if result['request'] else 'revoke'
                buttons.extend([('next',(3,1,100,42),f"{index+1} / {result['count']}  ›"),
                                ('storage',(105,1,217,42),'Доступ S3'),
                                (primary,(4,121,155,168),LABELS[primary]),
                                (other,(162,121,315,168),LABELS[other])])
                buttons.append(('edit',(3,44,247,118),''))
                buttons.append(('page',(248,78,316,118),'Ещё'))
                code=result.get('code') if row['state']=='pending' else None
                text(d,7,58,row['name'],193,19,bold=True)
                text(d,204,58,code or MODES[row['mode']],110,18,'#96e8c1',True)
                if page==0:
                    text(d,7,83,'Права  ›  '+str(len(row['rights']))+' из 5   ·   '+MODES[row['mode']],235,15)
                    text(d,7,105,f"{len(row['volumes'])} том.  ·  "+(row['ip'] or 'Ожидает подключения'),235,15,GRAY)
                elif page<=len(row['volumes']):
                    volume=row['volumes'][page-1]
                    text(d,7,83,f"Том {page}  ·  "+{'builtin':'Встроенный','sd':'SD'}.get(volume,volume.split('_')[-1]),234)
                    text(d,7,105,volume.removeprefix('host_')[:32],234,14,GRAY)
                else:
                    text(d,7,83,{'blocked':'Приостановлен','pending':'Новый запрос','active':'Разрешён'}[row['state']],306)
                    text(d,7,105,time.strftime('%d.%m.%Y  %H:%M',time.localtime(row['last_seen'])) if row['last_seen'] else 'Нет операций',234,16,GRAY)
            controls=[(a,r) for a,r,_ in buttons]
            touch.rearm()
            now=time.monotonic()
            nav.reset('devices',now,focus,False,.16)
            gesture=Gesture(now+.16)
            gesture.x=0
            def paint():
                if storage and decision:
                    return slide_frame(screen,'Изменить S3' if decision in modes else 'Отключить','Режим · '+modes[decision] if decision in modes else 'Общий ключ',gesture.x,False)
                if decision:
                    return slide_frame(screen,LABELS[decision],row['name'],gesture.x,decision in ('approve','rights'))
                for i,(a,r,label) in enumerate(buttons):
                    if label:key(d,r,label,nav.visible and nav.index==i)
                    elif nav.visible and nav.index==i:d.rounded_rectangle(r,radius=9,outline='#96e8c1')
                if storage:
                    x=4+105*list(modes).index(current)
                    d.rounded_rectangle((x+27,98,x+73,101),radius=1,fill='white')
                return im
            display.show(paint())
            action=None
            while action is None:
                events,turns=nav.read(touch,1.)
                if time.monotonic()-now>45:return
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
                decision=None
                page=0
            elif action=='storage':storage=True
            elif action=='edit':
                rights=set(row['rights'])
                mode=row['mode']
                editing=True
            elif action=='cancel':editing=False
            elif action in RIGHTS:
                rights.symmetric_difference_update([action])
                if action=='overwrite' and action in rights:rights.add('upload')
                if 'upload' not in rights:rights.discard('overwrite')
            elif action=='mode':
                modes=list(MODES)
                mode=modes[(modes.index(mode)+1)%len(modes)]
            elif action=='back':return
            elif action=='next':index+=1;page=0
            elif action=='page':page=(page+1)%(len(row['volumes'])+2)
            elif action in LABELS:decision=action
        except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
            im=Image.new('RGB',(320,172),'black')
            text(ImageDraw.Draw(im),10,84,'Обновите список устройств',300,19)
            display.show(im)
            time.sleep(1)
            return
