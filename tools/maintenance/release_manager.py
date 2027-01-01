"""Run in an independent local systemd job. The UI can request only fixed actions."""
from pathlib import Path
import contextlib,fcntl,json,os,platform,subprocess,sys,time,zipfile,secrets
import inventory,transaction as tx,release_shared as data,release_client as client
from update_preference import Preference,beta_enabled,previous as previous_entry
from release_public import PUBLIC
from release_shared import require

STATE=Path('/var/lib/tid-panel')
RESULT=STATE/'release-status.json'
IDLE=Path('/run/tid-release-idle')
PANEL=inventory.ROOTS['panel']/'preferences.py'
def installed(raw=None):
    import ast
    found,=[n.value.value for n in ast.parse(PANEL.read_bytes() if raw is None else raw).body
            if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='RELEASE']
    client.version(found)
    return found
def report(state,tag=''):
    tx.atomic(RESULT,data.encode(dict(state=state,tag=tag,stamp=int(time.time()),beta=beta_enabled(STATE))))
def inactive():
    return (Preference(STATE).read() and IDLE.is_file() and not IDLE.is_symlink() and
            0<=time.time()-IDLE.stat().st_mtime<10 and IDLE.read_bytes()==b'idle')
def runner(archive,command,timeout=100):
    subprocess.run(['/usr/bin/python3','-IBu',str(archive),command],check=True,timeout=timeout)
def panel_started(tag):
    # A running service alone doesn't mean the physical renderer opened.
    p=Path('/run/tid-panel/verified-frame')
    pid=tx.ctl('show','-p','MainPID','--value','tid-panel.service',timeout=4)
    require(pid.isdecimal() and int(pid)>1 and p.is_file() and not p.is_symlink()
            and p.stat().st_size<=64 and p.read_text('ascii')==tag+' '+pid,'panel not ready')

def stable(tool,deadline,tag=None):
    # A single transient green result does not commit the release.
    consecutive=0
    while time.monotonic()<deadline:
        try:
            tx.usr_open()
            remaining=deadline-time.monotonic()
            if remaining<=0:return False
            runner(tool,'status',min(42,remaining))
            if tag:panel_started(tag)
            if time.monotonic()>=deadline:return False
            consecutive+=1
            if consecutive>=3:return True
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            consecutive=0
        time.sleep(min(8,max(0,deadline-time.monotonic())))
    return False

def local_target(ticket,current,requested,inv,read):
    """Build the reverse change from data, never by running an archived tool."""
    import stat
    require(ticket and ticket['before']==requested and ticket['installed']==current,'backup changed')
    directory=tx.STORE/ticket['folder']
    s=directory.lstat()
    require(directory.resolve()==directory and stat.S_ISDIR(s.st_mode) and not s.st_uid and not s.st_mode&0o077,'backup directory')
    def checked(p,limit):
        st=p.lstat()
        require(stat.S_ISREG(st.st_mode) and not st.st_uid and not st.st_mode&0o077
                and st.st_nlink==1 and p.resolve()==p and 0<st.st_size<=limit,'backup file')
        return p.read_bytes()
    require(checked(directory/'accepted',1)==b'1' and not any((directory/k).exists()
        for k in ('restoring','restored','reverted')),'unconfirmed backup')
    tool=checked(directory/'update.zip',12*1024*1024)
    require(data.digest(tool)==ticket['digest'] and directory.name.endswith('-'+ticket['digest'][:12]),'backup identity')
    import io
    with zipfile.ZipFile(io.BytesIO(tool)) as z:
        require(z.getinfo('plan.json').file_size<=1048576,'backup plan')
        plan=json.loads(z.read('plan.json'))
    require(data.scope(set(plan['targets'])-{data.ENGINE}) and not inv['links'],'backup scope')
    old={}
    for key,h in plan['targets'].items():
        b=plan['base']['files'][key]
        require(inv['files'][key][0]==h and inv['files'][key][2:]==b[2:],'updated program changed')
        old[key]=read(key) if b[0]==h else checked(directory/'before'/key,2097152)
    require(installed(old['panel/preferences.py'])==requested,'backup version')
    # The publisher pinned the entirety of the old version and its result.
    # Applying that proof to the backups must reproduce the live installation.
    raw=checked(directory/'signed.zip',4*1024*1024)
    sig=checked(directory/'signed.zip.sig',64)
    expected=data.verified(raw,sig,PUBLIC,current,plan['base'],old.__getitem__)
    if data.ENGINE in old:
        expected=data.include_engine(expected,raw,old[data.ENGINE],plan['base'])
    require(set(expected)==set(old) and all(data.digest(expected[k])==plan['targets'][k] and expected[k]==read(k) for k in expected),
            'installed version differs')
    # A deliberate downgrade keeps the confirmed, backward-compatible verifier.
    # The independent recovery timer restores it on an unconfirmed upgrade.
    old.pop(data.ENGINE,None)
    return old

