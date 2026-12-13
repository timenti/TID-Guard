"""Owner routes and an opt-in, read-only guest subset of Storage r8.

No login, logout, credential reveal, or Windows pairing-package export is proxied.
Public single-file grants keep their existing separate /s/<capability> origin.
Callers must reject None; they must never fall back to another upstream.
"""
import json
import re
from urllib.parse import parse_qsl, urlsplit

MAX_UPLOAD_BYTES = 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
_ID = r"[a-f0-9]{32}"
_VOLUME = rf"(?:builtin|sd|host_{_ID}_[a-z0-9_-]{{1,32}})"
_READ = {
    "/api/volumes", "/api/preview-capabilities", "/api/preview/capabilities",
    "/api/s3/config", "/api/windows/status", "/api/explorer", "/api/session",
    "/api/capacity", "/api/files", "/api/trash", "/api/uploads",
    "/api/owner/uploads", "/api/grants", "/api/tokens",
}
_POST = {"/api/folders", "/api/entries/action", "/api/uploads", "/api/grants",
         "/api/grants/revoke", "/api/tokens/revoke"}
_VOLUME_SUFFIX = re.compile(rf"/(?:explorer|capacity|files(?:/{_ID}/(?:download|preview|rename|delete|restore|purge))?|trash|uploads(?:/{_ID}(?:/(?:commit|abort))?)?|owner/uploads(?:/{_ID}/abort)?|folders|entries/action)\Z")


def _route(method: str, suffix: str) -> bool:
    if method in {"GET", "HEAD"}:
        return suffix in _READ or bool(re.fullmatch(rf"/api/(?:uploads/{_ID}|files/{_ID}/(?:download|preview))", suffix))
    if method == "PUT":
        return bool(re.fullmatch(rf"/api/uploads/{_ID}", suffix))
    if method == "POST":
        return suffix in _POST or bool(re.fullmatch(rf"/api/(?:uploads/{_ID}/(?:commit|abort)|owner/uploads/{_ID}/abort|files/{_ID}/(?:rename|delete|restore|purge))", suffix))
    return False


def map_request(method: str, target: str, role: str, *, guest_read=False) -> str | None:
    """Return upstream /api/... including validated query, or None on denial."""
    visitor = role == "guest" and guest_read is True and method in {"GET", "HEAD"}
    if (role != "owner" and not visitor) or method not in {"GET", "HEAD", "POST", "PUT"}:
        return None
    if not isinstance(target, str) or not target.startswith("/exchange/") or len(target) > 2048 or any(ord(c) < 32 for c in target):
        return None
    try:
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/exchange/api/"):
            return None
        if "\\" in parsed.path or "%" in parsed.path or "//" in parsed.path:
            return None
        suffix = parsed.path[len("/exchange"):]
        logical, scoped = suffix, False
        if suffix.startswith("/api/volumes/"):
            match = re.fullmatch(rf"/api/volumes/({_VOLUME})(/.*)", suffix)
            if not match or not _VOLUME_SUFFIX.fullmatch(match[2]):
                return None
            logical, scoped = "/api" + match[2], True
        if visitor and logical not in {"/api/volumes", "/api/preview-capabilities", "/api/preview/capabilities",
                                       "/api/explorer", "/api/capacity", "/api/files"} and not re.fullmatch(
                    rf"/api/files/{_ID}/(?:download|preview)", logical):
            return None
        if not _route(method, logical):
            return None
        if re.search(r"%(?![0-9a-fA-F]{2})", parsed.query):
            return None
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=16)
        query = dict(pairs)
        if visitor and query.get("trash", "0") != "0":
            return None
        if len(query) != len(pairs):
            return None
        allowed = {"volume_generation"} if scoped else set()
        if logical == "/api/explorer":
            allowed |= {"path", "trash", "offset", "search", "sort", "order"}
        elif logical in {"/api/files", "/api/trash", "/api/owner/uploads"}:
            allowed.add("offset")
        elif logical.endswith("/preview"):
            allowed.add("kind")
            if query.get("kind") not in {"thumbnail", "text"}:
                return None
        elif method == "PUT":
            allowed.add("offset")
            if "offset" not in query:
                return None
        if not set(query) <= allowed:
            return None
        for key, value in query.items():
            if any(ord(c) < 32 for c in value) or "\x7f" in value:
                return None
            if key == "offset" and not re.fullmatch(r"[0-9]{1,18}", value):
                return None
            if key == "volume_generation" and not re.fullmatch(_ID, value):
                return None
            if key == "trash" and value not in {"0", "1"}:
                return None
            if key == "sort" and value not in {"name", "mtime", "type", "size"}:
                return None
            if key == "order" and value not in {"asc", "desc"}:
                return None
        return suffix + ("?" + parsed.query if parsed.query else "")
    except (ValueError, UnicodeError, TypeError):
        return None


def validate_body(method: str, suffix: str, body: bytes) -> bool:
    """Additional length/shape limits after map_request accepted the route."""
    if map_request(method, "/exchange" + suffix, "owner") is None or not isinstance(body, (bytes, bytearray, memoryview)):
        return False
    if method in {"GET", "HEAD"}:
        return len(body) == 0
    if method == "PUT":
        return len(body) <= MAX_UPLOAD_BYTES
    if method == "POST" and len(body) <= MAX_JSON_BYTES:
        try:
            return isinstance(json.loads(bytes(body)), dict)
        except (ValueError, UnicodeError, RecursionError):
            return False
    return False


class GuardStorage:
    map_request = staticmethod(map_request)
    validate_body = staticmethod(validate_body)
