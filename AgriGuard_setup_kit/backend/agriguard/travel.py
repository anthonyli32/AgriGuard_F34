"""Auto-travel framework: job lifecycle only, no driving algorithm.

A TravelController owns at most one TravelJob. Real driving is deliberately not
implemented here; ``AGRIGUARD_TRAVEL=real`` fails at startup. ``sim`` is the
deterministic, hardware-free controller used by tests and the dev dashboard.
The simulation advances when polled (dashboard / status / action guards poll),
so there is no background thread and no nondeterministic timing.
"""
import os
import threading
import time

ACTIVE_STATES = ("RUNNING", "ARRIVING")
FINAL_STATES = ("ARRIVED", "ABORTED", "FAILED")


class TravelError(Exception):
    def __init__(self, message, status=409):
        Exception.__init__(self, message)
        self.status = status


class TravelJob(object):
    """One plant's journey from the selected photo to arrival."""

    def __init__(self, plant_id, duration_s, clock=time.time):
        self.plant_id = plant_id
        self.duration_s = max(0.0, float(duration_s))
        self.clock = clock
        self.state = "PENDING"
        self.started_at = None
        self.finished_at = None
        self.arrival_photo_id = None
        self.relative_pose = None
        self.approach = None
        self.error = None
        self._elapsed = 0.0

    # ---- lifecycle -----------------------------------------------------
    def start(self):
        if self.state != "PENDING":
            raise TravelError("Travel job already started")
        self.state = "RUNNING"
        self.started_at = self.clock()
        return self

    def elapsed(self):
        if self.started_at is None:
            return 0.0
        if self.state in FINAL_STATES or self.state == "ARRIVING":
            return self._elapsed
        return max(0.0, self.clock() - self.started_at)

    def progress(self):
        if self.state == "PENDING":
            return 0.0
        if self.duration_s <= 0:
            return 1.0
        return round(min(1.0, self.elapsed() / self.duration_s), 3)

    def due(self):
        return self.state == "RUNNING" and self.elapsed() >= self.duration_s

    def begin_arrival(self):
        if not self.due():
            return False
        self._elapsed = self.elapsed()
        self.state = "ARRIVING"
        return True

    def finish_arrival(self, arrival_photo_id, relative_pose, approach):
        if self.state != "ARRIVING":
            return False
        self.arrival_photo_id = arrival_photo_id
        self.relative_pose = relative_pose
        self.approach = approach
        self.state = "ARRIVED"
        self.finished_at = self.clock()
        return True

    def fail(self, message):
        if self.state in FINAL_STATES:
            return False
        self._elapsed = self.elapsed()
        self.error = str(message)
        self.state = "FAILED"
        self.finished_at = self.clock()
        return True

    def abort(self):
        if self.state in FINAL_STATES:
            return False
        self._elapsed = self.elapsed()
        self.state = "ABORTED"
        self.finished_at = self.clock()
        return True

    # ---- reporting -----------------------------------------------------
    def status(self):
        return {"plant_id": self.plant_id, "state": self.state,
                "progress": self.progress(), "started_at": self.started_at,
                "elapsed_s": round(self.elapsed(), 3), "duration_s": self.duration_s}

    def result(self):
        out = self.status()
        out.update({"arrival_photo_id": self.arrival_photo_id,
                    "relative_pose": self.relative_pose,
                    "approach": self.approach, "error": self.error})
        return out


class TravelController(object):
    """Interface. Subclasses implement start/abort/poll."""

    enabled = False

    def start(self, plant):
        raise TravelError("Auto travel not enabled", 409)

    def poll(self):
        return None

    def active(self):
        return False

    def abort(self):
        raise TravelError("No travel job to abort", 409)

    def abort_for_plant(self, plant_id):
        return False

    def snapshot(self):
        return {"enabled": self.enabled, "job": None}


class DisabledTravelController(TravelController):
    """Default: Select returns 409 'Auto travel not enabled'."""


