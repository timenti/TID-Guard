"""Linux CI only. No systemd changes, mail delivery, hardware or existing profiles."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from zipfile import ZipFile

import aiohttp
import suite


async def run(root):
    args = SimpleNamespace(domain="example.org", native_port=443, usb_kvm="192.168.56.1",
                           usb_windows="192.168.56.2", smtp_host="smtp.example.org",
                           sender="sender@example.org", smtp_user=None)
    hosts = suite.stage(root, args, "0" * 64)
    def at(path):
        return root / path.relative_to("/")
    app, files, cfg = map(at, (suite.APP, suite.FILES, suite.CONF))
    subprocess.run(["systemd-analyze", "verify", *(at(suite.SYSTEM) / name for name in suite.UNITS)], check=True)
    for directory in (files, at(suite.STATE), at(suite.RUNTIME)):
        directory.mkdir(mode=0o700, parents=True)
    sys.path.insert(0, str(app / "storage"))
    from first_setup import initialize
    import exchange_usb_guard
    from exchange_core import ExchangeError
    os.environ["TID_SUITE_STORAGE"] = "1"
    with open("/etc/tid-suite/usb.lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with exchange_usb_guard.usb_activity():
                raise AssertionError("USB transfer should be paused during exclusive access")
        except ExchangeError as error:
            assert error.code == "hardware_busy"
    with exchange_usb_guard.usb_activity():
        pass
    storage = app / "storage"
    py = [sys.executable, "-EBs"]
    s3 = [*py, str(storage / "exchange_s3.py"), "--root", str(files)]
    subprocess.run([*s3, "provision", "--config", files / "s3.json", "--endpoint", "https://" + hosts[2]], check=True)
    first = files / "first"
    initialize(files, app / "Windows-Setup.zip", first, secrets.token_urlsafe(27))
    with ZipFile(first / "Windows-Setup-private.zip") as z:
        assert {"Setup.cmd", "Windows-connection.json", "monitor-pairing.token", "Storage/HostBridge.cs"} <= set(z.namelist())
        assert z.read("monitor-pairing.token") == (first / "monitor-token").read_bytes()
        profile = json.loads(z.read("Windows-connection.json").decode("utf-8-sig"))
        assert profile["host"]["usb_host_ipv4"] == args.usb_windows
        assert profile["storage_origin"] == "https://" + hosts[1]
    with ZipFile(app / "Windows-Setup.zip") as z:
        assert "monitor-pairing.token" not in z.namelist() and "Windows-connection.json" not in z.namelist()
    try:
        initialize(files, app / "Windows-Setup.zip", first)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Re-exported existing installation")
    suite.write(first / "smtp-password", secrets.token_hex(18), 0o600)
    env = dict(os.environ, CREDENTIALS_DIRECTORY=str(first), TID_SUITE_STORAGE="1", TID_WINDOWS_READER="1")
    procs = []
    try:
        for cmd in ([*py, storage / "exchange_server.py", "--root", files, "serve", "--config", cfg / "storage.json"],
                    [*s3, "serve", "--config", files / "s3.json"],
                    [*py, app / "guard/guard_launch.py", "--config", cfg / "guard.json"]):
            procs.append(subprocess.Popen(cmd, env=env))
        for _ in range(120):
            assert all(p.poll() is None for p in procs), "service exited during startup"
            try:
                for port in suite.PORTS:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        pass
                break
            except OSError:
                await asyncio.sleep(.1)
        else:
            raise TimeoutError("service startup")
        assert (at(suite.RUNTIME) / "approval.sock").is_socket()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            base = "http://127.0.0.1:28700"
            for path, file in [("/", "web/index.html"), ("/assets/tid-shell.js", "web/assets/tid-shell.js"),
                               ("/exchange/", "exchange/index.html")]:
                async with client.get(base + path, headers={"Host": hosts[0]}) as response:
                    assert response.status == 200 and await response.read() == (app / "guard" / file).read_bytes()
            async with client.ws_connect(base + "/guard/channel", headers={"Host": hosts[0]},
                                         origin="https://" + hosts[0]) as ws:
                greeting = await ws.receive_json()
                assert greeting["type"] == "hello" and greeting["ownerSetup"] is True
            async with client.get("http://127.0.0.1:28445/", headers={"Host": hosts[1]}) as response:
                assert response.status == 200 and await response.read() == (storage / "web/index.html").read_bytes()
        print("OK: new install, paired Windows package, Guard, LCD socket, Storage, S3 and web assets")
    finally:
        for process in procs:
            if process.poll() is None:
                process.terminate()
        for process in procs:
            process.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tid-ci-") as directory:
        asyncio.run(run(Path(directory)))
