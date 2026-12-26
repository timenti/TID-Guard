"""Pinned, USB-only access to explicitly paired Windows volumes.

No Windows password, SMB service or machine-wide filesystem permission is used.
The paired helper runs as the Windows user and owns all native path validation,
volume identity checks and durable writes. Only one bounded network part is ever
buffered by the KVM; complete host files stay on their destination Windows disk.
"""
import base64
from contextlib import contextmanager, nullcontext
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import stat
import threading
import time
from urllib.parse import urlencode

from exchange_core import BLOCK, SHA, ExchangeError, fail, open_regular, secure_dir, syncdir

MAX_REPLY = 8 * 1024 * 1024
MAX_PART = 95 * 1024 * 1024
GENERATION = re.compile(r'[a-f0-9]{32}\Z')
HOST_ID = re.compile(r'[a-f0-9]{32}\Z')
DISK_ID = re.compile(r'[a-z0-9_-]{1,32}\Z')


def _offline():
    fail('volume_unavailable', 'Подключённый ПК недоступен. Проверьте USB-кабель и приложение KVM в Windows')


def _remote_failure(error, status=None):
    # USB pairing belongs to one volume, not to the authenticated web session.
    # A remote 401 must never become the browser's logout signal.
    error = error if isinstance(error, dict) else {}
    code = error.get('code', 'volume_unavailable')
    if status == 401 or code in ('unauthorized', 'authentication_failed'):
        fail('volume_unavailable', 'Подключение ПК не авторизовано. Подключите Windows к KVM повторно')
    if not isinstance(code, str) or not code:
        code = 'volume_unavailable'
    message = error.get('message')
    fail(code, message if isinstance(message, str) and message else 'ПК не выполнил операцию')


def load_hosts(path):
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 512 * 1024:
            fail('unsafe_config', 'Недопустимый файл подключения Windows')
        raw = os.read(fd, 512 * 1024 + 1)
    finally:
        os.close(fd)
    data = json.loads(raw)
    if data.get('schema') != 1 or not isinstance(data.get('hosts'), list) or len(data['hosts']) > 8:
        fail('unsafe_config', 'Неверная конфигурация Windows')
    result, seen = [], set()
    for row in data['hosts']:
        if row.get('revoked'):
            continue
        if not HOST_ID.fullmatch(row.get('host_id', '')) or row['host_id'] in seen:
            fail('unsafe_config', 'Повторяющееся подключение Windows')
        seen.add(row['host_id'])
        from exchange_core import filename
        filename(row.get('host_label'))
        for field in ('usb_kvm_ipv4', 'usb_host_ipv4'):
            address = ipaddress.ip_address(row.get(field, ''))
            if address.version != 4 or not address.is_private or address.is_loopback or address.is_unspecified:
                fail('unsafe_config', 'Соединение Windows должно использовать частную USB-сеть')
        if row['usb_kvm_ipv4'] == row['usb_host_ipv4'] or row.get('port') != 28507:
            fail('unsafe_config', 'Неверный адрес USB-соединения')
        if not re.fullmatch('[a-f0-9]{64}', row.get('tls_certificate_sha256', '')) or len(row.get('password', '')) < 32:
            fail('unsafe_config', 'Не настроена проверка USB-соединения')
        result.append(row)
    return result


