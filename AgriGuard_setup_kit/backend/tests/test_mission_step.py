"""Operator-stepped patrol: manual mode, one-stage advance, HTTP routes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard.mission import FullMissionPlayer, MissionError


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class ManualMissionTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.p = FullMissionPlayer(clock=self.clock)

    def test_default_is_not_manual(self):
        self.assertFalse(self.p.manual)
        self.assertFalse(self.p.snapshot()["manual"])

    def test_manual_mode_never_auto_advances(self):
        self.p.set_manual(True)
        self.p.start()
        start = self.p.snapshot()
        self.clock.t += 10_000            # far past every timer
        self.assertEqual(self.p.poll()["stage"], start["stage"])
        self.assertEqual(self.p.poll()["stage_index"], start["stage_index"])

    def test_auto_mode_still_advances(self):
        self.p.start()
        self.clock.t += 2.0
        self.assertNotEqual(self.p.poll()["stage_index"], 0)

    def test_step_advances_exactly_one_stage(self):
        self.p.set_manual(True)
        self.p.start()
        first = self.p.snapshot()["stage_index"]
        second = self.p.advance()["stage_index"]
        self.assertEqual(second, first + 1)
        # A poll right after a step must not move it again.
        self.assertEqual(self.p.poll()["stage_index"], second)
        third = self.p.advance()["stage_index"]
        self.assertEqual(third, second + 1)

    def test_step_ignores_the_timer(self):
        self.p.set_manual(True)
        self.p.start()
        self.clock.t += 0.1              # well before next_change
        self.assertEqual(self.p.advance()["stage_index"], 1)

    def test_step_before_start_is_refused(self):
        with self.assertRaises(MissionError) as e:
            self.p.advance()
        self.assertEqual(e.exception.status, 409)

    def test_step_after_completion_is_refused(self):
        self.p.set_manual(True)
        self.p.start()
        for _ in range(20):
            if self.p.state == "COMPLETED":
                break
            self.p.advance()
        self.assertEqual(self.p.state, "COMPLETED")
        with self.assertRaises(MissionError):
            self.p.advance()

    def test_step_resumes_a_paused_mission(self):
        self.p.set_manual(True)
        self.p.start()
        self.p.pause()
        before = self.p.snapshot()["stage_index"]
        self.assertEqual(self.p.advance()["stage_index"], before + 1)
        self.assertEqual(self.p.state, "RUNNING")

    def test_manual_flag_is_restored_after_a_step(self):
        self.p.set_manual(True)
        self.p.start()
        self.p.advance()
        self.assertTrue(self.p.manual)
        self.assertTrue(self.p.snapshot()["manual"])


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "flask not installed")
class MissionStepApiTests(unittest.TestCase):
    def make(self):
        import tempfile
        from app import create_app
        from agriguard.camera import NoCamera
        from agriguard.link import ArduinoLink
        from agriguard.store import SetupStore
        d = tempfile.mkdtemp(prefix="agri_step_")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        app = create_app(ArduinoLink("NOPORT"), SetupStore(d), NoCamera(), dev_upload=False)
        return app.test_client(), {"Origin": "http://localhost"}

    def test_step_requires_same_origin(self):
        c, h = self.make()
        self.assertEqual(c.post("/api/mission/step", json={}).status_code, 403)

    def test_step_before_start_409(self):
        c, h = self.make()
        self.assertEqual(c.post("/api/mission/step", headers=h, json={}).status_code, 409)

    def test_autoplay_off_then_step(self):
        c, h = self.make()
        r = c.post("/api/mission/autoplay", headers=h, json={"on": False})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["manual"])
        self.assertEqual(c.post("/api/mission/start", headers=h, json={}).status_code, 202)
        before = c.get("/api/mission/status").get_json()["stage_index"]
        r = c.post("/api/mission/step", headers=h, json={})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.get_json()["status"], "STEPPED")
        self.assertEqual(r.get_json()["mission"]["stage_index"], before + 1)
        # Status polling in manual mode must not advance on its own.
        c.get("/api/mission/status")
        self.assertEqual(c.get("/api/mission/status").get_json()["stage_index"], before + 1)

    def test_autoplay_rejects_non_boolean(self):
        c, h = self.make()
        self.assertEqual(c.post("/api/mission/autoplay", headers=h, json={"on": "no"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
