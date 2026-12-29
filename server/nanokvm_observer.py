"""Bounded authorized screen observation without changing the video mode.

The integration supplies capture(arguments) -> native-compatible MCP result.
It must bound its transport as well as the producer's timeoutMs. An
optional cancel_capture() can close that transport immediately on stop.
authorization_valid() must check current native authorization, not merely a
startup copy of a credential. owner is a stable authorization generation, NOT
an MCP transport session; it is never included in output or logs.
"""

from base64 import b64decode
from collections import OrderedDict
from dataclasses import dataclass
import copy
import json
import secrets
import threading
import time


MAX_JPEG_BYTES = 3 * 1024 * 1024
MAX_BASE64_BYTES = ((MAX_JPEG_BYTES + 2) // 3) * 4
MAX_ID_HISTORY = 32
MIN_INTERVAL = 0.250
MAX_BACKOFF = 5.0


class ObservationError(ValueError):
    pass


class AuthorizationExpired(ObservationError):
    pass


class CaptureReused(ObservationError):
    pass


def _integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ObservationError(f"{name} must be an integer between {low} and {high}")
    return value


def _boolean(value, name):
    if type(value) is not bool:
        raise ObservationError(f"{name} must be a boolean")
    return value


def _jpeg_dimensions(data):
    # Providers validate their JPEG/container. This dependency-free shim
    # independently checks bounds and geometry without another lossy encoding.
    if len(data) < 16 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
        raise ObservationError("Native screenshot is not a complete JPEG")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xff:
            raise ObservationError("Native JPEG has an invalid marker")
        while pos < len(data) and data[pos] == 0xff:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in {0xd8, 0x01} or 0xd0 <= marker <= 0xd7:
            continue
        if marker in {0xd9, 0xda} or pos + 2 > len(data):
            break
        length = int.from_bytes(data[pos:pos + 2], "big")
        if length < 2 or pos + length > len(data):
            raise ObservationError("Native JPEG segment is truncated")
        if marker in {0xc0, 0xc1, 0xc2}:
            if length < 8:
                raise ObservationError("Native JPEG frame header is truncated")
            height = int.from_bytes(data[pos + 3:pos + 5], "big")
            width = int.from_bytes(data[pos + 5:pos + 7], "big")
            return width, height
        pos += length
    raise ObservationError("Native JPEG has no supported frame header")


def _native_frame(result, started, received):
    if not isinstance(result, dict) or result.get("isError"):
        raise ObservationError("Native screenshot failed")
    metadata = result.get("structuredContent")
    if not isinstance(metadata, dict) or metadata.get("ok") is not True:
        raise ObservationError("Native screenshot lacks successful freshness metadata")
    images = [item for item in result.get("content", [])
              if isinstance(item, dict) and item.get("type") == "image"]
    if len(images) != 1 or images[0].get("mimeType") != "image/jpeg":
        raise ObservationError("Native screenshot must contain exactly one JPEG")
    encoded = images[0].get("data")
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= MAX_BASE64_BYTES:
        raise ObservationError("Native JPEG exceeds the bounded image buffer")
    try:
        data = b64decode(encoded, validate=True)
    except (ValueError, TypeError) as error:
        raise ObservationError("Native JPEG encoding is invalid") from error
    if not 1 <= len(data) <= MAX_JPEG_BYTES:
        raise ObservationError("Native JPEG exceeds the bounded image buffer")
    width = _integer(metadata.get("width"), "native width", 1, 3840)
    height = _integer(metadata.get("height"), "native height", 1, 2400)
    if _jpeg_dimensions(data) != (width, height) or metadata.get("size") != len(data):
        raise ObservationError("Native JPEG size or dimensions disagree with metadata")
    if metadata.get("sourceWidth", width) != width or metadata.get("sourceHeight", height) != height:
        raise ObservationError("Observer requires a full native source frame")
    coordinate_space = metadata.get("coordinateSpace", "content")
    if coordinate_space not in {"content", "source"} or metadata.get("areaSource", "none") != "none":
        raise ObservationError("Unsupported native coordinate geometry")
    for name in ("content", "capture"):
        rect = metadata.get(name)
        if rect is not None and (not isinstance(rect, dict) or
                                 rect.get("left", 0) != 0 or rect.get("top", 0) != 0 or
                                 rect.get("width") != width or rect.get("height") != height):
            raise ObservationError("Observer requires full-frame native capture coordinates")
    clean = {"ok": True, "width": width, "height": height, "size": len(data),
             "sourceWidth": width, "sourceHeight": height,
             "coordinateSpace": coordinate_space, "areaSource": "none",
             "content": {"left": 0, "top": 0, "width": width, "height": height},
             "capture": {"left": 0, "top": 0, "width": width, "height": height}}
    method = metadata.get("captureMethod", "authenticated_native_screenshot")
    if method not in {"root_snapshot_socket", "authenticated_native_screenshot"}:
        raise ObservationError("Unsupported capture provenance")
    clean["captureMethod"] = method
    if "requestedQuality" in metadata:
        clean["requestedQuality"] = _integer(metadata["requestedQuality"], "requested quality", 1, 100)
    for name in ("captureId", "sessionId", "capturedAt", "source"):
        value = metadata.get(name)
        if not isinstance(value, str) or not 1 <= len(value) <= 256:
            raise ObservationError(f"Native screenshot lacks valid {name}")
        clean[name] = value
    sequence = metadata.get("sequence")
    if sequence is not None:
        clean["sequence"] = _integer(sequence, "native sequence", 0, (1 << 64) - 1)
    return _Frame(clean, encoded, started, received)


@dataclass(frozen=True)
class _Frame:
    metadata: dict
    encoded: str
    started: float
    received: float
    generation: int = 0
    attempt: int = 0


@dataclass
class _Binding:
    capture: object
    authorization_valid: object = None
    cancel_capture: object = None


@dataclass
class _Run:
    binding: _Binding
    options: dict
    revision: int
    lease_until: float
    lease_id: str
    stop: threading.Event
    next_due: float = 0.0
    final_state: str = "stopped"
    thread: object = None


class FrameObserver:
    def __init__(self):
        self.instance_id = secrets.token_hex(12)
        self._condition = threading.Condition()
        self._capture_gate = threading.Lock()
        self._delivery_gate = threading.Lock()
        self._run = None
        self._owner = None
        self._latest = None
        self._identity = None
        self._seen = OrderedDict()
        self._generation = 0
        self._revision = 0
        self._verified_revision = 0
        self._error_revision = 0
        self._state = "stopped"
        self._last_error = ""
        self._last_attempt = 0.0
        self._last_capture_started = 0.0
        self._failures = 0
        self._frames = 0
        self._attempt = 0
        self._inflight = None

    def _check_owner_locked(self, owner, adopt=False):
        if not isinstance(owner, (bytes, str)) or not 1 <= len(owner) <= 256:
            raise ObservationError("A stable authorization identity is required")
        if self._owner is None or (adopt and self._run is None and owner != self._owner):
            self._owner = owner
            self._identity = None
            self._seen.clear()
            self._latest = None
            self._generation += 1
        if owner != self._owner:
            raise AuthorizationExpired("Observer belongs to another authorization generation")

    @staticmethod
    def _authorize(binding):
        if binding.authorization_valid is None:
            return
        try:
            valid = binding.authorization_valid()
        except Exception as error:
            raise AuthorizationExpired("Native observation authorization is unavailable") from error
        if valid is not True:
            raise AuthorizationExpired("Native observation authorization or session was revoked")

    def status(self, owner):
        with self._condition:
            self._check_owner_locked(owner, adopt=self._run is None)
            return self._status_locked()

    def _status_locked(self):
        now = time.monotonic()
        frame, run = self._latest, self._run
        result = {"ok": True, "instanceId": self.instance_id, "state": self._state,
                  "running": run is not None, "inFlight": self._inflight is not None,
                  "generation": self._generation, "framesCaptured": self._frames,
                  "consecutiveFailures": self._failures, "lastError": self._last_error,
                  "hasFrame": frame is not None, "bufferFrames": int(frame is not None),
                  "bufferBytes": frame.metadata["size"] if frame else 0,
                  "ageMs": int(max(0, now - frame.started) * 1000) if frame else -1,
                  "leaseRemainingMs": int(max(0, run.lease_until - now) * 1000) if run else 0,
                  "leaseId": run.lease_id if run else None,
                  "options": dict(run.options) if run else None,
                  "captureMethod": frame.metadata["captureMethod"] if frame else "authenticated_capture_fresh"}
        if frame:
            for key in ("captureId", "sessionId", "capturedAt", "source", "width", "height",
                        "sourceWidth", "sourceHeight", "coordinateSpace"):
                result[key] = frame.metadata[key]
        return result

    def start(self, capture, owner, *, interval_ms=500, quality=85, lease_seconds=60,
              timeout_ms=1000, authorization_valid=None, cancel_capture=None):
        options = {"intervalMs": _integer(interval_ms, "intervalMs", 250, 2000),
                   "quality": _integer(quality, "quality", 1, 100),
                   "leaseSeconds": _integer(lease_seconds, "leaseSeconds", 1, 300),
                   "timeoutMs": _integer(timeout_ms, "timeoutMs", 100, 3000)}
        if not callable(capture):
            raise ObservationError("A native screenshot callback is required")
        binding = _Binding(capture, authorization_valid, cancel_capture)
        self._authorize(binding)
        with self._condition:
            self._check_owner_locked(owner, adopt=self._run is None)
            if self._run is not None and self._run.stop.is_set():
                raise ObservationError("Observer is stopping; await cleanup before starting again")
            self._revision += 1
            revision = self._revision
            self._verified_revision = 0
            self._error_revision = 0
            self._last_error = ""
            self._latest = None
            self._generation += 1
            self._state = "starting"
            self._failures = 0
            if self._run is None:
                run = _Run(binding, options, revision, time.monotonic() + lease_seconds,
                           secrets.token_hex(12), threading.Event())
                self._run = run
                run.thread = threading.Thread(target=self._worker, args=(run, owner),
                                              name="nanokvm-observer", daemon=True)
                run.thread.start()
            else:
                run = self._run
                run.binding, run.options, run.revision = binding, options, revision
                run.lease_until = time.monotonic() + lease_seconds
                run.next_due = 0.0
            self._condition.notify_all()
            deadline = time.monotonic() + timeout_ms / 1000 + 1.5
            while self._run is run and not run.stop.is_set():
                if self._verified_revision == revision:
                    result = self._status_locked()
                    result["initialCaptureVerified"] = True
                    return result
                if self._error_revision == revision:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._last_error = "Initial native capture did not complete within the start budget"
                    break
                self._condition.wait(remaining)
            error = self._last_error or "Observer stopped before its initial native capture was verified"
            if self._run is run and run.revision == revision:
                cancel = self._stop_locked("failed", error)
            else:
                cancel = None
        self._cancel_safely(cancel)
        raise ObservationError(error)

    def _stop_locked(self, final_state, reason):
        run = self._run
        if run is not None:
            run.final_state = final_state
            run.stop.set()
            self._state = "stopping"
        else:
            self._state = final_state
        self._latest = None
        self._last_error = reason
        self._generation += 1
        self._condition.notify_all()
        if self._inflight is not None and (run is None or self._inflight[1] is run):
            return self._inflight[2]
        return None

    @staticmethod
    def _cancel_safely(cancel):
        if cancel is not None:
            try:
                cancel()
            except Exception:
                pass  # Cleanup status remains explicit; late captures cannot publish.

    def stop(self, owner, wait_seconds=0.1):
        with self._condition:
            self._check_owner_locked(owner, adopt=self._run is None)
            run = self._run
            cancel = self._stop_locked("stopped", "")
        self._cancel_safely(cancel)
        if run is not None and run.thread is not threading.current_thread():
            run.thread.join(max(0, min(wait_seconds, 1.0)))
        return self.status(owner)

    def revoke(self):
        """Internal lifecycle hook; stop and clear pixels without exposing an owner."""
        with self._condition:
            cancel = self._stop_locked("failed", "Observation authorization was revoked")
        self._cancel_safely(cancel)

    def close(self):
        """Process-shutdown hook. Acquisition threads are daemon threads."""
        with self._condition:
            owner = self._owner
        if owner is not None:
            return self.stop(owner, wait_seconds=1)
        return None

    def _capture(self, binding, owner, quality, timeout_ms, deadline, run=None, revision=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self._capture_gate.acquire(timeout=max(0, remaining)):
            raise ObservationError("Native capture acquisition timed out")
        token = object()
        try:
            if run is not None and run.stop.is_set():
                raise ObservationError("Observer was stopped")
            self._authorize(binding)
            with self._condition:
                self._check_owner_locked(owner, adopt=self._run is None)
                if run is not None and (self._run is not run or run.stop.is_set()):
                    raise ObservationError("Observer was stopped")
                self._attempt += 1
                attempt = self._attempt
                self._inflight = (token, run, binding.cancel_capture)
            started = time.monotonic()
            if started >= deadline:
                raise ObservationError("Native capture deadline expired")
            arguments = {"quality": quality,
                         "timeoutMs": max(1, min(timeout_ms, int((deadline - started) * 1000)))}
            result = binding.capture(arguments)
            received = time.monotonic()
            if run is not None and run.stop.is_set():
                raise ObservationError("Observer was stopped")
            self._authorize(binding)
            if time.monotonic() > deadline:
                raise ObservationError("Native capture exceeded its observation budget")
            frame = _native_frame(result, started, received)
            with self._condition:
                self._check_owner_locked(owner)
                if run is not None and (self._run is not run or run.stop.is_set()):
                    raise ObservationError("Observer was stopped")
                current = frame.metadata
                key = (current["sessionId"], current["captureId"])
                previous = self._identity
                sequence = current.get("sequence")
                if key in self._seen or (previous and previous["sessionId"] == current["sessionId"] and
                                         sequence is not None and previous.get("sequence") is not None and
                                         sequence <= previous["sequence"]):
                    raise CaptureReused("Native capture identity did not advance; frame is not fresh")
                if previous and any(previous[name] != current[name] for name in
                                    ("sessionId", "source", "width", "height")):
                    self._generation += 1
                    self._latest = None
                    if self._run is not None and not self._run.stop.is_set():
                        self._state = "starting"
                self._identity = dict(current)
                self._seen[key] = None
                while len(self._seen) > MAX_ID_HISTORY:
                    self._seen.popitem(last=False)
                self._frames += 1
                frame = _Frame(current, frame.encoded, started, received, self._generation, attempt)
                if run is not None and run.revision == revision and run.options["quality"] == quality:
                    self._latest = frame
                    self._state = "ready"
                    self._failures = 0
                    self._last_error = ""
                    self._last_attempt = started
                    self._verified_revision = revision
                self._condition.notify_all()
                return frame
        finally:
            with self._condition:
                if self._inflight is not None and self._inflight[0] is token:
                    self._inflight = None
            self._capture_gate.release()

    @staticmethod
    def _fatal_native_error(error):
        if isinstance(error, AuthorizationExpired):
            return True
        message = str(error).lower()
        return any(fragment in message for fragment in
                   ("native nanokvm input is unavailable", "live mcp session", "session not found",
                    "native nanokvm rejected the keyboard sequence", "invalid mcp api key"))

    def _worker(self, run, owner):
        try:
            while not run.stop.is_set():
                with self._condition:
                    now = time.monotonic()
                    if now >= run.lease_until:
                        run.final_state = "expired"
                        self._last_error = "Observation lease expired"
                        break
                    due = max(run.next_due, self._last_capture_started + MIN_INTERVAL)
                    if due > now:
                        self._condition.wait(min(due - now, run.lease_until - now))
                        continue
                    binding, options, revision = run.binding, dict(run.options), run.revision
                    self._last_capture_started = now
                    self._last_attempt = now
                deadline = min(run.lease_until, time.monotonic() + options["timeoutMs"] / 1000 + 1.0)
                try:
                    self._capture(binding, owner, options["quality"], options["timeoutMs"],
                                  deadline, run, revision)
                    failure = None
                except Exception as error:
                    failure = error
                with self._condition:
                    if run.stop.is_set():
                        break
                    if run.revision != revision:
                        continue  # Old session/quality result cannot poison renewed configuration.
                    if failure is not None:
                        self._latest = None
                        self._state = "unavailable"
                        self._last_error = str(failure)[:400]
                        self._error_revision = revision
                        self._failures = min(16, self._failures + 1)
                        self._generation += 1
                        if self._fatal_native_error(failure):
                            run.final_state = "failed"
                            run.stop.set()
                    delay = options["intervalMs"] / 1000
                    if failure is not None:
                        delay = min(MAX_BACKOFF, delay * 2 ** min(self._failures - 1, 8))
                        run.next_due = time.monotonic() + delay
                    else:
                        run.next_due = self._last_capture_started + delay
                    self._condition.notify_all()
        finally:
            with self._condition:
                if self._run is run:
                    self._run = None
                    self._latest = None
                    self._state = run.final_state
                    self._condition.notify_all()

    def observe(self, capture, owner, *, fresh=True, max_age_ms=1500, timeout_ms=3000,
                fallback=True, quality=85, authorization_valid=None, cancel_capture=None):
        fresh, fallback = _boolean(fresh, "fresh"), _boolean(fallback, "fallback")
        max_age_ms = _integer(max_age_ms, "maxAgeMs", 1, 10000)
        timeout_ms = _integer(timeout_ms, "timeoutMs", 100, 10000)
        quality = _integer(quality, "quality", 1, 100)
        deadline = time.monotonic() + timeout_ms / 1000
        # Both the reader and the producer order their starts under the same lock.
        # In-flight acquisitions already have a number, including on coarse clocks.
        with self._condition:
            barrier = time.monotonic()
            prior_attempt = self._attempt
        binding = _Binding(capture, authorization_valid, cancel_capture)
        self._authorize(binding)
        if not self._delivery_gate.acquire(timeout=max(0, deadline - time.monotonic())):
            raise ObservationError("Another observation is still being delivered")
        try:
            delivery = "observer"
            # Without a current native authorization check, a cached screen
            # must not bypass a disabled service or a revoked credential.
            if not fresh and authorization_valid is None:
                fresh = True
                delivery = "native_authorization_fallback"
            with self._condition:
                self._check_owner_locked(owner, adopt=self._run is None)
                frame = None
                while self._run is not None and not self._run.stop.is_set():
                    now = time.monotonic()
                    candidate = self._latest
                    if candidate is not None and (not fresh or (
                            candidate.attempt > prior_attempt and candidate.started >= barrier)):
                        if (now - candidate.started) * 1000 <= max_age_ms:
                            frame = candidate
                        break
                    if not fresh or (self._state == "unavailable" and self._last_attempt >= barrier):
                        break
                    remaining = deadline - now
                    if remaining <= 0:
                        break
                    # Respect failure backoff. Fresh requests cannot force a
                    # busy loop while HDMI/native service is unavailable.
                    if not self._failures:
                        self._run.next_due = min(self._run.next_due, now)
                    self._condition.notify_all()
                    self._condition.wait(remaining)
            if frame is None:
                if not fallback:
                    raise ObservationError("No acceptable observer frame is available")
                frame = self._capture(binding, owner, quality, min(3000, timeout_ms), deadline)
                delivery = "snapshot_fallback"
                fresh = True
            self._authorize(binding)
            age_exact = max(0, time.monotonic() - frame.started) * 1000
            age = int(age_exact)
            if time.monotonic() > deadline or age_exact > max_age_ms:
                raise ObservationError("Native frame exceeds the requested freshness budget")
            metadata = {"ok": True, "instanceId": self.instance_id,
                        "generation": frame.generation, "delivery": delivery, "fresh": fresh,
                        "captureMethod": frame.metadata["captureMethod"],
                        "ageMs": age, "frame": copy.deepcopy(frame.metadata),
                        "observer": self.status(owner)}
            return {"structuredContent": metadata, "content": [
                {"type": "text", "text": json.dumps(metadata, ensure_ascii=False)},
                {"type": "image", "mimeType": "image/jpeg", "data": frame.encoded}]}
        finally:
            self._delivery_gate.release()


def _schema(properties=None):
    return {"type": "object", "properties": properties or {}, "additionalProperties": False}


def _number(low, high, description):
    return {"type": "integer", "minimum": low, "maximum": high, "description": description}


def _tool(name, description, properties=None):
    return {"name": name, "description": description, "inputSchema": _schema(properties),
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "idempotentHint": name in {"observe_start", "observe_stop", "observe_status"},
                            "openWorldHint": False}}


TOOLS = [
    _tool("observe_start", "Start or renew one bounded screen observer using authenticated capture_fresh snapshots. Verifies an initial fresh capture, keeps only the latest JPEG, preserves browser video mode, and expires automatically. Does not stream video directly to the model.", {
        "intervalMs": _number(250, 2000, "Capture cadence; default 500 ms"),
        "quality": _number(1, 100, "JPEG quality requested from the native producer; default 85"),
        "leaseSeconds": _number(1, 300, "Automatic stop; default 60 seconds"),
        "timeoutMs": _number(100, 3000, "Native producer wait; default 1000 ms")}),
    _tool("observe_status", "Read observer lifecycle, frame age, identity, source geometry and buffer size without returning screen pixels."),
    _tool("observe_stop", "Cancel the observer and clear its screen buffer. A stopping result means a bounded native call is still finishing; a second worker will not be started."),
    _tool("observe", "Return a full-frame JPEG with freshness, capture provenance and geometry. Default fresh=true requires a capture requested after this call began; call after HID completes. fresh=false permits a recent cached frame only after live native authorization. Falls back to one current authenticated snapshot; never repeats input. Use the existing screenshot tool for a crop.", {
        "fresh": {"type": "boolean", "description": "Default true; require a post-call capture"},
        "fallback": {"type": "boolean", "description": "Default true; use a fresh native screenshot if needed"},
        "maxAgeMs": _number(1, 10000, "Conservative age since local capture request start; default 1500"),
        "timeoutMs": _number(100, 10000, "Observation wait budget; default 3000 ms"),
        "quality": _number(1, 100, "JPEG quality for a fallback capture; default 85")}),
]

INSTANCE = FrameObserver()


def handle(name, params, capture, owner, authorization_valid=None, cancel_capture=None):
    """Return a complete MCP tool result, including explicit error status."""
    allowed = {item["name"]: set(item["inputSchema"]["properties"]) for item in TOOLS}
    try:
        if name not in allowed or not isinstance(params, dict) or set(params) - allowed[name]:
            raise ObservationError("Unsupported observation tool or arguments")
        if name == "observe":
            return INSTANCE.observe(capture, owner, fresh=params.get("fresh", True),
                                    fallback=params.get("fallback", True),
                                    max_age_ms=params.get("maxAgeMs", 1500),
                                    timeout_ms=params.get("timeoutMs", 3000),
                                    quality=params.get("quality", 85),
                                    authorization_valid=authorization_valid, cancel_capture=cancel_capture)
        if name == "observe_start":
            result = INSTANCE.start(capture, owner, interval_ms=params.get("intervalMs", 500),
                                    quality=params.get("quality", 85), lease_seconds=params.get("leaseSeconds", 60),
                                    timeout_ms=params.get("timeoutMs", 1000),
                                    authorization_valid=authorization_valid, cancel_capture=cancel_capture)
        elif name == "observe_stop":
            result = INSTANCE.stop(owner)
        else:
            if authorization_valid is not None:
                INSTANCE._authorize(_Binding(capture, authorization_valid, cancel_capture))
            result = INSTANCE.status(owner)
        return {"structuredContent": result,
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
    except Exception as error:
        if INSTANCE._fatal_native_error(error):
            INSTANCE.revoke()
        result = {"ok": False, "instanceId": INSTANCE.instance_id, "message": str(error)[:400]}
        try:
            result["observer"] = INSTANCE.status(owner)
        except ObservationError:
            pass
        return {"isError": True, "structuredContent": result,
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
