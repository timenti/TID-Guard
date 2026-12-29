"""Exercise actual HTTP parsing against an in-memory native server. No I/O."""
import gzip
import io
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

if sys.platform == 'linux':
    import mcp_extra as m


class Reply(io.BytesIO):
    def __init__(self,status,body=None,sid=None):
        super().__init__(json.dumps(body).encode())
        self.status=status
        self.sid=sid

    def getheader(self,k):
        return {"Mcp-Session-Id":self.sid,"Content-Type":"application/json"}.get(k)


@unittest.skipUnless(sys.platform=="linux","Linux transport")
class Transport(unittest.TestCase):
    def setUp(self):
        self.events=[]
        self.calls=0
        self.session=None
        self.deny=None
        self.auth="sample"
        self.live=False
        self.meta={m.MCP_META+"protocolVersion":m.MCP_CURRENT,
                   m.MCP_META+"clientCapabilities":{},
                   m.MCP_META+"clientInfo":{"name":"fake-client","version":"1"}}
        self.server=SimpleNamespace(authorization=self.auth)
        class Client:
            def __init__(client,*a,**kw):pass
            def close(client):pass
            def request(client,method,path,body=None,headers=None):
                self.assertEqual(headers["Authorization"],self.auth)
                self.assertEqual(path,"/api/mcp")
                msg=json.loads(body) if body else {}
                action=msg.get("method",method)
                self.events.append(action)
                if action=="initialize":
                    self.assertNotIn("Mcp-Session-Id",headers)
                    self.calls+=1
                    self.session="native-test-"+str(self.calls)
                else:
                    self.assertEqual(self.session,headers.get("Mcp-Session-Id"))
                if self.deny==action:
                    client.response=Reply(403)
                    return
                if action=="notifications/initialized":
                    self.live=True
                    client.response=Reply(202)
                    return
                if action=="DELETE":
                    self.live=False
                    client.response=Reply(204)
                    return
                if action!="initialize": self.assertTrue(self.live)
                if action=="tools/call":
                    self.assertNotIn("_meta",msg["params"])
                data={"initialize":{"protocolVersion":"2025-06-18"},"ping":{},
                      "tools/list":{"tools":[{"name":"screenshot","inputSchema":{"properties":{}}}]},
                      "tools/call":{"content":[]}}[action]
                client.response=Reply(200,dict(jsonrpc="2.0",id=msg["id"],result=data),self.session)
            def getresponse(client):return client.response
        for item,field,other in [(m,'UnixHTTPConnection',Client),(m.MCPHandler,'_trace_until',0),
                                 (m,'power_rpc',self.read)]:
            p=patch.object(item,field,other)
            p.start()
            self.addCleanup(p.stop)

    def read(self,name,params,*,sample_only=False):
        self.assertTrue(self.live)
        self.assertEqual(name,'host_power_status')
        self.events.append('sample')
        return dict(state="off_or_asleep",power_led_on=False,hdmi_signal=False)

    def rpc(self,method='tools/call',name='host_power_status',mods=None,extra='',bad=None):
        params={'_meta':self.meta}
        h={'Authorization':self.auth,'Content-Type':'application/json','Mcp-Method':method,
           'MCP-Protocol-Version':m.MCP_CURRENT}
        if method=='tools/call':
            h['Mcp-Name']=name
            params.update(name=name,arguments={})
        for k,v in (mods or {}).items():
            if v is None:h.pop(k,None)
            else:h[k]=v
        msg=dict(jsonrpc="2.0",id=81,method=method,params=params)
        if bad:bad(msg)
        body=json.dumps(msg).encode()
        raw='POST /api/mcp HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in h.items())+extra
        raw+='Content-Length: '+str(len(body))+'\r\n\r\n'
        class Handler(m.MCPHandler):
            def setup(s):s.rfile,s.wfile=s.request
            def finish(s):pass
        out=io.BytesIO()
        Handler((io.BytesIO(raw.encode()+body),out),('localhost',1),self.server)
        result=out.getvalue()
        self.assertNotIn(b"native-test-",result)
        head,data=result.split(b'\r\n\r\n',1)
        self.assertIn(b"Cache-Control: no-store",head)
        self.compressed=b'Content-Encoding: gzip' in head
        if self.compressed:data=gzip.decompress(data)
        return int(head.split()[1]),json.loads(data)

    def test_discovery(self):
        status,body=self.rpc("server/discover")
        self.assertEqual(status,200)
        self.assertEqual(body["result"]["supportedVersions"],[m.MCP_CURRENT])
        self.assertEqual(self.events,["initialize","notifications/initialized","ping","DELETE"])

    def test_list_keeps_native_and_extensions(self):
        status,body=self.rpc("tools/list")
        self.assertEqual(status,200)
        self.assertEqual({i["name"] for i in body["result"]["tools"]},m.EXTRA|{"screenshot"})
        self.assertEqual(self.events[-1],"DELETE")
        spec=next(t for t in body["result"]["tools"] if t["name"]=="screenshot")
        self.assertIn("ifFrame",spec["inputSchema"]["properties"])

    @staticmethod
    def frame(n=1, data="ZmFrZQ=="):
        return dict(structuredContent=dict(ok=True,width=320,height=180,sourceWidth=320,
            sourceHeight=180,capture=dict(left=0,top=0,width=320,height=180),captureId=str(n)),
            content=[dict(type="image",mimeType="image/jpeg",data=data)])

    def shot(self, **args):
        return self.rpc(name="screenshot",bad=lambda d:d["params"].update(arguments=args))

    def test_exact_conditional_capture(self):
        with patch.object(m.MCPHandler,"tid_screen",side_effect=[
                self.frame(),self.frame(2),self.frame(3,"ZmFrZg=="),self.frame(4)]) as grab:
            first=self.shot()[1]["result"]
            info=first["structuredContent"]["transmission"]
            self.assertFalse(info["unchanged"])
            self.assertIs(info["power_led_on"],False)
            self.assertGreater(info["sampledAtMs"],0)
            self.assertEqual(first["content"][0]["data"],"ZmFrZQ==")
            for n in (2,3):
                shot=self.shot(ifFrame=info["tag"])[1]["result"]
                self.assertEqual(shot["structuredContent"]["captureId"],str(n))
                self.assertEqual(shot["structuredContent"]["transmission"]["unchanged"],n==2)
                self.assertEqual(any(v["type"]=="image" for v in shot["content"]),n==3)
            self.assertEqual(self.shot()[1]["result"]["content"][0]["type"],"image")
            self.assertEqual(grab.call_count,4)
            self.assertTrue(all(c.args==({},) for c in grab.call_args_list))
            self.assertEqual(self.events.count("ping"),4)
            self.assertEqual(self.events.count("sample"),4)

    def test_reject_bad_conditional(self):
        with patch.object(m.MCPHandler,"tid_screen") as grab:
            for args in [dict(ifFrame="a"*64,w=1,h=1),dict(ifFrame=None),
                         dict(ifFrame="NO"),dict(ifFrame=1),dict(ifFrame="b"*65)]:
                self.assertTrue(self.shot(**args)[1]["result"]["isError"])
            self.deny='ping'
            self.assertEqual(self.shot(ifFrame="0"*64)[0],401)
            self.assertFalse(grab.called)
            self.assertNotIn("sample",self.events)

    def test_missing_power_keeps_fresh_frame(self):
        shot=self.frame()
        shot["structuredContent"]["sourceWidth"]=900
        with patch.object(m.MCPHandler,"tid_screen",return_value=shot), \
                patch.object(m,"power_rpc",side_effect=TimeoutError()):
            res=self.shot(w=320,h=180)[1]["result"]
            self.assertEqual(res["content"],shot["content"])
            self.assertEqual(set(res["structuredContent"]["transmission"]),{"unchanged","workMs"})

    def test_missing_image_is_not_a_match(self):
        with patch.object(m.MCPHandler,"tid_screen",side_effect=[
            dict(isError=True,content=[]),dict(structuredContent={"ok":True},content=[])]):
            for _ in range(2):
                res=self.shot(ifFrame="0"*64)[1]["result"]
                self.assertNotIn("transmission",res.get("structuredContent",{}))
        self.assertNotIn("sample",self.events)

    def test_private_unchanged_token_is_process_bound(self):
        with patch.object(m.MCPHandler,"tid_screen",return_value=self.frame()):
            info=self.shot()[1]["result"]["structuredContent"]["transmission"]
            with patch.object(m,"_FRAME_KEY",b"x"*32):
                res=self.shot(ifFrame=info['tag'])[1]["result"]
                self.assertFalse(res["structuredContent"]["transmission"]["unchanged"])
                self.assertEqual(res["content"][0]["type"],"image")

    def test_only_catalog_is_compressed_and_reusable(self):
        baseline=self.rpc("tools/list")[1]
        self.assertFalse(self.compressed)
        self.assertEqual(baseline["result"]["cacheScope"],"private")
        self.assertEqual(baseline["result"]["ttlMs"],60000)
        for header,expected in [("gzip",True),("gzip;q=0",False),("br",False)]:
            result=self.rpc("tools/list",mods={"Accept-Encoding":header})[1]
            self.assertEqual(self.compressed,expected)
            self.assertEqual(result,baseline)
        status,body=self.rpc(mods={"Accept-Encoding":"gzip"})
        self.assertEqual(status,200)
        self.assertFalse(self.compressed)
        self.assertNotIn("ttlMs",body["result"])
        self.assertNotIn("cacheScope",body["result"])

    def test_read_twice_fresh_sessions(self):
        for i in range(2):
            status,body=self.rpc()
            self.assertEqual(status,200)
            self.assertFalse(body['result'].get('isError'))
            self.assertEqual(body["result"]["resultType"],"complete")
            self.assertFalse(self.live)
        self.assertEqual(self.calls,2)
        self.assertEqual(self.events.count("sample"),2)
        self.assertEqual(self.events.count("DELETE"),2)
        self.assertGreaterEqual(self.events.count("ping"),2)

    def test_malformed_headers_no_dispatch(self):
        for change in ({"Mcp-Session-Id":"old"},{"Mcp-Method":"ping"},{"Mcp-Name":"other"},
                       {"Origin":"https://example.invalid"},{"Authorization":"wrong"},
                       {"Mcp-Name":None},{"MCP-Protocol-Version":"2025-06-18"}):
            self.assertGreaterEqual(self.rpc(mods=change)[0],400)
        for extra in ("Authorization: sample\r\n","Mcp-Name: host_power_status\r\n"):
            self.assertGreaterEqual(self.rpc(extra=extra)[0],400)
        for fn in (lambda d:d.pop("id"),lambda d:d["params"].pop("_meta"),
                   lambda d:d["params"].update(arguments=[])):
            self.assertGreaterEqual(self.rpc(bad=fn)[0],400)
        self.assertEqual(self.events,[])

    def test_denial_never_dispatches_action(self):
        for action in ('initialize','notifications/initialized','ping'):
            self.events.clear()
            self.deny=action
            self.assertGreaterEqual(self.rpc()[0],400)
            self.assertNotIn('sample',self.events)
            if action!='initialize':self.assertEqual(self.events[-1],"DELETE")

    def test_native_once(self):
        self.assertEqual(self.rpc(name="fixture")[0],200)
        self.assertEqual(self.events,["initialize","notifications/initialized","tools/call","DELETE"])

    def test_no_retry_on_native_error(self):
        self.deny="tools/call"
        self.assertEqual(self.rpc(name="fixture")[0],403)
        self.assertEqual(self.events.count("tools/call"),1)
        self.assertEqual(self.events[-1],"DELETE")

    def test_reply_unchanged_on_cleanup_error(self):
        self.deny="DELETE"
        self.assertEqual(self.rpc()[0],200)
        self.assertEqual(self.events.count('sample'),1)

    def test_legacy_discovery(self):
        self.assertEqual(self.rpc("server/discover",mods={"MCP-Protocol-Version":None},
                                 bad=lambda d:d["params"].clear())[1]["error"]["code"],-32601)
        self.assertEqual(self.events,[])
