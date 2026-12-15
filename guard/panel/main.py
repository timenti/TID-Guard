"""Sipeed User APP entry. Only the four fixed, local applications are launched."""
import os,sys,time,select,struct,signal,subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from functools import lru_cache

HOME=Path(__file__).resolve().parent
# The same order drives layout, dial and touch. Alerts have separate routes.
HOME_ACTIONS=('2','devices','accounts','3')
RECT=tuple((x,y,x+151,y+77) for y in (5,89) for x in (5,163))
EVENT=struct.Struct('@llHHi')
@lru_cache(maxsize=24)
def font(size,bold=False):
    path='/usr/share/fonts/truetype/dejavu/DejaVuSans'+('-Bold' if bold else '')+'.ttf'
    return ImageFont.truetype(path,size)
@lru_cache(maxsize=4)
def symbol(i):
    # Draw once at 4x, matching the paths in the v9 prototype.
    mask=Image.new('L',(112,112))
    pen=ImageDraw.Draw(mask)
    def pts(*path):return [round(x*112/24) for x in path]
    def line(*path):pen.line(pts(*path),255,width=9,joint='curve')
    def box(*path):pen.rounded_rectangle(pts(*path),radius=6,outline=255,width=9)
    if i==0:
        box(2,3,22,18)
        line(12,18,12,21)
        line(8,21,16,21)
        line(6,11,9,11,11,8,13,14,15,11,18,11)
    elif i==1:
        line(12,5,3,5,3,17,12,17)
        line(1,20,12,20)
        box(14,6,23,22)
        line(18,18,19,18)
    elif i==2:
        pen.ellipse(pts(3,2,13,12),outline=255,width=9)
        pen.arc(pts(0,13,16,27),180,360,fill=255,width=9)
        pen.arc(pts(10,3,20,12),-76,76,fill=255,width=9)
        pen.arc(pts(11,13,24,27),-80,0,fill=255,width=9)
    else:
        box(4,4,20,22)
        for x in (9,15):line(x,2,x,8)
        for y in (11,15):line(9,y,15,y)
    return mask.resize((28,28),Image.Resampling.LANCZOS)

@lru_cache(maxsize=6)
def draw(focus=-1,sessions=0,devices=0):
    im=Image.new('RGB',(320,172),'black')
    d=ImageDraw.Draw(im)
    for i,(label,amount) in enumerate(zip(('Сеансы','Устройства','Аккаунты','Журнал'),(sessions,devices,0,0))):
        x,y,u,v=RECT[i]
        ink='#151517' if i==focus else '#fafafa'
        d.rounded_rectangle(RECT[i],radius=14,fill='#efeff2' if i==focus else '#1b1c1f')
        im.paste(ink,(x+62,y+12,x+90,y+40),symbol(i))
        d.text((x+76,y+55),label,font=font(16,True),anchor='mm',fill=ink)
        if amount:
            value=str(min(99,amount)) if amount<=99 else '99+'
            w=max(20,round(d.textlength(value,font=font(12)))+12)
            d.rounded_rectangle((u-9-w,y+8,u-10,y+27),10,fill='#36383c')
            d.text((u-9-w//2,y+17),value,font=font(12),anchor='mm',fill='#eeeeee')
    return im

def knob(name):
    for p in Path('/sys/class/input').glob('event[0-9]*'):
        if (p/'device/name').read_text().strip()==name and p.name[5:].isdigit():
            return os.open('/dev/input/'+p.name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    raise RuntimeError('Missing '+name)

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
    sleeping=False
    desk=Desk()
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
            desk.alerts_enabled=True
            try:
                while True:
                    try:
                        sleeping=process.wait(timeout=1.)==24
                        break
                    except subprocess.TimeoutExpired:
                        desk.poll()
                        if not desk.card or sent:continue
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
    sys.path.insert(0,str(HOME))
    sys.modules['tid_home']=sys.modules[__name__]
    raise SystemExit(main())
