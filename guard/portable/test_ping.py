"""Test the assembled panel, broker stream and fixed-destination probe without WAN access."""
import asyncio,contextlib
from test_r25 import ut,p,b,sub,N,Mock,patch,AsyncMock,NS,socket,json,u,lcd,C,Path,t
import latency,panel_ping as pp,vpn_menu as vm,net_scope
from controls import Controls
from PIL import Image,ImageChops
IDS=['1'*24,'2'*24,'3'*24]
REV='f'*32
DATA=dict(selection=IDS[0],mode='auto',servers=[
    dict(id=i,country=c,kind='vless') for i,c in zip(IDS,['de','nl','gb'])],updated=1,revision=REV)
TIMES={'auto':70,IDS[1]:12,IDS[0]:80,IDS[2]:None}

class Panel(ut.TestCase):
    def test_completed_only_and_network_scope(self):
        history=vm.PingHistory()
        key=('wifi',b'1')
        complete=dict(TIMES,auto={'ms':908,'http':530})
        history.save(key,DATA,complete)
        history.save(key,DATA,{'auto':72})
        self.assertEqual(history.load(key,DATA),complete)
        for other in (None,('wifi',b'2'),('guest',b'1')):
            self.assertIsNone(history.load(other,DATA))
        for i in range(5):history.save(('other',i),DATA,complete)
        self.assertEqual(len(history.samples),4)
        self.assertIsNone(history.load(key,DATA))
    def test_refresh_matches_actual_profiles_not_positions(self):
        history=vm.PingHistory()
        history.save(1,DATA,TIMES)
        reordered=dict(DATA,servers=list(reversed(DATA['servers'])),revision='c'*32,selection='auto')
        self.assertEqual(history.load(1,reordered),TIMES)
        changed=dict(DATA,servers=[*DATA['servers'][1:],dict(DATA['servers'][0],id='4'*24)])
        self.assertEqual(history.load(1,changed),{IDS[1]:12,IDS[2]:None})
        self.assertIsNone(history.load(1,dict(DATA,servers=[])))
    def test_no_history_for_disabled_or_unknown_network(self):
        tag=net_scope.token(b'phone')
        with patch.object(vm,'permitted',return_value=True),patch.object(vm,'Wifi') as radio,patch.object(net_scope,'read') as read:
            radio.return_value.current.return_value=(b'phone',{b'id':b'1'})
            read.return_value=True,{tag}
            self.assertEqual(vm.ping_network(DATA),(tag,b'1'))
            for policy in ((False,{tag}),(True,{'guest'})):
                read.return_value=policy
                self.assertIsNone(vm.ping_network(DATA))
            read.return_value=True,{tag}
            radio.return_value.current.side_effect=OSError()
            self.assertIsNone(vm.ping_network(DATA))
    def test_back_reopen_cancel_and_new_network(self):
        seen=[]
        actions=iter(['ping','back','ping','back','back'])
        def choose(*a,**kw):
            image,buttons=kw['painter'](u,'',[],0,None,None,None,False)
            seen.append((image.tobytes(),[key[1] for key,box in buttons[3:]]))
            return next(actions)
        with patch.object(vm,'_history',vm.PingHistory()),patch.object(vm,'permitted',return_value=True), \
                patch.object(vm,'ping_network',return_value='phone') as network,patch.object(vm,'choose_row',side_effect=choose), \
                patch.object(vm,'probe_list',side_effect=[{'times':dict(TIMES,auto={'ms':908,'http':530})},None]) as probe:
            for i in range(2):vm.pick(Mock(),Mock(),Mock(),u,DATA)
            network.return_value='guest'
            vm.pick(Mock(),Mock(),Mock(),u,DATA)
            self.assertEqual(probe.call_count,2)
        self.assertEqual(seen[1][1],['auto',IDS[1],IDS[0]])
        self.assertEqual(seen[1],seen[2])
        self.assertEqual(seen[0][0][:320*40*3],seen[1][0][:320*40*3])
        self.assertEqual(seen[2],seen[3])
        self.assertEqual(seen[0],seen[4])
        self.assertNotEqual(seen[0],seen[1])
    def test_network_switch_during_ping(self):
        history=vm.PingHistory()
        with patch.object(vm,'_history',history),patch.object(vm,'permitted',return_value=True), \
                patch.object(vm,'ping_network',side_effect=['phone','phone','home']), \
                patch.object(vm,'choose_row',side_effect=['ping','back']),patch.object(vm,'probe_list',return_value={'times':TIMES}):
            vm.pick(Mock(),Mock(),Mock(),u,DATA)
        self.assertFalse(history.samples)
    def test_partial_route(self):
        for label in ('lost','switch','failed'):
            for mask in (2,3):
                state=(label,'auto','fault',mask)
                self.assertEqual(lcd.route_text(state,('no','ok'),True)[0],'VPN · MCP')
                self.assertEqual(lcd.route_text(state,('no','ok'),False)[0],'Напрямую')
                self.assertNotIn('MCP',lcd.route_text(state,('no','no'),True)[0])
        self.assertEqual(lcd.route_text(('failed','auto','fault',1),('ok','no'),True)[0],'VPN · сайт')
        self.assertEqual(lcd.route_text(('vpn','auto','ok',3),('ok','ok'),True)[0],'Через VPN')
    def test_auto_order(self):
        nodes=['bad','good','other']
        seed=('phone',REV,4,1)
        self.assertEqual(b.auto_order(nodes,seed,'phone',REV,5),['good','bad','other'])
        for net,rev,now in [('home',REV,5),('phone','x',5),('phone',REV,124)]:
            self.assertIs(b.auto_order(nodes,seed,net,rev,now),nodes)
        self.assertEqual(nodes,['bad','good','other'])
    def test_candidate(self):
        for module in (pp,latency):
            self.assertEqual(Path(module.__file__).parent,C/'lib')
    def test_toolbar(self):
        im,buttons=vm.server_page(u,DATA)
        self.assertEqual([x[0] for x in buttons[:3]],['back','ping','renew'])
        self.assertEqual(im.size,(320,172))
        for index,(left,right) in enumerate([(0,50),(189,274),(274,320)]):
            region=im.crop((left,0,right,40)).convert('L').point(lambda i:255 if i>22 else 0)
            self.assertEqual(region.getbbox()[1::2],(2,39))
            focused=vm.server_page(u,DATA,focus=index)[0]
            box=ImageChops.difference(im,focused).getbbox()
            self.assertTrue(left<=box[0]<box[2]<=right and 0<=box[1]<box[3]<=40)
    def test_corners_and_dots(self):
        for size in [(316,129,17),(8,8,4)]:
            mask=t._smooth_rect(*size)
            self.assertGreater(len(mask.getcolors(256)),2)
            for axis in (Image.Transpose.FLIP_LEFT_RIGHT,Image.Transpose.FLIP_TOP_BOTTOM):
                self.assertIsNone(ImageChops.difference(mask,mask.transpose(axis)).getbbox())
        for state,text in [('ok','На связи'),('no','Нет связи')]:
            im=lcd.network_page(u,'iPhone','172.20.10.8',True,(state,state),3,settings=net_scope.OFF)[0]
            left,top,_,end=u.face(16,False).getbbox(text,anchor='rm')
            x=298+left-15
            def badge(y,top=top,end=end,im=im,x=x):
                cy=y-1+round((top+end)/2)
                return im.crop((x,cy-4,x+8,cy+4))
            self.assertEqual(badge(105).tobytes(),badge(148).tobytes())
            self.assertGreater(len(badge(105).getcolors(64)),2)
            self.assertIsNone(ImageChops.difference(badge(105),badge(105).transpose(Image.Transpose.ROTATE_180)).getbbox())
    def test_sort_stable_then_latency_and_auto(self):
        def rows(busy,ms):
            return [vm.server_page(u,DATA,offset,ms=ms,busy=busy)[1][-3:][j][0][1]
                    for offset,j in ((0,0),(0,1),(0,2),(1,2))]
        self.assertEqual(rows(True,TIMES),['auto',*IDS])
        self.assertEqual(rows(False,TIMES),['auto',IDS[1],IDS[0],IDS[2]])
        self.assertEqual(rows(False,{**TIMES,IDS[1]:dict(ms=1,http=530)}),['auto',IDS[0],IDS[1],IDS[2]])
        self.assertEqual(rows(False,dict.fromkeys(TIMES,20)),['auto',*IDS])
        a=vm.server_page(u,DATA,ms=TIMES)[0]
        z=vm.server_page(u,DATA,ms=dict(TIMES,auto=72))[0]
        delta=ImageChops.difference(a,z).getbbox()
        self.assertTrue(40<delta[1]<delta[3]<84 and delta[0]>200)
    def feed(self,items,cancel=False):
        nav=Controls()
        nav.read=Mock(return_value=([],['click'] if cancel else []))
        client,server=socket.socketpair()
        with client,server,patch.object(vm,'channel',return_value=contextlib.nullcontext(client)),patch.object(vm,'permitted',return_value=True):
            server.sendall(b''.join(json.dumps(z).encode()+b'\n' for z in items))
            server.shutdown(socket.SHUT_WR)
            return vm.probe_list(nav,Mock(),Mock(),u,DATA)
    def test_ui_progress_messages(self):
        records=[dict(id=k,ms=v) for k,v in TIMES.items()]
        self.assertEqual(self.feed([*records,dict(done=True)]),{'times':TIMES})
        self.assertIsNone(self.feed([],True))
        self.assertEqual(self.feed([dict(error='scope')]),dict(error='scope'))
        for invalid in [[dict(done=True)],records[1:]+[dict(done=True)],records+[records[0]],
                        [dict(id=IDS[0],ms=True)],[dict(id='unknown',ms=12)],[dict(id='auto',ms=5000)]]:
            self.assertEqual(self.feed(invalid),{'error':'offline'})
    def test_http_code_kept_separate_from_latency(self):
        entries=[dict(id=k,ms=v) for k,v in TIMES.items()]
        entries[0]['http']=530
        self.assertEqual(self.feed(entries+[dict(done=True)])['times']['auto'],dict(ms=70,http=530))
        for bad in (True,200,600,'403'):
            entries[0]['http']=bad
            self.assertEqual(self.feed(entries+[dict(done=True)]),dict(error='offline'))
    def test_probe_config_does_not_change_default(self):
        cfg=latency.settings({0:N[0],1:N[0]},{0:45000,1:45001},'fixture')
        self.assertEqual(len(cfg['inbounds']),2)
        for inbound in cfg['inbounds']:
            self.assertEqual((inbound['type'],inbound['listen']),('http','127.0.0.1'))
            self.assertTrue(inbound['users'])
        for rule in cfg['route']['rules'][:-1]:
            self.assertIn(rule['domain'],[['kvm.example.invalid'],[latency.CONTROL]])
            self.assertEqual(rule['domain'],[rule['override_address']])
            self.assertEqual(rule['port'],[443])
        self.assertEqual(cfg['route']['rules'][-1],dict(action='reject'))
        self.assertEqual([r['outbound'] for r in cfg['route']['rules'][:-1]],['node0','node0','node1','node1'])
        self.assertEqual(len(cfg['outbounds']),2)
    def test_no_public_addresses(self):
        out={}
        with patch.object(latency,'engine') as launch:
            latency.run(None,[dict(server='127.0.0.1'),dict(server='10.1.1.1')],lambda i,v:out.update({i:v}))
        launch.assert_not_called()
        self.assertEqual(out,{-1:None,0:None,1:None})

