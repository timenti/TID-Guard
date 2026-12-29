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
def release():
    if not owner.exists():return
    pid,started=owner.read_text().split()
    pid=int(pid)
    try:
        if identity(pid)[0]==started:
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
    if sys.argv[1:]==['release']:release()
    elif sys.argv[1:]==['enter']:enter()
