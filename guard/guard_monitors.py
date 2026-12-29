"""Windows monitor capture for the owner-only NanoKVM session."""
import asyncio
import base64
import ipaddress
import json
import os
from pathlib import Path
import re

import aiohttp

_AGENT_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_MAX_JPEG = 768 * 1024
_IN_FLIGHT = asyncio.Semaphore(2)
# New installations supply a CIDR explicitly. The board-specific release builder
# pins the previous installation's default and exact Unix peer independently.
LEGACY_USB_CIDR = None
MONITOR_PEER = "tid-guard"


def monitor_target(path, query):
    if path == "/guard/monitors/topology" and not query:
        return "/topology", "application/json", 32768

    if path == "/guard/monitors/list" and not query:
        return "/list", "application/json", 16 * 1024
    if path == "/guard/monitors/frame" and re.fullmatch(r"monitor=[1-9][0-9]{0,2}", query):
        return "/frame?" + query, "image/jpeg", _MAX_JPEG
    return None


def monitor_input(body):
    if not body or len(body) > 1024:
        return None
    try:
        values = json.loads(body)
    except (ValueError, UnicodeError):
        return None
    if isinstance(values, dict) and len(values) == 1 and values.get("release") is True:
        return values
    limits = {"monitor": (1, 999), "x": (0, 65535), "y": (0, 65535),
              "buttons": (0, 7), "wheelX": (-4, 4), "wheelY": (-4, 4)}
    if not isinstance(values, dict) or values.keys() != limits.keys():
        return None
    if any(type(values[key]) is not int or not low <= values[key] <= high
           for key, (low, high) in limits.items()):
        return None
    return values


