"""TID LCD runtime. No display, device, session or network I/O on import."""
from functools import lru_cache
from PIL import Image,ImageFont
import lcd_style as style
from lcd_ink import pen,canvas,stroke,curve,shape
from lcd_style import WHITE,TOGGLE

@lru_cache(maxsize=32)
def face(size,bold=False):
    return ImageFont.truetype(style.FONT_BOLD if bold else style.FONT,size)

def surface():
    im=canvas()
    return im,pen(im)

def check_frame(im):
    if im.mode!='RGB' or im.size!=style.SIZE:
        raise ValueError('LCD frame format')
    return im

def action_surface(d,rect,*,fill=style.CONTROL,radius=style.CONTROL_RADIUS,
                   outline=None,width=style.FOCUS_WIDTH):
    d.rounded_rectangle(rect,radius,fill=fill,outline=outline,width=width)

def focus_border(d,rect,radius=style.CONTROL_RADIUS,tone=style.FOCUS):
    action_surface(d,rect,fill=None,radius=radius,outline=tone)

def bar_segment(d,rect,radius,fill):
    if rect[0]<rect[2]:d.rounded_rectangle(rect,radius,fill=fill)

def toolbar(d,box=style.TOOL_RIM):
    d.ellipse(box,fill=style.TOOL,outline=style.TOOL_EDGE)

def eased(t):
    return t*t*(3-2*t)


class PressMotion:
    """Draw from the unchanged button bounds. Never sleep or move a hit target."""
    def __init__(self,enabled=True):
        self.enabled=enabled
        self.clear()

    def clear(self):
        self.box=None
        self.depth=self.initial=self.start=self.goal=0.
        self.next=None

    def push(self,press,now,rows=()):
        self.clear()
        if not press or not self.enabled:return
        key,box,_=press
        # A Wi-Fi name and its info affordance belong to one visual row.
        self.box=next((whole for _,whole in rows if whole[1:4:2]==box[1:4:2]
                       and whole[0]<=box[0] and whole[2]>=box[2]),box)
        if key=='back':self.box=style.BACK_RIM
        self.start=self.next=now
        self.initial=.35
        self.goal=1.

    def read_timeout(self,now,maximum):
        if self.next is None:return maximum
        return max(0.,min(maximum,self.next-now))

    def track(self,gesture,event,now,rows=()):
        if event[0]=='down':
            self.push(gesture.press,now,rows)
        elif not gesture.press:
            self.release(now)

    def release(self,now):
        if self.box is None or not self.goal:return
        self.start=self.next=now
        self.initial=self.depth
        self.goal=0.

    def tick(self,now):
        if self.next is None or now<self.next:return False
        t=max(0.,min(1.,(now-self.start)/(.105 if self.goal else .14)))
        self.depth=self.initial+(self.goal-self.initial)*eased(t)
        self.next=now+style.FRAME if t<1 else None
        if not self.depth:self.clear()
        return True

    def paint(self,image):
        if not self.box or not self.depth:return image
        switch=_switch_at(image,self.box)
        if switch:
            x,y,on,dim=switch
            if not dim:_glass(image,x,y,on,self.depth,dim)
            return image
        x,y,r,b=self.box
        x,y,r,b=max(x,0),max(y,0),min(r+1,image.width),min(b+1,image.height)
        w,h=r-x,b-y
        if min(w,h)<16:return image
        dx=min(4,max(1,w*.017))*self.depth
        dy=min(2,max(1,h*.022))*self.depth
        grouped=(y,b-1) in image.info.get('row_bounds',())
        src=(_without_thumb(image) if grouped else image).crop((x,y,r,b))
        # Sample one pose. A crossfade with the original gives moving glyphs
        # two outlines. Leave black corners and white strokes unchanged.
        lut=[v+round(min(24,v*.9,(255-v)*.12)*self.depth) for v in range(256)]
        sx,sy=w/(w-2*dx),h/(h-2*dy)
        effect=src.point(lut*3).transform((w,h),Image.Transform.AFFINE,
            (sx,0,-dx*sx,0,sy,-dy*sy),Image.Resampling.BICUBIC,fillcolor=style.CANVAS)
        if grouped:
            # Keep the continuous group surface and the scroll indicator fixed.
            l,top=round(dx),round(dy)
            right=min(w-l,image.info['thumb'][0]-x) if 'thumb' in image.info else w-l
            layer=effect.crop((l,top,right,h-top))
            image.paste(layer,(x+l,y+top),_corner_mask(layer.size,9))
        else:
            image.paste(effect,(x,y))
        return image

def next_tick(now,hz):
    return (int(now*hz)+1)/hz+.0001

def frame_delay(cost,fading):
    # Include the write to the panel, and leave time for input and services.
    return max(style.FRAME,cost*1.2)

def label(d,face,x,y,value,width,size=style.BODY,bold=False,tone=WHITE,align='l',tail=False):
    s,f=style.fit(face,value,width,size,bold,tail)
    d.text((x,y-1),s,anchor=align+'m',font=f,fill=tone)

# Visual bounds are smaller than the forgiving hit boxes on the touch screen.
# Shared by the list header, Wi-Fi, device dialogs and the encoder controller.
@lru_cache(maxsize=24)
def _focus_mask(w,h,radius):
    scale=4
    mask=Image.new('L',(w*scale,h*scale))
    d=pen(mask)
    d.rounded_rectangle((1,1,w*scale-2,h*scale-2),radius*scale,
                        outline=255,width=style.FOCUS_WIDTH*scale)
    return mask.resize((w,h),Image.Resampling.LANCZOS)
