"""Transactional exchange on one filesystem. Authentication belongs to the adapter.

published/ is a read-only SMB view; ordinary SMB writes do not implement this
protocol. Existing NanoKVM guards must be supplied by a live deployment.
"""
from contextlib import contextmanager, nullcontext, ExitStack
import base64
import fcntl
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time
import unicodedata

BLOCK = 1024 * 1024
ID = re.compile(r"[a-f0-9]{32}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z", re.I)


class ExchangeError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(code, message):
    raise ExchangeError(code, message)


def filename(value):
    if not isinstance(value, str):
        fail("invalid_name", "Укажите одно имя файла")
    name = unicodedata.normalize("NFC", value)
    if (not name or name in (".", "..") or name[-1] in " ." or len(name.encode("utf8")) > 255
            or any(ord(c) < 32 or ord(c) == 127 or c in '<>:"/\\|?*' for c in name)
            or RESERVED.fullmatch(name)):
        fail("invalid_name", "Имя содержит символы, несовместимые с Windows или накопителем")
    return name


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)


def open_regular(path, flags=os.O_RDONLY):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            fail("not_regular", "Ожидался обычный файл")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def locked_descriptor(fd, *, immediate=False):
    """Own fd even if acquisition, unlock, or SQLite cleanup fails."""
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX | (fcntl.LOCK_NB if immediate else 0))
        except BlockingIOError:
            if not immediate:raise
            fail("upload_busy", "Передача уже обрабатывается; проверьте её состояние")
        try:
            yield
        finally:
            fcntl.flock(fd,fcntl.LOCK_UN)
    finally:
        os.close(fd)


def secure_dir(path, mode):
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
        fail("unsafe_directory", "Каталог принадлежит другому пользователю или доступен посторонним для записи")
    if mode == 0o700 and st.st_mode & 0o077:
        fail("unsafe_directory", "Закрытый каталог должен иметь права 0700")
    if mode == 0o750 and stat.S_IMODE(st.st_mode)!=mode:
        os.chmod(path,mode)


