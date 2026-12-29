"""Independent of device and network. Replay the stale readiness observed on handover."""
from test_r24 import w,wp
import unittest,json,subprocess
from unittest.mock import patch,Mock
import wifi_status as s
import wifi_reconnect as h

class Barrier(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.gate=s.Registration()
        self.id='e'*32
        self.t=15_000_000
        self.p={'Id':h.UNITS[0],'InvocationID':self.id,'ActiveState':'active'}
        self.proc=patch.object(subprocess,'run').start()
        self.props=patch.object(h,'properties',return_value=self.p).start()
        patch.object(s.time,'monotonic_ns',side_effect=lambda:self.t*1000).start()
        self.log(8_000_000)
    def log(self,us,**changes):
        item=dict(_SYSTEMD_INVOCATION_ID=self.id,MESSAGE='INF Registered tunnel connection ok',
                  __MONOTONIC_TIMESTAMP=str(us))
        self.proc.return_value=Mock(returncode=0,stdout=json.dumps(dict(item,**changes)))
    def test_idle_cost(self):
        self.assertEqual(self.gate.filter(('ok','ok')),('ok','ok'))
        self.props.assert_not_called()
        self.proc.assert_not_called()
    def test_mobile(self):
        self.gate.changed(10_000_000)
        settle=s.Settling(0)
        for t,reading,expected in [(2,('ok','wait'),('wait','wait')),
                                    (7,('no','no'),('wait','wait')),
                                    (31,('no','no'),('no','no'))]:
            self.assertEqual(settle.update(self.gate.filter(reading),t),expected)
        self.proc.assert_called_once()
    def test_home(self):
        self.gate.changed(10_000_000)
        self.log(11_000_000)
        self.assertEqual(self.gate.filter(('ok','no')),('ok','no'))
        self.assertEqual(self.gate.filter(('ok','ok')),('ok','ok'))
        self.proc.assert_called_once()
    def test_no_remote_action(self):
        self.gate.changed(10_000_000)
        self.assertFalse(h.candidates(('offline','ok'),self.gate.filter(('ok','ok'))))
        self.assertEqual(self.gate.filter(('offline','ok')),('offline','ok'))
    def test_independent_on_reopen(self):
        with patch.object(s,'site',self.gate):
            self.gate.changed(10_000_000)
            for _ in range(2):
                live=s.Live(None)
                live.invalidate()
                self.assertEqual(s.site.filter(('ok','ok')),('wait','ok'))
            self.t+=31_000_000
            self.assertEqual(s.site.filter(('ok','ok')),('unknown','ok'))
    def test_no_foreign_event(self):
        self.gate.changed(10_000_000)
        for v in [dict(_SYSTEMD_INVOCATION_ID='a'*32),dict(MESSAGE='retrying'),
                  dict(__MONOTONIC_TIMESTAMP='10000000'),dict(__MONOTONIC_TIMESTAMP='16000000')]:
            self.log(11_000_000,**v)
            self.assertEqual(self.gate.filter(('ok','ok')),('wait','ok'))
    def test_no_journal(self):
        self.gate.changed(10_000_000)
        for v in ('[]','{}','no match','not json','""'):
            self.proc.return_value.stdout=v
            self.assertFalse(s.registered_since(10_000_000))
        self.proc.side_effect=subprocess.TimeoutExpired('journalctl',1)
        self.assertEqual(self.gate.filter(('ok','ok')),('wait','ok'))
    def test_wrong_service(self):
        for v in (dict(InvocationID=''),dict(Id='other'),dict(ActiveState='inactive')):
            self.props.return_value=dict(self.p,**v)
            self.assertFalse(s.registered_since(10_000_000))
        self.proc.assert_not_called()
    def test_double_handover(self):
        self.gate.changed(10_000_000)
        def switch(cut):
            self.gate.changed(14_000_000)
            return True
        with patch.object(s,'registered_since',side_effect=switch):
            self.assertEqual(self.gate.filter(('ok','ok')),('wait','ok'))
        self.gate.changed(11_000_000)
        self.assertEqual(self.gate.pending,14_000_000)
    def test_old_interleaved(self):
        self.gate.changed(10_000_000)
        self.log(13_000_000)
        self.assertEqual(self.gate.filter(('no','ok')),('no','ok'))
        self.proc.assert_not_called()
        self.assertEqual(self.gate.filter(('ok','ok')),('ok','ok'))
if __name__=='__main__':unittest.main()
