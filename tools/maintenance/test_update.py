"""Temporary filesystem only. Simulate the board and systemd without privileges or networking."""
import tempfile,unittest,zipfile,sys,os
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parent))
import transaction as t
import bundle
import inventory
arm_timer=t.arm

class Rehearsal(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.root=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.archive=self.root/'test.zip'
        self.src=self.root/'src';self.src.mkdir()
        self.live=self.root/'live';self.live.mkdir()
        self.dest=self.root/'back'
        self.files={}
        self.base=dict(schema=1,guard='r25',links=[],units={},unit_hashes={},files={})
        self.old={}
        for k in ('guard/guard_gateway.py','panel/lcd_engine.py','storage/exchange_server.py','mcp/monitor_view.py',t.IMAGE):
            self.old[k]=b'x=0\n' if k!=t.IMAGE else b'a'*65536
            new=b'x=1\n' if k!=t.IMAGE else b'b'*65536
            self.files[k]=p=self.live/k
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(self.old[k])
            (self.src/k).parent.mkdir(parents=True,exist_ok=True)
            (self.src/k).write_bytes(new)
            self.base['files'][k]=[t.sha(self.old[k]),len(self.old[k]),0o644,0,0,1]
        self.unit=self.live/t.HOST_UNIT
        self.unit.write_bytes(b'ExecStart=test '+t.sha(self.old[t.IMAGE]).encode())
        self.base['unit_hashes'][t.HOST_UNIT]=t.digest(self.unit)
        self.old[t.HOST_KEY]=self.unit.read_bytes()
        self.bpath=self.root/'manifest'
        self.bpath.write_bytes(t.encode(self.base))
        stack.enter_context(patch.object(t.inv,'SERVICE',self.live))
        self.fx={}
        for name in ('ctl','health','opened','route','arm','verify_path'):
            self.fx[name]=stack.enter_context(patch.object(t,name))
        self.fx['route'].return_value='original'
        self.fx['ctl'].side_effect=lambda *v,**kw:' '.join(['active']*(len(v)-1))
        self.media=Mock()
        stack.enter_context(patch.dict(sys.modules,{'update_host_media':self.media}))
        def collect():
            return dict(self.base,files={k:[t.digest(self.files[k]),*v[1:]] for k,v in self.base['files'].items()},
                        unit_hashes={t.HOST_UNIT:t.digest(self.unit)})
        stack.enter_context(patch.object(t.inv,'collect',side_effect=collect))
        bundle.pack(self.archive,self.bpath,self.src,'Test')
        self.z=stack.enter_context(zipfile.ZipFile(self.archive))
        self.change=t.Change(self.z,t.inspect(self.z),self.archive,self.dest,self.files)
    def restored(self):
        for k,b in self.old.items():self.assertEqual(self.files[k].read_bytes(),b)
        self.assertTrue(self.change.has('reverted'))
    def check_static_return(self,mixed):
        keys=set(t.LIVE_ASSETS)
        if mixed:keys.add('guard/guard_gateway.py')
        files={}
        src=self.root/'web'
        for key in keys:
            p=self.live/key
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(b'old')
            files[key]=self.files[key]=p
            self.base['files'][key]=[t.sha(b'old'),3,0o644,0,0,1]
            dst=src/key
            dst.parent.mkdir(parents=True,exist_ok=True)
            dst.write_bytes(b'new')
        self.base['files']={k:self.base['files'][k] for k in keys}
        self.bpath.write_bytes(t.encode(self.base))
        arc=self.root/'assets.zip'
        bundle.pack(arc,self.bpath,src,'Web')
        with zipfile.ZipFile(arc) as z:
            c=t.Change(z,t.inspect(z),arc,self.dest,files)
            self.assertEqual(set(c.diff),keys)
            c.prepare()
            c.apply()
            self.fx['arm'].assert_called_once()
            self.assertTrue(all(p.read_bytes()==b'new' for p in files.values()))
            c.rollback()
            self.assertTrue(c.has('reverted'))
            self.assertTrue(all(p.read_bytes()==b'old' for p in files.values()))
            calls=[x.args for x in self.fx['ctl'].call_args_list]
            self.assertGreaterEqual(calls.count(('is-active','timenti-session-guard')),3)
            self.assertEqual(calls.count(('restart','timenti-session-guard')),2 if mixed else 0)
    def test_static_only_keeps_sessions(self):
        self.check_static_return(False)
    def test_mixed_guard_patch_still_restarts(self):
        self.check_static_return(True)
    def test_prepare_interrupted_before_state_is_retryable(self):
        c=self.change
        self.fx['route'].side_effect=[OSError('interrupted'),'original']
        with self.assertRaisesRegex(OSError,'interrupted'):
            c.prepare()
        self.fx['arm'].assert_not_called()
        self.assertFalse(c.dir.exists())
        for key,data in self.old.items():
            self.assertEqual(self.files[key].read_bytes(),data)
        c.prepare()
        self.assertEqual(c.state()['route'],'original')
        c.check_copies()
        with self.assertRaisesRegex(RuntimeError,'previous transaction'):
            c.prepare()
    def test_interrupted_return_is_not_ready(self):
        c=self.change
        c.prepare();c.apply()
        with patch.object(c,'write',side_effect=OSError('unavailable')):
            self.assertRaises(OSError,c.rollback)
        self.assertRaises(RuntimeError,c.status)
        self.assertRaises(RuntimeError,c.confirm)
        c.rollback();self.restored()
    def test_release(self):
        c=self.change
        c.prepare();c.apply();c.confirm();c.rollback()
        self.assertTrue(c.has('accepted'));self.assertFalse(c.has('reverted'))
        for k in self.base['files']:self.assertEqual((self.src/k).read_bytes(),self.files[k].read_bytes())
        c.rollback(True);self.restored()
    def test_health_loss_before_apply_is_read_only(self):
        c=self.change
        c.prepare()
        self.fx['health'].side_effect=RuntimeError('component offline')
        self.assertRaisesRegex(RuntimeError,'component offline',c.apply)
        self.fx['arm'].assert_not_called()
        self.assertFalse(c.has('armed'))
        for k,b in self.old.items():self.assertEqual(self.files[k].read_bytes(),b)
    def test_health_loss_before_confirmation_keeps_reversion(self):
        c=self.change
        c.prepare();c.apply()
        self.fx['health'].side_effect=RuntimeError('component offline')
        self.assertRaisesRegex(RuntimeError,'component offline',c.confirm)
        self.assertFalse(c.has('accepted'))
        self.fx['health'].side_effect=None
        c.rollback();self.restored()
    def test_return_preserves_user_bytes_and_settings(self):
        paths=[self.live/k for k in ('storage/doc.bin','panel/user-settings.json','guard/session-test.db')]
        for path in paths:path.write_bytes(b'old fixture')
        self.change.prepare();self.change.apply()
        for i,path in enumerate(paths):path.write_bytes(b'changed after apply '+bytes([i]))
        self.change.rollback();self.restored()
        for i,path in enumerate(paths):self.assertEqual(path.read_bytes(),b'changed after apply '+bytes([i]))
    def test_no_confirmation(self):
        c=self.change
        c.prepare();c.apply();c.rollback();c.rollback();self.restored()
        self.assertRaises(RuntimeError,c.confirm)
    def test_refuse_usb_busy(self):
        self.media.check_media.side_effect=RuntimeError('connected')
        self.assertRaises(RuntimeError,self.change.prepare)
        self.assertFalse(self.dest.exists())
    def test_no_timer(self):
        self.fx['arm'].side_effect=RuntimeError('timer')
        self.change.prepare()
        self.assertRaises(RuntimeError,self.change.apply)
        self.assertFalse(self.change.has('armed'))
    def test_failure_after_writes(self):
        c=self.change
        c.prepare()
        self.media.health.side_effect=[RuntimeError('watcher failed'),None]
        self.assertRaises(RuntimeError,c.apply);self.restored()
    def test_network_loss(self):
        c=self.change
        c.prepare()
        self.fx['route'].side_effect=['original','lost','original']
        self.assertRaises(RuntimeError,c.apply);self.restored()
    def test_persistent_outage_restores_once(self):
        c=self.change
        c.prepare()
        self.fx['health'].side_effect=[None,RuntimeError('lost'),RuntimeError('offline')]
        self.assertRaisesRegex(RuntimeError,'offline',c.apply)
        self.assertTrue(c.has('restored'))
        self.assertFalse(c.has('reverted'))
        for k,b in self.old.items():self.assertEqual(self.files[k].read_bytes(),b)
        self.fx['health'].side_effect=RuntimeError('offline')
        with patch.object(c,'write',side_effect=AssertionError('second write')):
            self.assertRaisesRegex(RuntimeError,'offline',c.rollback)
            self.assertRaisesRegex(RuntimeError,'offline',c.status)
            self.fx['health'].side_effect=None
            c.status()
            c.rollback()
        self.restored()
    def test_return_cannot_be_accepted(self):
        c=self.change
        c.prepare();c.apply()
        self.fx['health'].side_effect=RuntimeError('offline')
        self.assertRaises(RuntimeError,c.rollback)
        self.fx['health'].side_effect=None
        self.assertRaisesRegex(RuntimeError,'not pending',c.confirm)
        self.files['panel/lcd_engine.py'].write_bytes(b'drift')
        self.assertRaisesRegex(RuntimeError,'mismatch',c.status)
        self.assertFalse(c.has('reverted'))
    def test_manual_return_reserved_until_rechecked(self):
        c=self.change
        c.prepare();c.apply();c.confirm()
        self.fx['health'].side_effect=RuntimeError('offline')
        self.assertRaisesRegex(RuntimeError,'offline',c.rollback,True)
        self.assertTrue(c.has('restored'))
        with patch.object(t,'STORE',self.root):
            with patch.object(type(self.root),'glob',return_value=[c.dir]):
                self.assertTrue(t.pending(self.root/'other'))
                self.fx['health'].side_effect=None
                c.rollback()
                self.assertFalse(t.pending(self.root/'other'))
        self.restored()
    def test_manual_rollback_route_drift(self):
        c=self.change
        c.prepare();c.apply();c.confirm()
        self.fx['route'].return_value='new-link'
        self.assertRaisesRegex(RuntimeError,'route change',c.rollback,True)
        self.assertFalse(c.has('restoring'))
        self.fx['route'].return_value='original'
        c.rollback(True)
        self.restored()
    def test_timer_per_package(self):
        self.assertNotEqual(t.timer_name(self.archive),t.timer_name(self.change.tool))
        with patch.object(t.subprocess,'run') as run:
            arm_timer(self.change.tool)
            args=run.call_args.args[0]
            self.assertIn('--property=RestartForceExitStatus=75',args)
            self.assertIn('--unit='+t.timer_name(self.change.tool),args)
            self.assertEqual(args[-1],'watch')
    def test_broken_copy(self):
        self.change.prepare()
        self.change.copy(t.IMAGE).write_bytes(b'damaged')
        self.assertRaises(RuntimeError,self.change.apply)
        self.fx['arm'].assert_not_called()
    def test_drift(self):
        self.files['mcp/monitor_view.py'].write_text('x=2')
        self.assertRaises(RuntimeError,self.change.prepare)
        self.assertFalse(self.dest.exists())
    def test_partial(self):
        c=self.change
        c.prepare()
        old=t.atomic
        def fail(p,b,mode=0o600):
            if p==self.files['panel/lcd_engine.py']:raise OSError()
            old(p,b,mode)
        with patch.object(t,'atomic',side_effect=fail):
            self.assertRaises(OSError,c.apply)
        self.restored()
    def test_usr_block(self):
        self.fx['opened'].side_effect=RuntimeError('isolated')
        self.change.prepare()
        self.assertRaises(RuntimeError,self.change.apply)
        self.assertFalse(self.change.has('ready'))
        for k,b in self.old.items():self.assertEqual(self.files[k].read_bytes(),b)
    def test_blocked(self):
        for key in ('panel/../x.py','guard//a.py','guard/web/../a.js','usr/switch.zip',
          'portable/sing-box','panel/net_scope.py','mcp/pc_access_v5.py','storage/user.json',
          'guard/physical/Guard/hardware.py','panel/usr_io.py','host/tid-host-media.py'):
            self.assertFalse(t.allowed(key),key)
    def test_retry_expired(self):
        c=self.change;c.prepare();c.apply();c.mark('armed',b'0')
        self.assertRaises(RuntimeError,c.confirm);c.rollback();self.restored()
    def test_same(self):
        for k in self.base['files']:(self.src/k).write_bytes(self.old[k])
        a=self.root/'same.zip';bundle.pack(a,self.bpath,self.src,'Same',True)
        with zipfile.ZipFile(a) as z:
            p=t.inspect(z)
            c=t.Change(z,p,a,self.dest,self.files)
            self.assertFalse(c.diff);c.prepare()
            self.assertFalse(self.dest.exists())
    def test_tamper(self):
        a=self.root/'corrupt.zip'
        with zipfile.ZipFile(a,'w') as new:
            for n in self.z.namelist():new.writestr(n,b'bad' if n=='payload/'+t.IMAGE else self.z.read(n))
        with zipfile.ZipFile(a) as z:self.assertRaises(RuntimeError,t.inspect,z)
    def test_repeatable(self):
        a=self.root/'second.zip'
        bundle.pack(a,self.bpath,self.src,'Test')
        self.assertEqual(t.digest(a),t.digest(self.archive))
if __name__=='__main__':unittest.main(verbosity=2)
