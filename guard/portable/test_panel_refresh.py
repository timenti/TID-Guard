"""Exercise the installed interaction loop. No real Wi-Fi, display or touches."""
from test_r25 import ut,wp,w,u,Mock,patch,NS,C,Path
import touch_ui as tu,preferences
from threading import Event
import time
A=w.Network(b'Active',3,'WPA2',True)
B=w.Network(b'Known',1,'WPA3')
D=w.Network(b'Discovered',2,'WPA2')

class Refresh(ut.TestCase):
    def test_radio_busy_retry(self):
        radio=Mock()
        radio.results.return_value=[A]
        radio.profiles.return_value={}
        radio.scan.return_value=[A,D]
        feed=wp.ScanFeed(radio,[A],frozenset())
        feed.closed=Mock()
        feed.closed.wait.side_effect=[False]*6+[True]
        feed.closed.is_set.return_value=False
        with patch.object(wp,'permitted',return_value=True):feed.worker()
        self.assertEqual(feed.snapshot[0],[A,D])
        radio.scan.assert_called_once_with()
    def test_scanning_caption(self):
        frames=[wp.listing(u,[A],search=flag) for flag in (None,True,False)]
        self.assertEqual(len({im.crop((0,120,320,170)).tobytes() for im,_ in frames}),3)
        self.assertEqual(len({im.crop((0,0,320,119)).tobytes() for im,_ in frames}),1)
        self.assertEqual(frames[0][1],frames[1][1])
    def test_recover_keeps_ping_and_updates_taps(self):
        from test_ping import vm,DATA,TIMES,IDS
        history=vm.PingHistory()
        history.save('phone',DATA,TIMES)
        def choose(*args,**kw):
            def paint():
                return kw['painter'](u,'',[],0,None,None,None,False)
            self.assertEqual(len(paint()[1]),3)
            limit=time.monotonic()+2.
            while time.monotonic()<limit:
                updated=kw['updates'](None,0)
                if updated:break
                time.sleep(.025)
            self.assertEqual(updated,(['auto',*DATA['servers']],0))
            im,taps=paint()
            self.assertEqual(im.tobytes(),vm.server_page(u,DATA,ms=TIMES)[0].tobytes())
            self.assertEqual([key[1] for key,box in taps[3:]],['auto',IDS[1],IDS[0]])
            return 'back'
        with patch.object(vm,'permitted',return_value=True),patch.object(vm,'call',side_effect=[{'error':'offline'},DATA]) as call, \
                patch.object(vm,'ping_network',return_value='phone'),patch.object(vm,'_history',history),patch.object(vm,'choose_row',side_effect=choose):
            vm.pick(Mock(),Mock(),Mock(),u,{'error':'offline'})
        self.assertEqual([c.args for c in call.call_args_list],[('list',),('list',)])
    def test_disabled_never_retried(self):
        from test_ping import vm
        for error in ('disabled','locked','scope','empty','invalid'):
            with vm.recover_list({'error':error},Mock()) as update:self.assertIsNone(update)
    def test_leave_cancels_retry(self):
        from test_ping import vm
        with patch.object(vm,'call') as call,patch.object(vm,'permitted',return_value=True):
            with vm.recover_list({'error':'offline'},Mock()) as update:self.assertIsNotNone(update)
            time.sleep(.36)
            call.assert_not_called()
    def test_worker_progress_and_shutdown(self):
        radio=Mock()
        radio.results.side_effect=[[A],[A,D]]
        radio.profiles.return_value={}
        feed=wp.ScanFeed(radio,[A],frozenset())
        feed.closed=Mock()
        feed.closed.wait.side_effect=[False,False,True]
        feed.closed.is_set.return_value=False
        with patch.object(wp,'permitted',return_value=True):feed.worker()
        self.assertEqual(feed.snapshot[0],[A,D])
        radio.scan.assert_not_called()
        self.assertEqual(feed.closed.wait.call_count,3)
    def test_early_failure_does_not_empty_list(self):
        for failures in (1,3):
            radio=Mock()
            radio.results.side_effect=TimeoutError()
            feed=wp.ScanFeed(radio,[A],frozenset())
            feed.closed=Mock()
            feed.closed.wait.side_effect=[False]*failures+[True]
            with patch.object(wp,'permitted',return_value=True):feed.worker()
            self.assertEqual(feed.snapshot is None,failures==3)
    def test_revoke_never_reads_radio(self):
        feed=wp.ScanFeed(Mock(),[A],())
        feed.closed=Mock()
        feed.closed.wait.return_value=False
        with patch.object(wp,'permitted',return_value=False):feed.worker()
        feed.wifi.results.assert_not_called()
        feed.wifi.scan.assert_not_called()
    def test_keep_anchor(self):
        self.assertEqual(wp.scan_offset([A,B,D],('info',D),0),1)
        self.assertEqual(wp.scan_offset([D],('info',D),1),0)
    def drive(self,turns):
        self.assertEqual(Path(tu.__file__),C/'panel/apps/Guard/touch_ui.py')
        self.assertEqual(Path(wp.__file__),C/'panel/wifi_panel.py')
        calls=[]
        captured=[]
        nav=NS(reset=Mock(),pending_alert=lambda:False)
        touch=Mock()
        radio=Mock()
        radio.enabled.return_value=True
        radio.profiles.return_value={}
        radio.scan.return_value=[A]
        radio.results.return_value=[A,D]
        live=NS(values=lambda _:('ok','ok'),repaint=lambda _:0)
        def read(touch,timeout):
            if len(calls)>20:raise AssertionError('no automatic refresh')
            calls.append(1)
            if len(calls)==1 and turns:return [],[1]
            if any(len(row)==2 for row in captured):
                if turns:return [],['click']
                return [],['stop']
            time.sleep(min(timeout,.045))
            return [],[]
        nav.read=read
        orig=wp.listing
        def see(ui,rows,*a,**kw):
            captured.append([n.raw for n in rows])
            return orig(ui,rows,*a,**kw)
        original=tu.choose_row
        result=[]
        def choose(*a,**kw):
            try:result.append(original(*a,**kw))
            except StopIteration:pass
            return 'back'
        prev=nav.read
        def limited(*args):
            events,keys=prev(*args)
            if keys==['stop']:raise StopIteration()
            return events,keys
        nav.read=limited
        with patch.object(wp,'permitted',return_value=True),patch.object(wp,'listing',side_effect=see),\
             patch.object(wp,'progress',side_effect=lambda *v:v[-1]()),patch.object(wp,'choose_row',side_effect=choose),\
             patch.object(preferences,'load',return_value={'transition':False}):
            wp._networks(nav,Mock(),touch,u,radio,live)
        self.assertEqual(captured[0],[A.raw])
        self.assertEqual(captured[-1],[A.raw,D.raw])
        radio.scan.assert_called_once_with()
        nav.reset.assert_called_once()
        touch.rearm.assert_called_once()
        if turns:self.assertEqual(result,[('info',A)])
    def test_idle_appears(self):self.drive(False)
    def test_wheel_does_not_block(self):self.drive(True)