async def _usb_monitor(http,address,legacy):
    """An old agent returns 403. A TID Host agent must have a live per-PC grant."""
    import socket, struct, pwd, secrets, hmac, hashlib
    nonce=secrets.token_hex(24)
    async with http.get(f"http://{address}:8765/tid-host",headers={"X-TID-Challenge":nonce},allow_redirects=False,
                        timeout=aiohttp.ClientTimeout(total=2)) as r:
        if r.status==403:return legacy
        if r.status!=200 or r.content_length!=32:return None
        proof=r.headers.get("X-TID-Proof","")
        if not re.fullmatch("[a-f0-9]{64}",proof):return None
        did=await r.content.readexactly(32)
        if not re.fullmatch(b'[a-f0-9]{32}',did):return None
    def resolve():
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as con:
            con.settimeout(1)
            con.connect('\0tid-host-monitor-v1')
            uid=struct.unpack('3i',con.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
            if pwd.getpwuid(uid).pw_name not in ('tid-storage','timenti-exchange'):return None
            con.sendall(did)
            key=con.recv(64,socket.MSG_WAITALL).decode('ascii')
            if not _AGENT_TOKEN.fullmatch(key):return None
            expected=hmac.new(key.encode('ascii'),did+b':'+nonce.encode('ascii'),hashlib.sha256).hexdigest()
            return key if hmac.compare_digest(proof,expected) else None
    return await asyncio.to_thread(resolve)


def _keyboard_sample(value):
    flags = ("capsLock", "numLock", "scrollLock")
    if (not isinstance(value, dict) or set(value) != {"layout", *flags}
            or not isinstance(value["layout"], str)
            or not re.fullmatch("[a-f0-9]{8}", value["layout"])
            or value["layout"].endswith("0000")
            or any(type(value[f]) is not bool for f in flags)):
        return None
    return dict(value, languageId=value["layout"][-4:])


# Web desktop only. No path for MCP, the file portal or a legacy monitor.
CLIP_CHUNK = 384 * 1024
CLIP_MAX = 8 * 1024 * 1024

def _clip_bytes(payload, size):
    import base64
    if not isinstance(payload, str) or len(payload) != (size + 2) // 3 * 4:
        return False
    try:
        return len(base64.b64decode(payload, validate=True)) == size
    except ValueError:
        return False

def _clip_valid(packet, offset, reply=False, copy=False):
    if not isinstance(packet, dict):
        return False
    total = packet.get('total')
    if type(total) is not int or not offset < total <= CLIP_MAX or packet.get('format') not in ('png','text'):
        return False
    length = min(CLIP_CHUNK, total-offset)
    if reply and (set(packet) != {'ok','format','next','total','data'} or packet['ok'] is not True
                  or type(packet['next']) is not int or packet['next'] != offset+length):
        return False
    return _clip_bytes(packet.get('data'), length if not reply or copy else 0)

async def clipboard_request(http, body, scope, eligible):
    if len(body) > CLIP_CHUNK*4//3 + 1024:
        return 413, None
    try:
        event = json.loads(body)
    except (ValueError, RecursionError):
        return 400, None
    if not isinstance(event, dict) or event.get('op') not in ('copy','paste'):
        return 400, None
    copy = event['op']=='copy'
    offset = event.get('offset')
    if (type(offset) is not int or not 0 <= offset < CLIP_MAX or offset%CLIP_CHUNK
        or not isinstance(event.get('id'),str) or not re.fullmatch('[a-f0-9]{32}',event['id'])
        or set(event) != ({'op','id','offset'} if copy else {'op','id','offset','format','total','data'})
        or not copy and not _clip_valid(event, offset)):
        return 400, None
    event['id'] = scope + event['id']
    if not eligible():
        return 403, None
    status, result = await monitor_response(http, ('/clipboard','application/json',CLIP_CHUNK*4//3+1024),
                                            event, clip_check=eligible)
    if status != 200 or not _clip_valid(result, offset, True, copy):
        return 409, None
    if not copy and (result['total']!=event['total'] or result['format']!=event['format']):
        return 502, None
    return 200, result

async def monitor_response(http, target, event=None, *, verify_pointer=False, keyboard=False, clip_check=None):
    address = os.environ.get("NANOKVM_MONITOR_AGENT_IP", "")
    try:
        network = ipaddress.IPv4Network(os.environ.get("TID_MONITOR_USB_CIDR", LEGACY_USB_CIDR or ""))
        agent = ipaddress.IPv4Address(address)
        if (not 24 <= network.prefixlen <= 30 or not any(network.subnet_of(ipaddress.IPv4Network(n))
                for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
                or agent not in network or agent in (network.network_address, network.broadcast_address)):
            return 503, None
        token = Path(os.environ["CREDENTIALS_DIRECTORY"], "monitor-token").read_text().strip()
        if not _AGENT_TOKEN.fullmatch(token):
            return 503, None
    except (ValueError, KeyError, OSError):
        return 503, None

    path, content_type, limit = target
    if path == '/clipboard' and clip_check is None:
        return 403, None
    async with _IN_FLIGHT:
        try:
            try:
                token=await _usb_monitor(http,address,None if clip_check else token)
            except (OSError,KeyError,ValueError,asyncio.IncompleteReadError):
                return 503,None
            if not token or (clip_check and not clip_check()):return 403,None
            options = {}
            method = "GET"
            if event is not None:
                method = "POST"
                options["json"] = event
            headers={"Authorization": "Bearer " + token}
            if keyboard and path == "/topology" and method == "GET":
                headers["X-TID-Keyboard"] = "1"
            if verify_pointer and path == "/input":
                headers["X-TID-Verify-Pointer"] = "1"
            async with http.request(
                method,
                f"http://{address}:8765{path}",
                headers=headers,
                allow_redirects=False,
                timeout=(aiohttp.ClientTimeout(total=4, sock_connect=1.5)
                         if path == "/topology" and method == "GET"
                         else aiohttp.ClientTimeout(total=20 if path == "/topology" else 2)),
                **options,
            ) as response:
                if verify_pointer and path == "/input" and response.status == 503:
                    return 503, {"reason": _pointer_error(response.headers.get("X-TID-Pointer"))}
                if response.status == 404:
                    return 404, None
                if response.status != 200 or response.content_type != content_type:
                    return 502, None
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        return 502, None
        except (aiohttp.ClientError, TimeoutError):
            return 503, None

    if path == "/clipboard":
        try:
            return 200, json.loads(data)
        except (ValueError, RecursionError):
            return 502, None
    if path == "/console":
        try:
            info = json.loads(data)
            if (isinstance(info, dict) and set(info) == {"state"} and
                    info["state"] in ("inactive", "unknown", "locked", "unlocked")):
                return 200, info
        except (ValueError, TypeError):
            pass
        return 502, None
    if path == "/topology":
        try:
            state = json.loads(data)
            mode = state["mode"]
            if keyboard and event is None and isinstance(state,dict) and "monitors" in state:
                sample = _keyboard_sample(state.pop("keyboard", None))
            else:
                sample = None
            if set(state) == {"mode"}:
                if mode is None or type(mode) is int and mode in (1, 2, 3):
                    return 200, state
                return 502, None
            if set(state) - {"rotation", "projection"} != {"mode", "revision", "monitors", "reason"}:
                return 502, None
            if "rotation" in state and (state["reason"] != "mirrored" or
                    type(state["rotation"]) is not int or state["rotation"] not in (0, 90, 180, 270)):
                return 502, None
            revision, monitors, reason = state["revision"], state["monitors"], state["reason"]
            if (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision) or
                    not isinstance(monitors, list) or len(monitors) > 64 or
                    reason not in ("ready", "hdmi_unidentified", "hdmi_duplicated", "mirrored")):
                return 502, None
            for index, monitor in enumerate(monitors, 1):
                if (not isinstance(monitor, dict) or set(monitor) != {"id", "name", "hdmi"} or
                        type(monitor["id"]) is not int or monitor["id"] != index or
                        not isinstance(monitor["name"], str) or not 1 <= len(monitor["name"]) <= 120 or
                        type(monitor["hdmi"]) is not bool):
                    return 502, None
            if monitors:
                if (type(mode) is not int or not 1 <= mode <= len(monitors) or
                        monitors[-1]["hdmi"] != (reason != "mirrored") or any(m["hdmi"] for m in monitors[:-1])):
                    return 502, None
            elif mode is not None or reason == "mirrored":
                return 502, None
            if "projection" in state:
                size = state["projection"]
                if (reason != "ready" or not monitors or monitors[mode-1]["hdmi"] or
                        not isinstance(size, list) or len(size) != 2 or
                        any(type(n) is not int or not 1 <= n <= 32768 for n in size)):
                    return 502, None
            if sample is not None:
                state["keyboard"] = sample
            return 200, state
        except (ValueError, TypeError, KeyError):
            return 502, None
    if verify_pointer:
        try:
            ack = json.loads(data)
        except (ValueError, UnicodeError):
            return 502, None
        if not isinstance(ack, dict) or set(ack) != {"ok"} or ack["ok"] is not True:
            return 502, None
    if event is not None:
        return 200, {"ok": True}
    if content_type == "image/jpeg":
        if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            return 502, None
        return 200, {"jpeg": base64.b64encode(data).decode("ascii")}
    try:
        screens = json.loads(data)
        if not isinstance(screens, list) or len(screens) > 24:
            return 502, None
        mounts = []
        ids = set()
        for screen in screens:
            for field in ("id", "width", "height"):
                if type(screen[field]) is not int or screen[field] <= 0:
                    return 502, None
            if screen["id"] in ids or screen["id"] > 999:
                return 502, None
            ids.add(screen["id"])
            mounts.append({field: screen[field] for field in ("id", "width", "height")})
        return 200, {"monitors": mounts}
    except (ValueError, TypeError, KeyError):
        return 502, None


def _pointer_error(reason):
    return {
        "position-denied": "Windows denied cursor positioning",
        "position-failed": "Windows could not move the cursor. Check the foreground window before new input.",
        "position-unverified": "Windows could not verify cursor position",
        "position-changed": "Cursor position did not match the target. Check the foreground window before new input.",
    }.get(reason, "Monitor agent could not confirm pointer input")


# TID monitor control: local broker, shared with the desktop menu.
async def monitor_command(http, packet):
    if packet == {"tool": "ping"}:
        return {"ready": True}
    if not isinstance(packet, dict):
        raise ValueError("Invalid request")
    event = None
    if packet.get("tool") == "monitor_point":
        # Internal only. The caller cannot address arbitrary Windows displays,
        # inject buttons or choose an input endpoint.
        if (set(packet) != {"tool","revision","monitor","x","y"} or
                type(packet["monitor"]) is not int or not 1 <= packet["monitor"] <= 64 or
                not isinstance(packet["revision"], str) or not re.fullmatch("[a-f0-9]{32}",packet["revision"]) or
                any(type(packet[k]) is not int or not 0 <= packet[k] <= 65535 for k in ("x","y"))):
            raise ValueError("Invalid pointer coordinates")
        status, console = await monitor_response(http, ("/console", "application/json", 128))
        if status != 200 or not console:
            return {"error": "Console unavailable"}
        if console.get("state") == "locked":
            return {"native": True}
        if console.get("state") != "unlocked":
            return {"error": "Console unavailable"}
        current = await monitor_command(http, {"tool":"monitor_list"})
        if current.get("mode") != packet["monitor"] or current.get("revision") != packet["revision"]:
            return {"error":"Display changed before movement"}
        move = dict(monitor=999,x=packet["x"],y=packet["y"],buttons=0,wheelX=0,wheelY=0)
        code, result = await monitor_response(http, ("/input", "application/json", 256), move, verify_pointer=True)
        if code == 503 and result:
            return {"error":result["reason"]}
        if code == 404:
            return {"error":"Monitor geometry unavailable"}
        if code != 200 or not result or result.get("ok") is not True:
            return {"error":"Pointer unavailable"}
        return {"ok":True}
    if packet != {"tool": "monitor_list"}:
        if (set(packet) != {"tool", "monitor", "revision"} or packet["tool"] != "monitor_select" or
                type(packet["monitor"]) is not int or not 1 <= packet["monitor"] <= 64 or
                not isinstance(packet["revision"], str) or not re.fullmatch("[a-f0-9]{32}", packet["revision"])):
            raise ValueError("Invalid display selection")
        status, console = await monitor_response(http, ("/console", "application/json", 128))
        if status != 200 or console.get("state") != "unlocked":
            return {"error": "Console unavailable or locked"}
        event = {"mode": packet["monitor"], "revision": packet["revision"]}
    target = monitor_target("/guard/monitors/topology", "")
    status, state = await monitor_response(http, target, event, keyboard=event is None)
    if status != 200 or not state or "monitors" not in state:
        return {"error": "TID Host unavailable"}
    if event and (event["revision"] != state["revision"] or event["mode"] != state["mode"]):
        return {"error": "Display list changed. Call monitor_list again."}
    return state


async def monitor_service(http):
    import pwd
    import socket
    import struct
    uid = pwd.getpwnam(MONITOR_PEER).pw_uid
    lock = asyncio.Lock()

    async def accept(reader, writer):
        try:
            sock = writer.get_extra_info("socket")
            if struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != uid:
                return
            async with asyncio.timeout(2):
                line = await reader.readline()
                if not line.endswith(b"\n") or len(line) > 256:
                    return
            if lock.locked():
                result = {"error": "Display switch in progress"}
            else:
                async with lock, asyncio.timeout(24):
                    result = await monitor_command(http, json.loads(line))
            writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        except (ValueError, KeyError, TypeError, OSError, TimeoutError):
            return
        finally:
            writer.close()
    return await asyncio.start_unix_server(accept, path="\0tid.monitor.control.v1", limit=256)
