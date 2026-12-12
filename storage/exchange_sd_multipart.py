"""S3 multipart parts and assembly live on the selected SD card itself.

Only one bounded HTTP part is temporarily received on builtin storage. The
card journal stores exact owned filenames, checksums, generation, and an
fsync'd assembly cursor. Publication uses SDStore's existing no-clobber rename
and recovery journal; no mount path or unverified replacement card is opened.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from exchange_core import BLOCK, ExchangeError, fail, open_regular
from exchange_sd import encoded, fingerprint, new_path
from exchange_s3 import MAX_BODY, error


class SDMultipartStore:
    def __init__(self, store, *, info_adapter=None):
        self.store = store
        self.info_adapter = info_adapter or self._default_info
        with store._locked() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS s3_card_uploads(
                  id TEXT PRIMARY KEY,object_key TEXT NOT NULL,actor TEXT NOT NULL,
                  generation TEXT NOT NULL,created REAL NOT NULL,state TEXT NOT NULL,
                  content_type TEXT NOT NULL,metadata TEXT NOT NULL,selection TEXT,
                  assembled_bytes INTEGER NOT NULL DEFAULT 0,assembled_index INTEGER NOT NULL DEFAULT 0,
                  assembly_dev INTEGER,assembly_ino INTEGER,replacement_id TEXT,
                  replacement_revision TEXT,replace_allowed INTEGER NOT NULL DEFAULT 0,
                  result_json TEXT);
                CREATE TABLE IF NOT EXISTS s3_card_parts(
                  upload_id TEXT NOT NULL,number INTEGER NOT NULL,path TEXT NOT NULL,
                  size INTEGER NOT NULL,md5 TEXT NOT NULL,sha TEXT NOT NULL,mtime REAL NOT NULL,
                  PRIMARY KEY(upload_id,number));
                CREATE TABLE IF NOT EXISTS s3_card_files(
                  upload_id TEXT NOT NULL,path TEXT PRIMARY KEY,state TEXT NOT NULL,
                  reserved INTEGER NOT NULL DEFAULT 0);
            ''')
            db.commit()

    @staticmethod
    def _default_info(raw):
        value = dict(raw, mtime=raw.get('mtime', 0) / 1e9)
        revision = hashlib.sha256(json.dumps([value.get('id'), value.get('sha'), value.get('size'),
                                             value.get('mtime')],
                                            ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
        value['etag'] = value.get('sha') or revision
        return value

    def _row(self, db, uid, key, actor):
        if not re.fullmatch('[a-f0-9]{32}', uid or ''):
            error('NoSuchUpload', 'Multipart upload does not exist', 404)
        row = db.execute('SELECT * FROM s3_card_uploads WHERE id=? AND object_key=? AND actor=?',
                         (uid, key, actor)).fetchone()
        if row is None or row['state'] == 'aborted':
            error('NoSuchUpload', 'Multipart upload does not exist', 404)
        if row['generation'] != self.store.generation:
            fail('volume_changed', 'Эта передача относится к предыдущему подключению SD-карты')
        return dict(row)

    @contextmanager
    def locked(self, uid, *, shared=False, part=None):
        if not re.fullmatch('[a-f0-9]{32}', uid or ''):
            error('NoSuchUpload', 'Multipart upload does not exist', 404)
        descriptors = []
        try:
            names = [('s3-' + uid, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)]
            if part is not None:
                if type(part) is not int or not 1 <= part <= 10000:
                    error('InvalidArgument', 'Invalid part number')
                names.append(('s3-' + uid + '-' + str(part), fcntl.LOCK_EX))
            for name, mode in names:
                fd = os.open(self.store.locks / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                descriptors.append(fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    fail('unsafe_metadata', 'Недопустимая блокировка S3-передачи')
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                except BlockingIOError:
                    error('OperationAborted', 'Multipart upload is busy; retry this request', 409)
            yield
        finally:
            for fd in reversed(descriptors):
                os.close(fd)

    def create(self, key, actor, content_type, metadata):
        key = new_path(key)
        if not isinstance(actor, str) or not actor:
            error('InvalidRequest', 'An authenticated upload owner is required')
        with self.store._operation(write=True) as lease, self.store._locked() as db:
            for row in db.execute("SELECT object_key FROM s3_card_uploads WHERE state IN ('receiving','completing')"):
                if row['object_key'].casefold() == key.casefold():
                    error('Conflict', 'Another multipart upload already reserves this destination', 409)
            for row in db.execute("SELECT name FROM uploads WHERE state IN ('receiving','verifying','verified')"):
                if row['name'].casefold() == key.casefold():
                    error('Conflict', 'Another upload already reserves this destination', 409)
            self.store._workspace(lease, db, create=True)
            uid = secrets.token_hex(16)
            db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('s3_workspace_history','1')")
            db.execute('''INSERT INTO s3_card_uploads
                (id,object_key,actor,generation,created,state,content_type,metadata)
                VALUES(?,?,?,?,?,'receiving',?,?)''',
                       (uid, key, actor, self.store.generation, time.time(), content_type, encoded(metadata)))
            db.commit()
            return uid

    def assert_receiving(self, uid, key, actor):
        self.store._current(write=True)
        with self.store._locked() as db:
            if self._row(db, uid, key, actor)['state'] != 'receiving':
                error('OperationAborted', 'Completion has started', 409)

    def _unlink_owned(self, lease, db, workspace, uid, name):
        if not re.fullmatch('[a-f0-9]{32}', name or '') or not db.execute(
                'SELECT 1 FROM s3_card_files WHERE upload_id=? AND path=?', (uid, name)).fetchone():
            fail('unsafe_staging', 'Не подтверждена принадлежность временного файла')
        lease.check(write=True)
        with self.store._parent(lease, workspace + '/staging/' + name, internal=True) as (parent, basename):
            try:
                # Removing an owned name never follows a link or traverses an
                # unverified directory, including interrupted-write cleanup.
                os.unlink(basename, dir_fd=parent)
                os.fsync(parent)
            except FileNotFoundError:
                pass
        db.execute("UPDATE s3_card_files SET state='removed',reserved=0 WHERE path=?", (name,))
        db.commit()

    def _reserve(self, db, lease, uid, name, size, state='writing'):
        prior = db.execute('SELECT reserved FROM s3_card_files WHERE path=? AND upload_id=?', (name, uid)).fetchone()
        old = prior['reserved'] if prior else 0
        available = self.store._capacity(db, lease)['available_for_new_upload_bytes'] + old
        if size > available:
            fail('insufficient_space', 'На SD-карте недостаточно места для следующей части передачи')
        if prior:
            db.execute('UPDATE s3_card_files SET state=?,reserved=? WHERE path=?', (state, size, name))
        else:
            db.execute('INSERT INTO s3_card_files(upload_id,path,state,reserved) VALUES(?,?,?,?)',
                       (uid, name, state, size))
        db.commit()

    def _progress(self, name, remaining):
        with self.store._locked() as db:
            db.execute('UPDATE s3_card_files SET reserved=? WHERE path=?', (max(0, remaining), name))
            db.commit()

    @staticmethod
    def _write(fd, data):
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                fail('short_write', 'Не удалось записать часть файла')
            view = view[written:]

    def save_part(self, uid, key, actor, number, path, size, md5, sha):
        if (type(number) is not int or not 1 <= number <= 10000 or type(size) is not int or not 0 <= size <= MAX_BODY
                or not re.fullmatch('[a-f0-9]{32}', md5 or '') or not re.fullmatch('[a-f0-9]{64}', sha or '')):
            error('InvalidPart', 'Invalid multipart part metadata')
        path = Path(path)
        if path.parent != self.store.builtin_store.staging:
            fail('unsafe_staging', 'Часть должна быть принята в проверенный временный каталог')
        incoming = open_regular(path)
        target = None
        owned_name = secrets.token_hex(16)
        try:
            before = os.fstat(incoming)
            if before.st_size != size:
                error('InvalidPart', 'Part source size changed')
            with self.store._operation(write=True) as lease:
                with self.store._locked() as db:
                    row = self._row(db, uid, key, actor)
                    if row['state'] != 'receiving': error('OperationAborted', 'Completion has started', 409)
                    workspace = self.store._workspace(lease, db)
                    self._reserve(db, lease, uid, owned_name, size)
                try:
                    with self.store._parent(lease, workspace + '/staging/' + owned_name, internal=True) as (parent, name):
                        target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                        os.fsync(parent)
                    digests, written = (hashlib.md5(), hashlib.sha256()), 0
                    while written < size:
                        block = os.read(incoming, min(BLOCK, size - written))
                        if not block: error('InvalidPart', 'Part source was truncated')
                        lease.check(write=True)
                        if os.fstat(target).st_nlink != 1: fail('unsafe_staging', 'Временный файл имеет внешнюю ссылку')
                        self._write(target, block)
                        for digest in digests: digest.update(block)
                        written += len(block)
                        self._progress(owned_name, size - written)
                    if (fingerprint(os.fstat(incoming)) != fingerprint(before) or os.read(incoming, 1)
                            or digests[0].hexdigest() != md5 or digests[1].hexdigest() != sha):
                        error('BadDigest', 'Part source changed before storage')
                    os.fsync(target); lease.check(write=True)
                    with self.store._locked() as db:
                        row = self._row(db, uid, key, actor)
                        if row['state'] != 'receiving': error('OperationAborted', 'Completion has started', 409)
                        prior = db.execute('SELECT path FROM s3_card_parts WHERE upload_id=? AND number=?', (uid, number)).fetchone()
                        db.execute('INSERT OR REPLACE INTO s3_card_parts(upload_id,number,path,size,md5,sha,mtime) VALUES(?,?,?,?,?,?,?)',
                                   (uid, number, owned_name, size, md5, sha, time.time()))
                        db.execute("UPDATE s3_card_files SET state='part',reserved=0 WHERE path=?", (owned_name,))
                        db.commit()
                        if prior:
                            self._unlink_owned(lease, db, workspace, uid, prior['path'])
                except BaseException:
                    # Preserve a part which reached the committed journal even
                    # if a later cleanup failed; retries may safely replace it.
                    with self.store._locked() as db:
                        committed = db.execute('SELECT 1 FROM s3_card_parts WHERE upload_id=? AND path=?', (uid, owned_name)).fetchone()
                        if not committed:
                            try: self._unlink_owned(lease, db, workspace, uid, owned_name)
                            except (OSError, ExchangeError):
                                db.execute("UPDATE s3_card_files SET state='failed',reserved=0 WHERE path=?", (owned_name,))
                                db.commit()
                    raise
        finally:
            os.close(incoming)
            if target is not None: os.close(target)

    def parts(self, uid, key, actor):
        self.store._current()
        with self.store._locked() as db:
            self._row(db, uid, key, actor)
            return [dict(row) for row in db.execute('SELECT * FROM s3_card_parts WHERE upload_id=? ORDER BY number', (uid,))]

    def _destination(self, db, lease, key):
        try:
            info = self.store._stat(lease, key)
        except FileNotFoundError:
            return None, None
        if not stat.S_ISREG(info.st_mode):
            fail('name_exists', 'Целевое имя занято папкой')
        row = self.store._register(db, key, info)
        return row, self.info_adapter(self.store._public(row))

    @staticmethod
    def _selection(selected, parts):
        if not isinstance(selected, list) or not 1 <= len(selected) <= 10000:
            error('InvalidPart', 'Choose between 1 and 10000 parts')
        by_number = {row['number']: row for row in parts}
        result, previous = [], 0
        for index, value in enumerate(selected):
            if not isinstance(value, (tuple, list)) or len(value) != 2:
                error('InvalidPart', 'Invalid multipart selection')
            number, etag = value
            if type(number) is not int or not previous < number <= 10000:
                error('InvalidPartOrder', 'Parts must be selected in ascending order')
            part = by_number.get(number)
            if part is None or not isinstance(etag, str) or etag.strip('"') != part['md5']:
                error('InvalidPart', 'An uploaded part or its ETag is missing')
            if index < len(selected) - 1 and part['size'] < 5 * 1024 * 1024:
                error('EntityTooSmall', 'Each non-final part must contain at least 5 MiB')
            previous = number; result.append(part)
        return result

    def _assembly(self, lease, db, row, workspace):
        uid = row['id']
        if not db.execute('SELECT 1 FROM s3_card_files WHERE upload_id=? AND path=?', (uid, uid)).fetchone():
            db.execute("INSERT INTO s3_card_files(upload_id,path,state,reserved) VALUES(?,?,'assembly',0)", (uid, uid))
            db.commit()
        if row['assembly_ino'] is None:
            self.store._empty_staging(lease, workspace, uid)
            fd = self.store._open_file(lease, workspace + '/staging/' + uid, os.O_RDWR, internal=True)
            info = os.fstat(fd)
            if info.st_nlink != 1 or info.st_size != 0:
                os.close(fd); fail('staging_damaged', 'Новый файл сборки изменился')
            db.execute('UPDATE s3_card_uploads SET assembly_dev=?,assembly_ino=? WHERE id=?', (info.st_dev, info.st_ino, uid))
            db.commit()
        else:
            fd = self.store._open_file(lease, workspace + '/staging/' + uid, os.O_RDWR, internal=True)
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != (row['assembly_dev'], row['assembly_ino']) or info.st_nlink != 1:
                os.close(fd); fail('staging_damaged', 'Файл сборки заменён или имеет внешнюю ссылку')
            if info.st_size < row['assembled_bytes']:
                os.close(fd); fail('staging_damaged', 'Подтверждённая часть сборки усечена')
        lease.check(write=True)
        # A same-size truncate can change mtime and invalidate a verified
        # publication after a crash. Only discard an unacknowledged tail.
        if os.fstat(fd).st_size != row['assembled_bytes']:
            os.ftruncate(fd, row['assembled_bytes'])
        os.lseek(fd, row['assembled_bytes'], os.SEEK_SET)
        return fd

    def _append_assembly(self, lease, uid, key, actor, workspace, assembly, part, index, offset, progress):
        with self.store._locked() as db:
            self._row(db, uid, key, actor)
            self._reserve(db, lease, uid, uid, part['size'], 'assembly')
        incoming = self.store._open_file(lease, workspace + '/staging/' + part['path'], internal=True)
        try:
            before = os.fstat(incoming)
            if before.st_size != part['size'] or before.st_nlink != 1:
                fail('staging_damaged', 'Сохранённая часть изменилась')
            sha, md5, copied = hashlib.sha256(), hashlib.md5(), 0
            while copied < part['size']:
                block = os.read(incoming, min(BLOCK, part['size'] - copied))
                if not block: fail('staging_damaged', 'Часть файла усечена')
                lease.check(write=True)
                if os.fstat(assembly).st_nlink != 1: fail('unsafe_staging', 'Файл сборки имеет внешнюю ссылку')
                self._write(assembly, block)
                sha.update(block); md5.update(block); copied += len(block)
                self._progress(uid, part['size'] - copied); progress()
            if (fingerprint(os.fstat(incoming)) != fingerprint(before)
                    or sha.hexdigest() != part['sha'] or md5.hexdigest() != part['md5']):
                fail('checksum_mismatch', 'Контрольная сумма сохранённой части изменилась')
            os.fsync(assembly); lease.check(write=True)
            with self.store._locked() as db:
                db.execute('UPDATE s3_card_uploads SET assembled_index=?,assembled_bytes=? WHERE id=?',
                           (index + 1, offset + copied, uid))
                db.execute("UPDATE s3_card_files SET reserved=0 WHERE path=?", (uid,))
                db.commit()
                self._unlink_owned(lease, db, workspace, uid, part['path'])
            return offset + copied
        finally:
            os.close(incoming)

    def _verify_assembly(self, lease, fd, parts, progress):
        before = os.fstat(fd)
        if before.st_size != sum(part['size'] for part in parts) or before.st_nlink != 1:
            fail('staging_damaged', 'Размер готовой сборки не совпал')
        os.lseek(fd, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        for part in parts:
            part_hash, left = hashlib.sha256(), part['size']
            while left:
                block = os.read(fd, min(BLOCK, left))
                lease.check(write=True)
                if not block: fail('staging_damaged', 'Сборка файла усечена')
                digest.update(block); part_hash.update(block); left -= len(block); progress()
            if part_hash.hexdigest() != part['sha']:
                fail('checksum_mismatch', 'Собранный файл не совпал с принятыми частями')
        if fingerprint(os.fstat(fd)) != fingerprint(before):
            fail('file_changed', 'Готовый файл изменился во время проверки')
        return digest.hexdigest(), before

    def _publish(self, lease, db, row, workspace, size, sha, before, etag, precondition):
        uid, key, actor = row['id'], row['object_key'], row['actor']
        existing_upload = db.execute('SELECT * FROM uploads WHERE id=?', (uid,)).fetchone()
        if existing_upload and existing_upload['state'] == 'committed':
            return self._result(db, row, etag)
        replacement_operation = 's3-replace-' + uid
        prior = db.execute('SELECT * FROM operations WHERE id=?', (replacement_operation,)).fetchone()
        if prior is None:
            current, info = self._destination(db, lease, key)
            if precondition: precondition(info)
            if current:
                if not row['replace_allowed']:
                    fail('name_exists', 'Целевой файл уже существует')
                if (current['id'], current['revision']) != (row['replacement_id'], row['replacement_revision']):
                    error('PreconditionFailed', 'Destination changed during the upload', 412)
                if db.execute("SELECT 1 FROM operations WHERE entry_id=? AND state IN ('pending','blocked')", (current['id'],)).fetchone():
                    fail('operation_pending', 'С целевым файлом уже выполняется операция')
            elif row['replacement_id']:
                error('PreconditionFailed', 'Destination disappeared during the upload', 412)
        if existing_upload is None:
            db.execute('''INSERT INTO uploads(id,actor,request_id,name,name_key,size,sha,offset,state,
                verified_dev,verified_ino,verified_mtime) VALUES(?,?,?,?,?,?,?,?,'verified',?,?,?)''',
                       (uid, 's3:' + actor, 's3:' + uid, key, key.casefold(), size, sha, size,
                        before.st_dev, before.st_ino, before.st_mtime_ns))
            db.commit()
        elif (existing_upload['name'], existing_upload['size'], existing_upload['sha']) != (key, size, sha):
            fail('publication_conflict', 'Журнал публикации не совпал с собранным файлом')
        if row['replacement_id']:
            if prior is None:
                # Preserve the exact old file in the existing SD trash. Both
                # this intent and the new verified upload are durable before
                # the first rename. Recovery never replaces an intervening file.
                current = self.store._entry(db, row['replacement_id'])
                self.store._check_entry(lease, current)
                db.execute("INSERT INTO operations(id,request,kind,entry_id,source,target,state) VALUES(?,?,'delete',?,?,?,'pending')",
                           (replacement_operation, encoded({'s3_replace': uid, 'revision': row['replacement_revision']}),
                            current['id'], current['location'], workspace + '/trash/' + current['id']))
                db.commit()
                prior = db.execute('SELECT * FROM operations WHERE id=?', (replacement_operation,)).fetchone()
            self.store._finish_operation(db, lease, prior)
        self.store._name_free(db, lease, key, except_id=uid)
        upload = self.store._upload(db, uid, 's3:' + actor)
        if upload['state'] == 'failed' and upload['error_code'] == 'name_exists':
            # The unexpected target must still be removed explicitly by its
            # owner. Retrying while it exists failed above without touching it.
            db.execute("UPDATE uploads SET state='verified',error_code=NULL,error_message=NULL WHERE id=?", (uid,))
            db.commit(); upload = self.store._upload(db, uid, 's3:' + actor)
        self.store._publish_upload(db, lease, upload, workspace)
        return self._result(db, row, etag)

    def _result(self, db, row, etag):
        uploaded = self.store._upload(db, row['id'], 's3:' + row['actor'])
        entry = self.store._entry(db, row['id'])
        result = dict(self.info_adapter(self.store._public(entry)), etag=etag,
                      content_type=row['content_type'], metadata=json.loads(row['metadata']), sha=uploaded['sha'])
        db.execute("UPDATE s3_card_uploads SET state='completed',result_json=? WHERE id=?", (encoded(result), row['id']))
        db.commit()
        return result

    def complete(self, uid, key, actor, selected, *, precondition=None, progress=lambda: None, replace=False):
        with self.locked(uid), self.store._operation(write=True) as lease:
            with self.store._locked() as db:
                row = self._row(db, uid, key, actor)
                parts = self._selection(selected, [dict(p) for p in db.execute('SELECT * FROM s3_card_parts WHERE upload_id=?', (uid,))])
                selection = encoded([(p['number'], p['md5']) for p in parts])
                if row['selection'] and row['selection'] != selection:
                    error('InvalidPart', 'A different completion is already recorded')
                if row['state'] == 'completed':
                    return json.loads(row['result_json'])
                total = sum(p['size'] for p in parts)
                if self.store.descriptor['filesystem'] == 'vfat' and total > 2 ** 32 - 1:
                    fail('file_too_large', 'Формат FAT допускает файлы до 4 ГиБ минус 1 байт')
                workspace = self.store._workspace(lease, db)
                if row['state'] == 'receiving':
                    current, info = self._destination(db, lease, key)
                    if precondition: precondition(info)
                    if current and not replace: fail('name_exists', 'Целевой файл уже существует')
                    db.execute('''UPDATE s3_card_uploads SET state='completing',selection=?,replacement_id=?,
                        replacement_revision=?,replace_allowed=? WHERE id=?''',
                               (selection, current['id'] if current else None, current['revision'] if current else None,
                                int(bool(replace)), uid))
                    db.commit(); row = self._row(db, uid, key, actor)
                elif row['state'] != 'completing':
                    error('OperationAborted', 'Upload is not available for completion', 409)
                etag = hashlib.md5(b''.join(bytes.fromhex(p['md5']) for p in parts)).hexdigest() + '-' + str(len(parts))
                native = db.execute('SELECT * FROM uploads WHERE id=?', (uid,)).fetchone()
                if native and native['state'] == 'committed':
                    result = self._result(db, row, etag)
                    self._cleanup(lease, db, workspace, uid)
                    return result
                # Publication can have renamed the verified file just before
                # a process crash. Reuse SDStore's exact-inode recovery first.
                if native and native['state'] == 'verified':
                    staged = self.store._optional_stat(lease, workspace + '/staging/' + uid, internal=True)
                    if staged is None:
                        self.store._publish_upload(db, lease, dict(native), workspace)
                        result = self._result(db, row, etag); self._cleanup(lease, db, workspace, uid)
                        return result
                assembly = self._assembly(lease, db, row, workspace)
            try:
                offset = row['assembled_bytes']
                for index in range(row['assembled_index'], len(parts)):
                    offset = self._append_assembly(lease, uid, key, actor, workspace, assembly, parts[index], index, offset, progress)
                sha, before = self._verify_assembly(lease, assembly, parts, progress)
                with self.store._locked() as db:
                    row = self._row(db, uid, key, actor)
                    result = self._publish(lease, db, row, workspace, total, sha, before, etag, precondition)
                    self._cleanup(lease, db, workspace, uid)
                    return result
            finally:
                os.close(assembly)

    def _cleanup(self, lease, db, workspace, uid):
        for row in db.execute("SELECT path FROM s3_card_files WHERE upload_id=? AND state<>'removed'", (uid,)).fetchall():
            self._unlink_owned(lease, db, workspace, uid, row['path'])

    def abort(self, uid, key, actor):
        with self.locked(uid), self.store._operation(write=True) as lease, self.store._locked() as db:
            row = self._row(db, uid, key, actor)
            publication = db.execute('SELECT 1 FROM uploads WHERE id=?', (uid,)).fetchone()
            if row['state'] not in {'receiving', 'failed', 'completing'} or publication:
                error('OperationAborted', 'A publishing or completed upload cannot be aborted', 409)
            workspace = self.store._workspace(lease, db)
            db.execute("UPDATE s3_card_uploads SET state='aborted' WHERE id=?", (uid,))
            db.commit()
            self._cleanup(lease, db, workspace, uid)

    def list_uploads(self, actor, prefix=''):
        self.store._current()
        with self.store._locked() as db:
            return [dict(row) for row in db.execute("SELECT id,object_key AS key,created FROM s3_card_uploads WHERE actor=? AND state IN ('receiving','completing') ORDER BY object_key,id", (actor,))
                    if row['key'].startswith(prefix)]
