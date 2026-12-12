from pathlib import Path
import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import start


class Capabilities(unittest.TestCase):
    def test_feature_groups(self):
        groups = [start.DESKTOP, start.FILES, start.ISO, start.ATX, start.HID, start.MEDIA, start.USB, start.REPORTS]
        self.assertEqual(len(set().union(*groups)), 39)
        self.assertEqual(sum(map(len, groups)), 39)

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
        combined = start.DESKTOP | start.FILES | start.ISO | start.ATX | start.HID | start.MEDIA | start.USB | start.REPORTS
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

    @unittest.skipUnless(sys.platform == "linux", "Linux USB module")
    def test_windows_reports(self):
        import windows_reports as jobs
        import nanokvm_transfer as transfer
        with tempfile.TemporaryDirectory() as work, patch.multiple(
                transfer, TICKETS=Path(work), FILES=Path(work), ARCHIVE=Path(work)), \
                patch.object(transfer, "issue", return_value={"url": "https://example.invalid"}), \
                patch.object(jobs.ssl, "PEM_cert_to_DER_cert", return_value=b"fixture"), \
                patch("builtins.print"):
            (Path(work) / "usb.crt").write_text("fixture")
            for kind in ("monitors", "monitor_capture"):
                packet = jobs.prepare({"kind": kind})
                self.assertNotIn("url", packet)
                query = {"job_id": packet["job_id"]}
                self.assertEqual(jobs.result(query)["state"], "awaiting_local_approval")
                file = Path(work) / jobs.JOBS[query["job_id"]][0]
                if kind == "monitors":
                    file.write_text('[{"number":1,"width":1920,"height":1080}]')
                    self.assertEqual(jobs.result(query)["monitors"][0]["width"], 1920)
                else:
                    file.write_bytes(b"\xff\xd8fixture\xff\xd9")
                    self.assertEqual(jobs.result(query, True)["content"][0]["mimeType"], "image/jpeg")
