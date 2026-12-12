"""Read-only shared USB lease received from the fixed root FD broker.

The exchange UID gets no control-group membership, USB lock write permission,
power socket access, or general root RPC. The broker supplies a new, already
LOCK_SH-locked open file description for this one activity. Closing our copy
releases the lease; LOCK_UN would prematurely unlock the shared description.
"""
from contextlib import contextmanager
import array
import fcntl
import os
import socket
import stat
import struct

from exchange_core import fail

SOCKET_PATH = "/run/timenti-exchange-lease/lease.sock"
BROKER_UID = 0
REPLY_LIMIT = 64
TIMEOUT_SECONDS = 3.0
_INT_SIZE = array.array("i").itemsize


def _unavailable():
    fail("hardware_unavailable", "Защищённая блокировка USB недоступна")


def _check_descriptor(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_nlink != 1 or info.st_mode & 0o002):
        _unavailable()
    if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
        _unavailable()
    if not fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC:
        _unavailable()


@contextmanager
def usb_activity():
    # The integrated installer supplies the same local inode to MCP and Storage.
    # Existing stand-alone deployments keep their original descriptor broker.
    if os.environ.get("TID_SUITE_STORAGE") == "1":
        try:
            fd = os.open('/etc/tid-suite/usb.lock', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            _unavailable()
        try:
            _check_descriptor(fd)
            if os.fstat(fd).st_mode & 0o022:
                _unavailable()
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                fail("hardware_busy", "USB занят")
            yield
        finally:
            os.close(fd)
        return
    received = []
    try:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                peer.settimeout(TIMEOUT_SECONDS)
                peer.connect(SOCKET_PATH)
                credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                if len(credentials) != 12 or struct.unpack("3i", credentials)[1] != BROKER_UID:
                    _unavailable()
                if peer.send(b"USB1") != 4:
                    _unavailable()
                reply, ancillary, flags, _ = peer.recvmsg(
                    REPLY_LIMIT, socket.CMSG_SPACE(_INT_SIZE), socket.MSG_CMSG_CLOEXEC)
                invalid_ancillary = False
                for level, kind, data in ancillary:
                    if level != socket.SOL_SOCKET or kind != socket.SCM_RIGHTS:
                        invalid_ancillary = True
                        continue
                    # Parse/own every complete received descriptor even in an
                    # invalid response, so every rejection closes all of them.
                    complete = len(data) - len(data) % _INT_SIZE
                    values = array.array("i")
                    values.frombytes(data[:complete])
                    received.extend(values)
                    if complete != len(data):
                        invalid_ancillary = True
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or invalid_ancillary:
                    _unavailable()
                if reply == b"BUSY" and not received:
                    fail("hardware_busy", "USB восстанавливается. Передача не начата")
                if reply != b"OK" or len(received) != 1:
                    _unavailable()
                _check_descriptor(received[0])
        except OSError:
            _unavailable()
        yield
    finally:
        # Never flock(LOCK_UN): the open file description was transferred,
        # not reopened. The broker closes its own FD after sendmsg.
        for fd in received:
            try:
                os.close(fd)
            except OSError:
                pass
