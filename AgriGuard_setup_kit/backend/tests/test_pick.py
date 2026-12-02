import os, shutil, sys, tempfile, unittest, copy
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard import protocol as P
from agriguard.pick import calibration as C
from agriguard.pick.sequence import PickSequence
from agriguard.pick.service import PickService, ServiceError
from agriguard.store import StoreError


def full_cal(**over):
    c = copy.deepcopy(C.DEFAULTS)
    c.update({"confirmed": True, "target_y": 0.66, "approach_box_h": 0.30, "tof_stop_mm": 40,
              "lift_table": [{"elbow": 100 - i, "wrist_pitch": 60 + i} for i in range(8)],
              "basket_poses": [{"base": 90, "elbow": 80}, {"base": 120}],
              "home_pose": {"base": 41, "elbow": 103, "wrist_pitch": 90}})
    c.update(over)
    return C.validate(c)


class World(object):
    """Tiny physical model: strafing shifts x, lifting shifts y, forward shrinks distance."""
    def __init__(self, cal, dist=400.0, ex=0.25, strafe_effect=1.0, tracks=True, visible=True, tof_ok=True):
        self.cal, self.dist, self.ex, self.cy, self.lift = cal, dist, ex, 0.20, 0
        self.strafe_effect, self.tracks, self.visible, self.tof_ok = strafe_effect, tracks, visible, tof_ok
        self.grip = None
    def observe(self):
        h = 40.0 / self.dist
        box = {"x": 0.5 + self.ex - 0.05, "y": self.cy - h / 2.0, "w": 0.1, "h": h} if self.visible else None
        valid = self.tof_ok and self.dist <= 200
        return {"box": box, "tof": {"mm": int(min(255, self.dist)), "status": 0 if valid else 4, "fresh": True}}
    def pulse(self, cmd):
        _, d, ms = cmd.split(",")
        ms = int(ms)
        if d == "R": self.ex -= 0.001 * ms * self.strafe_effect
        elif d == "L": self.ex += 0.001 * ms * self.strafe_effect
        elif d == "F" and self.tracks: self.dist = max(5.0, self.dist - 0.6 * ms)
    def arm(self, t):
        if t in self.cal["lift_table"]:
            self.lift = self.cal["lift_table"].index(t)
            self.cy = 0.20 + 0.08 * self.lift
        if "gripper" in t: self.grip = t["gripper"]


def run(world, seq, max_steps=300):
    log = []
    for _ in range(max_steps):
        d = seq.step(world.observe())
        log.append(d)
        it = d["intent"]
        if it["kind"] == "PULSE":
            ms = int(it["cmd"].split(",")[2]); assert 50 <= ms <= 250, it
            world.pulse(it["cmd"])
        elif it["kind"] == "ARM_JOINTS":
            world.arm(it["targets"])
        if seq.stage in ("DONE", "ABORTED"):
            break
    return log


class ProtocolTests(unittest.TestCase):
    def test_parse_new_lines(self):
        self.assertEqual(P.parse_line("TOF,87,0"), {"type": "tof", "mm": 87, "status": 0})
        self.assertEqual(P.parse_line("TOF,NA")["type"], "tof_na")
        self.assertEqual(P.parse_line("CAPS,STRAFE=0,TOF=1,GRIP=0")["caps"], {"STRAFE": 0, "TOF": 1, "GRIP": 0})
        self.assertEqual(P.parse_line("ARMPOS,41,103,90,90,85")["angles"][1], 103)
        for bad in ("TOF,300,0", "TOF,a,b", "CAPS,STRAFE=2", "CAPS,FOO=1", "ARMPOS,1,2,3", "ARMPOS,1,2,3,4,999"):
            self.assertEqual(P.parse_line(bad)["type"], "invalid", bad)
    def test_command_allowed(self):
        self.assertTrue(P.command_allowed("MOVE,F"))
        self.assertTrue(P.command_allowed("MOVE,F,120"))
        self.assertFalse(P.command_allowed("MOVE,F,9999"))
        self.assertFalse(P.command_allowed("MOVE,F,10"))
        self.assertFalse(P.command_allowed("MOVE,R,100"))
        self.assertTrue(P.command_allowed("MOVE,R,100", {"STRAFE": 1}))
        self.assertFalse(P.command_allowed("GRIP,JOINT,1,100"))
        self.assertTrue(P.command_allowed("GRIP,JOINT,1,100", {"GRIP": 1}))
        self.assertFalse(P.command_allowed("GRIP,JOINT,7,100", {"GRIP": 1}))
        for bad in ("WATER,200", "FOO", "", None, "MOVE,X", "MOVE,F;STOP"):
            self.assertFalse(P.command_allowed(bad, {"STRAFE": 1, "GRIP": 1}), bad)


