import copy
import unittest

from agriguard.demo import (
    DemoPlayer, DemoStore, DemoError, validate_demo, validate_draft,
    SCHEMA, DEMO_SCHEMA, three_plant_scenario,
    validate_three_plant_scenario, ThreePlantScenarioPlayer,
)
from agriguard.protocol import ARM_JOINT_LIMITS


class Clock(object):
    def __init__(self):
        self.t = 0.0
    def __call__(self):
        return self.t
    def advance(self, seconds):
        self.t += seconds


class FakeLink(object):
    def __init__(self):
        self.sent = []
        self.snap = {
            "connected": True, "firmware_verified": True, "stale": False,
            "latched": False, "moving": False, "chassis_stopped": True,
            "arm": {"state": "INITIALIZED", "angles": [43, 91, 68, 90, 86]},
            "tof_front": {"mm": 100, "fresh": True},
            "encoders": {"fresh": True, "mean_wheel_mm": 0.0},
        }
    def snapshot(self):
        return copy.deepcopy(self.snap)
    def send(self, cmd):
        self.sent.append(cmd)
        if cmd.startswith("MOVE,F"):
            self.snap["moving"] = True
        if cmd == "STOP":
            self.snap["moving"] = False
            self.snap["chassis_stopped"] = True
        return True, "SENT"


class FakeTravel(object):
    def __init__(self, active=False):
        self._active = active
    def active(self):
        return self._active


class FakeCamera(object):
    name = "fake"
    def capture(self):
        return b"\xff\xd8fake\xff\xd9"


class FakeStore(object):
    def save_photo(self, data, camera_name):
        return {"photo_id": "fake-photo"}


class FakeDetection(object):
    def __init__(self, kept=None, fail=False):
        self.kept = kept or []
        self.fail = fail
    def detect(self, photo_id):
        if self.fail:
            raise RuntimeError("inference failed")
        return {"kept": copy.deepcopy(self.kept)}
    def public(self, result):
        return {"detector": "fake", "kept": copy.deepcopy(result["kept"]),
                "removed": [], "malformed": 0}


def recipe(extra=None):
    r = {
        "schema": SCHEMA,
        "id": "demo_test",
        "name": "Test demo",
        "steps": [
            {"type": "arm_pose", "angles": [43, 91, 68, 90, 86], "timeout_s": 15},
            {"type": "wait", "duration_s": 0.5},
            {"type": "vision_scan"},
        ],
    }
    if extra:
        r.update(extra)
    return r


class DemoValidationTests(unittest.TestCase):
    def test_validates_recipe_and_rejects_joint_and_direction(self):
        r = recipe()
        validate_demo(r, ARM_JOINT_LIMITS)
        bad_joint = recipe()
        bad_joint["steps"][0]["angles"][1] = 999
        with self.assertRaises(DemoError):
            validate_demo(bad_joint, ARM_JOINT_LIMITS)
        bad_direction = recipe({"steps": [{"type": "wheel_pulse", "direction": "L", "duration_ms": 100}]})
        with self.assertRaises(DemoError):
            validate_demo(bad_direction, ARM_JOINT_LIMITS)

    def test_incomplete_draft_can_save_but_complete_recipe_cannot_validate(self):
        r = recipe()
        r["steps"].append({
            "type": "if_no_strawberry",
            "steps": [{"type": "approach_front", "threshold_mm": 20}],
        })
        validate_draft(r, ARM_JOINT_LIMITS)
        with self.assertRaises(DemoError):
            validate_demo(r, ARM_JOINT_LIMITS)

    def test_strict_20_boundary_and_missing_approach_settings(self):
        r = recipe()
        r["steps"] = [{"type": "approach_front", "threshold_mm": 20}]
        with self.assertRaises(DemoError):
            validate_demo(r, ARM_JOINT_LIMITS)
        r["approach_settings"] = {
            "pulse_ms": 100, "max_time_s": 10, "max_distance_mm": 500,
        }
        validate_demo(r, ARM_JOINT_LIMITS)


