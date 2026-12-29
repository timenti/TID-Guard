"""Offer TID Host as read-only media on USB enumeration, never reset the bus."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import select
import stat
import time

GADGET = Path("/sys/kernel/config/usb_gadget/g0")
IMAGE = Path("/var/lib/tid-host-media/TID-Host.img")
LINK_UP = Path("/sys/class/net/usb0/carrier_up_count")
BOOT = Path("/proc/sys/kernel/random/boot_id")
STAMP = Path("/run/tid-host-media/boot")
HID_ONLY = Path("/dev/shm/tmp/hid_only")
DETACHED = "not attached"
DEBOUNCE = 0.30


class LinkWindow:
    """Observe UDC and NCM independently. Never reset USB or queue a delayed insertion."""
    def __init__(self):
        self.link = self.state = self.last = None
        self.start = None
        self.edges = self.ups = 0

    def sample(self, state, link, now):
        event = None
        # A cable cycle is short. Collapse bursts, but don't treat a late
        # carrier-up for the same enumeration as a new physical connection.
        if self.last is not None and now - self.last >= 2:
            if self.noisy:
                event = ("burst-ended", self.edges, self.ups, round((self.last-self.start)*1000))
            self.edges = self.ups = 0
            self.start = self.last = None
        rise = (state == "configured" and self.state in ("default", "addressed"))
        delta = max(0, link-self.link) if self.link is not None and link is not None else 0
        self.state = state
        if link is not None:
            self.link = link
        if delta or rise:
            noisy = self.noisy
            if self.start is None:
                self.start = now
            self.last = now
            self.edges += int(rise)
            self.ups += delta
            if not noisy and self.noisy:
                event = ("unstable", self.edges, self.ups, round((now-self.start)*1000))
        return event

    @property
    def noisy(self):
        return max(self.edges, self.ups) >= 3

    def observe(self, trigger, state, now, link):
        notice = self.sample(state, link, now)
        reason = trigger.observe(state, now, link)
        # Consume the edge without scheduling a remount after Windows ejects.
        if reason == "reconnect" and self.noisy:
            reason = None
        return reason, notice


class Trigger:
    def __init__(self, new_boot=False):
        self.new_boot = new_boot
        self.online = False
        self.since = None
        self.link = None
        self.enumerating = False
        self.cooldown = 0
        self.origin = None
        self.scan_until = 0

    def settled(self, now, link):
        # NCM can come up during the slow image digest. Consume that edge
        # before polling again so it cannot reinsert a just-ejected disk.
        if self.online and link is not None:
            self.link = link
        self.cooldown = now + 1

    def observe(self, state, now, link=None):
        # On the AXERA DWC3, removal can leave the state at "configured".
        # On replug we get default -> addressed -> configured in < 150 ms.
        # The monotonic NCM counter also survives coalesced sysfs wakeups.
        if self.online and state in ("default", "addressed"):
            self.enumerating = True
        if state == "configured":
            changed = link is not None and self.link is not None and link > self.link
            if link is not None:
                self.link = link
            if self.online and (self.enumerating or changed):
                self.origin = "udc+carrier" if self.enumerating and changed else (
                    "udc" if self.enumerating else "carrier")
                # Sample the delayed NCM edge *inside* the existing cooldown.
                # A 1 s poll formerly reported it after the cooldown expired.
                if self.enumerating and not changed:
                    self.scan_until = now + 1
                self.enumerating = False
                self.since = None
                if now >= self.cooldown:
                    self.cooldown = now + 1
                    return "reconnect"
            self.enumerating = False
        if self.new_boot:
            self.new_boot = False
            self.online = state == "configured"
            return "boot"
        if state == "configured":
            self.online = True
        if state != DETACHED or not self.online:
            self.since = None
        elif self.since is None:
            self.since = now
        elif now - self.since >= DEBOUNCE:
            self.since = None
            self.online = False
            self.enumerating = False
            return "unplug"
        return None

    def poll_ms(self, now):
        if self.since is not None:
            return int(DEBOUNCE*1000)+5
        if now < self.scan_until:
            return max(1,min(50, int(1000*(self.scan_until-now))))
        return 1000


def first_start(installation, boot, stamp):
    """The installer records its boot. A restart during that boot never loads media."""
    try:
        with stamp.open("x") as f:
            f.write(boot)
    except FileExistsError:
        return False
    return boot != installation


def controller():
    value = (GADGET / "UDC").read_text().strip()
    if not re.fullmatch(r"[a-zA-Z0-9._:-]+", value) or value in {".", ".."}:
        raise OSError("controller unavailable")
    return Path("/sys/class/udc") / value / "state"


def link_count():
    try:
        return int(LINK_UP.read_text())
    except (OSError, ValueError):
        return None


def drive(gadget):
    disk = gadget / "functions/mass_storage.disk0"
    links = list((gadget / "configs").glob("*/mass_storage.*"))
    if len(links) != 1 or links[0].resolve(strict=True) != disk:
        return None
    for other in (gadget / "functions").glob("mass_storage.*/lun.*"):
        if (other / "file").read_text().strip():
            return None
    lun = disk / "lun.0"
    if (lun / "removable").read_text().strip() != "1":
        return None
    if (lun / "cdrom").read_text().strip() != "0":
        return None
    return lun


def verify(stream, expected):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or not 65536 <= info.st_size <= 96*1024**2:
        raise ValueError("invalid ISO")
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024*1024), b""):
        digest.update(chunk)
    if digest.hexdigest() != expected or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
        raise ValueError("ISO digest mismatch")


def present(gadget, image, expected, bound, check=False):
    if not bound() or drive(gadget) is None:
        return "busy"
    if image.is_symlink() or not image.is_file():
        raise ValueError("missing ISO")
    with image.open("rb") as stream:
        verify(stream, expected)
        lun = drive(gadget)
        if not bound() or lun is None:
            return "busy"
        if check:
            return "verified, no write"
        original = (lun / "ro").read_text().strip()
        changed = False
        try:
            if original != "1":
                if not bound() or drive(gadget) != lun:
                    return "busy"
                (lun / "ro").write_text("1")
                changed = True
            if not bound() or drive(gadget) != lun:
                return "busy"
            if (lun / "ro").read_text().strip() != "1":
                raise OSError("read-only mode unavailable")
            if not os.path.samestat(os.fstat(stream.fileno()), image.stat()):
                raise ValueError("image changed")
            # The kernel opens this *already verified* inode, even if a new ISO
            # is uploaded under the original filename concurrently.
            (lun / "file").write_text("/proc/self/fd/" + str(stream.fileno()))
            shown = (lun / "file").read_text().strip()
            if not shown or not os.path.samefile(shown, image):
                raise OSError("USB media not confirmed")
            return "present"
        finally:
            # Do not eject anything, including a manual selection or SD export.
            if changed and bound() and drive(gadget) == lun:
                (lun / "ro").write_text(original)


def watch(expected, installation):
    new_boot = first_start(installation, BOOT.read_text().strip(), STAMP)
    trigger = Trigger(new_boot)
    window = LinkWindow()
    print("TID Host: waiting for USB" if not new_boot else "TID Host: new boot")
    while True:
        try:
            path = controller()
            def bound(path=path):
                return not HID_ONLY.exists() and controller() == path
            with path.open("rb", buffering=0) as signal:
                events = select.poll()
                events.register(signal, select.POLLPRI | select.POLLERR)
                while controller() == path:
                    signal.seek(0)
                    state = signal.read().decode("ascii").strip()
                    if not state:
                        break
                    if trigger.new_boot and not (GADGET / "functions/mass_storage.disk0/lun.0/file").exists():
                        break
                    now, link = time.monotonic(), link_count()
                    reason, event = window.observe(trigger, state, now, link)
                    if event:
                        print("TID Host: USB %s udc_edges=%d carrier_ups=%d span_ms=%d" % event, flush=True)
                    if reason:
                        try:
                            result = present(GADGET, IMAGE, expected, bound)
                            print("TID Host:", reason, result, "source=" +
                                  (trigger.origin if reason=="reconnect" else reason),
                                  "carrier_up_count=",link,flush=True)
                        except (OSError, ValueError) as error:
                            print("TID Host:", reason, "skipped:", error)
                        finally:
                            trigger.settled(time.monotonic(), link_count())
                    delay = trigger.poll_ms(time.monotonic())
                    start = time.monotonic()
                    ready = events.poll(delay)
                    if ready and ready[0][1] & (select.POLLNVAL | select.POLLHUP):
                        break
                    if ready and time.monotonic()-start < 0.02:
                        time.sleep(0.02)
        except OSError:
            pass
        # A vendor USB reconfiguration is not proof of cable removal.
        trigger = Trigger(trigger.new_boot)
        time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sha256")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--watch", metavar="INSTALL_BOOT")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{64}", args.sha256):
        parser.error("Expected SHA-256")
    if args.check:
        result = present(GADGET, IMAGE, args.sha256,
                         lambda: controller().is_file() and not HID_ONLY.exists(), check=True)
        print(result)
        if result == "busy":
            raise SystemExit(2)
    else:
        if not re.fullmatch("[0-9a-f-]{36}", args.watch):
            parser.error("Expected boot ID")
        watch(args.sha256, args.watch)
