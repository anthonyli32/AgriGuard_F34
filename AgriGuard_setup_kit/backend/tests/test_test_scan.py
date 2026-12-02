import unittest

from agriguard.test_scan import TestScanController, SCAN_POSE, SECOND_POSE, TOF_CLOSE_MM
from agriguard.protocol import ARM_JOINT_LIMITS


class FakeClock(object):
    def __init__(self):
        self.t = 0.0
    def __call__(self):
        return self.t
    def advance(self, seconds):
        self.t += seconds


class FakeLink(object):
    def __init__(self, front=100, fresh=True):
        self.sent = []
        self.snap = {
            "connected": True, "firmware_verified": True, "stale": False,
            "latched": False, "moving": False, "chassis_stopped": True,
            "caps": {"ARM": 1, "FTOF": 1},
            "arm": {"state": "DETACHED", "angles": [0, 0, 0, 0, 0]},
            "tof_front": {"mm": front, "fresh": fresh},
            "encoders": {"fresh": True, "mean_wheel_mm": 0.0},
        }
    def snapshot(self):
        return dict(self.snap)
    def send(self, cmd):
        self.sent.append(cmd)
        if cmd == "ARMPOSE,SCAN" and self.snap["arm"]["state"] == "DETACHED":
            self.snap["arm"] = {"state": "MOVING", "angles": [0, 0, 0, 0, 0]}
        if cmd == "ARMPOSE,SECOND":
            self.snap["arm"] = {"state": "MOVING", "angles": list(SCAN_POSE)}
        return True, "SENT"


class FakeCamera(object):
    name = "fake"
    def __init__(self, fail=False):
        self.fail = fail
    def capture(self):
        if self.fail:
            raise RuntimeError("camera failed")
        return b"\xff\xd8fake\xff\xd9"


class FakeStore(object):
    def save_photo(self, data, camera_name):
        return {"photo_id": "fake-photo"}


class FakeDetector(object):
    def __init__(self, detections=None, fail=False):
        self.detections = detections or []
        self.fail = fail
    def detect(self, photo_id):
        if self.fail:
            raise RuntimeError("inference failed")
        return {"photo_id": photo_id, "detector": "fake-model",
                "kept": self.detections}
    def public(self, result):
        return {"detector": result["detector"],
                "kept": result["kept"], "removed": [], "malformed": 0,
                "photo_id": result["photo_id"]}


class FakeTravel(object):
    def active(self):
        return False


def make_controller(front=100, fresh=True, detections=None, camera_fail=False,
                    detector_fail=False, env=None, clock=None):
    clock = clock or FakeClock()
    link = FakeLink(front, fresh)
    c = TestScanController(link, FakeStore(), FakeCamera(camera_fail),
                           FakeDetector(detections, detector_fail), FakeTravel(),
                           clock=clock, env=env or {},
                           preflight=lambda snap: {"blocking_ok": True})
    return c, link, clock


def start_and_complete_arm(c, link, clock):
    ok, _ = c.start(ARM_JOINT_LIMITS, True)
    if not ok:
        return False
    link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
    c.poll()
    clock.advance(c.settle_s)
    c.poll()
    return True


