"""Local-only subscription manager and per-channel failover policy."""
import os,stat,tempfile,json,time,secrets,threading,subprocess,hmac
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import subscriptions as sub
import catalogue

MAGIC=b'TID-PROFILE-25\0'
def durable(path,blob,mode=0o600):
    name=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            name=f.name
            if os.name=='posix':os.fchmod(f.fileno(),mode)
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name,path)
        name=None
        if os.name=='posix':
            fd=os.open(path.parent,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
    finally:
        if name:Path(name).unlink(missing_ok=True)

class Vault:
    """One authenticated record. The service supplies a separate key from its private state directory."""
    def __init__(self,path,key):
        if len(key)!=32:raise ValueError('key')
        self.box=AESGCM(key)
        self.path=path
        if path.parent.resolve()!=path.parent or path.is_symlink():raise ValueError('state path')
        if os.name=='posix' and (path.parent.stat().st_mode&0o077 or path.parent.stat().st_uid!=os.geteuid()):
            raise ValueError('state permissions')
    def save(self,obj):
        nonce=secrets.token_bytes(12)
        plain=json.dumps(obj,ensure_ascii=True,separators=(',',':')).encode('ascii')
        if len(plain)>262144:raise ValueError('oversize')
        durable(self.path,MAGIC+nonce+self.box.encrypt(nonce,plain,MAGIC))
    def device_id(self,host,*,enrolled=False):
        """One persistent, provider-scoped installation ID. No hardware identifiers."""
        p=self.path.with_name('device.seed')
        if not p.exists():
            # Never silently change identity on renewal or rotate it on deletion.
            if enrolled:raise ValueError('missing device identity')
            try:fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            except FileExistsError:pass
            else:
                with os.fdopen(fd,'wb') as f:
                    f.write(secrets.token_bytes(32));f.flush();os.fsync(f.fileno())
                if os.name=='posix':
                    d=os.open(p.parent,os.O_DIRECTORY)
                    try:os.fsync(d)
                    finally:os.close(d)
        s=p.lstat()
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size!=32 or
                (os.name=='posix' and (s.st_mode&0o077 or s.st_uid!=os.geteuid()))):
            raise ValueError('device identity')
        return hmac.digest(p.read_bytes(),b'TID-device-v1\x00'+host.encode('ascii'),'sha256').hex()[:32]
    def read(self):
        if not self.path.exists():return self.empty()
        st=self.path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>263000 or
                (os.name=='posix' and (st.st_mode&0o077 or st.st_uid!=os.geteuid()))):raise ValueError('state')
        b=self.path.read_bytes()
        if not b.startswith(MAGIC):raise ValueError('format')
        buf=b[len(MAGIC):]
        return json.loads(self.box.decrypt(buf[:12],buf[12:],MAGIC))
    @staticmethod
    def empty():
        return dict(url='',mode='off',nodes=[],revision=secrets.token_hex(16),updated=0)

