"""Sipeed User APP entry. Only the four fixed, local applications are launched."""
import os,sys,time,select,struct,signal,subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from functools import lru_cache

HOME=Path(__file__).resolve().parent
APPS=('Guard','Guests','Sessions','Log')
RECT=((5,46,157,105),(162,46,314,105),(5,110,157,168),(162,110,314,168),(211,2,315,41))
EVENT=struct.Struct('@llHHi')
@lru_cache(maxsize=24)
def font(size,bold=False):
    path='/usr/share/fonts/truetype/dejavu/DejaVuSans'+('-Bold' if bold else '')+'.ttf'
    return ImageFont.truetype(path,size)
@lru_cache(maxsize=7)
def draw(focus=-1):
    im=Image.new('RGB',(320,172),'#060708')
    d=ImageDraw.Draw(im)
    d.text((12,21),'TID',font=font(19,True),anchor='lm',fill='#f6f7fa')
    d.text((54,21),'/  KVM',font=font(15),anchor='lm',fill='#aeb5bf')
    d.rounded_rectangle(RECT[-1],radius=12,fill='#1d2024',outline='#73edca' if focus==4 else '#394049',width=2)
    d.text((263,21),'Выход',font=font(17,True),anchor='mm',fill='white')
    for i,name in enumerate(APPS):
        x,y,u,v=RECT[i]
        tone='#72efd0'
        d.rounded_rectangle((x,y,u,v),radius=14,fill='#1c2425' if i==focus else '#16181b',outline=tone if i==focus else '#33363a',width=2 if i==focus else 1)
        mark=Image.open(HOME/(name+'.png')).convert('RGBA')
        im.paste(mark,(x+7,y+9),mark)
        d.text((x+54,(y+v)//2),'Журнал' if i==3 else name,font=font(17,True),anchor='lm',fill='#f5f6f9')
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
            if not 0<=choice<=2:raise ValueError('bad selection')
            focus=-1
            folder=HOME/'apps'/APPS[choice]
            process=subprocess.Popen([sys.executable,'-B',str(folder/'main.py')],cwd=folder,close_fds=True)
            try:
                while True:
                    try:
                        sleeping=process.wait(timeout=1.)==24
                        break
                    except subprocess.TimeoutExpired:
                        desk.poll()
                        if not desk.card:continue
                        dest=desk.card[0]
                        if dest==0 and choice==0:
                            desk.card=None
                            continue
                        # Surface the local alert, then let the owner open its
                        # destination. The subprocess releases touch in finally.
                        sleeping=False
                        break
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=4)
    except KeyboardInterrupt:return 0
if __name__=='__main__':
    sys.path.insert(0,str(HOME))
    sys.modules['tid_home']=sys.modules[__name__]
    raise SystemExit(main())
