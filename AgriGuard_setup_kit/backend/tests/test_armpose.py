"""Arm INIT-to-travel-pose: pure parsers, pose check and the HTTP routes.

Synthetic snapshots and a fake serial port only: no hardware, no camera, no model.
"""
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import create_app
from agriguard import protocol as P
from agriguard.link import ArduinoLink
from agriguard.preflight import ARM_START, arm_in_travel_pose, run_preflight
from agriguard.protocol import parse_arm_line
from agriguard.store import SetupStore
from agriguard.travel import SimulatedTravelController

HERE = os.path.dirname(os.path.abspath(__file__))
FW = os.path.join(HERE, "..", "..", "firmware", "agriguard_setup")


def firmware_pose():
    """Travel pose parsed from config.h (the single source of truth)."""
    with open(os.path.join(FW, "config.h")) as f:
        src = f.read()
    names = ("ARM_POSE_BASE", "ARM_POSE_ELBOW", "ARM_POSE_WRIST_PITCH",
             "ARM_POSE_WRIST_ROLL", "ARM_POSE_GRIPPER")
    return tuple(int(re.search(r"#define\s+%s\s+(\d+)" % n, src).group(1)) for n in names)


def firmware_bands():
    """G_START / G_MIN / G_MAX from gripper.h, with ARM_POSE_* resolved."""
    with open(os.path.join(FW, "gripper.h")) as f:
        src = f.read()
    def arr(name):
        body = re.search(r"%s\[5\]\s*=\s*\{([^}]*)\}" % name, src).group(1)
        return [e.strip() for e in body.split(",") if e.strip()]
    pose = firmware_pose()
    resolve = {"ARM_POSE_BASE": pose[0], "ARM_POSE_ELBOW": pose[1],
               "ARM_POSE_WRIST_PITCH": pose[2], "ARM_POSE_WRIST_ROLL": pose[3],
               "ARM_POSE_GRIPPER": pose[4]}
    return dict((n, [resolve.get(e, int(e) if e.isdigit() else e) for e in arr(n)])
                for n in ("G_START", "G_MIN", "G_MAX"))


def simulate_profile(start, target, speed_limit=10.0, accel_limit=20.0):
    """Synthetic reference profile using the firmware's fixed update interval."""
    dt = 0.02
    position = float(start)
    velocity = 0.0
    elapsed = 0.0
    last_command = start
    last_command_at = 0.0
    samples = [(elapsed, position, velocity)]
    for _ in range(10000):
        remaining = target - position
        if remaining == 0:
            return samples
        direction = 1.0 if remaining > 0 else -1.0
        acceleration_step = accel_limit * dt
        speed_along = velocity * direction
        braking_term = (acceleration_step ** 2 -
                        4.0 * acceleration_step * speed_along +
                        8.0 * accel_limit * abs(remaining))
        max_safe_speed = max(
            0.0, 0.5 * (-acceleration_step + max(0.0, braking_term) ** 0.5) - 0.01)
        desired_speed = direction * min(max_safe_speed, speed_limit)
        max_change = acceleration_step
        change = max(-max_change, min(max_change, desired_speed - velocity))
        next_velocity = velocity + change
        next_position = position + (velocity + next_velocity) * 0.5 * dt
        reached = direction * (target - next_position) <= 0
        commanded_position = float(target) if reached else next_position
        command = int(commanded_position + 0.5)
        elapsed += dt
        if command != last_command:
            min_interval = abs(command - last_command) / speed_limit
            if elapsed - last_command_at < min_interval:
                samples.append((elapsed, position, velocity))
                continue
            last_command = command
            last_command_at = elapsed
        position = commanded_position
        velocity = 0.0 if reached else next_velocity
        samples.append((elapsed, position, velocity))
    raise AssertionError("trajectory failed to settle")



def tiny_jpeg(w=640, h=480):
    return (b"\xff\xd8\xff\xc0\x00\x0b\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
            + b"\x01\x01\x11\x00\xff\xd9")


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakePort(object):
    def __init__(self):
        self.out = []

    def write(self, data):
        self.out.append(data)


class StubCamera(object):
    name = "stub"

    def capture(self):
        return tiny_jpeg()


class StubDetector(object):
    available = True
    name = "stub"

    def __init__(self):
        self.frames = []

    def detect_file(self, path):
        return {"width": 640, "height": 480,
                "detections": self.frames.pop(0) if self.frames else []}


class ParseTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_arm_line("ARMSTATE,INITIALIZED"), {"state": "INITIALIZED"})
        self.assertEqual(parse_arm_line("ARMPOS,41,103,65,90,60")["angles"], [41, 103, 65, 90, 60])
        self.assertEqual(parse_arm_line(" ARMSTATE,MOVING\r\n"), {"state": "MOVING"})
        self.assertIsNone(parse_arm_line("ARMPOS,1,2"))
        self.assertIsNone(parse_arm_line("ARMPOS,a,b,c,d,e"))
        self.assertIsNone(parse_arm_line("ARMPOS,41,103,65,90,200"))   # >180
        self.assertIsNone(parse_arm_line("ARMSTATE,BOGUS"))
        self.assertIsNone(parse_arm_line(""))
        self.assertIsNone(parse_arm_line(None))

    def test_caps_accepts_arm_flag(self):
        from agriguard import protocol as P
        self.assertEqual(P.parse_line("CAPS,STRAFE=0,TOF=0,GRIP=0,ARM=1")["caps"],
                         {"STRAFE": 0, "TOF": 0, "GRIP": 0, "ARM": 1})
        self.assertEqual(P.parse_line("CAPS,ARM=2")["type"], "invalid")
        self.assertTrue(P.command_allowed("ARMPOSE,INIT"))
        self.assertFalse(P.command_allowed("ARMPOSE,HOME"))        # removed with the HOME route
        self.assertTrue(P.command_allowed("ARMPOSE,DETACH"))
        self.assertTrue(P.command_allowed("ARMPOSE,TEACH,41,103,90,90,85"))
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,29,90,90,85"))    # elbow < 30
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,151,90,90,85"))   # elbow > 150
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,103,64,90,85"))   # wristPitch < 65
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,103,90,90,84"))   # gripper < 85
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,103,90,90,149"))  # gripper > 148
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,103,90,90,181"))
        self.assertFalse(P.command_allowed("ARMPOSE,TEACH,41,103,90,90"))


class NewPoseTests(unittest.TestCase):
    """The requested INIT travel-camera pose; the previous destination must be rejected."""

    def test_true_at_new_pose(self):
        self.assertTrue(arm_in_travel_pose({"state": "INITIALIZED", "angles": [48, 98, 65, 90, 85]}))

    def test_false_for_old_pose(self):
        # Previous integrated INIT destination is no longer the configured target.
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [41, 103, 90, 90, 85]}))
        # Other legacy/non-target poses remain outside the configured tolerance.
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [41, 103, 65, 90, 60]}))
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [41, 103, 90, 90, 60]}))
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [41, 103, 65, 90, 85]}))

    def test_tolerance_boundary(self):
        tol = 2
        yes = [a + tol for a in ARM_START]
        no = [a + tol + 1 for a in ARM_START]
        self.assertTrue(arm_in_travel_pose({"state": "INITIALIZED", "angles": yes}))
        self.assertTrue(arm_in_travel_pose({"state": "INITIALIZED", "angles": list(ARM_START)}))
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": no}))

    def test_firmware_and_backend_pose_are_identical(self):
        self.assertEqual(firmware_pose(), ARM_START)

    def test_arm_h_start_uses_config_constants(self):
        with open(os.path.join(FW, "arm.h")) as f:
            src = f.read()
        block = re.search(r"START\[N\]\s*=\s*\{([^}]*)\}", src).group(1)
        self.assertNotRegex(block, r"\d", "arm.h START must use ARM_POSE_* from config.h")
        self.assertIn("ARM_POSE_GRIPPER", block)

    def test_gripper_bands(self):
        b = firmware_bands()
        self.assertEqual(b["G_MIN"], [0, 30, 65, 0, 85])
        self.assertEqual(b["G_MAX"], [180, 150, 180, 180, 148])
        self.assertEqual(b["G_MIN"][4], 85)
        self.assertEqual(b["G_MAX"][4], 148)
        self.assertEqual(b["G_START"][4], 85)
        self.assertEqual(b["G_START"][:4], list(ARM_START[:4]))
        # The measured bands contain the requested INIT travel pose.
        for j in range(5):
            self.assertTrue(b["G_MIN"][j] <= b["G_START"][j] <= b["G_MAX"][j], j)


