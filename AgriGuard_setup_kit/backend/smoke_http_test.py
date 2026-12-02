"""HTTP smoke test for the setup workflow (no hardware, temp data dir).

Phase A: default env (camera none, travel off, dev upload off).
Phase B: dev upload on + simulated travel.
Phase C: AGRIGUARD_TRAVEL=real must fail at startup with "not implemented".
"""
import json, os, shutil, subprocess, sys, tempfile, time
import urllib.error, urllib.request

BASE = "http://127.0.0.1:5000"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = tempfile.mkdtemp(prefix="agri_test_data_")
LOG = os.path.join(tempfile.gettempdir(), "agri_app.log")
results = []


def jpeg(w=640, h=480):
    return (b"\xff\xd8\xff\xc0\x00\x0b\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
            + b"\x01\x01\x11\x00\xff\xd9")


def call(method, path, body=None, ctype="application/json", origin=True):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if origin:
        req.add_header("Origin", BASE)
    try:
        r = urllib.request.urlopen(req, timeout=10)
        raw, code, ct = r.read(), r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw, code, ct = e.read(), e.code, e.headers.get("Content-Type", "")
    j = None
    if "json" in ct:
        try:
            j = json.loads(raw.decode())
        except ValueError:
            pass
    return code, j, raw


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + ("  [" + str(detail) + "]" if detail != "" else ""))


def app_env(extra=None):
    env = dict(os.environ)
    env.update({"AGRIGUARD_CAMERA": "none", "AGRIGUARD_PORT": "NOPORT",
                "AGRIGUARD_DATA": DATA, "AGRIGUARD_DEV_UPLOAD": "0", "AGRIGUARD_TRAVEL": "off",
                # Keep the smoke test hardware- and model-free even when the
                # machine running it has a detector configured.
                "AGRIGUARD_DETECTOR": "none"})
    env.update(extra or {})
    return env