class Exchange:
    def __init__(self, root, *, reserve_bytes, storage_guard=nullcontext,
                 download_guard=nullcontext, clock=time.time, free_bytes=None):
        if type(reserve_bytes) is not int or reserve_bytes < 0:
            fail("invalid_reserve", "Укажите резерв накопителя")
        self.root, self.reserve = Path(root), reserve_bytes
        self.storage_guard, self.download_guard = storage_guard, download_guard
        self.clock, self.free_bytes, self.mutex = clock, free_bytes, threading.RLock()
        secure_dir(self.root, 0o750)
        self.staging, self.ready, self.meta = (self.root / p for p in ("staging", "published", "metadata"))
        self.objects, self.locks = self.meta / "objects", self.meta / "locks"
        for path, mode in ((self.staging, 0o700), (self.ready, 0o750), (self.meta, 0o700),
                           (self.objects, 0o700), (self.locks, 0o700)):
            secure_dir(path, mode)
            if path.stat().st_dev != self.root.stat().st_dev:
                fail("unsafe_layout", "Каталоги должны находиться на одном накопителе")
        self.lock_path, self.db_path = self.meta / "state.lock", self.meta / "state.sqlite"
        for p in (self.lock_path, self.db_path):
            fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            st = os.fstat(fd)
            os.close(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                fail("unsafe_metadata", "Неверные права закрытых метаданных")
        with self._locked() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS uploads(
              id TEXT PRIMARY KEY, actor TEXT NOT NULL, request_id TEXT NOT NULL,
              name TEXT NOT NULL, name_key TEXT NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL,
              offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
              verified_dev INTEGER, verified_ino INTEGER, verified_mtime INTEGER,
              error_code TEXT, error_message TEXT, UNIQUE(actor,request_id));
            CREATE TABLE IF NOT EXISTS objects(
              id TEXT PRIMARY KEY,name TEXT NOT NULL,name_key TEXT NOT NULL,size INTEGER NOT NULL,
              sha TEXT NOT NULL,dev INTEGER NOT NULL,ino INTEGER NOT NULL,mtime INTEGER NOT NULL,
              deleted INTEGER NOT NULL DEFAULT 0,purged INTEGER NOT NULL DEFAULT 0);
            CREATE UNIQUE INDEX IF NOT EXISTS live_names ON objects(name_key) WHERE deleted=0;
            CREATE TABLE IF NOT EXISTS grants(request_id TEXT PRIMARY KEY,digest TEXT UNIQUE NOT NULL,
              object_id TEXT NOT NULL,expires REAL NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,
              FOREIGN KEY(object_id) REFERENCES objects(id));
            CREATE TABLE IF NOT EXISTS single_downloads(
              request_id TEXT PRIMARY KEY,used INTEGER NOT NULL DEFAULT 0,
              FOREIGN KEY(request_id) REFERENCES grants(request_id));
            CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,kind TEXT NOT NULL,
              object_id TEXT NOT NULL,old_name TEXT NOT NULL,new_name TEXT,state TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS pending_operation ON operations(object_id) WHERE state='pending';
            CREATE TABLE IF NOT EXISTS guard_file_policy(
              id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL, revision INTEGER NOT NULL);
            INSERT OR IGNORE INTO guard_file_policy VALUES(1,'full',0);
            CREATE TABLE IF NOT EXISTS guard_file_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, stamp INTEGER NOT NULL, kind TEXT NOT NULL);
            """)
            db.commit()
        key_path = self.meta / "grant.key"
        try: fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError: fd = None
        if fd is not None:
            try:
                if os.write(fd, secrets.token_bytes(32)) != 32: fail("key_write_failed", "Не записан ключ ссылок")
                os.fsync(fd)
            finally: os.close(fd)
            syncdir(self.meta)
        fd = open_regular(key_path)
        try:
            st, self.key = os.fstat(fd), os.read(fd, 33)
            if st.st_uid != os.geteuid() or st.st_mode & 0o077 or len(self.key) != 32:
                fail("unsafe_key", "Неверные права или длина ключа ссылок")
        finally: os.close(fd)
        self.recover()

    @contextmanager
    def _locked(self):
        # Metadata transactions only: no network reads or whole-file hashing.
        with self.mutex, locked_descriptor(open_regular(self.lock_path, os.O_RDWR)):
            db = None
            try:
                db = sqlite3.connect(self.db_path, timeout=10)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=FULL")
                yield db
            finally:
                if db is not None: db.close()

    @contextmanager
    def _upload_lock(self, upload_id):
        if not isinstance(upload_id, str) or not ID.fullmatch(upload_id): fail("unknown_upload", "Передача недоступна")
        try: fd = os.open(self.locks / upload_id, os.O_RDWR | os.O_NOFOLLOW)
        except FileNotFoundError: fail('unknown_upload','Передача недоступна')
        with locked_descriptor(fd,immediate=True):
            yield

    def _capacity(self, db):
        vfs = os.statvfs(self.root)
        free = int(self.free_bytes()) if self.free_bytes else vfs.f_bavail * vfs.f_frsize
        pending = db.execute("SELECT COALESCE(SUM(size-offset),0) FROM uploads WHERE state='receiving'").fetchone()[0]
        trash = db.execute("SELECT COALESCE(SUM(size),0) FROM objects WHERE deleted=1 AND purged=0").fetchone()[0]
        return {"filesystem_bytes": vfs.f_blocks*vfs.f_frsize,"free_bytes": free,"reserve_bytes": self.reserve,
                "pending_bytes": pending,"trash_bytes": trash,"available_for_new_upload_bytes": max(0, free-self.reserve-pending)}

    def capacity(self):
        with self._locked() as db: return self._capacity(db)

    def _upload(self, db, upload_id, actor):
        if not isinstance(upload_id, str) or not ID.fullmatch(upload_id): fail("unknown_upload", "Передача недоступна")
        row = db.execute("SELECT * FROM uploads WHERE id=? AND actor=?", (upload_id,actor)).fetchone()
        if row is None: fail("unknown_upload", "Передача недоступна")
        return row

    def _status(self, row):
        return {k: row[k] for k in ("id","name","size","sha","offset","state","error_code","error_message")}

    def _name_free(self, db, name, except_id=None):
        key = name.casefold()
        rows = db.execute("SELECT id FROM objects WHERE name_key=? AND deleted=0 UNION ALL SELECT id FROM uploads WHERE name_key=? AND state IN ('receiving','verifying','verified')", (key,key)).fetchall()
        if any(x[0] != except_id for x in rows): fail("name_exists", "Копия с таким именем уже есть или загружается")
        if any(x['object_id'] != except_id and x['new_name'].casefold()==key for x in db.execute("SELECT object_id,new_name FROM operations WHERE state='pending' AND new_name IS NOT NULL")):
            fail('name_exists','Имя зарезервировано незавершённой операцией')
        if os.path.lexists(self.ready/name):
            row = db.execute("SELECT * FROM objects WHERE id=?", (except_id,)).fetchone() if except_id else None
            if not row or not self._matches(self.ready/name,row): fail("name_exists", "Имя уже занято")

    def begin(self, actor, request_id, name, size, sha256):
        name = filename(name)
        if (not isinstance(actor,str) or not actor or not isinstance(request_id,str) or not 1<=len(request_id)<=128
                or type(size) is not int or not 0<=size<=2**63-1 or not isinstance(sha256,str) or not SHA.fullmatch(sha256)):
            fail("invalid_manifest", "Нужны имя, точный размер, SHA-256 и идентификатор запроса")
        with self.storage_guard(), self._locked() as db:
            row = db.execute("SELECT * FROM uploads WHERE actor=? AND request_id=?", (actor,request_id)).fetchone()
            if row:
                if (row["name"],row["size"],row["sha"]) != (name,size,sha256): fail("idempotency_conflict", "Идентификатор уже использован для другого файла")
                return self._status(row)
            self._name_free(db,name)
            if size > self._capacity(db)["available_for_new_upload_bytes"]: fail("insufficient_space", "Недостаточно места с учётом резерва KVM и текущих передач")
            uid = secrets.token_hex(16)
            lockfd=os.open(self.locks/uid,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            os.fsync(lockfd); os.close(lockfd); syncdir(self.locks)
            fd = os.open(self.staging/uid,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            os.fsync(fd); os.close(fd); syncdir(self.staging)
            try:
                db.execute("INSERT INTO uploads(id,actor,request_id,name,name_key,size,sha,state) VALUES(?,?,?,?,?,?,?,'receiving')",(uid,actor,request_id,name,name.casefold(),size,sha256)); db.commit()
            except BaseException:
                (self.staging/uid).unlink(); syncdir(self.staging); raise
            return self._status(self._upload(db,uid,actor))

    def status(self, actor, upload_id):
        with self._locked() as db: return self._status(self._upload(db,upload_id,actor))

    def uploads(self, actor):
        with self._locked() as db:
            return [self._status(r) for r in db.execute("SELECT * FROM uploads WHERE actor=? AND state NOT IN ('committed','cancelled') ORDER BY rowid DESC LIMIT 200",(actor,)).fetchall()]

    def owner_uploads(self, offset=0):
        # The HTTP adapter restricts this maintenance view to the owner role.
        if type(offset) is not int or offset < 0: fail('invalid_range','Неверная страница передач')
        with self._locked() as db:
            rows=db.execute("SELECT * FROM uploads WHERE state NOT IN ('committed','cancelled') ORDER BY rowid DESC LIMIT 200 OFFSET ?",(offset,)).fetchall()
            return [dict(self._status(r),actor=r['actor']) for r in rows]

    def owner_abort(self, upload_id):
        # Never expose actor impersonation to a client. Reuse the normal abort
        # path so an active writer, verification or publication stays protected.
        if not isinstance(upload_id,str) or not ID.fullmatch(upload_id): fail('unknown_upload','Передача недоступна')
        with self._locked() as db:
            row=db.execute('SELECT actor FROM uploads WHERE id=?',(upload_id,)).fetchone()
            if row is None: fail('unknown_upload','Передача недоступна')
            actor=row['actor']
        return self.abort(actor,upload_id)

    def append(self, actor, upload_id, offset, source, length):
        if type(offset) is not int or offset<0 or type(length) is not int or length<0: fail("invalid_range", "Неверное смещение или длина")
        with self.storage_guard(), self._upload_lock(upload_id):
            with self._locked() as db:
                row = self._upload(db,upload_id,actor)
                if row["state"]!='receiving' or offset!=row["offset"]: fail("offset_conflict", "Сначала перечитайте состояние передачи")
                if offset+length>row["size"]: fail("length_exceeded", "Данные превышают заявленный размер")
            fd = open_regular(self.staging/upload_id,os.O_RDWR)
            try:
                if os.fstat(fd).st_size<offset: fail("staging_damaged", "Размер временного файла меньше подтверждённого")
                # Remove unacknowledged crash tail BEFORE checking free space.
                os.ftruncate(fd,offset); os.fsync(fd); os.lseek(fd,offset,os.SEEK_SET)
                with self._locked() as db:
                    cap=self._capacity(db)
                    if cap["free_bytes"]-self.reserve<cap["pending_bytes"]: fail("insufficient_space", "Свободное место уменьшилось; передача сохранена для продолжения")
                try:
                    left=length
                    while left:
                        block=source.read(min(BLOCK,left))
                        if not block or len(block)>min(BLOCK,left): fail("incomplete_chunk", "Передача прервалась до конца порции")
                        view=memoryview(block)
                        while view:
                            written=os.write(fd,view)
                            if written<=0: fail("short_write", "Накопитель не принял данные")
                            view=view[written:]
                        left-=len(block)
                    os.fsync(fd)
                    with self._locked() as db:
                        db.execute("UPDATE uploads SET offset=?,error_code=NULL,error_message=NULL WHERE id=?",(offset+length,upload_id)); db.commit()
                except BaseException:
                    with self._locked() as db: durable=self._upload(db,upload_id,actor)["offset"]
                    os.ftruncate(fd,durable); os.fsync(fd); raise
            finally: os.close(fd)
            return self.status(actor,upload_id)

    def abort(self, actor, upload_id):
        with self.storage_guard(), self._upload_lock(upload_id), self._locked() as db:
            row=self._upload(db,upload_id,actor)
            if row["state"] not in {'receiving','failed','cancelled'}: fail("already_committed", "Публикуемую или готовую копию нельзя отменить как загрузку")
            db.execute("UPDATE uploads SET state='cancelled' WHERE id=?",(upload_id,)); db.commit()
            (self.staging/upload_id).unlink(missing_ok=True); syncdir(self.staging)
            if not db.execute("SELECT 1 FROM objects WHERE id=?",(upload_id,)).fetchone():
                (self.objects/upload_id).unlink(missing_ok=True); syncdir(self.objects)
            return self._status(self._upload(db,upload_id,actor))

    def _publish(self, db, row):
        stage,obj,public=self.staging/row['id'],self.objects/row['id'],self.ready/row['name']
        fd=open_regular(stage)
        try:
            info=os.fstat(fd)
            if identity(info)!=(row['verified_dev'],row['verified_ino'],row['size'],row['verified_mtime']): fail('staging_damaged','Проверенный файл изменился до публикации')
            os.fchmod(fd,0o440); os.fsync(fd)
        finally: os.close(fd)
        for target in (obj,public):
            try: os.link(stage,target,follow_symlinks=False)
            except FileExistsError:
                if target.is_symlink() or not os.path.samefile(stage,target): fail('name_exists','Публикация не перезаписывает существующие файлы')
            syncdir(target.parent)
        prior=db.execute('SELECT * FROM objects WHERE id=?',(row['id'],)).fetchone()
        if prior:
            if (prior['name'],prior['size'],prior['sha'],prior['deleted'])!=(row['name'],row['size'],row['sha'],0): fail('publication_conflict','Конфликт метаданных публикации')
        else:
            db.execute('INSERT INTO objects(id,name,name_key,size,sha,dev,ino,mtime) VALUES(?,?,?,?,?,?,?,?)',(row['id'],row['name'],row['name_key'],row['size'],row['sha'],info.st_dev,info.st_ino,info.st_mtime_ns))
        db.execute("UPDATE uploads SET state='committed',error_code=NULL,error_message=NULL WHERE id=?",(row['id'],)); db.commit()
        stage.unlink(missing_ok=True); syncdir(self.staging)

    def commit(self, actor, upload_id):
        with self.storage_guard(), self._upload_lock(upload_id):
            with self._locked() as db:
                row=self._upload(db,upload_id,actor)
                if row['state']=='committed': return self._status(row)
                if row['state']=='verified':
                    self._publish(db,row)
                    return self._status(self._upload(db,upload_id,actor))
                if row['state'] not in {'receiving','verifying'} or row['offset']!=row['size']: fail('incomplete_file','Файл загружен не полностью и остаётся закрытым')
                db.execute("UPDATE uploads SET state='verifying',error_code=NULL,error_message=NULL WHERE id=?",(upload_id,)); db.commit()
            try:
                fd=open_regular(self.staging/upload_id)
                try:
                    before=identity(os.fstat(fd)); digest=hashlib.sha256()
                    if before[2]!=row['size']: fail('length_mismatch','Размер не совпал с исходником')
                    while True:
                        block=os.read(fd,BLOCK)
                        if not block: break
                        digest.update(block)
                    if identity(os.fstat(fd))!=before or digest.hexdigest()!=row['sha']: fail('checksum_mismatch','SHA-256 не совпал; файл не опубликован')
                    os.fsync(fd)
                finally: os.close(fd)
                with self._locked() as db:
                    db.execute("UPDATE uploads SET state='verified',verified_dev=?,verified_ino=?,verified_mtime=? WHERE id=?",(before[0],before[1],before[3],upload_id)); db.commit()
                    self._publish(db,self._upload(db,upload_id,actor))
            except ExchangeError as exc:
                with self._locked() as db:
                    db.execute("UPDATE uploads SET state='failed',error_code=?,error_message=? WHERE id=? AND state!='committed'",(exc.code,str(exc),upload_id)); db.commit()
                raise
            return self.status(actor,upload_id)

    def _published_link(self, row):
        if row['deleted']:
            return None
        parts = row['name'].split('/')
        if not 1 <= len(parts) <= 32 or any(filename(p) != p for p in parts):
            fail('unsafe_directory', 'Недопустимый путь публикации')
        parent = self.ready
        for component in parts[:-1]:
            parent = parent / component
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                fail('unsafe_directory', 'Недопустимая папка публикации')
        return (parent / parts[-1]).lstat()

    def _recover_device_numbers(self):
        """Under the storage guard, repair only st_dev drift after a remount."""
        # HTTP and S3 can start together. Serialize recovery, not normal I/O.
        fd = os.open(self.objects, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return self._reconcile_objects(os.fstat(fd).st_dev)
        finally:
            os.close(fd)

    def _reconcile_objects(self, device):
        if self.ready.stat().st_dev != device or self.root.stat().st_dev != device:
            fail('unsafe_layout', 'Хранилище находится на разных накопителях')
        with self._locked() as db:
            rows = db.execute('SELECT * FROM objects WHERE purged=0 AND dev<>? ORDER BY size',
                              (device,)).fetchall()
        repaired = 0
        for row in rows:
            if not ID.fullmatch(row['id']) or not SHA.fullmatch(row['sha']):
                continue
            path = self.objects / row['id']
            expected = (device, row['ino'], row['size'], row['mtime'])
            try:
                with os.fdopen(open_regular(path), 'rb') as src:
                    before = os.fstat(src.fileno())
                    if (identity(before) != expected or before.st_uid != os.geteuid()
                            or stat.S_IMODE(before.st_mode) != 0o440):
                        continue
                    # Hash outside the metadata lock. Never adopt different bytes.
                    digest = hashlib.sha256()
                    for block in iter(lambda: src.read(BLOCK), b''):
                        digest.update(block)
                    if digest.hexdigest() != row['sha']:
                        continue
                    with self._locked() as db:
                        current = db.execute('SELECT * FROM objects WHERE id=?', (row['id'],)).fetchone()
                        if current != row:
                            continue
                        public = self._published_link(row)
                        if public is not None and not os.path.samestat(public, before):
                            continue
                        after = os.fstat(src.fileno())
                        if (not os.path.samestat(path.lstat(), before) or identity(after) != expected
                                or after.st_ctime_ns != before.st_ctime_ns):
                            continue
                        db.execute('UPDATE objects SET dev=? WHERE id=? AND dev=?',
                                   (device, row['id'], row['dev']))
                        db.commit()
                        repaired += 1
            except (OSError, ExchangeError):
                # Missing or untrusted objects stay blocked, independently of other files.
                continue
        return repaired

    def recover(self):
        # Explicit, guarded recovery. Read-only APIs never mutate storage.
        with self.storage_guard():
            self._recover_device_numbers()
            with self._locked() as db:
                rows=db.execute('SELECT id,actor FROM uploads').fetchall()
            for item in rows:
                try:
                    with self._upload_lock(item['id']),self._locked() as db:
                        row=self._upload(db,item['id'],item['actor']); path=self.staging/row['id']
                        if row['state']=='verified': self._publish(db,row)
                        elif row['state'] in {'receiving','verifying'}:
                            fd=open_regular(path,os.O_RDWR)
                            try:
                                if os.fstat(fd).st_size<row['offset']: fail('staging_damaged','Повреждена подтверждённая порция')
                                os.ftruncate(fd,row['offset']); os.fsync(fd)
                            finally: os.close(fd)
                            if row['state']=='verifying':
                                db.execute("UPDATE uploads SET state='receiving',error_code='verification_interrupted',error_message='Проверка прервалась; её можно повторить' WHERE id=?",(row['id'],)); db.commit()
                        elif row['state'] in {'committed','cancelled'}:
                            path.unlink(missing_ok=True); syncdir(self.staging)
                except (ExchangeError,OSError) as exc:
                    if getattr(exc,'code',None)=='upload_busy': continue
                    with self._locked() as db:
                        db.execute("UPDATE uploads SET state='failed',error_code='recovery_blocked',error_message='Восстановление этой передачи требует проверки; её данные сохранены' WHERE id=? AND state!='committed'",(item['id'],)); db.commit()
            with self._locked() as db:
                for op in db.execute("SELECT * FROM operations WHERE state='pending'").fetchall():
                    try: self._finish_operation(db,op)
                    except (ExchangeError,OSError):
                        db.rollback()
                        db.execute("UPDATE operations SET state='blocked' WHERE id=?",(op['id'],)); db.commit()

    def list_files(self, *, deleted=False, limit=200, offset=0):
        if type(limit) is not int or not 1<=limit<=1000 or type(offset) is not int or offset<0: fail('invalid_page','Неверная страница списка')
        with self._locked() as db:
            return [dict(r) for r in db.execute('SELECT id,name,size,sha,deleted FROM objects WHERE deleted=? AND purged=0 ORDER BY name_key,id LIMIT ? OFFSET ?',(int(deleted),limit,offset)).fetchall()]

    def file_policy(self):
        with self._locked() as db:
            row = db.execute('SELECT mode,revision FROM guard_file_policy WHERE id=1').fetchone()
            if not row or row['mode'] not in ('full','read','off'):
                fail('forbidden','Нет политики доступа S3')
            return dict(row)

    def set_file_policy(self, body):
        if (not isinstance(body,dict) or set(body) != {'mode','revision'}
                or body['mode'] not in ('full','read','off') or type(body['revision']) is not int
                or not 0 <= body['revision'] < 2**63-1):
            fail('invalid_body','Проверьте режим S3')
        with self._locked() as db:
            changed = db.execute('UPDATE guard_file_policy SET mode=?,revision=revision+1 WHERE id=1 AND revision=?',
                                 (body['mode'],body['revision']))
            if changed.rowcount != 1:
                fail('file_changed','Настройки изменились. Обновите страницу')
            self.file_event(db,'mode_'+body['mode'],group=False)
            db.commit()
        return {'mode':body['mode'],'revision':body['revision']+1}

    def file_event(self, db, kind, *, group=True):
        # A burst of requests from Explorer produces one event, without paths or credentials.
        now = int(self.clock())
        if group and db.execute('SELECT 1 FROM guard_file_events WHERE kind=? AND stamp BETWEEN ? AND ? LIMIT 1',
                                (kind,now-300,now)).fetchone():
            return
        event = db.execute('INSERT INTO guard_file_events(stamp,kind) VALUES(?,?)',(now,kind))
        db.execute('DELETE FROM guard_file_events WHERE id<=?',(event.lastrowid-512,))

    def _object(self, db, oid, deleted=False):
        if not isinstance(oid,str) or not ID.fullmatch(oid): fail('unavailable','Файл недоступен')
        row=db.execute('SELECT * FROM objects WHERE id=? AND purged=0',(oid,)).fetchone()
        if row is None or (row['deleted'] and not deleted): fail('unavailable','Файл недоступен')
        return row

    def _matches(self,path,row):
        try:
            st=path.lstat()
            return stat.S_ISREG(st.st_mode) and identity(st)==(row['dev'],row['ino'],row['size'],row['mtime'])
        except FileNotFoundError: return False

    def object_info(self,oid):
        with self._locked() as db:
            row=self._object(db,oid)
            return {k:row[k] for k in ('id','name','size','sha')}

    def _finish_operation(self,db,op):
        row=self._object(db,op['object_id'],deleted=True); obj=self.objects/row['id']; old=self.ready/op['old_name']
        if not self._matches(obj,row) and not (op['kind']=='purge' and not os.path.lexists(obj)):
            fail('file_changed','Объект изменился')
        if op['kind'] in {'rename','restore'}:
            new=self.ready/op['new_name']
            try: os.link(obj,new,follow_symlinks=False)
            except FileExistsError:
                if not self._matches(new,row): fail('name_exists','Новое имя занято другим файлом')
            syncdir(self.ready)
            if op['kind']=='rename' and old!=new and os.path.lexists(old):
                if not self._matches(old,row): fail('file_changed','Исходная копия изменилась')
                old.unlink(); syncdir(self.ready)
            db.execute('UPDATE objects SET name=?,name_key=?,deleted=0 WHERE id=?',(op['new_name'],op['new_name'].casefold(),row['id']))
        elif op['kind']=='delete':
            if os.path.lexists(old):
                if not self._matches(old,row): fail('file_changed','Исходная копия изменилась')
                old.unlink(); syncdir(self.ready)
            db.execute('UPDATE objects SET deleted=1 WHERE id=?',(row['id'],))
            db.execute('UPDATE grants SET revoked=1 WHERE object_id=?',(row['id'],))
        elif op['kind']=='purge':
            if not row['deleted']: fail('not_in_trash','Файл ещё не в корзине')
            obj.unlink(missing_ok=True); syncdir(self.objects)
            db.execute('UPDATE objects SET purged=1 WHERE id=?',(row['id'],))
        db.execute("UPDATE operations SET state='done' WHERE id=?",(op['id'],)); db.commit()

    def manage(self,kind,oid,*,request_id,new_name=None):
        if kind not in {'rename','delete','restore','purge'} or not isinstance(request_id,str) or not 1<=len(request_id)<=128: fail('invalid_action','Неверная операция')
        if kind in {'rename','restore'}: new_name=filename(new_name)
        elif new_name is not None: fail('invalid_action','Для удаления не требуется новое имя')
        with self.storage_guard(),self._locked() as db:
            prior=db.execute('SELECT * FROM operations WHERE id=?',(request_id,)).fetchone()
            if prior:
                if (prior['kind'],prior['object_id'],prior['new_name'])!=(kind,oid,new_name): fail('idempotency_conflict','Идентификатор операции уже занят')
                if prior['state']=='blocked': fail('operation_blocked','Операция требует проверки; данные сохранены')
                if prior['state']=='pending': self._finish_operation(db,prior)
                return {'id':oid,'operation':kind,'completed':True}
            row=self._object(db,oid,deleted=True)
            if db.execute("SELECT 1 FROM operations WHERE object_id=? AND state IN ('pending','blocked')",(oid,)).fetchone():
                fail('operation_pending','Сначала требуется восстановить предыдущую операцию с этой копией')
            if (kind in {'rename','delete'} and row['deleted']) or (kind in {'restore','purge'} and not row['deleted']): fail('invalid_state','Состояние файла изменилось; обновите список')
            if new_name: self._name_free(db,new_name,except_id=oid)
            db.execute("INSERT INTO operations(id,kind,object_id,old_name,new_name,state) VALUES(?,?,?,?,?,'pending')",(request_id,kind,oid,row['name'],new_name)); db.commit()
            self._finish_operation(db,db.execute('SELECT * FROM operations WHERE id=?',(request_id,)).fetchone())
            return {'id':oid,'operation':kind,'completed':True}

    def _token(self,request_id):
        return base64.urlsafe_b64encode(hmac.new(self.key,b'exchange-link\0'+request_id.encode(),hashlib.sha256).digest()).decode().rstrip('=')

    def create_grant(self,oid,*,request_id,expires_at,once=False):
        if type(once)!=bool:fail('invalid_grant','Неверный тип ссылки')
        if not isinstance(request_id,str) or not 1<=len(request_id)<=128 or type(expires_at) not in {int,float}: fail('invalid_grant','Нужны срок и идентификатор ссылки')
        with self._locked() as db:
            self._object(db,oid)
            prior=db.execute('SELECT * FROM grants WHERE request_id=?',(request_id,)).fetchone()
            limit=db.execute('SELECT used FROM single_downloads WHERE request_id=?',(request_id,)).fetchone()
            if prior and (prior['object_id'],prior['expires'],limit is not None)!=(oid,expires_at,once): fail('idempotency_conflict','Идентификатор ссылки уже занят')
            token=self._token(request_id)
            if not prior:
                if expires_at<=self.clock() or expires_at!=expires_at or expires_at==float('inf'): fail('invalid_expiry','Нужен конечный срок в будущем')
                db.execute('INSERT INTO grants(request_id,digest,object_id,expires) VALUES(?,?,?,?)',(request_id,hashlib.sha256(token.encode()).hexdigest(),oid,expires_at))
                if once:db.execute('INSERT INTO single_downloads(request_id) VALUES(?)',(request_id,))
                db.commit()
            return {'once':once,'used':bool(limit and limit[0]),'token':token,'expires_at':expires_at,'revoked':bool(prior and prior['revoked']),'object_id':oid,'request_id':request_id}

    def grants(self,prefix=""):
        with self._locked() as db:
            return [dict(r) for r in db.execute('SELECT g.request_id,g.object_id,g.expires,g.revoked,o.name,s.used IS NOT NULL AS "once",coalesce(s.used,0) AS used FROM grants g JOIN objects o ON o.id=g.object_id LEFT JOIN single_downloads s USING(request_id) WHERE substr(g.request_id,1,length(?))=? ORDER BY g.rowid DESC LIMIT 200',(prefix,prefix)).fetchall()]

    def revoke_grant(self,request_id):
        with self._locked() as db:
            if not db.execute('SELECT 1 FROM grants WHERE request_id=?',(request_id,)).fetchone(): fail('unknown_grant','Ссылка недоступна')
            db.execute('UPDATE grants SET revoked=1 WHERE request_id=?',(request_id,)); db.commit()
            return {'revoked':True}

    def _grant_object(self,db,token,*,streaming=False):
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token): fail('unavailable','Ссылка истекла или недоступна')
        row=db.execute('SELECT * FROM grants WHERE digest=?',(hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if row is None or row['revoked']: fail('unavailable','Ссылка истекла или недоступна')
        if not streaming and db.execute('SELECT 1 FROM single_downloads WHERE request_id=? AND used=1',(row['request_id'],)).fetchone():
            fail('unavailable','Ссылка уже использована')
        if self.clock()>=row['expires']:
            db.execute('UPDATE grants SET revoked=1 WHERE request_id=?',(row['request_id'],)); db.commit(); fail('unavailable','Ссылка истекла или недоступна')
        return self._object(db,row['object_id'])

    def grant_info(self,token):
        with self._locked() as db:
            row=self._grant_object(db,token)
            return {k:row[k] for k in ('id','name','size','sha')}

    def iter_download(self,token=None,*,object_id=None,start=0,end=None,still_authorized=lambda:True,head=False):
        # Also own the descriptor if metadata validation or releasing the DB lock fails.
        with self.download_guard(), ExitStack() as opened:
            with self._locked() as db:
                row=self._grant_object(db,token) if token is not None else self._object(db,object_id)
                stop=row['size'] if end is None else end
                if type(start) is not int or type(stop) is not int or not 0<=start<=stop<=row['size']: fail('invalid_range','Диапазон вне файла')
                fd=open_regular(self.objects/row['id'])
                opened.callback(os.close,fd)
                if identity(os.fstat(fd))!=(row['dev'],row['ino'],row['size'],row['mtime']):
                    fail('file_changed','Опубликованный объект изменился')
                if token is not None and not head:
                    if not still_authorized():fail('unavailable','Доступ отозван')
                    # The exchange lock spans validation and the first GET, including an empty file.
                    db.execute('UPDATE single_downloads SET used=1 WHERE request_id=(SELECT request_id FROM grants WHERE digest=?)',(hashlib.sha256(token.encode()).hexdigest(),))
                    db.commit()
            if head:return
            os.lseek(fd,start,os.SEEK_SET); left=stop-start
            while left:
                if not still_authorized(): fail('unavailable','Доступ отозван')
                with self._locked() as db:
                    if token is not None: self._grant_object(db,token,streaming=True)
                    else: self._object(db,row['id'])
                block=os.read(fd,min(BLOCK,left))
                if not block: fail('file_changed','Опубликованный объект усечён')
                left-=len(block); yield block