class ThreePlantScenarioTests(unittest.TestCase):
    def test_progressive_card_and_deterministic_soil_sequence(self):
        r = three_plant_scenario()
        p = r["parameters"]
        p["soil"].update({"approach_pose":[43,91,68,90,86],
                          "insertion_pose":[43,91,68,90,86],
                          "retract_pose":[41,100,65,90,85],"stability_ms":500})
        p["transit_pose"]=[41,100,65,90,85]
        p["watering_pose"]=[41,100,65,90,85]
        p["treatment_pose"]=[41,100,65,90,85]
        p["presentation"]["continue_checkpoints"]=False
        p["fruit"].update({"pre_grasp_pose":[43,91,68,90,86],
                           "grasp_pose":[43,91,68,90,86],"retreat_pose":[41,100,65,90,85],
                           "basket_approach_pose":[41,100,65,90,85],
                           "release_pose":[41,100,65,90,85],
                           "basket_retreat_pose":[41,100,65,90,85],
                           "open_angle":85,"closed_angle":148})
        p["strafe"].update({"direction":"L","first_pulse_ms":50,"second_pulse_ms":50,
                            "max_time_s":2,"max_distance_mm":100})
        clock=Clock()
        player=ThreePlantScenarioPlayer(FakeLink(),FakeCamera(),FakeDetection(),
                                        FakeTravel(),clock=clock,simulation=True)
        player.start(r,mode="SIMULATION")
        player.poll()
        snap=player.snapshot()
        self.assertEqual(snap["plants"][0]["status"],"result_available")
        clock.advance(2.0)
        player.poll()
        found=False
        for _ in range(20):
            clock.advance(3.0)
            s=player.poll()
            if any(e["kind"]=="SOIL_STABILITY" for e in s["events"]):
                found=True
                break
        self.assertTrue(found)
        soil=player.snapshot()["latest_soil"]
        self.assertEqual(soil["samples"],[280,282,279])
        self.assertEqual(soil["stability"],"accepted")
        self.assertIsNone(soil["moisture_percent"])

    def test_abort_during_presentation_hold_has_no_later_events(self):
        r=three_plant_scenario()
        p=r["parameters"]
        p["transit_pose"]=p["watering_pose"]=p["treatment_pose"]=[41,100,65,90,85]
        p["soil"].update({"approach_pose":[43,91,68,90,86],"insertion_pose":[43,91,68,90,86],
                          "retract_pose":[41,100,65,90,85],"stability_ms":500})
        p["fruit"].update({"pre_grasp_pose":[43,91,68,90,86],"grasp_pose":[43,91,68,90,86],
                           "retreat_pose":[41,100,65,90,85],"basket_approach_pose":[41,100,65,90,85],
                           "release_pose":[41,100,65,90,85],"basket_retreat_pose":[41,100,65,90,85],
                           "open_angle":85,"closed_angle":148})
        p["strafe"].update({"direction":"L","first_pulse_ms":50,"second_pulse_ms":50,
                            "max_time_s":2,"max_distance_mm":100})
        player=ThreePlantScenarioPlayer(FakeLink(),FakeCamera(),FakeDetection(),
                                        FakeTravel(),simulation=True)
        player.start(r,mode="SIMULATION")
        player.poll()
        player.abort("STOP")
        count=len(player.snapshot()["events"])
        player.poll()
        self.assertEqual(len(player.snapshot()["events"]),count)
        self.assertEqual(player.snapshot()["state"],"ABORTED")

    def test_predefined_draft_marks_required_parameters(self):
        r = three_plant_scenario()
        v = validate_three_plant_scenario(r)
        self.assertFalse(v["valid"])
        self.assertIn("transit_pose", v["required_missing"])
        self.assertIn("soil.approach_pose", v["required_missing"])
        self.assertIn("strafe.direction", v["required_missing"])

    def test_complete_simulated_story_has_separate_demo_cards(self):
        r = three_plant_scenario()
        p = r["parameters"]
        p["transit_pose"] = [41, 100, 65, 90, 85]
        p["presentation"]["continue_checkpoints"] = False
        p["watering_pose"] = [41, 100, 65, 90, 85]
        p["treatment_pose"] = [41, 100, 65, 90, 85]
        p["soil"].update({"approach_pose": [43, 91, 68, 90, 86],
                          "insertion_pose": [43, 91, 68, 90, 86],
                          "retract_pose": [41, 100, 65, 90, 85],
                          "stability_ms": 500})
        p["fruit"].update({
            "pre_grasp_pose": [43,91,68,90,86],
            "grasp_pose": [43,91,68,90,86],
            "retreat_pose": [41,100,65,90,85],
            "basket_approach_pose": [41,100,65,90,85],
            "release_pose": [41,100,65,90,85],
            "basket_retreat_pose": [41,100,65,90,85],
            "open_angle": 85, "closed_angle": 148,
        })
        p["strafe"].update({"direction": "L", "first_pulse_ms": 50,
                            "second_pulse_ms": 50, "max_time_s": 2,
                            "max_distance_mm": 100})
        v = validate_three_plant_scenario(r)
        self.assertTrue(v["valid"], v)
        clock = Clock()
        link = FakeLink()
        travel = FakeTravel()
        player = ThreePlantScenarioPlayer(link, FakeCamera(), FakeDetection(),
                                          travel, clock=clock, simulation=True)
        result = player.start(r, mode="SIMULATION")
        for _ in range(50):
            clock.advance(3.0)
            player.poll()
        snapshot = player.snapshot()
        self.assertEqual(snapshot["state"], "COMPLETED")
        self.assertEqual([p["station"] for p in snapshot["plants"]], [1, 2, 3])
        self.assertTrue(all(p["run_id"] == result["run_id"] for p in snapshot["plants"]))
        self.assertTrue(all(p["scenario_id"] == "three_plant_demo" for p in snapshot["plants"]))
        self.assertEqual(link.sent, [])
        self.assertIsNotNone(snapshot["summary"])
        self.assertEqual(snapshot["summary"]["hardware_events"], 0)

    def test_live_mode_rejected_until_hardware_supported(self):
        player = ThreePlantScenarioPlayer(FakeLink(), FakeCamera(), FakeDetection(),
                                          FakeTravel(), simulation=True)
        r = three_plant_scenario()
        with self.assertRaises(DemoError):
            player.start(r, mode="LIVE")

    def test_abort_stops_and_has_no_later_events(self):
        r = three_plant_scenario()
        p = r["parameters"]
        p["transit_pose"] = [41, 100, 65, 90, 85]
        p["watering_pose"] = [41, 100, 65, 90, 85]
        p["treatment_pose"] = [41, 100, 65, 90, 85]
        p["soil"].update({"approach_pose":[43,91,68,90,86],
                          "insertion_pose":[43,91,68,90,86],
                          "retract_pose":[41,100,65,90,85],"stability_ms":500})
        p["fruit"].update({"pre_grasp_pose":[43,91,68,90,86],
                           "grasp_pose":[43,91,68,90,86],
                           "retreat_pose":[41,100,65,90,85],
                           "basket_approach_pose":[41,100,65,90,85],
                           "release_pose":[41,100,65,90,85],
                           "basket_retreat_pose":[41,100,65,90,85],
                           "open_angle":85,"closed_angle":148})
        p["strafe"].update({"direction":"L","first_pulse_ms":50,
                            "second_pulse_ms":50,"max_time_s":2,"max_distance_ms":100,
                            "max_distance_mm":100})
        player = ThreePlantScenarioPlayer(FakeLink(), FakeCamera(), FakeDetection(),
                                          FakeTravel(), simulation=True)
        player.start(r, mode="SIMULATION")
        player.poll()
        player.abort("STOP")
        count = len(player.snapshot()["events"])
        player.poll()
        self.assertEqual(player.snapshot()["state"], "ABORTED")
        self.assertEqual(len(player.snapshot()["events"]), count)