def remember(tool,current,tag,raw,signature):
    tx.atomic(tool.parent/'signed.zip',raw)
    tx.atomic(tool.parent/'signed.zip.sig',signature)
    return data.encode(dict(before=current,installed=tag,folder=tool.parent.name,digest=tx.digest(tool)))

def held(current,tag):
    try:
        limit=(STATE/'updates.paused-through').read_text('ascii')
        return data.version(current)<data.version(tag)<=data.version(limit)
    except FileNotFoundError:return False
    except (ValueError,OSError):return True

# One-time local handoff. Release 0.9.9 cannot parse a schema 3 ZIP.
# It remains installed until the *same* watched transaction replaces it.
LEGACY_ENGINE='6f891a57fe964a01175d068e6ec0e61a8be817b8620a0eeecdf097c0579829f8'
HANDOFF_TAG='v0.9.10-beta.1'

def handoff_gate(current,tag,manager,previous,incoming):
    import stat
    require(current=='v0.9.9' and tag==HANDOFF_TAG and beta_enabled(STATE),'handoff policy')
    require(data.digest(previous)==LEGACY_ENGINE,'unrecognised 0.9.9 verifier')
    require(manager==tx.STORE/'incoming'/'TID-Release.pyz' and manager.resolve()==manager,'handoff location')
    info=manager.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==0
            and not info.st_mode&0o077 and 0<info.st_size<=1048576,'handoff permissions')
    require(incoming and manager.read_bytes()==incoming,'handoff support mismatch')

def stage(raw,signature,tag,manager,*,previous=None,ticket=None,handoff=False):
    require(not handoff or (previous is None and ticket is None),'unexpected handoff')
    paths=dict(inventory.directory_paths())
    inv=inventory.collect()
    def read_old(k):
        p=paths[k]
        require(p.is_file() and p.resolve()==p and p.stat().st_size<=2097152,'invalid program path')
        return p.read_bytes()
    if ticket is not None:
        proposed=local_target(ticket,installed(),tag,inv,read_old)
    elif previous is None:
        proposed=data.verified(raw,signature,PUBLIC,tag,inv,read_old)
        installed_engine=read_old(data.ENGINE)
        proposed=data.include_engine(proposed,raw,installed_engine,inv)
        if handoff:
            handoff_gate(installed(),tag,manager,installed_engine,proposed.get(data.ENGINE))
        else:
            require(manager==paths[data.ENGINE],'unexpected verifier path')
    else:
        proposed=data.verified_return((raw,signature),previous,PUBLIC,tag,installed(),inv,read_old)
    name=('release-' if len(tag)<=24 else 'upd-')+tag+'-'+secrets.token_hex(4)
    require(len(name)<=41,'release identifier')
    if handoff:
        # Use the exact bytes authenticated above for the recovery runner.
        import io
        manager=io.BytesIO(proposed[data.ENGINE])
    with zipfile.ZipFile(manager) as z:
        blob=data.specialize(proposed,inv,z.read('transaction.py'),z.read('inventory.py'),name)
    work=tx.STORE/('stage-'+name)
    work.mkdir(mode=0o700)
    item=work/'candidate.zip'
    tx.atomic(item,blob)
    tool=tx.STORE/('change-'+name+'-'+data.digest(blob)[:12])/'update.zip'
    return item,tool