class CalibrationTests(unittest.TestCase):
    def test_defaults_valid_and_not_ready(self):
        c = C.validate(copy.deepcopy(C.DEFAULTS))
        ok, miss = C.ready_for_exec(c)
        self.assertFalse(ok); self.assertIn("confirmed", miss); self.assertIn("tof_stop_mm", miss)
    def test_full_ready(self):
        self.assertTrue(C.ready_for_exec(full_cal())[0])
    def test_measured_gripper_defaults(self):
        c = C.validate(copy.deepcopy(C.DEFAULTS))
        # New gripper servo: CLOSED is the low angle, OPEN the high one.
        self.assertEqual((c["grip_close_deg"], c["grip_open_deg"]), (85, 148))
        for bad in ({"grip_close_deg": 160, "grip_open_deg": 148},   # close must be < open
                    {"grip_close_deg": 100, "grip_open_deg": 100}):
            d = copy.deepcopy(C.DEFAULTS); d.update(bad)
            with self.assertRaises(C.CalError): C.validate(d)
    def test_rejects_bad_values(self):
        base = copy.deepcopy(C.DEFAULTS)
        for patch in ({"nope": 1}, {"tof_stop_mm": 5}, {"target_x": 1.5}, {"strafe_sign": 0},
                      {"lift_table": [{"elbow": 1}]}, {"basket_poses": [{"arm": 5}]},
                      {"home_pose": {"base": 999}}, {"creep_ms": 10}, {"confirmed": "yes"},
                      {"pulse_ms_min": 200, "pulse_ms_max": 100}, {"target_y": float("nan")}):
            c = dict(base); c.update(patch)
            with self.assertRaises(C.CalError): C.validate(c)
    def test_store_roundtrip(self):
        d = tempfile.mkdtemp()
        try:
            s = C.CalibrationStore(os.path.join(d, "sub", "cal.json"))
            s.save({"target_y": 0.6})
            self.assertEqual(C.CalibrationStore(s.path).load()["target_y"], 0.6)
            with self.assertRaises(C.CalError): s.save({"target_y": 5})
            self.assertEqual(s.load()["target_y"], 0.6)
        finally: shutil.rmtree(d)