class Stream(ut.IsolatedAsyncioTestCase):
    def setUp(self):
        self.open=True
        self.policy=(True,{'wifi'})
        self.record=dict(DATA,nodes=N*3)
        self.msg=dict(action='ping',revision=REV)
        self.m=NS(permit=lambda:self.open,candidate=lambda:self.record)
        self.reader=NS(at_eof=lambda:False)
        self.writer=Mock(is_closing=lambda:False,drain=AsyncMock())
        self.proc=NS(stdin=Mock(drain=AsyncMock()),stdout=Mock(readline=AsyncMock(
            side_effect=[b'[1,12]',b'[0,80]',b'[2,null]',b'[-1,70]'])),wait=AsyncMock(return_value=0),returncode=0)
        self.launch=AsyncMock(return_value=self.proc)
        self.net=('stable',0,'wifi')
        self.mark=0
    async def execute(self):
        with patch.object(pp,'launch',self.launch),patch.object(net_scope,'read',lambda:self.policy):
            return await pp.execute(self.m,self.msg,self.reader,self.writer,lambda:self.net,lambda:self.mark)
    async def test_real_contract(self):
        self.assertEqual(await self.execute(),{'done':True})
        self.assertEqual(self.m.auto_seed[:2],(self.net,REV))
        self.assertEqual(self.m.auto_seed[-1],1)
        results=[json.loads(c.args[0]) for c in self.writer.write.call_args_list]
        self.assertEqual({r['id']:r['ms'] for r in results},TIMES)
        self.assertTrue(all(set(r)=={'id','ms'} for r in results))
        self.assertFalse(self.m.ping_busy)
    async def test_remembered_ping_order_keeps_ids(self):
        self.m.history=NS(groups=lambda *_:([2],[1,0]))
        self.record['nodes']=[dict(x,server_port=i+1) for i,x in enumerate(N*3)]
        self.assertEqual(await self.execute(),{'done':True})
        command=json.loads(self.proc.stdin.write.call_args.args[0])
        self.assertEqual([x['server_port'] for x in command['value']],[3,2,1])
        self.assertEqual(command['order'],[2,1,0])
        rows=[json.loads(c.args[0]) for c in self.writer.write.call_args_list]
        self.assertEqual({row['id']:row['ms'] for row in rows},{IDS[0]:None,IDS[1]:12,IDS[2]:80,'auto':70})
    async def test_error_faster_than_good_is_not_seed(self):
        self.proc.stdout.readline.side_effect=[b'[1,{"ms":3,"http":530}]',b'[0,95]',b'[2,null]',b'[-1,80]']
        self.assertEqual(await self.execute(),{'done':True})
        self.assertEqual(self.m.auto_seed[-1],0)
    async def test_verified_http_error(self):
        self.proc.stdout.readline.side_effect=[b'[1,{"ms":320,"http":530}]',b'[0,80]',b'[2,null]',b'[-1,70]']
        self.assertEqual(await self.execute(),{'done':True})
        self.assertEqual(json.loads(self.writer.write.call_args_list[0].args[0]),dict(id=IDS[1],ms=320,http=530))
        self.assertEqual(self.m.auto_seed[-1],0)
    async def test_unreachable_auto_does_not_authorize_seed(self):
        self.proc.stdout.readline.side_effect=[b'[1,{"ms":320,"http":530}]',b'[0,null]',b'[2,null]',b'[-1,null]']
        self.assertEqual(await self.execute(),{'done':True})
        self.assertIsNone(self.m.auto_seed)
    async def test_denied_or_off(self):
        for policy in [(False,{'wifi'}),(True,{'other'})]:
            self.policy=policy
            self.assertEqual(await self.execute(),{'error':'scope'})
        self.open=False
        self.assertEqual(await self.execute(),{'error':'locked'})
        self.launch.assert_not_awaited()
    async def test_reject_arbitrary_target_and_stale(self):
        self.msg['target']='injected'
        self.assertEqual(await self.execute(),{'error':'invalid'})
        self.msg=dict(action='ping',revision='a'*32)
        self.assertEqual(await self.execute(),{'error':'stale'})
        self.launch.assert_not_awaited()
    async def test_cancel_on_boundary(self):
        def network_changed(*args):self.mark+=1
        self.writer.write.side_effect=network_changed
        self.assertEqual(await self.execute(),{'error':'stale'})
        self.assertEqual(self.writer.write.call_count,1)
        self.proc.wait.assert_awaited()
        self.assertFalse(self.m.ping_busy)
    async def test_cancel_on_usr(self):
        def blocked(*args):self.open=False
        self.writer.write.side_effect=blocked
        self.assertEqual(await self.execute(),{'error':'stale'})
        self.assertEqual(self.writer.write.call_count,1)
        self.proc.wait.assert_awaited()
    async def test_cancel_on_back(self):
        self.reader.at_eof=Mock(side_effect=[False,False,True])
        self.assertEqual(await self.execute(),{'error':'stale'})
        self.proc.wait.assert_awaited()
        self.writer.write.assert_not_called()
    async def test_malformed_result(self):
        self.proc.stdout.readline.side_effect=[b'[0,42]',b'[0,17]']
        self.assertEqual(await self.execute(),{'error':'server'})
        self.assertEqual(self.writer.write.call_count,1)