class ManualTravelController(TravelController):
    """Manual travel session: Select creates a job; no movement is invented."""

    enabled = True

    def __init__(self, store, camera):
        self.store = store
        self.camera = camera
        self._lock = threading.RLock()
        self.job = None
        self.plant = None

    def start(self, plant):
        with self._lock:
            if self.job is not None and self.job.state in ACTIVE_STATES:
                raise TravelError("A travel job is already running", 409)
            self.plant = dict(plant)
            job = TravelJob(plant["id"], 0.0)
            job.start()
            job._elapsed = 0.0
            self.job = job
            return job

    def active(self):
        with self._lock:
            return self.job is not None and self.job.state in ACTIVE_STATES

    def abort(self):
        with self._lock:
            job = self.job
            if job is None or job.state not in ACTIVE_STATES:
                raise TravelError("No travel job to abort", 409)
            job.abort()
            plant_id = job.plant_id
        self.store.abort_travel(plant_id)
        return job

    def abort_for_plant(self, plant_id):
        with self._lock:
            job = self.job
            if job is None or job.plant_id != plant_id or job.state not in ACTIVE_STATES:
                return False
            job.abort()
        self.store.abort_travel(plant_id)
        return True

    def confirm_arrival(self, arrival_photo_id=None):
        with self._lock:
            job = self.job
            if job is None or job.state != "RUNNING":
                raise TravelError("No active manual travel job", 409)
            job.state = "ARRIVING"
            job._elapsed = job.elapsed()
            job.finish_arrival(arrival_photo_id, None, {"source": "manual"})
            plant_id = job.plant_id
        if arrival_photo_id:
            self.store.complete_travel(
                plant_id,
                arrival_photo_id,
                {"valid": False, "x_mm": 0.0, "y_mm": 0.0, "heading_deg": 0.0},
                {"source": "manual"},
            )
        else:
            plant = self.store.plant(plant_id)
            self.store.complete_travel(
                plant_id,
                plant["selected_photo_id"],
                {"valid": False, "x_mm": 0.0, "y_mm": 0.0, "heading_deg": 0.0},
                {"source": "manual"},
            )
        return job

    def snapshot(self):
        with self._lock:
            return {"enabled": self.enabled,
                    "mode": "manual",
                    "job": self.job.status() if self.job else None}


