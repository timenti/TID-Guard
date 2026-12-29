"""Exercise the MCP dispatcher on Linux with no input, power events or sign-in."""
import base64
import gzip
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

if sys.platform == 'linux':
    import mcp_extra as m
    from PIL import Image


@unittest.skipUnless(sys.platform == 'linux','Installed Linux broker required')
class Speed(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        p = Path(root.name)
        for n in ('desktop.lock', 'generation','usb.lock'):
            (p/n).touch()
        self.fakes=[]
        for obj,attr,value in [
                (m.nanokvm_control,'RUNTIME',p), (m.nanokvm_control,'STATE',p),
                (m,'RUN_VIEW',None), (m,'DISPLAY_STARTING',0.),
                (m,'STAGED_COMMAND',None), (m,'BOOT_DEADLINE',0.), (m,'power_rpc',Mock(side_effect=m.console_rpc)),
                (m,'monitor_call',Mock(return_value={'mode':2,'revision':'a'*32,'rotation':0})),
                (m.pc_unlock_v5,'status',Mock(return_value=dict(console_verified=True,console_state='unlocked',
                    console_account_sid='private',console_session_id='session'))),
                (m.pc_unlock_v5,'broker_unlock',Mock(return_value={})),
                (m.pc_unlock_v5,'broker_result',Mock(return_value={}))]:
            fake=patch.object(obj,attr,value)
            fake.start()
            self.addCleanup(fake.stop)
        self.h=object.__new__(m.MCPHandler)
        self.h.headers={}
        # A plain Mock advertises a fictitious "allowed" profile and windows_jobs.
        self.h.server=Mock(spec_set=['authorization'],authorization='test')
        self.h.reply=Mock()
        self.h.live_frame=Mock(return_value=self.shot(10))
        self.h.native_authorized=Mock(return_value=True)
        self.h.native_action=Mock(return_value={'structuredContent':{'ok':True,'typed':4,'skippedCount':0}})
        self.v=dict(monitor=2,revision='a'*32,focus_verified=True,settleMs=0)
        self.args=dict(focus_verified=True,visual=self.v,steps=[dict(keys=['ArrowLeft'])])

    def shot(self,value):
        data=io.BytesIO()
        Image.new('L',(160,90),value).save(data,'JPEG')
        return {'structuredContent':dict(ok=True,width=160,height=90,captureId=str(value)),
                'content':[dict(type='image',mimeType='image/jpeg',data=base64.b64encode(data.getvalue()).decode())]}

    def test_reads_during_desktop_lease(self):
        with m.nanokvm_control.desktop_activity():
            generation=m.nanokvm_control.desktop_generation()
            m.console_rpc('pc_status',{})
            m.console_rpc('pc_unlock_result',{})
            self.assertEqual(generation,m.nanokvm_control.desktop_generation())
            with self.assertRaises(ValueError):
                m.console_rpc('pc_unlock',{})
            m.pc_unlock_v5.broker_unlock.assert_not_called()
        with m.CONSOLE_LOCK:
            with self.assertRaises(ValueError):
                m.console_rpc('pc_status',{})

    def test_clock_transport_timing_includes_authorization(self):
        self.h.arrival_ns=1234000000
        m.pc_unlock_v5.broker_unlock.return_value=dict(verified=True,timing=dict(spaceMonoMs=1726))
        with patch.object(m.time,"monotonic_ns",return_value=2000000000), \
             patch.object(m.time,"time_ns",return_value=9999000000):
            self.h.call_extra({"id":4},"pc_unlock",{})
        out=self.h.reply.call_args.args[1]["result"]["structuredContent"]["timing"]
        self.assertEqual(out["requestToSpaceMs"],492)
        self.assertEqual(out["arrivalMonoMs"],1234)
        self.assertEqual(out["spaceAtMs"],9725)

    def test_receipt_spans_authorization_without_identifiers(self):
        self.h.arrival_ns=1234999999
        with patch.object(m.time,"monotonic_ns",return_value=1305000000):
            receipt=m._route_timing(self.h)
        self.assertEqual(receipt,dict(version=m.MCP_CURRENT,arrivalMonoMs=1234,
                                       replyMonoMs=1305,dispatchMs=70))

    def test_timing_does_not_grant_readiness(self):
        self.h.modern=True
        self.h.arrival_ns=m.time.monotonic_ns()
        self.h.call_extra({"id":8},"pc_status",{})
        out=self.h.reply.call_args.args[1]["result"]["structuredContent"]
        self.assertIn("transport",out)
        self.assertNotIn("readyMonoMs",out)
        self.h.live_frame.assert_not_called()
        self.h.native_action.assert_not_called()

    def test_no_timing_on_denial(self):
        self.h.modern=True
        self.h.arrival_ns=m.time.monotonic_ns()
        m.power_rpc.side_effect=ValueError("not available")
        self.h.call_extra({"id":9},"pc_status",{})
        out=self.h.reply.call_args.args[1]["result"]
        self.assertTrue(out["isError"])
        self.assertNotIn("structuredContent",out)
        self.h.native_action.assert_not_called()

    def test_preview_pause_shortens_only_observation(self):
        self.assertEqual(m._preview_pause(False,False,6),.18)
        self.assertLess(m._preview_pause(False,False,2),.18)
        for opening in (True,False):
            self.assertLess(m._preview_pause(opening,True,2),
                            m._preview_pause(opening,False,2))

    def test_lossless_image_delivery(self):
        body = {"jsonrpc":"2.0", "id":1, "result": self.shot(24)}
        image = body["result"]["content"][0]
        image["data"] *= 130
        self.assertGreater(len(image["data"]),32768)
        self.h.send_response = Mock()
        self.h.end_headers = Mock()
        def verify(encoding, compressed, session=None):
            output = {}
            self.h.send_header = lambda k,v: output.update({k:v})
            self.h.headers = {"Accept-Encoding":encoding}
            self.h.wfile = io.BytesIO()
            m.MCPHandler.reply(self.h,200,body,session)
            raw = self.h.wfile.getvalue()
            self.assertEqual(int(output["Content-Length"]),len(raw))
            self.assertEqual(output.get("Content-Encoding"),"gzip" if compressed else None)
            self.assertEqual(output["Cache-Control"],"no-store")
            self.assertEqual(json.loads(gzip.decompress(raw) if compressed else raw),body)
        for header in ("gzip","br, GZip; q=1.0", "gzip;q=0.25, identity"):
            verify(header,True)
        for header in ("","*","notgzip","gzip;q=0","gzip; q=0.000", "gzip, gzip;q=0", "gzip;q=2"):
            verify(header,False)
        verify("gzip",False,"session")
        body["result"]["structuredContent"]["command_id"]="fake"
        verify("gzip",False)

    def test_no_usb_reset_race(self):
        with m.nanokvm_control._file_lock('usb.lock',True):
            with self.assertRaises(ValueError):
                m.console_rpc('pc_status',{})
        m.pc_unlock_v5.status.assert_not_called()

    def test_visual(self):
        r=self.h.key_sequence(self.args)
        self.assertTrue(r['structuredContent']['screenshot_ok'])
        self.assertNotIn('private',json.dumps(r))
        self.h.native_action.assert_called_once()

    def test_wrong_monitor_or_unverified(self):
        for k,v in [('monitor',1),('focus_verified',False),('settleMs',True),('revision','b'*32)]:
            with self.assertRaises(ValueError):
                self.h.key_sequence(dict(self.args,visual=dict(self.v,**{k:v})))
        m.pc_unlock_v5.status.return_value['console_verified']=False
        with self.assertRaises(ValueError):
            self.h.key_sequence(self.args)
        self.h.native_action.assert_not_called()

    def test_discard_changed_session(self):
        good=m.pc_unlock_v5.status.return_value
        m.pc_unlock_v5.status.side_effect=[good,dict(good,console_session_id='other')]
        r=self.h.key_sequence(self.args)
        self.assertFalse(r['structuredContent']['screenshot_ok'])
        self.assertEqual(len(r['content']),1)
        self.h.native_action.assert_called_once()

    def test_no_input_replay(self):
        self.h.live_frame.side_effect=OSError()
        self.assertFalse(self.h.key_sequence(self.args)['structuredContent']['screenshot_ok'])
        self.h.native_action.assert_called_once()

    def test_one_button(self):
        m.power_rpc.side_effect=None
        m.power_rpc.return_value={'button_pressed':True}
        with patch.object(m.monitor_view,'power_readback',side_effect=ValueError()):
            self.h.call_extra({'id':1},'host_power_on',{'waitVideoMs':True})
            m.power_rpc.assert_not_called()
            self.h.call_extra({'id':1},'host_power_on',{'waitVideoMs':22000})
            m.power_rpc.assert_called_once_with('host_power_on',{})
            self.assertIn('observation_error',self.h.reply.call_args.args[1]['result']['structuredContent'])

    def test_early_release_returns_confirmed_led_without_another_press(self):
        off=dict(power_led_on=False,hdmi_signal=False,state='off_or_asleep')
        on=dict(power_led_on=True,hdmi_signal=False,state='on')
        m.power_rpc.side_effect=[dict(button_pressed=True,after=off),off,on]
        self.h.call_extra({'id':1},'host_power_on',{})
        out=self.h.reply.call_args.args[1]['result']['structuredContent']
        self.assertEqual(out['after'],on)
        self.assertTrue(out['button_pressed'])
        self.assertGreater(out['ledSampledAtMs'],0)
        self.assertEqual([x.args[0] for x in m.power_rpc.call_args_list],
                         ['host_power_on','host_power_status','host_power_status'])

    def test_readback_failure_does_not_retry_button(self):
        off=dict(power_led_on=False,hdmi_signal=False,state='off_or_asleep')
        m.power_rpc.side_effect=[dict(button_pressed=True,after=off),OSError()]
        self.h.call_extra({'id':1},'host_power_on',{})
        out=self.h.reply.call_args.args[1]['result']['structuredContent']
        self.assertTrue(out['button_pressed'])
        self.assertIn('observation_error',out)
        self.assertNotIn('ledSampledAtMs',out)
        self.assertEqual([x.args[0] for x in m.power_rpc.call_args_list],['host_power_on','host_power_status'])

    def test_coarse_clock_cannot_exceed_poll_budget(self):
        off=dict(power_led_on=False,hdmi_signal=False,state='off_or_asleep')
        out=dict(button_pressed=True,after=off)
        m.power_rpc.side_effect=lambda *a:off
        # A sampled clock can stay one tick behind the timer used by sleep.
        times=iter([0.,0.]+[.547]*48+[.56])
        with patch.object(m.time,'monotonic',side_effect=lambda:next(times,.56)), patch.object(m.time,'sleep'):
            m.observe_power_edge(out,lambda:True)
        self.assertGreater(m.power_rpc.call_count,0)
        self.assertLessEqual(m.power_rpc.call_count,29)
        self.assertTrue(all(c.args[0]=='host_power_status' for c in m.power_rpc.call_args_list))
        self.assertNotIn('ledSampledAtMs',out)

    def test_still_off_read_is_bounded_and_never_accepted(self):
        off=dict(power_led_on=False,hdmi_signal=False,state='off_or_asleep')
        m.power_rpc.side_effect=lambda *a:off
        out=dict(button_pressed=True,after=off)
        m.observe_power_edge(out,lambda:True)
        self.assertLessEqual(m.power_rpc.call_count,29)
        self.assertFalse(out['after']['power_led_on'])
        self.assertNotIn('ledSampledAtMs',out)
        m.power_rpc.reset_mock()
        m.observe_power_edge(dict(button_pressed=False,after=off),lambda:True)
        m.power_rpc.assert_not_called()

    def test_wait_for_observer_only_on_boot(self):
        unknown = {'code':'console_state_unverified','instance':'test','next_sequence':20}
        ready = dict(unknown,code='v5_card_ready',console_verified=True,verified=True,
                     agent_online=True,console_state='logon',state='ready',unlock_available=True)
        video = dict(power_led_on=True,hdmi_signal=True)
        m.power_rpc.side_effect = [unknown,unknown,video,video,ready,video]
        self.assertEqual(m.boot_status({},lambda:True),unknown)
        m.BOOT_DEADLINE=m.time.monotonic()+3
        out=m.boot_status({},lambda:True)
        self.assertEqual(out['observations'],2)
        self.assertEqual(out['code'],'v5_card_ready')
        self.assertEqual(out['startup'],'verified')
        self.assertLessEqual(out['videoReadMonoMs'],m.time.monotonic_ns()//1000000)
        self.assertTrue(out['video']['matched'])
        self.assertEqual(m.BOOT_DEADLINE,0)
        self.assertEqual([x.args[0] for x in m.power_rpc.call_args_list],
                         ['pc_status','pc_status','host_power_status','host_power_status','pc_status','host_power_status'])

    def test_video_wait_is_read_only_and_resumes(self):
        unknown = {'code':'console_state_unverified','instance':'test','next_sequence':20}
        video = dict(power_led_on=True,hdmi_signal=True)
        ready = dict(unknown,code='v5_card_ready',console_verified=True,verified=True,
                     agent_online=True,console_state='logon',state='ready',unlock_available=True)
        m.BOOT_DEADLINE=m.time.monotonic()+80
        m.power_rpc.side_effect=[unknown,unknown,unknown,ready,video]
        with patch.object(m.monitor_view,'power_readback',side_effect=[
                dict(video,matched=False,hdmi_signal=False),dict(video,matched=True)]):
            first=m.boot_status({},lambda:True)
            self.assertEqual(first['startup'],'waiting_video')
            self.assertEqual(m.power_rpc.call_count,1)
            second=m.boot_status({},lambda:True)
            self.assertEqual(second['startup'],'verified')
            self.assertEqual(second['observations'],3)
            self.assertFalse(m.BOOT_DEADLINE)
            self.assertTrue(all(c.args[0] in ('pc_status','host_power_status') for c in m.power_rpc.call_args_list))

    def test_boot_cancels_on_changed_state(self):
        unknown={'code':'console_state_unverified','instance':'test','next_sequence':20}
        ready=dict(unknown,code='v5_card_ready',console_verified=True,verified=True,
                   agent_online=True,console_state='locked',state='ready',unlock_available=True)
        video=dict(power_led_on=True,hdmi_signal=True,matched=True)
        for state,signal in [(dict(ready,next_sequence=21),video),(dict(ready,instance='other'),video),
                (ready,dict(video,hdmi_signal=False)),(dict(ready,console_verified=False),video),
                (dict(ready,agent_online=False),video),(dict(ready,console_state='unknown'),video)]:
            m.BOOT_DEADLINE=m.time.monotonic()+5
            m.power_rpc.side_effect=[unknown,state,signal]
            with patch.object(m.monitor_view,'power_readback',return_value=video),self.assertRaises(ValueError):
                m.boot_status({},lambda:True)
        m.BOOT_DEADLINE=m.time.monotonic()+5
        m.power_rpc.side_effect=[unknown]
        with patch.object(m.monitor_view,'power_readback',return_value=video),self.assertRaises(ValueError):
            m.boot_status({},Mock(side_effect=[True,False]))
        self.assertFalse(m.BOOT_READ.locked())
        self.h.native_action.assert_not_called()
        m.pc_unlock_v5.broker_unlock.assert_not_called()

    def test_stop_on_ambiguity_or_revoke(self):
        m.BOOT_DEADLINE=m.time.monotonic()+3
        m.power_rpc.side_effect=[{'code':'profile_required'},{'code':'console_state_unverified'}]
        self.assertEqual(m.boot_status({},lambda:True)['code'],'profile_required')
        with self.assertRaises(ValueError):
            m.boot_status({},lambda:False)
        self.assertEqual(m.power_rpc.call_count,2)

    def start_display(self):
        m.DISPLAY_STARTING=m.time.monotonic()+m.DISPLAY_WINDOW
        m.power_rpc.side_effect=lambda name,_: (dict(power_led_on=True,hdmi_signal=True)
            if name=='host_power_status' else m.pc_unlock_v5.status({}))
        return dict(mode=2,revision='a'*32,rotation=0,monitors=[dict(id=2)])

    def test_local_display_startup(self):
        valid=self.start_display()
        m.monitor_call.side_effect=[ValueError('TID Host unavailable'),dict(monitors=[]),valid,valid,valid]
        with patch.object(m.time,'sleep') as sleep:
            result=m._desktop_snapshot(self.h)
        info=result['structuredContent']
        self.assertEqual(info['displayChecks'],3)
        counters=info['displayStartup']
        self.assertEqual((counters['unavailable'],counters['empty']),(1,1))
        self.assertIsNotNone(counters['lastUnavailableMs'])
        self.assertIsNotNone(counters['lastEmptyMs'])
        self.assertEqual(sleep.call_count,2)
        self.assertTrue(info['screenshot_ok'])
        self.assertNotIn('private',str(result))
        self.assertEqual(m.DISPLAY_STARTING,0.)
        self.h.live_frame.assert_called_once()
        self.h.native_action.assert_not_called()

    def test_display_poll_includes_probe_time(self):
        self.assertAlmostEqual(m._display_poll_pause(.17),.14)
        self.assertAlmostEqual(m._display_poll_pause(.25),.075)
        self.assertAlmostEqual(m._display_poll_pause(1.),.075)

    def test_display_time_accounting(self):
        valid=self.start_display()
        state=[100.]
        def advance(seconds):
            state[0]+=seconds
        def monitor(*args,**kwargs):
            advance(.015)
            if state[0]<100.50:
                raise ValueError('TID Host unavailable')
            return valid
        def permission():
            advance(.15)
            return True
        stats={}
        m.DISPLAY_STARTING=99.+m.DISPLAY_WINDOW
        m.monitor_call.side_effect=monitor
        with patch.object(m.time,'monotonic',side_effect=lambda:state[0]), patch.object(m.time,'sleep',side_effect=advance):
            _,count,elapsed=m._wait_display(permission,stats)
        self.assertEqual((count,elapsed),(3,785))
        self.assertEqual(stats,dict(unavailable=2,empty=0,lastUnavailableMs=475,lastEmptyMs=None,
                                   finalQueryMs=15,checksMs=450,inventoryMs=45,sleepMs=290,sinceLoginResultMs=1000))
        self.h.live_frame.assert_not_called()
        self.h.native_action.assert_not_called()

    def test_display_wait_cancelled_during_poll(self):
        self.start_display()
        m.monitor_call.side_effect=ValueError("TID Host unavailable")
        with patch.object(m.time,'sleep',side_effect=lambda _:setattr(m,'DISPLAY_STARTING',0.)):
            with self.assertRaisesRegex(ValueError,'cancelled'):
                m._desktop_snapshot(self.h)
        m.monitor_call.assert_called_once()
        self.h.live_frame.assert_not_called()
        self.assertFalse(m.DISPLAY_READ.locked())

    def test_no_retry_wrong_peer(self):
        self.start_display()
        m.monitor_call.side_effect=ValueError("Unexpected monitor service")
        with self.assertRaisesRegex(ValueError,'Unexpected'):
            m._desktop_snapshot(self.h)
        m.monitor_call.assert_called_once()
        self.h.live_frame.assert_not_called()

    def test_shell_scheduling_only_after_startup(self):
        state=self.start_display()
        m.monitor_call.return_value=state
        self.h.live_frame.side_effect=[self.shot(1),self.shot(2),self.shot(3)]
        with patch.object(m,'_tray_drawn',side_effect=[False,True]) as hint,patch.object(m.time,'sleep'):
            data=m._desktop_snapshot(self.h)['structuredContent']
            self.assertEqual(data['shellChecks'],2)
            self.assertEqual(data['frame']['captureId'],'2')
            self.assertTrue(data['shellHint'])
            self.assertEqual(m._desktop_snapshot(self.h)['structuredContent']['frame']['captureId'],'3')
            self.assertEqual(hint.call_count,2)
            self.h.native_action.assert_not_called()

    def test_shell_abort_on_display_change(self):
        state=self.start_display()
        other=dict(state,revision='f'*32)
        m.monitor_call.side_effect=[state,state,state,other,other]
        with patch.object(m,'_tray_drawn',return_value=False),patch.object(m.time,'sleep'):
            with self.assertRaisesRegex(ValueError,'Display changed'):
                m._desktop_snapshot(self.h)
        self.h.native_action.assert_not_called()

    def test_shell_never_waits_forever(self):
        m.monitor_call.return_value=self.start_display()
        with patch.object(m,'_tray_drawn',return_value=False),patch.object(m.time,'sleep'):
            result=m._desktop_snapshot(self.h)['structuredContent']
            self.assertLessEqual(result['shellChecks'],12)
            self.assertFalse(result['shellHint'])
        self.h.native_action.assert_not_called()

    def test_shell_indicator_scales(self):
        for w,h in [(1280,720),(1920,1080),(3840,2160)]:
            im=Image.new('L',(w,h),30)
            shot=self.shot(3)
            for drawn in (False,True):
                if drawn:
                    for x in range(int(.87*w),int(.95*w),max(6,w//150)):
                        im.paste(242,(x,int(.971*h),x+4,int(.990*h)))
                data=io.BytesIO()
                im.save(data,'JPEG')
                shot['content'][0]['data']=base64.b64encode(data.getvalue()).decode()
                self.assertEqual(m._tray_drawn(shot),drawn)

    def test_display_reject_changed_or_revoked(self):
        valid=self.start_display()
        user=m.pc_unlock_v5.status({})
        m.pc_unlock_v5.status.side_effect=[user,dict(user,console_session_id='changed')]
        m.monitor_call.side_effect=[ValueError("TID Host unavailable"),valid]
        with patch.object(m.time,'sleep'),self.assertRaisesRegex(ValueError,'changed'):
            m._desktop_snapshot(self.h)
        self.h.native_authorized.return_value=False
        with self.assertRaisesRegex(ValueError,'cancelled'):
            m._desktop_snapshot(self.h)
        m.monitor_call.assert_called_once()
        self.h.live_frame.assert_not_called()

    def test_display_timeout_no_fallback(self):
        self.start_display()
        m.monitor_call.side_effect=ValueError('TID Host unavailable')
        with patch.object(m.time,'sleep'),self.assertRaisesRegex(ValueError,'timeout'):
            m._desktop_snapshot(self.h)
        self.assertLessEqual(m.monitor_call.call_count,40)
        self.h.live_frame.assert_not_called()

    def open_prompt(self):
        self.h.live_frame.side_effect=[self.shot(i) for i in [3,5,170,171]]
        with patch.object(m.time,'sleep'):
            data=self.h.desktop_action('windows_open_run',{})['structuredContent']
        self.assertTrue(data['settled'])
        self.assertEqual(data['frames'],3)
        self.h.native_action.assert_called_once()

    def test_prompt_changed_before_typing(self):
        self.open_prompt()
        self.h.live_frame.side_effect=[self.shot(24)]
        with self.assertRaisesRegex(ValueError,'Desktop changed'):
            self.stage()
        with self.assertRaisesRegex(ValueError,'preview invalid'):
            self.stage()
        self.h.native_action.assert_called_once()
        self.assertIsNone(m.STAGED_COMMAND)

    def test_prompt_stale_or_revised_before_typing(self):
        self.open_prompt()
        self.h.live_frame.side_effect=[self.shot(171)]
        with self.assertRaisesRegex(ValueError,'advanced'):
            self.stage()
        self.h.native_action.assert_called_once()

    def test_prompt_wrong_revision(self):
        self.open_prompt()
        m.monitor_call.return_value.update(revision='b'*32)
        with self.assertRaisesRegex(ValueError,'monitor changed'):
            self.stage()
        self.h.native_action.assert_called_once()

    def test_prompt_focus_loss_before_enter(self):
        self.open_prompt()
        self.h.live_frame.side_effect=[self.shot(i) for i in [172,160,20]]
        token=self.stage()
        with self.assertRaisesRegex(ValueError,'Desktop changed'):
            self.h.desktop_action('windows_execute_command',dict(command_id=token,confirm=True))
        self.assertIsNone(m.STAGED_COMMAND)
        self.assertEqual(self.h.native_action.call_count,2)

    def test_prompt_once_with_rechecks(self):
        self.open_prompt()
        self.h.live_frame.side_effect=[self.shot(i) for i in [172,160,161,4]]
        with patch.object(m.time,'sleep'):
            token=self.stage()
            result=self.h.desktop_action('windows_execute_command',dict(command_id=token,confirm=True,after='frame'))
        self.assertTrue(result['structuredContent']['guardChecked'])
        self.assertTrue(result['structuredContent']['enter_sent'])
        self.assertEqual(self.h.native_action.call_count,3)
        self.assertIsNone(m.STAGED_COMMAND)

    def test_prompt_never_settles(self):
        with patch.object(m.time,'sleep'):
            result=self.h.desktop_action('windows_open_run',{})
        self.assertFalse(result['structuredContent']['settled'])
        with self.assertRaisesRegex(ValueError,'preview invalid'):
            self.stage()
        self.h.native_action.assert_called_once()

    def dialog(self, seq, popup=False, covered=False):
        im=Image.new("L",(960,540),28)
        im.paste(232,(15,398,240,502))
        if popup:
            im.paste(142,(750,350,930,480))
        if covered:
            im.paste(35,(50,415,230,485))
        data=io.BytesIO()
        im.save(data,"JPEG")
        return dict(structuredContent=dict(width=960,height=540,ok=True,captureId=str(seq)),
                    content=[dict(type="image",mimeType="image/jpeg",data=base64.b64encode(data.getvalue()).decode())])

    def dialog_start(self):
        self.h.live_frame.side_effect=[self.shot(28),self.dialog(1),self.dialog(2)]
        with patch.object(m.time,'sleep'):
            self.h.desktop_action("windows_open_run",{})
        self.assertTrue(m.RUN_VIEW[-1][-1])

    def test_review_new_screen_no_input(self):
        self.dialog_start()
        self.h.live_frame.side_effect=[self.dialog(3,True),self.dialog(4,True),self.dialog(5,True)]
        params=dict(command="test",input_verified=True)
        info=self.h.desktop_action("windows_stage_command",params)["structuredContent"]
        self.assertTrue(info["reviewRequired"])
        self.assertNotIn("command_id",info)
        self.assertFalse(info["staged"])
        self.h.native_action.assert_called_once()
        self.assertTrue(self.stage())

    def test_review_changed_inside_veto(self):
        self.dialog_start()
        self.h.live_frame.side_effect=[self.dialog(3,True,True)]
        with self.assertRaisesRegex(ValueError,"Dialog changed"):
            self.stage()
        self.h.native_action.assert_called_once()

    def test_review_enter_new_id_same_expiry(self):
        self.dialog_start()
        self.h.live_frame.side_effect=[self.dialog(3),self.dialog(4),self.dialog(5,True),
                                       self.dialog(6,True),self.shot(150)]
        old=self.stage()
        expiry=m.STAGED_COMMAND[2]
        info=self.h.desktop_action("windows_execute_command",dict(command_id=old,confirm=True))["structuredContent"]
        self.assertTrue(info["reviewRequired"])
        self.assertFalse(info["enter_sent"])
        self.assertNotEqual(info["command_id"],old)
        self.assertEqual(expiry,m.STAGED_COMMAND[2])
        self.assertEqual(self.h.native_action.call_count,2)
        with patch.object(m.time,'sleep'):
            data=self.h.desktop_action("windows_execute_command",dict(command_id=info["command_id"],confirm=True,after="frame"))
        self.assertTrue(data["structuredContent"]["enter_sent"])
        self.assertEqual(self.h.native_action.call_count,3)

    def test_denial_spends_review(self):
        self.dialog_start()
        self.h.live_frame.side_effect=[self.dialog(3),self.dialog(4),self.dialog(5,True)]
        old=self.stage()
        info=self.h.desktop_action("windows_execute_command",dict(command_id=old,confirm=True))["structuredContent"]
        for confirm in [False, True]:
            with self.assertRaises(ValueError):
                self.h.desktop_action("windows_execute_command",dict(command_id=info["command_id"],confirm=confirm))
        self.assertEqual(self.h.native_action.call_count,2)
        self.assertIsNone(m.STAGED_COMMAND)

    def test_review_cannot_chain(self):
        self.dialog_start()
        self.h.live_frame.side_effect=[self.dialog(3),self.dialog(4),self.dialog(5,True),self.dialog(6)]
        old=self.stage()
        info=self.h.desktop_action("windows_execute_command",dict(command_id=old,confirm=True))["structuredContent"]
        with self.assertRaisesRegex(ValueError,'Desktop changed'):
            self.h.desktop_action("windows_execute_command",dict(command_id=info["command_id"],confirm=True))
        self.assertIsNone(m.STAGED_COMMAND)
        self.assertEqual(self.h.native_action.call_count,2)

    def test_legacy_observations(self):
        for cmd,expected in [('shutdown.exe /s /t 0','off_or_asleep'),('editor /B','view_change'),
                             ('echo a b','frame')]:
            self.h.native_action.return_value['structuredContent']['typed']=len(cmd)
            self.h.desktop_action('windows_stage_command',dict(command=cmd,input_verified=True))
            self.assertEqual(m.STAGED_COMMAND[-1],expected)
            self.assertNotIn(cmd,str(m.STAGED_COMMAND))
        self.assertEqual(self.h.native_action.call_count,3)

    def stage(self):
        return self.h.desktop_action('windows_stage_command',dict(command='test',input_verified=True))['structuredContent']['command_id']

    def test_no_stage_without_image(self):
        self.h.live_frame.side_effect=OSError()
        with self.assertRaises(KeyError):
            self.stage()
        self.assertIsNone(m.STAGED_COMMAND)

    def test_changes_not_credentials(self):
        token=self.stage()
        self.h.live_frame.side_effect=[self.shot(i) for i in [3,6,179,181]]
        out=self.h.desktop_action('windows_execute_command',dict(command_id=token,confirm=True,after='view_change'))
        self.assertTrue(out['structuredContent']['viewChanged'])
        self.assertEqual(out['structuredContent']['frames'],4)
        self.assertEqual(self.h.native_action.call_count,2)

    def test_off_wait_no_lock_no_replay(self):
        token=self.stage()
        def watch(*_):
            with m.nanokvm_control.desktop_activity():
                return {'matched':True,'state':'off_or_asleep'}
        params=dict(command_id=token,confirm=True,after='off_or_asleep')
        with patch.object(m.monitor_view,'power_readback',side_effect=watch):
            with self.assertRaises(ValueError):
                self.h.desktop_action('windows_execute_command',dict(params,after='bad'))
            with self.assertRaises(ValueError):
                self.h.desktop_action('windows_execute_command',dict(params,confirm=False))
            token=self.stage()
            params['command_id']=token
            result=self.h.desktop_action('windows_execute_command',params)
            self.assertTrue(result['structuredContent']['power']['matched'])
            with self.assertRaises(ValueError):
                self.h.desktop_action('windows_execute_command',params)
            self.assertEqual(self.h.native_action.call_count,3)

if __name__=='__main__':
    unittest.main()
