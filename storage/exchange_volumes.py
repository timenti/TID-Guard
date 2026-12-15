"""Explicit builtin/SD dispatch and a narrow, root-authenticated SD FD broker.

No mount, formatting, device discovery or path-based SD fallback exists here.
Only the privileged broker may bind a verified physical SD card. Every SD
operation receives a pinned directory FD and an exact attachment generation.
"""
import array
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import threading

from exchange_core import fail

BROKER_SOCKET = '/run/timenti-exchange-sd/broker.sock'
BROKER_UID = 0
BROKER_TIMEOUT = 3.0
MAX_REPLY = 4096
MEDIA_ID = re.compile(r'[a-f0-9]{64}\Z')
GENERATION = re.compile(r'[a-f0-9]{32}\Z')
STATES = frozenset(('ready', 'read_only', 'absent', 'unmounted', 'busy', 'unsupported', 'blocked', 'error'))
FILESYSTEMS = frozenset(('exfat', 'vfat', 'ext4', 'ntfs'))
CAPABILITIES = ('preview', 'download', 'upload', 'mkdir', 'rename', 'copy', 'move',
                'trash', 'restore', 'purge', 'share', 'cross_volume')


def unavailable():
    fail('volume_unavailable', 'SD-карта сейчас недоступна. Обновите список накопителей')


def changed():
    fail('volume_changed', 'SD-карта или её подключение изменились. Выберите накопитель заново')


def normalized_status(raw):
    if not isinstance(raw, dict) or type(raw.get('protocol')) is not int or raw['protocol'] != 1 or raw.get('volume_id') != 'sd':
        unavailable()
    if raw.get('state') not in STATES or type(raw.get('available')) is not bool or type(raw.get('writable')) is not bool:
        unavailable()
    state, available, writable = raw['state'], raw['available'], raw['writable']
    if available != (state in {'ready', 'read_only'}) or writable != (state == 'ready'):
        unavailable()
    reason = raw.get('reason', '')
    reason_code = raw.get('reason_code', '')
    if not isinstance(reason, str) or len(reason) > 256 or not isinstance(reason_code, str) or not re.fullmatch('[a-z0-9_]{0,64}', reason_code):
        unavailable()
    result = {'protocol': 1, 'volume_id': 'sd', 'state': state, 'available': available,
              'writable': writable, 'reason_code': reason_code, 'reason': reason}
    if available:
        if not isinstance(raw.get('media_id'), str) or not MEDIA_ID.fullmatch(raw['media_id']):
            unavailable()
        if not isinstance(raw.get('generation'), str) or not GENERATION.fullmatch(raw['generation']):
            unavailable()
        if raw.get('filesystem') not in FILESYSTEMS:
            unavailable()
        for field in ('mount_id', 'dev_major', 'dev_minor'):
            if type(raw.get(field)) is not int or not 0 <= raw[field] < 2 ** 32:
                unavailable()
        if not raw['mount_id']:
            unavailable()
        for field in ('media_id', 'generation', 'filesystem', 'mount_id', 'dev_major', 'dev_minor'):
            result[field] = raw[field]
    return result


def same_attachment(expected, current):
    if not current.get('available'):
        unavailable()
    for field in ('media_id', 'generation', 'mount_id', 'dev_major', 'dev_minor', 'filesystem'):
        if expected.get(field) != current.get(field):
            changed()
    return current


def fd_mount_id(fd):
    for line in Path('/proc/self/fdinfo/' + str(fd)).read_text().splitlines():
        if line.startswith('mnt_id:'):
            return int(line.split(':', 1)[1].strip())
    unavailable()


class DirectoryLease:
    def __init__(self, client, descriptor, fd):
        self.client, self.descriptor, self.fd = client, descriptor, fd

    def check(self, *, write=False):
        if self.fd is None:
            unavailable()
        current = same_attachment(self.descriptor, self.client.status())
        if write and not current['writable']:
            fail('volume_read_only', 'SD-карта подключена только для чтения')
        return current

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, unused_type, unused_value, unused_traceback):
        self.close()


