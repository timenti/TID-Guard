"""Offline checks. No real credentials, device, screenshots or tunnel."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import start
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import windows_read


class WindowsReadStatusTests(unittest.TestCase):
    def test_logon_is_a_verified_online_console_state(self):
        with patch.object(windows_read, "fetch", return_value={"online": True, "state": "logon"}):
            self.assertEqual(windows_read.status(), {
                "agent_online": True, "console_state": "logon",
                "verified": True, "unlock_available": False,
            })

    def test_offline_never_becomes_a_locked_console(self):
        with patch.object(windows_read, "fetch", return_value={"online": False, "state": "unknown"}):
            self.assertEqual(windows_read.status(), {
                "agent_online": False, "console_state": "unknown",
                "verified": False, "unlock_available": False,
            })


class Launch(unittest.TestCase):
    def test_scopes(self):
        self.assertEqual(start.HEALTH, {"device_health", "observe_status"})
        self.assertLess(start.HEALTH, start.VIEW)
        self.assertLess(start.VIEW, start.DESKTOP)
        self.assertFalse(start.DESKTOP & (start.ATX | start.FILES | start.ISO))
        self.assertEqual(len(start.DESKTOP | start.ATX | start.FILES | start.ISO), 29)

    def test_command(self):
        args = start.command("tunnel-client", "tunnel_" + secrets.token_hex(16), "/tmp/example.sock")
        self.assertIn("Authorization: env:TID_LOCAL_HEADER", args)
        self.assertEqual(args.count("--control-plane.poll-timeout"),1)
        self.assertEqual(args[args.index("--control-plane.poll-timeout")+1],"5s")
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
            result["tools"] = [{"name": t} for t in ("screenshot", "click_mouse", "move_mouse",
                      "scroll_mouse", "press_keys", "type_text")]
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

    def test_sessionless_probe(self):
        response = self.rpc("server/discover", {})
        self.assertEqual(response["error"]["code"], -32601)
        self.assertEqual(response["id"], 1)
        self.assertNotIn("result", response)
        self.assertEqual(self.device.calls, [])

    def test_discovery(self):
        tools = self.rpc("tools/list", {})["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, start.HEALTH)
        expected = json.loads((Path(__file__).resolve().parents[1] / "docs/mcp-catalogue.json").read_text("utf8"))
        scopes = (start.DESKTOP | start.FILES | start.ISO | start.ATX | start.HID | start.MEDIA |
                  start.USB | start.WINDOWS_READ | start.MONITOR_CONTROL | start.PC_UNLOCK)
        self.assertEqual(len(self.core.TOOLS), len(self.core.EXTRA))
        self.assertEqual(len(self.core.EXTRA), 42)
        self.assertEqual(set(expected) - scopes, {"windows_job_finish", "windows_stage_command",
                                                 "windows_execute_command"})
        # Test fixture only. No command execution, pairing or hardware involved.
        for allowed in [start.VIEW, start.DESKTOP, scopes, set(expected), start.HEALTH]:
            self.server.allowed = allowed
            listed = self.rpc("tools/list", {})["result"]["tools"]
            self.assertEqual(sorted(t["name"] for t in listed), sorted(allowed))
        self.assertEqual(len(expected), 48)

    def test_health(self):
        result = self.rpc("tools/call", {"name": "device_health"})["result"]
        self.assertIn("memory", result["structuredContent"])
        self.assertEqual(self.device.calls, ["ping"])

    def test_profile(self):
        self.assertIn("error", self.rpc("tools/call", {"name": "screenshot"}))
        self.assertEqual(self.device.calls, [])

    def test_windows_shortcut_only(self):
        self.server.allowed = start.DESKTOP
        with patch.object(self.core.MCPHandler, "native_action", return_value={"content": []}) as action, \
                patch.object(self.core, "_run_context", return_value=("test",{})), \
                patch.object(self.core, "_run_frame", side_effect=[{},OSError("capture lost")]) as frame, \
                patch.object(self.core, "view_grid", return_value=(0,)):
            response = self.rpc("tools/call", {"name": "windows_open_run", "arguments": {"command": "ignored"}})
            self.assertTrue(response["result"]["isError"])
            action.assert_not_called()
            result = self.rpc("tools/call", {"name": "windows_open_run"})["result"]
            self.assertTrue(result["structuredContent"]["keys_sent"])
            self.assertFalse(result["structuredContent"]["screenshot_ok"])
            self.assertEqual([x.args[0] for x in action.call_args_list], ["press_keys"])
            self.assertEqual(frame.call_count,2)
            self.assertEqual(action.call_args_list[0].args[1]["keys"], ["MetaLeft", "KeyR"])

    def test_mcp_display_control_is_separate_from_reports(self):
        self.server.allowed = start.DESKTOP | start.WINDOWS_READ
        rev = "c" * 32
        args = {"monitor": 2, "revision": rev}
        def call(name, params):
            return self.rpc("tools/call", {"name": name, "arguments": params})
        self.assertIn("error", call("monitor_select", args))
        self.server.allowed = self.server.allowed | start.MONITOR_CONTROL
        self.assertTrue(call("monitor_select", {"monitor": True, "revision": rev})["result"]["isError"])
        self.assertTrue(call("monitor_select", {"monitor": 2})["result"]["isError"])
        with patch.object(self.core.windows_read, "monitor_call", return_value={"mode": 2, "revision":rev}) as switch, \
                patch.object(self.core.MCPHandler,"tid_capture",side_effect=OSError("capture unavailable")):
            result=call("monitor_select", args)["result"]["structuredContent"]
            self.assertEqual(result["mode"],2)
            self.assertFalse(result["screenshot_ok"])
            self.assertEqual([x.args for x in switch.call_args_list],
                             [("monitor_list",{}),("monitor_select",args)])

    def test_desktop_requires_each_permission_and_explicit_opt_in(self):
        scope = self.core.monitor_view.INSPECT_SCOPE
        def schema():
            return next(t for t in self.rpc("tools/list", {})["result"]["tools"]
                        if t["name"] == "monitor_list")["inputSchema"]["properties"]
        def call(**args):
            return self.rpc("tools/call", {"name":"monitor_list", "arguments":args})["result"]
        with patch.object(self.core.monitor_view, "inspect_desktop", return_value={"content":[]}) as inspect, \
                patch.object(self.core.windows_read, "monitor_call", return_value={"mode":2}) as inventory:
            for missing in scope - {"monitor_list"}:
                self.server.allowed = scope - {missing}
                self.assertNotIn("desktop", schema())
                self.assertTrue(call(desktop=True)["isError"])
            self.server.allowed = scope.copy()
            self.assertIn("desktop", schema())
            self.assertTrue(call(desktop=1)["isError"])
            self.assertTrue(call(desktop=True, extra=True)["isError"])
            self.assertEqual(call()["structuredContent"], {"mode":2})
            inventory.assert_called_once_with("monitor_list", {})
            inspect.assert_not_called()
            self.assertEqual(call(desktop=True), {"content":[]})
            inspect.assert_called_once()

    def test_windows_reports(self):
        bridge = self.core.windows_read
        self.server.windows_jobs = bridge.Jobs()
        self.assertIn("error", self.rpc("tools/call", {"name": "pc_status"}))
        self.server.allowed = start.VIEW | start.WINDOWS_READ
        def call(name, **args):
            return self.rpc("tools/call", {"name": name, "arguments": args})["result"]
        def fixture(packet):
            return {"status": {"state": "unlocked", "online": True},
                    "monitors": {"monitors": [{"id": 3, "width": 800, "height": 600}]},
                    "monitor_capture": {"jpeg": "/9j/2Q=="}}[packet["kind"]]
        def wait_for(kind, **args):
            job = call("windows_job_prepare", kind=kind, **args)["structuredContent"]["job_id"]
            for _ in range(50):
                reply = call("windows_job_result", job_id=job)["structuredContent"]
                if reply["state"] != "pending":
                    return reply
                time.sleep(.02)
            self.fail("report timeout")
        with patch.object(bridge, "fetch", side_effect=fixture) as fetch:
            for params in ({"kind":"powershell"}, {"kind":"monitors","script":"ignored"},
                           {"kind":"monitor_capture","monitor":True}, {"kind":"archive_folder"}):
                self.assertTrue(call("windows_job_prepare", **params)["isError"])
            fetch.assert_not_called()
            self.assertFalse(call("pc_status")["structuredContent"]["unlock_available"])
            self.assertTrue(wait_for("recovery_readiness")["report"]["verified"])
            report = wait_for("monitors")
            self.assertEqual(report["report"]["monitors"][0]["id"], 3)
            self.assertTrue(call("windows_job_screenshot",job_id=report["job_id"])["isError"])
            item = wait_for("monitor_capture", monitor=3)
            self.assertTrue(item["artifact_ready"])
            job = item["job_id"]
            count = fetch.call_count
            for _ in range(2):
                self.assertEqual(call("windows_job_screenshot", job_id=job)["content"][1]["data"], "/9j/2Q==")
            self.assertEqual(fetch.call_count, count)
            with self.assertRaises(ValueError):
                self.server.windows_jobs.handle("windows_job_result", {"job_id":job}, b"other")
            self.server.windows_jobs._expire(job)
            self.assertTrue(call("windows_job_result", job_id=job)["isError"])
        with patch.object(bridge, "fetch", return_value={"state":"locked","online":True}) as fetch:
            self.assertEqual(wait_for("monitor_capture",monitor=3)["state"], "failed")
            fetch.assert_called_once_with({"kind":"status"})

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
