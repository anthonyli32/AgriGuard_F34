"""Pure AgriGuard travel intentions; no I/O and no hardware execution."""

import math
import threading


TERMINAL = frozenset(("ABORTED", "FAILED", "WOULD_ARRIVE"))
MOTION = frozenset(("ALIGN_LEFT", "ALIGN_RIGHT", "APPROACH"))


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def valid_box(box):
    if not isinstance(box, dict):
        return False
    values = [box.get(key) for key in ("x", "y", "w", "h")]
    if not all(finite_number(value) for value in values):
        return False
    x, y, width, height = values
    return (
        x >= 0
        and y >= 0
        and width > 0
        and height > 0
        and x + width <= 1.0
        and y + height <= 1.0
    )


def _never_arrives(observation):
    return False


class DryRunController(object):
    """Evaluate trusted observations and emit non-executable intentions."""

    def __init__(self, target_id, started_at, arrival_policy=None):
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError("Stable tracker target_id required")
        if not finite_number(started_at):
            raise ValueError("Monotonic started_at required")
        if arrival_policy is not None and not callable(arrival_policy):
            raise ValueError("arrival_policy must be callable")

        self.target_id = target_id
        self.started_at = started_at
        self.last_now = started_at
        self.last_seq = -1
        self.last_capture = float("-inf")
        self.not_before = started_at
        self.arrival_policy = (
            _never_arrives if arrival_policy is None else arrival_policy
        )

        self.state = "ACQUIRE_TARGET"
        self.reason = "STARTED"
        self.stable = 0
        self.lost_since = None
        self.pending = None
        self.proposals = 0
        self.error_x = None
        self.blockers = []

        # Provisional dry-run settings; not hardware calibration.
        self.deadband = 0.08
        self.required_stable = 3
        self.max_frame_age_s = 1.0
        self.loss_timeout_s = 2.0
        self.job_timeout_s = 60.0
        self.settle_s = 0.4
        self.max_proposals = 30

    def snapshot(self, intent=None):
        if intent is None:
            intent = (
                "STOP"
                if self.state == "ACQUIRE_TARGET" or self.state in TERMINAL
                else "WAIT"
            )
        return {
            "dry_run": True,
            "hardware_execution": False,
            "state": self.state,
            "reason": self.reason,
            "target_id": self.target_id,
            "frame_seq": self.last_seq if self.last_seq >= 0 else None,
            "error_x": self.error_x,
            "stable_frames": self.stable,
            "intent": intent,
            "pending": dict(self.pending) if self.pending else None,
            "blockers": list(self.blockers),
        }

    def _clock(self, now):
        if not finite_number(now) or now < self.last_now:
            raise ValueError("Monotonic time must be finite and nondecreasing")
        self.last_now = now

    def _end(self, state, reason):
        self.state = state
        self.reason = reason
        self.pending = None
        self.stable = 0
        return self.snapshot("STOP")

    def abort(self):
        if self.state not in TERMINAL:
            return self._end("ABORTED", "USER_ABORT")
        return self.snapshot()

    def acknowledge_simulated_action(self, proposal_id, now):
        self._clock(now)
        if self.state in TERMINAL:
            raise ValueError("Session is terminal")
        if now - self.started_at >= self.job_timeout_s:
            return self._end("FAILED", "JOB_TIMEOUT")
        if not self.pending or proposal_id != self.pending["id"]:
            raise ValueError("Unknown or already acknowledged proposal")

        self.pending = None
        self.not_before = now + self.settle_s
        self.state = "SETTLING"
        self.reason = "SIMULATED_COMPLETION"
        self.stable = 0
        return self.snapshot("WAIT")

    def _propose(self, intent):
        if self.proposals >= self.max_proposals:
            return self._end("FAILED", "PROPOSAL_BUDGET")

        self.proposals += 1
        self.pending = {
            "id": self.proposals,
            "intent": intent,
            "executable": False,
        }
        self.state = "ALIGN" if intent.startswith("ALIGN_") else "APPROACH"
        self.reason = "DRY_RUN_PROPOSAL"
        return self.snapshot(intent)

    def _lose_target(self, now):
        self.pending = None
        self.stable = 0
        self.error_x = None
        if self.lost_since is None:
            self.lost_since = now
        if now - self.lost_since >= self.loss_timeout_s:
            return self._end("ABORTED", "TARGET_LOST_TIMEOUT")
        self.state = "ACQUIRE_TARGET"
        self.reason = "TARGET_MISSING_OR_AMBIGUOUS"
        return self.snapshot("STOP")

    def evaluate(self, observation, now):
        self._clock(now)

        if self.state in TERMINAL:
            return self.snapshot()
        if now - self.started_at >= self.job_timeout_s:
            return self._end("FAILED", "JOB_TIMEOUT")
        if not isinstance(observation, dict):
            return self._end("FAILED", "INVALID_OBSERVATION")

        blockers = observation.get("blockers")
        if not isinstance(blockers, list) or any(
            not isinstance(blocker, str) for blocker in blockers
        ):
            self.blockers = ["READINESS_UNKNOWN"]
            return self._end("ABORTED", "READINESS_UNKNOWN")
        self.blockers = list(blockers)
        if blockers:
            return self._end("ABORTED", "READINESS_BLOCKED")
        if observation.get("path_clear") is not True:
            self.blockers.append("PATH_NOT_CONFIRMED")
            return self._end("ABORTED", "PATH_NOT_CONFIRMED")
        if observation.get("stopped") is not True:
            self.blockers.append("CHASSIS_NOT_STOPPED")
            return self._end("ABORTED", "CHASSIS_NOT_STOPPED")

        seq = observation.get("frame_seq")
        captured = observation.get("captured_at")
        if (
            not isinstance(seq, int)
            or isinstance(seq, bool)
            or seq < 0
            or not finite_number(captured)
            or captured > now
        ):
            self.blockers.append("INVALID_FRAME_METADATA")
            return self._end("FAILED", "INVALID_FRAME_METADATA")

        if seq <= self.last_seq or captured <= self.last_capture:
            self.stable = 0
            self.reason = "DUPLICATE_OR_OUT_OF_ORDER"
            return self.snapshot("WAIT")

        self.last_seq = seq
        self.last_capture = captured
        if now - captured > self.max_frame_age_s:
            self.stable = 0
            self.state = "WAITING_FOR_FRAME"
            self.reason = "STALE_FRAME"
            return self.snapshot("WAIT")

        target = observation.get("target")
        matched = (
            isinstance(target, dict)
            and target.get("id") == self.target_id
            and target.get("confirmed") is True
            and target.get("ambiguous") is False
            and valid_box(target.get("box"))
        )
        if not matched:
            return self._lose_target(now)
        self.lost_since = None

        if self.pending:
            self.reason = "AWAITING_SIMULATED_COMPLETION"
            return self.snapshot("WAIT")

        if now < self.not_before or captured <= self.not_before:
            self.stable = 0
            self.state = "SETTLING"
            self.reason = "NEED_POST_SETTLE_FRAME"
            return self.snapshot("WAIT")

        box = target["box"]
        self.error_x = 2.0 * (box["x"] + box["w"] / 2.0 - 0.5)
        if abs(self.error_x) > self.deadband:
            self.stable = 0
            return self._propose(
                "ALIGN_RIGHT" if self.error_x > 0 else "ALIGN_LEFT"
            )

        self.stable += 1
        self.state = "VERIFY_ALIGNMENT"
        self.reason = "ACCUMULATING_STABLE_FRAMES"
        if self.stable < self.required_stable:
            return self.snapshot("WAIT")

        if self.arrival_policy(observation) is True:
            return self._end("WOULD_ARRIVE", "DRY_RUN_ARRIVAL")
        return self._propose("APPROACH")


