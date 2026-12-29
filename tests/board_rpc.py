# Run only by the disposable Linux image, using the release archive as the only import path.
from pathlib import Path
import sys, os
import base64, json, socket, http.client, hashlib, ipaddress, tempfile, secrets, threading
from contextlib import ExitStack
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
assert __debug__ and sys.platform=='linux' and not Path('/opt/tid-suite').exists()
assert {x.name for x in Path('/sys/class/net').iterdir()}=={'lo'}
assert not any(Path('/dev').glob('hidg*'))
if not __debug__ or not Path('/payload/server/mcp_extra.py').is_file():
    raise RuntimeError('Run in an empty test image with /payload only')
root=Path('/payload')
assert root.is_dir()
os.chdir('/tmp')
sys.path=[str(root/'server')]+[p for p in sys.path if p and not p.startswith(('/test','/runner'))]
import mcp_extra as m, start
assert m.PC_INTERNAL is not None
assert all(Path(x.__file__).parent==root/'server' for x in (m,start,m.nanokvm_windows_jobs,m.nanokvm_pc_hid_backend,m.nanokvm_transfer))
assert all((m.nanokvm_windows_jobs.ASSETS/(k+'.ps1')).is_file() for k in ('archive','monitors','recovery','runner'))
native={'screenshot','move_mouse','click_mouse','scroll_mouse','press_keys','type_text'}
catalogue=json.loads((root/'docs/mcp-catalogue.json').read_bytes())
assert len(catalogue)==48 and set(catalogue)==m.EXTRA|native
class Vendor(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.headers['Authorization']==service.authorization
        method=req['method']
        if method=='tools/list':
            result={'tools':[{'name':s,'description':'offline fixture','inputSchema':{'type':'object'}} for s in sorted(native)]}
        elif method=='ping':
            result={}
        else:
            assert method=='tools/call'
            name=req['params']['name']
            assert name in native
            result=packet(name)
        vendor_log.append(method)
        data=json.dumps(dict(jsonrpc='2.0',id=req['id'],result=result)).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers();self.wfile.write(data)
def packet(n):return {'structuredContent':{'fixture':n},'content':[{'type':'text','text':n}]}
def request(method,params):
    c=http.client.HTTPConnection('localhost',timeout=6)
    c.sock=socket.socket(socket.AF_UNIX)
    c.sock.settimeout(6)
    c.sock.connect(addr)
    try:
        c.request('POST','/api/mcp',json.dumps({'jsonrpc':'2.0','id':7,'method':method,'params':params}),
                  {'Content-Type':'application/json','Authorization':service.authorization,'Mcp-Session-Id':'offline-fixture'})
        r=c.getresponse()
        assert r.status==200,r.status
        j=json.loads(r.read());assert j['id']==7
        return j
    finally:c.close()
def power(n,*args,**kw):
    if n=='pc_unlock':return dict(verified=False,state='rejected',code='fixture_no_device',fixture=n)
    return dict(fixture=n)
def start_server(server):
    threading.Thread(target=server.serve_forever,args=(.01,),daemon=True).start()
    st.callback(server.server_close)
    st.callback(server.shutdown)
local={'file_write','file_read','file_read_chunk','file_list','file_archive','file_restore','file_assemble','file_transfer_ticket','device_health','iso_status'}
order=['file_write','file_read','file_read_chunk','file_list','file_archive','file_restore','file_assemble','file_transfer_ticket']
order+=sorted(set(catalogue)-set(order))
vendor_log=[]
with tempfile.TemporaryDirectory() as td, ExitStack() as st:
    work=Path(td)
    start.prepare(m,work)
    addr=str(work/'service.sock')
    service=m.HTTPUnixServer(addr,m.MCPHandler)
    st.enter_context(patch.dict(os.environ,{'CREDENTIALS_DIRECTORY':td}))
    try:m.configure_mcp(service)
    except FileNotFoundError:pass
    else:raise AssertionError('missing config must fail')
    (work/'mcp-header').write_text('Bearer nap_mcp_'+secrets.token_hex(24))
    m.configure_mcp(service)
    vendor=ThreadingHTTPServer(('127.0.0.1',0),Vendor)
    start_server(vendor);start_server(service)
    def replace(obj,attr,fn):st.enter_context(patch.object(obj,attr,fn))
    replace(m,'UnixHTTPConnection',lambda host,timeout:http.client.HTTPConnection(*vendor.server_address,timeout=timeout))
    replace(m,'lcd_notify',lambda *a,**kw:None)
    replace(m,'power_rpc',power)
    replace(m,'monitor_call',lambda n,*a:{'fixture':n})
    replace(m.monitor_view,'switch',lambda *a:packet('monitor_select'))
    replace(m.monitor_view,'power_readback',lambda *a:{'fixture':'host_power_status'})
    replace(m.MCPHandler,'tid_screen',lambda self,args:packet('screenshot'))
    replace(m.MCPHandler,'desktop_action',lambda self,n,a:packet(n))
    replace(m.MCPHandler,'key_sequence',lambda self,a:{'fixture':'hid_key_sequence'})
    replace(m.nanokvm_observer,'handle',lambda n,*a,**kw:packet(n))
    for k in ('prepare','read_result','finish','screenshot'):
        n='windows_job_'+k.removeprefix('read_')
        replace(m.nanokvm_windows_jobs,k,lambda a,v=n:packet(v) if v.endswith('screenshot') else {'fixture':v})
    media=m.nanokvm_media.media_job
    replace(m.nanokvm_media,'media_job',lambda n,a:media(n,a) if n=='iso_status' else {'fixture':n})
    t=m.nanokvm_transfer
    t.TICKETS=work/'tickets';t.TICKETS.mkdir()
    t.USB_SUBNET=ipaddress.ip_network('192.0.2.0/24')
    t.USB_ADDRESS='192.0.2.1'
    (t.TICKETS/'public-key-pin').write_text('sha256//'+'A'*43+'=')
    listed=request('tools/list',{})['result']['tools']
    assert sorted(x['name'] for x in listed)==catalogue
    assert len({x['name'] for x in listed})==48
    print('BOARD configured; imports from payload; USB absent; catalogue 48',flush=True)
    file='fixture.txt'; content='TID sample'
    args={'file_write':dict(name=file,encoding='utf8',data=content),
          'file_read':dict(name=file,encoding='utf8'),
          'file_read_chunk':dict(name=file,offset=0,length=3),
          'file_archive':dict(name=file),'file_restore':dict(name=file),
          'file_assemble':dict(name='new.txt',parts=[file],sha256=hashlib.sha256(content.encode()).hexdigest()),
          'file_transfer_ticket':dict(name='incoming.txt',direction='from_pc')}
    ok=0
    for name in order:
        mode='local' if name in local else ('vendor' if name in native else 'adapter')
        vendor_log.clear()
        req={'name':name,'arguments':args.get(name,{})}
        j=request('tools/call',req)
        result=j.get('result',{})
        data=result.get('structuredContent',{})
        try:
            assert 'error' not in j and not result.get('isError'),name
            if name in m.EXTRA:assert 'ping' in vendor_log
            if mode!='local':
                assert data.get('fixture')==name
                if name=='pc_unlock':assert data['verified']==False and data['state']=='rejected'
            elif name=='device_health':assert 'memory' in data
            elif name=='file_write':assert (t.FILES/file).read_text()==content
            elif name=='file_read':assert data['data']==content
            elif name=='file_read_chunk':assert base64.b64decode(data['data'])==b'TID'
            elif name=='file_list':assert data['active_count']==1
            elif name=='file_archive':assert not (t.FILES/file).exists() and (t.ARCHIVE/file).read_text()==content
            elif name=='file_restore':assert (t.FILES/file).read_text()==content and not (t.ARCHIVE/file).exists()
            elif name=='file_assemble':assert (t.FILES/'new.txt').read_text()==content
            elif name=='file_transfer_ticket':assert len(list(t.TICKETS.glob('*.ticket')))==1 and data['tls_pin'].startswith('sha256//')
            elif name=='iso_status':assert isinstance(data,dict) and data
            else:raise AssertionError(name)
            vendor_log.clear()
            service.allowed=frozenset()
            try:refused=request('tools/call',req)
            finally:del service.allowed
            assert refused['error']['code']==-32602 and vendor_log==[]
            print('RPC',name,mode,'response-ok profile-denied',flush=True)
            ok+=1
        except (AssertionError,KeyError,TypeError):
            print('RPC',name,'FAILED',list(data)[:4],list(result)[:4],str(result.get('content',[]))[:90] if result.get('isError') else '-',flush=True)
    assert ok==48,ok
    print('BOARD PASS 48 routes, 48 denied by empty profile, no I/O to device',flush=True)
