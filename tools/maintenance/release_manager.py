"""Run in an independent local systemd job. The UI can request only fixed actions."""
from pathlib import Path
import contextlib,fcntl,json,os,platform,subprocess,sys,time,zipfile,secrets
import inventory,transaction as tx,release_shared as data,release_client as client
from update_preference import Preference
from release_public import PUBLIC
from release_shared import require

STATE=Path('/var/lib/tid-panel')
RESULT=STATE/'release-status.json'
IDLE=Path('/run/tid-release-idle')
PANEL=inventory.ROOTS['panel']/'preferences.py'
def installed():
    import ast
    found,=[n.value.value for n in ast.parse(PANEL.read_bytes()).body
            if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='RELEASE']
    client.version(found)
    return found
def report(state,tag=''):
    tx.atomic(RESULT,data.encode(dict(state=state,tag=tag,stamp=int(time.time()))))
def inactive():
    return (Preference(STATE).read() and IDLE.is_file() and not IDLE.is_symlink() and
            0<=time.time()-IDLE.stat().st_mtime<10 and IDLE.read_bytes()==b'idle')
def runner(archive,command,timeout=100):
    subprocess.run(['/usr/bin/python3','-IBu',str(archive),command],check=True,timeout=timeout)
def stable(tool,deadline):
    # A single transient green result does not commit the release.
    consecutive=0
    while time.monotonic()<deadline:
        try:
            tx.usr_open()
            remaining=deadline-time.monotonic()
            if remaining<=0:return False
            runner(tool,'status',min(42,remaining))
            if time.monotonic()>=deadline:return False
            consecutive+=1
            if consecutive>=3:return True
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            consecutive=0
        time.sleep(min(8,max(0,deadline-time.monotonic())))
    return False

def stage(raw,signature,tag,manager):
    paths=dict(inventory.directory_paths())
    inv=inventory.collect()
    def read_old(k):
        p=paths[k]
        require(p.is_file() and p.resolve()==p and p.stat().st_size<=1048576,'invalid program path')
        return p.read_bytes()
    proposed=data.verified(raw,signature,PUBLIC,tag,inv,read_old)
    name='release-'+tag+'-'+secrets.token_hex(4)
    with zipfile.ZipFile(manager) as z:
        blob=data.specialize(proposed,inv,z.read('transaction.py'),z.read('inventory.py'),name)
    work=tx.STORE/('stage-'+name)
    work.mkdir(mode=0o700)
    item=work/'candidate.zip'
    tx.atomic(item,blob)
    tool=tx.STORE/('change-'+name+'-'+data.digest(blob)[:12])/'update.zip'
    return item,tool

def run(action,requested,manager):
    tx.usr_open()
    auto=action=='auto'
    if auto and not inactive():return
    current='v0.0.0' if action in ('preview','first') else installed()
    if action in ('preview','first'):
        require(b"RELEASE=" not in PANEL.read_bytes(),'already managed')
    report('checking')
    tag=client.latest(current,tx.usr_open)
    if not tag:
        report('current')
        return
    if action=='check':
        report('available',tag)
        return
    require(tag==requested or auto,'selection changed')
    if auto and not inactive():
        report('deferred',tag)
        return
    report('loading',tag)
    raw,signature=client.download(current,tag,tx.usr_open)
    tx.usr_open()
    item,tool=stage(raw,signature,tag,manager)
    try:
        runner(item,'preview')
        if action=='preview':
            print('PREVIEW OK',tag)
            report('available',tag)
            return
        if auto and not inactive():
            report('deferred',tag)
            return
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
    report('applying',tag)
    runner(tool,'apply',230)
    report('verifying',tag)
    # Reserve 45 s for the confirm subprocess, plus its 30 s safety margin.
    deadline=min(time.monotonic()+102,float((tool.parent/'armed').read_bytes())-75)
    if not stable(tool,deadline) or installed()!=tag:
        report('returning',tag)
        raise RuntimeError('unconfirmed release')
    runner(tool,'confirm',45)
    report('installed',tag)
    print('CONFIRMED',tag,flush=True)
def main():
    require(sys.flags.isolated and os.geteuid()==0 and platform.machine() in ('aarch64','arm64'),'device only')
    cmd,*args=sys.argv[1:]
    require(cmd in ('check','install','preview','first','auto') and len(args)==int(cmd in ('install','preview','first')),'argument')
    os.umask(0o077)
    for p in (STATE,tx.STORE):
        require(p.resolve()==p and p.is_dir() and not p.stat().st_uid and not p.stat().st_mode&0o022,'unsafe state')
    with (tx.STORE/'release.lock').open('a') as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:run(cmd,args[0] if args else '',Path(sys.argv[0]).resolve())
        except Exception as exc:
            with contextlib.suppress(Exception):
                if json.loads(RESULT.read_bytes()).get('state')!='returning':report('failed')
            print('HELD',type(exc).__name__,flush=True)
            raise SystemExit(1) from None
if __name__=='__main__':main()
