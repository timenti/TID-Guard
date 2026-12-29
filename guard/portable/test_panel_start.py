"""Reproduce the observed cold-start failure without opening a device."""
from contextlib import ExitStack
from test_r25 import ut, patch, Mock, NS, C, Path, u
import sys
sys.path[:0]=[str(C/'panel'),str(C/'panel/apps/Guard')]
import home_loop as home
import lcd_engine
from hardware import TouchParser


class PanelStart(ut.TestCase):
    def setUp(self):
        self.assertIn(C,Path(home.__file__).parents)
        self.display=Mock()
        self.now=0.
        self.error=home.ApprovalError('uncertain_touch_state')
        self.idle=Mock(fd=8,parser=NS(touching=False))
        stack=ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(lcd_engine,'face',u.face))
        stack.enter_context(patch.object(home,'time',NS(monotonic=lambda:self.now,sleep=self.sleep)))
        self.device=stack.enter_context(patch.object(home,'TouchDevice'))
        self.wait=stack.enter_context(patch.object(home,'select',Mock())).select
        self.wait.side_effect=self.quiet

    def sleep(self,delay):
        self.now+=delay

    def quiet(self,read,write,error,delay):
        self.sleep(delay)
        return [],[],[]

    def test_normal_no_delay(self):
        self.device.return_value=self.idle
        self.assertIs(home.startup_touch(self.display),self.idle)
        self.device.assert_called_once_with()
        self.assertEqual(self.now,0)
        self.display.show.assert_not_called()
        self.idle.rearm.assert_not_called()

    def test_cold_inconsistent_then_held_then_released(self):
        held=Mock(parser=NS(touching=True))
        unstable=Mock(fd=3,parser=NS(touching=False))
        unstable.rearm.side_effect=self.error
        self.device.side_effect=[self.error,held,unstable,self.idle]
        self.assertIs(home.startup_touch(self.display),self.idle)
        held.close.assert_called_once()
        unstable.close.assert_called_once()
        self.idle.close.assert_not_called()
        self.idle.rearm.assert_called_once()

    def test_strict_parser_still_refuses_ambiguous_frames(self):
        samples=iter([(True,[-1,-1]),(False,[4,-1]),(True,[4,7]),(False,[-1,-1])])
        def open_sensor():
            pressed,ids=next(samples)
            return Mock(fd=5,parser=TouchParser(2,initial_touch=pressed,initial_ids=ids))
        self.device.side_effect=open_sensor
        sensor=home.startup_touch(self.display)
        self.assertEqual(self.device.call_count,4)
        self.assertFalse(sensor.parser.touching)
        self.assertIsNone(sensor.parser.previous_contact)
        sensor.events.assert_not_called()
        sensor.rearm.assert_called_once()

    def test_queued_input_before_or_after_rearm(self):
        for replies in (([5],),([],[5])):
            noisy=Mock(fd=5,parser=NS(touching=False))
            self.device.side_effect=[self.error,noisy,self.idle]
            self.wait.side_effect=[(v,[],[]) for v in (*replies,[],[])]
            self.assertIs(home.startup_touch(self.display),self.idle)
            noisy.close.assert_called_once()
            noisy.events.assert_not_called()

    def test_new_contact_during_rearm(self):
        changed=Mock(fd=4,parser=NS(touching=False))
        changed.rearm.side_effect=lambda:setattr(changed.parser,'touching',True)
        self.device.side_effect=[self.error,changed,self.idle]
        self.assertIs(home.startup_touch(self.display),self.idle)
        changed.close.assert_called_once()

    def test_timeout_preserves_failure(self):
        self.device.side_effect=self.error
        with self.assertRaisesRegex(home.ApprovalError,'uncertain_touch_state'):
            home.startup_touch(self.display)
        self.assertTrue(5.8<=self.now<=6)
        self.display.show.assert_called_once()
        self.assertEqual(self.display.show.call_args.args[0].size,(320,172))
        self.assertLess(self.device.call_count,80)

    def test_never_retry_invalid_device_or_input(self):
        for tag in ('unexpected_input_device','invalid_touch_coordinate','input_flood',
                    'invalid_touch_slot','unexpected_input_geometry','uncertain_input'):
            self.device.reset_mock()
            self.device.side_effect=home.ApprovalError(tag)
            with self.assertRaisesRegex(home.ApprovalError,tag):
                home.startup_touch(self.display)
            self.device.assert_called_once()
        self.device.side_effect=[self.error,OSError('offline')]
        with self.assertRaisesRegex(OSError,'offline'):
            home.startup_touch(self.display)

    def test_no_retry_after_leaving_clock(self):
        self.device.side_effect=self.error
        with patch.object(home,'Framebuffer',return_value=self.display):
            with self.assertRaisesRegex(home.ApprovalError,'uncertain_touch_state'):
                home.choose(0,None,sleeping=False)
        self.device.assert_called_once()
        self.display.close.assert_called_once()
