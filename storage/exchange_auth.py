"""Local-only credential provisioning and bounded browser/token authentication."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager

from exchange_core import fail, secure_dir, syncdir


def digest(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


class Auth:
    def __init__(self,metadata,clock=time.time):
        self.root=Path(metadata); secure_dir(self.root,0o700)
        self.path=self.root/'auth.sqlite'; self.clock=clock
        self.lock=threading.RLock(); self.login_lock=threading.Lock(); self.attempts={}
        fd=os.open(self.path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        st=os.fstat(fd); os.close(fd)
        if st.st_uid!=os.geteuid() or st.st_mode&0o077 or not stat.S_ISREG(st.st_mode): fail('unsafe_auth','Неверные права хранилища доступа')
        with self.lock,self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS owner(id INTEGER PRIMARY KEY CHECK(id=1),username TEXT,salt BLOB,password BLOB);
            CREATE TABLE IF NOT EXISTS tokens(id TEXT PRIMARY KEY,label TEXT,digest TEXT UNIQUE,revoked INTEGER DEFAULT 0,created REAL,role TEXT NOT NULL DEFAULT 'device');
            CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY,csrf TEXT,expires REAL);
            CREATE TABLE IF NOT EXISTS clock_state(id INTEGER PRIMARY KEY CHECK(id=1),highwater REAL);
            ''')
            if 'role' not in [r[1] for r in db.execute('PRAGMA table_info(tokens)')]:
                db.execute("ALTER TABLE tokens ADD COLUMN role TEXT NOT NULL DEFAULT 'device'")
            db.commit()

    @contextmanager
    def db(self):
        conn=sqlite3.connect(self.path,timeout=10); conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA synchronous=FULL')
        try: yield conn
        finally: conn.close()

    def clock_ok(self):
        now=self.clock()
        with self.lock,self.db() as db:
            prior=db.execute('SELECT highwater FROM clock_state WHERE id=1').fetchone()
            if prior and now<prior[0]-2: return False
            if not prior or now>prior[0]:
                db.execute('INSERT INTO clock_state(id,highwater) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET highwater=excluded.highwater',(now,)); db.commit()
        return True

    def configured(self):
        with self.lock,self.db() as db: return bool(db.execute('SELECT 1 FROM owner').fetchone())

    def set_password(self,username,password):
        if not isinstance(username,str) or not 1<=len(username)<=64 or not isinstance(password,str) or not 12<=len(password)<=1024:
            fail('invalid_credentials','Имя — 1–64 символа; пароль обменника — не менее 12 символов')
        salt=secrets.token_bytes(16)
        key=hashlib.scrypt(password.encode(),salt=salt,n=32768,r=8,p=1,maxmem=64*1024**2)
        with self.lock,self.db() as db:
            db.execute('INSERT INTO owner(id,username,salt,password) VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET username=excluded.username,salt=excluded.salt,password=excluded.password',(username,salt,key))
            db.execute('DELETE FROM sessions'); db.commit()

    def login(self,username,password,peer):
        if not isinstance(username,str) or not isinstance(password,str) or len(username)>64 or len(password)>1024:
            fail('authentication_failed','Неверное имя или пароль')
        now=self.clock()
        with self.login_lock:
            bucket=[t for t in self.attempts.get(peer,[]) if now-t<60]
            if len(bucket)>=5: fail('rate_limited','Слишком много попыток. Подождите минуту')
            bucket.append(now); self.attempts[peer]=bucket
            if len(self.attempts)>512:
                self.attempts={k:[t for t in v if now-t<60] for k,v in self.attempts.items() if any(now-t<60 for t in v)}
            with self.lock,self.db() as db: row=db.execute('SELECT * FROM owner WHERE id=1').fetchone()
            salt=row['salt'] if row else b'\0'*16
            key=hashlib.scrypt(password.encode(),salt=salt,n=32768,r=8,p=1,maxmem=64*1024**2)
            if not row or not hmac.compare_digest(key,row['password']) or not hmac.compare_digest(username.encode(),row['username'].encode()):
                fail('authentication_failed','Неверное имя или пароль')
            if not self.clock_ok(): fail('clock_unhealthy','Время NanoKVM изменилось назад. Синхронизируйте часы')
            token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            with self.lock,self.db() as db:
                db.execute('DELETE FROM sessions WHERE expires<?',(now,))
                db.execute('INSERT INTO sessions(digest,csrf,expires) VALUES(?,?,?)',(digest(token),csrf,now+7*86400)); db.commit()
            self.attempts.pop(peer,None)
            return token,csrf

    def session(self,token):
        if not isinstance(token,str) or len(token)>128 or not self.clock_ok(): return None
        with self.lock,self.db() as db:
            row=db.execute('SELECT * FROM sessions WHERE digest=?',(digest(token),)).fetchone()
            if not row or self.clock()>=row['expires']:
                db.execute('DELETE FROM sessions WHERE digest=?',(digest(token),)); db.commit(); return None
            return {'actor':'owner','csrf':row['csrf'],'kind':'session','role':'owner','credential':token}

    def logout(self,token):
        with self.lock,self.db() as db:
            db.execute('DELETE FROM sessions WHERE digest=?',(digest(token),)); db.commit()

    def provision_token(self,label,output,role='device'):
        if not isinstance(label,str) or not 1<=len(label)<=128: fail('invalid_label','Укажите название устройства')
        if role not in {'owner','device'}: fail('invalid_role','Недопустимая роль доступа')
        token,tid=secrets.token_urlsafe(32),secrets.token_hex(16)
        output=Path(output)
        # Explicit destination, no stdout/argv secret and no overwrites.
        if self.root.parent/'published' in output.resolve().parents: fail('unsafe_output','Токен нельзя сохранять в общей папке')
        fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            raw=json.dumps({'token_id':tid,'label':label,'role':role,'token':token}).encode()
            view=memoryview(raw)
            while view:
                count=os.write(fd,view)
                if count<=0: raise OSError('short credential write')
                view=view[count:]
            os.fsync(fd)
        finally: os.close(fd)
        syncdir(output.parent)
        with self.lock,self.db() as db:
            db.execute('INSERT INTO tokens(id,label,digest,created,role) VALUES(?,?,?,?,?)',(tid,label,digest(token),self.clock(),role)); db.commit()
        return {'token_id':tid,'credential_file':str(output)}

    def bearer(self,token):
        if not isinstance(token,str) or not 20<=len(token)<=128: return None
        with self.lock,self.db() as db:
            row=db.execute('SELECT id,role FROM tokens WHERE digest=? AND revoked=0',(digest(token),)).fetchone()
            return {'actor':'token:'+row['id'],'token_id':row['id'],'role':row['role'],'kind':'token','credential':token} if row else None

    def tokens(self):
        with self.lock,self.db() as db:
            return [dict(r) for r in db.execute('SELECT id,label,role,revoked,created FROM tokens ORDER BY created DESC').fetchall()]

    def revoke_token(self,tid):
        with self.lock,self.db() as db:
            db.execute('UPDATE tokens SET revoked=1 WHERE id=?',(tid,)); db.commit()
        return {'revoked':True}
