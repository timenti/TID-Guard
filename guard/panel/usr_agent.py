"""Local-only incident switch for the reviewed NanoKVM Pro board.

No socket, HTTP endpoint, key injection, writable GPIO or remote open operation.
The boot helper can only enforce an existing latch, never clear one.
"""
from pathlib import Path
import os,subprocess,sys,time,stat,sqlite3,socket,json,threading,signal
if __name__=='__main__':sys.path.extend(['/userapp/TID','/userapp/TID/apps/Guard'])
from isolation import Latch
from usr_io import Screen,button

STATE=Path('/var/lib/tid-usr')
PERMIT=Path('/run/tid-usr/permit')
DB=Path('/var/lib/timenti-exchange/metadata/guard-devices.sqlite')
TICKETS=Path('/run/timenti-kvm-transfer')
LOCAL=('nanokvm','kvmadmin','ttyd','ssh','timenti-exchange','timenti-exchange-s3',
       'timenti-exchange-lease','timenti-exchange-gateway','timenti-session-guard','timenti-session-lan',
       'timenti-kvm-transfer','timenti-kvm-mcp-proxy','timenti-kvm-extra','timenti-pc-picker')
TUNNELS=('timenti-nanokvm-tunnel','timenti-openai-mcp')
SERVICES=LOCAL+TUNNELS
PICKER_RELAY='timenti-picker-guard'
NATIVE=('nanokvm','kvmadmin')
BRIDGE='timenti-kvm-transfer'
GATED=('timenti-pc-picker','timenti-exchange-gateway',PICKER_RELAY)
BASE=tuple(u for u in LOCAL if u not in (*NATIVE,*GATED,BRIDGE))
# kvmcomm owns the button. The SD mount, ATX daemon, USB installer and panel
# remain local. Network filtering is independent of the set of processes.
TOOLS=('iptables','ip6tables')
CHAIN='TID_USR_LOCAL'
HOOKS={'INPUT':('!','-i','lo'),'OUTPUT':('!','-o','lo'),'FORWARD':()}
# The two local systemd units start after the early boot gate. Both own
# position one, and verify it themselves. Match their entire restrictive
# bodies, never a chain name alone. No ACCEPT, redirects or other jumps.
PREFIXES={
    'INPUT':('TIMENTI_GUARD_IN',(
        ('-i','lo','-j','RETURN'),
        *(('-p','tcp','-m','tcp','--dport',port,'-j','DROP') for port in ('80','443','8999')),
        ('-p','udp','-m','udp','--dport','65502','-j','DROP'),
        ('-j','RETURN'))),
    'FORWARD':('TIMENTI_KVM_USB',(
        ('-i','usb0','-j','DROP'),('-o','usb0','-j','DROP')))}
def check(ok,why):
    if not ok:raise RuntimeError(why)
def run(*a,timeout=8):
    return subprocess.check_output(a,timeout=timeout,stderr=subprocess.DEVNULL,text=True).strip()
def ctl(*a,timeout=36):
    return run('systemctl',*a,timeout=timeout)
STAGE='USR'
def stage(name):
    global STAGE
    STAGE=name

def rule(tool,*args):
    return run(tool,'-w','3',*args,timeout=5)
def valid_marker():
    try:
        for f in (STATE,STATE/'isolation'):
            info=f.lstat()
            if info.st_uid or info.st_mode&0o077:return False
            if f==STATE and not stat.S_ISDIR(info.st_mode):return False
            if f!=STATE and (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1):return False
        return f.read_bytes()==b'local-open-v1\n'
    except OSError:return False
def permit():
    PERMIT.parent.mkdir(mode=0o700,exist_ok=True)
    PERMIT.touch(mode=0o600)
