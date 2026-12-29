"""Per-process IPv4 routes. No default-table edits. Inject the kernel interface for offline tests."""
from concurrent.futures import ThreadPoolExecutor
import ipaddress,socket,json,subprocess,sys,os,time,ssl
from pathlib import Path
import subscriptions as sub

EDGE=('region1.v2.argotunnel.com','region2.v2.argotunnel.com')
CONTROL='api.openai.com'
DEVICE='tidvpn25'
TABLE=30251
PREF=30251
SCOPE=(('timenti-nanokvm-tunnel',7844,('tcp','udp')),('timenti-mcp',443,('tcp',)))
def tcp(host,port,tls=False):
    try:
        addr=sub.resolve(host)
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as conn:
            conn.settimeout(2.4)
            conn.connect((addr,port))
            if tls:
                with ssl.create_default_context().wrap_socket(conn,server_hostname=host):pass
        return True
    except ssl.SSLError:return None  # certificate failures never trigger fallback
    except (socket.gaierror,sub.Invalid):return None
    except OSError:return False

def probe():
    with ThreadPoolExecutor(3) as pool:
        a,b,c=[pool.submit(tcp,*args) for args in ((*[(name,7844) for name in EDGE],(CONTROL,443,True)))]
        edge=(a.result(),b.result())
        return (True if True in edge else None if None in edge else False,c.result())

def pin(nodes):
    # Re-resolve on activation. No untrusted domain or redirect can select loopback, USB or LAN.
    pinned=[]
    for node in nodes:
        try:pinned.append(dict(node,server=sub.resolve(node['server'])))
        except (OSError,ValueError,sub.Invalid):pass
    if not pinned:raise ValueError('resolution')
    return pinned

def rules(channels,users):
    result=[]
    for i in sorted(channels):
        if i not in (0,1):raise ValueError()
        name,port,protocols=SCOPE[i]
        uid=users(name)
        if type(uid) is not int or uid<100 or uid==65534 or uid>=2**31:raise ValueError('uid')
        for k,proto in enumerate(protocols):
            result.append(('pref',str(PREF+2*i+k),'uidrange',f'{uid}-{uid}',
                           'ipproto',proto,'dport',str(port),'lookup',str(TABLE)))
    return result

class Kernel:
    def __init__(self,users,permit,execute,available):
        self.users,self.permit,self.execute,self.available=users,permit,execute,available
        self.undo=[]
    def activate(self,channels):
        if self.undo or not self.permit() or not self.available():raise RuntimeError('busy')
        try:self.update(channels)
        except BaseException:
            self.clear()
            raise
    def update(self,channels):
        """Only reconcile the owned selectors. Never restart a healthy shared
        tunnel or remove the other service's rules when its peer comes online."""
        if not self.permit():raise RuntimeError('closed')
        entries=rules(channels,self.users)
        if not entries:raise RuntimeError('scope')
        # A separate table contains only public destinations of the two installed services.
        # Everything else falls through to the normal rules. Never install a default route.
        routes=set()
        if 0 in channels:routes.update(('198.41.192.0/24','198.41.200.0/24'))
        if 1 in channels:
            rows=socket.getaddrinfo(CONTROL+'.',443,socket.AF_INET,socket.SOCK_STREAM)
            if not rows or len(rows)>64:raise RuntimeError('address set')
            routes.update(sub.literal(row[4][0])+'/32' for row in rows)
        desired=[('route','del','table',str(TABLE),dest,'dev',DEVICE) for dest in sorted(routes)]
        desired.extend(('rule','del',*entry) for entry in entries)
        # Remove obsolete rules first. Never edit unrelated main-table routes.
        for cmd in reversed(self.undo.copy()):
            if cmd not in desired:
                self.execute(*cmd)
                self.undo.remove(cmd)
        for cmd in desired:
            if cmd not in self.undo:self.add(cmd[0],cmd[2:])
        if entries!=rules(channels,self.users) or not self.permit():raise RuntimeError('changed')
        self.undo[:]=desired
    def add(self,kind,args):
        if not self.permit():raise RuntimeError('closed')
        self.execute(kind,'add',*args)
        self.undo.append((kind,'del',*args))
    def clear(self):
        failed=[]
        while self.undo:
            cmd=self.undo.pop()
            try:self.execute(*cmd)
            except Exception:failed.append(cmd)
        self.undo=failed[::-1]
        if failed:raise RuntimeError('restore failed')

