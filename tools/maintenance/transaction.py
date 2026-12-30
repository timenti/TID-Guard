"""TID transactional updater for the existing R25 layout. No service is installed by preview."""
from pathlib import Path
from copy import copy
import contextlib,hashlib,io,json,os,re,shutil,stat,subprocess,sys,tempfile,time,zipfile
import inventory as inv

LIMIT=96*1024**2
STORE=Path('/var/backups/tid-lcd-b31b3c19')
WATCH='tid-suite-restore'
PRODUCT_PLAN=None
TTL=300 if PRODUCT_PLAN else 600
# Guard reads these paths on each HTTP request. Keep authenticated sockets open
# for a static-only transaction, including a return to the previous assets.
LIVE_ASSETS=frozenset({'guard/web/assets/guard.css','guard/exchange/style.css','guard/exchange/app.js'})
IMAGE='host/TID-Host.img'
HOST_UNIT='tid-host-media.service'
HOST_KEY='unit/'+HOST_UNIT
GROUPS={'guard':('timenti-session-guard',),'panel':('tid-panel',),
        'storage':('timenti-exchange','timenti-exchange-s3','timenti-exchange-sd','timenti-exchange-gateway','timenti-exchange-lease','timenti-exchange-network'),
        'mcp':('timenti-kvm-extra','timenti-kvm-mcp-proxy')}
REQUIRED=('tid-usr','tid-panel','tid-host-media','timenti-session-guard','timenti-exchange',
          'timenti-exchange-s3','timenti-kvm-extra','timenti-kvm-mcp-proxy','timenti-openai-mcp','timenti-nanokvm-tunnel')

if PRODUCT_PLAN:
    GROUPS['portable']=('tid-portable',)
    GROUPS['mcp']+=('timenti-kvm-transfer','timenti-kvm-power','timenti-kvm-pc-access')
    REQUIRED+=('tid-portable',*GROUPS['mcp'][2:])

def need(value,why):
    if not value:raise RuntimeError(why)
def encode(data):return json.dumps(data,sort_keys=True,separators=(',',':')).encode('ascii')
def sha(b):return hashlib.sha256(b).hexdigest()
def allowed(k):
    if k==IMAGE:return True
    group,_,rel=k.partition('/')
    return (group in GROUPS and rel and inv.listed(group,rel) and not rel.startswith(('physical/','/')) and all(part not in ('','.','..') for part in rel.split('/'))
        and not Path(rel).name.startswith(('test_','pc_','nanokvm_pc_','rotate-transfers','exchange_acl'))
        and not rel.startswith(('windows-jobs/','windows/')) and Path(rel).name not in
        ('isolation.py','usr_agent.py','usr_io.py','net_scope.py','vpn_guard.py','app.toml','material-license.txt','UPSTREAM_LICENSE'))
def validate(plan):
    if PRODUCT_PLAN:
        need(sha(encode(plan))==PRODUCT_PLAN,'release plan changed')
    need(plan['schema']==plan['base']['schema']==1 and re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._-]{0,40}',plan['tag']),'release')
    need(isinstance(plan['targets'],dict),'target list')
    for key,h in plan['targets'].items():
        need((bool(PRODUCT_PLAN) or allowed(key)) and key in plan['base']['files'] and re.fullmatch('[0-9a-f]{64}',h),'unsupported '+key)
        old=plan['base']['files'][key]
        need(old[3:]==[0,0,1] and old[2] in (0o644,0o755,0o600,0o400),'permissions '+key)
    need(not plan['base']['links'],'indirect files')