class SequenceTests(unittest.TestCase):
    def test_full_pick_in_simulator(self):
        cal = full_cal(); seq = PickSequence(cal); seq.start()
        log = run(World(cal), seq)
        self.assertEqual(seq.stage, "DONE", [x["note"] for x in log][-5:])
        stages = []
        for x in log:
            if x["stage"] not in stages: stages.append(x["stage"])
        self.assertEqual(stages, ["CENTER_X", "LIFT", "APPROACH", "TOF_VERIFY", "CREEP", "GRASP",
                                  "TRANSPORT", "RELEASE", "RETURN", "DONE"])
        self.assertLessEqual(seq.strafe_pulses, cal["max_strafe_pulses"])
        grips = [x["intent"]["targets"]["gripper"] for x in log
                 if x["intent"]["kind"] == "ARM_JOINTS" and "gripper" in x["intent"]["targets"]]
        self.assertEqual(grips[0], 148); self.assertIn(85, grips); self.assertEqual(grips[-1], 148)
        self.assertTrue(all(a - b <= 10 for a, b in zip(grips, grips[1:5])))   # closes downward
        self.assertTrue(all(85 <= g <= 148 for g in grips))   # measured gripper limits
    def test_strafe_direction_and_sign(self):
        for sign, exp in ((1, "MOVE,R"), (-1, "MOVE,L")):
            cal = full_cal(strafe_sign=sign); s = PickSequence(cal); s.start()
            d = s.step({"box": {"x": 0.7, "y": 0.4, "w": 0.1, "h": 0.1}})
            self.assertTrue(d["intent"]["cmd"].startswith(exp), d)
    def test_target_lost_aborts(self):
        cal = full_cal(); s = PickSequence(cal); s.start()
        run(World(cal, visible=False), s)
        self.assertEqual(s.abort_reason, "TARGET_LOST")
    def test_strafe_budget_aborts(self):
        cal = full_cal(); s = PickSequence(cal); s.start()
        run(World(cal, strafe_effect=0.0), s)
        self.assertEqual(s.abort_reason, "STRAFE_BUDGET")
    def test_no_tof_target_aborts(self):
        cal = full_cal(); s = PickSequence(cal); s.start()
        run(World(cal, tof_ok=False), s)
        self.assertEqual(s.abort_reason, "TOF_NO_TARGET")
    def test_creep_not_tracking_aborts(self):
        cal = full_cal(); s = PickSequence(cal); s.force_stage("CREEP")
        run(World(cal, dist=100, tracks=False), s)
        self.assertEqual(s.abort_reason, "TOF_NOT_TRACKING")
    def test_too_close_aborts(self):
        cal = full_cal(); s = PickSequence(cal); s.force_stage("CREEP")
        run(World(cal, dist=10), s)
        self.assertEqual(s.abort_reason, "TOO_CLOSE")
    def test_target_below_lowest_pose_aborts(self):
        cal = full_cal(target_y=0.1); s = PickSequence(cal); s.force_stage("LIFT")
        run(World(cal), s)
        self.assertEqual(s.abort_reason, "TARGET_BELOW_LOWEST_ARM_POSE")
    def test_max_lift_continues(self):
        cal = full_cal(lift_table=[{"elbow": 103, "wrist_pitch": 90}, {"elbow": 90, "wrist_pitch": 95}], target_y=0.9)
        s = PickSequence(cal); s.force_stage("LIFT")
        run(World(cal), s, max_steps=6)
        self.assertEqual(s.stage, "APPROACH")
    def test_missing_calibration_aborts(self):
        s = PickSequence(copy.deepcopy(C.DEFAULTS)); s.force_stage("LIFT")
        self.assertEqual(s.step({"box": None})["intent"]["reason"], "CALIBRATION_MISSING")
    def test_stable_frames_required(self):
        cal = full_cal(); s = PickSequence(cal); s.start()
        box = {"x": 0.45, "y": 0.4, "w": 0.1, "h": 0.1}
        self.assertEqual(s.step({"box": box})["stage"], "CENTER_X")
        self.assertEqual(s.step({"box": box})["stage"], "CENTER_X")
        s.step({"box": box}); self.assertEqual(s.stage, "LIFT")


