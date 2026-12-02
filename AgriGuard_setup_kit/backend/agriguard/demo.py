"""Versioned demo recipe store and one-shot, nonblocking demo player."""

import copy
import json
import os
import threading
import time


SCHEMA = "agriguard.demo.v1"
MAX_STEPS = 40
MAX_WAIT_S = 300.0
MAX_ARM_TIMEOUT_S = 60.0
MAX_APPROACH_TIME_S = 300.0
MAX_APPROACH_DISTANCE_MM = 5000.0
SUPPORTED_DIRECTIONS = ("F", "B")
FRONT_THRESHOLD_MM = 20

DEMO_SCHEMA = "agriguard.three-plant-demo.v1"
SUPPORTED_EXECUTION_MODES = ("SIMULATION", "REHEARSAL", "LIVE")
SUPPORTED_INPUT_SOURCES = ("LIVE", "SCENARIO", "UNKNOWN")
SOIL_UNCONFIGURED = "UNCONFIGURED"


def three_plant_scenario():
    return {
        "schema": DEMO_SCHEMA,
        "scenario_id": "three_plant_demo",
        "name": "Three-Plant Observation Demo",
        "run_id": None,
        "parameters": {
            "startup_pose": [48, 98, 65, 90, 85],
            "scan_pose": [43, 91, 68, 90, 86],
            "transit_pose": None,
            "soil": {
                "approach_pose": None,
                "insertion_pose": None,
                "retract_pose": None,
                "stability_ms": None,
                "dry_adc_threshold": None,
                "calibration_status": "UNCONFIGURED",
            },
            "watering_pose": None,
            "watering_ms": None,
            "treatment_pose": None,
            "treatment_ms": None,
            "fruit": {
                "pre_grasp_pose": None,
                "grasp_pose": None,
                "retreat_pose": None,
                "basket_approach_pose": None,
                "release_pose": None,
                "basket_retreat_pose": None,
                "open_angle": None,
                "closed_angle": None,
            },
            "settling_ms": 1000,
            "dwell_ms": 1000,
            "presentation": {
                "result_reveal_hold_s": 1.5,
                "decision_display_hold_s": 2.0,
                "completed_action_hold_s": 1.0,
                "continue_checkpoints": True,
            },
            "soil_fixture": {
                "rule": "raw_adc_below",
                "threshold_adc": 300,
                "samples": [280, 282, 279],
                "stability_band_adc": 10,
            },
            "strafe": {
                "direction": "UNCONFIGURED",
                "first_pulse_ms": None,
                "second_pulse_ms": None,
                "max_time_s": None,
                "max_distance_mm": None,
            },
        },
        "evidence_sources": {"vision": "SCENARIO", "soil": "SCENARIO"},
        "execution_adapters": {
            "watering": "SIMULATED",
            "treatment": "SIMULATED",
            "gripper": "SIMULATED",
            "strafe": "DISABLED",
        },
        "stations": [
            {"station": 1, "scenario_class": "partially sick plant"},
            {"station": 2, "scenario_class": "sick plant"},
            {"station": 3, "scenario_class": "healthy plant with strawberry"},
        ],
        "scenario_observations": {
            "1": {"vision": "partially sick plant", "soil": {"raw_adc": 280, "calibrated": False}},
            "2": {"vision": "sick plant", "soil": {"raw_adc": 260, "calibrated": False}},
            "3": {"vision": "healthy plant with strawberry", "soil": None},
        },
        "steps": [],
    }


def validate_three_plant_scenario(recipe):
    if not isinstance(recipe, dict) or recipe.get("schema") != DEMO_SCHEMA:
        raise DemoError("Unsupported three-plant demo schema")
    if recipe.get("scenario_id") != "three_plant_demo":
        raise DemoError("Unsupported scenario_id")
    params = recipe.get("parameters")
    if not isinstance(params, dict):
        raise DemoError("Scenario parameters missing")
    presentation = params.get("presentation") or {}
    for key, maximum in (("result_reveal_hold_s", 30.0),
                         ("decision_display_hold_s", 30.0),
                         ("completed_action_hold_s", 30.0)):
        if not _finite_number(presentation.get(key), 0.0, maximum):
            raise DemoError("presentation." + key + " is out of bounds")
    if not isinstance(presentation.get("continue_checkpoints"), bool):
        raise DemoError("presentation.continue_checkpoints must be true or false")
    fixture = params.get("soil_fixture") or {}
    if fixture.get("rule") not in (None, "raw_adc_below", "raw_adc_at_or_above"):
        raise DemoError("Unsupported soil fixture rule")
    required_missing = []
    for key in ("transit_pose", "watering_pose", "treatment_pose"):
        if params.get(key) is None:
            required_missing.append(key)
    soil = params.get("soil") or {}
    for key in ("approach_pose", "insertion_pose", "retract_pose", "stability_ms"):
        if soil.get(key) is None:
            required_missing.append("soil." + key)
    fruit = params.get("fruit") or {}
    for key in ("pre_grasp_pose", "grasp_pose", "retreat_pose",
                "basket_approach_pose", "release_pose", "basket_retreat_pose",
                "open_angle", "closed_angle"):
        if fruit.get(key) is None:
            required_missing.append("fruit." + key)
    strafe = params.get("strafe") or {}
    if strafe.get("direction") not in ("L", "R") or strafe.get("direction") == "UNCONFIGURED":
        required_missing.append("strafe.direction")
    for key in ("first_pulse_ms", "second_pulse_ms", "max_time_s", "max_distance_mm"):
        if strafe.get(key) is None:
            required_missing.append("strafe." + key)
    return {"valid": not required_missing, "required_missing": required_missing}


