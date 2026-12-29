"""Root-only, bounded HID leases for the local PC access daemon.

These names are internal broker RPCs, never MCP tools. The broker MUST call
require_root_peer(connection) before dispatching any of them. A lease holds the
same cross-process desktop_activity gate used by ordinary MCP input and reset.
No request, report, keycode, or exception payload is logged by this module.
"""

from base64 import b64decode, b64encode
from contextlib import closing
import hashlib
import json
import os
import select
import secrets
import socket
import struct
import threading
import time

import nanokvm_hid


INTERNAL_ACTIONS = frozenset({"pc_access_begin", "pc_access_lock", "pc_access_park_pointer", "pc_access_sas", "pc_access_frame",
                              "pc_access_report", "pc_access_end"})
SNAPSHOT_SOCKET = "/run/kvm/vin_snapshot.sock"
MAX_JPEG = 2 * 1024 * 1024
# Pinned to the actual six-byte GS2 absolute-mouse descriptor. A prefix is
# insufficient: coordinate widths, absolute flags and report IDs must agree.
ABSOLUTE_POINTER_DESCRIPTOR = bytes.fromhex(
    "05010902a1010901a10005091901290515002501950575018102950175038101"
    "050109300931150026ff7f350046ff7f751095028102050109381581257f3500"
    "4500750895018106c0c0")