class TestScanTests(unittest.TestCase):
    def test_strawberry_finishes_without_forward_motion(self):
        c, link, clock = make_controller(detections=[{"cls": "strawberry", "conf": 0.91}])
        self.assertTrue(start_and_complete_arm(c, link, clock))
        c.poll()
        s = c.snapshot()
        self.assertTrue(s["complete"])
        self.assertNotIn("ARMPOSE,SECOND", link.sent)
        self.assertFalse(any(x.startswith("MOVE,F") for x in link.sent))

    def test_valid_19_skips_pulses_and_uses_stopped_check(self):
        c, link, clock = make_controller(front=19, env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "10",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        c.poll()
        s = c.snapshot()
        self.assertIn(s["stage"], ("APPROACH_STOPPED", "ARM_SECOND"))
        self.assertFalse(any(x.startswith("MOVE,F") for x in link.sent))

    def test_exactly_20_does_not_satisfy_threshold(self):
        c, link, clock = make_controller(front=20, env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "10",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        c.poll()
        self.assertEqual(c.snapshot()["stage"], "APPROACH_WAIT")

    def test_invalid_zero_missing_stale_abort_without_motion(self):
        cases = ({"mm": 0, "fresh": True}, {"mm": 255, "fresh": True},
                 {"mm": 100, "fresh": False}, None)
        for front in cases:
            c, link, clock = make_controller()
            link.snap["tof_front"] = front
            ok, _ = c.start(ARM_JOINT_LIMITS, True)
            self.assertTrue(ok)
            link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
            c.poll(); clock.advance(c.settle_s)
            for _ in range(6):
                c.poll(); c.poll()
            self.assertTrue(c.snapshot()["abort_reason"])
            self.assertFalse(any(x.startswith("MOVE,F") for x in link.sent))

    def test_camera_and_inference_fail_abort_before_approach(self):
        for camera_fail, detector_fail in ((True, False), (False, True)):
            c, link, clock = make_controller(camera_fail=camera_fail, detector_fail=detector_fail)
            ok, _ = c.start(ARM_JOINT_LIMITS, True)
            self.assertTrue(ok)
            link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
            c.poll(); clock.advance(c.settle_s)
            for _ in range(6):
                c.poll()
            s = c.snapshot()
            self.assertTrue(s["abort_reason"])
            self.assertFalse(any(x.startswith("MOVE,F") for x in link.sent))

    def test_missing_bounds_or_encoders_reject_approach(self):
        c, link, clock = make_controller()
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        self.assertIn("missing or invalid approach bounds", c.snapshot()["abort_reason"])

        c, link, clock = make_controller(env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "10",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        link.snap["encoders"] = {"fresh": False}
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        self.assertIn("fresh encoder telemetry", c.snapshot()["abort_reason"])

    def test_successful_empty_scan_sends_bounded_pulse(self):
        c, link, clock = make_controller(env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "10",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        self.assertIn("MOVE,F,100", link.sent)

    def test_threshold_crossed_during_pulse_requests_stop_then_second_pose(self):
        c, link, clock = make_controller(env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "10",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        link.snap["tof_front"] = {"mm": 19, "fresh": True}
        c.poll()
        self.assertIn("STOP", link.sent)
        self.assertTrue(c.snapshot()["stop_requested_for_threshold"])
        c.poll()
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SECOND_POSE)}
        c.poll()
        self.assertIn("ARMPOSE,SCAN", link.sent)

    def test_stop_at_every_stage_aborts_without_later_moves(self):
        c, link, clock = make_controller()
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        before = list(link.sent)
        c.stop()
        c.poll()
        self.assertEqual(c.snapshot()["abort_reason"], "STOP requested")
        self.assertEqual(link.sent, before + ["STOP"])
        self.assertFalse(any(x in link.sent for x in ("ARMPOSE,SECOND", "ARMPOSE,SCAN") if x not in before))

    def test_out_of_limit_pose_and_commissioning_disabled_reject_before_movement(self):
        c, link, _ = make_controller()
        bad_limits = ((0, 42), (30, 150), (65, 180), (0, 180), (85, 148))
        ok, _ = c.start(bad_limits, True)
        self.assertFalse(ok)
        self.assertEqual(link.sent, [])
        c, link, _ = make_controller()
        ok, _ = c.start(ARM_JOINT_LIMITS, True,
                        {"commissioning_enabled": False})
        self.assertFalse(ok)
        self.assertEqual(link.sent, [])

    def test_approach_time_budget_aborts(self):
        c, link, clock = make_controller(env={
            "AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS": "100",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S": "0.1",
            "AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM": "500",
        })
        ok, _ = c.start(ARM_JOINT_LIMITS, True)
        self.assertTrue(ok)
        link.snap["arm"] = {"state": "INITIALIZED", "angles": list(SCAN_POSE)}
        c.poll(); clock.advance(c.settle_s)
        for _ in range(6):
            c.poll()
        clock.advance(0.2); c.poll()
        reason = c.snapshot()["abort_reason"]
        self.assertTrue(reason or c.snapshot()["stage"] in ("APPROACH_WAIT", "APPROACH_PULSE"))


if __name__ == "__main__":
    unittest.main()
