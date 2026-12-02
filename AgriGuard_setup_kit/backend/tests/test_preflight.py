import unittest
from agriguard.preflight import run_preflight, failing_blockers, command_is_gated


def good():
    return {"connected": True, "last_rx_age": 0.1, "firmware_verified": True, "latched": False,
            "encoders": {"fresh": True}, "caps": {"STRAFE": 0, "TOF": 0, "GRIP": 0},
            "arm": None, "camera": "gstreamer-csi", "ready_count": 1}


def st(r, cid):
    return {c["id"]: c["state"] for c in r["checks"]}[cid]


class T(unittest.TestCase):
    def run_(self, s=None, cam=None):
        return run_preflight(s or good(), cam or {"kind": "gstreamer-csi"}, 0.0)

    def test_all_pass(self):
        r = self.run_()
        self.assertTrue(r["blocking_ok"]); self.assertTrue(r["ok"])
        self.assertEqual(st(r, "tof"), "not_fitted"); self.assertEqual(st(r, "arm"), "not_fitted")

    def test_stale_serial(self):
        s = good(); s["last_rx_age"] = 5.0
        r = self.run_(s); self.assertFalse(r["blocking_ok"]); self.assertEqual(failing_blockers(r), ["serial_link"])

    def test_disconnected(self):
        s = good(); s["connected"] = False
        self.assertEqual(st(self.run_(s), "serial_link"), "fail")

    def test_unverified_firmware(self):
        s = good(); s["firmware_verified"] = False
        result = self.run_(s)
        self.assertNotIn("firmware", [c["id"] for c in result["checks"]])
        self.assertEqual(failing_blockers(result), [])

    def test_stale_encoders_warn_but_do_not_block_motion(self):
        s = good(); s["encoders"] = {"fresh": False}
        result = self.run_(s)
        self.assertEqual(st(result, "encoders"), "warn")
        self.assertEqual(failing_blockers(result), [])

    def test_latched(self):
        s = good(); s["latched"] = True
        r = self.run_(s); self.assertEqual(failing_blockers(r), ["latch"])

    def test_stale_encoders(self):
        s = good(); s["encoders"] = {"fresh": False}
        self.assertEqual(failing_blockers(self.run_(s)), [])

    def test_camera_none_warns_not_blocks(self):
        s = good(); s["camera"] = "none"
        r = self.run_(s, {"kind": "none"})
        self.assertEqual(st(r, "camera"), "warn"); self.assertTrue(r["blocking_ok"]); self.assertFalse(r["ok"])

    def test_camera_error_warns(self):
        r = self.run_(None, {"kind": "gstreamer-csi", "last_error": "busy"})
        self.assertEqual(st(r, "camera"), "warn"); self.assertTrue(r["blocking_ok"])

    def test_caps_pass(self):
        s = good(); s["caps"] = {"STRAFE": 1, "TOF": 1, "GRIP": 1}
        r = self.run_(s)
        self.assertEqual([st(r, k) for k in ("strafe", "tof", "grip")], ["pass"] * 3)

    def test_restart_warns(self):
        s = good(); s["ready_count"] = 2
        r = self.run_(s); self.assertEqual(st(r, "restart"), "warn"); self.assertTrue(r["blocking_ok"])

    def test_empty_snapshot_does_not_crash(self):
        r = run_preflight({}, {}, 0.0); self.assertFalse(r["blocking_ok"])

    def test_gating_rules(self):
        for c in ("ARM", "MOVE,F", "move,b", " MOVE,F,300"):
            self.assertTrue(command_is_gated(c), c)
        for c in ("STOP", "RESET", "PING", ""):
            self.assertFalse(command_is_gated(c), c)


if __name__ == "__main__":
    unittest.main()