def rim(im,box,radius,tone=WHITE):
    x,y,r,b=box
    if not (0<=x<r<im.width and 0<=y<b<im.height):return
    mask=_focus_mask(r-x+1,b-y+1,radius)
    im.paste(tone,(x,y,r+1,b+1),mask)
def switch_rim(im,x,y):
    # The knob itself is white. Keep two dark pixels between it and the encoder cue.
    rim(im,(x-29,y-17,x+28,y+16),17)

# A row may expose several tap regions. The dial always opens its details.
# Only explicit inline actions are grouped. Header tools, decisions, keys
# and unrelated controls that happen to line up remain independent.
INLINE_ACTIONS={'net':('info','info'), 'profile':('scope','profile')}

def dial_targets(buttons):
    targets=[]
    for key,box in buttons:
        if targets and isinstance(key,tuple) and len(key)==2:
            main,rect=targets[-1]
            if isinstance(main,tuple) and len(main)==2 and main[0] in INLINE_ACTIONS:
                side,action=INLINE_ACTIONS[main[0]]
                if (key==(side,main[1]) and rect[1::2]==box[1::2] and rect[2]<box[0]):
                    targets[-1]=((action,main[1]),(rect[0],rect[1],box[2],rect[3]))
                    continue
        targets.append((key,box))
    return targets

def dial_id(key):
    # A rescan may change the signal strength while a card is open.
    if isinstance(key,tuple) and len(key)==2 and key[0]=='info':
        return 'info',getattr(key[1],'raw',key[1])
    return key

def _row_rim(im,key,rect):
    x,y,r,b=rect
    right=style.GUTTER if im.info.get('scrollbar') else 315
    if isinstance(key,tuple) and key[0] in ('net','info','profile','scope'):
        return (4,y+1,right,b-1)
    return (max(4,x+1),y+1,min(right,r-1),b-1)

def list_focus(im,buttons,index,tool=False):
    if index is None or not 0<=index<len(buttons):return
    key,rect=buttons[index]
    if key=='back':rim(im,style.BACK_RIM,18)
    elif key=='power' and rect==TOGGLE:switch_rim(im,288,20)
    elif isinstance(key,str) and key in style.HEADER_ACTIONS:
        rim(im,style.HEADER_ACTIONS[key][1],18)
    elif tool and index==1:rim(im,style.TOOL_RIM,18)
    elif key=='join':
        x,y,r,b=rect
        rim(im,(x+2,y+2,r-2,b-2),13,'#63636a')
    else:rim(im,_row_rim(im,key,rect),12)
