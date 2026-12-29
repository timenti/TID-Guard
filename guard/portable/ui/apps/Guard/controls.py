"""Read the panel's physical knob and touch screen only. Keep the two event streams separate."""
import os,select,struct,time
from pathlib import Path
from PIL import ImageDraw
EVENT=struct.Struct('@llHHi')
def _tid_pen(image):
    from lcd_engine import pen
    return pen(image)

class Dial:
    def __init__(self):
        self.pair=None
        self.press=None
        self.armed=0.
        self.released=-1.
    def reset(self,at,guard=.30):
        self.armed=at+guard
        self.press=self.pair=None
    def event(self,device,kind,code,value,at,now):
        if kind==0 and code==3:
            self.reset(now)
            return
        if at<self.armed or now-at>.65 or at>now+.02:
            self.press=None
            return
        if device==0 and kind==2 and code==0 and value:
            self.press=None
            step=1 if value>0 else -1
            if self.pair and self.pair[0]==step and 0<=at-self.pair[1]<.115:
                self.pair=None
                return
            self.pair=(step,at)
            return step
        if device==1 and kind==1 and code==28:
            if value==1 and self.press is None and at-self.released>.115:
                self.press=at
            elif value==0:
                down,self.press=self.press,None
                self.released=at
                if down is not None and .012<=at-down<1.6:return 'click'

class Controls:
    def __init__(self):
        self.fds=[]
        self.dial=Dial()
        self.view=None
        self.index=0
        self.visible=False
        self.last=time.monotonic()
        self.chosen=False
    def open(self):
        import fcntl
        from hardware import _ioc
        for name in ('rotary@0','gpio_keys'):
            paths=[p for p in Path('/sys/class/input').glob('event[0-9]*') if
                   p.name[5:].isdigit() and (p/'device/name').read_text().strip()==name]
            if len(paths)!=1:raise RuntimeError('LCD input missing')
            fd=os.open('/dev/input/'+paths[0].name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
            self.fds.append(fd)
            fcntl.ioctl(fd,_ioc(1,0xA0,4),struct.pack('i',time.CLOCK_MONOTONIC))
    def close(self):
        while self.fds:os.close(self.fds.pop())
    def start(self):
        try:self.open()
        except (OSError,RuntimeError):
            self.close() # Preserve touch-only navigation on other hardware.
        return self
    def __enter__(self):return self.start()
    def __exit__(self,*args):self.close()
    def reset(self,view,at,idx=0,visible=False,delay=.3):
        self.press=None
        self.view=view
        self.index=idx
        self.visible=visible
        self.chosen=False
        self.dial.reset(at,delay)
    def turn(self,ev,buttons):
        if ev=='click':
            action=buttons[self.index][0]
            if action=='slide' and not self.chosen:return None
            self.chosen=False
            return action
        self.index=(self.index+ev)%len(buttons)
        self.visible=True
        self.chosen=True
    def read(self,touch,timeout):
        active=select.select([touch.fd,*self.fds],[],[],max(0.,timeout))[0]
        if touch.fd in active:
            events=touch.events(0)
            if events:
                self.last=time.monotonic()
                self.dial.reset(self.last,.12)
                self.chosen=False
                return events,[]
        turns=[]
        for i,fd in enumerate(self.fds):
            if fd not in active:continue
            try:batch=os.read(fd,EVENT.size*48)
            except BlockingIOError:continue
            if not batch or len(batch)%EVENT.size:
                self.close()
                return [],[]
            now=time.monotonic()
            for sec,usec,kind,code,v in EVENT.iter_unpack(batch):
                ev=self.dial.event(i,kind,code,v,sec+usec*1e-6,now)
                if ev is not None:
                    self.last=now
                    turns.append(ev)
        return [],turns
    def decorate(self,frame,buttons,ui):
        if not self.visible:return frame
        name,(x,y,r,b)=buttons[self.index]
        im=frame.copy()
        d=_tid_pen(im)
        from touch_ui import BACK,back_button
        if frame.info.get('request_expired') and (x,y,r,b)!=BACK:
            return frame
        if (x,y,r,b)==BACK:
            back_button(d,True)
            return im
        if name=='slide':
            x,y,r,b=5,110,315,169
            from lcd_engine import action_surface
            action_surface(d,(66,119,264,160),radius=11,fill='#181818')
            d.text((165,139),'Нажмите колёсико',font=ui.face(16,True),anchor='mm',fill='#f5f5f5')
        from tid_ui import control_focus
        control_focus(im,d,(x,y,r,b))
        return im
    def action(self,display,touch,gesture,buttons,ui,view,image,timeout=.22,idle=True):
        if self.view!=view:
            self.reset(view,time.monotonic())
            self.last=time.monotonic()
        if any(a=='slide' for a,_ in buttons):
            from touch_ui import swipe
            if image is not None:display.show(image)
            events,turns=self.read(touch,timeout)
            if turns:
                gesture.press=None
                gesture.x=0
                return 'back'
            for event in events:
                a=swipe(gesture,event,time.monotonic())
                if a:return a
            return
        if getattr(self,'press',None) is None:
            from lcd_engine import PressMotion
            from preferences import load
            self.press=PressMotion(load()['transition'])
        if image is not None:
            self.image=image
            display.show(self.decorate(image,buttons,ui))
        if idle and time.monotonic()-self.last>120:
            raise SystemExit(24)
        now=time.monotonic()
        if self.press.tick(now) and getattr(self,'image',None) is not None:
            display.show(self.press.paint(self.image.copy()))
        events,turns=self.read(touch,self.press.read_timeout(now,timeout))
        if getattr(self,'image',None) is not None and self.image.info.get('request_expired'):
            gesture.press=None
            # Drop queued input. The request owner handles the deadline.
            return
        if events:
            if self.visible:
                self.visible=False
                display.show(self.image)
            for event in events:
                action=gesture.event(*event,time.monotonic(),buttons)
                self.press.track(gesture,event,time.monotonic())
                if action:return action
        if turns:
            self.press.clear()
            gesture.press=None
            gesture.x=0
            for ev in turns:
                action=self.turn(ev,buttons)
                if action:
                    self.dial.reset(time.monotonic(),.14)
                    return action
            display.show(self.decorate(self.image,buttons,ui))