def start(extra=None):
    p = subprocess.Popen([sys.executable, "app.py"], cwd=HERE, env=app_env(extra),
                         stdout=open(LOG, "a"), stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            urllib.request.urlopen(BASE + "/api/status", timeout=1)
            return p
        except Exception:
            time.sleep(0.3)
    p.kill()
    raise SystemExit("app did not start; see " + LOG)


def stop(p):
    p.terminate()
    try:
        p.wait(8)
    except Exception:
        p.kill()


# ---- Phase A: defaults (capture-only, travel off, upload off) -------------
p = start()
try:
    c, _, raw = call("GET", "/", origin=False)
    check("GET / serves dashboard", c == 200 and b"AgriGuard" in raw, c)
    check("dashboard has capture+naming and operator navigation, no Upload/drawing controls",
          b"b-cap" in raw and b"b-save-plant" in raw and b"b-nav-select" in raw
          and b"Upload JPEG" not in raw, c)
    c, j, _ = call("GET", "/api/status", origin=False)
    check("status: disconnected, travel off",
          c == 200 and j and j.get("connected") is False and j["travel"]["enabled"] is False, c)
    c, j, _ = call("POST", "/api/setup", {"name": "flowtest"})
    check("create setup", c == 201, c)
    c, _, _ = call("POST", "/api/setup/step", {"direction": "F"})
    check("step refused before HOME", c == 409, c)
    c, _, _ = call("POST", "/api/setup/step", {"direction": "X"})
    check("step bad direction 400", c == 400, c)
    c, _, _ = call("POST", "/api/setup/home", {})
    check("HOME refused without encoder data", c == 409, c)
    c, _, _ = call("POST", "/api/photo/upload", jpeg(), "image/jpeg")
    check("upload endpoint unavailable by default (404)", c == 404, c)
    c, _, _ = call("POST", "/api/photo/capture", {})
    check("capture with camera=none -> 503", c == 503, c)
    c, j, _ = call("GET", "/api/detect/status", origin=False)
    check("detector not configured by default", c == 200 and j["available"] is False, c)
    c, _, _ = call("POST", "/api/detect", {"photo_id": "../x"})
    check("detect bad photo id 400", c == 400, c)
    c, _, _ = call("POST", "/api/plants/select", {"photo_id": "photo_000000000000"})
    check("legacy select route is gone (410)", c == 410, c)
    c, _, _ = call("POST", "/api/plants/map", {"photo_id": "photo_000000000000"})
    check("map without candidate_id 400", c == 400, c)
    c, _, _ = call("POST", "/api/plants/plant_001/select", {})
    check("operator navigation without the operator header 403", c == 403, c)
    c, _, _ = call("POST", "/api/plants", {"photo_id": "photo_000000000000",
                                           "box": {"x": 0, "y": 0, "w": .5, "h": .5}})
    check("arbitrary-box plants endpoint removed (404)", c == 404, c)
    c, j, _ = call("GET", "/api/travel/status", origin=False)
    check("travel status: disabled, no job", c == 200 and j == {"enabled": False, "job": None}, c)
    c, _, _ = call("POST", "/api/travel/abort", {})
    check("travel abort with no job 409", c == 409, c)
    c, _, _ = call("POST", "/api/setup/finish", {})
    check("finish without plants 409", c == 409, c)
    c, _, _ = call("POST", "/api/command", {"command": "MOVE,F"})
    check("MOVE,F rejected by /api/command (403)", c == 403, c)
    c, _, _ = call("POST", "/api/command", {"command": "WATER,200"})
    check("WATER rejected by /api/command (403)", c == 403, c)
    c, _, _ = call("POST", "/api/command", {"command": "GRIP,STOP"})
    check("GRIP rejected by /api/command (403)", c == 403, c)
    c, _, _ = call("POST", "/api/command", {"command": 123})
    check("non-string command -> 400", c == 400, c)
    for cmd in ("STOP", "RESET", "ARM"):
        c, _, _ = call("POST", "/api/command", {"command": cmd})
        check("%s allowed but no serial -> 409" % cmd, c == 409, c)
    c, _, _ = call("POST", "/api/pump", {})
    check("/api/pump 403", c == 403, c)
    c, _, _ = call("POST", "/api/setup", {"name": "x"}, origin=False)
    check("POST without Origin -> 403", c == 403, c)
    c, j, _ = call("GET", "/api/pick/calibration", origin=False)
    check("pick calibration readable, not ready", c == 200 and j["ready_for_exec"] is False, c)
    c, _, _ = call("POST", "/api/pick/start", {})
    check("pick start disabled 403", c == 403, c)
    c, _, raw = call("GET", "/static/pick_panel.js", origin=False)
    check("pick panel script served", c == 200 and b"pick-card" in raw, c)
    c, _, _ = call("GET", "/static/detect_panel.js", origin=False)
    check("detect_panel.js removed", c == 404, c)
finally:
    stop(p)



# ---- Phase B: dev upload + simulated travel ------------------------------
p = start({"AGRIGUARD_DEV_UPLOAD": "1", "AGRIGUARD_TRAVEL": "sim",
           "AGRIGUARD_TRAVEL_SECONDS": "0.5"})
try:
    c, j, _ = call("GET", "/api/status", origin=False)
    check("dev phase: travel enabled", c == 200 and j["travel"]["enabled"] is True, c)
    c, j, _ = call("POST", "/api/photo/upload", jpeg(), "image/jpeg")
    check("dev upload valid JPEG", c == 201 and j and "photo_id" in j, c)
    pid = j["photo_id"] if j and "photo_id" in j else "photo_000000000000"
    c, _, _ = call("POST", "/api/photo/upload", b"\x89PNG\r\n\x1a\n", "image/png")
    check("dev upload wrong type 415", c == 415, c)
    c, _, _ = call("POST", "/api/photo/upload", b"notajpeg", "image/jpeg")
    check("dev upload fake JPEG 400", c == 400, c)
    c, _, raw = call("GET", "/api/photo/" + pid, origin=False)
    check("photo served", c == 200 and raw[:2] == b"\xff\xd8", c)
    c, _, _ = call("GET", "/api/photo/photo_zzzz", origin=False)
    check("bad photo id rejected", c in (400, 404), c)
    c, _, _ = call("POST", "/api/detect", {"photo_id": pid})
    check("detect without detector -> 503", c == 503, c)
    c, _, _ = call("POST", "/api/plants/map", {"photo_id": pid, "candidate_id": "cand_0123456789ab"})
    check("map without a detection result -> 400", c == 400, c)
    c, _, _ = call("POST", "/api/plants/map",
                   {"photo_id": pid, "box": {"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.4}})
    check("map with arbitrary box -> 400", c == 400, c)
    c, j, _ = call("GET", "/api/travel/status", origin=False)
    check("travel status enabled, no job yet", c == 200 and j["enabled"] is True and j["job"] is None, c)
    c, _, _ = call("POST", "/api/travel/abort", {})
    check("travel abort with no job 409", c == 409, c)
    c, _, _ = call("POST", "/api/setup/step", {"direction": "F"})
    check("step still refused before HOME", c == 409, c)
    c, _, _ = call("PATCH", "/api/plants/plant_999", {"name": "Q"})
    check("rename unknown plant 404", c == 404, c)
    c, _, _ = call("PATCH", "/api/plants/bad", {"name": "Q"})
    check("rename bad id 400", c == 400, c)
    c, _, _ = call("DELETE", "/api/plants/plant_999")
    check("delete unknown plant 404", c == 404, c)
    c, j, _ = call("GET", "/api/status", origin=False)
    check("no plants were created by rejected selections", j["setup"]["plants"] == [], c)
finally:
    stop(p)

# ---- Phase C: AGRIGUARD_TRAVEL=real must fail at startup -----------------
env = app_env({"AGRIGUARD_TRAVEL": "real"})
try:
    r = subprocess.run([sys.executable, "app.py"], cwd=HERE, env=env, timeout=60,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = r.stdout.decode("utf-8", "replace")
    check("AGRIGUARD_TRAVEL=real fails at startup with 'not implemented'",
          r.returncode != 0 and "not implemented" in out, r.returncode)
except subprocess.TimeoutExpired:
    check("AGRIGUARD_TRAVEL=real fails at startup with 'not implemented'", False, "timeout")

# ---- Phase D: in-process detect/pick guards (no hardware, Flask test client) ----
def phase_d():
    sys.path.insert(0, HERE)
    from app import create_app
    from agriguard.link import ArduinoLink
    from agriguard.store import SetupStore
    from agriguard.travel import SimulatedTravelController

    class Clock(object):
        def __init__(self): self.t = 1000.0
        def __call__(self): return self.t

    class Port(object):
        def __init__(self): self.out = []
        def write(self, data): self.out.append(data)

    class Cam(object):
        name = "stub"
        def capture(self): return jpeg()

    class Det(object):
        available, name = True, "stub"
        def __init__(self): self.frames, self.bad = [], False
        def detect_file(self, path):
            if self.bad:
                return {"width": "bad", "height": 100, "detections": []}
            return {"width": 640, "height": 480,
                    "detections": self.frames.pop(0) if self.frames else []}

    clock = Clock()
    link = ArduinoLink("NOPORT", clock=clock)
    link.port, link.last_rx = Port(), clock.t
    link.handle_line("INFO,AGRIGUARD_SETUP,1")
    link.handle_line("ENC,10,-10,10,-10")
    d = tempfile.mkdtemp(prefix="agri_guard_")
    store, cam, det = SetupStore(d), Cam(), Det()
    travel = SimulatedTravelController(store, cam, clock=clock, duration_s=10)
    app = create_app(link, store, cam, vision_detector=det, travel=travel,
                     dev_upload=False, dev_commands=False)
    c, h = app.test_client(), {"Origin": "http://localhost"}
    c.post("/api/setup", headers=h, json={"name": "guards"})
    c.post("/api/setup/home", headers=h)
    det.frames.append([{"cls": "strawberry", "conf": 0.9, "box": [64, 48, 256, 240]}])
    pid = c.post("/api/photo/capture", headers=h).get_json()["photo_id"]
    kept = c.post("/api/detect", headers=h, json={"photo_id": pid}).get_json()["kept"]
    r = c.post("/api/plants/map", headers=h,
               json={"photo_id": pid, "candidate_id": kept[0]["candidate_id"], "name": "Guard plant"})
    check("in-process: map saves a MAPPED plant", r.status_code == 201, r.status_code)
    plant_id = r.get_json()["plant"]["id"]
    oh = dict(h, **{"X-AgriGuard-Operator": "1"})
    r = c.post("/api/plants/%s/select" % plant_id, headers=oh, json={})
    check("in-process: operator navigation is TRAVELING", r.status_code == 201, r.status_code)
    for url in ("/api/detect", "/api/pick/start", "/api/pick/step"):
        r = c.post(url, headers=h, json={"photo_id": pid})
        check("travelling: %s -> 409" % url,
              r.status_code == 409 and "Auto travel" in (r.get_json() or {}).get("error", ""),
              r.status_code)
    c.post("/api/travel/abort", headers=h, json={})
    det.bad = True
    pid2 = c.post("/api/photo/capture", headers=h).get_json()["photo_id"]
    r = c.post("/api/detect", headers=h, json={"photo_id": pid2})
    check("malformed detector -> 502 JSON",
          r.status_code == 502 and "malformed" in (r.get_json() or {}).get("error", ""),
          r.status_code)
    shutil.rmtree(d, ignore_errors=True)


phase_d()

shutil.rmtree(DATA, ignore_errors=True)
print("\n%d/%d checks passed. App log: %s" % (sum(results), len(results), LOG))
sys.exit(0 if all(results) else 1)

