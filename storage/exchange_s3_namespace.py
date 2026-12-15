"""The Windows-facing S3 namespace, separate from the legacy storage bucket.

Every non-builtin request resolves an explicit provider generation. Multipart
uploads keep that identity in a durable journal; unplugging a card or pairing
another PC cannot redirect a pending write to a replacement device.
"""
from dataclasses import dataclass
import base64
import email.utils
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import time
from urllib.parse import quote
import xml.etree.ElementTree as ET

from exchange_core import ExchangeError, fail, filename
from exchange_tree import keyname
from exchange_volumes import VolumeRegistry
from exchange_s3 import (EMPTY_MD5, S3Error, _decode, check_conditions, child,
                         error, iso, xmlroot)

BUCKET = 'kvm'
DEVICE = 'Portable KVM'
BUILTIN_ROOT = DEVICE + '/KVM/Встроенный накопитель'
SD_ROOT = DEVICE + '/KVM/SD-карта'
COPY_PART_BYTES = 8 * 1024 * 1024
MAX_LIST_SCAN = 100000
WRITE_POLICY_METADATA = 'nanokvm-write-policy'
WRITE_POLICY_HEADER = 'x-amz-meta-' + WRITE_POLICY_METADATA
WRITE_POLICY = 'versioned-v1'


def namespace_key(value, *, directory=False):
    # Virtual device/volume folders must not consume the provider's 32-level,
    # 1024-byte allowance for the real relative file path.
    if not isinstance(value, str):
        fail('invalid_name', 'Укажите путь к файлу')
    if directory and value.endswith('/'):
        value = value[:-1]
    if not value or value.startswith('/') or value.endswith('/') or len(value.encode('utf-8')) > 4096:
        fail('invalid_name', 'Недопустимый путь KVM')
    pieces = value.split('/')
    if len(pieces) > 40:
        fail('invalid_name', 'Слишком много вложенных папок')
    return '/'.join(filename(piece) for piece in pieces)


@dataclass(frozen=True)
class NamespaceSelection:
    volume_id: str
    generation: object
    prefix: str
    relative: str
    store: object


class BuiltinMultipart:
    """Keep the old multipart implementation and its recovery semantics."""
    def __init__(self, app):
        self.app, self.inner = app, app.multipart

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def assert_receiving(self, uid, key, actor):
        with self.app.store._locked() as db:
            row = self.inner.row(db, uid, key, actor)
            if row['state'] != 'receiving':
                error('OperationAborted', 'Completion has started', 409)

    def complete(self, uid, key, actor, selected, *, precondition=None, progress=lambda: None, replace=False):
        # The supplied condition executes inside TreeExchange's publication
        # lock. It checks either the explicit If-Match or the recorded desktop
        # save snapshot; replaced bytes are retained by the existing journal.
        return self.inner.complete(uid, key, actor, selected, precondition=precondition, progress=progress)


