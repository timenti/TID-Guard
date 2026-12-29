"""Free active slots using NanoKVM's reversible archive operation."""
import os
import re
import stat
import sys
import time
from pathlib import Path


def rotate(api, now, apply=False):
    items = list(api.FILES.iterdir())
    before = len(items)
    queued = []
    skipped = 0
    moved = 0
    if before < api.MAX_FILES * 3 // 4:
        return before, 0, 0, before
    for p in items:
        try:
            meta = p.lstat()
            # Use ctime too: recently restored files can have old mtimes.
            age = max(meta.st_mtime, meta.st_ctime)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
                    or age > now - 48*3600 or api.path_for(p.name) != p
                    or os.path.lexists(api.ARCHIVE / p.name)):
                continue
            if p.name.startswith('job-'):
                match = re.fullmatch(r'job-([0-9a-f]{24})\.(json|jpg|ps1|zip)',p.name)
                if not match or api.control.job_status(match[1]) not in ('completed','expired_before_launch'):
                    continue
                # Never remove the structured result needed by windows_job_result.
                if match[2] == 'json':
                    continue
            queued.append((age, p, meta.st_ino, meta.st_ctime_ns))
        except (OSError,ValueError):
            skipped += 1
    for _,p,ino,ctime in sorted(queued):
        if before - moved <= api.MAX_FILES // 2:
            break
        try:
            check = p.lstat()
            if (check.st_ino, check.st_ctime_ns) != (ino,ctime) or os.path.lexists(api.ARCHIVE / p.name):
                continue
            if apply:
                done = api.archive_action('file_archive',{'name':p.name})
                if not done.get('changed'):
                    continue
                if api.read_path(p.name) != api.ARCHIVE / p.name:
                    raise RuntimeError('Archive lookup failed')
            moved += 1
        except (OSError,ValueError):
            skipped += 1
    return before,moved,skipped,len(list(api.FILES.iterdir()))


if __name__ == '__main__':
    sys.path.insert(0,'/usr/local/libexec/timenti-nanokvm')
    import nanokvm_transfer
    print('before moved skipped after:',*rotate(nanokvm_transfer,time.time(),sys.argv[1:]==['--apply']))
