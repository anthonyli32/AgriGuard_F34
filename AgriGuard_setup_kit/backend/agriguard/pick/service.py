"""Glue between the pick sequence, calibration and the Arduino link.

Execution of any intent is OFF unless the server was started with
AGRIGUARD_PICK_EXEC=1, and even then every command goes through
ArduinoLink.send(), which enforces verified firmware / armed / not latched.
"""
import threading

from agriguard import protocol as P
from agriguard.store import validate_box
from .calibration import (JOINTS, STAGE_NEEDS, CalError, missing, ready_for_exec)
from .sequence import PickSequence

EVAL_STAGES = tuple(STAGE_NEEDS)


class ServiceError(Exception):
    def __init__(self, message, status=400):
        Exception.__init__(self, message)
        self.status = status


class PickService(object):
    def __init__(self, link, cal_store, exec_enabled=False):
        self.link, self.cals, self.exec_enabled = link, cal_store, bool(exec_enabled)
        self.seq = None
        self.lock = threading.RLock()

    def _tof(self, override=None):
        if override is not None:
            if not isinstance(override, dict) or not isinstance(override.get("mm"), int) \
                    or not isinstance(override.get("status"), int):
                raise ServiceError("tof override needs integer mm and status")
            return {"mm": override["mm"], "status": override["status"], "fresh": True}
        return self.link.snapshot().get("tof")

    # ---- dry run -------------------------------------------------------
    def evaluate(self, stage, box, tof=None, ctx=None):
        if stage not in EVAL_STAGES:
            raise ServiceError("stage must be one of %s" % ", ".join(EVAL_STAGES))
        cal = self.cals.load()
        need = missing(cal, STAGE_NEEDS[stage])
        if need:
            return {"stage": stage, "decision": None, "missing": need,
                    "note": "Calibration needed first: " + ", ".join(need)}
        if box is not None:
            box = validate_box(box)
        seq = PickSequence(cal)
        seq.force_stage(stage, ctx)
        return {"stage": stage, "missing": [], "tof": self._tof(tof),
                "decision": seq.step({"box": box, "tof": self._tof(tof)}),
                "note": "DRY RUN: nothing was sent to the Arduino"}

    # ---- teaching ------------------------------------------------------
    def teach(self, what, box):
        cal = self.cals.load()
        if what == "grasp_tof":
            t = self.link.snapshot().get("tof")
            if not t or not t.get("fresh") or t.get("status") != 0 or t["mm"] < cal["tof_min_valid_mm"]:
                raise ServiceError("No fresh valid ToF reading to teach from", 409)
            patch = {"tof_stop_mm": int(t["mm"])}
        else:
            if box is None:
                raise ServiceError("A box is required")
            box = validate_box(box)
            if what == "lift_y":
                patch = {"target_y": round(box["y"] + box["h"] / 2.0, 3)}
            elif what == "approach_h":
                patch = {"approach_box_h": round(box["h"], 3)}
            else:
                raise ServiceError("what must be lift_y, approach_h or grasp_tof")
        return self.cals.save(patch)

    # ---- guarded execution --------------------------------------------
    def state(self):
        cal = self.cals.load()
        ok, miss = ready_for_exec(cal)
        s = self.seq
        return {"exec_enabled": self.exec_enabled, "ready_for_exec": ok, "missing": miss,
                "stage": s.stage if s else "IDLE", "abort_reason": s.abort_reason if s else None,
                "counters": s.counters() if s else None}

    def start(self):
        with self.lock:
            if not self.exec_enabled:
                raise ServiceError("Execution disabled (start the server with AGRIGUARD_PICK_EXEC=1)", 403)
            cal = self.cals.load()
            ok, miss = ready_for_exec(cal)
            if not ok:
                raise ServiceError("Calibration incomplete: " + ", ".join(miss), 409)
            snap = self.link.snapshot()
            caps = snap.get("caps") or {}
            if not (snap.get("armed") and not snap.get("latched")):
                raise ServiceError("Robot must be armed and not latched", 409)
            if not (caps.get("STRAFE") and caps.get("GRIP") and caps.get("TOF")):
                raise ServiceError("Firmware must report STRAFE=1, TOF=1 and GRIP=1 (got %r)" % caps, 409)
            self.seq = PickSequence(cal)
            self.seq.start()
            return self.state()

    def abort(self):
        with self.lock:
            if self.seq:
                self.seq.abort("OPERATOR_ABORT")
            self.link.send("STOP")
            return self.state()

    def step(self, box):
        with self.lock:
            if not self.exec_enabled or self.seq is None:
                raise ServiceError("No active sequence", 409)
            if self.seq.stage in ("IDLE", "DONE", "ABORTED"):
                raise ServiceError("Sequence is %s" % self.seq.stage, 409)
            snap = self.link.snapshot()
            if snap.get("moving"):
                raise ServiceError("Wait: a pulse is still running", 409)
            if box is not None:
                box = validate_box(box)
            decision = self.seq.step({"box": box, "tof": snap.get("tof")})
            sent = self._execute(decision["intent"])
            if sent is not None and sent["failed"]:
                self.seq.abort("SEND_FAILED: " + sent["failed"])
                self.link.send("GRIP,STOP")
                decision = {"stage": "ABORTED", "intent": {"kind": "ABORT", "reason": self.seq.abort_reason},
                            "note": self.seq.abort_reason}
            return {"decision": decision, "sent": (sent or {}).get("cmds", [])}

    def _execute(self, intent):
        kind = intent["kind"]
        cmds = []
        if kind == "PULSE":
            cmds = [intent["cmd"]]
        elif kind == "ARM_JOINTS":
            cmds = ["GRIP,JOINT,%d,%d" % (JOINTS[j], d) for j, d in intent["targets"].items()]
        elif kind == "ABORT":
            self.link.send("STOP")
            return None
        else:
            return None
        sent = []
        for c in cmds:
            ok, msg = self.link.send(c)
            if not ok:
                return {"cmds": sent, "failed": "%s (%s)" % (c, msg)}
            sent.append(c)
        return {"cmds": sent, "failed": None}
