from test_r25 import ut,NS,g,auth,vg,p,b,tr,sub,sys,C,os,temp,socket,struct,patch,Mock,AsyncMock,secrets,base64,json,time,URL,NODE,N
class Guard(ut.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        from pathlib import Path
        db=tempfile.TemporaryDirectory()
        cls.addClassCleanup(db.cleanup)
        home=Path(db.name).resolve()
        if os.name=='nt':
            # Test only POSIX directory and UID checks are simulated on this Windows temp directory.
            st=Path.stat
            def stats(path,*a,**k):
                info=st(path,*a,**k)
                return NS(st_mode=0o40700) if path==home else info
            with patch.object(Path,'stat',stats),patch.object(os,'geteuid',return_value=0,create=True),patch.object(os,'fchmod',create=True):
                cls.store=auth.AuthStore(home/'db')
        else:cls.store=auth.AuthStore(home/'db')
        cls.secret=auth.generate_totp_secret()
        cls.owner=cls.store.create_user('testowner',secrets.token_urlsafe(27),cls.secret,role='owner')
    async def asyncSetUp(self):
        async def authenticate(fn,*args):return fn(*args)
        gw=NS(config=NS(auth_timeout=15,idle_seconds=500,session_seconds=1000),
            auth=self.store,authenticate=authenticate,owns=lambda _:True,lcd_event=Mock())
        self.ch=g.Channel(gw,AsyncMock(),'mock')
        self.ch.authorized_at=self.ch.last_activity=time.monotonic()
        self.ch.principal=self.owner
        self.manager=p.Manager(p.Vault(temp(self)/'sealed',secrets.token_bytes(32)),lambda _:True,lambda:True,lambda _:NODE.encode())
        self.log=[]
        async def rpc(req):
            self.log.append(set(req))
            return dict(self.manager.apply(req),url=URL,key='not-for-client')
        ctx=patch.object(vg,'contact',side_effect=rpc)
        self.rpc=ctx.start()
        self.addCleanup(ctx.stop)
    async def request(self,data=None,**change):
        raw=data if type(data)==bytes else json.dumps(data).encode() if data else b''
        packet=dict(path='/guard/portable',id=1,headers={},method='POST' if data else 'GET',body=base64.b64encode(raw).decode())
        await self.ch.request(dict(packet,**change))
        response=self.ch.socket.send_json.await_args.args[0]
        self.assertIn('no-store',response['headers']['Cache-Control'])
        result=base64.b64decode(response['body'])
        self.assertNotIn(URL.encode(),result)
        self.assertNotIn(b'not-for-client',result)
        return json.loads(result)['data']
    async def test_owner(self):
        data=await self.request()
        self.assertEqual(set(data),{'revision','count','mode','route'})
        req=dict(action='import',mode='auto',code=auth.totp_code(self.secret),url=URL,revision=data['revision'])
        result=await self.request(req)
        self.assertEqual(result['count'],1)
        self.assertNotIn('code',self.log[-1])
        self.assertEqual(await self.request(dict(req,revision=result['revision'])),{'error':'auth'})
        self.ch.gateway.lcd_event.assert_called_once()
        self.assertEqual(len(self.log),2)
    async def test_guest(self):
        self.ch.principal=NS(role='guest')
        with self.assertRaises(g.ProtocolError):await self.request()
        self.rpc.assert_not_awaited()
    async def test_restricted(self):
        for name,value in [('closing',True),('waiting_guest','user'),('visit_end',time.monotonic()+500),
                           ('last_activity',-1e9),('operations',{1:True}),('principal',None)]:
            with patch.object(self.ch,name,value),self.assertRaises(g.ProtocolError):await self.request()
        with patch.object(self.ch,'files_only',True,create=True),patch.object(self.ch,'storage_denied',new_callable=AsyncMock) as denied:
            await self.ch.request(dict(path='/guard/portable',id=1,headers={},method='GET'))
            denied.assert_awaited_once()
        self.rpc.assert_not_awaited()
    async def test_revoked(self):
        with patch.object(self.store,'is_current',return_value=False),self.assertRaises(g.ProtocolError):await self.request()
        self.rpc.assert_not_awaited()
    async def test_reject(self):
        for data in (b'{"code":"1","code":"2"}',b'{"action":"read"}',{'action':'import','mode':'auto','url':URL},b'{',b'@'*4097):
            with self.assertRaises(g.ProtocolError):await self.request(data)
        for kwargs in (dict(stream=True),dict(method='DELETE'),dict(path='/guard/portable?read=1')):
            with self.assertRaises(g.ProtocolError):await self.request(**kwargs)
        self.rpc.assert_not_awaited()
    async def test_offline(self):
        self.rpc.side_effect=TimeoutError(URL)
        self.assertEqual(await self.request(),{'error':'offline'})
    async def test_peer(self):
        s=Mock()
        s.getsockopt.return_value=struct.pack('3i',100,110,120)
        with patch.object(socket,'SO_PEERCRED',17,create=True):
            self.assertTrue(b.peer_ok(s,110))
            self.assertFalse(b.peer_ok(s,120))
            self.assertFalse(b.peer_ok(s,0))
class Routes(ut.TestCase):
    def setUp(self):
        self.open=True
        self.policy=p.RoutePolicy()
        self.calls=[]
        self.k=tr.Kernel(lambda name:101 if name==tr.SCOPE[0][0] else 102,lambda:self.open,lambda *a:self.calls.append(a),lambda:True)
        mock=patch.object(socket,'getaddrinfo',return_value=[(0,0,0,0,('93.184.216.34',443))])
        mock.start();self.addCleanup(mock.stop)
    def d(self,t,hc=(False,True),direct=(False,True),active=(),mode='auto',net='A'):
        return self.policy.decide(t,net,mode,hc,direct,set(active),self.open)
    def test_channels(self):
        for i in [0,1]:
            self.policy=p.RoutePolicy()
            pair=(i!=0,i!=1)
            self.assertEqual(self.d(0,pair,pair),(set(),'probe','wait'))
            self.assertEqual(self.d(5,pair,pair),({i},'switch','wait'))
            for n in [10,17,18]:
                self.assertEqual(self.d(n,(True,True),(True,True),[i]),({i},'vpn','ok'))
            self.assertEqual(self.d(29,(True,True),(True,True),[i]),(set(),'probe','wait'))
            self.assertEqual(self.d(35,(True,True)),(set(),'direct','ok'))
    def test_direct_timing(self):
        self.assertEqual(self.d(0,(True,True))[2],'ok')
        self.assertEqual(self.d(120)[0],set())
        self.assertEqual(self.d(123)[0],set())
        self.assertEqual(self.d(124)[0],{0})
    def test_hotspot_web_backoff_does_not_remove_mcp(self):
        self.d(0,(False,False),(False,False))
        self.assertEqual(self.d(5,(False,False),(False,False))[0],{0,1})
        for n in (10,15,20,29,60,94):
            route,name,flag=self.d(n,(False,True),(False,False),[0,1])
            self.assertEqual(route,{0,1})
            self.assertNotEqual(flag,'ok')
        self.assertEqual(self.d(95,(False,True),(False,False),[0,1])[0],{1})
        self.assertEqual(self.d(96,(False,True),(False,False),[1])[2],'fault')
        self.assertEqual(self.d(97,(True,True),(False,False),[1])[2],'ok')
    def test_web_grace_never_keeps_excluded_network(self):
        self.d(0)
        self.d(5)
        self.assertEqual(self.d(38,active=[0],mode='off')[0],set())
        self.assertEqual(self.d(39,active=[0],net='home')[0],set())
        self.open=False
        self.assertEqual(self.d(40,active=[0])[0],set())
    def test_home_and_hotspot(self):
        self.assertEqual(self.d(0,(True,True),net='home'),(set(),'direct','ok'))
        self.assertEqual(self.d(30,(False,False),(False,False),net='phone'),(set(),'probe','wait'))
        self.assertEqual(self.d(36,(False,False),(False,False),net='phone'),({0,1},'switch','wait'))
        self.assertEqual(self.d(44,(True,True),(False,False),[0,1],net='phone'),({0,1},'vpn','ok'))
        self.assertEqual(self.d(55,(True,True),(True,True),[0,1],net='home'),(set(),'probe','wait'))
        self.assertEqual(self.d(58,(True,True),(True,True),net='home'),(set(),'direct','ok'))
    def test_badge(self):
        self.assertEqual(self.d(0,mode='off')[-1],'wait')
        self.assertEqual(self.d(29,mode='off')[-1],'wait')
        self.assertEqual(self.d(30,mode='off')[-1],'fault')
        self.assertEqual(self.d(31,mode='off',net='B')[-1],'wait')
        self.assertEqual(self.d(32,(True,True),mode='off',net='B')[-1],'ok')
        self.assertEqual(self.d(33,net=None)[-1],'wait')
        self.assertEqual(self.d(64,net=None)[-1],'fault')
        self.assertEqual(self.d(65,(None,True))[-1],'wait')
    def test_unknown(self):
        for n in (1,9,30,45):
            self.assertEqual(self.d(n,direct=(None,None))[0],set())
            self.assertEqual(self.d(n,hc=(None,None))[0],set())
    def test_isolation(self):
        self.assertEqual(self.d(0,mode='always')[0],{0,1})
        self.open=False
        self.assertEqual(self.d(4,active=[0,1],mode='always'),(set(),'unknown','wait'))
        with self.assertRaises(RuntimeError):self.k.activate({0})
        self.assertFalse(self.calls)
    def test_narrow_scope(self):
        self.k.activate({0,1})
        self.assertEqual(len(self.calls),6)
        for cmd in self.calls:
            self.assertNotIn('default',cmd)
            self.assertNotIn('0.0.0.0/0',cmd)
            if cmd[0]=='rule':
                self.assertIn('uidrange',cmd)
                self.assertEqual(cmd[cmd.index('dport')+1],'443' if '102-102' in cmd else '7844')
        self.k.clear()
        self.assertEqual(self.calls[6:],[(c[0],'del',*c[2:]) for c in reversed(self.calls[:6])])
    def test_abort(self):
        def execute(*cmd):
            self.calls.append(cmd)
            if len(self.calls)==2:self.open=False
        self.k.execute=execute
        with self.assertRaises(RuntimeError):self.k.activate({0})
        self.assertEqual([x[1] for x in self.calls],['add','add','del','del'])
        self.assertFalse(self.k.undo)
    def test_reconcile(self):
        running=[]
        def start(cfg):
            if cfg=='bad':raise RuntimeError('test')
            proc=Mock()
            proc.poll.return_value=None
            proc.terminate.side_effect=running.clear
            running.append(proc)
            return proc
        t=tr.Tunnel(self.k,start,lambda:self.open,lambda:bool(running))
        t.reconcile({0},'a',lambda:'working')
        t.reconcile({0},'a',lambda:self.fail('unexpected restart'))
        with self.assertRaises(RuntimeError):t.reconcile({0},'b',lambda:'bad')
        self.assertEqual((t.signature,t.active),('a',{0}))
        self.open=False
        t.reconcile({0},'c',lambda:self.fail('unexpected build'))
        self.assertFalse(t.active or running or self.k.undo)
    def test_recorded_channel_transitions_one_process(self):
        start=Mock(return_value=Mock(poll=lambda:None))
        t=tr.Tunnel(self.k,start,lambda:self.open,lambda:True if start.called else False)
        build=Mock(return_value='verified')
        for target in ({0},{0,1},{1}):
            t.reconcile(target,'same',build)
            self.assertEqual(t.active,target)
            self.assertTrue(t.ready())
        self.assertEqual(start.call_count,1)
        self.assertEqual(build.call_count,1)
        self.assertFalse(any(c[0:2]==('rule','del') and '443' in c for c in self.calls))
        self.assertEqual(len([c for c in self.calls if c[:2]==('rule','add')]),3)
        t.reconcile(set(),'same',build)
        self.assertFalse(t.active or self.k.undo)
        start.return_value.terminate.assert_called_once()
    def test_channel_change_failure_stops_and_clears(self):
        start=Mock(return_value=Mock(poll=lambda:None))
        t=tr.Tunnel(self.k,start,lambda:self.open,lambda:start.called)
        t.reconcile({0},'same',lambda:'verified')
        def fail(*cmd):
            if cmd[:2]==('rule','add'):raise OSError()
        self.k.execute=fail
        with self.assertRaises(OSError):t.reconcile({0,1},'same',lambda:self.fail('unexpected restart'))
        self.assertFalse(t.active or self.k.undo)
        start.return_value.terminate.assert_called_once()
    def test_channel_loop(self):
        m=NS(candidate=lambda:record,permit=lambda:self.open)
        record=dict(nodes=N,mode='auto',revision='a')
        t=Mock(active=set(),ready=lambda:True)
        def move(wanted,rev,build):
            if wanted:self.assertEqual(build(),p.config(N))
            t.active=set(wanted)
        t.reconcile.side_effect=move
        t.stop.side_effect=lambda:t.active.clear()
        probe=lambda job,*v: (False,True) if job=='probe' else N
        with patch.object(b,'boundary',return_value=0):
            loop=b.Loop(m,t,probe,lambda:('x',0,'phone'),lambda _:(bool(t.active),True),lambda:(True,{'phone'}))
            self.assertEqual(loop.tick(1),('probe','auto','wait'))
            self.assertEqual(loop.tick(8),('switch','auto','wait'))
            self.assertEqual(loop.tick(13),('vpn','auto','ok'))
            self.open=False
            self.assertEqual(loop.tick(14),('unknown','off','wait'))
        self.assertFalse(t.active)