class SimulatedTravelController(TravelController):
    """Deterministic arrival: a fixed duration, then one camera photo + pose.

    No motors are driven. The arrival photo comes from the injected camera
    adapter, so a missing camera ends the job as FAILED instead of inventing one.
    """

    enabled = True

    def __init__(self, store, camera, clock=time.time, duration_s=3.0,
                 pose_fn=None, tof_fn=None):
        self.store = store
        self.camera = camera
        self.clock = clock
        self.duration_s = max(0.0, float(duration_s))
        self.pose_fn = pose_fn or self._default_pose
        self.tof_fn = tof_fn
        self._lock = threading.RLock()
        self.job = None
        self.plant = None

    # ---- interface -----------------------------------------------------
    def start(self, plant):
        with self._lock:
            if self.job is not None and self.job.state in ACTIVE_STATES:
                raise TravelError("A travel job is already running", 409)
            self.plant = dict(plant)
            job = TravelJob(plant["id"], self.duration_s, clock=self.clock)
            job.start()
            self.job = job
            return job

    def active(self):
        with self._lock:
            return self.job is not None and self.job.state in ACTIVE_STATES

    def abort(self):
        with self._lock:
            job = self.job
            if job is None or job.state not in ACTIVE_STATES:
                raise TravelError("No travel job to abort", 409)
            job.abort()
        self._store_abort(job.plant_id)
        return job

    def abort_for_plant(self, plant_id):
        with self._lock:
            job = self.job
            if job is None or job.plant_id != plant_id or job.state not in ACTIVE_STATES:
                return False
            job.abort()
        self._store_abort(plant_id)
        return True

    def poll(self):
        """Advance the simulated job. Never raises; returns the job or None."""
        with self._lock:
            job = self.job
            if job is None or job.state != "RUNNING" or not job.due():
                return job
            if not job.begin_arrival():
                return job

        # Camera capture can take seconds: do it without the lock so an abort
        # request (STOP) can win while the robot is taking its arrival photo.
        try:
            data = self.camera.capture()
            photo = self.store.save_photo(data, self.camera.name)
            pose = self.pose_fn(self.plant)
            approach = self._approach(self.plant)
        except Exception as e:  # Presentation mode reuses the selected photo if capture is unavailable
            photo = None
            pose = self.pose_fn(self.plant)
            approach = self._approach(self.plant)
            photo_id = (self.plant.get("selected_photo_id")
                        if getattr(self.camera, "name", "") == "none" else None)
            if not photo_id:
                with self._lock:
                    if job.state == "ARRIVING":
                        job.fail(e)
                        self._store_fail(job.plant_id, e)
                return job
            photo = {"photo_id": photo_id}

        with self._lock:
            if job.state != "ARRIVING":
                return job  # aborted meanwhile; discard the photo
            job.finish_arrival(photo["photo_id"], pose, approach)
            try:
                self.store.complete_travel(job.plant_id, photo["photo_id"], pose, approach)
            except Exception as e:
                job.fail(e)
                self._store_fail(job.plant_id, e)
            return job

    def snapshot(self):
        try:
            self.poll()
        except Exception as e:  # defensive: status must stay readable
            with self._lock:
                if self.job is not None and self.job.error is None:
                    self.job.fail(e)
        with self._lock:
            return {"enabled": True, "job": None if self.job is None else self.job.result()}

    # ---- helpers -------------------------------------------------------
    def _store_abort(self, plant_id):
        try:
            self.store.abort_travel(plant_id)
        except Exception:
            pass

    def _store_fail(self, plant_id, message):
        try:
            self.store.fail_travel(plant_id, message)
        except Exception:
            pass

    @staticmethod
    def _default_pose(plant):
        box = plant.get("box") or {}
        cx = float(box.get("x", 0.0)) + float(box.get("w", 0.0)) / 2.0
        return {"x_mm": round((cx - 0.5) * 600.0, 1), "y_mm": 250.0,
                "heading_deg": 0.0, "source": "simulated", "valid": True}

    def _approach(self, plant):
        out = {"box": plant.get("box"), "tof_mm": None}
        if self.tof_fn is not None:
            try:
                tof = self.tof_fn()
            except Exception:
                tof = None
            if tof and tof.get("fresh") and tof.get("mm") is not None:
                out["tof_mm"] = int(tof["mm"])
        return out


def make_travel_controller(store=None, camera=None, tof_fn=None, env=None):
    env = os.environ if env is None else env
    kind = (env.get("AGRIGUARD_TRAVEL") or "off").strip().lower()
    if kind == "off":
        return DisabledTravelController()
    if kind == "manual":
        if store is None or camera is None:
            raise ValueError("AGRIGUARD_TRAVEL=manual needs a store and a camera")
        return ManualTravelController(store, camera)
    if kind == "sim":
        try:
            duration = float(env.get("AGRIGUARD_TRAVEL_SECONDS", "3"))
        except ValueError:
            raise ValueError("AGRIGUARD_TRAVEL_SECONDS must be a number")
        if not 0.0 <= duration <= 600.0:
            raise ValueError("AGRIGUARD_TRAVEL_SECONDS must be 0-600")
        if store is None or camera is None:
            raise ValueError("AGRIGUARD_TRAVEL=sim needs a store and a camera")
        return SimulatedTravelController(store, camera, duration_s=duration, tof_fn=tof_fn)
    if kind == "real":
        raise ValueError("AGRIGUARD_TRAVEL=real is not implemented: the driving algorithm "
                         "is being designed separately")
    raise ValueError("AGRIGUARD_TRAVEL must be off, manual, sim or real")
