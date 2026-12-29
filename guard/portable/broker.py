"""R25 Linux adapter. No installation or network actions on import."""
from pathlib import Path
import json,os,sys
if __name__=='__main__':sys.path.insert(0,str(Path(__file__).resolve().parent))
if __name__=='__main__' and sys.argv[1:]==['snapshot']:
    # Keep health checks under the existing unprivileged identity. Don't load
    # the full subscription parser, vault and transport on each local poll.
    if not sys.flags.isolated or not os.geteuid():sys.exit(2)
    import wifi_check
    since,cut=json.loads(sys.stdin.buffer.read(256))['value']
    print(json.dumps(wifi_check.client_snapshot(float(since),float(cut))))
    sys.exit(0)
import socket,secrets
import transport,subscriptions as sub
HERE=Path(__file__).resolve().parent
RUN=Path('/run/tid-portable')
DATA=Path('/var/lib/tid-portable')
BINARY=HERE/'sing-box'
PIN='c7abde4741ec364851f78105efdc369a9abc3f5cd91fb726ee26ae165ae412ef'
class Stopped(Exception):pass
def permitted():
    try:
        return (not net_scope.held() and Path('/run/tid-usr/permit').is_file()
             and Path('/var/lib/tid-usr/isolation').read_bytes()==b'local-open-v1\n')
    except OSError:return False

def user_id(name):
    import pwd
    uid=pwd.getpwnam(name).pw_uid
    if uid<100 or uid==65534:raise ValueError()
    return uid

def fetch_packet(value):
    """Local pipe only. Distinguish provider status from opaque subscription bytes."""
    opts={}
    if type(value) is dict:
        if set(value)!={'url','device'} or not value['device']:raise ValueError()
        opts['device']=value['device']
        value=value['url']
    try:body=sub.fetch(value,**opts)
    except sub.ProviderError as e:
        return bytes([1+sub.PROVIDER_CODES.index(e.args[0])])
    return b'\x00'+body
def fetch_result(packet):
    if len(packet)==1 and 1<=packet[0]<=len(sub.PROVIDER_CODES):
        raise sub.ProviderError(sub.PROVIDER_CODES[packet[0]-1])
    if not 1<len(packet)<=sub.MAX+1 or packet[0]!=0:raise ValueError()
    return packet[1:]
def fetch_profile(url,*,device=None):
    return child('fetch',url if device is None else dict(url=url,device=device))
def uncached_origin(response):
    return (response.status==200 and response.getheader('Age') is None and
            response.getheader('CF-Cache-Status','').upper() in ('DYNAMIC','BYPASS') and
            response.getheader('Content-Type','').split(';',1)[0].strip().lower()=='text/html')

def public_site():
    """Unprivileged, fixed origin only. No auth, redirects, cookies or response body."""
    import http.client,ssl
    from latency import HOST
    address=sub.resolve(HOST)
    ctx=ssl.create_default_context()
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as conn:
        conn.settimeout(2.5)
        conn.connect((address,443))
        with ctx.wrap_socket(conn,server_hostname=HOST) as stream:
            stream.sendall(('HEAD /?tid_status='+secrets.token_hex(8)+' HTTP/1.1\r\nHost: '+HOST+
                            '\r\nCache-Control: no-cache,no-store\r\nConnection: close\r\n\r\n').encode('ascii'))
            with http.client.HTTPResponse(stream,method='HEAD') as response:
                response.begin()
                return uncached_origin(response)

def client_health(check,since):
    site,mcp=check.sample(since)
    if mcp=='ok':
        # Require explicit zero failures and a recent success from the
        # resident service. Older/malformed display responses fail closed.
        try:
            if check.local('mcp',since,True)!='ok':mcp='unknown'
        except Exception:mcp='unknown'
    return site,mcp