def inspect(z):
    p=json.loads(z.read('plan.json'))
    validate(p)
    names={'__main__.py','transaction.py','inventory.py','plan.json'}
    if not PRODUCT_PLAN:names.add('update_host_media.py')
    for key,h in p['targets'].items():
        n='payload/'+key
        names.add(n)
        need(0<z.getinfo(n).file_size<=LIMIT,'size '+key)
        with z.open(n) as stream:
            digest=hashlib.sha256()
            for chunk in iter(lambda:stream.read(262144),b''):digest.update(chunk)
            need(digest.hexdigest()==h,'digest '+key)
        if key.endswith('.py'):compile(z.read(n),key,'exec')
        if key==IMAGE:need(z.getinfo(n).file_size>=65536,'bad image')
    need(len(z.namelist())==len(names) and set(z.namelist())==names,'unexpected entries')
    return p

def ctl(*args,timeout=45):
    return subprocess.check_output(['systemctl',*args],text=True,timeout=timeout,stderr=subprocess.DEVNULL).strip()
RUN=Path('/run/tid-portable')
PERMIT=Path('/run/tid-usr/permit')
ISOLATION=Path('/var/lib/tid-usr/isolation')
TUN=Path('/sys/class/net/tidvpn25')
def usr_open():
    need(PERMIT.is_file() and not PERMIT.is_symlink() and ISOLATION.read_bytes()==b'local-open-v1\n','USR closed')

def policy():
    path=RUN/'route'
    st=path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_size<=64 and -.001<=time.time()-st.st_mtime<18,'route not current')
    parts=path.read_text('ascii').split()
    need(len(parts)==5,'route unavailable')
    key,mode,flag,epoch,scope=parts
    need(mode in ('auto','empty','off','always') and flag=='ok' and epoch.isdigit(),'route unsettled')
    need((key=='direct' and scope=='0' and not TUN.exists() and not any(RUN.glob('owned-*')))
         or (key=='vpn' and scope in ('1','2','3') and mode in ('auto','always')),'route not ready')
    boundary=RUN/'change'
    if boundary.exists():need(int(epoch)>=int(boundary.read_text('ascii')),'route changed')
    return parts

def opened():
    usr_open()
    if PRODUCT_PLAN:
        policy()
        return
    need((inv.ROOTS['portable']/'hold').read_bytes()==b'off\n' and not Path('/sys/class/net/tidvpn25').exists(),'VPN policy')
def route():
    state=encode(policy()) if PRODUCT_PLAN else b''
    return sha(state+b'\n'.join(sorted(line for line in Path('/proc/net/route').read_bytes().splitlines() if len(line.split())>7 and line.split()[1]==b'00000000')))
def health():
    opened()
    need(ctl('is-active',*REQUIRED).split()==['active']*len(REQUIRED),'inactive service')
    need(Path('/run/timenti-kvm-extra/mcp.sock').is_socket(),'MCP socket')
    s=Path('/proc/net/unix').read_text()
    need(all(k in s for k in ('tid.lcd.activity.v1','tid.monitor.control.v1')),'listeners')
    code="import sys;sys.path.insert(0,'/userapp/TID');from wifi_check import run_check;print(*run_check(0.))"
    need(subprocess.check_output(['/usr/bin/python3','-IB','-c',code],timeout=13,text=True).strip()=='ok ok','channel')

def await_restart(end):
    # tid-portable is PartOf the Guard unit. Its route disappears while Guard
    # restarts, then reappears before the VPN and both channels are ready.
    # Reserve time for three independent status checks and confirmation.
    stop=min(time.monotonic()+120,end-105)
    for attempt in range(41):
        usr_open()
        try:
            health()
            return
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            usr_open()
            if attempt==40 or time.monotonic()+3>=stop:raise
            time.sleep(3)

