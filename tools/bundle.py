"""Build from an explicit list of reviewed code files. Never read an installation."""
import argparse
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import re
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "release-files.sha256"
PATH = re.compile(r"(?:tid|install\.sh|(?:server|guard|storage|windows|firmware|demo)/"
                  r"(?:[a-zA-Z0-9_-]+/)*(?:UPSTREAM_LICENSE|[a-zA-Z0-9_.-]+\."
                  r"(?:py|js|css|html|ico|png|cs|ps1|cmd|txt|mp4)))")
NETWORKS = [IPv4Network(c) for c in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def sources(refresh=False):
    data = {}
    for line in MANIFEST.read_text("ascii").splitlines():
        digest, name = line.split("  ", 1)
        if not (re.fullmatch("[0-9a-f]{64}", digest) and PATH.fullmatch(name)):
            raise ValueError("Invalid manifest entry")
        path = ROOT / name
        if name in data or path.resolve() != path or "build" in path.parts[len(ROOT.parts):]:
            raise ValueError("Duplicate or indirect release path")
        raw = path.read_bytes()
        if not name.startswith("guard/web/") and not name.endswith((".ico",".png")):
            raw = raw.replace(b"\r\n", b"\n")
        if not raw or (not refresh and sha256(raw).hexdigest() != digest):
            raise ValueError("Missing or modified source: " + name)
        data[name] = raw
    if not data:
        raise ValueError("Empty manifest")
    if refresh:
        MANIFEST.write_bytes(sums(data))
    return data


def sums(data):
    return "".join(sha256(data[n]).hexdigest() + "  " + n + "\n"
                   for n in sorted(data)).encode("ascii")


def version(data):
    v = data["windows/Release.txt"].decode("ascii").strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", v) or max(map(int, v.split("."))) >= 65535:
        raise ValueError("Invalid TID release version")
    return v


def parameters(host, kvm, pc):
    host = host.lower()
    if (len(host) > 253 or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith(".invalid")):
        raise ValueError("Expected a storage DNS name without URL, path or port")
    a, b = IPv4Address(kvm), IPv4Address(pc)
    subnet = IPv4Network((a, 24), strict=False)
    if (a == b or b not in subnet or not any(subnet.subnet_of(n) for n in NETWORKS)
            or {a, b} & {subnet.network_address, subnet.broadcast_address}):
        raise ValueError("Expected two different hosts on one dedicated private USB /24")
    return {b"storage.example.invalid": host.encode(), b"__USB_KVM__": kvm.encode(),
            b"__USB_WINDOWS__": pc.encode()}


def components(data, cfg):
    pc = cfg[b"__USB_WINDOWS__"].decode("ascii")
    network = IPv4Network((pc, 24), strict=False)
    device = {"guard/monitor-network.conf": (
        f"NANOKVM_MONITOR_AGENT_IP={pc}\nTID_MONITOR_USB_CIDR={network}\n"
    ).encode("ascii")}
    windows = {}
    for name, raw in data.items():
        if name.startswith(("demo/", "firmware/")) or name == "windows/Check.cmd":
            continue
        if name.startswith(("windows/", "storage/")):
            for marker, value in cfg.items():
                raw = raw.replace(marker, value)
        if name.endswith((".cmd", ".ps1")):
            raw = raw.replace(b"\n", b"\r\n")
        if name.endswith(".ps1") and not raw.startswith(b"\xef\xbb\xbf"):
            raw = b"\xef\xbb\xbf" + raw
        if name.startswith("windows/"):
            windows[name[8:]] = raw
            if name.startswith("windows/Storage/"):
                shared = "storage/windows/" + name.removeprefix("windows/Storage/")
                if shared in data:
                    raise ValueError("Duplicate Storage source: " + name)
                device[shared] = raw
        else:
            device[name] = raw
    device["RELEASE"] = (version(data) + "\n").encode("ascii")
    device["SOURCES.sha256"] = sums(data)
    device["WINDOWS.sha256"] = sums(windows)
    device["INSTALLED.sha256"] = sums(device)
    return device, windows


def remote_zip(out):
    """Build the public remote-only client without a USB profile or any personal settings."""
    from zipfile import ZipFile, ZIP_DEFLATED
    data = sources()
    with ZipFile(out, 'x', ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo('Setup.cmd'), b'@echo off\r\n"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Remote-Drive.ps1" -Install\r\nif errorlevel 1 pause\r\n')
        z.writestr(zipfile.ZipInfo('tid-shell.js'),data['guard/web/assets/tid-shell.js'],ZIP_DEFLATED)
        for path in ('Release.txt','Remote-Drive.ps1','TIDDrive.cs','drive-model.js','Housing.png','Drive.ico','Storage/Install-PortableKVM.ps1',
                     'Storage/PortableKVM.Common.ps1','Storage/PortableKVM.Mount.ps1'):
            raw=data['windows/'+path]
            if path.endswith('.ps1'):
                raw=b'\xef\xbb\xbf'+raw.removeprefix(b'\xef\xbb\xbf').replace(b'\n',b'\r\n')
            z.writestr(zipfile.ZipInfo(path),raw,ZIP_DEFLATED)


def build(data, cfg, out):
    if out.resolve().is_relative_to(ROOT):
        raise ValueError("Choose a new directory outside the checkout")
    device, windows = components(data, cfg)
    out.mkdir(parents=True, exist_ok=False)
    with tarfile.open(out / "NanoKVM-components.tar.xz", "x:xz") as tar:
        for name, raw in sorted(device.items()):
            entry = tarfile.TarInfo("TID-Guard/" + name)
            entry.size = len(raw)
            entry.mode = 0o755 if name in ("install.sh", "tid") else 0o644
            tar.addfile(entry, BytesIO(raw))
    with zipfile.ZipFile(out / "NanoKVM-Windows-Setup.zip", "x") as archive:
        for name, raw in sorted(windows.items()):
            archive.writestr(zipfile.ZipInfo(name), raw, zipfile.ZIP_DEFLATED)
    (out / "SHA256SUMS").write_bytes(sums({f.name: f.read_bytes() for f in out.iterdir()}))
    print("Components built. Pairing and device service configuration are separate.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--refresh", action="store_true", help="Rehash only reviewed paths")
    mode.add_argument("--out", type=Path)
    parser.add_argument("--storage-host")
    parser.add_argument("--usb-kvm")
    parser.add_argument("--usb-windows")
    args = parser.parse_args()
    data = sources(args.refresh)
    print(len(data), "source files", "updated" if args.refresh else "verified")
    if args.out:
        if not all((args.storage_host, args.usb_kvm, args.usb_windows)):
            parser.error("--out requires --storage-host, --usb-kvm and --usb-windows")
        build(data, parameters(args.storage_host, args.usb_kvm, args.usb_windows), args.out)


if __name__ == "__main__":
    main()
