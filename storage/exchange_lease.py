#!/usr/bin/python3
"""One fixed capability: a read-only, already shared-locked USB coordination FD.

No paths, commands, credentials, HID, power or network actions are accepted.
Each accepted request gets a distinct open-file-description. The receiver's FD
keeps its own lease after this broker closes its copy or restarts.
"""
import array
import errno
import fcntl
import grp
import os
from pathlib import Path
import pwd
import signal
import socket
import stat
import struct
import sys

RUNTIME = Path('/run/timenti-kvm-control')
STATE = Path('/var/lib/timenti-kvm-control')
DIRECTORY = Path('/run/timenti-exchange-lease')
SOCKET = DIRECTORY / 'lease.sock'
ACCOUNT = 'timenti-exchange'
GROUP = 'timenti-share'


class LeaseUnavailable(RuntimeError):
    pass


class LeaseBusy(RuntimeError):
    pass


def trusted_directory(path, owner=0):
    for candidate in (Path(path), *Path(path).parents):
        info = candidate.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, owner} or info.st_mode & 0o022:
            raise LeaseUnavailable('untrusted_directory')


def open_lease(runtime=RUNTIME, state=STATE, owner=0):
    trusted_directory(runtime, owner)
    trusted_directory(state, owner)
    fd = os.open(runtime / 'usb.lock', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1 or info.st_mode & 0o002:
            raise LeaseUnavailable('untrusted_lock')
        try: fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError: raise LeaseBusy('usb_busy') from None
        try: (state / 'reset-uncertain.json').lstat()
        except FileNotFoundError: pass
        else: raise LeaseUnavailable('usb_reset_unknown')
        marker = (state / 'exchange-enabled.json').lstat()
        if (not stat.S_ISREG(marker.st_mode) or marker.st_uid != owner
                or marker.st_nlink != 1 or marker.st_mode & 0o022):
            raise LeaseUnavailable('untrusted_exchange_marker')
        return fd
    except BaseException:
        os.close(fd)
        raise


def handle(connection, expected_uid, *, acquire=open_lease):
    fd = None
    try:
        connection.settimeout(1)
        _pid, uid, _gid = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != expected_uid or connection.recv(5) != b'USB1':
            connection.send(b'DENIED')
            return
        try:
            fd = acquire()
        except LeaseBusy:
            connection.send(b'BUSY')
            return
        except (LeaseUnavailable, OSError):
            connection.send(b'UNAVAILABLE')
            return
        # A new open() per request is essential: flock belongs to the open file
        # description, so a global cached FD would couple unrelated transfers.
        rights = array.array('i', [fd])
        count = connection.sendmsg([b'OK'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)])
        if count != 2:
            raise LeaseUnavailable('short_reply')
    except (OSError, LeaseUnavailable):
        # No request content, paths or OS exception text in service logs.
        pass
    finally:
        if fd is not None:
            # Do NOT explicitly LOCK_UN: the received descriptor must retain
            # the lock on this open-file-description after our copy closes.
            os.close(fd)


def main():
    if os.geteuid() != 0 or sys.argv[1:]:
        raise LeaseUnavailable('root_without_arguments_required')
    user, group = pwd.getpwnam(ACCOUNT), grp.getgrnam(GROUP)
    if user.pw_uid == 0 or user.pw_gid != group.gr_gid:
        raise LeaseUnavailable('invalid_service_identity')
    trusted_directory(DIRECTORY)
    info = DIRECTORY.lstat()
    if stat.S_IMODE(info.st_mode) != 0o750 or info.st_gid != group.gr_gid:
        raise LeaseUnavailable('invalid_socket_directory')
    guard = os.open(DIRECTORY / 'instance.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    listener = None
    own_inode = None
    try:
        info = os.fstat(guard)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
            raise LeaseUnavailable('invalid_instance_lock')
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(SOCKET):
            old = SOCKET.lstat()
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != 0 or old.st_gid != group.gr_gid:
                raise LeaseUnavailable('foreign_socket_preserved')
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
                try: probe.connect(str(SOCKET))
                except OSError as exc:
                    if exc.errno != errno.ECONNREFUSED: raise
                else: raise LeaseUnavailable('existing_broker_preserved')
            SOCKET.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        listener.bind(str(SOCKET))
        os.chmod(SOCKET, 0o660)
        own_inode = SOCKET.lstat()
        if own_inode.st_uid != 0 or own_inode.st_gid != group.gr_gid or stat.S_IMODE(own_inode.st_mode) != 0o660:
            raise LeaseUnavailable('socket_permissions_failed')
        listener.listen(16)
        listener.settimeout(.5)
        # After= must mean the fixed endpoint is ready, not merely that the
        # interpreter was spawned. Core startup itself obtains a USB lease.
        notify = os.environ.get('NOTIFY_SOCKET')
        if not notify:
            raise LeaseUnavailable('systemd_notify_socket_required')
        if notify.startswith('@'): notify = '\0' + notify[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
            notifier.connect(notify)
            if notifier.send(b'READY=1') != 7:
                raise LeaseUnavailable('readiness_notification_failed')
        stopping = False
        def stop(_signum, _frame):
            nonlocal stopping
            stopping = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        while not stopping:
            try: connection, _address = listener.accept()
            except socket.timeout: continue
            with connection: handle(connection, user.pw_uid)
    finally:
        if listener is not None: listener.close()
        if own_inode is not None:
            try:
                current = SOCKET.lstat()
                if (current.st_dev,current.st_ino) == (own_inode.st_dev,own_inode.st_ino): SOCKET.unlink()
            except FileNotFoundError: pass
        os.close(guard)


if __name__ == '__main__':
    try: main()
    except Exception:
        print('exchange_usb_lease_broker_failed', file=sys.stderr)
        raise SystemExit(1)