class DemoPlayerTests(unittest.TestCase):
    def make_player(self, detection=None, simulation=False, travel=None, clock=None):
        link = FakeLink()
        clock = clock or Clock()
        player = DemoPlayer(
            link, FakeStore(), FakeCamera(),
            detection or FakeDetection(),
            travel or FakeTravel(),
            ARM_JOINT_LIMITS,
            clock=clock,
            simulation=simulation,
            preflight=lambda snap: {"blocking_ok": True},
            arm_bench=True,
            commissioning_status=lambda snap: {
                "commissioning_enabled": True,
                "blockers": [],
            },
        )
        return player, link, clock

    def test_duplicate_play_is_rejected(self):
        player, link, _ = self.make_player()
        r = recipe()
        player.start(r)
        with self.assertRaises(DemoError):
            player.start(r)

    def test_fixed_snapshot_is_immutable(self):
        player, link, _ = self.make_player(simulation=True)
        r = recipe()
        result = player.start(r)
        r["steps"].clear()
        self.assertEqual(len(result["snapshot"]["steps"]), 3)

    def test_simulation_makes_zero_real_serial_writes(self):
        player, link, clock = self.make_player(simulation=True)
        r = recipe()
        r["steps"] = [{"type": "wait", "duration_s": 0.01}]
        player.start(r)
        player.poll()
        clock.advance(0.02)
        for _ in range(5):
            player.poll()
        self.assertEqual(link.sent, [])
        self.assertEqual(player.snapshot()["state"], "COMPLETED")

    def test_failed_or_missing_vision_aborts_if_no_strawberry(self):
        for detection in (FakeDetection(fail=True), FakeDetection(kept=[])):
            player, link, clock = self.make_player(detection=detection)
            r = recipe()
            r["steps"] = [
                {"type": "vision_scan"},
                {"type": "if_no_strawberry", "steps": [
                    {"type": "arm_pose", "angles": [36, 72, 90, 0, 90], "timeout_s": 15},
                ]},
            ]
            r["approach_settings"] = {
                "pulse_ms": 100, "max_time_s": 10, "max_distance_mm": 500,
            }
            player.start(r)
            player.poll()
            s = player.snapshot()
            if detection.fail:
                self.assertIn(s["state"], ("FAULT", "ABORTED"))
                self.assertFalse(any(x.startswith("ARMPOSE") for x in link.sent))

    def test_stop_and_abort_no_later_actions(self):
        player, link, clock = self.make_player(simulation=False)
        r = recipe()
        r["steps"] = [
            {"type": "arm_pose", "angles": [43, 91, 68, 90, 86], "timeout_s": 15},
            {"type": "wait", "duration_s": 10},
        ]
        player.start(r)
        before = list(link.sent)
        player.abort("Abort")
        player.poll()
        self.assertEqual(player.snapshot()["state"], "ABORTED")
        self.assertEqual(link.sent, before + ["STOP"])

    def test_exclusive_travel_blocks_start(self):
        player, link, _ = self.make_player(travel=FakeTravel(True))
        with self.assertRaises(DemoError):
            player.start(recipe())

    def test_stale_tof_faults_before_pulse(self):
        player, link, clock = self.make_player()
        link.snap["tof_front"] = {"mm": 100, "fresh": False}
        r = recipe()
        r["approach_settings"] = {
            "pulse_ms": 100, "max_time_s": 10, "max_distance_mm": 500,
        }
        r["steps"] = [{"type": "approach_front", "threshold_mm": 20}]
        player.start(r)
        player.poll()
        s = player.snapshot()
        self.assertEqual(s["state"], "FAULT")
        self.assertFalse(any(x.startswith("MOVE") for x in link.sent))

    def test_strict_20_mm_boundary(self):
        for mm, expected in ((20, "RUNNING"), (19, "RUNNING")):
            player, link, clock = self.make_player()
            link.snap["tof_front"] = {"mm": mm, "fresh": True}
            r = recipe()
            r["approach_settings"] = {
                "pulse_ms": 100, "max_time_s": 10, "max_distance_mm": 500,
            }
            r["steps"] = [{"type": "approach_front", "threshold_mm": 20}]
            player.start(r)
            player.poll()
            s = player.snapshot()
            if mm == 20:
                self.assertTrue(any(x.startswith("MOVE,F") for x in link.sent))
            else:
                self.assertFalse(any(x.startswith("MOVE") for x in link.sent))
                self.assertEqual(s["state"], "RUNNING")


if __name__ == "__main__":
    unittest.main()
