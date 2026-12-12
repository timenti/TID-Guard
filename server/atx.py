"""Optional, local-only ATX module. No tunnel keys or PC login data."""
import json
import os
from pathlib import Path
import pwd
import socket
import struct
from socketserver import UnixStreamServer, StreamRequestHandler

import mcp_extra as core
from start import ATX, ATX_SOCKET


class Handler(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(3)
        uid = struct.unpack("3i", self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid != self.server.operator:
            return
        try:
            msg = json.loads(self.rfile.readline(1024))
            name = msg["name"]
            if name not in ATX:
                return
            result = {"ok": True, "data": core.power_action(name, msg.get("confirm"))}
        except (ValueError, KeyError, TypeError, OSError):
            result = {"ok": False, "error": "Check power state and confirmation before retrying."}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def run():
    owner = pwd.getpwnam("tid-guard")
    if os.getuid() != 0 or owner.pw_uid == 0:
        raise SystemExit("Dedicated tid-guard account required")
    if input("Verified Pro GPIO 7/35/75 and ATX harness? Type ATX to continue: ") != "ATX":
        return
    core.host_state()
    for pin in (core.POWER_PIN, core.RESET_PIN):
        if not pin.is_file() or not os.access(pin, os.W_OK):
            raise SystemExit("ATX pin unavailable")
    os.umask(0o077)
    path = Path(ATX_SOCKET)
    path.parent.mkdir(mode=0o700)
    try:
        os.chown(path.parent, 0, owner.pw_gid)
        path.parent.chmod(0o710)
        with UnixStreamServer(ATX_SOCKET, Handler) as server:
            server.operator = owner.pw_uid
            os.chown(path, 0, owner.pw_gid)
            path.chmod(0o660)
            print("ATX ready · Ctrl+C to stop")
            server.serve_forever()
    finally:
        path.unlink(missing_ok=True)
        path.parent.rmdir()


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        pass
