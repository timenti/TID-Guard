"""Interactive Windows reports. No remote command, script or login operation."""
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import ssl
import threading
import time

import nanokvm_transfer as transfer

NAMES = {"windows_job_prepare", "windows_job_result", "windows_job_screenshot"}
LOCK = threading.Lock()
JOBS = {}


def prepare(args):
    kind = args.get("kind")
    if set(args) != {"kind"} or kind not in ("monitors", "monitor_capture"):
        raise ValueError("Choose inventory or a local, manually approved monitor capture")
    with LOCK:
        now = time.monotonic()
        for old, entry in list(JOBS.items()):
            if now - entry[1] > 1800:
                del JOBS[old]
        if len(JOBS) >= 32:
            raise ValueError("Report limit reached")
        key = secrets.token_hex(12)
        image = kind == "monitor_capture"
        name = "report-" + key + (".jpg" if image else ".json")
        cert = (transfer.TICKETS / "usb.crt").read_text(encoding="ascii")
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()
        ticket = transfer.issue({"name": name, "direction": "from_pc"})
        code = base64.b64encode(json.dumps([kind, ticket["url"], fingerprint]).encode()).decode()
        JOBS[key] = (name, now, kind)
        print("\nWindows Report · " + kind + " · " + key + "\n"
              "Только для локального Report.cmd. Не передавайте код в чат.\n" + code, flush=True)
        return {"job_id": key, "kind": kind, "state": "awaiting_local_approval",
                "expires_in_seconds": transfer.LIFETIME}


def result(args, image=False):
    key = args.get("job_id")
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{24}", key):
        raise ValueError("Invalid report ID")
    with LOCK:
        if key not in JOBS:
            raise ValueError("Unknown report in this run")
        name, issued, kind = JOBS[key]
    try:
        path = transfer.read_path(name)
        if not path.exists():
            raise FileNotFoundError
    except FileNotFoundError:
        if image:
            raise ValueError("No approved capture available")
        return {"job_id": key, "state": "expired" if time.monotonic()-issued >= transfer.LIFETIME
                else "awaiting_local_approval"}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024**2:
        raise ValueError("Invalid report")
    info = {"job_id": key, "state": "received", "kind": kind, "name": name}
    if kind == "monitor_capture":
        raw = path.read_bytes()
        if not raw.startswith(b"\xff\xd8") or not raw.endswith(b"\xff\xd9"):
            raise ValueError("Invalid JPEG")
        if image:
            return {"structuredContent": info, "content": [{"type": "image",
                     "mimeType": "image/jpeg", "data": base64.b64encode(raw).decode()}]}
    else:
        if image or path.stat().st_size > 16384:
            raise ValueError("This job is an inventory")
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
            raise ValueError("Invalid inventory")
        if not all(isinstance(row, dict) and set(row) == {"number", "width", "height"}
                   and all(type(v) is int and 0 < v <= 65536 for v in row.values()) for row in rows):
            raise ValueError("Invalid monitor")
        info["monitors"] = rows
    return info
