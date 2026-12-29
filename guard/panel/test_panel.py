"""Candidate-only tests. No input events or production databases."""
import sys,sqlite3,tempfile,time,types,importlib.util
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from PIL import Image,ImageFont
def module(path,name):
    spec=importlib.util.spec_from_file_location(name,str(path))
    m=importlib.util.module_from_spec(spec)
    sys.modules[name]=m
    spec.loader.exec_module(m)
    return m
def check(root,device=True):
    sys.path[:0]=[str(root),str(root/'apps/Guard')]
    if not device:sys.modules['fcntl']=NS()
    import hardware,panel,editor
    with tempfile.TemporaryDirectory() as tmp:
        root_input = Path(tmp)
        name = root_input / 'event17/device/name'
        name.parent.mkdir(parents=True)
        name.write_text(hardware.TOUCH_NAME + '\n')
        assert hardware.sensor_path(root_input) == '/dev/input/event17'
        second = root_input / 'event19/device/name'
        second.parent.mkdir(parents=True)
        second.write_text(hardware.TOUCH_NAME)
        try:
            hardware.sensor_path(root_input)
        except hardware.ApprovalError:
            pass
        else:
            raise AssertionError("ambiguous sensor")
    from touch_ui import Timeline,swipe
    from controls import Controls
    from panel import Gesture
    main=module(root/'main.py','tid_home')
    import desk,home_loop
    sys.modules['main']=NS(lock_app=None,check_only=None)
    guest=module(root/'apps/Guests/main.py','tid_guest_test')
    if not device:
        hardware.FONT_PATH='C:/Windows/Fonts/segoeui.ttf'
        panel.Screen.face=lambda self,size,bold=False:ImageFont.truetype('C:/Windows/Fonts/'+('segoeuib' if bold else 'segoeui')+'.ttf',size)
    ui=panel.Screen()
    from touch_ui import slide_frame
    def device_slide(ui,positive,x,left):
        return slide_frame(ui,'Подключение','Ноутбук',x,positive,left,'Разрешить' if positive else 'Отказать')
    for positive in (True,False):
        a,b=[device_slide(ui,positive,0,t) for t in (58,4)]
        assert a.crop((0,0,320,55)).getbbox() and a.getbbox()[3]<=149
        assert a.crop((0,61,320,148)).tobytes()!=b.crop((0,61,320,148)).tobytes()
        assert a.crop((29,80,291,128)).tobytes()==b.crop((29,80,291,128)).tobytes()
    assert device_slide(ui,True,0,45).tobytes()!=device_slide(ui,False,0,45).tobytes()
    # The countdown must never cover the identity/code or the return hint.
    def timed(t,x=0):
        return slide_frame(ui,'Разрешить доступ?','Ноутбук',x,True,t)
    for x in (0,20,114,226):
        samples=[timed(t,x) for t in (60,30,7,0)]
        for box in ((0,0,320,60),(0,149,320,172)):
            assert len({im.crop(box).tobytes() for im in samples})==1
        counts=[sum(p>130 for p in im.crop((10,65,310,68)).convert('L').tobytes()) for im in samples]
        assert counts[0]>counts[1]>counts[2]>counts[3]==0
    for purpose in ('owner_enroll','password_reset','owner_recover','guest_recover'):
        req=NS(purpose=purpose,email='test@example.org',match_code='123456')
        for action in ('approve','reject'):
            a,b=[ui.guard(req,[],0,action,t,0) for t in (60,7)]
            assert a.crop((0,0,320,60)).tobytes()==b.crop((0,0,320,60)).tobytes()
            assert a.crop((0,61,320,147)).tobytes()!=b.crop((0,61,320,147)).tobytes()
    owner_request=NS(purpose='owner_enroll',email='test@example.org',subject='owner',match_code='123456')
    pages=ui.identity_pages(owner_request)
    assert len(pages)>1 and pages[0][0]=='Сверьте код'
    first=ui.guard(owner_request,pages,0,'identity',51,0)
    guest_req={'ip':'192.0.2.1','code':'123456','seconds':51}
    invite=guest.paint(ui,'request',None,0,dict(request=guest_req),0,0,[],0)
    import touch_ui
    laptop=touch_ui.request_frame(ui,'Подключение','Ноутбук','123456',51,'Проверить','laptop')
    for rect in (touch_ui.BACK,(0,50,320,113),touch_ui.SECONDARY):
        assert len({im.crop(rect).tobytes() for im in (first,invite,laptop)})==1
    for positive in (False,True):
        variants=[slide_frame(ui,title,'Проверка',0,positive,42,'Разрешить' if positive else 'Отказать',icon)
                  for title,icon in [('Подключение','laptop'),('Вход гостя',None),('Сброс 2FA',None)]]
        assert len({im.crop((0,54,320,172)).tobytes() for im in variants})==1
    from approval import Request
    for purpose in ('password_reset','owner_recover','guest_recover'):
        request=Request.parse(dict(id='x'*32,version='1'*32,email='demo@example.org',
            subject='00000000-0000-4000-8000-000000000001',match_code='123456',
            expires_at=time.time()+180,purpose=purpose))
        pages=ui.identity_pages(request)
        for mode in ('identity','approve','reject'):
            assert ui.guard(request,pages,0,mode,170,0).size==(320,172)
        assert request.email in str(pages)
    def stroke(xs):
        g=Gesture(1.)
        for i,x in enumerate(xs):
            t=1+i*.11
            a=swipe(g,('down' if i==0 else 'up' if i==len(xs)-1 else 'move',x,101,t),t)
        return a
    assert stroke([48,135,257,290])=='slide'
    for xs in ([120,120],[52,52],[41,285],[44,155,190],[245,188,47],[33,133,260,150]):
        assert stroke(xs)=='back'
    c=Controls()
    c.read=lambda *a:([],['click'])
    display=NS(show=lambda i:None)
    assert c.action(display,None,Gesture(),[('slide',())],ui,'confirm',None)=='back'
    d=desk.Desk()
    import device_panel
    if not device:
        main.font=desk.font=lambda size,bold=False:ui.face(size,bold)
    assert d.paint(0).size==(320,172) and [a for a,r in d.buttons()]==['2','devices','accounts','wifi','settings']
    assert len(set((u-x,v-y) for x,y,u,v in main.RECT[:4]))==1
    for i,(tag,rect) in enumerate(d.buttons()):
        g=Gesture()
        x,y=rect[:2]
        for kind in ('down','up'):
            hit=g.event(kind,(x+rect[2])//2,(y+rect[3])//2,1,1,d.buttons())
        assert hit==tag
        assert main.draw(i,1,2).tobytes()!=main.draw(-1,1,2).tobytes()
    for box,args in [((115,7,154,47),(1,0)),((166,7,205,47),(0,1)),((115,121,154,164),(0,0,2))]:
        assert main.draw(-1,*args).crop(box).tobytes()!=main.draw().crop(box).tobytes()
    assert main.draw().crop((136,62,185,108)).getbbox()
    replies=[]
    row=dict(id='synthetic',name='Notebook',state='active',mode='confirm',version=7,
             kind='windows',rights=['download'],volumes=['builtin'],ip='192.0.2.1',last_seen=0)
    def local(packet):
        if packet['action']=='show':
            return dict(ok=True,device=row,code='123456',count=1,index=0,request=False)
        replies.append(packet)
        return dict(ok=True)
    assert d.buttons()[2][0]=='accounts'
    with patch.object(device_panel,'manage') as manager:
        picks=iter(['files','windows','unique','back','back','back'])
        class Pad:
            def __init__(self):self.visible=False
            def reset(self,*a):self.given=False
            def read(self,*a):
                if not self.given:
                    self.given=True
                    return [],['click']
                raise AssertionError('missing navigation')
            def turn(self,ev,controls):
                pick=next(picks)
                assert pick in dict(controls)
                return pick
        def clients(packet):
            assert packet['action']=='directory'
            return dict(ok=True,clients=[dict(row,id='unique',connected=True)])
        device_panel.directory(NS(client=NS(_rpc=clients)),display,NS(rearm=lambda:None),Pad(),ui)
        assert manager.call_args.kwargs==dict(selected='unique')
        picks=iter(['owner','back','guests'])
        def empty_hosts(packet):
            assert packet['action']=='hosts'
            return dict(ok=True,hosts=[])
        assert device_panel.directory(NS(client=NS(_rpc=empty_hosts)),display,NS(rearm=lambda:None),Pad(),ui,'accounts')=='guests'
    import touch_ui,loop
    def host_data(packet):
        assert packet['action']=='hosts'
        return dict(ok=True,hosts=[dict(id='usb',name='Home PC',alias='',disks=['C','D'])])
    profile_frames={}
    route=iter([('Устройства','hosts'),('ПК по USB','0'),('Home PC','back'),('ПК по USB','back'),('Устройства','back')])
    def select(nav,display,touch,ui,title,rows,**kw):
        name,pick=next(route)
        assert title==name
        profile_frames[title]=touch_ui.menu_frame(ui,title,rows,tool=kw.get('tool'))[0]
        if name=='Home PC':assert [r[0] for r in rows]==['names','alias']
        if name=='Устройства':assert [r[0] for r in rows]==['hosts','files']
        if name=='Владелец':assert [r[0] for r in rows]==['password','factor']
        assert pick=='back' or any(r[0]==pick for r in rows)
        return pick
    with patch.object(touch_ui,'choose_row',select):
        device_panel.directory(NS(client=NS(_rpc=host_data)),display,None,Pad(),ui)
        assert next(route,None) is None
        route=iter([('Устройства','files'),('Доступ к файлам','back'),('Устройства','back')])
        device_panel.directory(NS(client=NS(_rpc=clients)),display,None,Pad(),ui)
        assert next(route,None) is None
        route=iter([('Владелец','password'),('Владелец','factor'),('Владелец','back')])
        class GuidePad:
            def reset(self,*args,**kw):pass
            def action(self,display,touch,gesture,keys,screen,view,image,*args):
                assert image.size==(320,172) and list(dict(keys))==['back','done']
                profile_frames[view[1]]=image
                return 'done'
        device_panel.directory(NS(),display,NS(rearm=lambda:None),GuidePad(),ui,'owner')
        assert next(route,None) is None and {'password','factor'}<=profile_frames.keys()
        route=iter([('Устройства','back')])
        device_panel.directory(NS(client=NS(_rpc=clients)),display,None,Pad(),ui)
        assert next(route,None) is None
        owner=dict(id='session1',user='Owner',role='owner',ip='192.0.2.7',minutes=2,
                   total=1,position=0,visit=False,joined=1,snapshot='v1')
        def session_rpc(packet):
            assert packet['op']=='sessions'
            return dict(ok=True,session=owner)
        route=iter([('Сеансы','session1'),('Owner','account'),('Владелец','back'),('Owner','back'),('Сеансы','back')])
        with patch.dict(sys.modules),patch.object(sys,'path',[p for p in sys.path if p!=str(root.resolve())]):
            for mod in ('device_panel','desk','tid_home','guard_history'):
                sys.modules.pop(mod,None)
            loop._sessions(Pad(),NS(_rpc=session_rpc),display,None,ui)
        assert next(route,None) is None
    import local_cards,keyboard_ui
    from PIL import ImageDraw
    card_frames=[]
    class EntryPad:
        index=0
        visible=False
        def __init__(self,choices):self.choices=iter(choices)
        def read(self,touch,timeout):
            if time.monotonic()<self.ready:return [],[]
            action=next(self.choices)
            _,(x,y,u,v)=next(k for k in self.keys if k[0]==action)
            now=time.monotonic()
            return [(phase,(x+u)//2,(y+v)//2,now) for phase in ('down','up')],[]

        def reset(self,*a,**kw):pass
        def action(self,display,touch,gesture,keys,screen,view,image,*args):
            action=next(self.choices)
            assert action in dict(keys),action
            if len(keys)<6 or action=='layout':card_frames.append(image.copy())
            return action
    with tempfile.TemporaryDirectory() as cards:
        target=dict(id='a'*32,name='Мой ПК',alias='')
        import pc_binding_v5
        def interact(steps):
            pad=EntryPad(steps)
            import keyboard_ui
            original=keyboard_ui.Editor.frame
            def frame(editor,face,held=None):
                im,pad.keys=original(editor,face,held)
                if not hasattr(pad,'ready'):pad.ready=time.monotonic()+.105
                if not held:card_frames.append(im)
                return im,pad.keys
            def reset(*args,**kw):pad.ready=time.monotonic()+.105
            pad.reset=reset
            with patch.object(keyboard_ui.Editor,'frame',frame),patch.object(local_cards,'V5Notebook',lambda host:factory(host,Path(cards)/'data')),patch.object(time,'sleep',lambda n:None):
                local_cards.accounts(target,display,NS(rearm=lambda:None),pad,ui)
            assert not list(pad.choices)
        factory=local_cards.V5Notebook
        interact(['back'])
        with patch.object(pc_binding_v5,'approve') as approve:
            interact(['login','a','b','c','save','password','layout','p','save','save','slide','back'])
            approve.assert_called_once_with(target['id'],'abc')
            approve.reset_mock()
            interact(['0','edit','password','layout','c','d','save','save','slide','back'])
            approve.assert_called_once_with(target['id'],'abc')
            approve.reset_mock()
            interact(['0','bind','slide','back'])
            approve.assert_called_once_with(target['id'],'abc')
        record=factory(target['id'],Path(cards)/'data')
        record.open()
        assert record.rows==[dict(login='abc',password='cd')]
        record.close()
        if not device:
            sheet=Image.new('RGB',(968,348),'#333')
            for n,i in enumerate((0,1,3,4,5,6)):sheet.paste(card_frames[i],(324*(n%3),176*(n//3)))
            sheet.save(Path(tempfile.gettempdir())/'TID-local-cards.png')
            preview=Image.new('RGB',(968,524),'#454549')
            keyboard=keyboard_ui.Editor('ПИН или пароль',True).frame(ui.face)[0]
            for n,im in enumerate([profile_frames[x] for x in ('Устройства','ПК по USB','Home PC','Доступ к файлам','Владелец','password')]+[card_frames[0],keyboard,profile_frames['factor']]):
                preview.paste(im,(324*(n%3),176*(n//3)))
            preview.save(Path(tempfile.gettempdir())/'TID-usb-menu.png')
    inputs=iter([[(100,85)],[(186,60)],[(245,22)],[(42,100),(154,100),(260,100),(290,100)],
                 [(40,140)],[(150,100)],[(276,22)]])
    def read(*args):
        points=next(inputs)
        if len(points)==1:points*=2
        now=time.monotonic()
        return [(('down' if i==0 else 'up' if i==len(points)-1 else 'move'),x,y,
                 now-(len(points)-1-i)*.08) for i,(x,y) in enumerate(points)],[]
    c.read=read
    def arm(*args):time.sleep(.43)
    c.reset=arm
    c.visible=False
    def render(im): assert im.size==(320,172)
    device_panel.manage(NS(client=NS(_rpc=local)),NS(show=render),NS(rearm=lambda:None),c,ui)
    assert len(replies)==1 and replies[0]['action']=='rights' and replies[0]['version']==7
    assert replies[0]['rights']==['download','upload']
    replies.clear()
    from clockface import caption,clock,layout
    for n,form in ((1,'сеанс'),(2,'сеанса'),(5,'сеансов'),(11,'сеансов'),(14,'сеансов'),
                   (21,'сеанс'),(22,'сеанса'),(25,'сеансов'),(111,'сеансов')):
        assert caption(n)==str(n)+' '+form
    assert caption(0)=='' and caption(22,True)=='22 устройства'
    for i in range(1,8):
        bars=[(x,w) for x,w in layout(i&1,i&2,i&4) if w]
        assert bars[0][0]+sum(bars[-1])==320
        assert all(x+w+6==y for (x,w),(y,_) in zip(bars,bars[1:]))
    assert layout(0,1)[1]==(91,138) and layout(1,1)[0]==(19,138)
    for values in ((1,1),(0,0),(1,0),(0,1)):assert clock(100,*values).size==(320,172)
    # Only the initial comparison screen depends on the six-digit code.
    def preview(code):
        nonlocal inputs
        frames=[]
        def sample(packet):
            assert packet['action']=='show'
            return dict(ok=True,device=dict(row,approval_until=time.time()+43),code=code,count=1,index=0,request=True)
        def capture(img):
            if not frames or frames[-1].tobytes()!=img.tobytes():frames.append(img.copy())
        inputs=iter([[(240,140)],[(240,140)],[(150,100)],[(28,21)],[(28,21)]])
        with patch('time.time',return_value=150.0):
            device_panel.manage(NS(client=NS(_rpc=sample)),NS(show=capture),NS(rearm=lambda:None),c,ui,request_only=True)
        assert len(frames)==5 and frames[0].tobytes()==frames[4].tobytes()
        # Only the full-screen swipe has its own action title. Returning from
        # it restores the same target, and the next assertion checks code isolation.
        heads=[im.crop((0,0,320,47)) for im in frames]
        assert len({heads[i].tobytes() for i in (0,1,3,4)})==1
        assert heads[2].getbbox() and heads[2].tobytes()!=heads[1].tobytes()
        assert frames[3].tobytes()==frames[1].tobytes()
        return [im.tobytes() for im in frames[:3]]
    first,second=preview('123456'),preview('987654')
    assert first[0]!=second[0] and first[1:]==second[1:]
    def owner_pc(packet):
        if packet['action']=='show':
            return dict(ok=True,device=dict(row,state='pending',initial_pair=True,approval_until=time.time()+60),
                        code='123456',count=1,index=0,request=False)
        return local(packet)
    inputs=iter([[(240,140)],[(240,140)],[(42,100),(154,100),(260,100),(290,100)]])
    device_panel.manage(NS(client=NS(_rpc=owner_pc)),NS(show=render),NS(rearm=lambda:None),c,ui,request_only=True)
    assert replies==[dict(op='devices',action='approve',id='synthetic',version=7,remember=True)]
    replies.clear()
    def proposal(packet):
        if packet['action']=='show':
            return dict(ok=True,device=dict(row,approval_until=time.time()+60),code='123456',
                        change=dict(mode='confirm',rights=['download','delete']),count=1,index=0,request=True)
        return local(packet)
    inputs=iter([[(240,140)],[(240,140)],[(150,100)],[(240,140)],
                 [(42,100),(154,100),(260,100),(290,100)],[(28,21)]])
    device_panel.manage(NS(client=NS(_rpc=proposal)),NS(show=render),NS(rearm=lambda:None),c,ui)
    assert replies==[dict(op='devices',action='approve',id='synthetic',version=7)]
    replies.clear()
    # A decision from a notification must return directly, including stale alerts.
    def stale(*_):raise AssertionError('stale device dashboard')
    device_panel.manage(NS(client=NS(_rpc=local)),NS(show=stale),None,None,ui,request_only=True)
    inputs=iter([[(40,143)],[(42,100),(154,100),(260,100),(290,100)]])
    device_panel.manage(NS(client=NS(_rpc=proposal)),NS(show=render),NS(rearm=lambda:None),c,ui,request_only=True)
    assert [r['action'] for r in replies]==['reject']
    replies.clear()
    def physical(packet):
        if packet['action']=='storage_info':
            return dict(ok=True,policy=dict(mode='full',revision=9),legacy=True,migrated=True)
        return local(packet)
    inputs=iter([[(145,21)],[(152,70)],[(150,100)],[(155,75)],
                 [(42,100),(154,100),(260,100),(290,100)],[(28,21)],[(270,21)]])
    device_panel.manage(NS(client=NS(_rpc=physical)),NS(show=render),NS(rearm=lambda:None),c,ui)
    assert replies==[dict(op='devices',action='storage_mode',mode='read',revision=9)]
    # Exercise every per-drive switch and both ways out, for internal, SD and host disks.
    for volume in ('builtin','sd','host-test'):
        for finish in ('back','save'):
            replies.clear()
            inputs=iter([[(50,72)],[(210,72)],[(50,140)],[(210,140)],[(265 if finish=='save' else 24,23)]])
            def record(action,**data):replies.append((action,data))
            device_panel.edit_volume(c,NS(show=render),NS(rearm=lambda:None),ui,record,row,volume,'Диск')
            assert len(replies)==int(finish=='save')
            if replies:
                assert replies[0][0]=='volume_rights' and replies[0][1]['volume']==volume
                assert replies[0][1]['rights']==['delete','mkdir','overwrite','upload']
    for command in ('disconnect','block','approve','revoke','remember','forget_trust'):
        for yes in (True,False):
            calls=[]
            def rpc(cmd,command=command,calls=calls,**data):
                if cmd=='show':
                    return dict(device=dict(row,state='blocked' if command=='approve' else 'active',
                                            remembered=command=='forget_trust',can_remember=True),connected=True)
                calls.append(cmd)
            with patch.object(touch_ui,'choose_row',side_effect=[command,'back']),patch.object(touch_ui,'confirm',return_value=yes):
                device_panel.client_menu(rpc,row['id'],display,None,c,ui)
            assert calls==([command] if yes else [])
    for visit in (False,True):
        for command in ('all','end'):
            for yes in (True,False):
                calls=[]
                def sessions(packet,visit=visit,calls=calls):
                    if packet['op']=='sessions':return dict(ok=True,session=dict(owner,visit=visit))
                    calls.append(packet);return dict(ok=True)
                route=['all','back'] if command=='all' else ['session1','end','back','back']
                with patch.object(touch_ui,'choose_row',side_effect=route),patch.object(touch_ui,'confirm',return_value=yes):
                    loop._sessions(c,NS(_rpc=sessions),display,None,ui)
                assert calls==([] if not yes else [dict(op='disconnect_all',snapshot='v1')] if command=='all' else [dict(op='disconnect',id='session1')])
    c=Controls()
    d.log=True
    d.update(None,None,dict(at=99,ip='192.0.2.1'),100)
    assert d.card and d.card[0]==1
    d.pick('dismiss')
    d.update(None,dict(id=4,user='test',ip='192.0.2.1'),None,101)
    assert d.card and d.card[0]==2
    # All alert kinds use the same return target. A dismissal is never approval.
    for target in range(6):
        for action in ('dismiss','show'):
            alerts=desk.Desk()
            if target==3:alerts.device_request='device'
            if target>=4:alerts.queue[(target,'test')]=(('device','Событие','Ноутбук','Права изменены'),150)
            alerts.update(NS(id='test',purpose='password_reset') if target==0 else None,
                          dict(id=1,user='alex',ip='192.0.2.1') if target==2 else None,
                          dict(at=99,ip='192.0.2.1') if target==1 else None,100)
            assert alerts.card[0]==target and 'dismiss' not in dict(alerts.buttons())
            assert alerts.paint(-1).size==(320,172)
            expected=target if target<4 else ('activity','device','Права изменены')
            assert alerts.pick(action)==(expected if action=='show' else None)
            assert alerts.card is None
    from touch_ui import check_alert,ReturnHome
    draft=editor.Editor.visit()
    draft.choose('storage')
    alerts=desk.Desk()
    alerts.alerts_enabled=True
    alerts.note_activity({'events':[]},105)
    alerts.transfers=[dict(uid='1',who='Test',device='x',path='folder/document',up=False,finished=False,total=10,done=2)]
    alerts.note_activity({},106)
    alerts.note_activity({},107)
    assert len(alerts.queue)==1
    alerts.update(None,None,None,108)
    assert alerts.card[0]==5
    assert list(dict(alerts.buttons()))==['account']
    assert alerts.paint(0).size==(320,172)
    try:check_alert(NS(pending_alert=lambda:bool(alerts.card)))
    except ReturnHome:pass
    else:raise AssertionError('missing passive menu wake')
    assert 'storage' in draft.draft
    assert alerts.pick('show')==('activity','x','document')
    alerts.transfers[0]['finished']=True
    alerts.note_activity({},109)
    alerts.update(None,None,None,109)
    assert alerts.card[1][1]=='Прервано'
    alerts.pick('dismiss')
    alerts.note_activity(dict(events=[dict(seq=1,action='claim',name='Test',device='x')]),110)
    alerts.update(None,None,None,110)
    assert alerts.card[1][3]=='Ключ выдан'
    frames={}
    class Peer:
        def __init__(self):self.actions=[]
        def call(self,op,**args):
            if op=='directory':
                return dict(rows=[dict(name='alex@example.org',version=1,id=2,auto=False,enabled=True,tools=list(editor.STANDARD))])
            if op not in ('listen','pause'):self.actions.append(op)
            return dict(ok=True,busy=False,blocked=False)
    def walk(actions,visit=False):
        peer=Peer()
        if visit:
            def visit_call(op,**args):
                if op=='listen':
                    return dict(ok=True,busy=False,blocked=False,request=dict(
                        id='test',ip='192.0.2.1',code='123456',email=None,member=False,seconds=43))
                assert op in ('allow','deny')
                peer.actions.append((op,args))
                return dict(ok=True)
            peer.call=visit_call
        steps=iter(actions)
        def click(self,display,touch,gesture,buttons,face,view,image,*a):
            if image is not None:frames[view[0]]=image.copy()
            k=next(steps)
            assert k in dict(buttons),(view,k,buttons)
            return k
        def step(editor,*a):
            while True:
                k=next(steps)
                assert k in [item[0] for item in editor.items]
                action=editor.choose(k)
                if action:return action
        with patch.object(Controls,'open',lambda self:None),patch.object(Controls,'action',click),patch.object(guest.Editor,'step',step),patch.object(time,'sleep',lambda t:None):
            guest.run(peer,ui,NS(rearm=lambda:None),display)
        return peer.actions
    # Exercise account_menu, which the launcher opens with --accounts.
    for command in ('block','restore','erase','verify','rights','bans'):
        for confirmed in (False,True):
            actions=[]
            def member(op,command=command,actions=actions,**kw):
                if op=='pause':return dict(ok=True)
                if op=='bans':return dict(rows=['192.0.2.1'])
                if op=='directory':
                    return dict(rows=[dict(name='Guest',version=2,id=5,auto=False,enabled=command!='restore',tools=list(editor.STANDARD))])
                actions.append(op)
                return dict(ok=True)
            steps=iter((['bans','192.0.2.1','back','back'] if command=='bans' else
                        [5,command]+(['no'] if command=='verify' else [])+['back','back']))
            def choose_member(nav,display,touch,ui,title,rows,steps=steps,**kw):
                item=next(steps)
                values={r[0] for r in rows}|{'back'}
                if kw.get('tool'):values.add(kw['tool'][0])
                assert item in values
                for pos in range(max(1,len(rows)-1)):
                    page,_=touch_ui.menu_frame(ui,title,rows,pos,kw.get('tool'))
                    render(page)
                return item
            def change_rights(ed,*args):
                ed.choose('storage');ed.choose('storage_download')
                return ed.choose('tools')
            with patch.object(touch_ui,'choose_row',choose_member),patch.object(touch_ui,'confirm',return_value=confirmed),patch.object(guest.Editor,'step',change_rights):
                guest.account_menu(NS(call=member),ui,NS(rearm=lambda:None),display,c)
            assert actions==([{'bans':'unban','verify':'tools','rights':'tools'}.get(command,command)] if confirmed else [])
    assert walk(['list','settings','erase','back','back','back','exit'])==[]
    assert walk(['list','settings','erase','slide','back','exit'])==['erase']
    assert walk(['list','settings','monitors','auto','tools','back','all','tools','slide','back','back','exit'])==['tools']
    start=['duration','visit_rights']
    assert walk(start+['allow','slide'],True)==[('allow',dict(id='test',minutes=15,tools=sorted(editor.STANDARD)))]
    assert walk(start+['all','allow','slide'],True)==[('allow',dict(id='test',minutes=15,tools=sorted(editor.PANEL)))]
    assert walk(start+['storage','storage_delete','all','allow','slide'],True)==[('allow',dict(id='test',minutes=15,tools=sorted(editor.PANEL|{'storage','storage_delete'})))]
    assert walk(start+['none','allow','slide'],True)==[('allow',dict(id='test',minutes=15,tools=[]))]
    assert walk(start+['none','storage','allow','back','back','m+','visit_rights','allow','slide'],True)==[
        ('allow',dict(id='test',minutes=16,tools=['storage']))]
    assert walk(start+['all','back','back','deny','slide'],True)==[('deny',dict(id='test'))]
    for key in editor.LABELS:
        sample=editor.Editor.visit()
        sample.choose('all')
        if key.startswith('storage_'):sample.choose('storage')
        if key=='storage_links':sample.choose('storage_download')
        before=key in sample.draft
        sample.choose(key)
        assert before!=(key in sample.draft)
        sample.paint(ui,1)
    visit=editor.Editor.visit()
    assert not {'block','auto','erase','restore','tools'} & {k for k,*_ in visit.items}
    visit.turn(-1)
    assert visit.items[visit.focus][0]=='storage_delete' and visit.offset==visit.limit
    visit.turn('click')
    assert 'storage_delete' not in visit.draft
    for _ in range(6):visit.turn(-1)
    visit.turn('click')
    assert 'storage' in visit.draft and 'storage' not in editor.Editor.visit().draft
    for _ in range(6):
        visit.turn(1)
        visit.turn('click')
    assert {'storage_delete','storage_upload','storage_download','storage_links','storage_devices','storage_transfers'} <= visit.draft
    visit.choose('storage')
    assert not any(t.startswith('storage') for t in visit.draft)
    ed=guest.Editor(Peer().call('directory')['rows'][0])
    frames['settings']=ed.paint(ui,1)
    assert not ed.changed
    ed.touch(('down',23,150,1),.98,1)
    ed.touch(('move',23,66,1.1),.98,1.1)
    ed.touch(('up',23,66,1.2),.98,1.2)
    assert not ed.changed and ed.offset==84
    ed.touch(('down',23,65,2),1,2)
    ed.touch(('up',23,65,2.1),1,2.1)
    assert ed.changed and 'monitors' not in ed.draft
    frames['rights']=ed.paint(ui,1)
    for demo in (ed,visit):
        if demo.temporary:demo.choose('all')
        before=(demo.offset,demo.focus,demo.draft.copy(),demo.changed)
        demo.choose('preview')
        labels=[s for _,page in demo.preview_pages() for s in page]
        assert ('Мониторы' in labels)==('monitors' in demo.draft)
        assert ('Скачивание' in labels)==('storage_download' in demo.draft)
        assert ('Удаление' in labels)==('storage_delete' in demo.draft)
        frames['preview'+str(demo.temporary)]=demo.paint(ui,1)
        demo.touch(('down',256,86,3),2,3)
        demo.touch(('up',62,86,3.2),2,3.2)
        assert demo.preview==1
        demo.turn(-1)
        assert demo.preview==0
        assert demo.turn('click') is None and demo.preview is None
        assert before==(demo.offset,demo.focus,demo.draft,demo.changed)
    ed.turn(-1)
    assert ed.turn('click')=='erase'
    frames['manage']=ed.paint(ui,1)
    ed.choose('none')
    assert not ed.draft
    ed.choose('all')
    assert ed.draft==set(editor.PANEL)
    ed.choose('storage')
    ed.choose('storage_delete')
    assert 'storage_delete' in ed.draft
    assert len({i for k,_,_,_,i in ed.items if k in ('storage_delete','block','erase')})==3
    ed.offset=0
    frames['presets']=ed.paint(ui,1)
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/'events.db'
        db=sqlite3.connect(path)
        db.execute('CREATE TABLE events(id INTEGER PRIMARY KEY,stamp,kind,who,role,ip,note)')
        db.executemany("INSERT INTO events VALUES(?, '12.12.2026 18:02:55','Вход','alex@example.org','Гость','192.0.2.1','—')",((i*3,) for i in range(1,55001)))
        db.commit()
        db.close()
        journal=Timeline(path)
        assert journal.row[0]==165000
        def drag(x,y,u,v,t):
            journal.touch(('down',x,y,t),t)
            journal.touch(('up',u,v,t+.3),t+.3)
        drag(12,145,310,145,2)
        assert journal.row[0]==3
        drag(150,145,137,90,3)
        assert journal.row[0]==6
        drag(31,146,31,146,4)
        assert journal.row[0]==9
        frames['journal']=journal.paint(ui,panel.wrap)
    if not device:
        out=Image.new('RGB',(968,348),'#444')
        for j,k in enumerate(['settings','rights','manage','presets','erase','journal']):
            out.paste(frames[k],(324*(j%3),176*(j//3)))
        out.save(Path(__file__).with_name('Panel.png'))
    print('Panel OK: 55,000 events, notifications, swipe, guest controls')
if __name__=='__main__':check(Path(sys.argv[1]).resolve())
