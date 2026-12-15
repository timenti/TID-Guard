"""One physical decision for one server-owned operation; no network authority.

This module does not read or store passwords, TOTP seeds, browser credentials,
or input-event logs. It talks only to the fixed, private Guard Unix endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time


APPROVAL_SOCKET = Path('/run/timenti-session-guard/approval.sock')
MAX_MESSAGE = 65536
MAX_TTL = 300
HOLD_SECONDS = 1.0
MAX_PRESS_SECONDS = 8.0
ARM_DELAY = 0.3


class ApprovalError(Exception):
    """Fixed safe failure; callers must not log raw requests or responses."""


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ApprovalError('invalid_response')
        result[key] = value
    return result


@dataclass(frozen=True)
class Request:
    id: str
    purpose: str
    email: str
    subject: str
    match_code: str
    expires_at: float
    version: str

    @classmethod
    def parse(cls, raw, *, now=None):
        now = time.time() if now is None else now
        if not isinstance(raw, dict) or set(raw) != {
                'id', 'purpose', 'email', 'subject', 'match_code', 'expires_at', 'version'}:
            raise ApprovalError('invalid_request')
        if (not isinstance(raw['id'], str) or
                re.fullmatch(r'[A-Za-z0-9_-]{16,128}', raw['id']) is None or
                not isinstance(raw['purpose'], str) or
                raw['purpose'] not in {'owner_enroll', 'owner_recover', 'guest_recover', 'password_reset'} or
                not isinstance(raw['version'], str) or
                re.fullmatch(r'[0-9a-f]{32}', raw['version']) is None or
                not isinstance(raw['match_code'], str) or
                re.fullmatch(r'[0-9]{6}', raw['match_code']) is None):
            raise ApprovalError('invalid_request')
        # Reject invisible/bidirectional characters rather than drawing a
        # different-looking account. Local KVM accounts use ASCII email and an
        # immutable server-generated UUID, never an external identity handle.
        email, subject = raw['email'], raw['subject']
        if (not isinstance(email, str) or not 3 <= len(email) <= 254 or
                email.count('@') != 1 or any(not 33 <= ord(ch) <= 126 for ch in email) or
                not isinstance(subject, str) or
                re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', subject) is None):
            raise ApprovalError('invalid_identity')
        expiry = raw['expires_at']
        if (type(expiry) not in (int, float) or not math.isfinite(expiry) or
                not 0 < expiry - now <= MAX_TTL + 2):
            raise ApprovalError('expired')
        return cls(**raw)


class ApprovalClient:
    """A fresh Unix connection per request; an uncertain decision is never retried."""

    def __init__(self, path=APPROVAL_SOCKET, timeout=1.0):
        self.path = Path(path)
        self.timeout = timeout
        self.decision_attempted = False

    def _checked_socket(self):
        # Root can traverse the DynamicUser's 0700 runtime directory. A regular
        # file/symlink/world-writable endpoint is never treated as this server.
        parent = self.path.parent.lstat()
        endpoint = self.path.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077 or
                not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_mode & 0o077 or
                endpoint.st_uid != parent.st_uid):
            raise ApprovalError('unsafe_socket')
        # Ancestors above the private runtime directory must not be writable
        # by unrelated users. /run and / are root-owned on the target.
        for directory in self.path.parent.parents:
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or
                    info.st_mode & 0o022):
                raise ApprovalError('unsafe_socket_parent')
        peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            peer.settimeout(self.timeout)
            peer.connect(str(self.path))
            pid, uid, _gid = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            after = self.path.lstat()
            if (pid <= 0 or uid != endpoint.st_uid or
                    (after.st_dev, after.st_ino, after.st_uid, after.st_mode) !=
                    (endpoint.st_dev, endpoint.st_ino, endpoint.st_uid, endpoint.st_mode)):
                raise ApprovalError('changed_socket')
            return peer
        except BaseException:
            peer.close()
            raise

    def _rpc(self, packet):
        try:
            with self._checked_socket() as peer:
                peer.sendall(json.dumps(packet, separators=(',', ':')).encode('ascii') + b'\n')
                result = bytearray()
                while b'\n' not in result:
                    piece = peer.recv(MAX_MESSAGE + 1 - len(result))
                    if not piece:
                        raise ApprovalError('incomplete_response')
                    result.extend(piece)
                    if len(result) > MAX_MESSAGE:
                        raise ApprovalError('oversized_response')
                line, rest = bytes(result).split(b'\n', 1)
                if rest.strip():
                    raise ApprovalError('invalid_response')
                parsed = json.loads(line.decode('utf-8'), object_pairs_hook=_unique_pairs)
                if not isinstance(parsed, dict):
                    raise ApprovalError('invalid_response')
                return parsed
        except ApprovalError:
            raise
        except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
            raise ApprovalError('unavailable') from None

    def current(self, *, now=None):
        result = self._rpc({'op': 'current'})
        if set(result) != {'ok', 'request'} or result['ok'] is not True:
            raise ApprovalError('unavailable')
        return None if result['request'] is None else Request.parse(result['request'], now=now)

    def decide(self, request: Request, decision: str):
        if self.decision_attempted or decision not in {'approve', 'reject'}:
            raise ApprovalError('decision_already_attempted')
        # Set before connect/send: a lost response must not trigger a repeat.
        self.decision_attempted = True
        result = self._rpc({'op': 'decision', 'id': request.id,
                            'version': request.version, 'decision': decision})
        if result != {'ok': True, 'accepted': True}:
            raise ApprovalError('decision_not_accepted')


# Logical landscape coordinates. Controls are disjoint and have clear margins.
EXIT = (264, 2, 318, 28)
REJECT = (6, 132, 150, 169)
NEXT = (170, 132, 314, 169)


def inside(point, rectangle):
    return rectangle[0] <= point[0] < rectangle[2] and rectangle[1] <= point[1] < rectangle[3]


class DecisionModel:
    """Pure UI state: fresh down/up, same view/request, and no implicit approval."""

    def __init__(self, request, identity_pages=1, *, now=None, wall_now=None):
        now = time.monotonic() if now is None else now
        wall_now = time.time() if wall_now is None else wall_now
        self.request = request
        self.deadline = now + min(MAX_TTL, request.expires_at - wall_now)
        self.identity_pages = max(1, identity_pages)
        self.page = 0
        self.stage = 'identity'
        self.armed_at = now + ARM_DELAY
        self.press = None
        self.short_hint_until = 0.0
        self.finished = False

    @property
    def view_key(self):
        return self.stage, self.page

    def expired(self, now, wall_now):
        return now >= self.deadline or wall_now >= self.request.expires_at

    def hold_feedback(self, now):
        """Display-only progress; reaching 100% never authorizes a decision."""
        if self.stage != 'confirm' or self.finished:
            return 'idle', 0
        if not self.press or self.press[0] != 'approve' or self.press[2] != self.view_key:
            return ('short' if now < self.short_hint_until else 'idle'), 0
        duration = max(0.0, now - self.press[1])
        if duration > MAX_PRESS_SECONDS:
            return 'too_long', 0
        # Ten steps keep framebuffer work bounded on the device.
        progress = min(100, int(duration / HOLD_SECONDS * 10) * 10)
        return ('release' if duration >= HOLD_SECONDS else 'holding'), progress

    def reconcile(self, current, *, now, wall_now):
        if self.finished or current != self.request or self.expired(now, wall_now):
            self.finished = True
            self.press = None
            raise ApprovalError('stale_request')

    def event(self, kind, x, y, at, *, now, wall_now):
        if self.finished or self.expired(now, wall_now):
            self.finished = True
            self.press = None
            return 'expired'
        if at < self.armed_at or at > now + 0.05:
            self.press = None
            return None
        point = (x, y)
        action = ('exit' if inside(point, EXIT) else
                  'reject' if inside(point, REJECT) else
                  ('approve' if self.stage == 'confirm' else 'next') if inside(point, NEXT) else None)
        if kind == 'down':
            self.short_hint_until = 0.0
            self.press = (action, at, self.view_key) if action else None
            return None
        if kind == 'move':
            if self.press and (self.press[0] != action or at - self.press[1] > MAX_PRESS_SECONDS):
                self.press = None
            return None
        if kind != 'up':
            self.press = None
            raise ApprovalError('uncertain_input')
        previous, self.press = self.press, None
        if not previous or previous[0] != action or previous[2] != self.view_key:
            return None
        duration = at - previous[1]
        if not 0 <= duration <= MAX_PRESS_SECONDS:
            return None
        if action in {'exit', 'reject'}:
            self.finished = True
            return action
        if action == 'approve':
            if duration < HOLD_SECONDS:
                self.short_hint_until = now + 2.0
                return None
            self.finished = True
            return 'approve'
        if action == 'next':
            self.page += 1
            if self.page >= self.identity_pages:
                self.stage = 'confirm'
            self.armed_at = now + ARM_DELAY
            return 'view_changed'
        return None