class ThreePlantScenarioStore(object):
    def __init__(self, root):
        self.path = os.path.join(os.path.abspath(root), "three_plant_demo.json")
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            if not os.path.isfile(self.path):
                recipe = three_plant_scenario()
            else:
                try:
                    with open(self.path) as f:
                        recipe = json.load(f)
                except (OSError, ValueError) as exc:
                    raise DemoError("Scenario could not be read: %s" % exc, 500)
            return copy.deepcopy(recipe)

    def save(self, recipe):
        validation = validate_three_plant_scenario(recipe)
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(recipe, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        return copy.deepcopy(recipe), validation


class ThreePlantScenarioPlayer(object):
    STATES = ("IDLE", "VALIDATING", "RUNNING", "COMPLETED", "ABORTED", "FAULT")

    def __init__(self, link, camera, detection, travel, clock=time.time,
                 preflight=None, simulation=True):
        self.link, self.camera, self.detection = link, camera, detection
        self.travel, self.clock, self._preflight = travel, clock, preflight
        self.simulation = simulation
        self.lock = threading.RLock()
        self.state = "IDLE"
        self._job = None
        self.events = []
        self.demo_plants = []
        self._current_action = None
        self._next_action = None
        self.summary = None

    def active(self):
        with self.lock:
            return self._job is not None and self.state in ("VALIDATING", "RUNNING")

    def _event(self, kind, station, detail):
        event = {"time": self.clock(), "kind": kind, "station": station,
                 "execution": "SIMULATED" if self.simulation else "HARDWARE",
                 "detail": detail}
        self.events.append(event)
        if len(self.events) > 500:
            self.events.pop(0)

    def start(self, recipe, mode="SIMULATION", run_id=None):
        with self.lock:
            if self.active():
                raise DemoError("Three-plant demo is already active", 409)
            if self.travel.active():
                raise DemoError("Concurrent travel job blocks scenario", 409)
            if mode not in SUPPORTED_EXECUTION_MODES:
                raise DemoError("Unsupported execution mode")
            if mode == "LIVE":
                raise DemoError("Live hardware mode is unsupported pending reviewed hardware configuration")
            if mode == "REHEARSAL" and not self.simulation:
                raise DemoError("Rehearsal requires an explicitly selected simulation adapter")
            validation = validate_three_plant_scenario(recipe)
            if not validation["valid"]:
                raise DemoError("Missing scenario parameters: " + ", ".join(validation["required_missing"]), 409)
            snapshot = copy.deepcopy(recipe)
            now = self.clock()
            snapshot["run_id"] = run_id or "demo_run_" + str(int(now * 1000))
            snapshot["execution_mode"] = mode
            self.state = "VALIDATING"
            self.events = []
            self.demo_plants = []
            self._job = {"recipe": snapshot, "stage": "station_1_scan",
                         "station": 1, "step_index": 0, "started_at": now,
                         "wait_until": None, "latest_vision": None,
                         "latest_soil": None, "abort_reason": None,
                         "soil_requested": False, "checkpoint": False,
                         "checkpoint_release": False,
                         "presentation_started": None}
        self.state = "RUNNING"
        self._current_action = {"station": 1, "action": "Awaiting inspection",
                                "reason": "Scenario run started",
                                "next_action": "Capture station 1 image"}
        self._next_action = "Capture station 1 image"
        self._event("START", 1, "Scenario run started with immutable snapshot")
        return {"state": self.state, "run_id": snapshot["run_id"], "snapshot": snapshot}

    def abort(self, reason="Abort requested"):
        with self.lock:
            if self._job is None:
                self.state = "ABORTED"
                return
            self.state = "ABORTED"
            self._job["abort_reason"] = reason
            self._event("ABORT", self._job["station"], reason)
        if not self.simulation:
            self.link.send("STOP")

    def fault(self, reason):
        with self.lock:
            if self._job is None:
                self.state = "FAULT"
                return
            self.state = "FAULT"
            self._job["abort_reason"] = reason
            self._event("FAULT", self._job["station"], reason)
        if not self.simulation:
            self.link.send("STOP")

    def active(self):
        with self.lock:
            return self._job is not None and self.state in ("VALIDATING", "RUNNING")

    def snapshot(self):
        with self.lock:
            if self._job is None:
                return {"state": self.state, "simulation": self.simulation,
                        "active": False, "run_id": None, "station": None,
                        "stage": "IDLE", "reason": None,
                        "plants": [], "events": list(self.events),
                        "current_action": None, "next_action": None,
                        "checkpoint": False, "summary": None}
            job = self._job
            return {"state": self.state, "simulation": self.simulation,
                    "active": self.active(), "run_id": job["recipe"].get("run_id"),
                    "scenario_id": job["recipe"].get("scenario_id"),
                    "station": job["station"], "stage": job["stage"],
                    "reason": job["abort_reason"],
                    "plants": copy.deepcopy(self.demo_plants),
                    "latest_vision": copy.deepcopy(job["latest_vision"]),
                    "latest_soil": copy.deepcopy(job["latest_soil"]),
                    "events": list(self.events),
                    "current_action": copy.deepcopy(self._current_action),
                    "next_action": copy.deepcopy(self._next_action),
                    "checkpoint": bool(job["checkpoint"]),
                    "summary": copy.deepcopy(self.summary)}

    def continue_checkpoint(self):
        with self.lock:
            if not self._job or not self._job["checkpoint"]:
                return False
            if self.state not in ("RUNNING",):
                return False
            self._job["checkpoint_release"] = True
            self._job["checkpoint"] = False
            self._event("CONTINUE", self._job["station"], "Presentation checkpoint released")
            return True

    def poll(self):
        with self.lock:
            if self._job is None or self.state not in ("VALIDATING", "RUNNING"):
                return self.snapshot()
            job = self._job
            stage = job["stage"]
            now = self.clock()
            recipe = job["recipe"]

            if stage.startswith("station_"):
                parts = stage.split("_")
                if len(parts) > 1 and parts[1].isdigit():
                    job["station"] = int(parts[1])

            if stage.endswith("_scan"):
                station = job["station"]
                observation = recipe["scenario_observations"].get(str(station),
                                                                  {"vision": "UNKNOWN"})
                if not self.simulation:
                    try:
                        data = self.camera.capture()
                        public = self.detection.detect_file if False else None
                    except Exception as exc:
                        self.fault("Camera/inference failure: " + str(exc))
                        return self.snapshot()
                else:
                    public = {"detector": "scenario-fixture", "source": "SCENARIO",
                              "kept": [{"cls": observation["vision"], "conf": None}],
                              "removed": [], "malformed": 0}
                card = {"run_id": recipe["run_id"], "scenario_id": recipe["scenario_id"],
                        "station": station, "label": observation["vision"],
                        "source": "SCENARIO" if self.simulation else "LIVE",
                        "confidence": None, "image": "SIMULATED_FIXTURE",
                        "timestamp": now, "status": "image_captured",
                        "observation_history": [
                            {"phase": "awaiting_inspection", "timestamp": now},
                            {"phase": "image_captured", "timestamp": now},
                        ],
                        "care_history": []}
                self.demo_plants = [p for p in self.demo_plains if p["station"] != station] if False else self.demo_plants
                existing = [i for i, p in enumerate(self.demo_plants) if p["station"] == station]
                if existing:
                    self.demo_plants[existing[0]] = card
                else:
                    self.demo_plants.append(card)
                job["latest_vision"] = public
                self._event("VISION_SCAN", station,
                            "Scenario fixture classification: " + observation["vision"])
                card["status"] = "result_available"
                card["observation_history"].append({"phase": "result_available", "timestamp": now})
                hold = (recipe["parameters"].get("presentation") or {}).get("result_reveal_hold_s", 1.5)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_%d_reveal_hold" % station

            elif stage.endswith("_reveal_hold"):
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                station = job["station"]
                if station == 1:
                    job["stage"] = "station_1_soil"
                elif station == 2:
                    job["stage"] = "station_2_decision"
                else:
                    job["stage"] = "station_3_harvest"

            elif stage == "station_1_soil":
                fixture = (recipe["parameters"].get("soil_fixture") or {})
                samples = fixture.get("samples") or [280, 282, 279]
                job["soil_samples"] = list(samples)
                self._event("SOIL_SAMPLING", 1, "Collecting scenario soil samples")
                hold = max(0.0, float((recipe["parameters"].get("presentation") or {}).get("result_reveal_hold_s", 1.5)))
                job["wait_until"] = now + hold
                job["stage"] = "station_1_soil_stability"

            elif stage == "station_1_soil_stability":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                fixture = (recipe["parameters"].get("soil_fixture") or {})
                samples = job.get("soil_samples") or []
                band = float(fixture.get("stability_band_adc", 10))
                accepted = bool(samples) and (max(samples) - min(samples) <= band)
                if not accepted:
                    self.fault("Soil fixture samples failed stability evaluation")
                    return self.snapshot()
                raw = int(sum(samples) / len(samples))
                rule = fixture.get("rule", "raw_adc_below")
                threshold = fixture.get("threshold_adc", 300)
                job["latest_soil"] = {"raw_adc": raw, "calibration_status":
                                      "SCENARIO_FIXTURE_UNCALIBRATED",
                                      "source": "SCENARIO", "timestamp": now,
                                      "moisture_percent": None,
                                      "samples": list(samples), "stability": "accepted",
                                      "rule": rule, "threshold_adc": threshold}
                self._event("SOIL_STABILITY", 1,
                            "Stability accepted: sample range <= " + str(band) + " ADC")
                job["stage"] = "station_1_rule"

            elif stage == "station_1_rule":
                soil = job["latest_soil"]
                if soil["rule"] == "raw_adc_below":
                    requested = soil["raw_adc"] < soil["threshold_adc"]
                    event_detail = ("if raw_ADC < %d => watering requested" % soil["threshold_adc"]
                                    if requested else "if raw_ADC >= %d => no watering" % soil["threshold_adc"])
                else:
                    requested = soil["raw_adc"] >= soil["threshold_adc"]
                    event_detail = ("if raw_ADC >= %d => watering requested" % soil["threshold_adc"]
                                    if requested else "if raw_ADC < %d => no watering" % soil["threshold_adc"])
                self._event("DECISION", 1, event_detail)
                for card in self.demo_plants:
                    if card["station"] == 1:
                        card["status"] = "decision"
                        card["observation_history"].append({"phase": "decision", "timestamp": now,
                                                            "reason": event_detail})
                hold = (recipe["parameters"].get("presentation") or {}).get("decision_display_hold_s", 2.0)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_1_decision_hold"

            elif stage == "station_1_decision_hold":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                job["stage"] = "station_1_action"

            elif stage == "station_1_action":
                if job["recipe"]["execution_adapters"]["watering"] == "SIMULATED":
                    self._event("ACTION", 1,
                                "Watering commanded/simulated only; no delivered volume claimed")
                    for card in self.demo_plants:
                        if card["station"] == 1:
                            card["status"] = "action"
                            card["care_history"].append({"phase": "watering", "timestamp": now,
                                                         "execution": "SIMULATED",
                                                         "result": "commanded/simulated only"})
                else:
                    self._event("FAULT", 1, "Unsupported watering execution adapter")
                    self.state = "FAULT"
                    return self.snapshot()
                hold = (recipe["parameters"].get("presentation") or {}).get("completed_action_hold_s", 1.0)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_1_action_hold"

            elif stage == "station_1_action_hold":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                presentation = recipe["parameters"].get("presentation") or {}
                if presentation.get("continue_checkpoints"):
                    job["checkpoint"] = True
                    self._current_action = {"station": 1, "action": "Checkpoint",
                                            "reason": "Temporary outputs off; ready to continue",
                                            "next_action": "Continue to station 2"}
                    self._next_action = "Continue to station 2"
                    job["stage"] = "station_1_checkpoint"
                else:
                    job["stage"] = "station_transition_1"

            elif stage == "station_1_checkpoint":
                if not job["checkpoint_release"]:
                    return self.snapshot()
                job["stage"] = "station_transition_1"

            elif stage == "station_transition_1":
                self._event("TRANSITION", 1, "Left strafe requested but physical strafe is blocked")
                job["stage"] = "station_2_scan"
                job["station"] = 2

            elif stage == "station_2_decision":
                self._event("DECISION", 2,
                            "Scenario evidence supports watering and treatment; sickness alone is not soil evidence")
                for card in self.demo_plants:
                    if card["station"] == 2:
                        card["status"] = "decision"
                        card["observation_history"].append({"phase": "decision", "timestamp": now,
                                                            "reason": "Scenario watering and treatment evidence"})
                hold = (recipe["parameters"].get("presentation") or {}).get("decision_display_hold_s", 2.0)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_2_decision_hold"

            elif stage == "station_2_decision_hold":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                job["stage"] = "station_2_action"

            elif stage == "station_2_action":
                self._event("ACTION", 2,
                            "Bounded watering and benign treatment demonstrations simulated; no prescription")
                for card in self.demo_plants:
                    if card["station"] == 2:
                        card["status"] = "action"
                        card["care_history"].append({"phase": "watering", "timestamp": now,
                                                     "execution": "SIMULATED",
                                                     "result": "commanded/simulated only"})
                        card["care_history"].append({"phase": "treatment", "timestamp": now,
                                                     "execution": "SIMULATED",
                                                     "result": "benign demonstration; success not claimed"})
                hold = (recipe["parameters"].get("presentation") or {}).get("completed_action_hold_s", 1.0)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_2_action_hold"

            elif stage == "station_2_action_hold":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                presentation = recipe["parameters"].get("presentation") or {}
                if presentation.get("continue_checkpoints"):
                    job["checkpoint"] = True
                    self._current_action = {"station": 2, "action": "Checkpoint",
                                            "reason": "Temporary outputs off; ready to continue",
                                            "next_action": "Continue to station 3"}
                    self._next_action = "Continue to station 3"
                    job["stage"] = "station_2_checkpoint"
                else:
                    job["stage"] = "station_transition_2"

            elif stage == "station_2_checkpoint":
                if not job["checkpoint_release"]:
                    return self.snapshot()
                job["stage"] = "station_transition_2"

            elif stage == "station_transition_2":
                self._event("TRANSITION", 2, "Second left strafe blocked until limits are verified")
                job["stage"] = "station_3_scan"
                job["station"] = 3

            elif stage == "station_3_harvest":
                self._event("ACTION", 3,
                            "Editable harvest sequence staged; grip confirmation unavailable")
                for card in self.demo_plants:
                    if card["station"] == 3:
                        card["status"] = "action"
                        card["care_history"].append({"phase": "harvest_sequence",
                                                     "timestamp": now,
                                                     "execution": "SIMULATED",
                                                     "result": "grip command staged; fruit secured not confirmed"})
                hold = (recipe["parameters"].get("presentation") or {}).get("completed_action_hold_s", 1.0)
                job["wait_until"] = now + float(hold)
                job["stage"] = "station_3_action_hold"

            elif stage == "station_3_action_hold":
                if job["wait_until"] is not None and now < job["wait_until"]:
                    return self.snapshot()
                job["wait_until"] = None
                presentation = recipe["parameters"].get("presentation") or {}
                if presentation.get("continue_checkpoints"):
                    job["checkpoint"] = True
                    self._current_action = {"station": 3, "action": "Final checkpoint",
                                            "reason": "Harvest sequence complete in presentation state",
                                            "next_action": "Continue to final summary"}
                    self._next_action = "Continue to final summary"
                    job["stage"] = "station_3_checkpoint"
                else:
                    job["stage"] = "completed"

            elif stage == "station_3_checkpoint":
                if not job["checkpoint_release"]:
                    return self.snapshot()
                job["stage"] = "completed"

            elif stage == "completed":
                self.state = "COMPLETED"
                self._event("COMPLETE", job["station"],
                            "Three-plant scenario completed in the selected execution mode")
                simulated = sum(1 for e in self.events if e["execution"] == "SIMULATED")
                hardware = sum(1 for e in self.events if e["execution"] == "HARDWARE")
                failures = sum(1 for e in self.events if e["kind"] in ("FAULT", "ABORT"))
                skipped = sum(1 for e in self.events if "blocked" in e["detail"].lower() or "unsupported" in e["detail"].lower())
                self.summary = {"simulated_events": simulated, "hardware_events": hardware,
                                "failed_events": failures, "skipped_steps": skipped,
                                "completed_stations": sorted(set(p["station"] for p in self.demo_plants)),
                                "care_entries": sum(len(p["care_history"]) for p in self.demo_plants)}
            return self.snapshot()


class DemoError(Exception):
    def __init__(self, message, status=400):
        Exception.__init__(self, message)
        self.status = status


class DemoStore(object):
    def __init__(self, root):
        self.path = os.path.join(os.path.abspath(root), "demos.json")
        self.lock = threading.RLock()

    def list(self):
        with self.lock:
            if not os.path.isfile(self.path):
                return []
            try:
                with open(self.path) as f:
                    data = json.load(f)
            except (ValueError, OSError) as exc:
                raise DemoError("Demo store could not be read: %s" % exc, 500)
            return data if isinstance(data, list) else []

    def get(self, demo_id):
        for demo in self.list():
            if demo.get("id") == demo_id:
                return copy.deepcopy(demo)
        raise DemoError("Demo not found", 404)

    def save(self, demo):
        with self.lock:
            data = self.list()
            demo_id = demo.get("id")
            if not isinstance(demo_id, str) or not demo_id:
                raise DemoError("Demo id is required")
            replaced = False
            for i, old in enumerate(data):
                if old.get("id") == demo_id:
                    data[i] = copy.deepcopy(demo)
                    replaced = True
                    break
            if not replaced:
                data.append(copy.deepcopy(demo))
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        return copy.deepcopy(demo)

    def delete(self, demo_id):
        with self.lock:
            data = self.list()
            new_data = [d for d in data if d.get("id") != demo_id]
            if len(new_data) == len(data):
                raise DemoError("Demo not found", 404)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(new_data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)


def _finite_number(value, minimum, maximum):
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    try:
        value = float(value)
    except (TypeError, ValueError):
        return False
    return minimum <= value <= maximum


def validate_demo(recipe, joint_limits):
    if not isinstance(recipe, dict):
        raise DemoError("Recipe must be a JSON object")
    if recipe.get("schema") != SCHEMA:
        raise DemoError("Unsupported demo schema")
    name = recipe.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
        raise DemoError("Demo name must be 1-40 characters")
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise DemoError("Recipe must contain 1-%d steps" % MAX_STEPS)

    approach_settings = recipe.get("approach_settings")
    if approach_settings is not None:
        if not isinstance(approach_settings, dict):
            raise DemoError("approach_settings must be an object")
        pulse = approach_settings.get("pulse_ms")
        max_time = approach_settings.get("max_time_s")
        max_distance = approach_settings.get("max_distance_mm")
        if not (isinstance(pulse, int) and not isinstance(pulse, bool) and 50 <= pulse <= 250):
            raise DemoError("Approach pulse_ms must be an integer from 50-250")
        if not _finite_number(max_time, 0.001, MAX_APPROACH_TIME_S):
            raise DemoError("Approach max_time_s is out of bounds")
        if not _finite_number(max_distance, 0.001, MAX_APPROACH_DISTANCE_MM):
            raise DemoError("Approach max_distance_mm is out of bounds")

    def validate_steps(items, depth=0):
        if depth > 2:
            raise DemoError("Nested demo steps exceed the allowed depth")
        if not isinstance(items, list) or len(items) > MAX_STEPS:
            raise DemoError("Nested steps are missing or exceed %d" % MAX_STEPS)
        for step in items:
            if not isinstance(step, dict):
                raise DemoError("Every demo step must be an object")
            kind = step.get("type")
            if kind == "arm_pose":
                pose = step.get("angles")
                if not isinstance(pose, list) or len(pose) != 5:
                    raise DemoError("arm_pose requires five integer angles")
                for angle, (low, high) in zip(pose, joint_limits):
                    if isinstance(angle, bool) or not isinstance(angle, int):
                        raise DemoError("arm_pose angles must be integers")
                    if not low <= angle <= high:
                        raise DemoError("arm_pose angle out of joint limits")
                timeout = step.get("timeout_s", 15)
                if not _finite_number(timeout, 0.001, MAX_ARM_TIMEOUT_S):
                    raise DemoError("arm_pose timeout_s is out of bounds")
            elif kind == "wheel_pulse":
                if step.get("direction") not in SUPPORTED_DIRECTIONS:
                    raise DemoError("Unsupported wheel direction")
                duration = step.get("duration_ms")
                if not isinstance(duration, int) or isinstance(duration, bool) or not 50 <= duration <= 250:
                    raise DemoError("Wheel duration_ms must be an integer from 50-250")
            elif kind == "wait":
                duration = step.get("duration_s")
                if not _finite_number(duration, 0.0, MAX_WAIT_S):
                    raise DemoError("Wait duration_s is out of bounds")
            elif kind == "vision_scan":
                pass
            elif kind == "approach_front":
                threshold = step.get("threshold_mm")
                if threshold != FRONT_THRESHOLD_MM:
                    raise DemoError("approach_front threshold_mm must be 20")
                if approach_settings is None:
                    raise DemoError("approach_front requires approach_settings")
            elif kind == "if_no_strawberry":
                nested = step.get("steps")
                if not isinstance(nested, list) or not nested:
                    raise DemoError("if_no_strawberry requires bounded nested steps")
                validate_steps(nested, depth + 1)
            else:
                raise DemoError("Unsupported demo step type: %s" % kind)

    validate_steps(steps)
    return copy.deepcopy(recipe)


def validate_draft(recipe, joint_limits):
    if not isinstance(recipe, dict):
        raise DemoError("Recipe must be a JSON object")
    if recipe.get("schema") != SCHEMA:
        raise DemoError("Unsupported demo schema")
    name = recipe.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
        raise DemoError("Demo name must be 1-40 characters")
    steps = recipe.get("steps")
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise DemoError("Recipe steps are missing or exceed %d" % MAX_STEPS)

    def check(items, depth=0):
        if depth > 2 or not isinstance(items, list):
            raise DemoError("Nested demo structure is invalid")
        for step in items:
            if not isinstance(step, dict):
                raise DemoError("Every demo step must be an object")
            kind = step.get("type")
            if kind not in ("arm_pose", "wheel_pulse", "wait", "vision_scan",
                            "approach_front", "if_no_strawberry"):
                raise DemoError("Unsupported demo step type: %s" % kind)
            if kind == "arm_pose":
                pose = step.get("angles")
                if not isinstance(pose, list) or len(pose) != 5:
                    raise DemoError("arm_pose requires five integer angles")
                for angle, (low, high) in zip(pose, joint_limits):
                    if isinstance(angle, bool) or not isinstance(angle, int) or not low <= angle <= high:
                        raise DemoError("arm_pose is invalid")
            elif kind == "wheel_pulse":
                if step.get("direction") not in SUPPORTED_DIRECTIONS:
                    raise DemoError("Unsupported wheel direction")
                duration = step.get("duration_ms")
                if not isinstance(duration, int) or not 50 <= duration <= 250:
                    raise DemoError("Wheel duration_ms is invalid")
            elif kind == "wait":
                if not _finite_number(step.get("duration_s"), 0.0, MAX_WAIT_S):
                    raise DemoError("Wait duration_s is invalid")
            elif kind == "if_no_strawberry":
                check(step.get("steps"), depth + 1)
            elif kind == "approach_front":
                if step.get("threshold_mm") != FRONT_THRESHOLD_MM:
                    raise DemoError("approach_front threshold_mm must be 20")
    check(steps)
    return copy.deepcopy(recipe)


class DemoPlayer(object):
    STATES = ("IDLE", "VALIDATING", "RUNNING", "COMPLETED", "ABORTED", "FAULT")

    def __init__(self, link, store, camera, detection_service, travel,
                 joint_limits, clock=time.time, simulation=False,
                 preflight=None, arm_bench=False, commissioning_status=None):
        self.link, self.store, self.camera, self.detection = link, store, camera, detection_service
        self.travel, self.joint_limits = travel, joint_limits
        self.clock, self.simulation = clock, simulation
        self._preflight, self.arm_bench = preflight, arm_bench
        self.commissioning_status = commissioning_status
        self.lock = threading.RLock()
        self.state = "IDLE"
        self.snapshot_data = {"latest_image": None, "latest_results": None,
                              "front": None, "current_step": None,
                              "progress": 0, "reason": None}
        self._job = None
        self._start_lock = threading.Lock()

    def active(self):
        with self.lock:
            return self._job is not None and self.state in ("VALIDATING", "RUNNING")

    def start(self, recipe, fixed_snapshot=None, strict_production=True):
        with self._start_lock:
            if self.active():
                raise DemoError("A demo player job is already active", 409)
            if self.travel.active():
                raise DemoError("Concurrent travel job blocks demo playback", 409)
            validated = validate_demo(recipe, self.joint_limits)
            now = self.clock()
            snapshot = copy.deepcopy(validated if fixed_snapshot is None else fixed_snapshot)
            self.state = "VALIDATING"
            snap = self.link.snapshot()
            if strict_production:
                if not snap.get("connected"):
                    raise DemoError("Serial unavailable", 409)
                if snap.get("latched"):
                    raise DemoError("STOP latch is active", 409)
                if snap.get("moving"):
                    raise DemoError("Chassis is moving", 409)
                if not self.arm_bench:
                    raise DemoError("Arm bench mode is off", 409)
                if self.commissioning_status is not None:
                    cs = self.commissioning_status(snap)
                    if cs.get("commissioning_enabled") is False:
                        raise DemoError("Firmware arm commissioning is disabled", 409)
                    if cs.get("blockers"):
                        raise DemoError("Arm commissioning blockers: %s" % ", ".join(cs["blockers"]), 409)
                if self._preflight is not None and not self._preflight(snap).get("blocking_ok"):
                    raise DemoError("Preflight blocks demo playback", 409)
            with self.lock:
                self.state = "RUNNING"
                self._job = {"recipe": snapshot, "flat": [],
                             "started_at": now, "step_started_at": now,
                             "step_index": 0, "latest_vision": None,
                             "arm_waiting": False, "wheel_waiting": False,
                             "wait_until": None, "approach_started": None,
                             "approach_distance_mm": 0.0,
                             "approach_waiting": False,
                             "chassis_stop_seen": False}
                self.snapshot_data = {"latest_image": None, "latest_results": None,
                                      "front": None, "current_step": None,
                                      "progress": 0, "reason": None}
        return {"state": self.state, "snapshot": copy.deepcopy(snapshot)}

    def abort(self, reason="Aborted"):
        with self.lock:
            if self._job is None:
                self.state = "ABORTED"
                self.snapshot_data["reason"] = reason
                return
            if self.state not in ("COMPLETED", "ABORTED", "FAULT"):
                self.state = "ABORTED"
            self.snapshot_data["reason"] = reason
        if not self.simulation:
            self.link.send("STOP")

    def fault(self, reason):
        with self.lock:
            self.state = "FAULT"
            self.snapshot_data["reason"] = reason
        if not self.simulation:
            self.link.send("STOP")

    def snapshot(self):
        with self.lock:
            if self._job is None:
                return {"state": self.state, "simulation": self.simulation,
                        "active": False, "current_step": None, "progress": 0,
                        "reason": self.snapshot_data["reason"],
                        "latest_image": None, "latest_results": None,
                        "front": None}
            total = len(self._job["recipe"].get("steps", []))
            return {"state": self.state, "simulation": self.simulation,
                    "active": self.state in ("VALIDATING", "RUNNING"),
                    "current_step": self._job["step_index"],
                    "progress": 0 if total == 0 else int(100 * self._job["step_index"] / total),
                    "reason": self.snapshot_data["reason"],
                    "latest_image": copy.deepcopy(self.snapshot_data["latest_image"]),
                    "latest_results": copy.deepcopy(self.snapshot_data["latest_results"]),
                    "front": copy.deepcopy(self.snapshot_data["front"])}

    def _complete(self):
        self.state = "COMPLETED"
        self.snapshot_data["reason"] = "Demo completed"

    def poll(self):
        with self.lock:
            if self._job is None or self.state not in ("VALIDATING", "RUNNING"):
                return self.snapshot()
            job = self._job
            steps = job["recipe"]["steps"]
            index = job["step_index"]
            if index >= len(steps):
                self._complete()
                return self.snapshot()
            step = steps[index]
            now = self.clock()

            if self.state == "RUNNING" and not self.simulation:
                snap = self.link.snapshot()
                if snap.get("latched"):
                    self.abort("STOP latch became active")
                    return self.snapshot()
                if snap.get("stale") or not snap.get("connected"):
                    self.fault("Serial link lost or stale")
                    return self.snapshot()

            kind = step["type"]
            if kind == "wait":
                if job["wait_until"] is None:
                    job["wait_until"] = now + step["duration_s"]
                elif now >= job["wait_until"]:
                    job["wait_until"] = None
                    job["step_index"] += 1
                    job["step_started_at"] = now

            elif kind == "arm_pose":
                if self.simulation:
                    job["step_index"] += 1
                    job["step_started_at"] = now
                else:
                    snap = self.link.snapshot()
                    if not job["arm_waiting"]:
                        cmd = "ARMPOSE,TARGET," + ",".join(str(a) for a in step["angles"])
                        ok, msg = self.link.send(cmd)
                        if not ok:
                            self.fault("Arm pose command refused: " + msg)
                            return self.snapshot()
                        job["arm_waiting"] = True
                        job["step_started_at"] = now
                    elif self._arm_pose_complete(snap, step["angles"]):
                        job["arm_waiting"] = False
                        job["step_index"] += 1
                    elif now - job["step_started_at"] >= step.get("timeout_s", 15):
                        self.abort("Arm pose command completion timeout")

            elif kind == "wheel_pulse":
                if self.simulation:
                    job["step_index"] += 1
                else:
                    if not job["wheel_waiting"]:
                        ok, msg = self.link.send("MOVE,%s,%d" % (step["direction"], step["duration_ms"]))
                        if not ok:
                            self.fault("Wheel pulse refused: " + msg)
                            return self.snapshot()
                        job["wheel_waiting"] = True
                        job["step_started_at"] = now
                    else:
                        snap = self.link.snapshot()
                        if snap.get("moving"):
                            if now - job["step_started_at"] >= 5:
                                self.abort("Wheel pulse completion timeout")
                        elif snap.get("chassis_stopped") is True:
                            job["wheel_waiting"] = False
                            job["step_index"] += 1

            elif kind == "vision_scan":
                if job["step_started_at"] == now:
                    pass
                if self.simulation:
                    job["latest_vision"] = {"detector": "fake-model", "kept": [],
                                            "removed": [], "malformed": 0}
                    self.snapshot_data["latest_results"] = copy.deepcopy(job["latest_vision"])
                    self.snapshot_data["latest_image"] = {"photo_id": "simulated",
                                                          "url": None}
                    self.snapshot_data["reason"] = "Simulated vision result"
                    job["step_index"] += 1
                else:
                    try:
                        data = self.camera.capture()
                        photo = self.store.save_photo(data, self.camera.name)
                        result = self.detection.detect(photo["photo_id"])
                        public = self.detection.public(result)
                    except Exception as exc:
                        self.fault("Camera/inference failure: " + str(exc))
                        return self.snapshot()
                    self.snapshot_data["latest_image"] = {"photo_id": photo["photo_id"],
                                                          "url": "/api/photo/" + photo["photo_id"]}
                    self.snapshot_data["latest_results"] = copy.deepcopy(public)
                    job["latest_vision"] = copy.deepcopy(public)
                    job["step_index"] += 1

            elif kind == "approach_front":
                settings = steps[0]["approach_settings"] if False else job["recipe"].get("approach_settings")
                snap = self.link.snapshot() if not self.simulation else {}
                front = snap.get("tof_front")
                if self.simulation:
                    front = {"mm": 19, "fresh": True}
                mm = self._valid_front(front)
                self.snapshot_data["front"] = copy.deepcopy(front)
                if mm is None:
                    self.fault("Front ToF invalid, stale, missing or errored")
                elif mm < int(step["threshold_mm"]):
                    if not self.simulation:
                        self.link.send("STOP")
                    job["step_index"] += 1
                elif not settings:
                    self.fault("Approach settings missing")
                elif now - (job["approach_started"] or now) >= settings["max_time_s"]:
                    self.abort("Approach maximum time exceeded")
                elif not self.simulation:
                    enc = snap.get("encoders")
                    if not enc or enc.get("fresh") is not True:
                        self.fault("Fresh encoder telemetry missing")
                    elif job["approach_waiting"]:
                        if snap.get("moving"):
                            if now - job["step_started_at"] >= settings["max_time_s"]:
                                self.link.send("STOP")
                                self.abort("Approach maximum time exceeded")
                        else:
                            job["approach_waiting"] = False
                            distance = abs(float(enc.get("mean_wheel_mm") or 0.0))
                            job["approach_distance_mm"] = max(job["approach_distance_mm"], distance)
                            if job["approach_distance_mm"] >= settings["max_distance_mm"]:
                                self.abort("Approach travel budget exceeded")
                    else:
                        ok, msg = self.link.send("MOVE,F,%d" % settings["pulse_ms"])
                        if not ok:
                            self.fault("Approach pulse refused: " + msg)
                        else:
                            job["approach_started"] = job["approach_started"] or now
                            job["approach_waiting"] = True

            elif kind == "if_no_strawberry":
                vision = job["latest_vision"]
                if not isinstance(vision, dict):
                    self.fault("if_no_strawberry requires a successful latest vision_scan")
                else:
                    kept = vision.get("kept") or []
                    found = any(str(d.get("cls", "")).lower() in ("strawberry", "strawberries") for d in kept)
                    if found:
                        job["step_index"] += 1
                    else:
                        nested = step["steps"]
                        if not job.get("nested_active"):
                            job["nested_active"] = copy.deepcopy(nested)
                            job["nested_index"] = 0
                            job["step_index"] = len(steps)
                            job["pending_steps"] = copy.deepcopy(steps[:index])
                            job["pending_steps"].extend(nested)
                            job["pending_steps"].extend(steps[index + 1:])
                            job["recipe"]["steps"] = copy.deepcopy(job["pending_steps"])
                            job["step_index"] = index

            return self.snapshot()

    def _arm_pose_complete(self, snap, pose):
        arm = snap.get("arm") or {}
        angles = arm.get("angles")
        return arm.get("state") == "INITIALIZED" and isinstance(angles, list) and len(angles) == 5 and all(a == b for a, b in zip(angles, pose))

    @staticmethod
    def _valid_front(front):
        if not front or front.get("fresh") is not True:
            return None
        mm = front.get("mm")
        if isinstance(mm, bool) or not isinstance(mm, (int, float)):
            return None
        if mm < 0 or mm >= 255:
            return None
        return float(mm)
