import io, json, os, shutil, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard import protocol as P
from agriguard.link import ArduinoLink
from agriguard.store import SetupStore, StoreError, jpeg_size, validate_box

def tiny_jpeg(w=640, h=480):
    return (b"\xff\xd8\xff\xc0\x00\x0b\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
            + b"\x01\x01\x11\x00\xff\xd9")

class FakePort(object):
    def __init__(self): self.out = []
    def write(self, b): self.out.append(b)

class FakeSerialModule(object):
    """Stands in for the serial module: rejects exclusive= the way older
    pyserial builds do, and records the keyword arguments of each call."""
    def __init__(self, exc):
        self.exc = exc
        self.calls = []
    def Serial(self, *a, **kw):
        self.calls.append(dict(kw))
        if "exclusive" in kw:
            raise self.exc
        return "FAKE_PORT"

class Clock(object):
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t

def make_link():
    clk = Clock(); l = ArduinoLink("x", clock=clk); l.port = FakePort(); l.last_rx = clk.t
    return l, clk

class ProtocolTests(unittest.TestCase):
    def test_enc_parse(self):
        self.assertEqual(P.parse_line("ENC,1,-2,3,-4")["raw"], [1, -2, 3, -4])
    def test_caps_accepts_spin_and_strafe(self):
        parsed = P.parse_line("CAPS,STRAFE=1,SPIN=1,TOF=1,GRIP=0,ARM=1,FTOF=1")
        self.assertEqual(parsed["type"], "caps")
        self.assertEqual(parsed["caps"]["STRAFE"], 1)
        self.assertEqual(parsed["caps"]["SPIN"], 1)
    def test_spin_commands_require_spin_capability(self):
        self.assertFalse(P.command_allowed("SPIN,L,250"))
        self.assertTrue(P.command_allowed("SPIN,L,250", {"SPIN": 1}))
        self.assertTrue(P.command_allowed("SPIN,R,250", {"SPIN": 1}))
        self.assertFalse(P.command_allowed("SPIN,L,251", {"SPIN": 1}))
    def test_hold_drive_commands(self):
        self.assertTrue(P.command_allowed("DRIVE,STOP"))
        self.assertTrue(P.command_allowed("DRIVE,START,F", {"SPIN": 1}))
        self.assertTrue(P.command_allowed("DRIVE,START,L", {"STRAFE": 1}))
        self.assertTrue(P.command_allowed("DRIVE,START,SPIN_L", {"SPIN": 1}))
        self.assertFalse(P.command_allowed("DRIVE,START,L"))
        self.assertFalse(P.command_allowed("DRIVE,START,SPIN_L"))
    def test_enc_invalid(self):
        for bad in ("ENC,1,2,3", "ENC,a,b,c,d", "ENC,1,2,3,4,5", "ENC,99999999999,0,0,0"):
            self.assertEqual(P.parse_line(bad)["type"], "invalid")
    def test_normalize_one_revolution(self):
        mm = P.normalize([331, -328.4, 332.4, -330.4])
        for v in mm: self.assertAlmostEqual(v, P.MM_PER_REV, places=6)
    def test_baseline(self):
        mm = P.normalize([431, -228, 432, -230], [100, -100, 100, -100])
        self.assertTrue(all(v > 0 for v in mm))

