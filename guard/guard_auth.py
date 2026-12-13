"""Local authentication bound to the active connection.

Run the blocking methods in a bounded worker pool. The gateway owns the authenticated
socket and must call is_current() periodically and close revoked/expired sockets.
Only trusted local administration may call create_user(), issue_bootstrap_token(),
set_enabled(), or bump_revision(). Never expose those as ordinary public endpoints.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import hmac
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import struct
import threading
import time
import uuid
from urllib.parse import quote, urlencode


USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}\Z", re.ASCII)
CODE = re.compile(r"[0-9]{6}\Z", re.ASCII)
STEP = 30
# A burst of public login attempts must not allocate one 32 MiB hash per socket.
_KDF_SLOTS = threading.BoundedSemaphore(2)


class AuthError(Exception):
    def __init__(self, code: str = "invalid_credentials", retry_after: float = 0):
        super().__init__(code)
        self.code = code
        self.retry_after = max(0.0, float(retry_after))


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    role: str
    revision: int
    subject: str | None = None
    email: str | None = None
    auth_kind: str = 'local'


@dataclass(frozen=True)
class LocalIdentity:
    subject: str
    email: str

    def __post_init__(self):
        if not isinstance(self.subject, str) or str(uuid.UUID(self.subject)) != self.subject or _email(self.email) != self.email:
            raise AuthError('invalid_identity')


@dataclass(frozen=True)
class MailChallenge:
    challenge_id: str
    email: str
    purpose: str
    expires_at: float


@dataclass(frozen=True)
class MailProof:
    challenge_id: str
    identity: LocalIdentity
    purpose: str
    expires_at: float


@dataclass(frozen=True)
class _MailPending:
    challenge: MailChallenge
    binding_hash: bytes = field(repr=False)
    identity: LocalIdentity | None = None
    actor: Principal | None = None
    salt: bytes | None = field(default=None, repr=False)
    password_hash: bytes | None = field(default=None, repr=False)
    password_tag: bytes | None = field(default=None, repr=False)
    invitation_hash: bytes | None = field(default=None, repr=False)
    proof: MailProof | None = None
    enrollment_id: str | None = None


@dataclass(frozen=True)
class Enrollment:
    enrollment_id: str
    username: str
    secret: str = field(repr=False)
    expires_at: float

    def provisioning_uri(self, issuer: str = "NanoKVM") -> str:
        return "otpauth://totp/" + quote(issuer + ":" + self.username, safe="") + "?" + urlencode({
            "secret": self.secret, "issuer": issuer, "algorithm": "SHA1", "digits": 6, "period": STEP,
        })


@dataclass(frozen=True)
class _Pending:
    enrollment: Enrollment
    token_hash: bytes | None = field(repr=False)
    password_salt: bytes = field(repr=False)
    password_hash: bytes = field(repr=False)
    kind: str = "bootstrap"
    actor: Principal | None = None
    password: bytes | None = field(default=None, repr=False)
    proof: MailProof | None = None


def _now(value=None) -> float:
    value = time.time() if value is None else float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid time")
    return value


def _username(value) -> str:
    if not isinstance(value, str) or len(value) > 64 or not value.isascii():
        raise AuthError("invalid_username")
    value = value.strip().lower()
    if not USERNAME.fullmatch(value):
        raise AuthError("invalid_username")
    return value


def _email(value) -> str:
    if not isinstance(value, str):
        raise AuthError('invalid_email')
    value = value.strip().lower()
    if not 3 <= len(value) <= 254 or not value.isascii() or not re.fullmatch(r'[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+', value):
        raise AuthError('invalid_email')
    return value


def _account_name(value):
    return _email(value) if isinstance(value, str) and '@' in value else _username(value)


def _kvm_password(value, *, fresh=False) -> bytes:
    if not isinstance(value, str) or '\x00' in value:
        raise AuthError('invalid_password')
    try:
        units = len(value.encode('utf-16-le')) // 2
        encoded = value.encode('utf-8')
    except UnicodeError:
        raise AuthError('invalid_password') from None
    if not (12 if fresh else 1) <= units <= (128 if fresh else 1024):
        raise AuthError('invalid_password')
    return encoded


def _password(value) -> bytes:
    if not isinstance(value, str) or not 12 <= len(value) <= 256:
        raise AuthError("invalid_password")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise AuthError("invalid_password") from None
    if len(encoded) > 1024:
        raise AuthError("invalid_password")
    return encoded


def _secret(value: str) -> bytes:
    if not isinstance(value, str) or not 32 <= len(value) <= 112:
        raise AuthError("invalid_totp_secret")
    value = value.upper().rstrip("=")
    if not re.fullmatch(r"[A-Z2-7]+", value, re.ASCII):
        raise AuthError("invalid_totp_secret")
    try:
        decoded = base64.b32decode(value + "=" * ((-len(value)) % 8))
    except (ValueError, base64.binascii.Error):
        raise AuthError("invalid_totp_secret") from None
    if not 20 <= len(decoded) <= 64:
        raise AuthError("invalid_totp_secret")
    return decoded


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _code(secret: bytes, counter: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    value = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"


def totp_code(secret: str, now=None) -> str:
    return _code(_secret(secret), int(_now(now) // STEP))


def _match_counter(secret: bytes, code, now: float) -> int | None:
    if not isinstance(code, str) or CODE.fullmatch(code) is None:
        return None
    counter = int(now // STEP)
    matches = [step for step in range(max(0, counter - 1), counter + 2)
               if hmac.compare_digest(_code(secret, step), code)]
    return max(matches) if matches else None


def _derive(password: bytes, salt: bytes, policy: tuple[int, int, int]) -> bytes:
    n, r, p = policy
    with _KDF_SLOTS:
        return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, dklen=32,
                              maxmem=max(64 * 1024**2, 128 * n * r + 16 * 1024**2))


class AuthStore:
    """Private SQLite credential store, with durable replay prevention and throttling.

    New databases calibrate scrypt p to about 250 ms, bounded to 3..6, at n=32768,
    r=8 (32 MiB). The selected policy is persisted and shared by real/dummy hashes.
    Explicit lower parameters exist for isolated tests; production should use defaults.
    Known users have independent rate buckets. Unknown names map into 256 fixed buckets.
    """
    def __init__(self, path, *, scrypt_n=32768, scrypt_r=8, scrypt_p=None,
                 account_burst=6, global_burst=30, rate_window=60, max_users=16):
        if scrypt_n < 16384 or scrypt_n > 262144 or scrypt_n & (scrypt_n - 1) or scrypt_r != 8:
            raise ValueError("Unsupported scrypt policy")
        if scrypt_p is not None and not 1 <= scrypt_p <= 8:
            raise ValueError("Unsupported scrypt policy")
        if not (1 <= account_burst <= global_burst <= 10000 and 1 <= rate_window <= 3600
                and 1 <= max_users <= 64):
            raise ValueError("Invalid limits")
        self.path = Path(path).absolute()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.stat().st_mode & 0o022:
            raise ValueError("Database directory must not be writable by other users")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise ValueError("Database must be an owned regular file")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        self.account_burst, self.global_burst = account_burst, global_burst
        self.rate_window, self.max_users = float(rate_window), max_users
        self._pending: dict[str, _Pending] = {}
        self._mail_pending: dict[str, _MailPending] = {}
        self._pending_lock = threading.Lock()
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if names and "guard_meta" not in names:
                raise ValueError("Refusing an unrelated database")
            for statement in (
                "CREATE TABLE IF NOT EXISTS guard_meta (key TEXT PRIMARY KEY, value BLOB NOT NULL)",
                """CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                    password_salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    totp_secret BLOB NOT NULL UNIQUE, role TEXT NOT NULL CHECK(role IN ('owner','guest')),
                    enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1,
                    last_counter INTEGER NOT NULL DEFAULT -1)""",
                "CREATE TABLE IF NOT EXISTS rate_limits (scope TEXT PRIMARY KEY, tokens REAL NOT NULL, updated REAL NOT NULL)",
                "CREATE TABLE IF NOT EXISTS bootstrap_tokens (token_hash BLOB PRIMARY KEY, expires REAL NOT NULL, used REAL)",
            ):
                db.execute(statement)
            meta = {row[0]: row[1] for row in db.execute("SELECT key,value FROM guard_meta")}
            if not meta:
                p = scrypt_p
                if p is None:
                    started = time.perf_counter()
                    _derive(b"calibration", secrets.token_bytes(16), (scrypt_n, scrypt_r, 1))
                    p = min(6, max(3, math.ceil(0.25 / max(0.001, time.perf_counter() - started))))
                policy = (scrypt_n, scrypt_r, p)
                salt = secrets.token_bytes(16)
                meta = {"version": b"1", "policy": f"{scrypt_n}:{scrypt_r}:{p}".encode(),
                        "dummy_salt": salt, "dummy_hash": _derive(secrets.token_bytes(32), salt, policy),
                        "rate_key": secrets.token_bytes(32)}
                db.executemany("INSERT INTO guard_meta(key,value) VALUES (?,?)", meta.items())
            if meta.get("version") not in (b"1", b"3"):
                raise ValueError("Unsupported database version; isolated KVM never imports external identity accounts")
            if meta['version'] == b'1':
                db.execute('ALTER TABLE users RENAME TO users_v1')
                db.execute('''CREATE TABLE users (
                    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                    password_salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    totp_secret BLOB NOT NULL UNIQUE, role TEXT NOT NULL CHECK(role IN ('owner','guest')),
                    enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1,
                    last_counter INTEGER NOT NULL DEFAULT -1,
                    subject TEXT UNIQUE, email TEXT UNIQUE, password_tag BLOB UNIQUE,
                    auth_kind TEXT NOT NULL DEFAULT 'local' CHECK(auth_kind IN ('local','kvm')),
                    CHECK((auth_kind='local' AND subject IS NULL AND email IS NULL)
                       OR (auth_kind='kvm' AND subject IS NOT NULL AND email IS NOT NULL AND password_tag IS NOT NULL)))''')
                db.execute('''INSERT INTO users(id,username,password_salt,password_hash,totp_secret,role,enabled,revision,last_counter)
                    SELECT id,username,password_salt,password_hash,totp_secret,role,enabled,revision,last_counter FROM users_v1''')
                db.execute('DROP TABLE users_v1')
                db.execute("UPDATE guard_meta SET value=? WHERE key='version'", (b'3',))
            if 'mail_key' not in meta:
                meta['mail_key'] = secrets.token_bytes(32)
                db.execute('INSERT INTO guard_meta(key,value) VALUES (?,?)', ('mail_key', meta['mail_key']))
            db.execute('''CREATE TABLE IF NOT EXISTS invitations (
                id TEXT PRIMARY KEY, token_hash BLOB NOT NULL UNIQUE, actor_id INTEGER NOT NULL,
                actor_revision INTEGER NOT NULL, email TEXT NOT NULL, subject TEXT,
                purpose TEXT NOT NULL CHECK(purpose IN ('enroll','recover')), expires REAL NOT NULL, consumed REAL, revoked REAL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS mail_challenges (
                id TEXT PRIMARY KEY, binding_hash BLOB NOT NULL, email TEXT NOT NULL, purpose TEXT NOT NULL,
                code_hash BLOB NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                consumed REAL, cancelled REAL)''')
            self.policy = tuple(map(int, meta["policy"].decode().split(":")))
            self._dummy_salt, self._dummy_hash = meta["dummy_salt"], meta["dummy_hash"]
            self._rate_key = meta["rate_key"]
            self._mail_key = meta['mail_key']
            db.commit()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            if db.in_transaction:
                db.rollback()
            db.close()

    @staticmethod
    def _principal(row) -> Principal:
        return Principal(row['id'], row['username'], row['role'], row['revision'], row['subject'], row['email'], row['auth_kind'])

    def _require_current(self, db, principal: Principal, owner=False):
        if not isinstance(principal, Principal):
            raise AuthError("stale_principal")
        row = db.execute("SELECT * FROM users WHERE id=? AND enabled=1", (principal.user_id,)).fetchone()
        if row is None or self._principal(row) != principal:
            raise AuthError("stale_principal")
        if owner and row["role"] != "owner":
            raise AuthError("forbidden")
        return row

    def _reserve_attempt(self, username: str, now: float):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            unknown_bucket = hmac.digest(self._rate_key, username.encode(), "sha256")[0]
            scope = f"user:{user['id']}" if user is not None else f"unknown:{unknown_bucket}"
            budgets, retry = [], 0.0
            for key, capacity in (("global", self.global_burst), (scope, self.account_burst)):
                row = db.execute("SELECT tokens,updated FROM rate_limits WHERE scope=?", (key,)).fetchone()
                at = max(now, row["updated"]) if row else now
                tokens = min(float(capacity), row["tokens"] + (at - row["updated"]) * capacity / self.rate_window) if row else float(capacity)
                retry = max(retry, (1 - tokens) * self.rate_window / capacity)
                budgets.append((key, tokens - 1, at))
            if retry > 0:
                raise AuthError("rate_limited", retry)
            db.executemany("INSERT OR REPLACE INTO rate_limits(scope,tokens,updated) VALUES (?,?,?)", budgets)
            db.commit()
            return user

    def authenticate(self, username, password, code, now=None) -> Principal:
        now = _now(now)
        valid = True
        try:
            username = _username(username)
        except AuthError:
            username, valid = "<invalid>", False
        try:
            password = _password(password)
        except AuthError:
            password, valid = b"", False
        row = self._reserve_attempt(username, now)
        salt = row["password_salt"] if row else self._dummy_salt
        expected = row["password_hash"] if row else self._dummy_hash
        password_ok = hmac.compare_digest(_derive(password, salt, self.policy), expected)
        if not (valid and row is not None and password_ok and row["enabled"]):
            raise AuthError()
        counter = _match_counter(row["totp_secret"], code, now)
        if counter is None:
            raise AuthError()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE users SET last_counter=?
                WHERE id=? AND enabled=1 AND revision=? AND last_counter<?""",
                (counter, row["id"], row["revision"], counter)).rowcount
            if changed != 1:
                raise AuthError()
            db.commit()
        return self._principal(row)

    def _insert_user(self, db, username, password, salt, password_hash, secret, role, counter=-1):
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= self.max_users:
            raise AuthError("account_limit")
        for user in db.execute("SELECT username,password_salt,password_hash,totp_secret FROM users"):
            if user["username"] == username:
                raise AuthError("username_exists")
            if hmac.compare_digest(user["totp_secret"], secret):
                raise AuthError("credential_reuse")
            if password is not None and hmac.compare_digest(
                    _derive(password, user["password_salt"], self.policy), user["password_hash"]):
                raise AuthError("credential_reuse")
        cursor = db.execute("""INSERT INTO users
            (username,password_salt,password_hash,totp_secret,role,last_counter,password_tag) VALUES (?,?,?,?,?,?,?)""",
            (username, salt, password_hash, secret, role, counter, self._password_tag(password) if password is not None else None))
        return Principal(cursor.lastrowid, username, role, 1)

    def _unique_password(self, db, password: bytes, exclude_id=None):
        tag = self._password_tag(password)
        for user in db.execute("SELECT id,password_salt,password_hash,password_tag FROM users"):
            if user['id'] == exclude_id:
                continue
            same = hmac.compare_digest(tag, user['password_tag']) if user['password_tag'] is not None else hmac.compare_digest(
                _derive(password, user['password_salt'], self.policy), user['password_hash'])
            if same:
                raise AuthError('credential_reuse')

    def _password_tag(self, password):
        return hmac.digest(self._mail_key, b'password-reuse\0' + password, 'sha256')

    def create_user(self, username, password, secret, role="guest") -> Principal:
        username, password, secret = _username(username), _password(password), _secret(secret)
        if role not in ("owner", "guest"):
            raise AuthError("invalid_role")
        salt = secrets.token_bytes(16)
        password_hash = _derive(password, salt, self.policy)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            principal = self._insert_user(db, username, password, salt, password_hash, secret, role)
            db.commit()
            return principal

    def get_principal(self, user_id: int) -> Principal | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM users WHERE id=? AND enabled=1", (user_id,)).fetchone()
            return self._principal(row) if row else None

    def is_current(self, principal: Principal) -> bool:
        return isinstance(principal, Principal) and self.get_principal(principal.user_id) == principal

    def set_enabled(self, username, enabled: bool) -> Principal:
        username = _account_name(username)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE users SET enabled=?,revision=revision+1 WHERE username=? AND enabled!=?",
                       (int(enabled), username, int(enabled)))
            row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if row is None:
                raise AuthError("unknown_user")
            db.commit()
            return self._principal(row)

    def bump_revision(self, username) -> Principal:
        username = _account_name(username)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE users SET revision=revision+1 WHERE username=?", (username,))
            row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if row is None:
                raise AuthError("unknown_user")
            db.commit()
            return self._principal(row)

    def list_users(self, acting_principal: Principal) -> list[dict]:
        with self._db() as db:
            self._require_current(db, acting_principal, owner=True)
            return [{"username": row["username"], "role": row["role"],
                     "enabled": bool(row["enabled"]), "revision": row["revision"]}
                    for row in db.execute("SELECT username,role,enabled,revision FROM users ORDER BY username")]

    def start_guest_enrollment(self, acting_principal: Principal, username, password, now=None) -> Enrollment:
        now = _now(now)
        username, password = _username(username), _password(password)
        with self._db() as db:
            self._require_current(db, acting_principal, owner=True)
            if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise AuthError("username_exists")
            if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= self.max_users:
                raise AuthError("account_limit")
            self._unique_password(db, password)
        self._reserve_attempt(acting_principal.username, now)
        salt = secrets.token_bytes(16)
        password_hash = _derive(password, salt, self.policy)
        enrollment = Enrollment(secrets.token_urlsafe(24), username, generate_totp_secret(), now + 300)
        with self._pending_lock:
            self._prune_pending(now)
            if len(self._pending) >= 8:
                raise AuthError("bootstrap_limit")
            self._pending[enrollment.enrollment_id] = _Pending(
                enrollment, None, salt, password_hash, kind="guest", actor=acting_principal, password=password)
        return enrollment

    def confirm_guest(self, enrollment: Enrollment, code, now=None) -> Principal:
        # Cancellation and confirmation have one ordering: cancellation which wins
        # this lock prevents any subsequent insert; confirmation which wins holds
        # it through the commit, so cancellation cannot return before that commit.
        with self._pending_lock:
            now = _now(now)
            self._prune_pending(now)
            pending = self._pending.get(enrollment.enrollment_id) if isinstance(enrollment, Enrollment) else None
            if pending is None or pending.enrollment is not enrollment or pending.kind != "guest":
                raise AuthError("invalid_enrollment")
            with self._db() as db:
                self._require_current(db, pending.actor, owner=True)
            self._reserve_attempt(pending.actor.username, now)
            secret = _secret(enrollment.secret)
            counter = _match_counter(secret, code, now)
            if counter is None:
                raise AuthError()
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                self._require_current(db, pending.actor, owner=True)
                principal = self._insert_user(db, enrollment.username, pending.password,
                    pending.password_salt, pending.password_hash, secret, "guest", counter)
                db.commit()
            del self._pending[enrollment.enrollment_id]
            return principal

    def disable_guest(self, acting_principal: Principal, username) -> Principal:
        username = _username(username)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_current(db, acting_principal, owner=True)
            row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if row is None:
                raise AuthError("unknown_user")
            if row["role"] != "guest" or row["id"] == acting_principal.user_id:
                raise AuthError("forbidden")
            db.execute("UPDATE users SET enabled=0,revision=revision+1 WHERE id=? AND enabled=1", (row["id"],))
            row = db.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            db.commit()
            return self._principal(row)

    def change_password(self, principal: Principal, current_password, new_password, code, now=None) -> Principal:
        now = _now(now)
        try:
            current_password = _kvm_password(current_password) if principal.email else _password(current_password)
        except AuthError:
            raise AuthError() from None
        new_password = _kvm_password(new_password, fresh=True) if principal.email else _password(new_password)
        with self._db() as db:
            self._require_current(db, principal)
        row = self._reserve_attempt(principal.username, now)
        if row is None or self._principal(row) != principal or not row["enabled"]:
            raise AuthError("stale_principal")
        if not hmac.compare_digest(_derive(current_password, row["password_salt"], self.policy), row["password_hash"]):
            raise AuthError()
        if hmac.compare_digest(current_password, new_password):
            raise AuthError("credential_reuse")
        counter = _match_counter(row["totp_secret"], code, now)
        if counter is None:
            raise AuthError()
        salt = secrets.token_bytes(16)
        password_hash = _derive(new_password, salt, self.policy)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_current(db, principal)
            self._unique_password(db, new_password, exclude_id=principal.user_id)
            changed = db.execute("""UPDATE users SET password_salt=?,password_hash=?,last_counter=?,revision=revision+1,password_tag=?
                WHERE id=? AND enabled=1 AND revision=? AND last_counter<?""",
                (salt, password_hash, counter, self._password_tag(new_password), principal.user_id, principal.revision, counter)).rowcount
            if changed != 1:
                raise AuthError()
            updated = db.execute("SELECT * FROM users WHERE id=?", (principal.user_id,)).fetchone()
            db.commit()
            return self._principal(updated)

    def issue_bootstrap_token(self, ttl=600, now=None) -> str:
        now = _now(now)
        if not 30 <= ttl <= 900:
            raise ValueError("Bootstrap TTL must be 30..900 seconds")
        token = secrets.token_urlsafe(32)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise AuthError("bootstrap_closed")
            db.execute("DELETE FROM bootstrap_tokens WHERE expires<=? OR used IS NOT NULL", (now,))
            if db.execute("SELECT COUNT(*) FROM bootstrap_tokens").fetchone()[0] >= 4:
                raise AuthError("bootstrap_limit")
            db.execute("INSERT INTO bootstrap_tokens(token_hash,expires) VALUES (?,?)",
                       (hashlib.sha256(token.encode()).digest(), now + ttl))
            db.commit()
        return token

    def _prune_pending(self, now):
        for key in list(self._pending):
            if self._pending[key].enrollment.expires_at <= now:
                del self._pending[key]
        for key in list(self._mail_pending):
            if self._mail_pending[key].challenge.expires_at <= now:
                del self._mail_pending[key]

    def start_bootstrap(self, token, username, password, now=None) -> Enrollment:
        now = _now(now)
        if not isinstance(token, str) or not 40 <= len(token) <= 64 or not token.isascii():
            raise AuthError("invalid_bootstrap")
        username, password = _username(username), _password(password)
        token_hash = hashlib.sha256(token.encode()).digest()
        self._reserve_attempt("<bootstrap>", now)
        with self._db() as db:
            row = db.execute("SELECT expires FROM bootstrap_tokens WHERE token_hash=? AND used IS NULL AND expires>?",
                             (token_hash, now)).fetchone()
            if row is None or db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise AuthError("invalid_bootstrap")
        salt = secrets.token_bytes(16)
        password_hash = _derive(password, salt, self.policy)
        enrollment = Enrollment(secrets.token_urlsafe(24), username, generate_totp_secret(), min(now + 300, row["expires"]))
        with self._pending_lock:
            self._prune_pending(now)
            if len(self._pending) >= 8:
                raise AuthError("bootstrap_limit")
            self._pending[enrollment.enrollment_id] = _Pending(enrollment, token_hash, salt, password_hash)
        return enrollment

    def confirm_bootstrap(self, enrollment: Enrollment, code, now=None) -> Principal:
        with self._pending_lock:
            now = _now(now)
            self._prune_pending(now)
            pending = self._pending.get(enrollment.enrollment_id) if isinstance(enrollment, Enrollment) else None
            if pending is None or pending.enrollment is not enrollment or pending.kind != "bootstrap":
                raise AuthError("invalid_bootstrap")
            self._reserve_attempt("<bootstrap>", now)
            secret = _secret(enrollment.secret)
            counter = _match_counter(secret, code, now)
            if counter is None:
                raise AuthError()
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                    raise AuthError("invalid_bootstrap")
                changed = db.execute("UPDATE bootstrap_tokens SET used=? WHERE token_hash=? AND used IS NULL AND expires>?",
                                     (now, pending.token_hash, now)).rowcount
                if changed != 1:
                    raise AuthError("invalid_bootstrap")
                principal = self._insert_user(db, enrollment.username, None, pending.password_salt,
                                              pending.password_hash, secret, "owner", counter)
                db.commit()
            for key in list(self._pending):
                if self._pending[key].token_hash == pending.token_hash:
                    del self._pending[key]
            return principal

    def cancel_enrollment(self, enrollment: Enrollment) -> None:
        """Discard pending enrollment credentials when their owning socket closes."""
        with self._pending_lock:
            pending = self._pending.get(enrollment.enrollment_id) if isinstance(enrollment, Enrollment) else None
            if pending is not None and pending.enrollment is enrollment:
                del self._pending[enrollment.enrollment_id]

    cancel_bootstrap = cancel_enrollment


    def owner_exists(self):
        with self._db() as db:
            return bool(db.execute("SELECT 1 FROM users WHERE role='owner' LIMIT 1").fetchone())


    def find_subject(self, subject):
        with self._db() as db:
            row = db.execute("SELECT * FROM users WHERE auth_kind='kvm' AND subject=?", (subject,)).fetchone()
            return self._principal(row) if row and row['enabled'] else None


    def _consume_totp(self, db, principal, code, now):
        self._require_current(db, principal)
        row = db.execute('SELECT * FROM users WHERE id=?', (principal.user_id,)).fetchone()
        counter = _match_counter(row['totp_secret'], code, now)
        if counter is None or counter <= row['last_counter']:
            raise AuthError('invalid_credentials')
        db.execute('UPDATE users SET last_counter=? WHERE id=?', (counter, principal.user_id))


    def consume_fresh_totp(self, principal, code, now=None):
        now = _now(now)
        self._reserve_attempt(principal.username, now)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._consume_totp(db, principal, code, now)
            db.commit()


    @staticmethod
    def _invite_hash(token):
        if not isinstance(token, str) or re.fullmatch(r'[A-Za-z0-9_-]{43}', token) is None:
            raise AuthError('invitation_invalid')
        return hashlib.sha256(token.encode()).digest()


    def _valid_invitation(self, db, token_hash, now, identity=None):
        row = db.execute('SELECT * FROM invitations WHERE token_hash=? AND consumed IS NULL AND revoked IS NULL AND expires>?',
                         (token_hash, now)).fetchone()
        if row is None:
            raise AuthError('invitation_invalid')
        actor = db.execute("SELECT revision FROM users WHERE id=? AND enabled=1 AND role='owner'", (row['actor_id'],)).fetchone()
        if actor is None or actor['revision'] != row['actor_revision']:
            raise AuthError('invitation_invalid')
        if identity and (row['email'] != identity.email or row['subject'] and row['subject'] != identity.subject):
            raise AuthError('invitation_mismatch')
        return row


    def inspect_invitation(self, token, email=None, now=None):
        with self._db() as db:
            row = self._valid_invitation(db, self._invite_hash(token), _now(now))
            if email is not None and row['email'] != _email(email):
                raise AuthError('invitation_mismatch')
            return {'id': row['id'], 'email': row['email'], 'subject': row['subject'],
                    'purpose': row['purpose'], 'expiresAt': row['expires']}


    def create_invitation(self, actor, email, code, *, recover_user_id=None, now=None):
        now = _now(now)
        email = _email(email)
        self._reserve_attempt(actor.username, now)
        token = secrets.token_urlsafe(32)
        identifier = str(uuid.uuid4())
        expires = now + 86400
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_current(db, actor, owner=True)
            subject, purpose = None, 'enroll'
            if recover_user_id is not None:
                target = db.execute("SELECT * FROM users WHERE id=? AND role='guest' AND auth_kind='kvm' AND enabled=1", (recover_user_id,)).fetchone()
                if target is None:
                    raise AuthError('forbidden')
                email, subject, purpose = target['email'], target['subject'], 'recover'
            elif db.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
                raise AuthError('account_exists')
            db.execute('DELETE FROM invitations WHERE expires<=? OR consumed IS NOT NULL OR revoked IS NOT NULL', (now,))
            if db.execute('SELECT COUNT(*) FROM invitations').fetchone()[0] >= 16:
                raise AuthError('invitation_limit')
            if db.execute('SELECT 1 FROM invitations WHERE email=?', (email,)).fetchone():
                raise AuthError('invitation_exists')
            self._consume_totp(db, actor, code, now)
            db.execute('INSERT INTO invitations VALUES (?,?,?,?,?,?,?,?,NULL,NULL)',
                       (identifier, self._invite_hash(token), actor.user_id, actor.revision, email, subject, purpose, expires))
            db.commit()
        return {'id': identifier, 'invite': token, 'email': email, 'expiresAt': expires}


    def revoke_invitation(self, actor, identifier, code, now=None):
        now = _now(now)
        self._reserve_attempt(actor.username, now)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_current(db, actor, owner=True)
            if not db.execute('SELECT 1 FROM invitations WHERE id=?', (identifier,)).fetchone():
                raise AuthError('invitation_invalid')
            self._consume_totp(db, actor, code, now)
            db.execute('UPDATE invitations SET revoked=? WHERE id=?', (now, identifier))
            db.commit()


    def revoke_guest(self, actor, user_id, code, now=None):
        now = _now(now)
        self._reserve_attempt(actor.username, now)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_current(db, actor, owner=True)
            row = db.execute("SELECT * FROM users WHERE id=? AND role='guest'", (user_id,)).fetchone()
            if row is None or user_id == actor.user_id:
                raise AuthError('forbidden')
            self._consume_totp(db, actor, code, now)
            db.execute('UPDATE users SET enabled=0,revision=revision+1 WHERE id=? AND enabled=1', (user_id,))
            db.execute('UPDATE invitations SET revoked=? WHERE subject=? OR email=?', (now, row['subject'], row['email']))
            result = self._principal(db.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone())
            db.commit()
            return result


    def account_metadata(self, actor):
        with self._db() as db:
            self._require_current(db, actor, owner=True)
            users = [{'userId': r['id'], 'username': r['username'], 'email': r['email'], 'subject': r['subject'],
                      'role': r['role'], 'enabled': bool(r['enabled']), 'revision': r['revision']}
                     for r in db.execute('SELECT id,username,email,subject,role,enabled,revision FROM users ORDER BY id')]
            invitations = [{'id': r['id'], 'email': r['email'], 'subject': r['subject'], 'purpose': r['purpose'],
                            'expiresAt': r['expires'], 'revoked': r['revoked'] is not None, 'consumed': r['consumed'] is not None}
                           for r in db.execute('SELECT id,email,subject,purpose,expires,revoked,consumed FROM invitations')]
            return {'users': users, 'invitations': invitations}

    def authenticate_email(self, email, password, code, now=None):
        now = _now(now)
        valid = True
        try:
            email, password = _email(email), _kvm_password(password)
        except AuthError:
            email, password, valid = '<invalid-email>', b'', False
        row = self._reserve_attempt(email, now)
        known = row is not None and row['auth_kind'] == 'kvm'
        salt = row['password_salt'] if known else self._dummy_salt
        expected = row['password_hash'] if known else self._dummy_hash
        correct = hmac.compare_digest(_derive(password, salt, self.policy), expected)
        if not (valid and known and correct and row['enabled']):
            raise AuthError('invalid_credentials')
        counter = _match_counter(row['totp_secret'], code, now)
        if counter is None:
            raise AuthError('invalid_credentials')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute('''UPDATE users SET last_counter=? WHERE id=? AND enabled=1
                AND revision=? AND last_counter<?''', (counter,row['id'],row['revision'],counter)).rowcount
            if changed != 1:
                raise AuthError('invalid_credentials')
            db.commit()
        return self._principal(row)

    def _mail_binding(self, binding):
        if not isinstance(binding,str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,128}',binding):
            raise AuthError('invalid_challenge')
        return hmac.digest(self._mail_key,b'wss-binding\0'+binding.encode(),'sha256')

    def _mail_digest(self, identifier, binding_hash, code):
        return hmac.digest(self._mail_key,b'mail-code\0'+identifier.encode()+b'\0'+binding_hash+b'\0'+code.encode(),'sha256')

    def _reserve_mail_delivery(self,email,now):
        bucket=hmac.digest(self._mail_key,email.encode(),'sha256')[0]
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            updates=[]
            retry=0.0
            for scope,capacity in (('mail:global',20),(f'mail:email:{bucket}',5)):
                row=db.execute('SELECT tokens,updated FROM rate_limits WHERE scope=?',(scope,)).fetchone()
                at=max(now,row['updated']) if row else now
                tokens=min(float(capacity),row['tokens']+(at-row['updated'])*capacity/3600) if row else float(capacity)
                retry=max(retry,(1-tokens)*3600/capacity)
                updates.append((scope,tokens-1,at))
            if retry>0:
                raise AuthError('rate_limited',retry)
            db.executemany('INSERT OR REPLACE INTO rate_limits VALUES (?,?,?)',updates)
            db.commit()

    def start_mail(self,email,password,mode,purpose,binding,invitation=None,now=None,*,reset_code=None):
        """Prepare one socket-owned proof. Returns challenge and delivery-only code.

        No account, password reset or TOTP replacement happens at this stage.
        The code is never persisted in plaintext and is never returned to a browser.
        """
        now=_now(now)
        email=_email(email)
        binding_hash=self._mail_binding(binding)
        if purpose not in ('owner_enroll','guest_enroll','owner_recover','guest_recover','password_reset'):
            raise AuthError('forbidden')
        expected_mode='signup' if purpose.endswith('_enroll') else 'reset' if purpose=='password_reset' else 'existing'
        if mode!=expected_mode:
            raise AuthError('forbidden')
        self._reserve_attempt(email,now)
        actor=identity=salt=password_hash=password_tag=None
        invitation_hash=self._invite_hash(invitation) if invitation is not None else None
        candidate=_kvm_password(password,fresh=True) if mode=='signup' else _kvm_password(password) if mode=='existing' else None
        try:
            with self._db() as db:
                row=db.execute("SELECT * FROM users WHERE email=? AND auth_kind='kvm'",(email,)).fetchone()
                if purpose=='owner_enroll' and db.execute("SELECT 1 FROM users WHERE role='owner'").fetchone():
                    raise AuthError('owner_setup_closed')
                if mode=='signup':
                    if row is not None:
                        raise AuthError('account_exists')
                    self._unique_password(db,candidate)
                    identity=LocalIdentity(str(uuid.uuid4()),email)
                elif mode=='existing':
                    salt_check=row['password_salt'] if row else self._dummy_salt
                    expected=row['password_hash'] if row else self._dummy_hash
                    correct=hmac.compare_digest(_derive(candidate,salt_check,self.policy),expected)
                    if not (row and row['enabled'] and correct and row['role']==purpose.split('_')[0]):
                        raise AuthError('invalid_credentials')
                    actor=self._principal(row)
                    identity=LocalIdentity(actor.subject,email)
                elif mode=='reset':
                    # Use the same one-time counter as login, before any mail is queued.
                    if not row or not row['enabled']:
                        raise AuthError('invalid_credentials')
                    actor=self._principal(row)
                    db.execute('BEGIN IMMEDIATE')
                    self._consume_totp(db,actor,reset_code,now)
                    db.commit()
                    identity=LocalIdentity(actor.subject,email)
                if purpose.startswith('guest_'):
                    invite=self._valid_invitation(db,invitation_hash,now,identity)
                    if invite['purpose']!=('recover' if purpose.endswith('_recover') else 'enroll'):
                        raise AuthError('invitation_invalid')
            if mode=='signup':
                salt=secrets.token_bytes(16)
                password_hash=_derive(candidate,salt,self.policy)
                password_tag=self._password_tag(candidate)
        finally:
            candidate=password=None
        # A local quota protects the send-only relay. Buckets have bounded cardinality.
        if identity is not None:
            self._reserve_mail_delivery(email,now)
        challenge=MailChallenge(str(uuid.uuid4()),email,purpose,now+600)
        code=f'{secrets.randbelow(1000000):06d}'
        pending=_MailPending(challenge,binding_hash,identity,actor,salt,password_hash,password_tag,invitation_hash)
        with self._pending_lock:
            self._prune_pending(now)
            if len(self._mail_pending)>=8:
                raise AuthError('rate_limited')
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('DELETE FROM mail_challenges WHERE expires<=? OR consumed IS NOT NULL OR cancelled IS NOT NULL',(now,))
                if db.execute('SELECT COUNT(*) FROM mail_challenges').fetchone()[0]>=32:
                    raise AuthError('rate_limited')
                db.execute('INSERT INTO mail_challenges(id,binding_hash,email,purpose,code_hash,expires) VALUES (?,?,?,?,?,?)',
                    (challenge.challenge_id,binding_hash,email,purpose,self._mail_digest(challenge.challenge_id,binding_hash,code),challenge.expires_at))
                db.commit()
            self._mail_pending[challenge.challenge_id]=pending
        # Reset requests do not enumerate account membership through the protocol.
        return challenge, code if identity is not None else None

    def recovery_identity(self,challenge,binding):
        """Only an already verified account may request a local recovery decision."""
        with self._pending_lock:
            pending=self._mail_pending.get(challenge.challenge_id)
            if (not pending or pending.challenge is not challenge or pending.proof is not None
                    or not pending.actor or not pending.identity or challenge.expires_at<=time.time()
                    or challenge.purpose not in ('owner_recover','guest_recover','password_reset')
                    or not hmac.compare_digest(pending.binding_hash,self._mail_binding(binding))):
                raise AuthError('setup_expired')
            with self._db() as db:
                self._require_current(db,pending.actor)
                if challenge.purpose=='guest_recover':
                    self._valid_invitation(db,pending.invitation_hash,time.time(),pending.identity)
            return pending.identity

    def confirm_mail(self,challenge,binding,code,now=None):
        with self._pending_lock:
            now=_now(now)
            if not isinstance(challenge,MailChallenge):
                raise AuthError('setup_expired')
            pending=self._mail_pending.get(challenge.challenge_id)
            if pending is None or pending.challenge is not challenge or pending.proof is not None:
                raise AuthError('setup_expired')
            if not hmac.compare_digest(pending.binding_hash,self._mail_binding(binding)):
                raise AuthError('invalid_challenge')
            self._reserve_attempt(challenge.email,now)
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT * FROM mail_challenges WHERE id=?',(challenge.challenge_id,)).fetchone()
                if row is None or row['cancelled'] is not None or row['consumed'] is not None:
                    raise AuthError('setup_expired')
                if row['expires']<=now:
                    self._mail_pending.pop(challenge.challenge_id,None)
                    raise AuthError('code_expired')
                if row['attempts']>=5:
                    raise AuthError('code_attempts')
                correct=isinstance(code,str) and CODE.fullmatch(code) is not None and hmac.compare_digest(
                    row['code_hash'],self._mail_digest(challenge.challenge_id,pending.binding_hash,code))
                if not correct:
                    db.execute('UPDATE mail_challenges SET attempts=attempts+1 WHERE id=?',(challenge.challenge_id,))
                    db.commit()
                    raise AuthError('code_attempts' if row['attempts']+1>=5 else 'invalid_code')
                if pending.identity is None:
                    raise AuthError('invalid_credentials')
                if pending.actor:
                    self._require_current(db,pending.actor)
                if challenge.purpose.startswith('guest_'):
                    self._valid_invitation(db,pending.invitation_hash,now,pending.identity)
                if challenge.purpose=='owner_enroll' and db.execute("SELECT 1 FROM users WHERE role='owner'").fetchone():
                    raise AuthError('owner_setup_closed')
                db.execute('UPDATE mail_challenges SET consumed=? WHERE id=?',(now,challenge.challenge_id))
                db.commit()
            proof=MailProof(challenge.challenge_id,pending.identity,challenge.purpose,challenge.expires_at)
            self._mail_pending[challenge.challenge_id]=replace(pending,proof=proof)
            return proof

    def cancel_mail(self,challenge):
        with self._pending_lock:
            pending=self._mail_pending.get(challenge.challenge_id) if isinstance(challenge,MailChallenge) else None
            if pending is None or pending.challenge is not challenge:
                return
            self._mail_pending.pop(challenge.challenge_id,None)
            if pending.enrollment_id:
                self._pending.pop(pending.enrollment_id,None)
            with self._db() as db:
                db.execute('UPDATE mail_challenges SET cancelled=? WHERE id=?',(_now(),challenge.challenge_id))

    def _mail_proof(self,proof,now):
        pending=self._mail_pending.get(proof.challenge_id) if isinstance(proof,MailProof) else None
        if pending is None or pending.proof is not proof or proof.expires_at<=now:
            raise AuthError('setup_expired')
        return pending

    def begin_local_enrollment(self,proof,now=None):
        """Gateway-only: owner proof must have its exact physical approval first."""
        with self._pending_lock:
            now=_now(now)
            pending=self._mail_proof(proof,now)
            if proof.purpose=='password_reset' or pending.enrollment_id is not None:
                raise AuthError('setup_expired')
            with self._db() as db:
                if pending.actor:
                    self._require_current(db,pending.actor)
                if proof.purpose=='owner_enroll' and db.execute("SELECT 1 FROM users WHERE role='owner'").fetchone():
                    raise AuthError('owner_setup_closed')
                if proof.purpose.startswith('guest_'):
                    self._valid_invitation(db,pending.invitation_hash,now,proof.identity)
            self._prune_pending(now)
            if len(self._pending)>=8:
                raise AuthError('rate_limited')
            enrollment=Enrollment(secrets.token_urlsafe(24),proof.identity.email,generate_totp_secret(),min(now+300,proof.expires_at))
            self._pending[enrollment.enrollment_id]=_Pending(enrollment,None,pending.salt or b'',pending.password_hash or b'',
                                                           kind='kvm',actor=pending.actor,proof=proof)
            self._mail_pending[proof.challenge_id]=replace(pending,enrollment_id=enrollment.enrollment_id)
            return enrollment

    def confirm_local_enrollment(self,enrollment,code,now=None):
        with self._pending_lock:
            now=_now(now)
            self._prune_pending(now)
            queued=self._pending.get(enrollment.enrollment_id) if isinstance(enrollment,Enrollment) else None
            if queued is None or queued.enrollment is not enrollment or queued.kind!='kvm':
                raise AuthError('setup_expired')
            proof=queued.proof
            pending=self._mail_proof(proof,now)
            if pending.enrollment_id!=enrollment.enrollment_id:
                raise AuthError('setup_expired')
            self._reserve_attempt(proof.identity.email,now)
            secret=_secret(enrollment.secret)
            counter=_match_counter(secret,code,now)
            if counter is None:
                raise AuthError('invalid_code')
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                if proof.purpose=='owner_enroll' and db.execute("SELECT 1 FROM users WHERE role='owner'").fetchone():
                    raise AuthError('owner_setup_closed')
                if proof.purpose.startswith('guest_'):
                    invite=self._valid_invitation(db,pending.invitation_hash,now,proof.identity)
                    db.execute('UPDATE invitations SET consumed=?,subject=? WHERE id=?',(now,proof.identity.subject,invite['id']))
                if proof.purpose.endswith('_recover'):
                    self._require_current(db,pending.actor)
                    db.execute('UPDATE users SET totp_secret=?,last_counter=?,revision=revision+1 WHERE id=?',
                               (secret,counter,pending.actor.user_id))
                    user_id=pending.actor.user_id
                else:
                    if db.execute('SELECT COUNT(*) FROM users').fetchone()[0]>=self.max_users:
                        raise AuthError('account_limit')
                    if db.execute('SELECT 1 FROM users WHERE email=? OR subject=?',(proof.identity.email,proof.identity.subject)).fetchone():
                        raise AuthError('account_exists')
                    if db.execute('SELECT 1 FROM users WHERE password_tag=?',(pending.password_tag,)).fetchone():
                        raise AuthError('credential_reuse')
                    user_id=db.execute('''INSERT INTO users(username,password_salt,password_hash,totp_secret,role,
                        last_counter,subject,email,password_tag,auth_kind) VALUES (?,?,?,?,?,?,?,?,?,'kvm')''',
                        (proof.identity.email,pending.salt,pending.password_hash,secret,
                         'owner' if proof.purpose=='owner_enroll' else 'guest',counter,
                         proof.identity.subject,proof.identity.email,pending.password_tag)).lastrowid
                principal=self._principal(db.execute('SELECT * FROM users WHERE id=?',(user_id,)).fetchone())
                db.commit()
            self._pending.pop(enrollment.enrollment_id,None)
            self._mail_pending.pop(proof.challenge_id,None)
            return principal

    def reset_local_password(self,proof,new_password,now=None):
        now=_now(now)
        password=_kvm_password(new_password,fresh=True)
        salt=secrets.token_bytes(16)
        hashed=_derive(password,salt,self.policy)
        with self._pending_lock:
            pending=self._mail_proof(proof,now)
            if proof.purpose!='password_reset' or pending.actor is None:
                raise AuthError('forbidden')
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                self._require_current(db,pending.actor)
                self._unique_password(db,password,exclude_id=pending.actor.user_id)
                db.execute('UPDATE users SET password_salt=?,password_hash=?,password_tag=?,revision=revision+1 WHERE id=?',
                           (salt,hashed,self._password_tag(password),pending.actor.user_id))
                result=self._principal(db.execute('SELECT * FROM users WHERE id=?',(pending.actor.user_id,)).fetchone())
                db.commit()
            password=b''
            self._mail_pending.pop(proof.challenge_id,None)
            return result
