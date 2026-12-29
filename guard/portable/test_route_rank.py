"""Replay the route selection with the staged broker, no Internet or real accounts."""
from concurrent.futures import Future
from test_r25 import ut,temp,b,p,N,NS,C,Path,patch,Mock,AsyncMock
import route_rank as r
import panel_ping as pp

PHONE='f'*64
HOME='a'*64
IDS=[str(x)*24 for x in range(1,8)]
ROWS=[dict(id=x) for x in IDS]

class Routing(ut.TestCase):
    def setUp(self):
        self.assertEqual(Path(r.__file__),C/'lib/route_rank.py')
        self.path=temp(self)/'rank'
        self.history=r.History(self.path)
        self.d=dict(nodes=[dict(N[0],server_port=3000+j) for j in range(len(IDS))],
                    servers=ROWS,mode='auto',selection='auto',revision='a'*32)
        self.permitted=True
        self.policy=(True,{PHONE})
        self.net=(b'lease',0,PHONE)
        self.manager=NS(permit=lambda:self.permitted,candidate=lambda:self.d)
        self.t=NS(active=set(),process=None,signature=None,ready=lambda:True)
        self.measurements={i:(i+1)*20 for i in range(len(IDS))}
        self.live=(True,False)
        self.direct=(True,True)
        self.batches=[]
        self.routed=[]
        self.auto_complete=True
        self.t.stop=self.stop
        self.t.reconcile=self.reconcile
        self.loop=b.Loop(self.manager,self.t,self.send,lambda:self.net,lambda _:self.live,
                         lambda:self.policy,history=self.history,submit=self.submit)
        for item in (patch.object(b,'boundary',return_value=0),patch('registration.registered_since',return_value=True)):
            item.start();self.addCleanup(item.stop)
    def send(self,job,nodes=None):
        if job=='probe':return self.direct
        self.assertEqual(job,'pin')
        return nodes
    def stop(self):
        self.t.active=set()
        self.t.signature=None
    def reconcile(self,want,signature,build):
        if not want:return self.stop()
        if signature!=self.t.signature:
            cfg=build()
            self.assertEqual(len(cfg['outbounds']),1)
            self.assertEqual(cfg['route']['final'],'n0')
            self.routed.append(cfg['outbounds'][0]['server_port']-3000)
        self.t.signature=signature
        self.t.active=set(want)
    def submit(self,nodes,indices,allowed):
        self.assertTrue(allowed())
        self.batches.append(indices)
        self.job=Future()
        if self.auto_complete:self.job.set_result({i:self.measurements[i] for i in indices})
        return self.job
    def remember(self,i,mask=(0,1)):
        self.history.record(PHONE,IDS[i],set(mask),lambda:True)
    def tick(self,*times):
        for now in times:result=self.loop.tick(now)
        return result
    def test_known_first_fresh_proof_required(self):
        self.remember(4)
        self.tick(0,5,8)
        self.assertEqual(self.batches,[[4]])
        self.assertEqual(self.routed,[4])
        self.assertEqual(self.t.active,{1})
        self.live=(True,True)
        self.assertEqual(self.tick(11)[2],'wait')
        self.assertEqual(self.tick(14,32,55),('vpn','auto','ok'))
        self.assertEqual(self.routed,[4])
        self.assertEqual(self.batches,[[4],[4]])
    def test_bad_origin_after_activation_is_not_learned(self):
        self.tick(0,5,8)
        self.measurements[0]='origin-down'
        self.live=True,True
        self.tick(11,14,18,22,26,30)
        self.assertFalse(self.history.rows)
        self.assertEqual(self.routed,[0,1])
    def test_lost_control_between_samples(self):
        self.tick(0,5,8)
        self.live=True,True
        self.tick(11)
        self.live=True,False
        self.tick(14)
        self.assertFalse(self.history.rows)
        self.assertIsNone(self.loop.search.verify)
    def test_one_network_never_seeds_another(self):
        self.remember(5)
        self.net=(b'new-lease',0,HOME)
        self.policy=(True,{HOME})
        self.tick(0,5,8)
        self.assertEqual(self.batches[0],[0,1,2])
    def test_fast_web_failure_does_not_replace_mcp_proof(self):
        self.live=False,True
        self.tick(0,5,8,11,14,35)
        self.assertEqual(self.routed,[0])
        self.assertFalse(self.history.rows)
        self.assertEqual(self.t.active,{0})
    def test_no_tls_only_success(self):
        self.tick(0,5,8,11,14)
        self.assertFalse(self.history.rows)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.routed,[0])
        self.tick(32)
        self.assertEqual(self.batches[-1],[1,2])
        self.tick(33)
        self.assertEqual(self.routed,[0,1])
        self.live=(True,True)
        self.tick(36,39)
        self.assertEqual(r.History(self.path).rows,{PHONE:[[IDS[1],2]]})
    def test_expired_runner_up_remeasured_after_outage(self):
        self.remember(4);self.remember(5)
        self.tick(0,5,8)
        self.live=True,True
        self.tick(11,14,1000)
        self.live=True,False
        self.measurements[5]=None
        self.tick(1001,1004,1007,1010,1013)
        self.assertEqual(self.batches,[[5,4],[4],[5],[0,1,2]])
        self.assertEqual(self.routed,[4,0])
    def test_unreachable_known_then_others(self):
        self.remember(5)
        self.remember(6)
        self.measurements[5]=None
        self.measurements[6]=None
        self.tick(0,5,8,11)
        self.assertEqual(self.batches,[[6,5],[0,1,2]])
        self.assertEqual(self.routed,[0])
    def test_known_actual_failure_then_others(self):
        self.remember(5)
        self.tick(0,5,8,12,16,32,35)
        self.assertEqual(self.batches,[[5],[0,1,2]])
        self.assertEqual(self.routed,[5,0])
    def test_lowest_fresh_latency_in_known_group(self):
        self.remember(4);self.remember(5)
        self.tick(0,5,8)
        self.assertEqual(self.routed,[4])
        self.assertNotIn(0,self.batches[0])
    def test_site_error_cannot_win_latency(self):
        self.measurements[0]='origin-down'
        self.tick(0,5,8)
        self.assertEqual(self.routed,[1])
    def test_direct_is_healthy(self):
        self.live=(True,True)
        self.tick(0,5,8,30)
        self.assertFalse(self.batches or self.routed)
    def test_unknown_does_not_trigger(self):
        self.direct=(True,None)
        self.tick(0,5,8,33)
        self.assertFalse(self.batches or self.routed)
    def test_reorder_restart_and_subscription_change(self):
        self.remember(1)
        history=r.History(self.path)
        self.assertEqual(history.groups(PHONE,list(reversed(ROWS)),{1})[0],[5])
        self.assertEqual(history.groups(HOME,ROWS,{1})[0],[])
        self.assertEqual(history.groups(PHONE,ROWS[2:],{1})[0],[])
        self.assertNotIn('server',self.path.read_text())
    def test_scope_keeps_proof_separate(self):
        self.remember(2,[1])
        self.assertEqual(self.history.groups(PHONE,ROWS,{1})[0],[2])
        self.assertEqual(self.history.groups(PHONE,ROWS,{0,1})[0],[])
    def test_revoke_cancels(self):
        self.auto_complete=False
        self.tick(0,5)
        self.permitted=False
        self.tick(6)
        self.assertTrue(self.job.cancelled())
        self.assertFalse(self.routed)
    def test_change_during_probe(self):
        self.auto_complete=False
        self.tick(0,5)
        self.net=(b'new-lease',0,HOME)
        self.tick(6)
        self.assertTrue(self.job.cancelled())
        self.assertFalse(self.t.active)
    def test_disable_and_manual(self):
        self.d['selection']=IDS[5]
        self.direct=(True,False)
        self.tick(0,5,9)
        self.assertFalse(self.batches)
        self.assertEqual(self.routed,[5])
        self.policy=(False,{PHONE})
        self.tick(12)
        self.assertFalse(self.t.active)
    def test_no_spinning(self):
        self.measurements=dict.fromkeys(range(len(IDS)))
        self.tick(0,5,8,11,14,20,33,45)
        self.assertEqual(len(self.batches),3)
        self.assertFalse(self.t.active)
        self.tick(60)
        self.assertEqual(len(self.batches),4)
    def test_no_unauthorized_writes(self):
        self.history.record(PHONE,IDS[1],{1},lambda:False)
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b'broken')
        self.assertEqual(r.History(self.path).rows,{})
    def test_history_cannot_close_a_healthy_channel(self):
        self.tick(0,5,8)
        self.live=True,True
        with patch.object(r,'durable',side_effect=OSError()):
            self.assertEqual(self.tick(11,14)[2],'ok')
        self.assertTrue(self.t.active)
    def test_old_health_cannot_certify_new_route(self):
        self.d['mode']='always'
        self.live=True,True
        with patch('registration.registered_since',return_value=False):
            self.tick(0,4,8,12)
            self.assertFalse(self.history.rows)
        self.tick(15,18)
        self.assertEqual(self.history.rows[PHONE],[[IDS[0],3]])
    def test_require_two_distinct_successes(self):
        self.tick(0,5,8)
        first=self.loop.since
        self.live=True,True
        with patch.object(b.time,'time',return_value=first+4):
            self.tick(11)
        self.loop.hc=lambda since:(True,since<first+4)
        self.assertEqual(self.tick(14,17,20)[2],'wait')
        self.assertFalse(self.history.rows)
        self.loop.hc=lambda since:(True,True)
        self.assertEqual(self.tick(23)[2],'ok')
        self.assertEqual(self.history.rows[PHONE],[[IDS[0],2]])
    def test_live_evidence_fails_closed(self):
        c=NS(sample=lambda t:('ok','ok'),local=Mock(return_value='unknown'))
        self.assertEqual(b.client_health(c,45),('ok','unknown'))
        c.local.assert_called_once_with('mcp',45,True)
        c.local.return_value='ok'
        self.assertEqual(b.client_health(c,48),('ok','ok'))
        c.local.side_effect=TimeoutError()
        self.assertEqual(b.client_health(c,48),('ok','unknown'))
    def test_origin_requires_live_html(self):
        def good(status=200,cache='DYNAMIC',age=None,mime='text/html'):
            h={'CF-Cache-Status':cache,'Age':age,'Content-Type':mime}
            return b.uncached_origin(NS(status=status,getheader=h.get))
        self.assertTrue(good())
        self.assertTrue(good(cache='BYPASS',mime='text/html; charset=UTF-8'))
        for code in (301,401,403,421,502,530):self.assertFalse(good(status=code))
        for cache in ('','HIT','STALE','EXPIRED'):self.assertFalse(good(cache=cache))
        self.assertFalse(good(age='0'))
        self.assertFalse(good(mime='application/json'))
    def test_inherited_registration_only(self):
        with patch.object(b,'boundary',return_value=9),patch('registration.registered_since',return_value=False),patch.object(b.time,'monotonic_ns',return_value=100_000_000_000):
            self.loop.epoch=self.loop.inherited=self.loop.pending=9
            self.loop.send=Mock(return_value=True)
            self.live=True,True
            self.assertEqual(self.tick(0),('direct','auto','ok'))
            self.loop.send.assert_called_once_with('direct-site')
            self.net=(b'new-lease',9,PHONE)
            self.assertNotEqual(self.tick(2)[2],'ok')
            self.loop.send.assert_called_once()
    def test_inherited_registration_guards(self):
        self.loop.eligible=True
        self.loop.inherited=self.loop.pending=7
        self.loop.send=Mock(return_value=True)
        def ready():return self.loop.inherited_site(self.net,self.policy,7,100)
        with patch.object(b.time,'monotonic_ns',return_value=10_000_000_000):
            self.assertFalse(ready())
        with patch.object(b.time,'monotonic_ns',return_value=100_000_000_000):
            self.t.active={0}
            self.assertFalse(ready())
            self.t.active=set()
            self.permitted=False
            self.assertFalse(ready())
            self.loop.send.assert_not_called()
            self.permitted=True
            self.assertFalse(ready())  # different current boundary
            self.loop.retry_site=0
            with patch.object(b,'boundary',return_value=7):
                self.loop.send=Mock(side_effect=TimeoutError)
                self.assertFalse(ready())
                self.assertFalse(ready())
                self.loop.send.assert_called_once()
    def test_ping_not_application_ready(self):
        import latency as l
        for code in ('H403','H401','H429','H502','tls-time','cert1','P403'):
            self.assertIsNone(l.path_cost((105,'H200',105),(None,code,96)))
        self.measurements={i:l.path_cost((105,'H200',105),(None,'H421',96)) for i in self.measurements}
        self.assertNotEqual(self.tick(0,5,8,12,16,20,24)[2],'ok')
        self.assertFalse(self.history.rows)
    def test_preserve_ordinals(self):
        import latency as l
        nodes=[dict(server='10.1.1.2'),dict(server='127.0.0.1')]
        for order in [[0,0],[1],[2,1],[0,True]]:
            with self.assertRaises(ValueError):l.run(None,nodes,Mock(),order=order)
        rows={}
        l.run(None,nodes,Mock(),order=[1,0],detail=rows.update)
        self.assertEqual(set(rows),{1,0})

class Workers(ut.IsolatedAsyncioTestCase):
    async def test_cancel_before_start(self):
        with patch.object(pp,'launch',AsyncMock()) as start:
            self.assertEqual(await pp.qualify(N,[0],lambda:False),{})
            start.assert_not_called()
    async def test_bad_reply(self):
        for raw in (b'[1,1]',b'[0,true]',b'[0,40]\n[0,50]',b'[0,9900]'):
            proc=NS(returncode=0,communicate=AsyncMock(return_value=(raw,None)),wait=AsyncMock())
            with patch.object(pp,'launch',AsyncMock(return_value=proc)):
                self.assertEqual(await pp.qualify(N,[0],lambda:True),{})
    async def test_worker_mapping(self):
        raw=b'[1,{"ms":3,"http":530}]\n[0,99]'
        proc=NS(returncode=0,communicate=AsyncMock(return_value=(raw,None)),wait=AsyncMock())
        with patch.object(pp,'launch',AsyncMock(return_value=proc)):
            self.assertEqual(await pp.qualify(N*6,[5,1],lambda:True),{5:99,1:'origin-down'})
