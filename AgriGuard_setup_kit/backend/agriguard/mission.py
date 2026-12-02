"""Presentation mission state machine for the AgriGuard three-plant demo."""

import copy
import threading
import time
import uuid


PLANT_CLASSES = (
    ("Partially sick", "inspection"),
    ("Sick", "water_and_treatment"),
    ("Healthy with strawberry", "pick"),
)


class MissionError(RuntimeError):
    def __init__(self, message, status=400):
        RuntimeError.__init__(self, message)
        self.status = status


class FullMissionPlayer:
    STATES = ("IDLE", "RUNNING", "PAUSED", "COMPLETED", "ABORTED", "FAULT")

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.RLock()
        self.state = "IDLE"
        self._job = None
        self.events = []
        # Manual mode: the operator advances exactly one stage per click and
        # poll() never self-advances on the clock. Off by default so the
        # existing timed presentation still works.
        self.manual = False

    def set_manual(self, on):
        with self.lock:
            self.manual = bool(on)
            return self.manual

    def advance(self):
        """Advance exactly one stage, ignoring the timer (operator step)."""
        with self.lock:
            if self._job is None:
                raise MissionError("No mission started", 409)
            if self.state not in ("RUNNING", "PAUSED"):
                raise MissionError("Mission is not active", 409)
            was_manual = self.manual
            self.manual = False          # allow this single poll through
            try:
                if self.state == "PAUSED":
                    self.state = "RUNNING"
                self._job["next_change"] = self.clock()
                result = self.poll()
            finally:
                self.manual = was_manual
            return result

    def active(self):
        with self.lock:
            return self.state in ("RUNNING", "PAUSED")

    def start(self):
        with self.lock:
            if self.active():
                raise MissionError("A full mission is already active", 409)
            now = self.clock()
            self.state = "RUNNING"
            self.events = []
            plants = []
            for number, (label, action) in enumerate(PLANT_CLASSES, 1):
                plants.append({
                    "plant": number,
                    "class": label,
                    "status": "QUEUED",
                    "inspection": "PENDING",
                    "soil": "UNKNOWN",
                    "water": "SKIPPED",
                    "treatment": "SKIPPED",
                    "tomato": "SKIPPED",
                    "action": action,
                })
            self._job = {
                "mission_id": "mission_" + uuid.uuid4().hex[:12],
                "started_at": now,
                "stage": "PREFLIGHT",
                "stage_index": 0,
                "next_change": now,
                "plants": plants,
                "plant_index": -1,
                "reason": "Demo mission started",
                "summary": None,
            }
            self._event("START", "Preflight and presentation mode checks")
            return self.snapshot()

    def pause(self):
        with self.lock:
            if not self.active():
                raise MissionError("No active mission", 409)
            self.state = "PAUSED"
            self._event("PAUSE", "Presentation checkpoint")
            self._job["reason"] = "Presentation paused"
            return self.snapshot()

    def continue_mission(self):
        with self.lock:
            if self.state != "PAUSED":
                raise MissionError("Mission is not paused", 409)
            self.state = "RUNNING"
            self._job["next_change"] = self.clock()
            self._job["reason"] = "Presentation resumed"
            self._event("CONTINUE", "Presentation resumed")
            return self.snapshot()

    def abort(self, reason="Mission aborted"):
        with self.lock:
            if self._job is None:
                self.state = "ABORTED"
                return self.snapshot()
            self.state = "ABORTED"
            self._job["reason"] = reason
            self._event("ABORT", reason)
            return self.snapshot()

    def _event(self, kind, detail):
        self.events.append({
            "time": self.clock(),
            "kind": kind,
            "detail": detail,
        })
        if len(self.events) > 200:
            self.events.pop(0)

    def poll(self):
        with self.lock:
            if self._job is None or self.state != "RUNNING":
                return self.snapshot()
            if self.manual:
                # Operator-driven: only advance() moves the mission on.
                return self.snapshot()
            now = self.clock()
            if now < self._job["next_change"]:
                return self.snapshot()

            job = self._job
            stage = job["stage"]
            if stage == "PREFLIGHT":
                job["stage"] = "HOME"
                job["stage_index"] = 1
                job["reason"] = "Safety preflight passed in presentation mode"
                self._event("PREFLIGHT", "Serial, camera and safety labels displayed")
            elif stage == "HOME":
                job["stage"] = "NAVIGATE"
                job["stage_index"] = 2
                job["plant_index"] = 0
                job["reason"] = "Starting simulated route to Plant 1"
                self._event("NAVIGATE", "Plant 1")
            elif stage == "NAVIGATE":
                index = job["plant_index"]
                plant = job["plants"][index]
                plant["status"] = "INSPECTING"
                job["stage"] = "INSPECT"
                job["stage_index"] = 3
                job["reason"] = "Inspecting Plant %d" % (index + 1)
                self._event("INSPECT", "Plant %d: %s" % (index + 1, plant["class"]))
            elif stage == "INSPECT":
                index = job["plant_index"]
                plant = job["plants"][index]
                plant["inspection"] = "COMPLETED"
                job["stage"] = "SOIL_PROBE"
                job["stage_index"] = 4
                job["reason"] = "Running bounded soil-probe decision"
            elif stage == "SOIL_PROBE":
                index = job["plant_index"]
                plant = job["plants"][index]
                if index < 2:
                    plant["soil"] = "DAMP" if index == 0 else "DRY"
                else:
                    plant["soil"] = "NOT_REQUIRED"
                job["stage"] = "DECIDE"
                job["stage_index"] = 5
                job["reason"] = "Plant %d soil decision complete" % (index + 1)
            elif stage == "DECIDE":
                index = job["plant_index"]
                plant = job["plants"][index]
                if index == 0:
                    plant["water"] = "QUEUED"
                elif index == 1:
                    plant["water"] = "QUEUED"
                    plant["treatment"] = "QUEUED"
                else:
                    plant["tomato"] = "QUEUED"
                job["stage"] = "ACT"
                job["stage_index"] = 6
                job["reason"] = "Executing bounded presentation action"
            elif stage == "ACT":
                index = job["plant_index"]
                plant = job["plants"][index]
                if index == 0:
                    plant["water"] = "COMPLETE"
                    result = "Water action demonstrated"
                elif index == 1:
                    plant["water"] = "COMPLETE"
                    plant["treatment"] = "COMPLETE"
                    result = "Water and treatment actions demonstrated"
                else:
                    plant["tomato"] = "COMPLETE"
                    result = "Tomato pick sequence demonstrated"
                plant["status"] = "COMPLETE"
                self._event("ACTION", "Plant %d: %s" % (index + 1, result))
                if index + 1 < len(job["plants"]):
                    job["plant_index"] = index + 1
                    job["stage"] = "NAVIGATE"
                    job["stage_index"] = 2
                    job["reason"] = "Proceeding to next plant"
                else:
                    job["stage"] = "RETURN"
                    job["stage_index"] = 7
                    job["reason"] = "All stations complete; returning HOME"
            elif stage == "RETURN":
                job["stage"] = "REPORT"
                job["stage_index"] = 8
                job["reason"] = "Mission report ready"
            elif stage == "REPORT":
                completed = sum(1 for plant in job["plants"] if plant["status"] == "COMPLETE")
                job["summary"] = {
                    "mission_id": job["mission_id"],
                    "completed_plants": completed,
                    "total_plants": len(job["plants"]),
                    "water_actions": sum(1 for plant in job["plants"] if plant["water"] == "COMPLETE"),
                    "treatment_actions": sum(1 for plant in job["plants"] if plant["treatment"] == "COMPLETE"),
                    "tomato_picks": sum(1 for plant in job["plants"] if plant["tomato"] == "COMPLETE"),
                    "camera": "PRESENTATION",
                    "navigation": "SIMULATED",
                    "hardware_commands": 0,
                }
                job["stage"] = "COMPLETED"
                job["stage_index"] = 9
                job["reason"] = "Full presentation mission completed"
                self.state = "COMPLETED"
                self._event("COMPLETE", "Three stations and report complete")
            job["next_change"] = now + 1.5
            return self.snapshot()

    def snapshot(self):
        with self.lock:
            if self._job is None:
                return {
                    "active": False,
                    "state": self.state,
                    "mission_id": None,
                    "stage": "IDLE",
                    "stage_index": 0,
                    "progress": 0,
                    "reason": "No mission started",
                    "plants": [],
                    "events": list(self.events),
                    "summary": None,
                    "mode": "PRESENTATION",
                    "manual": self.manual,
                    "hardware_commands": 0,
                }
            job = self._job
            progress = int(100 * job["stage_index"] / 9)
            return {
                "active": self.state in ("RUNNING", "PAUSED"),
                "state": self.state,
                "mission_id": job["mission_id"],
                "stage": job["stage"],
                "stage_index": job["stage_index"],
                "progress": progress,
                "reason": job["reason"],
                "plants": copy.deepcopy(job["plants"]),
                "events": list(self.events[-30:]),
                "summary": copy.deepcopy(job["summary"]),
                "mode": "PRESENTATION",
                "manual": self.manual,
                "hardware_commands": 0,
            }
