"""Rehearsal with no system manager, devices or network required."""
import unittest
from unittest.mock import patch,Mock
from test_r24 import w,wp
import wifi_reconnect as h
import wifi_check as c
from test_r24c import ROUTE

def unit(name):
    return dict({key:'' for key in h.BLOCK},Id=name,MainPID='345',InvocationID='a',
                User=name[:-8],Group=name[:-8],TimeoutStopUSec='5s',
                Job='',DynamicUser='no',Type='simple',Restart='always',ActiveState='active',
                SubState='running',CanStart='yes',CanStop='yes',RefuseManualStop='no',RefuseManualStart='no')

class Recovery(unittest.TestCase):
    def setUp(self):
        self.target=(b'new',b'2',b'B','172.20.10.8')
        self.radio=Mock()
        self.token=h.cancel()
        self.t=0.
        def step(s):self.t+=s
        self.addCleanup(patch.stopall)
        self.snapshot=patch.object(h,'snapshot',return_value=self.target).start()
        self.permitted=patch.object(h,'allowed',return_value=True).start()
        self.props=patch.object(h,'properties',side_effect=unit).start()
        self.sample=patch.object(c,'run_check',return_value=('ok','offline')).start()
        self.hold=patch.object(h,'reserve_group',return_value=False).start()
        self.timeout=patch.object(h,'timed_out',return_value=True).start()
        self.run=patch.object(h.subprocess,'run').start()
        patch.object(h,'_recent',{}).start()
        patch.object(h.time,'monotonic',side_effect=lambda:self.t).start()
        patch.object(h.time,'sleep',side_effect=step).start()
    def execute(self):h.recover(self.radio,b'new',self.token)
    def test_missing_timeout(self):
        self.timeout.return_value=False
        self.execute()
        self.run.assert_not_called()
        self.assertLess(self.t,44)
    def test_return_from_hotspot(self):
        # Observed poll timeouts at 5.9/16.2/26.5s, site registered at 14.9s.
        self.sample.side_effect=lambda *a,**k:('ok' if self.t>=14.9 else 'unknown',
                                                'offline' if self.t>=16.2 else 'unknown')
        self.execute()
        self.assertTrue(17<self.t<27)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][-1],h.UNITS[1])
    def test_delayed_journal(self):
        self.timeout.side_effect=lambda *a:self.t>=6
        self.execute()
        self.run.assert_called_once()
        self.assertEqual(self.t,6)
        self.assertEqual(len(self.timeout.call_args_list[0].args),3)
    def test_late_isolation(self):
        self.permitted.side_effect=lambda:self.t<20
        self.timeout.side_effect=lambda *a:self.t>=22
        self.execute()
        self.run.assert_not_called()
    def test_limit_to_current_unit(self):
        self.execute()
        self.assertEqual(self.t,1.)
        self.assertEqual(self.sample.call_count,3)
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0],['/usr/bin/systemctl','--no-block','--job-mode=fail','try-restart',h.UNITS[1]])
        self.execute()
        self.run.assert_called_once()
    def test_none_for_healthy(self):
        self.sample.return_value=('ok','ok')
        self.execute()
        self.run.assert_not_called()
    def test_dynamic_owner(self):
        self.props.side_effect=lambda name:dict(unit(name),DynamicUser='yes' if name==h.UNITS[0] else 'no')
        self.sample.return_value=('offline','offline')
        self.execute()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][-1],h.UNITS[1])
    def test_web_group_ready(self):
        self.props.side_effect=lambda name:dict(unit(name),DynamicUser='yes' if name==h.UNITS[0] else 'no')
        self.sample.return_value=('offline','ok')
        self.hold.return_value=True
        self.execute()
        self.hold.assert_called_once()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0][-1],h.UNITS[0])
    def test_no_web_when_group_missing(self):
        self.props.side_effect=lambda name:dict(unit(name),DynamicUser='yes' if name==h.UNITS[0] else 'no')
        self.sample.return_value=('offline','ok')
        self.execute()
        self.hold.assert_called_once()
        self.run.assert_not_called()
    def test_race_recovered(self):
        self.sample.side_effect=[('ok','offline'),('ok','offline'),('ok','ok')]
        self.execute()
        self.run.assert_not_called()
    def test_guard_shutdown(self):
        for key,value in [(key,'guard.service') for key in h.BLOCK]+[('Job','875'),('ActiveState','inactive'),('CanStop','no'),('InvocationID',''),('Type','oneshot'),('DynamicUser','unknown')]:
            self.props.side_effect=lambda name,key=key,value=value:dict(unit(name),**{key:value})
            self.execute()
        self.sample.assert_not_called()
        self.run.assert_not_called()
    def test_usr_latched(self):
        self.permitted.return_value=False
        self.execute()
        self.sample.assert_not_called()
        self.run.assert_not_called()
    def test_latch_during_probe(self):
        self.permitted.side_effect=(True,True,False)
        self.execute()
        self.run.assert_not_called()
    def test_cancelled(self):
        def probe(*a,**kw):
            h.cancel()
            return ('offline','offline')
        self.sample.side_effect=probe
        self.execute()
        self.run.assert_not_called()
    def test_late_answer(self):
        self.snapshot.side_effect=(self.target,self.target,self.target,self.target,(*self.target[:3],'172.20.10.9'))
        self.execute()
        self.run.assert_not_called()
    def test_no_route(self):
        self.snapshot.return_value=None
        self.execute()
        self.assertLess(self.t,18)
        self.run.assert_not_called()
        self.sample.assert_not_called()
    def test_owned_unit_changed(self):
        self.props.side_effect=[unit(h.UNITS[0]),unit(h.UNITS[1]),dict(unit(h.UNITS[1]),InvocationID='b')]
        self.execute()
        self.run.assert_not_called()
    def test_unrelated_report(self):
        for state in ('no','unknown','wait'):
            self.sample.return_value=('offline',state)
            self.sample.side_effect=[('offline','offline'),('ok',state),('ok','ok')]
            self.execute()
        self.run.assert_not_called()
    def test_route_parsing(self):
        self.assertTrue(h.exclusive_default(ROUTE))
        self.assertFalse(h.exclusive_default(ROUTE+'\n'+ROUTE.replace('wlan0','eth0')))
        self.assertFalse(h.exclusive_default(ROUTE.replace('010AA8C0','00000000')))
        self.assertFalse(h.exclusive_default(ROUTE.replace('wlan0','usb0')))
    def test_only_direct_report(self):
        j={'component':'control-plane','status':'degraded','details':{'consecutive_failures':3}}
        self.assertEqual(c.evidence_status(j,0),'offline')
        for change in ({'component':'other'},{'details':{}},{'status':None},{'status':'ok'},{'details':{'consecutive_failures':True}}):
            self.assertEqual(c.evidence_status(dict(j,**change),0),'unknown')
        with patch.object(c,'local',side_effect=[TimeoutError(),ConnectionError()]):
            self.assertEqual(c.sample(0,True),c.ERROR)
    def test_unknown_unit(self):
        self.assertFalse(h.eligible('other',unit('other')))
        self.assertFalse(h.eligible(h.UNITS[0],{}))
        self.assertFalse(h.eligible(h.UNITS[0],unit(h.UNITS[1])))
    def test_one_failed_sample_does_not_restart(self):
        self.sample.side_effect=[('ok','offline'),('ok','ok')]
        self.execute()
        self.run.assert_not_called()
class Journal(unittest.TestCase):
    def test_only_transport_timeout(self):
        with patch.object(h.subprocess,'run') as read:
            read.return_value.returncode=0
            for log in ('forbidden','poll recovered','HTTP 401','poll failed',''):
                read.return_value.stdout=log
                self.assertFalse(h.timed_out(h.UNITS[1],'0'*32))
            read.return_value.stdout='poll transport failed, timed out'
            self.assertTrue(h.timed_out(h.UNITS[1],'0'*32))
            self.assertFalse(h.timed_out(h.UNITS[1],'bad'))
            for duration,expected in [(2,False),(8,True),(32,True)]:
                read.return_value.stdout='Retrying connection in up to %ds'%duration
                self.assertEqual(h.timed_out(h.UNITS[0],'0'*32),expected)
            read.return_value.returncode=1
            self.assertFalse(h.timed_out(h.UNITS[0],'0'*32))
if __name__=='__main__':unittest.main()
