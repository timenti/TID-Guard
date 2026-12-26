"""Private NanoKVM MCP extension. Standard input tools remain on the vendor MCP."""

from base64 import b64decode, b64encode
from contextlib import closing, ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingUnixStreamServer, StreamRequestHandler
import hmac
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
import nanokvm_hid
import nanokvm_media
import nanokvm_transfer
import nanokvm_control
import windows_read
import nanokvm_hid_reset
import nanokvm_observer
import nanokvm_observer_capture
import monitor_view


NATIVE_SOCKET = "/run/timenti-kvm-mcp/mcp.sock"
MCP_SOCKET = "/run/timenti-kvm-extra/mcp.sock"
POWER_SOCKET = "/run/timenti-kvm-power/atx.sock"
POWER_PIN = Path("/sys/class/gpio/gpio7/value")
RESET_PIN = Path("/sys/class/gpio/gpio35/value")
POWER_LED = Path("/sys/class/gpio/gpio75/value")
HDMI_WIDTH = Path("/proc/lt6911_info/width")
HDMI_INFO = HDMI_WIDTH.parent
CPU_FREQ = Path("/sys/devices/system/cpu/cpufreq/policy0")
THERMAL_ZONES = Path("/sys/class/thermal")
FILES = Path("/var/lib/timenti-kvm-files")
MAX_FILE = 128 * 1024
MAX_REQUEST = 256 * 1024
MAX_FILES = nanokvm_transfer.MAX_FILES
FILE_LOCK = threading.Lock()
POWER_LOCK = threading.Lock()
DESKTOP_LOCK = threading.Lock()
LAST_PULSE = -10.0


def schema(fields=None, required=()):
    return {
        "type": "object", "properties": fields or {},
        "required": list(required), "additionalProperties": False,
    }


def tool(name, description, input_schema, read_only=False, destructive=False, idempotent=False):
    return {"name": name, "description": description, "inputSchema": input_schema, "annotations": {
        "readOnlyHint": read_only, "destructiveHint": destructive,
        "idempotentHint": idempotent, "openWorldHint": False,
    }}


