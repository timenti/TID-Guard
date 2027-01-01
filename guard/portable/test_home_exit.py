"""Replay the panel's input loop without a framebuffer, IPC, or Linux input devices."""
from test_r25 import ut, patch, Mock, NS, C, Path, u, t, lcd, pref
from PIL import Image,ImageChops
from contextlib import ExitStack
import sys
import time
sys.path[:0]=[str(C/'panel'),str(C/'panel/apps/Guard')]
import home_loop as home
import main
import controls

class Reentry(ut.TestCase):
    def simulate(self,scope,*,installed=True,allowed=True,error=None,first=True,sleeping=True):
        import subprocess
        with ExitStack() as st:
            st.enter_context(patch.object(home,'_first_open',first))
            st.enter_context(patch.object(sys,'platform','linux'))
            st.enter_context(patch.object(Path,'read_text',return_value=scope))
            st.enter_context(patch.object(Path,'is_file',return_value=installed))
            st.enter_context(patch.object(pref,'_time_allowed',return_value=allowed))
            self.start=st.enter_context(patch.object(subprocess,'run',side_effect=error))
            self.fb=st.enter_context(patch.object(home,'Framebuffer',side_effect=StopIteration))
            try:return home.choose(-1,Mock(),sleeping)
            except StopIteration:
                self.fb.assert_called_once()
                return 'in_place'

    def test_return_uses_normal_service(self):
        for scope in ('0::/system.slice/kvmcomm.service','1:name=systemd:/system.slice/kvmcomm.service'):
            self.assertEqual(self.simulate(scope),4)
            self.fb.assert_not_called()
            self.start.assert_called_once()
            self.assertEqual(self.start.call_args.args[0],['/usr/bin/systemctl','--no-block',
                '--job-mode=fail','--no-ask-password','start','tid-panel.service'])
            self.assertTrue(self.start.call_args.kwargs['check'])
            self.assertEqual(main.desktop(Mock(),lambda *args:4),0)
            self.assertEqual(self.simulate('0::/system.slice/tid-panel.service'),'in_place')
            self.start.assert_not_called()

    def test_no_reentry_during_normal_use(self):
        vendor='0::/system.slice/kvmcomm.service'
        for scope,opts in ((vendor+'-other',{}),(vendor+'/child',{}),('0::/session.slice/kvmcomm.service',{}),
                           (vendor,dict(first=False)),(vendor,dict(sleeping=False)),(vendor,dict(installed=False))):
            self.assertEqual(self.simulate(scope,**opts),'in_place')
            self.start.assert_not_called()

    def test_isolation_hold_and_conflict(self):
        import subprocess
        vendor='0::/system.slice/kvmcomm.service'
        self.assertEqual(self.simulate(vendor,allowed=False),4)
        self.start.assert_not_called()
        self.fb.assert_not_called()
        for error in [OSError(),subprocess.TimeoutExpired('start',2),subprocess.CalledProcessError(1,'start')]:
            self.assertEqual(self.simulate(vendor,error=error),4)
            self.start.assert_called_once()
            self.fb.assert_not_called()