class DryRunError(Exception):
    def __init__(self, message, status=409):
        Exception.__init__(self, message)
        self.status = status


class DryRunService(object):
    """Serialize transitions for one session; observations are trusted internal inputs."""

    def __init__(self):
        self._lock = threading.RLock()
        self._controller = None

    def start(self, target_id, now, arrival_policy=None):
        with self._lock:
            if self._controller and self._controller.state not in TERMINAL:
                raise DryRunError("A dry-run session is already active", 409)
            try:
                self._controller = DryRunController(
                    target_id, now, arrival_policy=arrival_policy
                )
            except ValueError as exc:
                raise DryRunError(str(exc), 400)
            return self._controller.snapshot()

    def evaluate(self, observation, now):
        with self._lock:
            controller = self._require_session()
            try:
                return controller.evaluate(observation, now)
            except ValueError as exc:
                raise DryRunError(str(exc), 400)

    def acknowledge_simulated_action(self, proposal_id, now):
        with self._lock:
            controller = self._require_session()
            try:
                return controller.acknowledge_simulated_action(proposal_id, now)
            except ValueError as exc:
                raise DryRunError(str(exc), 409)

    def abort(self):
        with self._lock:
            return self._require_session().abort()

    def snapshot(self):
        with self._lock:
            if self._controller is None:
                return {
                    "dry_run": True,
                    "hardware_execution": False,
                    "state": "IDLE",
                    "reason": "NO_SESSION",
                    "target_id": None,
                    "frame_seq": None,
                    "error_x": None,
                    "stable_frames": 0,
                    "intent": "STOP",
                    "pending": None,
                    "blockers": [],
                }
            return self._controller.snapshot()

    def _require_session(self):
        if self._controller is None:
            raise DryRunError("No dry-run session is active", 409)
        return self._controller