class KVMNamespace:
    def __init__(self, app, *, volume_registry=None):
        self.app = app
        self.registry = volume_registry or VolumeRegistry(app.store)
        self.builtin_multipart = BuiltinMultipart(app)
        with app.store._locked() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS s3_namespace_uploads(
                  id TEXT PRIMARY KEY, backend_id TEXT NOT NULL, actor TEXT NOT NULL,
                  object_key TEXT NOT NULL, relative_key TEXT NOT NULL, volume_id TEXT NOT NULL,
                  generation TEXT NOT NULL, prefix TEXT NOT NULL, created REAL NOT NULL,
                  state TEXT NOT NULL, content_type TEXT NOT NULL, metadata TEXT NOT NULL,
                  result_json TEXT);
                CREATE TABLE IF NOT EXISTS s3_namespace_metadata(
                  volume_id TEXT NOT NULL,generation TEXT NOT NULL,object_id TEXT NOT NULL,
                  revision TEXT NOT NULL,etag TEXT NOT NULL,content_type TEXT NOT NULL,
                  metadata TEXT NOT NULL,PRIMARY KEY(volume_id,generation,object_id));
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(s3_namespace_uploads)')}
            if 'write_snapshot' not in columns:
                db.execute('ALTER TABLE s3_namespace_uploads ADD COLUMN write_snapshot TEXT')
            db.commit()

    @staticmethod
    def _generation(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'))

    device = None

    def need(self, right, selection=None):
        if not self.device:return
        rights=self.device['rights']
        if selection is not None:
            from guard_devices import volume_key
            key=volume_key(dict(id=selection.volume_id,generation=selection.generation))
            if key not in self.device['volumes']:
                error('AccessDenied','Drive unavailable',403)
            rights=self.device.get('volume_rights',{}).get(key,rights)
        if right not in rights or right=='overwrite' and not {'upload','delete'}.issubset(rights):
            error('AccessDenied','Device operation disabled',403)

    def descriptors(self):
        result = []
        for raw in self.registry.describe()['volumes']:
            from guard_devices import volume_key
            if self.device and (not raw.get('available') or volume_key(raw) not in self.device['volumes']):
                continue
            item = dict(raw)
            if item['id'] == 'builtin':
                prefix = BUILTIN_ROOT
            elif item['id'] == 'sd':
                prefix = SD_ROOT
            else:
                from exchange_volumes import pc_folder
                letter = str(item.get('disk_label') or '').rstrip(':').upper()
                if not re.fullmatch('[A-Z]',letter):continue
                prefix = DEVICE + '/' + pc_folder(item) + '/' + letter
            prefix = keyname(prefix.rstrip('/'))
            if not prefix.startswith(DEVICE + '/') or any(x['prefix'] == prefix for x in result):
                fail('invalid_volume', 'Недопустимый или повторяющийся путь накопителя')
            item['prefix'] = prefix
            result.append(item)
        return result

    def resolve(self, key, *, write=False, descriptors=None):
        namespace_key(key, directory=key.endswith('/'))
        for item in sorted(descriptors or self.descriptors(), key=lambda x: -len(x['prefix'])):
            prefix = item['prefix']
            if key == prefix or key.startswith(prefix + '/'):
                if not item.get('available'):
                    fail('volume_unavailable', item.get('reason') or 'Накопитель сейчас недоступен')
                selected = self.registry.resolve(item['id'], generation=item.get('generation'), write=write)
                relative = key[len(prefix):].lstrip('/')
                if relative:
                    keyname(relative, directory=relative.endswith('/'))
                return NamespaceSelection(selected.id, selected.generation, prefix, relative, selected.store)
        error('AccessDenied' if write else 'NoSuchKey', 'Choose a connected drive inside Portable KVM', 403 if write else 404)

    @staticmethod
    def _virtual_paths(descriptors):
        paths = {DEVICE}
        for item in descriptors:
            components = item['prefix'].split('/')
            paths.update('/'.join(components[:n]) for n in range(1, len(components) + 1))
        return paths

    @staticmethod
    def _revision(info):
        return hashlib.sha256(json.dumps([info.get('id'), info.get('sha'), info.get('size'),
                                         info.get('mtime')],
                                        ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()

    def _normalize(self, selection, raw):
        info = dict(raw)
        if selection.volume_id == 'sd':
            info['mtime'] = info.get('mtime', 0) / 1e9
        info.setdefault('mtime', 0)
        info.setdefault('path', info.get('key', info.get('name', '')))
        info['name'] = info['path'].rsplit('/', 1)[-1]
        info.setdefault('type', 'file')
        info.setdefault('size', 0)
        revision = self._revision(info)
        info['_namespace_revision'] = revision
        info.setdefault('etag', info.get('sha') or revision)
        info.setdefault('content_type', mimetypes.guess_type(info['name'])[0] or 'application/octet-stream')
        info.setdefault('metadata', {})
        if selection.volume_id != 'builtin' and info['type'] == 'file':
            with self.app.store._locked() as db:
                saved = db.execute('''SELECT * FROM s3_namespace_metadata
                    WHERE volume_id=? AND generation=? AND object_id=? AND revision=?''',
                                   (selection.volume_id, self._generation(selection.generation), info['id'], revision)).fetchone()
            if saved:
                info.update(etag=saved['etag'], content_type=saved['content_type'], metadata=json.loads(saved['metadata']))
        return info

    def directory(self, selection, path):
        offset, seen = 0, 0
        while True:
            page = selection.store.explorer(path, offset=offset, limit=1000, sort='name', order='asc')
            rows = page['entries']
            for row in rows:
                seen += 1
                if seen > MAX_LIST_SCAN:
                    error('SlowDown', 'Directory exceeds the safe listing limit', 503)
                yield self._normalize(selection, row)
            offset += len(rows)
            if offset >= page['total']:
                break
            if not rows:
                error('OperationAborted', 'Directory changed during listing; refresh it', 409)

    def info(self, selection, *, missing=False):
        relative = selection.relative.rstrip('/')
        try:
            if not relative:
                return {'id': 'virtual:' + selection.prefix, 'path': '', 'name': selection.prefix.rsplit('/', 1)[-1],
                        'type': 'directory', 'size': 0, 'mtime': 0, 'etag': EMPTY_MD5, 'metadata': {},
                        'content_type': 'application/x-directory'}
            if not selection.relative.endswith('/') and callable(getattr(selection.store, 'info', None)):
                return self._normalize(selection, selection.store.info(relative))
            directory = relative.rpartition('/')[0]
            for entry in self.directory(selection, directory):
                if entry['path'] == relative:
                    if entry['type'] == 'file':
                        snapshot = selection.store.object_info(entry['id'])
                        if snapshot['size'] != entry['size']:
                            fail('file_changed', 'Файл изменился во время чтения')
                    return entry
            error('NoSuchKey', 'Object does not exist', 404)
        except (S3Error, ExchangeError, FileNotFoundError) as exc:
            absent = isinstance(exc, FileNotFoundError) or getattr(exc, 'code', '') in {'NoSuchKey', 'unavailable'}
            if missing and absent:
                return None
            if absent:
                error('NoSuchKey', 'Object does not exist', 404)
            raise

    def remember(self, selection, etag, content_type, metadata, *, published=None):
        if selection.volume_id == 'builtin':
            return dict(published) if published is not None else self.info(selection)
        # Compute the revision before overlaying the S3 metadata; a later
        # out-of-band edit makes the old ETag/mtime metadata inapplicable.
        # A concurrent writer may already have replaced this path. Bind the
        # metadata to the immutable publication receipt, never its new occupant.
        if published is None:
            row = self.info(selection)
        else:
            row = dict(published)
            if '_namespace_revision' not in row:
                row = self._normalize(selection, row)
        revision = row['_namespace_revision']
        with self.app.store._locked() as db:
            db.execute('''INSERT OR REPLACE INTO s3_namespace_metadata
                (volume_id,generation,object_id,revision,etag,content_type,metadata) VALUES(?,?,?,?,?,?,?)''',
                       (selection.volume_id, self._generation(selection.generation), row['id'], revision,
                        etag, content_type, json.dumps(metadata, ensure_ascii=True)))
            db.commit()
        return dict(row, etag=etag, content_type=content_type, metadata=dict(metadata))

    def multipart_backend(self, selection):
        if selection.volume_id == 'builtin':
            return self.builtin_multipart
        if selection.volume_id == 'sd':
            from exchange_sd_multipart import SDMultipartStore
            return SDMultipartStore(selection.store, info_adapter=lambda raw: self._normalize(selection, raw))
        factory = getattr(selection.store, 's3_multipart', None)
        if not callable(factory):
            error('NotImplemented', 'This drive does not support multipart writes', 501)
        return factory(info_adapter=lambda raw: self._normalize(selection, raw))

    def write_snapshot(self, selection, headers):
        """Opt-in desktop saves retain the exact prior version in provider trash.

        This x-amz header is covered by SigV4. Capture before receiving bytes,
        then compare again under the provider publication lock. An ordinary S3
        client still needs an explicit If-Match to replace an existing object.
        """
        policy = headers.get(WRITE_POLICY_HEADER)
        if policy is None:
            return None
        if policy != WRITE_POLICY:
            error('InvalidArgument', 'Unsupported desktop write policy')
        current = self.info(selection, missing=True)
        if current is not None: self.need('overwrite',selection)
        if current is not None and current['type'] != 'file':
            error('Conflict', 'A directory cannot be replaced by a file', 409)
        snapshot = {'revision': None if current is None else self._revision(current)}
        if getattr(selection.store, 'remote_commit', False):
            from exchange_host import HostMultipart
            snapshot['destination'] = HostMultipart.destination(current)
        return snapshot

    def create_upload(self, key, actor, content_type, metadata, *, selection=None, write_snapshot=None):
        selection = selection or self.resolve(key, write=True)
        if not selection.relative or selection.relative.endswith('/'):
            error('InvalidRequest', 'Multipart upload needs a file name')
        backend = self.multipart_backend(selection)
        if getattr(backend, 'accepts_write_snapshot', False):
            backend_id = backend.create(selection.relative, actor, content_type, metadata,
                                        write_snapshot=write_snapshot)
        else:
            backend_id = backend.create(selection.relative, actor, content_type, metadata)
        uid = secrets.token_hex(16)
        with self.app.store._locked() as db:
            db.execute('''INSERT INTO s3_namespace_uploads
                (id,backend_id,actor,object_key,relative_key,volume_id,generation,prefix,created,state,content_type,metadata,write_snapshot)
                VALUES(?,?,?,?,?,?,?,?,?,'receiving',?,?,?)''',
                       (uid, backend_id, actor, key, selection.relative, selection.volume_id,
                        self._generation(selection.generation), selection.prefix, time.time(), content_type,
                        json.dumps(metadata, ensure_ascii=True),
                        None if write_snapshot is None else json.dumps(write_snapshot, ensure_ascii=True)))
            db.commit()
        return uid

    def upload(self, uid, key, actor, *, write=False):
        if not re.fullmatch('[a-f0-9]{32}', uid or ''):
            error('NoSuchUpload', 'Multipart upload does not exist', 404)
        with self.app.store._locked() as db:
            raw = db.execute('SELECT * FROM s3_namespace_uploads WHERE id=? AND object_key=? AND actor=?',
                             (uid, key, actor)).fetchone()
        if raw is None or raw['state'] == 'aborted':
            error('NoSuchUpload', 'Multipart upload does not exist', 404)
        row = dict(raw)
        selected = self.registry.resolve(row['volume_id'], generation=json.loads(row['generation']), write=write)
        selection = NamespaceSelection(selected.id, selected.generation, row['prefix'], row['relative_key'], selected.store)
        self.need('upload',selection)
        return row, selection, self.multipart_backend(selection)

    @classmethod
    def destination_condition(cls, headers, write_snapshot=None):
        def condition(info):
            check_conditions(info, headers)
            if write_snapshot is not None:
                revision = None if info is None else cls._revision(info)
                if revision != write_snapshot['revision']:
                    error('PreconditionFailed', 'Destination changed while the upload was in progress', 412)
            elif info is not None and not headers.get('If-Match'):
                error('Conflict', 'Destination exists; replacement requires If-Match for its current ETag', 409)
        return condition

    def complete_upload(self, uid, key, actor, selected, *, headers, progress=lambda: None):
        row, selection, backend = self.upload(uid, key, actor, write=True)
        snapshot = json.loads(row['write_snapshot']) if row.get('write_snapshot') is not None else None
        condition = self.destination_condition(headers, snapshot)
        replace = bool(headers.get('If-Match')) or (snapshot is not None and snapshot['revision'] is not None)
        if replace: self.need('overwrite',selection)
        if row['state'] == 'completed':
            # A retry must identify the same immutable parts even after the
            # namespace cached its result. Backend journals enforce this.
            backend.complete(row['backend_id'], selection.relative, actor, selected,
                             precondition=condition, progress=progress, replace=replace)
            return json.loads(row['result_json'])
        with self.app.store._locked() as db:
            db.execute("UPDATE s3_namespace_uploads SET state='completing' WHERE id=?", (uid,))
            db.commit()
        result = backend.complete(row['backend_id'], selection.relative, actor, selected,
                                  precondition=condition, progress=progress, replace=replace)
        info = self.remember(selection, result['etag'], row['content_type'], json.loads(row['metadata']),
                             published=result)
        result = dict(info, etag=result['etag'])
        with self.app.store._locked() as db:
            db.execute("UPDATE s3_namespace_uploads SET state='completed',result_json=? WHERE id=?",
                       (json.dumps(result, ensure_ascii=True), uid))
            db.commit()
        return result

    def abort_upload(self, uid, key, actor):
        row, selection, backend = self.upload(uid, key, actor, write=True)
        backend.abort(row['backend_id'], selection.relative, actor)
        with self.app.store._locked() as db:
            db.execute("UPDATE s3_namespace_uploads SET state='aborted' WHERE id=?", (uid,))
            db.commit()

    def mkdir(self, selection):
        if not selection.relative:
            return  # The root marker is a harmless no-op, not a new device.
        components = selection.relative.rstrip('/').split('/')
        for count in range(1, len(components) + 1):
            selection.store.mkdir('/'.join(components[:count]))

    def delete(self, key, headers):
        selection = self.resolve(key, write=True)
        self.need('delete',selection)
        if not selection.relative:
            error('AccessDenied', 'Drive roots cannot be removed', 403)
        info = self.info(selection, missing=True)
        if info is None:
            return
        check_conditions(info, headers)
        if info['type'] == 'directory':
            # As in S3, deleting a directory marker never recursively deletes
            # ordinary files. rclone removes child keys first for a true rmdir.
            if next(self.directory(selection, info['path']), None) is not None:
                return
            if selection.volume_id == 'builtin':
                selection.store.remove_empty_folder(info['path'])
                return
        if selection.volume_id == 'builtin':
            selection.store.manage_path('delete', info['id'], request_id=secrets.token_hex(16))
        else:
            selection.store.tree_action('delete', [{'id': info['id'], 'volume': selection.volume_id}],
                                        request_id=secrets.token_hex(16))

    def dispatch(self, handler, key, query, cfg):
        import copy
        view = copy.copy(self)
        view.device = handler.auth.get('device')
        method = handler.command
        if method == 'DELETE' or (method == 'POST' and 'delete' in query):
            view.need('upload' if method == 'DELETE' and 'uploadId' in query else 'delete')
        elif method in ('PUT','POST'):
            view.need('mkdir' if key.endswith('/') and method == 'PUT' and 'uploadId' not in query else 'upload')
            if handler.headers.get('If-Match'):
                view.need('overwrite')
            if handler.headers.get('x-amz-copy-source'):
                view.need('download')
        elif method == 'GET' and key and not key.endswith('/'):
            view.need('download')
        NamespaceHandler(view, handler, cfg).dispatch(key, query)


class NamespaceHandler:
    def __init__(self, namespace, handler, cfg):
        self.ns, self.h, self.cfg = namespace, handler, cfg
        self.actor = namespace.device['id'] if namespace.device else handler.auth['access_key']

    def _entries(self, prefix, delimiter, descriptors):
        virtual = self.ns._virtual_paths(descriptors)
        for path in virtual:
            yield {'path': path, 'key': path + '/', 'type': 'directory', 'mtime': 0, 'size': 0, 'etag': EMPTY_MD5}
        scanned = 0
        for desc in descriptors:
            base = desc['prefix'] + '/'
            if not (prefix.startswith(base) or base.startswith(prefix)):
                continue
            # Delimiter listings above a volume need its virtual folder only.
            if delimiter and not prefix.startswith(base):
                continue
            if not desc.get('available'):
                if prefix.startswith(base):
                    fail('volume_unavailable', desc.get('reason') or 'Накопитель недоступен')
                continue
            subprefix = prefix[len(base):] if prefix.startswith(base) else ''
            parent = subprefix.rstrip('/') if subprefix.endswith('/') else subprefix.rpartition('/')[0]
            selected = self.ns.registry.resolve(desc['id'], generation=desc.get('generation'))
            selection = NamespaceSelection(selected.id, selected.generation, desc['prefix'], '', selected.store)
            pending = [parent]
            while pending:
                directory = pending.pop()
                if len(directory.split('/')) > 32:
                    error('SlowDown', 'Directory nesting exceeds the safe listing limit', 503)
                try:
                    rows = self.ns.directory(selection, directory)
                    for row in rows:
                        scanned += 1
                        if scanned > MAX_LIST_SCAN:
                            error('SlowDown', 'Use directory listings for this large tree', 503)
                        value = dict(row, key=base + row['path'] + ('/' if row['type'] == 'directory' else ''))
                        yield value
                        if not delimiter and row['type'] == 'directory':
                            pending.append(row['path'])
                except FileNotFoundError:
                    continue

    def list_objects(self, q):
        prefix, delimiter = q.get('prefix', ''), q.get('delimiter', '')
        if len(prefix.encode('utf-8')) > 4096 or prefix.startswith('/') or any(p in {'.', '..'} for p in prefix.split('/')):
            error('InvalidArgument', 'Invalid object prefix')
        if delimiter not in {'', '/'}:
            error('InvalidArgument', 'Only slash delimiter is supported')
        try:
            maximum = int(q.get('max-keys', '1000'))
        except ValueError:
            error('InvalidArgument', 'Invalid max-keys')
        if not 0 <= maximum <= 1000:
            error('InvalidArgument', 'max-keys must be between 0 and 1000')
        v2, token = q.get('list-type') == '2', q.get('continuation-token')
        marker = q.get('start-after', '') if v2 else q.get('marker', '')
        descriptors = self.ns.descriptors()
        identity = hashlib.sha256(json.dumps([(x['id'], x.get('generation'), x.get('available')) for x in descriptors],
                                             ensure_ascii=True, sort_keys=True).encode()).hexdigest()
        if token:
            try:
                raw, sig = token.rsplit('.', 1)
                value = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
                expected = hmac.new(self.ns.app.store.key, b'kvm-page\0' + raw.encode(), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(sig, expected) or value[:2] != [prefix, delimiter] or value[3] != identity:
                    raise ValueError()
                marker = value[2]
            except (ValueError, TypeError, IndexError, json.JSONDecodeError):
                error('InvalidArgument', 'Continuation token expired or belongs to another listing')
        results = {}
        if maximum:
            for entry in self._entries(prefix, delimiter, descriptors):
                key = entry['key']
                if not key.startswith(prefix):
                    continue
                tail = key[len(prefix):]
                if delimiter and '/' in tail:
                    common = prefix + tail.split('/', 1)[0] + '/'
                    results[common] = ('prefix', common)
                else:
                    results[key] = ('file', entry)
        keys = sorted(key for key in results if key > marker)
        chosen, truncated = keys[:maximum], len(keys) > maximum
        root = xmlroot('ListBucketResult')
        child(root, 'Name', BUCKET); child(root, 'Prefix', prefix); child(root, 'MaxKeys', maximum)
        if delimiter: child(root, 'Delimiter', delimiter)
        child(root, 'IsTruncated', str(truncated).lower())
        if v2:
            child(root, 'KeyCount', len(chosen))
            if token: child(root, 'ContinuationToken', token)
            if q.get('start-after'): child(root, 'StartAfter', q['start-after'])
        else:
            child(root, 'Marker', marker)
        encoded = q.get('encoding-type') == 'url'
        if encoded: child(root, 'EncodingType', 'url')
        for key in chosen:
            kind, entry = results[key]
            if kind == 'prefix':
                child(child(root, 'CommonPrefixes'), 'Prefix', quote(entry, safe='/') if encoded else entry)
            else:
                node = child(root, 'Contents')
                child(node, 'Key', quote(key, safe='/') if encoded else key)
                child(node, 'LastModified', iso(entry['mtime']))
                child(node, 'ETag', '"' + entry.get('etag', EMPTY_MD5) + '"')
                child(node, 'Size', entry['size']); child(node, 'StorageClass', 'STANDARD')
        if truncated and chosen:
            if v2:
                raw = base64.urlsafe_b64encode(json.dumps([prefix, delimiter, chosen[-1], identity], ensure_ascii=True).encode()).decode().rstrip('=')
                sig = hmac.new(self.ns.app.store.key, b'kvm-page\0' + raw.encode(), hashlib.sha256).hexdigest()
                child(root, 'NextContinuationToken', raw + '.' + sig)
            else:
                child(root, 'NextMarker', chosen[-1])
        self.h._xml(root)

    def serve_object(self, key):
        virtual = self.ns._virtual_paths(self.ns.descriptors())
        if key.rstrip('/') in virtual:
            if not key.endswith('/'):
                error('NoSuchKey', 'Use a trailing slash for a directory marker', 404)
            self.h._headers(200, length=0, content_type='application/x-directory',
                            extra={'ETag': '"' + EMPTY_MD5 + '"',
                                   'Last-Modified': email.utils.formatdate(0, usegmt=True)})
            return
        selection = self.ns.resolve(key)
        if self.h.command=='GET' and not key.endswith('/'):self.ns.need('download',selection)
        info = self.ns.info(selection)
        if info['type'] == 'directory' and not key.endswith('/'):
            error('NoSuchKey', 'Use a trailing slash for a directory marker', 404)
        etag = '"' + (EMPTY_MD5 if info['type'] == 'directory' else info['etag']) + '"'
        if not check_conditions(info, self.h.headers, read=True):
            self.h._headers(304, extra={'ETag': etag}); return
        if info['type'] == 'directory':
            self.h._headers(200, length=0, content_type='application/x-directory',
                            extra={'ETag': etag, 'Last-Modified': email.utils.formatdate(info['mtime'], usegmt=True)})
            return
        start, stop, status = 0, info['size'], 200
        requested = self.h.headers.get('Range')
        if requested and self.h.headers.get('If-Range', etag) == etag:
            match = re.fullmatch(r'bytes=([0-9]*)-([0-9]*)', requested)
            if not match or not any(match.groups()) or not info['size']:
                error('InvalidRange', 'Invalid byte range', 416)
            if match[1]:
                start = int(match[1]); stop = min(stop, int(match[2]) + 1) if match[2] else stop
            else:
                length = int(match[2]); start = max(0, stop - length)
                if not length: error('InvalidRange', 'Invalid byte range', 416)
            if not 0 <= start < stop <= info['size']:
                error('InvalidRange', 'Range outside object', 416)
            status = 206
        extra = {'ETag': etag, 'Accept-Ranges': 'bytes',
                 'Last-Modified': email.utils.formatdate(info['mtime'], usegmt=True),
                 'Content-Disposition': "attachment; filename=download; filename*=UTF-8''" + quote(info['name'], safe='')}
        for name, value in info['metadata'].items(): extra['x-amz-meta-' + name] = value
        if status == 206: extra['Content-Range'] = f'bytes {start}-{stop - 1}/{info["size"]}'
        original = self.actor
        def permitted():
            try:
                cfg = self.ns.app.config()
                self.ns.app.authorize('GET')
                if self.ns.device:
                    return cfg.get('enabled',True) and self.ns.app.devices.continuing(self.ns.device)
                self.ns.app.devices.lookup(original,legacy=True)
                return cfg.get('enabled', True) and hmac.compare_digest(cfg['access_key'], original)
            except Exception:
                return False
        stream = selection.store.iter_download(object_id=info['id'], start=start,
                                                end=start if self.h.command == 'HEAD' else stop,
                                                still_authorized=permitted)
        try:
            first = next(stream, b'')
            self.h._headers(status, length=stop - start, content_type=info['content_type'], extra=extra)
            if self.h.command != 'HEAD':
                device=self.ns.device or {}
                self.h.app.devices.activity.pump(self.h,first,stream,key,stop-start,device.get('name','S3'),device.get('id',''))
        finally:
            stream.close()

    def long_result(self, operation, node):
        last, disconnected = time.monotonic(), False
        def heartbeat():
            nonlocal last, disconnected
            if disconnected or time.monotonic() - last < 8:
                return
            try:
                if not self.h.response_started:
                    self.h._headers(200, length=None); self.h.streaming_xml = True
                    self.h.wfile.write(b'<?xml version="1.0" encoding="utf-8"?>\n')
                self.h.wfile.write(b' '); self.h.wfile.flush(); last = time.monotonic()
            except OSError:
                disconnected = True
        result = operation(heartbeat)
        document = node(result)
        if self.h.response_started:
            if not disconnected:
                self.h.wfile.write(ET.tostring(document, encoding='utf-8')); self.h.wfile.flush()
        else:
            self.h._xml(document)

    def completion_node(self, key, result):
        root = xmlroot('CompleteMultipartUploadResult')
        child(root, 'Location', self.cfg['endpoint'].rstrip('/') + '/' + BUCKET + '/' + quote(key, safe='/'))
        child(root, 'Bucket', BUCKET); child(root, 'Key', key); child(root, 'ETag', '"' + result['etag'] + '"')
        return root

    def put_file(self, key, data, content_type, metadata, *, selection=None, write_snapshot=None):
        selection = selection or self.ns.resolve(key, write=True)
        if not selection.relative:
            error('AccessDenied', 'Choose a file name inside a drive', 403)
        if selection.relative.endswith('/'):
            if data['size']:
                error('InvalidRequest', 'Folder marker must be empty')
            self.ns.mkdir(selection)
            return {'etag': EMPTY_MD5}
        if selection.volume_id == 'builtin':
            return selection.store.adopt(data['path'], selection.relative, size=data['size'], sha=data['sha'],
                                         etag=data['md5'], content_type=content_type, metadata=metadata,
                                         actor='s3:' + self.actor,
                                         replace=bool(self.h.headers.get('If-Match')) or
                                                 (write_snapshot is not None and write_snapshot['revision'] is not None),
                                         precondition=self.ns.destination_condition(self.h.headers, write_snapshot))
        uid = self.ns.create_upload(key, self.actor, content_type, metadata,
                                    selection=selection, write_snapshot=write_snapshot)
        row, selected, backend = self.ns.upload(uid, key, self.actor, write=True)
        try:
            with backend.locked(row['backend_id'], shared=True, part=1):
                backend.assert_receiving(row['backend_id'], selected.relative, self.actor)
                backend.save_part(row['backend_id'], selected.relative, self.actor, 1,
                                  data['path'], data['size'], data['md5'], data['sha'])
            result = self.ns.complete_upload(uid, key, self.actor, [(1, data['md5'])], headers=self.h.headers)
            # A single-request PutObject retains its normal content MD5 ETag;
            # the multipart mechanism here is an implementation detail.
            self.ns.remember(selected, data['md5'], content_type, metadata, published=result)
            return dict(result, etag=data['md5'])
        except BaseException:
            try: self.ns.abort_upload(uid, key, self.actor)
            except (S3Error, ExchangeError, OSError): pass
            raise

    def copy_object(self, key, progress):
        source = _decode(self.h.headers['x-amz-copy-source']).lstrip('/')
        bucket, slash, source_key = source.partition('/')
        if not slash or '?' in source_key or bucket not in {BUCKET, self.cfg['bucket']}:
            error('InvalidArgument', 'Copy source must be in a local bucket')
        if self.ns.device and bucket != BUCKET:
            error('AccessDenied','Device namespace only',403)
        if bucket == BUCKET:
            origin = self.ns.resolve(source_key)
        else:
            keyname(source_key)
            origin = NamespaceSelection('builtin', None, BUILTIN_ROOT, source_key, self.ns.app.store)
        self.ns.need('download',origin)
        source_info = self.ns.info(origin)
        check_conditions(source_info, self.h.headers, prefix='x-amz-copy-source-')
        destination = self.ns.resolve(key, write=True)
        if not destination.relative:
            error('AccessDenied', 'Drive roots are read-only', 403)
        directive = self.h.headers.get('x-amz-metadata-directive', 'COPY')
        if directive not in {'COPY', 'REPLACE'}: error('InvalidArgument', 'Invalid metadata directive')
        ct, meta = self.h._metadata()
        if directive == 'COPY': ct, meta = source_info['content_type'], source_info['metadata']
        meta = {name: value for name, value in meta.items() if name != WRITE_POLICY_METADATA}
        if source_info['type'] == 'directory':
            self.ns.need('mkdir',destination)
            self.ns.mkdir(destination); return {'etag': EMPTY_MD5, 'mtime': time.time()}
        same_object = (origin.volume_id, origin.generation, origin.relative) == (
            destination.volume_id, destination.generation, destination.relative)
        self.ns.need('upload',destination)
        if same_object or self.h.headers.get('If-Match'): self.ns.need('overwrite',destination)
        # S3 changes timestamps/metadata by copying an object to itself. No
        # caller-supplied bytes enter this operation. Pin the source revision
        # and compare it under publication lock, including for legacy clients.
        snapshot = ({'revision': self.ns._revision(source_info)} if same_object else
                    self.ns.write_snapshot(destination, self.h.headers))
        condition = self.ns.destination_condition(self.h.headers, snapshot)
        replace = bool(self.h.headers.get('If-Match')) or (snapshot is not None and snapshot['revision'] is not None)
        if origin.volume_id == destination.volume_id == 'builtin':
            return origin.store.copy_object(source_info['id'], destination.relative, replace=replace,
                                            metadata=meta, content_type=ct,
                                            precondition=condition,
                                            source_precondition=lambda info: check_conditions(info, self.h.headers, prefix='x-amz-copy-source-'))
        condition(self.ns.info(destination, missing=True))
        uid = self.ns.create_upload(key, self.actor, ct, meta, selection=destination, write_snapshot=snapshot)
        row, destination, backend = self.ns.upload(uid, key, self.actor, write=True)
        selected, number, written = [], 0, 0
        stream = origin.store.iter_download(object_id=source_info['id'])
        pending = bytearray()
        try:
            exhausted = False
            while not exhausted:
                path = self.ns.app.store.temporary_path('copy')
                md5, sha, size = hashlib.md5(), hashlib.sha256(), 0
                try:
                    with self.ns.app.store.storage_guard(), self.ns.app.store.reservation(COPY_PART_BYTES) as reservation:
                        with open(path, 'xb') as output:
                            os.chmod(path, 0o600)
                            while size < COPY_PART_BYTES:
                                if not pending:
                                    block = next(stream, None)
                                    if block is None:
                                        exhausted = True; break
                                    pending.extend(block)
                                take = min(len(pending), COPY_PART_BYTES - size)
                                block = bytes(pending[:take]); del pending[:take]
                                output.write(block); md5.update(block); sha.update(block); size += take
                                reservation(size); progress()
                            output.flush(); os.fsync(output.fileno())
                    if size or not number:
                        number += 1; written += size
                        with backend.locked(row['backend_id'], shared=True, part=number):
                            backend.assert_receiving(row['backend_id'], destination.relative, self.actor)
                            backend.save_part(row['backend_id'], destination.relative, self.actor, number,
                                              path, size, md5.hexdigest(), sha.hexdigest())
                        selected.append((number, md5.hexdigest()))
                finally:
                    self.ns.app.store.discard_staging(path)
            if written != source_info['size']:
                fail('file_changed', 'Размер исходного файла изменился')
            return self.ns.complete_upload(uid, key, self.actor, selected, headers=self.h.headers, progress=progress)
        except BaseException:
            try: self.ns.abort_upload(uid, key, self.actor)
            except (S3Error, ExchangeError, OSError): pass
            raise
        finally:
            stream.close()

    def dispatch(self, key, q):
        h = self.h
        if key: namespace_key(key, directory=key.endswith('/'))
        if not key:
            if h.command == 'HEAD':
                h.operation = 'KVMHeadBucket'; h._read_body()
                h._headers(200, extra={'x-amz-bucket-region': self.cfg.get('region', 'us-east-1')}); return
            if h.command == 'GET':
                h._read_body()
                if 'location' in q:
                    h.operation = 'KVMGetBucketLocation'; root = xmlroot('LocationConstraint')
                    root.text = '' if self.cfg.get('region', 'us-east-1') == 'us-east-1' else self.cfg['region']
                    h._xml(root); return
                if 'versioning' in q:
                    h.operation = 'KVMGetBucketVersioning'; h._xml(xmlroot('VersioningConfiguration')); return
                if 'uploads' in q:
                    h.operation = 'KVMListMultipartUploads'; root = xmlroot('ListMultipartUploadsResult')
                    child(root, 'Bucket', BUCKET); child(root, 'IsTruncated', 'false')
                    with self.ns.app.store._locked() as db:
                        rows = db.execute("SELECT id,object_key,created FROM s3_namespace_uploads WHERE actor=? AND state IN ('receiving','completing') ORDER BY object_key,id LIMIT 1000", (self.actor,)).fetchall()
                    visible=[d['prefix']+'/' for d in self.ns.descriptors()] if self.ns.device else None
                    for row in rows:
                        if visible is not None and not any(row['object_key'].startswith(v) for v in visible):continue
                        if not row['object_key'].startswith(q.get('prefix', '')): continue
                        node = child(root, 'Upload'); child(node, 'Key', row['object_key']); child(node, 'UploadId', row['id'])
                        child(node, 'Initiated', iso(row['created'])); child(node, 'StorageClass', 'STANDARD')
                    h._xml(root); return
                h.operation = 'KVMListObjects'; self.list_objects(q); return
            if h.command == 'POST' and 'delete' in q:
                h.operation = 'KVMDeleteObjects'; doc = h._parse_xml(h._read_body()['raw']); root = xmlroot('DeleteResult')
                objects = [node for node in doc if node.tag.rsplit('}', 1)[-1] == 'Object']
                if len(objects) > 1000: error('InvalidRequest', 'Too many objects')
                for node in objects:
                    name = h._find_text(node, 'Key')
                    try:
                        self.ns.delete(name, h.headers); child(child(root, 'Deleted'), 'Key', name)
                    except (S3Error, ExchangeError):
                        failure = child(root, 'Error'); child(failure, 'Key', name); child(failure, 'Code', 'InvalidRequest')
                        child(failure, 'Message', 'Object could not be deleted')
                h._xml(root); return
            error('MethodNotAllowed', 'Bucket modification is disabled', 405)
        if h.command in {'GET', 'HEAD'}:
            h._read_body()
            if h.command == 'GET' and 'uploadId' in q:
                h.operation = 'KVMListParts'; row, selection, backend = self.ns.upload(q['uploadId'], key, self.actor)
                parts = backend.parts(row['backend_id'], selection.relative, self.actor)
                root = xmlroot('ListPartsResult'); child(root, 'Bucket', BUCKET); child(root, 'Key', key)
                child(root, 'UploadId', q['uploadId']); child(root, 'IsTruncated', 'false')
                for part in parts:
                    node = child(root, 'Part'); child(node, 'PartNumber', part['number']); child(node, 'Size', part['size'])
                    child(node, 'LastModified', iso(part['mtime'])); child(node, 'ETag', '"' + part['md5'] + '"')
                h._xml(root); return
            h.operation = 'KVMHeadObject' if h.command == 'HEAD' else 'KVMGetObject'; self.serve_object(key); return
        if h.command == 'PUT':
            if 'uploadId' in q:
                h.operation = 'KVMUploadPart'; h.part_count = 1
                try: number = int(q.get('partNumber', ''))
                except ValueError: error('InvalidArgument', 'Invalid part number')
                if not 1 <= number <= 10000: error('InvalidArgument', 'Invalid part number')
                if h.headers.get('x-amz-copy-source'): error('NotImplemented', 'Multipart copy is unsupported', 501)
                row, selection, backend = self.ns.upload(q['uploadId'], key, self.actor, write=True)
                with backend.locked(row['backend_id'], shared=True, part=number):
                    backend.assert_receiving(row['backend_id'], selection.relative, self.actor)
                    data = h._read_body(to_file=True)
                    try:
                        backend.save_part(row['backend_id'], selection.relative, self.actor, number,
                                          data['path'], data['size'], data['md5'], data['sha'])
                    finally:
                        self.ns.app.store.discard_staging(data['path'])
                h._headers(200, extra={'ETag': '"' + data['md5'] + '"'}); return
            if h.headers.get('x-amz-copy-source'):
                h.operation = 'KVMCopyObject'; h._read_body()
                def node(result):
                    root = xmlroot('CopyObjectResult'); child(root, 'LastModified', iso(result['mtime']))
                    child(root, 'ETag', '"' + result['etag'] + '"'); return root
                self.long_result(lambda progress: self.copy_object(key, progress), node); return
            h.operation = 'KVMPutObject'; ct, meta = h._metadata()
            # Freeze provider generation and destination revision before the
            # incoming body. A device swap cannot redirect a pending PUT.
            virtual = key.rstrip('/') in self.ns._virtual_paths(self.ns.descriptors())
            selection = None if virtual else self.ns.resolve(key, write=True)
            if selection:
                self.ns.need('mkdir' if key.endswith('/') else 'upload',selection)
                if h.headers.get('If-Match'):self.ns.need('overwrite',selection)
            snapshot = None if virtual or key.endswith('/') else self.ns.write_snapshot(selection, h.headers)
            meta.pop(WRITE_POLICY_METADATA, None)  # A request policy is not file metadata.
            data = h._read_body(to_file=True)
            try:
                if virtual:
                    if not key.endswith('/') or data['size']:
                        error('AccessDenied', 'Virtual device folders are read-only', 403)
                    result = {'etag': EMPTY_MD5}
                else:
                    result = self.put_file(key, data, ct, meta, selection=selection, write_snapshot=snapshot)
                h._headers(200, extra={'ETag': '"' + result['etag'] + '"'})
            finally:
                self.ns.app.store.discard_staging(data['path'])
            return
        if h.command == 'POST':
            body = h._read_body()
            if 'uploads' in q:
                h.operation = 'KVMCreateMultipartUpload'; ct, meta = h._metadata()
                selection = self.ns.resolve(key, write=True)
                self.ns.need('upload',selection)
                if h.headers.get('If-Match'):self.ns.need('overwrite',selection)
                snapshot = self.ns.write_snapshot(selection, h.headers)
                meta.pop(WRITE_POLICY_METADATA, None)
                uid = self.ns.create_upload(key, self.actor, ct, meta, selection=selection, write_snapshot=snapshot)
                root = xmlroot('InitiateMultipartUploadResult'); child(root, 'Bucket', BUCKET); child(root, 'Key', key)
                child(root, 'UploadId', uid); h._xml(root); return
            if 'uploadId' in q:
                h.operation = 'KVMCompleteMultipartUpload'; doc = h._parse_xml(body['raw']); selected = []
                for node in doc:
                    if node.tag.rsplit('}', 1)[-1] != 'Part': continue
                    try: number = int(h._find_text(node, 'PartNumber'))
                    except ValueError: error('InvalidPart', 'Invalid part number')
                    selected.append((number, h._find_text(node, 'ETag')))
                h.part_count = len(selected)
                self.long_result(lambda progress: self.ns.complete_upload(q['uploadId'], key, self.actor, selected,
                                                                          headers=h.headers, progress=progress),
                                 lambda result: self.completion_node(key, result)); return
        if h.command == 'DELETE':
            h._read_body()
            if 'uploadId' in q:
                h.operation = 'KVMAbortMultipartUpload'; self.ns.abort_upload(q['uploadId'], key, self.actor)
            else:
                h.operation = 'KVMDeleteObject'; self.ns.delete(key, h.headers)
            h._headers(204); return
        error('NotImplemented', 'Operation is not supported', 501)
