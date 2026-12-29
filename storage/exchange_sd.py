"""Ordinary SD files behind a pinned, verified mount FD.

Unlike TreeExchange, this provider never needs hardlinks or a SQLite database
on the removable filesystem. Private indexing/journals stay on the builtin
drive. The card contains ordinary user files and one explicitly owned staging/
trash workspace. No path-based mount fallback, format or device adoption.
"""
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import threading
import time

from exchange_core import BLOCK, ID, SHA, ExchangeError, fail, filename, open_regular, secure_dir
from exchange_tree import keyname
from exchange_volumes import fd_mount_id, normalized_status, same_attachment

WORKSPACE_PREFIX = '.timenti-kvm-'
MAX_DIRECTORY_ENTRIES = 5000
MAX_PATH_DEPTH = 32
MAX_PURGE_ENTRIES = 10000


def encoded(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'))


def parts(path, *, root=False, internal=False):
    try:
        invalid = not isinstance(path, str) or '\x00' in path or len(path.encode('utf-8', 'strict')) > 4096
    except UnicodeError:
        invalid = True
    if invalid:
        fail('invalid_name', 'Недопустимый путь на SD-карте')
    if path == '' and root:
        return []
    result = path.split('/')
    if (not result or len(result) > MAX_PATH_DEPTH or any(not item or item in {'.', '..'} for item in result)
            or (not internal and result[0].startswith(WORKSPACE_PREFIX))):
        fail('invalid_name', 'Недопустимый путь на SD-карте')
    return result


def new_path(path, *, root=False):
    value = keyname(path, root=root)
    parts(value, root=root)
    return value


def fingerprint(info, kind='file'):
    return (info.st_dev, info.st_ino, info.st_size if kind == 'file' else 0,
            info.st_mtime_ns, info.st_ctime_ns)


def row_fingerprint(row):
    return tuple(row[name] for name in ('dev', 'ino', 'size', 'mtime', 'ctime'))


def _rename_call(library):
    """Prefer libc. Some musl versions expose only the kernel entry point."""
    signature = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    call = getattr(library, 'renameat2', None)
    if call is not None:
        call.argtypes = signature
        call.restype = ctypes.c_int
        return call, ()
    # Linux syscall_64.tbl and asm-generic/unistd.h. Only allow known LP64 ABIs.
    # Never emulate NOREPLACE with a check followed by a destructive rename.
    abi = getattr(sys.implementation, '_multiarch', '')
    number = {'x86_64-linux-musl': 316, 'aarch64-linux-musl': 276}.get(abi)
    syscall = getattr(library, 'syscall', None)
    if (sys.platform != 'linux' or number is None or syscall is None
            or ctypes.sizeof(ctypes.c_void_p) != 8 or ctypes.sizeof(ctypes.c_long) != 8):
        fail('volume_unsupported', 'Нет безопасной атомарной публикации на этой системе')
    syscall.argtypes = [ctypes.c_long, *signature]
    syscall.restype = ctypes.c_long
    return syscall, (number,)


def rename_noreplace(source_fd, source, target_fd, target):
    """One atomic no-overwrite rename, including on filesystems without links."""
    call, prefix = _rename_call(ctypes.CDLL(None, use_errno=True))
    if call(*prefix, source_fd, os.fsencode(source), target_fd, os.fsencode(target), 1):
        code = ctypes.get_errno()
        if code in {errno.EEXIST, errno.ENOTEMPTY}:
            fail('name_exists', 'Файл или папка с таким именем уже существует')
        if code in {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}:
            fail('volume_unsupported', 'Файловая система не поддерживает безопасную публикацию без перезаписи')
        raise OSError(code, os.strerror(code))


class SDStore:
    volume_id = 'sd'

    @staticmethod
    def capabilities(available, writable):
        return {name: bool(available and (name in {'preview', 'download'} or writable and name in {
            'upload', 'mkdir', 'rename', 'trash', 'restore', 'purge'})) for name in (
            'preview', 'download', 'upload', 'mkdir', 'rename', 'copy', 'move', 'trash', 'restore',
            'purge', 'share', 'cross_volume')}

    def __init__(self, builtin_store, broker, descriptor, *, reserve_bytes=64 * 1024 * 1024):
        if type(reserve_bytes) is not int or reserve_bytes < 0:
            fail('invalid_reserve', 'Недопустимый резерв SD-карты')
        descriptor = normalized_status(descriptor)
        if not descriptor['available']:
            fail('volume_unavailable', 'SD-карта сейчас недоступна')
        self.builtin_store, self.broker, self.descriptor = builtin_store, broker, dict(descriptor)
        self.media_id, self.generation = descriptor['media_id'], descriptor['generation']
        self.reserve, self.clock = reserve_bytes, time.time
        self.mutex = threading.RLock()
        self.guard_local = threading.local()
        self.meta = builtin_store.meta / 'volumes' / 'sd' / self.media_id
        for directory in (builtin_store.meta / 'volumes', builtin_store.meta / 'volumes/sd', self.meta):
            secure_dir(directory, 0o700)
        self.locks = self.meta / 'locks'
        secure_dir(self.locks, 0o700)
        self.lock_path, self.db_path = self.meta / 'state.lock', self.meta / 'state.sqlite'
        for path in (self.lock_path, self.db_path):
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    fail('unsafe_metadata', 'Недопустимые метаданные SD-карты')
            finally:
                os.close(fd)
        with self._locked() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS entries(
                  id TEXT PRIMARY KEY,path TEXT NOT NULL,location TEXT NOT NULL,kind TEXT NOT NULL,
                  dev INTEGER NOT NULL,ino INTEGER NOT NULL,size INTEGER NOT NULL,mtime INTEGER NOT NULL,
                  ctime INTEGER NOT NULL,revision TEXT NOT NULL,sha TEXT,deleted INTEGER NOT NULL DEFAULT 0,
                  purged INTEGER NOT NULL DEFAULT 0,stale INTEGER NOT NULL DEFAULT 0);
                CREATE UNIQUE INDEX IF NOT EXISTS sd_live_path ON entries(path) WHERE deleted=0 AND stale=0;
                CREATE TABLE IF NOT EXISTS uploads(
                  id TEXT PRIMARY KEY,actor TEXT NOT NULL,request_id TEXT NOT NULL,name TEXT NOT NULL,
                  name_key TEXT NOT NULL,size INTEGER NOT NULL,sha TEXT NOT NULL,offset INTEGER NOT NULL DEFAULT 0,
                  state TEXT NOT NULL,verified_dev INTEGER,verified_ino INTEGER,verified_mtime INTEGER,
                  error_code TEXT,error_message TEXT,UNIQUE(actor,request_id));
                CREATE TABLE IF NOT EXISTS web_replacements(
                  uid TEXT PRIMARY KEY, entry_id TEXT NOT NULL, revision TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations(
                  id TEXT PRIMARY KEY,request TEXT NOT NULL,kind TEXT NOT NULL,entry_id TEXT NOT NULL,
                  source TEXT NOT NULL,target TEXT,state TEXT NOT NULL,result TEXT);
                CREATE TABLE IF NOT EXISTS actions(
                  id TEXT PRIMARY KEY,request TEXT NOT NULL,state TEXT NOT NULL,result TEXT);
            ''')
            existing = db.execute("SELECT value FROM settings WHERE key='media_id'").fetchone()
            if existing and existing['value'] != self.media_id:
                fail('volume_changed', 'Идентификатор SD-карты не совпал')
            db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('media_id',?)", (self.media_id,))
            db.commit()

    @contextmanager
    def _locked(self):
        with self.mutex:
            lock = open_regular(self.lock_path, os.O_RDWR)
            connection = None
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                connection = sqlite3.connect(self.db_path, timeout=10)
                connection.row_factory = sqlite3.Row
                connection.execute('PRAGMA journal_mode=WAL')
                connection.execute('PRAGMA synchronous=FULL')
                yield connection
            finally:
                if connection is not None:
                    connection.close()
                fcntl.flock(lock, fcntl.LOCK_UN)
                os.close(lock)

    def _current(self, *, write=False):
        current = same_attachment(self.descriptor, self.broker.status())
        if write and not current['writable']:
            fail('volume_read_only', 'SD-карта подключена только для чтения')
        return current

    @contextmanager
    def preview_guard(self):
        with self.builtin_store.download_guard():
            self._current()
            self.guard_local.depth = getattr(self.guard_local, 'depth', 0) + 1
            try:
                yield
                self._current()
            finally:
                self.guard_local.depth -= 1

    download_guard = preview_guard

    @contextmanager
    def storage_guard(self):
        with self.builtin_store.storage_guard():
            self._current(write=True)
            yield
            self._current(write=True)

    @contextmanager
    def _operation(self, *, write=False):
        guard = self.storage_guard if write else self.preview_guard
        with guard(), self.broker.open(self.descriptor, write=write) as lease:
            lease.check(write=write)
            yield lease

    def _directory(self, lease, path='', *, create=False, internal=False):
        current = os.dup(lease.fd)
        try:
            for component in parts(path, root=True, internal=internal):
                lease.check(write=create)
                if create:
                    try:
                        os.mkdir(component, 0o700, dir_fd=current)
                        os.fsync(current)
                    except FileExistsError:
                        pass
                following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=current)
                info = os.fstat(following)
                if info.st_dev != os.fstat(lease.fd).st_dev or fd_mount_id(following) != self.descriptor['mount_id']:
                    os.close(following)
                    fail('volume_changed', 'Вложенный накопитель не входит в эту SD-карту')
                os.close(current)
                current = following
            return current
        except BaseException:
            os.close(current)
            raise

    @contextmanager
    def _parent(self, lease, path, *, create=False, internal=False):
        values = parts(path, internal=internal)
        directory = self._directory(lease, '/'.join(values[:-1]), create=create, internal=internal)
        try:
            yield directory, values[-1]
        finally:
            os.close(directory)

    def _stat(self, lease, path, *, internal=False):
        with self._parent(lease, path, internal=internal) as (directory, name):
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if info.st_dev != os.fstat(lease.fd).st_dev or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                fail('not_regular', 'Ссылки, устройства и вложенные накопители недоступны')
            return info

    def _open_file(self, lease, path, flags=os.O_RDONLY, *, internal=False):
        with self._parent(lease, path, internal=internal) as (directory, name):
            fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_dev != os.fstat(lease.fd).st_dev
                or fd_mount_id(fd) != self.descriptor['mount_id']):
            os.close(fd)
            fail('not_regular', 'Ожидался обычный файл SD-карты')
        return fd

    def _revision(self, path, info, kind):
        return hashlib.sha256(encoded([self.media_id, path, kind, fingerprint(info, kind)]).encode()).hexdigest()

    def _register(self, db, path, info, *, oid=None, sha=None):
        kind = 'directory' if stat.S_ISDIR(info.st_mode) else 'file'
        previous = db.execute('SELECT * FROM entries WHERE path=? AND deleted=0 AND stale=0', (path,)).fetchone()
        current = fingerprint(info, kind)
        if (previous and kind == 'directory' and previous['kind'] == kind
                and (previous['dev'], previous['ino']) == current[:2]
                and (oid is None or oid == previous['id'])):
            db.execute('UPDATE entries SET size=?,mtime=?,ctime=?,revision=? WHERE id=?',
                       (*current[2:], self._revision(path, info, kind), previous['id']))
            return dict(db.execute('SELECT * FROM entries WHERE id=?', (previous['id'],)).fetchone())
        if previous and row_fingerprint(previous) == current and (oid is None or oid == previous['id']):
            return dict(previous)
        if previous:
            db.execute('UPDATE entries SET stale=1 WHERE id=?', (previous['id'],))
        oid = oid or secrets.token_hex(16)
        revision = self._revision(path, info, kind)
        db.execute('''INSERT INTO entries(id,path,location,kind,dev,ino,size,mtime,ctime,revision,sha)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                   (oid, path, path, kind, *current, revision, sha))
        return dict(db.execute('SELECT * FROM entries WHERE id=?', (oid,)).fetchone())

    def _entry(self, db, oid, *, deleted=False):
        if not isinstance(oid, str) or not ID.fullmatch(oid):
            fail('unavailable', 'Файл SD-карты недоступен')
        row = db.execute('SELECT * FROM entries WHERE id=? AND purged=0 AND stale=0', (oid,)).fetchone()
        if row is None or (row['deleted'] and not deleted):
            fail('unavailable', 'Файл SD-карты недоступен')
        return dict(row)

    @staticmethod
    def _public(row):
        value = {'id': row['id'], 'path': row['path'], 'name': row['path'].rsplit('/', 1)[-1],
                 'type': row['kind'], 'size': row['size'], 'mtime': row['mtime']}
        if row.get('sha'):
            value['sha'] = row['sha']
        return value

    def _check_entry(self, lease, row):
        try:
            info = self._stat(lease, row['location'], internal=bool(row['deleted']))
        except FileNotFoundError:
            fail('unavailable', 'Файл удалён или перемещён вне сайта')
        expected, actual = row_fingerprint(row), fingerprint(info, row['kind'])
        if (actual[:2] != expected[:2] if row['kind'] == 'directory' else actual != expected):
            fail('file_changed', 'Файл SD-карты изменился. Обновите список')
        return info

    def explorer(self, path='', *, deleted=False, offset=0, limit=200, search='', sort='name', order='asc'):
        parts(path, root=True)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            fail('invalid_page', 'Неверная страница списка')
        if sort not in {'name', 'mtime', 'size', 'type'} or order not in {'asc', 'desc'} or not isinstance(search, str):
            fail('invalid_page', 'Неверная сортировка')
        with self._operation() as lease, self._locked() as db:
            rows = []
            if deleted:
                for entry in db.execute('SELECT * FROM entries WHERE deleted=1 AND purged=0 AND stale=0').fetchall():
                    row = dict(entry)
                    self._check_entry(lease, row)
                    rows.append(self._public(row))
            else:
                directory = self._directory(lease, path)
                try:
                    with os.scandir(directory) as children:
                        for count, item in enumerate(children, 1):
                            if count > MAX_DIRECTORY_ENTRIES:
                                fail('volume_listing_limit', 'В папке слишком много элементов для одного списка')
                            if not path and item.name.startswith(WORKSPACE_PREFIX):
                                continue
                            try:
                                item.name.encode('utf-8', 'strict')
                                info = item.stat(follow_symlinks=False)
                            except (OSError, UnicodeError):
                                continue
                            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)) or info.st_dev != os.fstat(lease.fd).st_dev:
                                continue
                            relative = (path + '/' if path else '') + item.name
                            rows.append(self._public(self._register(db, relative, info)))
                    lease.check()
                    db.commit()
                finally:
                    os.close(directory)
        rows = [row for row in rows if search.casefold() in row['name'].casefold()]
        def sort_key(row):
            value = row['name'].casefold() if sort == 'name' else row['name'].rsplit('.', 1)[-1].casefold() if sort == 'type' else row[sort]
            return value, row['name'].casefold(), row['id']
        rows.sort(key=sort_key, reverse=order == 'desc')
        if not deleted:
            rows.sort(key=lambda row: row['type'] != 'directory')
        return {'entries': rows[offset:offset + limit], 'path': path, 'total': len(rows), 'offset': offset}

    def list_files(self, *, deleted=False, limit=200, offset=0):
        return self.explorer(deleted=deleted, limit=limit, offset=offset)['entries']

    def _capacity(self, db, lease):
        info = os.fstatvfs(lease.fd)
        free = info.f_bavail * info.f_frsize
        pending = db.execute("SELECT COALESCE(SUM(size-offset),0) FROM uploads WHERE state='receiving'").fetchone()[0]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='s3_card_files'").fetchone():
            pending += db.execute('SELECT COALESCE(SUM(reserved),0) FROM s3_card_files').fetchone()[0]
        trash = db.execute('SELECT COALESCE(SUM(size),0) FROM entries WHERE deleted=1 AND purged=0 AND stale=0').fetchone()[0]
        return {'filesystem_bytes': info.f_blocks * info.f_frsize, 'free_bytes': free, 'reserve_bytes': self.reserve,
                'pending_bytes': pending, 'trash_bytes': trash,
                'available_for_new_upload_bytes': max(0, free - self.reserve - pending)}

    def capacity(self):
        with self._operation() as lease, self._locked() as db:
            return self._capacity(db, lease)

    def object_info(self, oid):
        with self._operation() as lease, self._locked() as db:
            row = self._entry(db, oid)
            if row['kind'] != 'file':
                fail('not_regular', 'Выберите обычный файл')
            self._check_entry(lease, row)
            return {'id': row['id'], 'name': row['path'], 'size': row['size'],
                    'sha': row['sha'] or row['revision']}

    def open_source(self, oid):
        if not getattr(self.guard_local, 'depth', 0):
            fail('hardware_unavailable', 'Для чтения требуется защищённая сессия SD-карты')
        with self.broker.open(self.descriptor) as lease, self._locked() as db:
            row = self._entry(db, oid)
            if row['kind'] != 'file':
                fail('not_regular', 'Выберите обычный файл')
            self._check_entry(lease, row)
            fd = self._open_file(lease, row['location'])
            try:
                if fingerprint(os.fstat(fd)) != row_fingerprint(row):
                    fail('file_changed', 'Файл SD-карты изменился')
                snapshot = {'id': row['id'], 'name': row['path'], 'size': row['size'], 'dev': row['dev'],
                            'ino': row['ino'], 'mtime': row['mtime'], 'ctime': row['ctime'], 'sha': row['revision'],
                            'media_id': self.media_id, 'generation': self.generation}
                return snapshot, fd
            except BaseException:
                os.close(fd)
                raise

    def check_source(self, snapshot, fd):
        self._current()
        if snapshot.get('generation') != self.generation or snapshot.get('media_id') != self.media_id:
            fail('volume_changed', 'SD-карта изменилась')
        with self._locked() as db:
            row = self._entry(db, snapshot['id'])
            if row['revision'] != snapshot['sha'] or fingerprint(os.fstat(fd)) != row_fingerprint(row):
                fail('file_changed', 'Файл SD-карты изменился')

    def cache_live(self, oid, revision_hash):
        with self._locked() as db:
            return bool(db.execute('SELECT 1 FROM entries WHERE id=? AND revision=? AND deleted=0 AND purged=0 AND stale=0',
                                   (oid, revision_hash)).fetchone())

    def iter_download(self, token=None, *, object_id=None, start=0, end=None, still_authorized=lambda: True):
        if token is not None:
            fail('volume_unsupported', 'Гостевые ссылки на SD-карту не поддерживаются')
        with self.preview_guard():
            snapshot, fd = self.open_source(object_id)
            try:
                stop = snapshot['size'] if end is None else end
                if type(start) is not int or type(stop) is not int or not 0 <= start <= stop <= snapshot['size']:
                    fail('invalid_range', 'Недопустимый диапазон')
                self.check_source(snapshot, fd)
                if not still_authorized():
                    fail('unauthorized', 'Доступ отозван')
                os.lseek(fd, start, os.SEEK_SET)
                left = stop - start
                while left:
                    if not still_authorized():
                        fail('unauthorized', 'Доступ отозван')
                    self.check_source(snapshot, fd)
                    data = os.read(fd, min(BLOCK, left))
                    if not data:
                        fail('file_changed', 'Файл SD-карты усечён')
                    left -= len(data)
                    yield data
            finally:
                os.close(fd)

    def _unsupported(self, *args, **kwargs):
        fail('volume_unsupported', 'Эта операция для SD-карты пока недоступна')

    create_grant = grants = grant_info = revoke_grant = _unsupported

    def _workspace_name(self, db, *, create=False):
        value = db.execute("SELECT value FROM settings WHERE key='workspace'").fetchone()
        if value is None and create:
            name = WORKSPACE_PREFIX + secrets.token_hex(16)
            db.execute("INSERT INTO settings(key,value) VALUES('workspace',?)", (name,))
            db.commit()  # Durable ownership intent precedes mkdir on the card.
        elif value:
            name = value['value']
        else:
            return None
        if not re.fullmatch(re.escape(WORKSPACE_PREFIX) + '[a-f0-9]{32}', name):
            fail('unsafe_metadata', 'Недопустимый служебный каталог SD-карты')
        return name

    def _workspace(self, lease, db, *, create=False):
        name = self._workspace_name(db, create=create)
        if name is None:
            fail('staging_damaged', 'Служебное хранилище SD-карты отсутствует')
        # Ownership is created before the first durable file intent. Once any
        # intent exists, missing proof cannot be recreated: that could revive
        # old operations after an identical, serial-less FAT reformat, including
        # intents beyond recover()'s bounded batch. No schema change is needed.
        history = db.execute('SELECT 1 FROM uploads UNION ALL SELECT 1 FROM operations LIMIT 1').fetchone()
        history = history or db.execute("SELECT 1 FROM settings WHERE key='s3_workspace_history'").fetchone()
        if create and not history:
            lease.check(write=True)
            try:
                os.mkdir(name, 0o700, dir_fd=lease.fd)
                os.fsync(lease.fd)
            except FileExistsError:
                pass
        try:
            directory = self._directory(lease, name, internal=True)
        except OSError:
            if history:
                lease.check(write=create)
                fail('unsafe_directory', 'Служебный каталог SD-карты отсутствует или изменён; прежние операции остановлены')
            raise
        try:
            marker = (encoded({'protocol': 1, 'media_id': self.media_id, 'workspace': name}) + '\n').encode()
            try:
                fd = os.open('owner.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
            except FileNotFoundError:
                if not create or history:
                    fail('unsafe_directory', 'Нет подтверждения принадлежности служебного каталога')
                with os.scandir(directory) as children:
                    if next(children, None) is not None:
                        fail('unsafe_directory', 'Существующий каталог не будет принят как служебный')
                fd = os.open('owner.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                try:
                    if os.write(fd, marker) != len(marker):
                        fail('short_write', 'Не записан служебный маркер SD-карты')
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.fsync(directory)
            else:
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size != len(marker) or os.read(fd, len(marker) + 1) != marker:
                        fail('unsafe_directory', 'Служебный каталог SD-карты изменился')
                finally:
                    os.close(fd)
            for child in ('staging', 'trash'):
                if create:
                    try:
                        os.mkdir(child, 0o700, dir_fd=directory)
                        os.fsync(directory)
                    except FileExistsError:
                        pass
                checked = os.open(child, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
                try:
                    if os.fstat(checked).st_dev != os.fstat(lease.fd).st_dev:
                        fail('volume_changed', 'Служебный каталог находится на другом накопителе')
                finally:
                    os.close(checked)
            return name
        finally:
            os.close(directory)

    def _name_free(self, db, lease, path, *, except_id=None, replacing=False):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='s3_card_uploads'").fetchone():
            for row in db.execute("SELECT id,object_key FROM s3_card_uploads WHERE state IN ('receiving','completing')"):
                if row['id'] != except_id and row['object_key'].casefold() == path.casefold():
                    fail('name_exists', 'Это имя занято незавершённой S3-загрузкой')
        for row in db.execute("SELECT id,name FROM uploads WHERE state IN ('receiving','verifying','verified')"):
            if row['id'] != except_id and row['name'].casefold() == path.casefold():
                fail('name_exists', 'Это имя занято незавершённой загрузкой')
        if replacing:
            return  # the exact destination was checked under this same lock
        try:
            self._stat(lease, path)
        except FileNotFoundError:
            return
        fail('name_exists', 'Файл или папка с таким именем уже существует')

    @contextmanager
    def _upload_lock(self, uid):
        if not isinstance(uid, str) or not ID.fullmatch(uid):
            fail('unknown_upload', 'Передача недоступна')
        fd = os.open(self.locks / uid, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                fail('unsafe_metadata', 'Недопустимая блокировка передачи')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fail('upload_busy', 'Передача уже обрабатывается')
            yield
        finally:
            os.close(fd)

    def _upload(self, db, uid, actor=None):
        if not isinstance(uid, str) or not ID.fullmatch(uid):
            fail('unknown_upload', 'Передача недоступна')
        row = db.execute('SELECT * FROM uploads WHERE id=?', (uid,)).fetchone()
        if row is None or actor is not None and row['actor'] != actor:
            fail('unknown_upload', 'Передача недоступна')
        return dict(row)

    @staticmethod
    def _status(row):
        return {key: row[key] for key in ('id', 'name', 'size', 'sha', 'offset', 'state', 'error_code', 'error_message')}

    def status(self, actor, uid):
        self._current()
        with self._locked() as db:
            return self._status(self._upload(db, uid, actor))

    def uploads(self, actor):
        self._current()
        with self._locked() as db:
            return [self._status(row) for row in db.execute(
                "SELECT * FROM uploads WHERE actor=? AND state NOT IN ('committed','cancelled') ORDER BY rowid DESC LIMIT 200", (actor,))]

    def owner_uploads(self, offset=0):
        if type(offset) is not int or offset < 0:
            fail('invalid_page', 'Неверная страница передач')
        self._current()
        with self._locked() as db:
            return [dict(self._status(row), actor=row['actor']) for row in db.execute(
                "SELECT * FROM uploads WHERE state NOT IN ('committed','cancelled') ORDER BY rowid DESC LIMIT 200 OFFSET ?", (offset,))]

    def begin(self, actor, request_id, name, size, sha256):
        return self.begin_path(actor, request_id, filename(name), size, sha256)

    def begin_path(self, actor, request_id, path, size, sha256, *, replace_id=None):
        path = new_path(path)
        if (not isinstance(actor, str) or not actor or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128
                or type(size) is not int or not 0 <= size <= 2 ** 63 - 1 or not isinstance(sha256, str) or not SHA.fullmatch(sha256)):
            fail('invalid_manifest', 'Нужны имя, размер, SHA-256 и идентификатор передачи')
        if self.descriptor['filesystem'] == 'vfat' and size > 2 ** 32 - 1:
            fail('file_too_large', 'Формат FAT допускает файлы размером до 4 ГиБ минус 1 байт')
        with self._operation(write=True) as lease, self._locked() as db:
            lease.check(write=True)
            previous = db.execute('SELECT * FROM uploads WHERE actor=? AND request_id=?', (actor, request_id)).fetchone()
            if previous:
                old = db.execute('SELECT entry_id FROM web_replacements WHERE uid=?', (previous['id'],)).fetchone()
                if (previous['name'], previous['size'], previous['sha'], old[0] if old else None) != (path, size, sha256, replace_id):
                    fail('idempotency_conflict', 'Идентификатор уже использован для другой загрузки')
                if previous['state'] == 'receiving' and previous['offset'] == 0:
                    # Resume the narrow crash window after durable intent and
                    # before creating this exact, still-empty staging file.
                    workspace = self._workspace(lease, db, create=True)
                    self._empty_staging(lease, workspace, previous['id'])
                return self._status(previous)
            if replace_id is not None:
                current = self._entry(db, replace_id)
                if current['kind'] != 'file' or current['path'] != path:
                    fail('file_changed', 'Файл изменился. Обновите список')
                self._check_entry(lease, current)
            self._name_free(db, lease, path, replacing=replace_id is not None)
            if size > self._capacity(db, lease)['available_for_new_upload_bytes']:
                fail('insufficient_space', 'Недостаточно места на SD-карте с учётом резерва')
            workspace = self._workspace(lease, db, create=True)
            uid = secrets.token_hex(16)
            if replace_id is not None:
                db.execute('INSERT INTO web_replacements VALUES(?,?,?)', (uid, replace_id, current['revision']))
            # The journal owns this exact temporary name before file creation.
            db.execute('''INSERT INTO uploads(id,actor,request_id,name,name_key,size,sha,state)
                          VALUES(?,?,?,?,?,?,?,'receiving')''', (uid, actor, request_id, path, path.casefold(), size, sha256))
            db.commit()
            self._empty_staging(lease, workspace, uid)
            return self._status(self._upload(db, uid, actor))

    def _empty_staging(self, lease, workspace, uid):
        lease.check(write=True)
        with self._parent(lease, workspace + '/staging/' + uid, internal=True) as (directory, name):
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            except FileExistsError:
                # An interrupted first chunk may already have an unacknowledged
                # tail. append() truncates it under the upload lock, never here.
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        fail('staging_damaged', 'Недопустимый временный файл')
                finally:
                    os.close(fd)
                return
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)

    def append(self, actor, uid, offset, source, length):
        if type(offset) is not int or offset < 0 or type(length) is not int or not 0 <= length <= 16 * 1024 * 1024:
            fail('invalid_range', 'Неверное смещение или размер порции')
        with self._operation(write=True) as lease, self._upload_lock(uid):
            with self._locked() as db:
                row = self._upload(db, uid, actor)
                if row['state'] != 'receiving' or offset != row['offset']:
                    fail('offset_conflict', 'Перечитайте состояние передачи')
                if offset + length > row['size']:
                    fail('length_exceeded', 'Данные превышают заявленный размер')
                workspace = self._workspace(lease, db)
            fd = self._open_file(lease, workspace + '/staging/' + uid, os.O_RDWR, internal=True)
            try:
                if os.fstat(fd).st_size < offset:
                    fail('staging_damaged', 'Временный файл меньше подтверждённого размера')
                lease.check(write=True)
                if os.fstat(fd).st_nlink != 1:
                    fail('staging_damaged', 'Временный файл имеет внешние ссылки; запись остановлена')
                os.ftruncate(fd, offset)
                os.fsync(fd)
                os.lseek(fd, offset, os.SEEK_SET)
                with self._locked() as db:
                    capacity = self._capacity(db, lease)
                    if capacity['free_bytes'] - self.reserve < capacity['pending_bytes']:
                        fail('insufficient_space', 'Свободное место уменьшилось; передача сохранена')
                left = length
                while left:
                    lease.check(write=True)
                    block = source.read(min(BLOCK, left))
                    if not block or len(block) > min(BLOCK, left):
                        fail('incomplete_chunk', 'Порция данных получена не полностью')
                    # The network read may have blocked while the physical
                    # attachment changed. Never write its late body blindly.
                    lease.check(write=True)
                    view = memoryview(block)
                    while view:
                        lease.check(write=True)
                        if os.fstat(fd).st_nlink != 1:
                            fail('staging_damaged', 'Временный файл имеет внешние ссылки; запись остановлена')
                        written = os.write(fd, view)
                        if written <= 0:
                            fail('short_write', 'SD-карта не приняла данные')
                        view = view[written:]
                    left -= len(block)
                os.fsync(fd)
                lease.check(write=True)
                with self._locked() as db:
                    db.execute('UPDATE uploads SET offset=?,error_code=NULL,error_message=NULL WHERE id=?', (offset + length, uid))
                    db.commit()
            finally:
                os.close(fd)
            return self.status(actor, uid)

    def _save_previous(self, db, lease, row, trash):
        """Keep the live name intact until a durable, complete predecessor exists.

        FAT on the board has neither hard links nor RENAME_EXCHANGE. Never
        displace the live entry to make space. All SD writers share _locked.
        """
        if self._capacity(db, lease)['available_for_new_upload_bytes'] < row['size']:
            fail('insufficient_space', 'На карте не хватает места для сохранения прежней версии')
        expected = row_fingerprint(row)
        with self._parent(lease, trash, internal=True) as (directory, leaf):
            source = self._open_file(lease, row['location'])
            try:
                if fingerprint(os.fstat(source)) != expected:
                    fail('file_changed', 'Файл изменился до сохранения копии')
                lease.check(write=True)
                name = '.version-' + secrets.token_hex(16)
                out = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=directory)
                verified = False
                try:
                    old_hash = hashlib.sha256()
                    left = row['size']
                    while left:
                        lease.check(write=True)
                        block = os.read(source, min(BLOCK, left))
                        if not block:
                            fail('file_changed', 'Исходный файл усечён')
                        old_hash.update(block)
                        left -= len(block)
                        view = memoryview(block)
                        while view:
                            n = os.write(out, view)
                            if n <= 0:
                                fail('short_write', 'Не удалось сохранить прежнюю версию')
                            view = view[n:]
                    os.fsync(out)
                    os.lseek(out, 0, os.SEEK_SET)
                    check = hashlib.sha256()
                    while True:
                        lease.check(write=True)
                        chunk = os.read(out, BLOCK)
                        if not chunk:
                            break
                        check.update(chunk)
                    if (fingerprint(os.fstat(source)) != expected or check.digest() != old_hash.digest()
                            or row['sha'] and row['sha'] != old_hash.hexdigest()):
                        fail('file_changed', 'Содержимое прежней версии не подтверждено')
                    lease.check(write=True)
                    st = os.fstat(out)
                    if (st.st_nlink != 1 or st.st_size != row['size'] or
                            fingerprint(os.stat(name, dir_fd=directory, follow_symlinks=False)) != fingerprint(st)):
                        fail('file_changed', 'Резервная копия изменилась')
                    os.fsync(directory)
                    verified = True
                    return name, list(fingerprint(st)), old_hash.hexdigest()
                finally:
                    try:
                        if not verified:
                            lease.check(write=True)
                            try:
                                st = os.stat(name, dir_fd=directory, follow_symlinks=False)
                                if os.path.samestat(st, os.fstat(out)):
                                    os.unlink(name, dir_fd=directory)
                            except FileNotFoundError:
                                pass
                    finally:
                        os.close(out)
            finally:
                os.close(source)

    def _begin_version(self, db, lease, op, uid, current, workspace):
        # The verified new bytes and the old copy must both be durable before
        # the publication intent. During recovery never infer ownership by name.
        self._check_entry(lease, current)
        self._name_free(db, lease, current['path'], except_id=uid, replacing=True)
        trash = workspace + '/trash/' + current['id']
        if self._optional_stat(lease, trash, internal=True) is not None:
            fail('operation_blocked', 'Путь прежней версии уже занят')
        tmp, proof, digest = self._save_previous(db, lease, current, trash)
        request = encoded({'publish': uid, 'revision': current['revision'], 'copy': proof,
                           'tmp': tmp, 'sha': digest})
        db.execute("INSERT INTO operations(id,request,kind,entry_id,source,target,state) VALUES(?,?,'delete',?,?,?,'pending')",
                   (op, request, current['id'], current['location'], trash))
        db.commit()

    def _finish_version(self, db, lease, operation, old, intent):
        uid = intent['publish']
        workspace = self._workspace(lease, db)
        upload = self._upload(db, uid)
        path, trash = operation['source'], operation['target']
        if (operation['id'] not in ('web-replace-' + uid, 's3-replace-' + uid)
                or old['revision'] != intent['revision'] or old['kind'] != 'file' or old['deleted']
                or old['location'] != path or old['path'] != path or upload['name'] != path
                or upload['state'] != 'verified' or trash != workspace + '/trash/' + old['id']):
            fail('operation_blocked', 'Не подтверждена операция сохранения')
        staged = workspace + '/staging/' + uid
        new_id = (upload['verified_dev'], upload['verified_ino'], upload['size'], upload['verified_mtime'])
        # A crash on either side of the private rename leaves a recoverable
        # inode. The public name has not been moved out of the way.
        tmp = intent['tmp']
        if not re.fullmatch(r'\.version-[0-9a-f]{32}', tmp):
            fail('operation_blocked', 'Не удалось подтвердить служебный путь')
        backup = self._optional_stat(lease, trash, internal=True)
        if backup is None:
            with self._parent(lease, trash, internal=True) as (directory, leaf):
                lease.check(write=True)
                try:
                    st = os.stat(tmp, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    fail('operation_blocked', 'Пропала резервная копия')
                if list(fingerprint(st)) != intent['copy'] or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    fail('operation_blocked', 'Резервная копия изменилась')
                rename_noreplace(directory, tmp, directory, leaf)
                os.fsync(directory)
                backup = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
        if (list(fingerprint(backup)[:4]) != intent['copy'][:4] or backup.st_nlink != 1
                or not stat.S_ISREG(backup.st_mode)):
            fail('operation_blocked', 'Резервная копия недоступна или изменилась')
        with self._parent(lease, staged, internal=True) as (src, sn), self._parent(lease, path) as (dst, dn):
            lease.check(write=True)
            try:
                source = os.stat(sn, dir_fd=src, follow_symlinks=False)
            except FileNotFoundError:
                source = None
            if source is not None:
                if not stat.S_ISREG(source.st_mode) or source.st_nlink != 1 or fingerprint(source)[:4] != new_id:
                    fail('staging_damaged', 'Проверенная загрузка изменилась')
                try:
                    live = os.stat(dn, dir_fd=dst, follow_symlinks=False)
                except FileNotFoundError:
                    fail('file_changed', 'Прежняя версия отсутствует')
                if old['stale'] or not stat.S_ISREG(live.st_mode) or fingerprint(live) != row_fingerprint(old):
                    fail('file_changed', 'Прежняя версия изменилась до публикации')
                # Only this exact conditional overwrite uses replace. Creation,
                # restore and rename still require RENAME_NOREPLACE.
                os.replace(sn, dn, src_dir_fd=src, dst_dir_fd=dst)
            try:
                live = os.stat(dn, dir_fd=dst, follow_symlinks=False)
            except FileNotFoundError:
                fail('publication_conflict', 'Не найден готовый файл')
            if not stat.S_ISREG(live.st_mode) or fingerprint(live)[:4] != new_id:
                fail('publication_conflict', 'Не подтверждена новая версия файла')
            os.fsync(dst)
            os.fsync(src)
        lease.check(write=True)
        db.execute("""UPDATE entries SET location=?,dev=?,ino=?,size=?,mtime=?,ctime=?,revision=?,sha=?,
                    deleted=1,stale=0 WHERE id=?""",
                   (trash, *fingerprint(backup), self._revision(path, backup, 'file'), intent['sha'], old['id']))
        result = {'id': old['id'], 'operation': 'delete', 'completed': True}
        db.execute("UPDATE operations SET state='done',result=? WHERE id=?", (encoded(result), operation['id']))
        db.commit()
        return result

    def _retain_web_original(self, db, lease, row, workspace):
        old = db.execute('SELECT * FROM web_replacements WHERE uid=?', (row['id'],)).fetchone()
        if not old:
            return
        op = 'web-replace-' + row['id']
        prior = db.execute('SELECT * FROM operations WHERE id=?', (op,)).fetchone()
        if prior is None:
            try:
                current = self._entry(db, old['entry_id'])
                if current['path'] != row['name'] or current['revision'] != old['revision'] or current['kind'] != 'file':
                    fail('file_changed', 'Файл изменился. Обновите список')
                self._check_entry(lease, current)
                if db.execute("SELECT 1 FROM operations WHERE entry_id=? AND state IN ('pending','blocked')", (current['id'],)).fetchone():
                    fail('operation_pending', 'С файлом уже выполняется операция')
            except ExchangeError:
                db.execute("UPDATE uploads SET state='failed',error_code='file_changed',error_message='Файл изменился. Обновите список' WHERE id=?", (row['id'],))
                db.commit()
                raise
            self._begin_version(db, lease, op, row['id'], current, workspace)
            prior = db.execute('SELECT * FROM operations WHERE id=?', (op,)).fetchone()
        self._finish_operation(db, lease, prior)

    def _publish_upload(self, db, lease, row, workspace):
        source = workspace + '/staging/' + row['id']
        target = row['name']
        expected = row['verified_dev'], row['verified_ino'], row['size'], row['verified_mtime']
        prior = db.execute("SELECT * FROM operations WHERE id IN (?,?) AND state<>'done'",
                           ('web-replace-' + row['id'], 's3-replace-' + row['id'])).fetchone()
        if prior and 'publish' in json.loads(prior['request']):
            self._finish_operation(db, lease, prior)
        try:
            staged = self._stat(lease, source, internal=True)
        except FileNotFoundError:
            staged = None
        if staged is not None:
            if (staged.st_dev, staged.st_ino, staged.st_size, staged.st_mtime_ns) != expected:
                fail('staging_damaged', 'Проверенная загрузка изменилась')
            lease.check(write=True)
            self._retain_web_original(db, lease, row, workspace)
            staged = self._optional_stat(lease, source, internal=True)
        if staged is not None:
            lease.check(write=True)
            with self._parent(lease, source, internal=True) as (src, src_name), self._parent(lease, target, create=True) as (dst, dst_name):
                try:
                    rename_noreplace(src, src_name, dst, dst_name)
                except ExchangeError as error:
                    if error.code == 'name_exists':
                        # The verified source is still present. Allow explicit
                        # cancellation; do not overwrite or strand a reservation.
                        db.execute("UPDATE uploads SET state='failed',error_code='name_exists',error_message='Целевое имя уже занято' WHERE id=?", (row['id'],))
                        db.commit()
                    raise
                os.fsync(src)
                os.fsync(dst)
        info = self._stat(lease, target)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != expected:
            fail('publication_conflict', 'Целевой файл не совпал с проверенной загрузкой')
        lease.check(write=True)
        registered = db.execute('SELECT * FROM entries WHERE id=?', (row['id'],)).fetchone()
        if registered is None:
            self._register(db, target, info, oid=row['id'], sha=row['sha'])
        elif registered['path'] != target or registered['sha'] != row['sha']:
            fail('publication_conflict', 'Конфликт метаданных готового файла')
        db.execute("UPDATE uploads SET state='committed',error_code=NULL,error_message=NULL WHERE id=?", (row['id'],))
        db.commit()

    def commit(self, actor, uid):
        with self._operation(write=True) as lease, self._upload_lock(uid):
            with self._locked() as db:
                row = self._upload(db, uid, actor)
                if row['state'] == 'committed':
                    return self._status(row)
                if row['state'] not in {'receiving', 'verifying', 'verified'} or row['offset'] != row['size']:
                    fail('incomplete_file', 'Файл ещё не получен полностью')
                workspace = self._workspace(lease, db)
                if row['state'] == 'verified':
                    self._publish_upload(db, lease, row, workspace)
                    return self._status(self._upload(db, uid, actor))
                db.execute("UPDATE uploads SET state='verifying' WHERE id=?", (uid,))
                db.commit()
            fd = self._open_file(lease, workspace + '/staging/' + uid, internal=True)
            try:
                before = os.fstat(fd)
                if before.st_size != row['size']:
                    fail('staging_damaged', 'Размер загрузки изменился')
                digest = hashlib.sha256()
                left = row['size']
                while left:
                    lease.check(write=True)
                    data = os.read(fd, min(BLOCK, left))
                    if not data:
                        fail('staging_damaged', 'Загрузка усечена')
                    digest.update(data)
                    left -= len(data)
                if fingerprint(os.fstat(fd)) != fingerprint(before):
                    fail('staging_damaged', 'Загрузка изменилась при проверке')
                if digest.hexdigest() != row['sha']:
                    with self._locked() as db:
                        db.execute("UPDATE uploads SET state='failed',error_code='checksum_mismatch',error_message='SHA-256 не совпал' WHERE id=?", (uid,))
                        db.commit()
                    fail('checksum_mismatch', 'SHA-256 не совпал; файл не опубликован')
            finally:
                os.close(fd)
            lease.check(write=True)
            with self._locked() as db:
                db.execute("UPDATE uploads SET state='verified',verified_dev=?,verified_ino=?,verified_mtime=? WHERE id=?",
                           (before.st_dev, before.st_ino, before.st_mtime_ns, uid))
                db.commit()
                self._publish_upload(db, lease, self._upload(db, uid, actor), workspace)
                return self._status(self._upload(db, uid, actor))

    def abort(self, actor, uid):
        with self._operation(write=True) as lease, self._upload_lock(uid), self._locked() as db:
            row = self._upload(db, uid, actor)
            if row['state'] not in {'receiving', 'failed', 'cancelled'}:
                fail('already_committed', 'Публикуемый или готовый файл нельзя отменить как загрузку')
            workspace = self._workspace(lease, db)
            db.execute("UPDATE uploads SET state='cancelled' WHERE id=?", (uid,))
            db.commit()
            lease.check(write=True)
            with self._parent(lease, workspace + '/staging/' + uid, internal=True) as (directory, name):
                try:
                    os.unlink(name, dir_fd=directory)
                    os.fsync(directory)
                except FileNotFoundError:
                    pass
            return self._status(self._upload(db, uid, actor))

    def owner_abort(self, uid):
        with self._locked() as db:
            actor = self._upload(db, uid)['actor']
        return self.abort(actor, uid)

    def mkdir(self, path):
        path = new_path(path)
        with self._operation(write=True) as lease, self._locked() as db:
            lease.check(write=True)
            with self._parent(lease, path) as (directory, name):
                try:
                    os.mkdir(name, 0o700, dir_fd=directory)
                    os.fsync(directory)
                except FileExistsError:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode):
                        fail('name_exists', 'Имя занято файлом')
            row = self._register(db, path, self._stat(lease, path))
            lease.check(write=True)
            db.commit()
            return self._public(row)

    @staticmethod
    def _identity_matches(info, row):
        # rename changes ctime on ext4. The inode, size and mtime must remain
        # exactly the already-authorized source, including during recovery.
        return fingerprint(info, row['kind'])[:4] == row_fingerprint(row)[:4]

    def _optional_stat(self, lease, path, *, internal=False):
        try:
            return self._stat(lease, path, internal=internal)
        except FileNotFoundError:
            return None

    def _purge_directory(self, lease, directory, budget, depth=0):
        if depth > MAX_PATH_DEPTH:
            fail('volume_listing_limit', 'Папка слишком глубоко вложена для безопасного удаления')
        with os.scandir(directory) as children:
            for item in children:
                budget[0] += 1
                if budget[0] > MAX_PURGE_ENTRIES:
                    fail('volume_listing_limit', 'Удаление большой папки остановлено; оставшиеся данные сохранены в корзине')
                lease.check(write=True)
                info = os.stat(item.name, dir_fd=directory, follow_symlinks=False)
                if info.st_dev != os.fstat(lease.fd).st_dev:
                    fail('volume_changed', 'Вложенный накопитель не будет удалён')
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
                    try:
                        opened = os.fstat(child)
                        if ((opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                                or fd_mount_id(child) != self.descriptor['mount_id']):
                            fail('file_changed', 'Папка изменилась во время удаления')
                        self._purge_directory(lease, child, budget, depth + 1)
                    finally:
                        os.close(child)
                    lease.check(write=True)
                    os.rmdir(item.name, dir_fd=directory)
                else:
                    # A symlink in a trashed ordinary directory is unlinked as
                    # a link; it is never opened or followed.
                    os.unlink(item.name, dir_fd=directory)
        os.fsync(directory)

    def _finish_operation(self, db, lease, operation):
        if operation['state'] == 'done':
            return json.loads(operation['result'])
        if operation['state'] == 'blocked':
            fail('operation_blocked', 'Операция требует проверки; данные сохранены')
        row = dict(db.execute('SELECT * FROM entries WHERE id=?', (operation['entry_id'],)).fetchone())
        kind, source, target = operation['kind'], operation['source'], operation['target']
        if kind == 'delete' and operation['id'].startswith(('web-replace-', 's3-replace-')):
            intent = json.loads(operation['request'])
            if 'publish' in intent:
                return self._finish_version(db, lease, operation, row, intent)
        if kind == 'rename':
            # A serial-less FAT volume may be reformatted with identical BPB
            # bytes. Never replay an old ordinary-file intent without the
            # random workspace ownership proof made before that intent.
            try:
                self._workspace(lease, db)
            except OSError:
                lease.check(write=True)
                fail('unsafe_directory', 'Нет подтверждения принадлежности служебного каталога SD-карты')
        if kind == 'purge':
            workspace = self._workspace(lease, db)
            if source != workspace + '/trash/' + row['id'] or not row['deleted']:
                fail('unsafe_directory', 'Удалять окончательно можно только собственный объект корзины')
            info = self._optional_stat(lease, source, internal=True)
            if info is not None:
                if (info.st_dev, info.st_ino) != (row['dev'], row['ino']):
                    fail('file_changed', 'Объект корзины изменился')
                if row['kind'] == 'file' and not self._identity_matches(info, row):
                    fail('file_changed', 'Файл корзины изменился')
                lease.check(write=True)
                with self._parent(lease, source, internal=True) as (directory, name):
                    if row['kind'] == 'directory':
                        child = self._directory(lease, source, internal=True)
                        try:
                            self._purge_directory(lease, child, [0])
                        finally:
                            os.close(child)
                        lease.check(write=True)
                        os.rmdir(name, dir_fd=directory)
                    else:
                        os.unlink(name, dir_fd=directory)
                    os.fsync(directory)
            lease.check(write=True)
            db.execute('UPDATE entries SET purged=1 WHERE id=?', (row['id'],))
        else:
            source_internal, target_internal = bool(row['deleted']), kind == 'delete'
            if source_internal or target_internal:
                workspace = self._workspace(lease, db)
                expected_trash = workspace + '/trash/' + row['id']
                if (source_internal and source != expected_trash) or (target_internal and target != expected_trash):
                    fail('unsafe_directory', 'Недопустимый путь корзины')
            src_info = self._optional_stat(lease, source, internal=source_internal)
            if source == target:
                if src_info is None or not self._identity_matches(src_info, row):
                    fail('file_changed', 'Объект изменился')
                info = src_info
            elif src_info is not None:
                if not self._identity_matches(src_info, row):
                    fail('file_changed', 'Исходный объект изменился')
                lease.check(write=True)
                with self._parent(lease, source, internal=source_internal) as (src, src_name), self._parent(
                        lease, target, create=kind == 'restore', internal=target_internal) as (dst, dst_name):
                    rename_noreplace(src, src_name, dst, dst_name)
                    os.fsync(src)
                    os.fsync(dst)
                info = self._stat(lease, target, internal=target_internal)
            else:
                # Durable intent predates rename. Recover only the exact inode
                # now at its authorized destination, never an unrelated file.
                info = self._optional_stat(lease, target, internal=target_internal)
                if info is None or not self._identity_matches(info, row):
                    fail('operation_blocked', 'Нельзя однозначно восстановить перемещение; данные сохранены')
            if not self._identity_matches(info, row):
                fail('file_changed', 'Объект изменился во время перемещения')
            lease.check(write=True)
            deleted = int(kind == 'delete')
            path = row['path'] if deleted else target
            if row['kind'] == 'directory' and source != target:
                db.execute("UPDATE entries SET stale=1 WHERE deleted=0 AND stale=0 AND substr(path,1,length(?)+1)=?||'/'",
                           (row['path'], row['path']))
            if not deleted:
                # A reader after an interrupted rename may have indexed the
                # target before this journal completed. Preserve one live ID.
                db.execute('UPDATE entries SET stale=1 WHERE path=? AND deleted=0 AND stale=0 AND id<>?', (path, row['id']))
            values = fingerprint(info, row['kind'])
            db.execute('''UPDATE entries SET path=?,location=?,dev=?,ino=?,size=?,mtime=?,ctime=?,revision=?,deleted=?,stale=0
                          WHERE id=?''', (path, target, *values, self._revision(path, info, row['kind']), deleted, row['id']))
        result = {'id': row['id'], 'operation': kind, 'completed': True}
        db.execute("UPDATE operations SET state='done',result=? WHERE id=?", (encoded(result), operation['id']))
        db.commit()
        return result

    def manage(self, kind, oid, *, request_id, new_name=None):
        if (kind not in {'rename', 'delete', 'restore', 'purge'} or not isinstance(request_id, str)
                or not 1 <= len(request_id) <= 128):
            fail('invalid_action', 'Неверная операция')
        if new_name is not None:
            new_name = new_path(new_name)
        if kind == 'rename' and new_name is None:
            fail('invalid_action', 'Нужно новое имя')
        if kind in {'delete', 'purge'} and new_name is not None:
            fail('invalid_action', 'Для удаления новое имя не требуется')
        request = encoded({'kind': kind, 'id': oid, 'new_name': new_name})
        with self._operation(write=True) as lease, self._locked() as db:
            prior = db.execute('SELECT * FROM operations WHERE id=?', (request_id,)).fetchone()
            if prior:
                if prior['request'] != request:
                    fail('idempotency_conflict', 'Идентификатор операции уже занят')
                return self._finish_operation(db, lease, prior)
            row = self._entry(db, oid, deleted=True)
            current_info = self._check_entry(lease, row)
            if db.execute("SELECT 1 FROM operations WHERE entry_id=? AND state IN ('pending','blocked')", (oid,)).fetchone():
                fail('operation_pending', 'Сначала завершите предыдущую операцию с этим объектом')
            if (kind in {'rename', 'delete'} and row['deleted']) or (kind in {'restore', 'purge'} and not row['deleted']):
                fail('invalid_state', 'Состояние объекта изменилось; обновите список')
            if row['kind'] == 'directory':
                prefix = row['path'] + '/'
                for upload in db.execute("SELECT name FROM uploads WHERE state IN ('receiving','verifying','verified')"):
                    if upload['name'].startswith(prefix):
                        fail('operation_pending', 'В папку ещё загружается файл. Завершите или отмените передачу')
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='s3_card_uploads'").fetchone():
                    for upload in db.execute("SELECT object_key FROM s3_card_uploads WHERE state IN ('receiving','completing')"):
                        if upload['object_key'].startswith(prefix):
                            fail('operation_pending', 'В папку ещё идёт S3-передача. Завершите или отмените её')
                # Child creation changes directory timestamps, not the folder
                # identity. Snapshot the current directory immediately before
                # recording this specific, authorized mutation.
                values = fingerprint(current_info, 'directory')
                db.execute('UPDATE entries SET dev=?,ino=?,size=?,mtime=?,ctime=?,revision=? WHERE id=?',
                           (*values, self._revision(row['path'], current_info, 'directory'), oid))
                row = self._entry(db, oid, deleted=True)
            if kind == 'rename':
                parent = row['path'].rsplit('/', 1)[0] if '/' in row['path'] else ''
                # manage's traditional API accepts a basename. tree_action
                # calls this same path; moving between folders is unsupported.
                if '/' in new_name:
                    fail('volume_unsupported', 'Перемещение на SD пока не поддерживается')
                target = (parent + '/' if parent else '') + new_name
            elif kind == 'restore':
                target = new_name or row['path']
            elif kind == 'delete':
                workspace = self._workspace(lease, db, create=True)
                target = workspace + '/trash/' + row['id']
            else:
                target = None
            if kind in {'rename', 'restore'} and target != row['location']:
                self._name_free(db, lease, target)
            if kind == 'rename':
                self._workspace(lease, db, create=True)
            db.execute("INSERT INTO operations(id,request,kind,entry_id,source,target,state) VALUES(?,?,?,?,?,?,'pending')",
                       (request_id, request, kind, oid, row['location'], target))
            db.commit()
            return self._finish_operation(db, lease, db.execute('SELECT * FROM operations WHERE id=?', (request_id,)).fetchone())

    def tree_action(self, action, entries, *, request_id, destination='', name=None):
        if action in {'copy', 'move'}:
            self._unsupported()
        if (action not in {'rename', 'delete', 'restore', 'purge'} or not isinstance(request_id, str)
                or not 1 <= len(request_id) <= 100 or not isinstance(entries, list) or not 1 <= len(entries) <= 500):
            fail('invalid_action', 'Неверная операция')
        destination = new_path(destination, root=True)
        if name is not None:
            name = filename(name)
        if action == 'rename' and (len(entries) != 1 or name is None):
            fail('invalid_action', 'Выберите один объект и новое имя')
        ids = []
        for item in entries:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not ID.fullmatch(item['id']):
                fail('invalid_action', 'Неверный объект')
            if item.get('volume', 'sd') != 'sd':
                fail('volume_unsupported', 'Между накопителями эта операция пока недоступна')
            if item['id'] not in ids:
                ids.append(item['id'])
        request = encoded({'action': action, 'ids': ids, 'destination': destination, 'name': name})
        with self._operation(write=True) as lease, self._locked() as db:
            prior = db.execute('SELECT * FROM actions WHERE id=?', (request_id,)).fetchone()
            if prior:
                if prior['request'] != request:
                    fail('idempotency_conflict', 'Идентификатор операции уже занят')
                if prior['state'] == 'done':
                    return json.loads(prior['result'])
            else:
                # Validate the initial selection before the first change.
                for oid in ids:
                    row = self._entry(db, oid, deleted=action in {'restore', 'purge'})
                    self._check_entry(lease, row)
                db.execute("INSERT INTO actions(id,request,state) VALUES(?,?,'pending')", (request_id, request))
                db.commit()
        for index, oid in enumerate(ids):
            target = name if action == 'rename' else None
            if action == 'restore' and (destination or name):
                with self._locked() as db:
                    original = db.execute('SELECT path FROM entries WHERE id=?', (oid,)).fetchone()
                    target = (destination + '/' if destination else '') + (name or original['path'].rsplit('/', 1)[-1])
            operation_id = hashlib.sha256((request_id + ':' + str(index)).encode()).hexdigest()
            self.manage(action, oid, request_id=operation_id, new_name=target)
        result = {'completed': True, 'steps': len(ids)}
        with self._locked() as db:
            db.execute("UPDATE actions SET state='done',result=? WHERE id=?", (encoded(result), request_id))
            db.commit()
        return result

    def recover(self):
        """Finish only previously authorized, durable filesystem intents.

        Bounded to 64 per call. Any identity ambiguity is recorded as blocked;
        its data remains untouched and unrelated ordinary files stay usable.
        """
        if not self._current()['writable']:
            return {'completed': 0, 'blocked': 0}
        result = {'completed': 0, 'blocked': 0}
        with self._operation(write=True) as lease, self._locked() as db:
            operations = db.execute("SELECT * FROM operations WHERE state='pending' LIMIT 64").fetchall()
            for operation in operations:
                try:
                    self._finish_operation(db, lease, operation)
                except ExchangeError as error:
                    if error.code in {'volume_unavailable', 'volume_changed', 'volume_read_only', 'hardware_unavailable', 'storage_busy'}:
                        raise
                    if error.code == 'volume_listing_limit':
                        # A bounded partial purge can continue on a later retry.
                        # It has not become an identity ambiguity.
                        continue
                    db.execute("UPDATE operations SET state='blocked' WHERE id=?", (operation['id'],))
                    db.commit()
                    result['blocked'] += 1
                else:
                    result['completed'] += 1
        return result
