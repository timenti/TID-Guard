"""NanoKVM MCP extension. Standard input tools remain on the vendor MCP."""

from base64 import b64decode, b64encode
from contextlib import closing, ExitStack, contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingUnixStreamServer, StreamRequestHandler
import hmac
import hashlib
import gzip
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
import nanokvm_hid_reset
import nanokvm_observer
import nanokvm_observer_capture
import pc_unlock_v5
import windows_read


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
CONSOLE_LOCK = threading.Lock()
DESKTOP_LOCK = threading.Lock()
STAGED_COMMAND = None
RUN_VIEW = None
DISPLAY_STARTING = 0.0
DISPLAY_WINDOW = 30.
DISPLAY_READ = threading.Lock()
BOOT_DEADLINE = 0.0
BOOT_READ = threading.Lock()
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
# Request-scoped observation, never shared across clients, calls or reconnects.
# The final topology check already occurs after each verified desktop capture.
_keyboard = threading.local()
_WITH_KEYBOARD = frozenset((
    "monitor_list", "monitor_select", "screenshot", "press_keys", "type_text",
    "click_mouse", "move_mouse", "scroll_mouse", "hid_key_sequence",
    "windows_open_run", "windows_stage_command", "windows_execute_command", "windows_show_windows"))


def _note_keyboard(value):
    _keyboard.sample = None
    fields = ("capsLock", "numLock", "scrollLock")
    if (not isinstance(value, dict) or set(value) != {"layout", "languageId", *fields}
            or not isinstance(value["layout"], str) or not re.fullmatch("[a-f0-9]{8}", value["layout"])
            or value["layout"].endswith("0000") or value["languageId"] != value["layout"][-4:]
            or any(type(value[f]) is not bool for f in fields)):
        return
    label = {"0409": "en-US", "0419": "ru-RU"}.get(value["languageId"])
    _keyboard.sample = (time.monotonic(), dict(value, language=label))


def _latest_keyboard():
    sample = getattr(_keyboard, "sample", None)
    if sample and 0 <= time.monotonic() - sample[0] <= 1.5:
        return sample[1]
    return None


def _add_keyboard(name, result):
    if name not in _WITH_KEYBOARD or not isinstance(result, dict) or result.get("isError"):
        return
    meta = result.get("structuredContent")
    sample = _latest_keyboard()
    if (not sample or not isinstance(meta, dict) or meta.get("screenshot_ok") is False
            or meta.get("ok") is False or "error" in meta):
        return
    meta["keyboard"] = sample
    for item in result.get("content", []):
        if item.get("type") == "text":
            item["text"] = json.dumps(meta, ensure_ascii=False)
            break


def _check_ascii_command():
    # Earlier host builds omit telemetry. Keep the existing review workflow.
    sample = _latest_keyboard()
    if sample and (sample["layout"] not in ("04090409", "00000409") or sample["capsLock"]):
        raise ValueError("No input sent. Run requires standard US layout with Caps Lock off. "
                         "Current layout: %s, Caps Lock: %s." % (sample["layout"],sample["capsLock"]))


# Local monitor tools. No Windows command execution or remote network listener.
def monitor_call(name, params, *, timeout=26):
    _keyboard.sample = None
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
        conn.settimeout(timeout)
        conn.connect("\0tid.monitor.control.v1")
        if struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != pwd.getpwnam("timenti-session-guard").pw_uid:
            raise ValueError("Unexpected monitor service")
        conn.sendall(json.dumps({"tool": name, **params}).encode() + b"\n")
        with conn.makefile("rb") as stream:
            raw = stream.readline(65537)
        if not raw.endswith(b"\n") or len(raw) > 65536:
            raise ValueError("Display service unavailable")
        result = json.loads(raw)
        if "error" in result:
            raise ValueError(result["error"])
        if name == "monitor_list":
            _note_keyboard(result.pop("keyboard", None))
        return result

import monitor_view
SEQUENCE_FRAME = monitor_view.visual_schema(
    {"name":"press_keys", "inputSchema":schema()}, allow_region=False)["inputSchema"]["properties"]["visual"]
SEQUENCE_FRAME["properties"]["region"] = monitor_view.REGION_SCHEMA
SEQUENCE_FRAME["description"] = (
    "Optional single verified observation after the last shortcut. Use the current monitor, "
    "revision and verified focus. Supply region for one upright crop. Do not retry input "
    "after a failed capture. Stop and observe before crossing a focus change.")
