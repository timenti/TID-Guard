"""V5 touchscreen registration. The power broker only observes the console."""
import json
import os
from pathlib import Path
import re
import socket
import struct
import time

from pc_access_v5 import require
import pc_unlock_v5 as engine
from pc_panel_v5 import controls, empty_panel, compare_empty, steady

SOCKET = "/run/timenti-kvm-power/atx.sock"


def _peer(connection):
    return struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))


def panel_observation(connection, params):
    pid, uid, _ = _peer(connection)
    require(uid == 0 and pid > 0, "panel_only")
    group = Path("/proc",str(pid),"cgroup").read_text().splitlines()
    require("0::/system.slice/tid-panel.service" in group, "panel_only")
    require(type(params) is dict and set(params)=={"profile_id"}
            and isinstance(params["profile_id"],str)
            and engine.HOST_ID.fullmatch(params["profile_id"]), "invalid_profile")
    state = engine.observe()
    target, account, session = engine._identity(state)
    require(state["console_state"] in ("locked","logon"), "open_pin_prompt")
    return {"binding": engine._digest(params["profile_id"],target,account),
            "session": engine._tag("panel",target,account,session,state["console_state"])}


def _observation(profile):
    # tid-panel can only open local sockets. No Windows network access is
    # added to it. Only opaque identity tags cross the private socket.
    packet = {"name":"panel_console_v5", "params":{"profile_id":profile}}
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(SOCKET)
        require(_peer(sock)[1]==0, "panel_only")
        sock.sendall(json.dumps(packet).encode("ascii")+b"\n")
        message = json.loads(sock.makefile("rb").readline(1024))
    if message.get("ok") is not True:
        code = message.get("error")
        require(False,code if code in ("console_account_unconfirmed","open_pin_prompt") else "console_unavailable")
    result = message["data"]
    require(type(result) is dict and set(result)=={"binding","session"}
            and all(type(v) is str and re.fullmatch("[0-9a-f]{64}",v) for v in result.values()),
            "invalid_identity_tag")
    return result


def approve(profile, login, root=engine.CARD_ROOT):
    """Only invoked after a positive local swipe for the selected card."""
    import nanokvm_control as control
    require(os.geteuid()==0 and engine.HOST_ID.fullmatch(profile),"panel_only")
    with control.desktop_activity():
        before = _observation(profile)
        directory = engine._journal_dir(root)
        path = directory / ("binding-"+before["binding"]+".json")
        revision = engine._card_revision(root,profile)
        def capture():
            return engine._capture_sample(engine._native_capture)
        sample = capture()
        require(not engine.quiet_dark(sample.image) and not engine.clock_shape(sample.image),"open_pin_prompt")
        position, parts = controls(sample.image)
        template = empty_panel(parts)
        name = engine.read_account(sample.image,[login])
        latest = sample
        for _ in range(2):
            time.sleep(.15)
            new = steady(lambda s: empty_panel(controls(s.image)[1],template),capture(),
                         capture,time.monotonic,time.sleep)
            require(new.stream == latest.stream and new.serial > latest.serial
                    and new.frame not in (latest.frame,sample.frame)
                    and new.image.size == sample.image.size,"stream_changed")
            loc, parts = controls(new.image)
            require(loc == position, "field_moved")
            compare_empty(template,empty_panel(parts))
            latest = new
        require(before == _observation(profile), "console_changed")
        require(engine._card_revision(root,profile)==revision,"profile_card_changed")
        record = {"version":1,"identity":path.stem,"revision":revision,
                  "account":engine._digest(engine._account_key(name)),
                  "geometry":list(sample.image.size+position),"controls":template}
        require(len(json.dumps(record).encode())<=32768,"binding_too_large")
        existing = engine._secure_file(path,32768,owner=0)
        if existing:
            old = json.loads(existing)
            require(old.get("revision")!=revision or old["account"]==record["account"],"other_card_bound")
        control.atomic_json(path,record)
        require(json.loads(engine._secure_file(path,32768,owner=0))==record,"binding_readback_failed")


def carry_unchanged(root, old_revision, new_revision, unchanged_names, write):
    """Move only exact, unchanged accounts to the next encrypted file revision."""
    if not old_revision or not unchanged_names:
        return
    names = {engine._digest(engine._account_key(name)) for name in unchanged_names}
    for path in engine._journal_dir(root).glob("binding-*.json"):
        if not re.fullmatch("binding-[0-9a-f]{64}",path.stem):
            continue
        data = engine._secure_file(path,32768,owner=engine._uid())
        if not data:
            continue
        record = json.loads(data)
        if (record.get("version")==1 and record.get("identity")==path.stem
                and record.get("revision")==old_revision and record.get("account") in names):
            write(path,dict(record,revision=new_revision))
