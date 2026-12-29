"""Sipeed User APP entry. Only the registered local applications are launched."""
import os,sys,time,select,struct,signal,subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from functools import lru_cache

HOME=Path(__file__).resolve().parent
if str(HOME) not in sys.path:sys.path.insert(0,str(HOME))
# The same order drives layout, dial and touch. Alerts have separate routes.
from tid_ui import RECT,launcher
HOME_ACTIONS=('2','devices','accounts','wifi','settings')
EVENT=struct.Struct('@llHHi')
@lru_cache(maxsize=24)
def font(size,bold=False):
    path='/usr/share/fonts/truetype/dejavu/DejaVuSans'+('-Bold' if bold else '')+'.ttf'
    return ImageFont.truetype(path,size)
@lru_cache(maxsize=6)
def draw(focus=-1,sessions=0,devices=0,accounts=None,network=('…',0)):
    return launcher(font,focus,(sessions,devices,accounts),network)

def knob(name):
    for p in Path('/sys/class/input').glob('event[0-9]*'):
        if (p/'device/name').read_text().strip()==name and p.name[5:].isdigit():
            return os.open('/dev/input/'+p.name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    raise RuntimeError('Missing '+name)

class ReturnClock(BaseException):
    """Unwind the foreground panel, including any open editor, after USR."""

def resume_clock(signum,frame):
    # SIGCONT also occurs on ordinary systemd shutdown. Consume only a fresh
    # release from the local isolation service, once per process.
    global clock_stamp
    try:
        stamp=int(Path('/run/tid-usr/clock').read_text())
    except (OSError,ValueError):return
    if clock_stamp<stamp<=time.monotonic_ns():
        clock_stamp=stamp
        raise ReturnClock

clock_stamp=time.monotonic_ns()

def main():
    if os.geteuid()!=0:return 1
    sys.path.insert(0,str(HOME/'apps/Guard'))
    def stop(*args):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    import fcntl
    lock=os.open('/run/tid-desk.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    from desk import Desk
    from home_loop import choose
    signal.signal(signal.SIGCONT,resume_clock)
    while True:
        desk=Desk()
        try:
            return desktop(desk,choose)
        except ReturnClock:
            print('TID clock handoff',flush=True)
        finally:
            if desk.feed.socket is not None:desk.feed.socket.close()

def desktop(desk,choose):
    sleeping=True
    desk.feed.listen()
    focus=0
    try:
        while True:
            choice=choose(focus,desk,sleeping)
            sleeping=False
            if choice==4:return 0
            if choice not in (0,1,2,5):raise ValueError('bad selection')
            focus=-1
            folder=HOME/'apps'/{0:'Guard',1:'Guests',2:'Sessions',5:'Guests'}[choice]
            process=subprocess.Popen([sys.executable,'-B',str(folder/'main.py')]+(['--accounts'] if choice==5 else []),cwd=folder,close_fds=True,
                stdin=subprocess.PIPE,env=dict(os.environ,TID_PANEL_LISTENER='1'))
            sent=False
            desk.alerts_enabled=False
            try:
                while True:
                    try:
                        sleeping=process.wait(timeout=1.)==24
                        break
                    except subprocess.TimeoutExpired:
                        desk.poll()
                        if not desk.urgent() or sent:continue
                        dest=desk.card[0]
                        if dest==0 and choice==0:
                            desk.card=None
                            continue
                        # Editors and swipe handlers do not consume wake-ups.
                        try:
                            process.stdin.write(b'!')
                            process.stdin.flush()
                            sent=True
                        except BrokenPipeError:pass
            finally:
                desk.alerts_enabled=False
                process.stdin.close()
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=4)
    except KeyboardInterrupt:return 0
if __name__=='__main__':
    sys.modules['tid_home']=sys.modules[__name__]
    raise SystemExit(main())
