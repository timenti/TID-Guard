"""Local PC unlock engine for TID Guard V5.

The MCP request contains only a local profile id.  The credential card is
opened by the KVM-side power broker, the account name is checked against the
fresh login screen, and HID input is emitted locally.  No password is accepted
by the MCP schema, written to a journal, or returned in a result.
"""

from contextlib import contextmanager, ExitStack
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import threading
import time

from pc_access_v5 import Refuse, decode_fresh, require
from pc_screen_v5 import quiet_dark, clock_shape, confirm_clock, clock_slot
from pc_console_v5 import observe
from pc_panel_v5 import controls, label_crop, empty_panel, compare_empty, steady


CARD_ROOT = Path(os.environ.get("TID_PC_V5_CARD_ROOT", "/var/lib/tid-local-panel"))
CARD_MAGIC = b"TID-PC-ACCESS-CARD-V5\0"
CARD_LIMIT = 32768
HOST_ID = re.compile(r"[a-f0-9]{32}\Z")
PROFILE_ID = re.compile(r"(?:default|[a-f0-9]{32})\Z")
STATE_NAME = ".pc-unlock-v5-state.json"
_STATE_LOCK = threading.RLock()
CONTROL_ROOT = Path('/var/lib/timenti-kvm-control/pc-unlock-v5')
_SESSION_KEY = secrets.token_bytes(32)


def _uid():
    return os.geteuid() if hasattr(os, "geteuid") else None


def _owner_uid():
    uid = _uid()
    if uid == 0:
        try:
            import pwd
            return pwd.getpwnam("timenti-mcp").pw_uid
        except (ImportError, KeyError):
            return uid
    return uid


def _secure_dir(path, *, owner=None):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != (_owner_uid() if owner is None else owner)
                or info.st_mode & 0o077):
            raise ValueError("Local credential store is not private")
    return path


def _secure_file(path, maximum, *, owner=None):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > maximum):
            raise ValueError("Local credential store is invalid")
        if os.name == "posix" and (info.st_uid != (_owner_uid() if owner is None else owner) or info.st_mode & 0o077):
            raise ValueError("Local credential store is not private")
        return os.read(fd, maximum + 1)
    finally:
        os.close(fd)


def _device_key(root):
    _secure_dir(root)
    path = root / ".v5-device-key"
    raw = _secure_file(path, 64)
    if raw is None:
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if _uid() == 0:
                os.fchown(fd, _owner_uid(), -1)
            os.write(fd, key)
            os.fsync(fd)
        finally:
            os.close(fd)
        raw = key
    if len(raw) != 32:
        raise ValueError("Local device key is invalid")
    return raw


