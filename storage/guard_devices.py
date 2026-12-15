"""Per-device authorization for the kvm S3 namespace. No web approval route."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

from exchange_core import fail

RIGHTS = ('download', 'upload', 'mkdir', 'overwrite', 'delete')
MODES = ('auto', 'hello', 'confirm')
APPROVAL_SECONDS = 60
TRANSFER_SECONDS = 120


def require(ok):
    if not ok:
        fail('forbidden', 'Доступ к устройству не подтверждён')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def public(row):
    return {k: row[k] for k in ('id', 'name', 'kind', 'mode', 'state', 'version',
            'last_seen', 'ip', 'until')} | json.loads(row['policy']) | {
        'approval_until': row['deadline'] if row['pending'] else row['until'] if row['state']=='pending' else 0}


def verify(key, proof, message):
    # Only public RSA parameters are imported. The client keeps its private key in CNG.
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.exceptions import InvalidSignature
    try:
        n = int.from_bytes(base64.b64decode(key, validate=True), 'big')
        require(n.bit_length() == 2048)
        rsa.RSAPublicNumbers(65537, n).public_key().verify(
            base64.b64decode(proof, validate=True), message.encode('ascii'), padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError, TypeError):
        require(False)


class Devices:
    def __init__(self, store):
        self.path = store.meta / 'guard-devices.sqlite'
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        with self.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS devices(
                id TEXT PRIMARY KEY, name TEXT, kind TEXT, mode TEXT, state TEXT,
                version INTEGER DEFAULT 1, policy TEXT, ticket TEXT, code TEXT, pub TEXT,
                until INTEGER, last_seen INTEGER DEFAULT 0, ip TEXT DEFAULT '',
                mount TEXT, pending TEXT, deadline INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS credentials(
                access TEXT PRIMARY KEY, device TEXT, secret TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS proofs(nonce TEXT PRIMARY KEY, expires INTEGER);
              CREATE TABLE IF NOT EXISTS proposals(
                device TEXT PRIMARY KEY, attempt TEXT, revision INTEGER, mode TEXT,
                policy TEXT, code TEXT, expires INTEGER, outcome TEXT);
              CREATE TABLE IF NOT EXISTS owner_edits(
                device TEXT PRIMARY KEY, mode TEXT, policy TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS ended_requests(
                device TEXT, attempt TEXT, expires INTEGER, PRIMARY KEY(device,attempt));
              CREATE TABLE IF NOT EXISTS host_labels(
                host TEXT PRIMARY KEY, version INTEGER, alias TEXT, accounts TEXT);
              CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value INTEGER);
              INSERT OR IGNORE INTO settings VALUES('legacy',1);
              CREATE TABLE IF NOT EXISTS history(
                seq INTEGER PRIMARY KEY, stamp INTEGER, device TEXT, action TEXT, ip TEXT);
            """)

            # Retire unconfirmed mounts and any outstanding legacy edits atomically.
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM proposals WHERE mode!='confirm'")
            db.execute("DELETE FROM owner_edits WHERE mode!='confirm' AND device IN (SELECT id FROM devices WHERE kind='windows')")
            db.execute("""DELETE FROM credentials WHERE device IN
                          (SELECT id FROM devices WHERE kind='windows' AND mode!='confirm')""")
            db.execute("""UPDATE devices SET mode='confirm', mount=NULL, pending=NULL,
                          deadline=0, until=0, version=version+1
                          WHERE kind='windows' AND mode!='confirm'""")
            for row in db.execute("SELECT id,policy FROM devices").fetchall():
                policy=json.loads(row['policy'])
                if 'overwrite' in policy['rights'] and 'delete' not in policy['rights']:
                    policy['rights'].remove('overwrite')
                    db.execute('UPDATE devices SET policy=?,version=version+1 WHERE id=?',
                               (json.dumps(policy),row['id']))

    def hosts(self, sources, edit=None):
        """Non-secret names shown only on the physical display. No Windows credentials."""
        with self.db(write=edit is not None) as db:
            if edit is not None:
                key=edit.get('host')
                require(isinstance(key,str) and key in sources and re.fullmatch('[a-f0-9]{32}',key))
                alias,accounts=edit.get('alias'),edit.get('accounts')
                require(isinstance(accounts,list) and len(accounts)<=8)
                for label in [alias]+accounts:
                    require(isinstance(label,str) and label.isprintable() and len(label)<=48 and label.strip()==label)
                require(all(accounts) and len(set(a.casefold() for a in accounts))==len(accounts))
                row=db.execute('SELECT version FROM host_labels WHERE host=?',(key,)).fetchone()
                version=row[0] if row else 0
                require(edit.get('revision')==version)
                db.execute('INSERT OR REPLACE INTO host_labels VALUES(?,?,?,?)',
                           (key,version+1,alias,json.dumps(accounts)))
            saved={r['host']:r for r in db.execute('SELECT * FROM host_labels')}
            return dict(hosts=[dict(h,id=k,alias=saved[k]['alias'] if k in saved else '',
                         revision=saved[k]['version'] if k in saved else 0,
                         accounts=json.loads(saved[k]['accounts']) if k in saved else [])
                         for k,h in sources.items()])

    @contextmanager
    def db(self, write=True):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield db
        finally:
            db.close()

    @staticmethod
    def event(db, did, action, ip=''):
        db.execute('INSERT INTO history(stamp,device,action,ip) VALUES(?,?,?,?)',
                   (int(time.time()), did, action, ip))
        db.execute('DELETE FROM history WHERE seq <= last_insert_rowid()-4096')

    @staticmethod
    def clean(db, now):
        db.execute("DELETE FROM proposals WHERE expires<=?",(now-300,))
        db.execute("DELETE FROM owner_edits WHERE expires<=?",(now,))
        # Never turn an expired open retry into a second request.
        db.execute('DELETE FROM ended_requests WHERE expires<=?', (now,))
        db.execute("INSERT OR REPLACE INTO ended_requests SELECT id,pending,? FROM devices WHERE pending IS NOT NULL AND deadline<=?",(now+300,now))
        db.execute("UPDATE devices SET state='blocked',version=version+1 WHERE state='pending' AND ticket IS NULL AND mount IS NULL AND until<=?",(now,))
        db.execute("DELETE FROM devices WHERE state IN ('pair','pending','ready') AND until<=?", (now,))
        db.execute('DELETE FROM credentials WHERE expires<=?', (now,))
        db.execute('DELETE FROM proofs WHERE expires<=?', (now,))
        db.execute("UPDATE devices SET pending=NULL,version=version+1 WHERE pending IS NOT NULL AND deadline<=?", (now,))

    @staticmethod
    def policy(data, allowed):
        rights, volumes = data.get('rights'), data.get('volumes')
        require(isinstance(rights, list) and all(v in RIGHTS for v in rights))
        require(isinstance(volumes, list) and 0 < len(volumes) <= 16 and
                all(isinstance(v, str) and v in allowed for v in volumes))
        require('overwrite' not in rights or {'upload','delete'}.issubset(rights))
        return json.dumps(dict(rights=sorted(set(rights)), volumes=sorted(set(volumes))))

    @staticmethod
    def get(db, did):
        require(isinstance(did, str))
        row = db.execute('SELECT * FROM devices WHERE id=?', (did,)).fetchone()
        require(row is not None)
        return row

    @staticmethod
    def issue(db, did, expires):
        access, secret = 'TID'+secrets.token_hex(12).upper(), secrets.token_urlsafe(36)
        db.execute('INSERT INTO credentials VALUES(?,?,?,?)', (access, did, secret, expires))
        return dict(access=access, secret=secret, expires=expires)

    def owner(self, data, volumes):
        action, did, now = data.get('action'), data.get('id'), int(time.time())
        with self.db() as db:
            self.clean(db, now)
            if action == 'list':
                return dict(server_time=now,devices=[dict(public(r),connected=self.connected(r,now)) for r in db.execute('SELECT * FROM devices ORDER BY rowid DESC')],
                            volumes=volumes, legacy=bool(db.execute('SELECT value FROM settings').fetchone()[0]),
                            events=[dict(r) for r in db.execute('SELECT * FROM history ORDER BY seq DESC LIMIT 25')])
            if action == 'create':
                name, kind, mode = data.get('name'), data.get('kind'), data.get('mode')
                require(isinstance(name, str) and name.isprintable() and 0 < len(name.strip()) <= 32)
                require(kind in ('phone','windows') and mode in (('confirm',) if kind=='windows' else ('auto',)))
                require(db.execute("SELECT COUNT(*) FROM devices WHERE state!='revoked'").fetchone()[0] < 64)
                policy = self.policy(data, volumes)
                did, ticket = secrets.token_hex(16), secrets.token_urlsafe(32)
                code = '%06d' % secrets.randbelow(1000000)
                until = now + (TRANSFER_SECONDS if kind=='windows' else APPROVAL_SECONDS)
                db.execute('INSERT INTO devices(id,name,kind,mode,state,policy,ticket,code,until) VALUES(?,?,?,?,?,?,?,?,?)',
                           (did,name.strip(),kind,mode,'pair' if kind=='windows' else 'pending',policy,digest(ticket),code,until))
                self.event(db,did,'create')
                return dict(id=did,ticket=ticket,code=code,until=until,server_time=now)
            if action == 'disable_legacy':
                require(db.execute("SELECT 1 FROM devices WHERE state='active' AND last_seen>0").fetchone())
                db.execute("UPDATE settings SET value=0 WHERE key='legacy'")
                self.event(db,'legacy','disable')
                return {}
            row = self.get(db, did)
            if action == 'claim':
                require(row['kind']=='phone' and row['state']=='ready' and
                        hmac.compare_digest(digest(str(data.get('ticket'))),row['ticket']))
                db.execute("UPDATE devices SET state='active',ticket=NULL,code=NULL,version=version+1 WHERE id=?", (did,))
                self.event(db,did,'claim')
                return self.issue(db,did,2**53-1)
            require(data.get('version') == row['version'] and row['state']!='revoked')
            if action == 'edit':
                policy = self.policy(data, set(volumes) | set(public(row)['volumes']))
                mode = data.get('mode')
                require(mode in (('confirm',) if row['kind']=='windows' else ('auto',)))
                # Any expansion must be approved again on the panel.
                require(row['state'] in ('active','blocked'))
                require(not row['pending'])
                db.execute("INSERT OR REPLACE INTO owner_edits VALUES(?,?,?,?)",(did,mode,policy,now+APPROVAL_SECONDS))
                db.execute("UPDATE devices SET state='pending',until=?,code=?,mount=NULL,pending=NULL,version=version+1 WHERE id=?",
                           (now+APPROVAL_SECONDS,'%06d' % secrets.randbelow(1000000),did))
                if row['kind']=='windows':
                    db.execute('DELETE FROM credentials WHERE device=?',(did,))
            else:
                self.change(db,row,action)
            self.event(db,did,action)
            if action=='edit':return dict(until=now+APPROVAL_SECONDS,server_time=now,code=self.get(db,did)['code'])
            return {}

    @staticmethod
    def change(db,row,action):
        require(action in ('block','revoke'))
        did=row['id']
        if action=='block':
            require(row['state']=='active')
            db.execute("UPDATE devices SET state='blocked',mount=NULL,pending=NULL,version=version+1 WHERE id=?",(did,))
        else:
            db.execute("UPDATE devices SET state='revoked',ticket=NULL,pub=NULL,mount=NULL,pending=NULL,version=version+1 WHERE id=?",(did,))
        if action=='revoke' or row['kind']=='windows':
            db.execute('DELETE FROM credentials WHERE device=?',(did,))

    @staticmethod
    def connected(row,now):
        if row['state']!='active':return False
        if row['kind']=='phone':return row['last_seen']>now-120
        return bool(row['mount'] and row['last_seen']>now-50 and
                    (row['mode']!='confirm' or row['until']>now))

    @staticmethod
    def proposal(db,row,now):
        if not row['pending']:return None
        return db.execute("""SELECT * FROM proposals WHERE device=? AND attempt=? AND revision=?
                          AND outcome='pending' AND expires>?""",
                          (row['id'],row['pending'],row['version'],now)).fetchone()

    def panel(self,data):
        action, now = data.get('action'), int(time.time())
        if action=='overview':
            with self.db(False) as db:
                rows=db.execute("""SELECT id,version,state,kind,mount,last_seen,mode,until,pending,deadline
                   FROM devices WHERE state IN ('pending','active') ORDER BY rowid DESC""").fetchall()
                request=next((r for r in rows if (r['state']=='pending' and r['until']>now) or
                              (r['pending'] and r['deadline']>now)),None)
                return dict(connected=sum(self.connected(r,now) for r in rows),
                            request=(request['id']+':'+str(request['version'])) if request else '')
        with self.db() as db:
            self.clean(db,now)
            if action=='directory':
                return dict(clients=[dict(id=r['id'],name=r['name'],kind=r['kind'],
                    state=r['state'],connected=self.connected(r,now),ip=r['ip'])
                    for r in db.execute("SELECT * FROM devices WHERE state IN ('active','blocked') ORDER BY last_seen DESC,rowid DESC")])
            if action=='show':
                rows=db.execute("""SELECT * FROM devices WHERE state IN ('pending','active','blocked')
                     ORDER BY (state='pending' OR pending IS NOT NULL) DESC, rowid DESC""").fetchall()
                if not rows:
                    return dict(count=0)
                index=int(data.get('index',0)) % len(rows)
                if data.get('selected'):
                    index=next((i for i,r in enumerate(rows) if r['id']==data['selected']),None)
                    require(index is not None)
                row=rows[index]
                change=self.proposal(db,row,now)
                preview=public(row)
                edit=db.execute("SELECT * FROM owner_edits WHERE device=? AND expires>?",(row['id'],now)).fetchone()
                if edit and row['state']=='pending':
                    preview.update(mode=edit['mode'],**json.loads(edit['policy']))
                return dict(count=len(rows),index=index,server_time=now,device=preview,editing=bool(edit),
                            code=change['code'] if change else row['code'] if row['state']=='pending' else None,
                            change=dict(mode=change['mode'],rights=json.loads(change['policy'])['rights']) if change else None,
                            request=bool(row['pending']))
            row=self.get(db,data.get('id'))
            require(row['version']==data.get('version'))
            change=self.proposal(db,row,now)
            if change:
                require(row['state']=='active' and action in ('approve','reject'))
                if action=='approve':
                    db.execute('DELETE FROM credentials WHERE device=?',(row['id'],))
                    db.execute('UPDATE devices SET mode=?,policy=?,mount=NULL,until=0 WHERE id=?',
                               (change['mode'],change['policy'],row['id']))
                db.execute('UPDATE devices SET pending=NULL,deadline=0,version=version+1 WHERE id=?',(row['id'],))
                db.execute('UPDATE proposals SET outcome=? WHERE device=?',(action,row['id']))
                self.event(db,row['id'],'settings_'+action)
                return {}
            edit=db.execute('SELECT * FROM owner_edits WHERE device=?',(row['id'],)).fetchone()
            if edit and row['state']=='pending':
                require(action in ('approve','reject','revoke') and edit['expires']>now)
                db.execute('DELETE FROM owner_edits WHERE device=?',(row['id'],))
                if action=='approve':
                    db.execute('UPDATE devices SET mode=?,policy=? WHERE id=?',(edit['mode'],edit['policy'],row['id']))
                elif action=='reject':
                    db.execute("UPDATE devices SET state='blocked',until=0,version=version+1 WHERE id=?",(row['id'],))
                    self.event(db,row['id'],'reject')
                    return {}
            if action=='rights':
                require(row['state'] in ('active','blocked','pending'))
                mode=data.get('mode')
                require(mode in (('confirm',) if row['kind']=='windows' else ('auto',)))
                rights=data.get('rights')
                policy=self.policy(dict(rights=rights,volumes=public(row)['volumes']),public(row)['volumes'])
                db.execute('UPDATE devices SET mode=?,policy=?,version=version+1 WHERE id=?',(mode,policy,row['id']))
                if row['kind']=='windows' and row['state']=='active':
                    db.execute('DELETE FROM credentials WHERE device=?',(row['id'],))
                    db.execute('UPDATE devices SET mount=NULL,pending=NULL,deadline=0 WHERE id=?',(row['id'],))
            elif action=='approve':
                if row['pending']:
                    db.execute('DELETE FROM credentials WHERE device=?',(row['id'],))
                    require(row['state']=='active' and row['deadline']>now)
                    db.execute('UPDATE devices SET mount=pending,pending=NULL,deadline=0,until=?,version=version+1 WHERE id=?',(now+43200,row['id']))
                else:
                    require(row['state'] in ('pending','blocked'))
                    state='ready' if row['kind']=='phone' and row['ticket'] else 'active'
                    until=now+43200 if row['kind']=='windows' and row['mount'] else now+TRANSFER_SECONDS if state=='ready' else row['until']
                    db.execute('UPDATE devices SET state=?,until=?,version=version+1 WHERE id=?',(state,until,row['id']))
            elif action=='reject' and row['pending']:
                db.execute('INSERT OR REPLACE INTO ended_requests VALUES(?,?,?)',(row['id'],row['pending'],now+300))
                db.execute('UPDATE devices SET pending=NULL,version=version+1,deadline=0 WHERE id=?',(row['id'],))
            else:
                self.change(db,row,action)
            self.event(db,row['id'],action)
            return {}

    def windows(self,data,ip):
        now=int(time.time())
        did, action, mount, nonce, stamp = (data.get(k) for k in ('id','action','mount','nonce','stamp'))
        require(all(isinstance(x,str) and re.fullmatch('[a-f0-9]{32}',x) for x in (did,mount,nonce)))
        require(action in ('pair','status','open','lease','close','settings','preferences','decision','withdraw') and type(stamp) is int and abs(stamp-now)<=60)
        with self.db() as db:
            self.clean(db,now)
            row=self.get(db,did)
            require(row['kind']=='windows')
            if action=='pair':
                require(row['state']=='pair' and hmac.compare_digest(digest(str(data.get('ticket'))),row['ticket']))
                key=data.get('key')
            else:
                require(row['state'] in ('pending','active'))
                key=row['pub']
            require(isinstance(key,str) and isinstance(data.get('proof'),str))
            mode=data.get('mode')
            require(mode in MODES)
            message=f'TID1|{action}|{did}|{mount}|{nonce}|{stamp}|{mode}'
            if action=='settings':
                require(mode=='confirm')
                rights=data.get('rights')
                require(isinstance(rights,list) and all(v in RIGHTS for v in rights) and len(rights)<=len(RIGHTS))
                require(data.get('revision')==row['version'])
                message+='|'+str(row['version'])+'|'+','.join(sorted(set(rights)))
            verify(key,data['proof'],message)
            require(not db.execute('SELECT 1 FROM proofs WHERE nonce=?',(nonce,)).fetchone())
            db.execute('INSERT INTO proofs VALUES(?,?)',(nonce,now+125))
            if action in ('preferences','settings','decision','withdraw'):
                require(row['state']=='active')
                if action=='preferences':
                    return dict(mode=row['mode'],rights=public(row)['rights'],revision=row['version'])
                if action=='settings':
                    require(not row['pending'] and row['mount']!=mount)
                    volumes=public(row)['volumes']
                    policy=self.policy(dict(rights=rights,volumes=volumes),volumes)
                    code='%06d'%secrets.randbelow(1000000)
                    end=now+APPROVAL_SECONDS
                    db.execute("INSERT OR REPLACE INTO proposals VALUES(?,?,?,?,?,?,?,'pending')",
                               (did,mount,row['version']+1,mode,policy,code,end))
                    db.execute('UPDATE devices SET pending=?,deadline=?,version=version+1 WHERE id=?',(mount,end,did))
                    self.event(db,did,'settings_request',ip)
                    return dict(code=code,wait=True,approval_until=end,server_time=now)
                change=db.execute('SELECT * FROM proposals WHERE device=? AND attempt=?',(did,mount)).fetchone()
                require(change)
                if change['outcome']!='pending':
                    return dict(outcome=change['outcome'],mode=row['mode'])
                if not self.proposal(db,row,now) or row['pending']!=mount:
                    return dict(expired=True)
                if action=='withdraw':
                    db.execute('UPDATE devices SET pending=NULL,deadline=0,version=version+1 WHERE id=?',(did,))
                    db.execute("UPDATE proposals SET outcome='reject' WHERE device=?",(did,))
                    return dict(outcome='reject')
                return dict(wait=True,approval_until=change['expires'],server_time=now)
            if action=='pair':
                db.execute("UPDATE devices SET pub=?,ip=?,state='pending',ticket=NULL,mount=?,until=?,version=version+1 WHERE id=?",(key,ip,mount,now+APPROVAL_SECONDS,did))
                self.event(db,did,'pair',ip)
                return dict(code=row['code'],mode=row['mode'],approval_until=now+APPROVAL_SECONDS,server_time=now)
            if action=='status':
                if row['state']=='active' and row['mount']==mount and row['last_seen']<=now-12:
                    db.execute('UPDATE devices SET last_seen=? WHERE id=?',(now,did))
                return dict(wait=row['state']!='active' or row['mount']!=mount,mode=row['mode'])
            require(mode==row['mode']=='confirm')
            if action=='close':
                require(not self.proposal(db,row,now) or row['pending']!=mount)
                if row['state']=='pending' and row['mount']==mount:
                    db.execute("DELETE FROM devices WHERE id=?", (did,))
                    return {}
                if row['pending']==mount:
                    db.execute('UPDATE devices SET pending=NULL,deadline=0,version=version+1 WHERE id=?',(did,))
                if row['mount']==mount:
                    db.execute('DELETE FROM credentials WHERE device=?',(did,))
                    db.execute('UPDATE devices SET mount=NULL WHERE id=?',(did,))
                    self.event(db,did,'close',ip)
                return {}
            if row['state']=='pending':
                return dict(wait=True,mode=row['mode'],approval_until=row['until'],server_time=now)
            if action=='lease':
                require(row['mount']==mount and (mode!='confirm' or row['until']>now))
            if action=='open' and self.proposal(db,row,now):
                require(row['mount']==mount)
            if row['mount']!=mount or row['until']<=now:
                if db.execute('SELECT 1 FROM ended_requests WHERE device=? AND attempt=?',(did,mount)).fetchone():
                    return dict(wait=True,expired=True,mode=mode)
                deadline=row['deadline']
                if not row['pending']:
                    require(row['deadline']<=now)
                    deadline=now+APPROVAL_SECONDS
                    db.execute('UPDATE devices SET pending=?,deadline=?,ip=?,version=version+1 WHERE id=?',(mount,deadline,ip,did))
                    self.event(db,did,'request',ip)
                return dict(wait=True,mode=row['mode'],approval_until=deadline,server_time=now)
            if action=='open':
                db.execute('UPDATE devices SET last_seen=? WHERE id=?',(now,did))
                if row['mount']!=mount:
                    db.execute('DELETE FROM credentials WHERE device=?',(did,))
                    db.execute('UPDATE devices SET mount=? WHERE id=?',(mount,did))
                return dict(wait=False,mode=mode)
            require(db.execute('SELECT count(*) FROM credentials WHERE device=?',(did,)).fetchone()[0]<10)
            db.execute('UPDATE devices SET mount=? WHERE id=?',(mount,did))
            self.event(db,did,'lease',ip)
            return dict(mode=row['mode'],**self.issue(db,did,now+300))

    def lookup(self, access, legacy=False):
        with self.db(False) as db:
            if legacy:
                require(db.execute('SELECT value FROM settings').fetchone()[0])
                return None
            row=db.execute("""SELECT d.*,c.secret FROM devices d JOIN credentials c ON d.id=c.device
                       WHERE c.access=? AND c.expires>? AND d.state='active'""",(access,int(time.time()))).fetchone()
            require(row is not None)
            if row['kind']=='windows':
                require(row['mount'] and (row['mode']!='confirm' or row['until']>time.time()))
            return dict(secret=row['secret'],mount=row['mount'],**public(row))

    def continuing(self,device):
        with self.db(False) as db:
            row=self.get(db,device['id'])
            return (row['state']=='active' and row['version']==device['version']
                    and row['mount']==device['mount'] and
                    (row['mode']!='confirm' or row['until']>time.time()))


    def seen(self, device, ip):
        now=int(time.time())
        if device and (device['ip']!=ip or device['last_seen']+60<=now):
            with self.db() as db:
                db.execute('UPDATE devices SET ip=?, last_seen=? WHERE id=?',(ip,now,device['id']))
                if device['ip']!=ip or device['last_seen']+900<=now:
                    self.event(db,device['id'],'access',ip)


def volume_key(v):
    vid=v['id']
    # Previous Windows connectors reused both the USB profile and the drive
    # letter across PCs. Bind these to this connection only.
    if vid.startswith('host_') and not re.fullmatch('host_[a-f0-9]{32}_v2[a-f0-9]{24}',vid):
        generation=v.get('generation')
        require(isinstance(generation,str) and re.fullmatch('[a-f0-9]{32}',generation))
        return vid+'@'+generation
    return vid


def client_ip(handler):
    value=handler.client_address[0]
    if value in ('127.0.0.1','::1'):
        value=handler.headers.get('X-TID-Client',value)
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return 'unknown'
