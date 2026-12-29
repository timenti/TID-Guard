"""Provide a dedicated foreground on the physical LCD. Never target kvmcomm or kvm_vin."""
from pathlib import Path
import os,sys,signal,subprocess,time
ui='/dev/shm/kvmcomm/ui/kvm_ui'
owner=Path('/run/tid-panel/owner')
def identity(pid):
    p=Path('/proc')/str(pid)
    if os.readlink(p/'exe')!=ui or (p/'cmdline').read_bytes().rstrip(b'\0')!=ui.encode():
        raise ValueError('different process')
    fields=(p/'stat').read_text().split(') ')[1].split()
    return fields[19],fields[0]
def free(pid):
    for p in Path('/proc').glob('[0-9]*'):
        try:
            if int((p/'stat').read_text().rsplit(') ',1)[1].split()[1])==pid:return False
            if str((p/'cwd').resolve(strict=True)).startswith('/userapp/'):return False
        except (ValueError,OSError,IndexError):continue
    return True
def signal_ui(pid,started,sig):
    if identity(pid)[0]!=started:raise ProcessLookupError
    os.kill(pid,sig)
# /run/tid-panel belongs to the unit and is destroyed between starts.
# The transient file contains ONLY the verified stock display identity.
RUN=Path('/run')
RESULT=Path('/var/lib/tid-panel/release-status.json')
ISOLATION=Path('/var/lib/tid-usr/isolation')
PANEL='/userapp/TID/main.py'

def _updating():
    import json
    try:
        permit=RUN/'tid-usr/permit'
        if not permit.is_file() or permit.is_symlink() or ISOLATION.is_symlink():return False
        if RESULT.is_symlink() or not RESULT.is_file() or RESULT.stat().st_size>4096:return False
        if ISOLATION.read_bytes()!=b'local-open-v1\n':return False
        item=json.loads(RESULT.read_bytes())
        return (isinstance(item,dict) and item.get('state') in ('applying','returning')
                and type(item.get('stamp')) is int and -2<=time.time()-item['stamp']<=300
                and subprocess.run(['systemctl','is-active','--quiet','tid-release-task.service'],
                                   timeout=.6).returncode==0)
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        return False

def _reserve(pid,started):
    import secrets
    if os.environ.get('SERVICE_RESULT')!='success' or not _updating():return False
    try:
        if identity(pid)!=(started,'T') or not free(pid):return False
        ticket=secrets.token_hex(10)
        path=RUN/('tid-panel-return-'+ticket)
        # Never retain the foreground unless an independent return is armed.
        subprocess.run(['systemd-run','--collect','--quiet','--on-active=12s',
                        '--timer-property=AccuracySec=100ms','--unit=tid-panel-return-'+ticket,
                        sys.executable,'-IB','/userapp/TID/screen.py','expire',ticket],
                       check=True,timeout=2)
        if subprocess.run(['systemctl','is-active','--quiet','tid-panel-return-'+ticket+'.timer'],
                          timeout=.6).returncode!=0:return False
        with path.open('x') as pending:
            pending.write(f'{pid} {started} {time.monotonic()}')
        return True
    except (OSError,subprocess.SubprocessError):
        return False

def _pending(path):
    import re
    if not re.fullmatch('tid-panel-return-[0-9a-f]{20}',path.name):return None
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size>100:return None
        pid,started,when=path.read_text().split()
        if not pid.isdigit() or not started.isdigit() or int(pid)<=1:return None
        return int(pid),started,float(when)
    except (OSError,ValueError):
        return None

def expire(ticket):
    import re
    if not re.fullmatch('[0-9a-f]{20}',ticket):return
    path=RUN/('tid-panel-return-'+ticket)
    item=_pending(path)
    if not item:return
    pid,started,_=item
    try:
        # Only the winner of unlink can act on this one-use lease.
        path.unlink()
        if identity(pid)==(started,'T'):signal_ui(pid,started,signal.SIGCONT)
    except (FileNotFoundError,ProcessLookupError,ValueError):pass

