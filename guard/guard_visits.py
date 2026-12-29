"""One local panel, one waiting channel. No reusable access grants."""
import asyncio
from collections import OrderedDict
import ipaddress
import json
import secrets
import time
import uuid
from datetime import datetime, timezone

from guard_auth import Principal, AuthError, _email


def enroll_permission(store,email):
    """A local LCD decision gives this channel one short enrollment, never a link."""
    email=_email(email)
    now=int(time.time())
    ticket=secrets.token_urlsafe(32)
    with store._db() as db:
        db.execute('BEGIN IMMEDIATE')
        owners=db.execute("SELECT id,revision FROM users WHERE role='owner' AND enabled=1").fetchall()
        if len(owners)!=1 or db.execute("SELECT 1 FROM users WHERE email=?",(email,)).fetchone():
            raise AuthError('forbidden')
        if db.execute("SELECT COUNT(*) FROM invitations WHERE consumed IS NULL AND revoked IS NULL AND expires>?",(now,)).fetchone()[0]>=16:
            raise AuthError('invitation_limit')
        if db.execute("SELECT 1 FROM invitations WHERE email=? AND consumed IS NULL AND revoked IS NULL AND expires>?",(email,now)).fetchone():
            raise AuthError('invitation_exists')
        actor=owners[0]
        db.execute('INSERT INTO invitations VALUES (?,?,?,?,?,?,?,?,NULL,NULL)',
                   (str(uuid.uuid4()),store._invite_hash(ticket),actor['id'],actor['revision'],email,None,'enroll',now+600))
        db.commit()
    return ticket


def _enabled(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lcd_guest_auto'").fetchone():
        return set()
    return {(r[0],r[1]) for r in db.execute('SELECT user_id,revision FROM lcd_guest_auto')}


def automatic(store,user):
    with store._db() as db:
        return user.role=='guest' and user.user_id>0 and (user.user_id,user.revision) in _enabled(db)


def set_automatic(store,key,revision,enabled):
    if type(enabled) is not bool:
        return False
    with store._db() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT 1 FROM users WHERE role='guest' AND enabled=1 AND id=? AND revision=?",
                       (key,revision)).fetchone()
        if not row or (((key,revision) in _enabled(db))==enabled):
            return False
        db.execute('CREATE TABLE IF NOT EXISTS lcd_guest_auto (user_id INTEGER PRIMARY KEY,revision INTEGER NOT NULL)')
        db.execute('DELETE FROM lcd_guest_auto WHERE user_id=?',(key,))
        if enabled:
            db.execute('INSERT INTO lcd_guest_auto VALUES (?,?)',(key,revision))
        db.commit()
        return True


def guest_rows(store):
    with store._db() as db:
        auto=_enabled(db)
        return [dict(id=r['id'],version=r['revision'],name=r['email'] or r['username'],
                     auto=(r['id'],r['revision']) in auto)
                for r in db.execute("SELECT id,revision,email,username FROM users WHERE role='guest' AND enabled=1 ORDER BY id")]


def disable_guest(store, key, revision):
    with store._db() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT subject,email FROM users WHERE role='guest' AND enabled=1 AND id=? AND revision=?",
                       (key,revision)).fetchone()
        if row is None:
            return False
        db.execute("UPDATE users SET enabled=0,revision=revision+1 WHERE id=? AND role='guest'",(key,))
        db.execute("UPDATE invitations SET revoked=? WHERE subject=? OR email=?",(int(time.time()),row['subject'],row['email']))
        db.commit()
        return True


import guest_policy as policy

