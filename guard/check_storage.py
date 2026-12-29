"""Synthetic Storage backend. No network, accounts or real user files."""
import asyncio, json, base64, hashlib, uuid
from types import SimpleNamespace as NS
from contextlib import asynccontextmanager
from guard_gateway import Channel, ProtocolError
import guest_policy

class Reply:
    def __init__(self, value):
        self.body = json.dumps(dict(ok=True, **value)).encode()
        self.status, self.headers, self.content = 200, {}, self
    async def iter_chunked(self, size):
        yield self.body[:7]
        yield self.body[7:]
    async def read(self, size):
        data, self.body = self.body[:size], self.body[size:]
        return data

class Storage:
    def __init__(self):
        self.started, self.data, self.calls = {}, {}, []
        self.volumes = ['builtin','sd','host_'+'a'*32+'_c','host_'+'a'*32+'_d']
    @asynccontextmanager
    async def request(self, method, url, *, headers, data, **kw):
        path = url.path
        self.calls.append((method,path))
        v = path.split('/')[3] if path.startswith('/api/volumes/') else None
        if v and v!='builtin': assert headers['x-volume-generation']=='b'*32
        if method=='POST': args=json.loads(data)
        if path=='/api/volumes':
            caps = dict.fromkeys(('upload','mkdir','copy','move','rename','trash','restore','purge','download','share'),True)
            result=dict(volumes=[dict(id=k,available=True,writable=True,capabilities=caps) for k in self.volumes])
        elif path.endswith('/folders'):
            result=dict(entry=dict(path=args['path']))
        elif path.endswith('/entries/action'):
            result=dict(result={'completed':True})
        elif path.endswith('/uploads'):
            assert method=='POST'
            key=uuid.uuid4().hex
            self.started[key]=args
            self.data[key]=bytearray()
            result=dict(upload=dict(id=key,state='receiving',offset=0))
        elif '/uploads/' in path:
            key=path.split('/uploads/')[1].split('/')[0]
            buf=self.data[key]
            if method=='PUT':
                assert int(url.query['offset'])==len(buf)
                buf.extend(data)
            if path.endswith('/commit'):
                assert hashlib.sha256(buf).hexdigest()==self.started[key]['sha256']
            state='committed' if method=='GET' else 'receiving'
            result=dict(upload=dict(id=key,state=state,offset=len(buf)))
        else:
            assert path.endswith('/explorer') or path.endswith('/capacity')
            result=dict(entries=[])
        yield Reply(result)

def connect(storage, tools, role='guest', uid=5):
    cfg=NS(native_tls_fingerprint=None,exchange_base='http://storage.invalid',exchange_headers={})
    ch=Channel.__new__(Channel)
    ch.display_id="test-visit"
    events=[]
    def lcd_event(channel,code):
        assert channel is ch and isinstance(code,str) and code.isascii() and code.isalpha()
        events.append(code)
    ch.gateway=NS(config=cfg,http=storage,lcd_event=lcd_event)
    ch.principal=NS(role=role,user_id=uid)
    ch.tid_tools=tools
    ch.visit_end=123 if uid==-1 else None
    ch.operations={}
    ch.require_authorized=lambda:None
    async def api(path,method='GET',body=None,status=200,gen='b'*32):
        frames=[]
        async def send(value): frames.append(value)
        ch.send=send
        headers={'x-volume-generation':gen} if path.startswith('volumes/') and '/builtin/' not in path else {}
        if body is not None and not isinstance(body,bytes):
            body=json.dumps(body).encode()
            headers['content-type']='application/json'
        packet=dict(path='/exchange/api/'+path,method=method,stream=True,id=11,headers=headers,
                    body=base64.b64encode(body or b'').decode())
        await ch.request(packet)
        if ch.operations: await ch.operations[11].task
        assert not ch.operations
        assert frames[0]['type']=='response_start' and frames[0]['status']==status,(path,frames[0])
        assert frames[-1]['type']=='response_end'
        return json.loads(b''.join(frame[4:] for frame in frames[1:-1]))
    api.events=events
    return api

