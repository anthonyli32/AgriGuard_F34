"""Light-weight single-target tracker with lock-on.

Works on observations taken between robot moves, so association uses centre
distance (generous) rather than strict IoU. Flicker never becomes a target:
a track must be matched in `confirm_hits` consecutive frames.
"""
import math
from .postprocess import iou

DEFAULTS = {"match_dist": 0.25, "alpha": 0.6, "confirm_hits": 2, "max_misses": 4, "switch_ratio": 1.5}
_K = ("x", "y", "w", "h")


def _centre(b):
    return b["x"] + b["w"] / 2.0, b["y"] + b["h"] / 2.0


def _dist(a, b):
    (ax, ay), (bx, by) = _centre(a), _centre(b)
    return math.hypot(ax - bx, ay - by)


def _score(t):
    return t["conf"] * math.sqrt(max(t["box"]["w"] * t["box"]["h"], 1e-9))


class TargetTracker(object):
    def __init__(self, cfg=None):
        self.cfg = dict(DEFAULTS)
        self.cfg.update(cfg or {})
        self.reset()

    def reset(self):
        self.tracks, self.next_id, self.locked = [], 1, None

    def update(self, dets):
        c = self.cfg
        pairs = []
        for ti, t in enumerate(self.tracks):
            for di, d in enumerate(dets):
                dist = _dist(t["box"], d)
                if dist <= c["match_dist"] or iou(t["box"], d) >= 0.1:
                    pairs.append((dist, ti, di))
        pairs.sort()
        used_t, used_d = set(), set()
        a = c["alpha"]
        for _, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            used_t.add(ti); used_d.add(di)
            t, d = self.tracks[ti], dets[di]
            for k in _K:
                t["box"][k] = a * d[k] + (1 - a) * t["box"][k]
            t["conf"] = a * d["conf"] + (1 - a) * t["conf"]
            t["hits"] += 1
            t["misses"] = 0
            t["cls"] = d["cls"]
        survivors = []
        for ti, t in enumerate(self.tracks):
            if ti not in used_t:
                t["misses"] += 1
                t["hits"] = 0
            if t["misses"] <= c["max_misses"]:
                survivors.append(t)
        self.tracks = survivors
        for di, d in enumerate(dets):
            if di not in used_d:
                self.tracks.append({"id": self.next_id, "box": dict((k, d[k]) for k in _K),
                                    "conf": d["conf"], "hits": 1, "misses": 0, "cls": d["cls"]})
                self.next_id += 1

        live = [t for t in self.tracks if t["misses"] == 0 and t["hits"] >= c["confirm_hits"]]
        best = max(live, key=_score) if live else None
        lock_alive = any(t["id"] == self.locked for t in self.tracks)
        target = None
        if lock_alive:
            cur = next((t for t in live if t["id"] == self.locked), None)
            if cur is not None and best is not None and best is not cur and _score(best) > c["switch_ratio"] * _score(cur):
                cur = best
            target = cur
        else:
            target = best
        self.locked = target["id"] if target else (self.locked if lock_alive else None)
        if target is not None:
            self.locked = target["id"]
        return {
            "target": None if target is None else dict(
                [(k, round(target["box"][k], 4)) for k in _K],
                conf=round(target["conf"], 3), track_id=target["id"], hits=target["hits"], cls=target["cls"]),
            "locked_id": self.locked,
            "tracks": [{"id": t["id"], "hits": t["hits"], "misses": t["misses"], "conf": round(t["conf"], 3)}
                       for t in self.tracks],
        }