class Exit(ut.TestCase):
    def test_anywhere_and_tap(self):
        for point in [(0,0),(319,171),(20,34),(271,108),(106,123)]:
            x,y=point
            hold=home.HoldExit()
            hold.event(('down',x,y,4.),3.,4.,(0,7))
            self.assertEqual(hold.point,point)
            self.assertEqual(hold.event(('up',x,y,4.18),3.,4.18,None),'tap')
            hold.event(('down',x,y,5.),3.,5.,(0,7))
            hold.tick(10.)
            touch=self.touch()
            touch._state=lambda y=y,x=x:(True,[7],[(y,319-x)],0)
            self.assertTrue(hold.confirmed(touch,10.))
            self.assertEqual(hold.event(('up',x,y,10.),3.,10.,None),'cancel')
            self.assertFalse(hold.confirmed(touch,10.))

    def test_tap_shows_only_press_then_hold_takes_over(self):
        from lcd_engine import PressMotion
        hold=home.HoldExit()
        press=PressMotion()
        image=t.launcher(u.face,-1,(1,2,3))
        hold.event(('down',80,45,10.),9.,10.,(0,7))
        press.push(('sessions',(2,2,157,83),10.),10.)
        for now in (10.04,10.14,10.24,10.299):
            self.assertFalse(hold.tick(now))
            press.tick(now)
            frame=press.paint(image.copy())
            self.assertIsNotNone(ImageChops.difference(image,frame).getbbox())
            expected=frame.tobytes()
            hold.paint(frame,u.face)
            self.assertEqual(frame.tobytes(),expected)
        self.assertTrue(hold.tick(10.45))
        hold.paint(frame,u.face)
        self.assertNotEqual(frame.tobytes(),expected)
        self.assertTrue(hold.tick(15.))
        self.assertEqual(hold.frame,hold.frames)

    def test_press_uses_whole_row_but_preserves_original(self):
        from lcd_engine import PressMotion
        overlay=PressMotion()
        original=Image.new('RGB',(320,172),'#19191b')
        overlay.push(('info',(275,42,315,84),1.),1.,[('network',(3,42,315,84))])
        overlay.tick(1.13)
        active=overlay.paint(original.copy())
        self.assertEqual(ImageChops.difference(original,active).getbbox(),(3,42,316,85))
        overlay.release(1.15)
        overlay.tick(1.22)
        self.assertTrue(0<overlay.depth<1)
        overlay.tick(1.30)
        self.assertEqual(original.tobytes(),overlay.paint(original.copy()).tobytes())

    def touch(self):
        return NS(rearm=Mock(),parser=NS(previous_contact=(0,7),contact_interrupted=False),
                  _state=lambda:(True,[7],[(86,159)],0))

    def test_no_release_required(self):
        hold=home.HoldExit()
        self.assertEqual(hold.event(('down',160,86,10.),9,10.,(0,7)),'begin')
        touch=self.touch()
        for now in (12.,14.80,14.999):
            hold.tick(now)
            self.assertLess(hold.frame,hold.frames)
            self.assertFalse(hold.confirmed(touch,now))
        hold.tick(15.)
        self.assertTrue(hold.confirmed(touch,15.))
        for state in [(False,[-1]),(True,[10]),(True,[7,9])]:
            touch._state=lambda state=state:(*state,[(86,159)],0)
            self.assertFalse(hold.confirmed(touch,15.))
        touch._state=lambda:(True,[7],[(5,40)],0)
        self.assertFalse(hold.confirmed(touch,15.))
        touch._state=Mock(side_effect=OSError())
        self.assertFalse(hold.confirmed(touch,15.))

    def test_interruption_and_stale(self):
        for mid in [('move',185,81,11.),('cancel',160,86,11.),('down',160,86,11.),
                    ('up',160,86,9.),('move',144,86,11.),('up',160,86,14.999)]:
            hold=home.HoldExit()
            self.assertIsNone(hold.event(('down',160,86,8.),9.,10.,(0,7)))
            self.assertEqual(hold.event(('down',60,50,10.),9.,10.,(0,7)),'begin')
            hold.reset()
            hold.event(('down',160,86,10.),9,10.,(0,7))
            self.assertEqual(hold.event(mid,9,max(10.,mid[3]),(0,7)),'cancel')
            hold.tick(15.)
            self.assertFalse(hold.confirmed(self.touch(),15.))
        hold.event(('down',160,86,30.),29.,30.,(0,7))
        hold.tick(37.)
        self.assertIsNone(hold.start)

    def test_hold_render_and_cancel(self):
        hold=home.HoldExit()
        image=t.launcher(u.face,-1,(1,2,3))
        hold.event(('down',160,86,10.),9.,10.,(0,7))
        self.assertFalse(hold.tick(10.01))
        previous=None
        for now in (10.4,11.2,12.,14.95):
            self.assertTrue(hold.tick(now))
            frame=image.copy()
            hold.paint(frame,u.face)
            self.assertIsNotNone(ImageChops.difference(image,frame).getbbox())
            if previous:
                self.assertIsNotNone(ImageChops.difference(previous,frame).crop((0,48,320,161)).getbbox())
            previous=frame
        hold.cancel(14.95)
        hold.tick(15.07)
        self.assertTrue(0<hold.amount<1)
        hold.tick(15.25)
        self.assertFalse(hold.active)
        frame=image.copy()
        hold.paint(frame,u.face)
        self.assertIsNone(ImageChops.difference(image,frame).getbbox())

    def test_launcher_entry(self):
        self.launch()

    def test_queued_up_prevents_exit(self):
        with self.assertRaises(StopIteration):
            self.launch('up')

    def test_tap_still_opens_once_and_long_cancel_does_not_open(self):
        for seconds in (.14,.95,4.999):
            with self.assertRaises(StopIteration):
                self.launch(tap=seconds)
            self.assertEqual(self.menu.call_count,1 if seconds<.3 else 0)

    def test_clock_exit_and_release(self):
        self.launch(clock=True)
        for end,tap in [('up',None),(None,.18),(None,2.),(None,4.999)]:
            with self.assertRaises(StopIteration):
                self.launch(end,tap,clock=True)
            self.assertEqual(self.painted.called,tap==.18)
            self.menu.assert_not_called()

    def launch(self,end=None,tap=None,clock=False):
        self.assertEqual(Path(home.__file__).parent,C/'panel')
        self.assertEqual(Path(main.__file__).parent,C/'panel')
        now=[10.]
        nav=controls.Controls()
        nav.last=10.
        steps=iter([(.15,'down')]+[(.5,None)]*9+[(.375,None),(.125,None),(0,end)])
        if tap:
            before_up=max(.05,tap-.05)
            steps=iter([(.15,'down'),(before_up,None),(tap-before_up,'up'),(.12,None),(.18,None)])
        def read(*args):
            delta,kind=next(steps)
            now[0]+=delta
            if not kind:return [],[]
            nav.last=now[0]
            return [(kind,86,44,now[0])] if tap else [(kind,160,86,now[0])],[]
        d=NS(animate=True,transfers=[],card=None,log=False,live=False,offline=True,
             feed=Mock(),home_info=None,client=None,alerts_enabled=False,
             schedule=Mock(),view=lambda:(None,False),poll=Mock(),urgent=lambda:False,
             buttons=lambda:[('settings',(0,0,319,171))],
             paint=Mock(side_effect=lambda _:Image.new('RGB',(320,172))))
        self.painted=d.paint
        with ExitStack() as st:
            st.enter_context(patch.object(time,'monotonic',lambda:now[0]))
            st.enter_context(patch.object(home,'read_home',side_effect=read))
            st.enter_context(patch.object(pref,'account_count',return_value=0))
            st.enter_context(patch.object(pref,'load',return_value=dict(pref.DEFAULT,delay=5)))
            st.enter_context(patch.object(pref,'level',return_value=60))
            self.menu=st.enter_context(patch.object(pref,'settings',return_value=None))
            st.enter_context(patch.object(lcd,'read_route',return_value=(0,0,'ok')))
            st.enter_context(patch('panel.Screen',return_value=u))
            st.enter_context(patch.object(pref,'start_clock_watch'))
            st.enter_context(patch.object(home,'first_light',return_value=False))
            st.enter_context(patch.object(time,'time',lambda:1700000037.+now[0]-10.))
            result=home.run(-1,d,nav,Mock(),self.touch(),clock)
            self.assertAlmostEqual(now[0],15.15)
            self.assertEqual(result,4)
            self.assertEqual(main.desktop(d,lambda *args:result),0)
