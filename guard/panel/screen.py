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
    # Linux already returns the resolved directory via the /proc cwd link.
    # Do not stat every ancestor of every process three times during startup.
    for name in os.listdir('/proc'):
        if not name.isdigit():continue
        path='/proc/'+name
        try:
            with open(path+'/stat','rb') as f:
                if int(f.read().rsplit(b') ',1)[1].split()[1])==pid:return False
            if os.readlink(path+'/cwd').startswith('/userapp/'):return False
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

def cover_start(wait_panel=False):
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
        if wait_panel:
            # Sipeed initialises this core just before it resets the LCD.
            # Keep the existing picture until then, even on a slow boot.
            while not FB_CORE.exists() and not FRAME.exists() and time.monotonic()<35:
                if ISOLATION.read_bytes()!=b'local-open-v1\n':return False
                time.sleep(.035)
            if not (FB_CORE.exists() or FRAME.exists()):return False
        powers=('0','1') if wait_panel else ('0',)
        if (time.monotonic()>=expires or POWER.read_text().strip() not in powers
                or ISOLATION.read_bytes()!=b'local-open-v1\n'):return False
        with pending.open('xb') as f:f.write(b'0')
        POWER.write_text('4')
        if POWER.read_text().strip()!='4':raise OSError('blank unavailable')
        global _dark_at
        _dark_at=round(time.monotonic(),3)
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

_dark_at=None
_loaded_at=None

def _open_boot():
    try:
        permit=RUN/'tid-usr/permit'
        return (time.monotonic()<40 and (RUN/COVER).is_file()
                and permit.is_file() and not permit.is_symlink()
                and not ISOLATION.is_symlink() and ISOLATION.read_bytes()==b'local-open-v1\n')
    except OSError:return False

def _desk_ready(pid):
    # Only the observed Desk hardware gets the fast path. Open descriptors
    # are proof of driver init, not permission to stop a different process.
    if not _open_boot():return False
    try:
        if FRAME.read_text().strip()!='fb_jd9853':return False
        fds='/proc/'+str(pid)+'/fd/'
        names={os.readlink(fds+n) for n in os.listdir(fds)}
        if not {'/dev/fb0','/dev/input/event0','/dev/input/event1','/dev/input/event2'}<=names:
            return False
        with open('/proc/'+str(pid)+'/maps','rb') as maps:
            if not any(row.rstrip().endswith(b' /dev/fb0') for row in maps):return False
        import re
        with open('/sys/kernel/debug/gpio','rb') as lines:
            return any(re.match(rb'^\s*gpio-98\s+\(\s*\|LinuxKeyMonitor3\s*\)\s+in\s+hi\b',row)
                       for row in lines)
    except (OSError,ValueError,ImportError):return False

def _prepare():
    # The same isolated interpreter, signed panel modules and main() as
    # execv. Never open hardware, inputs or sockets during preparation.
    global _loaded_at
    if FRAME.exists() or not sys.flags.isolated:return None
    if Path(__file__).resolve().parent!=Path(PANEL).parent:return None
    try:
        folder=str(Path(PANEL).parent)
        sys.path.insert(0,folder)
        import main
        if Path(main.__file__).resolve()!=Path(PANEL):return None
        sys.modules['tid_home']=main
        sys.path.insert(0,folder+'/apps/Guard')
        import desk,home_loop
        home_loop.prepare_boot()
        _loaded_at=round(time.monotonic(),3)
        print('TID panel prepared',flush=True)
        return main
    except Exception as exc:
        print('TID cold preparation skipped',type(exc).__name__,flush=True)
        return None

def ready_display(early=False):
    # A compositor can be replaced while pidof, /proc and the panel service
    # start up. Never reuse the previous process identity or extend the budget.
    deadline=time.monotonic()+53
    candidate=None
    stable=0.
    while time.monotonic()<deadline:
        fast=early and _open_boot()
        if fast and not FRAME.exists():
            display_wait(.04)
            continue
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
                    stable=time.monotonic()+3
                    display_wait(.065 if fast else 3)
                    continue
                if time.monotonic()<stable and not (fast and _desk_ready(pid)):
                    display_wait(min(.06,max(0,stable-time.monotonic())))
                    continue
                if free(pid):
                    return candidate
                display_wait(.5)
                continue
        candidate=None
        display_wait(.055 if fast else 1)
    raise RuntimeError('LCD busy' if candidate else 'LCD not ready')