TOOLS = [
    tool("monitor_list", "List selectable TID Host displays, active mode and revision. IDs differ from Windows capture IDs.", schema({"desktop":{"type":"boolean","enum":[True],"description":"Optional. Return verified unlocked desktop, LED, HDMI and one fresh upright frame. Omit for inventory only."},"region":monitor_view.REGION_SCHEMA}), read_only=True),
    tool("monitor_select", "Switch HDMI and return an upright JPEG. Check screenshot_ok, then use full upright normalized coordinates. Use the latest monitor_list id and revision. Check the returned mode before input.",
         schema({"monitor": {"type": "integer", "minimum": 1, "maximum": 64},
                 "revision": {"type": "string", "pattern": "^[a-f0-9]{32}$"}}, ["monitor", "revision"])),
    tool("windows_job_prepare", "Prepare a Windows job over USB. Use only on the authorized active Windows desktop. "
         "The returned launch command is short-lived. Stage and run it through the existing Windows command tools. "
         "Use recovery and monitor presets to inspect the active session. No host action happens until launch.",
         schema({"kind": {"type": "string", "enum": ["powershell", "recovery_readiness", "monitors", "monitor_capture", "archive_folder"]},
                 "script": {"type": "string", "maxLength": 8192}, "monitor": {"type": "integer"},
                 "folder": {"type": "string", "description": "Absolute local Windows folder for archive_folder."}}, ["kind"])),
    tool("windows_job_result", "Read the Windows job exit code, stdout, stderr and artifact status. Do not rerun a job just because its result is pending.",
         schema({"job_id": {"type": "string"}}, ["job_id"]), read_only=True),
    tool("windows_job_finish", "Remove temporary files of a completed Windows job after saving any needed result or artifact.",
         schema({"job_id": {"type": "string"}}, ["job_id"])),
    tool("windows_job_screenshot", "View a Windows monitor image returned by a completed monitor-capture job.",
         schema({"job_id": {"type": "string"}}, ["job_id"]), read_only=True),
    tool("hid_key_sequence", "Send a bounded sequence of keyboard shortcuts. Each shortcut is pressed and released before the next. "
         "Use only after checking the target screen and focus. Maximum 12 shortcuts. "
         "Use KeyboardEvent.code, e.g. ControlLeft + KeyC for copy, KeyV for paste, KeyZ for undo. "
         "Clipboard stays on the PC. Never batch past a dialog or uncertain focus.",
         schema({"steps": {"type": "array", "minItems": 1, "maxItems": 12, "items": schema({
             "keys": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string"}},
             "holdMs": {"type": "integer", "minimum": 20, "maximum": 1000},
             "pauseMs": {"type": "integer", "minimum": 0, "maximum": 1000}}, ["keys"])},
             "visual": SEQUENCE_FRAME,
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
    tool("host_power_on", "Short ATX power press only if LED is off and no HDMI signal is present. "
         "Optional waitVideoMs watches LED and HDMI after pressing once. On timeout use read-only host_power_status.",
         schema({"waitVideoMs":monitor_view.POWER_QUERY["timeoutMs"]})),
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
    tool("windows_open_run", "Send Win+R to open Windows Run and return a fresh screenshot. "
         "Verify Run is visibly open before staging a command.",
         schema({"cycleLayout":{"type":"boolean","description":"When explicitly requested after checking the layout, switch once with Win+Space before opening Run. Verify the resulting layout."}})),
    tool("windows_stage_command", "Type one printable ASCII command into a verified Windows Run, "
         "PowerShell or CMD input. Does not press Enter. Returns a screenshot and a command_id. "
         "Call only when that input is visibly focused and empty or has selected text.",
         schema({"command": {"type": "string", "maxLength": 900},
                 "input_verified": {"type": "boolean"}}, ["command", "input_verified"])),
    tool("windows_execute_command", "Submit the staged Windows command with Enter. "
         "Use only after checking the exact command and destination on the screenshot and confirming the requested action. "
         "Returns a fresh screenshot, not a process exit status.",
         schema({"command_id": {"type": "string"}, **CONFIRM,
                 "after":{"type":"string","enum":["frame","view_change","off_or_asleep"],
                          "description":"Optional observation after one Enter. view_change waits for a new large window. off_or_asleep checks power signals only and never presses ATX. Never replay Enter."}}, ["command_id", "confirm"]),
         destructive=True),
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
TOOLS = [item for item in TOOLS if item["name"] not in {"pc_status", "pc_unlock", "pc_unlock_result"}]
TOOLS.extend([
    tool("pc_status", "After host_power_on, call directly without a concurrent screenshot. Observes video and paired console locally for up to 18 s. "
         "On waiting_video or waiting_console repeat only this read. No input or screenshot. No login credentials are returned.",
         schema({"profile_id": {"type": "string", "pattern": "^(default|[a-f0-9]{32})$"}}), read_only=True),
    tool("pc_unlock", "Unlock the paired Windows PC using its locally stored V5 card. "
         "The password stays on NanoKVM. Use the instance and next_sequence from pc_status.",
         schema({"instance": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                 "profile_id": {"type": "string", "pattern": "^(default|[a-f0-9]{32})$"},
                 "sequence": {"type": "integer", "minimum": 1}},
                ["instance", "profile_id", "sequence"]), destructive=True),
    tool("pc_unlock_result", "Read the result of an existing local V5 unlock request without starting another attempt.",
         schema({"instance": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                 "sequence": {"type": "integer", "minimum": 1}}, ["instance", "sequence"]), read_only=True),
])
EXTRA = {item["name"] for item in TOOLS}
POWER = {name for name in EXTRA if name.startswith("host_")}
PC_UNLOCK = {"pc_status", "pc_unlock", "pc_unlock_result"}
DESKTOP = {"windows_show_windows", "windows_open_run", "windows_stage_command", "windows_execute_command"}
MEDIA_ROOT = {"iso_attach", "iso_eject"}
MEDIA_JOBS = {"iso_status", "iso_download", "iso_verify"}
HID_ROOT = {"hid_drag", "hid_release"}
CONFIRM_ACTIONS = {"host_shutdown", "host_hard_reset", "host_force_power_off"}
# start.py serves a limited profile without the appliance-only services.
# The appliance entry point always requires both, including on startup.
def _board_module(name):
    import importlib
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as ex:
        if ex.name != name or __name__ == "__main__":
            raise
        return None

nanokvm_windows_jobs = _board_module("nanokvm_windows_jobs")
nanokvm_pc_hid_backend = _board_module("nanokvm_pc_hid_backend")
PC_INTERNAL = (nanokvm_pc_hid_backend.HIDLeaseBackend(nanokvm_control.desktop_activity)
               if nanokvm_pc_hid_backend is not None else None)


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


def console_rpc(name, params):
    # A visual action already owns desktop.lock in the MCP process. Observing
    # Windows must neither take that lock again nor rotate the staged-input ID.
    # Keep USB reset exclusion, and serialize status with the one input writer.
    if not CONSOLE_LOCK.acquire(blocking=False):
        raise ValueError("Console operation busy")
    try:
        if name == "pc_unlock":
            with nanokvm_control.desktop_activity():
                return pc_unlock_v5.broker_unlock(params)
        with nanokvm_control.usb_activity():
            if name == "pc_status":
                return pc_unlock_v5.status(params)
            if name == "pc_unlock_result":
                return pc_unlock_v5.broker_result(params)
            raise ValueError("Unknown console read")
    finally:
        CONSOLE_LOCK.release()


class PowerHandler(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(20)
        try:
            msg = json.loads(self.rfile.readline(1024))
            name = msg["name"]
            if name == "panel_console_v5":
                # Private, read-only observation. No public tool or alias.
                from pc_binding_v5 import panel_observation
                data = panel_observation(self.connection, msg.get("params"))
            elif name in PC_UNLOCK:
                data = console_rpc(name, msg.get("params", {}))
            elif PC_INTERNAL is not None and name in nanokvm_pc_hid_backend.INTERNAL_ACTIONS:
                nanokvm_pc_hid_backend.require_root_peer(self.connection)
                data = PC_INTERNAL.action(name, msg.get("params", {}))
            elif name == nanokvm_observer_capture.ACTION:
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


def _capture_reply(client, deadline, limit=nanokvm_observer_capture.MAX_REPLY_BYTES):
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


def power_rpc(name, params, *, sample_only=False):
    capture = name == nanokvm_observer_capture.ACTION
    if sample_only and (name != "host_power_status" or params != {}):
        raise ValueError("Only a power sample is allowed")
    timeout = 0.075 if sample_only else 15
    if capture:
        requested = params.get("timeoutMs", 1000)
        if type(requested) is not int or not 1 <= requested <= 3000:
            raise ValueError("Invalid observer capture timeout")
        timeout = requested / 1000 + 1
    deadline = time.monotonic() + timeout
    with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as client:
        client.settimeout(timeout)
        client.connect(POWER_SOCKET)
        if capture or sample_only:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("Observer capture broker deadline expired")
            client.settimeout(remaining)
        client.sendall(json.dumps({"name": name, "confirm": params.get("confirm"), "params": params}).encode() + b"\n")
        if capture:
            reply = json.loads(_capture_reply(client, deadline))
        elif sample_only:
            reply = json.loads(_capture_reply(client, deadline, limit=4096))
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

    def server_bind(self):
        super().server_bind()
        self.server_name = "localhost"




def _display_poll_pause(elapsed):
    """Budget includes the console proof and the inventory read, not only sleep."""
    return max(.075, .310 - elapsed)


def _wait_display(authorized, stats):
    """Wait only for a late TID Host after logon. No desktop or HID lease while waiting."""
    startup = DISPLAY_STARTING
    start = time.monotonic()
    if start >= startup:
        return None, 0, 0
    deadline = min(startup, start + 12)
    if not DISPLAY_READ.acquire(blocking=False):
        raise ValueError("Desktop observation busy")
    try:
        identity = None
        missing = empty = 0
        checking = inventory = idle = 0.
        last_missing = last_empty = None
        for attempt in range(1, 41):
            probe = time.monotonic()
            if not authorized() or DISPLAY_STARTING != startup:
                raise ValueError("Desktop observation cancelled")
            current = monitor_view.checked_console(power_rpc)
            if identity is None:
                identity = current
            power = power_rpc("host_power_status", {})
            if (identity != current or power.get("power_led_on") is not True
                    or power.get("hdmi_signal") is not True):
                raise ValueError("Console or video changed during display startup")
            remaining = deadline - time.monotonic()
            if remaining < .1:
                break
            query = time.monotonic()
            checking += query - probe
            try:
                state = monitor_call("monitor_list", {}, timeout=min(2.0,remaining))
            except ValueError as exc:
                if str(exc) != "TID Host unavailable":
                    raise
                missing += 1
                last_missing = round((time.monotonic()-start)*1000)
            else:
                if state.get("mode") or state.get("monitors"):
                    # The normal inspection must still acquire and validate a new topology.
                    # An invalid, ambiguous or stale selection never authorizes a fallback.
                    now = time.monotonic()
                    if now >= deadline:
                        break
                    stats.update(unavailable=missing, empty=empty,
                                 lastUnavailableMs=last_missing, lastEmptyMs=last_empty,
                                 finalQueryMs=round((now-query)*1000),
                                 checksMs=round(checking*1000),
                                 inventoryMs=round((inventory+(now-query))*1000),
                                 sleepMs=round(idle*1000),
                                 sinceLoginResultMs=round((start-(startup-DISPLAY_WINDOW))*1000))
                    return identity, attempt, round((now-start)*1000)
                if state.get("monitors") != []:
                    raise ValueError("Invalid display startup response")
                empty += 1
                last_empty = round((time.monotonic()-start)*1000)
            now = time.monotonic()
            inventory += now-query
            pause = _display_poll_pause(now-probe)
            if attempt == 40 or deadline-now < pause+.1:
                break
            time.sleep(pause)
            idle += time.monotonic()-now
        raise ValueError("TID Host startup timeout. No input sent.")
    finally:
        DISPLAY_READ.release()


def _tray_drawn(result):
    """Scheduling hint for first Windows preview only. Never decides whether input is safe."""
    from io import BytesIO
    from PIL import Image, ImageChops
    item, = [v for v in result["content"] if v["type"]=="image"]
    if item.get("mimeType")!="image/jpeg" or len(item["data"]) > 6*1024*1024:
        raise ValueError("Invalid shell preview")
    with Image.open(BytesIO(b64decode(item["data"],validate=True)), formats=["JPEG"]) as im:
        if im.width*im.height > 10000000 or max(im.size)>4096:
            raise ValueError("Invalid shell geometry")
        if im.width < 800 or im.height < 500 or im.height > im.width:
            return None
        im.draft("L",(im.width//2,im.height//2))
        w,h=im.size
        # A newly started Explorer can display the wallpaper, Start button and time
        # without the language/notification area. Only count edge contrast in that
        # band. Never retain text, identify apps or use the hint as proof of focus.
        roi=im.crop((round(w*.864),round(h*.967),round(w*.956),round(h*.994))).convert("L")
        edges=ImageChops.difference(roi,ImageChops.offset(roi,1,0))
        bins=edges.histogram()
        return sum(bins[42:]) >= max(10,roi.width*roi.height*.017)


def _desktop_snapshot(handler):
    global DISPLAY_STARTING
    startup = DISPLAY_STARTING
    stats = {}
    identity, checks, wait = _wait_display(handler.native_authorized, stats)

    def console():
        now = monitor_view.checked_console(power_rpc)
        if identity is not None and (identity != now or startup != DISPLAY_STARTING):
            raise ValueError("Desktop changed after display startup")
        return now

    # Keep every proof fresh and strictly bounded, including the final one.
    # Do not keep a lock across waits, reuse an earlier image or retry any denial.
    began=time.monotonic()
    until=min(startup,began+min(8.5, max(0,16-wait/1000)))
    selected=None
    probes=0
    while True:
        with DESKTOP_LOCK:
            result = monitor_view.inspect_desktop(
                monitor_call, console, power_rpc, handler.live_frame, handler.native_authorized)
            if not checks:
                return result
            data = result["structuredContent"]
            selection=data["mode"],data["revision"]
            if selected is not None and selection!=selected:
                raise ValueError("Display changed while loading desktop")
            selected=selection
            hint=_tray_drawn(result)
            probes+=1
            if hint is not False or time.monotonic()+.65 >= until or probes >= 12:
                if not handler.native_authorized() or startup != DISPLAY_STARTING:
                    raise ValueError("Desktop observation cancelled")
                data.update(displayWaitMs=wait, displayChecks=checks, displayStartup=stats, shellChecks=probes,
                            shellHint=hint, shellObservationMs=round((time.monotonic()-began)*1000))
                result["content"][0]["text"] = json.dumps(data, ensure_ascii=False)
                DISPLAY_STARTING = 0.0
                return result
        time.sleep(.25)


def view_grid(frame, size=(64,36)):
    """Tiny transient luma grid for scheduling a preview. Never authorizes input."""
    from io import BytesIO
    from PIL import Image
    item, = [v for v in frame["content"] if v["type"]=="image"]
    if item.get("mimeType")!="image/jpeg" or len(item["data"]) > 6*1024*1024:
        raise ValueError("Bad preview")
    with Image.open(BytesIO(b64decode(item["data"],validate=True)), formats=["JPEG"]) as im:
        if im.width*im.height > 10000000 or max(im.size)>4096:
            raise ValueError("Bad preview dimensions")
        im.draft("L",size)
        return im.convert("L").resize(size).tobytes()


def view_changed(first, current):
    return sum(abs(a-b)>26 for a,b in zip(first,current)) >= len(first)*.16


def _dialog_area(before, current, meta):
    """Find a single newly drawn panel for a possible second manual review."""
    cells={i for i,(a,b) in enumerate(zip(before,current)) if abs(a-b)>26}
    boxes=[]
    while cells:
        seed=cells.pop()
        queue=[seed]
        for i in queue:
            for j in (i-64,i+64,i-1,i+1):
                if j in cells and abs(j%64-i%64)<=1:
                    cells.remove(j)
                    queue.append(j)
        if len(queue)<32:
            continue
        x0=min(i%64 for i in queue)
        x1=max(i%64 for i in queue)+1
        y0=min(queue)//64
        y1=max(queue)//64+1
        area=(x1-x0)*(y1-y0)
        ratio=(x1-x0)*meta["width"]*36/((y1-y0)*meta["height"]*64)
        if 1.2<ratio<3.25 and area<=680 and len(queue)>=area*.54:
            boxes.append((max(0,x0-1),max(0,y0-1),min(64,x1+1),min(36,y1+1)))
    return boxes[0] if len(boxes)==1 else None


def _view_stamp(frame, prior=None, area=None):
    """A change can veto input. A match never substitutes for the operator's preview.

    Only keyed tile digests survive the request, never the JPEG or command text.
    Compare neighbours in the quantizer to tolerate compression and caret blink.
    """
    grid = view_grid(frame)
    key = secrets.token_bytes(16) if prior is None else prior[0]
    def tag(i, value):
        return hashlib.blake2s(i.to_bytes(2,'big') + bytes([value+1]),
                               key=key, digest_size=8).digest()
    if prior is None:
        return key, tuple(tag(i,x//12) for i,x in enumerate(grid))
    changed = 0
    for i, x in enumerate(grid):
        bucket = x//12
        if not any(tag(i,k) == prior[1][i] for k in (bucket,bucket-1,bucket+1)):
            if area and area[0]<=i%64<area[2] and area[1]<=i//64<area[3]:
                raise ValueError("Dialog changed. Verify a new preview. No input sent.")
            changed += 1
    if changed>7 and not area:
        raise ValueError("Desktop changed. Verify focus on a new frame. No input sent.")
    return changed>7


def _run_context(handler):
    if not handler.native_authorized():
        raise ValueError("Run observation cancelled")
    current = monitor_view.checked_console(power_rpc)
    state = monitor_call("monitor_list", {}, timeout=2)
    mode, rev = state.get("mode"), state.get("revision")
    if (type(mode) is not int or not 1 <= mode <= 64 or not isinstance(rev,str)
            or not re.fullmatch("[a-f0-9]{32}",rev)):
        raise ValueError("No verified display for Run")
    return current, state


def _run_frame(handler, context):
    if not handler.native_authorized():
        raise ValueError("Run observation cancelled")
    frame = monitor_view.frame(monitor_call,handler.live_frame,
                               {"quality":65,"timeoutMs":1200},context[1])
    meta = frame["structuredContent"]
    if (meta.get("ok") is not True or not meta.get("captureId")
            or monitor_view.checked_console(power_rpc) != context[0] or not handler.native_authorized()):
        raise ValueError("Unverified Run frame")
    return frame


def _run_stamp(context,frame,area=None):
    console, state = context
    # Bind to this console without retaining the SID or any identifying text.
    key, digest = _view_stamp(frame)
    identity = hashlib.blake2s(json.dumps(console,sort_keys=True).encode(),key=key).digest()
    return (identity, state["mode"], state["revision"], frame["structuredContent"]["captureId"],
            (key, digest),area)


def _run_recheck(handler, stamp):
    context = _run_context(handler)
    identity, mode, rev, capture, signature, area = stamp
    if (hashlib.blake2s(json.dumps(context[0],sort_keys=True).encode(),key=signature[0]).digest() != identity
            or mode != context[1]["mode"] or rev != context[1]["revision"]):
        raise ValueError("Run session or monitor changed. No input sent.")
    fresh = _run_frame(handler,context)
    if fresh["structuredContent"]["captureId"] == capture:
        raise ValueError("Run frame has not advanced. No input sent.")
    review = _view_stamp(fresh,signature,area)
    return context, fresh, review


def _review_reply(frame,start,token=None):
    meta = frame["structuredContent"]
    item, = [v for v in frame["content"] if v["type"]=="image"]
    info=dict(reviewRequired=True, inputSent=False, enter_sent=False,
              staged=token is not None, screenshot_ok=True, guardChecked=True,
              totalMs=round((time.monotonic()-start)*1000),
              frame={k:meta[k] for k in ("captureId","capturedAt","width","height") if k in meta},
              message="Screen changed. No input sent. Inspect the new image and verify exact text, target and focus again before any action.")
    if token:
        info["command_id"]=token
    return {"structuredContent":info,"content":[{"type":"text","text":json.dumps(info)},item]}


def observe_power_edge(info, authorized):
    """The LED can switch on just after the ATX line is released.
    Retry only the LED read, never the pulse. Preserve the original receipt.
    """
    if info.get("button_pressed") is not True:
        return
    start = time.monotonic()
    deadline = start + .55
    try:
        signal = info.get("after")
        if not isinstance(signal,dict):
            return
        # Bound both wall time and requests. A low-resolution monotonic clock
        # can repeat the last few milliseconds after a short sleep.
        for _ in range(28):  # ceil(550 ms / 20 ms)
            if signal.get("power_led_on") is not False:
                break
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.02,remaining))
            signal = power_rpc("host_power_status",{})
        sampled = time.time_ns()//1_000_000
        elapsed = round((time.monotonic()-start)*1000)
        if not authorized():
            raise ValueError("Observation no longer authorized")
        if signal.get("power_led_on") is True:
            info.update(after=signal,ledSampledAtMs=sampled,ledObservedMs=elapsed)
    except (ValueError,TypeError,OSError,RuntimeError,KeyError):
        info["observation_error"]="Power button already pressed. Read status only."


def boot_status(params, authorized):
    """Bounded, read-only startup observation. No input, image export or power pulse."""
    global BOOT_DEADLINE
    start = time.monotonic()
    boot = BOOT_DEADLINE
    result = power_rpc("pc_status", params)
    if boot <= start or result.get("code") not in ("console_state_unverified","v5_card_ready"):
        return result
    if not BOOT_READ.acquire(blocking=False):
        raise ValueError("A startup observation is already running")
    try:
        # Keep each read within the transport budget, even with a slow observer.
        deadline = min(boot, start + 18)
        attempts = 1
        seq = result.get("instance"), result.get("next_sequence")

        def valid():
            return BOOT_DEADLINE == boot and time.monotonic() < boot and authorized()

        def report(stage):
            if not valid():
                raise ValueError("Startup changed or observation cancelled")
            return dict(result, readinessMs=round((time.monotonic()-start)*1000),
                        observations=attempts, startup=stage, video=video,
                        consoleSampledAtMs=sampled, videoReadMonoMs=video_read)

        if not valid():
            raise ValueError("Console observation cancelled")
        sampled = None
        budget = int((deadline-time.monotonic())*1000)
        if budget < 200:
            raise ValueError("Startup observation expired")
        video = monitor_view.power_readback(
            power_rpc, {"waitFor":"video", "timeoutMs":budget}, valid)
        video_read = time.monotonic_ns()//1_000_000
        if video.get("matched") is not True:
            if result.get("console_verified") is True or video.get("power_led_on") is not True:
                raise ValueError("Video or power unavailable")
            return report("waiting_video")
        # A boundary-edge HDMI match may arrive at the timeout. A fresh
        # proof is still required. Never accept a cached pre-video state.
        # Never combine a pre-HDMI proof with a later video sample.
        while True:
            if not valid():
                raise ValueError("Console observation cancelled")
            result = power_rpc("pc_status", params)
            sampled = time.time_ns()//1_000_000
            attempts += 1
            if (result.get("instance"),result.get("next_sequence")) != seq:
                raise ValueError("Console changed during startup. Check current status.")
            if result.get("code") != "console_state_unverified":
                break
            # Use the actual time budget. A quick negative response used
            # to exhaust 22 probes in ~7 seconds and cost another MCP trip.
            if time.monotonic()+.2 >= deadline or attempts >= 91:
                return report("waiting_console")
            time.sleep(.2)
        if result.get("code") != "v5_card_ready":
            return report("stopped")
        signal = power_rpc("host_power_status", {})
        if signal.get("power_led_on") is not True or signal.get("hdmi_signal") is not True:
            raise ValueError("Display changed during console observation")
        if (result.get("verified") is not True or result.get("console_verified") is not True
                or result.get("console_state") not in ("locked","logon")
                or result.get("agent_online") is not True or result.get("unlock_available") is not True
                or result.get("state") != "ready"):
            raise ValueError("Console is not ready")
        reply = report("verified")
        if BOOT_DEADLINE == boot:
            BOOT_DEADLINE = 0.0
        return reply
    finally:
        BOOT_READ.release()


def _verified_readback(result, params, authorized):
    """Add a fresh, minimal read-only proof for this completed operation only."""
    if not (result.get("code")=="verified_unlocked" and result.get("verified") is True
            and result.get("state")=="succeeded" and result.get("account_matched") is True
            and type(params.get("sequence")) is int and params["sequence"]>=1
            and isinstance(params.get("instance"),str)
            and re.fullmatch("[a-f0-9]{32}",params["instance"])):
        return
    try:
        if not authorized():
            return
        current=power_rpc("pc_status",{})
        if not (current.get("instance")==params["instance"]
                and current.get("next_sequence")==params["sequence"]+1
                and current.get("code")=="console_unlocked" and current.get("state")=="ready"
                and current.get("agent_online") is True and current.get("verified") is True
                and current.get("console_verified") is True and current.get("console_state")=="unlocked"
                and not current.get("active") and authorized()):
            return
        result["readback"]={key:current[key] for key in
            ("instance","next_sequence","agent_online","console_verified","console_state","state","verified","code")}
    except (ValueError,TypeError,KeyError,OSError,RuntimeError,HTTPException):
        # The existing result remains readable. No implied success on status failure.
        return


def _route_timing(handler):
    """Same proxy clock for two consecutive reads. Never include request or session data."""
    arrival = handler.arrival_ns
    done = time.monotonic_ns()
    return {"version": MCP_CURRENT, "dispatchMs": round((done-arrival)/1e6),
            "arrivalMonoMs":arrival//1_000_000, "replyMonoMs":done//1_000_000}


def _preview_pause(opening, changed, count):
    """Check a candidate promptly. Back off when a slow app has not appeared yet."""
    if changed:
        return .055
    if opening:
        return .075
    return .09 if count <= 4 else .18


def _accepts_gzip(headers):
    fields = [v.strip() for v in headers.get("Accept-Encoding", "").lower().split(",")
              if v.strip().split(";",1)[0].strip() == "gzip"]
    if len(fields) != 1:
        return False
    coding = re.fullmatch(r"gzip(?:\s*;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?", fields[0])
    return bool(coding and float(coding.group(1) or "1") > 0)


def _gzip_image(headers, body):
    """Only large frame replies, explicitly negotiated. No command tickets."""
    if not _accepts_gzip(headers):
        return False
    result = body.get("result")
    if not isinstance(result,dict) or result.get("isError"):
        return False
    info = result.get("structuredContent")
    if not isinstance(info,dict) or any(k in info for k in (
            "command_id","instance","profile_id","profile_ids","ticket","token")):
        return False
    content = result.get("content")
    return isinstance(content,list) and any(isinstance(v,dict) and
        v.get("type") == "image" and v.get("mimeType") == "image/jpeg" for v in content)


MCP_CURRENT = "2026-07-28"
MCP_META = "io.modelcontextprotocol/"
_NATIVE_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}

# A private validator, not a credential. Rotates with the process. No screen,
# session, previous comparison or caller-supplied value is retained here.
_FRAME_KEY = secrets.token_bytes(32)
_FRAME_TAG = r"[a-f0-9]{64}"


def _wire_schema(spec):
    if spec.get("name") != "screenshot":
        return spec
    inp = spec.get("inputSchema")
    if not isinstance(inp, dict) or not isinstance(inp.get("properties"), dict):
        return spec
    opt = dict(type="string", pattern="^"+_FRAME_TAG+"$",
               description="Optional. Only when holding the last full JPEG from this connection. "
               "A new identical full screenshot returns transmission.unchanged=true without image bytes. "
               "Never reuse a previous image on error. Omit for crops or to always receive the JPEG.")
    spec = dict(spec, inputSchema=dict(inp, properties={**inp["properties"], "ifFrame":opt}))
    out = spec.get("outputSchema")
    if isinstance(out,dict) and isinstance(out.get("properties"),dict):
        wire = schema({"tag":dict(type="string",pattern="^"+_FRAME_TAG+"$"),
                       "unchanged":dict(type="boolean"),"workMs":dict(type="integer"),
                       "sampledAtMs":dict(type="integer"),"power_led_on":dict(type="boolean"),
                       "hdmi_signal":dict(type="boolean")},["unchanged","workMs"])
        spec["outputSchema"] = dict(out, properties={**out["properties"],"transmission":wire})
    return spec


def _wire_frame(result, expected, arrival):
    """Runs only after the normal authorized, fresh upright capture has completed."""
    meta = result.get("structuredContent")
    if (result.get("isError") or not isinstance(meta,dict) or meta.get("ok") is not True
            or not meta.get("captureId") or not isinstance(result.get("content"),list)):
        return result
    images = [p for p in result["content"] if isinstance(p,dict) and p.get("type")=="image"]
    if len(images)!=1 or images[0].get("mimeType")!="image/jpeg":
        return result
    data = images[0].get("data")
    if not isinstance(data,str) or not data or not data.isascii() or len(data)>6*1024*1024:
        return result
    wire = {"unchanged":False}
    w,h = meta.get("width"),meta.get("height")
    area = meta.get("capture")
    if (type(w) is int and type(h) is int and 0<w<=4096 and 0<h<=4096
            and (w,h)==(meta.get("sourceWidth"),meta.get("sourceHeight"))
            and area==dict(left=0,top=0,width=w,height=h)):
        mac = hmac.new(_FRAME_KEY, f"v1/jpeg/{w}/{h}/".encode(), hashlib.sha256)
        mac.update(data.encode("ascii"))
        wire["tag"] = mac.hexdigest()
        wire["unchanged"] = expected is not None and hmac.compare_digest(wire["tag"],expected)
    # One instantaneous read. Not a stable edge or permission for an action.
    # If the broker is busy, omit both readings instead of delaying the image.
    try:
        status = power_rpc("host_power_status",{},sample_only=True)
        if all(type(status[k]) is bool for k in ("power_led_on","hdmi_signal")):
            wire.update(power_led_on=status["power_led_on"],hdmi_signal=status["hdmi_signal"],
                        sampledAtMs=time.time_ns()//1_000_000)
    except (ValueError,TypeError,KeyError,OSError):
        pass
    wire["workMs"] = max(0,round((time.monotonic_ns()-arrival)/1e6))
    info = dict(meta,transmission=wire)
    parts = result["content"]
    if wire["unchanged"]:
        parts = [{"type":"text","text":"New capture matches the supplied complete frame."}]
    return dict(result,structuredContent=info,content=parts)


def _read_rpc(response, rid):
    """Bound the vendor response, including streamed keepalives."""
    limit = 8 * 1024 * 1024
    if "text/event-stream" in (response.getheader("Content-Type") or ""):
        while limit > 0:
            line = response.readline(limit+1)
            if not line or len(line) > limit:
                raise ValueError("Incomplete native response")
            limit -= len(line)
            if line.startswith(b"data:"):
                packet = json.loads(line[5:])
                if isinstance(packet, dict) and packet.get("id") == rid:
                    break
        else:
            raise ValueError("Native response limit")
    else:
        raw = response.read(limit+1)
        if len(raw) > limit:
            raise ValueError("Native response limit")
        packet = json.loads(raw)
    if not isinstance(packet,dict) or packet.get("jsonrpc") != "2.0" or packet.get("id") != rid:
        raise ValueError("Mismatched native response")
    return packet


@contextmanager
def request_session(authorization):
    """Exactly one local vendor session for one authenticated modern request."""
    base = {"Authorization":authorization,"Accept":"application/json, text/event-stream",
            "Content-Type":"application/json"}
    rid = secrets.token_hex(12)
    init = dict(jsonrpc="2.0",id=rid,method="initialize",params=dict(
        protocolVersion="2025-06-18",capabilities={},
        clientInfo={"name":"tid-guard-bridge","version":"1.0"}))
    sid = None
    try:
        with closing(UnixHTTPConnection("localhost",timeout=3)) as c:
            c.request("POST","/api/mcp",json.dumps(init),base)
            with c.getresponse() as res:
                if res.status != 200:
                    raise ValueError("Native initialization denied")
                token = res.getheader("Mcp-Session-Id")
                if not token or not re.fullmatch(r"[!-~]{1,512}",token) or "," in token:
                    raise ValueError("Invalid native session")
                sid = base["Mcp-Session-Id"] = token
                packet = _read_rpc(res,rid)
                result = packet.get("result")
                if ("error" in packet or not isinstance(result,dict)
                        or result.get("protocolVersion") not in _NATIVE_VERSIONS):
                    raise ValueError("Native initialization failed")
                base["MCP-Protocol-Version"] = result["protocolVersion"]
        with closing(UnixHTTPConnection("localhost",timeout=3)) as c:
            notify = dict(jsonrpc="2.0",method="notifications/initialized",params={})
            c.request("POST","/api/mcp",json.dumps(notify),base)
            with c.getresponse() as res:
                if res.status not in (202,204):
                    raise ValueError("Native session not ready")
        yield base
    finally:
        if sid:
            # Never repeat a dispatched action on a transport or cleanup error.
            try:
                with closing(UnixHTTPConnection("localhost",timeout=2)) as c:
                    c.request("DELETE","/api/mcp",headers=base)
                    c.getresponse().close()
            except (OSError,ValueError,HTTPException):
                pass


# A closed table of public operation names. Never pass arguments, IDs, text or images.
LCD_ACTIONS = {
    'click_mouse': 'click',
    'move_mouse': 'mouse',
    'scroll_mouse': 'mouse',
    'hid_drag': 'mouse',
    'type_text': 'keys',
    'press_keys': 'keys',
    'hid_key_sequence': 'keys',
    'hid_release': 'release',
    'reset_hid': 'hid',
    'file_write': 'up',
    'file_assemble': 'up',
    'file_read': 'down',
    'file_read_chunk': 'down',
    'file_list': 'file',
    'file_archive': 'archive',
    'file_restore': 'restore',
    'file_transfer_ticket': 'link',
    'host_shutdown': 'shutdown',
    'host_force_power_off': 'force',
    'host_power_on': 'start',
    'host_hard_reset': 'reset',
    'iso_attach': 'media',
    'iso_eject': 'eject',
    'iso_download': 'image',
    'iso_verify': 'verify',
    'monitor_select': 'screen',
    'observe': 'view',
    'observe_start': 'view',
    'observe_stop': 'view_end',
    'pc_unlock': 'unlock',
    'pc_unlock_result': 'verify_unlock',
    'screenshot': 'shot',
    'windows_job_screenshot': 'shot',
    'windows_execute_command': 'command',
    'windows_job_finish': 'command',
    'windows_stage_command': 'prepare',
    'windows_job_prepare': 'prepare',
    'windows_job_result': 'result',
    'windows_open_run': 'run',
    'windows_show_windows': 'windows',
    'device_health': 'silent',
    'hid_reset_status': 'silent',
    'hid_status': 'silent',
    'host_power_status': 'silent',
    'iso_status': 'silent',
    'monitor_list': 'silent',
    'observe_status': 'silent',
    'pc_status': 'silent',
}
_LCD_LAST = {}

_EDIT_ICONS={'KeyC':'copy','KeyX':'cut','KeyV':'paste','KeyA':'select_all',
             'KeyZ':'undo','KeyY':'redo','KeyF':'find','KeyS':'save'}

def lcd_shortcut(name,args):
    # Classify only complete public gestures. Never retain or forward raw input.
    if name not in ('press_keys','hid_key_sequence') or not isinstance(args,dict):return
    if name=='hid_key_sequence':
        steps=args.get('steps')
        if not isinstance(steps,list) or not 1<=len(steps)<=12:return
        if len(steps)>1:return 'sequence'
        args=steps[0]
        if not isinstance(args,dict):return
    keys=args.get('keys')
    if not isinstance(keys,list) or not 2<=len(keys)<=6 or not all(type(k) is str for k in keys):return
    if len(keys)==2:
        for ctrl in ('ControlLeft','ControlRight'):
            if ctrl in keys:return _EDIT_ICONS.get(keys[1-keys.index(ctrl)],'shortcut')
    if any(k in ('ControlLeft','ControlRight','AltLeft','AltRight','MetaLeft','MetaRight') for k in keys):
        return 'shortcut'

def lcd_notify(name, status, body, gesture=None):
    # Fail independently of the command. No waits, retries or visual data.
    try:
        code = LCD_ACTIONS.get(name)
        if not code or status != 200 or 'error' in body:
            return
        response = body.get('result')
        if not isinstance(response,dict):
            return
        data = response.get('structuredContent') or {}
        if not isinstance(data,dict):
            return
        if response.get('isError') or data.get('error') or data.get('ok') is False:
            code = 'deny'
        elif (name in ('press_keys','hid_key_sequence') and
              (gesture in _EDIT_ICONS.values() or gesture in ('sequence','shortcut'))):
            code=gesture
        elif code=='silent':
            if not any(isinstance(c,dict) and c.get('type')=='image' for c in (response.get('content') or ())):return
            code='shot'
        elif code in ('unlock','verify_unlock'):
            if data.get('verified') is True and data.get('state')=='succeeded' and data.get('code')=='verified_unlocked':
                code='open'
            elif data.get('state') in ('failed','denied','rejected','refused','expired','error','cancelled'):
                code='denied'
            elif code=='verify_unlock':
                return
        now = time.monotonic()
        if now-_LCD_LAST.get(code,-10)<(.9 if code in ('mouse','keys','down','up','view') else .35):
            return
        _LCD_LAST[code] = now
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sender:
            sender.setblocking(False)
            sender.sendto((code+':'+str(now)).encode('ascii'),'\0tid.lcd.activity.v1')
    except (OSError,ValueError,TypeError,AttributeError):
        return


class MCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    # Short post-start diagnostic window for the tunnel. No arguments,
    # identifiers, header values, tokens or response bodies are recorded.
    _trace_until = time.monotonic() + 240

    def trace_startup(self,event):
        if time.monotonic()<self._trace_until:
            print("tid-route",time.time_ns()//1000000,event,file=sys.stderr,flush=True)

    def log_message(self, message, *args):
        pass

    def reply(self, status, body, session=None):
        self.wrote_reply=True
        if status == 200 and isinstance(body,dict):
            _add_keyboard(getattr(self,"lcd_tool",None),body.get("result"))
        _keyboard.sample = None
        lcd_notify(getattr(self,'lcd_tool',None),status,body,getattr(self,'lcd_gesture',None))
        if getattr(self,"modern",False):
            self.trace_startup("reply-"+str(status))
        if getattr(self,"modern",False) and isinstance(body.get("result"),dict):
            # Same monotonic device clock as power and console observations.
            # Only numeric timing and size. No input, coordinates or user identity.
            data = body["result"].get("structuredContent")
            if (isinstance(data,dict) and data.get("screenshot_ok") is True
                    and isinstance(data.get("frame"),dict) and data.get("revision")
                    and hasattr(self,"arrival_ns")):
                data["transport"] = _route_timing(self)
                data["transport"]["imageChars"] = sum(len(p.get("data",""))
                    for p in body["result"].get("content",[]) if p.get("type")=="image")
                for piece in body["result"].get("content",[]):
                    if piece.get("type")=="text":
                        piece["text"] = json.dumps(data,ensure_ascii=False)
                        break
            body["result"].setdefault("resultType","complete")
            session = None
        payload = json.dumps(body, ensure_ascii=False, separators=(",",":")).encode("utf8")
        compressed = False
        catalog = (getattr(self,"modern_method",None) == "tools/list"
                   and isinstance(body.get("result",{}).get("tools"),list))
        if (status == 200 and not session and len(payload) <= 4*1024*1024
                and ((catalog and len(payload)>=4096 and _accepts_gzip(self.headers))
                     or (len(payload)>=32768 and _gzip_image(self.headers,body)))):
            # Compress the JSON wrapper and Base64, never recompress pixels.
            # On the Pro, denser gzip helps UI frames but is expensive on
            # large noisy frames. Preserve every byte of the original JPEG.
            packed = gzip.compress(payload, compresslevel=6 if len(payload)<=262144 else 1, mtime=0)
            if len(packed) * 10 < len(payload) * 9:
                payload, compressed = packed, True
        if catalog:
            self.trace_startup("catalog-"+("gzip-" if compressed else "json-")+str(len(payload)))
        if (getattr(self,"modern",False) and isinstance(body.get("result"),dict) and
                isinstance(body["result"].get("structuredContent"),dict) and
                "transmission" in body["result"]["structuredContent"]):
            self.trace_startup("frame-"+("gzip-" if compressed else "json-")+str(len(payload)))
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding","gzip")
        self.send_header("Content-Length", str(len(payload)))
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self.wfile.write(payload)
        if (getattr(self,"modern",False) and isinstance(body.get("result"),dict)
                and isinstance(body["result"].get("structuredContent"),dict)):
            meta=body["result"]["structuredContent"]
            timing=meta.get("transport",{})
            if (isinstance(timing,dict) and "imageChars" in timing and "replyMonoMs" in timing):
                sent=time.monotonic_ns()//1_000_000
                self.trace_startup("visual-"+str(len(payload))+"-write-ms-"+str(sent-timing["replyMonoMs"]))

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
        self.arrival_ns = time.monotonic_ns()
        self.modern = False
        if self.path != "/api/mcp":
            self.reply(404, {"error": "Unknown resource"})
            return
        if (len(self.headers.get_all("Authorization",[])) != 1 or
                not hmac.compare_digest(self.headers.get("Authorization", ""), self.server.authorization)):
            self.reply(401, {"error": "Missing MCP authorization"})
            return
        try:
            data, message = self.read_message()
        except (ValueError, OSError):
            self.reply(400, {"error": "Invalid MCP request"})
            return
        params = message.get("params")
        meta = params.get("_meta") if isinstance(params,dict) else None
        if message.get("method") in ("server/discover","initialize","notifications/initialized",
                                     "tools/list","tools/call"):
            self.trace_startup(message["method"]+"-"+str(int("MCP-Protocol-Version" in self.headers))+
                               str(int("Mcp-Method" in self.headers))+str(int(isinstance(meta,dict))))
        if (self.command=="POST" and not hasattr(self.server,"allowed") and
                (MCP_CURRENT in self.headers.get_all("MCP-Protocol-Version",[]) or
                 (isinstance(meta,dict) and MCP_META+"protocolVersion" in meta))):
            return self.modern_request(message,params,meta)
        # Older clients retain their original end-to-end sessions.
        if message.get("method") == "server/discover":
            if self.headers.get("Origin"): return self.reply(404, {"error": "Unknown resource"})
            rid = message.get("id")
            if message.get("jsonrpc") != "2.0" or type(rid) not in (str, int):
                self.reply(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
            else:
                self.reply(200, {"jsonrpc": "2.0", "id": rid,
                                 "error": {"code": -32601, "message": "Method not found"}})
            return
        self.dispatch(data,message)

    def modern_request(self,message,params,meta):
        method,rid = message.get("method"),message.get("id")
        def fail(http,code,reason):
            self.trace_startup("fail"+str(code))
            self.reply(http,{"jsonrpc":"2.0","id":rid if type(rid) in (str,int) else None,
                            "error":{"code":code,"message":reason}})
        if "Origin" in self.headers:
            return fail(403,-32600,"Origin not permitted")
        if (message.get("jsonrpc")!="2.0" or type(rid) not in (str,int)
                or not isinstance(method,str) or not isinstance(meta,dict)
                or "Mcp-Session-Id" in self.headers or "Last-Event-ID" in self.headers
                or "Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length",[]))!=1
                or self.headers.get_content_type()!="application/json"):
            return fail(400,-32600,"Invalid MCP request")
        version = meta.get(MCP_META+"protocolVersion")
        client = meta.get(MCP_META+"clientInfo")
        name = params.get("name")
        if (not version or self.headers.get_all("MCP-Protocol-Version",[]) != [version]
                or self.headers.get_all("Mcp-Method",[]) != [method]
                or self.headers.get_all("Mcp-Name",[]) != ([name] if method=="tools/call" else [])):
            return fail(400,-32020,"Header mismatch")
        if version != MCP_CURRENT:
            return self.reply(400,dict(jsonrpc="2.0",id=rid,error=dict(code=-32022,
                    message="Unsupported protocol version",data={"supported":[MCP_CURRENT]})))
        if (not isinstance(client,dict) or not all(isinstance(client.get(k),str) and client[k]
                for k in ("name","version")) or not isinstance(meta.get(MCP_META+"clientCapabilities"),dict)):
            return fail(400,-32600,"Missing client metadata")
        if method not in ("server/discover","ping","tools/list","tools/call"):
            return fail(404,-32601,"Method not found")
        if method=="tools/call" and (not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}",name)
                 or not isinstance(params.get("arguments",{}),dict)):
            return fail(400,-32602,"Invalid arguments")
        if "inputResponses" in params or "requestState" in params:
            return fail(400,-32602,"Continuation unsupported")
        self.modern = True
        self.modern_method = method
        incoming = self.headers
        self.wrote_reply = False
        try:
            with request_session(self.server.authorization) as local:
                # Never reuse, return or persist the vendor session identifier.
                self.headers = incoming.__class__()
                for k,v in local.items():
                    self.headers[k]=v
                if "Accept-Encoding" in incoming:
                    self.headers["Accept-Encoding"]=incoming["Accept-Encoding"]
                if method in ("server/discover","ping"):
                    if not self.native_authorized():
                        return fail(401,-32600,"Native authorization required")
                    result = {}
                    if method=="server/discover":
                        result.update(supportedVersions=[MCP_CURRENT],capabilities={"tools":{}},
                            _meta={MCP_META+"serverInfo":{"name":"TID Guard","version":"1.0"}},
                            ttlMs=60000,cacheScope="private")
                    return self.reply(200,dict(jsonrpc="2.0",id=rid,result=result))
                native_params = {k:v for k,v in params.items() if k!="_meta"}
                packet = dict(jsonrpc="2.0",method=method,id=rid,params=native_params)
                self.dispatch(json.dumps(packet).encode(),packet)
        except (ValueError,TypeError,OSError,HTTPException):
            if not self.wrote_reply:
                fail(502,-32603,"Native session unavailable. Check status before any retry.")
        finally:
            self.headers = incoming

    def dispatch(self,data,message):
        _keyboard.sample = None
        params = message.get("params") or {}
        tool_name = params.get("name") if isinstance(params, dict) else None
        if hasattr(self.server,"allowed") and message.get("method")=="tools/call":
            allowed=self.server.allowed
            if (not isinstance(allowed,(set,frozenset)) or not isinstance(tool_name,str)
                    or tool_name not in allowed):
                return self.reply(200,dict(jsonrpc="2.0",id=message.get("id"),
                    error=dict(code=-32602,message="Unavailable in this profile")))
        self.lcd_tool=tool_name if message.get('method')=='tools/call' and isinstance(tool_name,str) else None
        self.lcd_gesture=lcd_shortcut(self.lcd_tool,params.get('arguments')) if isinstance(params,dict) else None
        if message.get("method") == "tools/call" and isinstance(tool_name, str) and tool_name in EXTRA:
            # Systemd credentials are a startup snapshot. The vendor validates
            # the current key/enabled state; never keep extra tools authorized
            # merely because an old snapshot still matches the request.
            if not self.native_authorized():
                nanokvm_observer.INSTANCE.close()
                self.reply(401, {"error": "Current NanoKVM MCP authorization is required"})
                return
            self.call_extra(message, tool_name, params.get("arguments",{}))
            return
        self.forward_native(data, message)

    def call_extra(self, message, name, params):
        global STAGED_COMMAND, BOOT_DEADLINE, DISPLAY_STARTING
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        try:
            if not isinstance(params, dict):
                raise ValueError("Tool arguments must be an object")
            if hasattr(self.server,"allowed"):
                allowed=self.server.allowed
                if name in windows_read.NAMES and (name!="pc_status" or "pc_unlock" not in allowed):
                    scope=hashlib.sha256(self.server.authorization.encode()+b"\x00"+
                                         self.headers.get("Mcp-Session-Id","").encode()).digest()
                    result=self.server.windows_jobs.handle(name,params,scope)
                    return self.reply(200,dict(jsonrpc="2.0",id=message["id"],result=result))
                if name=="monitor_list" and params and not monitor_view.INSPECT_SCOPE.issubset(allowed):
                    raise ValueError("Desktop observation is unavailable in this profile")
                if name.startswith("windows_job_"):
                    raise ValueError("Unsupported Windows report")
            if name in {item['name'] for item in nanokvm_observer.TOOLS}:
                owner = hashlib.sha256(self.server.authorization.encode()).hexdigest()
                result = nanokvm_observer.handle(
                    name, params, lambda arguments: monitor_view.frame(monitor_call, lambda a: power_rpc(nanokvm_observer_capture.ACTION, a), arguments), owner,
                    authorization_valid=self.native_authorized)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            if name in DESKTOP:
                result = self.desktop_action(name, params)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            if name == "hid_key_sequence":
                result = self.key_sequence(params)
                if "visual" in params:
                    self.reply(200, {"jsonrpc":"2.0","id": message["id"],"result":result})
                    return
            elif name in HID_ROOT:
                with DESKTOP_LOCK:
                    STAGED_COMMAND = None
                    result = power_rpc(name, params)
            elif name in ("monitor_list", "monitor_select"):
                if name == "monitor_list" and params:
                    if set(params)-{"desktop","region"} or params.get("desktop") is not True:
                        raise ValueError("Invalid desktop observation")
                    if "region" in params:
                        monitor_view.checked_region(params["region"])
                    result = _desktop_snapshot(self)
                    if "region" in params:
                        result = monitor_view.crop_reply(result,params["region"])
                        if not self.native_authorized():
                            raise ValueError("Desktop observation cancelled")
                    self.reply(200, {"jsonrpc":"2.0","id":message["id"],"result":result})
                    return
                with DESKTOP_LOCK:
                    inventory=windows_read.monitor_call if hasattr(self.server,"allowed") else monitor_call
                    if name == "monitor_select":
                        result = monitor_view.switch(inventory, self.tid_capture, params)
                        self.reply(200, {"jsonrpc":"2.0","id":message["id"],"result":result})
                        return
                    result = inventory(name, params)
            elif name == "windows_job_prepare":
                result = nanokvm_windows_jobs.prepare(params)
            elif name == "windows_job_result":
                result = nanokvm_windows_jobs.read_result(params)
            elif name == "windows_job_finish":
                result = nanokvm_windows_jobs.finish(params)
            elif name == "windows_job_screenshot":
                result = nanokvm_windows_jobs.screenshot(params)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})
                return
            elif name == "host_power_status":
                result = monitor_view.power_readback(power_rpc, params, self.native_authorized)
                if getattr(self,"modern",False):
                    result["transport"]=_route_timing(self)
                    self.trace_startup("power-read-ok")
            elif name == "host_power_on":
                timeout = params.get("waitVideoMs")
                if params and (set(params) != {"waitVideoMs"} or type(timeout) is not int or not 100 <= timeout <= 25000):
                    raise ValueError("Invalid video wait. No button pressed.")
                result = power_rpc(name, {})
                if result.get("button_pressed") is True:
                    BOOT_DEADLINE = time.monotonic()+90
                    observe_power_edge(result, self.native_authorized)
                    if timeout is not None:
                        self.watch_after(result, "video", timeout)
            elif name == "device_health":
                result = device_health()
            elif name == "pc_status":
                result = boot_status(params, self.native_authorized)
                if getattr(self,"modern",False):
                    result["transport"]=_route_timing(self)
                if result.get("unlock_available") is True and result.get("verified") is True:
                    result["readyMonoMs"] = time.monotonic_ns()//1_000_000
            elif name in PC_UNLOCK:
                result = power_rpc(name, params)
                if getattr(self,"modern",False):
                    if name=="pc_unlock_result" and "pc_status" in EXTRA:
                        result=dict(result)
                        result.pop("readback",None)
                        _verified_readback(result,params,self.native_authorized)
                    result["transport"]=_route_timing(self)
                if name == "pc_unlock" and result.get("verified") is True:
                    if result.get("code") == "verified_unlocked" and result.get("state") == "succeeded":
                        DISPLAY_STARTING = time.monotonic()+DISPLAY_WINDOW
                    timing = result.get("timing")
                    sent = timing.get("spaceMonoMs") if isinstance(timing,dict) else None
                    if type(sent) is int:
                        delta = sent - self.arrival_ns//1_000_000
                        if 0 <= delta <= 16000:
                            timing.update(requestToSpaceMs=delta,
                                          arrivalMonoMs=self.arrival_ns//1_000_000,
                                          spaceAtMs=time.time_ns()//1_000_000 -
                                          (time.monotonic_ns()//1_000_000 - sent))
            elif name in POWER or name in MEDIA_ROOT or name in nanokvm_hid_reset.NAMES:
                if name in {'reset_hid', 'pc_unlock'}:
                    with DESKTOP_LOCK:
                        STAGED_COMMAND = None
                result = power_rpc(name, params)
                if name in CONFIRM_ACTIONS and result.get("button_pressed") is True:
                    BOOT_DEADLINE = 0.0
            elif name in MEDIA_JOBS:
                result = nanokvm_media.media_job(name, params)
            else:
                result = file_action(name, params)
            result = {"structuredContent": result,
                      "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
        except (ValueError, OSError, KeyError, TypeError) as error:
            result = {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        self.reply(200, {"jsonrpc": "2.0", "id": message["id"], "result": result})

    def tid_capture(self, args):
        return self.native_action("screenshot", args)

    def tid_enabled(self):
        return True

    def tid_screen(self, args):
        if not self.tid_enabled():
            return self.tid_capture(args)
        return monitor_view.frame(monitor_call, self.tid_capture, args)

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

    def watch_after(self, info, target, timeout):
        # A failed observation can never turn a completed effect into a retry.
        try:
            info["power"] = monitor_view.power_readback(
                power_rpc, {"waitFor":target, "timeoutMs":timeout}, self.native_authorized)
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            info["observation_error"] = "Read host_power_status. Do not repeat the preceding command."

    def live_frame(self, args):
        return monitor_view.live_capture(
            lambda opts: power_rpc(nanokvm_observer_capture.ACTION, opts),
            self.tid_capture, self.native_authorized, args)

    def key_sequence(self, params):
        global STAGED_COMMAND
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
        if "visual" in params:
            ctx = params["visual"]
            if (not isinstance(ctx,dict) or set(ctx)-{"monitor","revision","focus_verified","settleMs","region"}
                    or ctx.get("focus_verified") is not True or type(ctx.get("monitor")) is not int
                    or not 1<=ctx["monitor"]<=64 or not isinstance(ctx.get("revision"),str)
                    or not re.fullmatch("[a-f0-9]{32}",ctx["revision"])
                    or type(ctx.get("settleMs",80)) is not int or not 0<=ctx.get("settleMs",80)<=400):
                raise ValueError("Invalid visual sequence. No input sent.")
            if "region" in ctx:
                monitor_view.checked_region(ctx["region"])
        else:
            ctx = None
        start = time.monotonic()
        with DESKTOP_LOCK, nanokvm_control.desktop_activity():
            STAGED_COMMAND = None
            if ctx:
                state = monitor_call("monitor_list",{})
                identity = monitor_view.checked_console(power_rpc)
                if (state.get("mode") != ctx["monitor"] or state.get("revision") != ctx["revision"]
                        or not self.native_authorized() or time.monotonic()-start > 1.5):
                    raise ValueError("Desktop changed. No input sent.")
            ready = time.monotonic()
            for index, (keys, hold, pause) in enumerate(sequence):
                if index and ctx:
                    same = (self.native_authorized()
                            and monitor_view.checked_console(power_rpc)==identity
                            and monitor_view._geometry(monitor_call("monitor_list",{}))==monitor_view._geometry(state))
                    if not same:
                        raise ValueError(f"Desktop changed. Completed: {index}. Stop and inspect before continuing.")
                try:
                    reply = self.native_action("press_keys", {"keys": keys, "holdMs": hold})
                    if ctx and reply.get("structuredContent",{}).get("ok") is not True:
                        raise ValueError("Input uncertain. Do not replay.")
                except (ValueError, OSError, KeyError) as error:
                    raise ValueError(f"Shortcut {index + 1} did not confirm. Completed: {index}. {error}")
                if pause and (index+1 < len(sequence) or "pauseMs" in steps[index]):
                    time.sleep(pause / 1000)
            info = {"shortcuts_completed": len(sequence), "all_completed": True}
            if not ctx:
                return info
            end = time.monotonic()
            info.update(screenshot_ok=False, preflightMs=round((ready-start)*1000),
                        actionMs=round((end-ready)*1000))
            images = []
            try:
                time.sleep(ctx.get("settleMs",80)/1000)
                shot = monitor_view.frame(monitor_call,self.live_frame,{"timeoutMs":1000,"quality":85},state)
                meta = shot["structuredContent"]
                image, = [v for v in shot["content"] if v.get("type")=="image"]
                if (not meta.get("captureId") or not image.get("data") or meta.get("ok") is not True
                        or monitor_view.checked_console(power_rpc) != identity or not self.native_authorized()):
                    raise ValueError("Unverified frame")
                info.update(screenshot_ok=True,monitor=ctx["monitor"],revision=ctx["revision"],
                            frame={k:meta[k] for k in ("width","height","captureId","capturedAt") if k in meta})
                if "region" in ctx:
                    cropped=monitor_view.crop_reply({"structuredContent":info,"content":[image]},ctx["region"])
                    if monitor_view.checked_console(power_rpc)!=identity or not self.native_authorized():
                        raise ValueError("Desktop changed during crop")
                    image,=[v for v in cropped["content"] if v.get("type")=="image"]
                    info=cropped["structuredContent"]
                images = [image]
            except (ValueError, KeyError, TypeError, OSError, RuntimeError, ImportError, OverflowError):
                info["screenshot_ok"]=False
                info.pop("frame",None)
                info["message"] = "Input completed. Check a fresh frame. Do not replay."
            info["totalMs"] = round((time.monotonic()-start)*1000)
            return {"structuredContent":info,"content":[{"type":"text","text":json.dumps(info)},*images]}

    def desktop_action(self, name, params):
        global STAGED_COMMAND, RUN_VIEW
        if name in ("windows_show_windows","windows_open_run") and set(params)-{"cycleLayout"}:
            raise ValueError("Unexpected shortcut arguments")
        start = time.monotonic()
        after = params.get("after","frame")
        if ("after" in params and name!="windows_execute_command") or after not in ("frame","view_change","off_or_asleep"):
            raise ValueError("Invalid post-command observation")
        if "cycleLayout" in params and (name!="windows_open_run" or type(params["cycleLayout"]) is not bool):
            raise ValueError("Invalid layout option")
        with DESKTOP_LOCK, nanokvm_control.desktop_activity() as previous_generation:
            session = self.headers.get("Mcp-Session-Id")
            owner = hashlib.sha256(self.server.authorization.encode()).digest()
            opened = RUN_VIEW
            context = None
            baseline = None
            if name == "windows_execute_command":
                RUN_VIEW = None
                if params.get("confirm") is not True or not STAGED_COMMAND:
                    raise ValueError("Explicit confirmation and a staged command are required")
                issued_owner, command_id, expiry, generation, stamp, preview = STAGED_COMMAND
                if (not hmac.compare_digest(owner, issued_owner) or
                        params.get("command_id") != command_id or time.monotonic() > expiry or
                        generation != previous_generation):
                    STAGED_COMMAND = None
                    raise ValueError("Command ID is invalid, expired, or the desktop changed; Enter was not sent")
                STAGED_COMMAND = None
                if stamp is not None:
                    verified_context, fresh, review = _run_recheck(self,stamp)
                    if review:
                        # The old capability is spent. No Enter here. Only one new
                        # manual review, same expiry, same owner and same console.
                        token=secrets.token_hex(12)
                        replacement=_run_stamp(verified_context,fresh)
                        if time.monotonic() >= expiry or not self.native_authorized():
                            raise ValueError("Command expired. Enter was not sent.")
                        STAGED_COMMAND=(owner,token,expiry,nanokvm_control.desktop_generation(),
                                        replacement,preview)
                        return _review_reply(fresh,start,token)
                    if params.get("after",preview) == "view_change":
                        baseline = view_grid(fresh)
                    if time.monotonic() > expiry:
                        raise ValueError("Command expired. Enter was not sent.")
                if "after" not in params:
                    after = preview
                self.native_action("press_keys", {"keys": ["Enter"], "holdMs": 50})
                info = {"enter_sent": True, "guardChecked": stamp is not None}
            elif name == "windows_stage_command":
                STAGED_COMMAND = None
                command = params.get("command")
                if params.get("input_verified") is not True:
                    raise ValueError("Verify the command input is visible before staging")
                if not isinstance(command, str) or not re.fullmatch(r"[ -~]{1,900}", command) or not command.strip():
                    raise ValueError("Use one command of 1–900 printable ASCII characters")
                if opened is not None:
                    RUN_VIEW = (owner,nanokvm_control.desktop_generation(),time.monotonic()+90,None)
                    if (opened[1] != previous_generation or opened[0] != owner
                            or time.monotonic() >= opened[2] or opened[3] is None):
                        raise ValueError("Run preview invalid. Inspect a fresh frame. No input sent.")
                    context, fresh, review = _run_recheck(self,opened[3])
                    if review:
                        replacement=_run_stamp(context,fresh)
                        if time.monotonic() >= opened[2] or not self.native_authorized():
                            raise ValueError("Preview expired. No input sent.")
                        RUN_VIEW=(owner,nanokvm_control.desktop_generation(),opened[2],replacement)
                        return _review_reply(fresh,start)
                    RUN_VIEW = None
                _check_ascii_command()
                typed = self.native_action("type_text", {"text": command, "delayMs": 8})
                metadata = typed.get("structuredContent") or {}
                if metadata.get("typed") != len(command) or metadata.get("skippedCount"):
                    raise ValueError("NanoKVM did not confirm the full command. Enter was not sent.")
                command_id = secrets.token_hex(12)
                # The connector can open a different transport session for
                # each tool call. Bind to authorized identity + random
                # capability, not that temporary transport session.
                # Choose an observation only. No command text survives staging.
                # Old MCP clients omit new optional properties.
                preview = "frame"
                if re.fullmatch(r"shutdown(?:[.]exe)? +/s +/t +0",command,re.I):
                    preview = "off_or_asleep"
                elif re.fullmatch(r"[a-zA-Z0-9_.-]+(?: +[/\-][a-zA-Z0-9_.-]+)?",command):
                    preview = "view_change"
                info = {"staged": True, "command_id": command_id, "enter_sent": False,
                        "guardChecked":context is not None}
            else:
                STAGED_COMMAND = None
                RUN_VIEW = None
                key = "Tab" if name == "windows_show_windows" else "KeyR"
                if name == "windows_open_run":
                    context = _run_context(self)
                    before = view_grid(_run_frame(self,context))
                    RUN_VIEW = (owner,nanokvm_control.desktop_generation(),time.monotonic()+90,None)
                if params.get("cycleLayout"):
                    response = self.native_action("press_keys", {"keys":["MetaLeft","Space"],"holdMs":55})
                    if response.get("structuredContent",{}).get("ok") is not True:
                        raise ValueError("Layout uncertain. Check a fresh frame.")
                self.native_action("press_keys", {"keys": ["MetaLeft", key], "holdMs": 60})
                info = {"keys_sent": True}
            info.update(screenshot_ok=False, actionMs=round((time.monotonic()-start)*1000))
            image = []
            if after != "off_or_asleep":
                try:
                    # A submitted command may be slow. Poll local fresh frames only,
                    # never resend Enter and never use image changes as proof of focus.
                    delay = {"windows_open_run":.14, "windows_stage_command":.11,
                             "windows_show_windows":.38}.get(name,.35)
                    time.sleep(.06 if after=="view_change" else delay)
                    opening = name == "windows_open_run"
                    deadline = time.monotonic()+(2.6 if opening else 6.0)
                    first = baseline
                    previous = baseline
                    count = 0
                    while True:
                        frame = (_run_frame(self,context) if context else
                                 monitor_view.frame(monitor_call,self.live_frame,{"quality":65,"timeoutMs":1200}))
                        meta = frame["structuredContent"]
                        if not meta.get("captureId") or meta.get("ok") is not True:
                            raise ValueError("Unverified Windows frame")
                        count += 1
                        if opening:
                            grid = view_grid(frame)
                            # Require a material change followed by a different, settled capture.
                            # No input is repeated even if the shortcut had no effect.
                            changed = sum(abs(a-b)>22 for a,b in zip(before,grid))
                            if (previous and previous[0] != meta["captureId"] and changed >= 23
                                    and sum(abs(a-b)>18 for a,b in zip(previous[1],grid)) <= 7):
                                info["settled"] = True
                                break
                            if time.monotonic() >= deadline or count >= 10:
                                info["settled"] = False
                                break
                            previous = meta["captureId"],grid
                            time.sleep(_preview_pause(True,changed>=23,count))
                            continue
                        if after!="view_change":
                            break
                        grid = view_grid(frame)
                        candidate = first is not None and view_changed(first,grid)
                        if first is None:
                            first = grid
                        elif candidate and not view_changed(previous,grid):
                            info["viewChanged"] = True
                            break
                        previous = grid
                        if time.monotonic() >= deadline or count >= 18:
                            info["viewChanged"] = False
                            break
                        time.sleep(_preview_pause(False,candidate,count))
                    item, = [v for v in frame["content"] if v.get("type")=="image"]
                    if not item.get("data") or not self.native_authorized():
                        raise ValueError("Capture unavailable")
                    if opening and info.get("settled"):
                        area=_dialog_area(before,grid,meta)
                        RUN_VIEW = (*RUN_VIEW[:3],_run_stamp(context,frame,area))
                    if name == "windows_stage_command":
                        stamp = _run_stamp(context,frame,opened[3][-1]) if context else None
                        STAGED_COMMAND = (owner,command_id,time.monotonic()+90,
                                          nanokvm_control.desktop_generation(),stamp,preview)
                    image = [item]
                    info.update(screenshot_ok=True,frames=count,
                                frame={k:meta[k] for k in ("captureId","capturedAt","width","height") if k in meta})
                except (ValueError, KeyError, OSError, TypeError, RuntimeError, ImportError):
                    info["message"]="Verify a fresh frame. Do not repeat input."
                if name == "windows_stage_command" and not info["screenshot_ok"]:
                    STAGED_COMMAND = None
                    info.pop("command_id")
        # No keyboard, desktop or USB leases while waiting for the host to turn off.
        if after == "off_or_asleep":
            self.watch_after(info, after, 22000)
        info["totalMs"] = round((time.monotonic()-start)*1000)
        return {"structuredContent": info, "content": [{"type": "text", "text": json.dumps(info)}, *image]}

    def forward_native(self, data, message):
        global STAGED_COMMAND
        params = message.get("params")
        if (message.get("method")=="tools/call" and isinstance(params,dict)
                and params.get("name") in monitor_view.VISUAL_ACTIONS
                and isinstance(params.get("arguments"),dict) and "visual" in params["arguments"]):
            if ("id" not in message or not self.tid_enabled()
                    or not self.native_authorized()):
                self.reply(403,{"error":"Verified desktop, input and capture permissions required"})
                return
            try:
                with DESKTOP_LOCK:
                    STAGED_COMMAND = None
                    result=monitor_view.visual_step(
                        monitor_call,lambda: monitor_view.checked_console(power_rpc),self.native_action,
                        lambda a: monitor_view.live_capture(
                            lambda opts: power_rpc(nanokvm_observer_capture.ACTION,opts),
                            self.tid_capture,self.native_authorized,a),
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
                        if absolute:
                            with nanokvm_control.desktop_activity():
                                STAGED_COMMAND = None
                                result = monitor_view.absolute(monitor_call,self.native_action,name,args)
                        else:
                            wire = (getattr(self,"modern",False) and not hasattr(self.server,"allowed")
                                    and "host_power_status" in EXTRA)
                            expected = None
                            if wire and isinstance(args,dict) and "ifFrame" in args:
                                args = dict(args)
                                expected = args.pop("ifFrame")
                                if (not isinstance(expected,str) or not re.fullmatch(_FRAME_TAG,expected)
                                        or any(args.get(k,0) for k in ("x","y","w","h"))):
                                    raise ValueError("Invalid full-frame comparison")
                            result = self.tid_screen(args)
                            if wire:
                                result = _wire_frame(result, expected, self.arrival_ns)
                        monitor_view.timed_result(result,started,ready)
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
                STAGED_COMMAND = None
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
            if message.get("method") == "tools/list" and response.status == 200:
                self.reply_with_tool_list(message, response)
                return
            if getattr(self,"modern",False):
                if response.status != 200:
                    return self.reply(response.status,dict(jsonrpc="2.0",id=message["id"],
                        error={"code":-32603,"message":"Native MCP request failed"}))
                return self.reply(200,_read_rpc(response,message["id"]))
            # For streaming legacy replies only report confirmed image/HID request acceptance.
            if getattr(self,'lcd_tool',None) in ('press_keys','type_text','move_mouse','click_mouse','scroll_mouse','screenshot'):
                    lcd_notify(self.lcd_tool,response.status,{'result':{}},getattr(self,'lcd_gesture',None))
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
        if getattr(self,"modern",False):
            native = _read_rpc(response,message["id"])
        elif "text/event-stream" in (response.getheader("Content-Type") or ""):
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
            native["result"]["tools"] = [monitor_view.visual_schema(t) for t in native["result"]["tools"]]
            native["result"]["tools"].extend(TOOLS)
            if hasattr(self.server,"allowed"):
                import copy
                allowed=self.server.allowed
                if not isinstance(allowed,(set,frozenset)):
                    allowed=frozenset()
                visible=[]
                for item in native["result"]["tools"]:
                    if item.get("name") not in allowed:
                        continue
                    if item["name"]=="monitor_list" and not monitor_view.INSPECT_SCOPE.issubset(allowed):
                        item=copy.deepcopy(item)
                        for k in ("desktop","region"):
                            item["inputSchema"]["properties"].pop(k,None)
                    visible.append(item)
                native["result"]["tools"]=visible
            if getattr(self,"modern",False):
                # Only the tool definitions are reusable by the same caller.
                # Authorize every invocation against the native server.
                if not hasattr(self.server,"allowed") and "host_power_status" in EXTRA:
                    native["result"]["tools"] = [_wire_schema(t) for t in native["result"]["tools"]]
                native["result"].update(ttlMs=60000,cacheScope="private")
        self.reply(200, native, session)

    do_GET = do_POST = do_DELETE = handle_mcp



def notify_mcp_ready():
    endpoint = os.environ.get("NOTIFY_SOCKET")
    if not endpoint:
        return
    if endpoint.startswith("@"):
        endpoint = "\0" + endpoint[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.settimeout(1.0)
        sender.connect(endpoint)
        sender.sendall(b"READY=1")


def serve(address, cls, handler, permissions, configure=None):
    Path(address).unlink(missing_ok=True)
    with cls(address, handler) as server:
        if configure:
            configure(server)
        os.chmod(address, permissions)
        if handler is MCPHandler and address == MCP_SOCKET and configure is configure_mcp:
            notify_mcp_ready()
        server.serve_forever()


def configure_mcp(server):
    if PC_INTERNAL is None or nanokvm_windows_jobs is None:
        raise RuntimeError("Missing appliance modules")
    credential = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "mcp-header"
    server.authorization = credential.read_text().strip()
    if not server.authorization.startswith("Bearer nap_mcp_"):
        raise RuntimeError("Missing NanoKVM MCP credential")


if __name__ == "__main__":
    def stop(signum, frame):
        nanokvm_observer.INSTANCE.close()
        PC_INTERNAL.close()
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