class ArmMotionTests(unittest.TestCase):
    def test_profile_speed_acceleration_both_directions_and_small_moves(self):
        for start, target in ((41, 103), (103, 41), (90, 91), (91, 90)):
            samples = simulate_profile(start, target)
            self.assertEqual(samples[-1][1], float(target))
            self.assertGreater(len(samples), 2)
            for (_, _, previous), (_, _, current) in zip(samples, samples[1:]):
                self.assertLessEqual(abs(current), 10.00001)
                self.assertLessEqual(abs(current - previous) / 0.02, 20.00001)
            positions = [position for _, position, _ in samples]
            self.assertEqual(positions, sorted(positions) if target > start
                             else sorted(positions, reverse=True))
            commands = []
            last_command = start
            for sample_time, position, _ in samples:
                command = int(position + 0.5)
                if command != last_command:
                    commands.append((sample_time, command))
                    last_command = command
            rates = [abs(b - a) / (tb - ta)
                     for (ta, a), (tb, b) in zip(commands, commands[1:])]
            self.assertLessEqual(max(rates or [0.0]), 10.00001)

    def test_firmware_uses_configured_profile_and_sequential_order(self):
        with open(os.path.join(FW, "config.h")) as f:
            config = f.read()
        with open(os.path.join(FW, "arm.h")) as f:
            arm = f.read()
        self.assertIn("#define ARM_MAX_SPEED_DPS 10.0f", config)
        self.assertIn("#define ARM_MAX_ACCEL_DPS2 20.0f", config)
        self.assertIn("#define ARM_UPDATE_PERIOD_MS 20UL", config)
        self.assertIn("#define ARM_JOINT_SETTLE_MS 500UL", config)
        order = re.search(r"ORDER\[N\]\s*=\s*\{([^}]*)\}", arm).group(1)
        self.assertEqual([int(v.strip()) for v in order.split(",")], [0, 1, 2, 3, 4])
        self.assertIn("float brakingTerm =", arm)
        self.assertIn("float maxSafeSpeed =", arm)
        self.assertIn("ARM_JOINT_SETTLE_MS", arm)
        self.assertRegex(
            arm,
            r"if \(settling\) \{\s*if \(\(long\)\(now - nextJointAt\) < 0\) return;"
            r"\s*settling = false;\s*initIdx\+\+;")

    def test_stop_holds_last_command_and_cancels_without_detaching(self):
        with open(os.path.join(FW, "arm.h")) as f:
            arm = f.read()
        stop = re.search(r"inline void stop\(\) \{(.*?)\n\}", arm, re.S).group(1)
        self.assertIn("trajectoryActive = false", stop)
        self.assertIn("position[i] = cur[i]", stop)
        self.assertIn("velocity = 0.0f", stop)
        self.assertNotIn(".detach()", stop)
        self.assertIn("if (!trajectoryActive) return;", stop)
        self.assertNotIn("beginInit", stop)

    def test_first_attach_writes_target_before_attach_and_never_uses_readback(self):
        with open(os.path.join(FW, "arm.h")) as f:
            arm = f.read()
        self.assertLess(arm.index('if (!strncmp(a, "TARGET,", 7))'),
                        arm.index('if (!strncmp(a, "TEACH", 5))'))
        self.assertIn("beginBenchTarget(targetPose)", arm)
        init = re.search(r'if \(!strcmp\(a, "INIT"\)\) \{(.*?)\n  \}', arm, re.S).group(1)
        bounds = init.find("TARGET_OUT_OF_BOUNDS")
        write = init.find("servo[i].write(START[i])")
        attach = init.find("servo[i].attach(PINS[i])")
        self.assertNotIn(".read()", arm)
        self.assertIn("inline void armInit() {}", arm)
        self.assertIn("if (!positionTrusted || !powered() || trajectoryActive || initialized)", arm)
        self.assertIn("ARMPOSE,TEACH", arm)
        self.assertIn("servo[i].write(taught[i])", arm)
        self.assertIn("servo[i].attach(PINS[i])", arm)
        self.assertIn("if (!trajectoryActive) return;", arm)
        self.assertGreater(bounds, 0)
        self.assertGreater(write, bounds)
        self.assertGreater(attach, write)
        self.assertIn("positionTrusted = false", init)
        self.assertIn("ERR,ARM_DENIED,BUSY", init)
        self.assertIn("ERR,ARM_DENIED,COMMISSIONING_DISABLED", init)
        self.assertNotIn("positionTrusted = true", init)

    def test_ino_rejects_latched_init_before_dispatch(self):
        with open(os.path.join(FW, "agriguard_setup.ino")) as f:
            sketch = f.read()
        latch = sketch.find('Serial.println("ERR,ARM_DENIED,LATCHED");')
        handle = sketch.find("if (armHandle(s, !moving)) return;")
        self.assertGreater(latch, 0)
        self.assertGreater(handle, latch)

    def test_initialized_is_reported_only_after_trajectory_completion(self):
        with open(os.path.join(FW, "arm.h")) as f:
            arm = f.read()
        finish = re.search(r"inline void finishInit\(\) \{(.*?)\n\}", arm, re.S).group(1)
        self.assertIn("initialized = true", finish)
        self.assertIn('Serial.println("ARMSTATE,INITIALIZED")', finish)
        self.assertIn("if (trajectoryActive) return \"MOVING\"", arm)


