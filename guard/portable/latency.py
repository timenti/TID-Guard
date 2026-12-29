"""Fixed HTTPS checks through a single exit. Log only ordinal, stage, status and elapsed time."""
from concurrent.futures import ThreadPoolExecutor,as_completed
from contextlib import ExitStack
import base64,ssl,socket,time,os,subprocess,secrets,json,re
import subscriptions as sub
from transport import CONTROL

LOCAL='127.0.0.1'
HOST='kvm.example.invalid'
LIMIT=4
def port(stack):
    sock=stack.enter_context(socket.socket(socket.AF_INET,socket.SOCK_STREAM))
    sock.bind((LOCAL,0))
    return sock.getsockname()[1]

def settings(pinned,ports,password):
    entrances=[]
    exits=[]
    rules=[]
    tags=['node'+str(i) for i in sorted(pinned)]
    exits=[dict(pinned[i],tag=tag) for i,tag in zip(sorted(pinned),tags)]
    for i in ports:
        src='test'+str(i)
        dst='node'+str(i)
        if dst not in tags:raise ValueError()
        entrances.append(dict(type='http',tag=src,listen=LOCAL,listen_port=ports[i],
                              users=[dict(username='tid',password=password)]))
        for host in (HOST,CONTROL):
            rules.append(dict(inbound=[src],domain=[host],port=[443],network='tcp',
                              action='route',outbound=dst,override_address=host,override_port=443))
    rules.append(dict(action='reject'))
    return dict(log=dict(disabled=True),inbounds=entrances,outbounds=exits,route=dict(rules=rules))

def header(sock,end):
    raw=bytearray()
    while b'\r\n\r\n' not in raw:
        left=end-time.monotonic()
        if left<=0:raise TimeoutError()
        if len(raw)>16384:raise ValueError()
        sock.settimeout(left)
        chunk=sock.recv(2048)
        if not chunk:raise EOFError()
        raw.extend(chunk)
    if len(raw)>16384:raise ValueError()
    match=re.match(rb'HTTP/1\.[01] ([0-9]{3})(?: [^\r\n]*)?\r\n',raw)
    if not match:raise ValueError()
    return int(match[1])

def sample(proc,port,password,context,ready_by,host):
    if host not in (HOST,CONTROL):raise ValueError()
    auth=base64.b64encode(('tid:'+password).encode())
    target=(host+':443').encode('ascii')
    request=b'CONNECT '+target+b' HTTP/1.1\r\nHost: '+target+b'\r\nProxy-Authorization: Basic '+auth+b'\r\n\r\n'
    stage='local'
    start=time.perf_counter()
    def finish(code,score=None):
        return score,code,max(0,min(99999,round((time.perf_counter()-start)*1000)))
    try:
        while True:
            if proc.poll() is not None:return finish('engine')
            try:
                raw=socket.create_connection((LOCAL,port),timeout=.25)
                break
            except (ConnectionRefusedError,TimeoutError):
                if time.monotonic()>=ready_by:return finish('local-time')
                time.sleep(.025)
        with raw:
            # Exclude process startup and listener readiness. Include the proxy and TLS handshakes.
            start=time.perf_counter()
            stage='proxy'
            end=time.monotonic()+3.5
            raw.settimeout(3.5)
            raw.sendall(request)
            proxy=header(raw,end)
            if proxy!=200:return finish('P'+str(proxy))
            stage='tls'
            raw.settimeout(max(.001,end-time.monotonic()))
            with context.wrap_socket(raw,server_hostname=host) as s:
                stage='http'
                # Public reachability only. Never copy tunnel credentials or
                # replay any authenticated request through the test proxy.
                s.sendall(('HEAD / HTTP/1.1\r\nHost: '+host+'\r\nConnection: close\r\n\r\n').encode('ascii'))
                status=header(s,end)
                elapsed=time.perf_counter()-start
                # The origin may be offline precisely because this device is
                # reconnecting. A verified HTTPS error still measures the path.
                # Never turn it into a positive readiness signal for either service.
                if elapsed<=3.5 and 200<=status<=599:
                    ms=max(1,round(elapsed*1000))
                    if host==CONTROL:
                        # The public root may not have a handler. Only the live
                        # tunnel client's control-plane can prove registration.
                        return finish('H'+str(status),ms if status in (200,204,404,405) else None)
                    if status==200:return finish('H200',ms)
                    if status>=400:return finish('H'+str(status),dict(ms=ms,http=status))
                    return finish('H'+str(status))
                return finish('http-time' if elapsed>3.5 else 'http-invalid')
    except ssl.SSLCertVerificationError as exc:
        code=exc.verify_code
        return finish('cert'+(str(code) if type(code) is int and 0<=code<=999 else ''))
    except (TimeoutError,socket.timeout):return finish(stage+'-time')
    except (EOFError,ssl.SSLEOFError,ConnectionResetError,BrokenPipeError):return finish(stage+'-closed')
    except ssl.SSLError:return finish(stage+'-ssl')
    except (OSError,ValueError):return finish(stage+'-error')

