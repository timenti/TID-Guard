"""Deterministic timing, policy boundaries and fresh client evidence."""
from test_route_rank import ut,b,r,patch,Mock,PHONE,HOME,IDS
import test_route_rank as fixtures
from datetime import datetime,timezone
import wifi_check as w

class Reconnect(ut.TestCase):
    def setUp(self):
        self.x=fixtures.Routing()
        self.x.setUp()
        self.addCleanup(self.x.doCleanups)
        self.x.remember(4, [1])
    def test_prep_is_not_activation(self):
        x=self.x
        x.tick(0)
        self.assertEqual(x.batches,[[4]])
        self.assertFalse(x.routed)
        x.tick(2,3.8)
        self.assertFalse(x.routed)
        x.tick(4.1)
        self.assertEqual(x.routed,[4])
        self.assertFalse(x.loop.search.confirmed)
    def test_transient_direct_failure(self):
        x=self.x
        x.auto_complete=False
        x.tick(0)
        x.live=(True,True)
        x.tick(1)
        self.assertTrue(x.job.cancelled())
        self.assertFalse(x.routed)
    def test_stop_precheck_on_revoke(self):
        x=self.x
        x.auto_complete=False
        x.tick(0)
        x.policy=(False,{PHONE})
        x.tick(5)
        self.assertTrue(x.job.cancelled())
        self.assertFalse(x.routed)
    def test_healthy_web_no_wan_probe_while_confirming(self):
        x=self.x
        x.tick(0,5)
        x.loop.send=Mock(side_effect=x.send)
        x.live=True,True
        self.assertEqual(x.tick(6,7)[2],'wait')
        self.assertEqual(x.tick(9)[2],'ok')
        x.loop.send.assert_not_called()
        x.tick(20)
        x.loop.send.assert_called_once_with('probe')
    def test_sample_does_not_certify_twice(self):
        x=self.x
        x.tick(0,5)
        x.loop.hc=b.health
        with patch.object(b,'observation',return_value=((True,True),0,False)) as obs:
            self.assertEqual(x.tick(6,11,15)[2],'wait')
            self.assertIsNotNone(obs.call_args.args[1])
            self.assertFalse(x.loop.search.confirmed)
            obs.return_value=((True,True),0,True)
            self.assertEqual(x.tick(16)[2],'ok')
    def test_candidate_remains_until_successor_is_ready(self):
        x=self.x
        x.tick(0,5,7,9)
        x.auto_complete=False
        x.tick(30)
        self.assertEqual(x.t.active,{1})
        self.assertIsNone(x.loop.search.current)
        x.job.set_result({0:67})
        x.tick(31)
        self.assertEqual(x.routed,[4,0])
    def test_exhaustion_removes_failed_route(self):
        x=self.x
        x.tick(0,5,8,11)
        x.measurements=dict.fromkeys(range(len(IDS)))
        x.tick(30,31,32)
        self.assertFalse(x.t.active)
    def test_two_distinct_failures_allow_shorter_trial(self):
        for failures,expected in [([1,1,1],'checking'),([0,0,0],'checking'),([1,2,2],'failed')]:
            s=r.Round((),([],[]))
            s.trial=0
            for t,stamp in zip([1,5,10],failures):
                result=s.observe(t,(True,False),{1},None,stamp)
            self.assertEqual(result,expected)
    def test_no_fast_drop_of_established_or_shared(self):
        for established,channels,live in [(True,{1},(True,False)),(False,{0,1},(False,False)),(False,{1},(None,False))]:
            s=r.Round((),([],[]))
            s.confirmed=established
            s.trial=0
            for t in (1,5,10):
                self.assertEqual(s.observe(t,live,channels,None,t),'checking')
    def test_only_new_failures(self):
        for t in (70,89,90,93,105):
            details=dict(last_attempt=datetime.fromtimestamp(t,timezone.utc).isoformat(),consecutive_failures=1)
            body=dict(component='control-plane',status='error',details=details)
            self.assertEqual(w.failure_time(body,90,100),93 if t==93 else 0)
            details['consecutive_failures']=0
            self.assertEqual(w.failure_time(body,90,100),0)
    def test_new_reader(self):
        with patch.object(w,'local',side_effect=['ok','unknown']):
            self.assertEqual(w.client_snapshot(80,90),['ok','unknown',0,False])
        with patch.object(b,'child',return_value=['ok','ok',0,True]):
            self.assertEqual(b.observation(80,90),((True,True),0,True))
        with patch.object(b,'child',return_value=['ok','ok',0,1]):
            with self.assertRaises(ValueError):b.observation(80,90)
    def test_new_exit_gets_its_own_clock(self):
        x=self.x
        x.remember(5,[1])
        x.tick(0,5,8,11,30,31)
        self.assertEqual(x.routed,[4,5])
        self.assertEqual(x.loop.policy.entered[1],31)
        self.assertEqual(x.loop.policy.drops[1],0)
        self.assertEqual(x.tick(32,34,36),('switch','auto','wait'))
        x.live=(True,True)
        self.assertEqual(x.tick(37,40),('vpn','auto','ok'))
    def test_fault_still_reported_on_exhaustion(self):
        x=self.x
        x.tick(0,5,8,11)
        x.measurements=dict.fromkeys(range(len(IDS)))
        self.assertEqual(x.tick(30,31,32),('failed','auto','fault'))
    def test_direct_check_deadline(self):
        x=self.x
        result=x.tick(1)
        for at,remaining in [(2,3),(4.5,.5),(6,0)]:
            with patch.object(b.time,'monotonic',return_value=at):
                self.assertEqual(x.loop.wait_interval(result),remaining)
    def test_exact_timestamp_cannot_reconfirm(self):
        body=dict(component='control-plane',status='ok',details=dict(
            last_success=datetime.fromtimestamp(60,timezone.utc).isoformat(),consecutive_failures=0))
        self.assertEqual(w.evidence_status(body,61,60),'unknown')
        self.assertEqual(w.evidence_status(body,61,59),'ok')
    def test_only_latest_same_network_proof_can_be_preferred(self):
        x=self.x
        first=x.history.path.stat().st_mtime
        def find(age,epoch=1000000,net=PHONE,channels={1}):
            return x.history.recent(net,x.d['servers'],channels,first+age,5000,epoch)
        self.assertEqual(find(150),4)
        for value in (find(-2),find(1801),find(150,0),find(150,4999000000),
                      find(150,net=HOME),find(150,channels={0})):
            self.assertIsNone(value)
        x.history.record(HOME,IDS[1],{1},lambda:True)
        self.assertIsNone(find(150))
    def test_reconnect_prefers_proven_member_once_only(self):
        x=self.x
        x.remember(5,[1])
        net=(b'lease',1000000,PHONE)
        key=(net,x.d['revision'],1000000,frozenset({1}))
        x.loop.resume_epoch=1000000
        groups=x.history.groups(PHONE,x.d['servers'],{1})
        def invoke():
            search=x.loop.new_round(key,groups,x.d,10)
            self.assertIsNone(search.next(10,lambda batch:x.submit([],batch,lambda:True)))
            return search.next(11,None)
        self.assertEqual(invoke(),5)
        self.assertEqual(invoke(),4)
        for stale in (None,0,'origin-down',3501):
            x.loop.resume_epoch=1000000
            x.measurements[5]=stale
            self.assertEqual(invoke(),4)
    def test_no_preference_after_startup_or_change(self):
        x=self.x
        x.loop.resume_epoch=1000000
        x.loop.resume_until=90
        for at,epoch in ((91,1000000),(10,2000000)):
            net=(b'lease',epoch,PHONE)
            key=(net,x.d['revision'],epoch,frozenset({1}))
            x.loop.resume_epoch=1000000
            self.assertIsNone(x.loop.new_round(key,([4],[]),x.d,at).resume)
    def test_return_during_next_pin_needs_two_fresh_successes(self):
        x=self.x
        x.tick(0,5,8,11,30)
        self.assertEqual(x.loop.search.recheck,4)
        def late(job,nodes=None):
            if job=='pin':x.live=True,True
            return x.send(job,nodes)
        x.loop.send=late
        self.assertEqual(x.tick(31),('switch','auto','wait'))
        self.assertEqual(x.routed,[4])
        self.assertEqual(x.loop.search.queue,[0,1,2])
        self.assertFalse(x.loop.search.confirmed)
        self.assertEqual(x.tick(32)[2],'wait')
        self.assertEqual(x.tick(35),('vpn','auto','ok'))
        self.assertEqual(x.routed,[4])
        self.assertEqual(x.batches[-1],[4])
    def test_no_repeated_reprieve(self):
        x=self.x
        x.tick(0,5,8,11,30)
        x.live=True,True
        x.tick(31)
        self.assertEqual(x.loop.search.recovered,{4})
        x.live=True,False
        x.tick(33,38,57)
        self.assertIsNone(x.loop.search.recheck)
        x.live=True,True
        x.tick(58)
        self.assertEqual(x.routed,[4,0])
    def test_do_not_keep_another_profile(self):
        x=self.x
        x.tick(0,5,8,11,30)
        x.live=True,True
        x.t.signature=('other',IDS[4])
        x.tick(31)
        self.assertEqual(x.routed,[4,0])
    def test_unknown_health_does_not_cancel_handover(self):
        x=self.x
        x.tick(0,5,8,11,30)
        x.live=True,None
        x.tick(31)
        self.assertEqual(x.routed,[4,0])
    def test_manual_server_does_not_confuse_tls_with_a_live_client(self):
        x=self.x
        x.d['selection']=IDS[5]
        x.direct=(True,True)
        x.live=(True,False)
        x.tick(0,2)
        self.assertFalse(x.routed)
        self.assertEqual(x.tick(5),('switch','auto','wait'))
        self.assertEqual(x.t.active,{1})
        self.assertEqual(x.routed,[5])
        self.assertFalse(x.batches)
        x.live=(True,True)
        self.assertEqual(x.tick(9,17,26,40),('vpn','auto','ok'))
        self.assertEqual(x.routed,[5])
    def test_manual_selector_does_not_force_healthy_or_unknown(self):
        x=self.x
        x.d['selection']=IDS[5]
        x.live=(True,True)
        x.tick(0,5,11)
        x.direct=(True,None)
        x.live=(True,False)
        x.tick(15,21,30)
        self.assertFalse(x.routed)
    def test_changed_selection_keeps_only_the_needed_channel(self):
        x=self.x
        x.tick(0,5)
        x.live=True,True
        x.tick(10,14,24,34)
        x.d=dict(x.d,selection=IDS[5],revision='b'*32)
        with patch.object(b.time,'time',return_value=600):
            self.assertEqual(x.tick(35),('switch','auto','wait'))
        self.assertEqual(x.loop.since,600)
        self.assertEqual(x.routed,[4,5])
        x.tick(40,50,62,69)
        self.assertEqual(x.t.active,{1})
        x.policy=(False,{PHONE})
        x.tick(70)
        self.assertFalse(x.t.active)
    def test_changed_selection_during_probe_does_not_leave_fault(self):
        x=self.x
        x.tick(0,5)
        x.live=True,True
        x.tick(10,14,24,34)
        x.stop()
        x.d=dict(x.d,selection=IDS[5],revision='d'*32)
        x.live=True,False
        self.assertEqual(x.tick(39,41)[2],'wait')
        self.assertEqual(x.tick(44),('switch','auto','wait'))
        self.assertEqual(x.routed,[4,5])