class VisitLimit:
    """Guest requests only. Keep bursts in RAM and persist only penalties."""
    def __init__(self,store=None):
        self.rows=OrderedDict()
        self.store=store if hasattr(store,'_db') else None
        self.penalties={}
        if self.store:
            with self.store._db() as db:
                db.execute("CREATE TABLE IF NOT EXISTS guest_cooldown(ip TEXT PRIMARY KEY,strikes INTEGER,until INTEGER,last INTEGER)")
                db.execute("DELETE FROM guest_cooldown WHERE strikes<3 AND last<=?",(time.time()-7*86400,))
                for ip,n,end,last in db.execute("SELECT * FROM guest_cooldown"):
                    self.penalties[ip]=(n,end,last)

    def lift(self,ip):
        if ip not in self.penalties:return False
        if self.store:
            with self.store._db() as db:db.execute("DELETE FROM guest_cooldown WHERE ip=?",(ip,))
        self.penalties.pop(ip,None)
        self.rows.pop(ip,None)
        return True

    def blocked(self):
        return [ip for ip,(n,end,_) in self.penalties.items() if n==3 or time.time()<end]

    def accept(self,source,now):
        try:
            ip=str(ipaddress.ip_address(source))
        except (ValueError,TypeError):
            return False
        strikes,until,last=self.penalties.get(ip,(0,0,now))
        if strikes==3 or now<until:return False
        if now-last>=7*86400:strikes=0
        start,count=self.rows.get(ip,(now,0))
        if now-start>=10:start,count=now,0
        count+=1
        if count>=5:
            strikes+=1
            until=now+(60,86400,0)[strikes-1]
            if len(self.penalties)>=2048 and ip not in self.penalties:
                for key,(n,end,_) in list(self.penalties.items()):
                    if n<3 and end<=now:
                        self.lift(key)
                        break
                else:return False
            self.penalties[ip]=(strikes,until,now)
            if self.store:
                with self.store._db() as db:
                    db.execute("INSERT OR REPLACE INTO guest_cooldown VALUES(?,?,?,?)",(ip,strikes,until,now))
        self.rows[ip]=(start,count)
        self.rows.move_to_end(ip)
        if len(self.rows)>2048:self.rows.popitem(last=False)
        return strikes<3 and now>=until


