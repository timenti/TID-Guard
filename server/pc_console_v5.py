"""Signed console observations. This module has no card or input interface."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time


PAIR = Path("/usr/local/lib/timenti-kvm/pc-pair")
PAIR_SHA256 = "575eaa55a1768699f7b64cfd3aa41f5dd1451df332d107c8d7b89dec35c07c7b"
SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+){1,15}")


def _verified_program():
    # This release of 'verify' checks the paired public key, challenge and
    # signed console evidence. Never execute a replacement from the card store.
    for path in PAIR.parents:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
            raise ValueError("observer_path")
    with PAIR.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if (PAIR.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_uid
                or info.st_mode & 0o022 or not 0 < info.st_size <= 16 * 1024**2):
            raise ValueError("observer_program")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(131072), b""):
            digest.update(chunk)
    if digest.hexdigest() != PAIR_SHA256:
        raise ValueError("observer_version")
    return str(PAIR)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate observation field")
    return result


def parse(raw, now_ms):
    if not raw or len(raw) > 4096:
        raise ValueError("observer_size")
    x = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(x, dict):
        raise ValueError("observer_format")
    session, stamp = x.get("session_id"), x.get("observed_at_ms")
    target, state = x.get("target_id"), x.get("state")
    if (type(x.get("version")) is not int or x["version"] != 1
            or x.get("verified") is not True or x.get("hid_used") is not False
            or x.get("provider_ready") is not False
            or type(session) is not int or not 0 < session < 0xffffffff
            or type(stamp) is not int or not -1000 <= now_ms-stamp <= 2000
            or not isinstance(target, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", target)
            or state not in ("logon", "locked", "unlocked")
            or x.get("no_user_token") is not (state == "logon")):
        raise ValueError("invalid console proof")
    account, login = x.get("account_sid", ""), x.get("unique_login_sid", "")
    if state == "logon":
        if account != "":
            raise ValueError("unexpected user token")
        identity = login
    else:
        if login != "" or not account:
            raise ValueError("invalid session account")
        identity = account
    if not isinstance(identity, str) or len(identity) > 184 or (identity and not SID.fullmatch(identity)):
        raise ValueError("invalid account identity")
    # Private data stays within the broker. A signed logon observation is
    # distinct from proof of the selected account or keyboard focus.
    return {"agent_online": True, "console_source": "paired_observer",
            "console_state": state, "verified": True,
            "target_id": target, "console_session_id": session,
            "console_account_sid": identity, "observed_at_ms": stamp}


def observe():
    try:
        command = _verified_program()
        result = subprocess.run([command, "verify"], cwd="/", env={"LANG": "C"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=2, check=True)
        return parse(result.stdout, time.time_ns() // 1_000_000)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {"agent_online": False, "console_source": "unknown",
                "console_state": "unknown", "verified": False}