class FrontTofTests(unittest.TestCase):
    """Second (front) ToF: parse, freshness, reset, preflight. Synthetic only."""

    def link(self):
        clk = Clock()
        l = ArduinoLink("NOPORT", clock=clk)
        l.port = FakePort()
        l.last_rx = clk.t
        l.handle_line("INFO,AGRIGUARD_SETUP,1")
        return l, clk

    def test_parse_toff(self):
        self.assertEqual(P.parse_line("TOFF,87")["type"], "tof_front")
        self.assertEqual(P.parse_line("TOFF,87")["mm"], 87)
        self.assertEqual(P.parse_line("TOFF,255")["mm"], 255)
        for bad in ("TOFF", "TOFF,", "TOFF,1,2", "TOFF,256", "TOFF,-1", "TOFF,abc"):
            self.assertEqual(P.parse_line(bad)["type"], "invalid", bad)

    def test_caps_with_and_without_ftof(self):
        self.assertEqual(P.parse_line("CAPS,STRAFE=0,TOF=1,GRIP=0,ARM=0,FTOF=1")["caps"]["FTOF"], 1)
        self.assertEqual(P.parse_line("CAPS,STRAFE=0,TOF=1,GRIP=0,ARM=0,FTOF=0")["caps"]["FTOF"], 0)
        self.assertEqual(P.parse_line("CAPS,STRAFE=0,TOF=1,GRIP=0,ARM=0")["caps"],
                         {"STRAFE": 0, "TOF": 1, "GRIP": 0, "ARM": 0})   # old firmware: no key
        self.assertEqual(P.parse_line("CAPS,FTOF=2")["type"], "invalid")

    def test_snapshot_front_fresh_then_stale(self):
        l, clk = self.link()
        self.assertIsNone(l.snapshot()["tof_front"])
        l.handle_line("TOFF,120")
        f = l.snapshot()["tof_front"]
        self.assertEqual((f["mm"], f["fresh"]), (120, True))
        clk.t += 1.0                      # > TOF_FRESH_S (0.5)
        self.assertFalse(l.snapshot()["tof_front"]["fresh"])
        self.assertEqual(l.snapshot()["tof_front"]["mm"], 120)   # last value kept, flagged stale

    def test_front_cleared_on_ready_and_disconnect(self):
        l, _ = self.link()
        l.handle_line("TOFF,100")
        self.assertIsNotNone(l.snapshot()["tof_front"])
        l.handle_line("READY,AGRIGUARD_SETUP,1")
        self.assertIsNone(l.snapshot()["tof_front"])
        l.handle_line("TOFF,100")
        l._reset_session()                # what a transport drop does
        self.assertIsNone(l.snapshot()["tof_front"])

    def test_gripper_tof_contract_unchanged(self):
        l, _ = self.link()
        l.handle_line("TOF,87,0")
        t = l.snapshot()["tof"]
        self.assertEqual((t["mm"], t["status"], t["fresh"]), (87, 0, True))
        l.handle_line("TOFF,50")
        self.assertEqual(l.snapshot()["tof"]["mm"], 87)          # front line does not touch it

    def pre(self, snap, cam=None):
        return run_preflight(snap, cam or {"kind": "none"}, 0.0)

    def base(self, **kw):
        s = {"connected": True, "last_rx_age": 0.1, "firmware_verified": True, "latched": False,
             "encoders": {"fresh": True}, "caps": {"STRAFE": 0, "TOF": 1, "GRIP": 0}, "arm": None}
        s.update(kw)
        return s

    def check(self, res, cid="tof_front"):
        return [c for c in res["checks"] if c["id"] == cid][0]

    def test_preflight_not_fitted_without_cap(self):
        r = self.pre(self.base())
        c = self.check(r)
        self.assertEqual(c["state"], "not_fitted")
        self.assertFalse(c["blocking"])

    def test_preflight_pass_when_fresh(self):
        r = self.pre(self.base(caps={"FTOF": 1}, tof_front={"mm": 140, "age_s": 0.1, "fresh": True}),
                     {"kind": "gstreamer-csi"})
        c = self.check(r)
        self.assertEqual(c["state"], "pass")
        self.assertIn("140", c["detail"])
        self.assertTrue(r["ok"])

    def test_preflight_warn_when_stale_and_never_blocking(self):
        r = self.pre(self.base(caps={"FTOF": 1}, tof_front={"mm": 140, "age_s": 3.0, "fresh": False}))
        c = self.check(r)
        self.assertEqual(c["state"], "warn")
        self.assertFalse(c["blocking"])
        self.assertTrue(r["blocking_ok"])          # a dead front sensor never blocks motion
        self.assertFalse(r["ok"])                  # but it is visible

    def test_preflight_warn_when_cap_but_no_readings(self):
        c = self.check(self.pre(self.base(caps={"FTOF": 1})))
        self.assertEqual(c["state"], "warn")
        self.assertIn("no readings", c["detail"])


