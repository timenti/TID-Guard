"""Build a read-only USB disk for the existing removable-disk LUN (pyfatfs)."""
import argparse
import hashlib
from pathlib import Path
from pyfatfs.PyFat import PyFat
from pyfatfs.PyFatFS import PyFatFS


def build(executable, target):
    if executable.is_symlink() or executable.name != "TIDHost.exe":
        raise ValueError("Expected the TID Host installer")
    data = executable.read_bytes()
    if not data.startswith(b"MZ") or not 1 < len(data) <= 64 * 1024**2:
        raise ValueError("Invalid installer")
    digest = hashlib.sha256(data).digest()
    with target.open("xb") as stream:
        stream.truncate(80 * 1024**2)
    fat = PyFat()
    fat.mkfs(str(target), fat_type=PyFat.FAT_TYPE_FAT16,
             label="TID_HOST", volume_id=int.from_bytes(digest[:4], "little"))
    fat.close()
    with PyFatFS(str(target)) as disk:
        disk.writebytes("/TIDHost.exe", data)
    with PyFatFS(str(target), read_only=True) as disk:
        if disk.listdir("/") != ["TIDHost.exe"] or disk.readbytes("/TIDHost.exe") != data:
            raise ValueError("Unexpected USB contents")
    print("TIDHost.exe", digest.hex())
    print(target.name, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("image", type=Path)
    options = parser.parse_args()
    build(options.executable, options.image)
