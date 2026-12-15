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

def _sessions(nav,client, display, touch, ui, *, guard=False):
    mode, page, last, drawn = 'list', 0, None, None
    s, state, pages = None, 'empty', []
    step=0
    refresh = confirm_until = 0
    gesture = Gesture()
    while True:
        now = time.monotonic()
        if now >= refresh:
            if guard:
                req = client.current(now=time.time())
                if req:
                    return req
            try:
                new, state = read_session(client, s and s['id'], step)
            except (ApprovalError,ValueError,TypeError,KeyError):
                new, state = None,'offline'
            step=0
            if identity(new) != identity(s) or (s and new and s.get('snapshot')!=new.get('snapshot')):
                mode,page = 'list',0
                pages = ui.session_pages(new) if new else []
            s = new
            refresh = time.monotonic()+1.0
        if mode in ('confirm','all') and time.monotonic() >= confirm_until:
            mode='list'
        multi=bool(s and s['total']>1)
        view = (identity(s),state,mode,page,s and s['total'],s and s['position'])
        changed = last != view
        if changed:
            gesture = Gesture()
        frame = view,gesture.x,s and s['minutes']
        new_image=None
        if frame!=drawn:
            if mode=='all':
                from touch_ui import slide_frame
                new_image=slide_frame(ui,'Завершить все сеансы?','Включая сеанс владельца',gesture.x,False)
            else:new_image=ui.session(s,pages,page,mode=='confirm',gesture.x,state)
            if changed:
                touch.rearm()
                gesture.armed=time.monotonic()+ARM_DELAY
            last,drawn = view,frame
        if mode in ('confirm','all'):
            buttons=[('back',EXIT),('slide',KNOB)]
        else:
            buttons=[('exit',EXIT)]
            if s:
                if multi and s.get('snapshot'):buttons.append(('all',(132,0,202,48)))
                if len(pages)>1 or multi:
                    buttons.append(('page',LEFT))
                buttons.append(('open',RIGHT if len(pages)>1 or multi else BAR))
        action=nav.action(display,touch,gesture,buttons,ui,view,new_image,refresh-time.monotonic(),mode=='list')
        if action:
            if action=='exit':
                return None
            if action=='back':
                mode='list'
            if action=='page':
                page=(page+1)%len(pages)
                if page==0 and multi:
                    step,refresh=1,0
            if action in ('open','all'):
                mode='all' if action=='all' else 'confirm'
                confirm_until=time.monotonic()+18
            if action=='slide':
                every=mode=='all'
                mode,refresh='list',0
                try:
                    current,_=read_session(client,s['id'])
                    if identity(current)!=identity(s) or time.monotonic()>=confirm_until:
                        message='Проверьте сеанс'
                    elif every:
                        reply=client._rpc({'op':'disconnect_all','snapshot':s['snapshot']})
                        message='Сеансы завершены' if reply=={'ok':True} else 'Список изменился'
                    else:
                        reply=client._rpc({'op':'disconnect','id':s['id']})
                        message='Сеанс завершён' if reply=={'ok':True} else 'Сеанс изменился'
                except (ApprovalError,ValueError,TypeError,KeyError):
                    message='Ответ не получен'
                display.show(ui.notice(message,('Обновляю список…',)))
                time.sleep(1.15)
            continue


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
                display.show(ui.notice('Подтверждено' if ok else 'Отклонено',('Продолжите в браузере.',)))
                time.sleep(1.15)
                return 'APPROVED' if ok else 'REJECTED'
            continue
