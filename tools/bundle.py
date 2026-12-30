"""Build from an explicit list of reviewed code files. Never read an installation."""
import argparse
import json
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import re
import tarfile
import tempfile
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0,str(ROOT / "tools"))
MANIFEST = ROOT / "release-files.sha256"
PATH = re.compile(r"(?:tid|install\.sh|docs/(?:mcp-catalogue\.json|TOOLS\.md)|"
                  r"guard/portable/(?:LICENSE|runtime\.sha256|ui_base\.json|tid-portable\.service\.in|units/tid-wifi-(?:on|off)\.service)|"
                  r"guard/panel/(?:apps/(?:Guard|Guests|Sessions)/)?app\.toml|"
                  r"(?:server|guard|storage|windows|firmware|demo)/"
                  r"(?:[a-zA-Z0-9_-]+/)*(?:UPSTREAM_LICENSE|[a-zA-Z0-9_.-]+\."
                  r"(?:py|js|css|html|ico|png|cs|ps1|cmd|txt|mp4)))")
NETWORKS = [IPv4Network(c) for c in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def check_runtime(data):
    """Keep the original explicit allowlist. Never silently add a working file."""
    for primary,mirror in (('guard/guard_history.py','guard/panel/guard_history.py'),
                           ('windows/Storage/HostBridge.cs','storage/windows/HostBridge.cs')):
        if primary not in data or data[primary]!=data.get(mirror):
            raise ValueError("Mismatched component pair: "+primary)
    required = {f'server/pc_{name}_v5.py' for name in ('access','binding','console','panel','screen','unlock')}
    required.update(('guard/panel/isolation.py','guard/portable/runtime.sha256','guard/portable/LICENSE',
                     'guard/panel/app.toml','guard/panel/screen.py','server/nanokvm_pc_access.py',
                     'server/rotate-transfers-v1.py'))
    required.update('guard/usr/'+n+'.py' for n in ('__main__','usr_agent','usr_io'))
    required.update('guard/panel/apps/'+n+'/app.toml' for n in ('Guard','Guests','Sessions'))
    required.update('guard/panel/'+n+'.png' for n in ('Guard','Guests','Log','Sessions'))
    required.update('storage/'+n+'.py' for n in ('exchange-network','exchange_acl','exchange_lease','gateway_socket'))
    required.update('guard/panel/'+name+'.py' for name in (
        'activity','keyboard_ui','motion','preferences','tid_ui','wifi_check','wifi_link',
        'wifi_panel','wifi_reconnect','wifi_status'))
    required.update('windows/'+name for name in (
        'Build-TidMonitorAgent.ps1','TIDDisplaySession.cs','TIDMonitorAgent.cs','TidClipboard.cs',
        'NanoKVM-Projector.cs','windows-monitor-agent.ps1','NanoKVM-DisplayTopology.ps1'))
    required.update('guard/panel/art/'+name+'.png' for name in (
        'back bin camera dial disc display drive eye front gear glass hdd iris key keycap keys laptop lid '
        'link lock mail mouse page panel paper passfield pencil person phone picture rj45_led rj45 seal '
        'server shackle shield slot speech tid24 tower unit usb warning window').split())
    required.update(('guard/web/assets/kvm.ico','guard/portable/stage.py','guard/portable/guard_delta.py',
                     'guard/portable/ui/lcd_engine.py','guard/portable/ui/apps/Guard/editor.py',
                     'guard/portable/ui/wifi_panel.py','guard/portable/ui/vpn_menu.py',
                     'docs/mcp-catalogue.json','docs/TOOLS.md'))
    missing=required.difference(data)
    if missing:
        raise ValueError("Missing runtime dependency: "+min(missing))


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
    check_runtime(data)
    if __package__:
        from .check_release_catalogue import check
    else:
        from check_release_catalogue import check
    check(data)
    if refresh:
        MANIFEST.write_bytes(sums(data))
    return data


def sums(data):
    return "".join(sha256(data[n]).hexdigest() + "  " + n + "\n"
                   for n in sorted(data)).encode("ascii")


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


def unified(data, host):
    """Render the panel from the pinned inputs only. No service is started here."""
    for path in ('stage.py', 'guard_delta.py'):
        key='guard/portable/'+path
        if (ROOT/key).read_bytes().replace(b"\r\n",b"\n") != data[key]:
            raise ValueError("Panel builder differs from manifest")
    sys.path.insert(0, str(ROOT))
    try:
        from guard.portable.stage import assemble
    finally:
        sys.path.pop(0)
    result = {k:v for k,v in data.items() if not k.startswith(('guard/portable/','guard/usr/'))}
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        for key, raw in data.items():
            if key.startswith("guard/"):
                p=base/key
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(raw)
        for name, (original, body) in assemble(base/'guard').items():
            key='guard/'+name
            if result.get(key)!=original:
                raise ValueError("Unexpected panel target: "+name)
            if name in ('lib/portable.py','lib/latency.py'):
                if body.count(b'kvm.example.invalid')!=1:
                    raise ValueError("Missing web origin marker")
                body=body.replace(b'kvm.example.invalid',host)
            result[key]=body
    # Use the assembled panel's release, including overlays. Both User APP
    # and the full package must identify the same build as Settings.
    tags=re.findall(rb"(?m)^RELEASE='v([0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[1-9][0-9]{0,3})?)'$",result['guard/panel/preferences.py'])
    if len(tags)!=1:raise ValueError("Missing or ambiguous panel release")
    meta='guard/panel/app.toml'
    result[meta],count=re.subn(rb'(?m)^version = "[^"]+"$',b'version = "'+tags[0]+b'"',result[meta])
    if count!=1:raise ValueError("Ambiguous User APP metadata")
    for n in ('LICENSE','runtime.sha256'):
        result['guard/lib/'+n]=data['guard/portable/'+n]
    deps={n:sha256(result['guard/panel/'+n]).hexdigest()
          for n in ('art/tid24.png','wifi_check.py','wifi_link.py','wifi_reconnect.py')}
    result['guard/lib/base-deps.json']=json.dumps(deps,sort_keys=True,indent=2).encode()+b'\n'
    # Rebuild the stable R18 service from its reviewed code. No state or permit files.
    raw=BytesIO()
    with zipfile.ZipFile(raw,'w') as archive:
        for n in ('__main__.py','isolation.py','usr_agent.py','usr_io.py'):
            key=('guard/panel/' if n=='isolation.py' else 'guard/usr/')+n
            info=zipfile.ZipInfo(n,(2026,12,27,0,0,0))
            info.create_system=0
            info.external_attr=0o600<<16
            archive.writestr(info,data[key],compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    result['usr/switch.zip']=raw.getvalue()
    return result


def components(data, cfg):
    pc = cfg[b"__USB_WINDOWS__"].decode("ascii")
    network = IPv4Network((pc, 24), strict=False)
    device = {"guard/monitor-network.conf": (
        f"NANOKVM_MONITOR_AGENT_IP={pc}\nTID_MONITOR_USB_CIDR={network}\n"
    ).encode("ascii")}
    windows = {}
    host=cfg[b"storage.example.invalid"]
    # Suite domains use kvm.<domain> and storage.<domain>. Never use a developer endpoint.
    host=b"kvm."+host.partition(b".")[2] if host.startswith(b"storage.") else b"kvm.example.invalid"
    for name, raw in unified(data,host).items():
        if name.startswith(("demo/", "firmware/")) or name == "windows/Check.cmd":
            continue
        if name.startswith(("windows/", "storage/")):
            for marker, value in cfg.items():
                raw = raw.replace(marker, value)
        if name.startswith('server/windows-jobs/'):
            device[name]=raw
            continue
        if name.endswith((".cmd", ".ps1")):
            raw = raw.replace(b"\n", b"\r\n")
        if name.endswith(".ps1") and not raw.startswith(b"\xef\xbb\xbf"):
            raw = b"\xef\xbb\xbf" + raw
        if name.startswith("windows/"):
            windows[name[8:]] = raw
        else:
            device[name] = raw
    return device, windows


def write_member(archive, name, data):
    """Keep package metadata independent of local time and build host."""
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)


def windows_zip(out, files):
    with zipfile.ZipFile(out, "x") as archive:
        for name, raw in sorted(files.items()):
            write_member(archive, name, raw)


def remote_zip(out):
    """Build the public remote-only client without a USB profile or any personal settings."""
    from zipfile import ZipFile, ZIP_DEFLATED
    data = sources()
    with ZipFile(out, 'x', ZIP_DEFLATED) as z:
        write_member(z, 'Setup.cmd', b'@echo off\r\n"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Remote-Drive.ps1" -Install\r\nif errorlevel 1 pause\r\n')
        write_member(z, 'tid-shell.js', data['guard/web/assets/tid-shell.js'])
        for path in ('Remote-Drive.ps1','TIDDrive.cs','drive-model.js','Housing.png','Drive.ico','Storage/Install-PortableKVM.ps1',
                     'Storage/PortableKVM.Common.ps1','Storage/PortableKVM.Mount.ps1'):
            raw=data['windows/'+path]
            if path.endswith('.ps1'):
                raw=b'\xef\xbb\xbf'+raw.removeprefix(b'\xef\xbb\xbf').replace(b'\n',b'\r\n')
            write_member(z, path, raw)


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
    windows_zip(out / "NanoKVM-Windows-Setup.zip", windows)
    if __package__:
        from .check_release_catalogue import inspect
    else:
        from check_release_catalogue import inspect
    inspect(out / "NanoKVM-components.tar.xz", device)
    with zipfile.ZipFile(out / "NanoKVM-Windows-Setup.zip") as archive:
        if sorted(archive.namelist()) != sorted(windows) or any(
                archive.read(n) != body for n,body in windows.items()):
            raise ValueError("Windows package differs from reviewed sources")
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
