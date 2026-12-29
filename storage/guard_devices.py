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
import guard_tpm as tpm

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
        self.store=store
        self.activity=Activity(store,'web')
        self.path = store.meta / 'guard-devices.sqlite'
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS guest_devices(
                    device TEXT PRIMARY KEY, scope TEXT NOT NULL, ceiling TEXT NOT NULL, valid INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS devices(
                id TEXT PRIMARY KEY, name TEXT, kind TEXT, mode TEXT, state TEXT,
                version INTEGER DEFAULT 1, policy TEXT, ticket TEXT, code TEXT, pub TEXT,
                until INTEGER, last_seen INTEGER DEFAULT 0, ip TEXT DEFAULT '',
                mount TEXT, pending TEXT, deadline INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS credentials(
                access TEXT PRIMARY KEY, device TEXT, secret TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS usb_credentials(
                access TEXT PRIMARY KEY, device TEXT UNIQUE, secret TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS usb_hosts(
                device TEXT PRIMARY KEY, connection TEXT NOT NULL, monitor TEXT NOT NULL);
              CREATE TRIGGER IF NOT EXISTS revoke_usb_host
              AFTER UPDATE OF state ON devices WHEN NEW.state='revoked'
              BEGIN DELETE FROM usb_hosts WHERE device=OLD.id; END;
              CREATE TRIGGER IF NOT EXISTS revoke_usb_connection
              AFTER UPDATE OF state ON devices WHEN NEW.state='revoked'
              BEGIN DELETE FROM usb_credentials WHERE device=OLD.id; END;
              CREATE TABLE IF NOT EXISTS ek_pending(device TEXT PRIMARY KEY, mount TEXT, pin TEXT,
                  expected BLOB, expires INTEGER, valid_until INTEGER);
              CREATE TABLE IF NOT EXISTS ek_verified(device TEXT PRIMARY KEY, pin TEXT, verified INTEGER,
                  valid_until INTEGER);
              CREATE TABLE IF NOT EXISTS tpm_pins(device TEXT PRIMARY KEY, pin TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS remembered_windows(device TEXT PRIMARY KEY, pin TEXT NOT NULL);
              CREATE TRIGGER IF NOT EXISTS clear_device_trust
              AFTER UPDATE OF state ON devices WHEN NEW.state IN ('blocked','revoked')
              BEGIN DELETE FROM remembered_windows WHERE device=OLD.id; END;
              CREATE TRIGGER IF NOT EXISTS delete_device_trust
              AFTER DELETE ON devices
              BEGIN DELETE FROM remembered_windows WHERE device=OLD.id; END;
              CREATE TABLE IF NOT EXISTS tpm_candidates(
                device TEXT PRIMARY KEY, pin TEXT, pub TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS tpm_challenges(
                device TEXT PRIMARY KEY, mount TEXT, pub TEXT, nonce BLOB, expires INTEGER);
              CREATE TABLE IF NOT EXISTS tpm_sessions(
                device TEXT, mount TEXT, pin TEXT, pub TEXT, expires INTEGER, PRIMARY KEY(device,mount));
              CREATE TRIGGER IF NOT EXISTS forget_tpm_mount
              AFTER UPDATE OF mount ON devices
              WHEN OLD.mount IS NOT NULL AND NEW.mount IS NOT OLD.mount
              BEGIN
                DELETE FROM tpm_sessions WHERE device=OLD.id AND mount=OLD.mount;
                DELETE FROM tpm_challenges WHERE device=OLD.id AND mount=OLD.mount;
              END;
              CREATE TABLE IF NOT EXISTS proofs(nonce TEXT PRIMARY KEY, expires INTEGER);
              CREATE TABLE IF NOT EXISTS proposals(
                device TEXT PRIMARY KEY, attempt TEXT, revision INTEGER, mode TEXT,
                policy TEXT, code TEXT, expires INTEGER, outcome TEXT);
              CREATE TABLE IF NOT EXISTS owner_edits(
                device TEXT PRIMARY KEY, mode TEXT, policy TEXT, expires INTEGER);
              CREATE TABLE IF NOT EXISTS ended_requests(
                device TEXT, attempt TEXT, expires INTEGER, PRIMARY KEY(device,attempt));
              CREATE TABLE IF NOT EXISTS host_labels(
                host TEXT PRIMARY KEY, version INTEGER, alias TEXT);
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
                alias=edit.get('alias')
                require(isinstance(alias,str) and (not alias or alias.isprintable()) and len(alias)<=48 and alias.strip()==alias)
                require(not (set(edit)-{'op','action','host','alias','revision'}))
                row=db.execute('SELECT version FROM host_labels WHERE host=?',(key,)).fetchone()
                version=row[0] if row else 0
                require(edit.get('revision')==version)
                db.execute('INSERT OR REPLACE INTO host_labels(host,version,alias) VALUES(?,?,?)',
                           (key,version+1,alias))
            saved={r['host']:r for r in db.execute('SELECT * FROM host_labels')}
            return dict(hosts=[dict(h,id=k,alias=saved[k]['alias'] if k in saved else '',
                         revision=saved[k]['version'] if k in saved else 0)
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
        for table in ('ek_pending','tpm_candidates','tpm_challenges','tpm_sessions'):
            db.execute(f'DELETE FROM {table} WHERE expires<=?', (now,))
        db.execute("DELETE FROM proposals WHERE expires<=?",(now-300,))
        db.execute("DELETE FROM owner_edits WHERE expires<=?",(now,))
        # Never turn an expired open retry into a second request.
        db.execute('DELETE FROM ended_requests WHERE expires<=?', (now,))
        db.execute("INSERT OR REPLACE INTO ended_requests SELECT id,pending,? FROM devices WHERE pending IS NOT NULL AND deadline<=?",(now+300,now))
        db.execute("UPDATE devices SET state='blocked',version=version+1 WHERE state='pending' AND ticket IS NULL AND mount IS NULL AND until<=?",(now,))
        db.execute("DELETE FROM devices WHERE state IN ('pair','pending','ready') AND until<=?", (now,))
        db.execute('DELETE FROM credentials WHERE expires<=?', (now,))
        db.execute('DELETE FROM ek_verified WHERE valid_until<=?', (now,))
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

    @staticmethod
    def guest_valid(db, did, rights=()):
        grant=db.execute("SELECT ceiling,valid FROM guest_devices WHERE device=?",(did,)).fetchone()
        return grant is None or (grant['valid']>time.time() and set(rights)<=set(json.loads(grant['ceiling'])))

    def sync_guests(self, scopes):
        now=int(time.time())
        active=False
        with self.db() as db:
            for r in db.execute("SELECT g.*,d.state FROM guest_devices g LEFT JOIN devices d ON g.device=d.id").fetchall():
                did,scope=r['device'],r['scope']
                if not r['state'] or r['state']=='revoked':
                    db.execute('DELETE FROM guest_devices WHERE device=?',(did,))
                elif scope not in scopes:
                    self.change(db,self.get(db,did),'revoke')
                    self.event(db,did,'revoke')
                else:
                    active=True
                    db.execute('UPDATE guest_devices SET valid=? WHERE device=?',(min(now+30,scopes[scope]),did))
        return dict(active=active)

    def usb_pair(self, data, ip):
        """Only called on the separate physical USB listener. No web claim."""
        now=int(time.time())
        with self.db() as db:
            self.clean(db,now)
            host=data.get('action') in ('host_begin','host_claim')
            if data.get('action') in ('usb_begin','host_begin'):
                name=data.get('name')
                require(isinstance(name,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,30}',name))
                require(not db.execute("SELECT 1 FROM devices WHERE kind='usb' AND state IN ('pending','ready')").fetchone())
                require(not db.execute("SELECT 1 FROM history WHERE action='usb_begin' AND stamp>?",(now-15,)).fetchone())
                require(db.execute("SELECT COUNT(*) FROM devices WHERE state!='revoked'").fetchone()[0]<64)
                did,ticket,code=secrets.token_hex(16),secrets.token_urlsafe(32),'%06d'%secrets.randbelow(1000000)
                policy=self.policy(dict(rights=list(RIGHTS),volumes=['builtin','sd']),{'builtin','sd'})
                if host:
                    require(db.execute('SELECT count(*) FROM usb_hosts').fetchone()[0]<16)
                    policy=json.dumps(dict(usb_host=True,rights=[],volumes=[]))
                db.execute("""INSERT INTO devices(id,name,kind,mode,state,policy,ticket,code,until,ip)
                        VALUES(?,?,'usb','auto','pending',?,?,?,?,?)""",
                        (did,name,policy,digest(ticket),code,now+APPROVAL_SECONDS,ip))
                self.event(db,did,'usb_begin',ip)
                return dict(id=did,ticket=ticket,code=code,seconds=APPROVAL_SECONDS)
            require(data.get('action') in ('usb_claim','host_claim'))
            row=self.get(db,data.get('id'))
            require(row['kind']=='usb' and row['ip']==ip and row['ticket'] and row['until']>now
                    and hmac.compare_digest(row['ticket'],digest(str(data.get('ticket')))))
            require(host == bool(public(row).get('usb_host')))
            if row['state']=='pending':return dict(wait=True)
            require(row['state']=='ready')
            db.execute("UPDATE devices SET state='active',ticket=NULL,code=NULL,until=0,version=version+1 WHERE id=?",(row['id'],))
            self.event(db,row['id'],'claim',ip)
            if host:
                # This grant only lets the PC serve its own selected resources.
                # Never return a pre-existing PC profile or create an S3 key.
                from exchange_windows import WindowsSetup
                setup=WindowsSetup(self.store,None,None)
                require(setup.usb_host_ipv4==ip and ipaddress.IPv4Address(ip).is_private)
                did=row['id']
                cert=setup._certificate(did)
                profile=dict(host_id=did,host_label=row['name'],usb_kvm_ipv4=setup.usb_kvm_ipv4,
                             usb_host_ipv4=ip,port=28507,username='kvm-'+did[:12],
                             password=secrets.token_urlsafe(48),tls_certificate_sha256=cert['tls_certificate_sha256'])
                monitor=secrets.token_urlsafe(48)
                db.execute('INSERT INTO usb_hosts VALUES(?,?,?)',(did,json.dumps(profile),monitor))
                return dict(wait=False,host={**profile,**cert},monitor=monitor)
            # A rollback to a version with no USB support must never make
            # a USB credential usable through the internet S3 listener.
            access,secret='TID'+secrets.token_hex(12).upper(),secrets.token_urlsafe(36)
            db.execute("INSERT INTO usb_credentials VALUES(?,?,?,?)",(access,row['id'],secret,2**53-1))
            return dict(wait=False,access=access,secret=secret)

    def owner(self, data, volumes, *, guest=None, ceiling=(), valid=None):
        action, did, now = data.get('action'), data.get('id'), int(time.time())
        with self.db() as db:
            self.clean(db, now)
            if guest is not None:
                require(isinstance(guest,str) and len(guest)==40 and all(c in '0123456789abcdef' for c in guest))
                require(set(ceiling)<=set(RIGHTS) and action in ('list','create','claim','block','revoke'))
                if action=='list':
                    rows=db.execute("SELECT d.* FROM devices d JOIN guest_devices g ON d.id=g.device WHERE g.scope=? AND g.valid>? AND d.state!='revoked' ORDER BY d.rowid DESC",(guest,now))
                    return dict(server_time=now,devices=[self.list_entry(db,r,now) for r in rows],
                                volumes=volumes,ceiling=list(ceiling),events=[])
                if action!='create':
                    require(db.execute("SELECT 1 FROM guest_devices WHERE device=? AND scope=? AND valid>?",(did,guest,now)).fetchone())
            if action == 'list':
                return dict(server_time=now,devices=[self.list_entry(db,r,now) for r in db.execute('SELECT * FROM devices ORDER BY rowid DESC')],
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
                if guest is not None:
                    require(set(data['rights'])<=set(ceiling) and type(valid)==int and valid>now)
                    db.execute("INSERT INTO guest_devices VALUES(?,?,?,?)",(did,guest,json.dumps(ceiling),min(valid,now+30)))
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
                require(row['kind']!='usb')
                policy = self.policy(data, set(volumes) | set(public(row)['volumes']))
                require(self.guest_valid(db,did,data['rights']))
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
        if row['kind']=='windows':
            for table in ('ek_pending','ek_verified','tpm_candidates','tpm_challenges','tpm_sessions'):
                db.execute(f'DELETE FROM {table} WHERE device=?',(did,))
            if action=='revoke':
                db.execute('DELETE FROM tpm_pins WHERE device=?',(did,))
        if action=='revoke' or row['kind']=='windows':
            db.execute('DELETE FROM credentials WHERE device=?',(did,))

    @staticmethod
    def factory_verified(db,row,now):
        return tpm.factory_verified(db,row['id'],now)

    @staticmethod
    def owner_pc(db,row):
        return row['kind']=='windows' and not db.execute(
            'SELECT 1 FROM guest_devices WHERE device=?',(row['id'],)).fetchone()

    def remembered(self,db,row):
        return (row['state']=='active' and self.owner_pc(db,row) and bool(db.execute(
            '''SELECT 1 FROM remembered_windows JOIN tpm_pins USING(device,pin)
               WHERE device=?''',(row['id'],)).fetchone()))

    def remember(self,db,row,now):
        # Called only by the physical panel, never by a Windows or web request.
        require(self.owner_pc(db,row) and self.factory_verified(db,row,now))
        db.execute('''INSERT OR REPLACE INTO remembered_windows
                      SELECT device,pin FROM tpm_pins WHERE device=?''',(row['id'],))
        self.event(db,row['id'],'remember_pc')

    @staticmethod
    def extend_mount(db,did,mount,now):
        db.execute('UPDATE tpm_sessions SET expires=? WHERE device=? AND mount=?',
                   (now+43200,did,mount))
        db.execute('UPDATE devices SET until=? WHERE id=?',(now+43200,did))

    def list_entry(self,db,row,now):
        item=dict(public(row),connected=self.connected(row,now))
        if row['kind']=='windows':
            item['ek_verified']=self.factory_verified(db,row,now)
            item['remembered']=self.remembered(db,row)
            item['tpm_pinned']=tpm.policy(db,row,row['mount'],now)['tpm_required']
            if row['state']=='pending' and row['mount']:
                item['check_code']=row['code']
        return item

    @staticmethod
    def connected(row,now):
        if row['state']!='active':return False
        if row['kind'] in ('phone','usb'):return row['last_seen']>now-120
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
        if action=='guest_sync':return self.sync_guests(data['scopes'])
        if action=='overview':
            with self.db(False) as db:
                rows=db.execute("""SELECT id,version,state,kind,mount,last_seen,mode,until,pending,deadline,name
                   FROM devices WHERE state IN ('pending','active') ORDER BY rowid DESC""").fetchall()
                request=next((r for r in rows if (r['state']=='pending' and r['until']>now) or
                              (r['pending'] and r['deadline']>now)),None)
                events=[dict(r) for r in db.execute('''SELECT h.seq,h.device,h.action,d.name,d.kind FROM history h
                    JOIN devices d ON h.device=d.id WHERE h.seq>(SELECT coalesce(max(seq),0)-32 FROM history)
                    AND h.action IN ('claim','settings_approve','rights','volume_rights','revoke','block',
                        'remember','forget_trust','approve','reject','settings_reject','disconnect','close','restore','create')
                    ORDER BY h.seq DESC LIMIT 5''')]
                return dict(events=events,transfers=self.activity.snapshot(),connected=sum(self.connected(r,now) for r in rows),
                            request_name=request['name'] if request else '',
                            request_kind=request['kind'] if request else '',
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
                if self.owner_pc(db,row):
                    preview.update(remembered=self.remembered(db,row),
                                   can_remember=self.factory_verified(db,row,now),
                                   initial_pair=bool(row['state']=='pending' and row['mount'] and not edit))
                if edit and row['state']=='pending':
                    preview.update(mode=edit['mode'],**json.loads(edit['policy']))
                return dict(count=len(rows),index=index,server_time=now,device=preview,connected=self.connected(row,now),editing=bool(edit),
                            code=change['code'] if change else row['code'] if row['state']=='pending' or row['pending'] else None,
                            change=dict(mode=change['mode'],rights=json.loads(change['policy'])['rights']) if change else None,
                            request=bool(row['pending']))
            row=self.get(db,data.get('id'))
            if public(row).get('usb_host'):
                require(action in ('block','revoke','approve','reject'))
            if action not in ('block','revoke','reject'):require(self.guest_valid(db,row['id'],data.get('rights',())))
            require(row['version']==data.get('version'))
            change=self.proposal(db,row,now)
            if change:
                require(row['state']=='active' and action in ('approve','reject'))
                if action=='approve':
                    require(tpm.allowed(db,row,row['pending'],now))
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
            if action=='volume_rights':
                require(row['state'] in ('active','blocked') and not row['pending'])
                current=public(row)
                volume=data.get('volume')
                require(isinstance(volume,str) and volume in current['volumes'])
                allowed=json.loads(self.policy(dict(rights=data.get('rights'),volumes=[volume]),[volume]))['rights']
                scopes={v:current.get('volume_rights',{}).get(v,current['rights']) for v in current['volumes']}
                scopes[volume]=allowed
                # A reader without per-drive support sees only the common subset.
                common=sorted(set.intersection(*(set(value) for value in scopes.values())))
                policy=json.dumps(dict(rights=common,volumes=current['volumes'],volume_rights=scopes))
                db.execute('UPDATE devices SET policy=?,version=version+1 WHERE id=?',(policy,row['id']))
            elif action=='remember':
                require(row['state']=='active' and not row['pending'] and not edit)
                self.remember(db,row,now)
                db.execute('UPDATE devices SET version=version+1 WHERE id=?',(row['id'],))
            elif action in ('disconnect','forget_trust'):
                require(row['kind']=='windows' and row['state']=='active' and not row['pending'])
                if action=='forget_trust':require(self.remembered(db,row))
                db.execute('DELETE FROM remembered_windows WHERE device=?',(row['id'],))
                db.execute('DELETE FROM credentials WHERE device=?',(row['id'],))
                db.execute('UPDATE devices SET mount=NULL,until=0,version=version+1 WHERE id=?',(row['id'],))
            elif action=='rights':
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
                    require(tpm.allowed(db,row,row['pending'],now))
                    db.execute('UPDATE tpm_sessions SET expires=? WHERE device=? AND mount=?',
                               (now+43200,row['id'],row['pending']))
                    db.execute('UPDATE devices SET mount=pending,pending=NULL,deadline=0,until=?,version=version+1 WHERE id=?',(now+43200,row['id']))
                else:
                    require(row['state'] in ('pending','blocked'))
                    state='ready' if row['kind'] in ('phone','usb') and row['ticket'] else 'active'
                    until=now+43200 if row['kind']=='windows' and row['mount'] else now+TRANSFER_SECONDS if state=='ready' else row['until']
                    if row['kind']=='windows' and row['mount']:
                        require(tpm.confirm_pair(db,row,now,until))
                        if data.get('remember') is True and not edit:
                            self.remember(db,row,now)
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
        require(action in ('ek_begin','ek_finish','challenge','attest','pair','status','open','restore','lease','close','settings','preferences','decision','withdraw') and type(stamp) is int and abs(stamp-now)<=60)
        with self.db() as db:
            self.clean(db,now)
            row=self.get(db,did)
            require(self.guest_valid(db,did))
            require(row['kind']=='windows')
            if action=='pair':
                require(row['state']=='pair' and row['ticket'] and hmac.compare_digest(digest(str(data.get('ticket'))),row['ticket']))
                key=data.get('key')
            else:
                require(row['state'] in ('pending','active') or
                        (row['state']=='pair' and row['mount']==mount and
                         action in ('ek_begin','ek_finish','close')))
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
            if action in ('ek_begin','ek_finish'):
                require(row['state'] in ('active','pair') and mode==row['mode']=='confirm')
                if action=='ek_begin':
                    certs=data.get('certs')
                    require(isinstance(certs,list) and len(certs)==3)
                    fields=[data.get('ak'),*certs]
                else:
                    fields=[data.get(k) for k in ('ak','subject','signed','signature')]
                require(all(isinstance(x,str) and x.isascii() and '|' not in x for x in fields))
                message+='|'+tpm.sha('|'.join(fields).encode('ascii')).hex()
            verify(key,data['proof'],message)
            require(not db.execute('SELECT 1 FROM proofs WHERE nonce=?',(nonce,)).fetchone())
            db.execute('INSERT INTO proofs VALUES(?,?)',(nonce,now+125))
            if action in ('ek_begin','ek_finish'):
                import guard_factory
                try:
                    result=guard_factory.exchange(db,row,data,now)
                    if row['state']=='pair' and action=='ek_finish':
                        end=now+APPROVAL_SECONDS
                        db.execute("UPDATE tpm_sessions SET expires=? WHERE device=? AND mount=?",(end,did,mount))
                        db.execute("UPDATE devices SET state='pending',until=?,version=version+1 WHERE id=?",(end,did))
                        result.update(approval_until=end,server_time=now)
                    return result
                except guard_factory.INVALID:
                    require(False)
            if action in ('challenge','attest'):
                require(row['state']=='active' and mode==row['mode']=='confirm')
                try:
                    from cryptography.exceptions import InvalidSignature
                    result=tpm.exchange(db,row,data,now)
                    if (action=='attest' and row['mount']==mount and 0<row['until']-now<=300
                            and self.remembered(db,row) and tpm.allowed(db,row,mount,now)):
                        self.extend_mount(db,did,mount,now)
                    return result
                except (ValueError,InvalidSignature):
                    require(False)
            if action in ('preferences','settings','decision','withdraw'):
                require(row['state']=='active')
                if action=='preferences':
                    return dict(mode=row['mode'],rights=public(row)['rights'],revision=row['version'],
                                remembered=self.remembered(db,row))
                if action=='settings':
                    require(tpm.allowed(db,row,mount,now))
                    require(not row['pending'] and row['mount']!=mount)
                    require(self.guest_valid(db,did,rights))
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
                from cryptography.exceptions import InvalidSignature
                require(isinstance(data.get('ticket'),str) and mode=='confirm')
                try:
                    salt,code=tpm.stage_pair(db,data,now+APPROVAL_SECONDS)
                except (ValueError,InvalidSignature):
                    require(False)
                db.execute("UPDATE devices SET pub=?,ip=?,code=?,state='pair',ticket=NULL,mount=?,until=?,version=version+1 WHERE id=?",(key,ip,code,mount,now+APPROVAL_SECONDS,did))
                self.event(db,did,'pair',ip)
                return dict(salt=salt,mode=row['mode'],ek_required=True,server_time=now)
            if action=='status':
                trusted=self.remembered(db,row)
                if row['state']=='active' and row['mount']==mount and row['last_seen']<=now-12:
                    db.execute('UPDATE devices SET last_seen=? WHERE id=?',(now,did))
                return dict(wait=row['state']!='active' or row['mount']!=mount,mode=row['mode'],
                            remembered=trusted,renew=bool(trusted and row['mount']==mount and 0<row['until']-now<=300),
                            pending=bool(row['pending'] or row['state']=='pending'),rights=public(row)['rights'],
                            ek_verified=self.factory_verified(db,row,now),
                            **tpm.policy(db,row,mount,now))
            require(mode==row['mode']=='confirm')
            if action=='close':
                db.execute('DELETE FROM tpm_sessions WHERE device=? AND mount=?',(did,mount))
                db.execute('DELETE FROM tpm_challenges WHERE device=? AND mount=?',(did,mount))
                require(not self.proposal(db,row,now) or row['pending']!=mount)
                if row['state'] in ('pair','pending') and row['mount']==mount:
                    db.execute("DELETE FROM devices WHERE id=?", (did,))
                    return {}
                if row['pending']==mount:
                    db.execute('UPDATE devices SET pending=NULL,deadline=0,version=version+1 WHERE id=?',(did,))
                if row['mount']==mount:
                    db.execute('DELETE FROM credentials WHERE device=?',(did,))
                    db.execute('UPDATE devices SET mount=NULL WHERE id=?',(did,))
                    self.event(db,did,'close',ip)
                return {}
            if action=='restore':
                require(self.remembered(db,row) and not row['pending'] and row['mount']!=mount)
                require(tpm.allowed(db,row,mount,now))
                require(not db.execute('SELECT 1 FROM ended_requests WHERE device=? AND attempt=?',
                                       (did,mount)).fetchone())
                db.execute('DELETE FROM credentials WHERE device=?',(did,))
                self.extend_mount(db,did,mount,now)
                db.execute('''UPDATE devices SET mount=?,last_seen=?,ip=?,version=version+1
                              WHERE id=?''',(mount,now,ip,did))
                self.event(db,did,'restore',ip)
                return dict(wait=False,mode=mode,remembered=True)
            if row['state']=='pending':
                return dict(wait=True,mode=row['mode'],approval_until=row['until'],server_time=now)
            require(tpm.allowed(db,row,mount,now))
            if action=='lease':
                require(row['mount']==mount and (mode!='confirm' or row['until']>now))
            if action=='open' and self.proposal(db,row,now):
                require(row['mount']==mount)
            if row['mount']!=mount or row['until']<=now:
                if db.execute('SELECT 1 FROM ended_requests WHERE device=? AND attempt=?',(did,mount)).fetchone():
                    return dict(wait=True,expired=True,mode=mode)
                # Only this attested mount may poll the digits shown on the KVM.
                require(not row['pending'] or row['pending']==mount)
                deadline=row['deadline']
                code=row['code']
                if not row['pending']:
                    require(row['deadline']<=now)
                    deadline=now+APPROVAL_SECONDS
                    code='%06d'%secrets.randbelow(1000000)
                    db.execute('UPDATE devices SET pending=?,deadline=?,code=?,ip=?,version=version+1 WHERE id=?',
                               (mount,deadline,code,ip,did))
                    self.event(db,did,'request',ip)
                return dict(wait=True,mode=row['mode'],code=code,approval_until=deadline,server_time=now)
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

    def lookup(self, access, legacy=False, *, usb=False):
        with self.db(False) as db:
            if legacy:
                require(not usb)
                require(db.execute('SELECT value FROM settings').fetchone()[0])
                return None
            table='usb_credentials' if usb else 'credentials'
            row=db.execute(f"""SELECT d.*,c.secret FROM devices d JOIN {table} c ON d.id=c.device
                       WHERE c.access=? AND c.expires>? AND d.state='active'""",(access,int(time.time()))).fetchone()
            require(row is not None)
            require((row['kind']=='usb') == usb)
            if row['kind']=='windows':
                require(tpm.allowed(db,row,row['mount'],time.time()))
                require(row['mount'] and (row['mode']!='confirm' or row['until']>time.time()))
            info=public(row)
            if info.get('volume_rights'):
                info['rights']=sorted({right for values in info['volume_rights'].values() for right in values})
            require(self.guest_valid(db,row['id'],info['rights']))
            return dict(secret=row['secret'],mount=row['mount'],**info)

    def continuing(self,device):
        with self.db(False) as db:
            row=self.get(db,device['id'])
            return (self.guest_valid(db,row['id']) and row['state']=='active' and row['version']==device['version']
                    and row['mount']==device['mount'] and
                    (row['kind']!='windows' or tpm.allowed(db,row,row['mount'],time.time())) and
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

class Activity:
    """Bounded LCD view. Data transfers never depend on the display being online."""
    def __init__(self,store,source):
        import threading
        self.lock=threading.Lock()
        self.source=source
        self.root=store.meta
        self.current={}
        self.worker=None

    @staticmethod
    def clean(value,n):
        return ''.join(c for c in str(value) if c.isprintable())[-n:]

    def update(self,uid,who,path,up,done,total,device='',*,finished=False,lcd_ref=''):
        try:
            now=time.monotonic()
            with self.lock:
                row=self.current.get(uid)
                if row and not finished and now-row['stamp']<.38:return
                if len(self.current)>=16 and not row:
                    self.current.pop(next(iter(self.current)))
                self.current[uid]=dict(uid=uid,who=self.clean(who,48),path=self.clean(path,130),
                    up=bool(up),done=max(0,int(done)),total=max(0,int(total or 0)),device=device,
                    stamp=now,finished=finished)
                if self.source=='web' and lcd_ref:
                    self.current[uid]['lcd_ref']=lcd_ref
                if self.source!='web' and self.worker is None:
                    import threading
                    worker=threading.Thread(target=self._flush,daemon=True)
                    worker.start()
                    self.worker=worker
        except (OSError,ValueError,TypeError,OverflowError,RuntimeError):pass

    def finish(self,uid):
        with self.lock:
            r=self.current.get(uid)
        if r:self.update(uid,r['who'],r['path'],r['up'],r['done'],r['total'],r['device'],finished=True,lcd_ref=r.get('lcd_ref',''))

    def _active(self,now):
        self.current={k:v for k,v in self.current.items() if 0<=now-v['stamp']<(3 if v['finished'] else 10)}
        return list(self.current.values())[-8:]

    def _flush(self):
        # One writer per process. Never wait for the LCD on an S3 request.
        previous=None
        while True:
            with self.lock:
                rows=self._active(time.monotonic())
                if not rows:
                    try:(self.root/('.lcd-'+self.source)).unlink()
                    except OSError:pass
                    self.worker=None
                    return
            if rows!=previous:
                try:
                    self._publish(rows)
                    previous=rows
                except OSError:pass
            time.sleep(.5)

    def _publish(self,rows):
        # Only S3 and the public single-file process cross a process boundary.
        # Private, fixed names outside published files. No tokens or request headers.
        import tempfile
        file=self.root/('.lcd-'+self.source)
        with tempfile.NamedTemporaryFile(dir=self.root,delete=False) as out:
            name=out.name
            try:out.write(json.dumps(rows,ensure_ascii=False).encode())
            except BaseException:
                out.close();os.unlink(name);raise
        try:os.replace(name,file)
        finally:
            if os.path.exists(name):os.unlink(name)

    def snapshot(self):
        now=time.monotonic()
        with self.lock:items=self._active(now)
        for channel in ('s3','link'):
            try:
                fd=os.open(self.root/('.lcd-'+channel),os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
                with os.fdopen(fd,'rb') as f:
                    if os.name=='posix' and os.fstat(fd).st_mode & 0o077:continue
                    rows=json.loads(f.read(16384))
                for r in rows[:8]:
                    if 0<=now-r['stamp']<(3 if r['finished'] else 10):items.append(r)
            except (OSError,ValueError,TypeError,KeyError):continue
        return sorted(items,key=lambda r:(r['finished'],-r['stamp']))[:8]

    def pump(self,handler,first,stream,path,total,who,device='',*,lcd_ref=''):
        from itertools import chain
        uid=secrets.token_hex(10)
        done=0
        self.update(uid,who,path,False,done,total,device,lcd_ref=lcd_ref)
        try:
            for block in chain((first,),stream):
                if not block:continue
                handler.wfile.write(block)
                done+=len(block)
                self.update(uid,who,path,False,done,total,device,lcd_ref=lcd_ref)
        finally:
            self.update(uid,who,path,False,done,total,device,finished=True,lcd_ref=lcd_ref)