def local_release(current):
    """Owner-provisioned signed package for a manual update without GitHub."""
    import io,stat
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    inbox=tx.STORE/'incoming'
    try:info=inbox.lstat()
    except FileNotFoundError:return None
    require(stat.S_ISDIR(info.st_mode) and not info.st_uid and not info.st_mode&0o077
            and inbox.resolve()==inbox,'private package directory')
    def read(name,limit):
        p=inbox/name
        st=p.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not st.st_uid
                and not st.st_mode&0o077 and 0<st.st_size<=limit,'private package file')
        return p.read_bytes()
    signature=read(client.ASSET+'.sig',64)
    raw=read(client.ASSET,4*1024*1024)
    # Authenticate before parsing. stage() repeats this against the exact
    # installation, with the same scope, route and rollback as a download.
    Ed25519PublicKey.from_public_bytes(PUBLIC).verify(signature,data.KEY+raw)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        meta=z.getinfo('manifest.json')
        require(0<meta.file_size<=65536,'manifest')
        tag=json.loads(z.read(meta))['build']
    if client.version(tag)<=client.version(current) or (data.is_beta(tag) and not beta_enabled(STATE)):return None
    return tag,raw,signature

def run(action,requested,manager):
    tx.usr_open()
    handoff=action in ('handoff-check','handoff')
    auto=action=='auto'
    if auto and not inactive():return
    current='v0.0.0' if action in ('preview','first') else installed()
    if action in ('preview','first'):
        require(b"RELEASE=" not in PANEL.read_bytes(),'already managed')
    beta=action not in ('preview','first') and beta_enabled(STATE)
    returning=action=='restore'
    undo=action=='undo'
    ticket=previous_entry(STATE,current,beta) if undo else None
    def check_policy():
        if action not in ('preview','first'):
            require(beta_enabled(STATE)==beta,'channel changed')
        if undo:
            require(ticket and ticket==previous_entry(STATE,current,beta) and ticket['before']==requested,'previous release changed')
        if returning:require(not beta and data.is_beta(current),'manual return only')
    check_policy()
    report('checking')
    local=local_release(current) if handoff or action in ('check','install') else None
    if handoff:
        require(local and current=='v0.9.9' and beta and requested==local[0]==HANDOFF_TAG,'signed handoff not available')
        require(not tx.pending(None),'another update pending')
    if undo:
        tag=requested
    elif returning:
        tag=client.stable_tag(tx.usr_open)
        require(not data.is_beta(tag) and data.version('v0.9.9')<=data.version(tag)<data.version(current),'return target')
    elif action=='check' and not local and not beta and data.is_beta(current):
        tag=client.stable_tag(tx.usr_open)
        check_policy()
        if data.version(tag)<data.version(current):
            if data.version(tag)>=data.version('v0.9.9'):report('returnable',tag)
            else:report('current')
            return
    else:
        tag=local[0] if local else client.latest(current,tx.usr_open,beta=beta)
    check_policy()
    if not tag:
        report('current')
        return
    require(beta or not data.is_beta(tag),'not enrolled')
    if action=='check' or (auto and held(current,tag)):
        report('available',tag)
        return
    require(tag==requested or auto,'selection changed')
    if auto and not inactive():
        report('deferred',tag)
        return
    report('backup' if undo else 'loading',tag)
    if undo:
        raw=signature=None
    elif returning:
        previous=client.signed_asset(current,tx.usr_open)
        raw,signature=client.signed_asset(tag,tx.usr_open)
    else:
        raw,signature=local[1:] if local else client.download(current,tag,tx.usr_open,beta=beta)
    tx.usr_open()
    check_policy()
    item,tool=stage(raw,signature,tag,manager,**({'previous':previous} if returning else {'ticket':ticket} if undo else {'handoff':True} if handoff else {}))
    try:
        runner(item,'preview')
        if action in ('preview','handoff-check'):
            print('PREVIEW OK',tag)
            report('available',tag)
            return
        if auto and not inactive():
            report('deferred',tag)
            return
        check_policy()
        report('backup',tag)
        runner(item,'prepare')
        require(tool.read_bytes()==item.read_bytes(),'backup')
    finally:
        # The independent timer uses change-*/update.zip, never this staging
        # file. Remove just our copy, leaving any unexpected files untouched.
        with contextlib.suppress(OSError):
            item.unlink(missing_ok=True)
            item.parent.rmdir()
    print('BACKUP',tool,flush=True)
    if auto and not inactive():
        report('deferred',tag)
        return
    tx.usr_open()
    check_policy()
    backwards=undo or returning
    history=remember(tool,current,tag,raw,signature) if not backwards and action!='first' else None
    # Hold a failed upgrade as well as a manually reversed one. A new
    # version or explicit manual retry remains possible with auto enabled.
    tx.usr_open()
    check_policy()
    if auto and not inactive():
        report('deferred',tag)
        return
    tx.atomic(STATE/'updates.paused-through',(current if backwards else tag).encode('ascii'))
    report('applying',tag)
    runner(tool,'apply',230)
    report('verifying',tag)
    # Check imports from the installed copy in a fresh interpreter while the
    # independent recovery job is still armed.
    if not backwards:runner(inventory.SINGLE[data.ENGINE] if handoff else manager,'selftest',15)
    # Reserve 45 s for the confirm subprocess, plus its 30 s safety margin.
    deadline=min(time.monotonic()+102,float((tool.parent/'armed').read_bytes())-75)
    if not stable(tool,deadline,tag) or installed()!=tag:
        report('returning',tag)
        raise RuntimeError('unconfirmed release')
    runner(tool,'confirm',45)
    if history:
        tx.atomic(STATE/'updates.previous',history)
    else:
        (STATE/'updates.previous').unlink(missing_ok=True)
    report('installed',tag)
    print('CONFIRMED',tag,flush=True)
