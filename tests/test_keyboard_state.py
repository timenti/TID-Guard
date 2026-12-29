import ast
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, AsyncMock

ROOT = Path(__file__).resolve().parents[1]
path = Path(os.environ.get("TEST_MONITORS", ROOT/"guard/guard_monitors.py"))
spec = importlib.util.spec_from_file_location("monitors", path)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
source = (ROOT/"server/mcp_extra.py").read_text("utf8")
_scope = dict(globals())
exec(source[source.index("_keyboard = threading.local()"):source.index("# Local monitor tools.")], _scope)
_note_keyboard = _scope["_note_keyboard"]
_latest_keyboard = _scope["_latest_keyboard"]
_check_ascii_command = _scope["_check_ascii_command"]
_add_keyboard = _scope["_add_keyboard"]
sample = dict(layout="04090409", capsLock=False, numLock=True, scrollLock=False)
state = dict(mode=1, revision="a"*32, reason="mirrored", rotation=0,
             monitors=[dict(name="Example",id=1,hdmi=False)])


class KeyboardState(unittest.TestCase):
    def setUp(self):
        _note_keyboard(None)

    def test_strict(self):
        for bad in [None, [], {}, dict(sample, capsLock=0), dict(sample, layout="00000000"),
                    dict(sample, layout="bad"), dict(sample, text="ignored"),dict(sample, numLock="true")]:
            self.assertIsNone(guard._keyboard_sample(bad))
            _note_keyboard(bad)
            self.assertIsNone(_latest_keyboard())

    def test_clear_and_expire(self):
        _note_keyboard(guard._keyboard_sample(sample))
        self.assertEqual(_latest_keyboard()["language"], "en-US")
        with patch.object(time,"monotonic",return_value=time.monotonic()+2):
            self.assertIsNone(_latest_keyboard())
        _note_keyboard(dict(sample, languageId="0419"))
        self.assertIsNone(_latest_keyboard())

    def test_no_cross_thread_reuse(self):
        _note_keyboard(guard._keyboard_sample(sample))
        values=[]
        t=threading.Thread(target=lambda:values.append(_latest_keyboard()))
        t.start()
        t.join()
        self.assertEqual(values,[None])

    def test_run_validation(self):
        for kb in (sample, None):
            _note_keyboard(guard._keyboard_sample(kb))
            _check_ascii_command()
        for kb in (dict(sample, layout="04190419"),dict(sample,capsLock=True),dict(sample, layout="f0010409")):
            _note_keyboard(guard._keyboard_sample(kb))
            with self.assertRaisesRegex(ValueError,"No input sent"):
                _check_ascii_command()

    def test_scope_and_output(self):
        _note_keyboard(guard._keyboard_sample(dict(sample,layout="04190419")))
        for name,ok in (("press_keys",True),("hid_key_sequence",True),("windows_open_run",True),
                        ("monitor_list",True),("pc_status",False),("pc_unlock",False),("file_read",False)):
            o=dict(content=[dict(type="text",text="{}")],structuredContent={})
            _add_keyboard(name,o)
            self.assertEqual(ok,"keyboard" in o["structuredContent"])
            self.assertEqual(o["structuredContent"],json.loads(o["content"][0]["text"]))
            if ok:self.assertEqual(o["structuredContent"]["keyboard"]["language"],"ru-RU")
        o=dict(structuredContent={"screenshot_ok":False})
        _add_keyboard("type_text",o)
        self.assertNotIn("keyboard",o["structuredContent"])

    def test_negotiation(self):
        class Http:
            count=0
            status=200
            content_type="application/json"
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def iter_chunked(self,n):yield json.dumps(self.body).encode()
            def request(self, method, url, headers, **options):
                self.count+=1
                self.content=self
                self.headers=headers
                return self
        h=Http()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,
            NANOKVM_MONITOR_AGENT_IP="10.177.171.2", TID_MONITOR_USB_CIDR="10.177.171.0/24",
            CREDENTIALS_DIRECTORY=folder),patch.object(guard,"_usb_monitor",AsyncMock(return_value="t"*40)):
            Path(folder,"monitor-token").write_text("t"*40)
            for value in (None,sample,dict(sample,title="never")):
                h.body=dict(state)
                if value:h.body["keyboard"]=value
                result=asyncio.run(guard.monitor_command(h,{"tool":"monitor_list"}))
                self.assertEqual(h.headers["X-TID-Keyboard"],"1")
                self.assertEqual("keyboard" in result,value==sample)
                self.assertNotIn("never",str(result))
                self.assertEqual(result["mode"],1)
            self.assertEqual(h.count,3)
            h.body=dict(state)
            code,res=asyncio.run(guard.monitor_response(h,("/topology","application/json",8192)))
            self.assertNotIn("X-TID-Keyboard",h.headers)
            self.assertEqual((code,res),(200,state))
            h.body=dict(state,keyboard=sample)
            code,_=asyncio.run(guard.monitor_response(h,("/topology","application/json",8192)))
            self.assertEqual(code,502)

    def test_no_observer_or_readback(self):
        code=(ROOT/"windows/TIDMonitorAgent.cs").read_text("utf8")
        for api in ("GetAsyncKeyState","GetWindowText","GetKeyboardState","AttachThreadInput",
                    "SetWindowsHook","GetClipboardData","GetRawInputData"):
            self.assertNotIn(api,code)
        self.assertEqual(re.findall(r"GetKeyState\((\d+)\)",code),["20","144","145"])
        self.assertLess(code.index('if(!Authorized('),code.index('req.Headers["X-TID-Keyboard"]'))
        self.assertIn("!RegularDesktop()",code)
        self.assertIn("!TidDisplays.FreeConsole()",code)
        ast.parse(source)
