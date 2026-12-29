"""Tiny cached layers. All motion is a function of elapsed time, not UI polling."""
from pathlib import Path
from functools import lru_cache
import math
from PIL import Image,ImageDraw

@lru_cache(maxsize=16)
def part(name):
    with Image.open(Path(__file__).with_name('art')/(name+'.png')) as im:
        return im.convert('RGBA')

@lru_cache(maxsize=8)
def large_part(name):
    p=part(name)
    return p.resize((2*p.width,2*p.height),Image.Resampling.LANCZOS)

def put(im,name,x,y):
    obj=large_part(name)
    im.paste(obj,(round(2*x),round(2*y)),obj)

def ease(t):
    x=min(1,max(0,t))
    return x*x*(3-2*x)

@lru_cache(maxsize=1)
def _link_parts():
    def read(name,mode):
        with Image.open(Path(__file__).with_name('art')/name) as im:
            return im.convert(mode)
    return read('rj45.png','RGB'),read('rj45_led.png','L')


@lru_cache(maxsize=60)
def link_icon(mode,phase):
    # Reuse the precomputed 3D views, including occlusion at the socket.
    # After one second the hardware stays still. Only the LEDs continue to breathe.
    t=phase/24
    down=mode!='restored'
    travel=ease((t-.06)/.82)
    gap=travel if down else 1-travel
    if mode=='fault':gap=1-.29*math.sin(math.pi*ease(t/.72))
    pose=24*gap
    frame=int(pose)
    x,y=144*(frame%5),144*(frame//5)
    region=(x,y,x+144,y+144)
    views,leds=_link_parts()
    image=views.crop(region)
    mask=leds.crop(region)
    if pose>frame and frame<24:
        # Sample the original atlas at sub-frame positions for the LCD clock.
        a,b=144*((frame+1)%5),144*((frame+1)//5)
        adjacent=(a,b,a+144,b+144)
        image=Image.blend(image,views.crop(adjacent),pose-frame)
        mask=Image.blend(mask,leds.crop(adjacent),pose-frame)
    pulse=(1-math.cos(t*math.tau))*.5
    ink=(255,round(46+59*pulse),round(49+51*pulse)) if down else (115,240,165)
    from PIL import ImageChops,ImageFilter
    image.paste(ink,(0,0,144,144),mask)
    glow=mask.filter(ImageFilter.GaussianBlur(2.6))
    image=ImageChops.screen(image,Image.composite(Image.new('RGB',image.size,ink),
                            Image.new('RGB',image.size),glow))
    if mode=='fault':
        # Keep the error mark steady and distinct from the pulsing port LEDs.
        mark=Image.new('RGB',(108,108))
        pen=ImageDraw.Draw(mark)
        pen.ellipse((6,6,101,101),fill='#24242b',outline='#ff9994',width=6)
        pen.rounded_rectangle((50,28,58,61),4,fill='#ff948e')
        pen.ellipse((49,71,59,81),fill='#ff948e')
        image.paste(mark.resize((36,36),Image.Resampling.LANCZOS),(98,89))
    return image


@lru_cache(maxsize=1)
def _isolation_mask():
    # Keep the entire stroke within the panel including the four rounded corners.
    from PIL import ImageFilter,ImageChops
    mask=Image.new('L',(1280,688))
    ImageDraw.Draw(mask).rounded_rectangle((5,5,1274,682),radius=55,outline=255,width=11)
    mask=mask.resize((320,172),Image.Resampling.LANCZOS)
    haze=mask.filter(ImageFilter.GaussianBlur(5))
    return ImageChops.add(mask,haze)


def isolation_edge(image,t,mode):
    # A quiet, continuous perimeter. No flashing or completely dark phase.
    strength=ease(t/.48)
    if mode=='restored':
        color=(round(54+23*strength),round(169+44*strength),round(103+35*strength))
    else:
        color=(round(197+41*strength),round(52+23*strength),round(56+18*strength))
    image.paste(color,(0,0,320,172),_isolation_mask())


# New surfaces use exactly the same 112-unit grid as the original panel assets.
# Keep the already approved images at their original sample positions.
S=3
W='#fafbff'
L='#b8becb'
R='#ff948e'
D='#1b1d24'


@lru_cache(maxsize=108)
def sprite(name,w,h):
    src=part(name)
    return src.resize((w*S,h*S),Image.Resampling.LANCZOS)


def polar(x,y,r,angle):
    angle=math.radians(angle)
    return x+r*math.cos(angle),y+r*math.sin(angle)


@lru_cache(maxsize=25)
def return_mark(tick):
    # A single coverage mask keeps both tangents flush. Rasterise the
    # right-hand bend and both 45-degree arms with the same half-width.
    q=3*S
    mask=Image.new('L',(72*q,68*q))
    pen=ImageDraw.Draw(mask)
    cx,cy,r,h=44*q,40*q,19*q,round(2.75*q)
    tip=15*q-round(tick*8*q/24)
    tail=28*q+round(tick*7*q/24)
    def disk(x,y,radius,fill=255):
        pen.ellipse((x-radius,y-radius,x+radius-1,y+radius-1),fill)
    disk(cx,cy,r+h)
    disk(cx,cy,r-h,0)
    pen.rectangle((0,0,cx-1,mask.height-1),0)
    for x,y in ((tip,cy-r),(tail,cy+r)):
        pen.rectangle((x,y-h,cx,y+h-1),255)
        disk(x,y,h)
    m=round(h/math.sqrt(2))
    for sign in (-1,1):
        x,y=tip+12*q,cy-r+sign*12*q
        pen.polygon([(tip-m,cy-r+sign*m),(tip+m,cy-r-sign*m),
                     (x+m,y-sign*m),(x-m,y+sign*m)],255)
        disk(x,y,h)
    return mask.resize((72*S,68*S),Image.Resampling.LANCZOS)


class Scene:
    device_kind=""
    def __init__(self,phase):
        self.t=phase/48
        self.a=self.t*math.tau
        self.k=(1-math.cos(self.a))/2
        self.p=self.at(.04,.54)
        self.im=Image.new('RGB',(112*S,112*S))
        self.d=ImageDraw.Draw(self.im)

    def at(self,start,end):
        return ease((self.t-start)/(end-start))

    def bump(self,start,end):
        return math.sin(math.pi*self.at(start,end))

    def item(self,name,x=56,y=56,w=None,h=None,rot=0):
        a,b=part(name).size
        w=round(a if w is None else w)
        h=round(h if h is not None else w*b/a)
        obj=sprite(name,w,h)
        if rot:
            obj=obj.rotate(rot,Image.Resampling.BICUBIC,expand=True)
        self.im.paste(obj,(round(x*S-obj.width/2),round(y*S-obj.height/2)),obj)

    def box(self,x,y,u,v,r=4,c=W,b=None,w=2):
        if x>=u or y>=v:return
        coords=tuple(round(i*S) for i in (x,y,u,v))
        self.d.rounded_rectangle(coords,round(r*S),fill=c,outline=b,width=round(w*S))

    def dot(self,x,y,r=3,c=W,b=None,w=2):
        if r>0:self.box(x-r,y-r,x+r,y+r,r,c,b,w)

    def line(self,*xy,c=W,w=4):
        pts=[(round(x*S),round(y*S)) for x,y in zip(xy[::2],xy[1::2])]
        self.d.line(pts,fill=c,width=round(w*S),joint='curve')
        for x,y in pts:
            r=w*S/2
            self.d.ellipse((round(x-r),round(y-r),round(x+r)-1,round(y+r)-1),fill=c)

    def poly(self,*xy,c=W):
        self.d.polygon([round(x*S) for x in xy],fill=c)

    def arc(self,x,y,r,start,end,c=W,w=4):
        if end>start:
            self.d.arc([round(i*S) for i in (x-r,y-r,x+r,y+r)],start,end,fill=c,width=round(S*w))

    def arrow(self,x,y,u,v,c=W,w=4,h=9):
        a=math.degrees(math.atan2(v-y,u-x))
        self.line(x,y,u,v,c=c,w=w)
        self.line(*polar(u,v,h,a+138),u,v,*polar(u,v,h,a-138),c=c,w=w)

    def tick(self,x,y,p=1,r=11,c=W,w=4):
        if p<=0:return
        f=ease(p*2.7)
        g=ease((p-.27)/.73)
        self.line(x-r,y,x-r+.68*r*f,y+.64*r*f,c=c,w=w)
        if g:self.line(x-.32*r,y+.64*r,x-.32*r+1.35*r*g,y+.64*r-1.42*r*g,c=c,w=w)

    def cross(self,x,y,r=8,c=R,w=4):
        self.line(x-r,y-r,x+r,y+r,c=c,w=w)
        self.line(x+r,y-r,x-r,y+r,c=c,w=w)

    def plus(self,x,y,r=8,c=W,w=4):
        self.line(x-r,y,x+r,y,c=c,w=w)
        self.line(x,y-r,x,y+r,c=c,w=w)

    def orbit(self,x,y,r,end,length=284,c=W,w=4):
        # One centreline for both caps and head. The last part is straight
        # so the inner vane never runs into the curved shaft.
        rr=r-w/2
        h=min(11.5,.51*r)
        start=end-length
        turn=math.degrees(.70*h/rr)
        a=end-turn
        self.arc(x,y,r,start,a,c,w)
        self.dot(*polar(x,y,rr,start),w/2,c)
        joint=polar(x,y,rr,a)
        tip=polar(*joint,.70*h,a+90)
        self.arrow(*joint,*tip,c=c,w=w,h=h)

    def badge(self,x=80,y=78,r=22):
        self.dot(x,y,r+1,'black')
        self.item('seal',x,y,2*r)

    def lines(self,x,y,width,n=3,c=D):
        for i in range(n):
            l=(width-i*4)*self.at(i*.10,.29+i*.1)
            self.line(x,y+i*10,x+l,y+i*10,w=3,c=c)

    def ring(self,x,y,r,color=W):
        self.arc(x,y,r,360*self.t,360*self.t+99,color,2)

    def sliders(self,x,y,r=18,span=12):
        for j in range(3):
            yy=y+span*(j-1)
            self.line(x-r,yy,x+r,yy,c=L,w=2)
            self.dot(x+round(.6*r*math.sin(self.a+j*2)),yy,3.8)

    def lock(self,x=56,y=56,w=62):
        f=w/90
        self.item('shackle',x,y-15*f,64*f)
        self.item('lock',x,y+17*f,w)
        self.dot(x,y+12*f,4.5*f)
        self.line(x,y+14*f,x,y+22*f,w=4*f)

    def alert(self,x,y,scale=1):
        self.line(x,y-10*scale,x,y+2*scale,c=R,w=4*scale)
        self.dot(x,y+10*scale,2.4*scale,R)

    def eye(self,x,y,w,closed=False):
        h=w*.66
        if closed:h*=.25
        self.item('eye',x,y,w,h)
        if not closed:self.item('iris',x+math.sin(self.a)*w*.12,y,w*.40)

    def power(self,x,y,r,c=W):
        self.arc(x,y,r,-56,236,c,3.7)
        self.line(x,y-r-1,x,y+1,w=3.7,c=c)

    def control(self,code):
        k,p,a=self.k,self.p,self.a
        if code=='copy':
            self.item('page',43,43,59)
            x,y=54+14*k,55+13*k
            self.box(x-31,y-36,x+30,y+36,7,'black')
            self.item('page',x,y,59)
            for i,n in enumerate((24,32,28)):
                self.line(x-16,y+i*9,x-16+n,y+i*9,w=3,c=D)
        elif code=='paste':
            self.item('unit',48,58,77,91)
            self.box(30,8,66,23,5,D,W,2)
            self.dot(48,13,2)
            x,y=77-11*k,46+23*k
            self.box(x-27,y-31,x+26,y+32,6,'black')
            self.item('page',x,y,51)
            self.arrow(x,y-12,x,y+14,c=D,h=10)
        elif code=='cut':
            self.item('page',68,48,58,74)
            self.line(44,55,96,55,c=D,w=2)
            theta=23+12*(1-k)
            x=40+15*k
            for sign in (-1,1):
                tx,ty=polar(x,56,41,sign*(3+32*(1-k)))
                hx,hy=polar(x,56,30,180+sign*theta)
                self.line(hx,hy,x,56,tx,ty,w=8,c='black')
                self.line(hx,hy,x,56,tx,ty,w=4,c=W if sign>0 else L)
                self.dot(hx,hy,10,D,'black',6)
                self.dot(hx,hy,10,D,W,3)
            self.dot(x,56,4,D,L,2)
        elif code in ('undo','redo'):
            self.item('dial',56,56,97)
            # The head stays symmetric and horizontal during the entire stroke.
            # Rotate neither tip nor tail. Mirror the whole symbol for Redo.
            self.im.paste(W,(20*S,20*S,92*S,88*S),return_mark(round(24*p)))
            if code=='redo':self.im=self.im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        elif code=='select_all':
            self.item('panel',56,56,94,83)
            for j in range(3):
                y=36+j*16
                self.box(26,y-3,26+60*k,y+8,2,L)
                self.line(28,y+2,83 if j!=2 else 66,y+2,c=W,w=2)
            for x in (23,89):
                self.line(x,30,x,80,c=W,w=2)
                self.dot(x,27 if x==23 else 83,4,W,D,1)
        elif code=='find':
            self.item('page',48,53,68)
            for j in range(4):self.line(33,43+9*j,64,43+9*j,w=2,c=D)
            x,y=60+11*math.sin(a),56-7*math.cos(a)
            self.line(x+12,y+12,x+30,y+30,w=11,c='black')
            self.line(x+12,y+12,x+30,y+30,w=7,c=L)
            self.dot(x,y,20,D,'black',8)
            self.dot(x,y,20,D,W,4)
            self.arc(x,y,13,198,256,c=L,w=2)
        elif code=='save':
            self.item('unit',56,56,92)
            self.box(32,13,80,43,4,D)
            self.box(62,17,72,37,2,L)
            self.box(27,57,85,96,4,'#e1e3e7')
            self.line(36,68,76,68,c=D,w=2)
            self.line(36,77,64,77,c=D,w=2)
            self.dot(86,83,17,D,W,2)
            self.tick(86,83,p,r=9)
        elif code=='shortcut':
            for j in range(2):
                pulse=(max(0,math.cos(a-.34*j)))**4
                x,y=30+52*j,53+7*pulse
                self.item('keycap',x,y,49)
                if j==0:self.line(x-10,y+5,x,y-5,x+10,y+5,w=3)
                else:self.arrow(x-9,y,x+10,y,w=3,h=9)
        elif code=='sequence':
            for j in range(3):
                pulse=max(0,math.cos(a-j*math.tau/3))**3
                x,y=22+j*34,56-16*pulse
                self.item('keycap',x,y,31)
                self.line(x-3,y-5,x+2,y,x-3,y+5,w=2)
                self.dot(x,81,2+1.6*pulse,W if pulse>.1 else L)
        elif code=='out':
            self.item('panel',48,56,86,79)
            self.line(44,34,25,34,25,78,44,78,c=L,w=3)
            x=71+14*p
            self.arrow(x-30,56,x+15,56,c='black',w=8,h=16)
            self.arrow(x-30,56,x+15,56,w=4,h=16)
        elif code=='click':
            y=38+3*self.bump(.12,.34)
            self.item('mouse',49,57,57)
            self.dot(37,y,5+4*k,None,D,2)
            self.dot(37,y,3,D)
            self.poly(63,53,71,91,79,80,95,76,c='black')
            self.poly(66,58,73,87,80,77,91,75)
            self.line(78,75,87,91,w=5)
        elif code=='release':
            for j in range(3):
                x=23+j*33
                y=60-14*self.at(.12*j,.34+.12*j)
                self.item('keycap',x,70,31,26)
                self.item('keycap',x,y,31)
                if y<56:self.line(x,y-20,x,y-28,c=L,w=3)
        elif code=='hid':
            self.item('usb',56,56,38)
            self.orbit(56,56,42,360*p-92,285,w=4.5)
        elif code=='hid_config':
            self.item('keys',49,47,83)
            self.badge(77,76,27)
            self.sliders(77,76,14,9)
        elif code=='view':
            self.eye(56,56,100)
        elif code=='view_end':
            self.item('display')
            self.eye(56,48,57,True)
            for i in range(4):
                x=39+i*11
                self.line(x,51,x-4*p,51+8*p,c=W,w=2.8)
        elif code=='monitor':
            self.item('display')
            self.sliders(56,49,22)
        elif code=='stream':
            self.item('panel')
            self.poly(28,42,28,70,48,56)
            for j in range(3):
                h=4+14*math.cos(a*2+j)**2
                self.line(62+9*j,56-h,62+9*j,56+h,w=4,c=(L,W,L)[j])
        elif code=='device':
            self.item('display',44,52,80)
            self.item('phone',81,65-5*k,43)
        else:return False
        return True

    def host(self,code):
        k,p=self.k,self.p
        if code=='start':
            self.item('tower')
            self.power(56,35,9)
            for j in range(3):
                length=34*self.at(.1+j*.14,.32+j*.14)
                if length:self.line(39,70+j*7,39+length,70+j*7,w=3)
        elif code=='on':
            self.item('display')
            self.power(56,49,17)
            for x in (24,88):self.dot(x,49,1+2*k,L)
        elif code=='off':
            self.item('tower',49,53,59)
            self.badge()
            self.line(71,78,71+18*p,78,c=R)
        elif code=='shutdown':
            self.item('display')
            w,h=30*(1-self.at(.04,.70)),18*(1-self.at(0,.44))
            self.box(54-w,46-h,58+w,50+h,3,W if w>1 else L)
            self.badge(82,77,19)
            self.power(82,77,10,R)
        elif code=='reset':
            self.item('tower',56,56,35)
            self.orbit(56,56,42,360*p-15,265,w=5)
        elif code=='force':
            self.item('unit')
            self.poly(57,26,34,61,53,61,48,87,77,48,58,48,64,26,c=W)
            self.line(32,32,32+48*p,32+48*p,c=D,w=10)
            self.line(32,32,32+48*p,32+48*p,c=R,w=4)
        elif code=='wol':
            self.item('display',56,65,84)
            self.dot(56,71,4)
            for i in range(3):
                r=11+i*8+4*k
                self.arc(56,71,r,222,318,(W,L,W)[i],3.7)
        elif code=='usb':
            self.item('display',56,43,78)
            self.item('usb',56,82-19*p,39)
        elif code=='lost':
            self.item('usb',44,53,59,rot=25*p)
            self.badge(81,78,20)
            self.cross(81,78,5+3*p)
        elif code=='connect':
            self.endpoint(45,57,88)
            self.badge(79,57,23)
            self.plus(79,57,5+5*p)
        elif code=='disconnect':
            self.endpoint(62+9*p,56,80)
            self.arrow(61-10*p,56,26-12*p,56,R,5,14)
        else:return False
        return True

    def endpoint(self,x,y,size):
        if self.device_kind=='phone':
            self.item('phone',x,y,round(size*.54))
        elif self.device_kind in ('windows','usb','laptop','pc'):
            self.item('laptop',x,y,size)
        else:
            # Missing device metadata on a legacy feed must not imply a phone.
            self.item('panel',x,y,round(.83*size))

    def identity(self,code):
        p,k,a=self.p,self.k,self.a
        if code=='unlock':
            self.lock(56,58,66)
            for i in range(2):
                r=39+7*i+4*k
                self.arc(56,58,r,161,201,L,3)
                self.arc(56,58,r,-21,19,L,3)
        elif code=='denied':
            self.lock(47,53,76)
            self.badge()
            self.cross(80,78,6+3*p)
        elif code=='login_fail':
            self.item('passfield',51,54,93,66)
            self.item('person',34,53,30)
            self.line(56,46,80,46,c=L,w=3)
            self.line(56,55,72,55,c=L,w=3)
            self.badge()
            self.alert(80,78,1+.12*k)
        elif code=='guest':
            self.item('person',40,65,58)
            self.item('speech',77,38,53)
            for i in range(3):
                self.dot(68+i*9,33,2+1.6*max(0,math.cos(a-1.6*i)),D)
        elif code=='request':
            self.item('key',46,54,75)
            self.item('keycap',80,76,45)
            self.dot(80,78,4+2*k)
            self.arc(80,78,13,-65,65,L,2)
            self.arc(80,78,13,115,245,L,2)
        elif code=='registration':
            self.item('person',43,56,72)
            self.plus(84,39,7+7*p,w=5)
        elif code=='rights':
            self.item('person',34,53,52)
            for i in range(3):
                y=36+i*20
                self.line(65,y,98,y,c=L,w=3)
                self.dot(70+23*self.at(.12*i,.3+.12*i) if i!=1 else 93-23*p,y,5)
        elif code=='allow':
            self.item('shield')
            self.tick(55,56,p,17,w=5)
        elif code=='revoke':
            self.item('key',55,57,84)
            self.line(24,26,24+64*p,26+64*p,c='black',w=12)
            self.line(24,26,24+64*p,26+64*p,c=R,w=6)
        elif code=='block':
            self.item('person',56,55,64)
            self.dot(56,56,46,None,R,5)
            self.line(25,25,25+62*p,25+62*p,c=R,w=6)
        elif code=='erase':
            self.item('person',41,53,62)
            self.item('bin',79,77,43)
            self.item('lid',79,52-8*p,47,rot=10*p)
        elif code=='expired':
            self.item('glass')
            self.poly(56,46,39+15*p,25+20*p,73-15*p,25+20*p,c=L)
            self.poly(56,87-15*p,37,87,75,87,c=R)
            self.dot(56,55+16*(3*self.t%1),2.4)
        elif code=='password':
            self.item('shackle',56,45,57)
            self.item('passfield',56,70,91)
            for i in range(4):self.dot(31+17*i,70,4.7*self.at(i*.11,.23+i*.11))
        elif code=='invite':
            self.item('mail',56,63-10*p)
            self.badge(80,78,18)
            self.arrow(73,85,81+6*p,77-6*p,h=9,w=3.5)
        elif code=='security':
            self.item('shield')
            self.lock(56,52,40)
            self.ring(56,52,29)
        elif code=='pair':
            self.endpoint(56,58,94)
            if self.device_kind!='phone':
                self.plus(56,51,9,w=3.5)
                for j in range(2):
                    self.arc(56,51,17+6*j+3*k,-54,54,W,2.6)
                    self.arc(56,51,17+6*j+3*k,126,234,W,2.6)
                return True
            for i in (-1,1):
                for j in range(2):
                    r=11+10*j+5*k
                    angle=90-90*i
                    self.arc(55+i*24,53,r,angle-44,angle+44,W,3)
            self.plus(55,56,9,w=3)
        elif code=='trust':
            self.item('display',48,53,83)
            self.item('shield',78,73,55)
            self.tick(78,74,p,10)
        elif code=='forget':
            self.item('display',49,55,87)
            self.item('person',49,48,31)
            x=68+12*p
            self.badge(x,76)
            self.line(x-9,76,x+9,76,c=R,w=5)
        elif code=='claim':
            self.item('key',53,59,86,rot=9*(1-p))
            for j in range(3):
                angle=279+j*31
                self.line(*polar(69,35,23,angle),*polar(69,35,26+5*p,angle),c=L,w=3)
        elif code=='approve':
            self.item('gear',48,48,78,rot=36*p)
            self.badge()
            self.tick(80,78,self.at(.21,.57),10)
        elif code=='approved':
            self.item('unit',56,56,83)
            self.tick(56,53,p,19,w=5)
            self.line(34,80,78,80,c=L,w=3)
        elif code=='rejected':
            self.item('speech',56,61)
            self.cross(56+math.sin(3*a)*4*(1-p),50,8+5*p,D,5)
        else:return False
        return True

    def files(self,code):
        p,k,a=self.p,self.k,self.a
        if code=='storage':
            for j in range(3):
                self.item('server',56,31+j*25-5*self.at(.13*j,.13*j+.33),86)
                self.dot(82,31+j*25-5*self.at(.13*j,.13*j+.33),2.5,W)
        elif code=='file':
            self.item('page')
            for j in range(3):
                y=40+17*j
                x=41+(34-j*5)*self.at(j*.13,.34+j*.13)
                self.box(29,y-3,35,y+3,1,D)
                self.line(42,y,max(43,x),y,w=3.7,c=D)
        elif code=='preview':
            self.item('picture',47,48,77)
            x,y=60+11*k,65+6*math.sin(a)
            self.line(x+14,y+14,x+29,y+29,c='black',w=11)
            self.line(x+14,y+14,x+29,y+29,w=6)
            self.dot(x,y,21,None,D,7)
            self.dot(x,y,20,None,W,4)
            self.arc(x,y,11,190,258,L,3)
        elif code=='upload':
            self.item('page',48,53,67)
            self.arrow(47,68,47,45-9*p,D,4,h=14)
            self.badge()
            self.tick(80,78,self.at(.23,.66),10)
        elif code=='download':
            y=39+14*p
            self.item('page',56,y,55)
            self.tick(56,y,self.at(.1,.55),13,D,w=4)
            self.item('slot',56,84,89)
        elif code=='stop':
            self.item('seal')
            self.arc(56,56,35,-90,105+59*p,R,3)
            self.box(42,42,70,70,5,R)
        elif code=='folder':
            self.item('back',54,53,89)
            self.item('front',54,70-3*p,93)
            self.badge(79,35,19)
            self.plus(79,35,5+5*p)
        elif code=='entry':
            self.item('page',47,54,69)
            self.lines(28,40,28)
            self.item('gear',78,76,53,rot=48*p)
        elif code=='rename':
            x=36*p
            self.item('pencil',42+x,55,59)
            self.line(15,86,17+x,86,w=4)
            self.line(15,97,96,97,c=L,w=3)
        elif code=='delete':
            f=self.bump(0,.64)
            self.item('page',56,32+25*self.at(.12,.48),25)
            self.item('bin',56,65,68)
            self.item('lid',56,26-9*f,81,rot=11*f)
        elif code=='purge':
            self.item('page',56,36+14*p,50)
            self.item('slot',56,59,97)
            for j in range(5):
                x=32+12*j
                self.line(x,71,x,77+(19-7*(j%2))*p,c=R,w=6)
        elif code=='cancel':
            self.item('paper',47,52,66)
            self.arrow(47,64+4*k,47,49+4*k,h=8,w=3)
            self.badge()
            self.cross(80,78,4+4*p)
        elif code=='link':
            self.chain(56,56,8*(1-p))
            if p>.4:
                for i in (-1,1):self.line(56,56+i*19,56,56+i*(19+8*p),w=3)
        elif code=='share':
            self.chain(56,37)
            self.arrow(56,61,56,80+12*k,h=15,w=5)
        elif code=='unlink':
            self.chain(56,56,9*p)
            self.line(66,29,46,83,c='black',w=11)
            self.line(66,29,66-20*p,29+54*p,c=R,w=5)
        elif code=='archive':
            self.item('page')
            for j in range(8):
                y=23+7*j
                x=56+(1 if j%2 else -1)*(4+(6 if y>27+47*p else 0))
                self.box(x-4,y,x+4,y+5,1,D)
            y=24+48*p
            self.box(46,y-4,66,y+15,5,D,W,2)
            self.line(53,y+8,59,y+8,w=2)
        elif code=='restore':
            self.item('page',62,48,65)
            self.lines(44,40,30,2)
            self.badge(38,75,27)
            self.orbit(38,75,16,360*p-87,255)
        else:return False
        return True

    def chain(self,x,y,gap=0):
        for sign in (-1,1):
            self.item('link',x+sign*(19+gap),y,49)
        if gap<5:self.line(x-11,y,x+11,y,c=W,w=5)

    def volumes(self,code):
        k,p=self.k,self.p
        if code=='access':
            self.item('drive',56,63,92)
            self.line(56,15,56,31+24*p,c=D,w=9)
            self.arrow(56,15,56,31+24*p,h=13)
        elif code=='close':
            self.item('drive',56,67,86)
            y=39-14*p
            self.poly(56,y-15,40,y+3,72,y+3)
            self.line(42,y+10,70,y+10,w=4)
        elif code=='disk':
            self.item('hdd',48,51,78)
            self.lock(80,77,43)
            self.ring(80,77,26)
        elif code=='busy':
            self.item('hdd')
            self.arc(53,50,24,360*self.t,360*self.t+88,D,3)
        elif code=='s3':
            self.item('back',56,57,90)
            self.item('page',55,47-9*p,49)
            self.item('front',56,72,95)
            self.line(39,70,72,70,c=D,w=3)
            self.line(39,79,59,79,c=D,w=3)
        elif code=='s3_deny':
            self.item('back',47,50,82)
            self.item('front',47,65,84)
            self.badge(77,75,24)
            self.line(67,65,67+20*p,65+20*p,c=R,w=5)
        elif code=='s3_off':
            for j in range(2):self.item('server',51,34+j*29,84)
            self.badge(77,78,23)
            self.power(77,79,12,R)
            self.ring(77,78,19,R)
        elif code=='read':
            self.item('page',48,52,68)
            self.lines(28,38,33)
            self.eye(74,76,61)
        elif code=='full':
            self.item('back',50,50,85)
            self.item('front',50,65,88)
            self.item('pencil',64+9*p,61,65,rot=-6)
        elif code=='media':
            self.item('disc',56,40+14*p,71,rot=125*p)
            self.item('slot',56,80)
        elif code=='image':
            self.item('disc',49,48,79,rot=180*self.t)
            self.badge(81,78,21)
            self.arrow(81,65+6*k,81,85+6*k,w=4,h=9)
        elif code=='eject':
            self.item('disc',56,61-10*p,89)
            self.badge(56,60,26)
            y=59-6*p
            self.poly(56,y-10,43,y+5,69,y+5)
            self.line(44,y+12,68,y+12,w=3)
        elif code=='verify':
            self.item('disc',48,49,76,rot=180*self.t)
            x,y=64+7*k,65
            self.line(x+12,y+12,x+29,y+29,c='black',w=11)
            self.line(x+12,y+12,x+29,y+29,w=6)
            self.dot(x,y,22,D,W,3)
            self.tick(x,y,p,10)
        else:return False
        return True

    def system(self,code):
        k,p,a=self.k,self.p,self.a
        if code=='command':
            self.item('window')
            self.line(23,50,35,60,23,70,w=4)
            self.line(47,64,47+29*p,64,w=3)
            self.line(54+29*p,54,54+29*p,68,w=3)
        elif code=='prepare':
            self.item('page',56,58,70)
            self.item('keycap',56,20,37,21)
            self.dot(56,19,3,L)
            for j in range(3):
                y=45+15*j
                self.dot(37,y,2.4,D)
                self.line(49,y,49+24*self.at(j*.14,.32+j*.14),y,c=D)
        elif code=='result':
            self.item('window',47,49,82)
            self.lines(22,44,45,c=L)
            self.badge()
            self.tick(80,78,self.at(.31,.67),10)
        elif code=='run':
            self.item('window')
            self.box(19,50,60,74,5,D,L,2)
            self.line(27,62,27+21*p,62,w=3)
            self.arrow(68,62,80+7*p,62,h=9,w=3)
        elif code=='windows':
            self.item('window',50-10*p,45-7*p,65)
            self.item('window',57+11*p,60+10*p,66)
        elif code=='script':
            self.item('page',48,53,69)
            self.line(37,44,28,52,37,60,c=D)
            self.line(57,44,66,52,57,60,c=D)
            self.line(51,40,43,64,c=D,w=3)
            self.badge(78,77,22)
            self.poly(70+4*p,66,70+4*p,88,87+4*p,77)
        elif code=='settings':
            self.item('gear',rot=36*k)
            self.dot(56,56,7+2*k,None,W,3)
        elif code=='update':
            self.item('unit')
            self.ring(56,56,33)
            self.arrow(56,36,56,54+13*k,h=12)
            self.line(39,73,73,73,w=4)
        elif code=='reboot':
            self.orbit(56,56,42,360*p,290,w=5)
            self.item('unit',56,56,50)
            self.power(56,57,15)
        elif code=='failure':
            self.item('warning')
            self.alert(56,58,1.4+.12*k)
        elif code=='offline':
            self.item('shield')
            self.line(26,23,88,85,c='black',w=12)
            self.line(26,23,26+62*p,23+62*p,c=R,w=6)
        elif code=='online':
            self.item('shield')
            self.line(33,55,43,55,50,55-14*k,60,55+12*k,67,55,79,55,w=4)
        elif code=='info':
            self.item('unit',56,56,79)
            self.dot(56,36,4.5)
            from lcd_engine import stroke
            foot=round((9+12*p)*S)
            path=((8,8),(29,8),(29,8+foot),(47,8+foot))
            self.d.bitmap((49*S-8,50*S-8),stroke(path,4*S,56,17+foot),fill=W)
        elif code=='done':
            self.item('seal')
            self.arc(56,56,35,-90,-90+360*p,W,2)
            self.tick(56,56,.46+.54*self.at(.06,.41),17,w=5)
        elif code=='error':
            self.item('page')
            self.alert(56,59,1.22+.25*k)
            self.dot(56,59,22,None,D,3)
        elif code=='wait':
            self.item('dial')
            self.arc(56,56,32,self.t*720,self.t*720+76+88*k,W,3)
            self.line(56,37,56,56,*polar(56,56,14,360*self.t),w=4)
        else:return False
        return True


def scene_pixels(code,phase,device_kind=""):
    if code in ('in','open','mouse','keys','shot','power','up','down','screen','terminal','deny','network'):
        return classic(code,phase)
    scene=Scene(phase)
    scene.device_kind=device_kind
    if not (scene.control(code) or scene.host(code) or scene.identity(code)
            or scene.files(code) or scene.volumes(code) or scene.system(code)):
        raise ValueError('Missing LCD icon: '+str(code))
    return scene.im

@lru_cache(maxsize=72)
def glyph(code,phase,device_kind="",size=82):
    source=scene_pixels(code,phase,device_kind)
    dynamic=source.width>224
    if size!=82:
        # A fixed box for a whole cycle prevents visible zoom or recentering.
        kind=('phone' if device_kind=='phone' else 'windows'
              if device_kind in ('windows','usb','laptop','pc') else '')
        box=BOUNDS.get((code,kind),BOUNDS[(code,'')])
        if source.width!=224:
            box=tuple(round(v*source.width/224) for v in box)
        source=source.crop(box)
    return source.resize((size,size),Image.Resampling.BILINEAR if dynamic else Image.Resampling.LANCZOS)


def classic(code,phase):
    t=phase/48
    a=t*math.tau
    wave=math.sin(a)
    k=(1-math.cos(a))/2
    im=Image.new('RGB',(224,224))
    d=ImageDraw.Draw(im)
    def rect(x,y,r,b):return round(x*2),round(y*2),round(r*2),round(b*2)
    def line(*points,w=4,c=W):
        p=[(round(2*x),round(2*y)) for x,y in points]
        from lcd_engine import stroke
        w*=2
        xx,yy=zip(*p)
        x,y=min(xx)-w,min(yy)-w
        mask=stroke(tuple((u-x,v-y) for u,v in p),w,max(xx)-x+w+1,max(yy)-y+w+1)
        d.bitmap((x,y),mask,fill=c)
    if code=='open':
        lift=ease((t-.05)*3.25)
        bar=large_part('shackle')
        h=36-round(32*lift)
        leg=bar.crop(rect(0,0,32,68))
        im.paste(leg,(48,h),leg)
        half=bar.crop(rect(32,0,64,38-7*lift))
        im.paste(half,(112,h),half)
        put(im,'lock',11,46)
        if t>.32:
            m=(t-.32)*5
            r=ease(m*2)
            q=ease(2*m-1)
            if r:line((48,76),(56-8+6*r,76+6*r),w=3)
            if q:line((54,82),(56-2+11*q,76+6-12*q),w=3)
        else:
            d.ellipse(rect(51,67,61,77),W)
            d.rounded_rectangle(rect(54,74,58,84),4,W)
    elif code=='mouse':
        x,y=18+wave*14,6-4*math.cos(2*a)
        put(im,'mouse',x,y)
        for j in range(3):
            d.line(rect(x+36,y+20+j*4,x+39,y+20+j*4),fill='#b5b7c0',width=2)
    elif code=='keys':
        put(im,'keys',0,18)
        for i,n in enumerate((1,12,16,6,9,18)):
            p=max(0,math.cos(a-i*math.tau/6))**6
            x,y=9+(n%7)*13.8,27+n//7*14.2
            c=round(30+225*p)
            d.rounded_rectangle(rect(x+1,y+1+p*2,x+10,y+10),4,fill=(c,c,c))
    elif code=='shot':
        put(im,'camera',4,13)
        r=18-13*k**4
        d.ellipse(rect(57-r,60-r,57+r,60+r),outline='#aab4cf',width=4)
        if .41<t<.59:
            c=round(40+215*math.cos((t-.5)*math.pi/.18)**2)
            d.ellipse(rect(47,50,67,70),(c,c,c))
    elif code in ('up','down'):
        put(im,'paper',16,7)
        sign=1 if code=='down' else -1
        y=68+wave*4
        line((57,y-9*sign),(57,y+9*sign),w=3)
        line((50,y+sign*2),(57,y+sign*9),(64,y+sign*2),w=3)
    elif code in ('in','screen','terminal'):
        put(im,'display',5,12)
        if code=='in':
            line((51,29),(30,29),(30,67),(51,67),w=3,c='#b8bec7')
            x=61-5*wave
            line((x+16,48),(x-11,48))
            line((x-2,39),(x-11,48),(x-2,57))
        elif code=='screen':
            x=wave*5
            d.rounded_rectangle(rect(29+x,33,61+x,56),8,outline='#c0c4cd',width=4)
            d.rounded_rectangle(rect(48-x,41,81-x,64),8,outline=W,fill='#23252b',width=4)
        else:
            line((34,37),(45,48),(34,59),w=3)
            line((53,58),(65+10*k,58),w=3)
    elif code in ('power','deny','network'):
        from lcd_engine import curve,shape
        put(im,'dial',13,13)
        tone=R if code=='deny' else W
        d.arc(rect(19,19,93,93),phase*7.5,phase*7.5+97,fill=tone,width=6)
        if code=='power':
            d.bitmap((68,68),curve(88,88,-56,236,8),fill=tone)
            line((56,29+4*k),(56,53),w=4)
        elif code=='deny':
            line((46,46),(66,66),c=tone)
            line((66,46),(46,66),c=tone)
        else:
            for n in range(3):
                r=11+9*n
                ring=curve(4*r,4*r,220,320,6)
                d.bitmap((112-2*r,134-2*r),ring,fill=W if k>.23*n else '#7c7c80')
            d.bitmap((106,128),shape(12,12,0,0,'ellipse'),fill=W)
    return im

# Motion envelopes in source pixels, generated by bounds19.py.
BOUNDS={
    ('access', ''):(15, 11, 209, 205),
    ('allow', ''):(13, 15, 211, 213),
    ('approve', ''):(12, 10, 209, 207),
    ('approved', ''):(24, 24, 200, 200),
    ('archive', ''):(15, 15, 209, 209),
    ('block', ''):(15, 15, 210, 210),
    ('busy', ''):(19, 19, 204, 204),
    ('cancel', ''):(27, 20, 212, 205),
    ('claim', ''):(7, 1, 222, 216),
    ('click', ''):(33, 34, 192, 193),
    ('close', ''):(17, 15, 206, 204),
    ('command', ''):(13, 12, 211, 210),
    ('connect', ''):(12, 15, 209, 212),
    ('connect', 'windows'):(-3, 10, 209, 222),
    ('connect', 'phone'):(34, 25, 211, 202),
    ('copy', ''):(12, 11, 210, 209),
    ('cut', ''):(3, -4, 199, 192),
    ('delete', ''):(11, 3, 214, 206),
    ('denied', ''):(16, 15, 209, 208),
    ('deny', ''):(21, 19, 203, 201),
    ('device', ''):(6, 18, 209, 221),
    ('disconnect', ''):(18, 15, 212, 209),
    ('disconnect', 'windows'):(18, 9, 225, 216),
    ('disconnect', 'phone'):(18, 26, 189, 197),
    ('disk', ''):(13, 12, 218, 217),
    ('done', ''):(17, 17, 207, 207),
    ('down', ''):(13, 9, 210, 206),
    ('download', ''):(18, 7, 206, 195),
    ('eject', ''):(8, 8, 216, 216),
    ('entry', ''):(20, 19, 213, 212),
    ('erase', ''):(15, 22, 209, 216),
    ('error', ''):(15, 15, 209, 209),
    ('expired', ''):(7, 9, 213, 215),
    ('failure', ''):(15, 14, 209, 208),
    ('file', ''):(15, 15, 209, 209),
    ('find', ''):(23, 14, 214, 205),
    ('folder', ''):(10, 14, 206, 210),
    ('force', ''):(17, 17, 207, 207),
    ('forget', ''):(11, 16, 209, 214),
    ('full', ''):(7, 4, 215, 212),
    ('guest', ''):(17, 10, 210, 203),
    ('hid', ''):(7, 7, 217, 217),
    ('hid_config', ''):(10, 20, 213, 223),
    ('image', ''):(13, 9, 209, 205),
    ('in', ''):(9, 10, 212, 213),
    ('info', ''):(28, 28, 196, 196),
    ('invite', ''):(3, 5, 221, 223),
    ('keys', ''):(-5, -7, 229, 227),
    ('link', ''):(4, 4, 220, 220),
    ('login_fail', ''):(4, 18, 209, 223),
    ('lost', ''):(20, 14, 207, 201),
    ('media', ''):(3, -11, 221, 207),
    ('monitor', ''):(9, 10, 212, 213),
    ('mouse', ''):(-1, -1, 224, 224),
    ('network', ''):(21, 19, 203, 201),
    ('off', ''):(25, 13, 217, 205),
    ('offline', ''):(13, 15, 211, 213),
    ('on', ''):(9, 10, 212, 213),
    ('online', ''):(13, 15, 211, 213),
    ('open', ''):(-1, -1, 222, 222),
    ('out', ''):(5, 9, 209, 213),
    ('pair', ''):(29, 31, 195, 197),
    ('pair', 'windows'):(13, 19, 211, 217),
    ('pair', 'phone'):(5, 10, 216, 221),
    ('password', ''):(16, 14, 208, 206),
    ('paste', ''):(11, 11, 212, 212),
    ('power', ''):(21, 19, 203, 201),
    ('prepare', ''):(17, 14, 207, 204),
    ('preview', ''):(12, 13, 211, 212),
    ('purge', ''):(10, 3, 214, 207),
    ('read', ''):(23, 10, 212, 199),
    ('reboot', ''):(7, 7, 218, 218),
    ('redo', ''):(10, 8, 214, 212),
    ('registration', ''):(9, 10, 206, 207),
    ('rejected', ''):(11, 19, 210, 218),
    ('release', ''):(10, -3, 214, 201),
    ('rename', ''):(21, 29, 216, 224),
    ('request', ''):(22, 20, 210, 208),
    ('reset', ''):(6, 6, 217, 217),
    ('restore', ''):(8, 14, 203, 209),
    ('result', ''):(7, 17, 209, 219),
    ('revoke', ''):(24, 25, 202, 203),
    ('rights', ''):(11, 10, 204, 203),
    ('run', ''):(13, 12, 211, 210),
    ('s3', ''):(12, 8, 212, 208),
    ('s3_deny', ''):(5, 17, 207, 219),
    ('s3_off', ''):(13, 24, 205, 216),
    ('save', ''):(15, 13, 212, 210),
    ('screen', ''):(9, 10, 212, 213),
    ('script', ''):(22, 20, 205, 203),
    ('security', ''):(13, 15, 211, 213),
    ('select_all', ''):(13, 12, 211, 210),
    ('sequence', ''):(8, 6, 215, 213),
    ('settings', ''):(8, 8, 216, 216),
    ('share', ''):(20, 24, 204, 208),
    ('shortcut', ''):(6, 6, 218, 218),
    ('shot', ''):(5, 5, 216, 216),
    ('shutdown', ''):(9, 10, 212, 213),
    ('start', ''):(9, 9, 214, 214),
    ('stop', ''):(17, 17, 207, 207),
    ('storage', ''):(21, 16, 203, 198),
    ('stream', ''):(11, 10, 213, 212),
    ('terminal', ''):(9, 10, 212, 213),
    ('trust', ''):(11, 18, 211, 218),
    ('undo', ''):(10, 8, 214, 212),
    ('unlink', ''):(2, 2, 222, 222),
    ('unlock', ''):(7, 9, 218, 220),
    ('up', ''):(13, 9, 210, 206),
    ('update', ''):(17, 17, 207, 207),
    ('upload', ''):(24, 21, 209, 206),
    ('usb', ''):(6, 14, 215, 223),
    ('verify', ''):(14, 9, 211, 206),
    ('view', ''):(12, 10, 212, 210),
    ('view_end', ''):(9, 10, 212, 213),
    ('wait', ''):(21, 19, 203, 201),
    ('windows', ''):(10, 10, 207, 207),
    ('wol', ''):(26, 38, 195, 207),
}