class PoseCheckTests(unittest.TestCase):
    def test_pose_check(self):
        self.assertEqual(tuple(ARM_START), (48, 98, 65, 90, 85))
        ok = {"state": "INITIALIZED", "angles": [48, 98, 65, 90, 85]}
        self.assertTrue(arm_in_travel_pose(ok))
        self.assertFalse(arm_in_travel_pose({"state": "MOVING", "angles": [48, 98, 65, 90, 85]}))
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [45, 100, 65, 90, 85]}))
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED"}))            # no angles
        self.assertFalse(arm_in_travel_pose({"state": "INITIALIZED", "angles": [41, 100]}))
        self.assertFalse(arm_in_travel_pose(None))
        self.assertFalse(arm_in_travel_pose({}))


class Env(object):
    """Temporarily set env vars for one create_app() call."""

    def __init__(self, values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k in ("AGRIGUARD_ARM_BENCH", "AGRIGUARD_REQUIRE_ARM_POSE"):
            if k not in self.values:
                self.saved[k] = os.environ.get(k)
                os.environ.pop(k, None)

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


class ArmApiCase(unittest.TestCase):
    """Flask test client with a fake serial port (writes are captured, never sent)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.clock = Clock()
        self.link = ArduinoLink("NOPORT", clock=self.clock)
        self.link.port = FakePort()
        self.link.last_rx = self.clock.t
        self.link.handle_line("INFO,AGRIGUARD_SETUP,1")
        self.link.handle_line("ENC,10,-10,10,-10")
        self.h = {"Origin": "http://localhost"}
        self.cam = StubCamera()
        self.det = StubDetector()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_dashboard_boot_attached_arm_has_no_init_button(self):
        dashboard = os.path.join(
            os.path.dirname(__file__), "..", "static", "index.html"
        )
        with open(dashboard, encoding="utf-8") as source:
            html = source.read()
        self.assertNotIn("id=\"b-arminit\"", html)
        self.assertIn("id=\"b-arm-apply-sliders\"", html)     # slider pose apply button
        self.assertIn("arm-preset", html)
        self.assertNotIn("Arm INIT required before preset movement", html)
        self.assertNotIn("Fold the arm by hand", html)
        # Setup is capture -> name only; travel/pick are operator actions.
        self.assertIn("Capture &amp; freeze view", html)
        self.assertNotIn("id=\"b-select\"", html)
        self.assertIn("id=\"b-nav-select\"", html)
        self.assertGreater(html.index("id=\"t-state\""), html.index("id=\"operator-workspace\""))

    def client(self, travel=None, env=None):
        values = {"AGRIGUARD_ARM_BENCH": "1"}
        values.update(env or {})
        with Env(values):
            app = create_app(self.link, SetupStore(os.path.join(self.d, "data")), self.cam,
                             vision_detector=self.det, travel=travel, dev_upload=False)
        return app.test_client()

    def post(self, c, url, body=None):
        return c.post(url, headers=self.h, json=body if body is not None else {})

    def arm(self, state=None, angles=None):
        if state:
            self.link.handle_line("ARMSTATE,%s" % state)
        if angles is not None:
            self.link.handle_line("ARMPOS," + ",".join(str(a) for a in angles))

    def travel_client(self, env=None):
        values = {"AGRIGUARD_ARM_BENCH": "1"}
        values.update(env or {})
        travel = SimulatedTravelController(SetupStore(os.path.join(self.d, "tdata")), self.cam,
                                           clock=self.clock, duration_s=10)
        return self.client(travel=travel, env=values)

    def setup_ready_to_select(self, c):
        self.assertEqual(self.post(c, "/api/setup", {"name": "s"}).status_code, 201)
        self.assertEqual(self.post(c, "/api/setup/home").status_code, 200)
        self.det.frames.append([{"cls": "strawberry", "conf": 0.9, "box": [64, 48, 256, 240]}])
        pid = self.post(c, "/api/photo/capture").get_json()["photo_id"]
        kept = self.post(c, "/api/detect", {"photo_id": pid}).get_json()["kept"]
        return pid, kept[0]["candidate_id"]

    def map_plant(self, c, pid, cid):
        r = self.post(c, "/api/plants/map", {"photo_id": pid, "candidate_id": cid})
        self.assertEqual(r.status_code, 201)
        return r.get_json()["plant"]["id"]

    def navigate(self, c, plant_id):
        """Operator navigation: the route needs the operator marker header."""
        headers = dict(self.h)
        headers["X-AgriGuard-Operator"] = "1"
        return c.post("/api/plants/%s/select" % plant_id, headers=headers, json={})

    # ---- arm routes -----------------------------------------------------
    def test_init_requires_confirm(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        self.assertEqual(self.post(c, "/api/arm/init", {}).status_code, 400)
        self.assertEqual(self.post(c, "/api/arm/init", {"confirm": False}).status_code, 400)
        self.assertEqual(self.link.port.out, [])

    def test_teach_start_requires_confirm_and_valid_angles(self):
        c = self.client()
        self.arm("DETACHED")
        for body in ({}, {"confirm": False, "angles": [41, 103, 90, 90, 85]},
                     {"confirm": True, "angles": [41, 103, 90, 90]},
                     {"confirm": True, "angles": [41, 29, 90, 90, 85]},
                     {"confirm": True, "angles": [41, 151, 90, 90, 85]},
                     {"confirm": True, "angles": [41, 103, 64, 90, 85]},
                     {"confirm": True, "angles": [41, 103, 90, 90, 84]},
                     {"confirm": True, "angles": [41, 103, 90, 90, 149]},
                     {"confirm": True, "angles": [41, 103, 90, 90, 181]},
                     {"confirm": True, "angles": [41, 103, 90, 90, True]}):
            self.assertEqual(self.post(c, "/api/arm/teach-start", body).status_code, 400)
        self.assertEqual(self.link.port.out, [])

    def test_teach_start_then_init_from_partial(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        r = self.post(c, "/api/arm/teach-start",
                      {"confirm": True, "angles": [50, 100, 80, 95, 90]})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.get_json()["command"], "ARMPOSE,TEACH,50,100,80,95,90")
        self.assertIn("not measured position feedback", r.get_json()["note"])
        self.assertEqual(self.link.port.out, [b"ARMPOSE,TEACH,50,100,80,95,90\n"])
        self.arm("PARTIAL", [50, 100, 80, 95, 90])
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"ARMPOSE,INIT\n")

    def test_init_allowed_from_detached(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out, [b"ARMPOSE,INIT\n"])
        self.assertIn("not confirmed executed or physically measured", r.get_json()["note"])

    def test_preset_writes_all_five_joint_commands_in_one_request(self):
        c = self.client()
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        angles = [48, 90, 65, 90, 148]
        r = self.post(c, "/api/arm/preset", {"confirm": True, "angles": angles})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.get_json()["sent"],
                         ["J1 48", "J2 90", "J3 65", "J4 90", "J5 148"])
        self.assertEqual(self.link.port.out[-5:],
                         [b"J1 48\n", b"J2 90\n", b"J3 65\n",
                          b"J4 90\n", b"J5 148\n"])

    def test_init_refused_while_firmware_reports_moving(self):
        c = self.client()
        self.arm("MOVING", [41, 103, 90, 90, 85])
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["error"], "Arm state MOVING does not allow init")
        self.assertEqual(self.link.port.out, [])

    def test_teach_start_refused_outside_detached_state(self):
        c = self.client()
        self.arm("PARTIAL", [50, 100, 80, 95, 90])
        r = self.post(c, "/api/arm/teach-start",
                      {"confirm": True, "angles": [50, 100, 80, 95, 90]})
        self.assertEqual(r.status_code, 409)
        self.assertIn("does not allow teach-start", r.get_json()["error"])
        self.assertEqual(self.link.port.out, [])

    def test_init_refused_when_arm_is_null(self):
        c = self.client()
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertIn("unknown", r.get_json()["error"])
        self.assertEqual(self.link.port.out, [])

    def test_init_allowed_when_already_initialised(self):
        c = self.client()
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out, [b"ARMPOSE,INIT\n"])
        self.assertIn("not confirmed executed or physically measured", r.get_json()["note"])

    def test_init_refused_when_latched(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        self.link.handle_line("STOPPED,USER")
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()["error"].startswith("Preflight failing:"))
        self.assertIn("latch", r.get_json()["failing"])
        self.assertEqual(self.link.port.out, [])

    def test_init_refused_while_travelling(self):
        c = self.travel_client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)
        self.assertEqual(self.navigate(c, plant_id).status_code, 201)
        before = len(self.link.port.out)
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertIn("Auto travel in progress", r.get_json()["error"])
        self.assertEqual(len(self.link.port.out), before)

    def test_bench_explicit_off(self):
        c = self.client(env={"AGRIGUARD_ARM_BENCH": "0"})
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        r = self.post(c, "/api/arm/init", {"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertIn("AGRIGUARD_ARM_BENCH", r.get_json()["error"])
        self.assertEqual(self.link.port.out, [])

    def test_commissioning_status_reports_user_verified_bounds(self):
        c = self.client(env={"AGRIGUARD_ARM_BENCH": "1"})
        self.link.handle_line("CAPS,ARM=1")
        self.arm("DETACHED", [48, 98, 65, 90, 85])
        r = c.get("/api/arm/commissioning/status")
        self.assertEqual(r.status_code, 200)
        status = r.get_json()
        self.assertEqual(status["destination"]["angles"], [48, 98, 65, 90, 85])
        self.assertTrue(status["powered_motion_allowed"])
        self.assertEqual(status["blockers"], [])
        bounds = [(j["approved_bounds"]["min"], j["approved_bounds"]["max"]) for j in status["joints"]]
        self.assertEqual(bounds, [(0, 180), (30, 150), (65, 180), (0, 180), (85, 148)])
        self.assertEqual(self.link.port.out, [])

    def test_internal_link_send_enforces_joint_bounds_and_allows_init(self):
        self.link.handle_line("READY,AGRIGUARD_SETUP,1")
        self.link.handle_line("CAPS,ARM=1")
        self.link.handle_line("ENC,10,-10,10,-10")
        self.arm("PARTIAL", [48, 98, 65, 90, 85])
        ok, _ = self.link.send("ARMPOSE,TEACH,41,29,65,90,85")
        self.assertFalse(ok)
        ok, _ = self.link.send("ARMPOSE,TEACH,41,100,64,90,85")
        self.assertFalse(ok)
        ok, _ = self.link.send("ARMPOSE,TEACH,41,100,65,90,149")
        self.assertFalse(ok)
        self.assertEqual(self.link.port.out, [])
        ok, _ = self.link.send("ARMPOSE,INIT")
        self.assertTrue(ok)
        self.assertEqual(self.link.port.out[-1], b"ARMPOSE,INIT\n")
        ok, _ = self.link.send("STOP")
        self.assertTrue(ok)
        self.assertEqual(self.link.port.out[-1], b"STOP\n")

    def test_home_route_and_command_are_gone(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        self.assertEqual(self.post(c, "/api/arm/home", {"confirm": True}).status_code, 404)
        # The old command can no longer be smuggled through /api/command either.
        r = self.post(c, "/api/command", {"command": "ARMPOSE,HOME"})
        self.assertEqual(r.status_code, 403)
        r = self.post(c, "/api/command",
                      {"command": "ARMPOSE,TEACH,41,103,90,90,85"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.link.port.out, [])

    def test_detach_route_writes_command(self):
        c = self.client()
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        r = self.post(c, "/api/arm/detach", {"confirm": True})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"ARMPOSE,DETACH\n")

    def test_stop_and_reset_still_work_when_arm_blocks(self):
        c = self.client()
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        self.link.handle_line("STOPPED,USER")            # latched: preflight blocked
        self.assertEqual(self.post(c, "/api/command", {"command": "STOP"}).status_code, 202)
        self.assertEqual(self.post(c, "/api/command", {"command": "RESET"}).status_code, 202)

    def test_arm_is_null_after_mega_reset(self):
        c = self.client()
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        self.assertEqual(c.get("/api/status").get_json()["arm"]["state"], "INITIALIZED")
        # A Mega reset makes it print READY again (same path a reconnect takes).
        self.link.handle_line("READY,AGRIGUARD_SETUP,1")
        st = c.get("/api/status").get_json()
        self.assertIsNone(st["arm"])
        self.assertFalse(st["preflight"]["ok"])
        self.assertTrue(st["preflight"]["blocking_ok"])  # reset warnings are not motion blockers
        arm_check = [x for x in c.get("/api/preflight").get_json()["checks"] if x["id"] == "arm"][0]
        self.assertEqual(arm_check["state"], "not_fitted")
        # READY clears arm telemetry and encoders. DETACHED arm telemetry is enough
        # for INIT; missing encoders are informational and do not block arm startup.
        self.arm("DETACHED", [41, 103, 90, 90, 85])
        self.assertEqual(self.post(c, "/api/arm/init", {"confirm": True}).status_code, 202)
        self.link.handle_line("ENC,10,-10,10,-10")     # fresh encoders (READY cleared them)
        self.assertEqual(self.post(c, "/api/arm/init", {"confirm": True}).status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"ARMPOSE,INIT\n")
        self.assertEqual(self.post(c, "/api/arm/teach-start",
                                   {"confirm": True, "angles": [41, 103, 90, 90, 85]}).status_code, 202)
        self.arm("PARTIAL", [41, 103, 90, 90, 85])
        self.assertEqual(self.post(c, "/api/arm/init", {"confirm": True}).status_code, 202)

    def test_arm_is_null_after_disconnect(self):
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        self.assertEqual(self.link.snapshot()["arm"]["state"], "INITIALIZED")
        self.link._reset_session()                       # what a disconnect / READY does
        self.assertIsNone(self.link.snapshot()["arm"])

    def test_link_reset_clears_arm_on_every_transport_drop(self):
        # Every transport failure path calls _reset_session(); verify each clears arm.
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        self.link._reset_session()
        self.assertIsNone(self.link.snapshot()["arm"])
        self.arm("PARTIAL", [41, 103, 0, 0, 0])
        self.link.port = None                            # what _run()'s except block does
        self.link._reset_session()
        self.assertIsNone(self.link.snapshot()["arm"])

    def test_status_reports_arm_object(self):
        c = self.client()
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        arm = c.get("/api/status").get_json()["arm"]
        self.assertEqual(arm, {"state": "INITIALIZED", "angles": [48, 98, 65, 90, 85]})

    # ---- travel gate ----------------------------------------------------
    def test_select_requires_arm_pose_when_enabled(self):
        c = self.travel_client(env={"AGRIGUARD_REQUIRE_ARM_POSE": "1"})
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)
        self.arm("INITIALIZED", [45, 100, 65, 90, 85])           # wrong pose
        r = self.navigate(c, plant_id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["error"], "Arm not in travel pose")
        self.assertEqual(c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "MAPPED")

    def test_select_requires_arm_pose_when_arm_missing(self):
        c = self.travel_client(env={"AGRIGUARD_REQUIRE_ARM_POSE": "1"})
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)
        r = self.navigate(c, plant_id)
        self.assertEqual(r.status_code, 409)

    def test_select_allowed_at_start_pose(self):
        c = self.travel_client(env={"AGRIGUARD_REQUIRE_ARM_POSE": "1"})
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)
        self.arm("INITIALIZED", [48, 98, 65, 90, 85])
        r = self.navigate(c, plant_id)
        self.assertEqual(r.status_code, 201)

    def test_select_unaffected_when_gate_off(self):
        c = self.travel_client()
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)
        r = self.navigate(c, plant_id)
        self.assertEqual(r.status_code, 201)          # no arm telemetry, gate off

    def test_mapping_does_not_need_travel_or_the_arm_pose(self):
        c = self.travel_client(env={"AGRIGUARD_REQUIRE_ARM_POSE": "1"})
        pid, cid = self.setup_ready_to_select(c)
        plant_id = self.map_plant(c, pid, cid)        # no arm telemetry at all
        self.assertEqual(c.get("/api/status").get_json()["setup"]["plants"][0]["status"], "MAPPED")
        self.assertIsNone(c.get("/api/travel/status").get_json()["job"])


if __name__ == "__main__":
    unittest.main()