def action_button(ui,d,rect,title,primary=False,danger=False,focus=False,enabled=True):
    """Primary, secondary and destructive actions use the same inset and label fitter."""
    x,y,r,b=rect
    active=primary and enabled
    fg=style.DISABLED if not enabled else style.CANVAS if active else style.DANGER if danger else 'white'
    border=style.FOCUS if focus and not active else None
    action_surface(d,rect,fill=style.PRIMARY if active else style.CONTROL,outline=border)
    if focus and active:
        focus_border(d,(x+2,y+2,r-2,b-2),style.CONTROL_RADIUS-2,style.FOCUS_DARK)
    text,font=style.fit(ui.face,' '.join(str(title).split()),r-x-10,
                        style.VALUE if enabled else style.NOTE,True,minimum=12)
    d.text(((x+r)//2,(y+b)//2-1),text,font=font,fill=fg,anchor='mm')

def control_focus(im,d,rect):
    x,y,r,b=rect
    light=min(im.getpixel((min(r,x+14),min(b,y+7)))[:3])>200
    focus_border(d,(x+2,y+2,r-2,b-2),style.CONTROL_RADIUS-2 if light else style.CONTROL_RADIUS,
                 style.FOCUS_DARK if light else style.FOCUS)



class Menu:
    """One view + navigation model for ordinary, live and custom painted lists."""
    __slots__=('title','count','limit','pos','head','tool','focus','resume','position',
               'base','taps','stops','painted')

    def __init__(self,title,count,compact,tool,position):
        self.title,self.count,self.tool,self.position=title,count,tool,position
        self.limit=max(0,count-(style.PER_PAGE if compact else style.DETAIL_COUNT))
        self.head=1+(len(tool) if isinstance(tool,list) else int(bool(tool)))
        self.pos=max(0,min(self.limit,position.get(title,0))) if position is not None else 0
        self.resume=position.pop(('wheel',title),None) if position is not None else None
        self.focus=self.painted=None

    def invalidate(self):
        self.painted=None

    def draw(self,render,ui,rows,empty,compact):
        if self.painted!=self.pos:
            base,taps=render(ui,self.title,rows,self.pos,self.tool,empty,None,compact)
            self.base=check_frame(base)
            self.base.info['title_end']=min((x for key,(x,y,r,b) in taps
                         if y<_H and x>=45 and key!='back'),default=_W)
            self.taps=taps
            self.stops=dial_targets(taps)
            if not self.stops:raise ValueError('LCD menu needs an exit')
            if self.resume is not None:
                self.focus=next((i for i,(k,_) in enumerate(self.stops)
                          if i>=self.head and dial_id(k)==dial_id(self.resume)),None)
                self.resume=None
            if self.focus is not None and self.focus>=len(self.stops):self.focus=None
            self.painted=self.pos
        if self.position is not None:self.position[self.title]=self.pos
        im=self.base.copy()
        list_focus(im,self.stops,self.focus,bool(self.tool))
        if self.focus is not None:
            key,rect=self.stops[self.focus]
            if rect[1]>=_H and key!='join':
                # The unadorned page is already cached, never store its actions.
                im.info['dial_overlay']=(self.base,_row_rim(im,key,rect))
        return im

    def scroll(self,step):
        self.pos=max(0,min(self.limit,self.pos+step))

    def turn(self,step):
        if self.focus is None:self.focus=self.head if self.count else 0
        elif step==1 and self.focus==len(self.stops)-1 and self.pos<self.limit:self.scroll(1)
        elif step==-1 and self.focus==self.head and self.pos:self.scroll(-1)
        else:self.focus=(self.focus+step)%len(self.stops)

    def select(self,nav):
        if self.focus is None:
            nav.index=self.head if self.count else 0
            return nav.turn('click',self.stops)
        key=self.stops[self.focus][0]
        if self.position is not None and self.focus>=self.head:
            self.position[('wheel',self.title)]=key
        return key

# One clock for glyphs, transitions and pauses. The input loop owns scheduling.
CONTINUOUS={'mouse','keys','view','stream','busy','up','down','wait',
            'guest','request','unlock','shot','terminal','power','on','click',
            'network','settings','monitor','hid_config','screen','in','deny'}
CONTINUOUS.update(('copy','paste','cut','find','select_all','shortcut','sequence'))

PERIOD={'mouse':1.72,'keys':1.45,'view':2.65,'stream':1.9,'up':1.36,'down':1.36,
        'power':2.3,'network':2.2,'click':1.48,'shot':1.95}
PERIOD.update(copy=1.84,paste=2.1,cut=1.6,find=2.35,select_all=2.25,shortcut=1.65,sequence=2.08)
def cycle(glyph,code,t,kind,size):
    t=max(0.,t)
    if code in CONTINUOUS:
        # A camera shutter and click rest between cycles.
        period=PERIOD.get(code,2.)
        pos=min(1.,(t%period)/(period-(.42 if code=='shot' else .28 if code=='click' else 0)))
        steps=round(period*style.MAX_FPS)
        return glyph(code,round(steps*pos)*style.PHASES/steps%style.PHASES,kind,size)
    play=1.36 if code in ('open','out','shutdown','reset','force','off') else 1.16
    phase=t%(play+.64)
    if phase<play:
        steps=round(play*style.MAX_FPS)
        return glyph(code,min(style.PHASES-1,round(steps*phase/play)*style.PHASES/steps),kind,size)
    end=glyph(code,style.PHASES-1,kind,size)
    if phase<=play+.32:return end
    mix=(phase-play-.32)/.32
    mix=eased(mix)
    if code in ('undo','redo'):
        return glyph(code,round(26*(1-mix),2),kind,size)
    return Image.blend(end,glyph(code,0,kind,size),mix)


# Passive menu effects. Only the current route names and a single previous
# ordinary screen survive navigation. No callbacks, commands or editor buffers.
_HOME=('launcher',)
_H=style.HEADER_END
_W,_HEIGHT=style.SIZE
_FADE=style.FRAME

def _curve(t):
    return 1-(1-max(0.,min(1.,t)))**3

@lru_cache(maxsize=12)
def _corner_mask(size,radius):
    from tid_ui import _smooth_rect
    return _smooth_rect(*size,radius)

def slide(source,target,progress,reverse=False):
    """The child moves a screen width, its parent recedes by a quarter."""
    if progress<=0:return source
    if progress>=1:return target
    parent,child=(target,source) if reverse else (source,target)
    p=1-_curve(progress) if reverse else _curve(progress)
    edge=round(_W*(1-p))
    out=canvas()
    shift=round(.26*_W*p)
    if edge:
        behind=parent.crop((shift,0,edge+shift,_HEIGHT))
        out.paste(Image.blend(behind,Image.new('RGB',behind.size),.32*p),(0,0))
        for i in range(1,min(11,edge)+1):
            box=(edge-i,0,edge-i+1,_HEIGHT)
            band=out.crop(box)
            out.paste(Image.blend(band,Image.new('RGB',band.size),.32*(1-i/11)**2),box)
    out.paste(child,(edge,0),_corner_mask(style.SIZE,13) if 12<edge<_W-12 else None)
    if parent.info.get('back_disc') and child.info.get('back_disc'):
        # A toolbar belongs to the viewport. Only its title moves. Never cut
        # through a title at the edge of a sliding child or draw two Back discs.
        head=(0,0,_W,_H)
        phase=progress*(2.-progress)
        t=1-phase if reverse else phase
        left,right=parent.crop(head),child.crop(head)
        strip=Image.blend(left,right,t)
        if left.tobytes()!=right.tobytes():
            page=parent if t<.5 else child
            end=page.info.get('title_end',_W)
            title=page.crop((45,0,end,_H))
            # Keep all glyphs inside the title's slot on the solid toolbar.
            ink=title.convert('L').point(lambda v:255 if v>95 else 0).getbbox()
            distance=2*min(t,1.-t)
            margin=(ink[0] if t<.5 else title.width-ink[2]) if ink else 0
            dx=round(min(20,max(0,margin-4))*distance)*(-1 if t<.5 else 1)
            opacity=1.-.63*eased(distance*distance)
            band=Image.new('RGB',title.size)
            band.paste(title,(dx,0))
            band=Image.blend(Image.new('RGB',title.size),band,opacity)
            # Each toolbar owns its own trailing action area. A shorter toolbar
            # must never expose the other view's longer title underneath it.
            strip.paste(band,(45,0))
            if end<_W:
                tools=page.crop((end,0,_W,_H))
                if parent.info.get('title_end',_W)!=child.info.get('title_end',_W):
                    tools=Image.blend(Image.new('RGB',tools.size),tools,1-eased(distance))
                strip.paste(tools,(end,0))
        out.paste(strip,(0,0))
    return out

def scroll_thumb(image,x,y,height,tone):
    # Keep only the clean three-pixel rail. The moving list never carries a thumb.
    image.info['scrollbar']=True
    image.info['thumb']=(x,y,height,tone,image.crop((x,y,x+3,y+height)).tobytes())
    pen(image).bitmap((x,y),_corner_mask((3,height),1),fill=tone)

def _without_thumb(image):
    if 'thumb' not in image.info:return image
    x,y,h,_,under=image.info['thumb']
    clean=image.copy()
    clean.paste(Image.frombytes('RGB',(3,h),under),(x,y))
    return clean

def _row_slice(frame,bounds):
    from PIL import ImageChops
    top,end=bounds
    row=frame.crop((style.GROUP_LEFT,top,style.GROUP_RIGHT+1,end+1))
    # Restore the flat background under old corners. Clip once, after scrolling.
    r=style.GROUP_RADIUS
    patch=Image.new('RGB',(r,r),style.GROUP)
    for x in (0,row.width-r):
        for y in (0,row.height-r):
            box=(x,y,x+r,y+r)
            row.paste(ImageChops.lighter(row.crop(box),patch),box)
    row.paste(style.GROUP,(0,0,row.width,1))
    return row

@lru_cache(maxsize=2)
def _lip(width,bottom):
    # A six-pixel edge under the toolbar. No per-row opacity changes.
    mask=Image.new('L',(1,6))
    mask.putdata((206,155,100,51,17,3))
    if bottom:mask=mask.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return mask.resize((width,6),Image.Resampling.NEAREST)

def _moving_rows(out,a,b,shift,t):
    left=style.GROUP_LEFT
    width=style.GROUP_RIGHT+1-left
    old,new=a.info['row_bounds'],b.info['row_bounds']
    top=old[0][0]
    stop=round(old[-1][1]+(new[-1][1]-old[-1][1])*t)+1
    # Match shared rows by index and move their native pixels. The names,
    # backgrounds and separators travel together, including at the edges.
    head=old[shift][0]-new[0][0]
    tail=old[-1][1]-new[-1-shift][1]
    track=Image.new('RGB',(width,stop-_H))
    groups=[]
    for i in range(len(old)+shift):
        j=i-shift
        before=old[i] if i<len(old) else tuple(v+tail for v in new[j])
        after=new[j] if j>=0 else tuple(v-head for v in old[i])
        start,end=(round(x+(y-x)*t)-_H for x,y in zip(before,after))
        frame,bounds,k=(a,old,i) if j<0 else (b,new,j)
        if groups and groups[-1][1]==start:
            groups[-1][1]=end+1
            divider=True
        else:
            groups.append([start,end+1])
            divider=False
        if end<0 or start>=track.height:continue
        row=_row_slice(frame,bounds[k])
        size=end-start+1
        sy=(size-row.height)//2
        track.paste(style.GROUP,(0,start,width,end+1))
        track.paste(row.crop((0,max(0,-sy),width,min(row.height,size-sy))),(0,start+max(0,sy)))
        if divider:
            pen(track).line((frame.info.get('rule_left',17)-left,start,305-left,start),fill=style.RULE)
    content=Image.new('RGB',track.size)
    caption=top-_H
    for start,end in groups:
        y0,y1=max(0,start),min(end,track.height)
        if y0>=y1:continue
        if len(groups)==1:
            # One fixed viewport, no old rounded corners in the middle.
            y0=caption
            mask=_corner_mask((width,y1-y0),style.GROUP_RADIUS)
        else:
            # Clip a full group instead of rounding its visible fragment.
            mask=_corner_mask((width,end-start),style.GROUP_RADIUS)
            mask=mask.crop((0,y0-start,width,y1-start))
        content.paste(track.crop((0,y0,width,y1)),(0,y0),mask)
    origin=0
    if caption:
        # Pin the heading only while its section continues. The last row
        # carries it off screen, keeping an entire row between the headings.
        if len(groups)>1:
            incoming=groups[1][0]-caption
            if old[1][0]>old[0][1]+1:
                origin=groups[0][0]-caption
            next_y=new[1][0] if new[1][0]>new[0][1]+1 else top
            text=b.crop((left,next_y-caption,left+width,next_y))
            content.paste(text,(0,incoming))
        content.paste(a.crop((left,_H,left+width,top)),(0,origin))
    strength=min(1.,t*8,(1.-t)*8)
    for y,bottom in ((caption if origin==0 else 0,False),(track.height-6,True)):
        box=(0,y,width,y+6)
        edge=content.crop(box)
        shade=Image.blend(edge,Image.new('RGB',edge.size),strength)
        content.paste(shade,box,_lip(width,bottom))
    out.paste(style.CANVAS,(left,_H,left+width,_HEIGHT))
    out.paste(content,(left,_H))

def _scroll(old,image,progress,step,first,last):
    if progress<=0:return old
    if progress>=1:return image
    p=_curve(progress)
    a,b=(old,image) if step>0 else (image,old)
    t=p if step>0 else 1-p
    if t<=0:return a
    if t>=1:return b
    # Never scroll the encoder outline with either set of labels.
    a,rect_a=a.info.get('dial_overlay',(a,None))
    b,rect_b=b.info.get('dial_overlay',(b,None))
    a,b=_without_thumb(a),_without_thumb(b)
    bounds=a.info.get('row_bounds',())
    other=b.info.get('row_bounds',())
    shift=abs(last-first)
    out=image.copy()
    # The opaque toolbar stays exactly as painted by the destination page.
    if 0<shift<len(bounds)==len(other) and bounds[0][0]==other[0][0]:
        _moving_rows(out,a,b,shift,t)
    else:
        # A scan can replace the list. Keep a complete page visible.
        area=(0,_H,_W,_HEIGHT)
        out.paste((a if t<.5 else b).crop(area),area)
    if 'thumb' in a.info and 'thumb' in b.info:
        x,y,h,tone,_=a.info['thumb']
        x1,y1,h1,_,_=b.info['thumb']
        scroll_thumb(out,round(x+(x1-x)*t),round(y+(y1-y)*t),round(h+(h1-h)*t),tone)
    if rect_a and rect_b:
        # A single closed outline stays in its slot. Dim it uniformly
        # while labels pass through, then light it back up on alignment.
        x,y,r,end=(round(i+(j-i)*t) for i,j in zip(rect_a,rect_b))
        mask=_focus_mask(r-x+1,end-y+1,12)
        strength=1.-.88*eased(min(1.,min(t,1.-t)*5))
        mask=mask.point(lambda z:round(z*strength))
        out.paste(WHITE,(x,y,r+1,end+1),mask)
    return out

@lru_cache(maxsize=64)
def _lens(value,pressure,dim):
    """Supersampled 50×26 switch with a softly refracting, expanding thumb."""
    from PIL import ImageDraw
    t=value/32
    force=pressure/12
    s=4
    track=Image.new('RGBA',(60*s,34*s))
    draw=ImageDraw.Draw(track)
    def rect(box,r,fill,border=None,width=1):
        draw.rounded_rectangle(tuple(round(v*s) for v in box),round(r*s),
                               fill=fill,outline=border,width=max(1,round(width*s)))
    def blend(a,b,t):return tuple(round(x+(y-x)*t) for x,y in zip(a,b))
    tone=blend((72,72,77),(47,206,92),t)
    rect((5,4,55,30),13,tone,blend(tone,(245,250,255),.11),.6)
    if t<.42:draw.ellipse((45*s,14*s,51*s,20*s),outline=blend(tone,(234,235,240),.60),width=4)
    if t>.58:rect((14,13,15,21),.5,blend(tone,(255,255,255),.75))
    cx=18+24*t
    rw=11.2+5*force
    rh=11.2+3.1*force
    box=(cx-rw,17-rh,cx+rw,17+rh)
    # A translucent expanded lens on touch, a solid high-contrast thumb at rest.
    layer=Image.new('RGBA',track.size)
    draw=ImageDraw.Draw(layer)
    rect(box,rh,(246,249,255,round(252-184*force)),(255,255,255,round(255-80*force)),.85)
    if force:
        # A rounded highlight, clipped to the inner lens.
        for i in range(1,17):
            inset=i/16
            width=(rw-1.6)*(1-inset**2)**.5
            y=17-(rh-1.6)*inset
            draw.line(((cx-width)*s,y*s,(cx+width)*s,y*s),
                      fill=(240,249,255,round(252-184*force+84*inset**2*force)),width=4)
        draw.arc(tuple(round(v*s) for v in (box[0]+1,box[1]+1,box[2]-1,box[3]-1)),
                 208,306,fill=(255,255,255,round(240*force)),width=4)
        draw.arc(tuple(round(v*s) for v in (box[0]+1,box[1]+1,box[2]-1,box[3]-1)),
                 38,127,fill=(245,255,255,round(158*force)),width=3)
    track=Image.alpha_composite(track,layer)
    if dim:
        track.putalpha(track.getchannel('A').point(lambda a:round(a*.55)))
    return track.resize((60,34),Image.Resampling.LANCZOS)

def _glass(im,x,y,t,depth,dim):
    icon=_lens(round(t*32),round(depth*12),dim)
    # Clear the previously painted track without disturbing the row or focus.
    colour=im.getpixel((x-26,y))
    im.paste(colour,(x-25,y-13,x+25,y+13))
    im.paste(icon,(x-30,y-17),icon)

def _switch_at(im,box):
    if box:
        for x,y,on,dim in im.info.get('switches',()):
            if box[0]<=x<=box[2] and box[1]<=y<=box[3]:
                return x,y,on,dim

class CompactSwitch:
    """Local unsaved switches in the permissions editors. No page snapshots."""
    def __init__(self,enabled=True):
        self.enabled=enabled
        self.changes={}
        self.values={}
        self.next=None
    def due(self,now):
        return self.next is not None and now>=self.next
    def delay(self,now,limit):
        return limit if self.next is None else min(limit,max(0.,self.next-now))
    def paint(self,im,now,held=None):
        if not self.enabled:return im
        self.next=None
        values={}
        pending={}
        for key,x,y,on in im.info.pop('compact_switches',()):
            values[key]=on
            prev=self.values.get(key,on)
            if prev!=on:self.changes[key]=(prev,now)
            if key in self.changes:
                before,started=self.changes[key]
                p=min(1.,max(0.,(now-started)/.22))
                if p>=1:continue
                pending[key]=(before,started)
                self.next=now+style.FRAME
                t=before+(on-before)*eased(p)
                level=1-eased(p)
            elif key==held:
                t,level=on,1.
            else:continue
            glyph=_lens(round(t*32),round(level*12),False).resize((41,24),Image.Resampling.LANCZOS)
            im.paste(im.getpixel((x-1,y+10)),(x,y,x+36,y+22))
            im.paste(glyph,(x-2,y-1),glyph)
        self.values=values
        self.changes=pending
        return im

class Reveal:
    """A short entry for transient views, with no retained images or history."""
    def __init__(self,now,length,enabled):
        self.start,self.length=now,length
        self.next=now if enabled else None
    def due(self,now):
        return self.next is not None and now>=self.next
    def delay(self,now,limit):
        return limit if self.next is None else min(limit,max(0.,self.next-now))
    def paint(self,im,now):
        if self.next is None:return im
        p=(now-self.start)/self.length
        if p>=1.-1e-8:
            self.next=None
            return im
        self.next=min(self.start+self.length,now+style.FRAME)
        a=_curve(p)
        out=canvas()
        out.paste(im,(0,round(10*(1-a))))
        return Image.blend(canvas(),out,.65+.35*a)

class Navigation:
    """One per physical controller. Stack entries identify existing list loops."""
    def __init__(self):
        self.clear()
    def clear(self):
        self.stack=[]
        self.target=None
        self.sheet=None
        self.last=self.source=self.effect=self.next=None
        self.pos=0
        self.switches={}
        self.enabled=True
        self.blocked=False

    def go(self,token,title,enabled=True):
        # A jump unwinds using the caller's existing Back branch. It cannot
        # replay menu commands or navigate into an arbitrary screen.
        index=next((i for i,(k,_) in enumerate(self.stack) if k==token),None)
        if self.target is not None:
            if token==self.target or index is None:
                self.target=None
            else:
                dest=next((i for i,(k,_) in enumerate(self.stack) if k==self.target),None)
                if dest is not None and index>dest:return False
                self.target=None
        changed=bool(self.stack and self.stack[-1][0]!=token)
        reverse=index is not None
        if reverse:self.stack[index:]=[]
        self.stack.append((token,str(title)))
        self.stack=self.stack[-16:]
        self.enabled=enabled
        self.blocked=False
        self.next=self.effect=self.source=None
        if not (changed and reverse and enabled):self.sheet=None
        if changed:
            if enabled and self.last is not None:
                self.effect=('back' if reverse else 'push',)
                self.source=self.last
            self.switches={}
            self.pos=None
        return True

    def parents(self):
        return list(reversed(self.stack[:-1]))

    def jump(self,key):
        if not any(k==key for k,_ in self.parents()):return False
        self.target=key
        return True

    def stop(self):
        self.source=self.effect=self.next=None
        self.sheet=None
        self.blocked=False

    def delay(self,now,limit):
        return limit if self.next is None else min(limit,max(0.,self.next-now))

    def paint(self,image,now,pos=0,step=style.ROW):
        values={(x,y):(on,dim) for x,y,on,dim in image.info.get('switches',())}
        if self.enabled and self.last is not None and self.pos is not None:
            if pos!=self.pos:
                self.effect=('scroll',step*(pos-self.pos),self.pos,pos)
                self.source=self.last
                self.next=None
            elif self.switches!=values:
                changed=[(x,y,old[0],on,dim) for (x,y),(on,dim) in values.items()
                         if (old:=self.switches.get((x,y))) and old[0]!=on]
                if changed:
                    self.effect=('switch',changed)
                    self.source=self.last
                    self.next=None
        self.switches=values
        self.pos=pos
        self.last=image
        if not self.effect:return image
        kind,*args=self.effect
        if self.next is None:self.start=now
        duration={'push':.265,'back':.235,'scroll':.185,'switch':.22}[kind]
        p=max(0.,(now-self.start)/duration)
        if p>=1.-1e-8:
            self.stop()
            return image
        self.next=min(self.start+duration,now+_FADE)
        self.blocked=kind!='switch' and p<.72
        if kind=='scroll':return _scroll(self.source,image,p,*args)
        if kind=='switch':
            out=image.copy()
            for x,y,old,new,dim in args[0]:
                _glass(out,x,y,old+(new-old)*eased(p),1-eased(p),dim)
            return out
        result=slide(self.source,image,p,kind=='back')
        if self.sheet is not None:
            layer,panel,level=self.sheet
            result=BackMenu.compose(result,layer,panel,level*(1-eased(min(1.,p*1.65))))
        return result

def navigation(nav):
    flow=getattr(nav,'navigation',None)
    if not isinstance(flow,Navigation):
        flow=Navigation()
        nav.navigation=flow
    return flow

@lru_cache(maxsize=1)
def _parent_chevron():
    """45 degree legs, round joins and exact vertical symmetry on the small LCD."""
    from PIL import ImageDraw
    scale=12
    mask=Image.new('L',(17*scale,19*scale))
    draw=ImageDraw.Draw(mask)
    # A single closed path has no join seam. Each leg runs six logical pixels.
    points=[(11.25,3.5),(5.25,9.5),(11.25,15.5)]
    x,y=points[1]
    r=14
    half=r*2**.5/scale
    m=half/2
    path=[(11.25-m,3.5-m),(x-half,y),(11.25-m,15.5+m),
          (11.25+m,15.5-m),(x+half,y),(11.25+m,3.5+m)]
    draw.polygon([(round(a*scale),round(b*scale)) for a,b in path],fill=255)
    for a,b in points[::2]:
        x,y=round(a*scale),round(b*scale)
        draw.ellipse((x-r,y-r,x+r-1,y+r-1),fill=255)
    arrow=mask.resize((17,19),Image.Resampling.LANCZOS)
    arrow.paste(arrow.crop((0,0,17,9)).transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,10))
    return arrow

@lru_cache(maxsize=2)
def _sheet_corner(inset):
    from PIL import ImageDraw
    # Supersample a single corner. Mirror exactly, including the subpixel rim.
    mask=Image.new('L',(48*12,48*12))
    ImageDraw.Draw(mask).rounded_rectangle((inset,inset,575-inset,575-inset),21*12-inset,fill=255)
    return mask.resize((48,48),Image.Resampling.LANCZOS).crop((0,0,24,24))

@lru_cache(maxsize=12)
def _sheet_masks(w,h):
    def build(inset):
        if min(w,h)<48:
            # The first frames still have the diameter of the Back button.
            from PIL import ImageDraw
            mask=Image.new('L',(w*8,h*8))
            pad=round(inset*8/12)
            ImageDraw.Draw(mask).rounded_rectangle((pad,pad,w*8-1-pad,h*8-1-pad),
                                                  min(21*8,min(w,h)*4)-pad,fill=255)
            return mask.resize((w,h),Image.Resampling.LANCZOS)
        tile=_sheet_corner(inset)
        mask=Image.new('L',(w,h),255)
        if inset:
            mask.paste(tile.crop((23,0,24,24)).resize((w,24)),(0,0))
            mask.paste(mask.crop((0,0,w,24)).transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,h-24))
            mask.paste(tile.crop((0,23,24,24)).resize((24,h)),(0,0))
            mask.paste(mask.crop((0,0,24,h)).transpose(Image.Transpose.FLIP_LEFT_RIGHT),(w-24,0))
        pair=tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        mask.paste(tile,(0,0))
        mask.paste(pair,(w-24,0))
        mask.paste(tile.transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,h-24))
        mask.paste(pair.transpose(Image.Transpose.FLIP_TOP_BOTTOM),(w-24,h-24))
        return mask
    return build(0),build(10)