class HostClient:
    def __init__(self, config, *, connector=None):
        self.config = dict(config)
        self.connector = connector

    def _connect(self, timeout=30):
        if self.connector:
            return self.connector()
        cfg = self.config
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # exact certificate pin is checked BEFORE credentials leave
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        connection = http.client.HTTPSConnection(cfg['usb_host_ipv4'], cfg['port'], timeout=3,
                                                 source_address=(cfg['usb_kvm_ipv4'], 0), context=context)
        try:
            connection.connect()
            fingerprint = hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(fingerprint, cfg['tls_certificate_sha256']):
                fail('volume_changed', 'Подключён другой ПК или изменился ключ соединения')
            connection.sock.settimeout(timeout)
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def response(self, method, path, *, body=None, length=None, timeout=30):
        connection = None
        try:
            connection = self._connect(timeout)
            cfg = self.config
            credentials = base64.b64encode((cfg['username'] + ':' + cfg['password']).encode()).decode()
            headers = {'Authorization': 'Basic ' + credentials, 'Connection': 'close', 'Accept': 'application/json'}
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
                headers['Content-Type'] = 'application/json'
                length = len(body)
            elif body is not None:
                headers['Content-Type'] = 'application/octet-stream'
            if length is not None:
                headers['Content-Length'] = str(length)
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status >= 400:
                raw = response.read(64 * 1024)
                try:
                    error = json.loads(raw).get('error', {})
                except (ValueError, UnicodeError, AttributeError):
                    error = {}
                _remote_failure(error, response.status)
            yield response
        except ExchangeError:
            raise
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
            _offline()
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _json(response):
        raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            fail('volume_listing_limit', 'Ответ ПК слишком большой')
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            _offline()
        if not isinstance(data, dict) or data.get('ok') is not True:
            error = data.get('error', {}) if isinstance(data, dict) else {}
            _remote_failure(error)
        return data

    def volumes(self):
        with self.response('GET', '/v1/volumes', timeout=5) as response:
            data = self._json(response)
        if data.get('host_id') != self.config['host_id'] or not isinstance(data.get('volumes'), list):
            fail('volume_changed', 'Подключённый ПК изменился')
        return data['volumes']

    def rpc(self, method, disk=None, generation=None, **args):
        with self.response('POST', '/v1/rpc', body={'method': method, 'disk': disk, 'generation': generation, 'args': args}) as response:
            return self._json(response)['result']

    def send_part(self, route, query, source, length):
        if type(length) is not int or not 0 <= length <= MAX_PART:
            fail('chunk_too_large', 'Слишком большая часть файла')
        # A wrapper prevents http.client from reading past this part into a
        # following HTTP request when the source is the incoming socket.
        class Limited:
            def __init__(self, stream, count): self.stream, self.remaining = stream, count
            def read(self, count=-1):
                if not self.remaining: return b''
                raw = self.stream.read(min(self.remaining, BLOCK if count < 0 else count))
                if not raw: fail('incomplete_file', 'Передача файла оборвалась')
                self.remaining -= len(raw)
                return raw
        limited = Limited(source, length)
        with self.response('PUT', route + '?' + urlencode(query), body=limited, length=length) as response:
            result = self._json(response)['result']
        if limited.remaining:
            fail('incomplete_file', 'ПК не принял часть файла целиком')
        return result