def measure(proc,port,password,context,ready_by,host=HOST):
    return sample(proc,port,password,context,ready_by,host)[0]

def diagnostic(rows):
    """Best-effort local journal, only after both checks finish for every row."""
    try:
        import syslog
        token=secrets.token_hex(6)
        syslog.openlog('tid-ping',0,syslog.LOG_USER)
        for i,(web,control) in sorted(rows.items()):
            syslog.syslog(syslog.LOG_INFO,' '.join(map(str,('G1',token,i+1,web[1],web[2],control[1],control[2]))))
        syslog.syslog(syslog.LOG_INFO,'G1 '+token+' end '+str(len(rows)))
    except (ImportError,OSError,RuntimeError,ValueError):pass

def engine(binary,cfg):
    env=dict(os.environ,GOMEMLIMIT='48MiB',GOMAXPROCS='2')
    proc=subprocess.Popen([str(binary),'run','-c','stdin'],stdin=subprocess.PIPE,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
    try:
        with proc.stdin:proc.stdin.write(json.dumps(cfg).encode())
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    return proc
def stop(proc):
    if proc.poll() is None:proc.terminate()
    try:proc.wait(1.5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()

def paired(web,mcp):
    if type(mcp) is not int or web is None:return None
    if type(web) is dict:return web
    return max(web,mcp)

def path_cost(web,control):
    """Transport timing alone can schedule a trial. Only Loop can confirm it."""
    score,code,elapsed=control
    # HEAD / is not a tunnel API call. A 421 after a verified TLS handshake
    # says nothing about registration. Leave the observed result untouched.
    # A refusal, timeout or certificate error must not be used as timing.
    if code=='H421' and score is None and type(elapsed) is int and 1<=elapsed<=3500:
        score=elapsed
    return paired(web[0],score)

def run(binary,nodes,report,*,manual=True,detail=None,order=None):
    if not 1<=len(nodes)<=64:raise ValueError()
    if order is not None and (not manual or type(order) is not list or
            any(type(n) is not int for n in order) or sorted(order)!=list(range(len(nodes)))):
        raise ValueError('catalogue order')
    pinned={}
    split={}
    if detail is None and manual and str(binary)=='/usr/local/lib/tid-portable/sing-box':
        detail=diagnostic
    if detail and order is not None:
        sink=detail
        def detail(rows):
            sink({order[i]:v for i,v in rows.items()})
    with ThreadPoolExecutor(LIMIT) as pool:
        pending={pool.submit(sub.resolve,n['server']):i for i,n in enumerate(nodes)}
        for future in as_completed(pending):
            i=pending[future]
            try:pinned[i]=dict(nodes[i],server=future.result())
            except (OSError,sub.Invalid,ValueError):
                split[i]=((None,'resolve',0),)*2
                report(i,None)
    if not pinned:
        if detail:detail(split)
        if manual:report(-1,None)
        return
    context=ssl.create_default_context()
    context.minimum_version=ssl.TLSVersion.TLSv1_2
    # Both requests share the same fixed exit. No URLTest group may move
    # either request between exits while a measurement is in progress.
    password=secrets.token_hex(24)
    with ExitStack() as stack:
        ports={i:port(stack) for i in sorted(pinned)}
        cfg=settings(pinned,ports,password)
    proc=engine(binary,cfg)
    replies=[]
    try:
        ready_by=time.monotonic()+3.
        with ThreadPoolExecutor(LIMIT*2) as pool:
            results={i:{} for i in pinned}
            pending={pool.submit(sample,proc,ports[i],password,context,ready_by,h):(i,h)
                     for i in sorted(pinned) for h in (HOST,CONTROL)}
            for future in as_completed(pending):
                i,h=pending[future]
                results[i][h]=future.result()
                if len(results[i])<2:continue
                split[i]=results[i][HOST],results[i][CONTROL]
                result=path_cost(*split[i])
                report(i,result)
                if type(result) is int:replies.append((result,i))
        if proc.poll() is not None:raise RuntimeError('terminated')
        if detail:detail(split)
        if manual:
            if not replies:report(-1,None)
            else:
                first=min(replies)[1]
                with ThreadPoolExecutor(2) as pool:
                    check=[pool.submit(sample,proc,ports[first],password,context,ready_by,h)
                           for h in (HOST,CONTROL)]
                    report(-1,path_cost(*(f.result() for f in check)))
            if proc.poll() is not None:raise RuntimeError('terminated')
    finally:stop(proc)

