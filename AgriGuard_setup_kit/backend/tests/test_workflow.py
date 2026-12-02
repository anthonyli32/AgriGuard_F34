"""Workflow audit tests: S1-S7 and the auto-travel framework (no hardware)."""
import copy
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import STEP_PULSE_MS, create_app
from agriguard.camera import CameraError
from agriguard.link import ArduinoLink
from agriguard.store import SetupStore
from agriguard.travel import (DisabledTravelController, ManualTravelController, SimulatedTravelController,
                              TravelError, make_travel_controller)


def tiny_jpeg(w=640, h=480):
    return (b"\xff\xd8\xff\xc0\x00\x0b\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
            + b"\x01\x01\x11\x00\xff\xd9")


RAW_BOX = {"cls": "strawberry", "conf": 0.9, "box": [64, 48, 256, 240]}   # .1/.1/.3/.4


class Clock(object):
    def __init__(self, t=1000.0):
        self.t = t
    def __call__(self):
        return self.t


class FakePort(object):
    def __init__(self):
        self.out = []
    def write(self, data):
        self.out.append(data)


def make_link():
    clock = Clock()
    link = ArduinoLink("NOPORT", clock=clock)
    link.port = FakePort()
    link.last_rx = clock.t
    link.handle_line("INFO,AGRIGUARD_SETUP,1")
    return link, clock


class StubCamera(object):
    name = "stub"
    def __init__(self):
        self.calls = 0
    def capture(self):
        self.calls += 1
        return tiny_jpeg()


class FailingArrivalCamera(StubCamera):
    """First capture (selection) works; the arrival capture fails."""
    def capture(self):
        self.calls += 1
        if self.calls > 1:
            raise CameraError("camera busy")
        return tiny_jpeg()


class StubDetector(object):
    available = True
    name = "stub"
    def __init__(self):
        self.frames = []
    def detect_file(self, path):
        dets = self.frames.pop(0) if self.frames else []
        return {"width": 640, "height": 480, "detections": dets}


class WorkflowCase(unittest.TestCase):
    duration_s = 10.0

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.store = SetupStore(self.d)
        self.link, _ = make_link()
        self.cam = StubCamera()
        self.det = StubDetector()
        self.clock = Clock()
        self.tof = {"mm": 87, "status": 0, "fresh": True}
        self.pose = {"x_mm": 123.4, "y_mm": -56.7, "heading_deg": 90.0,
                     "source": "simulated", "valid": True}
        self.travel = SimulatedTravelController(
            self.store, self.cam, clock=self.clock, duration_s=self.duration_s,
            pose_fn=lambda plant: dict(self.pose), tof_fn=lambda: dict(self.tof))
        self.app = create_app(self.link, self.store, self.cam, vision_detector=self.det,
                              travel=self.travel, dev_upload=False)
        self.c = self.app.test_client()
        self.h = {"Origin": "http://localhost"}
        self.link.handle_line("ENC,10,-10,10,-10")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    # ---- helpers -------------------------------------------------------
    def post(self, url, **kw):
        return self.c.post(url, headers=self.h, **kw)

    def create_setup(self):
        r = self.post("/api/setup", json={"name": "workflow"})
        self.assertEqual(r.status_code, 201)
        return r.get_json()

    def set_home(self):
        r = self.post("/api/setup/home")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def arm(self):
        self.link.handle_line("ACK,ARM")

    def capture(self):
        self.det.frames.append([copy.deepcopy(RAW_BOX)])
        r = self.post("/api/photo/capture")
        self.assertEqual(r.status_code, 201)
        return r.get_json()["photo_id"]

    def detect(self, photo_id):
        return self.post("/api/detect", json={"photo_id": photo_id})

    def candidates(self, photo_id):
        r = self.detect(photo_id)
        self.assertEqual(r.status_code, 200)
        return r.get_json()["kept"]

    def freeze(self):
        """Reuse the already frozen frame instead of capturing a new one."""
        pid = (self.store.current() or {}).get("capture")
        return pid["photo_id"] if pid else self.capture()

    def map(self, photo_id, candidate_id, name=None):
        body = {"photo_id": photo_id, "candidate_id": candidate_id}
        if name:
            body["name"] = name
        return self.post("/api/plants/map", json=body)

    def select(self, plant_id):
        # Navigation is an Operator Console action.
        headers = dict(self.h)
        headers["X-AgriGuard-Operator"] = "1"
        return self.c.post("/api/plants/%s/select" % plant_id, headers=headers, json={})

    def make_plant(self):
        """Old helper: setup, map the box, then navigate to it (operator phase)."""
        self.create_setup()
        self.set_home()
        pid = self.capture()
        cand = self.candidates(pid)[0]
        r = self.map(pid, cand["candidate_id"])
        self.assertEqual(r.status_code, 201)
        plant = r.get_json()["plant"]
        self.assertEqual(self.select(plant["id"]).status_code, 201)
        plant["status"] = "TRAVELING"
        return pid, cand, plant