class BackMenu:
    """Hold Back to pick an already open ancestor. Releasing never selects."""
    hold=.52
    duration=.205
    left,top,right,base=style.BACK_RIM
    width=258
    def __init__(self,flow):
        self.flow=flow
        self.down=self.next=self.start=self.end=None
        self.level=0.
        self.offset=0
        self.focus=self.hit=None
        self.captured=False
        self.parents=flow.parents()
        self.layer=self.panel=self.key=None
        self.rows=min(3,len(self.parents))
        self.bottom=self.top+1+self.rows*48
    @property
    def visible(self):
        return self.start is not None
    def delay(self,now,limit):
        return limit if self.next is None else min(limit,max(0.,self.next-now))
    def tick(self,now):
        if self.next is None or now<self.next:return False
        if self.down is not None:
            self.down=None
            self.start=now
        if not self.visible:return False
        if self.end is not None:
            p=(now-self.end)/self.duration
            if p>=1:
                self.__init__(self.flow)
                return True
            self.level=self.fade*(1-eased(max(0.,p)))
        else:
            p=min(1.,(now-self.start)/self.duration)
            self.level=_curve(p)*eased(min(1.,p*4))
        self.next=now+_FADE if p<1. else None
        return True
    def close(self,now):
        self.fade=self.level
        self.end=self.next=now
    def turn(self,turn,now):
        if not self.visible:
            self.down=self.next=None
            return
        if self.end is not None or self.captured:return
        if turn=='click':
            if self.focus is not None:return self.select(self.focus)
            self.close(now)
        else:
            self.focus=0 if self.focus is None else (self.focus+turn)%len(self.parents)
            self.offset=max(self.focus-self.rows+1,min(self.focus,self.offset))
    def select(self,index):
        if 0<=index<len(self.parents) and self.flow.jump(self.parents[index][0]):
            return 'back'
    def row(self,x,y):
        if self.left<=x<self.left+self.width and self.top<y<self.bottom:
            return self.offset+(y-self.top-1)//48
    def event(self,e,now,armed):
        kind,x,y,stamp=e
        fresh=armed<=stamp<=now+.05 and now-stamp<=.85
        if not self.visible:
            if self.down is not None:
                if fresh and stamp>=self.next and kind=='up':
                    self.tick(now)
                elif kind!='move' or not fresh or not (0<=x<=50 and 0<=y<=39):
                    self.down=self.next=None
                    self.captured=False
            if not self.visible:
                if self.parents and kind=='down' and fresh and 0<=x<=50 and 0<=y<=39:
                    self.down=stamp
                    self.next=stamp+self.hold
                    self.captured=True
                return False,None
        if self.captured:
            if kind in ('up','cancel'):self.captured=False
            return True,None
        if self.end is not None or not fresh or kind=='cancel':
            self.hit=self.focus=None
            return True,None
        if kind=='down':
            self.hit=(self.row(x,y),x,y)
            self.focus=self.hit[0]
        elif kind=='up' and self.hit is not None:
            index,px,py=self.hit
            self.hit=self.focus=None
            if abs(py-y)>20:
                self.offset=max(0,min(len(self.parents)-self.rows,self.offset+(1 if py>y else -1)))
            elif abs(px-x)<24 and index==self.row(x,y):
                if index is None:self.close(now)
                else:return True,self.select(index)
        return True,None
    def content(self,face):
        w,h=self.width,self.rows*48+2
        panel=Image.new('RGB',(w,h),'#242427')
        glass=self.layer.crop((self.left,self.top,self.left+w,self.top+h))
        panel=Image.blend(panel,glass,.15)
        d=pen(panel)
        for i in range(self.rows):
            j=i+self.offset
            y=i*48+25
            if i and self.focus not in (j-1,j):d.line((42,y-24,242,y-24),fill='#404043')
            if j==self.focus:
                panel.paste('#454549',(5,y-20,253,y+20),_corner_mask((248,40),16))
            if i:d.bitmap((15,y-10),_parent_chevron(),fill='#ececef')
            label(d,face,42,y,self.parents[j][1],201,17,False,WHITE,'l',True)
        if self.rows<len(self.parents):
            scale=(h-24)/len(self.parents)
            y=12+round(self.offset*scale)
            d.rounded_rectangle((251,y,253,y+round(self.rows*scale)),1,fill='#949498')
        return panel
    @classmethod
    def compose(cls,im,layer,panel,p):
        # The button becomes the sheet. Its single chevron becomes the first
        # row's chevron. Keep text at native resolution throughout the reveal.
        if p<=0:return im
        result=Image.blend(im,layer,min(1.,p*6))
        size_x,size_y=cls.right-cls.left+1,cls.base-cls.top+1
        w=round(size_x+(panel.width-size_x)*(1-(1-p)**2))
        h=round(size_y+(panel.height-size_y)*p)
        body=panel.crop((0,0,w,h))
        if p<1.:
            # Reveal complete lines, even for long labels or a single parent.
            glass=Image.new('RGB',(w,h),'#232326')
            for i,y in enumerate(range(0,panel.height-2,48)):
                start=max(.76+i*.05,(y+39-size_y)/(panel.height-size_y))
                if p<=start:break
                area=(0,y,w,h if y+50==panel.height else min(h,y+48))
                alpha=eased(min(1.,(p-start)/(1.-start)))
                glass.paste(Image.blend(glass.crop(area),body.crop(area),alpha),area)
            body=glass
        pen(body).bitmap((round(10+5*p),round(9+6*p)),_parent_chevron(),fill='#ececef')
        outer,inner=_sheet_masks(w,h)
        tile=Image.new('RGB',(w,h),'#57575c')
        tile.paste(body,(0,0),inner)
        result.paste(tile,(cls.left,cls.top),outer)
        return result
    def paint(self,im,face):
        if not self.visible:return im
        from PIL import ImageFilter
        if self.layer is None:
            blurred=im.filter(ImageFilter.GaussianBlur(7))
            self.layer=Image.blend(blurred,canvas(),.38)
        if self.key!=(self.offset,self.focus):
            self.key=self.offset,self.focus
            self.panel=self.content(face)
        level=self.level if self.flow.enabled else 1.
        self.flow.sheet=(self.layer,self.panel,level)
        return self.compose(im,*self.flow.sheet)

