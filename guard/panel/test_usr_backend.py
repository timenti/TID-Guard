from unittest import TestCase,main
from unittest.mock import patch
import os,sys,sqlite3,tempfile
from pathlib import Path
import usr_agent as a
import usr_io
class Rules:
    def __init__(self):
        self.lines={t:['-P INPUT ACCEPT','-P OUTPUT ACCEPT','-P FORWARD DROP','-A INPUT -j OTHER'] for t in a.TOOLS}
    def __call__(self,t,op,*args):
        data=self.lines[t]
        if op=='-S':return '\n'.join(data)
        if op=='-N':data.append('-N '+args[0])
        if op=='-X':data.remove('-N '+args[0])
        if op=='-A':data.append('-A '+' '.join(args))
        if op=='-I':
            idx=[i for i,line in enumerate(data) if line.startswith('-A '+args[0]+' ')]
            pos=int(args[1])-1
            if not 0<=pos<=len(idx):raise ValueError('bad index')
            data.insert(idx[pos] if pos<len(idx) else len(data),'-A '+' '.join((args[0],*args[2:])))
        if op=='-D':data.remove('-A '+' '.join(args))
class Tests(TestCase):
    def test_release_keeps_display_owner(self):
        with tempfile.TemporaryDirectory() as d:
            marker=Path(d)/'clock'
            screen=usr_io.Screen()
            screen.frozen=True
            with patch.object(usr_io,'Path',return_value=marker),patch.object(usr_io.subprocess,'run') as command,patch.object(os,'O_NOFOLLOW',getattr(os,'O_NOFOLLOW',0),create=True):
                screen.close()
                screen.close()
            self.assertTrue(marker.read_text().isdigit())
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0],['systemctl','kill','--kill-who=all','--signal=CONT','tid-panel.service'])
            self.assertFalse(screen.frozen)

    def test_protected_start_order(self):
        calls=[]
        def fake_ctl(action,*args,**kwargs):
            self.assertEqual(action,'start')
            self.assertTrue('native' in calls and 'usb' in calls)
            if any(k in args for k in a.GATED):
                self.assertIn('group',calls)
                self.assertIn('timenti-exchange',calls)
            calls.extend(args)
        def group():
            self.assertIn(a.TUNNELS[0],calls)
            calls.append('group')
            return True
        with patch.object(a,'vendor_start',side_effect=lambda:calls.append('native')),patch.object(
                a,'usb_ready',side_effect=lambda:not calls.append('usb')),patch.object(
                a,'tunnel_identity',side_effect=group),patch.object(a,'ctl',fake_ctl),patch.object(
                a,'started',return_value=True),patch.object(a,'fenced',return_value=True),patch.object(
                a,'readiness') as ready,patch.object(a,'unseal') as unseal:
            a.start_protected()
            self.assertEqual(set(calls)-{'native','usb','group'},set((*a.BASE,*a.GATED,a.BRIDGE,a.TUNNELS[0])))
            self.assertNotIn(a.TUNNELS[1],calls)
            ready.assert_called_once()
            unseal.assert_not_called()

    def test_failed_service_cannot_reopen(self):
        for fail in ['NS','UA','DG','BS','PG','LG']:
            def unavailable(fail=fail):
                a.stage(fail)
                raise RuntimeError('not ready')
            with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'run'/'permit'),patch.object(
                    a,'start_protected',side_effect=unavailable),patch.object(a,'unseal') as op,patch.object(
                    a,'button',return_value=False),patch.object(a,'stopped',return_value=True),patch.object(
                    a,'rule',Rules()):
                class Board(a.Backend):
                    def revoke(self):pass
                    def quiesce(self):self.was_closed=True
                p=Path(d)/'latch'
                p.mkdir(mode=0o700)
                latch=a.Latch(p,Board(),lambda *args:None)
                latch._close()
                latch._physical_release()
                self.assertEqual(latch.state,'fault')
                self.assertEqual(latch.reason,fail)
                self.assertFalse(a.PERMIT.exists())
                self.assertTrue(a.fenced())
                self.assertEqual(latch.path.read_bytes(),b'blocked-v1\n')
                op.assert_not_called()

    def companions(self,r):
        for data in r.lines.values():
            data[0:0]=[
                '-N TIMENTI_GUARD_IN','-A INPUT -j TIMENTI_GUARD_IN',
                '-A TIMENTI_GUARD_IN -i lo -j RETURN',
                '-A TIMENTI_GUARD_IN -p tcp -m tcp --dport 80 -j DROP',
                '-A TIMENTI_GUARD_IN -p tcp -m tcp --dport 443 -j DROP',
                '-A TIMENTI_GUARD_IN -p tcp -m tcp --dport 8999 -j DROP',
                '-A TIMENTI_GUARD_IN -p udp -m udp --dport 65502 -j DROP',
                '-A TIMENTI_GUARD_IN -j RETURN',
                '-N TIMENTI_KVM_USB','-A FORWARD -j TIMENTI_KVM_USB',
                '-A TIMENTI_KVM_USB -i usb0 -j DROP','-A TIMENTI_KVM_USB -o usb0 -j DROP']

    def test_isolated_boot_then_live_buttons(self):
        r=Rules()
        expected=Rules()
        self.companions(expected)
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'),patch.object(a,'rule',r):
            a.seal()
            self.companions(r)
            for i in range(5):
                a.seal();a.seal()
                self.assertTrue(a.fenced())
                for rows in r.lines.values():
                    for chain in ('INPUT','FORWARD'):
                        lines=[s for s in rows if s.startswith('-A '+chain+' ')]
                        self.assertTrue(lines[0].endswith(a.PREFIXES[chain][0]))
                        self.assertTrue(lines[1].endswith(a.CHAIN))
                a.unseal()
                self.assertEqual(r.lines,expected.lines)

    def test_reject_foreign_ingress_and_forward(self):
        for chain,attack in [('INPUT','-A TIMENTI_GUARD_IN -j ACCEPT'),
                             ('INPUT','-A INPUT -j ACCEPT'),('FORWARD','-A TIMENTI_KVM_USB -j ACCEPT'),
                             ('FORWARD','-A FORWARD -j ACCEPT'),('OUTPUT','-A OUTPUT -j ACCEPT')]:
            with self.subTest(chain=chain,attack=attack):
                r=Rules()
                with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'),patch.object(a,'rule',r):
                    a.seal()
                    self.companions(r)
                    rows=r.lines[a.TOOLS[0]]
                    rows.insert(next(i for i,s in enumerate(rows) if s.startswith('-A '+chain+' ') and s.endswith(a.CHAIN)),attack)
                    self.assertFalse(a.fenced())
                    with self.assertRaises(RuntimeError):a.unseal()
                    with self.assertRaises(RuntimeError):a.seal()

    def test_not_freezing_early_startup(self):
        with tempfile.TemporaryDirectory() as d:
            owner=Path(d)/'owner'
            pid=Path(d)/'1978';pid.mkdir()
            check=lambda:usr_io.panel_owns_lcd(owner,Path(d))
            self.assertFalse(check())
            owner.write_text('1978 442')
            with patch('os.readlink',return_value='/dev/shm/kvmcomm/ui/kvm_ui'):
                for state,stamp,ok in [('S',442,False),('T',443,False),('T',442,True)]:
                    (pid/'stat').write_text('1978 (kvm_ui) '+state+' '+'0 '*18+str(stamp))
                    self.assertEqual(check(),ok)
        with patch.object(usr_io,'panel_owns_lcd',return_value=False),patch.object(usr_io.subprocess,'run') as stop:
            self.assertFalse(usr_io.Screen().pause())
            stop.assert_not_called()

    def test_select_independent_filters(self):
        baseline='-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT'
        def table(binary,*args):
            if binary=='ip6tables-legacy':raise OSError()
            return baseline
        with patch.object(a,'TOOLS',a.TOOLS),patch.object(a,'rule',table):
            a.select_filters()
            self.assertEqual(a.TOOLS,('iptables-legacy','ip6tables-nft'))
            with patch.object(a,'rule',return_value=baseline):
                a.select_filters()
                self.assertEqual(a.TOOLS,('iptables-legacy','ip6tables-legacy'))

    def test_family_error_diagnostic_and_retry(self):
        r=Rules()
        def unsupported(t,op,*args):
            if t=='ip6tables' and op=='-N':raise OSError()
            return r(t,op,*args)
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'):
            with patch.object(a,'rule',unsupported):
                with self.assertRaises(RuntimeError):a.seal()
                self.assertEqual(a.STAGE,'6N')
                self.assertFalse(a.fenced())
                with self.assertRaises(RuntimeError):a.unseal()
            with patch.object(a,'rule',r):
                a.seal()
                self.assertTrue(a.fenced())
                a.unseal()

    def test_readback_strict(self):
        r=Rules()
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'),patch.object(a,'rule',r):
            a.seal()
            for t in a.TOOLS:
                r.lines[t]=[l.replace(' ','  ') for l in r.lines[t]]
            self.assertTrue(a.fenced())
            r.lines[a.TOOLS[0]].append('-A INPUT ! -i lo -j '+a.CHAIN)
            self.assertFalse(a.fenced())
            with self.assertRaises(RuntimeError):a.unseal()

    def test_failed_gate_survives_restart_then_needs_a_new_physical_edge(self):
        r=Rules()
        def partial(tool,action,*args):
            if tool=='ip6tables' and action=='-I':raise OSError()
            return r(tool,action,*args)
        class Board(a.Backend):
            def quiesce(self):self.was_closed=True
            def revoke(self):self.retired+=1
            def resume(self):
                if not self.ready():raise RuntimeError('not ready')
                self.opens+=1
                a.unseal()
                a.permit()
        def press(latch,start):
            for i in range(60):
                now[0]=start+i/40.
                latch.sample(36<=i<45)
        now=[0.]
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'run'/'permit'),patch.object(
                a,'stopped',return_value=True),patch.object(a,'button',return_value=False):
            path=Path(d)/'state'
            path.mkdir(mode=0o700)
            backend=Board()
            backend.retired=backend.opens=0
            latch=a.Latch(path,backend,lambda *v:None,lambda:now[0])
            with patch.object(a,'rule',partial):
                latch._close()
                self.assertEqual(latch.reason,'6I')
                press(latch,0)
                self.assertFalse(a.PERMIT.exists())
                self.assertEqual(backend.opens,0)
                self.assertEqual(latch.state,'fault')
            with patch.object(a,'rule',r):
                fresh=a.Latch(path,backend,lambda *v:None,lambda:now[0])
                fresh.boot()
                self.assertEqual(fresh.state,'blocked')
                self.assertTrue(a.fenced())
                self.assertEqual(backend.opens,0)
                self.assertEqual(fresh.path.read_bytes(),b'blocked-v1\n')
                press(fresh,3)
                self.assertEqual(backend.opens,1)
                self.assertTrue(a.PERMIT.is_file())
                self.assertGreaterEqual(backend.retired,3)
                self.assertEqual(fresh.state,'restored')

    def test_preserve(self):
        r=Rules()
        base={t:d[:] for t,d in r.lines.items()}
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'),patch.object(a,'rule',r):
            a.seal();a.seal()
            self.assertTrue(a.fenced())
            a.unseal()
            self.assertEqual(r.lines,base)
            a.seal()
            r.lines[a.TOOLS[0]].insert(0,'-A INPUT -j ACCEPT')
            self.assertFalse(a.fenced())
            with self.assertRaises(RuntimeError):a.unseal()
    def test_release_during_slow_close(self):
        switch=a.PhysicalSwitch()
        for i in range(2000):
            t=i/40
            switch.record(29<t<29.21,t)
        self.assertTrue(switch.take(50))
        self.assertFalse(switch.take(51))
        for i in range(2000,2400):
            switch.record(51<i/40<51.2,i/40)
        self.assertFalse(switch.take(95))

    def test_no_bounce_on_refresh(self):
        switch=a.PhysicalSwitch()
        switch.sampling=False
        for i in range(500):switch.record(50<i<58 or 230<i<245,i/40)
        switch.sampling=True
        for i in range(500,600):switch.record(False,i/40)
        self.assertFalse(switch.take(15))

    def test_driver(self):
        with tempfile.TemporaryDirectory() as d,patch.object(usr_io,'DRIVER',Path(d)/'gpio'):
            self.assertIsNone(usr_io.button())
            for line,expected in [('gpio-74 ( |sysfs ) in lo',None),('gpio-98 ( |LinuxKeyMonitor3 ) out lo',None),('gpio-98 ( |LinuxKeyMonitor3 ) in lo',True),('gpio-98 ( |LinuxKeyMonitor3 ) in hi',False),('gpio-22 ( |GPIO KEY ENTER ) in lo',None)]:
                usr_io.DRIVER.write_text(line)
                self.assertIs(usr_io.button(),expected)
    def test_no_remote_unseal(self):
        with patch.object(a,'select_filters'),patch.object(a,'valid_marker',return_value=False),patch.object(a,'seal') as f,patch.object(a,'unseal') as o,patch.object(a,'permit') as p:
            a.boot()
            f.assert_called_once();o.assert_not_called();p.assert_not_called()
    def test_no_renew_old(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript("""create table devices(id text,kind text,mount text,pending text,deadline int,until int,code text,version int,ticket text,state text);
            create table ended_requests(device,attempt,expires,primary key(device,attempt));
            create table credentials(device);
            insert into devices values ('pc','windows','m','p',500,500,NULL,1,NULL,'active'),('mobile','phone',NULL,NULL,0,500,NULL,1,NULL,'active');
            insert into credentials values('pc'),('mobile');
            """)
            for t in ('tpm_sessions','tpm_challenges','tpm_candidates','ek_pending','proposals','owner_edits'):
                db.execute('create table '+t+' (k text)')
            db.commit()
            a.expire(db,100)
            a.expire(db,110)
            self.assertEqual(db.execute('select * from credentials').fetchall(),[('mobile',)])
            self.assertEqual(db.execute('select count(*) from ended_requests').fetchone()[0],2)
            self.assertFalse(db.execute('select 1 from devices where mount is not null or pending is not null').fetchone())
    def test_two_families(self):
        r=Rules()
        with tempfile.TemporaryDirectory() as d,patch.object(a,'PERMIT',Path(d)/'go'),patch.object(a,'rule',r):
            a.seal()
            r.lines['ip6tables'].remove('-A TID_USR_LOCAL -j DROP')
            self.assertFalse(a.fenced())
            with self.assertRaises(RuntimeError):a.unseal()
if __name__=='__main__':main()

