"""Build the LCD's small reusable shaded parts. Offline only. numpy + Pillow."""
from pathlib import Path
import numpy as np
from PIL import Image,ImageDraw,ImageFont
S=4
folder=Path(__file__).with_name('art')
folder.mkdir(exist_ok=True)
def start(w,h):
    global X,Y,pix
    Y,X=np.mgrid[0:h:1/S,0:w:1/S].astype('f')
    pix=np.zeros((*X.shape,4),'f')
def layer(alpha,rgb):
    a=np.clip(alpha,0,1)[...,None]
    pix[:,:,:3]=pix[:,:,:3]*(1-a)+np.asarray(rgb)*a
    pix[:,:,3:]=pix[:,:,3:]*(1-a)+a
def gray(v):return np.stack([v*.986,v*.994,v*1.03],axis=2)
def rect(x,y,u,v,r):
    a,b=abs(X-(u+x)/2)-(u-x)/2+r,abs(Y-(v+y)/2)-(v-y)/2+r
    return np.hypot(a.clip(0),b.clip(0))+np.minimum(0,np.maximum(a,b))-r
def rgb(v):return np.array(list(bytes.fromhex(v)),dtype=float)
def emit(name):
    pix[:,:,:3]/=np.maximum(.001,pix[:,:,3:])
    pix[:,:,3]*=255
    im=Image.fromarray(np.uint8(pix.clip(0,255)))
    im=im.resize((im.width//S,im.height//S),Image.Resampling.LANCZOS)
    im.save(folder/(name+'.png'),optimize=True)
def ramp(z,colors):
    return np.stack([np.interp(z,[q for q,_ in colors],[rgb(v)[j] for _,v in colors]) for j in range(3)],axis=2)
def metal(d,base=112,depth=2,shine=1):
    dy,dx=np.gradient(d,1/S)
    spec=(-dy*.8-dx*.6)
    e=np.exp(-np.square((d+.65)/depth))
    a=base+(115*spec+45)*e+shine*55*np.exp(-np.square((d+.5)/.43))
    layer(d<0,gray(a))
def paint(d,color,opacity=1):layer((d<0)*opacity,rgb(color))
def shine(d,stops,z,alpha=1):layer((d<0)*alpha,ramp(z,stops))
def stroke(points,color,w):
    for (x,y),(u,v) in zip(points,points[1:]):
        p=(((X-x)*(u-x)+(Y-y)*(v-y))/((u-x)**2+(v-y)**2)).clip(0,1)
        paint(np.hypot(X-x-p*(u-x),Y-y-p*(v-y))-w/2,color)
start(64,68)
cx=X-32
d=np.where(Y<28,np.hypot(cx,Y-28)-22,np.abs(cx)-22)
a=141+90*np.cos((d+1.5)*.64)+24*np.sin((Y-X)*.21)
metal(abs(d)-5.8,a,1.2)
emit('shackle')
start(90,65)
metal(rect(3,3,87,62,15),78,4)
metal(rect(4,3,86,59,14),140+42*np.cos((X+Y*.5)/19)+38*np.sin(Y*.084),3.7)
shine(rect(7,6,83,56,11),[(0,'fafbff'),(.24,'d7dbe4'),(.51,'a3a9b5'),(.86,'e3e6ee'),(1,'a2aab4')],(X+Y*.6)/120)
metal(rect(27,12,63,48,18),18,2.4)
paint(rect(29,14,61,46,16),'17191e')
emit('lock')
start(76,100)
metal(rect(3,1,73,99,34),40,3)
metal(rect(5,2,71,95,32),182+54*np.sin(X/20+Y/64)-55*(Y/100),4)
paint(rect(6,43,70,45,1),'43464f')
paint(rect(37,2,39,45,1),'212329')
metal(rect(32,13,44,36,6),17)
metal(rect(34,15,42,33,4),52,2)
for y in range(18,32,3):paint(rect(36,y,40,y+1,0),'aaaaac')
emit('mouse')
start(112,76)
metal(rect(1,2,111,74,12),105,3)
metal(rect(3,3,109,70,10),135+50*np.cos((X+Y)/28),3)
for j in range(4):
    for i in range(7):
        x,y=9+13.8*i,9+14.2*j
        if j==3 and i in (2,3,4):continue
        metal(rect(x,y,x+(53 if j==3 and i==1 else 12),y+12,3),22,1.2,.3)
emit('keys')
start(104,88)
metal(rect(28,4,70,33,8),60)
metal(rect(13,10,26,22,3),148)
metal(rect(3,15,101,82,14),140+50*np.cos(Y/10),3.4)
metal(rect(5,32,99,77,8),47+12*np.cos(X/10),2)
for radius,base in [(32,67),(29,171),(26,47),(21,31),(16,11)]:
    metal(np.hypot(X-53,Y-47)-radius,base+20*np.cos(X*.19),2)
paint(rect(75,21,91,27,3),'ffffff')
paint(rect(44,37,49,42,2),'c0c5d0')
emit('camera')
start(102,88)
metal(rect(4,2,98,71,9),55,3)
shine(rect(9,7,93,65,6),[(0,'555966'),(.45,'242632'),(.46,'191b23'),(1,'424650')],(X+Y)/135)
metal(rect(44,71,58,82,2),117)
metal(rect(25,80,77,86,3),153)
emit('display')
start(80,96)
metal(rect(7,2,74,93,9),166+48*np.cos((X+Y)/32),3.2)
for y,w in [(17,34),(25,46),(33,29)]:paint(rect(16,y,16+w,y+3,1),'858995')
metal(rect(22,42,60,80,19),27,1.5)
emit('paper')
start(86,86)
r=np.hypot(X-43,Y-43)
metal(r-41,124+60*np.sin(X/9),3.8)
metal(r-35,40+11*np.sin(Y/8),2)
emit('dial')





# RJ45 assembly. Millimetre coordinates. The cable enters the socket along +Z.
# Orthographic rays, rounded solids and a depth comparison keep both shapes
# at their true dimensions throughout the animation. All 3D work runs offline.
def jack_views():
    scale=8.15
    size=640
    a,b,c=np.radians((40,42,16))
    ca,sa,cb,sb,cc,sc=np.cos(a),np.sin(a),np.cos(b),np.sin(b),np.cos(c),np.sin(c)
    camera=np.array([[ca,-sa,0],[sa,ca,0],[0,0,1]],dtype='f') @ np.array(
        [[cc,-sc,0],[-sb*sc,-sb*cc,-cb],[cb*sc,cb*cc,-sb]],dtype='f')
    view=camera[2]
    screen=camera[:2]
    # The origin is at the mouth, in the upper half of the source frame.
    origin=np.array([356,264],dtype='f')
    def target():
        return np.full((size,size),-1000,dtype='f'),np.zeros((size,size,3),dtype='f')
    body=target()
    lead=target()
    current=body
    def box(center,extent,radius,color,finish=1,opacity=1,opening=None):
        depth,buffer=current
        ctr=np.array(center,dtype='f')
        half=np.array(extent,dtype='f')*.5
        R=radius
        uv=origin+screen@ctr*scale
        span=np.abs(screen)@half*scale+2
        x,y=np.maximum(0,(uv-span).astype(int))
        u,v=np.minimum(size,(uv+span).astype(int))
        if x>=u or y>=v:return
        yy,xx=np.mgrid[y:v,x:u].astype('f')
        base=screen[0,:,None,None]*((xx-uv[0])/scale)+screen[1,:,None,None]*((yy-uv[1])/scale)
        along=view[:,None,None]
        d=half[:,None,None]
        step=np.minimum((d*np.sign(along)-base)/along,100).min(axis=0)
        # Intersect the convex bevel, starting at its bounding box.
        for _ in range(10):
            pos=base+step*along
            edge=np.maximum(0,np.abs(pos)-(d-R))
            length=np.sqrt(np.sum(edge*edge,axis=0))
            step-=np.maximum(length-R,0)
        distance=step+ctr@view
        keep=(length<R+.012)&(distance>depth[y:v,x:u])
        if opening:
            # Faces in front of the receptacle have a rounded rectangular cutout.
            hw,hh,r=opening
            ox=np.maximum(0,np.abs(pos[0]+ctr[0])-hw+r)
            oy=np.maximum(0,np.abs(pos[1]+ctr[1])-hh+r)
            keep&=ox*ox+oy*oy>=r*r
        if not keep.any():return
        n=(np.sign(pos)*edge/np.maximum(length,.0001))[:,keep]
        q=pos[:,keep]
        # Softbox, cool ambient and two rim lights on polished edges.
        nx,ny,nz=camera@n
        light=np.maximum(0,-.55*nx-.74*ny+.38*nz)
        rim=np.maximum(0,1.-nz)
        shine=np.exp(-((nx+.45)**2+(ny+.43)**2)/.08)
        shine+=.56*np.exp(-((nx-.70)**2+(ny+.19)**2)/.026)
        shine+=.50*np.exp(-((ny+.68)**2)/.013)
        x1,y1,z1=q
        band=(x1+ctr[0])*.42+(z1+ctr[2])*.27+(y1+ctr[1])*.26
        base_rgb=np.array(color,dtype='f')[None,:]
        if finish<0:
            rgb=base_rgb+.0*band[:,None]
        else:
            strength=.54+.60*light+.095*np.cos(band)
            sheen=(172*shine+140*rim**3+27*np.exp(-((band+1)/.45)**2))*finish
            rgb=base_rgb*strength[:,None]+sheen[:,None]
        patch=buffer[y:v,x:u]
        patch[keep]=np.minimum(255,rgb)*opacity+patch[keep]*(1-opacity)
        depth[y:v,x:u][keep]=distance[keep]
    chrome=(179,182,193)
    dark=(45,48,57)
    black=(12,13,18)
    silver=(225,229,238)
    # A single stationary, machined housing with a dark recessed faceplate.
    box((0,0,9.8),(25,23.5,20.2),3.35,(101,107,122),.91,opening=(9.4,8.5,1.3))
    box((0,0,-.20),(22.7,21.4,1.3),.62,(193,199,210),.70,opening=(9.55,8.4,1))
    box((0,0,-.62),(21.7,20.5,1.02),.50,(38,41,49),.42,opening=(7.85,6.97,.78))
    box((0,0,-.50),(15.9,14.4,1.48),.36,chrome,.84,opening=(6.93,6.48,.46))
    # Inside walls and floor of the socket. The contact block and keyway stay fixed.
    box((0,0,10.6),(14.6,13.3,1),.28,black,.12)
    box((0,6.4,5),(14,.8,11.35),.20,(40,42,48),.17)
    box((0,-6.47,5.1),(14,.64,11.08),.24,(15,17,21),.09)
    for sign in (-1,1):
        box((sign*7.09,0,5),(.64,13,11.35),.21,dark,.31)
        box((sign*4.85,-5.43,4.7),(3.85,1.9,10.6),.26,(26,28,36),.14)
        box((sign*9.17,3.55,-1.15),(1.72,5.17,.41),.19,(10,11,16),.18)
        box((sign*9.17,3.55,-1.37),(1.22,4.32,.15),.065,(251,20,60),-1)
    for i in range(8):
        x=(i-3.5)*1.25
        y=-4.44 if abs(x)>3 else -6.02
        box((x,y,5.45),(.66,.36,7.94),.15,(184,143,78),.24)
    box((0,11.57,9.80),(19.5,.57,13.3),.27,(50,55,64),.41)
    for i in (-1,0,1):
        box((0,11.9,9.8+1.97*i),(10,.17,.82),.075,(17,19,24),.2)
    current=lead
    # Cord, tapered strain relief and three ribs. No clipping at either end.
    box((0,0,-27.7),(5.4,5.4,10.6),2.68,(64,68,82),.54)
    for i in range(4):
        r=4.5-.43*i
        box((0,0,-20-i*1.52),(r*2,r*2,2.2),.78,(66,71,82),.95)
    box((0,0,-17.4),(12.5,10,5.35),1.2,dark)
    box((0,0,-15.58),(13.1,10.55,2.43),.79,(116,122,134),.63)
    box((0,0,-12.1),(11.8,8.5,5.1),.6,(146,153,167),.65)
    for sign in (-1,1):
        box((sign*5.92,0,-11.2),(.56,7.7,6.7),.26,silver)
    # Lower acrylic housing, crimped conductors, and clear upper jacket.
    box((0,-1.2,-6.8),(11.8,5.7,13.6),.45,(123,133,145),.8)
    box((0,1.7,-6.3),(10.8,.8,11.9),.35,black,.2)
    for i in range(8):
        x=(i-3.5)*1.26
        wire=((228,231,236),(175,104,51),(218,219,226),(60,110,156),
              (221,222,230),(60,132,110),(220,221,228),(113,78,58))[i]
        box((x,2.75,-9.6),(.98,1.22,7),.47,wire,.57)
    box((0,3.1,-8.61),(11.88,2.04,6.96),.55,(192,204,218),1,.40)
    for x in (-5.58,5.58):box((x,2.59,-3.3),(.72,3.18,6.54),.31,silver)
    for z in (-6.25,-11.74):
        box((0,4.19,z),(11.85,.54,.67),.23,silver)
    for i in range(8):
        x=(i-3.5)*1.26
        box((x,3.15,-3.02),(1.22,1.95,5.75),.19,(32,35,44),.3)
        box((x,4.11,-2.93),(.8,.52,5.39),.18,(239,184,80),.75)
        box((x,4.38,-1.48),(.75,.11,1.42),.05,(255,225,155),.48)
    # Latch sits underneath the plug. The matching cut-out is in the socket.
    box((0,-4.47,-7.36),(4.5,1.64,10.4),.53,chrome)
    box((0,-5.34,-10.7),(4.55,.80,5.9),.34,silver)
    box((0,-5.34,-14.5),(4.3,1,3.8),.49,chrome)
    # One camera and one crop for *all* frames. Only the lead translates.
    tile=144
    markers=Image.new('L',(5*tile,5*tile))
    atlas=Image.new('RGB',(5*tile,5*tile))
    rect0=(95,34,639,578)
    for i in range(25):
        gap=i/24
        offset=7.6-(7.6+18.5)*gap
        dx,dy=np.rint(screen[:,2]*offset*scale).astype(int)
        depth=np.roll(lead[0],(dy,dx),axis=(0,1))+offset*view[2]
        rgb=np.roll(lead[1],(dy,dx),axis=(0,1))
        occluded=depth<=body[0]
        rgb[occluded]=body[1][occluded]
        # Opaque indicator mask is stored in a separate channel.
        led=(rgb[:,:,0]==251)&(rgb[:,:,1]==20)&(rgb[:,:,2]==60)
        rgb[led]=[255,255,255]
        im=Image.fromarray(np.uint8(rgb.clip(0,255)))
        bbox=im.getbbox()
        assert bbox and min(bbox[0],bbox[1],size-bbox[2],size-bbox[3])>1,(i,bbox)
        assert bbox[0]>rect0[0]+4 and bbox[1]>rect0[1]+4 and bbox[2]<rect0[2]-4 and bbox[3]<rect0[3]-4,(i,bbox)
        mask=Image.fromarray(np.uint8(led)*255)
        markers.paste(mask.crop(rect0).resize((tile,tile),Image.Resampling.LANCZOS),(tile*(i%5),tile*(i//5)))
        atlas.paste(im.crop(rect0).resize((tile,tile),Image.Resampling.LANCZOS),(tile*(i%5),tile*(i//5)))
    markers.save(folder/'rj45_led.png',optimize=True)
    atlas.save(folder/'rj45.png',optimize=True)

jack_views()


# Reusable objects for the notification compositor. All materials are rendered
# offline at 4x; the touch panel only positions, rotates and blends the parts.
def disc(x,y,r):
    return np.hypot(X-x,Y-y)-r

def bevel(d,base=145,depth=2.3):
    metal(d,base+42*np.cos((X+Y*.42)/15)+25*np.sin(Y/14),depth)

def black(d,depth=2):
    metal(d,38+20*np.cos((X+Y*.38)/19),depth,.43)

def faceplate(w,h,r=10):
    start(w,h)
    bevel(rect(1,1,w-1,h-1,r),127)
    black(rect(4,4,w-4,h-4,r-2))
    shine(rect(6,6,w-6,h-6,r-3),[(0,'616472'),(.45,'292c35'),(.46,'171921'),(1,'464851')],(X+Y)/(w+h),.84)

def window(w,h):
    faceplate(w,h)
    for i in range(3):paint(disc(11+i*6,11,1.65),'dee3ec')
    paint(rect(6,16,w-6,17,0),'878c96')

def capsule(x,y,u,v,r):
    x0=X-x
    y0=Y-y
    dx=u-x
    dy=v-y
    t=np.clip((x0*dx+y0*dy)/(dx*dx+dy*dy),0,1)
    return np.hypot(x0-t*dx,y0-t*dy)-r

# Lens-shaped eye surround with an independent moving iris.
start(108,74)
lens=abs(Y-37)-31*(1-((X-54)/51)**2)
bevel(lens,185,3.8)
black(lens+6,3)
emit('eye')
start(48,48)
metal(disc(24,24,23),94+58*np.sin(X/5),2)
black(disc(24,24,18))
paint(disc(24,24,11),'090b0f')
paint(disc(18,16,5),'eef0fc')
paint(disc(30,28,2),'c9cedd')
emit('iris')
start(45,45)
bevel(rect(1,1,44,44,9),143,3.2)
black(rect(4,3,41,40,7),3)
emit('keycap')
start(68,95)
bevel(rect(15,1,53,40,3),168)
for x in (24,44):paint(rect(x-4,9,x+4,16,1),'2c2e36')
bevel(rect(25,70,43,94,5),92)
for i in range(3):black(rect(21+i,71+i*5,47-i,77+i*5,2))
bevel(rect(5,26,63,76,8),100,4)
black(rect(8,28,60,72,6))
stroke([(34,64),(34,39),(30,43),(34,39),(38,43)],'f9faff',2.4)
stroke([(34,56),(24,49),(24,45)],'f9faff',2.4)
stroke([(34,51),(44,44),(44,40)],'f9faff',2.4)
paint(disc(24,44,3),'f6f7ff')
paint(rect(41,37,47,43,0),'f6f7ff')
paint(disc(34,63,3.5),'f6f7ff')
emit('usb')
start(66,98)
bevel(rect(1,1,65,97,10),140,4)
black(rect(5,4,61,92,7),3)
black(disc(33,28,13))
for j in range(3):paint(rect(14,62+7*j,52,65+7*j,1),'777e8d')
emit('tower')
window(94,71)
emit('window')
faceplate(55,96,11)
paint(rect(20,8,35,11,1.5),'151618')
paint(rect(21,85,34,87,1),'d5d8e2')
emit('phone')
# Brushed clamshell with recessed glass, hinge and tapered palm rest.
start(116,84)
bevel(rect(10,3,106,68,7),155,2.4)
black(rect(12,5,104,67,6))
shine(rect(15,9,101,63,3),[(0,'676b78'),(.44,'292c35'),(.45,'151721'),(1,'464851')],(X+Y)/166)
paint(disc(58,6.6,1.05),'9eacc9')
metal(rect(9,65,107,69,2),90)
w=48+(Y-68)*.83
bevel(np.maximum(abs(X-58)-w,abs(Y-72.5)-5),157,1.5)
dark=np.maximum(abs(X-58)-(w-9),abs(Y-71)-2.4)
paint(dark,'333741')
paint(rect(46,74,70,76.8,1),'999da6')
metal(rect(2,76.5,114,81.5,2.5),138+45*np.cos(X/14),2)
paint(rect(48,76,68,78.6,1.3),'60646e')
emit('laptop')
faceplate(96,66)
emit('panel')
start(104,27)
bevel(rect(1,1,103,26,8),139)
black(rect(6,6,98,21,5))
paint(disc(89,13,2.4),'f2f4ff')
emit('slot')

# Milled silver access tokens, key, avatar and keyhole.
start(92,100)
dx,dy=abs(X-46),Y
shield=np.maximum.reduce((dx-42+.045*dy,6+.32*dx-dy,dy-96+.014*dx**2+.32*dx))
bevel(shield,162,4)
black(shield+6,3)
shine(shield+9,[(0,'666b74'),(.49,'222531'),(.5,'16171c'),(1,'444852')],(X+Y)/176,.87)
emit('shield')
start(88,94)
bevel(disc(44,26,24),183,4)
shoulders=(np.hypot((X-44)/1.13,Y-87)-37)
bevel(np.maximum(shoulders,Y-90),151,4)
emit('person')
start(96,96)
d=abs(disc(65,30,21))-7
shaft=np.minimum.reduce((capsule(50,45,13,82,6),capsule(25,70,36,81,5),capsule(13,82,22,91,5)))
bevel(np.minimum(d,shaft),171,3.2)
emit('key')
start(104,76)
bevel(rect(2,3,102,73,11),144,3.8)
black(rect(6,44,98,69,6))
stroke([(7,10),(52,45),(97,10)],'343640',5)
stroke([(8,8),(52,42),(96,8)],'edefef',2)
emit('mail')
faceplate(99,57,11)
emit('passfield')
start(77,98)
for yy in (2,86):bevel(rect(3,yy,74,yy+10,5),168)
shape=np.maximum(abs(Y-49)-37,abs(X-38.5)-np.minimum(27,4+abs(Y-49)*.84))
bevel(shape,143)
black(shape+4)
emit('glass')
start(96,94)
black(rect(2,2,94,72,17),3)
bevel(rect(5,4,91,70,16),157)
bevel(np.maximum.reduce((18-X,X-44+(Y-60)*.78,Y-90,60-Y)),160)
bevel(rect(6,49,74,69,9),157)
emit('speech')
start(90,90)
bevel(disc(45,45,44),171,4)
black(disc(45,45,37))
emit('seal')
start(90,90)
bevel(rect(2,2,88,88,16),171,4)
black(rect(6,6,84,84,13))
emit('unit')
start(98,98)
theta=np.arctan2(Y-49,X-49)
delta=disc(49,49,38)-np.clip(np.cos(theta*10)*28+9,0,9)
bevel(np.maximum(delta,-disc(49,49,19)),149,3)
black(disc(49,49,19))
emit('gear')
start(96,92)
triangle=np.maximum.reduce((Y-84,abs(X-48)-Y*.54,9-Y))
bevel(triangle,163,3)
black(triangle+5)
emit('warning')

# File objects: a hinged folder, two-part trash bin, documents and media.
start(96,72)
bevel(np.minimum(rect(1,1,43,32,8),rect(1,11,95,71,8)),117)
black(rect(5,15,91,68,6))
emit('back')
start(100,58)
bevel(rect(1,1,99,57,8),152,3.8)
paint(rect(9,8,40,11,1),'f3f5ff',.85)
emit('front')
start(78,92)
paper=np.maximum(rect(2,2,76,90,7),X-Y-53)
bevel(paper,181)
flap=np.maximum.reduce((54-X,Y-25,X-Y-53))
bevel(flap,103)
emit('page')
start(84,84)
bevel(rect(1,1,83,83,9),152,3)
black(rect(6,6,78,78,6))
paint(disc(27,26,8),'d7dbe4')
mountains=np.maximum.reduce((np.minimum(abs(X-30)-.86*(Y-41),abs(X-56)-.73*(Y-31)),Y-69,12-X,X-72))
bevel(mountains,135)
emit('picture')
start(76,84)
metal(np.maximum(abs(X-38)-35+Y*.066,abs(Y-42)-39),145+70*np.cos((X-15)/12),3.7)
for j in (20,38,56):black(rect(j-3,17,j+3,68,3))
emit('bin')
start(88,25)
black(rect(29,1,59,16,4))
bevel(rect(2,10,86,23,5),157)
emit('lid')
start(83,83)
u=(X-Y+78)*.707
v=(X+Y-83)*.707
tip=np.maximum(abs(v)-np.minimum(10,u*.50),u-99)
metal(tip,150+68*np.sin(v*.34),2)
paint(np.maximum(tip,abs(u-80)-3),'4d5160')
paint(np.maximum(tip,u-8),'e5e8ed')
emit('pencil')
start(84,52)
q=rect(2,2,82,50,24)
bevel(abs(q+5)-5,163)
emit('link')
start(96,96)
theta=np.arctan2(Y-48,X-48)
metal(disc(48,48,46),152+50*np.sin(4*theta)+30*np.sin(8*theta),3.4)
black(disc(48,48,16))
bevel(disc(48,48,12),128)
paint(disc(48,48,7),'0a0a0d')
emit('disc')
start(98,78)
bevel(np.maximum(rect(1,1,97,76,8),abs(X-49)-35-Y*.30),115,3.3)
black(rect(5,43,93,73,6))
paint(rect(13,56,30,60,2),'e8eaf0')
for i in range(4):paint(rect(59+i*7,53,62+i*7,63,1),'81858d')
emit('drive')
start(86,88)
bevel(rect(1,1,85,87,9),160)
black(rect(5,5,81,83,6))
bevel(disc(40,38,27),146)
black(disc(40,38,9))
stroke([(70,72),(50,47)],'181b21',9)
stroke([(70,72),(50,47)],'dde0ea',5)
emit('hdd')
start(96,34)
bevel(rect(1,1,95,33,7),151)
black(rect(5,5,91,29,5))
for i in range(4):paint(rect(15+6*i,12,17+6*i,22,1),'9fa6b6')
emit('server')

