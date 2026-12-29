"""Build the read-only, non-bootable TID Host CD. Requires pycdlib."""
import argparse
import hashlib
import io
from pathlib import Path
import pycdlib


def build(executable: Path, target: Path):
    if target.exists() or executable.is_symlink() or executable.name != "TIDHost.exe":
        raise ValueError("Use TIDHost.exe and an unused ISO path")
    data = executable.read_bytes()
    if not data.startswith(b"MZ") or not 1 < len(data) <= 64 * 1024**2:
        raise ValueError("Invalid installer")
    image = pycdlib.PyCdlib()
    image.new(interchange_level=3, joliet=3, vol_ident="TID_HOST", sys_ident="TID GUARD")
    image.add_fp(io.BytesIO(data), len(data), iso_path="/TIDHOST.EXE;1", joliet_path="/TIDHost.exe")
    with target.open("xb") as file:
        image.write_fp(file)
    image.close()
    check = pycdlib.PyCdlib()
    check.open(str(target))
    try:
        for path, name in (("iso_path", "TIDHOST.EXE;1"), ("joliet_path", "TIDHost.exe")):
            root = list(check.walk(**{path: "/"}))
            if len(root) != 1 or root[0][1] or root[0][2] != [name]:
                raise ValueError("Unexpected content")
            restored = io.BytesIO()
            check.get_file_from_iso_fp(restored, **{path: "/" + name})
            if restored.getvalue() != data:
                raise ValueError("Installer changed in image")
    finally:
        check.close()
    print("TIDHost.exe", hashlib.sha256(data).hexdigest())
    print(target.name, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("image", type=Path)
    opt = parser.parse_args()
    build(opt.executable, opt.image)