def prefix_position(name,rules):
    if name not in PREFIXES:return 1
    chain,body=PREFIXES[name]
    jump=('-A',name,'-j',chain)
    first=next((r for r in rules if r[:2]==('-A',name)),None)
    if first!=jump:return 1
    declared=rules.count(('-N',chain))==1
    actual=tuple(r[2:] for r in rules if r[:2]==('-A',chain))
    return 2 if declared and actual==body and rules.count(jump)==1 else 1

def decode_rules(raw,positions=None):
    # xtables and nft use different whitespace. Never ignore a match, a
    # different interface, the position of a rule, or a duplicate jump.
    rules=[tuple(x.split()) for x in raw.splitlines() if x.strip()]
    result={}
    for name,args in HOOKS.items():
        lines=[s for s in rules if s[:2]==('-A',name)]
        want=('-A',name,*args,'-j',CHAIN)
        place=prefix_position(name,rules)
        if positions is not None:positions[name]=place
        # During boot the USR gate may be first for a few seconds. After
        # Guard/USB start it must immediately follow their verified drop-only
        # policy, with no intervening rule. No other order is trusted.
        valid=lines[:1]==[want] or (place==2 and lines[1:2]==[want])
        result[name]=(want in lines,valid and lines.count(want)==1)
    good=[s for s in rules if s[:2]==('-A',CHAIN)]==[('-A',CHAIN,'-j','DROP')]
    return result,good,('-N',CHAIN) in rules

def hooks(tool):
    return decode_rules(rule(tool,'-S'))

def family(tool):
    return '6' if 'ip6' in tool else '4'

def install_family(tool):
    code=family(tool)
    stage(code+'R')
    positions={}
    pins,good,exists=decode_rules(rule(tool,'-S'),positions)
    if not exists:
        stage(code+'N')
        rule(tool,'-N',CHAIN)
    if not good:
        stage(code+'D')
        check(not exists or not any(a for a,b in pins.values()) and
              not any(l.split()[:1]==['-A'] for l in rule(tool,'-S',CHAIN).splitlines()),'chain changed')
        rule(tool,'-A',CHAIN,'-j','DROP')
    for name,args in HOOKS.items():
        if not pins[name][1]:
            stage(code+name[:1])
            check(not pins[name][0],'existing jump displaced')
            rule(tool,'-I',name,str(positions[name]),*args,'-j',CHAIN)
    stage(code+'V')
    pins,good,exists=hooks(tool)
    check(good and exists and all(b for a,b in pins.values()),'read-back')

def select_filters():
    # The board can have mixed alternatives. A successful empty nft -S or
    # --test is not proof that this kernel can install the hooks. Prefer an
    # available native legacy table with all three built-in chains. Never
    # switch alternatives globally or lose an existing emergency chain.
    global TOOLS
    picked=[]
    for base in ('iptables','ip6tables'):
        selected=None
        for variant in (base+'-legacy',base+'-nft'):
            try:raw=rule(variant,'-S')
            except (OSError,subprocess.SubprocessError):continue
            if decode_rules(raw)[2]:
                selected=variant
                break
            if selected is None and set(HOOKS)<={l.split()[1] for l in raw.splitlines() if l.startswith('-P ')}:
                selected=variant
        picked.append(selected or base)
    TOOLS=tuple(picked)
    event('packet filters '+' '.join(TOOLS))

def fenced():
    for tool in TOOLS:
        pins,good,exists=hooks(tool)
        if not (good and exists and all(b for a,b in pins.values())):return False
    return True
def seal():
    PERMIT.unlink(missing_ok=True)
    errors=[]
    for tool in TOOLS:
        try:
            install_family(tool)
        except Exception as e:
            errors.append(STAGE)
            event('gate '+STAGE+' '+type(e).__name__+' '+str(getattr(e,'returncode','')))
    stage(errors[0] if errors else 'FV')
    check(not errors and fenced(),'incomplete fence')
