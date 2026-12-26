"""Flow control for direct NanoKVM video on the shared Guard socket."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guard"))
try:
    from guard_gateway import Channel, Operation, VideoWindow
finally:
    sys.path.pop(0)


class VideoTests(unittest.IsolatedAsyncioTestCase):
    def test_limit_and_keyframe(self):
        key = b"\x01" + bytes(8)
        delta = bytes(9)
        for path in VideoWindow.paths[:2]:
            window = VideoWindow(path)
            self.assertFalse(window.reserve(delta))
            self.assertTrue(window.reserve(key))
            for _ in range(15):
                self.assertTrue(window.reserve(delta))
            for _ in range(500):
                self.assertFalse(window.reserve(delta))
            for bad in [True, -1, 0, "16", 17]:
                window.acknowledge(bad)
            self.assertEqual(len(window.pending), 16)
            window.acknowledge(12)
            window.acknowledge(10)
            self.assertEqual(window.pending_bytes, 4 * len(delta))
            self.assertFalse(window.reserve(delta))
            self.assertTrue(window.reserve(key))
            self.assertTrue(window.reserve(delta))
            window.acknowledge(18)
            self.assertEqual(window.pending_bytes, 0)

    def test_mjpeg(self):
        w = VideoWindow("/api/stream/mjpeg")
        frame = bytes(84000)
        self.assertEqual([w.reserve(frame) for _ in range(4)], [True,True,True,False])
        w.acknowledge(2)
        self.assertTrue(w.reserve(frame))

    async def test_old_client_and_late_ack(self):
        v = Operation(1,"ws",VideoWindow.paths[0])
        self.assertEqual(v.opened(), {"type":"opened","id":1})
        v.video = VideoWindow(v.path)
        self.assertTrue(v.opened()["videoAck"])
        v.video.reserve(b"\x01"+bytes(8))
        f = Operation(2,"stream","/files")
        channel = SimpleNamespace(visit_key=None,signup_email=None,operations={1:v,2:f},require_authorized=lambda:None,
                                  principal=SimpleNamespace(role="owner"),request=AsyncMock())
        old = f.credit
        for ident in (2,3,1):
            await Channel.dispatch(channel,dict(type="video_ack",id=ident,frame=1))
        self.assertEqual(f.credit,old)
        self.assertEqual(v.video.received,1)
