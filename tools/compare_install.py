"""Audit only reviewed program files. Never read credentials, settings or customer data."""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import re
import zipfile


def digest(b):
    return hashlib.sha256(b).hexdigest()


def manifest(p):
    data = {}
    for line in p.read_text("ascii").splitlines():
        h, name = line.split("  ", 1)
        if (not re.fullmatch("[a-f0-9]{64}",h) or not re.fullmatch("[A-Za-z0-9_./-]+",name)
                or name in data or any(part in ("", ".", "..") for part in name.split("/"))):
            raise ValueError("Invalid manifest entry")
        data[name] = h
    if not data:
        raise ValueError("Empty manifest")
    return data


def allowed(name):
    return (name in {"RELEASE","SOURCES.sha256","WINDOWS.sha256","install.sh","tid","guard/monitor-network.conf","storage/amd-pluton.txt"}
            or (name.startswith(("guard/","storage/","server/")) and
                (name.endswith((".py",".ps1",".cs",".cmd",".js",".css",".html",".ico",".mp4",".png")) or
                 name.endswith("/UPSTREAM_LICENSE"))))


def compare(app, reviewed):
    # This is an integrity inventory, not a signature check. Source checksums
    # must come from an independently checked release, not the live system.
    if any((app/n).is_symlink() for n in ("INSTALLED.sha256","SOURCES.sha256","WINDOWS.sha256")):
        raise ValueError("Indirect manifest")
    if not (app/"SOURCES.sha256").is_file() or (app/"SOURCES.sha256").read_bytes() != reviewed.read_bytes():
        raise ValueError("Different release or legacy tree")
    src = manifest(reviewed)
    installed = manifest(app/"INSTALLED.sha256")
    expected = {p for p in src if not p.startswith(("windows/","demo/","firmware/"))}
    expected |= {"storage/windows/"+p.split("/")[-1] for p in src if p.startswith("windows/Storage/")}
    expected |= {"RELEASE","SOURCES.sha256","guard/monitor-network.conf","WINDOWS.sha256"}
    if set(installed)!=expected or not all(allowed(n) for n in installed):
        raise ValueError("Unexpected device manifest paths")
    for n,h in installed.items():
        p=app/n
        if p.resolve()!=p.absolute() or not p.is_file() or digest(p.read_bytes())!=h:
            raise ValueError("Changed installed component: "+n)
        if n.startswith(("server/","guard/")) and n in src and h!=src[n]:
            raise ValueError("Different public component: "+n)
    win=manifest(app/"WINDOWS.sha256")
    if set(win)!={n[8:] for n in src if n.startswith("windows/") and n!="windows/Check.cmd"}:
        raise ValueError("Unexpected Windows file list")
    setup=app/"Windows-Setup.zip"
    if setup.resolve()!=setup.absolute():
        raise ValueError("Indirect Windows payload")
    with zipfile.ZipFile(setup) as z:
        if sorted(z.namelist())!=sorted(win):
            raise ValueError("Windows package contents changed")
        for n,h in win.items():
            if z.getinfo(n).file_size>64*1024**2 or digest(z.read(n))!=h:
                raise ValueError("Windows package changed: "+n)
            if n.startswith("Storage/") and installed.get("storage/windows/"+n[8:])!=h:
                raise ValueError("Windows and Storage differ: "+n)
        if z.read("Release.txt").strip()!=(app/"RELEASE").read_bytes().strip():
            raise ValueError("Versions differ")
    return len(installed),len(win)


def legacy(reviewed):
    # Do not enumerate folders or follow any unreviewed path. Different hashes
    # can also mean per-device configuration substitutions, never auto-replace.
    roots={"guard/panel/":"/userapp/TID","guard/":"/usr/local/libexec/timenti-session-guard/current",
           "server/":"/usr/local/libexec/timenti-nanokvm","storage/":"/usr/local/libexec/timenti-exchange"}
    known={"server/mcp_extra.py":"/usr/local/libexec/timenti-nanokvm/mcp-extra.py",
           "server/tid_host_media.py":"/usr/local/libexec/tid-host-media.py",
           "guard/panel/main.py":"/userapp/TID/screen.py"}
    stats = {k:Counter() for k in roots}
    for n,h in manifest(reviewed).items():
        if not n.endswith(".py") or Path(n).name.startswith(("check","test_")):
            continue
        area=next((k for k in roots if n.startswith(k)),None)
        if not area: continue
        path = Path(known.get(n,Path(roots[area])/n[len(area):]))
        state="missing"
        if path.is_file() and not path.is_symlink() and path.stat().st_size<=4*1024**2:
            state="same" if digest(path.read_bytes().replace(b"\r\n",b"\n"))==h else "different"
        stats[area][state]+=1
    for area,c in stats.items():
        print(area, "same",c["same"],"different",c["different"],"not mapped",c["missing"])
    print("Legacy inventory only. No installation or release equivalence inferred.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,default=Path(__file__).resolve().parents[1]/"release-files.sha256")
    parser.add_argument("--app",type=Path,default=Path("/opt/tid-suite"))
    parser.add_argument("--legacy",action="store_true")
    args=parser.parse_args()
    if args.legacy:
        legacy(args.source)
    else:
        print("Verified local device and Windows payloads",*compare(args.app.resolve(),args.source))
