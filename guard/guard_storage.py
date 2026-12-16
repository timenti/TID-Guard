"""Guard routes for owner and permission-scoped guest Storage.

The owner may claim a new phone key once after physical approval. Existing secrets stay private.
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
    "/api/owner/uploads", "/api/grants",
}
_POST = {"/api/devices", "/api/folders", "/api/entries/action", "/api/uploads", "/api/grants",
         "/api/grants/revoke"}
_VOLUME_SUFFIX = re.compile(rf"/(?:explorer|capacity|files(?:/{_ID}/(?:download|preview|rename|delete|restore|purge))?|trash|uploads(?:/{_ID}(?:/(?:commit|abort))?)?|owner/uploads(?:/{_ID}/abort)?|folders|entries/action)\Z")


def _route(method: str, suffix: str) -> bool:
    if method in {"GET", "HEAD"}:
        return suffix in _READ or bool(re.fullmatch(rf"/api/(?:uploads/{_ID}|files/{_ID}/(?:download|preview))", suffix))
    if method == "PUT":
        return bool(re.fullmatch(rf"/api/uploads/{_ID}", suffix))
    if method == "POST":
        return suffix in _POST or bool(re.fullmatch(rf"/api/(?:uploads/{_ID}/(?:commit|abort)|owner/uploads/{_ID}/abort|files/{_ID}/(?:rename|delete|restore|purge))", suffix))
    return False


def map_request(method: str, target: str, role: str, *, guest_read=False, guest_files=False, guest_links=False, guest_devices=False) -> str | None:
    """Return upstream /api/... including validated query, or None on denial."""
    files = role == "guest" and guest_files is True
    visitor = role == "guest" and (files or (guest_read is True and method in {"GET", "HEAD"}))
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
        if visitor:
            read = method in {"GET", "HEAD"} and (
                logical in {"/api/volumes", "/api/preview-capabilities", "/api/preview/capabilities",
                            "/api/explorer", "/api/capacity", "/api/files"} or
                re.fullmatch(rf"/api/files/{_ID}/(?:download|preview)", logical))
            # Only volume-scoped file operations. Action and transfer ownership are
            # checked by GuestTransfers before a request can reach the file service.
            file_op = files and scoped and (
                (method == "POST" and logical in {"/api/folders", "/api/entries/action"}) or
                (method in {"POST", "GET", "PUT"} and
                 re.fullmatch(rf"/api/uploads(?:/{_ID}(?:/(?:commit|abort))?)?", logical)))
            links=files and guest_links and logical in ('/api/grants','/api/grants/revoke')
            clients=files and guest_devices and logical in ('/api/devices','/api/s3/config')
            if not (read or file_op or links or clients):
                return None
        if not _route(method, logical):
            return None
        if re.search(r"%(?![0-9a-fA-F]{2})", parsed.query):
            return None
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=16)
        query = dict(pairs)
        if visitor and not (files and scoped) and query.get("trash", "0") != "0":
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



# Storage uses one service account upstream. Never return its global queue to a guest.
class GuestTransfers:
    def __init__(self,scope=None):
        import uuid
        self.namespace = uuid.uuid4()
        self.pending = {}
        self.replacements = set()
        self.prefix='g.'+(scope or self.namespace.hex)+'.'

    def prepare(self, method, suffix, headers, body, delete, *, download=False, upload=False, transfers=False, links=False, devices=False):
        import uuid
        path = urlsplit(suffix).path
        links=bool(links and download)
        if path in ('/api/grants','/api/grants/revoke'):
            if not links:raise ValueError('sharing denied')
            if method=='GET':return ('links',None,None),body
            if method!='POST':raise ValueError('sharing denied')
            data=json.loads(body)
            if not isinstance(data,dict):raise ValueError('request')
            rid=data.get('request_id')
            if not isinstance(rid,str) or not re.fullmatch('[a-zA-Z0-9_-]{1,60}',rid):raise ValueError('request id')
            data['request_id']=self.prefix+rid
            return ('grant',None,None) if path=='/api/grants' else None,json.dumps(data).encode()
        if path in ('/api/devices','/api/s3/config') and (not devices or method!=('POST' if path=='/api/devices' else 'GET')):raise ValueError('device denied')
        if path=='/api/s3/config' and devices and method=='GET':
            return ('endpoint',None,None),body
        if path=='/api/devices' and devices and method=='POST':
            data=json.loads(body)
            if not isinstance(data,dict) or data.get('action') not in ('list','create','claim','revoke','block'):raise ValueError('owner only')
            return None,body
        if path == '/api/volumes' and method == 'GET':
            allowed={'read','browse','list'}
            if download:allowed.update({'preview','download'})
            if upload:allowed.update({'upload','mkdir','copy','restore'})
            if delete:allowed.update({'trash','purge','rename','move'})
            if upload and delete:allowed.add('replace')
            if links:allowed.add('share')
            return ('volumes', allowed, dict(transfers=transfers,links=links,connections=devices)), body
        if not download and path.endswith(('/preview','/download')):
            raise ValueError('download not granted')
        listing=method=='GET' and path.endswith('/uploads')
        if listing and not transfers:raise ValueError('transfers not granted')
        if not upload and not listing and (path.endswith('/folders') or '/uploads' in path):
            raise ValueError('upload not granted')
        if path.endswith('/entries/action'):
            data = json.loads(body)
            allowed = {'copy','restore'} if upload else set()
            if delete:
                allowed.update({'delete', 'purge','move','rename'})
            if data.get('action') not in allowed:
                raise ValueError('action not granted')
            rid = data.get('request_id')
            if not isinstance(rid, str) or not 1 <= len(rid) <= 100:
                raise ValueError('invalid request id')
            data['request_id'] = str(uuid.uuid5(self.namespace, path + ':' + rid))
            return None, json.dumps(data).encode()
        match = re.fullmatch(rf'/api/volumes/({_VOLUME})/uploads(?:/({_ID})(?:/(commit|abort))?)?', path)
        if not match:
            return None, body
        volume, uid, action = match.groups()
        scope = (volume, headers.get('x-volume-generation', ''))
        if volume != 'builtin' and not scope[1]:
            raise ValueError('volume generation required')
        if not uid and method == 'GET':
            return ('list', scope, None), body
        if not uid:
            if len(self.pending) >= 128:
                raise ValueError('too many unfinished uploads')
            data = json.loads(body)
            if 'replace_id' in data and not delete:
                raise ValueError('replacement requires deletion')
            rid = data.get('request_id')
            if not isinstance(rid, str) or len(rid) > 64:
                raise ValueError('request id required')
            data['request_id'] = str(uuid.uuid5(self.namespace, repr((scope, rid))))
            return ('replace' if 'replace_id' in data else 'begin', scope, None), json.dumps(data).encode()
        if (scope, uid) not in self.pending:
            raise ValueError('unknown transfer')
        if action=='commit' and (scope,uid) in self.replacements and not delete:
            raise ValueError('replacement requires deletion')
        return (action or method, scope, uid), body

    def listing(self, ticket):
        return {'ok': True, 'uploads': [row for (scope, _), row in self.pending.items()
                                        if scope == ticket[1]]}

    def observe(self, ticket, payload):
        action, scope, uid = ticket
        if not isinstance(payload, dict) or payload.get('ok') is not True:
            raise ValueError('invalid storage reply')
        if action=='endpoint':
            clean={k:payload[k] for k in ('ok','configured','endpoint','region') if k in payload}
            payload.clear();payload.update(clean)
            return
        if action=='links':
            filtered=[dict(r,request_id=r['request_id'][len(self.prefix):]) for r in payload['grants']
                      if r['request_id'].startswith(self.prefix)]
            payload.clear();payload.update(ok=True,grants=filtered)
            return
        if action=='grant':
            rid=payload['grant']['request_id']
            if not rid.startswith(self.prefix):raise ValueError('scope changed')
            payload['grant']['request_id']=rid[len(self.prefix):]
            return
        if action == 'volumes':
            payload['sections']=uid
            for volume in payload['volumes']:
                caps = volume.get('capabilities') or {}
                volume['browse_trash']=bool(caps.get('trash') or caps.get('restore'))
                volume['capabilities'] = {key: value is True and
                    key in scope for key,value in caps.items()}
            return
        row = payload['upload']
        actual = row['id']
        if not re.fullmatch(_ID, actual) or (uid is not None and actual != uid):
            raise ValueError('invalid transfer')
        key = (scope, actual)
        if action == 'abort' or (action == 'GET' and row['state'] in {'committed', 'aborted'}):
            self.pending.pop(key, None)
            self.replacements.discard(key)
        elif action in ('begin','replace') or key in self.pending:
            if action=='replace':self.replacements.add(key)
            self.pending[key] = {k: row[k] for k in ('id', 'state', 'size', 'name', 'path', 'sha',
                'offset', 'error_code', 'error_message') if k in row}