# Optional Desk test. The on-disk trigger is consumed and synced before
# either stock module starts. A normal release never creates this trigger.
DRIVER_TEST=Path('/var/lib/tid-panel/desk-once-098')
FB_CORE=Path('/sys/module/fbtft')
INPUT_START=Path('/sys/module/rotary_encoder')
DRIVERS=(
    ('fbtft','76c39416c182a5dab097d88848644c32d0a0d94441f51e571086b202f7629738'),
    ('fb_jd9853','e531874ed866a52c7d864fb1076c8316af2e654d92c1f76cc484535e8cfbc0fa'),
)

def _take_test():
    marker=DRIVER_TEST
    if not marker.is_file():return False
    try:
        if marker.resolve()!=marker:return False
        for p in (marker.parent,marker):
            info=p.stat()
            if info.st_uid or info.st_mode&0o022:return False
        if marker.read_bytes()!=b'desk-once-098\n':return False
        fd=os.open(str(marker.parent),os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            marker.unlink()
            os.fsync(fd)
        finally:os.close(fd)
        print('TID display trial consumed',flush=True)
        return True
    except OSError:return False

def _desk_modules():
    import hashlib
    try:
        if (os.uname().release!='4.19.125' or os.uname().machine!='aarch64'
                or Path('/sys/bus/spi/devices/spi2.1/modalias').read_text().strip()!='spi:jd9853'
                or Path('/sys/bus/spi/devices/spi2.1/driver').exists()
                or FB_CORE.exists() or FRAME.exists() or INPUT_START.exists()):return ()
        folder=Path('/kvmcomm/ko')
        paths=tuple(folder/(name+'.ko') for name,_ in DRIVERS)
        for p in (folder.parent,folder,*paths):
            info=p.stat()
            if p.resolve()!=p or info.st_uid or info.st_mode&0o022:return ()
        for p,(_,checksum) in zip(paths,DRIVERS):
            if hashlib.sha256(p.read_bytes()).hexdigest()!=checksum:return ()
        return paths
    except (OSError,ValueError):return ()

def _early_draw(paths):
    if not paths or not _open_boot():return
    try:
        for path in paths:
            if (not _open_boot() or INPUT_START.exists() or FRAME.exists()
                    or time.monotonic()>=22):return
            subprocess.run(['/usr/sbin/insmod',str(path)],check=True,timeout=4)
        limit=time.monotonic()+.8
        while not FRAME.exists() and time.monotonic()<limit:time.sleep(.02)
        if FRAME.read_text().strip()!='fb_jd9853' or INPUT_START.exists():return
        from home_loop import early_splash
        def visible():
            if not _open_boot() or INPUT_START.exists() or time.monotonic()>31:return False
            if POWER.read_text().strip()!='4':return False
            POWER.write_text('0')
            print('TID early visible',round(time.monotonic(),3),flush=True)
            return True
        def playing():
            return (time.monotonic()<31 and not INPUT_START.exists() and
                    _open_boot() and POWER.read_text().strip()=='0')
        early_splash(visible,playing)
    except Exception as exc:
        print('TID early skipped',type(exc).__name__,flush=True)
    finally:
        if _open_boot() and (INPUT_START.exists() or FRAME.exists()):
            display_wait(.015)
        print('TID early handoff',round(time.monotonic(),3),flush=True)

def enter():
    if _adopt():return
    trial=_take_test()
    cold=(os.environ.get('INVOCATION_ID') and not FRAME.exists() and time.monotonic()<22
          and not owner.exists() and not (RUN/COVER).exists())
    prepared=_prepare() if cold else None
    paths=_desk_modules() if trial and prepared is not None else ()
    covered=cover_start(wait_panel=bool(cold and not paths))
    try:
        if covered and paths:_early_draw(paths)
        take_display(prepared if covered else None)
    finally:
        if covered:reveal('startup-failed')

def take_display(prepared=None):
    transferred=False
    pid,started=ready_display(prepared is not None)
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
        if prepared is None or not _open_boot():
            os.execv(sys.executable,[sys.executable,'-IB',PANEL])
        else:
            print('TID display acquired, dark',_dark_at,'loaded',_loaded_at,flush=True)
            sys.argv=[PANEL]
            # Like exec, a successful entry leaves release to ExecStopPost.
            result=prepared.main()
            transferred=True
            raise SystemExit(result)
    finally:
        if not transferred:
            try:signal_ui(pid,started,signal.SIGCONT)
            except (ProcessLookupError,FileNotFoundError,ValueError):pass
            owner.unlink(missing_ok=True)
if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='expire':expire(sys.argv[2])
    elif sys.argv[1:]==['uncover']:reveal('timer')
    elif sys.argv[1:]==['release']:release()
    elif sys.argv[1:]==['enter']:enter()
