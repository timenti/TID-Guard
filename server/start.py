"""Foreground launcher for TID Guard. Run on a NanoKVM Pro, not the controlled PC."""
import argparse
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.request
import warnings
import zipfile
from contextlib import ExitStack

VERSION = "v0.0.23"
SHA256 = {
    "aarch64": "eb2613d8d6dbcfdb6ed1babf9e7cedb031a4294e9ebddeead74b59621a06787a",
    "x86_64": "efec9415c4a565f569d93cb535782428bf53d0ec9566afbb80a352e8525c192f",
}
HEALTH = {"device_health", "observe_status"}
VIEW = HEALTH | {"screenshot", "observe", "observe_start", "observe_stop"}
DESKTOP = VIEW | {"click_mouse", "move_mouse", "press_keys", "type_text", "scroll_mouse",
                  "hid_key_sequence", "windows_show_windows", "windows_open_run"}
WINDOWS_READ = {"pc_status", "windows_job_prepare", "windows_job_result", "windows_job_screenshot"}
PC_UNLOCK = {"pc_status", "pc_unlock", "pc_unlock_result"}
MONITOR_CONTROL = {"monitor_list", "monitor_select"}
PROFILES = {"health": HEALTH, "view": VIEW, "desktop": DESKTOP}
FILES = {"file_list", "file_read", "file_read_chunk", "file_write", "file_assemble",
         "file_archive", "file_restore"}
ISO = {"iso_status", "iso_download", "iso_verify"}
ATX = {"host_power_status", "host_power_on", "host_shutdown", "host_hard_reset",
       "host_force_power_off"}
ATX_SOCKET = "/run/tid-guard-atx/power.sock"
HID = {"hid_drag", "hid_release", "hid_status", "hid_reset_status", "reset_hid"}
MEDIA = {"iso_attach", "iso_eject"}
USB = {"file_transfer_ticket"}


def hardware(core, enabled):
    base = Path(ATX_SOCKET).parent
    if not Path(ATX_SOCKET).is_socket() or base.stat().st_uid or base.stat().st_mode & 0o022:
        raise ValueError("Hardware service unavailable")
    if not enabled.issubset(set((base / "capabilities").read_text().split())):
        raise ValueError("Enable the requested hardware modules locally")
    core.POWER_SOCKET = ATX_SOCKET
    core.nanokvm_control.RUNTIME = base
    core.nanokvm_control.STATE = Path("/var/lib/tid-guard-hardware")


def start_usb(stack, transfer, interface):
    import fcntl
    import ipaddress
    import socket
    import struct
    if not re.fullmatch(r"usb[0-9]+", interface):
        raise ValueError("Select the dedicated USB gadget interface")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        record = struct.pack("256s", interface.encode("ascii"))
        addr = ipaddress.IPv4Address(fcntl.ioctl(sock, 0x8915, record)[20:24])
        mask = socket.inet_ntoa(fcntl.ioctl(sock, 0x891b, record)[20:24])
    subnet = ipaddress.ip_network(f"{addr}/{mask}", strict=False)
    if not 24 <= subnet.prefixlen <= 30 or not any(subnet.subnet_of(ipaddress.ip_network(n))
            for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Private USB subnet required")
    transfer.USB_ADDRESS, transfer.USB_SUBNET = str(addr), subnet
    transfer.TICKETS = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="tid-usb-")))
    cert = transfer.TICKETS / "usb.crt"
    subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048",
                    "-subj", "/CN=TID-USB", "-days", "1", "-keyout", str(cert.with_suffix(".key")),
                    "-out", str(cert)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server = stack.enter_context(transfer.listener(cert))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)


def client(root):
    arch = platform.machine()
    if arch not in SHA256:
        raise ValueError("Unsupported architecture")
    suffix = "arm64" if arch == "aarch64" else "amd64"
    url = (f"https://github.com/openai/tunnel-client/releases/download/{VERSION}/"
           f"tunnel-client-{VERSION}-linux-{suffix}.zip")
    archive = root / (VERSION + ".zip")
    if not archive.exists():
        print(f"OpenAI tunnel-client {VERSION} · загрузка с GitHub")
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            try:
                with urllib.request.urlopen(url, timeout=60) as response:
                    if not response.url.startswith("https://"):
                        raise ValueError("HTTPS required")
                    shutil.copyfileobj(response, tmp)
                tmp.close()
                Path(tmp.name).replace(archive)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    digest = hashlib.sha256()
    with archive.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != SHA256[arch]:
            raise ValueError("Archive checksum mismatch")
        stream.seek(0)
        with zipfile.ZipFile(stream) as z:
            for name in ("tunnel-client", "cloudflared", "cloudflared-manifest.json", "LICENSE", "NOTICE"):
                with z.open(name) as part, tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
                    shutil.copyfileobj(part, f)
                Path(f.name).chmod(0o700 if name in ("tunnel-client", "cloudflared") else 0o600)
                Path(f.name).replace(root / name)
    return root / "tunnel-client"


