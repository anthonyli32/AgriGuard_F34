"""Read-only camera-to-target observations for the AgriGuard dry-run flow."""

import copy
import math
import threading
import time

from .camera import CameraError
from .travel_dryrun import valid_box
from .vision.jetson_backend import DetectorError
from .vision.postprocess import ConfigError, iou
from .vision.tracker import TargetTracker


class ObservationError(Exception):
    def __init__(self, message, status=409):
        Exception.__init__(self, message)
        self.status = status


class StaleFrameError(ObservationError):
    pass


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def check_frame_freshness(frame, now, max_age_s):
    sequence = getattr(frame, "sequence", None)
    captured_at = getattr(frame, "timestamp", None)
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        raise ObservationError("Camera returned an invalid frame sequence")
    if not _finite(now) or not _finite(captured_at):
        raise ObservationError("Camera returned an invalid frame timestamp")
    if not _finite(max_age_s) or max_age_s <= 0:
        raise ObservationError("Frame freshness limit must be positive")
    age = now - captured_at
    if age < 0:
        raise ObservationError("Camera and backend monotonic clocks disagree")
    if age > max_age_s:
        raise StaleFrameError("Observation frame is stale")
    return age


def _centre_distance(first, second):
    first_x = first["x"] + first["w"] / 2.0
    first_y = first["y"] + first["h"] / 2.0
    second_x = second["x"] + second["w"] / 2.0
    second_y = second["y"] + second["h"] / 2.0
    return math.hypot(first_x - second_x, first_y - second_y)


class SelectedTargetAssociation(object):
    """A dedicated tracker pinned to one user-selected still-photo candidate."""

    # Both normalized center distance and IoU gates must pass; multiple matches fail closed.
    FIRST_MAX_CENTER_DISTANCE = 0.12
    FIRST_MIN_IOU = 0.20
    TRACK_MAX_CENTER_DISTANCE = 0.08
    TRACK_MIN_IOU = 0.25

    def __init__(self, reference, tracker=None):
        if not isinstance(reference, dict) or not valid_box(reference):
            raise ObservationError("Selected candidate has an invalid normalized box", 400)
        if not isinstance(reference.get("cls"), str) or not reference["cls"].strip():
            raise ObservationError("Selected candidate has no class label", 400)
        self.reference = dict(reference)
        self.reference["cls"] = self.reference["cls"].strip().lower()
        self.tracker = tracker or TargetTracker()
        self.pinned_track_id = None
        self.last_box = None
        self.lost = False

    @staticmethod
    def _same_class(reference, detection):
        label = detection.get("cls")
        return isinstance(label, str) and label.strip().lower() == reference["cls"]

    def _matches(self, reference, detections, max_distance, min_iou):
        return [
            detection
            for detection in detections
            if self._same_class(self.reference, detection)
            and valid_box(detection)
            and _centre_distance(reference, detection) <= max_distance
            and iou(reference, detection) >= min_iou
        ]

    def _target(self, box, confirmed, ambiguous=False):
        return {
            "id": "track-%d" % self.pinned_track_id,
            "track_id": self.pinned_track_id,
            "confirmed": bool(confirmed),
            "ambiguous": bool(ambiguous),
            "cls": self.reference["cls"],
            "box": dict((key, box[key]) for key in ("x", "y", "w", "h")),
        }

    def _track_exists(self):
        return any(track["id"] == self.pinned_track_id for track in self.tracker.tracks)

    def _miss(self, state):
        self.tracker.update([])
        if not self._track_exists():
            self.lost = True
            return {"state": "LOST", "target": None, "track_id": self.pinned_track_id}
        return {"state": state, "target": None, "track_id": self.pinned_track_id}

    def update(self, detections):
        if self.lost:
            return {"state": "LOST", "target": None, "track_id": self.pinned_track_id}

        if self.pinned_track_id is None:
            matches = self._matches(
                self.reference,
                detections,
                self.FIRST_MAX_CENTER_DISTANCE,
                self.FIRST_MIN_IOU,
            )
            if len(matches) > 1:
                return {"state": "AMBIGUOUS", "target": None, "track_id": None}
            if not matches:
                return {"state": "MISSING", "target": None, "track_id": None}

            detection = matches[0]
            result = self.tracker.update([detection])
            self.pinned_track_id = result["tracks"][-1]["id"]
            self.tracker.locked = self.pinned_track_id
            self.last_box = dict((key, detection[key]) for key in ("x", "y", "w", "h"))
            return {
                "state": "CONFIRMING",
                "target": self._target(detection, False),
                "track_id": self.pinned_track_id,
            }

        if not self._track_exists():
            self.lost = True
            return {"state": "LOST", "target": None, "track_id": self.pinned_track_id}

        matches = self._matches(
            self.last_box,
            detections,
            self.TRACK_MAX_CENTER_DISTANCE,
            self.TRACK_MIN_IOU,
        )
        if len(matches) > 1:
            return self._miss("AMBIGUOUS")
        if not matches:
            return self._miss("MISSING")

        result = self.tracker.update([matches[0]])
        current = result.get("target")
        if current is None or current["track_id"] != self.pinned_track_id:
            return {
                "state": "CONFIRMING",
                "target": self._target(matches[0], False),
                "track_id": self.pinned_track_id,
            }

        self.last_box = dict((key, current[key]) for key in ("x", "y", "w", "h"))
        return {
            "state": "CONFIRMED",
            "target": self._target(current, True),
            "track_id": self.pinned_track_id,
        }


