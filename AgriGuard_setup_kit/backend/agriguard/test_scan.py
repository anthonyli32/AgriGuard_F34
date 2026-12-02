"""One-shot, nonblocking Test Scan state machine (simulated or linked)."""

import os
import threading
import time

SCAN_POSE = (43, 91, 68, 90, 86)
SECOND_POSE = (36, 72, 90, 0, 90)
TOF_CLOSE_MM = 20


class TestScanController(object):
    ACTIVE = ("ARM_SCAN", "SCAN_SETTLE", "CAPTURE", "APPROACH_CHECK",
              "APPROACH_WAIT", "APPROACH_PULSE", "APPROACH_STOPPED",
              "ARM_SECOND", "SECOND_SETTLE", "ARM_RETURN", "RETURN_SETTLE")

    def __init__(self, link, store, camera, detector_service, travel,
                 clock=time.time, env=None, preflight=None):
        self.link, self.store, self.camera, self.detector = link, store, camera, detector_service
        self.travel, self.clock, self._preflight = travel, clock, preflight
        env = os.environ if env is None else env
        self.settle_s = self._float(env.get("AGRIGUARD_TEST_SCAN_SETTLE_S"), 0.5)
        self.dwell_s = self._float(env.get("AGRIGUARD_TEST_SCAN_DWELL_S"), 0.5)
        self.approach_pulse_ms = self._int(env.get("AGRIGUARD_TEST_SCAN_APPROACH_PULSE_MS"))
        self.approach_max_time_s = self._float_optional(env.get("AGRIGUARD_TEST_SCAN_APPROACH_MAX_TIME_S"))
        self.approach_max_distance_mm = self._float_optional(env.get("AGRIGUARD_TEST_SCAN_APPROACH_MAX_DISTANCE_MM"))
        self._lock = threading.RLock()
        self._job = None

    @staticmethod
    def _float(value, default):
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _float_optional(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def bounds(self):
        return {"settle_s": self.settle_s, "dwell_s": self.dwell_s,
                "approach_pulse_ms": self.approach_pulse_ms,
                "approach_max_time_s": self.approach_max_time_s,
                "approach_max_distance_mm": self.approach_max_distance_mm,
                "approach_enabled": self.approach_bounds_complete(),
                "front_threshold_mm": TOF_CLOSE_MM}

    def approach_bounds_complete(self):
        return (self.approach_pulse_ms is not None and 50 <= self.approach_pulse_ms <= 250
                and self.approach_max_time_s is not None and self.approach_max_time_s > 0
                and self.approach_max_distance_mm is not None and self.approach_max_distance_mm > 0)

    def start(self, joint_limits, arm_bench, commissioning_status=None):
        with self._lock:
            if self._job is not None and self._job["stage"] in self.ACTIVE:
                return False, "A Test Scan is already active"
            if not arm_bench:
                return False, "Arm bench mode is off"
            if commissioning_status is not None and commissioning_status.get("commissioning_enabled") is False:
                return False, "Firmware arm commissioning is disabled"
            for pose_name, pose in (("SCAN_POSE", SCAN_POSE), ("SECOND_POSE", SECOND_POSE)):
                for i, angle in enumerate(pose):
                    low, high = joint_limits[i]
                    if not low <= angle <= high:
                        return False, "%s out of configured joint limits" % pose_name
            snap = self.link.snapshot()
            if not snap.get("connected"):
                return False, "Serial unavailable"
            if snap.get("latched"):
                return False, "STOP latch is active"
            if snap.get("moving"):
                return False, "Chassis is moving"
            if self.travel.active():
                return False, "Concurrent travel job blocks Test Scan"
            arm = snap.get("arm") or {}
            if arm.get("state") not in ("DETACHED", "PARTIAL", "INITIALIZED"):
                return False, "Arm state does not allow Test Scan"
            caps = snap.get("caps") or {}
            if caps.get("ARM") != 1 or caps.get("FTOF") != 1:
                return False, "ARM or front-ToF firmware capability is missing"
            if self._preflight is not None and not self._preflight(snap).get("blocking_ok"):
                return False, "Preflight blocks Test Scan"
            now = self.clock()
            self._job = {"stage": "ARM_SCAN", "complete": False, "abort_reason": None,
                         "completion_reason": None, "started_at": now, "stage_at": now,
                         "settle_until": None, "latest_image": None, "latest_results": None,
                         "scan_timestamp": None, "front": None, "approach_started_at": None,
                         "approach_distance_mm": 0.0, "pulse_count": 0,
                         "stop_requested_for_threshold": False}
        ok, msg = self.link.send("ARMPOSE,SCAN")
        if not ok:
            self.abort("ARM command failed: " + msg)
            return False, msg
        return True, "Test Scan started"

    def active(self):
        with self._lock:
            return self._job is not None and self._job["stage"] in self.ACTIVE

    def abort(self, reason):
        with self._lock:
            if self._job is None or self._job["complete"]:
                return
            self._job["stage"] = "ABORTED"
            self._job["abort_reason"] = reason
            self._job["completion_reason"] = reason
            self._job["complete"] = True

    def stop(self):
        ok, msg = self.link.send("STOP")
        self.abort("STOP requested")
        return ok, msg

    def snapshot(self):
        with self._lock:
            if self._job is None:
                return {"active": False, "stage": "IDLE", "complete": False,
                        "completion_reason": None, "abort_reason": None,
                        "latest_image": None, "latest_results": None,
                        "scan_timestamp": None, "front": None, "bounds": self.bounds()}
            out = dict(self._job)
            out["active"] = self.active()
            out["bounds"] = self.bounds()
            return out

    def _valid_front(self, snap):
        front = snap.get("tof_front")
        if not front or front.get("fresh") is not True:
            return None
        mm = front.get("mm")
        if isinstance(mm, bool) or not isinstance(mm, (int, float)) or mm < 0 or mm >= 255:
            return None
        return float(mm)

    def _arm_pose_complete(self, snap, pose):
        arm = snap.get("arm") or {}
        angles = arm.get("angles")
        return arm.get("state") == "INITIALIZED" and isinstance(angles, list) and len(angles) == 5 and all(a == b for a, b in zip(angles, pose))

    def _timeout(self, job, seconds, reason):
        if self.clock() - job["stage_at"] >= seconds:
            self.abort(reason)
            return True
        return False

    def poll(self):
        with self._lock:
            if self._job is None or self._job["stage"] not in self.ACTIVE:
                return self.snapshot()
            job = self._job
            stage = job["stage"]
            snap = self.link.snapshot()
            now = self.clock()
            if snap.get("latched"):
                self.abort("STOP latch became active")
                return self.snapshot()
            if snap.get("stale") or not snap.get("connected"):
                self.abort("Serial link lost or stale")
                return self.snapshot()

            if stage == "ARM_SCAN":
                if self._timeout(job, 15.0, "SCAN_POSE command completion timeout"):
                    return self.snapshot()
                if self._arm_pose_complete(snap, SCAN_POSE):
                    job["stage"] = "SCAN_SETTLE"
                    job["stage_at"] = now
                    job["settle_until"] = now + self.settle_s

            elif stage == "SCAN_SETTLE":
                if now >= job["settle_until"]:
                    job["stage"] = "CAPTURE"
                    job["stage_at"] = now

            elif stage == "CAPTURE":
                try:
                    data = self.camera.capture()
                    photo = self.store.save_photo(data, self.camera.name)
                    result = self.detector.detect(photo["photo_id"])
                    public = self.detector.public(result)
                except Exception as exc:
                    self.abort("Camera/inference failure: " + str(exc))
                    return self.snapshot()
                job["latest_image"] = {"photo_id": photo["photo_id"], "url": "/api/photo/" + photo["photo_id"]}
                job["latest_results"] = public
                job["scan_timestamp"] = now
                kept = public.get("kept") or []
                strawberry = any(str(d.get("cls", "")).lower() in ("strawberry", "strawberries") for d in kept)
                if strawberry:
                    job["stage"] = "COMPLETE"
                    job["complete"] = True
                    job["completion_reason"] = "Strawberry detected; scan complete at SCAN_POSE"
                    return self.snapshot()
                if not self.approach_bounds_complete():
                    self.abort("Approach rejected: missing or invalid approach bounds")
                    return self.snapshot()
                enc = snap.get("encoders")
                if not enc or enc.get("fresh") is not True:
                    self.abort("Approach rejected: fresh encoder telemetry missing")
                    return self.snapshot()
                job["stage"] = "APPROACH_CHECK"
                job["stage_at"] = now
                job["approach_started_at"] = now

            elif stage == "APPROACH_CHECK":
                mm = self._valid_front(snap)
                job["front"] = snap.get("tof_front")
                if mm is None:
                    self.abort("Front ToF invalid, stale, missing or errored")
                elif mm < TOF_CLOSE_MM:
                    job["stage"] = "APPROACH_STOPPED"
                    job["stage_at"] = now
                else:
                    job["stage"] = "APPROACH_WAIT"
                    job["stage_at"] = now

            elif stage == "APPROACH_WAIT":
                mm = self._valid_front(snap)
                job["front"] = snap.get("tof_front")
                if mm is None:
                    self.abort("Front ToF invalid, stale, missing or errored")
                elif mm < TOF_CLOSE_MM:
                    job["stage"] = "APPROACH_STOPPED"
                    job["stage_at"] = now
                elif now - job["approach_started_at"] >= self.approach_max_time_s:
                    self.abort("Approach maximum time exceeded")
                elif job["approach_distance_mm"] >= self.approach_max_distance_mm:
                    self.abort("Approach travel budget exceeded")
                else:
                    ok, msg = self.link.send("MOVE,F,%d" % self.approach_pulse_ms)
                    if not ok:
                        self.abort("Forward approach pulse refused: " + msg)
                    else:
                        job["stage"] = "APPROACH_PULSE"
                        job["stage_at"] = now
                        job["pulse_count"] += 1

            elif stage == "APPROACH_PULSE":
                mm = self._valid_front(snap)
                job["front"] = snap.get("tof_front")
                if mm is None:
                    self.link.send("STOP")
                    self.abort("Front ToF lost during pulse; STOP requested")
                elif mm < TOF_CLOSE_MM:
                    self.link.send("STOP")
                    job["stop_requested_for_threshold"] = True
                    job["stage"] = "APPROACH_STOPPED"
                    job["stage_at"] = now
                elif not snap.get("moving"):
                    enc = snap.get("encoders")
                    if enc and enc.get("fresh"):
                        job["approach_distance_mm"] = max(job["approach_distance_mm"],
                                                           abs(float(enc.get("mean_wheel_mm") or 0.0)))
                        job["stage"] = "APPROACH_WAIT"
                        job["stage_at"] = now
                    else:
                        self.abort("Pulse completion lacked fresh encoder telemetry")
                elif self._timeout(job, self.approach_max_time_s, "Approach pulse timeout"):
                    self.link.send("STOP")

            elif stage == "APPROACH_STOPPED":
                if snap.get("chassis_stopped") is True and not snap.get("moving"):
                    job["stage"] = "ARM_SECOND"
                    job["stage_at"] = now
                elif self._timeout(job, 5.0, "Fresh chassis-stopped telemetry timeout"):
                    return self.snapshot()

            elif stage == "ARM_SECOND":
                if self._timeout(job, 15.0, "SECOND_POSE command completion timeout"):
                    return self.snapshot()
                if not job.get("second_command_sent"):
                    ok, msg = self.link.send("ARMPOSE,SECOND")
                    if not ok:
                        self.abort("SECOND_POSE command failed: " + msg)
                        return self.snapshot()
                    job["second_command_sent"] = True
                elif self._arm_pose_complete(snap, SECOND_POSE):
                    job["stage"] = "SECOND_SETTLE"
                    job["stage_at"] = now
                    job["settle_until"] = now + self.dwell_s

            elif stage == "SECOND_SETTLE":
                if now >= job["settle_until"]:
                    job["stage"] = "ARM_RETURN"
                    job["stage_at"] = now

            elif stage == "ARM_RETURN":
                if snap.get("moving"):
                    self.abort("Chassis became active during arm positioning")
                else:
                    ok, msg = self.link.send("ARMPOSE,SCAN")
                    if not ok:
                        self.abort("SCAN_POSE return command failed: " + msg)
                    else:
                        job["stage"] = "RETURN_SETTLE"
                        job["stage_at"] = now

            elif stage == "RETURN_SETTLE":
                if self._timeout(job, 15.0, "SCAN_POSE return completion timeout"):
                    return self.snapshot()
                if self._arm_pose_complete(snap, SCAN_POSE):
                    job["stage"] = "COMPLETE"
                    job["complete"] = True
                    job["completion_reason"] = "SECOND_POSE dwell completed; returned to SCAN_POSE"
            return self.snapshot()