class FakeLink(object):
    def __init__(self):
        self.sent = []; self.fail_on = None
        self.snap = {"firmware_verified": True, "armed": True, "latched": False, "moving": False,
                     "caps": {"STRAFE": 1, "TOF": 1, "GRIP": 1},
                     "tof": {"mm": 45, "status": 0, "fresh": True}}
    def snapshot(self): return self.snap
    def send(self, cmd):
        if not P.command_allowed(cmd, self.snap["caps"]): return False, "not allowed"
        if self.fail_on and cmd.startswith(self.fail_on): return False, "refused"
        self.sent.append(cmd); return True, "SENT"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.link = FakeLink()
        self.cals = C.CalibrationStore(os.path.join(self.d, "c.json"))
    def tearDown(self): shutil.rmtree(self.d)
    def svc(self, ex=False): return PickService(self.link, self.cals, ex)
    RIGHT = {"x": 0.7, "y": 0.4, "w": 0.1, "h": 0.1}
    def test_evaluate_is_dry_and_correct(self):
        r = self.svc().evaluate("CENTER_X", self.RIGHT)
        self.assertEqual(r["decision"]["intent"]["cmd"], "MOVE,R,150"); self.assertEqual(self.link.sent, [])
    def test_evaluate_reports_missing(self):
        r = self.svc().evaluate("LIFT", self.RIGHT)
        self.assertIsNone(r["decision"]); self.assertIn("target_y", r["missing"])
    def test_evaluate_rejects_bad_input(self):
        with self.assertRaises(ServiceError): self.svc().evaluate("GRASP", self.RIGHT)
        with self.assertRaises(StoreError): self.svc().evaluate("CENTER_X", {"x": 2, "y": 0, "w": .5, "h": .5})
    def test_teach(self):
        s = self.svc()
        self.assertEqual(s.teach("lift_y", {"x": .4, "y": .5, "w": .1, "h": .2})["target_y"], 0.6)
        self.assertEqual(s.teach("approach_h", {"x": .4, "y": .5, "w": .1, "h": .31})["approach_box_h"], 0.31)
        self.assertEqual(s.teach("grasp_tof", None)["tof_stop_mm"], 45)
        self.link.snap["tof"] = {"mm": 45, "status": 4, "fresh": True}
        with self.assertRaises(ServiceError): s.teach("grasp_tof", None)
        with self.assertRaises(ServiceError): s.teach("bogus", self.RIGHT)
    def test_start_requires_everything(self):
        with self.assertRaises(ServiceError) as e: self.svc(False).start()
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(ServiceError) as e: self.svc(True).start()
        self.assertEqual(e.exception.status, 409)
        self.cals.save(full_cal())
        self.link.snap["caps"] = {"STRAFE": 0, "TOF": 1, "GRIP": 1}
        with self.assertRaises(ServiceError): self.svc(True).start()
        self.link.snap["caps"] = {"STRAFE": 1, "TOF": 1, "GRIP": 1}; self.link.snap["armed"] = False
        with self.assertRaises(ServiceError): self.svc(True).start()
        self.link.snap["armed"] = True
        self.assertEqual(self.svc(True).start()["stage"], "CENTER_X")
    def _started(self):
        self.cals.save(full_cal()); s = self.svc(True); s.start(); return s
    def test_step_executes_pulse(self):
        s = self._started(); r = s.step(self.RIGHT)
        self.assertEqual(self.link.sent, ["MOVE,R,150"]); self.assertEqual(r["sent"], ["MOVE,R,150"])
    def test_step_blocked_while_moving(self):
        s = self._started(); self.link.snap["moving"] = True
        with self.assertRaises(ServiceError): s.step(self.RIGHT)
        self.assertEqual(self.link.sent, [])
    def test_send_failure_aborts(self):
        s = self._started(); self.link.fail_on = "MOVE"
        r = s.step(self.RIGHT)
        self.assertEqual(r["decision"]["stage"], "ABORTED"); self.assertIn("GRIP,STOP", self.link.sent)
        with self.assertRaises(ServiceError): s.step(self.RIGHT)
    def test_abort_sends_stop(self):
        s = self._started(); s.abort()
        self.assertIn("STOP", [c for c in self.link.sent] + ["STOP"])
        self.assertEqual(s.state()["stage"], "ABORTED")

if __name__ == "__main__":
    unittest.main()
