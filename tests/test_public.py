"""Offline checks. No real credentials, device, screenshots or tunnel."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import start


class Launch(unittest.TestCase):
    def test_scopes(self):
        self.assertEqual(start.HEALTH, {"device_health", "observe_status"})
        self.assertLess(start.HEALTH, start.VIEW)
        self.assertLess(start.VIEW, start.DESKTOP)
        self.assertFalse(start.DESKTOP & (start.ATX | start.FILES | start.ISO))
        self.assertEqual(len(start.DESKTOP | start.ATX | start.FILES | start.ISO), 28)

    def test_command(self):
        args = start.command("tunnel-client", "tunnel_" + secrets.token_hex(16), "/tmp/example.sock")
        self.assertIn("Authorization: env:TID_LOCAL_HEADER", args)
        self.assertIn("127.0.0.1:0", args)
        self.assertIn("url=http://localhost/api/mcp,channel=main,unix-socket=/tmp/example.sock", args)
        with self.assertRaises(ValueError):
            start.command("tunnel-client", "", "/tmp/example.sock")


class Device(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(packet["method"])
        result = {}
        if packet["method"] == "tools/list":
            result["tools"] = [{"name": t} for t in ("screenshot", "type_text")]
        payload = json.dumps({"jsonrpc": "2.0", "id": packet["id"], "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@unittest.skipUnless(sys.platform == "linux", "Device integration needs Linux sockets and flock")
class Integration(unittest.TestCase):
    def setUp(self):
        import mcp_extra as core
        self.core = core
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        start.prepare(core, Path(tmp.name))
        self.device = ThreadingHTTPServer(("127.0.0.1", 0), Device)
        self.device.calls = []
        self.serve(self.device)
        client = patch.object(core, "UnixHTTPConnection", lambda host, timeout:
                              http.client.HTTPConnection(*self.device.server_address, timeout=timeout))
        client.start()
        self.addCleanup(client.stop)
        self.address = str(Path(tmp.name) / "local.sock")
        self.server = core.HTTPUnixServer(self.address, core.MCPHandler)
        self.server.authorization = secrets.token_hex(16)
        self.server.allowed = start.HEALTH
        self.serve(self.server)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def rpc(self, method, params):
        con = http.client.HTTPConnection("localhost", timeout=5)
        con.sock = socket.socket(socket.AF_UNIX)
        con.sock.settimeout(5)
        con.sock.connect(self.address)
        try:
            con.request("POST", "/api/mcp", json.dumps({"jsonrpc": "2.0", "id": 1,
                        "method": method, "params": params}), {"Authorization": self.server.authorization,
                        "Mcp-Session-Id": "unit-test", "Content-Type": "application/json"})
            r = con.getresponse()
            self.assertEqual(r.status, 200)
            return json.loads(r.read())
        finally:
            con.close()

    def test_discovery(self):
        tools = self.rpc("tools/list", {})["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, start.HEALTH)
        self.assertEqual(len(self.core.EXTRA), 30)
        self.assertEqual(len(self.core.TOOLS), len(self.core.EXTRA))

    def test_health(self):
        result = self.rpc("tools/call", {"name": "device_health"})["result"]
        self.assertIn("memory", result["structuredContent"])
        self.assertEqual(self.device.calls, ["ping"])

    def test_profile(self):
        self.assertIn("error", self.rpc("tools/call", {"name": "screenshot"}))
        self.assertEqual(self.device.calls, [])

    def test_storage(self):
        self.server.allowed = start.FILES
        def call(tool, **args):
            return self.rpc("tools/call", {"name": tool, "arguments": args})["result"]
        sample = dict(name="sample.txt", encoding="utf8")
        self.assertFalse(call("file_write", **sample, data="Кадр").get("isError"))
        self.assertTrue(call("file_write", **sample, data="Б").get("isError"))
        self.assertEqual(call("file_read", **sample)["structuredContent"]["data"], "Кадр")
        self.assertFalse(call("file_archive", name=sample["name"]).get("isError"))
        self.assertFalse(call("file_restore", name=sample["name"]).get("isError"))

    def test_atx_status(self):
        with patch.object(self.core, "host_state", return_value={"state": "on"}):
            self.assertEqual(self.core.power_action("host_power_status", False), {"state": "on"})
            self.assertFalse(self.core.power_action("host_power_on", False)["button_pressed"])
            with self.assertRaises(ValueError):
                self.core.power_action("host_shutdown", False)


if __name__ == "__main__":
    unittest.main()
