"""One scrollable guest card, changes kept local until confirmed."""
import time
from touch_ui import BACK,SAVE,heading,editor_heading
from PIL import Image,ImageDraw
LABELS={'monitors':'Мониторы','video':'Видео','volume':'Громкость','keyboard':'Клавиатура','mouse':'Мышь',
        'fullscreen':'Весь экран','collapse':'Свернуть','microphone':'Микрофон','power':'Питание',
        'wol':'Wake-on-LAN','image':'Образы','storage':'Хранилище','storage_download':'Скачивание','storage_upload':'Загрузка','storage_transfers':'Передачи','storage_links':'Общие ссылки','storage_devices':'Подключения','storage_delete':'Удаление'}
STANDARD=tuple(LABELS)[:7]
PANEL=frozenset(k for k in LABELS if not k.startswith('storage'))
FILES=frozenset(LABELS)-PANEL
PRESETS={'standard':frozenset(STANDARD),'all':PANEL,'none':frozenset()}
def _tid_pen(image):
    from lcd_engine import pen
    return pen(image)

def switch(on):
    from tid_ui import small_toggle
    return small_toggle(on)

class Editor:
    @classmethod
    def visit(cls):
        return cls(dict(name='Разовый',enabled=True,auto=False,tools=STANDARD),temporary=True)
    def __init__(self,row,temporary=False,permissions=False):
        self.temporary=temporary
        self.seconds=None
        self.row=row
        self.auto=row['auto']
        self.draft=set(row['tools'])
        self.offset=0
        self.focus=-1
        self.stroke=None
        self.switches=None
        self.preview=None
        self.last=None
        self.items=[('back','Назад',BACK[0],BACK[2],-1)]
        def line(i,*cells):
            for j,(k,s) in enumerate(cells):
                self.items.append((k,s,4+j*315//len(cells),(j+1)*315//len(cells),i))
        if row['enabled']:
            self.items.append(('allow','Далее',SAVE[0],SAVE[2],-1) if temporary else ('tools','Сохранить',SAVE[0],SAVE[2],-1))
            first=0 if temporary or permissions else 1
            if not temporary and not permissions:line(0,('auto','Вход без свайпа'))
            line(first,('standard','Стандарт'),('all','Вся панель'),('none','Просмотр'))
            ordered=list(LABELS.items())
            for i in range(0,10,2):line(first+1+i//2,*ordered[i:i+2])
            line(first+6,ordered[10],('preview','Меню гостя'))
            self.divider=first+7
            line(first+8,('storage','Просмотр дисков'))
            for i in range(12,18,2):line(first+9+(i-12)//2,*ordered[i:i+2])
            if not temporary and not permissions:
                line(first+12,('block','Заблокировать вход'))
                line(first+13,('erase','Удалить аккаунт'))
        else:
            line(0,('restore','Разблокировать вход'))
            line(1,('erase','Удалить аккаунт'))
        self.limit=max(0,(self.items[-1][-1]-2)*42)
    @property
    def changed(self):
        return self.auto!=self.row['auto'] or self.draft!=set(self.row['tools'])
    def choose(self,k):
        if k=='preview':self.preview=0
        elif k=='auto':self.auto=not self.auto
        elif k in LABELS:
            if k.startswith('storage_') and 'storage' not in self.draft:return
            if k=='storage_links' and 'storage_download' not in self.draft:return
            self.draft.symmetric_difference_update([k])
            if 'storage_download' not in self.draft:self.draft.discard('storage_links')
            if 'storage' not in self.draft:self.draft.difference_update(t for t in LABELS if t.startswith('storage_'))
        elif k in PRESETS:
            # Presets belong to the panel. Storage is always edited explicitly.
            self.draft=(self.draft & FILES) | PRESETS[k]
        elif k!='tools' or self.changed:return k
    def preview_pages(self):
        order=('video','monitors','volume','microphone','keyboard','mouse','storage','image','wol','power','fullscreen','collapse')
        bar=[LABELS[k] for k in order if k in self.draft]+['Завершить доступ']
        def split(title,items):
            # Balance each group independently, avoiding a final orphan.
            count=(len(items)+5)//6
            width,extra=divmod(len(items),count)
            start=0
            for n in range(count):
                end=start+width+(n<extra)
                yield title,items[start:end]
                start=end
        pages=list(split('Панель гостя',bar))
        if 'storage' in self.draft:
            files=['Просмотр']+[s for k,s in LABELS.items() if k.startswith('storage_') and k in self.draft]
            pages.extend(split('Хранилище',files))
        return pages
    def preview_move(self,direction):
        self.preview=max(0,min(self.preview+direction,len(self.preview_pages())-1))
    def row_y(self,i):
        return (67+42*i-self.offset) if self.limit else (78+60*i)
    def paint(self,ui,number):
        import lcd_style as style
        from lcd_engine import canvas,action_surface
        im=canvas()
        d=_tid_pen(im)
        def label(x,y,s,w=140,col='white',bold=False,size=16):
            text,font=style.fit(ui.face,s,w,size,bold,minimum=11)
            d.text((x,y),text,font=font,fill=col,anchor='mm')
        if self.preview is not None:
            pages=self.preview_pages()
            title,items=pages[self.preview]
            heading(ui,d,title)
            if len(pages)>1:
                for n in range(len(pages)):
                    x=282+(2*n-len(pages)+1)*6
                    d.ellipse((x-3,19,x+3,25),fill='white' if n==self.preview else '#59595e')
            for n,item in enumerate(items):
                x=160 if n==len(items)-1 and len(items)%2 else 81+158*(n%2)
                y=108-20*((len(items)-1)//2)+40*(n//2)
                if n%2==0:
                    if n:d.line((11,y-20,308,y-20),fill='#28282d')
                    if n+1<len(items):d.line((159,y-9,159,y+9),fill='#38383c')
                label(x,y,item,137 if x!=160 else 272,'#ff9992' if item in ('Удаление','Завершить доступ') else '#efeff2',False,15)
            return im
        if hasattr(self,'divider'):
            y=67+42*self.divider-self.offset
            if 35<=y<=182:
                label(160,y,'Диски',300,'#b3b3b9',True,16)
                for x in (12,208):d.line((x,y,x+100,y),fill='#37373b')
        for idx,(k,s,l,r,i) in enumerate(self.items):
            if i<0:continue
            y=self.row_y(i)
            if y<28 or y>190:continue
            half=19 if self.limit else 27
            action_surface(d,(l,y-half,r,y+half-1),radius=12,fill=style.CELL,outline=style.FOCUS if idx==self.focus else style.CELL_EDGE,width=style.FOCUS_WIDTH if idx==self.focus else 1)
            if k in LABELS or k=='auto':
                on=self.auto if k=='auto' else k in self.draft
                if k=='storage_delete':
                    if 'storage' not in self.draft:s='Удаление'
                    label((l+r-39)//2,y,s,r-l-56,'#ff9992' if on else '#b3b3b9',on,15)
                else:label((l+r-39)//2,y,s,r-l-56,'#fafafa' if on else '#b3b3b9',on,16 if k=='auto' else 15)
                im.paste(switch(on),(r-41,y-11))
                if 58<=y<=159:
                    im.info.setdefault('compact_switches',[]).append((k,r-41,y-11,on))
            else:
                col='#ff8984' if k=='erase' else '#ffd4cf' if k=='block' else 'white'
                label((l+r)//2,y,s,r-l-8,col,False,15 if i==1 and self.limit else 16)
        d.rectangle((0,0,319,45),fill='black')
        if self.row['enabled']:
            name=f'Права {len(self.draft)}/{len(LABELS)}' if self.draft & FILES else 'Панель KVM'
        else:name=self.row['name'].split('@',1)[0] or 'Гость '+str(number)
        action=('Далее' if self.temporary else 'Сохранить') if self.row['enabled'] else None
        editor_heading(ui,d,name,action,self.temporary or self.changed,self.focus,self.seconds)
        if self.limit:
            from lcd_engine import scroll_thumb
            height=max(20,round(120*126/(126+self.limit)))
            scroll_thumb(im,317,48+round((120-height)*self.offset/self.limit),height,style.MUTED)
        return im
    def touch(self,event,armed,now):
        kind,x,y,at=event
        if at<armed or not -.05<=now-at<=.8:
            self.stroke=None
            return
        if self.preview is not None:
            if kind=='down':self.stroke=(x,y)
            elif kind=='up' and self.stroke:
                sx,sy=self.stroke
                self.stroke=None
                dx,dy=sx-x,sy-y
                delta=dx if abs(dx)>abs(dy) else dy
                if BACK[0]<=min(sx,x) and max(sx,x)<=BACK[2] and max(sy,y)<=BACK[3] and abs(delta)<12:self.preview=None
                elif abs(delta)>=25:self.preview_move(1 if delta>0 else -1)
            elif kind!='move':self.stroke=None
            return
        if kind=='down':
            self.focus=-1
            self.stroke=[x,y,self.offset,False]
            return
        if not self.stroke:return
        sx,sy,old,drag=self.stroke
        if kind=='up':self.stroke=None
        elif kind!='move':
            self.stroke=None
            return
        if drag or abs(y-sy)>8 or abs(x-sx)>15:
            if self.stroke:self.stroke[3]=True
            if sy>=46:self.offset=max(0,min(self.limit,old+sy-y))
            return
        if kind=='up':
            for k,_,l,r,i in self.items:
                center=22 if i<0 else self.row_y(i)
                if (sy<46)==(y<46)==(i<0) and l<=sx<=r and l<=x<=r and max(abs(y-center),abs(sy-center))<=(21 if i<0 or self.limit else 27):
                    return self.choose(k)
    def turn(self,ev):
        self.stroke=None
        if self.preview is not None:
            if ev=='click':self.preview=None
            else:self.preview_move(ev)
            return
        if ev=='click':
            if self.focus>=0:return self.choose(self.items[self.focus][0])
            self.focus=0
        else:self.focus=(self.focus+ev)%len(self.items) if self.focus>=0 else (0 if ev==1 else len(self.items)-1)
        i=self.items[self.focus][-1]
        if i>=0:self.offset=max(0,min(self.limit,max(42*(i-2),min(i*42,self.offset))))
    def step(self,nav,ui,number,display,touch,armed,wait):
        if self.switches is None:
            from lcd_engine import CompactSwitch
            from preferences import load
            self.switches=CompactSwitch(load()['transition'])
        held=None
        if self.stroke and len(self.stroke)==4 and not self.stroke[3] and self.preview is None:
            x,y=self.stroke[:2]
            held=next((k for k,_,l,r,i in self.items if i>=0 and l<=x<=r and abs(y-self.row_y(i))<=(19 if self.limit else 27)),None)
        state=(self.offset,self.focus,self.auto,frozenset(self.draft),self.seconds,self.preview,held)
        if state!=self.last or self.switches.due(time.monotonic()):
            display.show(self.switches.paint(self.paint(ui,number),time.monotonic(),held))
            self.last=state
        if time.monotonic()-nav.last>120:raise SystemExit(24)
        events,turns=nav.read(touch,self.switches.delay(time.monotonic(),wait))
        for event in events:
            a=self.touch(event,armed,time.monotonic())
            if a:return a
        for turn in turns:
            a=self.turn(turn)
            if a:return a