def unseal():
    check(fenced(),'no verified fence')
    for tool in TOOLS:
        for name,args in HOOKS.items():
            rule(tool,'-D',name,*args,'-j',CHAIN)
        pins,good,_=hooks(tool)
        check(good and not any(a for a,b in pins.values()),'unexpected fence')
        rule(tool,'-D',CHAIN,'-j','DROP')
        rule(tool,'-X',CHAIN)
def boot():
    select_filters()
    if valid_marker():
        if all(not hooks(x)[2] for x in TOOLS):permit();return
    seal()
def expire(db,now):
    # This transaction never reads secrets. Only live mounts, temporary grants,
    # open pairing attempts and one-use tickets are retired. Keep device identities.
    db.execute('BEGIN IMMEDIATE')
    try:
        for column in ('pending','mount'):
            db.execute('INSERT OR REPLACE INTO ended_requests SELECT id,'+column+',? FROM devices WHERE kind=? AND '+column+' IS NOT NULL',(now+43200,'windows'))
        db.execute("DELETE FROM credentials WHERE device IN (SELECT id FROM devices WHERE kind='windows')")
        for table in ('tpm_sessions','tpm_challenges','tpm_candidates','ek_pending','proposals','owner_edits'):
            db.execute('DELETE FROM '+table)
        db.execute("""UPDATE devices SET mount=NULL,pending=NULL,deadline=0,until=0,code=NULL,
                   version=version+1 WHERE kind='windows' AND (mount IS NOT NULL OR pending IS NOT NULL)""")
        db.execute("UPDATE devices SET until=0,deadline=0,ticket=NULL,code=NULL,version=version+1 WHERE state IN ('pair','pending','ready') AND until>0")
        check(not db.execute("SELECT 1 FROM devices WHERE kind='windows' AND (mount IS NOT NULL OR pending IS NOT NULL)").fetchone(),'live mount')
        db.commit()
    except Exception:db.rollback();raise
def check_schema(source):
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as db, sqlite3.connect(':memory:') as test:
        # Validate the SQL on an empty schema, never copy the owner's credentials.
        names=('devices','credentials','ended_requests','tpm_sessions','tpm_challenges','tpm_candidates','ek_pending','proposals','owner_edits')
        for name in names:
            sql=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone()
            check(sql,'missing table '+name)
            test.execute(sql[0])
        expire(test,1)
def stopped():
    units=(*SERVICES,PICKER_RELAY)
    values=ctl('show','-p','ActiveState','--value',*units).split()
    return len(values)==len(units) and all(v in ('inactive','failed') for v in values)
def started(names):
    v=ctl('show','-p','ActiveState','--value',*names).split()
    return len(v)==len(names) and all(x=='active' for x in v)
def readiness():
    check(started(LOCAL),'service failed')
    check(Path('/run/timenti-kvm-extra/mcp.sock').is_socket(),'MCP not ready')
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(4)
        s.connect('/run/timenti-session-guard/approval.sock')
        s.sendall(b'{"op":"devices","action":"overview"}\n')
        check(json.loads(s.makefile('rb').readline(65536)).get('ok'),'guard unavailable')
def event(what):
    print(time.strftime('%FT%TZ',time.gmtime()),what,flush=True)

def wait_for(predicate,seconds,label):
    end=time.monotonic()+seconds
    while True:
        try:
            if predicate():return
        except (OSError,KeyError,ValueError,RuntimeError,subprocess.SubprocessError):pass
        if time.monotonic()>=end:raise RuntimeError(label)
        time.sleep(.25)

