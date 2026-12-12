"""Local hardware broker. The operator selects capabilities on the device."""
import argparse
import json
import os
from pathlib import Path
import pwd
import socket
import struct
from socketserver import UnixStreamServer, StreamRequestHandler

import mcp_extra as core
from start import ATX, ATX_SOCKET, HID, MEDIA


def dispatch(name, params, allowed):
    if name not in allowed or not isinstance(params, dict):
        raise ValueError("Hardware operation disabled")
    if name in ATX:
        return core.power_action(name, params.get("confirm"))
    if name in core.nanokvm_hid_reset.NAMES:
        return core.nanokvm_hid_reset.action(name, params)
    if name in core.HID_ROOT:
        with core.nanokvm_control.desktop_activity():
            return core.nanokvm_hid.action(name, params)
    if name in MEDIA:
        with core.nanokvm_control.usb_activity():
            return core.nanokvm_media.media_mount(name, params)
    raise ValueError("Unknown hardware command")


class Handler(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(3)
        uid = struct.unpack("3i", self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != self.server.operator:
            return
        try:
            msg = json.loads(self.rfile.readline(4096))
            name = msg["name"]
            result = {"ok": True, "data": dispatch(name, msg.get("params", {}), self.server.allowed)}
        except (ValueError, KeyError, TypeError, OSError):
            result = {"ok": False, "error": "Check hardware, permissions and local confirmation."}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atx", action="store_true")
    parser.add_argument("--hid", action="store_true")
    parser.add_argument("--media", action="store_true")
    args = parser.parse_args()
    allowed = set()
    owner = pwd.getpwnam("tid-guard")
    if os.getuid() != 0 or owner.pw_uid == 0:
        raise SystemExit("Dedicated tid-guard account required")
    if args.atx or not (args.hid or args.media):
        if input("Verified Pro GPIO 7/35/75 and ATX harness? Type ATX to continue: ") != "ATX":
            return
        core.host_state()
        for pin in (core.POWER_PIN, core.RESET_PIN):
            if not pin.is_file() or not os.access(pin, os.W_OK):
                raise SystemExit("ATX pin unavailable")
        allowed.update(ATX)
    if args.hid:
        if not core.nanokvm_hid.GADGET.is_dir() or input("Enable HID including USB reset? Type HID: ") != "HID":
            return
        allowed.update(HID)
    if args.media:
        media = core.nanokvm_media
        media.ROOT = Path("/var/lib/tid-guard-media")
        if not media.LUN.is_dir() or input("Enable verified read-only ISO? Type ISO: ") != "ISO":
            return
        media.ROOT.mkdir(mode=0o700, exist_ok=True)
        info = media.ROOT.lstat()
        if media.ROOT.is_symlink() or info.st_uid != 0 or info.st_mode & 0o077:
            raise SystemExit("Need a root-only ISO directory")
        allowed.update(MEDIA)
    os.umask(0o077)
    path = Path(ATX_SOCKET)
    path.parent.mkdir(mode=0o700)
    try:
        os.chown(path.parent, 0, owner.pw_gid)
        path.parent.chmod(0o710)
        control = core.nanokvm_control
        control.RUNTIME = path.parent
        control.STATE = Path("/var/lib/tid-guard-hardware")
        control.STATE.mkdir(mode=0o700, exist_ok=True)
        if control.STATE.is_symlink() or control.STATE.stat().st_uid or control.STATE.stat().st_mode & 0o022:
            raise SystemExit("Hardware state must be root owned")
        os.chown(control.STATE, 0, owner.pw_gid)
        control.STATE.chmod(0o2750)
        control.JOBS = control.STATE / "jobs"
        control.JOBS.mkdir(mode=0o700, exist_ok=True)
        for item in ("usb.lock", "files.lock", "desktop.lock", "jobs.lock", "generation", "capabilities"):
            entry = path.parent / item
            entry.touch(exist_ok=False)
            os.chown(entry, 0, owner.pw_gid)
            entry.chmod(0o640 if item == "capabilities" else 0o660)
        (path.parent / "capabilities").write_text(" ".join(sorted(allowed)))
        with UnixStreamServer(ATX_SOCKET, Handler) as server:
            server.operator = owner.pw_uid
            server.allowed = allowed
            os.chown(path, 0, owner.pw_gid)
            path.chmod(0o660)
            print("Ready ·", ", ".join(sorted(allowed)), "· Ctrl+C to stop")
            server.serve_forever()
    finally:
        path.unlink(missing_ok=True)
        for item in ("usb.lock", "files.lock", "desktop.lock", "jobs.lock", "generation", "capabilities"):
            (path.parent / item).unlink(missing_ok=True)
        path.parent.rmdir()


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        pass