class LinkTests(unittest.TestCase):
    def test_full_caps_recovers_missed_ready_handshake(self):
        link, _ = make_link()
        link.handle_line("CAPS,STRAFE=1,SPIN=1,TOF=1,GRIP=0,ARM=1,FTOF=1")
        self.assertTrue(link.verified)
        self.assertIn("CAPS verified", link.firmware_note)

    def test_receive_watchdog_uses_link_clock(self):
        l, clock = make_link()
        self.assertFalse(l._receive_watchdog_expired())
        clock.t += l.RECEIVE_WATCHDOG_S + 0.1
        self.assertTrue(l._receive_watchdog_expired())

    def test_reconnect_timing_is_stable_not_hot_loop(self):
        l, _ = make_link()
        self.assertGreaterEqual(l.READY_SETTLE_S, 2.0)
        self.assertGreaterEqual(l.RECEIVE_WATCHDOG_S, 5.0)
        self.assertLessEqual(l.RECONNECT_DELAY_S, 0.5)
        self.assertGreaterEqual(l.RECONNECT_MAX_DELAY_S, 5.0)

    def test_commands_require_fresh_serial_but_not_firmware_identity(self):
        l, _ = make_link()
        self.assertTrue(l.send("ARM")[0])
        self.assertFalse(l.send("MOVE,F")[0])
        l.handle_line("ACK,ARM")
        self.assertTrue(l.send("MOVE,F")[0])
        self.assertTrue(l.send("STOP")[0])
    def test_pump_commands_supported_and_bad_commands_rejected(self):
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1")
        for c in ("PUMP_WATER", "PUMP_TREAT", "PUMP_BOTH"):
            self.assertTrue(l.send(c)[0])
        for c in ("WATER,200", "TREAT,200", "MOVE,F,9999", "FOO"):
            self.assertFalse(l.send(c)[0])
    def test_wrong_firmware_is_informational(self):
        l, _ = make_link(); l.handle_line("READY,LOCKED_DEFAULT")
        self.assertFalse(l.verified); self.assertTrue(l.send("ARM")[0])
    def test_arm_then_move_flow(self):
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1")
        self.assertFalse(l.send("MOVE,F")[0])
        self.assertTrue(l.send("ARM")[0]); self.assertFalse(l.send("MOVE,F")[0])
        l.handle_line("ACK,ARM"); self.assertTrue(l.send("MOVE,F")[0])
        l.handle_line("ACK,MOVE,F"); self.assertFalse(l.send("MOVE,F")[0])
        l.handle_line("DONE,MOVE"); self.assertTrue(l.send("MOVE,B")[0])
    def test_stop_latches_and_reset_clears(self):
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1"); l.handle_line("ACK,ARM")
        l.handle_line("STOPPED,USER")
        self.assertTrue(l.latched and not l.armed); self.assertFalse(l.send("ARM")[0])
        l.handle_line("ACK,RESET"); self.assertTrue(l.send("ARM")[0])
    def test_board_restart_clears_state(self):
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1"); l.handle_line("ACK,ARM")
        l.handle_line("ENC,1,2,3,4"); l.handle_line("READY,AGRIGUARD_SETUP,1")
        self.assertFalse(l.armed); self.assertIsNone(l.enc_raw); self.assertTrue(l.verified)
    def test_stale_serial_blocks_motion(self):
        l, clk = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1"); l.handle_line("ACK,ARM")
        clk.t += 10; self.assertFalse(l.send("MOVE,F")[0])
    def test_encoder_staleness_and_zero(self):
        l, clk = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1"); l.handle_line("ENC,10,-10,10,-10")
        self.assertTrue(l.encoder_snapshot()["fresh"]); self.assertTrue(l.zero_encoders())
        clk.t += 5; self.assertFalse(l.encoder_snapshot()["fresh"]); self.assertFalse(l.zero_encoders())
    def test_enc_ignored_before_verification(self):
        l, _ = make_link(); l.handle_line("ENC,1,2,3,4"); self.assertIsNone(l.enc_raw)
    def test_latched_error_syncs_local_state(self):
        # The board can latch without the app seeing STOPPED (lost line, or the
        # app started after the timeout). ARM_DENIED,LATCHED must latch locally
        # so the UI stops offering Arm and tells the user to Reset.
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1")
        l.handle_line("ERR,ARM_DENIED,LATCHED")
        self.assertTrue(l.latched); self.assertFalse(l.armed)
        self.assertFalse(l.send("ARM")[0])
        l.handle_line("ACK,RESET"); self.assertFalse(l.latched)
        self.assertTrue(l.send("ARM")[0])
    def test_busy_error_blocks_second_move(self):
        # BUSY means the board is still inside a pulse: mirror it locally so a
        # second MOVE cannot be offered (pulses must not overlap).
        l, _ = make_link(); l.handle_line("INFO,AGRIGUARD_SETUP,1"); l.handle_line("ACK,ARM")
        self.assertTrue(l.send("MOVE,F")[0])
        l.handle_line("ERR,MOVE_DENIED,BUSY")
        self.assertTrue(l.moving); self.assertFalse(l.send("MOVE,B")[0])
        l.handle_line("DONE,MOVE"); self.assertFalse(l.moving)
        self.assertTrue(l.send("MOVE,B")[0])
    def test_open_falls_back_when_exclusive_is_rejected(self):
        # pyserial builds that reject the exclusive keyword raise instead of
        # ignoring it; the fallback must still open, without exclusive.
        for exc in (TypeError("unexpected keyword argument 'exclusive'"),
                    ValueError("exclusive not supported")):
            mod = FakeSerialModule(exc)
            previous = sys.modules.get("serial")
            sys.modules["serial"] = mod
            try:
                l = ArduinoLink("NOPORT")
                self.assertEqual(l._open(), "FAKE_PORT")
            finally:
                if previous is None:
                    sys.modules.pop("serial", None)
                else:
                    sys.modules["serial"] = previous
            self.assertEqual(len(mod.calls), 2)
            self.assertIn("exclusive", mod.calls[0])
            self.assertNotIn("exclusive", mod.calls[1])
            self.assertEqual(mod.calls[1]["timeout"], 0.2)
    def test_open_falls_back_when_exclusive_unsupported(self):
        import types
        calls = []
        def fake_serial(*a, **kw):
            calls.append(kw)
            if "exclusive" in kw:
                raise ValueError("exclusive not supported")
            return object()
        fake = types.ModuleType("serial"); fake.Serial = fake_serial
        sys.modules["serial"] = fake
        try:
            self.assertIsNotNone(ArduinoLink("COMX")._open())
        finally:
            del sys.modules["serial"]
        self.assertEqual(len(calls), 2)

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.s = SetupStore(self.d); self.n = 1
    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)
    def photo(self): return self.s.save_photo(tiny_jpeg(), "camera")["photo_id"]
    def cand(self, box=None, cls="strawberry", conf=0.9):
        d = {"candidate_id": "cand_%012x" % self.n, "cls": cls, "conf": conf}
        d.update(box or {"x": 0, "y": 0, "w": .5, "h": .5})
        self.n += 1
        return d
    def arrived(self, plant_id):
        return self.s.complete_travel(plant_id, self.photo(), {"x_mm": 1, "y_mm": 2, "heading_deg": 0,
                                                               "source": "encoder_odometry", "valid": False})
    def test_jpeg_size(self): self.assertEqual(jpeg_size(tiny_jpeg(800, 600)), (800, 600))
    def test_reject_non_jpeg_and_tiny(self):
        with self.assertRaises(StoreError): self.s.save_photo(b"notajpeg", "x")
        with self.assertRaises(StoreError): self.s.save_photo(tiny_jpeg(10, 10), "x")
    def test_create_plant_requires_setup(self):
        with self.assertRaises(StoreError): self.s.create_plant(self.photo(), self.cand())
    def test_plant_roundtrip_and_reload(self):
        sid = self.s.create_setup("t")["id"]; pid = self.photo()
        self.s.set_capture(pid)
        p = self.s.create_plant(pid, self.cand({"x": .1, "y": .1, "w": .3, "h": .3}))
        self.assertEqual(p["name"], "Plant 1"); self.assertEqual(p["id"], "plant_001")
        self.assertEqual(p["selected_photo_id"], pid); self.assertIsNone(p["arrival_photo_id"])
        self.assertEqual(p["status"], "MAPPED")      # mapping does not travel
        self.assertEqual(p["class"], "strawberry")
        self.assertAlmostEqual(p["confidence"], .9); self.assertIsNone(p["relative_pose"])
        s2 = SetupStore(self.d); self.assertEqual(len(s2.load_setup(sid)["plants"]), 1)
        self.assertEqual(len(s2.resume_latest()["plants"]), 1)
    def test_capture_is_frozen_until_plants_are_deleted(self):
        self.s.create_setup()
        a = self.photo()
        self.assertEqual(self.s.set_capture(a)["photo_id"], a)
        self.s.create_plant(a, self.cand())
        b = self.photo()
        with self.assertRaises(StoreError) as e: self.s.set_capture(b)
        self.assertEqual(e.exception.status, 409)
        self.assertEqual(self.s.current()["capture"]["photo_id"], a)
        with self.assertRaises(StoreError): self.s.create_plant(b, self.cand())   # not the frozen frame
    def test_default_names_and_ids_are_sequential(self):
        self.s.create_setup(); pid = self.photo()
        a = self.s.create_plant(pid, self.cand()); b = self.s.create_plant(pid, self.cand())
        self.assertEqual((a["name"], a["id"]), ("Plant 1", "plant_001"))
        self.assertEqual((b["name"], b["id"]), ("Plant 2", "plant_002"))
    def test_candidate_must_be_server_issued(self):
        self.s.create_setup(); pid = self.photo()
        for bad in (None, {}, {"candidate_id": "nope", "cls": "x", "conf": .9,
                               "x": 0, "y": 0, "w": .5, "h": .5},
                    dict(self.cand(), cls=""), dict(self.cand(), conf=2)):
            with self.assertRaises(StoreError): self.s.create_plant(pid, bad)
    def test_box_validation(self):
        for bad in ({"x":-1,"y":0,"w":.5,"h":.5}, {"x":.6,"y":0,"w":.5,"h":.5}, {"x":0,"y":0,"w":0,"h":.5},
                    {"x":0,"y":0,"w":float("nan"),"h":.5}, {"x":0,"y":0,"w":True,"h":.5}, [], None):
            with self.assertRaises(StoreError): validate_box(bad)
    def test_bad_ids_blocked(self):
        for bad in ("../../etc/passwd", "photo_zz", ""):
            with self.assertRaises(StoreError): self.s.photo_path(bad)
        with self.assertRaises(StoreError): self.s.load_setup("../x")
    def test_unknown_photo_rejected(self):
        self.s.create_setup()
        with self.assertRaises(StoreError):
            self.s.create_plant("photo_000000000000", self.cand())
    def test_finish_makes_readonly(self):
        self.s.create_setup()
        with self.assertRaises(StoreError): self.s.finish()
        pid = self.photo(); p = self.s.create_plant(pid, self.cand())
        self.s.finish()                                       # a MAPPED plant can finish
        with self.assertRaises(StoreError): self.s.create_plant(pid, self.cand())
    def test_finish_blocked_while_a_plant_is_travelling(self):
        self.s.create_setup(); pid = self.photo(); p = self.s.create_plant(pid, self.cand())
        self.s.mark_mapped(p["id"])                           # operator navigation started
        with self.assertRaises(StoreError): self.s.finish()
        self.arrived(p["id"])
        self.s.finish()
    def test_finish_blocks_on_in_memory_travel_id(self):
        # The stored plant is ARRIVED, but the caller knows a job is still live.
        self.s.create_setup(); pid = self.photo(); p = self.s.create_plant(pid, self.cand())
        self.s.mark_mapped(p["id"])
        self.arrived(p["id"])
        with self.assertRaises(StoreError): self.s.finish([p["id"]])
        self.assertEqual(self.s.current()["status"], "in_progress")
        self.s.finish()
        self.assertEqual(self.s.current()["status"], "finished")
    def test_current_returns_a_snapshot(self):
        self.s.create_setup("snap"); pid = self.photo()
        p = self.s.create_plant(pid, self.cand())
        snap = self.s.current()
        snap["name"] = "hacked"
        snap["plants"][0]["name"] = "hacked"
        snap["plants"].append({"id": "plant_999"})
        fresh = self.s.current()
        self.assertEqual(fresh["name"], "snap")
        self.assertEqual(fresh["plants"][0]["name"], p["name"])
        self.assertEqual(len(fresh["plants"]), 1)
    def _two(self):
        self.s.create_setup(); pid = self.photo(); box = {"x":0,"y":0,"w":.5,"h":.5}
        a = self.s.create_plant(pid, self.cand(box)); b = self.s.create_plant(pid, self.cand(box))
        return a, b, pid, box
    def test_rename_ok_and_case_change(self):
        a, b, _, _ = self._two()
        self.assertEqual(self.s.rename_plant(a["id"], "  Gamma ")["name"], "Gamma")
        self.assertEqual(self.s.rename_plant(a["id"], "GAMMA")["name"], "GAMMA")
    def test_rename_rejects_duplicate_bad_id_missing(self):
        a, b, _, _ = self._two()
        with self.assertRaises(StoreError): self.s.rename_plant(a["id"], "plant 2")
        with self.assertRaises(StoreError): self.s.rename_plant("bad", "X")
        with self.assertRaises(StoreError): self.s.rename_plant("plant_999", "X")
        with self.assertRaises(StoreError): self.s.rename_plant(a["id"], "")
    def test_delete_persists_and_ids_not_reused(self):
        a, b, pid, box = self._two()
        self.s.delete_plant(a["id"])
        c = self.s.create_plant(pid, self.cand(box))
        self.assertEqual(c["id"], "plant_003")
        sid = self.s.current()["id"]
        self.assertEqual([p["name"] for p in SetupStore(self.d).load_setup(sid)["plants"]], ["Plant 2", "Plant 3"])
        with self.assertRaises(StoreError): self.s.delete_plant(a["id"])
    def test_ids_not_reused_after_deleting_highest(self):
        self.s.create_setup(); pid = self.photo()
        a = self.s.create_plant(pid, self.cand())
        self.s.delete_plant(a["id"])
        self.assertEqual(self.s.create_plant(pid, self.cand())["id"], "plant_002")
    def test_travel_lifecycle_and_validation(self):
        self.s.create_setup(); pid = self.photo()
        p = self.s.create_plant(pid, self.cand())
        with self.assertRaises(StoreError):
            self.s.complete_travel(p["id"], self.photo(), {"x_mm": 0}, None)   # MAPPED, not travelling
        p = self.s.mark_mapped(p["id"])
        with self.assertRaises(StoreError):
            self.s.complete_travel(p["id"], self.photo(), {"x_mm": 0}, None)   # invalid pose
        q = self.s.complete_travel(
            p["id"], self.photo(), {"x_mm": 12.5, "y_mm": -3, "heading_deg": 5,
                                    "source": "encoder_odometry", "valid": False},
            {"box": p["box"], "tof_mm": 87})
        self.assertEqual(q["status"], "ARRIVED"); self.assertEqual(q["approach"]["tof_mm"], 87)
        self.assertFalse(q["relative_pose"]["valid"])
        with self.assertRaises(StoreError): self.s.complete_travel(p["id"], self.photo(),
                                                                  {"x_mm": 0, "y_mm": 0, "heading_deg": 0,
                                                                   "source": "x", "valid": True})
    def test_abort_fail_and_orphan(self):
        self.s.create_setup(); pid = self.photo()
        a = self.s.mark_mapped(self.s.create_plant(pid, self.cand())["id"])
        b = self.s.mark_mapped(self.s.create_plant(pid, self.cand())["id"])
        c = self.s.mark_mapped(self.s.create_plant(pid, self.cand())["id"])
        self.assertEqual(self.s.abort_travel(a["id"])["status"], "ABORTED")
        self.assertEqual(self.s.fail_travel(b["id"], "camera")["status"], "FAILED")
        self.assertEqual(self.s.orphan_traveling(), 1)
        self.assertEqual(self.s.plant(c["id"])["status"], "FAILED")
        self.assertIn("restarted", self.s.plant(c["id"])["error"])
    def test_edit_blocked_when_finished(self):
        a, b, _, _ = self._two()
        self.s.mark_mapped(a["id"]); self.s.mark_mapped(b["id"])
        self.arrived(a["id"]); self.arrived(b["id"])
        self.s.finish()
        with self.assertRaises(StoreError): self.s.rename_plant(a["id"], "Z")
        with self.assertRaises(StoreError): self.s.delete_plant(a["id"])

