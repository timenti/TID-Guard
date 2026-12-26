"""Exercise the USB state machine and a disposable configfs tree only."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tid_host_media as media


class UsbState(unittest.TestCase):
    def test_dec26_burst_no_reinsert(self):
        # Per-second kernel totals. Subsecond spacing and NCM edges are simulated.
        counts = [1,8,9,8,4,9,8,5,8,9,9,4,9,4,9,8,9,9,4]
        t, w = media.Trigger(), media.LinkWindow()
        ups = 0
        notices, attempts = [], []
        def sample(state, now):
            reason, event = w.observe(t, state, now, ups)
            if event:
                notices.append(event)
            if reason:
                attempts.append(reason)
                t.settled(now, ups)
        sample("configured", 0)
        for sec, count in enumerate(counts, 1):
            for n in range(count):
                now = sec + n/count
                sample("addressed", now)
                ups += 1
                sample("configured", now+.05)
        sample("configured", 23)
        self.assertEqual([x[0] for x in notices], ["unstable", "burst-ended"])
        self.assertEqual(notices[-1][1:3], (134,134))
        # The first two events can be real cable cycles. The third is a burst.
        self.assertEqual(attempts, ["reconnect"] * 2)
        ups += 1
        sample("configured", 26)
        self.assertEqual(attempts, ["reconnect"] * 3)

    def test_count_coalesced_carrier_without_false_recovery(self):
        w = media.LinkWindow()
        w.sample("configured", 66, 0)
        self.assertEqual(w.sample("configured", 84, 1)[:3], ("unstable",0,18))
        self.assertIsNone(w.sample("default", None, 2))
        self.assertEqual(w.sample("not attached", 0, 3)[0], "burst-ended")
        self.assertFalse(w.noisy)

    def run_states(self, states, boot=False):
        trigger = media.Trigger(boot)
        return [v for i, state in enumerate(states) if (v := trigger.observe(state, i))]

    def test_running_session_and_service_restart(self):
        for state in ["configured", "not attached", "default", "suspended"]:
            self.assertFalse(self.run_states([state, state, "configured", "configured"]))

    def test_no_attach_on_suspend(self):
        self.assertFalse(self.run_states(["configured", "suspended", "configured"]))

    def test_axera_reconnect_trace(self):
        t = media.Trigger()
        events = [(0.003, "configured", 65), (95.313, "default", 65),
                  (95.345, "addressed", 65), (95.378, "configured", 65),
                  (95.444, "configured", 66), (98, "configured", 66)]
        self.assertEqual([t.observe(s, n, c) for n, s, c in events],
                         [None, None, None, "reconnect", None, None])

    def test_collapsed_notifications_and_eject(self):
        t = media.Trigger()
        self.assertIsNone(t.observe("configured", 0, 65))
        self.assertEqual(t.observe("configured", 95, 66), "reconnect")
        self.assertIsNone(t.observe("configured", 96, 66))
        self.assertIsNone(t.observe("configured", 101, 66))

    def test_late_carrier_observed_before_cooldown_expires(self):
        for lag in (.04,.35,.76,.98):
            t=media.Trigger()
            t.observe("configured",0,189)
            self.assertEqual(t.poll_ms(0),1000)
            t.observe("addressed",.9,189)
            self.assertEqual(t.observe("configured",1,189),"reconnect")
            self.assertEqual(t.origin,"udc")
            t.settled(1.002,189)
            now=1.002
            for _ in range(25):
                now+=t.poll_ms(now)/1000
                self.assertIsNone(t.observe("configured",now,189+int(now>=1+lag)))
                if now>=2:
                    break
            self.assertEqual(t.link,190)
            self.assertEqual(t.poll_ms(now),1000)
            self.assertEqual(t.observe("configured",3.1,191),"reconnect")
            self.assertEqual(t.origin,"carrier")

    def test_ncm_recovers_during_digest_on_kvm(self):
        t = media.Trigger()
        t.observe("configured", 0, 66)
        t.observe("default", 280.622, 66)
        self.assertEqual(t.observe("configured", 280.688, 66), "reconnect")
        t.settled(282.1, 67)
        self.assertIsNone(t.observe("configured", 283.107, 67))
        self.assertEqual(t.observe("configured", 291, 68), "reconnect")

    def test_no_ncm_support(self):
        self.assertEqual(self.run_states(["configured", "default", "addressed",
                                          "configured"]), ["reconnect"])

    def test_unplug_and_no_reinsert_after_eject(self):
        self.assertEqual(self.run_states(["configured", "not attached", "not attached",
                                         "not attached", "configured", "configured"]), ["unplug"])

    def test_short_glitch(self):
        t = media.Trigger()
        for state, now in [("configured", 0), ("not attached", 1), ("not attached", 1.1),
                           ("configured", 1.18), ("configured", 2)]:
            self.assertIsNone(t.observe(state, now))

    def test_two_reconnections(self):
        self.assertEqual(self.run_states(["configured", "not attached", "not attached"] * 2),
                         ["unplug", "unplug"])

    def test_power_cycle_once(self):
        with tempfile.TemporaryDirectory() as d:
            stamp = Path(d) / "boot"
            self.assertFalse(media.first_start("initial", "initial", stamp))
            stamp.unlink()
            self.assertTrue(media.first_start("initial", "new", stamp))
            self.assertFalse(media.first_start("initial", "new", stamp))
            self.assertEqual(self.run_states(["configured"] * 3, True), ["boot"])


class VirtualDrive(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        disk = self.root / "functions/mass_storage.disk0"
        self.lun = disk / "lun.0"
        self.lun.mkdir(parents=True)
        link = self.root / "configs/c.1/mass_storage.disk0"
        link.parent.mkdir(parents=True)
        if os.name == "nt":
            link.mkdir()
            resolve = Path.resolve
            self.enterContext(patch.object(Path, 'resolve',
                lambda p, strict=False: disk if p == link else resolve(p, strict)))
        else:
            link.symlink_to(disk)
        self.image = self.root / "TID-Host.img"
        self.image.write_bytes(bytes(65536))
        self.digest = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.file = self.lun / "file"
        for key, value in dict(ro="0", cdrom="0", file="", removable="1").items():
            (self.lun / key).write_text(value)

    def simulate(self, check=False):
        return media.present(self.root, self.image, self.digest, lambda: True, check=check)

    def test_preflight_has_no_side_effects(self):
        self.assertEqual(self.simulate(True), "verified, no write")
        self.assertEqual(self.file.read_text(), "")
        self.assertEqual((self.lun / "cdrom").read_text(), "0")

    def test_read_only(self):
        write = Path.write_text
        def fake_kernel(p, value):
            if p == self.file:
                self.assertEqual((self.lun / "cdrom").read_text(), "0")
                self.assertEqual((self.lun / "ro").read_text(), "1")
                self.assertTrue(value.startswith("/proc/self/fd/"))
                fd = int(value.rsplit("/", 1)[1])
                self.assertTrue(os.path.samestat(os.fstat(fd), self.image.stat()))
                value = str(self.image)
            return write(p, value)
        with patch.object(Path, "write_text", fake_kernel):
            self.assertEqual(self.simulate(), "present")
        self.assertEqual(self.file.read_text(), str(self.image))
        self.assertEqual(self.simulate(), "busy")

    def test_busy_iso(self):
        self.file.write_text("custom.iso")
        self.assertEqual(self.simulate(), "busy")
        self.assertEqual(self.file.read_text(), "custom.iso")

    def test_preserve_cd_drive_mode(self):
        (self.lun / "cdrom").write_text("1")
        self.assertEqual(self.simulate(), "busy")
        self.assertFalse(self.file.read_text())

    def test_sd_in_use(self):
        sd = self.root / "functions/mass_storage.disk1/lun.0"
        sd.mkdir(parents=True)
        (sd / "file").write_text("sdcard")
        self.assertEqual(self.simulate(), "busy")
        self.assertFalse(self.file.read_text())

    def test_bad_image(self):
        self.image.write_bytes(b"a" * 65536)
        with self.assertRaises(ValueError):
            self.simulate()
        self.assertFalse(self.file.read_text())

    def test_restore_flags_after_io_failure(self):
        write = Path.write_text
        def fail_file(p, value):
            if p == self.file:
                raise OSError("test")
            return write(p, value)
        with patch.object(Path, "write_text", fail_file), self.assertRaises(OSError):
            self.simulate()
        self.assertEqual((self.lun / "ro").read_text(), "0")
        self.assertEqual((self.lun / "cdrom").read_text(), "0")


if __name__ == "__main__":
    unittest.main()