CONFIRM = {
    "confirm": {"type": "boolean", "description": "True only after explicit user approval of this exact action."}
}
NAME = {"type": "string", "description": "A single filename within the private NanoKVM folder."}
ENCODING = {"type": "string", "enum": ["utf8", "base64"]}
TOOLS = [
    tool("monitor_list", "List selectable TID Host displays, active mode and revision. IDs differ from Windows capture IDs.", schema(), read_only=True),
    tool("monitor_select", "Switch HDMI and return an upright JPEG. Check screenshot_ok, then use full upright normalized coordinates. Use the latest monitor_list id and revision. Check the returned mode before input.",
         schema({"monitor": {"type": "integer", "minimum": 1, "maximum": 64},
                 "revision": {"type": "string", "pattern": "^[a-f0-9]{32}$"}}, ["monitor", "revision"])),
    tool("hid_key_sequence", "Send a bounded sequence of keyboard shortcuts. Each shortcut is pressed and released before the next. "
         "Use only after checking the target screen and focus. Maximum 12 shortcuts.",
         schema({"steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": schema({
             "keys": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string"}},
             "holdMs": {"type": "integer", "minimum": 20, "maximum": 1000},
             "pauseMs": {"type": "integer", "minimum": 0, "maximum": 1000}}, ["keys"])},
             "focus_verified": {"type": "boolean"}}, ["steps", "focus_verified"])),
    tool("hid_drag", "Hold the left button at the current pointer, move through relative steps, then always attempt release. "
         "Each axis range is -127 to 127 HID counts. Verify the pointer is on the drag target first.",
         schema({"steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": schema({
             "dx": {"type": "integer", "minimum": -127, "maximum": 127},
             "dy": {"type": "integer", "minimum": -127, "maximum": 127}}, ["dx", "dy"])},
             "focus_verified": {"type": "boolean"}}, ["steps", "focus_verified"])),
    tool("hid_release", "Send neutral reports to the KVM keyboard and relative mouse. Useful after an interrupted KVM input action.", schema()),
    tool("device_health", "Read NanoKVM CPU load and frequency, RAM, storage, temperature, and HDMI input timing. "
         "HDMI input FPS is the source timing, independent of browser playback FPS. No hardware settings change.",
         schema(), read_only=True),
    tool("host_power_status", "Read LED and HDMI. Optional waitFor checks both signals twice on the KVM. "
         "Require matched=true. Video is not proof of login. No buttons are pressed.",
         schema(monitor_view.POWER_QUERY), read_only=True),
    tool("host_power_on", "Short ATX power press only if LED is off and no HDMI signal is present.",
         schema()),
    tool("host_shutdown", "Request shutdown via a short ATX power-button press. The target OS determines its effect.",
         schema(CONFIRM, ["confirm"]), destructive=True),
    tool("host_hard_reset", "Press physical Reset. This immediately restarts the host and can lose unsaved work.",
         schema(CONFIRM, ["confirm"]), destructive=True),
    tool("host_force_power_off", "Hold physical Power for 5 seconds and release. Can lose unsaved work.",
         schema(CONFIRM, ["confirm"]), destructive=True),
    tool("file_list", "List files in the private transfer folder on the NanoKVM.",
         schema(), read_only=True),
    tool("file_archive", "Move a private transfer file into reversible private archival storage. "
         "Keeps its bytes and logical filename readable through file_read and downloads; frees an active slot.",
         schema({'name': NAME}, ['name']), idempotent=True),
    tool("file_restore", "Restore an archived private file to active transfer storage without overwriting another file.",
         schema({'name': NAME}, ['name']), idempotent=True),
    tool("file_read", "Read a file from the private NanoKVM transfer folder, up to 128 KiB.",
         schema({"name": NAME, "encoding": ENCODING}, ["name", "encoding"]),
         read_only=True),
    tool("file_read_chunk", "Read up to 48 KiB of a larger private file as base64. Continue with next_offset until eof.",
         schema({"name": NAME, "offset": {"type": "integer", "minimum": 0},
                 "length": {"type": "integer", "minimum": 1, "maximum": nanokvm_transfer.MAX_CHUNK}},
                ["name", "offset", "length"]),
         read_only=True),
    tool("file_write", "Create a file in the private NanoKVM transfer folder, up to 128 KiB. Never overwrites.",
         schema({"name": NAME, "encoding": ENCODING,
                 "data": {"type": "string"}}, ["name", "encoding", "data"])),
    tool("file_transfer_ticket", "Create a one-use USB HTTPS URL for upload up to 64 MiB or download up to 512 MiB. "
         "Downloads support the Range header. Use a new ticket when resuming. "
         "Use curl with the supplied pinned public key. The URL expires after three minutes. Treat the URL as a secret.",
         schema({"name": NAME, "direction": {"type": "string", "enum": ["to_pc", "from_pc"]}}, ["name", "direction"])),
    tool("file_assemble", "Join uploaded parts in order and publish the resulting file only if its SHA-256 matches. "
         "Use up to 32 separate uploads, each at most 64 MiB, and at most 512 MiB total. Parts are retained for retry.",
         schema({"name": NAME, "parts": {"type": "array", "minItems": 1, "maxItems": 32, "items": NAME},
                 "sha256": {"type": "string"}}, ["name", "parts", "sha256"])),
    tool("windows_show_windows", "Open Windows Task View through USB keyboard and return a fresh screenshot. "
         "Select the desired window only after identifying its thumbnail in the screenshot.",
         schema()),
    tool("windows_open_run", "Open Windows Run and return a fresh frame. Does not type or submit anything.", schema()),
    tool("pc_status", "Read the paired physical Windows console state. No profiles or unlock capability.",
         schema(), read_only=True),
    tool("windows_job_prepare", "Start one read-only Windows report. Capture needs an id from monitors. "
         "No command is returned or required. Poll windows_job_result.",
         schema({"kind": {"type": "string", "enum": list(windows_read.KINDS)},
                 "monitor": {"type": "integer", "minimum": 1, "maximum": 999}}, ["kind"])),
    tool("windows_job_result", "Read a report without starting it again. Exit code refers to the report adapter.",
         schema({"job_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"}}, ["job_id"]), read_only=True),
    tool("windows_job_screenshot", "Return the JPEG of an already completed monitor_capture job.",
         schema({"job_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"}}, ["job_id"]), read_only=True),
    tool("iso_status", "Check the virtual drive and the ISO download or verification on NanoKVM.",
         schema(), read_only=True),
    tool("iso_download", "Download an ISO from an official supported HTTPS publisher directly onto NanoKVM. "
         "Requires the publisher SHA-256. Starts a background download; use iso_status to check progress.",
         schema({"name": NAME, "url": {"type": "string"}, "sha256": {"type": "string"}},
                ["name", "url", "sha256"])),
    tool("iso_verify", "Recompute the SHA-256 of a local ISO on NanoKVM and compare with the publisher digest.",
         schema({"name": NAME, "sha256": {"type": "string"}}, ["name", "sha256"])),
    tool("iso_attach", "Present a verified ISO to the attached PC as a read-only virtual CD-ROM. "
         "Does not restart the PC, adjust boot order, or start installation.",
         schema({"name": NAME, **CONFIRM}, ["name", "confirm"])),
    tool("iso_eject", "Eject the ISO attached by this MCP, once the PC no longer needs it.",
         schema(CONFIRM, ["confirm"])),
]
TOOLS.extend(nanokvm_hid_reset.TOOLS)
TOOLS.extend(nanokvm_observer.TOOLS)
EXTRA = {item["name"] for item in TOOLS}
POWER = {name for name in EXTRA if name.startswith("host_")}
DESKTOP = {"windows_show_windows", "windows_open_run"}
MEDIA_ROOT = {"iso_attach", "iso_eject"}
MEDIA_JOBS = {"iso_status", "iso_download", "iso_verify"}
HID_ROOT = {"hid_drag", "hid_release"}
CONFIRM_ACTIONS = {"host_shutdown", "host_hard_reset", "host_force_power_off"}


class UnixHTTPConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(NATIVE_SOCKET)


def host_state():
    led = POWER_LED.read_text().strip()
    if led not in {"0", "1"}:
        raise ValueError("Power LED state is unavailable")
    width = int(HDMI_WIDTH.read_text().strip())
    return {
        "power_led_on": led == "0", "hdmi_signal": width > 0,
        "state": "on" if led == "0" or width > 0 else "off_or_asleep",
    }


def read_number(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def cpu_counters():
    try:
        fields = [int(value) for value in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        return sum(fields), fields[3] + fields[4]
    except (OSError, ValueError, IndexError):
        return None


def device_health():
    before = cpu_counters()
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in {"MemTotal", "MemAvailable"}:
                memory[key] = int(value.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    sensors = {}
    for zone in sorted(THERMAL_ZONES.glob("thermal_zone*")):
        value = read_number(zone / "temp")
        if value is not None:
            sensors[zone.name] = value / 1000
    width = read_number(HDMI_INFO / "width")
    height = read_number(HDMI_INFO / "height")
    fps = read_number(HDMI_INFO / "fps")
    disk = shutil.disk_usage(nanokvm_media.ROOT)
    time.sleep(0.2)
    after = cpu_counters()
    cpu_load = None
    if before and after and after[0] > before[0]:
        total, idle = after[0] - before[0], after[1] - before[1]
        cpu_load = round(max(0, min(1, (total - idle) / total)) * 100, 1)
    return {
        "cpu": {"load_percent": cpu_load, "frequency_khz": read_number(CPU_FREQ / "scaling_cur_freq")},
        "memory": {"total_bytes": memory.get("MemTotal"), "available_bytes": memory.get("MemAvailable")},
        "iso_storage": {"total_bytes": disk.total, "free_bytes": disk.free},
        "temperatures_celsius": sensors,
        "hdmi_input": {"width": width, "height": height, "fps": fps, "signal": width > 0 if width is not None else None},
    }


def power_action(action, confirm):
    global LAST_PULSE
    with POWER_LOCK:
        state = host_state()
        if action == "host_power_status":
            return state
        if action not in POWER:
            raise ValueError("Unknown ATX action")
        if action in CONFIRM_ACTIONS and confirm is not True:
            raise ValueError("Explicit confirmation required. No button was pressed.")
        if action == "host_power_on" and state["state"] == "on":
            return {"button_pressed": False, "reason": "Host already appears to be on", **state}
        if action in CONFIRM_ACTIONS and state["state"] != "on":
            raise ValueError("Host power is not confirmed on. No button was pressed.")
        if time.monotonic() - LAST_PULSE < 5:
            raise ValueError("A recent ATX action is still settling. No button was pressed.")
        pin = RESET_PIN if action == "host_hard_reset" else POWER_PIN
        if pin.read_text().strip() != "0":
            raise ValueError("ATX line is busy. No button was pressed.")
        duration = 5.0 if action == "host_force_power_off" else 0.8
        LAST_PULSE = time.monotonic()
        try:
            pin.write_text("1")
            time.sleep(duration)
        finally:
            pin.write_text("0")
        return {"button_pressed": True, "seconds": duration, "before": state,
                "after": host_state()}


class PowerHandler(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(8)
        try:
            msg = json.loads(self.rfile.readline(1024))
            name = msg["name"]
            if name == nanokvm_observer_capture.ACTION:
                nanokvm_observer_capture.require_capture_peer(self.connection)
                data = nanokvm_observer_capture.capture(msg.get("params", {}))
            elif name in nanokvm_hid_reset.NAMES:
                data = nanokvm_hid_reset.action(name, msg.get("params", {}))
            elif name in MEDIA_ROOT:
                with nanokvm_control.usb_activity():
                    data = nanokvm_media.media_mount(name, msg.get("params", {}))
            elif name in HID_ROOT:
                with nanokvm_control.desktop_activity():
                    data = nanokvm_hid.action(name, msg.get("params", {}))
            else:
                data = power_action(name, msg.get("confirm"))
            result = {"ok": True, "data": data}
        except (ValueError, KeyError, OSError) as error:
            result = {"ok": False, "error": str(error)}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def _capture_reply(client, deadline):
    limit = nanokvm_observer_capture.MAX_REPLY_BYTES
    raw = bytearray()
    while b"\n" not in raw:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Observer capture broker deadline expired")
        client.settimeout(remaining)
        block = client.recv(min(65536, limit + 1 - len(raw)))
        if not block:
            raise ValueError("Observer capture broker reply was incomplete")
        raw.extend(block)
        if len(raw) > limit:
            raise ValueError("Observer capture broker reply exceeded its limit")
    line, _newline, trailing = raw.partition(b"\n")
    if trailing or time.monotonic() > deadline:
        raise ValueError("Observer capture broker reply was invalid or late")
    return line


def power_rpc(name, params):
    capture = name == nanokvm_observer_capture.ACTION
    timeout = 15
    if capture:
        requested = params.get("timeoutMs", 1000)
        if type(requested) is not int or not 1 <= requested <= 3000:
            raise ValueError("Invalid observer capture timeout")
        timeout = requested / 1000 + 1
    deadline = time.monotonic() + timeout
    with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as client:
        client.settimeout(timeout)
        client.connect(POWER_SOCKET)
        if capture:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("Observer capture broker deadline expired")
            client.settimeout(remaining)
        client.sendall(json.dumps({"name": name, "confirm": params.get("confirm"), "params": params}).encode() + b"\n")
        if capture:
            reply = json.loads(_capture_reply(client, deadline))
        else:
            with client.makefile("rb") as stream:
                reply = json.loads(stream.readline(4096))
    if not isinstance(reply, dict):
        raise ValueError("Invalid private broker reply")
    if not reply.get("ok"):
        raise ValueError(reply.get("error", "ATX action failed"))
    return reply["data"]


def file_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[\w][\w. -]{0,126}", name)
            or name.endswith((" ", "."))):
        raise ValueError("Supply a filename without directories or separators")
    return FILES / name


def file_action(name, params):
    if name in {'file_archive', 'file_restore'}:
        return nanokvm_transfer.archive_action(name, params)
    if name == "file_transfer_ticket":
        return nanokvm_transfer.issue(params)
    if name == "file_read_chunk":
        return nanokvm_transfer.read_chunk(params)
    if name == "file_assemble":
        return nanokvm_transfer.assemble(params)
    if name == "file_list":
        return nanokvm_transfer.list_files()
    path = file_name(params.get("name"))
    encoding = params.get("encoding")
    if encoding not in {"utf8", "base64"}:
        raise ValueError("Choose utf8 or base64 encoding")
    if name == "file_read":
        path = nanokvm_transfer.read_path(params.get('name'))
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                raise ValueError("File is unavailable or exceeds 128 KiB")
            data = stream.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ValueError("File exceeds 128 KiB")
        content = data.decode("utf8") if encoding == "utf8" else b64encode(data).decode("ascii")
        return {"name": path.name, "encoding": encoding, "data": content, "bytes": len(data)}
    data = params.get("data")
    if not isinstance(data, str):
        raise ValueError("File data must be a string")
    raw = data.encode("utf8") if encoding == "utf8" else b64decode(data, validate=True)
    if len(raw) > MAX_FILE:
        raise ValueError("File exceeds 128 KiB")
    with nanokvm_control.storage_activity(), FILE_LOCK:
        if sum(1 for _ in FILES.iterdir()) >= MAX_FILES:
            raise ValueError("Transfer folder limit reached")
        if os.path.lexists(nanokvm_transfer.ARCHIVE / path.name):
            raise ValueError('The logical filename already exists in the private archive')
        if shutil.disk_usage(FILES).free < len(raw) + nanokvm_transfer.MAX_BYTES:
            raise ValueError('Not enough transfer storage')
        with tempfile.NamedTemporaryFile(dir=FILES, prefix=".upload-") as staging:
            staging.write(raw)
            staging.flush()
            os.fsync(staging.fileno())
            os.link(staging.name, path)
    return {"name": path.name, "bytes": len(raw), "created": True}


class HTTPUnixServer(ThreadingUnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Never log client data or headers.
        pass

    def server_bind(self):
        super().server_bind()
        self.server_name = "localhost"




class MCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def lcd_request(self, name):
        # Notify about a request only. Never copy parameters or retain a frame.
        code={"move_mouse":"mouse","click_mouse":"mouse","hid_drag":"mouse",
              "scroll_mouse":"mouse","press_keys":"keys","type_text":"keys",
              "hid_key_sequence":"keys","screenshot":"shot","observe":"shot",
              "host_shutdown":"power","host_power_on":"power","host_hard_reset":"power",
              "host_force_power_off":"power","file_read":"down","file_read_chunk":"down",
              "file_write":"up","file_assemble":"up"}.get(name)
        if not code or not hasattr(socket,"AF_UNIX"):return
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
                sock.setblocking(False)
                sock.sendto(f"{code}:{time.monotonic():.3f}".encode("ascii"),"\0tid.lcd.activity.v1")
        except OSError:
            pass

    def log_message(self, message, *args):
        pass

    def reply(self, status, body, session=None):
        payload = json.dumps(body, ensure_ascii=False).encode("utf8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self.wfile.write(payload)

    def read_message(self):
        if self.command != "POST":
            return b"", {}
        count = int(self.headers.get("Content-Length", "0"))
        if not 0 < count <= MAX_REQUEST:
            raise ValueError("Request size is invalid")
        data = self.rfile.read(count)
        if len(data) != count:
            raise ValueError("Incomplete request")
        message = json.loads(data)
        if not isinstance(message, dict):
            raise ValueError("Expected an MCP request object")
        return data, message

    def handle_mcp(self):
        if self.path != "/api/mcp" or self.headers.get("Origin"):
            self.reply(404, {"error": "Unknown resource"})
            return
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), self.server.authorization.encode()):
            self.reply(401, {"error": "Missing MCP authorization"})
            return
        try:
            data, message = self.read_message()
        except (ValueError, OSError):
            self.reply(400, {"error": "Invalid MCP request"})
            return
        # The vendor requires initialize + a live session. Reply to modern
        # discovery probes in JSON-RPC, never advertise a stateless profile.
        if message.get("method") == "server/discover":
            rid = message.get("id")
            if message.get("jsonrpc") != "2.0" or type(rid) not in (str, int):
                self.reply(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
            else:
                self.reply(200, {"jsonrpc": "2.0", "id": rid,
                                 "error": {"code": -32601, "message": "Method not found"}})
            return
        params = message.get("params") or {}
        tool_name = params.get("name") if isinstance(params, dict) else None
        if message.get("method") == "tools/call" and (
                not isinstance(tool_name, str) or tool_name not in self.server.allowed):
            self.reply(200, {"jsonrpc": "2.0", "id": message.get("id"),
                             "error": {"code": -32602, "message": "Unavailable in this profile"}})
            return
        if message.get("method") == "tools/call" and tool_name in EXTRA:
            # Systemd credentials are a startup snapshot. The vendor validates
            # the current key/enabled state; never keep extra tools authorized
            # merely because an old snapshot still matches the request.
            if not self.native_authorized():
                nanokvm_observer.INSTANCE.close()
                self.reply(401, {"error": "Current NanoKVM MCP authorization is required"})
                return
            self.call_extra(message, tool_name, params.get("arguments") or {})
            return
        self.forward_native(data, message)

    def call_extra(self, message, name, params):
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        try:
            if not isinstance(params, dict):
                raise ValueError("Tool arguments must be an object")
            self.lcd_request(name)
            if name in windows_read.NAMES:
                scope = hashlib.sha256(self.server.authorization.encode() + b"\x00" +
                                       self.headers.get("Mcp-Session-Id", "").encode()).digest()
                result = self.server.windows_jobs.handle(name, params, scope)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            if name in {item['name'] for item in nanokvm_observer.TOOLS}:
                owner = hashlib.sha256(self.server.authorization.encode()).hexdigest()
                result = nanokvm_observer.handle(
                    name, params, self.capture_frame, owner,
                    authorization_valid=self.native_authorized)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            if name in DESKTOP:
                result = self.desktop_action(name, params)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            if name == "hid_key_sequence":
                result = self.key_sequence(params)
            elif name in HID_ROOT:
                with DESKTOP_LOCK:
                    result = power_rpc(name, params)
            elif name in ("monitor_list", "monitor_select"):
                with DESKTOP_LOCK:
                    if name == "monitor_list" and params:
                        if (not monitor_view.INSPECT_SCOPE.issubset(self.server.allowed)
                                or set(params) != {"desktop"} or params["desktop"] is not True):
                            raise ValueError("Desktop observation unavailable")
                        result = monitor_view.inspect_desktop(
                            windows_read.monitor_call, windows_read.status, power_rpc,
                            self.visual_capture, self.native_authorized)
                        self.reply(200, {"jsonrpc":"2.0","id":message["id"],"result":result})
                        return
                    if name == "monitor_select":
                        result = monitor_view.switch(windows_read.monitor_call, self.tid_capture, params)
                        self.reply(200, {"jsonrpc":"2.0","id":message["id"],"result":result})
                        return
                    result = windows_read.monitor_call(name, params)
            elif name == "device_health":
                result = device_health()
            elif name == "host_power_status":
                result = monitor_view.power_readback(power_rpc, params, self.native_authorized)
            elif name in POWER or name in MEDIA_ROOT or name in nanokvm_hid_reset.NAMES:
                result = power_rpc(name, params)
            elif name in MEDIA_JOBS:
                result = nanokvm_media.media_job(name, params)
            else:
                result = file_action(name, params)
            result = {"structuredContent": result,
                      "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
        except (ValueError, OSError, KeyError, TypeError) as error:
            result = {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})

    def capture_frame(self, arguments):
        if getattr(self.server, "snapshot_socket", False):
            if self.tid_enabled():
                return monitor_view.frame(windows_read.monitor_call,
                    lambda a: power_rpc(nanokvm_observer_capture.ACTION, a), arguments)
            return power_rpc(nanokvm_observer_capture.ACTION, arguments)
        return self.tid_screen(arguments)

    def tid_capture(self, args):
        return self.native_action("screenshot", args)

    def visual_capture(self, args):
        snapshot = None
        if getattr(self.server, "snapshot_socket", False) and "observe" in self.server.allowed:
            snapshot = lambda a: power_rpc(nanokvm_observer_capture.ACTION, a)
        return monitor_view.live_capture(snapshot, self.tid_capture, self.native_authorized, args)

    def tid_enabled(self):
        return "monitor_select" in self.server.allowed

    def tid_screen(self, args):
        if not self.tid_enabled():
            return self.tid_capture(args)
        return monitor_view.frame(windows_read.monitor_call, self.tid_capture, args)

    def native_action(self, name, arguments):
        timeout = 35
        if name == 'screenshot':
            requested = arguments.get('timeoutMs', 1000)
            if type(requested) is not int:
                requested = 1000
            timeout = (min(30000, max(100, requested)) + 2000) / 1000
        return self.native_rpc('tools/call', {"name": name, "arguments": arguments}, timeout=timeout)

    def native_authorized(self):
        try:
            self.native_rpc('ping', {}, timeout=3)
            return True
        except (ValueError, OSError, KeyError, TypeError):
            return False

    def native_rpc(self, method, params, timeout=35):
        session = self.headers.get("Mcp-Session-Id")
        if not session:
            raise ValueError("A live MCP session is required for this keyboard sequence")
        rpc_id = secrets.token_hex(8)
        request = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
        headers = {"Authorization": self.server.authorization, "Mcp-Session-Id": session,
                   "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if "MCP-Protocol-Version" in self.headers:
            headers["MCP-Protocol-Version"] = self.headers["MCP-Protocol-Version"]
        with closing(UnixHTTPConnection("localhost", timeout=timeout)) as connection:
            connection.request("POST", "/api/mcp", json.dumps(request), headers)
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError("Native NanoKVM input is unavailable")
            if "text/event-stream" in (response.getheader("Content-Type") or ""):
                for line in response:
                    if line.startswith(b"data:"):
                        result = json.loads(line[5:])
                        if result.get("id") == rpc_id:
                            break
                else:
                    raise ValueError("Native NanoKVM reply was incomplete")
            else:
                result = json.loads(response.read(4 * 1024 * 1024))
        if "result" not in result:
            raise ValueError("Native NanoKVM rejected the keyboard sequence")
        result = result["result"]
        if result.get("isError"):
            details = result.get("content") or [{}]
            raise ValueError(details[0].get("text", "Native NanoKVM action failed"))
        return result

    def key_sequence(self, params):
        steps = params.get("steps")
        if params.get("focus_verified") is not True or not isinstance(steps, list) or not 1 <= len(steps) <= 12:
            raise ValueError("Verify focus and supply 1 to 12 shortcuts")
        sequence = []
        for step in steps:
            if not isinstance(step, dict) or set(step) - {"keys", "holdMs", "pauseMs"}:
                raise ValueError("Unsupported shortcut fields")
            keys, hold, pause = step.get("keys"), step.get("holdMs", 50), step.get("pauseMs", 100)
            if (not isinstance(keys, list) or not 1 <= len(keys) <= 6
                    or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,23}", key) for key in keys)
                    or type(hold) is not int or not 20 <= hold <= 1000 or type(pause) is not int or not 0 <= pause <= 1000):
                raise ValueError("Invalid shortcut keys or timing")
            sequence.append((keys, hold, pause))
        if sum(hold + pause for _, hold, pause in sequence) > 5000:
            raise ValueError("Combined timing cannot exceed five seconds")
        with DESKTOP_LOCK, nanokvm_control.desktop_activity():
            for index, (keys, hold, pause) in enumerate(sequence):
                try:
                    self.native_action("press_keys", {"keys": keys, "holdMs": hold})
                except (ValueError, OSError, KeyError) as error:
                    raise ValueError(f"Shortcut {index + 1} did not confirm. Completed: {index}. {error}")
                time.sleep(pause / 1000)
        return {"shortcuts_completed": len(sequence), "all_completed": True}

    def desktop_action(self, name, params):
        if params:
            raise ValueError("No arguments expected")
        with DESKTOP_LOCK, nanokvm_control.desktop_activity():
            key = {"windows_show_windows": "Tab", "windows_open_run": "KeyR"}[name]
            self.native_action("press_keys", {"keys": ["MetaLeft", key], "holdMs": 60})
            info = {"keys_sent": True}
            time.sleep(0.6)
            try:
                frame = self.tid_screen({"quality": 45, "timeoutMs": 1600})
                image = [item for item in frame.get("content", []) if item.get("type") == "image"]
                info["screenshot_ok"] = bool(image)
            except (ValueError, KeyError, OSError):
                info["screenshot_ok"] = False
                image = []
            return {"structuredContent": info, "content": [{"type": "text", "text": json.dumps(info)}, *image]}

    def forward_native(self, data, message):
        params = message.get("params")
        if (message.get("method")=="tools/call" and isinstance(params,dict)
                and params.get("name") in monitor_view.VISUAL_ACTIONS
                and isinstance(params.get("arguments"),dict) and "visual" in params["arguments"]):
            if ("id" not in message or not monitor_view.VISUAL_SCOPE.issubset(self.server.allowed)
                    or not self.native_authorized()):
                self.reply(403,{"error":"Verified desktop, input and capture permissions required"})
                return
            try:
                with DESKTOP_LOCK:
                    self.lcd_request(params["name"])
                    result=monitor_view.visual_step(
                        windows_read.monitor_call,windows_read.status,self.native_action,
                        self.visual_capture,
                        nanokvm_control.desktop_activity,lambda: power_rpc("hid_release",{}),
                        params["name"],params["arguments"])
            except (ValueError,OSError,KeyError,TypeError,RuntimeError) as error:
                result={"isError":True,"content":[{"type":"text","text":str(error)}]}
            self.reply(200,{"jsonrpc":"2.0","id":message["id"],"result":result})
            return
        if (self.tid_enabled() and message.get("method") == "tools/call" and
                isinstance(params,dict) and "id" in message):
            name = params.get("name")
            args = params.get("arguments") or {}
            absolute = (name in ("move_mouse","click_mouse") and isinstance(args,dict) and
                        args.get("mode") == "absolute")
            if name == "screenshot" or absolute:
                started = time.monotonic()
                if not self.native_authorized():
                    self.reply(401, {"error":"Current NanoKVM MCP authorization is required"})
                    return
                try:
                    with DESKTOP_LOCK:
                        ready = time.monotonic()
                        self.lcd_request(name)
                        if absolute:
                            with nanokvm_control.desktop_activity():
                                result = monitor_view.absolute(windows_read.monitor_call,self.native_action,name,args)
                        else:
                            result = self.tid_screen(args)
                        monitor_view.timed_result(result, started, ready)
                except (ValueError,OSError,KeyError,TypeError,ImportError,RuntimeError) as error:
                    result = {"isError":True,"content":[{"type":"text","text":str(error)}]}
                self.reply(200, {"jsonrpc":"2.0","id":message["id"],"result":result})
                return
        if message.get("method") == "tools/call" and isinstance(params, dict) and params.get("name") in (
            "click_mouse", "move_mouse", "press_keys", "scroll_mouse", "type_text"
        ):
            with DESKTOP_LOCK, ExitStack() as guards:
                try:
                    guards.enter_context(nanokvm_control.desktop_activity())
                except (ValueError, OSError) as error:
                    if 'id' in message:
                        self.reply(200, {'jsonrpc': '2.0', 'id': message['id'], 'result': {
                            'isError': True, 'content': [{'type': 'text',
                                'text': 'Input was not started: ' + str(error)}]}})
                    else:
                        self.send_response(202)
                        self.end_headers()
                    return
                # Transport errors after dispatch remain uncertain. Only
                # acquiring the guard above is known to precede all input.
                self.exchange_native(data, message)
            return
        self.exchange_native(data, message)

    def exchange_native(self, data, message):
        headers = {k: self.headers[k] for k in
                   ("Accept", "Content-Type", "Authorization", "Mcp-Session-Id",
                    "MCP-Protocol-Version", "Last-Event-ID") if k in self.headers}
        with closing(UnixHTTPConnection("localhost", timeout=120)) as connection:
            connection.request(self.command, "/api/mcp", data or None, headers)
            response = connection.getresponse()
            if response.status==200 and message.get("method")=="tools/call":
                self.lcd_request(message["params"]["name"])
            if message.get("method") == "tools/list" and response.status == 200:
                self.reply_with_tool_list(message, response)
                return
            self.send_response(response.status)
            self.send_header("Connection", "close")
            for key in ("Content-Type", "Mcp-Session-Id", "MCP-Protocol-Version", "Cache-Control",
                        "WWW-Authenticate"):
                if response.getheader(key):
                    self.send_header(key, response.getheader(key))
            self.end_headers()
            try:
                while chunk := response.read1(32768):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    def reply_with_tool_list(self, message, response):
        session = response.getheader("Mcp-Session-Id")
        if "text/event-stream" in (response.getheader("Content-Type") or ""):
            for line in response:
                if line.startswith(b"data:"):
                    native = json.loads(line[5:])
                    if native.get("id") == message.get("id"):
                        break
            else:
                self.reply(502, {"error": "Native MCP tool list unavailable"})
                return
        else:
            native = json.loads(response.read(MAX_REQUEST))
        if isinstance(native.get("result", {}).get("tools"), list):
            if monitor_view.VISUAL_SCOPE.issubset(self.server.allowed):
                native["result"]["tools"] = [monitor_view.visual_schema(t) for t in native["result"]["tools"]]
            native["result"]["tools"] = [t for t in native["result"]["tools"] + TOOLS
                                           if t["name"] in self.server.allowed]
            if monitor_view.INSPECT_SCOPE.issubset(self.server.allowed):
                native["result"]["tools"] = [
                    dict(t, inputSchema=schema({"desktop": {
                        "type": "boolean", "enum": [True],
                        "description": "Include power, verified unlocked console and a fresh upright JPEG. "
                                       "Inspect focus before visual input. Omit for inventory only."
                    }})) if t["name"] == "monitor_list" else t
                    for t in native["result"]["tools"]]
        self.reply(200, native, session)

    do_GET = do_POST = do_DELETE = handle_mcp


def serve(address, cls, handler, permissions, configure=None):
    Path(address).unlink(missing_ok=True)
    with cls(address, handler) as server:
        if configure:
            configure(server)
        os.chmod(address, permissions)
        server.serve_forever()


def configure_mcp(server):
    credential = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "mcp-header"
    server.allowed = {"device_health", "observe_status"}
    server.authorization = credential.read_text().strip()
    if not server.authorization.startswith("Bearer nap_mcp_"):
        raise RuntimeError("Missing NanoKVM MCP credential")


if __name__ == "__main__":
    def stop(signum, frame):
        nanokvm_observer.INSTANCE.close()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    if sys.argv[1:] == ["power"]:
        for pin in (POWER_PIN, RESET_PIN):
            os.close(os.open(pin, os.O_WRONLY))
        serve(POWER_SOCKET, ThreadingUnixStreamServer, PowerHandler, 0o660)
    elif sys.argv[1:] == ["mcp"]:
        serve(MCP_SOCKET, HTTPUnixServer, MCPHandler, 0o600, configure_mcp)
    else:
        raise SystemExit("Expected power or mcp")