def _adopt():
    for path in RUN.glob('tid-panel-return-*'):
        item=_pending(path)
        if not item:continue
        pid,started,when=item
        if not 0<=time.monotonic()-when<8:continue
        try:
            if identity(pid)!=(started,'T') or not free(pid) or not _updating():continue
            if not 0<=time.monotonic()-when<8:continue
            owner.write_text(str(pid)+' '+started)
            try:path.unlink()
            except FileNotFoundError:
                owner.unlink(missing_ok=True)
                continue
        except (FileNotFoundError,ProcessLookupError,ValueError):
            continue
        try:
            if identity(pid)!=(started,'T') or not free(pid):raise RuntimeError('LCD changed')
            os.execv(sys.executable,[sys.executable,'-IB',PANEL])
        finally:
            # Successful exec never returns. On failure release immediately.
            try:signal_ui(pid,started,signal.SIGCONT)
            finally:owner.unlink(missing_ok=True)
        return True
    return False

def release():
    if not owner.exists():return
    pid,started=owner.read_text().split()
    pid=int(pid)
    try:
        if identity(pid)[0]==started:
            if _reserve(pid,started):
                owner.unlink(missing_ok=True)
                return
            # Recreate just the display to discard queued events before returning to stock.
            try:signal_ui(pid,started,signal.SIGTERM)
            finally:signal_ui(pid,started,signal.SIGCONT)
    except (ProcessLookupError,FileNotFoundError,ValueError):pass
    owner.unlink(missing_ok=True)
def ready_display():
    # A compositor can be replaced while pidof, /proc and the panel service
    # start up. Never reuse the previous process identity or extend the budget.
    deadline=time.monotonic()+53
    candidate=None
    while time.monotonic()<deadline:
        ids=subprocess.run(['pidof','kvm_ui'],stdout=subprocess.PIPE,text=True).stdout.split()
        if len(ids)==1:
            pid=int(ids[0])
            try:
                started,state=identity(pid)
            except (FileNotFoundError,ProcessLookupError):
                candidate=None
                time.sleep(.25)
                continue
            if state in 'RS':
                if candidate!=(pid,started):
                    candidate=(pid,started)
                    time.sleep(3)
                    continue
                if free(pid):
                    return candidate
                time.sleep(.5)
                continue
        candidate=None
        time.sleep(1)
    raise RuntimeError('LCD busy' if candidate else 'LCD not ready')

def enter():
    if _adopt():return
    pid,started=ready_display()
    if identity(pid)[0]!=started or not free(pid):raise RuntimeError('LCD busy')
    owner.write_text(str(pid)+' '+started)
    try:
        signal_ui(pid,started,signal.SIGSTOP)
        for _ in range(50):
            current,state=identity(pid)
            if current!=started:raise ProcessLookupError
            if state=='T':break
            time.sleep(.02)
        else:raise RuntimeError('LCD busy')
        # A helper already exiting when the display was paused may still own
        # the LCD for a few frames. Do not start TID over another application.
        for attempt in range(6):
            if identity(pid)!=(started,'T'):raise RuntimeError('LCD changed')
            if free(pid):break
            if attempt==5:raise RuntimeError('LCD busy')
            time.sleep(.08)
        os.execv(sys.executable,[sys.executable,'-IB','/userapp/TID/main.py'])
    finally:
        # A successful exec replaces us. On failure resume the same foreground
        # application without killing it. Normal TID exit still uses release().
        try:signal_ui(pid,started,signal.SIGCONT)
        except (ProcessLookupError,FileNotFoundError,ValueError):pass
        owner.unlink(missing_ok=True)
if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='expire':expire(sys.argv[2])
    elif sys.argv[1:]==['release']:release()
    elif sys.argv[1:]==['enter']:enter()