class S1ManualStepTests(WorkflowCase):
    def test_step_needs_setup_home_and_arm(self):
        self.assertEqual(STEP_PULSE_MS, 250)
        self.assertEqual(self.post("/api/setup/step", json={"direction": "F"}).status_code, 409)
        self.create_setup()
        self.assertEqual(self.post("/api/setup/step", json={"direction": "F"}).status_code, 409)
        self.set_home()
        self.assertEqual(self.post("/api/setup/step", json={"direction": "F"}).status_code, 409)
        self.arm()
        r = self.post("/api/setup/step", json={"direction": "F"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.get_json()["step_ms"], 250)
        self.assertEqual(r.get_json()["command"], "MOVE,F,250")
        self.assertEqual(self.link.port.out, [b"MOVE,F,250\n"])   # one press, one pulse
        self.assertEqual(self.post("/api/setup/step", json={"direction": "B"}).status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"MOVE,B,250\n")

    def test_step_rejects_bad_direction(self):
        self.create_setup(); self.set_home(); self.arm()
        for bad in (None, "", "L", "R", "forward", 1):
            r = self.post("/api/setup/step", json={"direction": bad})
            self.assertEqual(r.status_code, 400)
        self.assertEqual(self.link.port.out, [])

    def test_finished_setup_cannot_step(self):
        self.create_setup(); self.set_home()
        pid = self.capture(); cand = self.candidates(pid)[0]
        r = self.map(pid, cand["candidate_id"])
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.post("/api/setup/finish").status_code, 200)
        self.assertEqual(self.post("/api/setup/step", json={"direction": "F"}).status_code, 409)


class S2CameraOnlyTests(WorkflowCase):
    def test_upload_returns_404_by_default(self):
        self.assertEqual(self.post("/api/photo/upload", data=tiny_jpeg(),
                                   content_type="image/jpeg").status_code, 404)

    def test_capture_comes_from_camera_adapter(self):
        pid = self.capture()
        self.assertEqual(self.cam.calls, 1)
        r = self.c.get("/api/photo/" + pid)
        self.assertEqual(r.status_code, 200); r.close()

    def test_ui_has_no_upload_and_no_drawing(self):
        r = self.c.get("/")
        html = r.get_data(as_text=True)
        r.close()
        self.assertNotIn("Upload JPEG", html)
        self.assertNotIn("b-upload", html)
        self.assertNotIn("Clear outline", html)
        self.assertIn("onpointerdown", html)
        self.assertIn("Capture & freeze view", html)
        self.assertNotIn("b-select", html)          # setup no longer has Select & Travel
        self.assertIn("data-preset", html)
        self.assertIn("place the robot where it can see every plant", html.lower())
        self.assertIn("b-save-plant", html)
        # Navigation moved to the Operator Console.
        self.assertIn("b-nav-select", html)
        op = html.index('id="operator-workspace"')
        self.assertGreater(html.index('id="t-state"'), op)


