"""Detection post-processing: normalise, filter, de-duplicate. Pure functions."""
import math

DEFAULT_CFG = {
    "classes": None,          # None = accept every class; else e.g. ["strawberry"]
    "conf_min": 0.5,
    "iou_max": 0.45,          # boxes overlapping a better box more than this are duplicates
    "contain_max": 0.85,      # box mostly inside a better box is a nested duplicate
    "area_min": 0.0005, "area_max": 0.6,       # fraction of the image
    "aspect_min": 0.3, "aspect_max": 3.0,      # width / height
    "max_candidates": 10,
}


class ConfigError(Exception):
    status = 400


def validate_cfg(cfg):
    unknown = set(cfg) - set(DEFAULT_CFG)
    if unknown:
        raise ConfigError("Unknown detection settings: %s" % ", ".join(sorted(unknown)))
    cl = cfg["classes"]
    if cl is not None and (not isinstance(cl, list) or not 1 <= len(cl) <= 20 or
                           any(not isinstance(c, str) or not c.strip() or len(c) > 40 for c in cl)):
        raise ConfigError("classes must be null or a list of 1-20 names")
    for k in ("conf_min", "iou_max", "contain_max", "area_min", "area_max"):
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1:
            raise ConfigError("%s must be a number in [0, 1]" % k)
    for k in ("aspect_min", "aspect_max"):
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0.05 <= v <= 20:
            raise ConfigError("%s must be in [0.05, 20]" % k)
    if cfg["area_min"] >= cfg["area_max"]:
        raise ConfigError("area_min must be below area_max")
    if cfg["aspect_min"] >= cfg["aspect_max"]:
        raise ConfigError("aspect_min must be below aspect_max")
    m = cfg["max_candidates"]
    if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 50:
        raise ConfigError("max_candidates must be an integer 1-50")
    return cfg


def to_normalized(raw):
    """raw = {"width","height","detections":[{"cls","conf","box":[l,t,r,b]}]} in pixels."""
    try:
        W, H = float(raw["width"]), float(raw["height"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("detector output has no valid width/height")
    if not (math.isfinite(W) and math.isfinite(H) and W > 0 and H > 0):
        raise ValueError("detector output has invalid image size")
    out, bad = [], []
    for d in raw.get("detections") or []:
        try:
            l, t, r, b = [float(v) for v in d["box"]]
            conf = float(d["conf"])
            cls = str(d.get("cls", ""))
        except (KeyError, TypeError, ValueError):
            bad.append({"reason": "MALFORMED"})
            continue
        if not all(math.isfinite(v) for v in (l, t, r, b, conf)):
            bad.append({"reason": "MALFORMED"})
            continue
        l, r = sorted((l, r))
        t, b = sorted((t, b))
        l, r = max(0.0, min(W, l)), max(0.0, min(W, r))
        t, b = max(0.0, min(H, t)), max(0.0, min(H, b))
        if r - l <= 0 or b - t <= 0:
            bad.append({"reason": "EMPTY"})
            continue
        out.append({"cls": cls, "conf": conf, "x": l / W, "y": t / H, "w": (r - l) / W, "h": (b - t) / H})
    return out, bad


def _inter(a, b):
    iw = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    ih = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return iw * ih if iw > 0 and ih > 0 else 0.0


def iou(a, b):
    i = _inter(a, b)
    u = a["w"] * a["h"] + b["w"] * b["h"] - i
    return i / u if u > 0 else 0.0


def containment(a, b):
    i = _inter(a, b)
    m = min(a["w"] * a["h"], b["w"] * b["h"])
    return i / m if m > 0 else 0.0


def _rm(d, reason):
    return {"reason": reason, "det": d}


def postprocess(dets, cfg=None):
    cfg = cfg or DEFAULT_CFG
    classes = set(c.strip().lower() for c in cfg["classes"]) if cfg["classes"] else None
    removed, stage = [], []
    for d in dets:
        if classes is not None and d["cls"].strip().lower() not in classes:
            removed.append(_rm(d, "CLASS")); continue
        if d["conf"] < cfg["conf_min"]:
            removed.append(_rm(d, "LOW_CONF")); continue
        area = d["w"] * d["h"]
        if area < cfg["area_min"]:
            removed.append(_rm(d, "TOO_SMALL")); continue
        if area > cfg["area_max"]:
            removed.append(_rm(d, "TOO_LARGE")); continue
        if not cfg["aspect_min"] <= d["w"] / d["h"] <= cfg["aspect_max"]:
            removed.append(_rm(d, "BAD_ASPECT")); continue
        stage.append(d)
    stage.sort(key=lambda d: -d["conf"])
    kept = []
    for d in stage:
        reason = None
        for k in kept:
            if iou(d, k) > cfg["iou_max"]:
                reason = "DUPLICATE_IOU"; break
            if containment(d, k) > cfg["contain_max"]:
                reason = "DUPLICATE_NESTED"; break
        if reason:
            removed.append(_rm(d, reason))
        elif len(kept) >= cfg["max_candidates"]:
            removed.append(_rm(d, "OVERFLOW"))
        else:
            kept.append(d)
    return {"kept": kept, "removed": removed}


def best_candidate(kept):
    """Highest confidence weighted by size (nearer fruit wins)."""
    if not kept:
        return None
    return max(kept, key=lambda d: d["conf"] * math.sqrt(d["w"] * d["h"]))
