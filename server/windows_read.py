"""Small, in-memory, read-only Windows jobs. The worker never interprets commands."""
import base64
import hashlib
import json
import re
import secrets
import socket
import struct
import threading
import time

ADDRESS = "\0tid.monitor.read.v1"
MAX_REPLY = 1100000
LIFETIME = 90
KINDS = ("monitors", "monitor_capture", "recovery_readiness")
NAMES = {"pc_status", "windows_job_prepare", "windows_job_result", "windows_job_screenshot"}


def fetch(packet):
    try:
        import pwd
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(6)
            conn.connect(ADDRESS)
            peer = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            allowed = set()
            for name in ("tid-web", "timenti-session-guard"):
                try:
                    allowed.add(pwd.getpwnam(name).pw_uid)
                except KeyError:
                    pass
            if peer[1] not in allowed:
                raise ValueError("Unexpected Windows reader")
            conn.sendall(json.dumps(packet).encode() + b"\n")
            with conn.makefile("rb") as stream:
                raw = stream.readline(MAX_REPLY + 1)
            if not raw.endswith(b"\n") or len(raw) > MAX_REPLY:
                raise ValueError("Windows reader unavailable")
            return json.loads(raw)
    except (OSError, KeyError, ValueError, ImportError) as error:
        raise ValueError("Check the local Guard reader, paired Windows agent and USB network") from error


def status():
    state = fetch({"kind": "status"})
    if (not isinstance(state, dict) or type(state.get("online")) is not bool
            or state.get("state") not in ("unknown", "inactive", "locked", "logon", "unlocked")):
        raise ValueError("Invalid console report")
    return {"agent_online": state["online"], "console_state": state["state"] if state["online"] else "unknown",
            "verified": state["online"] and state["state"] in ("locked", "logon", "unlocked"), "unlock_available": False}


def validate(params):
    kind = params.get("kind")
    if kind not in KINDS:
        raise ValueError("Only read-only Windows reports are available")
    if kind == "monitor_capture":
        if set(params) != {"kind", "monitor"} or type(params["monitor"]) is not int or not 1 <= params["monitor"] <= 999:
            raise ValueError("Choose a display id from the monitors report")
    elif set(params) != {"kind"}:
        raise ValueError("Unexpected report arguments")


def run(params):
    kind = params["kind"]
    if kind == "recovery_readiness":
        return status(), None
    if kind == "monitor_capture" and status()["console_state"] != "unlocked":
        raise ValueError("No verified, unlocked physical console")
    value = fetch(params)
    if kind == "monitors":
        return {"monitors": value["monitors"]}, None
    image = base64.b64decode(value["jpeg"], validate=True)
    if not (4 <= len(image) <= 768 * 1024 and image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9")):
        raise ValueError("Invalid screen image")
    return {"monitor": params["monitor"], "bytes": len(image), "sha256": hashlib.sha256(image).hexdigest()}, value["jpeg"]


def text_reply(data):
    return {"structuredContent": data, "content": [{"type": "text", "text": json.dumps(data)}]}


class Jobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}

    def _expire(self, key):
        with self.lock:
            self.rows.pop(key, None)

    def _worker(self, key, params):
        try:
            report, image = run(params)
            result = dict(state="completed", exit_code=0, stdout=json.dumps(report), stderr="",
                          report=report, artifact_ready=image is not None, image=image)
        except (ValueError, KeyError, TypeError, OSError):
            result = dict(state="failed", exit_code=1, stdout="", artifact_ready=False,
                          stderr="Report unavailable. Check connection, display id and active Windows console.")
        with self.lock:
            if key in self.rows:
                self.rows[key].update(result)

    def handle(self, name, params, owner):
        if name == "pc_status":
            if params:
                raise ValueError("Only the paired physical console is supported")
            return text_reply(status())
        if name == "windows_job_prepare":
            validate(params)
            key = secrets.token_hex(16)
            with self.lock:
                if len(self.rows) >= 16 or sum(r["state"] == "pending" for r in self.rows.values()) >= 2:
                    raise ValueError("Report queue is busy")
                self.rows[key] = dict(owner=owner, state="pending", kind=params["kind"],
                                      expires=time.monotonic() + LIFETIME, artifact_ready=False)
            timer = threading.Timer(LIFETIME, self._expire, (key,))
            timer.daemon = True
            timer.start()
            threading.Thread(target=self._worker, args=(key, dict(params)), daemon=True).start()
            return text_reply({"job_id": key, "kind": params["kind"], "state": "pending", "expires_in": LIFETIME})
        key = params.get("job_id")
        if (set(params) != {"job_id"} or not isinstance(key, str)
                or not re.fullmatch(r"[a-f0-9]{32}", key)):
            raise ValueError("Expected one job_id")
        with self.lock:
            entry = self.rows.get(key)
            if not entry or entry["owner"] != owner or entry["expires"] <= time.monotonic():
                raise ValueError("Report unavailable or expired")
            public = {k: v for k, v in entry.items() if k not in ("owner", "expires", "image")}
            result = text_reply(dict(public, job_id=key))
            if name == "windows_job_screenshot":
                if entry["kind"] != "monitor_capture" or not entry["artifact_ready"]:
                    raise ValueError("No completed monitor capture")
                result["content"].append({"type": "image", "mimeType": "image/jpeg", "data": entry["image"]})
            elif name != "windows_job_result":
                raise ValueError("Unknown read operation")
        return result


# Local monitor tools. No Windows command execution or remote network listener.
def monitor_call(name, params):
    import json
    import pwd
    import socket
    import struct
    if name not in ("monitor_list", "monitor_select", "monitor_point", "ping") or not isinstance(params, dict):
        raise ValueError("Invalid command")
    if name == "monitor_point":
        if (set(params) != {"monitor","revision","x","y"} or
                any(type(params[k]) is not int or not 0 <= params[k] <= 65535 for k in ("x","y")) or
                type(params["monitor"]) is not int or not 1<=params["monitor"]<=64 or
                not isinstance(params["revision"],str) or len(params["revision"])!=32 or
                any(c not in "0123456789abcdef" for c in params["revision"])):
            raise ValueError("Invalid monitor point")
    elif set(params) != ({"monitor", "revision"} if name == "monitor_select" else set()):
        raise ValueError("Call monitor_list first. Use its monitor id and revision.")
    if name == "monitor_select" and (type(params["monitor"]) is not int or
            not 1 <= params["monitor"] <= 64 or not isinstance(params["revision"], str) or
            len(params["revision"]) != 32 or any(c not in "0123456789abcdef" for c in params["revision"])):
        raise ValueError("Invalid display selection")
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(26)
        conn.connect("\0tid.monitor.control.v1")
        if struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != pwd.getpwnam("tid-web").pw_uid:
            raise ValueError("Unexpected monitor service")
        conn.sendall(json.dumps({"tool": name, **params}).encode() + b"\n")
        with conn.makefile("rb") as stream:
            raw = stream.readline(65537)
        if not raw.endswith(b"\n") or len(raw) > 65536:
            raise ValueError("Display service unavailable")
        result = json.loads(raw)
        if "error" in result:
            raise ValueError(result["error"])
        return result
