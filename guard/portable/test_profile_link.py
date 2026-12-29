"""Replay the panel event loop with fake Wi-Fi and no live hardware."""
from contextlib import ExitStack
from test_r25 import ut,temp,w,wp,lcd,u,Mock,patch,time,NS,C,Path
import net_scope as ns
import touch_ui
from controls import Controls

NAMES=[b'Phone',b'Home',b'Office',b'Travel']
BACK=(21,20)
class Links(ut.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(ns,'FILE',temp(self)/'settings'))
        stack.enter_context(patch.object(w,'permitted',return_value=True))
        stack.enter_context(patch.object(wp,'permitted',return_value=True))
        stack.enter_context(patch.object(wp,'MARK',NS(exists=lambda:False)))
        stack.enter_context(patch.object(wp,'valid_host',return_value=True))
        self.radio=Mock()
        self.radio.current.return_value=(NAMES[0],{})
        self.radio.auto.return_value=True
        self.radio.identify.return_value=(1,{b'ip_address':b'192.168.50.9'})
        self.radio.profiles.return_value={str(i).encode():(v,True) for i,v in enumerate(NAMES)}
        self.radio.results.return_value=[w.Network(raw,3,'WPA2',i==0) for i,raw in enumerate(NAMES[:-1])]
        stack.enter_context(patch.object(w,'Wifi',return_value=self.radio))
        self.live=stack.enter_context(patch.object(wp,'Live'))
        self.live.return_value.values.return_value=('ok','ok')
        self.frames=[]
        self.page=stack.enter_context(patch.object(lcd,'status_page',wraps=lcd.status_page))
        self.active=stack.enter_context(patch.object(lcd,'choose_network',wraps=lcd.choose_network))
        self.details=stack.enter_context(patch.object(wp,'details',wraps=wp.details))
        self.missing=stack.enter_context(patch.object(lcd,'unavailable',wraps=lcd.unavailable))
        self.assertEqual(Path(touch_ui.__file__), C/'panel/apps/Guard/touch_ui.py')
    def replay(self,actions):
        now=[0.0]
        events=iter(actions)
        nav=Controls()
        def step(*args):
            if nav.navigation.next is not None:
                now[0]+=args[-1]+.00001
                return [],[]
            # Compare the settled page before each gesture. Press feedback
            # deliberately adds intermediate frames after the last Back tap.
            self.frames.append(display.show.call_args.args[0].tobytes())
            now[0]+=.09
            e=next(events)
            if isinstance(e,tuple):
                x,y=e[:2]
                ex,ey=e[-2:]
                return [('down',x,y,now[0]),('up',ex,ey,now[0])],[]
            return [],[e]
        nav.read=step
        display=Mock()
        with patch.object(time,'monotonic',lambda:now[0]):
            lcd.show(nav,display,Mock(),u)
        self.paints=display.show.call_count
        self.assertIsNone(next(events,None))
        self.radio.join.assert_not_called()
        self.radio.pin.assert_not_called()
        self.radio.forget.assert_not_called()
        self.radio.scan.assert_not_called()
    def test_active(self):
        self.replay([(30,62),BACK,BACK])
        self.assertGreater(self.paints,len(self.frames))
        self.assertEqual(self.active.call_args.args[4].raw,NAMES[0])
        self.assertEqual(self.active.call_args.args[5],'192.168.50.9')
        self.assertEqual(self.frames[0],self.frames[-1])
        self.assertFalse(ns.FILE.exists())
        self.live.return_value.closed.set.assert_called_once()
    def test_arrow_saved(self):
        self.replay([(230,104),BACK,BACK])
        self.assertEqual(self.details.call_args.args[1].raw,NAMES[1])
        self.assertTrue(self.details.call_args.kwargs['saved'])
        self.assertFalse(ns.FILE.exists())
    def test_scrolled_absent(self):
        self.replay([(64,145,64,70),(55,146),BACK,BACK])
        self.assertEqual(self.missing.call_args.args[1],NAMES[3])
        self.assertEqual(self.page.call_args.args[2],1)
        self.assertEqual(self.frames[1],self.frames[-1])
        self.assertFalse(ns.FILE.exists())
    def test_return_after_toggle_in_card(self):
        ns.toggle_master(lambda:True)
        self.replay([(46,62),(265,148),BACK,BACK])
        self.assertEqual(ns.read(),(True,{ns.token(NAMES[0])}))
        self.assertNotEqual(self.frames[0],self.frames[-1])
    def test_switch_and_swipe(self):
        self.replay([(277,62),(276,146,276,66),(236,62,254,62),BACK])
        self.assertEqual(ns.read(),(False,{ns.token(NAMES[0])}))
        self.live.assert_not_called()
    def test_wheel_past_edge(self):
        self.replay([1]*4+['click',BACK,1,'click'])
        self.assertEqual(self.missing.call_args.args[1],NAMES[3])
        self.assertFalse(ns.FILE.exists())
    def test_wheel_switch_past_edge(self):
        self.replay([1]*4+['click',1,1,'click',BACK,1,'click'])
        self.assertEqual(ns.read(),(False,{ns.token(NAMES[3])}))
        self.live.assert_called_once()
        self.assertEqual(self.missing.call_args.args[1],NAMES[3])
    def test_saved_switch_touch(self):
        self.replay([(26,106),(265,105),BACK,BACK])
        self.assertEqual(ns.read(),(False,{ns.token(NAMES[1])}))
        self.radio.identify.assert_not_called()
    def test_saved_switch_dial(self):
        self.replay([1,1,'click',1,1,'click',BACK,-1,-1,'click'])
        self.assertEqual(ns.read(),(False,{ns.token(NAMES[1])}))
    def test_removed_while_editing(self):
        self.radio.profiles.side_effect=[self.radio.profiles.return_value]*3+[{},{}]
        self.replay([(26,106),(265,105),BACK])
        self.assertFalse(ns.FILE.exists())
    def wifi_pick(self,actions,pos=None,level=3):
        data=[w.Network(n,level,'WPA2',i==0) for i,n in enumerate(NAMES)]
        now=[0.0]
        events=iter(actions)
        nav=Controls()
        def step(*args):
            if nav.navigation.next is not None:
                now[0]+=args[-1]+.00001
                return [],[]
            now[0]+=.09
            e=next(events)
            if isinstance(e,tuple):
                return [('down',*e,now[0]),('up',*e,now[0])],[]
            return [],[e]
        nav.read=step
        def draw(ui,title,data,offset,tool,empty,focus,compact):
            return wp.listing(ui,data,offset,focus,known=NAMES[:2])
        with patch.object(time,'monotonic',lambda:now[0]):
            result=touch_ui.choose_row(nav,Mock(),Mock(),u,'Wi-Fi',data,
                position=pos,painter=draw,tool=('power','settings'))
        self.assertIsNone(next(events,None))
        return result
    def test_single_dial_stop_and_scroll(self):
        for i,raw in enumerate(NAMES):
            k,n=self.wifi_pick([1]*(i+1)+['click'])
            self.assertEqual((k,n.raw),('info',raw))
        for i,raw in enumerate(reversed(NAMES)):
            k,n=self.wifi_pick([1]*4+[-1]*i+['click'])
            self.assertEqual((k,n.raw),('info',raw))
        self.assertEqual(self.wifi_pick([1]*5+['click']),'back')
    def test_dial_restores_even_if_signal_changed(self):
        pos={}
        self.wifi_pick([1]*4+['click'],pos)
        self.assertEqual(pos['Wi-Fi'],2)
        k,n=self.wifi_pick([-1,'click'],pos,1)
        self.assertEqual((k,n.raw),('info',NAMES[2]))
    def test_wifi_touch_actions_stay_distinct(self):
        for x,key in ((22,'net'),(291,'info')):
            k,n=self.wifi_pick([(x,140)])
            self.assertEqual((k,n.raw),(key,NAMES[1]))
    def test_wifi_card_returns_without_scan_or_focus_jump(self):
        # The AP above Office has gone away while its card was open.
        data=self.radio.results.return_value
        self.radio.scan.return_value=data
        self.radio.results.return_value=[data[2]]
        events=iter([1,1,1,'click',BACK,'click',BACK,BACK])
        now=[0.0]
        nav=Controls()
        def step(*args):
            if nav.navigation.next is not None:
                now[0]+=args[-1]+.00001
                return [],[]
            now[0]+=.09
            e=next(events)
            if isinstance(e,tuple):return [('down',*e,now[0]),('up',*e,now[0])],[]
            return [],[e]
        nav.read=step
        with patch.object(time,'monotonic',lambda:now[0]),patch.object(wp,'progress',side_effect=lambda *a:a[-1]()) as spinner:
            wp.networks(nav,Mock(),Mock(),u,self.radio)
        self.assertIsNone(next(events,None))
        self.radio.scan.assert_called_once()
        spinner.assert_called_once()
        self.assertEqual([x.args[1].raw for x in self.details.call_args_list],[NAMES[2],NAMES[2]])
        self.radio.join.assert_not_called()
        self.assertFalse(ns.FILE.exists())
    def test_removed_while_list_open(self):
        self.radio.profiles.side_effect=[self.radio.profiles.return_value,{}]
        self.replay([(50,62),BACK])
        self.live.assert_not_called()
        self.assertFalse(ns.FILE.exists())

