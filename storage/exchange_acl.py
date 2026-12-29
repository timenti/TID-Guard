#!/usr/bin/python3
"""Root-only, fixed-path ACL provisioning for the NanoKVM exchange service.

Public CLI accepts only setup/rollback. No file paths, UID, ACL, or environment
configuration are accepted. It never grants membership of the control group.
Access ACLs are applied through held descriptors; default ACLs are untouched.
"""
import argparse
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import secrets
import stat
import sys

ACCOUNT = 'timenti-exchange'
RECORD_DIR = Path('/var/lib/timenti-kvm-maintenance/20261201-exchange-acl')
TARGETS = (
    ('runtime', Path('/run/timenti-kvm-control'), 'directory', 1, True),
    ('state', Path('/var/lib/timenti-kvm-control'), 'directory', 1, False),
    ('usb_lock', Path('/run/timenti-kvm-control/usb.lock'), 'file', 4, True),
)
TAGS = {1: 'user_obj', 2: 'user', 4: 'group_obj', 8: 'group', 16: 'mask', 32: 'other'}
ORDER = {value: key for key, value in TAGS.items()}


class Refused(RuntimeError):
    pass


def canonical(entries):
    return sorted(entries, key=lambda e: (ORDER[e['tag']], -1 if e['id'] is None else e['id']))


def permissions(bits):
    return ''.join(char if bits & bit else '-' for char, bit in (('r', 4), ('w', 2), ('x', 1)))


class ACL:
    def __init__(self):
        self.lib = ctypes.CDLL('libacl.so.1', use_errno=True)
        vp, ip = ctypes.c_void_p, ctypes.c_int
        signatures = {
            'acl_get_fd': ([ip], vp), 'acl_set_fd': ([ip, vp], ip),
            'acl_get_entry': ([vp, ip, ctypes.POINTER(vp)], ip),
            'acl_get_tag_type': ([vp, ctypes.POINTER(ip)], ip),
            'acl_get_qualifier': ([vp], vp),
            'acl_get_permset': ([vp, ctypes.POINTER(vp)], ip),
            'acl_get_perm': ([vp, ip], ip),
            'acl_from_text': ([ctypes.c_char_p], vp),
            'acl_valid': ([vp], ip), 'acl_free': ([vp], ip),
        }
        for name, (args, result) in signatures.items():
            method = getattr(self.lib, name)
            method.argtypes, method.restype = args, result

    def check(self, result):
        if result == -1 or result is None:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return result

    def get(self, fd):
        handle = self.check(self.lib.acl_get_fd(fd))
        result = []
        try:
            entry = ctypes.c_void_p()
            which = 0
            while self.check(self.lib.acl_get_entry(handle, which, ctypes.byref(entry))):
                which = 1
                tag = ctypes.c_int()
                self.check(self.lib.acl_get_tag_type(entry, ctypes.byref(tag)))
                if tag.value not in TAGS:
                    raise Refused('unknown_acl_tag')
                ident = None
                if tag.value in (2, 8):
                    qualifier = self.check(self.lib.acl_get_qualifier(entry))
                    try:
                        ident = ctypes.cast(qualifier, ctypes.POINTER(ctypes.c_uint)).contents.value
                    finally:
                        self.lib.acl_free(qualifier)
                permset = ctypes.c_void_p()
                self.check(self.lib.acl_get_permset(entry, ctypes.byref(permset)))
                bits = sum(bit for bit in (4, 2, 1) if self.check(self.lib.acl_get_perm(permset, bit)))
                result.append({'tag': TAGS[tag.value], 'id': ident, 'perms': bits})
        finally:
            self.lib.acl_free(handle)
        return canonical(result)

    def set(self, fd, entries):
        lines = []
        for item in canonical(entries):
            tag = item['tag']
            word = {'user_obj': 'user', 'group_obj': 'group'}.get(tag, tag)
            qualifier = '' if item['id'] is None else str(item['id'])
            lines.append(f'{word}:{qualifier}:{permissions(item["perms"])}')
        handle = self.check(self.lib.acl_from_text('\n'.join(lines).encode('ascii')))
        try:
            self.check(self.lib.acl_valid(handle))
            self.check(self.lib.acl_set_fd(fd, handle))
        finally:
            self.lib.acl_free(handle)