def sync(path):
    if os.name=='posix':
        fd=os.open(str(path),os.O_DIRECTORY|os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
def atomic(path,src,mode=0o600):
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
            tmp=Path(t.name)
            if isinstance(src,bytes):t.write(src)
            else:shutil.copyfileobj(src,t,262144)
            if os.name=='posix':os.fchmod(t.fileno(),mode)
            t.flush();os.fsync(t.fileno())
        os.replace(tmp,path);sync(path.parent)
    finally:
        if tmp:tmp.unlink(missing_ok=True)
def digest(p):
    need(p.is_file() and p.resolve()==p and p.stat().st_nlink==1,'indirect '+p.name)
    return inv.file_hash(p)
def verify_path(p,mode):
    if os.name=='posix':
        st=p.lstat()
        need(st.st_uid==st.st_gid==0 and stat.S_IMODE(st.st_mode)==mode,'owner/mode '+p.name)
        need(not p.parent.stat().st_mode&0o022 and p.parent.stat().st_uid==0,'parent')
def verify_files(p,after=False,unit=None):
    now=inv.collect()
    base=p['base']
    for name in ('guard','links'):
        need(now[name]==base[name],name+' drift')
    need(set(now['files'])==set(base['files']),'changed inventory')
    units=dict(base['unit_hashes'])
    if unit:units[HOST_UNIT]=unit
    need(all(now['unit_hashes'].get(k)==h for k,h in units.items()),'systemd drift')
    for k,item in base['files'].items():
        old,size,*attrs=item
        expected=p['targets'].get(k,old) if after else old
        current=now['files'][k]
        need(current[0]==expected and current[2:]==attrs,'mismatch '+k)
    return now
def verify_plan(p,after=False,unit=None):
    now=verify_files(p,after,unit)
    health()
    return now
def timer_name(tool):
    return WATCH+'-'+sha(str(tool).encode())[:16]
def arm(tool):
    # Retry outside the lock if the physical isolation gate is closed.
    name=timer_name(tool)
    subprocess.run(['systemd-run','--collect','--unit='+name,'--on-active='+str(TTL)+'s',
        '--property=RestartForceExitStatus=75','--property=RestartSec=60s',
        '--timer-property=AccuracySec=1s','/usr/bin/python3','-IBu',str(tool),'watch'],timeout=20,check=True)
    need(ctl('is-active',name+'.timer')=='active','watchdog inactive')

class Change:
    def __init__(self,z,plan,artifact,folder,paths):
        self.z,self.plan,self.src,self.dir=z,plan,artifact,folder
        self.tool=folder/'update.zip'
        self.paths=paths
        self.diff={k:[plan['base']['files'][k][0],h,plan['base']['files'][k][2]]
                   for k,h in plan['targets'].items() if h!=plan['base']['files'][k][0]}
        self.services=sorted({s for k in self.diff for s in GROUPS.get(k.split('/')[0],())})
        self.media=IMAGE in self.diff
        self.unit=None
        if self.media:
            self.paths[HOST_KEY]=inv.SERVICE/HOST_UNIT
            p=self.paths[HOST_KEY]
            old,new,_=self.diff[IMAGE]
            raw=(self.copy(HOST_KEY) if self.copy(HOST_KEY).exists() else p).read_bytes()
            need(sha(raw)==plan['base']['unit_hashes'][HOST_UNIT] and raw.count(old.encode())==1,'unit pin')
            self.unit=raw.replace(old.encode(),new.encode())
            self.diff[HOST_KEY]=[sha(raw),sha(self.unit),0o644]
    def copy(self,k):return self.dir/'before'/k
    def mark(self,n,v=b'1'):atomic(self.dir/n,v)
    def has(self,n):return (self.dir/n).is_file()
    def state(self):
        info=json.loads((self.dir/'state.json').read_bytes())
        need(digest(self.tool)==info['artifact'] and info['diff']==self.diff,'transaction drift')
        return info
    def media_safe(self,at):
        if self.media:
            import update_host_media as media
            media.status(self.diff[IMAGE][at])
            media.check_media(self.diff[IMAGE][at])
    def check_copies(self):
        for k,(old,_,_) in self.diff.items():need(digest(self.copy(k))==old,'damaged backup '+k)
    def prepare(self):
        verify_plan(self.plan)
        need(not self.dir.exists(),'previous transaction')
        if not self.diff:return
        self.media_safe(0)
        if self.services:need(ctl('is-active',*self.services).split()==['active']*len(self.services),'changed service inactive')
        total=sum(self.paths[k].stat().st_size for k in self.diff)+self.src.stat().st_size*2+32*1024**2
        for parent in {self.dir.parent,*(self.paths[k].parent for k in self.diff)}:
            need(shutil.disk_usage(parent).free>total,'insufficient space')
        # Publish only a complete, verified backup under the transaction name.
        # The suite lock serializes publishers. A power loss can leave only an
        # unarmed staging directory, never a partial change-* transaction.
        with tempfile.TemporaryDirectory(dir=self.dir.parent,prefix='.preparing-') as name:
            staged=copy(self)
            staged.dir=Path(name)
            staged.tool=staged.dir/self.tool.name
            staged._save_backup()
            need(not self.dir.exists(),'previous transaction')
            os.rename(staged.dir,self.dir)
        sync(self.dir.parent)
    def _save_backup(self):
        with self.src.open('rb') as f:atomic(self.tool,f)
        need(digest(self.src)==digest(self.tool),'bad updater copy')
        for k,(old,_,mode) in self.diff.items():
            f=self.paths[k]
            need(digest(f)==old,'changed before backup')
            verify_path(f,mode)
            self.copy(k).parent.mkdir(parents=True,exist_ok=True)
            with f.open('rb') as src:atomic(self.copy(k),src)
        self.check_copies()
        sync(self.dir/'before')
        self.mark('state.json',encode(dict(diff=self.diff,route=route(),artifact=digest(self.tool))))
        sync(self.dir)
    def write(self,restore):
        gate=usr_open if restore and PRODUCT_PLAN else opened
        gate()
        self.check_copies()
        for k,(old,new,mode) in self.diff.items():
            verify_path(self.paths[k],mode)
            need(digest(self.paths[k]) in ((old,new) if restore else (old,)),'concurrent change '+k)
        if self.media:
            import update_host_media as media
            media.check_media(digest(self.paths[IMAGE]))
            ctl('stop','tid-host-media')
        order=sorted(self.diff,key=lambda k:(k in (IMAGE,HOST_KEY),k==HOST_KEY,k))
        for k in order:
            gate()
            old,new,mode=self.diff[k]
            f=self.paths[k]
            expected=old if restore else new
            h=digest(f)
            if restore and h==old:continue
            need(h==(new if restore else old),'write conflict')
            if k==IMAGE:media.check_media(h)
            if restore:
                with self.copy(k).open('rb') as original:atomic(f,original,mode)
            elif k==HOST_KEY:atomic(f,self.unit,mode)
            else:
                with self.z.open('payload/'+k) as src:atomic(f,src,mode)
            need(digest(f)==expected,'readback '+k)
            verify_path(f,mode)
        gate()
        if self.media:
            media.health(self.diff[IMAGE][int(not restore)],self.diff[HOST_KEY][int(not restore)])
        if self.services and not LIVE_ASSETS.issuperset(self.diff):
            gate()
            ctl('restart',*self.services,timeout=90)
    def verify(self,after):
        state=self.state()
        self.check_copies()
        need(route()==state['route'],'route change')
        verify_plan(self.plan,after,sha(self.unit) if after and self.media else None)
        if self.services:need(ctl('is-active',*self.services).split()==['active']*len(self.services),'service unavailable')
    def apply(self):
        need(self.diff and not any(self.has(k) for k in ('armed','accepted','reverted')),'not a new transaction')
        state=self.state()
        need(state['route']==route(),'route drift')
        verify_plan(self.plan)
        self.check_copies()
        self.media_safe(0)
        end=time.monotonic()+TTL
        arm(self.tool)
        self.mark('armed',str(end).encode())
        try:
            self.write(False)
            if PRODUCT_PLAN:
                await_restart(end)
            self.verify(True)
            self.mark('ready')
        except BaseException:
            self.rollback()
            raise
    def rollback(self,manual=False):
        if self.has('reverted') or not self.has('armed'):return
        if self.has('accepted') and not self.has('restoring'):
            if not manual:return
            # A broken channel can itself be the reason to request a return.
            # Keep inventory, route and isolation gates before touching files.
            verify_files(self.plan,True,sha(self.unit) if self.media else None)
            need(route()==self.state()['route'],'route change')
        if PRODUCT_PLAN:usr_open()
        else:opened()
        self.state()
        if not self.has('restored'):
            self.mark('restoring')
            self.write(True)
            verify_files(self.plan)
            self.mark('restored')
        self.finish_return()
    def finish_return(self):
        need(self.has('restored'),'files not restored')
        self.verify(False)
        self.mark('reverted')
    def status(self):
        need(not self.has('restoring') or self.has('restored'),'return incomplete')
        if self.has('restored') and not self.has('reverted'):
            self.finish_return()
        else:
            self.verify(self.has('ready') and not self.has('reverted'))
    def confirm(self):
        need(self.has('ready') and not any(self.has(k) for k in ('accepted','restoring','reverted')),'not pending')
        self.verify(True)
        opened()
        need(ctl('is-active',timer_name(self.tool)+'.timer')=='active' and time.monotonic()+30<float((self.dir/'armed').read_bytes()),'expired')
        self.mark('accepted')

def pending(other):
    return any(d!=other and (d/'state.json').is_file() and (d/'armed').is_file()
               and (not (d/'accepted').exists() or (d/'restoring').exists())
               and not (d/'reverted').exists() for d in STORE.glob('change-*'))

def main():
    import fcntl,platform
    need(sys.flags.isolated and os.geteuid()==0 and platform.machine() in ('aarch64','arm64'),'root isolated ARM64 only')
    command,=sys.argv[1:]
    need(command in ('preview','prepare','apply','status','confirm','rollback','watch'),'command')
    src=Path(sys.argv[0]).resolve()
    for folder in (STORE,src.parent):
        need(folder.resolve()==folder and folder.stat().st_uid==0 and not folder.stat().st_mode&0o022,'unsafe parent')
    need(not src.parent.stat().st_mode&0o077 and src.stat().st_uid==0 and not src.stat().st_mode&0o022,'private staging only')
    os.umask(0o077)
    with contextlib.ExitStack() as stack:
        lock=stack.enter_context((STORE/'suite.lock').open('a'))
        fcntl.flock(lock,fcntl.LOCK_EX)
        z=stack.enter_context(zipfile.ZipFile(src))
        plan=inspect(z)
        folder=STORE/('change-'+plan['tag']+'-'+digest(src)[:12])
        t=Change(z,plan,src,folder,dict(inv.directory_paths()))
        if t.media:
            lock2=stack.enter_context(open('/run/tid-host-media-update.lock','a'))
            fcntl.flock(lock2,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print(plan['tag'],len(t.diff),'changes',t.services,flush=True)
        if command in ('prepare','apply','rollback','confirm'):need(not pending(folder),'other transaction')
        if command=='preview' or not t.diff:
            verify_plan(plan)
            t.media_safe(0)
            print('COMPATIBLE' if t.diff else 'ALREADY CURRENT','ROUTE PRESERVED' if PRODUCT_PLAN else 'VPN OFF')
            return
        if command=='prepare':
            t.prepare()
            print('BACKUP OK',t.tool)
            return
        need(src==t.tool,'use verified backup')
        if command=='status':
            try:t.status()
            finally:print({k:t.has(k) for k in ('armed','ready','accepted','restoring','restored','reverted')})
        elif command=='watch':
            try:t.rollback()
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                if t.has('reverted') or not (t.has('restored') or PRODUCT_PLAN and t.has('armed')):raise
                print('Recovery pending, waiting for verification.',flush=True)
                raise SystemExit(75)
        elif command=='rollback':t.rollback(True)
        elif command=='apply':t.apply()
        elif command=='confirm':t.confirm()
        print('DONE',command)
if __name__=='__main__':main()
