"""ATX broker's bounded access to the NanoKVM USB HID endpoints."""

from contextlib import contextmanager
import os
from pathlib import Path
import select
import stat
import struct
import threading
import time


GADGET = Path("/sys/kernel/config/usb_gadget/g0/functions")
LOCK = threading.Lock()


@contextmanager
def endpoint(index, length, prefix, *, exact=False):
    function = GADGET / f"hid.GS{index}"
    descriptor = (function / "report_desc").read_bytes()
    matches = descriptor == prefix if exact else descriptor.startswith(prefix)
    if int((function / "report_length").read_text()) != length or not matches:
        raise ValueError("NanoKVM HID descriptor changed")
    major, minor = map(int, (function / "dev").read_text().split(":"))
    fd = os.open(f"/dev/hidg{index}", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISCHR(info.st_mode) or (os.major(info.st_rdev), os.minor(info.st_rdev)) != (major, minor):
            raise ValueError("Unexpected NanoKVM HID endpoint")
        yield fd
    finally:
        os.close(fd)


def report(fd, data):
    deadline = time.monotonic() + 0.45
    while time.monotonic() < deadline:
        try:
            if os.write(fd, data) != len(data):
                raise OSError("Partial HID report")
            return
        except BlockingIOError:
            select.select([], [fd], [], max(0, deadline - time.monotonic()))
    raise OSError("Host did not accept HID report in time")


def mouse():
    return endpoint(1, 4, b"\x05\x01\x09\x02\xa1\x01\x09\x01\xa1\x00\x05\x09\x19\x01\x29\x03")


def action(name, args):
    if name == "hid_release":
        failures = []
        with LOCK:
            for label, target, size in (("keyboard", endpoint(0, 8, b"\x05\x01\x09\x06\xa1\x01"), 8),
                                        ("relative mouse", mouse(), 4)):
                try:
                    with target as fd:
                        report(fd, bytes(size))
                except (ValueError, OSError) as error:
                    failures.append(f"{label}: {error}")
        if failures:
            raise ValueError("; ".join(failures))
        return {"keyboard_released": True, "relative_mouse_released": True}
    if name != "hid_drag" or args.get("focus_verified") is not True:
        raise ValueError("Drag requires a verified target under the pointer")
    steps = args.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
        raise ValueError("Provide 1 to 12 relative drag steps")
    moves = []
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"dx", "dy"}:
            raise ValueError("Each step requires dx and dy only")
        dx, dy = step["dx"], step["dy"]
        if type(dx) is not int or type(dy) is not int or not (-127 <= dx <= 127 and -127 <= dy <= 127) or dx == dy == 0:
            raise ValueError("Use a nonzero signed motion between -127 and 127")
        moves.append(struct.pack("BbbB", 1, dx, dy, 0))
    with LOCK, mouse() as fd:
        try:
            report(fd, b"\x01\x00\x00\x00")
            time.sleep(0.08)
            for move in moves:
                report(fd, move)
                time.sleep(0.045)
        finally:
            report(fd, bytes(4))
    return {"steps_sent": len(moves), "left_button_released": True}
