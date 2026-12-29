import asyncio
from contextlib import nullcontext
import base64
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"server"),str(ROOT/"guard")]
import monitor_view as view
try:
    from PIL import Image
except ImportError:
    Image=None

class ViewTest(unittest.TestCase):
    def setUp(self):
        self.state=dict(mode=1,revision="a"*32,reason="mirrored",rotation=90)
        self.call=Mock(return_value=self.state)
        self.args=dict(monitor=1,revision=self.state["revision"])

    def grab(self,args):
        img=Image.new("RGB",(80,48),"blue")
        img.paste("red",(0,0,40,24))
        data=io.BytesIO()
        img.save(data,"JPEG",quality=95)
        return view._image_result(dict(width=80,height=48,captureId="test"),
            dict(type="image",mimeType="image/jpeg",data=base64.b64encode(data.getvalue()).decode()))

    def decode(self,res):
        return Image.open(io.BytesIO(base64.b64decode(res["content"][1]["data"])))

    @unittest.skipUnless(Image,"Pillow required")
    def test_select_image_and_crop(self):
        for turn,point in [(90,(36,16)),(180,(65,32)),(270,(12,65))]:
            self.state["rotation"]=turn
            out=view.switch(self.call,self.grab,self.args)
            meta=out["structuredContent"]
            self.assertTrue(meta["screenshot_ok"])
            self.assertEqual(meta["screenshot"]["captureId"],"test")
            im=self.decode(out)
            self.assertEqual(im.size,(80,48) if turn==180 else (48,80))
            self.assertGreater(im.getpixel(point)[0],200)
            crop=view.frame(self.call,self.grab,dict(x=point[0],y=point[1],w=5,h=5))
            self.assertGreater(self.decode(crop).getpixel((2,2))[0],200)
            self.assertEqual(crop["structuredContent"]["sourceWidth"],im.width)
            self.assertRaises(ValueError,view.frame,self.call,self.grab,dict(x=40,w=45,h=20))

    @unittest.skipUnless(Image,"Pillow required")
    def test_projection(self):
        del self.state["rotation"]
        self.state.update(reason="ready",projection=[48,80])
        shot=view.frame(self.call,self.grab,{})
        self.assertEqual(self.decode(shot).size,(48,80))
        self.call.side_effect=[self.state,dict(self.state,mode=2)]
        self.assertRaises(ValueError,view.frame,self.call,self.grab,{})

    def test_invalid_selection_rejected_before_inventory_request(self):
        call=Mock(side_effect=AssertionError("unexpected inventory read"))
        for bad in (None, {}, dict(monitor=2),dict(self.args,monitor=True),
                    dict(self.args,revision="x"*32),dict(self.args,monitor=65),dict(self.args,extra=True)):
            with self.subTest(params=bad), self.assertRaises(ValueError):
                view.switch(call,self.grab,bad)
        call.assert_not_called()

    def test_no_repeated_switch(self):
        out=view.switch(self.call,Mock(side_effect=OSError()),self.args)
        self.assertFalse(out["structuredContent"]["screenshot_ok"])
        self.assertEqual(sum(c.args[0]=="monitor_select" for c in self.call.call_args_list),1)

    @unittest.skipUnless(Image,"Pillow required")
    def test_previous_frame_is_discarded(self):
        old=dict(self.state,mode=2,rotation=0)
        first=self.grab({})
        first["structuredContent"]["captureId"]="old"
        latest=self.grab({})
        self.call.side_effect=[old,self.state,self.state]
        with patch.object(view.time,"sleep"):
            grab=Mock(side_effect=[first,latest])
            out=view.switch(self.call,grab,self.args)
            self.assertEqual(out["structuredContent"]["screenshot"]["captureId"],"test")
            self.assertEqual(grab.call_count,2)
            self.call.side_effect=[old,self.state,self.state]
            stale=view.switch(self.call,Mock(return_value=first),self.args)
            self.assertFalse(stale["structuredContent"]["screenshot_ok"])
            self.assertFalse(any(c["type"]=="image" for c in stale["content"]))

    @unittest.skipUnless(Image,"Pillow required")
    def test_border(self):
        canvas=Image.new("RGB",(640,360),"black")
        canvas.paste("white",(32,18,608,342))
        def wrap():
            buf=io.BytesIO()
            canvas.save(buf,"JPEG")
            return view._image_result({},dict(type="image",data=base64.b64encode(buf.getvalue())))
        self.assertTrue(view._in_transition(wrap()))
        canvas.paste("white",(0,0,640,360))
        self.assertFalse(view._in_transition(wrap()))
        self.call.side_effect=[self.state,self.state,self.state]
        with patch.object(view.time,"sleep") as pause:
            grab=Mock(side_effect=self.grab)
            self.assertTrue(view.switch(self.call,grab,self.args)["structuredContent"]["screenshot_ok"])
            pause.assert_not_called()
            self.assertEqual(grab.call_count,1)

    def test_pointer(self):
        native=Mock()
        self.call.side_effect=[self.state,{"ok":True}]
        view.absolute(self.call,native,"click_mouse",dict(mode="absolute",button="left",x=0.25,y=1))
        self.call.assert_called_with("monitor_point",dict(self.args,x=16384,y=65535))
        native.assert_called_once_with("click_mouse",dict(mode="relative",button="left",clicks=1))
        self.call.side_effect=[self.state,ValueError("Stale")]
        self.assertRaises(ValueError,view.absolute,self.call,native,"click_mouse",dict(button="left",x=.5,y=.7))
        self.assertEqual(native.call_count,1)
        for bad in (True,1.1,-.01,float("nan")):
            self.assertRaises(ValueError,view.absolute,self.call,native,"move_mouse",dict(x=bad,y=0))

    def test_guard(self):
        try:
            import guard_monitors as gm
        except ImportError:
            self.skipTest("aiohttp required")
        p=dict(self.args,tool="monitor_point",x=0,y=65535)
        def run(packet):return asyncio.run(gm.monitor_command(None,packet))
        with patch.object(gm,"monitor_response",new_callable=AsyncMock) as send:
            for bad in [dict(p,x=True),dict(p,y=-1),dict(p,buttons=1),dict(p,monitor=999)]:
                self.assertRaises(ValueError,run,bad)
            send.assert_not_called()
            self.state["monitors"]=[{"id":1}]
            unlocked=(200,{"state":"unlocked"})
            send.side_effect=[unlocked,(200,dict(self.state,mode=2))]
            self.assertIn("error",run(p))
            send.side_effect=[unlocked,(200,self.state),(200,{"ok":True})]
            self.assertTrue(run(p)["ok"])
            self.assertTrue(send.await_args.kwargs["verify_pointer"])
            self.assertEqual(send.await_args.args[2],dict(monitor=999,x=0,y=65535,buttons=0,wheelX=0,wheelY=0))
            for failure in [(503,None),(404,None),(502,None),(503,{"reason":gm._pointer_error("position-denied")})]:
                send.side_effect=[unlocked,(200,self.state),failure]
                self.assertIn("error",run(p))

    def test_usb_profile(self):
        try:
            import guard_monitors as gm
        except ImportError:
            self.skipTest("aiohttp required")
        for cidr,address in [("", "192.168.10.2"), ("192.168.10.0/24", "192.168.11.2"),
                             ("192.168.10.0/24", "192.168.10.255"), ("192.168.10.0/24", "192.168.10.0"),
                             ("192.168.0.0/16", "192.168.10.2"), ("192.0.2.0/24", "192.0.2.2")]:
            env={"TID_MONITOR_USB_CIDR":cidr,"NANOKVM_MONITOR_AGENT_IP":address}
            with patch.dict(gm.os.environ,env,clear=True),patch.object(gm.Path,'read_text') as read:
                self.assertEqual(asyncio.run(gm.monitor_response(None,None)),(503,None))
                read.assert_not_called()
        with patch.object(gm,"LEGACY_USB_CIDR","192.168.10.0/24"),patch.dict(gm.os.environ,
                  {"NANOKVM_MONITOR_AGENT_IP":"192.168.10.2","CREDENTIALS_DIRECTORY":"fixture"},clear=True), \
                patch.object(gm.Path,'read_text',return_value='bad') as read:
            self.assertEqual(asyncio.run(gm.monitor_response(None,None)),(503,None))
            read.assert_called_once()

    def test_pointer_agent_ack(self):
        try:
            import guard_monitors as gm
        except ImportError:
            self.skipTest("aiohttp required")
        http=Mock()
        response=AsyncMock(status=200,content_type="application/json")
        cm=AsyncMock()
        cm.__aenter__.return_value=response
        http.request.return_value=cm
        async def chunks(body):
            yield body
        target=("/input","application/json",256)
        env=dict(TID_MONITOR_USB_CIDR="192.168.10.0/24",NANOKVM_MONITOR_AGENT_IP="192.168.10.2",CREDENTIALS_DIRECTORY="fixture")
        with patch.dict(gm.os.environ,env),patch.object(gm.Path,"read_text",return_value="a"*32),patch.object(gm,"_usb_monitor",new_callable=AsyncMock,return_value="b"*32):
            for body,expected in [(b'{"ok":true}',200),(b'{"ok":1}',502),(b'{}',502),(b'{"ok":false}',502),(b'',502)]:
                response.content.iter_chunked=Mock(return_value=chunks(body))
                self.assertEqual(asyncio.run(gm.monitor_response(http,target,{},verify_pointer=True))[0],expected)
                self.assertEqual(http.request.call_args.kwargs["headers"]["X-TID-Verify-Pointer"],"1")
            response.status=503
            response.headers={"X-TID-Pointer":"position-changed"}
            code,info=asyncio.run(gm.monitor_response(http,target,{},verify_pointer=True))
            self.assertEqual(code,503)
            self.assertIn("did not match",info["reason"])
            self.assertNotIn("moved before",info["reason"])
            response.headers={"X-TID-Pointer":"private details"}
            code,info=asyncio.run(gm.monitor_response(http,target,{},verify_pointer=True))
            self.assertEqual(code,503)
            self.assertNotIn("private",str(info))
            self.assertEqual(asyncio.run(gm.monitor_response(http,target,{})),(502,None))
            self.assertNotIn("X-TID-Verify-Pointer",http.request.call_args.kwargs["headers"])

    def set_visual(self):
        self.console=Mock(return_value={"verified":True,"console_state":"unlocked"})
        self.native=Mock(return_value={"structuredContent":{"ok":True,"typed":3,"skippedCount":0,"skipped":"never echo"}})
        self.release=Mock()
        self.visual=dict(self.args,focus_verified=True,settleMs=0)
        self.shot=Mock(return_value=view._image_result({"captureId":"new"},{"type":"image","data":"jpeg"}))
        self.state["rotation"]=0

    def step(self,name,**args):
        return view.visual_step(self.call,self.console,self.native,self.shot,nullcontext,self.release,
                                name,dict(args,visual=self.visual))

    def test_preview_rejects_before_input(self):
        self.set_visual()
        for action,args,flag in [
                ("move_mouse",dict(mode="absolute",x=.5,y=.5),1),
                ("move_mouse",dict(mode="relative",deltaX=1,deltaY=2),True),
                ("click_mouse",dict(mode="absolute",button="left",x=.5,y=.5),True),
                ("press_keys",dict(keys=["KeyA"]),True)]:
            self.visual.update(pointerPreview=flag)
            self.assertRaises(ValueError,self.step,action,**args)
        self.call.assert_not_called()
        self.native.assert_not_called()
        self.shot.assert_not_called()

    @unittest.skipUnless(Image,"Pillow required")
    def test_fresh_preview(self):
        for turn, x, y, expected in [(0,0,0,(0,0)),(90,1,1,(60,640)),(0,.5,.5,(240,110))]:
            self.set_visual()
            self.state["rotation"]=turn
            self.visual.update(pointerPreview=True)
            data=io.BytesIO()
            Image.new("RGB",(960,540),"white").save(data,"JPEG")
            self.shot.return_value=view._image_result(dict(ok=True,captureId="new",width=960,height=540),
                dict(type="image",mimeType="image/jpeg",data=base64.b64encode(data.getvalue()).decode()))
            self.call.side_effect=[self.state,{"ok":True},self.state]
            result=self.step("move_mouse",mode="absolute",x=x,y=y)
            frame=result["structuredContent"]["frame"]
            self.assertEqual(result["content"][1]["mimeType"],"image/png")
            self.assertEqual(self.decode(result).size,(480,320))
            self.assertEqual(frame["capture"],dict(left=expected[0],top=expected[1],width=480,height=320))
            self.assertEqual(frame["captureId"],"new")
            self.assertEqual(frame["sourceWidth"],540 if turn else 960)
            self.shot.assert_called_once()
            self.native.assert_not_called()
            self.assertEqual(self.console.call_count,2)

    @unittest.skipUnless(Image,"Pillow required")
    def test_preview_identical_pixels(self):
        source=Image.effect_noise((800,600),80).convert("RGB")
        data=io.BytesIO()
        source.save(data,"JPEG",quality=65)
        shot=view._image_result(dict(ok=True,captureId="c",width=800,height=600),
             dict(type="image",mimeType="image/jpeg",data=base64.b64encode(data.getvalue()).decode()))
        crop=view._pointer_preview(shot,.5,.5)
        self.assertEqual(self.decode(crop).tobytes(), self.decode(shot).crop((160,140,640,460)).tobytes())
        shot["structuredContent"]["height"]=599
        self.assertRaises(ValueError,view._pointer_preview,shot,.5,.5)

    def test_bad_preview_never_replays(self):
        self.set_visual()
        self.visual.update(pointerPreview=True)
        self.call.side_effect=[self.state,{"ok":True},self.state]
        result=self.step("move_mouse",mode="absolute",x=.5,y=.5)
        self.assertFalse(result["structuredContent"]["screenshot_ok"])
        self.assertEqual([a.args[0] for a in self.call.call_args_list].count("monitor_point"),1)
        self.native.assert_not_called()
        self.assertFalse(any(c["type"]=="image" for c in result["content"]))

    def inspect_setup(self):
        self.set_visual()
        self.state["monitors"] = [{"id": self.state["mode"]}]
        self.console.return_value.update(console_session_id=3, console_account_sid="private")
        self.power = Mock(return_value=dict(power_led_on=True, hdmi_signal=True))
        self.authorized = Mock(return_value=True)
        self.shot.return_value["structuredContent"]["ok"] = True
        self.shot.return_value["content"][1]["mimeType"] = "image/jpeg"
        return lambda: view.inspect_desktop(self.call, self.console, self.power, self.shot, self.authorized)

    def test_read_only_desktop(self):
        reply = self.inspect_setup()()
        self.assertNotIn("private", str(reply))
        self.assertTrue(reply["structuredContent"]["screenshot_ok"])
        self.assertEqual(self.authorized.call_count, 2)
        self.assertEqual(self.console.call_count, 2)
        self.shot.assert_called_once()
        self.assertEqual(self.call.call_count, 2)
        for check in self.call.call_args_list:
            self.assertEqual(check.args, ("monitor_list", {}))
        self.assertEqual(self.power.call_count, 2)
        for check in self.power.call_args_list:
            self.assertEqual(check.args, ("host_power_status", {}))

    def test_desktop_unavailable_before_capture(self):
        for failure in ("lock", "display", "power", "auth"):
            observe = self.inspect_setup()
            if failure == "lock":
                self.console.return_value["console_state"] = "locked"
            if failure == "display":
                self.state["monitors"] *= 2
            if failure == "power":
                self.power.return_value["hdmi_signal"] = False
            if failure == "auth":
                self.authorized.return_value = False
            self.assertRaises(ValueError, observe)
            self.shot.assert_not_called()

    def test_desktop_change_discards_frame(self):
        for failure in ("session", "identity", "power", "auth", "capture", "geometry", "age"):
            observe = self.inspect_setup()
            self.call.side_effect = None
            if failure in ("session", "identity"):
                field = "console_session_id" if failure == "session" else "console_account_sid"
                initial = self.console.return_value
                self.console.side_effect = [initial, dict(initial, **{field:"different"})]
            if failure == "power":
                self.power.side_effect = [self.power.return_value, {}]
            if failure == "auth":
                self.authorized.side_effect = [True,False]
            if failure == "capture":
                self.shot.return_value["structuredContent"].pop("captureId")
            if failure == "geometry":
                self.call.side_effect = [self.state, dict(self.state, rotation=90)]
            with patch.object(view.time, "monotonic", side_effect=[0,.1,.2,2 if failure=="age" else .3]):
                self.assertRaises(ValueError, observe)
            self.shot.assert_called_once()

    def test_one_observation_per_action(self):
        self.set_visual()
        for action,args in [("press_keys",dict(keys=["Escape"])),("type_text",dict(text="abc")),
                            ("click_mouse",dict(mode="absolute",button="left",x=.5,y=.7)),
                            ("move_mouse",dict(mode="absolute",x=.2,y=.3)),("scroll_mouse",dict(deltaY=-1))]:
            self.call.side_effect=lambda name,_: self.state if name=="monitor_list" else {"ok":True}
            result=self.step(action,**args)
            self.assertTrue(result["structuredContent"]["screenshot_ok"])
            self.assertNotIn("never echo",str(result))
        self.assertEqual(self.shot.call_count,5)
        self.assertEqual(self.native.call_count,4)
        self.release.assert_not_called()

    def test_visual_relative_move(self):
        self.set_visual()
        self.state.update(reason="mirrored",rotation=0)
        steps=dict(mode="relative",deltaX=38,deltaY=-22)
        result=self.step("move_mouse",**steps)
        self.assertTrue(result["structuredContent"]["screenshot_ok"])
        self.native.assert_called_once_with("move_mouse",steps)
        self.shot.assert_called_once()
        for change in (dict(deltaX=True),dict(deltaY=-128),dict(deltaX=128),
                       dict(deltaX=0,deltaY=0),dict(x=.4),dict(button="left")):
            self.assertRaises(ValueError,self.step,"move_mouse",**dict(steps,**change))
        self.assertRaises(ValueError,self.step,"click_mouse",**steps)
        for change in (dict(reason="ready"),dict(rotation=90),dict(revision=""),
                       dict(rotation=None)):
            self.call.return_value=dict(self.state,**change)
            self.assertRaises(ValueError,self.step,"move_mouse",**steps)
        self.call.return_value=self.state
        self.console.return_value=dict(verified=True,console_state="locked")
        self.assertRaises(ValueError,self.step,"move_mouse",**steps)
        self.assertEqual(self.native.call_count,1)
        self.shot.assert_called_once()
        self.release.assert_not_called()

    def test_input_stops_with_context(self):
        self.set_visual()
        for state in ("unknown","locked","inactive"):
            self.console.return_value=dict(verified=True,console_state=state)
            self.assertRaises(ValueError,self.step,"press_keys",keys=["Enter"])
        self.console.return_value=dict(verified=True,console_state="unlocked")
        for invalid in ("", "a"*25, "line\n", "кириллица"):
            self.assertRaises(ValueError,self.step,"type_text",text=invalid)
        self.call.side_effect=[self.state,{"native":True},dict(self.state,mode=2)]
        self.assertRaises(ValueError,self.step,"click_mouse",mode="absolute",button="left",x=.1,y=.2)
        self.assertRaises(ValueError,self.step,"press_keys",keys=["Enter"])
        self.native.assert_not_called()
        self.shot.assert_not_called()

    def test_move_then_lock_prevents_click(self):
        self.set_visual()
        self.call.side_effect=[self.state,{"ok":True},self.state]
        self.console.side_effect=[self.console.return_value,dict(verified=True,console_state="locked")]
        with self.assertRaisesRegex(ValueError,"Click cancelled"):
            self.step("click_mouse",mode="absolute",button="left",x=.5,y=.7)
        self.native.assert_not_called()
        self.shot.assert_not_called()

    def test_identity_change_discards_frame_and_partial_input_does_not_repeat(self):
        self.set_visual()
        self.console.side_effect=[dict(self.console.return_value,console_session_id=i) for i in [3,4]]
        result=self.step("press_keys",keys=["Escape"])
        self.assertFalse(result["structuredContent"]["screenshot_ok"])
        self.assertEqual(len(result["content"]),1)
        self.console.side_effect=None
        self.native.return_value={"structuredContent":{"skippedCount":1}}
        with self.assertRaisesRegex(ValueError,"Do not replay"):
            self.step("type_text",text="test")
        self.release.assert_called_once()
        self.assertEqual(self.native.call_count,2)
        self.shot.assert_called_once()

    def test_visual_timings_no_duplicate_frame(self):
        self.set_visual()
        out=self.step("press_keys",keys=["Escape"])["structuredContent"]
        for field in ("preflightMs","actionMs","settleMs","captureMs","postprocessMs","totalMs"):
            self.assertGreaterEqual(out[field],0)
        self.shot.assert_called_once()

    def test_visual_typing_rate(self):
        self.set_visual()
        self.step("type_text",text="abc")
        self.native.assert_called_once_with("type_text",dict(text="abc",delayMs=4))
        for delay in (0,8,30,40):
            self.step("type_text",text="abc",delayMs=delay)
            self.native.assert_called_with("type_text",dict(text="abc",delayMs=delay))
        for invalid in (False,41,-1,None,"4"):
            self.assertRaises(ValueError,self.step,"type_text",text="abc",delayMs=invalid)
        self.assertEqual(self.native.call_count,5)

    def test_native_text_counts_without_ok_flag(self):
        self.set_visual()
        self.native.return_value={"structuredContent":{"typed":3,"skippedCount":0}}
        self.assertTrue(self.step("type_text",text="abc")["structuredContent"]["screenshot_ok"])
        with self.assertRaisesRegex(ValueError,"Do not replay"):
            self.step("type_text",text="abcd")
        self.assertEqual(self.native.call_count,2)
        self.shot.assert_called_once()

    def test_power_transition_no_pulses(self):
        off=dict(power_led_on=False,hdmi_signal=False)
        mid=dict(power_led_on=True,hdmi_signal=False)
        on=dict(power_led_on=True,hdmi_signal=True)
        for target,signal in [("video",on),("off_or_asleep",off)]:
            rpc=Mock(side_effect=[signal,mid,signal,signal])
            result=view.power_readback(rpc,dict(waitFor=target,timeoutMs=1500),lambda:True)
            self.assertTrue(result["matched"])
            self.assertEqual(result["samples"],4)
            self.assertGreaterEqual(result["observedMs"]-result["firstMatchMs"],90)
            for call in rpc.call_args_list:
                self.assertEqual(call.args,("host_power_status",{}))

    def test_capture_path_never_replays_on_revocation(self):
        raw={"structuredContent":dict(ok=True,source="pro-venc-mjpeg",captureId="live")}
        broker=Mock(return_value=raw)
        native=Mock()
        for decisions in [[False], [True,False]]:
            check=Mock(side_effect=decisions)
            self.assertRaises(ValueError,view.live_capture,broker,native,check,{})
        broker.assert_called_once()
        native.assert_not_called()
        self.assertIs(view.live_capture(broker,native,lambda:True,{}),raw)
        broker.side_effect=OSError()
        self.assertRaises(ValueError,view.live_capture,broker,native,Mock(side_effect=[True,False]),{})
        native.assert_not_called()
        view.live_capture(broker,native,lambda:True,{"quality":65})
        native.assert_called_once_with({"quality":65})
        view.live_capture(None,native,lambda:True,{})
        self.assertEqual(native.call_count,2)

    def test_power_deadline_invalid_and_revocation(self):
        rpc=Mock(return_value=dict(power_led_on=False,hdmi_signal=True))
        for bad in (dict(waitFor="on"), dict(timeoutMs=1), dict(waitFor="video",confirm=True),
                    dict(waitFor="video",timeoutMs=True),dict(waitFor="video",timeoutMs=25001)):
            self.assertRaises(ValueError,view.power_readback,rpc,bad,lambda:True)
        rpc.assert_not_called()
        args=dict(waitFor="video",timeoutMs=100)
        self.assertFalse(view.power_readback(rpc,args,lambda:True)["matched"])
        self.assertRaises(ValueError,view.power_readback,rpc,args,lambda:False)
        immediate=view.power_readback(rpc,{},lambda:True)
        self.assertTrue(immediate["hdmi_signal"])
        self.assertGreater(immediate["sampledAtMs"],0)
        rpc.return_value={}
        self.assertRaises(ValueError,view.power_readback,rpc,args,lambda:True)

    def test_no_replay_after_failure(self):
        self.set_visual()
        self.native.side_effect=OSError()
        with self.assertRaisesRegex(ValueError,"Do not replay"):
            self.step("press_keys",keys=["Escape"])
        self.native.assert_called_once()
        self.release.assert_called_once()
        self.native.side_effect=None
        self.call.side_effect=[self.state,dict(self.state,mode=2)]
        out=self.step("press_keys",keys=["Escape"])
        self.assertFalse(out["structuredContent"]["screenshot_ok"])
        self.assertEqual(len(out["content"]),1)
        self.assertEqual(self.native.call_count,2)
        self.call.side_effect=None
        self.console.side_effect=[dict(verified=True,console_state="unlocked"),dict(verified=True,console_state="locked")]
        self.assertFalse(self.step("type_text",text="abc")["structuredContent"]["screenshot_ok"])
        self.assertEqual(self.native.call_count,3)

    def test_schema_keeps_native_defaults(self):
        native={"name":"press_keys","inputSchema":{"properties":{"keys":{}},"required":["keys"]}}
        decorated=view.visual_schema(native)
        self.assertNotIn("visual",native["inputSchema"]["properties"])
        self.assertIn("visual",decorated["inputSchema"]["properties"])
        self.assertEqual(["keys"],decorated["inputSchema"]["required"])
        self.assertIn("hid_release",view.VISUAL_SCOPE)
        self.assertNotIn("visual",view.visual_schema(dict(native,name="screenshot"))["inputSchema"]["properties"])