def local_connection(cert):
    # Only the on-board loopback endpoint. Trust the owner's local, root-managed
    # device certificate. Check exact leaf equality before sending any bytes.
    pin = ssl.PEM_cert_to_DER_cert(Path(cert).read_text(encoding="ascii"))
    context = ssl.create_default_context(cafile=str(cert))
    context.check_hostname = False
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN

    class LocalHTTPS(http.client.HTTPSConnection):
        def __init__(self, _host, timeout=15):
            super().__init__("127.0.0.1", port=443, context=context, timeout=timeout)

        def connect(self):
            super().connect()
            if self.sock.getpeercert(binary_form=True) != pin:
                self.close()
                raise ssl.SSLError("Local device certificate mismatch")
    return LocalHTTPS


def probe(connection, authorization):
    """Check the device key without opening a desktop or sending HID events."""
    conn = connection("localhost")
    try:
        conn.request("POST", "/api/mcp", json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "tid-guard-check", "version": "2.0"}}}),
            {"Content-Type": "application/json", "Authorization": authorization,
             "Accept": "application/json, text/event-stream"})
        response = conn.getresponse()
        if response.status != 200 or not response.getheader("Mcp-Session-Id"):
            raise ValueError(f"MCP initialization failed · HTTP {response.status}")
        sid = response.getheader("Mcp-Session-Id")
        response.close()
    finally:
        conn.close()
    conn = connection("localhost")
    try:
        conn.request("DELETE", "/api/mcp", headers={"Authorization": authorization,
                                                    "Mcp-Session-Id": sid})
        conn.getresponse().close()
    finally:
        conn.close()


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected owner-only directory")
    return path


def prepare(core, root):
    control, transfer = core.nanokvm_control, core.nanokvm_transfer
    control.RUNTIME = private(root / "locks")
    control.STATE = private(root / "state")
    control.JOBS = private(root / "jobs")
    for item in ("usb.lock", "files.lock", "desktop.lock", "jobs.lock", "generation"):
        (control.RUNTIME / item).touch(mode=0o600, exist_ok=True)
    core.FILES = transfer.FILES = private(root / "exchange")
    transfer.ARCHIVE = private(root / "archive")
    core.nanokvm_media.ROOT = private(root / "iso")