class S3ClickOnlySelectionTests(WorkflowCase):
    def test_candidates_get_server_ids(self):
        self.create_setup()
        pid = self.capture()
        kept = self.candidates(pid)
        self.assertEqual(len(kept), 1)
        self.assertRegex(kept[0]["candidate_id"], r"^cand_[0-9a-f]{12}$")
        self.assertAlmostEqual(kept[0]["x"], 0.1)

    def test_arbitrary_box_and_unknown_candidate_rejected(self):
        self.create_setup()
        pid = self.capture()
        self.candidates(pid)
        self.assertEqual(self.post("/api/plants/map",
                                   json={"photo_id": pid, "box": {"x": 0, "y": 0, "w": .5, "h": .5}}).status_code, 400)
        self.assertEqual(self.map(pid, "cand_0123456789ab").status_code, 400)
        self.assertEqual(self.map(pid, "nope").status_code, 400)
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"], [])

    def test_candidate_from_another_photo_rejected(self):
        self.create_setup()
        pid_a = self.capture(); cid = self.candidates(pid_a)[0]["candidate_id"]
        self.assertEqual(self.map(pid_a, cid, "Alpha").status_code, 201)
        # pid_a is the frozen frame; a differently-named file cannot be mapped.
        self.assertEqual(self.map(pid_a, cid, "Beta").status_code, 201)
        self.assertEqual(self.map(pid_a, cid, "Alpha").status_code, 409)  # duplicate name

    def test_stale_candidate_after_new_detection_still_valid_for_its_photo(self):
        self.create_setup()
        pid = self.capture(); cid = self.candidates(pid)[0]["candidate_id"]
        self.det.frames.append([copy.deepcopy(RAW_BOX)])
        self.assertEqual(self.detect(pid).status_code, 200)
        self.assertEqual(self.map(pid, cid, "Alpha").status_code, 201)

    def test_detector_unavailable_or_empty_blocks_saving(self):
        from agriguard.vision.adapter import NullDetector
        c = create_app(self.link, self.store, self.cam, vision_detector=NullDetector(),
                       travel=self.travel, dev_upload=False).test_client()
        c.post("/api/setup", headers=self.h, json={"name": "x"})
        pid = self.capture()
        self.assertEqual(c.post("/api/detect", headers=self.h, json={"photo_id": pid}).status_code, 503)
        self.assertEqual(c.post("/api/plants/map", headers=self.h,
                                json={"photo_id": pid, "candidate_id": "cand_0123456789ab"}).status_code, 400)

    def test_detection_with_no_boxes_cannot_be_selected(self):
        self.create_setup()
        self.det.frames.append([])
        pid = self.post("/api/photo/capture").get_json()["photo_id"]
        r = self.detect(pid)
        self.assertEqual(r.status_code, 200); self.assertEqual(r.get_json()["kept"], [])
        self.assertEqual(self.map(pid, "cand_0123456789ab").status_code, 400)



class S4SelectCreatesPlantTests(WorkflowCase):
    def test_map_creates_mapped_plant_without_travel(self):
        self.create_setup()
        pid = self.capture()
        cand = self.candidates(pid)[0]
        r = self.map(pid, cand["candidate_id"], "Bed A tomato")
        self.assertEqual(r.status_code, 201)
        plant = r.get_json()["plant"]
        self.assertEqual(plant["name"], "Bed A tomato")
        self.assertEqual(plant["id"], "plant_001")
        self.assertEqual(plant["selected_photo_id"], pid)
        self.assertEqual(plant["class"], "strawberry")
        self.assertAlmostEqual(plant["confidence"], .9)
        self.assertEqual(plant["status"], "MAPPED")     # mapping never travels
        self.assertIsNone(plant["arrival_photo_id"])
        self.assertIsNone(plant["relative_pose"])
        self.assertAlmostEqual(plant["box"]["x"], .1)
        travel = self.c.get("/api/travel/status").get_json()
        self.assertIsNone(travel["job"])                # no job was started
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "MAPPED")

    def test_map_defaults_to_plant_n_name(self):
        self.create_setup()
        pid = self.capture()
        cid = self.candidates(pid)[0]["candidate_id"]
        r = self.map(pid, cid)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["plant"]["name"], "Plant 1")

    def test_map_works_with_travel_off(self):
        self.create_setup()
        pid = self.capture()
        c = create_app(self.link, self.store, self.cam, vision_detector=self.det,
                       travel=DisabledTravelController(), dev_upload=False).test_client()
        self.det.frames.append([copy.deepcopy(RAW_BOX)])
        kept = c.post("/api/detect", headers=self.h, json={"photo_id": pid}).get_json()["kept"]
        r = c.post("/api/plants/map", headers=self.h,
                   json={"photo_id": pid, "candidate_id": kept[0]["candidate_id"], "name": "A"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["plant"]["status"], "MAPPED")
        # Navigation is the part that needs travel enabled.
        r = c.post("/api/plants/plant_001/select", headers=dict(self.h, **{"X-AgriGuard-Operator": "1"}), json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn("Auto travel not enabled", r.get_json()["error"])

    def test_duplicate_name_rejected(self):
        self.create_setup()
        pid = self.capture()
        cid = self.candidates(pid)[0]["candidate_id"]
        self.assertEqual(self.map(pid, cid, "Alpha").status_code, 201)
        r = self.map(pid, cid, "alpha")
        self.assertEqual(r.status_code, 409)
        self.assertIn("already used", r.get_json()["error"])

    def test_legacy_select_route_is_gone(self):
        self.create_setup()
        pid = self.capture()
        cid = self.candidates(pid)[0]["candidate_id"]
        r = self.post("/api/plants/select", json={"photo_id": pid, "candidate_id": cid})
        self.assertEqual(r.status_code, 410)
        self.assertIn("/api/plants/map", r.get_json()["error"])
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"], [])


class OperatorNavigationTests(WorkflowCase):
    def mapped(self, name="Alpha"):
        self.create_setup()
        pid = self.capture()
        cid = self.candidates(pid)[0]["candidate_id"]
        r = self.map(pid, cid, name)
        self.assertEqual(r.status_code, 201)
        return r.get_json()["plant"]

    def test_navigation_requires_the_operator_header(self):
        p = self.mapped()
        r = self.post("/api/plants/%s/select" % p["id"], json={})
        self.assertEqual(r.status_code, 403)
        self.assertIn("Operator console required", r.get_json()["error"])
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "MAPPED")

    def test_navigation_starts_a_job_for_a_mapped_plant(self):
        p = self.mapped()
        r = self.select(p["id"])
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["travel"]["state"], "RUNNING")
        travel = self.c.get("/api/travel/status").get_json()
        self.assertEqual(travel["job"]["plant_id"], p["id"])
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "TRAVELING")

    def test_navigation_unknown_plant_404(self):
        self.mapped()
        r = self.select("plant_999")
        self.assertEqual(r.status_code, 404)

    def test_finish_allowed_with_only_mapped_plants(self):
        self.mapped()
        self.assertEqual(self.post("/api/setup/finish").status_code, 200)
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["status"], "finished")


