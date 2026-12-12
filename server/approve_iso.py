"""Import one ISO selected by a local administrator. Never run via MCP."""
import argparse
import os
from pathlib import Path
import stat
import tempfile

import nanokvm_media as media


def approve(source, expected):
    target = media.image_path(source.name)
    digest = media.digest_value(expected)
    if target.exists() or source.is_symlink() or not stat.S_ISREG(source.stat().st_mode):
        raise ValueError("Choose a new, regular ISO")
    with source.open("rb") as src, tempfile.NamedTemporaryFile(dir=media.ROOT) as tmp:
        if media.calculate(src, tmp) != digest:
            raise ValueError("Checksum mismatch")
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, target)
    try:
        media.record(target, digest)
    except BaseException:
        target.unlink()
        raise
    return target.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("sha256", help="Digest published by the OS publisher")
    args = parser.parse_args()
    media.ROOT = Path("/var/lib/tid-guard-media")
    meta = media.ROOT.lstat()
    if os.getuid() or meta.st_uid or meta.st_mode & 0o077 or not stat.S_ISDIR(meta.st_mode):
        raise SystemExit("Start the local --media broker first")
    os.umask(0o077)
    print("Approved:", approve(args.source, args.sha256))