try:
    import flask  # noqa
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False

class StubCamera(object):
    """Camera adapter double for tests: never touches hardware."""
    name = "stub"
    def __init__(self):
        self.calls = 0
    def capture(self):
        self.calls += 1
        return tiny_jpeg()


class ArmCalibrationSpeedCapTests(unittest.TestCase):
    def test_calibration_sketch_uses_ten_degrees_per_second_output_gate(self):
        sketch = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "arduino", "ArmCalibration",
            "ArmCalibration.ino",
        )
        with open(sketch, "r") as source:
            code = source.read()
        self.assertIn("MAX_DEGREES_PER_SECOND = 10.0f", code)
        self.assertIn("OUTPUT_INTERVAL_MS", code)
        self.assertIn("cur[i] += (target[i] > cur[i]) ? 1 : -1", code)
        self.assertIn("servo[i].write(cur[i])", code)


class TreatmentRelayDecommissionTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.join(os.path.dirname(__file__), "..", "..")
        self.firmware = os.path.join(self.root, "firmware", "agriguard_setup")

    def test_no_treatment_relay_constant_or_d29_output(self):
        with open(os.path.join(self.firmware, "config.h"), "r") as source:
            config = source.read()
        with open(os.path.join(self.firmware, "agriguard_setup.ino"), "r") as source:
            ino = source.read()
        self.assertNotIn("TREAT_RELAY", config)
        self.assertNotIn("TREAT_RELAY", ino)
        self.assertNotIn("WATER_RELAY", config)
        self.assertNotIn("pinMode(TREAT_RELAY", ino)
        self.assertNotIn("pinMode(29", ino)
        self.assertNotIn("pinMode(D29", ino)
        self.assertNotIn("#define WATER_RELAY", config)
        self.assertNotIn("pinMode(D28", ino)
        self.assertNotIn("pinMode(28", ino)
        self.assertNotIn("pinMode(D50", ino)
        self.assertNotIn("pinMode(D51", ino)

    def test_treatment_command_has_explicit_not_configured_denial(self):
        with open(os.path.join(self.firmware, "agriguard_setup.ino"), "r") as source:
            ino = source.read()
        self.assertIn('!strncmp(s, "TREAT", 5)', ino)
        self.assertIn("ERR,TREAT_DENIED,NOT_CONFIGURED", ino)


