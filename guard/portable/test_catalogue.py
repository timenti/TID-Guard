"""R25 panel + subscription + engine tests. All addresses are fixtures. No live connections."""
from test_r25 import (ut,temp,p,b,sub,URL,NODE,Mock,patch,AsyncMock,NS,secrets,time,
                      os,socket,struct,json,u,lcd,C,Path,base64)
from controls import Controls
import catalogue as cat,vpn_menu as vm,net_scope as ns
import asyncio
A=NODE+'#Amsterdam'
B=NODE.replace(':443?',':444?')+'#Germany'
D=NODE.replace(':443?',':445?')+'#Frankfurt'
def body(*rows):return '\n'.join(rows).encode()
class Catalogue(ut.TestCase):
    def setUp(self):
        self.home=temp(self)
        self.open=True
        self.v=p.Vault(self.home/'sealed',secrets.token_bytes(32))
        self.fetch=Mock(return_value=body(A,B))
        self.m=p.Manager(self.v,Mock(return_value=True),lambda:self.open,self.fetch)
        self.assertEqual(self.m.apply(dict(action='import',revision=self.m.info()['revision'],mode='auto',url=URL))['count'],2)
        self.data=self.rpc('list')
        self.de=self.data['servers'][1]['id']
    def rpc(self,action,data=None,value=None):
        msg=dict(action=action)
        if data is not None:msg['revision']=data['revision']
        if value is not None:msg['value']=value
        return vm.checked(cat.physical(self.m,msg))
    def choose(self):return self.rpc('select',self.data,self.de)
    def test_sanitized_labels(self):
        self.assertEqual(Path(cat.__file__),C/'lib/catalogue.py')
        self.assertEqual(Path(vm.__file__),C/'panel/vpn_menu.py')
        self.assertEqual(cat.friendly(self.data['servers']),['Amsterdam','Germany'])
        self.assertEqual(cat.location('vmess://'+base64.urlsafe_b64encode(b'{"ps":"Helsinki"}').decode()),'fi')
        self.assertEqual(cat.location({'remarks':'🇨🇦 VLESS'}),'ca')
        self.assertEqual(cat.location(NODE+'#%F0%9F%87%B3%F0%9F%87%B1'),'nl')
        self.assertEqual(cat.location(NODE+'#username-pwd'), '')
        self.fetch.return_value=body(D,'bad',B,A,A,NODE.replace(':443?',':446?')+'#secret-token')
        data=self.rpc('refresh',self.data)
        self.assertEqual(set(cat.friendly(data['servers'])),{'Germany','Frankfurt','Amsterdam','Сервер 1'})
        for value in (URL,'secret-token','user','00000000-','93.184','sample.example'):
            self.assertNotIn(value,json.dumps(data))
    def test_migration(self):
        old=self.v.read()
        del old['servers'],old['selection']
        self.v.save(old)
        m=p.Manager(self.v,self.m.validate,self.m.permit,self.fetch)
        data=cat.physical(m,dict(action='list'))
        self.assertEqual(vm.selection(data),'Автовыбор')
        self.assertEqual(len(data['servers']),2)
        self.assertEqual(m.candidate(),self.v.read())
    def test_refresh_reorder_no_reconnect(self):
        chosen=self.choose()
        self.fetch.return_value=body(B,A)
        fresh=self.rpc('refresh',chosen)
        self.assertEqual(fresh['revision'],chosen['revision'])
        self.assertEqual(fresh['selection'],self.de)
        self.assertEqual(vm.selection(fresh),'Germany')
        self.fetch.assert_called_with(URL)
        self.assertEqual(cat.selected(self.v.read()),[sub.outbound(B)])
        self.assertEqual(self.rpc('select',fresh,self.de)['revision'],fresh['revision'])
        self.assertEqual(self.rpc('select',self.data,'auto'),{'error':'stale'})
        self.assertEqual(self.rpc('select',fresh,'a'*24),{'error':'stale'})
    def test_title_only_refresh_keeps_ids_and_does_not_restart(self):
        from urllib.parse import quote
        chosen=self.choose()
        self.fetch.return_value=body(B.split('#')[0]+'#'+quote('Обход № 4'),NODE+'#Автообход LTE')
        fresh=self.rpc('refresh',chosen)
        self.assertEqual(vm.selection(fresh),'Обход № 4')
        self.assertEqual(cat.friendly(fresh['servers']),['Автообход LTE','Обход № 4'])
        self.assertEqual(fresh['revision'],chosen['revision'])
        self.assertEqual(fresh['selection'],chosen['selection'])
        self.assertNotIn('Обход',str(self.m.info()))
        self.assertNotIn('title',str(self.m.candidate()['nodes']))
        self.assertEqual(self.v.read(),self.m.candidate())
    def test_names_not_commands_or_addresses(self):
        self.assertEqual(vm.display_title('🇩🇪 Обход LTE № 6'),'DE Обход LTE № 6')
        for field in ('ps','remarks','remark','tag','name'):
            self.assertEqual(cat.title({field:'Обход № 6'},{}),'Обход № 6')
        for bad in ['bad\nname','x\u202e4','Автовыбор','https://invalid','one.example.com',
                    'user@domain','name-'+('a'*25),'private-key','192.0.2.1','mySuperSecret',
                    'myP4ss','abc\x00','<script>','x'*90,'a/b','123456789']:
            self.assertFalse(cat.title({'remarks':bad},{'password':'myP4ss'}))
        bad=dict(self.data,servers=[dict(self.data['servers'][0],title='vpn.example.com')])
        with self.assertRaises(ValueError):vm.checked(bad)
    def test_refresh_added_and_missing(self):
        chosen=self.choose()
        self.fetch.return_value=body(B,A,D)
        fresh=self.rpc('refresh',chosen)
        self.assertNotEqual(fresh['revision'],chosen['revision'])
        self.assertEqual(fresh['selection'],self.de)
        self.assertEqual(cat.selected(self.m.candidate()),[sub.outbound(B)])
        self.fetch.return_value=body(A,D)
        lost=self.rpc('refresh',fresh)
        self.assertEqual(vm.selection(lost),'Нужен выбор')
        self.assertFalse(cat.selected(self.v.read()))
        self.assertEqual(vm.selection(self.rpc('select',lost,'auto')),'Автовыбор')
        self.assertEqual(len(cat.selected(self.m.candidate())),2)
    def test_bad_refresh_preserves_sealed_file(self):
        chosen=self.choose()
        original=self.v.path.read_bytes()
        self.fetch.return_value=b'bad'
        self.assertEqual(self.rpc('refresh',chosen),{'error':'empty'})
        self.fetch.side_effect=TimeoutError()
        self.assertEqual(self.rpc('refresh',chosen),{'error':'fetch'})
        self.fetch.side_effect=None
        self.fetch.return_value=body(A)
        self.m.validate.return_value=False
        self.assertEqual(self.rpc('refresh',chosen),{'error':'server'})
        self.assertEqual(self.v.path.read_bytes(),original)
        self.assertEqual(self.rpc('list'),chosen)
    def test_closed_and_busy(self):
        with self.m.lock:
            self.assertEqual(self.choose(),{'error':'busy'})
            self.assertEqual(self.rpc('refresh',self.data),{'error':'busy'})
        def close(_):
            self.open=False
            return body(A)
        self.fetch.side_effect=close
        self.assertEqual(self.rpc('refresh',self.data),{'error':'locked'})
        self.assertEqual(self.choose(),{'error':'locked'})
        self.assertEqual(self.rpc('list'),{'error':'locked'})
        self.assertEqual(self.v.read()['selection'],'auto')
    def test_guard_off_not_overridden(self):
        result=self.m.apply(dict(action='mode',mode='off',revision=self.data['revision']))
        self.assertEqual(self.rpc('strategy',result,'always'),{'error':'disabled'})
        self.assertEqual(self.rpc('select',result,self.de)['mode'],'off')
        self.assertEqual(self.m.info()['mode'],'off')
    def test_guard_and_panel_boundaries(self):
        for kind in ('refresh','select','strategy','list'):
            self.assertEqual(self.m.apply(dict(action=kind)),dict(error='invalid'))
        for req in [dict(action='refresh',url=URL,revision=self.data['revision']),
                    dict(action='import'),dict(action='delete'),dict(action='mode'),None]:
            self.assertEqual(cat.physical(self.m,req),dict(error='invalid'))
        self.fetch.assert_called_once()
        data=self.data
        for bad in [dict(data,url=URL),dict(data,selection=URL),dict(data,servers=data['servers']*2),
                    dict(data,servers=[dict(data['servers'][0],country=URL)])]:
            with self.assertRaises(ValueError):vm.checked(bad)
    def test_panel_peer(self):
        def run(uid,raw):
            reader=NS(readline=AsyncMock(return_value=raw))
            writer=Mock(drain=AsyncMock())
            writer.get_extra_info.return_value.getsockopt.return_value=struct.pack('3i',77,uid,100)
            with patch.object(socket,'SO_PEERCRED',17,create=True):
                asyncio.run(b.serve_panel(self.m,reader,writer))
            writer.close.assert_called_once()
            if writer.write.called:return json.loads(writer.write.call_args.args[0])
        request=b'{"action":"list"}\n'
        self.assertEqual(run(0,request),self.data)
        self.assertIsNone(run(101,request))
        self.assertIsNone(run(0,b' '*600+request))
        self.assertIsNone(run(0,b'{"action":"select","action":"list"}\n'))
        self.open=False
        self.assertIsNone(run(0,request))
    def engine(self):
        t=Mock(active=set(),process=None,ready=lambda:True,signature=None)
        self.t=t
        self.cfg=[]
        def stop():
            t.active=set()
            t.signature=None
        t.stop.side_effect=stop
        def apply(want,sig,build):
            if want:
                self.cfg.append(build())
                t.signature=sig
            t.active=want
        t.reconcile.side_effect=apply
        def send(action,nodes):
            self.assertEqual(action,'pin')
            return nodes
        self.enabled=True
        return b.Loop(self.m,t,send,lambda:('w',0,'phone'),lambda _:(True,True),lambda:(self.enabled,{'phone'}))
    def test_manual_auto_actual_configuration(self):
        data=self.rpc('strategy',self.choose(),'always')
        loop=self.engine()
        self.assertEqual(loop.tick(1),('switch','always','wait'))
        cfg=self.cfg[-1]
        self.assertEqual(cfg['route']['final'],'n0')
        self.assertEqual(len(cfg['outbounds']),1)
        self.assertEqual(cfg['outbounds'][0]['server_port'],444)
        self.assertTrue(p.check(Path(os.environ['TID_SB']),cfg))
        with patch('registration.registered_since',return_value=False):
            self.assertEqual(loop.tick(1.5),('switch','always','wait'))
        with patch('registration.registered_since',return_value=True):
            self.assertEqual(loop.tick(2),('vpn','always','ok'))
        self.rpc('select',data,'auto')
        loop.tick(3)
        self.assertEqual(self.cfg[-1]['route']['final'],'best')
        self.assertTrue(p.check(Path(os.environ['TID_SB']),self.cfg[-1]))
        self.enabled=False
        loop.tick(4)
        self.assertFalse(self.t.active)
    def test_manual_switch_failure_and_recovery(self):
        data=self.rpc('strategy',self.data,'always')
        loop=self.engine()
        loop.tick(2)
        data=self.rpc('select',data,self.de)
        pin=loop.send
        loop.send=Mock(side_effect=OSError())
        self.assertEqual(loop.tick(3),('failed','always','fault'))
        self.assertFalse(self.t.active)
        self.rpc('select',data,'auto')
        loop.send=pin
        self.assertEqual(loop.tick(4),('switch','always','wait'))
        self.assertTrue(self.t.active)
    def test_lost_manual_does_not_replace_server(self):
        with patch('registration.registered_since',return_value=False):
            self._lost_manual()
    def test_lost_manual_after_registration(self):
        with patch('registration.registered_since',return_value=True):
            self._lost_manual()
    def _lost_manual(self):
        data=self.rpc('strategy',self.choose(),'always')
        loop=self.engine()
        loop.tick(1)
        self.fetch.return_value=body(A)
        self.rpc('refresh',data)
        self.assertEqual(loop.tick(2),('failed','always','fault'))
        self.assertFalse(self.t.active)
        self.assertEqual(len(self.cfg),1)
    def replay(self,actions):
        now=[0.0]
        events=iter(actions)
        nav=Controls()
        def step(*args):
            if nav.navigation.next is not None:
                now[0]+=args[-1]+.00001
                return [],[]
            now[0]+=.09
            e=next(events)
            if isinstance(e,tuple):
                x,y=e[:2]
                ex,ey=e[-2:]
                return [('down',x,y,now[0]),('up',ex,ey,now[0])],[]
            return [],[e]
        nav.read=step
        self.ui=NS(face=u.face,feedback=Mock())
        with (patch.object(ns,'FILE',self.home/'policy'),patch.object(time,'monotonic',lambda:now[0]),
              patch.object(vm,'permitted',return_value=True),patch.object(vm,'call',side_effect=self.rpc),
              patch.object(vm,'count_networks',return_value=(1,3)),patch.object(lcd,'show') as networks):
            vm.show(nav,Mock(),Mock(),self.ui)
            self.state=ns.read()
            self.open_networks=networks.called
        self.assertIsNone(next(events,None))
    def test_gestures_refresh_and_mode(self):
        self.replay([(287,19),(277,65),(92,105),(295,19),(82,149),(112,149),(20,21)])
        self.assertTrue(self.state[0] and self.open_networks)
        self.assertEqual(self.m.info()['mode'],'always')
        self.assertEqual(self.v.read()['selection'],self.de)
        self.assertEqual(self.fetch.call_count,2)
        self.assertIn('Список обновлён',[a.args[1] for a in self.ui.feedback.call_args_list])
    def test_wheel_and_scroll(self):
        self.fetch.return_value=body(A,B,D)
        third=self.rpc('refresh',self.data)['servers'][2]['id']
        self.replay([1,1,'click',1,1,1,1,'click',(20,20)])
        self.assertEqual(self.v.read()['selection'],third)
        self.replay([(77,105),(111,62),(20,20)])
        self.assertEqual(self.v.read()['selection'],'auto')
    def test_long_list_selection_is_visible_and_complete(self):
        self.fetch.return_value=body(*(NODE.replace(':443?',':%d?'%(1000+i))+'#DE' for i in range(65)))
        fresh=self.rpc('refresh',self.data)
        self.assertEqual(len(fresh['servers']),64)
        self.assertLess(len(json.dumps(fresh).encode()),8192)
        last=fresh['servers'][-1]['id']
        chosen=self.rpc('select',fresh,last)
        targets=[]
        for i in range(63):
            im,buttons=vm.server_page(u,chosen,i)
            self.assertEqual(im.size,(320,172))
            shown=[pair[0][1] for pair in buttons[3:]]
            if not i:
                self.assertEqual(shown[:2],['auto',last])
                targets.extend(shown)
            else:targets.append(shown[-1])
        self.assertEqual(len(set(targets)),65)
        self.assertEqual(set(targets),{'auto',*(n['id'] for n in chosen['servers'])})
    def test_no_subscription_and_stale_state(self):
        self.m.apply(dict(action='delete',mode='off',revision=self.data['revision']))
        self.assertEqual(self.choose(),{'error':'stale'})
        empty=self.rpc('list')
        self.assertEqual(vm.selection(empty),'Нет подписки')
        self.assertEqual(self.rpc('refresh',empty),{'error':'empty'})
        self.replay([(87,105),(295,20),(22,18),(264,68),(22,18)])
        self.fetch.assert_called_once()
        self.assertFalse(self.v.read()['nodes'])
    def test_access_revoked_while_committing_route(self):
        self.rpc('strategy',self.data,'always')
        loop=self.engine()
        real=loop.t.reconcile.side_effect
        def close(*args):
            real(*args)
            self.open=False
        loop.t.reconcile.side_effect=close
        self.assertEqual(loop.tick(1),('unknown','off','wait'))
        self.assertFalse(self.t.active)
    def test_pick_fastest_by_touch(self):
        result={'times':{self.de:41,self.data['servers'][0]['id']:150,'auto':73}}
        with patch.object(vm,'probe_list',return_value=result) as probe:
            self.replay([(87,105),(231,22),(82,102),(22,18)])
            probe.assert_called_once()
        self.assertEqual(self.v.read()['selection'],self.de)
        self.fetch.assert_called_once()
    def test_fastest_after_reopening_and_manual_choice(self):
        result={'times':{self.de:41,self.data['servers'][0]['id']:150,'auto':{'ms':73,'http':530}}}
        with patch.object(vm,'_history',vm.PingHistory()),patch.object(vm,'ping_network',return_value='phone'), \
                patch.object(vm,'probe_list',return_value=result) as probe:
            self.replay([(87,105),(231,22),(22,18),(22,18)])
            self.replay([(87,105),(82,102),(22,18)])
            self.assertEqual(self.v.read()['selection'],self.de)
            self.replay([(87,105),(82,146),(22,18)])
            self.assertEqual(self.v.read()['selection'],self.data['servers'][0]['id'])
            probe.assert_called_once()
        self.fetch.assert_called_once()
    def test_refresh_failure_stays_on_list(self):
        self.fetch.side_effect=OSError()
        self.replay([(87,105),(295,20),(98,149),(22,18)])
        self.assertEqual(self.v.read()['selection'],self.de)
        self.assertEqual(self.ui.feedback.call_args.args[1],'Не удалось обновить')