def vendor_start():
    # nanokvm_pre copies the app into RAM and asks systemd for a reload.
    # This board's manager defaults to 5s. Give only this start transaction
    # headroom, without replacing the vendor script or touching /etc.
    d=Path('/run/systemd/system/nanokvm.service.d')
    d.mkdir(exist_ok=True,mode=0o755)
    check(d.resolve()==d and d.stat().st_uid==0 and not d.stat().st_mode&0o022,'unsafe runtime unit directory')
    item=d/'95-tid-usr-start.conf'
    data=b'[Service]\nTimeoutStartSec=45s\n'
    if not item.is_symlink() and not item.exists():
        with item.open('xb') as f:
            f.write(data);os.fchmod(f.fileno(),0o644)
    check(not item.is_symlink() and item.stat().st_uid==0 and item.read_bytes()==data,'runtime override')
    try:
        ctl('daemon-reload',timeout=45)
        check(fenced(),'gate changed before vendor start')
        stage('NV')
        ctl('start',*NATIVE,timeout=60)
        wait_for(lambda:started(NATIVE),8,'native startup')
    finally:
        if not item.is_symlink() and item.read_bytes()==data:
            item.unlink()
            ctl('daemon-reload',timeout=45)

def usb_ready():
    # The unmodified transfer server binds this exact address, never a
    # wildcard. usbdev.sh creates it asynchronously after nanokvm starts.
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.bind(('10.177.171.1',0))
    return True

def tunnel_identity():
    import grp
    return started(TUNNELS[:1]) and grp.getgrnam(TUNNELS[0]).gr_gid>0

def start_protected():
    stage('NS')
    vendor_start()
    stage('UA')
    wait_for(usb_ready,30,'USB address')
    check(fenced(),'vendor changed fence')
    stage('DG')
    # DynamicUser creates the group required by the picker and nginx.
    # Start its owner behind BOTH fences, before the dependent services.
    ctl('start',TUNNELS[0],timeout=45)
    wait_for(tunnel_identity,16,'tunnel group')
    stage('BS')
    ctl('start',*BASE,BRIDGE,timeout=45)
    stage('PG')
    wait_for(tunnel_identity,15,'tunnel group')
    ctl('start',*GATED,timeout=45)
    stage('LG')
    def complete():
        readiness()
        return started((PICKER_RELAY,)) and usb_ready() and tunnel_identity() and fenced()
    wait_for(complete,20,'protected readiness')

class Backend:
    def __init__(self):
        self.on_close=None
        self.was_closed=False
    def failure_stage(self):
        return STAGE
    def seal(self):
        if self.on_close:self.on_close()
        seal()
        event('IPv4+IPv6 blocked')
    def quiesce(self):
        stage('QS')
        self.was_closed=False
        if not stopped():ctl('stop',*SERVICES,PICKER_RELAY,timeout=65)
        check(stopped(),'listener still running')
        # OpenSSH can leave children outside the listener unit (KillMode=process).
        # Never reopen with residual sessions.
        for p in Path('/proc').glob('[0-9]*/comm'):
            try:name=p.read_bytes().strip()
            except (FileNotFoundError,ProcessLookupError):continue
            check(name not in (b'sshd',b'sshd-session'),'SSH session still present')
        self.was_closed=True
        event('remote services stopped')
    def revoke(self):
        stage('RV')
        check(stopped(),'services active')
        check(DB.resolve()==DB and DB.is_file(),'device store')
        db=sqlite3.connect(DB.as_uri()+'?mode=rw',uri=True,timeout=6)
        try:expire(db,int(time.time()))
        finally:db.close()
        if TICKETS.is_dir():
            for f in TICKETS.glob('*.ticket'):
                if f.is_file() and not f.is_symlink():f.unlink()
        event('temporary sessions retired')
    def closed(self):
        return fenced() and not PERMIT.exists() and self.was_closed and stopped()
    def ready(self):
        stage('US')
        return self.closed() and button() is False
    def resume(self):
        # Start local listeners behind the intact fence. Only the local switch
        # can reach this branch after a verified short press and release.
        check(self.ready(),'local input')
        stage('LS')
        permit()
        start_protected()
        stage('FC')
        check(fenced() and button() is False,'pre-open check')
        unseal()
        stage('TN')
        ctl('start',*TUNNELS,timeout=45)
        wait_for(lambda:started((*SERVICES,PICKER_RELAY)),18,'recovery failed')
        time.sleep(1)
        check(started(SERVICES),'recovery failed')
        self.was_closed=False
        event('fresh services ready')