def plan(entries, uid, desired):
    """Retain every prior permission; never recalculate or widen the mask."""
    result = [dict(e) for e in entries]
    matches = [e for e in result if e['tag'] == 'user' and e['id'] == uid]
    if matches and matches[0]['perms'] != desired:
        raise Refused('existing_exchange_acl_requires_review')
    masks = [e for e in result if e['tag'] == 'mask']
    groups = [e for e in result if e['tag'] == 'group_obj']
    if len(masks) > 1 or len(groups) != 1:
        raise Refused('invalid_existing_acl')
    mask = masks[0]['perms'] if masks else groups[0]['perms']
    if mask & desired != desired:
        raise Refused('existing_mask_does_not_cover_permission')
    if not matches:
        result.append({'tag': 'user', 'id': uid, 'perms': desired})
    if not masks:
        result.append({'tag': 'mask', 'id': None, 'perms': mask})
    return canonical(result)


def open_nofollow(path, kind, owner=0):
    """Walk every component with O_NOFOLLOW; never resolve a symlink ancestor."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise Refused('invalid_fixed_path')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for index, component in enumerate(path.parts[1:]):
            final = index == len(path.parts) - 2
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            if not final or kind == 'directory':
                flags |= os.O_DIRECTORY
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        expected = stat.S_ISDIR(info.st_mode) if kind == 'directory' else stat.S_ISREG(info.st_mode)
        if not expected or info.st_uid != owner or info.st_mode & 0o002:
            raise Refused('unsafe_target_owner_type_or_world_write')
        if kind == 'file' and info.st_nlink != 1:
            raise Refused('unsafe_target_hardlink')
        result, fd = fd, None
        return result
    finally:
        if fd is not None:
            os.close(fd)


def snapshot(fd, kind, acl):
    info = os.fstat(fd)
    default = b''
    if kind == 'directory':
        try:
            default = os.getxattr(fd, 'system.posix_acl_default')
        except OSError as exc:
            if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
                raise
    return {'dev': info.st_dev, 'ino': info.st_ino, 'uid': info.st_uid,
            'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode),
            'default_sha256': hashlib.sha256(default).hexdigest(), 'acl': acl.get(fd)}


def verify(fd, target, expected, acl, owner):
    _, path, kind, _, _ = target
    current = snapshot(fd, kind, acl)
    if current != expected:
        raise Refused('acl_readback_or_attribute_conflict')
    other = open_nofollow(path, kind, owner)
    try:
        info = os.fstat(other)
        if (info.st_dev, info.st_ino) != (current['dev'], current['ino']):
            raise Refused('target_inode_changed')
    finally:
        os.close(other)


def prepare_record_dir(path, owner):
    # Only the two fixed root-owned maintenance directories may be created by CLI.
    for candidate in (path.parent, path):
        try:
            candidate.mkdir(mode=0o700)
            fd = open_nofollow(candidate.parent, 'directory', owner)
            try: os.fsync(fd)
            finally: os.close(fd)
        except FileExistsError:
            pass
        fd = open_nofollow(candidate, 'directory', owner)
        try:
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            # The common maintenance root is shared with earlier installers;
            # root-owned 0755 is safe. Only our journal leaf must be private.
            # Never chmod the existing shared directory.
            if candidate == path and mode != 0o700:
                raise Refused('maintenance_directory_must_be_private')
            if candidate != path and mode & 0o022:
                raise Refused('maintenance_parent_is_writable')
        finally:
            os.close(fd)
    return open_nofollow(path, 'directory', owner)


def read_record(directory, owner):
    try:
        fd = os.open('journal.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4 * 1024 * 1024):
            raise Refused('unsafe_rollback_record')
        data = bytearray()
        while len(data) <= 4 * 1024 * 1024:
            chunk = os.read(fd, 65536)
            if not chunk: break
            data.extend(chunk)
        return json.loads(data)
    finally:
        os.close(fd)


def write_record(directory, data, owner):
    raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    name = '.journal-' + secrets.token_hex(12)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
    try:
        try:
            view = memoryview(raw)
            while view:
                count = os.write(fd, view)
                if count <= 0: raise OSError('short_record_write')
                view = view[count:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(name, 'journal.json', src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try: os.unlink(name, dir_fd=directory)
        except FileNotFoundError: pass
    if read_record(directory, owner) != data:
        raise Refused('rollback_record_readback_failed')


def run(action, *, targets, record_dir, uid, boot_id, owner=0, acl=None):
    """Internal injectable policy enables local tests; CLI always uses constants."""
    if action not in ('setup', 'rollback') or type(uid) is not int or not 0 < uid < 2**32-1:
        raise Refused('invalid_fixed_policy')
    acl = acl or ACL()
    directory = prepare_record_dir(Path(record_dir), owner)
    lock, opened = None, []
    try:
        lock = os.open('update.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory)
        info = os.fstat(lock)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise Refused('unsafe_update_lock')
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise Refused('acl_update_busy') from None
        journal = read_record(directory, owner) or {'schema': 1, 'account': ACCOUNT, 'uid': uid, 'records': {}}
        if journal.get('schema') != 1 or journal.get('account') != ACCOUNT or journal.get('uid') != uid or not isinstance(journal.get('records'), dict):
            raise Refused('rollback_record_identity_conflict')
        changes = []
        results = []
        # Validate all three targets before the first ACL mutation.
        for target in targets:
            name, path, kind, permission, temporary = target
            fd = open_nofollow(path, kind, owner)
            opened.append(fd)
            current = snapshot(fd, kind, acl)
            scope = boot_id if temporary else 'persistent'
            key = f'{name}:{scope}:{current["dev"]}:{current["ino"]}'
            record = journal['records'].get(key)
            if record is None:
                if action == 'rollback':
                    results.append({'target': name, 'status': 'no_current_inode_record'})
                    continue
                wanted = dict(current, acl=plan(current['acl'], uid, permission))
                record = {'path': str(path), 'before': current, 'after': wanted, 'state': 'prepared'}
                journal['records'][key] = record
            if record['path'] != str(path):
                raise Refused('rollback_record_path_conflict')
            if current not in (record['before'], record['after']):
                raise Refused('foreign_acl_or_attribute_change')
            if record['after']['acl'] != plan(record['before']['acl'], uid, permission):
                raise Refused('rollback_record_policy_conflict')
            wanted = record['after' if action == 'setup' else 'before']
            verify(fd, target, current, acl, owner)
            changes.append((fd, target, key, current, wanted))
            masks = [e['perms'] for e in current['acl'] if e['tag'] == 'mask']
            old_mask = masks[0] if masks else next(e['perms'] for e in current['acl'] if e['tag'] == 'group_obj')
            results.append({'target': name, 'status': 'unchanged' if current == wanted else 'changed',
                            'group_mask': permissions(old_mask), 'mode_unchanged': True})
        write_record(directory, journal, owner)  # Durable originals precede all changes.
        changed = []
        try:
            for fd, target, key, current, wanted in changes:
                verify(fd, target, current, acl, owner)
                if current != wanted:
                    # Append before setting: even a failed set must be reconciled.
                    changed.append((fd, target, key, current, wanted))
                    acl.set(fd, wanted['acl'])
                    os.fsync(fd)
                verify(fd, target, wanted, acl, owner)
                journal['records'][key]['state'] = 'applied' if action == 'setup' else 'rolled_back'
                write_record(directory, journal, owner)
        except BaseException:
            rollback_ok = True
            for fd, target, key, previous, attempted in reversed(changed):
                try:
                    actual = snapshot(fd, target[2], acl)
                    if actual == attempted:
                        acl.set(fd, previous['acl'])
                        os.fsync(fd)
                    elif actual != previous:
                        raise Refused('foreign_change_during_rollback')
                    # Only touch the held inode; never a replacement at the path.
                    if snapshot(fd, target[2], acl) != previous:
                        raise Refused('rollback_readback_failed')
                    record = journal['records'][key]
                    record['state'] = 'applied' if previous == record['after'] else 'rolled_back'
                except BaseException:
                    rollback_ok = False
            journal['last_failure'] = 'rolled_back' if rollback_ok else 'requires_review'
            try: write_record(directory, journal, owner)
            except BaseException: pass
            if not rollback_ok: raise Refused('acl_failure_requires_local_review') from None
            raise
        journal.pop('last_failure', None)
        write_record(directory, journal, owner)
        return {'ok': True, 'action': action, 'account': ACCOUNT, 'targets': results,
                'other_entries_broadened': False, 'default_acl_changed': False}
    finally:
        for fd in opened:
            os.close(fd)
        if lock is not None:
            os.close(lock)
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description='Fixed NanoKVM exchange ACL provisioner')
    parser.add_argument('action', choices=('setup', 'rollback'))
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise Refused('root_required')
        account = pwd.getpwnam(ACCOUNT)
        if account.pw_uid <= 0:
            raise Refused('invalid_exchange_uid')
        boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        if len(boot_id) != 36 or any(c not in 'abcdef0123456789-' for c in boot_id):
            raise Refused('invalid_boot_identity')
        value = run(args.action, targets=TARGETS, record_dir=RECORD_DIR,
                    uid=account.pw_uid, boot_id=boot_id)
        print(json.dumps(value, sort_keys=True))
    except Exception as exc:
        # No raw OS exception or ACL values in service logs.
        code = str(exc) if isinstance(exc, Refused) else 'acl_setup_failed'
        print(json.dumps({'ok': False, 'error': code}), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
