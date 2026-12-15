"""Hierarchical, immutable storage shared by the owner UI and S3 adapter.

The original flat Exchange API remains valid. Existing files are not moved.
All complete objects retain a private immutable hardlink and the public tree is
read-only. Overwrites atomically publish a new object and retain the prior one in
trash. External staging reservations participate in the same capacity lock.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time

from exchange_core import (Exchange, ExchangeError, fail, filename, ID, SHA,
                           open_regular, identity, syncdir, BLOCK)


def keyname(value, *, root=False, directory=False):
    if not isinstance(value, str): fail('invalid_name', 'Укажите путь к файлу')
    if directory and value.endswith('/'): value=value[:-1]
    if root and value=='': return ''
    if not value or value.startswith('/') or value.endswith('/') or len(value.encode('utf8'))>1024:
        fail('invalid_name','Недопустимый путь')
    parts=value.split('/')
    if len(parts)>32: fail('invalid_name','Слишком много вложенных папок')
    return '/'.join(filename(p) for p in parts)


def parent(key): return key.rpartition('/')[0]
def basename(key): return key.rpartition('/')[2]

def _below(name, directory):
    return name.casefold().startswith(directory.casefold()+'/')


class TreeExchange(Exchange):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        with self._locked() as db:
            cols={r[1] for r in db.execute('PRAGMA table_info(uploads)')}
            if 'replacement_id' not in cols: db.execute('ALTER TABLE uploads ADD COLUMN replacement_id TEXT')
            if 'source_name' not in cols: db.execute('ALTER TABLE uploads ADD COLUMN source_name TEXT')
            db.executescript('''
            CREATE TABLE IF NOT EXISTS folders(path TEXT PRIMARY KEY,path_key TEXT UNIQUE NOT NULL,mtime REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS external_reservations(id TEXT PRIMARY KEY,remaining INTEGER NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS s3_metadata(object_id TEXT PRIMARY KEY,etag TEXT NOT NULL,content_type TEXT NOT NULL,metadata TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tree_actions(id TEXT PRIMARY KEY,request TEXT NOT NULL,plan TEXT NOT NULL,state TEXT NOT NULL,result TEXT);
            ''')
            if 'modified' not in {r[1] for r in db.execute('PRAGMA table_info(s3_metadata)')}: db.execute('ALTER TABLE s3_metadata ADD COLUMN modified REAL')
            if 'owner' not in {r[1] for r in db.execute('PRAGMA table_info(external_reservations)')}: db.execute('ALTER TABLE external_reservations ADD COLUMN owner TEXT')
            for reservation in db.execute('SELECT id,owner FROM external_reservations').fetchall():
                if not self._reservation_owner_alive(reservation['owner']): db.execute('DELETE FROM external_reservations WHERE id=?',(reservation['id'],))
            db.commit()
            for entry in self.staging.iterdir():
                match=re.fullmatch(r's3-(?:body|copy)-([0-9]+)-([0-9]+)-[a-f0-9]{32}',entry.name)
                if match and not self._reservation_owner_alive(match[1]+':'+match[2]) and not self._staging_referenced(db,entry.name): entry.unlink(missing_ok=True)
            syncdir(self.staging)

    @staticmethod
    def _reservation_owner():
        return str(os.getpid())+':'+Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]

    @staticmethod
    def _reservation_owner_alive(owner):
        try:
            pid,start=owner.split(':',1)
            return Path('/proc/'+pid+'/stat').read_text().rsplit(')',1)[1].split()[19]==start
        except (ValueError,TypeError,AttributeError,OSError): return False

    def _capacity(self,db):
        cap=super()._capacity(db)
        try: extra=db.execute('SELECT COALESCE(SUM(remaining),0) FROM external_reservations').fetchone()[0]
        except sqlite3.OperationalError: extra=0
        cap['pending_bytes']+=extra
        cap['available_for_new_upload_bytes']=max(0,cap['free_bytes']-self.reserve-cap['pending_bytes'])
        return cap

    def temporary_path(self,kind):
        if kind not in {'body','copy'}: fail('unsafe_staging','Недопустимый временный файл')
        return self.staging/('s3-'+kind+'-'+self._reservation_owner().replace(':','-')+'-'+secrets.token_hex(16))

    def _staging_referenced(self,db,name):
        if db.execute("SELECT 1 FROM uploads WHERE source_name=? AND state NOT IN ('committed','cancelled')",(name,)).fetchone(): return True
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='s3_parts'").fetchone():
            if db.execute("SELECT 1 FROM s3_parts p JOIN s3_uploads u ON u.id=p.upload_id WHERE p.path=? AND u.state IN ('receiving','completing')",(name,)).fetchone(): return True
        return False

    def discard_staging(self,path):
        path=Path(path)
        if path.parent!=self.staging: fail('unsafe_staging','Недопустимый временный файл')
        with self._locked() as db:
            if not self._staging_referenced(db,path.name): path.unlink(missing_ok=True); syncdir(self.staging)

    def _safe_parent(self,key,*,create=False):
        """No untrusted symlink may be traversed below the owned public root."""
        cur=self.ready
        for component in key.split('/')[:-1]:
            cur=cur/component
            if create:
                try:
                    cur.mkdir(mode=0o750)
                    syncdir(cur.parent)
                except FileExistsError: pass
            try: st=cur.lstat()
            except FileNotFoundError:
                if not create: return
                raise
            if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o022:
                fail('unsafe_directory','Путь содержит недопустимую папку')

    def _check_parents(self,db,name):
        segments=name.split('/')
        for n in range(1,len(segments)):
            p='/'.join(segments[:n]); pk=p.casefold()
            if db.execute("SELECT 1 FROM objects WHERE deleted=0 AND name_key=? UNION ALL SELECT 1 FROM uploads WHERE name_key=? AND state IN ('receiving','verifying','verified')",(pk,pk)).fetchone():
                fail('name_exists','Вместо родительской папки уже существует файл')
            try:
                row=db.execute('SELECT path FROM folders WHERE path_key=?',(pk,)).fetchone()
                if row and row[0]!=p: fail('name_exists','Регистр имени родительской папки отличается')
            except sqlite3.OperationalError: pass
        # Any object prefix also fixes the case of implicit parent directories.
        prefix=parent(name)
        if prefix:
            for row in db.execute('SELECT name FROM objects WHERE deleted=0'):
                if row[0].casefold().startswith(prefix.casefold()+'/') and not row[0].startswith(prefix+'/'):
                    fail('name_exists','Регистр имени родительской папки отличается')
        self._safe_parent(name)

    def _name_free(self,db,name,except_id=None):
        self._check_parents(db,name)
        try:
            if db.execute('SELECT 1 FROM folders WHERE path_key=?',(name.casefold(),)).fetchone():
                fail('name_exists','Это имя уже занято папкой')
        except sqlite3.OperationalError: pass
        # A not-yet-published nested upload also reserves the parent namespace.
        for row in db.execute("SELECT name FROM objects WHERE deleted=0 UNION ALL SELECT name FROM uploads WHERE state IN ('receiving','verifying','verified')"):
            if _below(row[0],name): fail('name_exists','Это имя уже занято папкой')
        super()._name_free(db,name,except_id)

    def _remember_parents(self,db,key):
        parts=key.split('/')
        for n in range(1,len(parts)):
            p='/'.join(parts[:n])
            db.execute('INSERT OR IGNORE INTO folders(path,path_key,mtime) VALUES(?,?,?)',(p,p.casefold(),self.clock()))

    def _publish(self,db,row):
        # Adoption intent is durable before moving the received inode. A crash
        # on either side of rename can therefore be recovered without losing
        # the source or leaving an untracked full-size staging file.
        source_name=row['source_name'] if 'source_name' in row.keys() else None
        if source_name and not (self.staging/row['id']).exists():
            if Path(source_name).name!=source_name: fail('unsafe_staging','Недопустимый источник публикации')
            source=self.staging/source_name
            fd=open_regular(source)
            try:
                if identity(os.fstat(fd))!=(row['verified_dev'],row['verified_ino'],row['size'],row['verified_mtime']): fail('staging_damaged','Проверенная загрузка изменилась')
            finally: os.close(fd)
            os.replace(source,self.staging/row['id']); syncdir(self.staging)
        self._safe_parent(row['name'],create=True)
        replacement=row['replacement_id'] if 'replacement_id' in row.keys() else None
        if not replacement:
            super()._publish(db,row)
            # Schema exists on normal use; initial baseline recovery may predate it.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='folders'").fetchone():
                self._remember_parents(db,row['name']); db.commit()
            return
        stage,obj,public=self.staging/row['id'],self.objects/row['id'],self.ready/row['name']
        fd=open_regular(stage)
        try:
            st=os.fstat(fd)
            if identity(st)!=(row['verified_dev'],row['verified_ino'],row['size'],row['verified_mtime']): fail('staging_damaged','Проверенная загрузка изменилась')
            os.fchmod(fd,0o440); os.fsync(fd)
        finally: os.close(fd)
        old=db.execute('SELECT * FROM objects WHERE id=?',(replacement,)).fetchone()
        if old is None or old['name']!=row['name']: fail('publication_conflict','Предыдущая версия изменилась')
        try: os.link(stage,obj,follow_symlinks=False)
        except FileExistsError:
            if obj.is_symlink() or not os.path.samefile(stage,obj): fail('publication_conflict','Конфликт нового объекта')
        syncdir(self.objects)
        if os.path.lexists(public):
            if not self._matches(public,old) and not os.path.samefile(stage,public): fail('publication_conflict','Публичная копия изменилась')
        elif not old['deleted']:
            fail('publication_conflict','Предыдущая публичная копия отсутствует')
        pending=public.parent/('.nk-publish-'+row['id'])
        try: os.link(stage,pending,follow_symlinks=False)
        except FileExistsError:
            if pending.is_symlink() or not os.path.samefile(stage,pending): fail('publication_conflict','Конфликт публикации')
        os.replace(pending,public)
        # POSIX rename is a no-op when recovery already linked the same inode.
        if pending.exists():
            if pending.is_symlink() or not os.path.samefile(stage,pending): fail('publication_conflict','Конфликт временной публикации')
            pending.unlink()
        syncdir(public.parent)
        db.execute('UPDATE objects SET deleted=1 WHERE id=?',(replacement,))
        db.execute('UPDATE grants SET revoked=1 WHERE object_id=?',(replacement,))
        prior=db.execute('SELECT * FROM objects WHERE id=?',(row['id'],)).fetchone()
        if prior is None:
            db.execute('INSERT INTO objects(id,name,name_key,size,sha,dev,ino,mtime) VALUES(?,?,?,?,?,?,?,?)',(row['id'],row['name'],row['name_key'],row['size'],row['sha'],st.st_dev,st.st_ino,st.st_mtime_ns))
        db.execute("UPDATE uploads SET state='committed',error_code=NULL,error_message=NULL WHERE id=?",(row['id'],))
        self._remember_parents(db,row['name']); db.commit()
        stage.unlink(missing_ok=True); syncdir(self.staging)

    def _finish_operation(self,db,op):
        row=self._object(db,op['object_id'],deleted=True); obj=self.objects/row['id']; old=self.ready/op['old_name']
        if not self._matches(obj,row) and not (op['kind']=='purge' and not os.path.lexists(obj)): fail('file_changed','Объект изменился')
        self._safe_parent(op['old_name'])
        if op['kind'] in {'rename','restore'}:
            self._safe_parent(op['new_name'],create=True)
            new=self.ready/op['new_name']
            try: os.link(obj,new,follow_symlinks=False)
            except FileExistsError:
                if not self._matches(new,row): fail('name_exists','Новое имя занято другим файлом')
            syncdir(new.parent)
            if op['kind']=='rename' and old!=new and os.path.lexists(old):
                if not self._matches(old,row): fail('file_changed','Исходная копия изменилась')
                old.unlink(); syncdir(old.parent)
            db.execute('UPDATE objects SET name=?,name_key=?,deleted=0 WHERE id=?',(op['new_name'],op['new_name'].casefold(),row['id']))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='folders'").fetchone(): self._remember_parents(db,op['new_name'])
        elif op['kind']=='delete':
            if os.path.lexists(old):
                if not self._matches(old,row): fail('file_changed','Исходная копия изменилась')
                old.unlink(); syncdir(old.parent)
            db.execute('UPDATE objects SET deleted=1 WHERE id=?',(row['id'],)); db.execute('UPDATE grants SET revoked=1 WHERE object_id=?',(row['id'],))
        elif op['kind']=='purge':
            if not row['deleted']: fail('not_in_trash','Файл ещё не в корзине')
            obj.unlink(missing_ok=True); syncdir(self.objects)
            db.execute('UPDATE objects SET purged=1 WHERE id=?',(row['id'],))
        db.execute("UPDATE operations SET state='done' WHERE id=?",(op['id'],)); db.commit()

    def begin_path(self,actor,request_id,path,size,sha256,*,replace_id=None):
        path=keyname(path)
        if not actor or not isinstance(request_id,str) or not 1<=len(request_id)<=128 or type(size) is not int or not 0<=size<=2**63-1 or not isinstance(sha256,str) or not SHA.fullmatch(sha256):
            fail('invalid_manifest','Нужны точный размер, SHA-256 и идентификатор')
        with self.storage_guard(),self._locked() as db:
            prior=db.execute('SELECT * FROM uploads WHERE actor=? AND request_id=?',(actor,request_id)).fetchone()
            if prior:
                if (prior['name'],prior['size'],prior['sha'],prior['replacement_id'])!=(path,size,sha256,replace_id): fail('idempotency_conflict','Идентификатор уже использован')
                return self._status(prior)
            if replace_id is not None:
                if not isinstance(replace_id,str) or not db.execute(
                        "SELECT 1 FROM objects WHERE id=? AND name=? AND deleted=0",(replace_id,path)).fetchone():
                    fail('publication_conflict','Файл изменился. Обновите список.')
            self._name_free(db,path,except_id=replace_id)
            if size>self._capacity(db)['available_for_new_upload_bytes']: fail('insufficient_space','Недостаточно места с учётом резерва')
            uid=secrets.token_hex(16)
            for target in (self.locks/uid,self.staging/uid):
                fd=os.open(target,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600); os.fsync(fd); os.close(fd); syncdir(target.parent)
            db.execute("INSERT INTO uploads(id,actor,request_id,name,name_key,size,sha,state,replacement_id) VALUES(?,?,?,?,?,?,?,'receiving',?)",(uid,actor,request_id,path,path.casefold(),size,sha256,replace_id)); db.commit()
            return self._status(self._upload(db,uid,actor))

    def manage_path(self,kind,oid,*,request_id,new_name=None):
        if kind not in {'rename','delete','restore','purge'} or not isinstance(request_id,str) or not 1<=len(request_id)<=128: fail('invalid_action','Неверная операция')
        if kind in {'rename','restore'}: new_name=keyname(new_name)
        elif new_name is not None: fail('invalid_action','Для удаления не требуется имя')
        with self.storage_guard(),self._locked() as db:
            prior=db.execute('SELECT * FROM operations WHERE id=?',(request_id,)).fetchone()
            if prior:
                if (prior['kind'],prior['object_id'],prior['new_name'])!=(kind,oid,new_name): fail('idempotency_conflict','Идентификатор операции уже занят')
                if prior['state']=='blocked': fail('operation_blocked','Операция требует проверки')
                if prior['state']=='pending': self._finish_operation(db,prior)
                return {'id':oid,'operation':kind,'completed':True}
            row=self._object(db,oid,deleted=True)
            if db.execute("SELECT 1 FROM operations WHERE object_id=? AND state IN ('pending','blocked')",(oid,)).fetchone(): fail('operation_pending','Предыдущая операция не завершена')
            if (kind in {'rename','delete'} and row['deleted']) or (kind in {'restore','purge'} and not row['deleted']): fail('invalid_state','Состояние файла изменилось')
            if new_name: self._name_free(db,new_name,except_id=oid)
            db.execute("INSERT INTO operations(id,kind,object_id,old_name,new_name,state) VALUES(?,?,?,?,?,'pending')",(request_id,kind,oid,row['name'],new_name)); db.commit()
            self._finish_operation(db,db.execute('SELECT * FROM operations WHERE id=?',(request_id,)).fetchone())
            return {'id':oid,'operation':kind,'completed':True}

    @contextmanager
    def reservation(self,size):
        if type(size) is not int or size<0: fail('invalid_range','Неверный размер')
        rid=secrets.token_hex(16)
        with self._locked() as db:
            if size>self._capacity(db)['available_for_new_upload_bytes']: fail('insufficient_space','Недостаточно места с учётом резерва')
            db.execute('INSERT INTO external_reservations(id,remaining,created,owner) VALUES(?,?,?,?)',(rid,size,self.clock(),self._reservation_owner())); db.commit()
        def progress(written):
            with self._locked() as db:
                db.execute('UPDATE external_reservations SET remaining=? WHERE id=?',(max(0,size-written),rid)); db.commit()
        try: yield progress
        finally:
            with self._locked() as db: db.execute('DELETE FROM external_reservations WHERE id=?',(rid,)); db.commit()

    def adopt(self,source,key,*,size,sha,etag,content_type='application/octet-stream',metadata=None,actor='s3',request_id=None,replace=True,precondition=None):
        """Adopt a fully received/hash-checked private file without another copy."""
        key=keyname(key); source=Path(source)
        if source.parent!=self.staging or source.is_symlink(): fail('unsafe_staging','Недопустимый временный файл')
        if not SHA.fullmatch(sha) or type(size) is not int or size<0: fail('invalid_manifest','Недопустимый объект')
        request_id=request_id or secrets.token_hex(16)
        with self.storage_guard(),self._locked() as db:
            prior=db.execute('SELECT * FROM uploads WHERE actor=? AND request_id=?',(actor,request_id)).fetchone()
            if prior:
                if (prior['name'],prior['size'],prior['sha'])!=(key,size,sha): fail('idempotency_conflict','Идентификатор загрузки уже занят')
                if prior['state']=='verified': self._publish(db,prior)
                if prior['state']!='committed' and self._upload(db,prior['id'],actor)['state']!='committed': fail('operation_pending','Публикация ещё не закончена')
                if source.exists() and source.name!=prior['id']: source.unlink(); syncdir(self.staging)
                return self.info_by_id(prior['id'],db=db)
            self._check_parents(db,key)
            existing=db.execute('SELECT * FROM objects WHERE name_key=? AND deleted=0',(key.casefold(),)).fetchone()
            if precondition: precondition(self.info_by_id(existing['id'],db=db) if existing else None)
            if existing and existing['name']!=key: fail('name_exists','Регистр существующего имени отличается')
            if existing and not replace: fail('name_exists','Имя уже занято')
            if existing and existing['size']==size and existing['sha']==sha:
                oldmeta=db.execute('SELECT * FROM s3_metadata WHERE object_id=?',(existing['id'],)).fetchone()
                encoded=json.dumps(metadata or {},ensure_ascii=False)
                if oldmeta is None or (oldmeta['etag'],oldmeta['content_type'],oldmeta['metadata'])!=(etag,content_type,encoded):
                    db.execute('INSERT OR REPLACE INTO s3_metadata(object_id,etag,content_type,metadata,modified) VALUES(?,?,?,?,?)',(existing['id'],etag,content_type,encoded,self.clock())); db.commit()
                source.unlink(missing_ok=True); syncdir(self.staging)
                return self.info_by_id(existing['id'],db=db)
            self._name_free(db,key,except_id=existing['id'] if existing else None)
            fd=open_regular(source)
            try:
                info=os.fstat(fd)
                if info.st_uid!=os.geteuid() or info.st_size!=size or stat.S_IMODE(info.st_mode) not in {0o600,0o440}: fail('unsafe_staging','Неверные права или размер загрузки')
                os.fsync(fd)
            finally: os.close(fd)
            uid=secrets.token_hex(16)
            fd=os.open(self.locks/uid,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600); os.fsync(fd); os.close(fd); syncdir(self.locks)
            db.execute("INSERT INTO uploads(id,actor,request_id,name,name_key,size,sha,offset,state,verified_dev,verified_ino,verified_mtime,replacement_id,source_name) VALUES(?,?,?,?,?,?,?,?,'verified',?,?,?,?,?)",(uid,actor,request_id,key,key.casefold(),size,sha,size,info.st_dev,info.st_ino,info.st_mtime_ns,existing['id'] if existing else None,source.name))
            db.execute('INSERT INTO s3_metadata(object_id,etag,content_type,metadata,modified) VALUES(?,?,?,?,?)',(uid,etag,content_type,json.dumps(metadata or {},ensure_ascii=False),self.clock())); db.commit()
            self._publish(db,self._upload(db,uid,actor))
            return self.info_by_id(uid,db=db)

    def info_by_id(self,oid,*,db=None,deleted=False):
        if db is None:
            with self._locked() as conn: return self.info_by_id(oid,db=conn,deleted=deleted)
        row=self._object(db,oid,deleted=deleted)
        meta=db.execute('SELECT * FROM s3_metadata WHERE object_id=?',(oid,)).fetchone()
        return {'id':row['id'],'key':row['name'],'path':row['name'],'name':basename(row['name']),'size':row['size'],'sha':row['sha'],'mtime':meta['modified'] if meta and meta['modified'] is not None else row['mtime']/1e9,'deleted':bool(row['deleted']),'type':'file','etag':meta['etag'] if meta else row['sha'],'content_type':meta['content_type'] if meta else 'application/octet-stream','metadata':json.loads(meta['metadata']) if meta else {}}

    def info(self,key):
        key=keyname(key)
        with self._locked() as db:
            row=db.execute('SELECT id FROM objects WHERE name_key=? AND deleted=0',(key.casefold(),)).fetchone()
            if row is None: fail('unavailable','Файл недоступен')
            return self.info_by_id(row['id'],db=db)

    def copy_object(self,oid,key,*,request_id=None,replace=False,metadata=None,content_type=None,precondition=None,source_precondition=None):
        key=keyname(key)
        temp=self.temporary_path('copy')
        # A separate inode protects the immutable published source from accidental chmod/write.
        # Hardlinks are safe here: adopt never writes bytes and fchmod keeps mode0440.
        with self.storage_guard():
            with self._locked() as db:
                row=self._object(db,oid)
                info=self.info_by_id(oid,db=db)
                if source_precondition: source_precondition(info)
                if not self._matches(self.objects/oid,row): fail('file_changed','Исходник изменился')
                os.link(self.objects/oid,temp,follow_symlinks=False); syncdir(self.staging)
            try:
                # adopt accepts immutable0440 internal copies in addition to private0600.
                return self.adopt(temp,key,size=info['size'],sha=info['sha'],etag=info['etag'],content_type=content_type or info['content_type'],metadata=info['metadata'] if metadata is None else metadata,actor='copy',request_id=request_id,replace=replace,precondition=precondition)
            finally: self.discard_staging(temp)

    def mkdir(self,path,*,precondition=None):
        path=keyname(path,directory=True)
        with self.storage_guard(),self._locked() as db:
            self._check_parents(db,path+'/_')
            for row in db.execute('SELECT name FROM objects WHERE deleted=0'):
                if row[0].casefold()==path.casefold(): fail('name_exists','Имя занято файлом')
            prior=db.execute('SELECT path,mtime FROM folders WHERE path_key=?',(path.casefold(),)).fetchone()
            if precondition:
                precondition({'etag':hashlib.md5(b'').hexdigest(),'mtime':prior['mtime']} if prior else None)
            if prior and prior[0]!=path: fail('name_exists','Регистр имени папки отличается')
            self._safe_parent(path+'/_',create=True)
            self._remember_parents(db,path+'/_'); db.commit()
        return {'id':'dir:'+path,'path':path,'name':basename(path),'type':'directory','size':0,'mtime':self.clock()}

    def all_entries(self,*,deleted=False):
        with self._locked() as db:
            items=[self.info_by_id(r[0],db=db,deleted=deleted) for r in db.execute('SELECT id FROM objects WHERE deleted=? AND purged=0',(int(deleted),)).fetchall()]
            if not deleted:
                folders={r['path']:r['mtime'] for r in db.execute('SELECT * FROM folders')}
                for item in items:
                    parts=item['path'].split('/')
                    for n in range(1,len(parts)): folders.setdefault('/'.join(parts[:n]),item['mtime'])
                items.extend({'id':'dir:'+p,'path':p,'name':basename(p),'type':'directory','size':0,'mtime':mt} for p,mt in folders.items())
            return items

    def explorer(self,path='',*,deleted=False,offset=0,limit=200,search='',sort='name',order='asc'):
        path=keyname(path,root=True,directory=True)
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=1000: fail('invalid_page','Неверная страница')
        if sort not in {'name','size','mtime','type'} or order not in {'asc','desc'}: fail('invalid_page','Неверная сортировка')
        items=[x for x in self.all_entries(deleted=deleted) if (deleted or parent(x['path'])==path) and search.casefold() in x['name'].casefold()]
        def sk(x):
            if sort=='name': return (x['name'].casefold(),x['id'])
            if sort=='type': return (x['name'].rsplit('.',1)[-1].casefold(),x['name'].casefold(),x['id'])
            return (x.get(sort,0),x['name'].casefold(),x['id'])
        items.sort(key=sk,reverse=order=='desc')
        if not deleted: items.sort(key=lambda x:x['type']!='directory')
        return {'entries':items[offset:offset+limit],'path':path,'total':len(items),'offset':offset}

    def remove_empty_folder(self,path):
        path=keyname(path,directory=True)
        with self.storage_guard(),self._locked() as db:
            if any(_below(r[0],path) for r in db.execute("SELECT name FROM objects WHERE deleted=0 UNION ALL SELECT name FROM uploads WHERE state IN ('receiving','verifying','verified')")):
                fail('directory_not_empty','Папка не пуста')
            dirs=[r[0] for r in db.execute('SELECT path FROM folders') if r[0]==path or _below(r[0],path)]
            for p in sorted(dirs,key=len,reverse=True):
                self._safe_parent(p+'/_')
                try: (self.ready/p).rmdir(); syncdir((self.ready/p).parent)
                except FileNotFoundError: pass
                except OSError: fail('directory_not_empty','Папка содержит неизвестные файлы')
                db.execute('DELETE FROM folders WHERE path=?',(p,))
            db.commit()

    def tree_action(self,action,entries,*,request_id,destination='',name=None):
        if action not in {'rename','copy','move','delete','restore','purge'} or not isinstance(request_id,str) or not 1<=len(request_id)<=100 or not isinstance(entries,list) or not 1<=len(entries)<=500:
            fail('invalid_action','Неверная операция')
        destination=keyname(destination,root=True,directory=True)
        if action=='rename' and (len(entries)!=1 or name is None): fail('invalid_action','Выберите один объект и новое имя')
        if name is not None: name=filename(name)
        request=json.dumps({'action':action,'entries':entries,'destination':destination,'name':name},sort_keys=True,ensure_ascii=False)
        with self._locked() as db:
            previous=db.execute('SELECT * FROM tree_actions WHERE id=?',(request_id,)).fetchone()
            if previous:
                if previous['request']!=request: fail('idempotency_conflict','Идентификатор операции уже занят')
                if previous['state']=='done': return json.loads(previous['result'])
                plan=json.loads(previous['plan'])
            else:
                all_items=self.all_entries_unlocked(db,deleted=action in {'restore','purge'})
                by_id={x['id']:x for x in all_items}; plan=[]; seen=set()
                for raw in entries:
                    if not isinstance(raw,dict): fail('invalid_action','Неверный объект')
                    item=by_id.get(raw.get('id'))
                    if item is None: fail('unavailable','Объект изменился; обновите список')
                    if item['id'] in seen: continue
                    src=item['path']; target=(parent(src)+'/' if parent(src) else '')+name if action=='rename' else (destination+'/' if destination else '')+item['name']
                    if action in {'move','copy'} and item['type']=='directory' and (target==src or _below(target,src)):
                        fail('invalid_action','Нельзя поместить папку внутрь себя')
                    if item['type']=='directory':
                        if action in {'restore','purge'}: fail('invalid_action','В корзине выбирайте файлы')
                        descendants=[x for x in all_items if _below(x['path'],src)]
                        if action in {'copy','move','rename'}:
                            plan.append({'kind':'mkdir','path':target})
                            for x in sorted(descendants,key=lambda x:(x['type']!='directory',len(x['path']))):
                                new=target+x['path'][len(src):]
                                if x['type']=='directory': plan.append({'kind':'mkdir','path':new})
                                elif x['id'] not in seen: plan.append({'kind':'copy' if action=='copy' else 'rename','id':x['id'],'path':new}); seen.add(x['id'])
                        else:
                            for x in descendants:
                                if x['type']=='file' and x['id'] not in seen: plan.append({'kind':'delete','id':x['id']}); seen.add(x['id'])
                        if action!='copy': plan.append({'kind':'rmdir','path':src})
                    else:
                        kind='rename' if action in {'rename','move'} else action
                        p=(destination+'/' if destination else '')+(name or item['name']) if action=='restore' and (destination or name) else item['path'] if action=='restore' else target
                        plan.append({'kind':kind,'id':item['id'],'path':p} if kind in {'rename','copy','restore'} else {'kind':kind,'id':item['id']})
                    seen.add(item['id'])
                db.execute("INSERT INTO tree_actions(id,request,plan,state) VALUES(?,?,?,'pending')",(request_id,request,json.dumps(plan,ensure_ascii=False))); db.commit()
        completed=0
        for n,step in enumerate(plan):
            opid=hashlib.sha256((request_id+':'+str(n)).encode()).hexdigest()
            if step['kind']=='mkdir': self.mkdir(step['path'])
            elif step['kind']=='rmdir': self.remove_empty_folder(step['path'])
            elif step['kind']=='copy': self.copy_object(step['id'],step['path'],request_id=opid)
            else: self.manage_path(step['kind'],step['id'],request_id=opid,new_name=step.get('path'))
            completed+=1
        result={'completed':True,'steps':completed}
        with self._locked() as db:
            db.execute("UPDATE tree_actions SET state='done',result=? WHERE id=?",(json.dumps(result),request_id)); db.commit()
        return result

    def all_entries_unlocked(self,db,*,deleted=False):
        items=[self.info_by_id(r[0],db=db,deleted=deleted) for r in db.execute('SELECT id FROM objects WHERE deleted=? AND purged=0',(int(deleted),)).fetchall()]
        if not deleted:
            folders={r['path']:r['mtime'] for r in db.execute('SELECT * FROM folders')}
            for item in items:
                parts=item['path'].split('/')
                for n in range(1,len(parts)): folders.setdefault('/'.join(parts[:n]),item['mtime'])
            items.extend({'id':'dir:'+p,'path':p,'name':basename(p),'type':'directory','size':0,'mtime':mt} for p,mt in folders.items())
        return items