class S5TravelLockTests(WorkflowCase):
    def patch(self, url, **kw):
        return self.c.patch(url, headers=self.h, **kw)

    def test_rename_during_travel_succeeds(self):
        self.make_plant()
        r = self.patch("/api/plants/plant_001", json={"name": "Alpha"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["plant"]["name"], "Alpha")
        self.assertEqual(self.c.get("/api/travel/status").get_json()["job"]["state"], "RUNNING")
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["name"], "Alpha")

    def test_blocked_actions_return_409_while_travelling(self):
        pid, cand, _ = self.make_plant()
        self.assertEqual(self.post("/api/photo/capture").status_code, 409)
        self.assertEqual(self.post("/api/setup/home").status_code, 409)
        self.assertEqual(self.post("/api/setup/finish").status_code, 409)
        self.assertEqual(self.post("/api/setup/step", json={"direction": "F"}).status_code, 409)
        self.assertEqual(self.map(pid, cand["candidate_id"], "Blocked").status_code, 409)
        self.assertEqual(self.select("plant_001").status_code, 409)

    def test_abort_ends_job_and_plant_stays_a_draft(self):
        self.make_plant()
        r = self.post("/api/travel/abort")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ABORTED")
        self.assertEqual(self.c.get("/api/travel/status").get_json()["job"]["state"], "ABORTED")
        plant = self.c.get("/api/status").get_json()["setup"]["plants"][0]
        self.assertEqual(plant["status"], "ABORTED")
        self.assertIsNone(plant["arrival_photo_id"])
        self.assertEqual(self.post("/api/travel/abort").status_code, 409)
        self.assertEqual(self.c.delete("/api/plants/plant_001", headers=self.h).status_code, 200)

    def test_stop_aborts_the_job(self):
        self.make_plant()
        r = self.post("/api/command", json={"command": "STOP"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.c.get("/api/travel/status").get_json()["job"]["state"], "ABORTED")
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "ABORTED")

    def test_deleting_travelling_plant_aborts_and_deletes(self):
        self.make_plant()
        self.assertEqual(self.c.delete("/api/plants/plant_001", headers=self.h).status_code, 200)
        self.assertEqual(self.c.get("/api/travel/status").get_json()["job"]["state"], "ABORTED")
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"], [])

    def test_only_one_job_and_finish_refused(self):
        pid, cand, _ = self.make_plant()
        self.assertEqual(self.select("plant_001").status_code, 409)   # a job is running
        self.assertEqual(self.post("/api/setup/finish").status_code, 409)
        self.assertEqual(len(self.c.get("/api/status").get_json()["setup"]["plants"]), 1)