@unittest.skipUnless(HAVE_FLASK, "flask not installed")
class AppTests(unittest.TestCase):
    def setUp(self):
        from app import create_app
        self.d = tempfile.mkdtemp(); self.link, _ = make_link()
        self.link.handle_line("INFO,AGRIGUARD_SETUP,1")
        self.cam = StubCamera()
        self.c = create_app(self.link, SetupStore(self.d), self.cam, dev_upload=False).test_client()
        self.h = {"Origin": "http://localhost"}
    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)
    def post(self, url, **kw): return self.c.post(url, headers=self.h, **kw)
    def client(self, **kw):
        from app import create_app
        camera = kw.pop("camera", self.cam)
        return create_app(self.link, SetupStore(self.d), camera, **kw).test_client()
    def test_origin_required(self):
        self.assertEqual(self.c.post("/api/command", json={"command": "STOP"}).status_code, 403)
    def test_pump_endpoint_and_commands_rejected(self):
        self.assertEqual(self.c.post("/api/pump").status_code, 403)
        self.assertEqual(self.post("/api/command", json={"command": "WATER,200"}).status_code, 403)
        self.assertEqual(self.post("/api/command", json={"command": "TREAT,200"}).status_code, 403)
    def test_command_whitelist_defaults(self):
        # Preflight gates ARM/MOVE on fresh encoders, so feed one ENC line.
        self.link.handle_line("ENC,10,-10,10,-10")
        # Allowed control commands pass the route (the fake port accepts them).
        for cmd in ("ARM", "RESET", "STOP"):
            self.assertEqual(self.post("/api/command", json={"command": cmd}).status_code, 202, cmd)
        # Motion/arm commands are refused by default, even though the link would allow them.
        self.link.handle_line("ACK,ARM")
        for cmd in ("MOVE,F", "MOVE,B,250", "MOVE,L,150", "GRIP,STOP", "GRIP,JOINT,1,100"):
            self.assertEqual(self.post("/api/command", json={"command": cmd}).status_code, 403, cmd)
        self.assertEqual(self.link.port.out, [b"ARM\n", b"RESET\n", b"STOP\n"])
    def test_command_rejects_non_string_and_unknown(self):
        for body in ({"command": 123}, {"command": None}, {}, {"command": ""}, {"command": "   "}):
            self.assertEqual(self.post("/api/command", json=body).status_code, 400, body)
        self.assertEqual(self.post("/api/command", json={"command": "FOO"}).status_code, 403)
    def test_dev_commands_enables_move_and_grip(self):
        c = self.client(dev_commands=True)
        self.link.handle_line("ENC,10,-10,10,-10")
        self.link.handle_line("CAPS,STRAFE=0,TOF=0,GRIP=1")
        self.link.handle_line("ACK,ARM")
        r = c.post("/api/command", headers=self.h, json={"command": "MOVE,F,250"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"MOVE,F,250\n")
        r = c.post("/api/command", headers=self.h, json={"command": "GRIP,STOP"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"GRIP,STOP\n")
    def test_capture_without_camera_is_error_not_fake(self):
        from app import create_app
        from agriguard.camera import NoCamera
        c = create_app(self.link, SetupStore(self.d), NoCamera(), dev_upload=False).test_client()
        self.assertEqual(c.post("/api/photo/capture", headers=self.h).status_code, 503)
    def test_capture_uses_camera_and_serves_photo(self):
        self.assertEqual(self.post("/api/setup", json={"name": "t"}).status_code, 201)
        r = self.post("/api/photo/capture")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["source"], "stub"); pid = r.get_json()["photo_id"]
        self.assertEqual(self.cam.calls, 1)
        photo = self.c.get("/api/photo/" + pid)
        self.assertEqual(photo.status_code, 200); photo.close()
        self.assertEqual(self.c.get("/api/status").get_json()["setup"]["plants"], [])
    def test_upload_unavailable_by_default(self):
        self.assertEqual(self.post("/api/photo/upload", data=tiny_jpeg(),
                                   content_type="image/jpeg").status_code, 404)
    def test_upload_dev_enabled_only(self):
        c = self.client(dev_upload=True)
        r = c.post("/api/photo/upload", headers=self.h, data=tiny_jpeg(), content_type="image/jpeg")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(c.post("/api/photo/upload", headers=self.h, data=b"x",
                                content_type="text/plain").status_code, 415)
        self.assertEqual(c.post("/api/photo/upload", headers=self.h, data=b"notajpeg",
                                content_type="image/jpeg").status_code, 400)
    def test_plant_box_endpoint_removed(self):
        self.assertEqual(self.post("/api/plants", json={"box": {"x": 0, "y": 0, "w": .5, "h": .5}}).status_code, 404)
    def test_home_requires_fresh_encoder_data(self):
        # A HOME snapshot with no encoder reading is a false record.
        self.assertEqual(self.post("/api/setup", json={"name": "h"}).status_code, 201)
        self.assertEqual(self.post("/api/setup/home").status_code, 409)
        self.link.handle_line("ENC,10,-10,10,-10")
        r = self.post("/api/setup/home")
        self.assertEqual(r.status_code, 200)
        home = r.get_json()
        self.assertIsNotNone(home["encoder_snapshot"])
        self.assertEqual(home["encoder_snapshot"]["raw"], [10, -10, 10, -10])
        self.assertIsNone(home["pose"])
    def test_status_reports_wheel_travel_not_position(self):
        self.link.handle_line("ENC,331,-328,332,-330")
        d = self.c.get("/api/status").get_json()
        self.assertNotIn("pose", d)
        enc = d["encoders"]
        self.assertEqual(enc["wheel_order"], ["LF", "RF", "LR", "RR"])
        self.assertIn("not a verified robot position", enc["note"])
        self.assertIsNone(enc["baseline"])

if __name__ == "__main__":
    unittest.main()
