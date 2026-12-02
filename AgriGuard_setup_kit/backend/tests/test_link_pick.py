"""Run AFTER applying docs/PATCHES.md to agriguard/link.py."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard.link import ArduinoLink


class FakePort(object):
    def __init__(self): self.out = []
    def write(self, b): self.out.append(b)


class Clock(object):
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def make():
    clk = Clock(); l = ArduinoLink("x", clock=clk); l.port = FakePort(); l.last_rx = clk.t
    l.handle_line("INFO,AGRIGUARD_SETUP,1")
    return l, clk


class PickLinkTests(unittest.TestCase):
    def test_tof_snapshot_and_staleness(self):
        l, clk = make()
        self.assertIsNone(l.snapshot()["tof"])
        l.handle_line("TOF,87,0")
        t = l.snapshot()["tof"]; self.assertEqual((t["mm"], t["status"], t["fresh"]), (87, 0, True))
        clk.t += 2; self.assertFalse(l.snapshot()["tof"]["fresh"])
    def test_tof_ignored_garbage(self):
        l, _ = make(); l.handle_line("TOF,999,0"); l.handle_line("TOF,x,y")
        self.assertIsNone(l.snapshot()["tof"])
    def test_caps_gate_strafe(self):
        l, _ = make(); l.handle_line("ACK,ARM")
        self.assertFalse(l.send("MOVE,R,100")[0])
        l.handle_line("CAPS,STRAFE=1,TOF=1,GRIP=0")
        self.assertEqual(l.snapshot()["caps"], {"STRAFE": 1, "TOF": 1, "GRIP": 0})
        self.assertTrue(l.send("MOVE,R,100")[0]); self.assertTrue(l.send("MOVE,F,100")[0])
        self.assertFalse(l.send("MOVE,R,9999")[0])
    def test_strafe_requires_arm(self):
        l, _ = make(); l.handle_line("CAPS,STRAFE=1,TOF=0,GRIP=0")
        self.assertFalse(l.send("MOVE,L,100")[0])
    def test_grip_gating(self):
        l, _ = make()
        self.assertFalse(l.send("GRIP,STOP")[0])
        l.handle_line("CAPS,STRAFE=0,TOF=0,GRIP=1")
        self.assertTrue(l.send("GRIP,STOP")[0])
        self.assertFalse(l.send("GRIP,JOINT,1,100")[0])      # not armed
        l.handle_line("ACK,ARM"); self.assertTrue(l.send("GRIP,JOINT,1,100")[0])
        l.handle_line("STOPPED,USER"); self.assertFalse(l.send("GRIP,JOINT,1,100")[0])
    def test_armpos_and_reboot_reset(self):
        l, _ = make(); l.handle_line("CAPS,STRAFE=1,TOF=1,GRIP=1"); l.handle_line("TOF,50,0")
        # snapshot()["arm"] is now {"state": ..., "angles": [...]} (was a bare list).
        l.handle_line("ARMPOS,41,103,90,90,85"); self.assertEqual(l.snapshot()["arm"]["angles"][1], 103)
        l.handle_line("READY,AGRIGUARD_SETUP,1")
        s = l.snapshot(); self.assertIsNone(s["caps"]); self.assertIsNone(s["tof"]); self.assertIsNone(s["arm"])

if __name__ == "__main__":
    unittest.main()