class Tunnel:
    def __init__(self,kernel,runner,permit,dev=lambda:Path('/sys/class/net/'+DEVICE).is_dir()):
        self.kernel,self.runner,self.permit,self.dev=kernel,runner,permit,dev
        self.active=set()
        self.process=None
        self.signature=None
        self.last_good=None
    def ready(self):
        return bool(self.process and self.process.poll() is None and self.dev())
    def start(self,target,cfg):
        if not self.permit() or self.dev():raise RuntimeError('isolation or interface conflict')
        self.process=self.runner(cfg)
        stop=time.monotonic()+4
        try:
            while not self.ready():
                if self.process.poll() is not None or not self.permit() or time.monotonic()>=stop:raise RuntimeError('startup')
                time.sleep(.08)
            self.kernel.activate(target)
            if not self.ready() or not self.permit():raise RuntimeError('lost')
            self.active=set(target)
        except BaseException:
            self.stop()
            raise
    def stop(self):
        try:self.kernel.clear()
        finally:
            self.active=set()
            self.signature=None
            self.last_good=None
            p,self.process=self.process,None
            if p is not None and p.poll() is None:
                p.terminate()
                try:p.wait(2)
                except subprocess.TimeoutExpired:p.kill();p.wait(1)
    def reconcile(self,wanted,rev,build):
        if not wanted or not self.permit():
            if self.process or self.kernel.undo:self.stop()
            return
        if self.ready() and rev==self.signature:
            if self.active==wanted:return
            try:
                self.kernel.update(wanted)
                if not self.permit() or not self.ready():raise RuntimeError('changed')
                self.active=set(wanted)
            except BaseException:
                self.stop()
                raise
            return
        cfg=build()
        if not self.permit():
            self.stop()
            raise RuntimeError('isolation')
        old=(self.active,self.signature,self.last_good) if self.ready() else None
        self.stop()
        try:self.start(wanted,cfg)
        except Exception:
            if old and old[2] and self.permit():
                self.start(old[0],old[2])
                self.signature,self.last_good=old[1:]
            raise
        self.signature,self.last_good=rev,cfg

def capability():
    return sys.platform=='linux' and os.uname().machine=='aarch64' and Path('/dev/net/tun').is_char_device()
def ip(*args):
    return subprocess.check_output(['/usr/sbin/ip','-4',*args],stderr=subprocess.DEVNULL,text=True,timeout=2)
def available():
    priorities={int(row.split(':')[0]) for row in ip('rule','show').splitlines()}
    return not priorities.intersection(range(PREF,PREF+4)) and not any(
        'table '+str(TABLE) in row for row in ip('route','show','table','all').splitlines())

# Rules survive process death. Routes bound to a nonpersistent TUN disappear
# with that interface. Journal only exact per-service rules, never credentials.
RUNTIME=Path('/run/tid-portable')
def marker(args):
    a=tuple(args)
    if len(a)!=10:raise ValueError('rule shape')
    uid=int(a[3].split('-')[0])
    if a not in rules({0,1},lambda _:uid):raise ValueError('unknown rule')
    return RUNTIME/('owned-'+a[1])

def present(args):
    marker(args)
    rows=[line.split() for line in ip('rule','show').splitlines() if line.split()[:1]==[args[1]+':']]
    if not rows:return False
    expected={'uidrange':args[3],'ipproto':args[5],'dport':args[7],'lookup':args[9],'from':'all'}
    row=rows[0][1:]
    if len(rows)!=1 or len(row)!=10 or dict(zip(row[::2],row[1::2]))!=expected:
        raise RuntimeError('rule conflict')
    return True

def owned_ip(kind,op,*args):
    if kind!='rule':return ip(kind,op,*args)
    path=marker(args)
    if op=='add':
        from portable import durable
        if path.exists() or present(args):raise RuntimeError('priority occupied')
        durable(path,json.dumps(args).encode('ascii'))
        ip(kind,op,*args)
        if not present(args):raise RuntimeError('kernel selectors')
    elif op=='del':
        if tuple(json.loads(path.read_bytes()))!=args:raise RuntimeError('unexpected owner')
        if present(args):ip(kind,op,*args)
        if present(args):raise RuntimeError('rule retained')
        path.unlink()
    else:raise ValueError('operation')

def recover_rules():
    for n in range(PREF,PREF+3):
        path=RUNTIME/('owned-'+str(n))
        if not path.exists():continue
        st=path.lstat()
        if path.is_symlink() or st.st_uid!=os.geteuid() or st.st_nlink!=1 or st.st_size>512 or st.st_mode&0o077:
            raise RuntimeError('invalid record')
        args=tuple(json.loads(path.read_bytes()))
        if marker(args)!=path:raise RuntimeError('bad identity')
        owned_ip('rule','del',*args)

