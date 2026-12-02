"""Synthetic-only tests for read-only travel observations."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from collections import deque, namedtuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import create_app
from agriguard.camera import CameraError
from agriguard.link import ArduinoLink
from agriguard.store import SetupStore
from agriguard.travel_observation import (
    ObservationError,
    SelectedTargetAssociation,
    TravelObservationService,
    check_frame_freshness,
)
from agriguard.vision.service import DetectConfigStore, DetectionService


CameraFrame = namedtuple("CameraFrame", "sequence timestamp data width height")
ORIGIN = {"Origin": "http://localhost"}


def jpeg(width=1920, height=1080):
    return (
        b"\xff\xd8\xff\xc0\x00\x0b\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x01\x01\x11\x00\xff\xd9"
    )


def detection(x=0.4, y=0.2, w=0.1, h=0.3, conf=0.9, cls="strawberry"):
    return {
        "cls": cls,
        "conf": conf,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
    }


class FakeClock(object):
    def __init__(self, value=100.0):
        self.value = value
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.value

    def advance(self, amount):
        with self.lock:
            self.value += amount


class FakePort(object):
    def __init__(self):
        self.out = []

    def write(self, data):
        self.out.append(data)


class FakeStore(object):
    def __init__(self, photo_path):
        self.path = photo_path
        self.saved_photos = 0
        self.created_plants = 0

    def photo_path(self, photo_id):
        if photo_id != "photo_aaaaaaaaaaaa":
            raise ValueError("unknown photo")
        return self.path

    def save_photo(self, data, source):
        self.saved_photos += 1
        return {"photo_id": "unused"}

    def create_plant(self, photo_id, candidate):
        self.created_plants += 1


class FakeDetector(object):
    available = True
    name = "synthetic"

    def __init__(self, clock=None):
        self.clock = clock
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.lock = threading.Lock()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.advance_on_call = 0.0
        self.seen_paths = []
        self.boxes = [[768, 216, 960, 540]]

    def detect_file(self, path):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls += 1
            call_number = self.calls
            self.seen_paths.append(path)
        try:
            if self.block:
                self.entered.set()
                self.release.wait(3.0)
            with open(path, "rb") as stream:
                stream.read()
            if self.clock is not None and self.advance_on_call:
                self.clock.advance(self.advance_on_call)
                self.advance_on_call = 0.0
            return {
                "width": 1920,
                "height": 1080,
                "detections": [
                    {
                        "cls": "strawberry",
                        "conf": 0.9,
                        "box": list(box),
                    }
                    for box in self.boxes
                ],
            }
        finally:
            with self.lock:
                self.active -= 1


class FakeFrameCamera(object):
    name = "synthetic-shared-camera"

    def __init__(self, clock=None, manual=False):
        self.clock = clock or FakeClock()
        self.manual = manual
        self.condition = threading.Condition()
        self.sequence = 0
        self.next_token = 1
        self.consumers = {}
        self.frames = deque(maxlen=1)
        self.opens = 0
        self.closes = 0
        self.owner_starts = 0

    def _open(self, kind):
        with self.condition:
            if not self.consumers:
                self.owner_starts += 1
            token = self.next_token
            self.next_token += 1
            self.consumers[token] = kind
            self.opens += 1
            return token

    def open_preview(self):
        return self._open("preview")

    def close_preview(self, token):
        self._close(token)

    def open_full_frames(self):
        token = self._open("full")
        return token, self.sequence

    def add_frame(self, frame):
        with self.condition:
            self.frames.append(frame)
            self.condition.notify_all()

    def next_full_frame(self, token, after_sequence, timeout, cancel_event=None):
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise CameraError("Camera request was cancelled")
                if token not in self.consumers:
                    raise CameraError("Camera request was stopped")
                if self.frames:
                    return self.frames.popleft()
                if not self.manual:
                    self.sequence = max(self.sequence, after_sequence) + 1
                    if hasattr(self.clock, "advance"):
                        self.clock.advance(0.2)
                    return CameraFrame(
                        self.sequence,
                        self.clock(),
                        jpeg(),
                        1920,
                        1080,
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CameraError("Timed out waiting for synthetic frame")
                self.condition.wait(min(remaining, 0.05))

    def close_full_frames(self, token):
        self._close(token)

    def _close(self, token):
        with self.condition:
            if token in self.consumers:
                del self.consumers[token]
                self.closes += 1
            self.condition.notify_all()


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class AssociationTests(unittest.TestCase):
    def test_selected_reference_seeds_integer_track_id(self):
        association = SelectedTargetAssociation(detection())
        first = association.update([detection()])
        self.assertEqual(first["state"], "CONFIRMING")
        self.assertEqual(first["track_id"], 1)
        self.assertEqual(first["target"]["id"], "track-1")
        self.assertIs(first["target"]["confirmed"], False)
        second = association.update([detection()])
        self.assertEqual(second["state"], "CONFIRMED")
        self.assertEqual(second["target"]["track_id"], 1)

    def test_ambiguous_first_association_does_not_choose_best_confidence(self):
        association = SelectedTargetAssociation(
            detection(x=0.42, w=0.16, h=0.3)
        )
        result = association.update(
            [
                detection(x=0.40, w=0.12, conf=0.99),
                detection(x=0.48, w=0.12, conf=0.8),
            ]
        )
        self.assertEqual(result["state"], "AMBIGUOUS")
        self.assertIsNone(association.pinned_track_id)

    def test_pinned_track_does_not_switch_to_better_distant_detection(self):
        association = SelectedTargetAssociation(detection())
        association.update([detection()])
        associated = association.update(
            [detection(), detection(x=0.75, conf=1.0, w=0.2, h=0.3)]
        )
        self.assertEqual(associated["target"]["track_id"], 1)
        self.assertEqual(associated["target"]["id"], "track-1")

    def test_multiple_nearby_matches_are_ambiguous_not_a_switch(self):
        association = SelectedTargetAssociation(
            detection(x=0.42, w=0.16, h=0.3)
        )
        association.update([detection(x=0.44, w=0.12)])
        association.update([detection(x=0.44, w=0.12)])
        result = association.update(
            [
                detection(x=0.42, w=0.12, conf=0.99),
                detection(x=0.46, w=0.12, conf=0.8),
            ]
        )
        self.assertEqual(result["state"], "AMBIGUOUS")
        self.assertEqual(result["track_id"], 1)
        self.assertIsNone(result["target"])


class DetectionFrameTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.photo = os.path.join(self.directory, "still.jpg")
        with open(self.photo, "wb") as stream:
            stream.write(jpeg())
        self.store = FakeStore(self.photo)
        self.detector = FakeDetector()
        self.service = DetectionService(
            self.store,
            self.detector,
            DetectConfigStore(os.path.join(self.directory, "detect.json")),
        )

    def tearDown(self):
        shutil.rmtree(self.directory)

    def test_transient_frame_uses_temp_file_without_candidates_or_saved_photos(self):
        saved = self.service.detect("photo_aaaaaaaaaaaa")
        candidate_id = saved["kept"][0]["candidate_id"]
        before_candidates = self.service.find_candidate(
            "photo_aaaaaaaaaaaa", candidate_id
        )
        result = self.service.detect_frame(jpeg())
        path = self.detector.seen_paths[-1]
        self.assertEqual((result["width"], result["height"]), (1920, 1080))
        self.assertFalse(os.path.exists(path))
        self.assertEqual(result["kept"][0]["x"], 0.4)
        self.assertEqual(
            self.service.find_candidate("photo_aaaaaaaaaaaa", candidate_id),
            before_candidates,
        )
        self.assertEqual(self.store.saved_photos, 0)

    def test_still_and_observation_inference_are_serialized(self):
        self.detector.block = True
        first = threading.Thread(
            target=lambda: self.service.detect("photo_aaaaaaaaaaaa")
        )
        second = threading.Thread(
            target=lambda: self.service.detect_frame(jpeg())
        )
        first.start()
        self.assertTrue(self.detector.entered.wait(1.0))
        second.start()
        time.sleep(0.05)
        self.assertEqual(self.detector.max_active, 1)
        self.detector.release.set()
        first.join(1.0)
        second.join(1.0)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(self.detector.max_active, 1)


class FreshnessTests(unittest.TestCase):
    def test_invalid_and_stale_timestamps_are_rejected(self):
        frame = CameraFrame(1, 10.0, jpeg(), 1920, 1080)
        self.assertAlmostEqual(check_frame_freshness(frame, 10.2, 1.0), 0.2)
        with self.assertRaises(ObservationError):
            check_frame_freshness(frame, 12.0, 1.0)
        with self.assertRaises(ObservationError):
            check_frame_freshness(
                CameraFrame(True, 10.0, jpeg(), 1920, 1080), 10.1, 1.0
            )

    def test_frame_stale_after_inference_is_not_associated(self):
        clock = FakeClock()
        camera = FakeFrameCamera(clock, manual=True)
        camera.add_frame(CameraFrame(1, clock(), jpeg(), 1920, 1080))
        directory = tempfile.mkdtemp()
        photo = os.path.join(directory, "still.jpg")
        with open(photo, "wb") as stream:
            stream.write(jpeg())
        detector = FakeDetector(clock)
        detector.advance_on_call = 2.0
        service = DetectionService(
            FakeStore(photo),
            detector,
            DetectConfigStore(os.path.join(directory, "detect.json")),
        )
        observation = TravelObservationService(
            camera, service, lambda: {"blockers": []}, clock=clock
        )
        try:
            observation.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertTrue(
                wait_for(
                    lambda: observation.snapshot()["observation_state"] == "STALE"
                )
            )
            self.assertIsNone(observation.snapshot()["target"])
            self.assertEqual(observation.snapshot()["intent"], "STOP")
        finally:
            observation.abort()
            observation.close()
            shutil.rmtree(directory)

    def test_frame_timeout_is_reported_and_releases_camera_lease(self):
        directory = tempfile.mkdtemp()
        clock = FakeClock()
        camera = FakeFrameCamera(clock, manual=True)
        photo = os.path.join(directory, "still.jpg")
        with open(photo, "wb") as stream:
            stream.write(jpeg())
        detection_service = DetectionService(
            FakeStore(photo),
            FakeDetector(clock),
            DetectConfigStore(os.path.join(directory, "detect.json")),
        )
        service = TravelObservationService(
            camera, detection_service, lambda: {"blockers": []}, clock=clock
        )
        service.FIRST_FRAME_TIMEOUT_S = 0.05
        try:
            service.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertTrue(wait_for(lambda: service.snapshot()["state"] == "FAILED"))
            status = service.snapshot()
            self.assertIn("Timed out waiting", status["last_error"])
            self.assertEqual(camera.consumers, {})
        finally:
            service.close()
            shutil.rmtree(directory)


class ObservationServiceTests(unittest.TestCase):
    def make_service(self, directory, camera=None, detector=None, clock=None):
        clock = clock or FakeClock()
        camera = camera or FakeFrameCamera(clock)
        photo = os.path.join(directory, "still.jpg")
        with open(photo, "wb") as stream:
            stream.write(jpeg())
        detector = detector or FakeDetector(clock)
        detection_service = DetectionService(
            FakeStore(photo),
            detector,
            DetectConfigStore(os.path.join(directory, "detect.json")),
        )
        service = TravelObservationService(
            camera,
            detection_service,
            lambda: {
                "blockers": [
                    "serial_link",
                    "firmware",
                    "encoders",
                    "arm_telemetry_stale",
                ]
            },
            clock=clock,
        )
        return service, camera, detector, detection_service

    def test_unknown_path_policy_keeps_stop_and_never_claims_arrival(self):
        directory = tempfile.mkdtemp()
        service, camera, detector, detection_service = self.make_service(directory)
        try:
            service.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertTrue(
                wait_for(
                    lambda: service.snapshot()["observation_state"] == "CONFIRMED"
                )
            )
            status = service.snapshot()
            self.assertEqual(status["mode"], "LIVE_OBSERVATION_ONLY")
            self.assertFalse(status["hardware_execution"])
            self.assertFalse(status["controller_evaluated"])
            self.assertEqual(status["controller_state"], "NOT_EVALUATED")
            self.assertIsNone(status["path_clear"])
            self.assertFalse(status["arrival_verified"])
            self.assertEqual(status["intent"], "STOP")
            self.assertIn(
                "BLOCKED_UNCALIBRATED_PATH_POLICY", status["policy_blockers"]
            )
            self.assertEqual(status["track_id"], 1)
        finally:
            service.close()
            shutil.rmtree(directory)

    def test_abort_during_inference_releases_lease_and_rejects_late_result(self):
        directory = tempfile.mkdtemp()
        detector = FakeDetector()
        detector.block = True
        service, camera, detector, _ = self.make_service(
            directory, detector=detector
        )
        try:
            service.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertTrue(detector.entered.wait(1.0))
            aborted = service.abort()
            self.assertEqual(aborted["state"], "ABORTED")
            self.assertTrue(aborted["stop_requested"])
            self.assertEqual(camera.consumers, {})
            with self.assertRaises(ObservationError) as busy:
                service.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertEqual(busy.exception.status, 409)

            detector.release.set()
            self.assertTrue(wait_for(lambda: not service._worker.is_alive()))
            status = service.snapshot()
            self.assertEqual(status["state"], "ABORTED")
            self.assertIsNone(status["frame_sequence"])
            replacement = service.start(
                "photo_aaaaaaaaaaaa", "cand_test", detection()
            )
            self.assertEqual(replacement["state"], "RUNNING")
            self.assertTrue(
                wait_for(
                    lambda: service.snapshot()["observation_state"] == "CONFIRMED"
                )
            )
            self.assertEqual(service.snapshot()["track_id"], 1)
        finally:
            detector.release.set()
            service.close()
            shutil.rmtree(directory)

    def test_preview_lease_and_selection_state_survive_observation(self):
        directory = tempfile.mkdtemp()
        service, camera, detector, detection_service = self.make_service(directory)
        preview = camera.open_preview()
        original = detection_service.detect("photo_aaaaaaaaaaaa")
        candidate_id = original["kept"][0]["candidate_id"]
        candidate = detection_service.find_candidate(
            "photo_aaaaaaaaaaaa", candidate_id
        )
        try:
            service.start("photo_aaaaaaaaaaaa", "cand_test", detection())
            self.assertTrue(
                wait_for(
                    lambda: service.snapshot()["observation_state"] == "CONFIRMED"
                )
            )
            self.assertEqual(camera.owner_starts, 1)
            self.assertEqual(camera.frames.maxlen, 1)
            service.abort()
            self.assertIn(preview, camera.consumers)
            self.assertEqual(
                detection_service.find_candidate(
                    "photo_aaaaaaaaaaaa", candidate_id
                ),
                candidate,
            )
            self.assertEqual(camera.consumers[preview], "preview")
        finally:
            camera.close_preview(preview)
            service.close()
            shutil.rmtree(directory)


class ObservationApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.store = SetupStore(self.directory)
        self.photo = self.store.save_photo(jpeg(), "synthetic")
        self.clock = FakeClock()
        self.link = ArduinoLink("FAKE", clock=self.clock)
        self.link.port = FakePort()
        self.detector = FakeDetector()
        self.camera = FakeFrameCamera(time.monotonic)
        self.app = create_app(
            self.link,
            self.store,
            self.camera,
            vision_detector=self.detector,
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.extensions["agriguard_travel_observation"].close()
        shutil.rmtree(self.directory)

    def post(self, url, body):
        return self.client.post(url, headers=ORIGIN, json=body)

    def test_start_requires_server_issued_candidate_and_rejects_browser_box(self):
        extra = self.post(
            "/api/travel/dryrun/start",
            {
                "photo_id": self.photo["photo_id"],
                "candidate_id": "cand_forged",
                "box": detection(),
            },
        )
        self.assertEqual(extra.status_code, 400)
        unknown = self.post(
            "/api/travel/dryrun/start",
            {
                "photo_id": self.photo["photo_id"],
                "candidate_id": "cand_forged",
            },
        )
        self.assertEqual(unknown.status_code, 400)
        self.assertEqual(self.camera.opens, 0)

    def test_observation_api_does_not_save_photos_create_plants_or_write_serial(self):
        detected = self.post(
            "/api/detect", {"photo_id": self.photo["photo_id"]}
        )
        self.assertEqual(detected.status_code, 200)
        candidate_id = detected.get_json()["kept"][0]["candidate_id"]
        photos_before = sorted(os.listdir(self.store.photo_dir))
        start = self.post(
            "/api/travel/dryrun/start",
            {
                "photo_id": self.photo["photo_id"],
                "candidate_id": candidate_id,
            },
        )
        self.assertEqual(start.status_code, 202)
        confirmed = wait_for(
            lambda: self.client.get(
                "/api/travel/dryrun/status"
            ).get_json()["observation_state"]
            == "CONFIRMED"
        )
        status = self.client.get("/api/travel/dryrun/status").get_json()
        self.assertTrue(confirmed, status)
        self.assertEqual(status["intent"], "STOP")
        self.assertFalse(status["controller_evaluated"])
        self.assertIn("firmware", status["readiness_blockers"])
        self.assertIn("arm_telemetry_stale", status["readiness_blockers"])
        self.assertEqual(sorted(os.listdir(self.store.photo_dir)), photos_before)
        self.assertEqual(self.store.list_setups(), [])
        self.assertEqual(self.link.port.out, [])
        self.post("/api/travel/dryrun/abort", {})

    def test_detached_arm_starts_observation_and_associates_but_never_evaluates_controller(self):
        self.link.handle_line("READY,AGRIGUARD_SETUP,1")
        self.link.handle_line("CAPS,ARM=1")
        self.link.handle_line("ENC,10,-10,10,-10")
        self.link.handle_line("ARMSTATE,DETACHED")
        self.link.handle_line("ARMPOS,41,100,65,90,85")

        detected = self.post("/api/detect", {"photo_id": self.photo["photo_id"]})
        self.assertEqual(detected.status_code, 200)
        candidate_id = detected.get_json()["kept"][0]["candidate_id"]

        start = self.post(
            "/api/travel/dryrun/start",
            {
                "photo_id": self.photo["photo_id"],
                "candidate_id": candidate_id,
            },
        )
        self.assertEqual(start.status_code, 202)
        confirmed = wait_for(
            lambda: self.client.get("/api/travel/dryrun/status").get_json()["observation_state"]
            == "CONFIRMED"
        )
        status = self.client.get("/api/travel/dryrun/status").get_json()
        self.assertTrue(confirmed, status)
        self.assertGreater(self.detector.calls, 0)
        self.assertGreater(self.camera.opens, 0)
        self.assertIsNotNone(status["frame_sequence"])
        self.assertIsNotNone(status["target"])
        self.assertIn("arm_not_in_travel_pose", status["readiness_blockers"])
        self.assertEqual(status["intent"], "STOP")
        self.assertFalse(status["controller_evaluated"])
        self.assertEqual(status["controller_state"], "NOT_EVALUATED")
        self.assertEqual(self.link.port.out, [])
        self.post("/api/travel/dryrun/abort", {})


class ArmFreshnessTests(unittest.TestCase):
    def test_arm_telemetry_freshness_tracks_latest_arm_line(self):
        clock = FakeClock()
        link = ArduinoLink("FAKE", clock=clock)
        link.handle_line("ARMSTATE,INITIALIZED")
        link.handle_line("ARMPOS,41,100,65,90,85")
        self.assertTrue(link.snapshot()["arm_fresh"])
        self.assertEqual(link.snapshot()["arm_age_s"], 0.0)
        clock.advance(link.ARM_FRESH_S + 0.1)
        self.assertFalse(link.snapshot()["arm_fresh"])


if __name__ == "__main__":
    unittest.main()