async def run():
    service=Storage()
    try: guest_policy.selected(['storage_delete'])
    except ValueError: pass
    else: raise AssertionError('missing storage')
    try: await connect(service,[])('volumes')
    except ProtocolError: pass
    else: raise AssertionError('Storage not granted')
    assert not service.calls
    from guard_storage import GuestTransfers,map_request
    for route,method,perm in [('grants','POST','guest_links'),('devices','POST','guest_devices'),('s3/config','GET','guest_devices')]:
        url='/exchange/api/'+route
        assert map_request(method,url,'guest',guest_files=True) is None
        assert map_request(method,url,'guest',guest_files=True,**{perm:True})=='/api/'+route
    queue=GuestTransfers('test')
    ticket,_=queue.prepare('GET','/api/grants',{},b'',False,links=True,download=True)
    data=dict(ok=True,grants=[dict(request_id='g.test.123'),dict(request_id='g.another.123')])
    queue.observe(ticket,data)
    assert data['grants']==[dict(request_id='123')]
    for uid in (12,-1):
        view=connect(service,['storage'],uid=uid)
        for volume in (await view('volumes'))['volumes']:
            assert not any(volume['capabilities'].get(k) for k in ('download','upload','mkdir','preview','trash'))
            await view('volumes/'+volume['id']+'/folders','POST',dict(path='folder',request_id='folder'),403)
        api=connect(service,['storage','storage_upload','storage_download','storage_transfers'],uid=uid)
        upload_only=connect(service,['storage','storage_upload'],uid=11)
        other=connect(service,['storage','storage_download','storage_upload','storage_delete','storage_transfers'],uid=9)
        for volume in (await api('volumes'))['volumes']:
            caps=volume['capabilities']
            assert caps['upload'] and caps['mkdir'] and not any(caps[k] for k in ('trash','purge','share'))
            v='volumes/'+volume['id']+'/'
            await api(v+'capacity')
            await api(v+'explorer?path=&trash=0&offset=0&search=&sort=name&order=asc')
            assert (await api(v+'uploads'))['uploads']==[]
            await api(v+'folders','POST',dict(path='folder',request_id='folder'))
            buf=b'test file'*116509
            start=dict(request_id='same',name='x',path='folder/x',size=len(buf),sha256=hashlib.sha256(buf).hexdigest())
            await api(v+'uploads','POST',dict(start,replace_id='f'*32),403)
            await upload_only(v+'uploads',status=403)
            allowed=(await upload_only(v+'uploads','POST',start))['upload']['id']
            await upload_only(v+'uploads/'+allowed+'/abort','POST',{})
            replacing=(await other(v+'uploads','POST',dict(start,replace_id='f'*32)))['upload']['id']
            await other(v+'uploads/'+replacing+'/abort','POST',{})
            key=(await api(v+'uploads','POST',start))['upload']['id']
            assert (await api(v+'uploads'))['uploads'][0]['id']==key
            assert not (await other(v+'uploads'))['uploads']
            item=v+'uploads/'+key
            await other(item+'/abort','POST',{},403)
            await other(item+'?offset=0','PUT',b'x',403)
            if volume['id']!='builtin': await api(item,status=403,gen='c'*32)
            for i in range(0,len(buf),1048576):
                await api(item+'?offset='+str(i),'PUT',buf[i:i+1048576])
            await api(item+'/commit','POST',{})
            assert (await api(item))['upload']['state']=='committed'
            assert not (await api(v+'uploads'))['uploads']
            for action in ('rename','move','copy','restore','delete','purge','other'):
                request=dict(action=action,request_id=action,entries=[dict(id='x')])
                before=len(service.calls)
                denied=action in ('delete','purge','other','move','rename')
                await api(v+'entries/action','POST',request,403 if denied else 200)
                if denied: assert len(service.calls)==before
                await other(v+'entries/action','POST',request,403 if action=='other' else 200)
            await api(v+'files/'+key+'/delete','POST',{},403)
            await api(v+'owner/uploads',status=403)
        assert all(v['capabilities']['trash'] and v['capabilities']['purge'] for v in (await other('volumes'))['volumes'])
        for path in ['tokens','grants','windows/bundle','s3/config']:
            await api(path,status=403)
    assert len(set(u['request_id'] for u in service.started.values()))==24
    owner=connect(service,[],'owner')
    assert (await owner('volumes'))['volumes'][0]['capabilities']['share']
    await owner('volumes')
    assert owner.events==['storage'],owner.events
    print('Storage OK: 2 guest modes x 4 volumes, separate deletion, multipart uploads, isolation and owner')

if __name__=='__main__': asyncio.run(run())
