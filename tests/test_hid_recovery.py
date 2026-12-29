import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
import nanokvm_hid as hid


class Recovery(unittest.TestCase):
    def test_device_side_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertIsNone(hid.usb_status(path,path,path)["bound"])
            (path/"UDC").write_text("controller.0")
            (path/"controller.0").mkdir()
            (path/"controller.0/state").write_text("configured")
            (path/"carrier").write_text("1")
            (path/"carrier_up_count").write_text("2")
            lun=path/"functions/mass_storage.disk0/lun.0/file"
            lun.parent.mkdir(parents=True)
            lun.write_text("/example/never-disclose.img")
            self.assertEqual(hid.usb_status(path,path,path),
                             dict(bound=True,state="configured",carrier=True,carrierUps=2,mediaLoaded=True))
            (path/"UDC").write_text("..")
            self.assertEqual(hid.usb_status(path,path,path)["state"],"unknown")

    def test_stalled_keyboard_still_releases_mouse_no_reset(self):
        with patch.object(hid,"endpoint",side_effect=lambda n,*a:nullcontext(n)), \
                patch.object(hid,"report") as send, \
                patch.object(hid,"writable",side_effect=[False,True]):
            with self.assertRaisesRegex(ValueError,"keyboard"):
                hid.action("hid_release",{})
            self.assertEqual([x.args for x in send.call_args_list],[(0,bytes(8)),(1,bytes(4))])

    def test_ready_is_not_visual_proof(self):
        with patch.object(hid,"endpoint",side_effect=lambda n,*a:nullcontext(n)), \
                patch.object(hid,"report"), patch.object(hid,"writable",return_value=True):
            result=hid.action("hid_release",{})
            self.assertFalse(result["hostEffectVerified"])
            self.assertEqual(set(result["endpointMs"]),{"keyboard","relative_mouse"})

    def test_interrupted_drag_attempts_release_once(self):
        with patch.object(hid,"mouse",return_value=nullcontext(1)), \
                patch.object(hid,"report",side_effect=[None,OSError(),None]) as send, \
                patch.object(hid,"writable",return_value=True):
            with self.assertRaises(OSError):
                hid.action("hid_drag",dict(focus_verified=True,steps=[dict(dx=3,dy=2)]))
            self.assertEqual(send.call_count,3)
            self.assertEqual(send.call_args.args,(1,bytes(4)))

    def test_disconnect_overrides_write_ready(self):
        from unittest.mock import Mock
        poll=Mock(POLLOUT=4,POLLHUP=16,POLLERR=8,POLLNVAL=32)
        poll.poll.return_value.poll.side_effect=[[(1,20)],[],[(1,4)]]
        with patch.object(hid,"select",poll):
            self.assertFalse(hid.writable(1))
            self.assertFalse(hid.writable(1))
            self.assertTrue(hid.writable(1))