class CardVault:
    """One host's local, owner-only AES-GCM credential card set."""

    def __init__(self, host_id, root=CARD_ROOT):
        if not isinstance(host_id, str) or not HOST_ID.fullmatch(host_id):
            raise ValueError("Invalid local PC profile")
        self.root = _secure_dir(Path(root))
        self.host_id = host_id
        self.path = self.root / (host_id + ".v5.cards")
        self.context = CARD_MAGIC + host_id.encode("ascii")
        self.raw = _secure_file(self.path, CARD_LIMIT)
        self.key = None
        self.rows = []
        self.opened = False

    @staticmethod
    def validate(rows):
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("At most eight local PC accounts are supported")
        names = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"login", "password"}:
                raise ValueError("Invalid local PC account card")
            for value in row.values():
                if (not isinstance(value, str) or not value.isprintable()
                        or not 1 <= len(value) <= 128):
                    raise ValueError("Invalid local PC account card")
            name = row["login"].strip().casefold()
            if not name or name in names:
                raise ValueError("Duplicate local PC account")
            names.add(name)

    def open(self):
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self.close()
        if self.raw is not None and _secure_file(self.root / ".v5-device-key",64) is None:
            raise ValueError("Missing card key")
        self.key = _device_key(self.root)
        if self.raw is None:
            self.rows = []
            self.opened = True
            return
        if not self.raw.startswith(CARD_MAGIC) or len(self.raw) < len(CARD_MAGIC) + 12:
            raise ValueError("Local credential card is invalid")
        nonce_start = len(CARD_MAGIC)
        nonce = self.raw[nonce_start:nonce_start + 12]
        encrypted = self.raw[nonce_start + 12:]
        try:
            rows = json.loads(AESGCM(self.key).decrypt(nonce, encrypted, self.context))
        except (InvalidTag, ValueError, UnicodeError, TypeError):
            raise ValueError("Local credential card could not be opened") from None
        self.validate(rows)
        self.rows = list(rows)
        self.opened = True

    def save(self, rows):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not self.opened or self.key is None or _secure_file(self.path, CARD_LIMIT) != self.raw:
            raise ValueError("Local credential card changed or is closed")
        self.validate(rows)
        nonce = secrets.token_bytes(12)
        plain = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        blob = CARD_MAGIC + nonce + AESGCM(self.key).encrypt(nonce, plain, self.context)
        if len(blob) > CARD_LIMIT:
            raise ValueError("Local credential card is too large")
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".v5-card-")
        try:
            os.fchmod(fd, 0o600)
            if _uid() == 0:
                os.fchown(fd, _owner_uid(), -1)
            with os.fdopen(fd, "wb") as stream:
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            directory = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)
        self.raw = blob
        self.rows = list(rows)

    def find(self, login):
        if not self.opened:
            raise ValueError("Local credential card is closed")
        wanted = _account_key(login)
        matches = [row for row in self.rows if _account_key(row["login"]) == wanted]
        if len(matches) != 1:
            raise ValueError("Account card was not found")
        return dict(matches[0])

    def public_rows(self):
        return [{"login": row["login"]} for row in self.rows]

    def close(self):
        self.key = None
        self.rows = []
        self.opened = False


def _account_key(value):
    return re.sub(r"\s+", " ", value.strip()).casefold()


def available_profiles(root=CARD_ROOT):
    root = _secure_dir(Path(root))
    result = []
    for path in root.glob("*.v5.cards"):
        host_id = path.name.removesuffix(".v5.cards")
        if path.is_symlink() or not HOST_ID.fullmatch(host_id):
            raise ValueError("Unexpected local credential card")
        _secure_file(path, CARD_LIMIT)
        result.append(host_id)
    return sorted(result)


def resolve_profile(profile_id="default", root=CARD_ROOT):
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
        raise ValueError("Invalid local PC profile")
    profiles = available_profiles(root)
    if profile_id != "default":
        if profile_id not in profiles:
            raise ValueError("Local PC profile is not configured")
        return profile_id
    if len(profiles) != 1:
        if not profiles:
            raise ValueError("No local PC unlock card is configured")
        raise ValueError("Several local PCs are configured; supply profile_id")
    return profiles[0]