class TravelObservationService(object):
    """Owns at most one camera lease and one read-only observation worker."""

    FRAME_WAIT_TIMEOUT_S = 2.0
    FIRST_FRAME_TIMEOUT_S = 15.0
    MAX_FRAME_AGE_S = 1.0
    OBSERVATION_FPS = 5.0
    ASSOCIATION_TIMEOUT_S = 5.0
    SHUTDOWN_JOIN_TIMEOUT_S = 5.0
    POLICY_BLOCKERS = (
        "BLOCKED_UNCALIBRATED_PATH_POLICY",
        "ARRIVAL_POLICY_UNCALIBRATED",
    )

    def __init__(self, camera, detection_service, readiness_provider, clock=None):
        self.camera = camera
        self.detection_service = detection_service
        self.readiness_provider = readiness_provider
        self.clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._generation = 0
        self._session = None
        self._worker = None
        self._closed = False

    @staticmethod
    def _idle_status():
        return {
            "mode": "LIVE_OBSERVATION_ONLY",
            "hardware_execution": False,
            "state": "IDLE",
            "worker_state": "STOPPED",
            "observation_state": "STOPPED",
            "stop_requested": False,
            "controller_evaluated": False,
            "controller_state": "NOT_EVALUATED",
            "intent": "STOP",
            "path_clear": None,
            "arrival_verified": False,
            "selected_photo_id": None,
            "selected_candidate_id": None,
            "target": None,
            "track_id": None,
            "frame_sequence": None,
            "frame_age_s": None,
            "frame_dimensions": None,
            "frame_timestamp_meaning": "host_monotonic_frame_receipt_not_sensor_exposure",
            "detection_duration_s": None,
            "alignment_error": None,
            "readiness_blockers": [],
            "policy_blockers": [],
            "last_error": None,
        }

    def snapshot(self):
        with self._lock:
            session = self._session
            if session is None:
                return self._idle_status()
            result = copy.deepcopy(session["status"])
            captured_at = session.get("captured_at")
            if captured_at is not None:
                age = self.clock() - captured_at
                result["frame_age_s"] = round(max(0.0, age), 3) if _finite(age) else None
                if (
                    session["active"]
                    and result["frame_age_s"] is not None
                    and result["frame_age_s"] > self.MAX_FRAME_AGE_S
                    and result["observation_state"] in ("CONFIRMED", "CONFIRMING")
                ):
                    result["observation_state"] = "STALE"
                    result["intent"] = "STOP"
                    result["target"] = None
                    result["alignment_error"] = None
            return result

    def _fail_start(self, session, error):
        with self._lock:
            if self._session is not session:
                return
            session["active"] = False
            session["status"].update(
                state="FAILED",
                worker_state="FAILED",
                observation_state="ERROR",
                last_error=str(error),
            )

    def start(self, photo_id, candidate_id, reference):
        if not isinstance(photo_id, str) or not photo_id:
            raise ObservationError("photo_id is required", 400)
        if not isinstance(candidate_id, str) or not candidate_id:
            raise ObservationError("candidate_id is required", 400)
        association = SelectedTargetAssociation(reference)

        with self._lock:
            if self._closed:
                raise ObservationError("Observation service is shutting down", 503)
            if self._session is not None and self._session["active"]:
                raise ObservationError("A dry-run observation is already active", 409)
            if self._worker is not None and self._worker.is_alive():
                raise ObservationError(
                    "Previous observation worker is still stopping; try again shortly",
                    409,
                )
            self._generation += 1
            event = threading.Event()
            status = self._idle_status()
            status.update(
                state="STARTING",
                worker_state="STARTING",
                observation_state="STARTING",
                selected_photo_id=photo_id,
                selected_candidate_id=candidate_id,
                readiness_blockers=["READINESS_UNKNOWN"],
                policy_blockers=list(self.POLICY_BLOCKERS),
            )
            session = {
                "generation": self._generation,
                "active": True,
                "stop_event": event,
                "camera_token": None,
                "association": association,
                "status": status,
                "captured_at": None,
            }
            self._session = session

        open_frames = getattr(self.camera, "open_full_frames", None)
        if not callable(open_frames):
            error = ObservationError(
                "Camera adapter does not support shared full-resolution frame leases",
                503,
            )
            self._fail_start(session, error)
            raise error
        try:
            lease = open_frames()
        except CameraError as exc:
            error = ObservationError("Camera startup failed: %s" % exc, 503)
            self._fail_start(session, error)
            raise error

        if (
            not isinstance(lease, tuple)
            or len(lease) != 2
            or not isinstance(lease[1], int)
            or isinstance(lease[1], bool)
            or lease[1] < 0
        ):
            close_frames = getattr(self.camera, "close_full_frames", None)
            if callable(close_frames):
                close_frames(lease[0] if isinstance(lease, tuple) and lease else lease)
            error = ObservationError("Camera returned an invalid full-resolution lease", 503)
            self._fail_start(session, error)
            raise error

        token, baseline = lease
        cancelled = False
        with self._lock:
            if self._session is not session or not session["active"]:
                cancelled = True
            else:
                session["camera_token"] = token
                session["status"].update(
                    state="RUNNING",
                    worker_state="RUNNING",
                    observation_state="ACQUIRING",
                )
                worker = threading.Thread(
                    target=self._run,
                    args=(session, token, baseline),
                    name="agriguard-travel-observation",
                )
                worker.daemon = True
                self._worker = worker
        if cancelled:
            close_frames = getattr(self.camera, "close_full_frames", None)
            if callable(close_frames):
                close_frames(token)
            raise ObservationError("Observation start was cancelled", 409)
        try:
            worker.start()
        except RuntimeError as exc:
            self._fail_start(session, exc)
            close_frames = getattr(self.camera, "close_full_frames", None)
            if callable(close_frames):
                close_frames(token)
            raise ObservationError("Could not start observation worker: %s" % exc, 503)
        return self.snapshot()

    def _current(self, session):
        with self._lock:
            return (
                self._session is session
                and session["active"]
                and session["generation"] == self._generation
                and not session["stop_event"].is_set()
            )

    def _publish(self, session, values, captured_at=None):
        with self._lock:
            if (
                self._session is not session
                or not session["active"]
                or session["generation"] != self._generation
            ):
                return False
            session["status"].update(copy.deepcopy(values))
            if captured_at is not None:
                session["captured_at"] = captured_at
            return True

    def _finish(self, session, state, observation_state, error=None):
        with self._lock:
            if self._session is not session or not session["active"]:
                return
            session["active"] = False
            session["status"].update(
                state=state,
                worker_state="FAILED" if state == "FAILED" else "STOPPED",
                observation_state=observation_state,
                intent="STOP",
                last_error=str(error) if error else None,
            )
            if state == "FAILED":
                session["status"]["target"] = None
                session["status"]["alignment_error"] = None

    def _worker_exited(self, session):
        with self._lock:
            if self._session is session and session["status"]["worker_state"] == "STOP_REQUESTED":
                session["status"]["worker_state"] = "STOPPED"

    def _readiness_blockers(self):
        result = self.readiness_provider()
        blockers = result.get("blockers") if isinstance(result, dict) else None
        if not isinstance(blockers, list) or any(
            not isinstance(blocker, str) for blocker in blockers
        ):
            return ["READINESS_UNKNOWN"]
        return list(blockers)

    @staticmethod
    def _alignment_error(target):
        if not isinstance(target, dict) or not target.get("box"):
            return None
        box = target["box"]
        return 2.0 * (box["x"] + box["w"] / 2.0 - 0.5)

    def _wait_for_period(self, session, cycle_started, period_s):
        remaining = period_s - max(0.0, self.clock() - cycle_started)
        if remaining > 0 and session["stop_event"].wait(remaining):
            return False
        return self._current(session)

    def _run(self, session, token, baseline):
        after_sequence = baseline
        association_started = self.clock()
        period_s = 1.0 / self.OBSERVATION_FPS
        first_frame = True
        try:
            next_frame = getattr(self.camera, "next_full_frame", None)
            if not callable(next_frame):
                self._finish(
                    session,
                    "FAILED",
                    "ERROR",
                    "Camera adapter does not support full-resolution frame waits",
                )
                return

            while self._current(session):
                cycle_started = self.clock()
                try:
                    frame = next_frame(
                        token,
                        after_sequence,
                        (
                            self.FIRST_FRAME_TIMEOUT_S
                            if first_frame
                            else self.FRAME_WAIT_TIMEOUT_S
                        ),
                        cancel_event=session["stop_event"],
                    )
                except CameraError as exc:
                    if session["stop_event"].is_set():
                        return
                    self._finish(session, "FAILED", "ERROR", exc)
                    return

                if not self._current(session):
                    return
                first_frame = False
                try:
                    check_frame_freshness(frame, self.clock(), self.MAX_FRAME_AGE_S)
                except StaleFrameError as exc:
                    after_sequence = getattr(frame, "sequence", after_sequence)
                    self._publish(
                        session,
                        {
                            "observation_state": "STALE",
                            "frame_sequence": after_sequence,
                            "frame_dimensions": [
                                getattr(frame, "width", None),
                                getattr(frame, "height", None),
                            ],
                            "target": None,
                            "alignment_error": None,
                            "intent": "STOP",
                            "last_error": str(exc),
                        },
                        captured_at=getattr(frame, "timestamp", None),
                    )
                    if not self._wait_for_period(session, cycle_started, period_s):
                        return
                    continue
                except ObservationError as exc:
                    self._finish(session, "FAILED", "ERROR", exc)
                    return

                after_sequence = frame.sequence
                inference_started = self.clock()
                try:
                    detected = self.detection_service.detect_frame(frame.data)
                except (DetectorError, ConfigError, ValueError) as exc:
                    self._finish(session, "FAILED", "ERROR", exc)
                    return
                inference_duration = max(0.0, self.clock() - inference_started)

                if not self._current(session):
                    return
                try:
                    frame_age = check_frame_freshness(
                        frame, self.clock(), self.MAX_FRAME_AGE_S
                    )
                except StaleFrameError as exc:
                    self._publish(
                        session,
                        {
                            "observation_state": "STALE",
                            "frame_sequence": frame.sequence,
                            "frame_dimensions": [frame.width, frame.height],
                            "detection_duration_s": round(inference_duration, 3),
                            "target": None,
                            "alignment_error": None,
                            "intent": "STOP",
                            "last_error": str(exc),
                        },
                        captured_at=frame.timestamp,
                    )
                    if not self._wait_for_period(session, cycle_started, period_s):
                        return
                    continue
                except ObservationError as exc:
                    self._finish(session, "FAILED", "ERROR", exc)
                    return

                associated = session["association"].update(detected["kept"])
                if (
                    associated["state"] == "AMBIGUOUS"
                    and session["association"].pinned_track_id is None
                ):
                    self._finish(
                        session,
                        "FAILED",
                        "AMBIGUOUS",
                        "Selected plant matched multiple live detections; recapture and reselect",
                    )
                    return
                if associated["state"] == "LOST":
                    self._finish(
                        session,
                        "FAILED",
                        "MISSING",
                        "Pinned target track was lost; recapture and reselect",
                    )
                    return
                if (
                    associated["state"] == "MISSING"
                    and session["association"].pinned_track_id is None
                    and self.clock() - association_started >= self.ASSOCIATION_TIMEOUT_S
                ):
                    self._finish(
                        session,
                        "FAILED",
                        "MISSING",
                        "Could not associate the selected candidate; recapture and reselect",
                    )
                    return

                blockers = self._readiness_blockers()
                target = associated["target"]
                self._publish(
                    session,
                    {
                        "state": "RUNNING",
                        "worker_state": "RUNNING",
                        "observation_state": associated["state"],
                        "target": target,
                        "track_id": associated["track_id"],
                        "frame_sequence": frame.sequence,
                        "frame_dimensions": [frame.width, frame.height],
                        "detection_duration_s": round(inference_duration, 3),
                        "alignment_error": self._alignment_error(target),
                        "frame_age_s": round(frame_age, 3),
                        "readiness_blockers": blockers,
                        "policy_blockers": list(self.POLICY_BLOCKERS),
                        "controller_evaluated": False,
                        "controller_state": "NOT_EVALUATED",
                        "path_clear": None,
                        "arrival_verified": False,
                        "intent": "STOP",
                        "last_error": None,
                    },
                    captured_at=frame.timestamp,
                )

                if not self._wait_for_period(session, cycle_started, period_s):
                    return
        finally:
            close_frames = getattr(self.camera, "close_full_frames", None)
            if callable(close_frames):
                try:
                    close_frames(token)
                except CameraError as exc:
                    with self._lock:
                        if self._session is session:
                            session["status"]["last_error"] = (
                                "Camera lease cleanup failed: %s" % exc
                            )
                            if session["active"]:
                                session["active"] = False
                                session["status"]["state"] = "FAILED"
                                session["status"]["worker_state"] = "FAILED"
                                session["status"]["observation_state"] = "ERROR"
            if self._current(session):
                self._finish(
                    session,
                    "FAILED",
                    "ERROR",
                    "Observation worker exited without a terminal state",
                )
            self._worker_exited(session)

    def abort(self):
        token = None
        with self._lock:
            session = self._session
            if session is None:
                return self._idle_status()
            if session["active"]:
                session["active"] = False
                self._generation += 1
                session["stop_event"].set()
                token = session.get("camera_token")
                session["camera_token"] = None
                session["status"].update(
                    state="ABORTED",
                    worker_state=(
                        "STOP_REQUESTED"
                        if self._worker is not None and self._worker.is_alive()
                        else "STOPPED"
                    ),
                    observation_state="STOPPED",
                    stop_requested=True,
                    target=None,
                    alignment_error=None,
                    intent="STOP",
                )
        if token is not None:
            close_frames = getattr(self.camera, "close_full_frames", None)
            if callable(close_frames):
                try:
                    close_frames(token)
                except CameraError as exc:
                    with self._lock:
                        if self._session is session:
                            session["status"]["last_error"] = (
                                "Camera lease cleanup failed: %s" % exc
                            )
        return self.snapshot()

    def close(self):
        with self._lock:
            self._closed = True
            worker = self._worker
        self.abort()
        if worker is not None and worker.is_alive():
            worker.join(self.SHUTDOWN_JOIN_TIMEOUT_S)
            if worker.is_alive():
                with self._lock:
                    if self._session is not None:
                        self._session["status"]["last_error"] = (
                            "Inference is still running; native detector calls cannot be forcibly cancelled"
                        )
