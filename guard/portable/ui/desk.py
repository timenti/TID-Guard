import time,ipaddress,sqlite3
from PIL import Image,ImageDraw
from tid_home import draw,font,RECT,HOME_ACTIONS
from approval import ApprovalClient,ApprovalError
from loop import read_session
from lcd_style import wrap_words as wrap,WHITE as MINT,MUTED as GRAY,fit
from touch_ui import BACK
import activity
from guard_history import page,FILE

TITLE=BACK
L=(5,119,155,168)
R=(162,119,315,168)
STREAM={'mouse','keys','click','view','shot','stream','release'}
STREAM.update(activity.SHORTCUTS)
INPUT={'mouse','keys','click'}|set(activity.SHORTCUTS)
SHORTENABLE={'terminal','screen','storage','command','run','windows','file','prepare','result','view_end'}
MIN_READ=1.18
NOTICE_TIME=2.65
STREAM_TTL=1.65
from lcd_engine import pen as _tid_pen,canvas,action_surface,focus_border

def text(d,x,y,s,w,size=17,tone='white',bold=False):
    s,f=fit(font,s,w,size,bold)
    d.text((x,y),s,font=f,anchor='lm',fill=tone)
def key(d,r,s,focus):
    x,y,u,v=r
    action_surface(d,(x+1,y+1,u-1,v-1),radius=15,fill='#1b1b1e',outline=MINT if focus else None)
    d.text(((x+u)//2,(y+v)//2),s,anchor='mm',font=font(16,True),fill='white')
class Desk:
    def __init__(self):
        self.client=ApprovalClient()
        self.home_info=(None,('…',0))
        self.animate=True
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
        self.request_name=self.request_kind=""
        self.offline=False
        self.err=False
        self.queue={}
        self.last_event=None
        self.recent={}
        self.alerts_enabled=False
        self.feed=activity.Activity(self.emit)
        self.throttle={}
        self.last_session=None
        self.journal_seq=None
        self.last_card=None
        self.last_count=None
        self.began=0
        self.had_feed=False
        self.failures=0
        self.session_visit=False
        self.started_notice=0.
        self.keep_until=0.

    def emit(self,code,who,target,now):
        if code not in activity.LABELS or code in ('blocked','restored','fault'):return
        key=(6,(code,target))
        current=self.card and self.card[0]==6 and self.card[1][:2]==(target,code)
        if code in STREAM:
            # Keep only the most recent interaction per initiator. Never remove
            # a different user's card, a decision, a transfer or a warning.
            for other in list(self.queue):
                if other[0]==6 and other[1][1]==target and other[1][0] in STREAM:
                    prior=self.queue[other][1]-STREAM_TTL
                    if prior>now:return
                    if code in ('shot','view','release') and other[1][0] in INPUT and now-prior<.35:
                        return
                    self.queue.pop(other)
            if current:
                self.keep_until=now+1.6
                return
        elif current or now-self.throttle.get(key,-100)<.65:return
        self.throttle[key]=now
        while len(self.throttle)>64:self.throttle.pop(next(iter(self.throttle)))
        if code in ('open','denied'):
            self.queue.pop((6,('unlock',target)),None)
            # Do not let a queued 'unlock' reappear after its outcome.
            # A visible pending status may transition directly to its result.
            if self.card and self.card[0]==6 and self.card[1][:2]==(target,'unlock'):
                self.card=(6,(target,code,who,''),now+NOTICE_TIME)
                self.started_notice=now
                self.keep_until=0
                return
        self.queue[key]=((target,code,who,''),now+(STREAM_TTL if code in STREAM else 6))
        self.trim()

    def trim(self):
        while len(self.queue)>16:
            candidates=[k for k in self.queue if k[0]>=4]
            self.queue.pop(next((k for k in candidates if k[0]==6 and k[1][0] in STREAM),
                                next((k for k in candidates if k[0]==6),candidates[0])))

    def urgent(self):
        return bool(self.card and self.card[0] in (0,3))

    def history(self,now,live):
        try:rows=page(FILE,limit=12)
        except (sqlite3.Error,OSError):return
        for seq,_,kind,who,_,_,note in reversed(rows):
            if self.journal_seq is None or seq<=self.journal_seq:continue
            code=activity.HISTORY.get(kind)
            if kind in ('S3','Storage'):code=activity.STORAGE.get(note)
            if kind=='Выход' and not self.had_feed and live:code='out'
            if code=='storage' and self.had_feed:continue
            if code:self.emit(code,who if who!='—' else kind if kind in ('S3','Storage') else 'Guard',None,now)
        self.journal_seq=rows[0][0] if rows else 0

    def web_events(self,batch,session_id,now):
        for record in batch.get('activity',()):
            if not isinstance(record,(list,tuple)) or len(record)!=4:continue
            when,code,sid,name=record
            if not (isinstance(when,(int,float)) and 0<=now-when<6 and
                    all(isinstance(v,str) for v in (code,sid,name))):continue
            if code in STREAM and now-when>=STREAM_TTL:continue
            if code=='in' and session_id==sid:continue
            if code=='out':
                for pending in list(self.queue):
                    if pending[0]==6 and pending[1][1]==sid:self.queue.pop(pending)
                if self.card and self.card[0]==6 and self.card[1][0]==sid:self.card=None
            if code in activity.WEB:self.emit(code,name,sid,when if code in STREAM else now)

    def poll_web_events(self):
        if not (self.had_feed and self.live and self.last_session) or self.offline:return
        try:
            batch=self.client._rpc({'op':'desk_notice'})
            self.web_events(batch,self.last_session[0],time.monotonic())
        except (OSError,ValueError,TypeError,AttributeError,ApprovalError):return

    def poll(self):
        self.feed.poll(time.monotonic())
        try:
            request=self.client.current(now=time.time())
            s,state=read_session(self.client)
            batch=self.client._rpc({'op':'desk_notice'})
            notice=batch.get('notice')
            now=time.monotonic()
            self.had_feed='activity' in batch
            self.history(now,s)
            self.web_events(batch,s['id'] if s else None,now)
            if self.last_session and state=='empty':
                self.emit('out',self.last_session[1],self.last_session[0],now)
            if state!='pending':self.last_session=(s['id'],s['user']) if s else None
            if self.failures>=2:self.emit('online','Система',None,now)
            self.failures=0
            self.offline=False
            self.transfers=[]
            try:
                status=self.client._rpc(dict(op='devices',action='overview'))
                self.device_count=int(status.get('connected',0))
                if self.last_count is not None and self.device_count!=self.last_count and not any(e.get('seq',0)>(self.last_event or 0) for e in status.get('events',())):
                    self.emit('connect' if self.device_count>self.last_count else 'disconnect','Устройства',None,now)
                self.last_count=self.device_count
                self.transfers=status.get('transfers',[])
                self.device_request=status.get('request')
                self.request_name=status.get('request_name') or 'Устройство'
                self.request_kind=status.get('request_kind','')
                self.note_activity(status,time.monotonic())
            except (OSError,ValueError,TypeError,AttributeError,ApprovalError):
                self.device_count=0
                self.device_request=None
            self.update(request,s,notice,time.monotonic(),passive=not self.alerts_enabled)
        except (OSError,ValueError,TypeError,KeyError,AttributeError,ApprovalError):
            if self.card and self.card[0]<6:self.card=None
            self.device_request=None
            self.live=False
            self.transfers=[]
            self.offline=True
            self.failures+=1
            now=time.monotonic()
            if self.failures==2:self.emit('offline','Система',None,now)
            self.update(None,None,None,now,passive=not self.alerts_enabled)
    def note_activity(self,status,now):
        events=status.get('events',[])
        if self.last_event is not None:
            for e in reversed(events):
                if e['seq']<=self.last_event:continue
                name=activity.LABELS[activity.DEVICE.get(e['action'],'rights')]
                self.queue[(4,e['device'])]=((e['device'],'Устройства',e['name'],name,e['action'],e.get('kind','')),now+13)
        self.last_event=max([self.last_event or 0]+[e['seq'] for e in events])
        self.recent={k:v for k,v in self.recent.items() if now-v[0]<60}
        for r in self.transfers:
            old=self.recent.get(r['uid'])
            self.recent[r['uid']]=(now,r['finished'])
            if old and old[1]==r['finished']:continue
            summary='Загрузка' if r['up'] else 'Скачивание'
            if r['finished']:
                summary='Прервано' if r['total'] and r['done']<r['total'] else 'Завершено'
            info=(r['device'],summary,r['who'],r['path'].split('/')[-1],r['uid'])
            if self.card and self.card[0]==5 and self.card[1][-1]==r['uid']:
                if r['finished']:self.card=(5,info,now+2.6)
            else:self.queue[(5,r['uid'])]=(info,now+12)
        self.trim()

    def update(self,request,s,notice,now,*,passive=False):
        self.live=s.get('total',1) if s else 0
        active={}
        if request:
            purpose={'password_reset':'Сброс пароля','owner_enroll':'Регистрация владельца',
                     'owner_recover':'Сброс 2FA','guest_recover':'Сброс 2FA гостя'}.get(getattr(request,'purpose',None),'Новый запрос')
            active[0]=(request.id,'Подтверждение',purpose,'Проверьте данные запроса')
        if self.device_request:
            active[3]=(self.device_request,'Запрос подключения',self.request_name,'Проверьте доступ',self.request_kind)
        if s:
            self.session_visit=s.get('visit',False)
            active[2]=(s['id'],'Новый сеанс',s['user'],s['ip'])
        if notice and 0<=now-notice['at']<60:
            active[1]=(notice['at'],'Гостевой запрос',str(ipaddress.ip_address(notice['ip'])),'Нужен повторный запрос')
        if self.card:
            i,info,end=self.card
            if ((i<4 and active.get(i)!=info) or (i!=6 and end<=now)
                or (i==5 and len(info)>4 and not self.transfer_row())):self.card=None
        for key,(item,end) in list(self.queue.items()):
            if (end<=now or (key[0]<4 and active.get(key[0])!=item)
                or key[0]==5 and len(item)>4 and not any(r['uid']==item[4] for r in self.transfers)):
                self.queue.pop(key)
        for i,info in active.items():
            if self.seen.get(i)==info[0]:continue
            if i==2 and 'joined' in s:
                if s['joined']<=self.last_joined:continue
                self.last_joined=s['joined']
            self.seen[i]=info[0]
            self.queue[(i,'')]=(info,now+(8 if i==2 else 22))
        self.trim()
        self.schedule(now,passive)

    def expires(self):
        if self.card[0]!=6:return self.card[2]
        end=max(self.card[2],self.keep_until)
        if self.queue and self.card[1][1] in STREAM:
            return min(end,self.started_notice+MIN_READ)
        if self.card[1][1] in SHORTENABLE:
            if any(k[0]==6 and k[1][0] in STREAM for k in self.queue):
                return min(end,self.started_notice+MIN_READ)
        return end

    def schedule(self,now,passive=False):
        for key in list(self.queue):
            if self.queue[key][1]<=now:self.queue.pop(key)
        if self.card and self.card[0]==6 and self.expires()<=now:self.card=None
        if self.queue:
            def priority(k):
                if k[0]==6 and self.queue[k][0][1] in ('open','denied','login_fail','deny','force','offline','revoke','shutdown','disconnect'):return 2
                return (0,2,3,1,4,5,6)[k[0]]
            key=min(self.queue,key=priority)
            if passive and key[0] not in (0,3):return
            # Only live decisions interrupt a card. Pending priority events
            # are chosen at the next boundary, never on every mouse packet.
            if self.card and key[0] in (0,3) and self.card[0] not in (0,3):
                i,info,end=self.card
                if i<4:self.queue.setdefault((i,'resume'),(info,end))
                self.card=None
            if not self.card:
                info,end=self.queue.pop(key)
                # A queue expiry is a deadline to START showing a notice.
                # A nearly expired event still gets a complete reading interval.
                if key[0] in (2,4,5,6):end=now+(5 if key[0]==5 else 3.2 if key[0]==2 else NOTICE_TIME)
                self.card=(key[0],info,end)
                self.started_notice=now
                self.keep_until=0

    def transfer_row(self):
        if self.card and self.card[0]==5 and len(self.card[1])>4:
            return next((r for r in self.transfers if r['uid']==self.card[1][4]),None)
    def present_transfer(self,uid):
        row=next((r for r in self.transfers if r['uid']==uid),None)
        if row:
            self.queue.pop((5,uid),None)
            self.card=(5,(row['device'],'',row['who'],row['path'].split('/')[-1],uid),time.monotonic()+14)
    def linked(self):
        i,info,_=self.card
        if i==5:return bool(info[0] or (self.transfer_row() or {}).get('lcd_ref'))
        if i==2:return not self.session_visit
        if i==4:return bool(info[0]) and info[3]!='Доступ отозван'
        return i==6 and bool(info[0]) and info[1]!='out'

    def view(self):
        if self.card:return ('card',self.card,self.linked())
        return self.card,self.log,self.pos,self.sub,self.live,self.offline,self.device_count,self.home_info
    def buttons(self):
        if self.card:
            i,info,_=self.card
            if self.linked():
                center,y=(225,26) if i==5 else (235,40)
                return [('account',activity.pill(font,info[2],center,y)[2])]
            if i in (0,1,3):return [('show',(5,119,314,167))]
            return []
        if self.log:
            if not self.rows:
                from touch_ui import FULL
                return [('home',TITLE),('prev',FULL)]
            return [('home',TITLE),('prev',L),('next',R),('detail',(0,45,319,117))]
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
            dest,info,_=self.card
            row=self.transfer_row()
            self.card=None
            if a=='account' and row and row.get('lcd_ref'):return ('profile',row['lcd_ref'])
            if a=='account' and dest in (2,6):return ('profile',info[0])
            if dest in (4,5):dest=('activity',info[0],info[3])
            if dest==6:return None
            return dest if a in ('show','account') else None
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
            return draw(f,0 if self.offline else int(self.live),0 if self.offline else self.device_count,*self.home_info).copy()
        if self.card:
            i,info,end=self.card
            target,title,who,desc=info[:4]
            if self.last_card!=self.card:
                self.began=time.monotonic()
                self.last_card=self.card
            elapsed=time.monotonic()-self.began if self.animate else .48
            if i==6:return activity.render(font,title,who,elapsed,link=self.linked(),focus=f)
            row=self.transfer_row()
            if row:return activity.transfer(font,row,elapsed,len(self.transfers)>1,f)
            action=['Проверить','Ждать повторного запроса','','Проверить','',''][i]
            code=('request','guest','in','pair','device','file')[i]
            if i==0:code={'Регистрация владельца':'registration','Сброс 2FA':'security',
                            'Сброс 2FA гостя':'security'}.get(who,code)
            if i==4 and len(info)>4:code=activity.DEVICE.get(info[4],'device')
            return activity.render(font,code,who if i>=2 else 'Guard',elapsed,
                title=who if i==0 else desc if i==4 else title,detail=who if i==1 else '' if i in (2,4) else desc,button=action,
                device_kind=info[-1] if (i==3 and len(info)>4) or (i==4 and len(info)>5) else '',
                link=self.linked(),focus=f)
        else:
            im=canvas()
            d=_tid_pen(im)
            from touch_ui import back_button,FULL
            back_button(d,f==0)
            lines=self.lines()
            if lines:
                text(d,65,21,self.rows[self.pos][1],194,16,'white',True)
                if len(lines)>3:text(d,265,21,f'{self.sub+1}/{(len(lines)+2)//3}',50,13,GRAY)
                for j,line in enumerate(lines[self.sub*3:self.sub*3+3]):
                    first=not self.sub and j==0
                    text(d,11,56+23*j,line,296,16,'white' if first else GRAY,first)
                key(d,L,'Новее' if self.pos else 'Обновить',f==1)
                key(d,R,'Старее',f==2)
                if f==3:focus_border(d,(3,44,316,115),10,MINT)
            else:
                d.text((160,21),'Журнал',anchor='mm',font=font(18,True),fill='white')
                d.text((160,80),'Журнал недоступен' if self.err else 'Пока нет событий',anchor='mm',font=font(17),fill=GRAY)
                key(d,FULL,'Обновить',f==1)
        return im