class Visitors:
    def __init__(self, gateway):
        self.guest_limit=VisitLimit(getattr(gateway,'auth',None))
        self.gateway=gateway
        self.reader=self.writer=self.pending=None
        self.until=self.next_allowed=0
        self.ready=False
        self._closing_tasks=set()

    _desk=None

    def knock(self,source):
        now=time.monotonic()
        if self.live() or (self._desk and now-self._desk[0]<30):
            return
        try:
            if not isinstance(source,str) or len(source)>45 or '%' in source:
                return
            ip=str(ipaddress.ip_address(source))
        except ValueError:
            return
        self._desk=(now,ip)
        from guard_history import record
        record(self.gateway,'Гостевой отказ',source=ip,minor=True)
        import asyncio
        asyncio.get_running_loop().call_later(60,self._expire_desk,now)

    def _expire_desk(self,when):
        if self._desk and self._desk[0]==when:
            self._desk=None

    def desk_notice(self):
        if self._desk:
            at,ip=self._desk
            if 0<=time.monotonic()-at<60:
                return dict(ip=ip,at=at)
        return None

    def live(self):
        return (self.ready and time.monotonic()<self.until and self.writer is not None
                and not self.writer.is_closing() and not self.reader.at_eof()
                and self.gateway.physical._active() is None)

    def reject(self):
        ch,self.pending=self.pending,None
        if ch is not None and not ch.closing:
            task=asyncio.create_task(ch.close('physical_expired' if time.monotonic()>=ch.deadline else 'visit_denied'))
            self._closing_tasks.add(task)
            task.add_done_callback(self._closing_tasks.discard)

    def available(self):
        return self.live()

    async def request(self,ch,email=None,member=None):
        if not self.guest_limit.accept(ch.source,time.time()):
            raise AuthError('visit_denied')
        if not self.live() and not ch.closing and ch.deadline>time.monotonic():
            self.knock(ch.source)
        now=time.monotonic()
        if (not self.available() or self.pending or now < self.next_allowed or
            (member is None and email is None and ('visit',0) in self.gateway.controllers) or
            ch.deadline<=now or (member is None and (ch.flow or ch.enrollment)) or ch.principal or ch.closing or
            ch.socket.closed or not ch.nonce or ch not in self.gateway.channels):
            raise AuthError('visit_denied')
        try:
            ipaddress.ip_address(ch.source)
        except ValueError:
            raise AuthError('visit_denied')
        if email is not None:
            if not isinstance(email,str) or not email.isascii():
                raise AuthError('visit_denied')
            email=_email(email)
            if len(email)>64:
                raise AuthError('visit_denied')
        if not await asyncio.to_thread(self.gateway.auth.owner_exists):
            raise AuthError('visit_denied')
        now=time.monotonic()
        if not self.available() or self.pending or now<self.next_allowed or ch.closing or ch.socket.closed:
            raise AuthError('visit_denied')
        self.next_allowed=now+5
        ch.visit_key=secrets.token_hex(16)
        ch.ask_email=(member.email or member.username) if member else email
        ch.waiting_guest=member
        ch.deadline=now+60
        self.pending=ch
        from guard_history import record
        record(self.gateway,'Заявка',ch,minor=True)

    def prune(self):
        ch=self.pending
        if ch and (not self.available() or ch.closing or ch.socket.closed or
                   time.monotonic()>=ch.deadline or ch not in self.gateway.channels):
            self.reject()

    async def decide(self,key,allow,minutes=None,*,tools=...):
        async with self.gateway.control_lock:
            self.prune()
            ch=self.pending
            if ch is None or key!=ch.visit_key or ch.principal or not ch.nonce:
                return False
            rights=policy.STANDARD
            if tools is not ...:
                if not allow or ch.waiting_guest is not None or ch.ask_email:
                    return False
                try:rights=policy.selected(tools)
                except ValueError:return False
            from guard_history import record
            if not allow:
                record(self.gateway,'Отказ',ch,minor=True)
                self.reject()
                return True
            if ch.waiting_guest is not None:
                guest=ch.waiting_guest
                if minutes is not None or guest.role!='guest':
                    return False
                if not await asyncio.to_thread(self.gateway.auth.is_current,guest):
                    self.reject()
                    return False
                self.prune()
                if self.pending is not ch:
                    return False
                self.pending=None
                self.ready=False
                ch.waiting_guest=None
                ch.visit_key=None
                await self.gateway.finish_grant(ch,guest)
                return not ch.closing
            if ch.ask_email:
                if minutes is not None:
                    return False
                self.pending=None
                self.ready=False
                self.next_allowed=0
                ch.signup_email=ch.ask_email
                record(self.gateway,'Регистрация разрешена',ch)
                ch.visit_key=None
                ch.deadline=time.monotonic()+180
                await ch.send(dict(type='auth_notice',action='guest_signup'))
                return True
            if ('visit',0) in self.gateway.controllers:
                self.reject()
                return False
            if type(minutes) is not int or not 1<=minutes<=720:
                return False
            if getattr(ch,'files_only',False) and 'storage' not in rights:
                self.reject()
                return False
            # This live channel is the grant. It cannot be resumed on a different socket.
            self.pending=None
            self.ready=False
            ch.visit_end=time.monotonic()+minutes*60
            ch.principal=Principal(-1,'visitor','guest',0,auth_kind='physical_visit')
            ch.nonce=''
            ch.authorized_at=ch.last_activity=time.monotonic()
            ch.display_id=secrets.token_hex(16)
            ch.tid_tools=rights
            self.gateway.attach(ch)
            record(self.gateway,'Вход',ch,'Разовый · '+str(minutes)+' мин · '+(','.join(rights) or 'Просмотр'))
            expiry=time.time()+minutes*60
            try:
                await ch.send(dict(type='authorized',username='visitor',role='guest',email=None,
                                   expiresAt=datetime.fromtimestamp(expiry,timezone.utc).isoformat()))
            except BaseException:
                await ch.close('disconnected')
                raise
            return not ch.closing

    async def panel(self,reader,writer,uid):
        if uid!=0 or self.writer is not None:
            return
        self.reader,self.writer=reader,writer
        self.ready=False
        try:
            while True:
                data=await asyncio.wait_for(reader.readline(),2.0)
                if not data:
                    return
                p=json.loads(data)
                if not isinstance(p,dict):
                    return
                self.prune()
                result={'ok':False}
                if p in ({'op':'listen'},{'op':'pause'}):
                    self.ready=p['op']=='listen'
                    self.until=time.monotonic()+1.6
                    self.prune()
                    ch=self.pending
                    result=dict(ok=True,busy=('visit',0) in self.gateway.controllers,
                                blocked=self.gateway.physical._active() is not None,request=None)
                    if ch:
                        result['request']=dict(id=ch.visit_key,ip=ch.source,code=ch.visit_code,email=ch.ask_email,
                                               member=ch.waiting_guest is not None,
                                               seconds=max(0,int(ch.deadline-time.monotonic()+.999)))
                elif p.get('op')=='allow' and set(p)=={'op','id','minutes','tools'}:
                    result={'ok':await self.decide(p['id'],True,p['minutes'],tools=p['tools'])}
                elif set(p) in ({'op','id'},{'op','id','minutes'}) and p['op'] in ('allow','deny'):
                    result={'ok':await self.decide(p['id'],p['op']=='allow',p.get('minutes'))}
                elif p=={'op':'bans'} and not self.ready and self.gateway.physical._active() is None:
                    self.ban_views={ip:self.guest_limit.penalties[ip] for ip in self.guest_limit.blocked()[:64]}
                    result=dict(ok=True,rows=list(self.ban_views))
                elif p.get('op')=='unban' and not self.ready and self.gateway.physical._active() is None:
                    ip=p.get('id')
                    views=getattr(self,'ban_views',{})
                    result=dict(ok=isinstance(ip,str) and ip in views and views[ip]==self.guest_limit.penalties.get(ip)
                                and self.guest_limit.lift(ip))
                    self.ban_views={}
                elif p=={'op':'directory'} and not self.ready and self.gateway.physical._active() is None:
                    rows=await asyncio.to_thread(policy.accounts,self.gateway.auth)
                    self.account_views={(r['id'],r['version']):r for r in rows}
                    self.listed={(r['id'],r['version']):r['auto'] for r in rows if r['enabled']}
                    result={'ok':True,'rows':rows}
                elif p.get('op') in ('block','restore','erase','tools'):
                    result={'ok':await policy.manage(self,p)}
                elif p=={'op':'accounts'} and not self.ready and self.gateway.physical._active() is None:
                    rows=await asyncio.to_thread(guest_rows,self.gateway.auth)
                    self.listed={(r['id'],r['version']):r['auto'] for r in rows}
                    result={'ok':True,'rows':rows}
                elif (set(p)=={'op','id','version','enabled'} and p['op']=='automatic' and not self.ready and
                      type(p['id']) is int and type(p['version']) is int and type(p['enabled']) is bool and
                      getattr(self,'listed',{}).get((p['id'],p['version'])) is (not p['enabled']) and
                      self.gateway.physical._active() is None):
                    self.listed={}
                    async with self.gateway.control_lock:
                        ok=await asyncio.to_thread(set_automatic,self.gateway.auth,p['id'],p['version'],p['enabled'])
                        current=self.gateway.controllers.get(('guest',p['id']))
                        if ok and not p['enabled'] and current and current.principal and current.principal.user_id==p['id']:
                            await current.close('revoked')
                    result={'ok':ok}
                elif (set(p)=={'op','id','version'} and p['op']=='disable' and not self.ready and
                      type(p['id']) is int and type(p['version']) is int and
                      (p['id'],p['version']) in getattr(self,'listed',set()) and self.gateway.physical._active() is None):
                    self.listed={}
                    ok=await asyncio.to_thread(disable_guest,self.gateway.auth,p['id'],p['version'])
                    if ok:
                        for ch in list(self.gateway.channels):
                            if ch.principal and ch.principal.role=='guest' and ch.principal.user_id==p['id']:
                                await ch.close('revoked')
                    result={'ok':ok}
                writer.write(json.dumps(result,separators=(',',':')).encode()+b'\n')
                await writer.drain()
        finally:
            self.ready=False
            self.listed={}
            self.account_views={}
            self.writer=self.reader=None
            self.reject()
