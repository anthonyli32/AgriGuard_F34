"""HTTP-level preflight gating tests. Fake serial port only: no hardware."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import create_app
from agriguard.link import ArduinoLink
from agriguard.store import SetupStore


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
        raise RuntimeError("not used")


class PreflightApiCase(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.clock = Clock()
        self.link = ArduinoLink("NOPORT", clock=self.clock)
        self.link.port = FakePort()
        self.link.last_rx = self.clock.t
        self.link.handle_line("INFO,AGRIGUARD_SETUP,1")
        self.h = {"Origin": "http://localhost"}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def client(self, **kw):
        return create_app(self.link, SetupStore(self.d), StubCamera(), **kw).test_client()

    def healthy(self):
        """Fake link in a state where preflight passes."""
        self.link.handle_line("ENC,10,-10,10,-10")
        self.assertEqual(self.link.send("RESET")[1], "SENT")   # ensure port is writable

    def post(self, c, url, body=None):
        return c.post(url, headers=self.h, json=body or {})

    # ---- healthy path ---------------------------------------------------
    def test_healthy_arm_move_stop_reset_accepted(self):
        self.healthy()
        c = self.client(dev_commands=True)
        self.assertEqual(self.post(c, "/api/command", {"command": "ARM"}).status_code, 202)
        self.link.handle_line("ACK,ARM")        # link gate requires armed for MOVE
        self.assertEqual(self.post(c, "/api/command", {"command": "MOVE,F,250"}).status_code, 202)
        self.assertEqual(self.post(c, "/api/command", {"command": "STOP"}).status_code, 202)
        self.assertEqual(self.post(c, "/api/command", {"command": "RESET"}).status_code, 202)

    def test_healthy_arm_via_route_is_what_writes_arm(self):
        # ARM must reach the serial port when preflight passes (no startup traffic).
        self.healthy()
        c = self.client()
        self.link.port.out[:] = []
        r = self.post(c, "/api/command", {"command": "ARM"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out, [b"ARM\n"])

    def test_healthy_preflight_route_and_status(self):
        self.healthy()
        c = self.client()
        r = c.get("/api/preflight")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body["blocking_ok"])
        self.assertIn("checks", body)
        self.assertIn("camera", [x["id"] for x in body["checks"]])
        st = c.get("/api/status").get_json()
        self.assertEqual(st["preflight"], {"ok": body["ok"], "blocking_ok": True})

    # ---- blocked states -------------------------------------------------
    def block_latched(self):
        self.healthy()
        self.link.handle_line("STOPPED,USER")

    def block_stale_rx(self):
        self.healthy()
        self.clock.t += 10.0

    def block_unverified(self):
        self.link.handle_line("ENC,10,-10,10,-10")
        self.link.handle_line("READY,LOCKED_DEFAULT")

    def block_stale_encoders(self):
        self.healthy()
        self.clock.t += 2.0          # > ENC_FRESH_S but < RX_STALE_S

    BLOCKERS = (("latched", block_latched, "latch"),
                ("stale_rx", block_stale_rx, "serial_link"))

    def test_blocked_arm_and_move_are_409(self):
        for name, setup, cid in self.BLOCKERS:
            self.setUp()
            setup(self)
            c = self.client(dev_commands=True)
            before = len(self.link.port.out)
            for cmd in ("ARM", "MOVE,F,250"):
                r = self.post(c, "/api/command", {"command": cmd})
                self.assertEqual(r.status_code, 409, (name, cmd))
                self.assertTrue(r.get_json()["error"].startswith("Preflight failed:"))
                self.assertIn(cid, r.get_json()["failing"], (name, cmd))
            self.assertEqual(len(self.link.port.out), before, "%s: nothing may be written" % name)

    def test_stop_and_reset_never_gated(self):
        for name, setup, cid in self.BLOCKERS:
            self.setUp()
            setup(self)
            c = self.client()
            self.assertEqual(self.post(c, "/api/command", {"command": "STOP"}).status_code, 202, name)
            r = self.post(c, "/api/command", {"command": "RESET"})
            # Preflight never gates RESET/STOP. The pre-existing link policy still
            # applies: STOP is exempt from freshness checks, while RESET needs
            # fresh serial replies.
            if name == "stale_rx":
                self.assertEqual(r.status_code, 409, name)
                self.assertIn("Serial stale", r.get_json()["error"])
            else:
                self.assertEqual(r.status_code, 202, name)

    def test_blocked_step_endpoint_is_409(self):
        self.setUp()
        self.healthy()
        c = self.client()
        self.assertEqual(self.post(c, "/api/setup", {"name": "pf"}).status_code, 201)
        self.assertEqual(self.post(c, "/api/setup/home").status_code, 200)
        self.link.handle_line("STOPPED,USER")            # latch -> blocking
        r = self.post(c, "/api/setup/step", {"direction": "F"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["failing"], ["latch"])

    def test_blocked_step_endpoint_healthy_is_202(self):
        self.setUp()
        self.healthy()
        c = self.client()
        self.post(c, "/api/setup", {"name": "pf2"})
        self.post(c, "/api/setup/home")
        self.link.handle_line("ACK,ARM")        # link gate requires armed for MOVE
        r = self.post(c, "/api/setup/step", {"direction": "F"})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.link.port.out[-1], b"MOVE,F,250\n")


if __name__ == "__main__":
    unittest.main()