class Manager:
    def __init__(self,vault,validate,permit,fetch=sub.fetch):
        self.vault,self.validate,self.permit,self.fetch=vault,validate,permit,fetch
        self.data=vault.read()
        if self.data['nodes'] and 'servers' not in self.data:
            self.data.update(catalogue.profile(self.data,self.data['nodes'],['']*len(self.data['nodes']),False))
            if not self.permit():raise PermissionError()
            self.vault.save(self.data)
        self.route='probe'
        self.lock=threading.Lock()
        self.renew_after=0
    def info(self):
        d=self.data
        reply=dict(route=self.route,count=len(d['nodes']),mode=d['mode'],revision=d['revision'])
        if d.get('issues'):reply['issues']=dict(d['issues'])
        if d['nodes']:reply['types']=sorted({n['type'] for n in d['nodes']})
        return reply
    def apply(self,request):
        if not self.permit():return dict(error='locked')
        if request=={'action':'status'}:return self.info()
        if not self.lock.acquire(False):return dict(error='busy')
        try:
            prev=self.data
            if not isinstance(request,dict) or not all(type(v) is str for v in request.values()):
                return dict(error='invalid')
            action=request.get('action')
            allow=action=='import' and request.get('plain_socks')=='confirm'
            enroll=action=='import' and request.get('register_device')=='confirm'
            fields={'action','revision','mode'}
            if action=='import':fields.add('url')
            if allow:fields.add('plain_socks')
            if enroll:fields.add('register_device')
            if action not in ('delete','mode','import') or set(request)!=fields:return dict(error='invalid')
            if request['revision']!=prev['revision']:return dict(error='stale')
            mode=request['mode']
            if mode not in ('off','auto','always'):return dict(error='invalid')
            if action=='delete':
                if mode!='off':return dict(error='invalid')
                nxt=Vault.empty()
            elif action=='mode':
                if not prev['nodes']:return dict(error='empty')
                nxt=dict(prev,mode=mode)
            else:
                try:host,_=sub.source(request['url'])
                except (ValueError,sub.Invalid):return dict(error='invalid')
                if enroll:
                    try:device=self.vault.device_id(host,enrolled=bool(prev.get('device_consent')))
                    except (ValueError,OSError):return dict(error='empty',reason='device_local')
                if not self.permit():return dict(error='locked')
                try:body=self.fetch(request['url'],device=device) if enroll else self.fetch(request['url'])
                except sub.ProviderError as e:
                    if not self.permit():return dict(error='locked')
                    if len(e.args)==1 and e.args[0] in sub.PROVIDER_CODES:
                        return dict(error='empty',reason=e.args[0])
                    return dict(error='fetch')
                except Exception:return dict(error='fetch')
                if not self.permit():return dict(error='locked')
                codes=[];titles=[];reasons=set()
                try:nodes,issues=sub.inventory(body,allow,locations=codes,diagnosis=reasons,titles=titles)
                except sub.DocumentError as e:return dict(error='empty',reason=e.args[0])
                except (ValueError,sub.Invalid,RecursionError):return dict(error='empty',reason='encoding')
                del body
                if not nodes:
                    reason=next((k for k in ('xhttp','encryption','no_tls','security','profile','transport','placeholder') if k in reasons),None)
                    if reason=='placeholder' and enroll:reason='placeholder_device'
                    if not reason:reason=next((k for k in ('socks','unsafe','unsupported','invalid') if issues.get(k)),'no_records')
                    return dict(error='empty',issues=issues,reason=reason)
                try:verified=self.validate(nodes)
                except Exception:return dict(error='server')
                if not verified:return dict(error='server')
                nxt=dict(url=request['url'],nodes=nodes,mode=mode,updated=int(time.time()),issues=issues)
                if enroll:nxt['device_consent']=True
                nxt.update(catalogue.profile(prev,nodes,codes,request['url']==prev['url'],titles))
                by_id={s['id']:s for s in nxt['servers']}
                same_ids=bool(prev.get('servers')) and set(by_id)=={s['id'] for s in prev['servers']}
                if same_ids:
                    # Preserve active connections on a metadata-only refresh.
                    nxt['servers']=[by_id[s['id']] for s in prev['servers']]
                    nxt['nodes']=prev['nodes']
                if allow and any(x['type']=='socks' and 'password' in x for x in nodes):
                    nxt['socks_consent']=True
            if not self.permit():return dict(error='locked')
            if (action=='import' and nxt['mode']==prev['mode'] and nxt['url']==prev['url'] and same_ids
                    and nxt.get('device_consent')==prev.get('device_consent') and nxt.get('socks_consent')==prev.get('socks_consent')):
                # A periodic refresh with identical profiles must not reconnect either channel.
                nxt['revision']=prev['revision']
            else:nxt['revision']=secrets.token_hex(16)
            self.vault.save(nxt)
            self.data=nxt
            return self.info()
        finally:self.lock.release()
    def refresh(self):
        d=self.data
        if (self.permit() and d['url'] and d['mode']!='off' and time.time()-d['updated']>=21600
            and time.monotonic()>=self.renew_after):
            self.renew_after=time.monotonic()+900
            return self.reload(d)
    def reload(self,d):
        return self.apply(dict(action='import',revision=d['revision'],url=d['url'],mode=d['mode'],
                **({'register_device':'confirm'} if d.get('device_consent') is True else {}),
                **({'plain_socks':'confirm'} if d.get('socks_consent') else {})))
    def candidate(self):
        return self.data