def require_root_peer(connection):
    """The power socket's group access alone does not authorize these RPCs."""
    try:
        _pid, uid, _gid = struct.unpack("3i", connection.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    except (OSError, AttributeError, struct.error):
        raise ValueError("pc_access_peer_unverified") from None
    if uid != 0:
        raise ValueError("pc_access_root_peer_required")


def _keyboard(data, *, deadline=None):
    end = time.monotonic() + 0.45
    if deadline is not None:
        end = min(end, deadline)
    remaining = end - time.monotonic()
    if remaining <= 0 or not nanokvm_hid.LOCK.acquire(timeout=remaining):
        raise OSError("pc_access_hid_deadline")
    try:
        with nanokvm_hid.endpoint(0, 8, b"\x05\x01\x09\x06\xa1\x01") as fd:
            while time.monotonic() < end:
                try:
                    # The endpoint is O_NONBLOCK. Check the shared operation
                    # deadline immediately before each attempted kernel write.
                    if time.monotonic() >= end:
                        break
                    if os.write(fd, data) != len(data):
                        raise OSError("pc_access_partial_hid_report")
                    return
                except BlockingIOError:
                    select.select([], [fd], [], max(0, end-time.monotonic()))
            raise OSError("pc_access_hid_deadline")
    finally:
        nanokvm_hid.LOCK.release()


def _park_pointer(*, deadline):
    """One fixed no-button absolute report: X=0, Y=0, wheel=0. No coordinates in RPC."""
    end = min(time.monotonic() + 0.45, deadline)
    remaining = end - time.monotonic()
    if remaining <= 0 or not nanokvm_hid.LOCK.acquire(timeout=remaining):
        raise OSError("pc_access_hid_deadline")
    try:
        with nanokvm_hid.endpoint(2, 6, ABSOLUTE_POINTER_DESCRIPTOR, exact=True) as fd:
            while time.monotonic() < end:
                try:
                    if time.monotonic() >= end:
                        break
                    if os.write(fd, bytes(6)) != 6:
                        raise OSError("pc_access_partial_hid_report")
                    return
                except BlockingIOError:
                    select.select([], [fd], [], max(0, end-time.monotonic()))
            raise OSError("pc_access_hid_deadline")
    finally:
        nanokvm_hid.LOCK.release()


def _fresh_frame():
    # This dedicated capture_fresh path does not switch the browser's codec.
    request = {"version": 1, "cmd": "capture_fresh", "quality": 65, "timeout_ms": 1200,
               "x": 0, "y": 0, "w": 0, "h": 0}
    deadline = time.monotonic() + 2.0
    with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as conn:
        conn.settimeout(2.0)
        conn.connect(SNAPSHOT_SOCKET)
        conn.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
        received = bytearray()
        while b"\n" not in received:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("pc_access_frame_timeout")
            conn.settimeout(remaining)
            block = conn.recv(4096)
            if not block:
                raise ValueError("pc_access_frame_invalid")
            received.extend(block)
            if len(received) > 65536 and b"\n" not in received:
                raise ValueError("pc_access_frame_invalid")
        header_line, raw = bytes(received).split(b"\n", 1)
        if len(header_line) > 65536:
            raise ValueError("pc_access_frame_invalid")
        header = json.loads(header_line)
        size = header.get("size")
        if (header.get("version") != 1 or header.get("ok") is not True or
                type(size) is not int or not 4 <= size <= MAX_JPEG or
                type(header.get("sequence")) is not int or header["sequence"] < 1 or
                not isinstance(header.get("session_id"), str) or not header["session_id"] or
                not isinstance(header.get("capture_id"), str) or not header["capture_id"]):
            raise ValueError("pc_access_frame_invalid")
        while len(raw) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("pc_access_frame_timeout")
            conn.settimeout(remaining)
            block = conn.recv(min(65536, size-len(raw)))
            if not block:
                raise ValueError("pc_access_frame_invalid")
            raw += block
        if len(raw) != size or not raw.startswith(b"\xff\xd8") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("pc_access_frame_invalid")
    return {"jpeg_base64": b64encode(raw).decode("ascii"), "sequence": header["sequence"],
            "session_id": header["session_id"], "capture_id": header["capture_id"],
            "captured_at": header.get("captured_at"), "width": header.get("width"),
            "height": header.get("height")}


class HIDLeaseBackend:
    def __init__(self, desktop_activity, *, keyboard=_keyboard, frame=_fresh_frame, park_pointer=_park_pointer,
                 monotonic=time.monotonic, wall_time=time.time, timer_factory=threading.Timer):
        self._desktop_activity = desktop_activity
        self._keyboard = keyboard
        self._frame = frame
        self._park_pointer = park_pointer
        self._clock = monotonic
        self._wall = wall_time
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._lease = None

    def action(self, name, args):
        if name not in INTERNAL_ACTIONS or not isinstance(args, dict):
            raise ValueError("pc_access_invalid_internal_action")
        if not self._lock.acquire(blocking=False):
            raise ValueError("pc_access_backend_busy")
        try:
            if self._lease and self._clock() >= self._lease["deadline"]:
                self._finish()
            if name == "pc_access_begin":
                return self._begin(args)
            allowed = {"lease_id"}
            if name == "pc_access_report":
                allowed |= {"report_base64", "report_sequence"}
            if set(args) != allowed:
                raise ValueError("pc_access_invalid_internal_arguments")
            lease = self._lease
            if (not lease or not isinstance(args.get("lease_id"), str) or
                    not secrets.compare_digest(args["lease_id"], lease["id"])):
                raise ValueError("pc_access_lease_invalid_or_expired")
            if name == "pc_access_end":
                return self._finish()
            if lease["poisoned"]:
                raise ValueError("pc_access_lease_outcome_unknown")
            if name == "pc_access_park_pointer":
                if lease["sas_sent"] or lease["sequence"]:
                    raise ValueError("pc_access_park_wrong_phase")
                if lease["pointer_parked"]:
                    return {"pointer_parked": True}
                # Claim before any native write. An uncertain result poisons
                # the lease; neither parking nor later PIN input is retried.
                if lease["park_attempted"]:
                    raise ValueError("pc_access_lease_outcome_unknown")
                lease["park_attempted"] = True
                try:
                    self._park_pointer(deadline=lease["deadline"])
                    if self._clock() >= lease["deadline"]:
                        raise OSError("pc_access_hid_deadline")
                except Exception:
                    lease["poisoned"] = True
                    raise ValueError("pc_access_park_outcome_unknown") from None
                lease["pointer_parked"] = True
                return {"pointer_parked": True}
            if name == "pc_access_lock":
                # Used only by the local enrollment wizard after a PIN has
                # been entered locally and the current console is verified.
                if lease["lock_sent"] or lease["sas_sent"] or lease["sequence"]:
                    raise ValueError("pc_access_lock_already_attempted")
                lease["lock_sent"] = True
                try:
                    try:
                        self._keyboard(bytes((8, 0, 15, 0, 0, 0, 0, 0)), deadline=lease["deadline"])
                    finally:
                        self._keyboard(bytes(8))
                except Exception:
                    lease["poisoned"] = True
                    raise ValueError("pc_access_lock_outcome_unknown") from None
                return {"lock_sent": True}
            if name == "pc_access_sas":
                if lease["sas_sent"] or lease["sequence"]:
                    raise ValueError("pc_access_sas_already_attempted")
                # Claim before writing: an uncertain acknowledgement never
                # causes an automatic second SAS or secret report.
                lease["sas_sent"] = True
                try:
                    try:
                        self._keyboard(bytes((5, 0, 76, 0, 0, 0, 0, 0)), deadline=lease["deadline"])
                    finally:
                        self._keyboard(bytes(8))
                except Exception:
                    lease["poisoned"] = True
                    raise ValueError("pc_access_sas_outcome_unknown") from None
                return {"sas_sent": True}
            if name == "pc_access_frame":
                if not lease["sas_sent"]:
                    raise ValueError("pc_access_sas_required")
                try:
                    frame = self._frame()
                except Exception:
                    raise ValueError("pc_access_fresh_frame_unavailable") from None
                # Never return a frame whose call overran the exclusive lease.
                if self._clock() >= lease["deadline"]:
                    self._finish()
                    raise ValueError("pc_access_lease_expired")
                return frame
            return self._report(args, lease)
        finally:
            self._lock.release()

    def _begin(self, args):
        if set(args) != {"operation_id", "timeout_ms", "deadline_unix_ms"}:
            raise ValueError("pc_access_invalid_internal_arguments")
        operation, ttl, wall_deadline = args["operation_id"], args["timeout_ms"], args["deadline_unix_ms"]
        if (not isinstance(operation, str) or not 1 <= len(operation) <= 128 or
                any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-:" for c in operation) or
                type(ttl) is not int or not 500 <= ttl <= 30000 or type(wall_deadline) is not int):
            raise ValueError("pc_access_invalid_internal_arguments")
        # Go and this broker run on the same device. Convert the supplied
        # absolute operation deadline once to the local monotonic clock.
        remaining = min(ttl / 1000, wall_deadline / 1000 - self._wall())
        if not 0.1 <= remaining <= 30:
            raise ValueError("pc_access_operation_deadline_expired")
        if self._lease:
            raise ValueError("pc_access_backend_busy")
        gate = self._desktop_activity()
        gate.__enter__()  # The configured gate must acquire without waiting.
        try:
            lease_id = secrets.token_hex(24)
            timer = self._timer_factory(remaining, self._expire, args=(lease_id,))
            timer.daemon = True
            self._lease = {"id": lease_id, "operation": operation, "deadline": self._clock() + remaining,
                           "gate": gate, "timer": timer, "sequence": 0, "digest": None,
                           "sas_sent": False, "lock_sent": False, "poisoned": False,
                           "park_attempted": False, "pointer_parked": False}
            timer.start()
            return {"lease_id": lease_id, "expires_in_ms": ttl}
        except Exception:
            self._lease = None
            gate.__exit__(None, None, None)
            raise ValueError("pc_access_lease_setup_failed") from None

    def _report(self, args, lease):
        if not lease["sas_sent"]:
            raise ValueError("pc_access_sas_required")
        sequence, encoded = args["report_sequence"], args["report_base64"]
        if type(sequence) is not int or not 1 <= sequence <= 128 or not isinstance(encoded, str) or len(encoded) > 16:
            raise ValueError("pc_access_invalid_report")
        try:
            data = b64decode(encoded, validate=True)
        except Exception:
            raise ValueError("pc_access_invalid_report") from None
        # One key (or neutral), with Ctrl+A allowed only to clear the verified
        # credential field. No arbitrary Ctrl/Alt/system shortcut is admitted.
        if (len(data) != 8 or (data[0] not in (0, 2) and not (data[0] == 1 and data[2] == 4)) or data[1] or any(data[3:]) or
                data[2] not in (*range(4, 57), 0)):
            raise ValueError("pc_access_invalid_report")
        digest = hashlib.sha256(data).digest()
        if sequence == lease["sequence"]:
            if not secrets.compare_digest(digest, lease["digest"] or b""):
                raise ValueError("pc_access_report_id_conflict")
            return {"report_sequence": sequence, "report_accepted": True, "replayed": True}
        if sequence != lease["sequence"] + 1:
            raise ValueError("pc_access_report_sequence_invalid")
        lease["sequence"], lease["digest"] = sequence, digest
        try:
            # A request denotes a complete key press/release. Losing the RPC
            # response cannot leave a key held until the next RPC arrives.
            try:
                self._keyboard(data, deadline=lease["deadline"])
            finally:
                if any(data):
                    self._keyboard(bytes(8))
        except Exception:
            lease["poisoned"] = True
            raise ValueError("pc_access_report_outcome_unknown") from None
        return {"report_sequence": sequence, "report_accepted": True, "replayed": False}

    def _finish(self):
        lease, self._lease = self._lease, None
        if not lease:
            return {"released": True, "neutral_accepted": True}
        lease["timer"].cancel()
        neutral = True
        try:
            self._keyboard(bytes(8))
        except Exception:
            neutral = False
        finally:
            lease["gate"].__exit__(None, None, None)
        return {"released": True, "neutral_accepted": neutral}

    def _expire(self, lease_id):
        with self._lock:
            if self._lease and self._lease["id"] == lease_id:
                self._finish()

    def close(self):
        with self._lock:
            self._finish()