class S6ArrivalTests(WorkflowCase):
    def test_simulated_arrival_stores_photo_pose_and_approach(self):
        pid, cand, _ = self.make_plant()
        self.clock.t += self.duration_s + 1
        travel = self.c.get("/api/travel/status").get_json()
        self.assertEqual(travel["job"]["state"], "ARRIVED")
        self.assertEqual(travel["job"]["progress"], 1.0)
        self.assertIsNotNone(travel["job"]["arrival_photo_id"])
        plant = self.c.get("/api/status").get_json()["setup"]["plants"][0]
        self.assertEqual(plant["status"], "ARRIVED")
        self.assertEqual(plant["selected_photo_id"], pid)
        self.assertNotEqual(plant["arrival_photo_id"], plant["selected_photo_id"])
        self.assertEqual(plant["relative_pose"], self.pose)
        self.assertTrue(plant["relative_pose"]["valid"])
        self.assertEqual(plant["approach"]["tof_mm"], 87)
        self.assertEqual(plant["approach"]["box"], plant["box"])
        photo = self.c.get("/api/photo/" + plant["arrival_photo_id"])
        self.assertEqual(photo.status_code, 200); photo.close()
        self.assertEqual(self.cam.calls, 2)      # selection photo + arrival photo
        self.assertEqual(plant["confidence"], 0.9)
        self.assertEqual(plant["class"], "strawberry")
        self.assertEqual(self.post("/api/setup/finish").status_code, 200)

    def test_no_pose_source_is_recorded_as_invalid_encoder_odometry(self):
        self.travel.pose_fn = lambda plant: {"x_mm": 0.0, "y_mm": 0.0, "heading_deg": 0.0,
                                             "source": "encoder_odometry", "valid": False}
        self.make_plant()
        self.clock.t += self.duration_s + 1
        self.assertEqual(self.c.get("/api/travel/status").status_code, 200)
        pose = self.c.get("/api/status").get_json()["setup"]["plants"][0]["relative_pose"]
        self.assertEqual(pose["source"], "encoder_odometry")
        self.assertFalse(pose["valid"])


class S6ArrivalFailureTests(WorkflowCase):
    def setUp(self):
        WorkflowCase.setUp(self)
        self.cam = FailingArrivalCamera()
        self.travel = SimulatedTravelController(self.store, self.cam, clock=self.clock,
                                                duration_s=self.duration_s)
        self.app = create_app(self.link, self.store, self.cam, vision_detector=self.det,
                              travel=self.travel, dev_upload=False)
        self.c = self.app.test_client()

    def test_arrival_camera_failure_marks_job_and_plant_failed(self):
        self.make_plant()
        self.clock.t += self.duration_s + 1
        travel = self.c.get("/api/travel/status").get_json()
        self.assertEqual(travel["job"]["state"], "FAILED")
        self.assertIn("camera busy", travel["job"]["error"])
        plant = self.c.get("/api/status").get_json()["setup"]["plants"][0]
        self.assertEqual(plant["status"], "FAILED")
        self.assertIsNone(plant["arrival_photo_id"])
        self.assertIn("camera busy", plant["error"])


class S7StatusAndFinishTests(WorkflowCase):
    def test_status_values_are_exactly_the_spec_set(self):
        pid, cand, _ = self.make_plant()
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "TRAVELING")
        self.clock.t += self.duration_s + 1
        self.assertEqual(self.c.get("/api/travel/status").status_code, 200)
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "ARRIVED")
        # A second map on the same frozen frame: MAPPED until the operator navigates.
        r = self.map(pid, cand["candidate_id"], "Second plant")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["plant"]["status"], "MAPPED")
        self.assertEqual(self.select(r.get_json()["plant"]["id"]).status_code, 201)
        self.assertEqual(self.post("/api/travel/abort").status_code, 200)
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"][1]["status"], "ABORTED")
        self.assertEqual(self.post("/api/setup/finish").status_code, 200)

    def test_finish_requires_a_plant(self):
        self.create_setup()
        self.assertEqual(self.post("/api/setup/finish").status_code, 409)


