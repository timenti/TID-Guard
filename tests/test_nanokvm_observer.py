"""Dependency-free tests for the installed Python MCP observation extension."""

import base64
import copy
import queue
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import nanokvm_observer as module


JPEG = '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAUDBAQEAwUEBAQFBQUGBwwIBwcHBw8LCwkMEQ8SEhEPERETFhwXExQaFRERGCEYGh0dHx8fExciJCIeJBweHx7/2wBDAQUFBQcGBw4ICA4eFBEUHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh7/wAARCAAGAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDaooor88P1Y//Z'
OWNER = b"stable-authorization-generation"


def native(sequence, session="vin-session", width=8, height=6):
    raw = bytearray(base64.b64decode(JPEG))
    sof = raw.index(b"\xff\xc0")
    raw[sof + 5:sof + 7] = height.to_bytes(2, "big")
    raw[sof + 7:sof + 9] = width.to_bytes(2, "big")
    encoded = base64.b64encode(raw).decode()
    metadata = {"ok": True, "captureId": f"{session}-{sequence}", "sessionId": session,
                "capturedAt": "1999-01-01T00:00:00Z", "source": "pro-venc-mjpeg",
                "width": width, "height": height, "sourceWidth": width, "sourceHeight": height,
                "size": len(raw), "coordinateSpace": "content", "areaSource": "none",
                "capture": {"left": 0, "top": 0, "width": width, "height": height},
                "content": {"left": 0, "top": 0, "width": width, "height": height}}
    return {"structuredContent": metadata,
            "content": [{"type": "image", "mimeType": "image/jpeg", "data": encoded}]}


class CounterCapture:
    def __init__(self, start=0, session="vin-session"):
        self.count = start
        self.session = session
        self.lock = threading.Lock()
        self.arguments = []

    def __call__(self, arguments):
        with self.lock:
            self.count += 1
            self.arguments.append(dict(arguments))
            return native(self.count, self.session)


