#!/usr/bin/python3
"""Constrain the single owner gateway socket to the Cloudflare connector UID group."""
import grp
import os
from pathlib import Path
import stat
import time

def main():
    if os.geteuid() != 0:
        raise SystemExit('root_required')
    group = grp.getgrnam('timenti-nanokvm-tunnel').gr_gid
    parent = Path('/run/timenti-exchange-gateway')
    target = parent / 'owner.sock'
    for path in [parent, *parent.parents]:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise SystemExit('unsafe_socket_parent')
    info = parent.stat()
    if info.st_gid != group or stat.S_IMODE(info.st_mode) != 0o750:
        raise SystemExit('incorrect_gateway_directory')
    for attempt in range(50):
        try:
            before = target.lstat()
            break
        except FileNotFoundError:
            time.sleep(0.1)
    else:
        raise SystemExit('socket_not_ready')
    if not stat.S_ISSOCK(before.st_mode) or before.st_uid != 0:
        raise SystemExit('unsafe_socket')
    os.chown(target, 0, group, follow_symlinks=False)
    os.chmod(target, 0o660)
    after = target.lstat()
    if (after.st_ino,after.st_dev) != (before.st_ino,before.st_dev) or after.st_gid != group or stat.S_IMODE(after.st_mode) != 0o660:
        raise SystemExit('socket_readback_failed')

if __name__ == '__main__':
    main()