class HostConnections:
    def __init__(self, builtin_store, *, path=None, client_factory=HostClient):
        self.builtin_store = builtin_store
        self.path = Path(path or builtin_store.meta / 'windows-connections.json')
        self.client_factory = client_factory
        self.lock = threading.RLock()
        self.cached = {}
        self.probes = {}
        self.providers = {}

    def _rows(self):
        rows=load_hosts(self.path)
        db_path=self.path.with_name('guard-devices.sqlite')
        if db_path.is_file() and not db_path.is_symlink():
            try:
                from contextlib import closing
                with closing(sqlite3.connect(db_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
                    for did,raw in db.execute("""SELECT d.id,h.connection FROM usb_hosts h JOIN devices d
                        ON d.id=h.device WHERE d.kind='usb' AND d.state='active' LIMIT 16"""):
                        cfg=json.loads(raw)
                        if cfg.get('host_id')==did and HOST_ID.fullmatch(did):
                            rows.append(cfg)
            except (sqlite3.Error,ValueError):
                pass
        return rows

    def _current(self, cfg, *, refresh=False):
        key = cfg['host_id'], cfg['tls_certificate_sha256']
        with self.lock:
            probe = self.probes.setdefault(key, threading.Lock())
        # Serialize discovery per PC only. Explicit refresh always asks the host.
        with probe:
            with self.lock:
                previous = self.cached.get(key)
                if previous and not refresh and time.monotonic() - previous[0] < 2:
                    return previous[1]
            return self._probe(cfg, key, previous)

    def _probe(self, cfg, key, previous):
        try:
            volumes = self.client_factory(cfg).volumes()
            for raw in volumes:
                if not isinstance(raw, dict) or not DISK_ID.fullmatch(raw.get('id', '')):
                    fail('volume_changed', 'Недопустимый диск ПК')
                if raw.get('available') and not GENERATION.fullmatch(raw.get('generation', '')):
                    fail('volume_changed', 'Не подтверждено подключение диска ПК')
                from exchange_core import filename
                filename(raw.get('label'))
        except (ExchangeError, ValueError, OSError):
            prior = previous[1] if previous else cfg.get('last_volumes', [])
            volumes = [dict(x, available=False, writable=False, state='offline', reason='ПК отключён от USB или приложение KVM не запущено') for x in prior]
        with self.lock:
            self.cached[key] = time.monotonic(), volumes
        return volumes

    @staticmethod
    def shortcuts(raw):
        folders = raw.get('folders')
        if not isinstance(folders, dict):
            return None
        return {key: path for key, path in folders.items()
                if key in ('desktop','downloads','documents','pictures','music','videos')
                and isinstance(path,str) and 0 < len(path) <= 1024 and path.isprintable()
                and ':' not in path and '\\' not in path and all(p not in ('','.','..') for p in path.split('/'))}

    def describe(self):
        from exchange_volumes import pc_folder
        result = []
        for cfg in self._rows():
            for raw in self._current(cfg):
                disk_id = raw['id']
                vid = 'host_' + cfg['host_id'] + '_' + disk_id
                available = bool(raw.get('available'))
                writable = available and bool(raw.get('writable'))
                caps = raw.get('capabilities', {})
                result.append({'id': vid, 'name': raw.get('display_label') or raw['label'], 'kind': 'host',
                               'host_id': cfg['host_id'], 'host_label': cfg['host_label'], 'disk_label': raw['label'],
                               'computer': raw.get('computer') if available and isinstance(raw.get('computer'),str) else None,
                               'folders': self.shortcuts(raw) if available else None,
                               'namespace_path': 'Portable KVM/' + pc_folder(dict(computer=raw.get('computer'),host_label=cfg['host_label'])) + '/' + raw['label'].rstrip(':').upper(),
                               'available': available, 'writable': writable, 'state': 'ready' if available else 'offline',
                               'reason': raw.get('reason', ''), 'api_base': '/api/volumes/' + vid,
                               'generation': raw.get('generation'), 'capacity': raw.get('capacity'),
                               'capabilities': {name: available and bool(caps.get(name, False)) for name in
                                                ('preview', 'download', 'upload', 'mkdir', 'rename', 'copy', 'move', 'trash', 'restore', 'purge', 'share', 'cross_volume', 'replace')}})
        return result

    def resolve(self, volume_id, *, generation=None, write=False):
        match = re.fullmatch(r'host_([a-f0-9]{32})_([a-z0-9_-]{1,32})', volume_id)
        if not match:
            fail('volume_unknown', 'Накопитель ПК не найден')
        host_id, disk_id = match.groups()
        cfg = next((x for x in self._rows() if x['host_id'] == host_id), None)
        if cfg is None:
            fail('volume_unknown', 'Подключение ПК удалено')
        descriptor = next((x for x in self._current(cfg) if x['id'] == disk_id), None)
        if not descriptor or not descriptor.get('available'):
            _offline()
        if not generation or generation != descriptor.get('generation'):
            fail('volume_changed', 'Диск ПК изменился. Выберите его заново')
        if write and not descriptor.get('writable'):
            fail('volume_read_only', 'Диск ПК доступен только для чтения')
        key = host_id, disk_id, generation, cfg['tls_certificate_sha256']
        with self.lock:
            provider = self.providers.get(key)
            if provider is None:
                provider = HostStore(self.builtin_store, self.client_factory(cfg), descriptor, self, cfg)
                self.providers[key] = provider
                if len(self.providers) > 32:
                    self.providers.pop(next(iter(self.providers)))
        return provider

    def still_paired(self, cfg):
        return any(x['host_id'] == cfg['host_id'] and x['tls_certificate_sha256'] == cfg['tls_certificate_sha256']
                   and hmac.compare_digest(x['password'], cfg['password']) for x in self._rows())

    def status(self):
        hosts = self._rows()
        volumes = self.describe()
        return {'configured': bool(hosts), 'connected': any(x['available'] for x in volumes),
                'hosts': [{'id': x['host_id'], 'label': x['host_label'],
                           'connected': any(v['host_id'] == x['host_id'] and v['available'] for v in volumes)} for x in hosts],
                'volumes': volumes}


class HostStore:
    remote_commit = True

    def __init__(self, builtin_store, client, descriptor, connections, config):
        self.builtin_store, self.client, self.descriptor = builtin_store, client, dict(descriptor)
        self.connections, self.config = connections, dict(config)
        self.disk, self.generation = descriptor['id'], descriptor['generation']
        self.meta = builtin_store.meta / ('host-' + config['host_id'] + '-' + self.disk)
        secure_dir(self.meta, 0o700)
        self.storage_guard = self.download_guard = nullcontext

    def _paired(self):
        if not self.connections.still_paired(self.config):
            fail('volume_unavailable', 'Подключение ПК отозвано. Подключите Windows к KVM повторно')

    def _rpc(self, method, **args):
        self._paired()
        return self.client.rpc(method, self.disk, self.generation, **args)

    def explorer(self, path='', *, deleted=False, offset=0, limit=200, search='', sort='name', order='asc'):
        return self._rpc('explorer', path=path, deleted=deleted, offset=offset, limit=limit, search=search, sort=sort, order=order)

    def list_files(self, *, deleted=False, limit=200, offset=0):
        return self.explorer(deleted=deleted, limit=limit, offset=offset)['entries']

    def capacity(self): return self._rpc('capacity')
    def info(self, key): return self._rpc('info', key=key)
    def object_info(self, oid):
        value = self._rpc('object_info', id=oid)
        # Existing HTTP adapter calls the entity validator `sha`. A native PC
        # file need not be fully hashed just to browse/download it; never expose
        # this revision as a content checksum in explorer entries.
        value['sha'] = value.get('sha256') or value.get('sha') or value['revision']
        return value
    def mkdir(self, path, **unused): return self._rpc('mkdir', path=path)
    def tree_action(self, action, entries, *, request_id, destination='', name=None):
        return self._rpc('tree_action', action=action, entries=entries, request_id=request_id, destination=destination, name=name)
    def manage(self, kind, oid, *, request_id, new_name=None):
        return self.tree_action(kind, [{'id': oid}], request_id=request_id, name=new_name)
    def remove_empty_folder(self, path): return self._rpc('remove_empty_folder', path=path)
    def begin(self, actor, request_id, name, size, sha256): return self.begin_path(actor, request_id, name, size, sha256)
    def begin_path(self, actor, request_id, path, size, sha256, *, replace_id=None):
        options = {}
        if replace_id is not None:
            if self.descriptor.get('capabilities', {}).get('replace') is not True:
                fail('name_exists', 'Для замены обновите Portable KVM на ПК')
            options['replace_id'] = replace_id
        return self._rpc('begin_path', actor=actor, request_id=request_id, path=path, size=size, sha256=sha256, **options)
    def status(self, actor, uid): return self._rpc('status', actor=actor, uid=uid)
    def uploads(self, actor): return self._rpc('uploads', actor=actor)
    def owner_uploads(self, offset=0): return self._rpc('owner_uploads', offset=offset)
    def commit(self, actor, uid): return self._rpc('commit', actor=actor, uid=uid)
    def abort(self, actor, uid): return self._rpc('abort', actor=actor, uid=uid)
    def owner_abort(self, uid): return self._rpc('owner_abort', uid=uid)

    def append(self, actor, uid, offset, source, length):
        self._paired()
        return self.client.send_part('/v1/append', {'disk': self.disk, 'generation': self.generation,
                                     'uid': uid, 'actor': actor, 'offset': offset}, source, length)

    def iter_download(self, token=None, *, object_id=None, start=0, end=None, still_authorized=lambda: True):
        if token:
            fail('unsupported_operation', 'Гостевые ссылки на диски ПК не поддерживаются')
        self._paired()
        info = self.object_info(object_id)
        stop = info['size'] if end is None else end
        if type(start) is not int or type(stop) is not int or not 0 <= start <= stop <= info['size']:
            fail('invalid_range', 'Недопустимый диапазон файла')
        if not still_authorized(): fail('unauthorized', 'Доступ отозван')
        query = urlencode({'disk': self.disk, 'generation': self.generation, 'id': object_id,
                           'start': start, 'end': stop, 'revision': info.get('revision', info['sha'])})
        with self.client.response('GET', '/v1/file?' + query) as response:
            if int(response.getheader('Content-Length', '-1')) != stop - start:
                fail('file_changed', 'Размер файла ПК изменился')
            left = stop - start
            while left:
                if not still_authorized(): fail('unauthorized', 'Доступ отозван')
                self._paired()
                block = response.read(min(BLOCK, left))
                if not block: fail('incomplete_file', 'Чтение с ПК оборвалось')
                left -= len(block)
                yield block

    def s3_multipart(self, *, info_adapter=lambda value: value):
        return HostMultipart(self, info_adapter=info_adapter)


class HostMultipart:
    accepts_write_snapshot = True

    def __init__(self, store, *, info_adapter=lambda value: value):
        self.store, self.info_adapter = store, info_adapter

    @staticmethod
    def reject(code, message):
        if code == 'precondition_failed':
            from exchange_s3 import error
            error('PreconditionFailed', message, 412)
        fail(code, message)

    def rpc(self, method, **args):
        try:
            return self.store._rpc(method, **args)
        except ExchangeError as exc:
            if exc.code == 'precondition_failed':
                self.reject(exc.code, str(exc))
            raise

    @staticmethod
    def destination(info):
        if info is None:
            return {'exists': False}
        if info.get('type') != 'file' or not HOST_ID.fullmatch(info.get('id', '')) or not SHA.fullmatch(info.get('revision', '')):
            fail('precondition_failed', 'Для замены нужен снимок обычного файла ПК')
        return {'exists': True, 'id': info['id'], 'revision': info['revision']}

    def current(self, key):
        try:
            return self.store.info(key)
        except ExchangeError as exc:
            if exc.code not in {'unavailable', 'NoSuchKey'}:
                raise
            return None

    @contextmanager
    def locked(self, uid, *, shared=False, part=None):
        # The Windows helper provides the durable, process-independent lock.
        # Its API rejects concurrent completion/part mutation before touching bytes.
        if not HOST_ID.fullmatch(uid or ''):
            fail('unknown_upload', 'Передача не найдена')
        yield

    def create(self, key, actor, content_type, metadata, *, write_snapshot=None):
        # A desktop snapshot was captured before the PUT body / multipart init.
        # Explicit-conditional clients also freeze a native identity at create;
        # they must still satisfy their S3 precondition before completion.
        expected = (write_snapshot['destination'] if write_snapshot is not None and 'destination' in write_snapshot
                    else self.destination(self.current(key)))
        result = self.rpc('mp_create', key=key, actor=actor, ct=content_type,
                          metadata=metadata, destination=expected)
        return result['id'] if isinstance(result, dict) else result
    def assert_receiving(self, uid, key, actor):
        result = self.store._rpc('mp_status', uid=uid, key=key, actor=actor)
        if result['state'] != 'receiving': fail('upload_busy', 'Завершение передачи уже началось')
    def save_part(self, uid, key, actor, num, path, size, md5, sha):
        self.store._paired()
        # HTTP streaming stays bounded in memory even when a client sends one
        # larger part. The shared S3 adapter enforces its 95 MiB request ceiling.
        with open(path, 'rb') as source:
            self.store.client.send_part('/v1/part', {'disk': self.store.disk, 'generation': self.store.generation,
                                        'uid': uid, 'key': key, 'actor': actor, 'number': num,
                                        'md5': md5, 'sha': sha}, source, size)
    def parts(self, uid, key, actor): return self.store._rpc('mp_parts', uid=uid, key=key, actor=actor)
    def abort(self, uid, key, actor): return self.store._rpc('mp_abort', uid=uid, key=key, actor=actor)
    def list_uploads(self, actor, prefix=''): return self.store._rpc('mp_list', actor=actor, prefix=prefix)

    def complete(self, uid, key, actor, selection, *, precondition=None, progress=lambda: None, replace=False):
        previous = self.store._rpc('mp_status', uid=uid, key=key, actor=actor)
        if previous.get('state') in {'completed', 'committed', 'verifying', 'assembling', 'verified', 'publishing'}:
            # The helper validates the immutable completion manifest before
            # returning its durable result, including after a lost response.
            result = self.rpc('mp_complete', uid=uid, key=key, actor=actor,
                              selection=selection, replace=replace, destination=previous.get('destination'))
            return self._await(uid, key, actor, result, progress)
        current = self.current(key)
        if precondition:
            precondition(None if current is None else self.info_adapter(current))
        result = self.rpc('mp_complete', uid=uid, key=key, actor=actor,
                          selection=selection, replace=replace, destination=self.destination(current))
        return self._await(uid, key, actor, result, progress)

    def _await(self, uid, key, actor, result, progress):
        deadline = time.monotonic() + 1800
        while result.get('state') in {'verifying', 'assembling', 'verified', 'publishing'}:
            if result.get('error_code') and result.get('working') is False:
                self.reject(result['error_code'], result.get('error_message') or 'Передача сохранена и ожидает восстановления')
            if time.monotonic() > deadline: fail('operation_pending', 'Сборка файла на ПК продолжается; перечитайте состояние')
            progress()
            time.sleep(0.25)
            result = self.store._rpc('mp_status', uid=uid, key=key, actor=actor)
        if result.get('state') in {'completed', 'committed'}:
            return result.get('result', result)
        error = result.get('error_code')
        if error: self.reject(error, result.get('error_message') or 'ПК не завершил передачу')
        if result.get('etag'): return result
        fail('incomplete_file', 'Файл на ПК ещё не собран')
