"""Upgrade only the existing read-only setup image and its pinned digest."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

IMAGE = Path('/var/lib/tid-host-media/TID-Host.img')
UNIT = Path('/etc/systemd/system/tid-host-media.service')
WATCHER = Path('/usr/local/libexec/tid-host-media.py')
BACKUPS = Path('/var/backups')
BOOT = Path('/proc/sys/kernel/random/boot_id')
STAMP = Path('/run/tid-host-media/boot')


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def regular(path, mode=None):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and
            s.st_uid == os.geteuid() and not (s.st_mode & 0o022) and
            (mode is None or stat.S_IMODE(s.st_mode) == mode), 'ownership/mode: ' + path.name)


def replace(dst, source, mode, expected):
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix='.tid-update-')
    try:
        with os.fdopen(fd, 'wb') as out:
            if isinstance(source, bytes):
                out.write(source)
            else:
                with source.open('rb') as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
            out.flush()
            os.chmod(tmp, mode)
            os.fsync(out.fileno())
        require(digest(Path(tmp)) == expected, 'copy mismatch')
        os.replace(tmp, dst)
        if os.name == 'posix':
            directory = os.open(dst.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(tmp):
            if os.name == 'nt':
                os.chmod(tmp, 0o600)
            os.unlink(tmp)


def ctl(*args):
    return subprocess.check_output(['systemctl', *args], timeout=30, text=True).strip()


def check_media(pin):
    # The installed watcher verifies ALL LUNs are empty and the controller bound.
    result = subprocess.check_output(['/usr/bin/python3', '-IB', str(WATCHER), pin, '--check'],
                                     text=True, timeout=30)
    require(result.strip() == 'verified, no write', 'media not idle')


def status(pin):
    require(ctl('is-active', UNIT.name) == 'active', 'watcher inactive')
    require(ctl('show', UNIT.name, '-p', 'FragmentPath', '--value') == str(UNIT)
            and not ctl('show', UNIT.name, '-p', 'DropInPaths', '--value')
            and ctl('show', UNIT.name, '-p', 'ExecStart', '--value').count(pin) == 1,
            'unexpected watcher configuration')
    require(STAMP.read_text().strip() == BOOT.read_text().strip(), 'boot stamp changed')


def health(pin, unit_hash):
    require(digest(IMAGE) == pin and digest(UNIT) == unit_hash, 'installed hashes changed')
    ctl('daemon-reload')
    check_media(pin)
    ctl('start', UNIT.name)
    first = ctl('show', UNIT.name, '-p', 'MainPID', '--value')
    time.sleep(1)
    status(pin)
    require(int(first) > 1 and ctl('show', UNIT.name, '-p', 'MainPID', '--value') == first,
            'watcher restarted')


def upgrade(source, expected):
    for p, mode in ((UNIT, 0o644), (IMAGE, 0o400), (source, None), (WATCHER, None)):
        regular(p, mode)
    require(re.fullmatch('[0-9a-f]{64}', expected) and 65536 <= source.stat().st_size <= 96*1024**2
            and digest(source) == expected, 'unverified input')
    old = digest(IMAGE)
    unit = UNIT.read_bytes()
    marker = b'ExecStart=/usr/bin/python3 -I -B -u ' + bytes(WATCHER) + b' ' + old.encode() + b' --watch '
    require(unit.count(old.encode()) == 1 and unit.count(b'ExecStart=') == 1
            and any(line.startswith(marker) for line in unit.splitlines()), 'unexpected live pin')
    status(old)
    if old == expected:
        print('ALREADY CURRENT', old)
        return
    check_media(old)
    need = IMAGE.stat().st_size + source.stat().st_size + 8*1024**2
    for where in (IMAGE.parent, BACKUPS):
        require(shutil.disk_usage(where).free > need, 'insufficient backup or staging space')
    prev = hashlib.sha256(unit).hexdigest()
    updated = unit.replace(old.encode(), expected.encode())
    new = hashlib.sha256(updated).hexdigest()
    backup = Path(tempfile.mkdtemp(dir=BACKUPS, prefix='tid-host-'))
    replace(backup/IMAGE.name, IMAGE, 0o400, old)
    replace(backup/UNIT.name, unit, 0o644, prev)
    manifest = json.dumps(dict(image=old, service=prev, newImage=expected, newService=new)).encode()
    replace(backup/'manifest.json', manifest, 0o600, hashlib.sha256(manifest).hexdigest())
    print('BACKUP', backup, 'OLD', old, flush=True)
    require(digest(UNIT) == prev and digest(IMAGE) == old, 'live media changed')
    status(old)
    try:
        ctl('stop', UNIT.name)
        check_media(old)
        replace(IMAGE, source, 0o400, expected)
        replace(UNIT, updated, 0o644, new)
        health(expected, new)
    except BaseException:
        # Atomic file replacements never detach a LUN or write to an open inode.
        ctl('stop', UNIT.name)
        if digest(IMAGE) != old:
            replace(IMAGE, backup/IMAGE.name, 0o400, old)
        if digest(UNIT) != prev:
            replace(UNIT, backup/UNIT.name, 0o644, prev)
        ctl('daemon-reload')
        ctl('start', UNIT.name)
        status(old)
        require(digest(IMAGE) == old and digest(UNIT) == prev, 'rollback verification failed')
        print('ROLLED BACK', old, flush=True)
        raise
    print('VERIFIED', expected, flush=True)


if __name__ == '__main__':
    import fcntl
    require(os.geteuid() == 0 and len(sys.argv) == 3, 'expected root, image and SHA-256')
    os.umask(0o077)
    with open('/run/tid-host-media-update.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        upgrade(Path(sys.argv[1]), sys.argv[2])

