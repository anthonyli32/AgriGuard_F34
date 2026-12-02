"""Fail-closed arm commissioning status. Pure; never writes serial or motion state."""
from .preflight import ARM_START
from .protocol import ARM_JOINT_LIMITS

SCHEMA_VERSION = 1
JOINT_ORDER = ("base", "elbow", "wristPitch", "wristRoll", "gripper")
JOINT_PINS = (10, 13, 46, 45, 44)
REQUESTED_TRAVEL_DESTINATION = tuple(ARM_START)


def commissioning_status(snapshot, arm_bench=False, first_attachment=False,
                         calibration_motion=False, observation_active=False,
                         travel_active=False, pick_active=False):
    snapshot = snapshot or {}
    arm = snapshot.get("arm") or {}
    state = arm.get("state")
    angles = arm.get("angles")
    attached = state in ("PARTIAL", "MOVING", "INITIALIZED")

    joints = []
    for index, (joint, pin, (min_deg, max_deg)) in enumerate(
        zip(JOINT_ORDER, JOINT_PINS, ARM_JOINT_LIMITS)
    ):
        joints.append({
            "id": joint,
            "index": index,
            "pin": pin,
            "units": "degrees",
            "calibration_status": "user_verified_bench_limits",
            "proposed_bounds": {"min": min_deg, "max": max_deg},
            "approved_bounds": {"min": min_deg, "max": max_deg},
            "evidence": "user_verified_bench_test",
            "revision": 1,
        })

    blockers = []
    if not arm_bench:
        blockers.append("AGRIGUARD_ARM_BENCH=0")
    if not snapshot.get("connected"):
        blockers.append("serial_disconnected")
    if snapshot.get("stale"):
        blockers.append("serial_stale")
    if snapshot.get("latched"):
        blockers.append("stop_latch")
    if snapshot.get("moving"):
        blockers.append("chassis_moving")
    caps = snapshot.get("caps") or {}
    if caps.get("ARM") != 1:
        blockers.append("firmware_arm_capability_missing")
    if travel_active:
        blockers.append("auto_travel_active")
    if pick_active:
        blockers.append("pick_active")
    if observation_active:
        blockers.append("observation_active")
    if state not in ("DETACHED", "PARTIAL", "MOVING", "INITIALIZED"):
        blockers.append("arm_state_unknown")
    if not snapshot.get("arm_fresh"):
        blockers.append("arm_telemetry_stale")

    if attached:
        attachment_status = "reported_attached_or_moving_state"
    elif state == "DETACHED":
        attachment_status = "detached"
    else:
        attachment_status = "unknown"

    return {
        "schema_version": SCHEMA_VERSION,
        "joint_order": list(JOINT_ORDER),
        "joint_pins": dict((joint, pin) for joint, pin in zip(JOINT_ORDER, JOINT_PINS)),
        "effective_calibration_revision": None,
        "destination": {
            "angles": list(REQUESTED_TRAVEL_DESTINATION),
            "status": "unvalidated_configuration",
            "revision": None,
        },
        "firmware": {
            "firmware": snapshot.get("firmware"),
            "verified": bool(snapshot.get("firmware_verified")),
            "caps": snapshot.get("caps"),
        },
        "telemetry": {
            "arm_state": state,
            "commanded_angles": angles if isinstance(angles, list) else None,
            "commanded_angles_label": "not_measured_position",
            "fresh": bool(snapshot.get("arm_fresh")),
            "age_s": snapshot.get("arm_age_s"),
            "attachment_status": attachment_status,
            "position_trust": "unknown",
        },
        "flags": {
            "arm_bench": bool(arm_bench),
            "first_attachment": bool(first_attachment),
            "calibration_motion": bool(calibration_motion),
        },
        "joints": joints,
        "blockers": sorted(set(blockers)),
        "powered_motion_allowed": len(blockers) == 0,
    }