def work():
    # Unprivileged one-shot child. All input on stdin. All errors are fixed codes.
    if not os.geteuid():raise ValueError()
    o=json.loads(sys.stdin.buffer.read(270000))
    if o['job']=='fetch':
        sys.stdout.buffer.write(fetch_packet(o['value']))
        return
    if o['job'] in ('ping','qualify'):
        import latency
        latency.run(BINARY,o['value'],lambda i,ms:print(json.dumps([i,ms]),flush=True),
                    manual=o['job']=='ping',order=o.get('order'))
        return
    if o['job']=='health':
        import wifi_check
        reply=client_health(wifi_check,o['value'])
    elif o['job']=='direct-site':
        import wifi_check
        reply=public_site() and wifi_check.local('site',0,True)=='ok'
    elif o['job']=='probe':reply=transport.probe()
    elif o['job']=='pin':reply=transport.pin(o['value'])
    elif o['job']=='check':
        from portable import config,check
        # No public listener. Test the exact configuration schema before committing.
        nodes=transport.pin(o['value'])
        if not check(BINARY,config(nodes)):raise ValueError()
        reply=True
    else:raise ValueError()
    sys.stdout.buffer.write(json.dumps(reply).encode())

# Don't load the privileged controller, vault or event loop for short-lived
# DNS, reachability and latency workers. Keep the existing process boundary.
if __name__=='__main__' and sys.argv[1:]==['worker']:
    try:work()
    except Exception:sys.exit(2)
    sys.exit(0)

import asyncio,contextlib,hashlib,hmac,struct,subprocess,time,stat
from portable import Manager,Vault,RoutePolicy,config,durable
import net_scope,catalogue,route_rank

def child(job,value=None):
    if not permitted():raise Stopped()
    import pwd
    who=pwd.getpwnam('tid-portable-run')
    if who.pw_uid<100 or who.pw_uid==65534 or who.pw_gid==0:raise ValueError()
    r=subprocess.run(['/usr/bin/python3','-IB',str(Path(__file__).resolve()),'snapshot' if job=='snapshot' else 'worker'],
         user=who.pw_uid,group=who.pw_gid,extra_groups=(),cwd='/',timeout=8 if job=='fetch' else 6,
         env={'PATH':'/usr/bin:/bin'},input=json.dumps(dict(job=job,value=value)).encode(),
         stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True)
    if not permitted():raise Stopped()
    if job=='fetch':return fetch_result(r.stdout)
    return json.loads(r.stdout)

def start_core(cfg):
    # A dedicated identity with NET_ADMIN only, never the web backend, root or either protected UID.
    import pwd
    p=pwd.getpwnam('tid-portable-engine')
    if p.pw_uid<100 or p.pw_uid==65534 or p.pw_gid==0 or not permitted():raise Stopped()
    args=['/usr/bin/setpriv','--reuid='+str(p.pw_uid),'--regid='+str(p.pw_gid),'--clear-groups',
          '--inh-caps=-all,+net_admin','--ambient-caps=-all,+net_admin','--bounding-set=-all,+net_admin',
          '--no-new-privs',str(BINARY),'run','-c','stdin']
    proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          cwd='/',env={'PATH':'/usr/bin:/bin','GOMEMLIMIT':'90MiB','GOMAXPROCS':'2'})
    try:
        proc.stdin.write(json.dumps(cfg).encode());proc.stdin.close()
        return proc
    except BaseException:
        proc.kill();proc.wait()
        raise

def boundary():
    try:return int((RUN/'change').read_text('ascii'))
    except (OSError,ValueError):return 0

def network():
    # Wi-Fi or Ethernet. No SSID, hardware identifier or external address in any log.
    text=transport.ip('route','show','default')
    if not text.strip():return None
    return hashlib.sha256(text.encode()).digest(),boundary(),identity(text)

def identity(text):
    # A name alone is insufficient. Verify the current saved profile and default interface.
    lines=[line.split() for line in text.splitlines() if line.strip()]
    if not lines or any('dev' not in row or row[row.index('dev')+1:row.index('dev')+2]!=['wlan0'] for row in lines):return None
    try:
        from radio import Wifi,MARK
        if MARK.exists():return None
        wifi=Wifi()
        raw,state=wifi.current()
        if not raw or wifi.profiles().get(state.get(b'id'),(None,))[0]!=raw:return None
        return net_scope.token(raw)
    except (OSError,ValueError):return None

def health(since):
    return tuple({'ok':True,'wait':None,'unknown':None,'no':False}[k] for k in child('health',since))