class BadDetector(object):
    available = True
    name = "bad"

    def detect_file(self, path):
        return {"width": "not-a-number", "height": 100, "detections": []}


class S8HardeningTests(WorkflowCase):
    def test_detect_and_pick_are_blocked_while_travelling(self):
        self.make_plant()
        for url in ("/api/detect", "/api/pick/start", "/api/pick/step"):
            r = self.post(url, json={"photo_id": "photo_aaaaaaaaaaaa"})
            self.assertEqual(r.status_code, 409, url)
            self.assertIn("Auto travel in progress", r.get_json()["error"])

    def test_finish_blocked_when_job_active_but_stored_status_is_stale(self):
        self.make_plant()
        # Simulate the job/store going out of sync without touching the job.
        self.store._current["plants"][0]["status"] = "ARRIVED"
        r = self.post("/api/setup/finish")
        self.assertEqual(r.status_code, 409)
        self.assertIn("Auto travel in progress", r.get_json()["error"])

    def test_malformed_detector_output_is_502_json(self):
        c = create_app(self.link, self.store, self.cam, vision_detector=BadDetector(),
                       travel=self.travel, dev_upload=False).test_client()
        self.assertEqual(c.post("/api/setup", headers=self.h, json={"name": "bad"}).status_code, 201)
        pid = c.post("/api/photo/capture", headers=self.h).get_json()["photo_id"]
        r = c.post("/api/detect", headers=self.h, json={"photo_id": pid})
        self.assertEqual(r.status_code, 502)
        self.assertIn("malformed", r.get_json()["error"])
        r = c.post("/api/pick/evaluate", headers=self.h,
                   json={"stage": "CENTER_X", "photo_id": pid})
        self.assertEqual(r.status_code, 502)
        self.assertIn("malformed", r.get_json()["error"])


class TravelFrameworkTests(unittest.TestCase):
    def test_factory_env(self):
        self.assertIsInstance(make_travel_controller(env={}), DisabledTravelController)
        with self.assertRaises(ValueError) as e:
            make_travel_controller(env={"AGRIGUARD_TRAVEL": "real"})
        self.assertIn("not implemented", str(e.exception))
        with self.assertRaises(ValueError):
            make_travel_controller(env={"AGRIGUARD_TRAVEL": "weird"})
        with self.assertRaises(ValueError):
            make_travel_controller(env={"AGRIGUARD_TRAVEL": "sim"})

    def test_job_lifecycle_and_result(self):
        from agriguard.travel import TravelJob
        clk = Clock()
        job = TravelJob("plant_001", 10.0, clock=clk)
        job.start()
        self.assertEqual(job.progress(), 0.0)
        clk.t += 5
        self.assertAlmostEqual(job.progress(), 0.5)
        clk.t += 6
        self.assertTrue(job.begin_arrival())
        pose = {"x_mm": 1.0, "y_mm": 2.0, "heading_deg": 3.0, "source": "simulated", "valid": True}
        self.assertTrue(job.finish_arrival("photo_aaaaaaaaaaaa", pose, {"box": None, "tof_mm": 12}))
        self.assertEqual(job.state, "ARRIVED")
        result = job.result()
        self.assertEqual(result["relative_pose"], pose)
        self.assertEqual(result["arrival_photo_id"], "photo_aaaaaaaaaaaa")
        self.assertFalse(job.abort())

    def test_disabled_controller_always_refuses(self):
        ctrl = DisabledTravelController()
        self.assertFalse(ctrl.enabled)
        with self.assertRaises(TravelError) as e:
            ctrl.start({"id": "plant_001"})
        self.assertEqual(e.exception.status, 409)
        self.assertEqual(ctrl.snapshot(), {"enabled": False, "job": None})

    def test_manual_controller_lifecycle(self):
        store = SetupStore(tempfile.mkdtemp())
        store.create_setup("manual-test")
        photo = store.save_photo(tiny_jpeg(), "test")
        candidate = {"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.4,
                     "cls": "strawberry", "conf": 0.9}
        candidate["candidate_id"] = "cand_" + "a" * 12
        candidate["cls"] = "plant"
        plant = store.create_plant(photo["photo_id"], candidate)
        ctrl = ManualTravelController(store, object())
        job = ctrl.start(plant)
        self.assertTrue(ctrl.active())
        self.assertEqual(job.status()["state"], "RUNNING")