class SDBrokerClient:
    """Fixed local protocol: STATUS, or OPEN plus exactly one directory FD."""
    def __init__(self):
        self.socket_path = BROKER_SOCKET

    def _request(self, command):
        if command not in {b'STATUS', b'OPEN'}:
            unavailable()
        received = []
        accepted = None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                peer.settimeout(BROKER_TIMEOUT)
                peer.connect(self.socket_path)
                credential = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                if len(credential) != 12 or struct.unpack('3i', credential)[1] != BROKER_UID:
                    unavailable()
                if peer.send(command) != len(command):
                    unavailable()
                raw, ancillary, flags, unused_address = peer.recvmsg(
                    MAX_REPLY, socket.CMSG_SPACE(array.array('i').itemsize * 8), socket.MSG_CMSG_CLOEXEC)
                invalid = False
                for level, kind, value in ancillary:
                    if level != socket.SOL_SOCKET or kind != socket.SCM_RIGHTS:
                        invalid = True
                        continue
                    size = array.array('i').itemsize
                    complete = len(value) - len(value) % size
                    descriptors = array.array('i')
                    descriptors.frombytes(value[:complete])
                    received.extend(descriptors)
                    invalid |= complete != len(value)
                if invalid or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    unavailable()
                try:
                    data = normalized_status(json.loads(raw))
                except (ValueError, UnicodeError, RecursionError):
                    unavailable()
                if command == b'STATUS' or not data['available']:
                    if received:
                        unavailable()
                    return data, None
                if len(received) != 1:
                    unavailable()
                fd = received[0]
                info = os.fstat(fd)
                if (not stat.S_ISDIR(info.st_mode)
                        or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY
                        or fcntl.fcntl(fd, fcntl.F_GETFL) & getattr(os, 'O_PATH', 0)
                        or not fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC
                        or (os.major(info.st_dev), os.minor(info.st_dev)) != (data['dev_major'], data['dev_minor'])
                        or fd_mount_id(fd) != data['mount_id']):
                    unavailable()
                accepted = fd
                return data, fd
        except (OSError, OverflowError):
            unavailable()
        finally:
            for fd in received:
                if fd != accepted:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def status(self):
        return self._request(b'STATUS')[0]

    def open(self, expected, *, write=False):
        descriptor, fd = self._request(b'OPEN')
        try:
            same_attachment(expected, descriptor)
            if write and not descriptor['writable']:
                fail('volume_read_only', 'SD-карта подключена только для чтения')
            if fd is None:
                unavailable()
            return DirectoryLease(self, descriptor, fd)
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise


@dataclass(frozen=True)
class VolumeSelection:
    id: str
    generation: object
    store: object


class VolumeRegistry:
    """Per-request selection. The existing builtin store is never replaced."""
    def __init__(self, builtin_store, *, broker=None, sd_reserve_bytes=64 * 1024 * 1024, host_connections=None):
        self.builtin_store = builtin_store
        self.broker = broker if broker is not None else SDBrokerClient()
        self.sd_reserve_bytes = sd_reserve_bytes
        self.lock = threading.Lock()
        self.providers = {}
        if host_connections is None:
            from exchange_host import HostConnections
            host_connections = HostConnections(builtin_store)
        self.hosts = host_connections

    def _sd_status(self):
        try:
            return self.broker.status()
        except Exception:
            return {'protocol': 1, 'volume_id': 'sd', 'state': 'error', 'available': False,
                    'writable': False, 'reason_code': 'broker_unavailable',
                    'reason': 'Служба SD-карты недоступна'}

    def describe(self):
        from exchange_sd import SDStore
        builtin = {'id': 'builtin', 'name': 'Встроенный накопитель', 'kind': 'internal',
                   'available': True, 'writable': True, 'state': 'ready', 'reason': '',
                   'api_base': '/api/volumes/builtin', 'generation': None,
                   'capabilities': {name: name != 'cross_volume' for name in CAPABILITIES},
                   'capacity': self.builtin_store.capacity()}
        status = self._sd_status()
        sd = {'id': 'sd', 'name': 'SD-карта', 'kind': 'removable',
              'available': status['available'], 'writable': status['writable'],
              'state': status['state'], 'reason': status['reason'],
              'reason_code': status['reason_code'], 'api_base': '/api/volumes/sd',
              'generation': status.get('generation'), 'media_id': status.get('media_id'),
              'capabilities': SDStore.capabilities(status['available'], status['writable'])}
        builtin['namespace_path'] = 'Portable KVM/KVM/Встроенный накопитель'
        sd['namespace_path'] = 'Portable KVM/KVM/SD-карта'
        return {'ok': True, 'default_volume': 'builtin', 'volumes': [builtin, sd] + self.hosts.describe()}

    def resolve(self, volume_id='builtin', *, generation=None, write=False):
        if volume_id == 'builtin':
            return VolumeSelection('builtin', None, self.builtin_store)
        if volume_id.startswith('host_'):
            provider = self.hosts.resolve(volume_id, generation=generation, write=write)
            return VolumeSelection(volume_id, provider.generation, provider)
        if volume_id != 'sd':
            fail('volume_unknown', 'Накопитель не найден')
        if write and not generation:
            changed()
        status = self.broker.status()
        if generation is not None and generation != status.get('generation'):
            changed()
        if not status['available']:
            unavailable()
        if write and not status['writable']:
            fail('volume_read_only', 'SD-карта подключена только для чтения')
        key = status['media_id'], status['generation']
        with self.lock:
            provider = self.providers.get(key)
            if provider is None:
                from exchange_sd import SDStore
                provider = SDStore(self.builtin_store, self.broker, status, reserve_bytes=self.sd_reserve_bytes)
                # Resume only already-authorized durable operations on this
                # newly captured attachment. No recovery writes on readonly SD.
                if status['writable']:
                    provider.recover()
                self.providers[key] = provider
                # Old in-flight requests keep their own provider reference;
                # its captured generation will reject every new operation.
                for previous in list(self.providers)[:-2]:
                    self.providers.pop(previous, None)
        return VolumeSelection('sd', status['generation'], provider)


def pc_folder(item):
    raw = str(item.get('computer') or item.get('host_label') or 'ПК')
    name = re.sub(r'[^\w. -]', '_', raw, flags=re.UNICODE).strip('. ')[:52].rstrip('. ') or 'ПК'
    if name.split('.')[0].casefold() in {'kvm','con','prn','aux','nul',*('com'+str(i) for i in range(10)),*('lpt'+str(i) for i in range(10))}:
        name = 'ПК ' + name
    return name