def notice():
    """Fetch release metadata without holding the interactive updater lock."""
    tx.usr_open()
    if Preference(STATE).read():return
    previous=RESULT.read_bytes() if RESULT.exists() else None
    current=installed()
    beta=beta_enabled(STATE)
    tag=client.latest(current,tx.usr_open,beta=beta)
    with (tx.STORE/'release.lock').open('a') as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        tx.usr_open()
        if installed()!=current or Preference(STATE).read() or beta_enabled(STATE)!=beta:return
        if previous!=(RESULT.read_bytes() if RESULT.exists() else None):return
        if tag:report('available',tag)
        else:report('current')

def main():
    require(sys.flags.isolated and os.geteuid()==0 and platform.machine() in ('aarch64','arm64'),'device only')
    cmd,*args=sys.argv[1:]
    if cmd=='selftest' and not args:
        require(Path(sys.argv[0]).resolve()==inventory.SINGLE[data.ENGINE],'verifier path')
        return
    require(cmd in ('check','install','preview','first','auto','notice','restore','undo','handoff-check','handoff') and len(args)==int(cmd in ('install','preview','first','restore','undo','handoff-check','handoff')),'argument')
    os.umask(0o077)
    for p in (STATE,tx.STORE):
        require(p.resolve()==p and p.is_dir() and not p.stat().st_uid and not p.stat().st_mode&0o022,'unsafe state')
    if cmd=='notice':
        # No foreground failure animation or status reset on a transient outage.
        try:notice()
        except Exception as exc:
            print('HELD',type(exc).__name__,flush=True)
            raise SystemExit(1) from None
        return
    with (tx.STORE/'release.lock').open('a') as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:run(cmd,args[0] if args else '',Path(sys.argv[0]).resolve())
        except Exception as exc:
            with contextlib.suppress(Exception):
                if json.loads(RESULT.read_bytes()).get('state')!='returning':report('failed')
            print('HELD',type(exc).__name__,flush=True)
            raise SystemExit(1) from None
if __name__=='__main__':main()