def command(executable, tunnel, address):
    if not re.fullmatch(r"tunnel_[a-zA-Z0-9_-]{8,128}", tunnel):
        raise ValueError("Invalid tunnel ID")
    return [str(executable), "run", "--control-plane.tunnel-id", tunnel,
            # Bound how long an empty poll from a previous process can remain pending.
            "--control-plane.poll-timeout", "5s",
            "--health.listen-addr", "127.0.0.1:0", "--admin-ui.enabled=false",
            "--mcp.oauth-discovery", "disabled", "--log.format", "json", "--log.level", "warn",
            "--mcp.server-url", "url=http://localhost/api/mcp,channel=main,unix-socket=" + address,
            "--mcp.extra-headers", "Authorization: env:TID_LOCAL_HEADER"]


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="health")
    parser.add_argument("--windows-read", action="store_true", help="Read paired Windows console and display reports")
    parser.add_argument("--pc-unlock", action="store_true", help="Enable the local V5 PC unlock command")
    parser.add_argument("--monitor-control", action="store_true", help="Allow desktop agents to choose a TID Host display")
    parser.add_argument("--files", action="store_true", help="Enable private transfer directory")
    parser.add_argument("--usb-interface", metavar="usb0", help="Enable USB transfer tickets with --files")
    parser.add_argument("--hid", action="store_true", help="Enable the local HID module with desktop")
    parser.add_argument("--media", action="store_true", help="Enable owner-approved virtual media with --iso")
    parser.add_argument("--atx", action="store_true", help="Require a separate ATX broker and desktop profile")
    parser.add_argument("--iso", action="store_true", help="Enable ISO catalogue, download and verification")
    parser.add_argument("--check", action="store_true", help="Check locally without starting a tunnel")
    parser.add_argument("--cert", type=Path, default=Path("/etc/kvm/server.crt"))
    args = parser.parse_args()
    if sys.platform != "linux" or sys.version_info < (3, 10) or os.getuid() == 0:
        raise SystemExit("Нужен Linux NanoKVM Pro, Python 3.10+ и отдельный пользователь без root.")
    if not sys.stdin.isatty():
        raise SystemExit("Запустите мастер в личном терминале.")
    import mcp_extra as core
    import fcntl
    os.umask(0o077)
    warnings.simplefilter("error", getpass.GetPassWarning)
    root = private(Path.home() / ".tid-guard")
    lock = (root / "instance.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    prepare(core, root)
    core.UnixHTTPConnection = local_connection(args.cert)
    allowed = PROFILES[args.profile] | (FILES if args.files else set()) | (ISO if args.iso else set())
    if args.windows_read:
        if args.profile not in ("view", "desktop"):
            parser.error("--windows-read requires --profile view or desktop")
        if core.windows_read.fetch({"kind": "ping"}) != {"ready": True}:
            parser.error("Start the matching TID Guard Windows reader first")
        allowed = allowed | WINDOWS_READ
    if args.pc_unlock:
        if args.profile != "desktop" or not args.hid:
            parser.error("--pc-unlock requires --profile desktop and --hid")
        allowed = allowed | PC_UNLOCK
    if args.monitor_control:
        if args.profile != "desktop":
            parser.error("--monitor-control requires the desktop profile")
        if core.windows_read.monitor_call("ping", {}) != {"ready": True}:
            parser.error("Enable TID_MONITOR_CONTROL in Guard first")
        allowed = allowed | MONITOR_CONTROL
    if args.usb_interface and not args.files:
        parser.error("--usb-interface requires --files")
    if args.usb_interface:
        allowed = allowed | USB
    extra = (ATX if args.atx else set()) | (HID if args.hid else set()) | (MEDIA if args.media else set())
    if extra:
        if args.profile != "desktop" or (args.media and not args.iso):
            parser.error("Use --profile desktop for hardware and --iso with --media")
        hardware(core, extra)
        allowed = allowed | extra
    print("TID Guard   /   " + ", ".join(sorted(allowed)))
    key = getpass.getpass("Ключ MCP этой NanoKVM (ввод скрыт) → ").strip()
    if not re.fullmatch(r"nap_mcp_[!-~]{8,512}", key):
        raise ValueError("Invalid device key format")
    auth = "Bearer " + key
    probe(core.UnixHTTPConnection, auth)
    print("NanoKVM ответила. Снимки и ввод не запрашивались.")
    if args.check:
        return 0
    exe = client(private(root / "bin"))
    tunnel = input("ID личного туннеля OpenAI → ").strip()
    with tempfile.TemporaryDirectory(prefix="tid-", dir="/tmp") as tmp:
        address = str(Path(tmp) / "mcp.sock")
        cmd = command(exe, tunnel, address)
        runtime_key = getpass.getpass("Ключ OpenAI для запуска туннеля (ввод скрыт) → ").strip()
        if not runtime_key or not runtime_key.isprintable():
            raise ValueError("Missing runtime key")
        env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "CONTROL_PLANE_API_KEY": runtime_key,
               "TID_LOCAL_HEADER": auth}
        with ExitStack() as stack, core.HTTPUnixServer(address, core.MCPHandler) as server:
            if args.usb_interface:
                # Keep the USB link stable until the HTTPS listener has stopped.
                stack.enter_context(core.nanokvm_control.usb_activity())
                start_usb(stack, core.nanokvm_transfer, args.usb_interface)
            Path(address).chmod(0o600)
            server.authorization, server.allowed = auth, allowed
            server.windows_jobs = core.windows_read.Jobs()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            print("Запускаю туннель. Проверьте статус в OpenAI. Для остановки нажмите Ctrl+C.")
            try:
                return subprocess.call(cmd, cwd=exe.parent, env=env)
            finally:
                server.shutdown()
                core.nanokvm_observer.INSTANCE.close()


if __name__ == "__main__":
    try:
        sys.exit(run())
    except KeyboardInterrupt:
        print("\nСеанс остановлен.")
    except (OSError, ValueError, EOFError, subprocess.SubprocessError, http.client.HTTPException, zipfile.BadZipFile,
            KeyError, getpass.GetPassWarning) as exc:
        print(f"Запуск прерван ({type(exc).__name__}). Откройте docs/SETUP.md → Диагностика.")
        sys.exit(1)
