"""Cross-process USB/desktop coordination. No credentials or keystrokes here.

All participants take USB first, then desktop. Locks are pre-created by the
installer in a root-owned directory; a service cannot replace their inodes.
An uncertain vendor reset and a launched, unconfirmed Windows job fail closed.
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time


RUNTIME = Path('/run/timenti-kvm-control')
STATE = Path('/var/lib/timenti-kvm-control')
JOBS = Path('/var/lib/timenti-kvm-job-state')


@contextmanager
def _file_lock(name, exclusive):
    suite = Path('/etc/tid-suite')
    shared = name == 'usb.lock' and suite.is_dir()
    path = suite / name if shared else RUNTIME / name
    fd = os.open(path, (os.O_RDONLY if shared else os.O_RDWR) | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if shared and (info.st_uid or info.st_mode & 0o022):
            raise ValueError('Unsafe shared USB lock')
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Control lock is not a regular exclusive file')
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('USB or desktop action is busy; no action was started') from None
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _reset_clear():
    try:
        os.stat(STATE / 'reset-uncertain.json', follow_symlinks=False)
    except FileNotFoundError:
        return
    raise ValueError('A previous USB reset has an unknown outcome; local recovery is required')


EXCHANGE_MARKER_NAME = 'exchange-enabled.json'


def _exchange_reset_clear():
    # Called only while reset_guard holds exclusive usb.lock.  Installation
    # creates this durable root-owned marker under a shared USB lease BEFORE
    # starting file-sharing listeners.  A daemon exit must not remove it:
    # workers may still have files open.  Only coordinated local maintenance,
    # after all exchange/SMB workers stop, may remove and fsync the marker.
    # Any malformed marker also fails closed; its contents never disable it.
    try:
        info = os.stat(STATE / EXCHANGE_MARKER_NAME, follow_symlinks=False)
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
            info.st_nlink != 1 or info.st_mode & 0o022):
        raise ValueError('Exchange safety marker requires local review; USB reset was not started')
    raise ValueError('File exchange is enabled; full USB reset is blocked. '
                     'Use hid_release, or stop file sharing through local maintenance first')


@contextmanager
def usb_activity():
    with _file_lock('usb.lock', False):
        _reset_clear()
        yield


@contextmanager
def _generation_file(flags):
    # This inode is provisioned with the lock files. Never replace it: both
    # the root broker and the unprivileged MCP process must see the same file.
    fd = os.open(RUNTIME / 'generation', flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Desktop generation is not a regular exclusive file')
        yield fd
    finally:
        os.close(fd)


def _read_generation(fd):
    value = os.read(fd, 33)
    if value and not re.fullmatch(rb'[0-9a-f]{32}', value):
        raise ValueError('Desktop generation is malformed; no action was started')
    return value.decode('ascii')


def desktop_generation():
    """Read the current token while the caller holds the desktop lock."""
    with _generation_file(os.O_RDONLY) as fd:
        return _read_generation(fd)


def _rotate_desktop_generation():
    # Caller holds EX desktop.lock. Persist invalidation before any HID effect.
    with _generation_file(os.O_RDWR) as fd:
        previous = _read_generation(fd)
        token = secrets.token_hex(16).encode('ascii')
        os.lseek(fd, 0, os.SEEK_SET)
        remaining = memoryview(token)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                raise OSError('Desktop generation could not be committed; no action was started')
            remaining = remaining[written:]
        os.ftruncate(fd, len(token))
        os.fsync(fd)
        return previous


@contextmanager
def desktop_activity():
    with usb_activity(), _file_lock('desktop.lock', True):
        yield _rotate_desktop_generation()


@contextmanager
def storage_activity():
    with usb_activity(), _file_lock('files.lock', True):
        yield


@contextmanager
def reset_guard():
    with _file_lock('usb.lock', True), _file_lock('desktop.lock', True):
        _reset_clear()
        _exchange_reset_clear()
        blocking = pending_jobs()
        if blocking:
            raise ValueError('Windows job is pending or its outcome is unknown; USB reset was not started')
        yield _rotate_desktop_generation()


def atomic_json(path, value, mode=0o600):
    """Same-directory replace and directory fsync; paths never come from MCP."""
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.control-', delete=False) as out:
        tmp = Path(out.name)
        try:
            os.fchmod(out.fileno(), mode)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def job_id_from_name(name):
    match = re.fullmatch(r'job-([0-9a-f]{24})\.(ps1|json|jpg|zip)', name or '')
    return match[1] if match else None


def _job_path(job):
    if not isinstance(job, str) or not re.fullmatch(r'[0-9a-f]{24}', job):
        raise ValueError('Invalid Windows job ID')
    return JOBS / (job + '.json')


def job_prepared(job, expires):
    # Caller holds a shared USB lease throughout preparation/publication.
    with _file_lock('jobs.lock', True):
        path = _job_path(job)
        if path.exists():
            raise ValueError('Windows job ID already exists')
        atomic_json(path, {'job_id': job, 'state': 'prepared', 'expires': expires,
                          'created': time.time()}, 0o640)


def job_not_published(job):
    with _file_lock('jobs.lock', True):
        path = _job_path(job)
        if not path.exists():
            return
        data = json.loads(path.read_text())
        if data.get('state') == 'prepared':
            path.unlink()


def job_launched(name):
    job = job_id_from_name(name)
    if not job or not name.endswith('.ps1'):
        return
    with _file_lock('jobs.lock', True):
        path = _job_path(job)
        if not path.exists():
            return  # A legacy job, created before coordinated leases.
        data = json.loads(path.read_text())
        if data.get('state') != 'prepared' or time.time() >= data.get('expires', 0):
            raise ValueError('Windows job launch expired or was already claimed')
        data.update(state='launched', launched=time.time())
        atomic_json(path, data, 0o640)


def job_completed(name):
    job = job_id_from_name(name)
    if not job or not name.endswith('.json'):
        return
    with _file_lock('jobs.lock', True):
        path = _job_path(job)
        if not path.exists():
            return
        data = json.loads(path.read_text())
        # Completion is called only after a full successful result PUT. A
        # prematurely supplied result cannot turn an unlaunched job into done.
        if data.get('state') != 'launched':
            raise ValueError('Windows job was not launched')
        data.update(state='completed', completed=time.time())
        atomic_json(path, data, 0o640)


def pending_jobs():
    now = time.time()
    result = []
    with _file_lock('jobs.lock', True):
        for path in JOBS.glob('*.json'):
            if not re.fullmatch(r'[0-9a-f]{24}\.json', path.name) or path.is_symlink():
                raise ValueError('Unrecognized Windows job state')
            data = json.loads(path.read_text())
            state = data.get('state')
            if state == 'prepared' and now < data.get('expires', 0):
                result.append({'job_id': data['job_id'], 'state': 'prepared'})
            elif state == 'launched':
                # The runner is bounded, but a missing completion is never
                # proof that child programs or a transfer have stopped.
                result.append({'job_id': data['job_id'], 'state': 'awaiting_result'})
            elif state not in ('prepared', 'completed'):
                raise ValueError('Unknown Windows job state')
    return result


def job_status(job):
    with _file_lock('jobs.lock', True):
        path = _job_path(job)
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        if data.get('state') == 'prepared' and time.time() >= data.get('expires', 0):
            return 'expired_before_launch'
        if data.get('state') == 'launched' and time.time() > data.get('launched', 0) + 180:
            return 'outcome_unknown'
        return data.get('state')
