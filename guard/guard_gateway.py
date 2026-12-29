"""Socket-bound NanoKVM gateway. No login, refresh, or resume bearer token exists.

Every protected request travels over the WebSocket that received password + TOTP.
Only trusted local provisioning may create bootstrap tokens or user credentials.
The upstream addresses and headers are deployment configuration, never client input.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from functools import partial
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import time
import uuid
from urllib.parse import parse_qsl, urlsplit

import aiohttp
from aiohttp import web, WSMsgType
from yarl import URL

from guard_auth import AuthError, AuthStore, Enrollment, Principal, LocalIdentity, MailChallenge, MailProof, _email, _kvm_password
from guard_physical import PhysicalBroker

AUTH_MESSAGES = {
    'invalid_credentials': 'Неверный пароль NanoKVM или код аутентификатора. Нужен свежий неиспользованный код.',
    'invalid_email': 'Введите корректный email аккаунта NanoKVM.',
    'invalid_password': 'Новый пароль NanoKVM должен содержать от 12 до 128 символов. Для входа нужен действующий пароль.',
    'credential_reuse': 'Придумайте другой пароль для этого аккаунта NanoKVM.',
    'invalid_code': 'Неверный код. Проверьте код и повторите.',
    'code_expired': 'Код истёк. Начните настройку заново.',
    'code_attempts': 'Попытки ввода кода исчерпаны. Начните заново.',
    'rate_limited': 'Слишком много попыток. Подождите и повторите действие.',
    'mail_unavailable': 'Не удалось доставить письмо. Повторите настройку позже.',
    'account_missing': 'Для этого аккаунта ещё не настроен доступ к KVM.',
    'account_exists': 'Этот аккаунт уже настроен. Используйте вход или восстановление.',
    'owner_setup_closed': 'Владелец уже назначен. Используйте вход или приглашение.',
    'invitation_invalid': 'Приглашение истекло, отозвано или уже использовано.',
    'invitation_mismatch': 'Приглашение выдано другому аккаунту NanoKVM.',
    'invitation_exists': 'Для этого email уже есть действующее приглашение.',
    'invitation_limit': 'Слишком много действующих приглашений. Отзовите ненужные.',
    'physical_busy': 'На KVM уже ожидается подтверждение другого запроса.',
    'physical_rejected': 'Запрос отклонён на экране KVM.',
    'physical_expired': 'Время подтверждения на KVM истекло. Начните заново.',
    'setup_expired': 'Настройка истекла или отменена. Начните заново.',
    'expired': 'Время соединения истекло. Подключитесь снова.',
    'invalid_challenge': 'Соединение изменилось. Подключитесь снова.',
    'forbidden': 'Для этого действия нет доступа.',
    'stale_principal': 'Доступ изменился. Войдите заново.',
    'revoked': 'Доступ отозван. Войдите заново.',
    'controller_busy': 'Сейчас устройством управляет владелец или другой пользователь.',
    'unauthorized': 'Войдите на этом соединении.',
    'upstream_unavailable': 'Устройство не ответило. Повторите действие.',
}


@dataclass
class AuthFlow:
    email: str
    purpose: str
    mode: str = 'signup'
    challenge: MailChallenge | None = None
    proof: MailProof | None = None
    expires_at: float = 0
    identity: LocalIdentity | None = None
    phase: str = 'mail'
    created_at: float = field(default_factory=time.time)


MAX_JSON = 2 * 1024 * 1024
MAX_BODY = 1280 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
MAX_NATIVE_FRAME = 12 * 1024 * 1024
CHUNK = 64 * 1024
INITIAL_CREDIT = 1024 * 1024
MAX_CREDIT = 2 * 1024 * 1024
MAX_OPERATIONS = 32
MAX_PREAUTH = 8


def routes(method, names):
    return {(method, "/api/" + name) for name in names.split()}


# These are intentionally independent of future native routes. New native features
# stay inaccessible until their route, method, and role have been reviewed here.
GUEST_HTTP = (
    routes("GET", """vm/info vm/hardware vm/web-title vm/menubar vm/hdmi/capture
        vm/hdmi/passthrough vm/edid hid/mode hid/shortcuts hid/shortcut/leader-key
        application/version""")
    | routes("POST", """hid/paste hid/reset hid/mode stream/quality stream/mode
        stream/gop stream/fps stream/rate-control""")
)
OWNER_HTTP = GUEST_HTTP | (
    routes("GET", """vm/gpio vm/script vm/device/virtual vm/oled vm/lcd/time/format
        vm/lcd/screen-off vm/lcd/display-policy vm/ssh vm/edid/custom vm/mouse-jiggler
        vm/hostname vm/mdns vm/low-power vm/ledstrip/get vm/timezone vm/time
        vm/time/status storage/image storage/image/mounted storage/download/image/status
        storage/download/image/enabled network/wol/mac network/static-ip network/wifi
        network/wifi/scan application/update/status application/update-source
        application/preview speed/ping speed/download""")
    | routes("POST", """vm/gpio vm/script/upload vm/script/run vm/device/virtual
        vm/device/virtual/refresh vm/oled vm/lcd/time/format vm/lcd/screen-off
        vm/lcd/display-policy vm/hdmi/capture vm/hdmi/passthrough vm/ssh/enable
        vm/ssh/disable vm/edid vm/edid/upload vm/edid/delete vm/mouse-jiggler/
        vm/hostname vm/web-title vm/mdns/enable vm/mdns/disable vm/low-power
        vm/ledstrip/set vm/system/reboot vm/timezone vm/time/sync vm/menubar
        storage/image/upload storage/image/mount storage/image/delete storage/image/checksum
        storage/download/image network/wol network/wol/mac/name network/static-ip
        network/wifi/connect network/wifi/disconnect application/update
        application/update-source application/update-source/reset application/preview
        application/update/manual/inspect application/update/manual/confirm
        hid/shortcut hid/shortcut/leader-key speed/upload""")
    | routes("DELETE", "vm/script network/wol/mac hid/shortcut")
)
GUEST_WS = {
    "/api/ws", "/api/stream/mjpeg", "/api/stream/h264/direct",
    "/api/stream/h264/webrtc", "/api/stream/h265/direct", "/api/stream/h265/webrtc",
}
OWNER_WS = GUEST_WS | {"/api/vm/terminal"}
MANUAL_JOB = re.compile(r"/api/application/update/manual/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
REQUEST_HEADERS = {
    "content-type", "accept", "range", "if-range", "if-match", "if-none-match",
    "x-client-time", "x-file-name", "x-file-size", "x-upload-offset",
}
RESPONSE_HEADERS = {
    "content-type", "content-length", "content-disposition", "content-range",
    "accept-ranges", "etag", "last-modified", "x-client-time", "x-server-time",
    "x-content-size", "x-test-type", "x-preview-truncated",
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store, private",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "media-src 'self' blob:; worker-src 'self' blob:; connect-src 'self'; "
        "frame-src 'self'; frame-ancestors 'self'; object-src 'none'; base-uri 'self'"
    ),
}


@dataclass(frozen=True)
class GuardConfig:
    origin: str
    native_base: str
    static_root: str | Path
    native_headers: dict[str, str] = field(default_factory=dict)
    native_tls_fingerprint: str | None = None
    session_seconds: float = 28800
    idle_seconds: float = 1800
    auth_timeout: float = 60
    exchange_base: str | None = None
    exchange_headers: dict[str, str] = field(default_factory=dict)
    exchange_static_root: str | Path | None = None
    static_prefix: str = ""
    allow_local_origins: bool = False
    client_ip_header: str | None = None
    approval_socket: str | None = None
    picker_socket: str | None = None
    storage_origin: str | None = None

    def __post_init__(self):
        origin = urlsplit(self.origin)
        if (origin.scheme != "https" or not origin.hostname or origin.path or
                origin.query or origin.fragment or origin.username or origin.password or
                any(c.isspace() for c in self.origin)):
            raise ValueError("origin must be an exact HTTPS origin without a trailing slash")
        if self.storage_origin is not None:
            peer = urlsplit(self.storage_origin)
            if (not self.exchange_base or not self.exchange_static_root or not peer.hostname
                    or peer.username is not None or peer.password is not None
                    or self.storage_origin != 'https://' + peer.netloc
                    or self.storage_origin == self.origin or any(c.isspace() for c in peer.netloc)):
                raise ValueError('Expected an exact, separate Storage HTTPS origin')
        for value in (self.native_base, self.exchange_base):
            if value is not None:
                check_loopback_base(value)
        for value in (self.session_seconds, self.idle_seconds, self.auth_timeout):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError("Timeouts must be finite positive seconds")
        if self.native_tls_fingerprint is not None:
            if not re.fullmatch(r"[a-fA-F0-9]{64}", self.native_tls_fingerprint):
                raise ValueError("Native certificate fingerprint must be SHA256 hex")
            if urlsplit(self.native_base).scheme != "https":
                raise ValueError("A native TLS fingerprint requires HTTPS")
        for headers in (self.native_headers, self.exchange_headers):
            if not isinstance(headers, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or
                not re.fullmatch(r"[A-Za-z0-9-]+", k) or "\r" in v or "\n" in v
                for k, v in headers.items()
            ):
                raise ValueError("Invalid trusted upstream headers")
        if self.picker_socket not in (None, '/run/timenti-picker-guard/bridge.sock'):
            raise ValueError('Picker socket must be the fixed local Guard bridge')
        for root in (self.static_root, self.exchange_static_root):
            if root is not None and not Path(root).is_dir():
                raise ValueError("Static root must be an existing directory")
        if self.static_prefix and not re.fullmatch(r"/[A-Za-z0-9_-]+", self.static_prefix):
            raise ValueError("Invalid static prefix")
        if type(self.allow_local_origins) is not bool:
            raise ValueError("allow_local_origins must be boolean")
        if self.client_ip_header is not None and (not isinstance(self.client_ip_header, str) or
                not re.fullmatch(r"[A-Za-z0-9-]+", self.client_ip_header)):
            raise ValueError("Invalid trusted rate-limit address header")


def check_loopback_base(value):
    if not isinstance(value, str):
        raise ValueError("Upstream base must be a URL")
    parsed = urlsplit(value)
    try:
        loopback = ipaddress.ip_address(parsed.hostname or "").is_loopback
        port = parsed.port
    except ValueError:
        raise ValueError("Upstream must use a literal loopback IP") from None
    if (parsed.scheme not in {"http", "https"} or not loopback or
            parsed.username or parsed.password or parsed.path not in {"", "/"} or
            parsed.query or parsed.fragment or port is not None and not 1 <= port <= 65535):
        raise ValueError("Upstream must be a fixed loopback HTTP(S) origin")


def local_ipv4_addresses():
    """Current device interface addresses, never request/forwarded addresses."""
    try:
        import fcntl
        addresses = set()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            for _, name in socket.if_nameindex():
                try:
                    result = fcntl.ioctl(probe.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
                    address = ipaddress.IPv4Address(result[20:24])
                    if not address.is_loopback and not address.is_unspecified:
                        addresses.add(str(address))
                except (OSError, ValueError):
                    continue
        return addresses
    except (ImportError, OSError):
        return set()


def accepted_origin(config, origin, host):
    try:
        parsed = urlsplit(origin)
        if parsed.netloc != host:
            return False
        if origin == config.origin or (config.storage_origin and origin == config.storage_origin):
            return True
        if (not config.allow_local_origins or parsed.scheme != "https" or parsed.path or
                parsed.query or parsed.fragment or parsed.username or parsed.password or
                parsed.port not in {None, 443} or not parsed.hostname):
            return False
        address = str(ipaddress.IPv4Address(parsed.hostname))
        return address == parsed.hostname and address in local_ipv4_addresses()
    except (TypeError, ValueError):
        return False


class ProtocolError(Exception):
    pass


def checked_target(target):
    if not isinstance(target, str) or not 1 <= len(target) <= 8192:
        raise ProtocolError("invalid_path")
    if any(ord(c) < 33 or ord(c) == 127 for c in target) or "\\" in target or "#" in target:
        raise ProtocolError("invalid_path")
    path, _, query = target.partition("?")
    if (not path.startswith("/") or path.startswith("//") or "%" in path or
            any(part in {".", ".."} for part in path.split("/")) or "//" in path):
        raise ProtocolError("invalid_path")
    # Encoded slashes in a query value are ordinary Storage folder data; encoded
    # routing path characters above are forbidden. Each backend validates its query.
    if re.search(r"%(?:00|0a|0d)", query, re.I):
        raise ProtocolError("invalid_path")
    return path, query


def checked_id(value):
    if type(value) is not int or not 1 <= value <= 0x7FFFFFFF:
        raise ProtocolError("invalid_id")
    return value


def native_query_allowed(path, query):
    if not query:
        return True
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
    except ValueError:
        return False
    if len(pairs) != 1:
        return False
    key, value = pairs[0]
    if path == "/api/storage/image/upload":
        return key == "fid" and re.fullmatch(r"[A-Za-z0-9_-]{0,128}", value) is not None
    if path == "/api/speed/download":
        return key == "size" and value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_RESPONSE
    return False


def safe_client_headers(value, *, storage=False):
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 32:
        raise ProtocolError("invalid_headers")
    result = {}
    names = set()
    for key, item in value.items():
        if (not isinstance(key, str) or not isinstance(item, str) or len(item) > 8192 or
                not re.fullmatch(r"[A-Za-z0-9-]+", key) or any(c in item for c in "\r\n\x00")):
            raise ProtocolError("invalid_headers")
        name = key.lower()
        if name in names:
            raise ProtocolError("invalid_headers")
        names.add(name)
        if storage and name == "x-volume-generation":
            if not re.fullmatch(r"[a-f0-9]{32}", item):
                raise ProtocolError("invalid_headers")
            result[name] = item
        if key.lower() in REQUEST_HEADERS:
            result[key.lower()] = item
    return result


def safe_response_headers(response):
    headers = {k: v for k, v in response.headers.items() if k.lower() in RESPONSE_HEADERS}
    if response.headers.get("Content-Encoding"):
        headers = {k: v for k, v in headers.items() if k.lower() != "content-length"}
    headers["Cache-Control"] = "no-store, private"
    return headers


def strict_json(value):
    def object_pairs(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = item
        return result
    def bad_constant(_):
        raise ValueError("Non-finite JSON number")
    return json.loads(value, object_pairs_hook=object_pairs, parse_constant=bad_constant)


# Control replies and video share an ordered WebSocket. A successful send
# to a local proxy does not mean that the browser has received the frame.
class VideoWindow:
    paths = ("/api/stream/h264/direct", "/api/stream/h265/direct", "/api/stream/mjpeg")

    def __init__(self, path):
        self.jpeg = path.endswith("/mjpeg")
        self.sent = self.received = 0
        self.pending = []
        self.pending_bytes = 0
        self.need_key = True

    def acknowledge(self, number):
        if type(number) is not int or not self.received < number <= self.sent:
            return
        count = number - self.received
        self.pending_bytes -= sum(self.pending[:count])
        del self.pending[:count]
        self.received = number

    def reserve(self, frame):
        # The direct worker reads byte zero as the key flag and the next
        # eight bytes as timestamp. Never forward deltas after a skipped frame.
        key = self.jpeg or (len(frame) >= 9 and frame[0] == 1)
        if self.need_key and not key:
            return False
        # Allow one large keyframe and a short burst of dependent frames.
        # Keep draining the encoder when the WAN is slower than the source.
        if len(self.pending) >= 16 or (len(self.pending) >= 3 and
                self.pending_bytes + len(frame) > 256 * 1024):
            self.need_key = True
            return False
        self.need_key = False
        self.pending.append(len(frame))
        self.pending_bytes += len(frame)
        self.sent += 1
        return True


@dataclass
class Operation:
    identifier: int
    kind: str
    path: str
    task: asyncio.Task | None = None
    upstream: aiohttp.ClientWebSocketResponse | None = None
    credit: int = INITIAL_CREDIT
    credit_ready: asyncio.Event = field(default_factory=asyncio.Event)
    video: VideoWindow | None = None

    def opened(self):
        message = {"type": "opened", "id": self.identifier}
        if self.video is not None:
            message["videoAck"] = True
        return message


from guard_visits import Visitors, enroll_permission, automatic

import guard_history as tid_events

import guest_policy as policy

class Gateway:
    history=None
    def lcd_event(self,channel,code):
        # No packet, IP, keycode, URL or clipboard data enters the LCD feed.
        if code not in ('in','out','mouse','keys','power','shot','screen','view','media','hid','stream',
                        'terminal','network','monitor','wol','script','storage','security','password','invite',
                        'revoke','delete','purge','rename','folder','entry','link','unlink','restore','preview',
                        'cancel','settings','update','reboot','failure','hid_config','deny','image','verify','eject','up','copy','paste'):return
        user=channel.principal
        if not user or not getattr(channel,'display_id',None):return
        now=time.monotonic()
        key=(channel.display_id,code)
        if now-self.lcd_recent.get(key,-10)<1:return
        self.lcd_recent[key]=now
        if len(self.lcd_recent)>64:self.lcd_recent.popitem(last=False)
        self.lcd_events[key]=(now,code,channel.display_id,(getattr(user,'email',None) or getattr(user,'username',None) or 'Гость')[:80])
        if len(self.lcd_events)>12:self.lcd_events.popitem(last=False)

    def __init__(self, config, auth, mail_client=None, physical=None):
        self.lcd_events=OrderedDict()
        self.lcd_recent=OrderedDict()
        self.config, self.auth = config, auth
        self.mail = mail_client
        self.physical = physical or PhysicalBroker(config.approval_socket)
        self.channels: set[Channel] = set()
        self.controllers = {}
        self.control_lock = asyncio.Lock()
        self.visitors = Visitors(self)
        self.auth_slots = asyncio.Semaphore(2)
        self.http: aiohttp.ClientSession | None = None
        self.connection_rates = OrderedDict()
        self.file_audit_task = None
        self.guest_task = None
        self.guest_sync_lock = asyncio.Lock()
        self.guest_wake = asyncio.Event()

    async def sync_guests(self):
        if not self.config.exchange_base or not self.http:return False
        async with self.guest_sync_lock:
            try:
                now=int(time.time())
                accounts=await asyncio.to_thread(policy.accounts,self.auth)
                scopes={policy.scope(r['id'],r['version'],r['name']):now+30 for r in accounts
                        if r['enabled'] and 'storage_devices' in r['tools'] and 'storage' in r['tools']}
                for ch in self.controllers.values():
                    if ch.visit_end and not ch.closing and policy.enabled(ch,'storage_devices'):
                        scopes[policy.channel_scope(ch)]=int(time.time()+ch.visit_end-time.monotonic())
                url=self.config.exchange_base.rstrip('/')+'/api/guard/devices'
                async with self.http.post(url,headers=self.config.exchange_headers,
                        json=dict(action='guest_sync',scopes=scopes),allow_redirects=False,
                        timeout=aiohttp.ClientTimeout(total=4)) as response:
                    if response.status==200:
                        return (await response.json()).get('active',True)
            except (OSError,aiohttp.ClientError,TimeoutError,ValueError,tid_events.sqlite3.Error):
                pass
            return True

    async def guest_renew(self):
        while True:
            self.guest_wake.clear()
            active=await self.sync_guests()
            try:await asyncio.wait_for(self.guest_wake.wait(),10 if active else 120)
            except TimeoutError:pass

    async def file_audit(self):
        url = self.config.exchange_base.rstrip('/') + '/api/guard/audit'
        while True:
            try:
                async with self.http.get(url, headers=self.config.exchange_headers,
                        allow_redirects=False,timeout=aiohttp.ClientTimeout(total=4)) as response:
                    if response.status == 200 and 0 < (response.content_length or 0) <= 65536:
                        data = await response.json()
                        if isinstance(data,dict):
                            await asyncio.to_thread(self.history.import_files,data.get('events'))
            except (OSError, aiohttp.ClientError, TimeoutError, ValueError, tid_events.sqlite3.Error):
                pass
            await asyncio.sleep(30)

    async def startup(self, _app):
        # aiohttp's WS handshake normally follows redirects. Block those too,
        # before a second request can leave the reviewed loopback endpoint.
        trace = aiohttp.TraceConfig()
        async def reject_redirect(*_):
            raise aiohttp.ClientConnectionError("Upstream redirects are forbidden")
        trace.on_request_redirect.append(reject_redirect)
        self.http = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, trace_configs=[trace],
            connector=aiohttp.TCPConnector(limit=32),
            timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_read=120),
        )
        if self.mail:
            await self.mail.start()
        self.physical.gateway = self
        await self.physical.start()
        if os.environ.get("TID_MONITOR_CONTROL") == "1":
            from guard_monitors import monitor_service
            self.monitor_listener = await monitor_service(self.http)
        if self.config.exchange_base:
            self.guest_task=asyncio.create_task(self.guest_renew())
        if self.config.storage_origin and self.history is not None:
            self.file_audit_task = asyncio.create_task(self.file_audit())

    async def shutdown(self, _app):
        if getattr(self, "monitor_listener", None):
            self.monitor_listener.close()
            await self.monitor_listener.wait_closed()
        if self.guest_task:
            self.guest_task.cancel()
            await asyncio.gather(self.guest_task,return_exceptions=True)
        if self.file_audit_task:
            self.file_audit_task.cancel()
            await asyncio.gather(self.file_audit_task,return_exceptions=True)
        await asyncio.gather(*(channel.close("shutdown") for channel in list(self.channels)), return_exceptions=True)
        if self.http:
            await self.http.close()
        if self.mail:
            await self.mail.close()
        await self.physical.close()

    async def authenticate(self, callback, *args):
        await self.auth_slots.acquire()
        # Keep the capacity reservation until the real scrypt work finishes,
        # even if its browser disconnects or a caller cancels its waiter.
        work = asyncio.create_task(asyncio.to_thread(callback, *args))
        work.add_done_callback(lambda _: self.auth_slots.release())
        return await asyncio.shield(work)

    @property
    def controller(self):
        # Compatibility with single-session status readers only.
        return next(reversed(self.controllers.values()), None)

    @staticmethod
    def slot(user):
        if user.role=='owner':
            return ('owner',0)
        if user.role=='guest':
            if user.user_id==-1 and user.auth_kind=='physical_visit':
                return ('visit',0)
            if type(user.user_id) is int and user.user_id>0:
                return ('guest',user.user_id)
        raise AuthError('revoked')

    def owns(self,ch):
        return ch.principal is not None and self.controllers.get(self.slot(ch.principal)) is ch

    def detach(self,ch):
        if not self.owns(ch):
            return False
        del self.controllers[self.slot(ch.principal)]
        if getattr(ch,'visit_end',None) and policy.enabled(ch,'storage_devices'):
            self.guest_wake.set()
        return True

    def attach(self,ch):
        key=self.slot(ch.principal)
        if key in self.controllers or ch.closing or ch.socket.closed:
            raise AuthError('controller_busy')
        self.controllers[key]=ch
        ch.joined_ns=time.monotonic_ns()

    async def authorize(self, channel, principal):
        async with self.control_lock:
            if channel.closing or channel.socket.closed:
                return
            if time.monotonic() >= channel.deadline:
                raise AuthError("expired")
            if not await asyncio.to_thread(self.auth.is_current, principal):
                raise AuthError("revoked")
            first=(channel.flow is not None and channel.flow is channel.panel_registration
                   and channel.flow.purpose=='guest_enroll' and channel.flow.email==principal.email)
            if principal.role=='guest' and (first or not await asyncio.to_thread(automatic,self.auth,principal)):
                try:
                    await self.visitors.request(channel,member=principal)
                    await channel.send({'type':'guest_wait','remaining':max(0,channel.deadline-time.monotonic())})
                except AuthError:
                    await channel.close('visit_denied')
                return
            await self.finish_grant(channel,principal)

    async def finish_grant(self,channel,principal):
            if channel.closing or channel.socket.closed or time.monotonic()>=channel.deadline:
                await channel.close('expired')
                return
            channel.tid_tools=await asyncio.to_thread(policy.tools,self.auth,principal) if principal.role=='guest' else ()
            if getattr(channel,'files_only',False) and principal.role=='guest' and 'storage' not in channel.tid_tools:
                await channel.close('visit_denied')
                return
            if channel.closing or channel.socket.closed or time.monotonic()>=channel.deadline:
                await channel.close('expired')
                return
            previous=self.controllers.get(self.slot(principal))
            if previous is not None:
                if previous is channel:
                    return
                await previous.close('replaced')
                if not await asyncio.to_thread(self.auth.is_current,principal):
                    await channel.close('revoked')
                    return
                if channel.closing or channel.socket.closed or time.monotonic()>=channel.deadline:
                    await channel.close('expired')
                    return
            channel.principal = principal
            channel.nonce = ""
            channel.enrollment = None
            channel.flow = None
            channel.authorized_at = channel.last_activity = time.monotonic()
            channel.display_id = secrets.token_hex(16)
            self.attach(channel)
            self.lcd_event(channel,'in')
            tid_events.record(self,"Вход",channel,note="Storage" if getattr(channel,'files_only',False) else "KVM")
            await channel.send({
                "type": "authorized", "username": principal.username, "email": principal.email, "role": principal.role,
                "expiresAt": datetime.fromtimestamp(time.time() + self.config.session_seconds, timezone.utc).isoformat(),
            })

    async def websocket(self, request):
        origins = request.headers.getall("Origin", [])
        hosts = request.headers.getall("Host", [])
        if len(origins) != 1 or len(hosts) != 1 or not accepted_origin(self.config, origins[0], hosts[0]):
            raise web.HTTPForbidden()
        if request.query_string or request.path != "/guard/channel":
            raise web.HTTPNotFound()
        source = request.remote or "unknown"
        if self.config.client_ip_header:
            values = request.headers.getall(self.config.client_ip_header, [])
            if len(values) == 1:
                try:
                    source = str(ipaddress.ip_address(values[0]))
                except ValueError:
                    pass
        # This source is solely an abuse budget, never an identity or session key.
        pending = [ch for ch in self.channels if not ch.principal and not ch.closing]
        if sum(ch.source == source for ch in pending) >= 2:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "1"})
        if len(pending) >= MAX_PREAUTH:
            raise web.HTTPServiceUnavailable()
        now = time.monotonic()
        tokens, previous = self.connection_rates.pop(source, (12.0, now))
        tokens = min(12.0, tokens + max(0, now - previous) / 5)
        if len(self.connection_rates) >= 1024:
            self.connection_rates.popitem(last=False)
        self.connection_rates[source] = (tokens - 1 if tokens >= 1 else tokens, now)
        if tokens < 1:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "5"})
        socket = web.WebSocketResponse(max_msg_size=MAX_JSON, heartbeat=20, timeout=1, compress=False)
        channel = Channel(self, socket, source)
        channel.files_only = origins[0] == self.config.storage_origin
        self.channels.add(channel)
        try:
            await socket.prepare(request)
            await channel.run()
        finally:
            await channel.close("disconnected")
            self.channels.discard(channel)
        return socket


class Channel:
    def __init__(self, gateway, socket, source):
        self.gateway, self.socket = gateway, socket
        self.source = source
        self.principal: Principal | None = None
        self.enrollment: Enrollment | None = None
        self.guest_enrollment: Enrollment | None = None
        self.changing_password = False
        self.nonce = secrets.token_urlsafe(32)
        self.session_binding = self.nonce
        self.visit_code = f'{secrets.randbelow(1000000):06d}'
        self.visit_key = None
        self.signup_email = None
        self.panel_registration = None
        self.waiting_guest = None
        self.visit_end = None
        self.flow: AuthFlow | None = None
        self.physical_task = None
        self.auth_restart_required = False
        self.deadline = time.monotonic() + gateway.config.auth_timeout
        self.authorized_at = self.last_activity = 0.0
        self.closing = False
        self.operations: dict[int, Operation] = {}
        self.send_lock = asyncio.Lock()
        self.watchdog_task: asyncio.Task | None = None

    async def send(self, value):
        if self.closing:
            return
        async with self.send_lock:
            if not self.closing:
                async with asyncio.timeout(5):
                    if isinstance(value, bytes):
                        await self.socket.send_bytes(value)
                    else:
                        await self.socket.send_json(value)

    async def error(self, code, identifier=None):
        value = {'type': 'error', 'code': code, 'message': AUTH_MESSAGES.get(code, 'Запрос не выполнен. Проверьте данные и повторите.')}
        if self.auth_restart_required:
            value['restartRequired'] = True
            self.auth_restart_required = False
        if type(identifier) is int and 1 <= identifier <= 0x7FFFFFFF:
            value["id"] = identifier
        await self.send(value)

    async def close(self, reason):
        if self.closing:
            return
        self.closing = True
        if self.gateway.visitors.pending is self:
            self.gateway.visitors.pending = None
        if self.gateway.detach(self):
            self.gateway.lcd_event(self,'out')
            tid_events.record(self.gateway,"Выход",self,reason)
        current = asyncio.current_task()
        tasks = [op.task for op in list(self.operations.values()) if op.task and op.task is not current]
        if self.physical_task and self.physical_task is not current:
            tasks.append(self.physical_task)
        if self.watchdog_task and self.watchdog_task is not current:
            tasks.append(self.watchdog_task)
        for task in tasks:
            task.cancel()
        if tasks:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 3)
        enrollments = (self.enrollment, self.guest_enrollment)
        self.enrollment = self.guest_enrollment = None
        self.gateway.physical.cancel(self)
        if self.flow and self.flow.challenge:
            await asyncio.to_thread(self.gateway.auth.cancel_mail,self.flow.challenge)
        self.flow = None
        for enrollment in enrollments:
            if enrollment is not None:
                with suppress(Exception):
                    await asyncio.to_thread(self.gateway.auth.cancel_enrollment, enrollment)
        self.nonce = ""
        with suppress(Exception):
            await self.socket.close(code=1008, message=reason.encode("ascii")[:100])

    async def watchdog(self):
        try:
            while not self.closing:
                await asyncio.sleep(0.5)
                now = time.monotonic()
                if self.principal is None:
                    if now >= self.deadline:
                        waiting=self.gateway.visitors.pending is self or getattr(self.flow,'phase',None)=='physical'
                        await self.close("physical_expired" if waiting else "authentication_timeout")
                elif ((now >= self.visit_end if self.visit_end is not None else now - self.authorized_at >= self.gateway.config.session_seconds) or
                      now - self.last_activity >= self.gateway.config.idle_seconds):
                    await self.close("expired")
                elif self.visit_end is not None:
                    if now >= self.visit_end:
                        await self.close("expired")
                elif not self.changing_password:
                    checked = self.principal
                    current = await asyncio.to_thread(self.gateway.auth.is_current, checked)
                    if not current and self.principal is checked and not self.changing_password:
                        await self.close("revoked")
        except asyncio.CancelledError:
            pass

    async def run(self):
        await self.send({'type': 'hello', 'protocol': 3, 'nonce': self.nonce, 'visitCode': self.visit_code, 'authMode': 'local',
                         'ownerSetup': not await asyncio.to_thread(self.gateway.auth.owner_exists)})
        self.watchdog_task = asyncio.create_task(self.watchdog())
        async for message in self.socket:
            if self.closing:
                break
            packet = None
            try:
                if message.type == WSMsgType.TEXT:
                    packet = strict_json(message.data)
                    if not isinstance(packet, dict):
                        raise ProtocolError("invalid_message")
                    await self.dispatch(packet)
                elif message.type == WSMsgType.BINARY:
                    await self.binary(message.data)
                elif message.type == WSMsgType.ERROR:
                    break
            except ProtocolError as exc:
                await self.error(str(exc), packet.get("id") if isinstance(packet, dict) else None)
            except AuthError as exc:
                if self.flow and exc.code not in ('invalid_code', 'rate_limited'):
                    await self.cancel_flow()
                    self.auth_restart_required = True
                tid_events.record(self.gateway,'Ошибка входа',self,minor=True)
                await self.error(exc.code)
            except (ValueError, TypeError, RecursionError, UnicodeError):
                await self.error("invalid_message")
            except (ConnectionError, asyncio.TimeoutError):
                break
            finally:
                # Do not keep successful credentials in a long-lived coroutine local.
                if isinstance(packet, dict):
                    for key in ('password','currentPassword','newPassword','code','token','invite'):
                        packet.pop(key, None)
                packet = message = None
        await self.close("disconnected")

    def require_authorized(self):
        if self.closing or self.principal is None or not self.gateway.owns(self):
            raise ProtocolError("unauthorized")
        now = time.monotonic()
        if ((now >= self.visit_end if self.visit_end is not None else now - self.authorized_at >= self.gateway.config.session_seconds) or
                now - self.last_activity >= self.gateway.config.idle_seconds):
            raise ProtocolError("expired")

    async def cancel_flow(self):
        flow,self.flow=self.flow,None
        self.gateway.physical.cancel(self)
        task,self.physical_task=self.physical_task,None
        if task and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if flow and flow.challenge:
            await asyncio.to_thread(self.gateway.auth.cancel_mail,flow.challenge)
        enrollment,self.enrollment=self.enrollment,None
        if enrollment:
            await asyncio.to_thread(self.gateway.auth.cancel_enrollment,enrollment)
        self.deadline=time.monotonic()+self.gateway.config.auth_timeout

    async def step(self,step,flow,**data):
        if self.closing or self.flow is not flow:
            return
        flow.phase=step
        self.deadline=time.monotonic()+max(0,flow.expires_at-time.time())
        await self.send({'type':'auth_step','step':step,'email':flow.email,
                         'expiresAt':datetime.fromtimestamp(flow.expires_at,timezone.utc).isoformat(),
                         'remaining':max(0,flow.expires_at-time.time()),**data})

    async def begin_totp(self,flow):
        if self.closing or self.flow is not flow:
            return
        enrollment=await self.gateway.authenticate(self.gateway.auth.begin_local_enrollment,flow.proof)
        if self.closing or self.flow is not flow:
            await asyncio.to_thread(self.gateway.auth.cancel_enrollment,enrollment)
            if flow.challenge:
                await asyncio.to_thread(self.gateway.auth.cancel_mail,flow.challenge)
            return
        self.enrollment=enrollment
        flow.expires_at=enrollment.expires_at
        await self.step('totp',flow,secret=enrollment.secret,uri=enrollment.provisioning_uri())

    async def wait_physical(self,flow,request,delivery_code=None):
        try:
            approved=await asyncio.wait_for(asyncio.shield(request.result),max(0,request.expires_at-time.time()))
            if self.closing or self.flow is not flow:
                return
            if not approved:
                raise AuthError('physical_expired' if time.time()>=request.expires_at else 'physical_rejected')
            if (request.identity!=flow.identity or request.binding!=self.session_binding
                    or request.purpose!=flow.purpose or flow.phase!='physical'):
                raise AuthError('forbidden')
            if time.time()>=request.expires_at:
                raise AuthError('physical_expired')
            if flow.purpose=='owner_enroll':
                await self.begin_totp(flow)
                return
            identity=await asyncio.to_thread(self.gateway.auth.recovery_identity,flow.challenge,self.session_binding)
            if self.closing or self.flow is not flow:
                return
            if identity!=request.identity or not delivery_code or time.time()>=request.expires_at:
                raise AuthError('physical_expired')
            if self.gateway.mail is None:
                raise AuthError('mail_unavailable')
            flow.phase='sending'
            try:
                await self.gateway.mail.send_code(self.session_binding,flow.purpose,flow.email,
                                                  delivery_code,flow.challenge.challenge_id)
            except Exception as exc:
                raise AuthError('mail_unavailable') from exc
            if self.closing or self.flow is not flow:
                return
            flow.expires_at=flow.challenge.expires_at
            await self.step('reset_mail' if flow.purpose=='password_reset' else 'mail',flow)
        except asyncio.TimeoutError:
            await self.cancel_flow()
            self.auth_restart_required=True
            await self.error('physical_expired')
        except AuthError as error:
            await self.cancel_flow()
            self.auth_restart_required=True
            await self.error(error.code)
        finally:
            delivery_code=None

    async def authentication_request(self,kind,packet):
        if kind=='auth_cancel':
            await self.cancel_flow()
            await self.send({'type':'auth_cancelled'})
            return
        if kind=='auth':
            if self.flow:
                raise AuthError('setup_expired')
            if 'email' in packet:
                principal=await self.gateway.authenticate(self.gateway.auth.authenticate_email,
                    packet.get('email'),packet.get('password'),packet.get('code'))
            else:
                # Explicit v1 local rows retain their existing local credentials.
                principal=await self.gateway.authenticate(self.gateway.auth.authenticate,
                    packet.get('username'),packet.get('password'),packet.get('code'))
            await self.gateway.authorize(self,principal)
            return
        if kind in ('enroll_start','password_reset_start'):
            if self.flow is not None:
                raise AuthError('setup_expired')
            email=_email(packet.get('email'))
            if kind=='password_reset_start':
                purpose,mode,invite='password_reset','reset',None
            else:
                intent,mode=packet.get('intent'),packet.get('mode','signup')
                if intent=='panel_guest' or self.signup_email:
                    if (not self.signup_email or intent!='panel_guest' or self.signup_email!=email or
                            mode!='signup' or 'invite' in packet):
                        raise AuthError('forbidden')
                    self.signup_email=None
                    packet['invite']=await asyncio.to_thread(enroll_permission,self.gateway.auth,email)
                    intent='invite'
                if intent not in ('owner','invite','recovery') or mode not in ('existing','signup'):
                    raise AuthError('forbidden')
                invite=packet.get('invite')
                if intent=='invite' or invite:
                    metadata=await asyncio.to_thread(self.gateway.auth.inspect_invitation,invite,email)
                    purpose='guest_recover' if metadata['purpose']=='recover' else 'guest_enroll'
                else:
                    purpose='owner_recover' if intent=='recovery' else 'owner_enroll'
            flow=AuthFlow(email,purpose,mode,phase='reset_mail' if purpose=='password_reset' else 'mail')
            self.flow=flow
            self.panel_registration=flow if kind=='enroll_start' and packet.get('intent')=='panel_guest' else None
            self.deadline=time.monotonic()+600
            challenge,delivery_code=await self.gateway.authenticate(partial(self.gateway.auth.start_mail,
                email,packet.get('password'),mode,purpose,self.session_binding,invitation=invite,
                reset_code=packet.get('code') if purpose=='password_reset' else None))
            flow.challenge=challenge
            flow.expires_at=challenge.expires_at
            if self.closing or self.flow is not flow:
                await asyncio.to_thread(self.gateway.auth.cancel_mail,challenge)
                delivery_code=None
                return
            try:
                if purpose in ('password_reset','owner_recover','guest_recover'):
                    flow.identity=await asyncio.to_thread(self.gateway.auth.recovery_identity,challenge,self.session_binding)
                    if self.closing or self.flow is not flow:
                        return
                    request=self.gateway.physical.request(self,flow.identity,purpose,self.session_binding,
                        ttl=min(60,max(0,challenge.expires_at-time.time())))
                    flow.expires_at=request.expires_at
                    await self.step('physical',flow,purpose=purpose)
                    self.physical_task=asyncio.create_task(self.wait_physical(flow,request,delivery_code))
                    return
                if delivery_code is not None:
                    if self.gateway.mail is None:
                        raise AuthError('mail_unavailable')
                    await self.gateway.mail.send_code(self.session_binding,purpose,email,delivery_code,challenge.challenge_id)
            finally:
                delivery_code=None
            if self.closing or self.flow is not flow:
                return
            await self.step(flow.phase,flow)
            return
        flow=self.flow
        if flow is None or flow.expires_at<=time.time():
            raise AuthError('setup_expired')
        if kind=='enroll_mail' and flow.phase=='mail':
            proof=await self.gateway.authenticate(self.gateway.auth.confirm_mail,flow.challenge,self.session_binding,packet.get('code'))
            if self.closing or self.flow is not flow:
                await asyncio.to_thread(self.gateway.auth.cancel_mail,flow.challenge)
                return
            flow.proof=proof
            flow.identity=proof.identity
            if flow.purpose=='owner_enroll':
                request=self.gateway.physical.request(self,proof.identity,flow.purpose,self.session_binding,
                    ttl=min(60,max(0,proof.expires_at-time.time())))
                flow.expires_at=request.expires_at
                await self.step('physical',flow,matchCode=request.match_code,purpose=flow.purpose)
                self.physical_task=asyncio.create_task(self.wait_physical(flow,request))
            else:
                await self.begin_totp(flow)
            return
        if kind=='enroll_totp' and flow.phase=='totp' and self.enrollment:
            principal=await self.gateway.authenticate(self.gateway.auth.confirm_local_enrollment,self.enrollment,packet.get('code'))
            await self.gateway.authorize(self,principal)
            return
        if kind=='password_reset_confirm' and flow.phase=='reset_mail':
            _kvm_password(packet.get('newPassword'),fresh=True)
            proof=await self.gateway.authenticate(self.gateway.auth.confirm_mail,flow.challenge,self.session_binding,packet.get('code'))
            principal=await self.gateway.authenticate(self.gateway.auth.reset_local_password,proof,packet.get('newPassword'))
            for channel in list(self.gateway.channels):
                if channel.principal and channel.principal.user_id==principal.user_id:
                    await channel.close('password_changed')
            await self.cancel_flow()
            await self.send({'type':'auth_notice','action':'password_reset',
                'message':'Пароль NanoKVM обновлён. Войдите с новым паролем и кодом аутентификатора.'})
            return
        raise AuthError('setup_expired')

    async def dispatch(self, packet):
        kind = packet.get("type")
        if self.visit_key and self.principal is None:
            await self.close("visit_denied")
            return
        if self.signup_email and kind!="enroll_start":
            await self.close("visit_denied")
            return
        if kind == "visit_ready":
            if (self.principal or not self.nonce or self.flow or self.enrollment or set(packet)!={"type","nonce"}
                    or not isinstance(packet["nonce"],str) or not secrets.compare_digest(self.nonce,packet["nonce"])):
                raise ProtocolError("invalid_challenge")
            gate=self.gateway.visitors
            gate.prune()
            now=time.monotonic()
            if not gate.live() and not gate.guest_limit.accept(self.source,now):
                await self.error('visit_denied')
                return
            if now>=self.deadline or not gate.available() or gate.pending or now<gate.next_allowed:
                if now<self.deadline and not gate.live():
                    gate.knock(self.source)
                await self.error("visit_denied")
                return
            # This does not open a visit or reserve a slot. request() checks again.
            await self.send({"type":"auth_notice","action":"guest_ready"})
            return
        if kind == "visit":
            if (self.principal or not self.nonce or set(packet)-{"clock"} not in ({"type","nonce"},{"type","nonce","email"})
                    or not isinstance(packet["nonce"],str) or not secrets.compare_digest(self.nonce,packet["nonce"])):
                raise ProtocolError("invalid_challenge")
            try:
                await self.gateway.visitors.request(self,packet.get('email'))
                if packet.get('clock') is True:
                    await self.send({'type':'guest_wait','remaining':max(0,self.deadline-time.monotonic())})
            except AuthError:
                await self.close("visit_denied")
            return
        if kind in {'auth','enroll_start','enroll_mail','enroll_totp','auth_cancel',
                    'password_reset_start','password_reset_confirm'}:
            if self.principal or not self.nonce or not isinstance(packet.get('nonce'), str) or not secrets.compare_digest(packet['nonce'], self.nonce):
                raise ProtocolError('invalid_challenge')
            if time.monotonic() >= self.deadline:
                raise ProtocolError('expired')
            await self.authentication_request(kind, packet)
            return
        self.require_authorized()
        if kind == "logout":
            await self.close("logout")
        elif kind == "activity":
            self.last_activity = time.monotonic()
        elif kind == "request":
            await self.request(packet)
        elif kind == "open":
            if getattr(self,'files_only',False):
                raise ProtocolError('forbidden')
            await self.open(packet)
        elif kind == "data":
            identifier = checked_id(packet.get("id"))
            operation = self.operations.get(identifier)
            if not operation or not operation.upstream:
                raise ProtocolError("unknown_stream")
            text = packet.get("text")
            if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BODY:
                raise ProtocolError("invalid_data")
            if operation.path in {"/api/ws", "/api/vm/terminal"}:
                self.last_activity = time.monotonic()
            async with asyncio.timeout(5):
                if operation.path=='/api/ws' and self.principal.role=='guest':return
                await operation.upstream.send_str(text)
        elif kind == "video_ack":
            # Acknowledgements for a closed stream may still be in transit.
            op = self.operations.get(checked_id(packet.get("id")))
            if op and op.video is not None:
                op.video.acknowledge(packet.get("frame"))
        elif kind == "credit":
            identifier = checked_id(packet.get("id"))
            operation = self.operations.get(identifier)
            amount = packet.get("bytes")
            if not operation or operation.kind != "stream" or type(amount) is not int or not 1 <= amount <= MAX_CREDIT or operation.credit + amount > MAX_CREDIT:
                raise ProtocolError("invalid_credit")
            operation.credit += amount
            operation.credit_ready.set()
        elif kind == "close":
            operation = self.operations.get(checked_id(packet.get("id")))
            if operation and operation.task:
                operation.task.cancel()
                await asyncio.gather(operation.task, return_exceptions=True)
        else:
            raise ProtocolError("unknown_message")

    async def binary(self, data):
        self.require_authorized()
        if not 4 <= len(data) <= MAX_BODY + 4:
            raise ProtocolError("invalid_data")
        identifier = checked_id(struct.unpack("!I", data[:4])[0])
        operation = self.operations.get(identifier)
        if not operation or not operation.upstream:
            raise ProtocolError("unknown_stream")
        if operation.path in {"/api/ws", "/api/vm/terminal"}:
            self.last_activity = time.monotonic()
        if operation.path=='/api/ws' and not policy.hid_allowed(self,data[4:]):return
        if operation.path=='/api/ws' and len(data)>4 and data[4] in (1,2):
            self.gateway.lcd_event(self,'keys' if data[4]==1 else 'mouse')
        pointer = getattr(operation, 'projected_pointer', None)
        if pointer and pointer.offer(data[4:]):
            return
        async with asyncio.timeout(5):
            await operation.upstream.send_bytes(data[4:])

    def reserve(self, identifier, kind, path):
        identifier = checked_id(identifier)
        if identifier in self.operations:
            raise ProtocolError("duplicate_id")
        if len(self.operations) >= MAX_OPERATIONS:
            raise ProtocolError("channel_limit")
        limit = 8 if kind == "ws" else 16
        if sum(op.kind == "ws" if kind == "ws" else op.kind != "ws" for op in self.operations.values()) >= limit:
            raise ProtocolError("channel_limit")
        operation = Operation(identifier, kind, path)
        self.operations[identifier] = operation
        return operation

    async def issue_turn_servers(self, key):
        endpoint = key['endpoint']
        if not re.fullmatch(r'https://[a-z0-9.-]+/nanokvm-ice', endpoint):
            raise ValueError('invalid TURN broker')
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as client:
            async with client.post(endpoint, allow_redirects=False,
                headers={'Authorization': 'Bearer ' + key['secret']}) as response:
                if response.status != 200:
                    raise ValueError('TURN credential endpoint unavailable')
                return (await response.json())['iceServers']

    async def request(self, packet):
        identifier = checked_id(packet.get("id"))
        method, target = packet.get("method"), packet.get("path")
        if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}:
            raise ProtocolError("forbidden")
        path, query = checked_target(target)
        headers = safe_client_headers(packet.get("headers"), storage=path.startswith("/exchange/"))
        encoded = packet.get("body", "")
        if not isinstance(encoded, str) or len(encoded) > (MAX_BODY + 2) // 3 * 4:
            raise ProtocolError("body_too_large")
        try:
            body = base64.b64decode(encoded, validate=True)
        except (ValueError, UnicodeError):
            raise ProtocolError("invalid_body") from None
        if len(body) > MAX_BODY or method in {"GET", "HEAD"} and body:
            raise ProtocolError("invalid_body")
        streaming = packet.get("stream", False)
        if type(streaming) is not bool:
            raise ProtocolError("invalid_message")
        if getattr(self,'files_only',False) and not path.startswith('/exchange/'):
            return await self.storage_denied(identifier, streaming, path)
        if path.startswith('/guard/history/'):
            if (self.principal.role != 'owner' or self.visit_end is not None or method != 'GET'
                    or query or body or streaming or identifier in self.operations
                    or not re.fullmatch(r'/guard/history/[0-9]{1,18}',path)):
                raise ProtocolError('forbidden')
            h=self.gateway.history
            if not h:
                raise ProtocolError('unavailable')
            try:rows=await asyncio.to_thread(tid_events.page,h.file,int(path.split('/')[-1]))
            except (OSError,tid_events.sqlite3.Error):
                raise ProtocolError('unavailable')
            self.require_authorized()
            await self.local_response(identifier,data=dict(rows=rows,failed=h.failed),status=200,code=0)
            return
        if path == '/guard/rtc/ice':
            if (self.principal.role != 'owner' or method != 'GET' or query or body
                    or streaming or identifier in self.operations):
                raise ProtocolError('forbidden')
            self.require_authorized()
            import os
            cached = getattr(self, 'rtc_ice', None)
            if cached is None:
                try:
                    key = json.loads((Path(os.environ['CREDENTIALS_DIRECTORY']) /
                                      'rtc-turn').read_text())
                    if 'iceServers' in key:
                        servers = key['iceServers']
                    else:
                        servers = await self.issue_turn_servers(key)
                    if not isinstance(servers, list) or not any('credential' in x for x in servers):
                        raise ValueError('TURN credential unavailable')
                    cached = {'iceServers': servers}
                    self.rtc_ice = cached
                except (OSError, KeyError, ValueError, TypeError, aiohttp.ClientError, asyncio.TimeoutError):
                    await self.local_response(identifier, data={}, status=503, code=-1,
                                              message='turn_unavailable')
                    return
            self.require_authorized()
            await self.local_response(identifier, data=cached, status=200, code=0)
            return
        if path=='/guard/guest-tools':
            self.require_authorized()
            if method!='GET' or query or body or streaming or identifier in self.operations or self.principal.role!='guest':
                raise ProtocolError('forbidden')
            await self.local_response(identifier,data={'tools':list(self.tid_tools)})
            return
        if path == '/guard/clipboard':
            if streaming or query or method != 'POST':
                raise ProtocolError('forbidden')
            from guard_monitors import clipboard_request
            def eligible():
                self.require_authorized()
                return (not getattr(self, 'files_only', False)
                        and self.principal.role in ('owner', 'guest')
                        and policy.enabled(self, 'keyboard') and policy.enabled(self, 'video')
                        and any(o.kind == 'ws' and o.path == '/api/ws' and o.upstream is not None
                                and not o.upstream.closed for o in self.operations.values()))
            if not eligible() or getattr(self, '_clip_busy', False):
                await self.local_response(identifier, status=403, code=-1, message='clipboard_denied')
                return
            if not hasattr(self, '_clip_scope'):
                self._clip_scope = secrets.token_hex(16)
            operation = self.reserve(identifier, 'http', path)
            self._clip_busy = True
            async def clipboard_task():
                try:
                    status, result = await clipboard_request(self.gateway.http, body, self._clip_scope, eligible)
                    if not eligible():
                        status, result = 403, None
                    if status == 200 and result['next'] == result['total']:
                        self.last_activity = time.monotonic()
                        self.gateway.lcd_event(self, 'copy' if result['data'] else 'paste')
                    await self.local_response(identifier, data=result, status=status,
                        code=0 if status == 200 else -1, message='' if status == 200 else 'clipboard_unavailable')
                except ProtocolError:
                    pass
                finally:
                    self._clip_busy = False
                    self.operations.pop(identifier, None)
            operation.task = asyncio.create_task(clipboard_task())
            return
        if path.startswith('/guard/monitors/'):
            from guard_monitors import monitor_input, monitor_response, monitor_target
            if streaming or (self.principal.role != 'owner' and (
                    not policy.enabled(self,'monitors') or path!='/guard/monitors/topology' or query or method not in ('GET','POST'))):
                raise ProtocolError('forbidden')
            event = None
            if method == 'POST' and path == '/guard/monitors/topology' and not query:
                try:
                    event = json.loads(body.decode('utf-8')) if 2 <= len(body) <= 128 else None
                except (ValueError, UnicodeError):
                    event = None
                if (not isinstance(event, dict) or set(event) not in ({'mode'}, {'mode','revision'}) or
                        type(event['mode']) is not int or not 1 <= event['mode'] <= 64 or
                        ('revision' in event and (not isinstance(event['revision'], str) or
                         not re.fullmatch(r'[a-f0-9]{32}', event['revision'])))):
                    raise ProtocolError('invalid_message')
                target = ('/topology', 'application/json', 32768)
                self.last_activity = time.monotonic()
            elif method == 'POST' and path == '/guard/monitors/input' and not query:
                event = monitor_input(body)
                if event is None:
                    raise ProtocolError('invalid_message')
                target = ('/input', 'application/json', 256)
                self.last_activity = time.monotonic()
            elif method == 'GET' and not body:
                target = monitor_target(path, query)
                if target is None:
                    raise ProtocolError('forbidden')
            else:
                raise ProtocolError('forbidden')
            operation = self.reserve(identifier, 'http', path)

            async def monitor_request():
                try:
                    status, result = await monitor_response(self.gateway.http, target, event)
                    self.require_authorized()
                    if status==200:
                        if method=='POST':self.gateway.lcd_event(self,'mouse' if path.endswith('/input') else 'screen')
                        elif path.endswith('/frame'):self.gateway.lcd_event(self,'view')
                    await self.local_response(identifier, data=result, status=status,
                        code=0 if status == 200 else -1,
                        message='' if status == 200 else 'monitor_unavailable')
                except ProtocolError:
                    pass
                finally:
                    self.operations.pop(identifier, None)

            operation.task = asyncio.create_task(monitor_request())
            return
        if path.startswith('/guard/picker/'):
            # Never proxy the legacy public Picker HTTP session. A fresh owner
            # password+TOTP authenticated WSS is the only control authority.
            allowed_picker = {
                ('GET', '/guard/picker/status'): 'status',
                ('POST', '/guard/picker/pick'): 'pick',
                ('POST', '/guard/picker/revoke'): 'revoke',
            }
            op = allowed_picker.get((method, path))
            if (self.principal.role != 'owner' or op is None or query or body or
                    streaming or identifier in self.operations or
                    not self.gateway.config.picker_socket):
                raise ProtocolError('forbidden')
            from guard_picker import invoke, PickerUnavailable
            try:
                result = await invoke(self.gateway.config.picker_socket, op)
            except PickerUnavailable:
                raise ProtocolError('picker_unavailable') from None
            self.require_authorized()  # may have expired/revoked during the call
            if op != 'status':
                self.last_activity = time.monotonic()
            code = 0 if 200 <= result['status'] < 300 else -1
            await self.local_response(identifier, data=result['data'],
                status=result['status'], code=code,
                message='' if code == 0 else 'picker_unavailable')
            return
        if path.startswith("/guard/"):
            if query or streaming or identifier in self.operations:
                raise ProtocolError("forbidden")
            await self.account_request(identifier, method, path, body)
            return
        if method == "GET" and not query and path in {"/api/auth/account", "/api/auth/password"}:
            if identifier in self.operations:
                raise ProtocolError("duplicate_id")
            data = {"username": self.principal.username, "role": self.principal.role} if path.endswith("account") else {"isUpdated": True}
            await self.send({"type": "response", "id": identifier, "status": 200,
                "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
                "body": base64.b64encode(json.dumps({"code": 0, "msg": "", "data": data}).encode()).decode()})
            return
        config = self.gateway.config
        ssl = aiohttp.Fingerprint(bytes.fromhex(config.native_tls_fingerprint)) if config.native_tls_fingerprint else True
        if path.startswith("/exchange/"):
            # Missing/denied Storage policy must never fall back to native KVM.
            try:
                from guard_storage import map_request, validate_body
            except ImportError:
                raise ProtocolError("forbidden") from None
            if not policy.enabled(self,'storage'):raise ProtocolError('forbidden')
            guest = self.principal.role == "guest"
            links=policy.enabled(self,'storage_links') and policy.enabled(self,'storage_download')
            devices=policy.enabled(self,'storage_devices')
            suffix = map_request(method, target, self.principal.role, guest_files=guest,
                                 guest_links=links,guest_devices=devices)
            if config.exchange_base is None or suffix is None or not validate_body(method, suffix, body):
                if guest:
                    return await self.storage_denied(identifier, streaming, path)
                raise ProtocolError("forbidden")
            if guest:
                from guard_storage import GuestTransfers
                if not hasattr(self, 'guest_transfers'):
                    self.guest_transfers = GuestTransfers(policy.channel_scope(self))
                try:
                    ticket, body = self.guest_transfers.prepare(
                        method, suffix, headers, body, policy.enabled(self, 'storage_delete'),
                        download=policy.enabled(self,'storage_download'),
                        upload=policy.enabled(self,'storage_upload'),links=links,devices=devices,
                        transfers=policy.enabled(self,'storage_transfers'))
                    if suffix=='/api/devices':
                        end=getattr(self,'visit_end',None)
                        valid=int(time.time()+(end-time.monotonic() if end else 30))
                        req=json.loads(body)
                        body=json.dumps(dict(request=req,scope=policy.channel_scope(self),
                            ceiling=policy.file_ceiling(self),valid=valid)).encode()
                        suffix='/api/guard/client'
                        if req.get('action')=='create':
                            asyncio.get_running_loop().call_later(3,self.gateway.guest_wake.set)
                    elif suffix.startswith('/api/grants'):
                        headers['x-tid-grant-prefix']=self.guest_transfers.prefix
                except (TypeError, ValueError, RecursionError):
                    return await self.storage_denied(identifier, streaming, path)
            checked_target(suffix)
            if not getattr(self,'storage_logged',False):
                self.gateway.lcd_event(self,'storage')
                tid_events.record(self.gateway, 'Storage', self, note='Открытие хранилища')
                self.storage_logged = True
            url = config.exchange_base.rstrip("/") + suffix
            from urllib.parse import quote
            # Opaque LCD-only reference, never a Guard token or browser session cookie.
            headers['x-tid-lcd-ref']=getattr(self,'display_id','')
            headers['x-tid-lcd']=quote((getattr(self.principal,'email',None) or getattr(self.principal,'username',None) or ('Гость' if guest else 'Владелец'))[:48],safe='')
            fixed_headers, ssl = config.exchange_headers, True
        else:
            if not policy.native(self,method,path,GUEST_HTTP):raise ProtocolError('forbidden')
            allowed = OWNER_HTTP
            dynamic = self.principal.role == "owner" and method in {"GET", "DELETE"} and MANUAL_JOB.fullmatch(path)
            if (method, path) not in allowed and not dynamic or not native_query_allowed(path, query):
                raise ProtocolError("forbidden")
            url = config.native_base.rstrip("/") + target
            fixed_headers = config.native_headers
        # Trusted configuration wins over every client-provided header spelling.
        for key, value in fixed_headers.items():
            headers[key.lower()] = value
        operation = self.reserve(identifier, "stream" if streaming else "http", path)
        if method not in {"GET", "HEAD"}:
            self.last_activity = time.monotonic()
        if path.startswith("/exchange/") and guest:
            operation.storage_ticket = ticket
        operation.task = asyncio.create_task(self.proxy_http(operation, method, url, headers, body, ssl))

    async def local_response(self, identifier, data=None, *, status=200, code=0, message=""):
        payload = {"code": code, "msg": message}
        if data is not None:
            payload["data"] = data
        await self.send({"type": "response", "id": identifier, "status": status,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store, private"},
            "body": base64.b64encode(json.dumps(payload).encode()).decode()})

    async def account_request(self, identifier, method, path, body):
        if self.visit_end is not None:
            raise ProtocolError("forbidden")
        if self.principal.role!='owner':
            raise ProtocolError("forbidden")
        own_password = method == 'POST' and path == '/guard/account/password'
        owner_routes = {('GET','/guard/accounts'), ('POST','/guard/accounts/invite'),
                        ('POST','/guard/accounts/invite/revoke'), ('POST','/guard/accounts/recover'),
                        ('POST','/guard/accounts/revoke')}
        if not own_password and ((method,path) not in owner_routes or self.principal.role != 'owner'):
            raise ProtocolError('forbidden')
        if len(body) > 65536:
            raise ProtocolError('body_too_large')
        try:
            data = strict_json(body) if body else {}
        except (ValueError, UnicodeError, RecursionError):
            raise ProtocolError('invalid_body') from None
        if not isinstance(data, dict):
            raise ProtocolError('invalid_body')
        try:
            if method == 'GET':
                metadata = await asyncio.to_thread(self.gateway.auth.account_metadata, self.principal)
                for invitation in metadata['invitations']:
                    invitation['expiresAt'] = datetime.fromtimestamp(invitation['expiresAt'], timezone.utc).isoformat()
                await self.local_response(identifier, metadata)
                return
            self.last_activity = time.monotonic()
            if own_password:
                self.changing_password = True
                try:
                    updated = await self.gateway.authenticate(self.gateway.auth.change_password, self.principal,
                        data.get('currentPassword'), data.get('newPassword'), data.get('code'))
                    if self.closing:
                        return
                    self.principal = updated
                    self.gateway.lcd_event(self,'password')
                    await self.local_response(identifier, {'changed': True})
                    for channel in list(self.gateway.channels):
                        if channel.principal and channel.principal.user_id == updated.user_id:
                            await channel.close('password_changed')
                finally:
                    self.changing_password = False
            elif path in ('/guard/accounts/invite', '/guard/accounts/recover'):
                recover_id = None
                email = data.get('email')
                if path.endswith('/recover'):
                    recover_id = data.get('userId')
                    if type(recover_id) is not int:
                        raise AuthError('forbidden')
                    target = await asyncio.to_thread(self.gateway.auth.get_principal, recover_id)
                    if target is None or target.role != 'guest' or not target.email:
                        raise AuthError('forbidden')
                    email = target.email
                result = await self.gateway.authenticate(partial(self.gateway.auth.create_invitation,
                    self.principal, email, data.get('code'), recover_user_id=recover_id))
                result['expiresAt'] = datetime.fromtimestamp(result['expiresAt'], timezone.utc).isoformat()
                self.gateway.lcd_event(self,'invite')
                await self.local_response(identifier, result)
            elif path == '/guard/accounts/invite/revoke':
                await self.gateway.authenticate(self.gateway.auth.revoke_invitation, self.principal, data.get('id'), data.get('code'))
                self.gateway.lcd_event(self,'revoke')
                await self.local_response(identifier, {'revoked': True})
            elif path == '/guard/accounts/revoke':
                user_id = data.get('userId')
                if type(user_id) is not int:
                    raise AuthError('forbidden')
                changed = await self.gateway.authenticate(self.gateway.auth.revoke_guest, self.principal, user_id, data.get('code'))
                for channel in list(self.gateway.channels):
                    if channel.principal and channel.principal.user_id == changed.user_id:
                        await channel.close('revoked')
                self.gateway.lcd_event(self,'revoke')
                await self.local_response(identifier, {'userId': changed.user_id, 'enabled': False})
        except AuthError as error:
            await self.local_response(identifier, status=429 if error.code=='rate_limited' else 400,
                                      code=-1, message=AUTH_MESSAGES.get(error.code, 'Действие не выполнено.'))
        finally:
            for key in ('password','currentPassword','newPassword','code'):
                data.pop(key, None)

    async def storage_denied(self, identifier, streaming, path):
        self.gateway.lcd_event(self,'deny')
        operation = self.reserve(identifier, "stream" if streaming else "http", path)
        try:
            await self.storage_reply(operation, 403, {"ok":False, "error":{
                "code":"forbidden", "message":"Для этого действия нет доступа."}})
        finally:
            self.operations.pop(identifier, None)

    async def storage_reply(self, operation, status, data):
        self.require_authorized()
        raw = json.dumps(data, ensure_ascii=False).encode()
        if len(raw) > INITIAL_CREDIT:
            raise ProtocolError("response_too_large")
        headers = {"Content-Type": "application/json", "Cache-Control": "no-store, private"}
        meta = {"id": operation.identifier, "status": status, "headers": headers}
        if operation.kind == "stream":
            await self.send(dict(meta, type="response_start"))
            for offset in range(0, len(raw), CHUNK):
                self.require_authorized()
                part = raw[offset:offset+CHUNK]
                operation.credit -= len(part)
                await self.send(struct.pack("!I", operation.identifier) + part)
            await self.send({"type":"response_end", "id": operation.identifier})
        else:
            await self.send(dict(meta, type="response", body=base64.b64encode(raw).decode("ascii")))

    async def guest_storage_response(self, operation, ticket, response):
        raw = bytearray()
        async for part in response.content.iter_chunked(CHUNK):
            self.require_authorized()
            if len(raw) + len(part) > INITIAL_CREDIT:
                raise ProtocolError("response_too_large")
            raw.extend(part)
        try:
            result = strict_json(raw.decode())
            if 200 <= response.status < 300:
                self.guest_transfers.observe(ticket, result)
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
            raise ProtocolError("upstream_unavailable") from None
        await self.storage_reply(operation, response.status, result)

    async def proxy_http(self, operation, method, url, headers, body, ssl):
        try:
            self.require_authorized()
            ticket = getattr(operation, "storage_ticket", None)
            if ticket and ticket[0] == "list":
                return await self.storage_reply(operation, 200, self.guest_transfers.listing(ticket))
            async with self.gateway.http.request(method, URL(url, encoded=True), headers=headers,
                    data=body if body else None, ssl=ssl, allow_redirects=False) as response:
                self.require_authorized()
                if 200<=response.status<300 and operation.path.startswith('/exchange/'):
                    if method=='POST':
                        code={'folders':'folder','action':'entry','grants':'link','revoke':'unlink',
                              'rename':'rename','delete':'delete','restore':'restore','purge':'purge',
                              'abort':'cancel'}.get(operation.path.rsplit('/',1)[-1])
                        if code:self.gateway.lcd_event(self,code)
                    elif method=='GET' and operation.path.endswith('/preview'):self.gateway.lcd_event(self,'preview')
                elif response.status in (401,403):self.gateway.lcd_event(self,'deny')
                elif response.status>=500:self.gateway.lcd_event(self,'failure')
                if ticket:
                    return await self.guest_storage_response(operation, ticket, response)
                response_headers = safe_response_headers(response)
                if 200<=response.status<300 and method in ('POST','DELETE') and operation.path.startswith('/api/'):
                    path=operation.path
                    code={'/api/vm/gpio':'power','/api/hid/paste':'keys','/api/hid/reset':'hid',
                          '/api/network/wol':'wol','/api/vm/script/run':'script','/api/vm/ssh/enable':'security',
                          '/api/vm/ssh/disable':'security','/api/vm/system/reboot':'reboot',
                          '/api/storage/image/mount':'media','/api/storage/image/upload':'up',
                          '/api/storage/image/checksum':'verify','/api/storage/image/delete':'delete',
                          '/api/storage/download/image':'image'}.get(path)
                    if not code:
                        code=next((v for k,v in (('/api/network/','network'),('/api/hid/','hid_config'),
                            ('/api/stream/','stream'),('/api/vm/hdmi/','monitor'),('/api/application/update','update'),
                            ('/api/vm/','settings')) if path.startswith(k)),None)
                    if code:self.gateway.lcd_event(self,code)
                if operation.kind == "stream":
                    await self.send({"type": "response_start", "id": operation.identifier,
                        "status": response.status, "headers": response_headers})
                    while True:
                        self.require_authorized()
                        while operation.credit <= 0:
                            operation.credit_ready.clear()
                            await operation.credit_ready.wait()
                            self.require_authorized()
                        chunk = await response.content.read(min(CHUNK, operation.credit))
                        if not chunk:
                            break
                        operation.credit -= len(chunk)
                        await self.send(struct.pack("!I", operation.identifier) + chunk)
                    await self.send({"type": "response_end", "id": operation.identifier})
                else:
                    result = bytearray()
                    async for chunk in response.content.iter_chunked(CHUNK):
                        self.require_authorized()
                        if len(result) + len(chunk) > MAX_RESPONSE:
                            raise ProtocolError("response_too_large")
                        result.extend(chunk)
                    await self.send({"type": "response", "id": operation.identifier,
                        "status": response.status, "headers": response_headers,
                        "body": base64.b64encode(result).decode("ascii")})
        except asyncio.CancelledError:
            await self.send({"type": "closed", "id": operation.identifier})
        except ProtocolError as exc:
            await self.error(str(exc), operation.identifier)
        except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError):
            await self.error("upstream_unavailable", operation.identifier)
        finally:
            if self.operations.get(operation.identifier) is operation:
                self.operations.pop(operation.identifier, None)

    async def open(self, packet):
        path, query = checked_target(packet.get("path"))
        allowed = OWNER_WS if self.principal.role == "owner" else GUEST_WS
        if path not in allowed or query:
            raise ProtocolError("forbidden")
        operation = self.reserve(packet.get("id"), "ws", path)
        if packet.get("videoAck") is True and path in VideoWindow.paths:
            operation.video = VideoWindow(path)
        operation.task = asyncio.create_task(self.proxy_websocket(operation))

    async def proxy_websocket(self, operation):
        config = self.gateway.config
        ssl = aiohttp.Fingerprint(bytes.fromhex(config.native_tls_fingerprint)) if config.native_tls_fingerprint else True
        try:
            self.require_authorized()
            if operation.path == "/api/stream/mjpeg":
                await self.proxy_mjpeg(operation, ssl)
                return
            async with self.gateway.http.ws_connect(
                config.native_base.rstrip("/") + operation.path, headers=config.native_headers,
                ssl=ssl, max_msg_size=MAX_NATIVE_FRAME, heartbeat=20, compress=0,
                timeout=aiohttp.ClientWSTimeout(ws_close=1),
            ) as upstream:
                operation.upstream = upstream
                self.require_authorized()
                if operation.path == '/api/vm/terminal':self.gateway.lcd_event(self,'terminal')
                if operation.path == '/api/ws' and policy.enabled(self,'mouse'):
                    from guard_projection import ProjectedPointer
                    operation.projected_pointer = ProjectedPointer(
                        self.gateway.http, upstream, self.require_authorized)
                await self.send(operation.opened())
                async for message in upstream:
                    self.require_authorized()
                    if message.type == WSMsgType.TEXT:
                        await self.send({"type": "data", "id": operation.identifier, "text": message.data})
                    elif message.type == WSMsgType.BINARY:
                        if operation.video is None or operation.video.reserve(message.data):
                            await self.send(struct.pack("!I", operation.identifier) + message.data)
                    elif message.type == WSMsgType.ERROR:
                        break
        except asyncio.CancelledError:
            pass
        except ProtocolError as exc:
            await self.error(str(exc), operation.identifier)
        except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, ValueError):
            await self.error("upstream_unavailable", operation.identifier)
        finally:
            pointer = getattr(operation, 'projected_pointer', None)
            if pointer:
                await pointer.close()
            operation.upstream = None
            if self.operations.get(operation.identifier) is operation:
                self.operations.pop(operation.identifier, None)
            await self.send({"type": "closed", "id": operation.identifier})

    async def proxy_mjpeg(self, operation, ssl):
        config = self.gateway.config
        async with self.gateway.http.get(
            config.native_base.rstrip("/") + operation.path, headers=config.native_headers,
            ssl=ssl, allow_redirects=False,
        ) as response:
            if response.status != 200 or response.content_type != "multipart/x-mixed-replace":
                raise ProtocolError("upstream_unavailable")
            reader = aiohttp.MultipartReader.from_response(response)
            await self.send(operation.opened())
            async for part in reader:
                self.require_authorized()
                if not isinstance(part, aiohttp.BodyPartReader) or part.headers.get("Content-Type") != "image/jpeg":
                    raise ProtocolError("invalid_video_frame")
                length = part.headers.get("Content-Length", "")
                if not length.isascii() or not length.isdigit() or not 1 <= int(length) <= MAX_NATIVE_FRAME:
                    raise ProtocolError("invalid_video_frame")
                frame = bytearray()
                while not part.at_eof():
                    chunk = await part.read_chunk(CHUNK)
                    if len(frame) + len(chunk) > MAX_NATIVE_FRAME:
                        raise ProtocolError("invalid_video_frame")
                    frame.extend(chunk)
                    self.require_authorized()
                if len(frame) != int(length):
                    raise ProtocolError("invalid_video_frame")
                if operation.video is None or operation.video.reserve(frame):
                    await self.send(struct.pack("!I", operation.identifier) + frame)


async def static_file(request):
    config = request.app[GATEWAY].config
    path = request.path
    if request.method not in {"GET", "HEAD"}:
        raise web.HTTPNotFound()
    if config.static_prefix and (path == config.static_prefix or path.startswith(config.static_prefix + "/")):
        path = path[len(config.static_prefix):] or "/"
    if path.startswith("/exchange/") or path == "/exchange":
        if config.exchange_static_root is None:
            raise web.HTTPNotFound()
        root = Path(config.exchange_static_root).resolve()
        relative = path.removeprefix("/exchange").lstrip("/") or "index.html"
        # Virtual download URLs belong to the scoped download worker only.
        if relative.startswith(("api/", "downloads/")):
            raise web.HTTPNotFound()
        allowed = re.fullmatch(r"[A-Za-z0-9_./-]+", relative) and Path(relative).suffix.lower() in {
            ".html", ".js", ".css", ".png", ".svg", ".ico", ".webp", ".woff", ".woff2",
        }
    else:
        root = Path(config.static_root).resolve()
        relative = path.lstrip("/") or "index.html"
        allowed = relative in {"index.html", "sipeed.ico", "assets/tid-opening.mp4"} or (
            relative.startswith("assets/") and re.fullmatch(r"[A-Za-z0-9_./-]+", relative)
            and Path(relative).suffix.lower() in {".js", ".css", ".png", ".svg", ".ico", ".webp", ".woff", ".woff2", ".wasm"}
        )
    if not allowed or any(p.startswith(".") for p in relative.split("/")):
        raise web.HTTPNotFound()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise web.HTTPNotFound()
    if (config.storage_origin and 'https://' + request.host == config.storage_origin
            and root == Path(config.static_root).resolve() and relative == 'index.html'):
        html = candidate.read_text(encoding='utf-8').replace(
            '</head>', '<script type="module" src="./assets/storage-entry.js"></script></head>')
        return web.Response(text=html,content_type='text/html',headers=SECURITY_HEADERS)
    return web.FileResponse(candidate, headers=SECURITY_HEADERS)


GATEWAY = web.AppKey("gateway", Gateway)


def create_app(config: GuardConfig, auth: AuthStore, mail_client=None, physical=None):
    gateway = Gateway(config, auth, mail_client, physical)
    app = web.Application(client_max_size=MAX_JSON)
    app[GATEWAY] = gateway
    app.on_startup.append(gateway.startup)
    app.on_shutdown.append(gateway.shutdown)
    app.router.add_get("/guard/channel", gateway.websocket)
    app.router.add_route("*", "/{tail:.*}", static_file)
    return app


def main():
    parser = argparse.ArgumentParser(description="NanoKVM socket-bound gateway")
    parser.add_argument("--config", required=True, type=Path)
    arguments = parser.parse_args()
    information = arguments.config.stat()
    if not stat.S_ISREG(information.st_mode) or information.st_mode & 0o022:
        parser.error("Configuration must be a regular file not writable by other users")
    try:
        settings = strict_json(arguments.config.read_text())
        if not isinstance(settings, dict):
            raise ValueError("Configuration must be an object")
        bind_host = settings.pop("bind_host", "127.0.0.1")
        if not ipaddress.ip_address(bind_host).is_loopback:
            raise ValueError("Listener must bind a literal loopback address")
        bind_port = settings.pop("bind_port", 28446)
        if type(bind_port) is not int or not 1 <= bind_port <= 65535:
            raise ValueError("Invalid bind port")
        auth_db = settings.pop("auth_db")
        if set(settings) - {f.name for f in fields(GuardConfig)}:
            raise ValueError("Unknown configuration keys")
        config = GuardConfig(**settings)
        auth = AuthStore(auth_db)
    except (ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    application=create_app(config, auth)
    application[GATEWAY].history=tid_events.History()
    web.run_app(application, host=bind_host, port=bind_port, access_log=None, print=None)


if __name__ == "__main__":
    main()
