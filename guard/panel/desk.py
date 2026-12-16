import time,ipaddress,sqlite3
from PIL import Image,ImageDraw
from tid_home import draw,font,RECT,HOME_ACTIONS
from approval import ApprovalClient,ApprovalError
from loop import read_session
from panel import wrap
from touch_ui import BACK,alert_frame
from guard_history import page,FILE

MINT='#75e6c6'
GRAY='#b1bac4'
TITLE=(200,1,318,44)
L=(5,119,155,168)
R=(162,119,315,168)
def text(d,x,y,s,w,size=17,tone='white',bold=False):
    while size>13 and font(size,bold).getlength(s)>w:size-=1
    f=font(size,bold)
    if f.getlength(s)>w:
        while s and f.getlength(s+'…')>w:s=s[:-1]
        s+='…'
    d.text((x,y),s,font=f,anchor='lm',fill=tone)
def key(d,r,s,focus):
    x,y,u,v=r
    d.rounded_rectangle(r,radius=13,fill='#1d2024',outline=MINT if focus else '#333942',width=2)
    d.text(((x+u)//2,(y+v)//2),s,anchor='mm',font=font(16,True),fill='white')
class Desk:
    def __init__(self):
        self.client=ApprovalClient()
        self.seen={}
        self.last_joined=-1
        self.card=None
        self.log=False
        self.pos=self.sub=0
        self.rows=[]
        self.live=False
        self.transfers=[]
        self.device_count=0
        self.device_request=None
        self.offline=False
        self.err=False
        self.queue={}
        self.last_event=None
        self.recent={}
        self.alerts_enabled=False
    def poll(self):
        try:
            request=self.client.current(now=time.time())
            s,state=read_session(self.client)
            notice=self.client._rpc({'op':'desk_notice'}).get('notice')
            self.offline=False
            self.transfers=[]
            try:
                status=self.client._rpc(dict(op='devices',action='overview'))
                self.device_count=int(status.get('connected',0))
                self.transfers=status.get('transfers',[])
                self.device_request=status.get('request')
                self.note_activity(status,time.monotonic())
            except (OSError,ValueError,TypeError,AttributeError,ApprovalError):
                self.device_count=0
                self.device_request=None
            self.update(request,s,notice,time.monotonic())
        except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
            self.card=None
            self.live=False
            self.transfers=[]
            self.offline=True
    def note_activity(self,status,now):
        events=status.get('events',[])
        if self.last_event is not None:
            for e in reversed(events):
                if e['seq']<=self.last_event:continue
                name={'claim':'Ключ выдан','block':'Устройство заблокировано','revoke':'Доступ отозван'}.get(e['action'],'Права изменены')
                self.queue[(4,e['device'])]=((e['device'],'Устройства',e['name'],name),now+22)
        self.last_event=max([self.last_event or 0]+[e['seq'] for e in events])
        self.recent={k:v for k,v in self.recent.items() if now-v[0]<60}
        for r in self.transfers:
            old=self.recent.get(r['uid'])
            self.recent[r['uid']]=(now,r['finished'])
            if not self.alerts_enabled or (old and old[1]==r['finished']):continue
            summary='Загрузка' if r['up'] else 'Скачивание'
            if r['finished']:
                summary='Прервано' if r['total'] and r['done']<r['total'] else 'Завершено'
            self.queue[(5,r['uid'])]=((r['device'],summary,r['who'],r['path'].split('/')[-1]),now+14)
        while len(self.queue)>16:self.queue.pop(next(iter(self.queue)))

    def update(self,request,s,notice,now):
        self.live=s.get('total',1) if s else 0
        active={}
        if request:
            purpose={'password_reset':'Сброс пароля','owner_enroll':'Регистрация владельца',
                     'owner_recover':'Сброс 2FA','guest_recover':'Сброс 2FA гостя'}.get(getattr(request,'purpose',None),'Новый запрос')
            active[0]=(request.id,'Подтверждение',purpose,'Проверьте данные запроса')
        if self.device_request:
            active[3]=(self.device_request,'Устройство','Новый запрос','Проверьте доступ')
        if s:
            active[2]=(s['id'],'Новый сеанс',s['user'],s['ip'])
        if notice and 0<=now-notice['at']<60:
            active[1]=(notice['at'],'Гостевой запрос',str(ipaddress.ip_address(notice['ip'])),'Нужен повторный запрос')
        if self.card:
            i,info,end=self.card
            if (i<4 and active.get(i)!=info) or end<=now:self.card=None
        for key,(item,end) in list(self.queue.items()):
            if end<=now or (key[0]<4 and active.get(key[0])!=item):self.queue.pop(key)
        for i,info in active.items():
            if self.seen.get(i)==info[0]:continue
            if i==2 and 'joined' in s:
                if s['joined']<=self.last_joined:continue
                self.last_joined=s['joined']
            self.seen[i]=info[0]
            self.queue[(i,'')]=(info,now+(14 if i==2 else 22))
        if self.queue:
            key=min(self.queue,key=lambda k:(0,2,3,1,4,5)[k[0]])
            if self.card and key[0] in (0,3) and self.card[0] not in (0,3):
                i,info,end=self.card
                self.queue.setdefault((i,'resume'),(info,end))
                self.card=None
            if not self.card:
                info,end=self.queue.pop(key)
                self.card=(key[0],info,end)
    def view(self):
        return self.card,self.log,self.pos,self.sub,self.live,self.offline,self.device_count
    def buttons(self):
        if self.card:return [('dismiss',BACK),('show',(0,46,319,171))]
        if self.log:return [('home',TITLE),('prev',L),('next',R),('detail',(0,45,319,117))]
        return list(zip(HOME_ACTIONS,RECT))
    def load(self,older=False):
        self.err=False
        try:
            if older:
                data=page(FILE,self.rows[-1][0],limit=64)
                self.rows.extend(data)
            else:self.rows=page(FILE,limit=64)
        except (sqlite3.Error,OSError):
            self.err=True
    def lines(self):
        if not self.rows:return []
        n,stamp,kind,who,role,ip,note=self.rows[self.pos]
        details=[kind,who+' · '+role if who!='—' else '',ip if ip!='—' else '',note if note!='—' else '']
        return [s for item in details if item for s in wrap(item,font(16),295)]
    def pick(self,a):
        if self.card:
            dest=self.card[0]
            if dest>=4:dest=('activity',self.card[1][0],self.card[1][3])
            self.card=None
            return dest if a=='show' else None
        if self.log:
            if a=='home':self.log=False
            elif a=='detail':self.sub=(self.sub+1)%max(1,(len(self.lines())+2)//3)
            else:
                self.sub=0
                if a=='next' and self.rows:
                    if self.pos==len(self.rows)-1:self.load(True)
                    self.pos=min(len(self.rows)-1,self.pos+1)
                elif a=='prev' and self.pos:self.pos-=1
                else:self.load()
            return
        if a=='3':
            self.log=True
            self.pos=self.sub=0
            self.rows=[]
            self.load()
            return
        return int(a)
    def paint(self,f):
        if not self.log and not self.card:
            return draw(f,0 if self.offline else int(self.live),0 if self.offline else self.device_count).copy()
        im=Image.new('RGB',(320,172),'#07080a')
        d=ImageDraw.Draw(im)
        if self.card:
            i,(_,title,who,desc),end=self.card
            class Fonts:
                face=staticmethod(font)
            action=['Проверить','Ждать повторного запроса','Открыть сеансы','Проверить',
                    'Открыть журнал' if desc=='Доступ отозван' else 'Открыть устройство',
                    'Открыть устройство' if self.card[1][0] else 'Открыть сеансы'][i]
            return alert_frame(Fonts,title,who,desc,action,f,i==1)
        else:
            lines=self.lines()
            if lines:
                text(d,10,23,self.rows[self.pos][1],184,16,GRAY)
                for j,line in enumerate(lines[self.sub*3:self.sub*3+3]):
                    text(d,11,55+23*j,line,296,16,MINT if not self.sub and j==0 else 'white')
                if len(lines)>3:text(d,282,50,f'{self.sub+1}/{(len(lines)+2)//3}',34,13,GRAY)
            else:
                text(d,10,23,'Журнал',180,19,'white',True)
                text(d,12,78,'Журнал недоступен' if self.err else 'Событий пока нет',290,19,GRAY)
            key(d,TITLE,'Назад',f==0)
            key(d,L,'Новее' if self.pos else 'Обновить',f==1)
            key(d,R,'Старее',f==2)
            if f==3:d.rounded_rectangle((3,43,316,115),radius=10,outline=MINT,width=2)
        return im
