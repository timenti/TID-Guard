from pathlib import Path
import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import start


class Capabilities(unittest.TestCase):
    def test_feature_groups(self):
        groups = [start.DESKTOP, start.FILES, start.ISO, start.ATX, start.HID, start.MEDIA, start.USB, start.WINDOWS_READ, start.MONITOR_CONTROL]
        self.assertEqual(set.union(*groups) & start.PC_UNLOCK, {"pc_status"})
        groups.append(start.PC_UNLOCK)
        self.assertEqual(len(set.union(*groups)), 45)
        self.assertEqual(sum(map(len, groups)), 46)  # pc_status is shared.

    def test_verified_image(self):
        import approve_iso
        import nanokvm_media as media
        with tempfile.TemporaryDirectory() as work, patch.object(media, "ROOT", Path(work) / "media"):
            media.ROOT.mkdir()
            image = Path(work) / "fixture.iso"
            image.write_bytes(b"fixture")
            with self.assertRaises(ValueError):
                approve_iso.approve(image, "0" * 64)
            self.assertEqual(list(media.ROOT.iterdir()), [])
            sha = hashlib.sha256(image.read_bytes()).hexdigest()
            approve_iso.approve(image, sha)
            self.assertEqual(media.checked_image(media.ROOT / image.name)["sha256"], sha)

    @unittest.skipUnless(sys.platform == "linux", "Linux device broker")
    def test_dispatch(self):
        self.check_dispatch()

    def check_dispatch(self):
        import mcp_extra as core
        import atx
        combined = start.DESKTOP | start.FILES | start.ISO | start.ATX | start.HID | start.MEDIA | start.USB | start.WINDOWS_READ | start.MONITOR_CONTROL
        self.assertEqual(combined - core.EXTRA,
                         {"screenshot", "press_keys", "type_text", "click_mouse", "move_mouse", "scroll_mouse"})
        with patch.object(core.nanokvm_hid_reset, "action", return_value={"ready": True}):
            self.assertTrue(atx.dispatch("hid_status", {}, start.HID)["ready"])
        with self.assertRaises(ValueError):
            atx.dispatch("host_power_on", {}, start.HID)

    @unittest.skipUnless(sys.platform == "linux", "Linux USB module")
    def test_unconfigured_usb(self):
        self.check_unconfigured_usb()

    def check_unconfigured_usb(self):
        import nanokvm_transfer as transfer
        with patch.object(transfer, "USB_SUBNET", None), patch.object(transfer, "path_for") as lookup:
            with self.assertRaisesRegex(ValueError, "USB exchange is disabled"):
                transfer.issue({"name": "sample.txt", "direction": "from_pc"})
            lookup.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux USB module")
    def test_ticket_requires_ready_usb(self):
        import ipaddress
        import nanokvm_transfer as transfer
        with tempfile.TemporaryDirectory() as work:
            tmp = Path(work)
            opts = dict(USB_ADDRESS="192.168.10.1", USB_SUBNET=ipaddress.ip_network("192.168.10.0/24"),
                        FILES=tmp / "files", ARCHIVE=tmp / "archive", TICKETS=tmp)
            with patch.multiple(transfer, **opts):
                args = {"name": "sample.txt", "direction": "from_pc"}
                pin = tmp / "public-key-pin"
                for data in (None, b"", b"\xff", b"sha256//short"):
                    if data is not None:
                        pin.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "USB exchange is not ready"):
                        transfer.issue(args)
                    self.assertFalse(list(tmp.glob("*.ticket")))
                pin.write_text("sha256//" + "A" * 43 + "=", encoding="ascii")
                result = transfer.issue(args)
                self.assertEqual(result["tls_pin"], pin.read_text(encoding="ascii"))
                self.assertEqual(len(list(tmp.glob("*.ticket"))), 1)
