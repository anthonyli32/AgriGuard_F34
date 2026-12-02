"""Shared preview/capture API tests using a synthetic camera only."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import create_app
from agriguard.camera import CameraError, GStreamerCsiCamera
from agriguard.link import ArduinoLink
from agriguard.store import SetupStore
from agriguard.travel import SimulatedTravelController


CameraFrame = namedtuple("CameraFrame", "sequence timestamp data width height")
ORIGIN = {"Origin": "http://localhost"}


def jpeg(width, height):
    return (
        b"\xff\xd8\xff\xc0\x00\x0b\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x01\x01\x11\x00\xff\xd9"
    )


class FakePort(object):
    def __init__(self):
        self.out = []

    def write(self, data):
        self.out.append(data)


class FakeClock(object):
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value


class FakeSharedCamera(object):
    """A bounded, lazy fake source with the production lease-facing API."""

    name = "fake-csi"
    STARTUP_TIMEOUT_S = 0.2
    CAPTURE_TIMEOUT_S = 0.2

    def __init__(self, stalled=False):
        self.condition = threading.Condition()
        self.stalled = stalled
        self.running = False
        self.stopping = False
        self.starts = 0
        self.stops = 0
        self.capture_calls = 0
        self.next_token = 1
        self.consumers = {}
        self.preview_after = {}
        self.sequence = 0
        self.latest_full = None
        self.latest_preview = None
        self.last_error = None
        self.stop_event = None
        self.producer = None
        self.capture_entered = threading.Event()
        self.allow_capture = threading.Event()
        self.allow_capture.set()
        self.block_capture = False
        self.max_buffered_frames = 1

    def _start_locked(self):
        self.running = True
        self.starts += 1
        self.stop_event = threading.Event()
        if not self.stalled:
            self.producer = threading.Thread(
                target=self._produce, args=(self.stop_event,)
            )
            self.producer.daemon = True
            self.producer.start()

    def _produce(self, stop_event):
        full = jpeg(1920, 1080)
        preview = jpeg(640, 360)
        while not stop_event.wait(0.01):
            if self.stalled:
                continue
            with self.condition:
                self.sequence += 1
                stamp = time.monotonic()
                self.latest_full = CameraFrame(
                    self.sequence, stamp, full, 1920, 1080
                )
                self.latest_preview = CameraFrame(
                    self.sequence, stamp, preview, 640, 360
                )
                self.condition.notify_all()

    def _acquire(self, kind):
        with self.condition:
            while self.stopping:
                self.condition.wait()
            if not self.consumers:
                self._start_locked()
            token = self.next_token
            self.next_token += 1
            self.consumers[token] = kind
            baseline = self.sequence
            if kind == "preview":
                self.preview_after[token] = baseline
            self.condition.notify_all()
            return token, baseline

    def _wait(self, token, kind, after, timeout):
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                if token not in self.consumers:
                    raise CameraError("Camera request was stopped")
                frame = self.latest_full if kind == "full" else self.latest_preview
                if frame is not None and frame.sequence > after:
                    return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.last_error = "Timed out waiting for a fresh %s frame" % kind
                    raise CameraError(self.last_error)
                self.condition.wait(remaining)

    def capture(self):
        token, after = self._acquire("capture")
        try:
            with self.condition:
                self.capture_calls += 1
            self.capture_entered.set()
            if self.block_capture and not self.allow_capture.wait(2.0):
                raise CameraError("Synthetic capture was not released")
            return bytes(
                self._wait(token, "full", after, self.CAPTURE_TIMEOUT_S).data
            )
        finally:
            self._release(token)

    def open_preview(self):
        token, after = self._acquire("preview")
        try:
            self._wait(token, "preview", after, self.STARTUP_TIMEOUT_S)
            self.last_error = None
            return token
        except CameraError:
            self._release(token)
            raise

    def preview_frames(self, token):
        with self.condition:
            after = self.preview_after.get(token, 0)
        while True:
            with self.condition:
                while (
                    token in self.consumers
                    and (
                        self.latest_preview is None
                        or self.latest_preview.sequence <= after
                    )
                ):
                    self.condition.wait(0.5)
                if token not in self.consumers:
                    return
                frame = self.latest_preview
                if frame is None or frame.sequence <= after:
                    continue
                after = frame.sequence
            yield frame

    def _release(self, token):
        with self.condition:
            if token not in self.consumers:
                return
            del self.consumers[token]
            self.preview_after.pop(token, None)
            if self.consumers:
                self.condition.notify_all()
                return
            self.stopping = True
            stop_event = self.stop_event
            producer = self.producer
            if stop_event is not None:
                stop_event.set()
            self.running = False
            self.condition.notify_all()
        if producer is not None and producer is not threading.current_thread():
            producer.join(timeout=1.0)
        with self.condition:
            self.stops += 1
            self.producer = None
            self.stop_event = None
            self.latest_full = None
            self.latest_preview = None
            self.stopping = False
            self.condition.notify_all()

    def close_preview(self, token):
        self._release(token)

    def status(self):
        with self.condition:
            frame = self.latest_preview
            return {
                "running": self.running,
                "latest_frame_age_s": (
                    round(max(0.0, time.monotonic() - frame.timestamp), 3)
                    if frame is not None
                    else None
                ),
                "width": 640,
                "height": 360,
                "viewer_count": sum(
                    1 for kind in self.consumers.values() if kind == "preview"
                ),
                "last_error": self.last_error,
                "frame_sequence": frame.sequence if frame is not None else None,
            }

    def close(self):
        with self.condition:
            tokens = list(self.consumers)
        for token in tokens:
            self._release(token)


class FakeDetector(object):
    available = True
    name = "synthetic"

    def detect_file(self, path):
        return {
            "width": 640,
            "height": 480,
            "detections": [
                {"cls": "plant", "conf": 0.9, "box": [64, 48, 256, 240]}
            ],
        }


class CameraPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.store = SetupStore(self.root)
        self.clock = FakeClock()
        self.link = ArduinoLink("NOPORT", clock=self.clock)
        self.link.port = FakePort()
        self.link.last_rx = self.clock()
        self.link.handle_line("INFO,AGRIGUARD_SETUP,1")
        self.link.handle_line("ENC,10,-10,10,-10")
        self.camera = FakeSharedCamera()
        self.app = create_app(self.link, self.store, self.camera)
        self.client = self.app.test_client()

    def tearDown(self):
        self.camera.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def get_stream(self, client=None):
        return (client or self.client).get(
            "/api/camera/stream", buffered=False
        )

    @staticmethod
    def read_frame(response):
        chunk = next(response.response)
        if isinstance(chunk, str):
            chunk = chunk.encode("latin1")
        if b"--frame\r\n" not in chunk:
            raise AssertionError("Expected one finite MJPEG frame part")
        return chunk

    def test_status_is_passive_and_no_camera_starts_at_app_creation(self):
        response = self.client.get("/api/camera/status")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["running"])
        self.assertEqual(self.camera.starts, 0)
        response.close()

    def test_cross_origin_stream_does_not_acquire_camera(self):
        response = self.client.get(
            "/api/camera/stream",
            headers={"Origin": "http://untrusted.example"},
            buffered=False,
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.camera.starts, 0)
        response.close()

    def test_multiple_viewers_share_owner_and_disconnect_independently(self):
        first = self.get_stream()
        second = self.get_stream(self.app.test_client())
        self.assertEqual(self.camera.starts, 1)
        self.assertEqual(self.camera.status()["viewer_count"], 2)
        self.assertEqual(self.camera.max_buffered_frames, 1)
        self.assertIn(b"X-Frame-Sequence:", self.read_frame(first))
        self.assertIn(b"X-Frame-Sequence:", self.read_frame(second))

        first.close()
        self.assertTrue(self.camera.status()["running"])
        self.assertEqual(self.camera.status()["viewer_count"], 1)
        self.assertIn(b"X-Frame-Sequence:", self.read_frame(second))
        second.close()
        self.assertFalse(self.camera.status()["running"])
        self.assertEqual(self.camera.stops, 1)

    def test_capture_holds_owner_if_preview_disconnects_and_keeps_still_size(self):
        stream = self.get_stream()
        self.read_frame(stream)
        self.camera.block_capture = True
        self.camera.allow_capture.clear()
        result = []

        def capture():
            client = self.app.test_client()
            result.append(
                client.post("/api/photo/capture", headers=ORIGIN, json={})
            )

        thread = threading.Thread(target=capture)
        thread.start()
        self.assertTrue(self.camera.capture_entered.wait(1.0))
        stream.close()
        self.assertTrue(self.camera.status()["running"])
        self.assertEqual(self.camera.status()["viewer_count"], 0)
        self.camera.allow_capture.set()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].status_code, 201)
        self.assertEqual((result[0].get_json()["width"], result[0].get_json()["height"]),
                         (1920, 1080))
        self.assertEqual(self.camera.starts, 1)
        self.assertEqual(self.camera.stops, 1)

    def test_stalled_camera_returns_bounded_actionable_errors(self):
        self.camera.stalled = True
        response = self.client.post(
            "/api/photo/capture", headers=ORIGIN, json={}
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn("Timed out", response.get_json()["error"])
        self.assertEqual(os.listdir(self.store.photo_dir), [])

        stream = self.get_stream()
        self.assertEqual(stream.status_code, 503)
        self.assertIn("Timed out", stream.get_json()["error"])
        stream.close()
        self.assertEqual(self.camera.starts, 2)
        self.assertEqual(self.camera.stops, 2)

    def test_capture_rejects_frames_that_stale_after_preview_starts(self):
        stream = self.get_stream()
        self.read_frame(stream)
        self.camera.stalled = True
        response = self.client.post(
            "/api/photo/capture", headers=ORIGIN, json={}
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn("Timed out waiting for a fresh full frame",
                      response.get_json()["error"])
        self.assertTrue(self.camera.status()["running"])
        self.assertGreater(self.camera.status()["latest_frame_age_s"], 0)
        stream.close()
        self.assertFalse(self.camera.status()["running"])

    def test_stream_does_not_block_status_or_stop(self):
        stream = self.get_stream()
        self.read_frame(stream)
        status = self.client.get("/api/status")
        self.assertEqual(status.status_code, 200)
        stop = self.client.post(
            "/api/command", headers=ORIGIN, json={"command": "STOP"}
        )
        self.assertEqual(stop.status_code, 202)
        self.assertEqual(self.link.port.out, [b"STOP\n"])
        self.assertTrue(self.camera.status()["running"])
        stream.close()
        self.assertFalse(self.camera.status()["running"])

    def test_live_preview_does_not_replace_selected_photo_or_candidate(self):
        travel = SimulatedTravelController(
            self.store,
            self.camera,
            clock=self.clock,
            duration_s=1000,
            pose_fn=lambda plant: {
                "x_mm": 1.0,
                "y_mm": 2.0,
                "heading_deg": 0.0,
                "source": "simulated",
                "valid": True,
            },
        )
        app = create_app(
            self.link,
            self.store,
            self.camera,
            vision_detector=FakeDetector(),
            travel=travel,
        )
        client = app.test_client()
        setup = client.post("/api/setup", headers=ORIGIN, json={})
        self.assertEqual(setup.status_code, 201)
        self.assertEqual(
            client.post("/api/setup/home", headers=ORIGIN).status_code, 200
        )
        captured = client.post(
            "/api/photo/capture", headers=ORIGIN, json={}
        )
        self.assertEqual(captured.status_code, 201)
        photo_id = captured.get_json()["photo_id"]
        detected = client.post(
            "/api/detect", headers=ORIGIN, json={"photo_id": photo_id}
        )
        self.assertEqual(detected.status_code, 200)
        candidate = detected.get_json()["kept"][0]
        saved_photo_path = self.store.photo_path(photo_id)
        with open(saved_photo_path, "rb") as photo_file:
            saved_bytes = photo_file.read()

        stream = client.get("/api/camera/stream", buffered=False)
        self.read_frame(stream)
        stream.close()
        self.assertEqual(self.camera.capture_calls, 1)
        self.assertEqual(self.store.current()["plants"], [])
        self.assertEqual(self.store.photo_path(photo_id), saved_photo_path)
        with open(saved_photo_path, "rb") as photo_file:
            self.assertEqual(photo_file.read(), saved_bytes)

        mapped = client.post(
            "/api/plants/map",
            headers=ORIGIN,
            json={
                "photo_id": photo_id,
                "candidate_id": candidate["candidate_id"],
                "name": "Preview plant",
            },
        )
        self.assertEqual(mapped.status_code, 201)
        plant = mapped.get_json()["plant"]
        self.assertEqual(plant["selected_photo_id"], photo_id)
        self.assertEqual(plant["box"], {
            "x": candidate["x"],
            "y": candidate["y"],
            "w": candidate["w"],
            "h": candidate["h"],
        })

    def test_preview_pipeline_is_bounded_and_aspect_preserving(self):
        default = GStreamerCsiCamera()
        # Same 4:3 ratio as the 3264x2464 still, at exactly 1/8 scale, so the
        # live view and the plant-capture canvas share one framing.
        self.assertEqual((default.preview_width, default.preview_height), (1224, 924))
        camera = GStreamerCsiCamera(
            preview_width=640, preview_height=480, preview_fps=5
        )
        self.assertEqual((camera.preview_width, camera.preview_height), (612, 462))
        narrower = GStreamerCsiCamera(
            preview_width=640, preview_height=359, preview_fps=5
        )
        self.assertEqual(
            (narrower.preview_width, narrower.preview_height), (408, 308)
        )
        command = camera._pipeline_command("C:\\camera-test")
        self.assertEqual(command.count("max-files=2"), 2)
        self.assertEqual(command.count("leaky=downstream"), 2)
        self.assertEqual(command.count("videorate"), 2)
        self.assertTrue(any("width=3264,height=2464,framerate=21/1" in value
                            for value in command))
        self.assertEqual(
            sum(1 for value in command if "framerate=5/1" in value), 2
        )
        self.assertNotIn("num-buffers=30", command)
        self.assertEqual(camera.width, 3264)
        self.assertEqual(camera.height, 2464)
        self.assertEqual(camera.fps, 21)


if __name__ == "__main__":
    unittest.main()