@contextmanager
def _label_process():
    """One reader per image. Load the model while the display changes.

    The process has an empty input pipe until all panel checks succeed.
    No reader or label survives the request, even on an early rejection.
    """
    drop = dict(user=65534, group=65534, extra_groups=()) if _uid() == 0 else {}
    try:
        child = subprocess.Popen(
            ["/usr/bin/tesseract", "stdin", "stdout", "--psm", "7"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={"OMP_THREAD_LIMIT": "1"}, cwd="/", close_fds=True, **drop)
    except (OSError, subprocess.SubprocessError):
        raise Refuse("account_unreadable") from None
    with child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def _ocr(part, *, reader=None):
    """Read only the account label crop. Password fields are never OCR'd."""
    from PIL import ImageOps
    import io

    image = ImageOps.autocontrast(part.convert("L"))
    scale = max(2, min(5, 1200 // max(1, image.width)))
    image = image.resize((image.width * scale, image.height * scale))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    try:
        with ExitStack() as stack:
            if reader is None:
                reader = stack.enter_context(_label_process())
            output, _ = reader.communicate(stream.getvalue(), timeout=1.6)
            if reader.returncode != 0:
                return ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return re.sub(r"\s+", " ", output.decode("utf-8", "ignore").strip())


def read_account(image, allowed=None):
    _, parts = controls(image)
    return _read_label(parts["label"], allowed)


def _read_label(label, allowed=None, *, reader=None):
    value = _ocr(label_crop(label), reader=reader)
    require(value and value.isprintable(), "account_unreadable")
    if allowed is not None:
        matches = [item for item in allowed if _account_key(value) == _account_key(item)]
        require(len(matches) == 1, "account_ambiguous" if matches else "account_mismatch")
        return matches[0]
    return value


def _digest(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _identity(console):
    require(isinstance(console, dict) and console.get("verified") is True
            and console.get("agent_online") is True
            and console.get("console_source") == "paired_observer", "console_state_unverified")
    identity = (console.get("target_id"), console.get("console_account_sid"),
                console.get("console_session_id"))
    require(all(identity), "console_account_unconfirmed")
    return identity


def _binding_key(root, profile, console):
    target, account, _ = _identity(console)
    require(isinstance(profile, str) and HOST_ID.fullmatch(profile), "profile_required")
    directory = _journal_dir(root)
    return directory / ("binding-" + _digest(profile, target, account) + ".json")


def _card_revision(root, profile):
    blob = _secure_file(Path(root)/(profile + ".v5.cards"), CARD_LIMIT)
    require(blob and blob.startswith(CARD_MAGIC), "v5_card_missing")
    return hashlib.sha256(blob).hexdigest()


def _require_binding(root, profile, console):
    path = _binding_key(root, profile, console)
    data = _secure_file(path, 32768, owner=_uid())
    require(data, "profile_binding_required")
    try:
        binding = json.loads(data)
        require(type(binding) is dict and binding.get("version") == 1
                and binding.get("identity") == path.stem
                and type(binding.get("controls")) is dict
                and set(binding["controls"]) == {"label", "prompt", "input", "recovery"}
                and type(binding.get("geometry")) is list and len(binding["geometry"]) == 5
                and all(type(x) is int for x in binding["geometry"])
                and type(binding.get("account")) is str, "profile_binding_invalid")
        require(binding.get("revision") == _card_revision(root, profile), "profile_card_changed")
        return binding
    except (TypeError, UnicodeError, json.JSONDecodeError):
        raise Refuse("profile_binding_invalid") from None


KEYS = {
    **{chr(ord("a") + i): (0, 0x04 + i) for i in range(26)},
    "1": (0, 0x1e), "2": (0, 0x1f), "3": (0, 0x20), "4": (0, 0x21),
    "5": (0, 0x22), "6": (0, 0x23), "7": (0, 0x24), "8": (0x00, 0x25),
    "9": (0, 0x26), "0": (0, 0x27), " ": (0, 0x2c), "\n": (0, 0x28),
    "-": (0, 0x2d), "=": (0, 0x2e), "[": (0, 0x2f), "]": (0, 0x30),
    "\\": (0, 0x31), ";": (0, 0x33), "'": (0, 0x34), "`": (0, 0x35),
    ",": (0, 0x36), ".": (0, 0x37), "/": (0, 0x38),
}
SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6",
    "&": "7", "*": "8", "(": "9", ")": "0", "_": "-", "+": "=",
    "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "~": "`",
    "<": ",", ">": ".", "?": "/",
}


def _key_report(char):
    if char in KEYS:
        modifier, code = KEYS[char]
        return modifier, code
    if char.casefold() in KEYS and char.isupper():
        _modifier, code = KEYS[char.casefold()]
        return 0x02, code
    if char in SHIFTED:
        _modifier, code = KEYS[SHIFTED[char]]
        return 0x02, code
    raise ValueError("Password contains an unsupported keyboard character")


def _hid_keyboard_text(value, *, submit=False):
    import nanokvm_hid

    require(callable(getattr(nanokvm_hid, "neutral", None)), "hid_release_unavailable")
    reports = [_key_report(char) for char in value]
    stamp_space = not submit and value == " "
    sent = None
    if submit:
        reports.append((0, 0x28))
    with nanokvm_hid.LOCK, nanokvm_hid.endpoint(0, 8, b"\x05\x01\x09\x06\xa1\x01") as fd:
        try:
            for modifier, code in reports:
                nanokvm_hid.report(fd, bytes((modifier, 0, code, 0, 0, 0, 0, 0)))
                if stamp_space:
                    sent = time.monotonic_ns()
                time.sleep(0.018)
                nanokvm_hid.neutral(fd, 8)
                time.sleep(0.018)
        finally:
            nanokvm_hid.neutral(fd, 8)
    return sent


def _hid_wake():
    import nanokvm_hid

    require(callable(getattr(nanokvm_hid, "neutral", None)), "hid_release_unavailable")
    with nanokvm_hid.LOCK, nanokvm_hid.mouse() as fd:
        try:
            for dx, dy in ((4, 0), (-4, 0)):
                nanokvm_hid.report(fd, bytes((0, dx & 0xff, dy & 0xff, 0)))
                time.sleep(0.05)
        finally:
            nanokvm_hid.neutral(fd, 4)


def _capture_sample(capture):
    started = time.monotonic()
    result = capture()
    received = time.monotonic()
    return decode_fresh(result, started, received, time.time())


class Engine:
    """Single-use, fail-closed local unlock transaction."""

    def __init__(self, profile_id, status, capture, *, root=CARD_ROOT,
                 wake=_hid_wake, space=lambda: _hid_keyboard_text(" "),
                 type_password=lambda value: _hid_keyboard_text(value, submit=True),
                 clock=time.monotonic, delay=time.sleep):
        self.profile_id = profile_id
        self.status = status
        self.capture = capture
        self.root = root
        self.wake = wake
        self.space = space
        self.type_password = type_password
        self.clock = clock
        self.delay = delay
        self.seen = set()
        self.previous = self.identity = self.mode = self.binding = None
        self.input_started = False
        self.stage = "state"
        self.started = clock()
        self.woke = False
        self.dismissed = False
        self.phase_ms = {}
        self.space_ns = None

    def frame(self):
        sample = _capture_sample(self.capture)
        require(sample.frame not in self.seen, "replayed_frame")
        if self.previous is not None:
            stream, serial, stamp, size = self.previous
            require(sample.stream == stream and sample.serial > serial
                    and sample.captured > stamp and sample.image.size == size, "stream_changed")
        self.previous = (sample.stream, sample.serial, sample.captured, sample.image.size)
        self.seen.add(sample.frame)
        require(self.clock() - self.started < 9 and len(self.seen) <= 48, "unlock_timeout")
        return sample.image

    def locked_state(self):
        state = self.status()
        identity = _identity(state)
        if self.identity is None:
            self.identity = identity
            self.mode = state.get("console_state")
        require(identity == self.identity, "console_identity_changed")
        if state.get("console_state") == "unlocked":
            return state, True
        require(state.get("console_state") in ("locked","logon")
                and state["console_state"] == self.mode, "console_state_not_unlockable")
        return state, False

    def before_input(self):
        current, already = self.locked_state()
        require(not already, "console_changed")
        require(self.binding == _require_binding(self.root, self.profile_id, current),
                "profile_binding_changed")
        require(self.clock() - self.started < 9 and 0 <= self.clock()-self.previous[2] < .75,
                "late_action")

    def check_panel(self, image):
        pos, parts = controls(image)
        require(list(image.size + pos) == self.binding["geometry"], "field_moved")
        compare_empty(self.binding["controls"], empty_panel(parts,self.binding["controls"]))
        return parts["label"]

    def _checked_label(self, image, resources):
        transition_start = reader = None
        if clock_shape(image):
            self.stage = "clock"
            recognition = self.clock()
            _, expected = confirm_clock(image)
            self.phase_ms["clockOcrMs"] = round((self.clock()-recognition)*1000)
            reader = resources.enter_context(_label_process())
            # Refresh after the slower OCR pass, never act on the old frame.
            image = self.frame()
            require(clock_shape(image) == expected, "clock_changed")
            self.before_input()
            self.stage = "space"
            self.space_ns = self.space()
            self.dismissed = True
            self.stage = "transition"
            transition_start = self.clock()
            deadline = transition_start + 2.5
            while True:
                self.delay(.1)
                image = self.frame()
                try:
                    label = self.check_panel(image)
                    break
                except Refuse:
                    if self.clock() >= deadline:
                        raise
        else:
            self.stage = "panel"
            label = steady(self.check_panel, image, self.frame, self.clock, self.delay,
                           return_checked=True)
        self.stage = "panel"
        # Only the label of the exact frame that passed check_panel. No
        # cross-frame cache. Both subsequent independent checks remain live.
        panel_ready = self.clock()
        if transition_start is not None:
            self.phase_ms["spaceToPanelMs"] = round((panel_ready-transition_start)*1000)
        account = _read_label(label, reader=reader)
        label_done = self.clock()
        self.phase_ms["labelMs"] = round((label_done-panel_ready)*1000)
        return account, transition_start, label_done

    def run(self):
        profile = self.profile_id = resolve_profile(self.profile_id, self.root)
        current, already = self.locked_state()
        self.binding = _require_binding(self.root, profile, current)
        if already:
            return {"state": "already_unlocked", "code": "already_unlocked",
                    "profile_id": profile, "account_matched": False}
        self.stage = "screen"
        image = self.frame()
        if quiet_dark(image):
            self.delay(.08)
            image = self.frame()
            if quiet_dark(image):
                self.before_input()
                self.stage = "wake"
                self.wake()
                self.woke = True
                deadline = self.clock() + 4.5
                while quiet_dark(image) and self.clock() < deadline:
                    self.delay(.12)
                    image = self.frame()
                require(not quiet_dark(image), "display_still_dark")
        with ExitStack() as resources:
            account, transition_start, label_done = self._checked_label(image, resources)
        require(_digest(_account_key(account)) == self.binding["account"], "account_mismatch")
        # No card decryption on status, wake, OCR failure or a session change.
        steady(self.check_panel, self.frame(), self.frame, self.clock, self.delay)
        self.before_input()
        self.stage = "card"
        vault = CardVault(profile, self.root)
        try:
            require(vault.raw and hashlib.sha256(vault.raw).hexdigest() == self.binding["revision"],
                    "profile_card_changed")
            vault.open()
            card = vault.find(account)
            for char in card["password"]:
                _key_report(char)
            steady(self.check_panel, self.frame(), self.frame, self.clock, self.delay)
            self.before_input()
            # Stop the phase clock BEFORE input. Never time individual keys.
            ready = self.clock()
            self.phase_ms["recheckMs"] = round((ready-label_done)*1000)
            if transition_start is not None:
                self.phase_ms["spaceToReadyMs"] = round((ready-transition_start)*1000)
            self.stage = "input"
            self.input_started = True
            self.type_password(card["password"])
        finally:
            vault.close()
        self.stage = "readback"
        deadline = min(self.started+13, self.clock()+5)
        while self.clock() < deadline:
            status, done = self.locked_state()
            if done:
                return {"state": "unlocked", "code": "verified_unlocked",
                        "profile_id": profile, "account_matched": True,
                        "woke_display": self.woke, "dismissed_clock": self.dismissed}
            self.delay(.12)
        raise Refuse("login_not_confirmed")


def _native_capture():
    import nanokvm_observer_capture
    try:
        return nanokvm_observer_capture.capture({"quality": 82, "timeoutMs": 800})
    except ValueError as exc:
        code = str(exc)
        if re.fullmatch(r"observer_capture_[a-z_]{1,42}",code):
            raise Refuse(code) from None
        raise Refuse("capture_failed") from None


def _boot_id():
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        value = "unknown"
    return value if re.fullmatch(r"[a-f0-9-]{36}|unknown", value) else "unknown"


def _new_state():
    return {"instance": secrets.token_hex(16), "next_sequence": 1,
            "active": None, "last": None}


def _validate_state(value):
    if (not isinstance(value, dict) or set(value) != {"instance", "next_sequence", "active", "last"}
            or not isinstance(value.get("instance"), str) or not re.fullmatch(r"[a-f0-9]{32}", value["instance"])
            or type(value.get("next_sequence")) is not int or not 1 <= value["next_sequence"] < (1 << 64)):
        raise ValueError("Local V5 unlock state is invalid")
    for key in ("active", "last"):
        row = value[key]
        if row is None:
            continue
        if (not isinstance(row, dict) or type(row.get("sequence")) is not int
                or not 1 <= row["sequence"] < (1 << 64)
                or not isinstance(row.get("profile_id"), str)
                or not PROFILE_ID.fullmatch(row["profile_id"])
                or row.get("state") not in ("running", "succeeded", "already_unlocked", "blocked", "failed", "uncertain")
                or not isinstance(row.get("code"), str)
                or type(row.get("started_at")) is not int):
            raise ValueError("Local V5 unlock state is invalid")
    if value["active"] is not None and (type(value["active"].get("pid")) is not int
            or not isinstance(value["active"].get("boot_id"), str)):
        raise ValueError("Local V5 unlock state is invalid")
    return value


def _journal_dir(root):
    # The power broker's unit has ProtectSystem=strict. Its existing private
    # state location is writable. The touchscreen card store stays read-only.
    path = CONTROL_ROOT if Path(root) == CARD_ROOT else Path(root)
    return _secure_dir(path, owner=_uid())


def _read_state(root):
    directory = _journal_dir(root)
    raw = _secure_file(directory / STATE_NAME, 8192, owner=_uid())
    if raw is None:
        value = _new_state()
        _write_state(directory, value)
        return value
    try:
        return _validate_state(json.loads(raw))
    except (ValueError, UnicodeError, TypeError):
        raise ValueError("Local V5 unlock state is invalid") from None


def _write_state(root, value):
    directory = _journal_dir(root)
    _validate_state(value)
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    temporary = directory / (STATE_NAME + ".tmp-" + secrets.token_hex(8))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, directory / STATE_NAME)
    if os.name == "posix":
        dirfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)


def _public_result(state, row):
    if row is None:
        return None
    keys = ("sequence", "profile_id", "state", "code", "started_at", "completed_at",
            "attempt_reserved", "cleanup_complete", "account_matched", "woke_display", "dismissed_clock")
    out = {key: row[key] for key in keys if key in row}
    out["verified"] = (row["state"], row["code"]) in {
        ("succeeded", "verified_unlocked"), ("already_unlocked", "already_unlocked")}
    return out


def _settle_stale(root, state):
    active = state.get("active")
    if active is not None and (active.get("pid") != os.getpid() or active.get("boot_id") != _boot_id()):
        last = {key: value for key, value in active.items() if key not in ("pid", "boot_id")}
        last.update(state="uncertain", code="attempt_outcome_uncertain", completed_at=int(time.time()),
                    attempt_reserved=True, cleanup_complete=False)
        state["last"], state["active"] = last, None
        _write_state(root, state)
    return state


def broker_unlock(params, *, status=None, capture=None, root=CARD_ROOT):
    broker_ns = time.monotonic_ns()
    if (not isinstance(params, dict) or set(params) != {"instance", "profile_id", "sequence"}
            or not isinstance(params.get("instance"), str) or not re.fullmatch(r"[a-f0-9]{32}", params["instance"])
            or not isinstance(params.get("profile_id"), str) or not PROFILE_ID.fullmatch(params["profile_id"])
            or type(params.get("sequence")) is not int or not 1 <= params["sequence"] < ((1 << 64) - 1)):
        raise ValueError("Invalid V5 unlock request")
    profile_id, sequence, instance = params["profile_id"], params["sequence"], params["instance"]
    profile_id = resolve_profile(profile_id, root)
    if capture is None:
        capture = _native_capture
    if status is None:
        status = observe
    with _STATE_LOCK:
        state = _settle_stale(root, _read_state(root))
        if instance != state["instance"]:
            raise ValueError("V5 unlock instance changed; read pc_status and retry once")
        active, last = state["active"], state["last"]
        if active is not None:
            if active["sequence"] == sequence and active["profile_id"] == profile_id:
                return {"instance": instance, **_public_result(state, active)}
            raise ValueError("A V5 unlock attempt is already active")
        if last is not None and last["sequence"] == sequence and last["profile_id"] == profile_id:
            return {"instance": instance, **_public_result(state, last)}
        if sequence != state["next_sequence"]:
            raise ValueError("V5 unlock sequence is stale or out of order")
        active = {"sequence": sequence, "profile_id": profile_id, "state": "running",
                  "code": "unlock_in_progress", "started_at": int(time.time()),
                  "pid": os.getpid(), "boot_id": _boot_id()}
        state["active"] = active
        state["next_sequence"] = sequence + 1
        _write_state(root, state)
    engine = None
    try:
        engine = Engine(profile_id, status, capture, root=root)
        result = engine.run()
        engine_state = result.get("state")
        durable_state = {
            ("unlocked","verified_unlocked"): "succeeded",
            ("already_unlocked","already_unlocked"): "already_unlocked",
        }.get((engine_state,result.get("code")), "failed")
        outcome = {"state": durable_state, "code": result.get("code", "unlock_failed"),
                   "account_matched": result.get("account_matched") is True,
                   "woke_display": result.get("woke_display") is True,
                   "dismissed_clock": result.get("dismissed_clock") is True,
                   "cleanup_complete": True}
    except Refuse as error:
        code = str(error)
        outcome = {"state": "blocked", "code": code if re.fullmatch(r"[a-z0-9_]{1,64}", code) else "unlock_blocked",
                   "cleanup_complete": True}
    except Exception:
        # Never include exception messages, OCR text, paths or key data.
        stage = getattr(engine,"stage","state")
        allowed = {"state","screen","wake","clock","space","transition","panel","card","input","readback"}
        code = stage + "_failed" if stage in allowed else "unlock_failed"
        outcome = {"state": "failed", "code": code, "cleanup_complete": False}
    if engine is not None:
        outcome.setdefault("dismissed_clock", getattr(engine,"dismissed",False) is True)
        outcome.setdefault("woke_display", getattr(engine,"woke",False) is True)
    if getattr(engine, "input_started", False) and outcome["state"] not in ("succeeded","already_unlocked"):
        outcome.update(state="uncertain",cleanup_complete=False)
    with _STATE_LOCK:
        state = _read_state(root)
        if state["instance"] != instance or not state["active"] or state["active"]["sequence"] != sequence:
            raise ValueError("V5 unlock state changed during the operation")
        final = {"sequence": sequence, "profile_id": profile_id,
                 "state": outcome["state"], "code": outcome["code"],
                 "started_at": active["started_at"], "completed_at": int(time.time()),
                 "attempt_reserved": True, "cleanup_complete": outcome["cleanup_complete"]}
        for key in ("account_matched", "woke_display", "dismissed_clock"):
            if key in outcome:
                final[key] = outcome[key]
        state["active"], state["last"] = None, final
        _write_state(root, state)
        response = {"instance": instance, **_public_result(state, final)}
        # Ephemeral timings on the original verified response only, never
        # in persistent state, later reads, failures, or status broadcasts.
        if response["state"] == "succeeded" and response["verified"]:
            times = getattr(engine, "phase_ms", None)
            if isinstance(times, dict):
                response["timing"] = {k: times[k] for k in (
                    "clockOcrMs", "spaceToPanelMs", "labelMs", "recheckMs", "spaceToReadyMs")
                    if type(times.get(k)) is int and 0 <= times[k] <= 9000}
                sent = getattr(engine, "space_ns", None)
                if (response.get("dismissed_clock") is True and type(sent) is int
                        and broker_ns <= sent <= min(time.monotonic_ns(),broker_ns+10_000_000_000)):
                    response["timing"].update(brokerToSpaceMs=round((sent-broker_ns)/1e6),
                                              spaceMonoMs=sent//1_000_000)
        return response


def broker_result(params, root=CARD_ROOT):
    if (not isinstance(params, dict) or set(params) != {"instance", "sequence"}
            or not isinstance(params.get("instance"), str) or not re.fullmatch(r"[a-f0-9]{32}", params["instance"])
            or type(params.get("sequence")) is not int or not 1 <= params["sequence"] < (1 << 64)):
        raise ValueError("Invalid V5 unlock result request")
    with _STATE_LOCK:
        state = _settle_stale(root, _read_state(root))
        if params["instance"] != state["instance"]:
            raise ValueError("V5 unlock instance changed; read pc_status")
        sequence = params["sequence"]
        if state["active"] is not None and state["active"]["sequence"] == sequence:
            return {"instance": state["instance"], **_public_result(state, state["active"])}
        if state["last"] is not None and state["last"]["sequence"] == sequence:
            return {"instance": state["instance"], **_public_result(state, state["last"])}
        return {"instance": state["instance"], "sequence": sequence,
                "state": "unknown", "code": "result_not_found"}


def _tag(*fields):
    # Opaque continuity tags for monitor_view, never raw SIDs or session IDs.
    return hmac.digest(_SESSION_KEY, json.dumps(fields).encode(), "sha256").hex()


def status(params=None, root=CARD_ROOT):
    if params is not None and (not isinstance(params, dict) or set(params) - {"profile_id"}
            or ("profile_id" in params and (not isinstance(params["profile_id"], str)
                or not PROFILE_ID.fullmatch(params["profile_id"])) )):
        raise ValueError("Invalid V5 status request")
    profiles = available_profiles(root)
    profile_id = (params or {}).get("profile_id", "default")
    with _STATE_LOCK:
        state = _settle_stale(root, _read_state(root))
        running = state["active"] is not None
        last = _public_result(state, state["last"])
        identity = state["instance"]
        next_sequence = state["next_sequence"]
    console = observe()
    verified = console.get("verified") is True and console.get("agent_online") is True
    mode = console.get("console_state") if verified else "unknown"
    if profile_id == "default":
        profile_id = profiles[0] if len(profiles) == 1 else None
    configured = profile_id in profiles
    code = "v5_card_ready"
    if running:
        code = "unlock_in_progress"
    elif not profiles:
        code = "v5_card_missing"
    elif not configured:
        code = "profile_required" if profile_id is None else "profile_not_found"
    elif not verified:
        code = "console_state_unverified"
    elif not console.get("console_account_sid"):
        code = "console_account_unconfirmed"
    elif mode == "unlocked":
        code = "console_unlocked"
    else:
        try:
            _require_binding(root, profile_id, console)
        except Refuse as error:
            code = str(error)
    available = code == "v5_card_ready" and mode in ("locked", "logon")
    if available and root == CARD_ROOT:
        # Model only. No desktop capture, UI action or reusable proof.
        clock_slot.prime()
    result = {"instance": identity, "next_sequence": next_sequence,
              "backend_configured": True, "provisioned": configured,
              "profile_ids": profiles, "passwords_exposed": False,
              "state": "running" if running else ("ready" if available or code == "console_unlocked" else "blocked"),
              "code": code, "last": last, "agent_online": console.get("agent_online") is True,
              "console_state": mode, "console_source": console.get("console_source", "unknown"),
              "console_verified": verified, "verified": verified,
              "unlock_available": available}
    if verified and mode == "unlocked" and console.get("console_account_sid"):
        result.update(console_account_sid=_tag("account", console["target_id"], console["console_account_sid"]),
                      console_session_id=_tag("session", console["target_id"], console["console_session_id"]))
    return result

