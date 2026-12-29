"""Event loop. Keep the two local entry points distinct."""
import time
from approval import ApprovalError, ARM_DELAY
from panel import Gesture, EXIT, LEFT, RIGHT, BAR, KNOB, MUTED


def read_session(client, selected=None, step=0):
    packet={'op':'sessions'}
    if selected:packet.update(id=selected,step=step)
    reply = client._rpc(packet)
    if reply.get('ok') is not True:
        return None, 'pending'
    s = reply['session']
    if s is None:
        return None, 'empty'
    if (not all(isinstance(s[k],str) and s[k] and len(s[k]) <= limit
                for k,limit in [('id',64),('user',128),('ip',45),('role',32)])
            or type(s['minutes']) is not int or s['minutes']<0):
        raise ApprovalError('bad_session')
    if (type(s.get('total')) is not int or type(s.get('position')) is not int
            or not 0<=s['position']<s['total'] or type(s.get('visit')) is not bool
            or type(s.get('joined')) is not int):
        raise ApprovalError('bad_session')
    return s,'active'


def identity(s):
    return s and (s['id'],s['user'],s['role'],s['ip'])


def sessions(client, display, touch, ui, *, guard=False):
    from controls import Controls
    with Controls() as nav:
        return _sessions(nav,client,display,touch,ui,guard=guard)

def owner_profile(client,display,touch,nav,ui):
    # Sessions also runs as a standalone User APP, without the launcher imports.
    import sys,importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:sys.path.insert(1,str(root))
    if 'tid_home' not in sys.modules:
        spec=importlib.util.spec_from_file_location('tid_home',root/'main.py')
        home=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(home)
        sys.modules['tid_home']=home
    from device_panel import directory
    directory(SimpleNamespace(client=client),display,touch,nav,ui,'owner')


def open_profile(client,sid,display,touch,nav,ui):
    try:s,_=read_session(client,sid)
    except (OSError,ValueError,TypeError,KeyError,ApprovalError):s=None
    if not s or s['id']!=sid or s.get('visit'):
        ui.feedback(display,'Сеанс недоступен',(),seconds=.8)
        return
    if s['role']=='owner':
        owner_profile(client,display,touch,nav,ui)
    elif s.get('account_id'):
        from pathlib import Path
        import runpy
        guest=runpy.run_path(str(Path(__file__).resolve().parents[1]/'Guests/main.py'))
        peer=guest['Panel']()
        try:guest['account_menu'](peer,ui,touch,display,nav,s['account_id'])
        finally:peer.close()

def _sessions(nav,client,display,touch,ui,*,guard=False):
    from touch_ui import choose_row,confirm
    positions={}
    while True:
        if guard:
            request=client.current(now=time.time())
            if request:return request
        try:
            first,state=read_session(client)
            people=[]
            if first:
                people=[first]
                while len(people)<min(64,first['total']):
                    item,_=read_session(client,people[-1]['id'],1)
                    if not item or item.get('snapshot')!=first.get('snapshot'):break
                    people.append(item)
        except (OSError,ValueError,TypeError,KeyError,ApprovalError):
            people=[];state='offline'
        rows=[(s['id'],'Разовый гость' if s['visit'] else s['user'],'session',
               s['ip']+'  ·  '+str(s['minutes'])+' мин') for s in people]
        empty={'pending':'Запрос на проверке','offline':'Нет связи с Guard'}.get(state,'Нет активных сеансов')
        action=choose_row(nav,display,touch,ui,'Сеансы',rows,tool=('all','exit') if people else None,
                          empty=empty,position=positions,refresh=2)
        if action=='back':return
        if action=='refresh':continue
        if action=='all':
            if confirm(nav,display,touch,ui,'Завершить все сеансы?','Включая сеанс владельца'):
                reply=client._rpc({'op':'disconnect_all','snapshot':first['snapshot']})
                if not reply.get('ok'):ui.feedback(display,'Список изменился',(),seconds=.8)
            continue
        target=next((p for p in people if p['id']==action),None)
        if not target:continue
        while True:
            s,_=read_session(client,target['id'])
            if identity(s)!=identity(target):break
            title='Разовый гость' if s['visit'] else s['user']
            rows=[]
            if not s['visit'] and (s['role']=='owner' or s.get('account_id')):
                rows.append(('account','Открыть аккаунт','person','Владелец' if s['role']=='owner' else 'Гость'))
            rows.append(('end','Отключить','exit',s['ip']+'  ·  '+str(s['minutes'])+' мин'))
            act=choose_row(nav,display,touch,ui,title,rows,refresh=3)
            if act=='back':break
            if act=='account':
                open_profile(client,s['id'],display,touch,nav,ui)
            if act=='end' and confirm(nav,display,touch,ui,'Отключить сеанс?',title):
                current,_=read_session(client,s['id'])
                if identity(current)==identity(s):client._rpc({'op':'disconnect','id':s['id']})
                break


def review(request,client,display,touch,ui):
    from controls import Controls
    with Controls() as nav:
        return _review(nav,request,client,display,touch,ui)

def _review(nav,request,client,display,touch,ui):
    pages=ui.identity_pages(request)
    deadline=time.monotonic()+min(60,request.expires_at-time.time())
    mode,page='identity',0
    refresh=0
    last=drawn=None
    gesture=Gesture()

    def check():
        if time.monotonic()>=deadline or time.time()>=request.expires_at:
            raise ApprovalError('expired')
        if client.current(now=time.time())!=request:
            raise ApprovalError('stale_request')

    while True:
        if time.monotonic()>=refresh:
            check()
            refresh=time.monotonic()+.5
        remain=min(deadline-time.monotonic(),request.expires_at-time.time())
        if remain<=0:
            raise ApprovalError('expired')
        view=mode,page
        if last!=view:
            gesture=Gesture()
        frame=view,int(remain),gesture.x
        new_image=None
        if frame!=drawn:
            new_image=ui.guard(request,pages,page,mode,int(remain),gesture.x)
            if last!=view:
                touch.rearm()
                gesture.armed=time.monotonic()+ARM_DELAY
            last,drawn=view,frame
        buttons=([('exit',EXIT),('reject',LEFT),('next',RIGHT)] if mode=='identity'
                 else [('back',EXIT),('slide',KNOB)])
        action=nav.action(display,touch,gesture,buttons,ui,view,new_image,refresh-time.monotonic(),False)
        if action:
            if action=='exit':
                return 'EXITED'
            if action=='back':
                mode='identity'
            if action=='reject':
                mode='reject'
            if action=='next':
                if page+1<len(pages):
                    page+=1
                else:
                    mode='approve'
            if action=='slide':
                check()
                client.decide(request,mode)
                ok=mode=='approve'
                ui.feedback(display,'Подтверждено' if ok else 'Отклонено',('Продолжите в браузере.',),seconds=1.15)
                return 'APPROVED' if ok else 'REJECTED'
            continue
