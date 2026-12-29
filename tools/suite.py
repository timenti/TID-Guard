"""First installation on a dedicated NanoKVM Pro. Never import an existing installation."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time

import bundle

APP = Path("/opt/tid-suite")
CONF = Path("/etc/tid-suite")
STATE = Path("/var/lib/timenti-session-guard")
FILES = Path("/var/lib/timenti-exchange")
RUNTIME = Path("/run/timenti-session-guard")
PANEL = Path("/userapp/TID")
SYSTEM = Path("/etc/systemd/system")
PY = "/usr/bin/python3"
WEB = "tid-web"
STORE = "tid-storage"
UNITS = ("tid-storage.service", "tid-s3.service", "tid-web.service")
PORTS = (28445, 28502, 28700)


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)


def service(name, user, command, options):
    return f"""[Unit]
Description=TID Guard - {name}
After=network.target

[Service]
Type=simple
User={user}
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictSUIDSGID=yes
Restart=on-failure
RestartSec=5
{options}
ExecStart={PY} -EBs {APP}/{command}

[Install]
WantedBy=multi-user.target
"""


def settings(args):
    hosts = [f"{prefix}.{args.domain}".lower() for prefix in ("kvm", "storage", "s3")]
    cfg = bundle.parameters(hosts[1], args.usb_kvm, args.usb_windows)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}[a-zA-Z0-9]", args.smtp_host):
        raise ValueError("Invalid SMTP host")
    if not re.fullmatch(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,63}", args.sender):
        raise ValueError("Use a plain sender address")
    return hosts, cfg


def stage(base, args, fingerprint):
    """Write only new program files and non-secret settings."""
    hosts, cfg = settings(args)
    device, windows = bundle.components(bundle.sources(), cfg)
    if base != Path("/") and base.resolve().is_relative_to(bundle.ROOT):
        raise ValueError("Choose a directory outside the checkout")
    def at(path):
        return base / path.relative_to("/")
    for name, raw in device.items():
        write(at(APP) / name, raw, 0o755 if name in ("tid", "install.sh") else 0o644)
    bundle.windows_zip(at(APP) / "Windows-Setup.zip", windows)
    write(at(CONF) / "usb.lock", b"")
    guard = dict(origin="https://" + hosts[0], storage_origin="https://" + hosts[1],
                 static_root=str(at(APP) / "guard/web"),
                 native_base=f"https://127.0.0.1:{args.native_port}",
                 native_tls_fingerprint=fingerprint, client_ip_header="X-TID-Client",
                 exchange_base="http://127.0.0.1:28445", exchange_static_root=str(at(APP) / "guard/exchange"),
                 auth_db=str(at(STATE) / "auth.sqlite3"), approval_socket=str(at(RUNTIME) / "approval.sock"),
                 smtp=dict(host=args.smtp_host, sender=args.sender, username=args.smtp_user))
    storage = dict(guard_only=True, allowed_hosts=hosts[:2], allowed_origins=["https://" + h for h in hosts[:2]],
                   s3_config_path=str(at(FILES) / "s3.json"), public_origin="https://" + hosts[1])
    write(at(CONF) / "guard.json", json.dumps(guard, indent=2))
    write(at(CONF) / "storage.json", json.dumps(storage, indent=2))
    proxy = []
    for host, port in zip(hosts, (28700, 28700, 28502)):
        links = ""
        if host == hosts[1]:
            links = ("    @share {\n        method GET HEAD\n"
                     "        path_regexp share ^/s/[A-Za-z0-9_-]{43}$\n    }\n"
                     "    handle @share {\n        reverse_proxy 127.0.0.1:28445\n    }\n")
        proxy.append(f"{host} {{\n{links}    reverse_proxy 127.0.0.1:{port} {{\n"
                     "        header_up X-TID-Client {remote_host}\n    }\n}\n")
    write(at(CONF) / "Caddyfile", "\n".join(proxy))
    store_config = f"ReadWritePaths={FILES}\nEnvironment=TID_SUITE_STORAGE=1"
    auth_config = ("Environment=TID_WINDOWS_READER=1\n"
                   f"RuntimeDirectory={RUNTIME.name}\nRuntimeDirectoryMode=0700\n"
                   f"ReadWritePaths={STATE}\nEnvironmentFile={APP}/guard/monitor-network.conf\n"
                   + "\n".join(f"LoadCredential={n}:{CONF}/private/{n}"
                               for n in ("monitor-token", "exchange-owner", "smtp-password")))
    cmds = [service("Storage", STORE, f"storage/exchange_server.py --root {FILES} serve --config {CONF}/storage.json", store_config),
            service("S3", STORE, f"storage/exchange_s3.py --root {FILES} serve --config {FILES}/s3.json", store_config),
            service("Web", WEB, f"guard/guard_launch.py --config {CONF}/guard.json", auth_config)]
    for name, data in zip(UNITS, cmds):
        write(at(SYSTEM) / name, data)
    write(at(PANEL) / "app.toml", device["guard/panel/app.toml"])
    write(at(PANEL) / "main.py",
          f'#!/usr/bin/python3\nimport os\nos.execv("{PY}", ["python3", "-EBs", "{APP}/guard/panel/main.py"])\n', 0o755)
    return hosts


def run(*args, user=None):
    cmd = ["runuser", "-u", user, "--"] if user else []
    subprocess.run(cmd + [str(x) for x in args], check=True)


def ready():
    for _ in range(25):
        if all(subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0 for unit in UNITS):
            try:
                for port in PORTS:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        pass
                if (RUNTIME / "approval.sock").is_socket():
                    return True
            except OSError:
                pass
        time.sleep(0.5)
    return False


def check_capacity(device, windows):
    """Keep the Storage reserve free after provisioning, on its own volume."""
    def volume(path):
        while not path.exists():
            if path.parent == path:
                raise RuntimeError("Missing installation volume")
            path = path.parent
        return path.stat().st_dev, shutil.disk_usage(path).free

    app_id, app_free = volume(APP.parent)
    data_id, data_free = volume(FILES.parent)
    conf_id, conf_free = volume(CONF.parent)
    # Include allocation blocks, the public ZIP, the generated Windows
    # package (temporarily in Storage) and the initial SQLite databases.
    windows_bytes = sum(len(blob) + 4096 for blob in windows.values())
    program_bytes = sum(len(blob) + 4096 for blob in device.values())
    needs = {}
    for dev, free, amount in ((app_id, app_free, program_bytes + windows_bytes),
                              (data_id, data_free, 2 * 1024**3 + windows_bytes + 8 * 1024**2),
                              (conf_id, conf_free, windows_bytes + 1024**2)):
        current, space = needs.get(dev, (0, free))
        needs[dev] = current + amount, min(space, free)
    if any(space <= required for required, space in needs.values()):
        raise SystemExit("Недостаточно места для TID и резерва Storage в 2 ГиБ. Установка не начата.")


def preflight(args):
    import pwd
    import grp
    if os.geteuid() or not sys.stdin.isatty() or not Path("/run/systemd/system").is_dir():
        raise SystemExit("Нужен локальный терминал администратора NanoKVM Pro с systemd.")
    for name in ("runuser", "useradd", "systemctl", "openssl", "systemd-analyze"):
        if not shutil.which(name):
            raise SystemExit("Missing " + name)
    version = subprocess.check_output(["systemctl", "--version"], text=True).split()[1]
    if int(version) < 247:
        raise SystemExit("systemd 247+ required")
    if not PANEL.parent.is_dir() or PANEL.parent.resolve() != PANEL.parent:
        raise SystemExit("Missing /userapp")
    for path in [APP, CONF, STATE, FILES, RUNTIME, PANEL, *(SYSTEM / n for n in UNITS)]:
        if path.exists() or path.is_symlink():
            raise SystemExit(f"Уже существует {path}. Перезапись запрещена.")
    _, cfg = settings(args)
    check_capacity(*bundle.components(bundle.sources(), cfg))
    for user in (WEB, STORE):
        for lookup in (pwd.getpwnam, grp.getgrnam):
            try:
                lookup(user)
            except KeyError:
                continue
            raise SystemExit("Existing user/group " + user)
    for port in PORTS:
        with socket.socket() as test:
            test.bind(("127.0.0.1", port))
    run(PY, "-I", "-c", "import PIL, sys, cryptography; from aiohttp.web import AppKey; assert sys.version_info >= (3,11)")
    run(PY, "-EBs", bundle.ROOT / "guard/panel/apps/Guard/main.py", "--check-hardware-only")
    cert = ssl.PEM_cert_to_DER_cert(Path("/etc/kvm/server.crt").read_text())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection(("127.0.0.1", args.native_port), timeout=4) as con:
        with context.wrap_socket(con) as tls:
            if tls.getpeercert(binary_form=True) != cert:
                raise SystemExit("Сертификат локальной NanoKVM отличается от /etc/kvm/server.crt")
    return hashlib.sha256(cert).hexdigest()


def install(args):
    fingerprint = preflight(args)
    import pwd
    hosts, _ = settings(args)
    print("Будут установлены TID в User APP, Guard, Storage и S3. Адреса для вашего HTTPS-прокси:")
    print(*hosts, sep="\n")
    print("Службы будут слушать только 127.0.0.1. Публичный доступ и диски Windows не включаются.")
    if input("Введите TID для установки → ").strip() != "TID":
        raise SystemExit("Отменено.")
    smtp = getpass.getpass("Пароль приложения SMTP → ")
    if not smtp or len(smtp.encode()) > 8192 or any(c in smtp for c in "\r\n\0"):
        raise SystemExit("Invalid SMTP credential")
    os.umask(0o022)
    stage(Path("/"), args, fingerprint)
    private = CONF / "private"
    private.mkdir(mode=0o700)
    write(private / "smtp-password", smtp, 0o600)
    del smtp
    for name, home in [(WEB, STATE), (STORE, FILES)]:
        run("useradd", "--system", "--user-group", "--no-create-home", "--home-dir", home,
            "--shell", "/usr/sbin/nologin", name)
        account = pwd.getpwnam(name)
        home.mkdir(mode=0o700)
        os.chown(home, account.pw_uid, account.pw_gid)
    run(PY, "-EBs", APP / "storage/exchange_s3.py", "--root", FILES, "provision",
        "--config", FILES / "s3.json", "--endpoint", "https://" + hosts[2], user=STORE)
    run(PY, "-EBs", APP / "storage/first_setup.py", FILES, APP / "Windows-Setup.zip", user=STORE)
    for name in ("monitor-token", "exchange-owner", "Windows-Setup-private.zip"):
        path = FILES / "first" / name
        if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
            raise SystemExit("Invalid first-setup output")
        write(private / name, path.read_bytes(), 0o600)
        path.unlink()
    (FILES / "first").rmdir()
    run("systemd-analyze", "verify", *(SYSTEM / n for n in UNITS))
    run("systemctl", "daemon-reload")
    try:
        run("systemctl", "enable", "--now", *UNITS)
        if not ready():
            raise RuntimeError("Services failed to start")
        run(PY, "-EBs", APP / "guard/panel/apps/Guard/main.py", "--check-only")
    except BaseException:
        subprocess.run(["systemctl", "disable", "--now", *UNITS])
        raise
    print("Службы работают локально. HTTPS → /etc/tid-suite/Caddyfile")
    print("Только для своего ПК → /etc/tid-suite/private/Windows-Setup-private.zip")
    print("Откройте User APP → TID на корпусе. Для проверки используйте sh install.sh --suite --status.")
    if not Path("/opt/tid-guard").exists() and input("Установить ещё и мост MCP? [y/N] ").strip().lower() == "y":
        run("sh", APP / "install.sh")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stage", type=Path, help="Generate files in a new directory without installing")
    mode.add_argument("--status", action="store_true")
    parser.add_argument("--domain")
    parser.add_argument("--usb-kvm")
    parser.add_argument("--usb-windows")
    parser.add_argument("--smtp-host")
    parser.add_argument("--sender")
    parser.add_argument("--smtp-user")
    parser.add_argument("--native-port", type=int, default=443)
    args = parser.parse_args()
    if args.status:
        if not ready():
            raise SystemExit("Guard, Storage, S3 or the approval channel is unavailable")
        print("Guard, Storage, S3 and the approval channel are running on loopback.")
        return
    if not 1 <= args.native_port <= 65535:
        parser.error("Invalid native port")
    for key, label in (("domain", "Базовый домен без https://"), ("usb_kvm", "USB IPv4 NanoKVM"),
                       ("usb_windows", "USB IPv4 ПК"), ("smtp_host", "Сервер SMTP TLS 465"),
                       ("sender", "Почта отправителя")):
        if not getattr(args, key):
            setattr(args, key, input(label + " → ").strip())
    settings(args)
    bundle.sources()
    if args.stage:
        args.stage.mkdir(parents=True)
        stage(args.stage.resolve(), args, "0" * 64)
        print("Preview only. No credentials, account changes or service startup.")
    else:
        install(args)


if __name__ == "__main__":
    main()
