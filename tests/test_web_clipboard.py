import asyncio, json, os, sys, importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

spec = importlib.util.spec_from_file_location('monitors', os.environ.get('TEST_MONITORS', Path(__file__).resolve().parents[1]/'guard/guard_monitors.py'))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
def req(op='copy',**args):
    return json.dumps(dict(id='b'*32,op=op,offset=0)|args).encode()

class GuardClipboard(unittest.IsolatedAsyncioTestCase):
    async def call(self, body, active=True):
        return await g.clipboard_request(None,body,'a'*32,lambda:active)

    async def test_no_read_or_arbitrary_paths(self):
        with patch.object(g,'monitor_response',new_callable=AsyncMock) as call:
            for body in [b"{}",b"[1]",b"not-json",req("read"),req(path='/frame'),req(offset=True),
                        req(offset=-1),req(offset=1),req(id="b"*31),req("paste",format='text',data='*',total=2),
                        req("paste",format="text",total=g.CLIP_MAX+1,data='AA=='),
                        req("paste",format="file",total=1,data="YQ=="),req("paste",format='text',total=1,data='!!!!')]:
                self.assertEqual((await self.call(body))[0],400)
            self.assertEqual((await self.call(req(),False))[0],403)
            self.assertEqual((await self.call(bytes(g.CLIP_CHUNK*2)))[0],413)
            call.assert_not_awaited()

    async def test_only_own_session(self):
        item=dict(ok=True,format='text',next=1,total=1,data="YQ==")
        with patch.object(g,'monitor_response',return_value=(200,item)) as call:
            self.assertEqual(await self.call(req()),(200,item))
            self.assertEqual(call.call_args.args[2]['id'],'a'*32+'b'*32)
            self.assertEqual(call.call_args.args[1][0],'/clipboard')
            for wrong in [dict(next=2),dict(total=True),dict(extra='x'),dict(data=''),dict(ok=False),dict(format='files')]:
                call.return_value=(200,item|wrong)
                self.assertEqual(await self.call(req()),(409,None))
            call.return_value=(200,item|dict(data=''))
            self.assertEqual((await self.call(req('paste',total=1,format='text',data='YQ==')))[0],200)

    def test_limit(self):
        self.assertTrue(g._clip_valid(dict(format='text',data='YQ==',total=g.CLIP_CHUNK+1),g.CLIP_CHUNK))
        self.assertFalse(g._clip_valid(dict(format='text',data='YQ==',total=g.CLIP_CHUNK+2),g.CLIP_CHUNK))

class LivePolicy(unittest.IsolatedAsyncioTestCase):
    async def test_real_channel(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import time, base64
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'guard'))
        try:
            import guard_gateway as gw
        finally:
            sys.path.pop(0)
        p={'method':'POST','id':5,'path':'/guard/clipboard','headers':{},
           'body':base64.b64encode(req()).decode()}
        ch=gw.Channel.__new__(gw.Channel)
        ch.operations={}
        ch.gateway=SimpleNamespace(config=SimpleNamespace(session_seconds=90,idle_seconds=60),
                                   owns=lambda _:True,http=None,lcd_event=Mock())
        ch.closing=False
        ch.principal=SimpleNamespace(role='guest')
        ch.visit_end=None
        ch.authorized_at=ch.last_activity=time.monotonic()
        ch.local_response=AsyncMock()
        ch.storage_denied=AsyncMock()
        ch.files_only=True
        await ch.request(p)
        ch.storage_denied.assert_awaited_once()
        ch.files_only=False
        with patch.dict(sys.modules, guard_monitors=g), patch.object(g,'monitor_response',new_callable=AsyncMock) as call:
            for tools,opened in [((),True),(('keyboard',),True),(('video',),True),(('keyboard','video'),False)]:
                ch.tid_tools=tools
                ch.operations[1]=gw.Operation(1,'ws','/api/ws',upstream=SimpleNamespace(closed=not opened))
                await ch.request(p)
                self.assertEqual(ch.local_response.await_args.kwargs['status'],403)
            for change in [{'stream':True},{'path':'/guard/clipboard?read=1'},{'method':'GET','body':''}]:
                with self.assertRaises(gw.ProtocolError):await ch.request(p|change)
            call.assert_not_awaited()
            ch.operations[1].upstream.closed=False
            call.return_value=(200,dict(ok=True,format='text',next=1,total=1,data="YQ=="))
            await ch.request(p)
            await ch.operations[5].task
            self.assertEqual(ch.local_response.await_args.kwargs['status'],200)
            ch.gateway.lcd_event.assert_called_once_with(ch,'copy')
            self.assertFalse(ch._clip_busy)
            before=ch.local_response.await_count
            await ch.request(p)
            ch.closing=True
            await ch.operations[5].task
            self.assertEqual(ch.local_response.await_count,before)
            self.assertEqual(call.await_count,1)

if __name__=='__main__':unittest.main()
