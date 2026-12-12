"""Private root-broker capture_fresh adapter, without codec changes or HID.

This is not an MCP tool. The broker must check require_capture_peer before
calling capture, and the MCP observer must retain its live native authorization
checks. Only the existing root broker needs access to the vendor snapshot socket.

The producer's original JPEG is retained. Bounds, header identity, geometry and
JPEG marker/scan structure are checked; this module does not decode JPEG entropy
or re-encode pixels. The local vendor producer remains the trusted image source.
"""

from base64 import b64encode
from contextlib import closing
import json
import pwd
import socket
import struct
import threading
import time


ACTION = "observe_capture"
SNAPSHOT_SOCKET = "/run/kvm/vin_snapshot.sock"
SOURCE = "pro-venc-mjpeg"
MAX_JPEG_BYTES = 2 * 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_REPLY_BYTES = 3 * 1024 * 1024
_CAPTURE_GATE = threading.BoundedSemaphore(1)


def require_capture_peer(connection):
    """Allow the root broker owner and the existing timenti-mcp service UID."""
    try:
        _pid, uid, _gid = struct.unpack("3i", connection.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        if uid == 0:
            return
        allowed = pwd.getpwnam("timenti-mcp").pw_uid
    except (OSError, AttributeError, struct.error, KeyError):
        raise ValueError("observer_capture_peer_unverified") from None
    if uid != allowed:
        raise ValueError("observer_capture_peer_not_allowed")


def _integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("observer_capture_invalid_" + name)
    return value


def _identity(value, name):
    if (not isinstance(value, str) or not 1 <= len(value) <= 256 or
            not value.strip() or any(ord(char) < 32 for char in value)):
        raise ValueError("observer_capture_invalid_" + name)
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("observer_capture_duplicate_header_key")
        result[key] = value
    return result


def _jpeg_geometry(data):
    """Validate the bounded JPEG container, including all scans through EOI."""
    if len(data) < 16 or data[:2] != b"\xff\xd8":
        raise ValueError("observer_capture_invalid_jpeg")
    position, geometry, components, scans = 2, None, set(), 0
    while position < len(data):
        if data[position] != 255:
            raise ValueError("observer_capture_invalid_jpeg_marker")
        while position < len(data) and data[position] == 255:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1
        if marker == 0xd9:
            if position != len(data) or geometry is None or not scans:
                raise ValueError("observer_capture_incomplete_jpeg")
            return geometry
        if marker not in {0xc0, 0xc1, 0xc2, 0xc4, 0xda, 0xdb, 0xdd, 0xfe} and not 0xe0 <= marker <= 0xef:
            raise ValueError("observer_capture_unsupported_jpeg_marker")
        if position + 2 > len(data):
            break
        length = int.from_bytes(data[position:position + 2], "big")
        end = position + length
        if length < 2 or end > len(data):
            raise ValueError("observer_capture_truncated_jpeg_segment")
        if marker in {0xc0, 0xc1, 0xc2}:
            if geometry is not None or length < 11 or data[position + 2] != 8:
                raise ValueError("observer_capture_invalid_jpeg_frame")
            count = data[position + 7]
            if not 1 <= count <= 4 or length != 8 + 3 * count:
                raise ValueError("observer_capture_invalid_jpeg_frame")
            height = int.from_bytes(data[position + 3:position + 5], "big")
            width = int.from_bytes(data[position + 5:position + 7], "big")
            geometry = (_integer(width, "jpeg_width", 1, 3840),
                        _integer(height, "jpeg_height", 1, 2400))
            components = set(data[position + 8:end:3])
            if len(components) != count:
                raise ValueError("observer_capture_invalid_jpeg_components")
        if marker == 0xda:
            if geometry is None or length < 8:
                raise ValueError("observer_capture_invalid_jpeg_scan")
            count = data[position + 2]
            selected = list(data[position + 3:end - 3:2])
            if (not 1 <= count <= len(components) or length != 6 + 2 * count or
                    len(set(selected)) != count or not set(selected) <= components):
                raise ValueError("observer_capture_invalid_jpeg_scan")
            scans += 1
            if scans > 256:
                raise ValueError("observer_capture_too_many_jpeg_scans")
            position, has_entropy = end, False
            while position < len(data):
                prefix = data.find(b"\xff", position)
                if prefix < 0:
                    raise ValueError("observer_capture_incomplete_jpeg")
                has_entropy = has_entropy or prefix > position
                following = prefix + 1
                while following < len(data) and data[following] == 255:
                    following += 1
                if following >= len(data):
                    raise ValueError("observer_capture_incomplete_jpeg")
                code = data[following]
                if code == 0 or 0xd0 <= code <= 0xd7:
                    has_entropy = has_entropy or code == 0
                    position = following + 1
                    continue
                if not has_entropy:
                    raise ValueError("observer_capture_empty_jpeg_scan")
                position = prefix
                break
            continue
        position = end
    raise ValueError("observer_capture_incomplete_jpeg")


def _remaining(conn, deadline, clock):
    remaining = deadline - clock()
    if remaining <= 0:
        raise ValueError("observer_capture_timeout")
    conn.settimeout(remaining)


def _snapshot(quality, timeout_ms, socket_factory, clock, deadline):
    request = {"version": 1, "cmd": "capture_fresh", "quality": quality,
               "timeout_ms": timeout_ms, "x": 0, "y": 0, "w": 0, "h": 0}
    with closing(socket_factory(socket.AF_UNIX, socket.SOCK_STREAM)) as conn:
        _remaining(conn, deadline, clock)
        conn.connect(SNAPSHOT_SOCKET)
        _remaining(conn, deadline, clock)
        conn.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
        received = bytearray()
        while b"\n" not in received:
            if len(received) > MAX_HEADER_BYTES:
                raise ValueError("observer_capture_header_too_large")
            _remaining(conn, deadline, clock)
            block = conn.recv(min(4096, MAX_HEADER_BYTES + 1 - len(received)))
            if not block:
                raise ValueError("observer_capture_truncated_header")
            received.extend(block)
        line, initial = bytes(received).split(b"\n", 1)
        if len(line) > MAX_HEADER_BYTES:
            raise ValueError("observer_capture_header_too_large")
        try:
            header = json.loads(line, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError("observer_capture_invalid_header") from None
        if (not isinstance(header, dict) or type(header.get("version")) is not int or
                header["version"] != 1 or header.get("ok") is not True):
            raise ValueError("observer_capture_unavailable")
        if type(header.get("ret_code", 0)) is not int or header.get("ret_code", 0) != 0:
            raise ValueError("observer_capture_unavailable")
        size = _integer(header.get("size"), "size", 16, MAX_JPEG_BYTES)
        width = _integer(header.get("width"), "width", 1, 3840)
        height = _integer(header.get("height"), "height", 1, 2400)
        sequence = _integer(header.get("sequence"), "sequence", 1, (1 << 64) - 1)
        session = _identity(header.get("session_id"), "session_id")
        capture_id = _identity(header.get("capture_id"), "capture_id")
        captured_at = _identity(header.get("captured_at"), "captured_at")
        if header.get("source") != SOURCE:
            raise ValueError("observer_capture_unexpected_source")
        raw = bytearray(initial)
        if len(raw) > size:
            raise ValueError("observer_capture_payload_size_mismatch")
        while len(raw) < size:
            _remaining(conn, deadline, clock)
            block = conn.recv(min(65536, size - len(raw)))
            if not block:
                raise ValueError("observer_capture_truncated_payload")
            raw.extend(block)
        if _jpeg_geometry(raw) != (width, height):
            raise ValueError("observer_capture_geometry_mismatch")
        metadata = {"ok": True, "captureId": capture_id, "sessionId": session,
                    "capturedAt": captured_at, "sequence": sequence, "source": SOURCE,
                    "width": width, "height": height, "sourceWidth": width, "sourceHeight": height,
                    "size": len(raw), "coordinateSpace": "source", "areaSource": "none",
                    "capture": {"left": 0, "top": 0, "width": width, "height": height},
                    "content": {"left": 0, "top": 0, "width": width, "height": height},
                    "requestedQuality": quality, "captureMethod": "root_snapshot_socket"}
        encoded = b64encode(raw).decode("ascii")
        _remaining(conn, deadline, clock)
    return {"structuredContent": metadata, "content": [
        {"type": "text", "text": json.dumps(metadata, separators=(",", ":"))},
        {"type": "image", "mimeType": "image/jpeg", "data": encoded}]}


def capture(arguments, *, socket_factory=None, monotonic=None):
    """Return a native-compatible MCP image result; no public route is registered."""
    if type(arguments) is not dict or set(arguments) - {"quality", "timeoutMs"}:
        raise ValueError("observer_capture_invalid_arguments")
    quality = _integer(arguments.get("quality", 85), "quality", 1, 100)
    # An observer's remaining delivery budget can be less than its public 100ms
    # minimum. The private producer request must not extend that remaining wait.
    timeout_ms = _integer(arguments.get("timeoutMs", 1000), "timeout", 1, 3000)
    if not _CAPTURE_GATE.acquire(blocking=False):
        raise ValueError("observer_capture_busy")
    clock = monotonic or time.monotonic
    try:
        deadline = clock() + timeout_ms / 1000 + 0.250
        return _snapshot(quality, timeout_ms, socket_factory or socket.socket, clock, deadline)
    except OSError:
        raise ValueError("observer_capture_unavailable") from None
    finally:
        _CAPTURE_GATE.release()