class LocalPanel:
    def __init__(self):
        self.mode='normal'
        self.screen=Screen()
        self.started=time.monotonic()
        self.last_error=None
    def paint(self,mode,seconds):
        if mode!=self.mode:
            self.started=time.monotonic()-seconds
            event('display '+mode+' '+self.screen.reason)
        self.mode=mode
    def run(self):
        while True:
            try:
                mode=self.mode
                if mode!='normal':
                    if self.screen.pause():
                        self.screen.show(mode,STAGE,self.started)
                    else:
                        time.sleep(.1)
                        continue
                elif self.screen.frozen:
                    self.screen.close()
                    # The existing TID process owns the LCD throughout. Its
                    # SIGCONT handler discards old menus and the event socket.
                    self.screen=Screen()
                self.last_error=None
            except Exception as e:
                if self.last_error!=type(e).__name__:event('panel '+type(e).__name__)
                self.last_error=type(e).__name__
                time.sleep(.6)
            time.sleep(max(.001,min(.06,self.screen.next-time.monotonic())) if self.mode!='normal' else .06)
class PhysicalSwitch:
    """Read only physical edges even when service shutdown takes several seconds."""
    def __init__(self):
        self.edges=threading.Event()
        self.detector=__import__('isolation').Release()
        self.expires=0
        self.sampling=True

    def record(self,value,t):
        if self.detector.read(value,t) and self.sampling and not self.edges.is_set():
            self.expires=t+40
            self.edges.set()
    def sample(self):
        while True:
            self.record(button(),time.monotonic())
            time.sleep(.025)
    def take(self,t):
        if not self.edges.is_set():return False
        self.edges.clear()
        return t<=self.expires
def serve():
    select_filters()
    panel=LocalPanel()
    bg=threading.Thread(target=panel.run,daemon=True);bg.start()
    backend=Backend()
    def notify(mode,seconds):
        panel.screen.reason=latch.reason if mode=='fault' else ''
        panel.paint(mode,seconds)
    latch=Latch(STATE,backend,notify)
    switch=PhysicalSwitch()
    def closing():
        if panel.mode not in ('blocked','fault'):panel.paint('closing',0)
    backend.on_close=closing
    threading.Thread(target=switch.sample,daemon=True).start()
    if valid_marker() and PERMIT.exists() and all(not hooks(x)[2] for x in TOOLS):
        latch.display('normal')
    else:
        panel.paint('closing',0)
        latch._close()
    event('watching physical USR')
    audit=0
    while True:
        t=time.monotonic()
        if latch.state!='normal':latch.tick()
        if switch.take(t):
            locked=latch.state in ('blocked','fault')
            switch.sampling=not locked
            try:
                if locked:
                    # Reconcile a failed stop once per physical request. Never open
                    # until every check, including revocation, succeeds.
                    if not backend.closed():latch._close()
                    if not backend.closed():raise RuntimeError('still isolating')
                    stage('RV')
                    panel.paint('opening',0)
                latch._physical_release()
            except Exception as e:
                event('local retry: '+type(e).__name__)
                latch._close(True)
            finally:switch.sampling=True
            audit=time.monotonic()+3
        if latch.state in ('blocked','fault') and t>=audit:
            try:valid=backend.closed()
            except Exception:valid=False
            if not valid:
                # A guard repair may only restrict access. No automatic release.
                latch._close(True)
            audit=time.monotonic()+(15 if latch.state=='fault' else 3)
        time.sleep(.035)
if __name__=='__main__':
    check(os.geteuid()==0 and sys.flags.isolated,'isolated root service')
    if sys.argv[1:]==['boot']:boot()
    elif not sys.argv[1:]:serve()
    else:raise SystemExit(2)

