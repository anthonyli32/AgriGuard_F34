"""Read-only preflight checks. Pure: no I/O, no hardware access."""

STALE_RX_S = 2.0


def _c(cid, label, state, detail="", blocking=False):
    return {"id": cid, "label": label, "state": state, "detail": detail, "blocking": blocking}


def _cap(caps, key):
    try:
        return int((caps or {}).get(key, 0)) == 1
    except (TypeError, ValueError):
        return False


def run_preflight(snapshot, camera_info, now=None):
    s = snapshot or {}
    cam = camera_info or {}
    enc = s.get("encoders") or {}
    caps = s.get("caps") or {}
    checks = []

    rx_age = s.get("last_rx_age")
    link_ok = bool(s.get("connected")) and isinstance(rx_age, (int, float)) and rx_age < STALE_RX_S
    if s.get("reconnecting"):
        checks.append(_c("serial_link", "Serial link", "warn", "reconnecting; attempt %s" %
                         s.get("reconnect_count", 0), True))
    elif link_ok:
        checks.append(_c("serial_link", "Serial link", "pass", "rx age %.2fs" % rx_age, True))
    elif not s.get("connected"):
        checks.append(_c("serial_link", "Serial link", "fail", "not connected", True))
    else:
        checks.append(_c("serial_link", "Serial link", "fail", "no data for %s s" % rx_age, True))

    if s.get("latched"):
        checks.append(_c("latch", "Safety latch", "fail", "send RESET", True))
    else:
        checks.append(_c("latch", "Safety latch", "pass", "clear", True))

    if enc.get("fresh"):
        checks.append(_c("encoders", "Encoders", "pass", "fresh", True))
    else:
        checks.append(_c("encoders", "Encoders", "warn", "stale or missing; required for Set HOME"))

    kind = str(cam.get("kind") or s.get("camera") or "none").lower()
    if kind == "none":
        checks.append(_c("camera", "Camera", "warn", "adapter disabled"))
    elif cam.get("last_error"):
        checks.append(_c("camera", "Camera", "warn", "last capture failed: %s" % cam["last_error"]))
    else:
        checks.append(_c("camera", "Camera", "pass", kind))

    for key in ("STRAFE", "TOF", "GRIP"):
        if _cap(caps, key):
            checks.append(_c(key.lower(), key.title(), "pass", "reported by firmware"))
        else:
            checks.append(_c(key.lower(), key.title(), "not_fitted", "cap=0"))

    if s.get("arm") is None:
        checks.append(_c("arm", "Arm", "not_fitted", "no arm telemetry"))
    else:
        checks.append(_c("arm", "Arm", "pass", "telemetry present"))

    # Front ToF: report-only. Never blocking (it must not stop or steer the motors).
    front = s.get("tof_front") or {}
    if not _cap(caps, "FTOF"):
        checks.append(_c("tof_front", "Front ToF", "not_fitted", "cap=0"))
    elif front.get("fresh"):
        checks.append(_c("tof_front", "Front ToF", "pass", "%d mm" % front.get("mm", 0)))
    else:
        checks.append(_c("tof_front", "Front ToF", "warn",
                         "stale" if front else "no readings yet"))

    n = s.get("ready_count")
    if isinstance(n, int) and n > 1:
        checks.append(_c("restart", "Mega restarts", "warn", "Mega restarted (%d READY)" % n))
    else:
        checks.append(_c("restart", "Mega restarts", "pass", "none"))

    blocking_ok = all(c["state"] == "pass" for c in checks if c["blocking"])
    ok = blocking_ok and all(c["state"] in ("pass", "not_fitted") for c in checks)
    return {"ok": ok, "blocking_ok": blocking_ok, "checks": checks}


def failing_blockers(result):
    return [c["id"] for c in result["checks"] if c["blocking"] and c["state"] != "pass"]


# Mirrors the single source of truth ARM_POSE_* in
# firmware/agriguard_setup/config.h (tests/test_armpose.py parses that file and fails here
# if the two drift). Order: base, elbow, wristPitch, wristRoll, gripper.
ARM_START = (48, 98, 65, 90, 85)


def arm_in_travel_pose(arm, tol=2):
    """True only when the arm reports INITIALIZED and every joint is within tol of START."""
    if not arm or arm.get("state") != "INITIALIZED":
        return False
    a = arm.get("angles")
    return bool(a) and len(a) == 5 and all(abs(x - y) <= tol for x, y in zip(a, ARM_START))


GATED_PREFIXES = ("ARM", "MOVE")


def command_is_gated(command):
    head = str(command or "").strip().upper().split(",")[0]
    return head in GATED_PREFIXES
