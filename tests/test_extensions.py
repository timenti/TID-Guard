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
        self.assertEqual(len(set().union(*groups)), 43)
        self.assertEqual(sum(map(len, groups)), 43)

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
        import nanokvm_transfer as transfer
        with patch.object(transfer, "USB_SUBNET", None):
            with self.assertRaises(ValueError):
                transfer.issue({"name": "sample.txt", "direction": "from_pc"})