class PassivePage:
    """Shared presentation, gestures and deadlines for passive LCD views."""
    def __init__(self,nav,token,title,enabled):
        self.flow=navigation(nav)
        self.skip=not self.flow.go(token,title,enabled)
        self.back=BackMenu(self.flow)
        self.press=PressMotion(enabled)
        self.block_touch=False
    def due(self,now):
        press=self.press.tick(now)
        overlay=self.back.tick(now)
        return press or overlay or self.flow.next is not None and now>=self.flow.next
    def delay(self,now,limit=.25):
        return self.press.read_timeout(now,self.back.delay(now,self.flow.delay(now,limit)))
    def paint(self,image,now,face,pos=0,step=style.ROW):
        # Do not let a transient overlay or a depressed control leak into history.
        scene=self.flow.paint(image,now,pos,step)
        if self.back.visible:
            self.press.clear()
            return self.back.paint(scene,face)
        if self.flow.effect is None:self.flow.sheet=None
        return self.press.paint(scene.copy()) if self.press.depth else scene
    def event(self,e,now,armed,gesture):
        if e[0]=='down':
            self.block_touch=self.flow.blocked
            if self.flow.next is not None:self.flow.stop()
        if self.block_touch:
            gesture.press=None
            if e[0] in ('up','cancel'):self.block_touch=False
            return True,None
        consume,action=self.back.event(e,now,armed)
        if consume:
            gesture.press=None
            self.press.clear()
        return consume,action
    def turn(self,turn,now):
        self.press.clear()
        consumed=self.back.visible
        return consumed,self.back.turn(turn,now)

class Dissolve:
    # Called by the panel's normal event loop. There is no timer thread or sleep.
    duration=style.CROSSFADE
    def __init__(self):
        self.last=self.source=None
        self.start=0

    def frame(self,new,now,change=None):
        if change is not None:
            self.source=self.last if change else None
            self.start=now
        if new.mode!='RGB':new=new.convert('RGB')
        if self.source is not None:
            t=.23+.77*max(0.,(now-self.start)/self.duration)
            if t>=1:self.source=None
            elif new.info.get('lcd_activity') or self.source.info.get('lcd_activity'):
                current=new
                new=Image.blend(Image.new('RGB',current.size),current,.76+.24*eased(t))
                new.info.update(current.info)
            else:new=Image.blend(self.source,new,eased(t))
        self.last=new
        return new