def observation(since,cut):
    site,mcp,failed,renewed=child('snapshot',(since,cut or since))
    if type(renewed) is not bool or type(failed) not in (int,float):raise ValueError('snapshot')
    return (tuple({'ok':True,'wait':None,'unknown':None,'no':False}[k] for k in (site,mcp)),failed,renewed)

def auto_order(nodes,seed,net,revision,now):
    if seed is None:return nodes
    source,rev,when,index=seed
    if source!=net or revision!=rev or not 0<=now-when<120 or not 0<index<len(nodes):
        return nodes
    return [nodes[index],*nodes[:index],*nodes[index+1:]]

class Loop:
    def __init__(self,manager,tunnel,send=child,ns=network,hc=health,scope=net_scope.read,*,history=None,submit=None):
        self.m=manager;self.t=tunnel;self.send=send;self.ns=ns;self.hc=hc
        self.scope=scope
        self.selection=net_scope.OFF
        self.eligible=False
        self.profile=None
        self.last_mode=None
        self.policy=RoutePolicy()
        self.since=0
        self.blocked=0
        self.last=None
        self.pending=boundary()
        self.epoch=self.pending
        self.inherited=self.pending
        self.resume_epoch=self.epoch
        self.resume_until=time.monotonic()+90
        self.retry_site=0
        self.history=history if history is not None else route_rank.History()
        self.submit=submit
        self.search=None
        self.app_required=set()
        self.primed=None
        self.failed_at=0
        self.renewed=None
    def clear_prime(self):
        if self.primed:self.primed[2].cancel()
        self.primed=None
    def reset_search(self):
        self.clear_prime()
        if self.search is not None:self.search.cancel()
        self.search=None
    def new_round(self,key,groups,d,now):
        net,_,epoch,want=key
        preferred=None
        if (self.resume_epoch and now<self.resume_until and self.resume_epoch==epoch==net[1] and want=={1}
                and not getattr(self.m,'auto_seed',None) and not self.t.active):
            preferred=self.history.recent(net[2],d['servers'],want,time.time(),now,epoch)
        self.resume_epoch=0
        return route_rank.Round(key,groups,resume=preferred)
    def prime(self,now,net,d,allowed):
        """Only test previously confirmed profiles while waiting for a second
        direct failure. No route changes and no access outside the current scope."""
        key=(net,d['revision'],self.epoch,frozenset({1}))
        if self.primed and self.primed[0]==key and now-self.primed[1]<route_rank.SAMPLE_TTL:return
        self.clear_prime()
        groups=self.history.groups(net[2],d['servers'],{1})
        if not groups[0] or not allowed():return
        search=self.new_round(key,groups,d,now)
        search.next(now,lambda indices:self.submit(d['nodes'],indices,allowed))
        self.primed=(key,now,search)
    def wait_interval(self,result):
        if result[2]=='ok':return 8
        if self.search and self.search.trial is not None and not self.search.confirmed:return .7
        if self.primed:
            # The direct test itself may already have taken most of four seconds.
            # Run the next check at the deadline, not another full cycle later.
            first=self.policy.first_bad[1]
            if first is not None:return max(0,first+4-time.monotonic())
            return .8
        return 3
    def inherited_site(self,net,policy,mark,now):
        # A service restart on an established connection can outlive the
        # registration log. Never substitute this for a real network change.
        if (not self.eligible or not net or 0 in self.t.active or not self.inherited or
                self.pending!=self.inherited or self.inherited!=mark or now<self.retry_site or
                time.monotonic_ns()//1000-mark<90_000_000 or not self.m.permit()):return False
        self.retry_site=now+15
        try:
            return (self.send('direct-site') is True and self.m.permit() and self.ns()==net and
                    self.scope()==policy and mark==boundary() and 0 not in self.t.active)
        except Exception:return False
    def rank(self,net,d,want,hc,now,allowed):
        """Pin one exact exit until the application's own checks settle."""
        key=(net,d['revision'],self.epoch,frozenset(want))
        if self.primed:
            if self.search is None and self.primed[0]==key and 0<=now-self.primed[1]<route_rank.SAMPLE_TTL:
                self.search=self.primed[2]
                self.primed=None
            else:self.clear_prime()
        if self.search and (self.search.key!=key or
                self.search.next_try and now>=self.search.next_try):
            self.reset_search()
        if self.search is None:
            seed=getattr(self.m,'auto_seed',None)
            hint=None
            if seed and seed[:2]==(net,d['revision']) and 0<=now-seed[2]<120:hint=seed[3]
            groups=self.history.groups(net[2],d['servers'],want,hint)
            self.search=self.new_round(key,groups,d,now)
        search=self.search
        def start(indices):
            return self.submit(d['nodes'],indices,allowed)
        if search.trial is not None:
            if self.t.active!=want or self.t.signature!=(d['revision'],d['servers'][search.current]['id']):
                search.reject()
            else:
                # Polling the same cached success twice is not two heartbeats.
                # A cut taken after the first sample requires another success.
                if all(k is True for k in hc) and not search.confirmed:
                    if search.cut is None:
                        search.cut=time.time()
                    elif not (self.renewed if self.renewed is not None else
                              self.hc(max(self.since,search.cut))[1] is True):
                        if now-search.trial<39:return search.current
                        hc=(hc[0],False)
                elif not search.confirmed:
                    search.cut=None
                ordinal=search.current+1
                state=search.observe(now,hc,want,start,self.failed_at)
                if state=='confirmed' and allowed():
                    self.history.record(net[2],d['servers'][search.current]['id'],want,allowed)
                    print('LIVE confirmed',ordinal,route_rank.mask(want),flush=True)
                if state=='failed':
                    print('LIVE failed',ordinal,route_rank.mask(want),flush=True)
                    # Keep an already usable channel up while qualifying alternatives.
                    if want!={1} and not any(hc[i] is True for i in self.t.active):self.t.stop()
        # During MCP handover keep the current narrow selector until its
        # replacement is prepared. Never leave it in place after exhaustion.
        index=search.next(now,start)
        if index is None and search.next_try and self.t.active=={1} and hc[1] is not True:
            self.t.stop()
        return index
    def retain_recovered(self,d,want,now,allowed):
        """Check the still-active client after preparing a substitute, right
        before removing its route. Registration can recover during that work."""
        search=self.search
        old=search.recheck
        if (old is None or want!={1} or self.t.active!=want or not self.t.ready() or
                self.t.signature!=(d['revision'],d['servers'][old]['id']) or not allowed()):
            return False
        try:
            live=observation(self.since,0)[0] if self.hc is health else self.hc(self.since)
        except Exception:return False
        if live!=(True,True) or not self.t.ready() or not allowed():return False
        return search.retain(time.monotonic() if self.hc is health else now)

    def tick(self,now):
        if not self.m.permit():
            self.resume_epoch=0
            self.reset_search()
            self.t.stop();self.m.route='unknown'
            return ('unknown','off','wait')
        net=self.ns()
        d=self.m.candidate()
        policy=self.scope()
        selected=net[2] if net else None
        mode=net_scope.effective(d['mode'],selected,policy)
        self.selection=policy
        changed=self.profile is not None and self.profile['revision']!=d['revision']
        if self.profile is not None and (changed or net!=self.last or self.last_mode!=mode):
            self.resume_epoch=0
        if changed:
            self.blocked=0
            self.reset_search()
            # A different server does not restore direct connectivity. Keep
            # established per-channel evidence only on this same network.
            self.app_required.intersection_update(self.t.active)
            if not self.t.active:self.policy.reset(net,now)
        self.profile=d
        self.eligible=mode!='off'
        if self.last_mode!=mode or self.last!=net:
            self.reset_search()
            self.app_required.clear()
            self.m.auto_seed=None
            if self.t.active or self.t.process:self.t.stop()
            self.policy.reset(net,now)
            self.last_mode=mode
            self.blocked=0
        if not self.eligible and (self.t.active or self.t.process):self.t.stop()
        mark=boundary()
        if not self.eligible or mark!=self.epoch:self.resume_epoch=0
        if net!=self.last or mark!=self.epoch:
            if self.last is not None or self.since or mark!=self.epoch:
                self.inherited=0
                self.pending=(self.pending or time.monotonic_ns()//1000) if mark==self.epoch else mark
            self.epoch=mark
            self.since=time.time()
            self.last=net;self.blocked=0
        if self.t.active and not self.t.ready():
            self.t.stop()
            if self.search:self.search.reject()
            self.blocked=now+20
        self.renewed=None
        self.failed_at=0
        if net and self.hc is health:
            hc,self.failed_at,self.renewed=observation(self.since,self.search.cut if self.search else None)
        else:hc=self.hc(self.since) if net else (None,None)
        manual=d.get('selection','auto')!='auto'
        ranked=bool(self.submit and not manual and d.get('servers') and self.eligible)
        # A slow direct probe must not block reading the newly connected client.
        # A healthy web channel stays direct and keeps its normal health check.
        settling=(ranked and self.t.active=={1} and self.search and
                  self.search.trial is not None and not self.search.confirmed and hc[0] is True)
        probe=mode=='auto' and not settling and (bool(self.t.active) or False in hc)
        direct=(None,None)
        if probe and self.pending and hc[0] is True and self.send is child:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(1) as pool:
                job=pool.submit(self.send,'probe')
                hc=self.site_registration(net,policy,mark,now,hc)
                try:direct=job.result()
                except Exception:pass
        else:
            hc=self.site_registration(net,policy,mark,now,hc)
            if probe:
                try:direct=self.send('probe')
                except Exception:pass
        # A TCP/TLS handshake does not prove that the local tunnel is serving
        # requests. Unknown evidence (including certificate errors) stays unknown.
        if mode=='auto' and (ranked or (manual and d.get('servers'))):
            direct=list(direct)
            for i in range(2):
                if i not in self.t.active:
                    if hc[i] is True:self.app_required.discard(i)
                    elif hc[i] is False and direct[i] is True:self.app_required.add(i)
                if i in self.app_required and direct[i] is True:direct[i]=False
        want,route,flag=self.policy.decide(now,net,mode,hc,direct,self.t.active,self.m.permit(),ranked=ranked)
        if self.m.candidate()['revision']!=d['revision'] or not self.m.permit() or self.scope()!=policy or boundary()!=mark or (want and net!=self.ns()):
            self.reset_search()
            self.t.stop();self.m.route='unknown'
            return ('unknown','off','wait')
        nodes=catalogue.selected(d)
        precheck=(ranked and not want and net and mode=='auto' and not self.t.active and
                  hc==(True,False) and direct[1] is False and not self.search and now>=self.blocked)
        if not ranked or (not want and not precheck):self.reset_search()
        if not manual and not ranked:
            nodes=auto_order(nodes,getattr(self.m,'auto_seed',None),net,d['revision'],now)
        signature=d['selection'] if manual else d['revision']
        def allowed():
            return (self.m.permit() and self.scope()==policy and boundary()==mark and
                    self.m.candidate()['revision']==d['revision'] and self.ns()==net)
        if precheck:self.prime(now,net,d,allowed)
        if ranked and want:
            if self.t.active-want:self.t.stop()
            idx=self.rank(net,d,want,hc,now,allowed)
            if not allowed():
                self.reset_search()
                self.t.stop();self.m.route='unknown'
                return ('unknown','off','wait')
            if idx is None:
                result=('failed','fault') if self.search.next_try else ('switch','wait')
                self.m.route=result[0]
                return result[0],d['mode'],result[1]
            nodes=[nodes[idx]]
            signature=(d['revision'],d['servers'][idx]['id'])
        if manual and self.t.active and self.t.signature!=signature:
            # Do not let the normal last-good rollback dial a different server after a manual selection.
            self.t.stop()
            if want:route,flag='switch','wait'
        manual_start=manual and bool(want) and self.t.active!=want
        if want and not nodes:
            self.t.stop()
            route,flag='failed','fault'
        elif want and now<self.blocked:
            route,flag='failed','fault'
        else:
            try:
                cut=time.monotonic_ns()//1000
                def build():return config(self.send('pin',nodes))
                if ranked and want and self.search.recheck is not None:
                    prepared=build()
                    if self.retain_recovered(d,want,now,allowed):
                        # The normal two-sample proof and origin check still apply.
                        self.policy.drops[1]=0
                        self.policy.good[1]=0
                        self.policy.entered[1]=self.search.trial
                        route,flag='switch','wait'
                    elif allowed():
                        self.search.recheck=None
                        self.t.reconcile(want,signature,lambda:prepared)
                    else:raise Stopped()
                else:self.t.reconcile(want,signature,build)
                if manual_start:
                    if self.t.active!=want or self.t.signature!=signature:raise RuntimeError('manual route not applied')
                    self.since=time.time()
                    if 0 in want:
                        self.pending=cut
                        self.inherited=0
                    for channel in want:
                        self.policy.entered[channel]=time.monotonic() if self.hc is health else now
                        self.policy.drops[channel]=0
                        self.policy.good[channel]=0
                    route,flag='switch','wait'
                elif ranked and want and self.search.trial is None:
                    if self.t.active!=want or self.t.signature!=signature:raise RuntimeError('route not applied')
                    self.search.trial=time.monotonic() if self.hc is health else now
                    # The policy tracks channels, while ranking tracks exits.
                    # A different exit must get its own observation window.
                    for channel in want:
                        self.policy.entered[channel]=self.search.trial
                        self.policy.drops[channel]=0
                        self.policy.good[channel]=0
                    self.since=time.time()
                    print('LIVE checking',idx+1,route_rank.mask(want),flush=True)
                    if 0 in want:
                        self.pending=cut
                        self.inherited=0
                    route,flag='switch','wait'
                elif ranked and want and flag=='ok' and not self.search.confirmed:
                    route,flag='switch','wait'
            except Exception:
                if ranked and self.search:self.search.reject()
                else:self.blocked=now+30
                route,flag='failed','fault'
        if not self.m.permit() or self.scope()!=policy or self.m.candidate()['revision']!=d['revision'] or boundary()!=mark or (want and net!=self.ns()):
            self.reset_search()
            self.t.stop();self.m.route='unknown'
            return ('unknown','off','wait')
        self.m.route=route
        return route,d['mode'] if d['nodes'] else 'empty',flag

    def site_registration(self,net,policy,mark,now,hc):
        if self.pending and hc[0] is True:
            from registration import registered_since
            if registered_since(self.pending) or self.inherited_site(net,policy,mark,now):
                self.pending=self.inherited=0
            else:return (None,hc[1])
        return hc

def peer_ok(sock,uid):
    if uid<100 or uid==65534:return False
    pid,user,_=struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
    return pid>1 and user==uid
async def serve_manager(m,guard_uid,reader,writer):
    try:
        if not peer_ok(writer.get_extra_info('socket'),guard_uid) or not m.permit():return
        raw=await asyncio.wait_for(reader.readline(),1.5)
        if not 0<len(raw)<=4096:return
        msg=json.loads(raw,object_pairs_hook=sub.pairs)
        result=await asyncio.to_thread(m.apply,msg)
        if m.permit():
            writer.write(json.dumps(result).encode()+b'\n')
            await writer.drain()
    except Exception:pass
    finally:writer.close()

def local_peer(sock):
    pid,user,_=struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
    return pid>1 and user==0

async def serve_panel(manager,reader,writer):
    try:
        if not manager.permit() or not local_peer(writer.get_extra_info('socket')):return
        raw=await asyncio.wait_for(reader.readline(),1.0)
        if not 0<len(raw)<=512:return
        msg=json.loads(raw,object_pairs_hook=sub.pairs)
        if isinstance(msg,dict) and msg.get('action')=='ping':
            import panel_ping
            result=await panel_ping.execute(manager,msg,reader,writer,network,boundary)
        else:result=await asyncio.to_thread(catalogue.physical,manager,msg)
        if manager.permit():
            writer.write(json.dumps(result,separators=(',',':')).encode()+b'\n')
            await writer.drain()
    except Exception:pass
    finally:writer.close()

async def main():
    if net_scope.held() or not transport.capability() or os.geteuid()!=0 or not permitted():raise Stopped()
    if BINARY.is_symlink() or BINARY.stat().st_uid or BINARY.stat().st_mode&0o022:raise Stopped()
    if hashlib.sha256(BINARY.read_bytes()).hexdigest()!=PIN:raise Stopped()
    guard=user_id(os.environ['TID_GUARD_USER'])
    identities=[user_id(n) for n in ('tid-portable-run','tid-portable-engine',*(scope[0] for scope in transport.SCOPE))]
    if len(set([guard,*identities]))!=5:raise Stopped()
    # These are service-managed directories. A missing key never replaces an existing vault.
    for path in (RUN,DATA,HERE):
        if path.resolve()!=path or path.stat().st_uid or path.stat().st_mode&0o022:raise Stopped()
    if not DATA.joinpath('key').exists():
        if DATA.joinpath('sealed').exists():raise Stopped()
        durable(DATA/'key',secrets.token_bytes(32))
    key=DATA/'key'
    if key.is_symlink() or key.stat().st_mode&0o077 or key.stat().st_uid:raise Stopped()
    manager=Manager(Vault(DATA/'sealed',key.read_bytes()),lambda n:child('check',n),permitted,fetch_profile)
    def vpn_allowed():
        if not permitted() or not loop.eligible or manager.candidate()['revision']!=loop.profile['revision']:return False
        return net_scope.read()==loop.selection and boundary()==loop.epoch
    tunnel=transport.Tunnel(transport.Kernel(user_id,vpn_allowed,transport.owned_ip,transport.available),start_core,vpn_allowed)
    import panel_ping
    event_loop=asyncio.get_running_loop()
    def submit(nodes,batch,allowed):
        return asyncio.run_coroutine_threadsafe(panel_ping.qualify(nodes,batch,allowed),event_loop)
    manager.history=route_rank.History(DATA/'route-history.json')
    loop=Loop(manager,tunnel,history=manager.history,submit=submit)
    async def accept(r,w):await serve_manager(manager,guard,r,w)
    sock=RUN/'manager.sock'
    server=await asyncio.start_unix_server(accept,path=str(sock),limit=4096)
    import pwd
    group=pwd.getpwuid(guard).pw_gid
    if group==0:raise Stopped()
    os.chown(sock,0,group)
    os.chmod(sock,0o660) # SO_PEERCRED pins Guard; no TCP listener
    async def accept_panel(r,w):await serve_panel(manager,r,w)
    local_sock=RUN/'panel.sock'
    lcd=await asyncio.start_unix_server(accept_panel,path=str(local_sock),limit=512,start_serving=False)
    os.chmod(local_sock,0o600)
    await lcd.start_serving()
    stop=asyncio.Event()
    import signal
    for sig in (signal.SIGTERM,signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    refresh=None
    try:
        async with server,lcd:
            while not stop.is_set() and permitted():
                try:result=await asyncio.to_thread(loop.tick,time.monotonic())
                except Exception:
                    loop.reset_search()
                    tunnel.stop()
                    manager.route='unknown'
                    result=('unknown','off','wait')
                if not permitted():break
                durable(RUN/'route',(' '.join(result)+' '+str(loop.epoch)+' '+str(sum(1<<i for i in tunnel.active))+'\n').encode(),0o644)
                if loop.eligible and (refresh is None or refresh.done()):
                    if refresh:
                        with contextlib.suppress(Exception):refresh.result()
                    refresh=asyncio.create_task(asyncio.to_thread(manager.refresh))
                end=time.monotonic()+loop.wait_interval(result)
                while time.monotonic()<end and permitted() and not stop.is_set():
                    if loop.search and loop.search.pending and loop.search.pending.done():break
                    if loop.profile is not None and (loop.selection!=net_scope.read() or loop.profile is not manager.candidate() or boundary()!=loop.epoch):break
                    await asyncio.sleep(.2)
    finally:
        loop.reset_search()
        tunnel.stop()
        (RUN/'route').unlink(missing_ok=True)
        local_sock.unlink(missing_ok=True)
        sock.unlink(missing_ok=True)
if __name__=='__main__':
    if sys.argv[1:]==['cleanup'] and sys.flags.isolated and os.geteuid()==0:
        transport.recover_rules()
    elif sys.argv[1:]==['serve'] and sys.flags.isolated:asyncio.run(main())