def automatic(tags,host='kvm.example.invalid'):
    return dict(type='urltest',tag='best',outbounds=tags,url='https://'+host+'/',
                interval='2m',tolerance=40,interrupt_exist_connections=False)
def config(nodes):
    # No provider controller, remotely supplied commands, DNS hijack or default-route change.
    if not 1<=len(nodes)<=64:raise ValueError('no nodes')
    out=[dict(item,tag='n'+str(i)) for i,item in enumerate(nodes)]
    if not all(n['server']==sub.literal(n['server']) for n in out):raise ValueError('pin')
    tags=[n['tag'] for n in out]
    if len(tags)>1:
        out.append(automatic(tags))
    return {'log':{'disabled':True},
            'inbounds':[dict(type='tun',tag='tid',interface_name='tidvpn25',
                             address=['198.18.25.1/30'],mtu=1380,auto_route=False,
                             dns_mode='disabled',stack='gvisor')],
            'outbounds':out,'route':{'final':'best' if len(tags)>1 else tags[0]}}
def check(binary,cfg):
    # Command line, temporary files and output must not contain credentials.
    return subprocess.run([str(binary),'check','-c','stdin'],input=json.dumps(cfg).encode(),
        stderr=subprocess.DEVNULL,stdout=subprocess.DEVNULL,timeout=5).returncode==0

class RoutePolicy:
    """Actions are proposals. Only the OS adapter can confirm an active route."""
    @staticmethod
    def retry_after(channel,healthy,direct):
        # A registered QUIC connection can exhaust several backoff intervals
        # before the connector attempts HTTP/2. Keep its narrow route while
        # MCP is live and a direct web connection is known to be unavailable.
        if channel==0 and healthy[1] is True and direct[0] is False:return 90
        return 24
    def __init__(self):
        self.reset(None,0)
    def reset(self,network,now):
        self.network=network
        self.start=now
        self.bad=[0,0]
        self.first_bad=[None,None]
        self.good=[0,0]
        self.drops=[0,0]
        self.cooldown=[0,0]
        self.entered=[0,0]
        self.missing=None
    def decide(self,now,network,mode,healthy,direct,active,permitted=True,*,ranked=False):
        if not permitted:
            self.reset(None,now)
            return set(),'unknown','wait'
        if network is None:
            if self.missing is None:
                self.reset(None,now)
                self.missing=now
            return (set(),'lost','fault') if now-self.missing>=30 else (set(),'unknown','wait')
        if network!=self.network:
            self.reset(network,now)
            if active:return set(),'probe','wait'
        desired=set()
        fault=False
        for i in range(2):
            on=i in active
            ok=healthy[i]
            self.drops[i]=self.drops[i]+1 if ok is False else 0
            self.bad[i]=self.bad[i]+1 if direct[i] is False and ok is False else 0
            if self.bad[i]==1:self.first_bad[i]=now
            if not self.bad[i]:self.first_bad[i]=None
            self.good[i]=self.good[i]+1 if direct[i] is True else 0
            if mode in ('auto','always') and now>=self.cooldown[i]:
                if on:
                    if mode=='auto' and self.good[i]>=3 and now-self.entered[i]>=20:
                        self.bad[i]=0
                        self.drops[i]=0
                    elif not ranked and self.drops[i]>=4 and now-self.entered[i]>=self.retry_after(i,healthy,direct):
                        # Give the native route a fresh opportunity, not a restart storm.
                        self.cooldown[i]=now+45
                        self.bad[i]=0
                    else:desired.add(i)
                elif mode=='always' or (self.bad[i]>=2 and self.first_bad[i] is not None and now-self.first_bad[i]>=4):
                    desired.add(i)
                    self.entered[i]=now
                    self.drops[i]=0
                    self.good[i]=0
            if self.drops[i]>=2 and now-self.start>=30 and (not on or now-self.entered[i]>=24):
                fault=True
        if desired!=active:return desired,'switch' if desired else 'probe','wait'
        if fault:return desired,'failed' if mode!='off' and any(t>now for t in self.cooldown) else 'lost','fault'
        if any(x is not True for x in healthy):return desired,'switch' if active else 'probe','wait'
        return desired,'vpn' if active else 'direct','ok'