class ObserverTests(unittest.TestCase):
    def make(self):
        observer = module.FrameObserver()
        self.addCleanup(observer.close)
        return observer

    def wait_state(self, observer, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        with observer._condition:
            while True:
                status = observer._status_locked()
                if predicate(status):
                    return status
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.fail(f"observer state did not settle: {status}")
                observer._condition.wait(remaining)

    def test_start_verifies_native_capture_and_renews_single_worker(self):
        observer = self.make()
        first = CounterCapture()
        status = observer.start(first, OWNER, interval_ms=250, authorization_valid=lambda: True)
        self.assertTrue(status["initialCaptureVerified"])
        self.assertEqual(status["bufferFrames"], 1)
        thread = observer._run.thread
        # A new transport callback does not imply a new authorization owner.
        new_session_callback = CounterCapture(100)
        renewed = observer.start(new_session_callback, OWNER, interval_ms=250,
                                 authorization_valid=lambda: True)
        self.assertIs(observer._run.thread, thread)
        self.assertEqual(renewed["captureId"], "vin-session-101")
        self.assertEqual(new_session_callback.arguments[0]["quality"], 85)

    def test_fresh_barrier_rejects_earlier_inflight_capture(self):
        observer = self.make()
        second_started, release_second = threading.Event(), threading.Event()
        self.addCleanup(release_second.set)
        counter = CounterCapture()

        def capture(arguments):
            result = counter(arguments)
            if counter.count == 2:
                second_started.set()
                release_second.wait(2)
            return result

        observer.start(capture, OWNER, interval_ms=250, authorization_valid=lambda: True)
        self.assertTrue(second_started.wait(1))
        answers = queue.Queue()

        def read():
            try:
                answers.put(observer.observe(capture, OWNER, fresh=True, fallback=False,
                                             authorization_valid=lambda: True))
            except Exception as error:
                answers.put(error)

        reader = threading.Thread(target=read)
        reader.start()
        # Wait until the reader has entered the condition loop and requested
        # a post-call capture; the second capture is still in flight.
        time.sleep(0.02)
        release_second.set()
        result = answers.get(timeout=2)
        reader.join(1)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["structuredContent"]["frame"]["captureId"], "vin-session-3")

    def test_equal_ticks_only_accept_later_acquisition(self):
        observer = self.make()
        capture = CounterCapture()
        # A coarse timer may return the same time to both operations. Ensure the
        # test can still time out if the producer fails to wake.
        tick = time.monotonic()
        def clock_tick():
            now = time.monotonic()
            return tick if now - tick < .3 else now
        clock = SimpleNamespace(monotonic=clock_tick, time=time.time, sleep=time.sleep)
        with patch.object(module, "time", clock):
            try:
                observer.start(capture, OWNER, interval_ms=1000, authorization_valid=lambda: True)
                result = observer.observe(capture, OWNER, fresh=True, fallback=False,
                                          authorization_valid=lambda: True)
                self.assertEqual(result["structuredContent"]["frame"]["captureId"], "vin-session-2")
                self.assertEqual(capture.count, 2)
            finally:
                observer.close()

    def test_cached_frame_has_local_age_and_detached_metadata(self):
        observer = self.make()
        capture = CounterCapture()
        observer.start(capture, OWNER, authorization_valid=lambda: True)
        result = observer.observe(capture, OWNER, fresh=False, authorization_valid=lambda: True)
        detail = result["structuredContent"]
        self.assertLess(detail["ageMs"], 1500)
        self.assertEqual(detail["frame"]["capturedAt"], "1999-01-01T00:00:00Z")
        detail["frame"]["capture"]["width"] = 999
        again = observer.observe(capture, OWNER, fresh=False, authorization_valid=lambda: True)
        self.assertEqual(again["structuredContent"]["frame"]["capture"]["width"], 8)
        self.assertEqual(result["content"][1]["data"], again["content"][1]["data"])

    def test_root_capture_provenance_and_quality_survive_buffered_delivery(self):
        observer = self.make()
        counter = CounterCapture()

        def capture(arguments):
            result = counter(arguments)
            result["structuredContent"].update(captureMethod="root_snapshot_socket",
                                                requestedQuality=arguments["quality"])
            return result

        status = observer.start(capture, OWNER, quality=73, authorization_valid=lambda: True)
        self.assertEqual(status["captureMethod"], "root_snapshot_socket")
        result = observer.observe(capture, OWNER, fresh=False, authorization_valid=lambda: True)
        self.assertEqual(result["structuredContent"]["captureMethod"], "root_snapshot_socket")
        self.assertEqual(result["structuredContent"]["frame"]["requestedQuality"], 73)
        self.assertEqual(result["structuredContent"]["observer"]["captureMethod"], "root_snapshot_socket")

    def test_failed_initial_capture_does_not_leave_a_running_lease(self):
        observer = self.make()

        def no_signal(_):
            raise ValueError("HDMI signal unavailable")

        with self.assertRaises(module.ObservationError):
            observer.start(no_signal, OWNER)
        status = self.wait_state(observer, lambda s: not s["running"])
        self.assertEqual(status["state"], "failed")
        self.assertFalse(status["hasFrame"])

    def test_stop_clears_slot_and_rejects_late_capture_without_second_worker(self):
        observer = self.make()
        pending, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        counter = CounterCapture()

        def capture(arguments):
            result = counter(arguments)
            if counter.count == 2:
                pending.set()
                release.wait(2)
            return result

        observer.start(capture, OWNER, interval_ms=250)
        self.assertTrue(pending.wait(1))
        status = observer.stop(OWNER, wait_seconds=0)
        self.assertEqual(status["state"], "stopping")
        self.assertFalse(status["hasFrame"])
        self.assertEqual(status["bufferBytes"], 0)
        with self.assertRaises(module.ObservationError):
            observer.start(capture, OWNER)
        release.set()
        status = self.wait_state(observer, lambda s: not s["running"])
        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["hasFrame"])

    def test_cancel_callback_interrupts_pending_transport(self):
        observer = self.make()
        pending, cancelled = threading.Event(), threading.Event()
        self.addCleanup(cancelled.set)
        counter = CounterCapture()

        def capture(arguments):
            result = counter(arguments)
            if counter.count == 2:
                pending.set()
                cancelled.wait(2)
                raise OSError("transport closed")
            return result

        observer.start(capture, OWNER, interval_ms=250, cancel_capture=cancelled.set)
        self.assertTrue(pending.wait(1))
        status = observer.stop(OWNER, wait_seconds=1)
        self.assertTrue(cancelled.is_set())
        self.assertFalse(status["running"])

    def test_duplicate_fallback_cannot_become_fresh(self):
        observer = self.make()
        capture = lambda _: native(1)
        result = observer.observe(capture, OWNER, authorization_valid=lambda: True)
        self.assertTrue(result["structuredContent"]["fresh"])
        self.assertEqual(result["structuredContent"]["delivery"], "snapshot_fallback")
        self.assertEqual(observer.status(OWNER)["bufferBytes"], 0)
        with self.assertRaises(module.CaptureReused):
            observer.observe(capture, OWNER, authorization_valid=lambda: True)

    def test_expired_native_session_stops_worker_and_current_callback_recovers(self):
        observer = self.make()
        counter = CounterCapture()

        def old_session(arguments):
            if counter.count:
                raise ValueError("Native NanoKVM input is unavailable")
            return counter(arguments)

        observer.start(old_session, OWNER, interval_ms=250)
        status = self.wait_state(observer, lambda s: s["state"] == "failed")
        self.assertFalse(status["hasFrame"])
        current_transport = CounterCapture(10)
        result = observer.observe(current_transport, OWNER, authorization_valid=lambda: True)
        self.assertEqual(result["structuredContent"]["frame"]["captureId"], "vin-session-11")
        self.assertTrue(result["structuredContent"]["fresh"])

    def test_live_authorization_failure_revokes_cached_pixels(self):
        observer = self.make()
        original = module.INSTANCE
        module.INSTANCE = observer
        self.addCleanup(setattr, module, "INSTANCE", original)
        capture = CounterCapture()
        observer.start(capture, OWNER, authorization_valid=lambda: True)
        result = module.handle("observe", {"fresh": False}, capture, OWNER,
                               authorization_valid=lambda: False)
        self.assertTrue(result["isError"])
        self.assertFalse(observer.status(OWNER)["hasFrame"])
        self.assertFalse(any(item["type"] == "image" for item in result["content"]))

    def test_no_auth_callback_never_uses_an_unchecked_cached_frame(self):
        observer = self.make()
        capture = CounterCapture()
        started = observer.start(capture, OWNER, interval_ms=250)
        result = observer.observe(capture, OWNER, fresh=False)
        self.assertTrue(result["structuredContent"]["fresh"])
        self.assertNotEqual(result["structuredContent"]["frame"]["captureId"], started["captureId"])

    def test_lease_expires_and_frees_latest_frame(self):
        observer = self.make()
        observer.start(CounterCapture(), OWNER, interval_ms=250, lease_seconds=1)
        status = self.wait_state(observer, lambda s: not s["running"], timeout=2)
        self.assertEqual(status["state"], "expired")
        self.assertEqual(status["bufferBytes"], 0)

    def test_geometry_change_advances_generation_and_preserves_full_coordinates(self):
        observer = self.make()
        first = observer.observe(lambda _: native(1), OWNER, authorization_valid=lambda: True)
        second = observer.observe(lambda _: native(2, width=16, height=9), OWNER,
                                  authorization_valid=lambda: True)
        one, two = first["structuredContent"], second["structuredContent"]
        self.assertGreater(two["generation"], one["generation"])
        self.assertEqual(two["frame"]["sourceWidth"], 16)
        self.assertEqual(two["frame"]["capture"], {"left": 0, "top": 0, "width": 16, "height": 9})

    def test_native_payload_bounds_and_geometry_are_validated(self):
        mutations = [
            lambda r: r["structuredContent"].update(width=9),
            lambda r: r["structuredContent"].update(size=1),
            lambda r: r["structuredContent"].update(captureId=""),
            lambda r: r["structuredContent"]["capture"].update(left=1),
            lambda r: r["content"][0].update(data="invalid-base64"),
            lambda r: r["content"][0].update(data="A" * (module.MAX_BASE64_BYTES + 1)),
            lambda r: r.update(isError=True),
        ]
        for change in mutations:
            with self.subTest(change=change):
                result = copy.deepcopy(native(1))
                change(result)
                with self.assertRaises(module.ObservationError):
                    module._native_frame(result, time.monotonic(), time.monotonic())

    def test_cancellation_during_authorization_does_not_start_another_capture(self):
        observer = self.make()
        auth_waiting, release_auth = threading.Event(), threading.Event()
        self.addCleanup(release_auth.set)
        counter = CounterCapture()
        calls = [0]

        def authorize():
            calls[0] += 1
            # start preflight + first capture pre/post = three checks.
            if calls[0] == 4:
                auth_waiting.set()
                release_auth.wait(2)
            return True

        observer.start(counter, OWNER, interval_ms=250, authorization_valid=authorize)
        self.assertTrue(auth_waiting.wait(1))
        observer.stop(OWNER, wait_seconds=0)
        release_auth.set()
        self.wait_state(observer, lambda s: not s["running"])
        self.assertEqual(counter.count, 1)

    def test_invalid_options_and_unknown_tool_do_not_start_work(self):
        observer = self.make()
        for options in ({"interval_ms": 249}, {"quality": True}, {"lease_seconds": 301},
                        {"timeout_ms": 99}):
            with self.subTest(options=options):
                with self.assertRaises(module.ObservationError):
                    observer.start(CounterCapture(), OWNER, **options)
                self.assertFalse(observer.status(OWNER)["running"])
        result = module.handle("observe", {"unexpected": True}, CounterCapture(), OWNER)
        self.assertTrue(result["isError"])


if __name__ == "__main__":
    unittest.main()
