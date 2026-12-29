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

# A cold boot is the only time the service starts before fb0. Do not
# cover an already active screen, a warm restart or a locked USR screen.
POWER=Path('/sys/class/backlight/backlight/bl_power')
FRAME=Path('/sys/class/graphics/fb0/name')
COVER='tid-panel-boot-cover'

def reveal(reason='frame'):
    pending=RUN/COVER
    try:
        if not pending.is_file() or pending.is_symlink():return
        if pending.read_bytes()!=b'0':return
        if POWER.read_text().strip()=='4':
            POWER.write_text('0')
            if POWER.read_text().strip()!='0':raise OSError('display not on')
        pending.unlink(missing_ok=True)
        print('TID display visible',reason,flush=True)
    except OSError:
        if reason=='timer':raise

def cover_start():
    pending=RUN/COVER
    try:
        if (time.monotonic()>=36 or not os.environ.get('INVOCATION_ID')
                or FRAME.exists() or pending.exists() or owner.exists()
                or ISOLATION.is_symlink() or ISOLATION.read_bytes()!=b'local-open-v1\n'):
            return False
        # The independent timer outlives failed exec, SIGKILL and removal
        # of the panel's own runtime directory. Never change brightness.
        unit='tid-boot-light'
        expires=time.monotonic()+34
        subprocess.run(['systemd-run','--collect','--quiet','--unit='+unit,
                        '--on-active=40s','--timer-property=AccuracySec=100ms',
                        '--property=Restart=on-failure','--property=RestartSec=1s',
                        sys.executable,'-IB','/userapp/TID/screen.py','uncover'],
                       check=True,timeout=2)
        if subprocess.run(['systemctl','is-active','--quiet',unit+'.timer'],
                          timeout=.8).returncode!=0:return False
        while not POWER.exists() and time.monotonic()<expires:
            if FRAME.exists():expires=min(expires,time.monotonic()+.35)
            time.sleep(.04)
        if (time.monotonic()>=expires or POWER.read_text().strip()!='0'
                or ISOLATION.read_bytes()!=b'local-open-v1\n'):return False
        with pending.open('xb') as f:f.write(b'0')
        POWER.write_text('4')
        if POWER.read_text().strip()!='4':raise OSError('blank unavailable')
        print('TID display covered',flush=True)
        return True
    except (OSError,ValueError,subprocess.SubprocessError):
        reveal('startup-error')
        return False

def shutdown_cover():
    # ExecStopPost is also used for a deliberate return to the vendor UI.
    # Only a committed host shutdown may blank it without a restore timer.
    if not os.environ.get('INVOCATION_ID'):return False
    try:
        if ISOLATION.read_bytes()!=b'local-open-v1\n':return False
        state=subprocess.run(['systemctl','is-system-running'],stdout=subprocess.PIPE,
                             text=True,timeout=.6).stdout.strip()
        if state!='stopping' or POWER.read_text().strip()!='0':return False
        POWER.write_text('4')
        if POWER.read_text().strip()!='4':return False
        print('TID display covered for shutdown',flush=True)
        return True
    except (OSError,ValueError,subprocess.SubprocessError):
        return False

def release():
    reveal('stopped')
    if not owner.exists():return
    pid,started=owner.read_text().split()
    pid=int(pid)
    try:
        if identity(pid)[0]==started:
            if _reserve(pid,started):
                owner.unlink(missing_ok=True)
                return
            if shutdown_cover():
                # Return the paused process to its own stopping unit without
                # forcing kvmcomm to spawn a fresh menu on the way down.
                signal_ui(pid,started,signal.SIGCONT)
                owner.unlink(missing_ok=True)
                return
            # Recreate just the display to discard queued events before returning to stock.
            try:signal_ui(pid,started,signal.SIGTERM)
            finally:signal_ui(pid,started,signal.SIGCONT)
    except (ProcessLookupError,FileNotFoundError,ValueError):pass
    owner.unlink(missing_ok=True)
def display_wait(seconds):
    # Some LCD drivers re-enable the light when the framebuffer registers.
    # Limit retries to early boot, before the independent recovery deadline.
    end=time.monotonic()+seconds
    while (left:=end-time.monotonic())>0:
        if time.monotonic()>=36 or not (RUN/COVER).is_file():
            time.sleep(left)
            return
        try:
            if ISOLATION.read_bytes()!=b'local-open-v1\n':
                reveal('isolation')
            elif POWER.read_text().strip()=='0':
                POWER.write_text('4')
        except OSError:
            reveal('driver')
        time.sleep(min(left,.05))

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
                display_wait(.25)
                continue
            if state in 'RS':
                if candidate!=(pid,started):
                    candidate=(pid,started)
                    display_wait(3)
                    continue
                if free(pid):
                    return candidate
                display_wait(.5)
                continue
        candidate=None
        display_wait(1)
    raise RuntimeError('LCD busy' if candidate else 'LCD not ready')

def enter():
    if _adopt():return
    covered=cover_start()
    try:take_display()
    finally:
        if covered:reveal('startup-failed')

def take_display():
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
    elif sys.argv[1:]==['uncover']:reveal('timer')
    elif sys.argv[1:]==['release']:release()
    elif sys.argv[1:]==['enter']:enter()
