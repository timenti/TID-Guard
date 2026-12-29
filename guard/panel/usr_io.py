"""NanoKVM Pro: read the existing kvm_ui input without requesting its GPIO."""
import re,sys,time,os,subprocess
from pathlib import Path
from isolation import Release,RESTORED_SECONDS
DRIVER=Path('/sys/kernel/debug/gpio')
LINE=re.compile(r'^\s*gpio-98\s+\(\s*\|LinuxKeyMonitor3\s*\)\s+in\s+(hi|lo)\b',re.M)
def button():
    try:values=LINE.findall(DRIVER.read_text())
    except OSError:return None
    return values[0]=='lo' if len(values)==1 else None
def panel_owns_lcd(owner=Path('/run/tid-panel/owner'),proc=Path('/proc')):
    # tid-panel is Type=simple. "active" only means the launcher started.
    # Let screen.py finish the vendor UI hand-off before pausing our panel.
    try:
        pid,stamp=owner.read_text().split()
        if not (pid.isdigit() and stamp.isdigit()):return False
        root=proc/pid
        if os.readlink(root/'exe')!='/dev/shm/kvmcomm/ui/kvm_ui':return False
        fields=(root/'stat').read_text().rsplit(') ',1)[1].split()
        return fields[0]=='T' and fields[19]==stamp
    except (OSError,ValueError,IndexError):return False
class Screen:
    def __init__(self,test=False):
        self.test=test
        self.fb=None
        self.next=0
        self.frozen=False
        self.since=0
        self.mode=None
        self.reason=''
    def pause(self):
        if self.frozen:return True
        if not panel_owns_lcd():return False
        subprocess.run(['systemctl','kill','--kill-who=all','--signal=STOP','tid-panel.service'],timeout=3,check=True)
        self.frozen=True
        return True
    def close(self):
        if self.fb:self.fb.close();self.fb=None
        if self.frozen:
            # Only a display request. Never changes the permit or persistent latch.
            if not self.test:
                marker=Path('/run/tid-usr/clock')
                with os.fdopen(os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600),'w') as f:
                    f.write(str(time.monotonic_ns()))
            subprocess.run(['systemctl','kill','--kill-who=all','--signal=CONT','tid-panel.service'],timeout=3,check=True)
            self.frozen=False
    def show(self,mode,stage='',started=None):
        import main,activity
        from hardware import Framebuffer
        from PIL import ImageDraw
        now=time.monotonic()
        if mode!=self.mode:
            self.since=now if started is None else started
            self.mode=mode;self.next=0
        if now<self.next:return
        if self.fb is None:self.fb=Framebuffer()
        if mode=='fault' and self.reason:
            im=activity.render(main.font,'fault','NanoKVM Pro',now-self.since,
                               detail='Ошибка · '+self.reason)
        else:im=activity.isolation(main.font,mode,max(0,now-self.since),stage,RESTORED_SECONDS)
        if self.test:ImageDraw.Draw(im).text((160,18),'ТЕСТ  ·  СЕТЬ АКТИВНА',font=main.font(12,True),anchor='mm',fill='white')
        self.fb.show(im)
        from lcd_engine import frame_delay
        self.next=now+frame_delay(time.monotonic()-now,False)

