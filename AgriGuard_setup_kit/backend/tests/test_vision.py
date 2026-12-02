import io, json, os, sys, tempfile, shutil, unittest, textwrap, math, types
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard.vision import postprocess as pp
from agriguard.vision.tracker import TargetTracker
from agriguard.vision.adapter import SubprocessDetector, NullDetector, make_detector
from agriguard.vision.jetson_backend import DetectorError, JetsonDetector, _custom_model_argv
from agriguard.vision.service import DetectionService, DetectConfigStore
from agriguard.vision import detect_worker


def D(x, y, w, h, conf=0.9, cls="strawberry"):
    return {"cls": cls, "conf": conf, "x": x, "y": y, "w": w, "h": h}


class PostprocessTests(unittest.TestCase):
    def test_normalise_and_clamp(self):
        raw = {"width": 200, "height": 100, "detections": [
            {"cls": "a", "conf": 0.8, "box": [20, 10, 120, 60]},
            {"cls": "a", "conf": 0.8, "box": [-50, -50, 400, 300]},
            {"cls": "a", "conf": 0.8, "box": [120, 60, 20, 10]},          # swapped corners
            {"cls": "a", "conf": 0.8, "box": [10, 10, 10, 50]},           # empty
            {"cls": "a", "conf": float("nan"), "box": [1, 2, 3, 4]},
            {"cls": "a", "conf": 0.8, "box": [1, 2, 3]},
            {"conf": "x"}]}
        out, bad = pp.to_normalized(raw)
        self.assertEqual(len(out), 3); self.assertEqual(len(bad), 4)
        self.assertAlmostEqual(out[0]["x"], 0.1); self.assertAlmostEqual(out[0]["w"], 0.5)
        self.assertEqual((out[1]["x"], out[1]["w"], out[1]["h"]), (0.0, 1.0, 1.0))
        self.assertAlmostEqual(out[2]["w"], 0.5)
    def test_bad_image_size(self):
        for bad in ({}, {"width": 0, "height": 5}, {"width": "a", "height": 5}, {"width": float("inf"), "height": 5}):
            with self.assertRaises(ValueError): pp.to_normalized(bad)
    def test_filters_with_reasons(self):
        cfg = dict(pp.DEFAULT_CFG, classes=["Strawberry"])
        dets = [D(.1, .1, .1, .1), D(.5, .1, .1, .1, conf=.3), D(.3, .5, .01, .01), D(.0, .0, .9, .9),
                D(.6, .6, .3, .05), D(.2, .7, .1, .1, cls="leaf")]
        r = pp.postprocess(dets, cfg)
        self.assertEqual(len(r["kept"]), 1)
        self.assertEqual(sorted(x["reason"] for x in r["removed"]),
                         ["BAD_ASPECT", "CLASS", "LOW_CONF", "TOO_LARGE", "TOO_SMALL"])
    def test_duplicates_removed_keep_best(self):
        a, b, c = D(.2, .2, .2, .2, conf=.95), D(.21, .21, .2, .2, conf=.8), D(.23, .23, .1, .1, conf=.7)
        r = pp.postprocess([b, c, a])
        self.assertEqual(r["kept"], [a])
        self.assertEqual(sorted(x["reason"] for x in r["removed"]), ["DUPLICATE_IOU", "DUPLICATE_NESTED"])
    def test_separate_objects_kept_and_overflow(self):
        dets = [D(.05 + .09 * i, .1, .08, .1, conf=.9 - i * .01) for i in range(10)]
        r = pp.postprocess(dets, dict(pp.DEFAULT_CFG, max_candidates=3))
        self.assertEqual(len(r["kept"]), 3); self.assertTrue(all(x["reason"] == "OVERFLOW" for x in r["removed"]))
    def test_best_candidate_prefers_larger_when_close_in_conf(self):
        self.assertEqual(pp.best_candidate([D(.1, .1, .05, .05, .9), D(.5, .5, .2, .2, .85)])["w"], .2)
        self.assertIsNone(pp.best_candidate([]))
    def test_cfg_validation(self):
        pp.validate_cfg(dict(pp.DEFAULT_CFG))
        for patch in ({"nope": 1}, {"conf_min": 2}, {"classes": []}, {"classes": [""]}, {"area_min": .7},
                      {"aspect_min": 5}, {"max_candidates": 0}, {"iou_max": float("nan")}, {"conf_min": True}):
            with self.assertRaises(pp.ConfigError): pp.validate_cfg(dict(pp.DEFAULT_CFG, **patch))


class TrackerTests(unittest.TestCase):
    def test_flicker_never_becomes_target(self):
        t = TargetTracker()
        for i in range(6):
            r = t.update([D(.1 + .15 * (i % 5), .3, .1, .1)] if i % 2 == 0 else [])
            self.assertIsNone(r["target"])
    def test_confirms_after_two_hits_and_smooths(self):
        t = TargetTracker()
        self.assertIsNone(t.update([D(.4, .4, .1, .1)])["target"])
        r = t.update([D(.42, .4, .1, .1)])
        self.assertIsNotNone(r["target"]); self.assertEqual(r["target"]["track_id"], 1)
        self.assertTrue(.4 < r["target"]["x"] < .42)
    def test_follows_moving_target_same_id(self):
        t = TargetTracker(); ids = set()
        for i in range(8):
            r = t.update([D(.2 + .05 * i, .4, .1, .1)])
            if r["target"]: ids.add(r["target"]["track_id"])
        self.assertEqual(ids, {1})
    def test_lock_resists_small_changes_but_switches_when_much_better(self):
        t = TargetTracker()
        t.update([D(.1, .4, .1, .1, .9), D(.7, .4, .12, .12, .9)])
        r = t.update([D(.1, .4, .1, .1, .9), D(.7, .4, .12, .12, .9)])
        first = r["target"]["track_id"]                      # larger box wins the first lock
        self.assertEqual(first, 2)
        r = t.update([D(.1, .4, .13, .13, .9), D(.7, .4, .12, .12, .9)])   # neighbour only slightly better
        self.assertEqual(r["target"]["track_id"], first)
        for _ in range(4):
            r = t.update([D(.1, .4, .3, .3, .95), D(.7, .4, .12, .12, .5)])  # neighbour much better
        self.assertEqual(r["target"]["track_id"], 1)
    def test_missed_frame_gives_no_target_then_recovers_without_switching(self):
        t = TargetTracker()
        t.update([D(.4, .4, .1, .1)]); r = t.update([D(.4, .4, .1, .1)]); tid = r["target"]["track_id"]
        self.assertIsNone(t.update([D(.8, .1, .1, .1), ])["target"] if False else t.update([])["target"])
        t.update([D(.4, .4, .1, .1)]); r = t.update([D(.4, .4, .1, .1)])
        self.assertEqual(r["target"]["track_id"], tid)
    def test_track_dies_after_max_misses(self):
        t = TargetTracker({"max_misses": 2})
        t.update([D(.4, .4, .1, .1)]); t.update([D(.4, .4, .1, .1)])
        for _ in range(3): r = t.update([])
        self.assertEqual(r["tracks"], []); self.assertIsNone(r["locked_id"])
    def test_reset(self):
        t = TargetTracker(); t.update([D(.4, .4, .1, .1)]); t.reset()
        self.assertEqual(t.update([])["tracks"], [])


FAKE_WORKER = textwrap.dedent(r"""
    import json, sys, time
    cfg = json.loads(sys.stdin.readline())
    if cfg["config"].get("model") == "fail":
        print(json.dumps({"error": "cannot load"})); sys.stdout.flush(); sys.exit(1)
    print("native log line that is not json"); sys.stdout.flush()
    print(json.dumps({"ready": True})); sys.stdout.flush()
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("op") == "quit": break
        p = req["path"]
        if p.endswith("crash"): sys.exit(3)
        if p.endswith("slow"): time.sleep(5)
        if p.endswith("error"): print(json.dumps({"error": "boom"})); sys.stdout.flush(); continue
        print(json.dumps({"width": 100, "height": 50, "detections": [{"cls": "strawberry", "conf": 0.9, "box": [10, 5, 30, 25]}]}))
        sys.stdout.flush()
""")


class SubprocessTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.w = os.path.join(self.d, "w.py")
        with open(self.w, "w") as f: f.write(FAKE_WORKER)
    def tearDown(self): shutil.rmtree(self.d)
    def det(self, **kw):
        return SubprocessDetector({"model": "ok"}, cmd=[sys.executable, self.w], ready_timeout=10, call_timeout=kw.pop("t", 5), **kw)
    def test_roundtrip_ignores_native_log_noise(self):
        d = self.det()
        try:
            r = d.detect_file("/x/photo.jpg")
            self.assertEqual(r["width"], 100); self.assertEqual(len(r["detections"]), 1)
            self.assertEqual(d.detect_file("/x/again.jpg")["height"], 50)
        finally: d.close()
    def test_worker_error_reported_and_still_usable(self):
        d = self.det()
        try:
            with self.assertRaises(DetectorError) as e: d.detect_file("/x/error")
            self.assertIn("boom", str(e.exception))
            self.assertEqual(d.detect_file("/x/ok.jpg")["width"], 100)
        finally: d.close()
    def test_crash_then_restart(self):
        d = self.det()
        try:
            with self.assertRaises(DetectorError): d.detect_file("/x/crash")
            self.assertEqual(d.detect_file("/x/ok.jpg")["width"], 100)
        finally: d.close()
    def test_timeout_kills_and_recovers(self):
        d = self.det(t=1)
        try:
            with self.assertRaises(DetectorError): d.detect_file("/x/slow")
            self.assertEqual(d.detect_file("/x/ok.jpg")["width"], 100)
        finally: d.close()
    def test_startup_failure_message(self):
        d = SubprocessDetector({"model": "fail"}, cmd=[sys.executable, self.w], ready_timeout=10)
        with self.assertRaises(DetectorError) as e: d.detect_file("/x/ok.jpg")
        self.assertIn("cannot load", str(e.exception))
    def test_missing_interpreter(self):
        with self.assertRaises(DetectorError): SubprocessDetector({}, cmd=["/no/such/python"]).detect_file("/x")


class WorkerAndFactoryTests(unittest.TestCase):
    def test_serve_loop(self):
        class Fake(object):
            def detect_file(self, p):
                if p == "bad": raise RuntimeError("nope")
                return {"width": 1, "height": 1, "detections": []}
        fin = io.StringIO('{"path": "a"}\nnot json\n{"path": "bad"}\n{"op": "quit"}\n{"path": "z"}\n'); fout = io.StringIO()
        detect_worker.serve(Fake(), fin, fout)
        lines = [json.loads(x) for x in fout.getvalue().splitlines()]
        self.assertEqual(len(lines), 3); self.assertIn("detections", lines[0])
        self.assertEqual(lines[1]["error"], "bad json"); self.assertEqual(lines[2]["error"], "nope")
    def test_factory(self):
        detector = make_detector({})
        self.assertTrue(detector.available)
        self.assertEqual(detector.config["model"],
                         "/home/nvidia/jetson-inference/python/training/detection/ssd/models/plant/ssd-mobilenet-v4-merged.onnx")
        with self.assertRaises(DetectorError): NullDetector().detect_file("x")
        with self.assertRaises(ValueError): make_detector({"AGRIGUARD_DETECTOR": "jetson"})
        with self.assertRaises(ValueError): make_detector({"AGRIGUARD_DETECTOR": "weird", "AGRIGUARD_DET_NETWORK": "n"})
        self.assertIsInstance(make_detector({"AGRIGUARD_DETECTOR": "jetson", "AGRIGUARD_DET_NETWORK": "ssd-mobilenet-v2"}), JetsonDetector)
        s = make_detector({"AGRIGUARD_DETECTOR": "subprocess", "AGRIGUARD_DET_MODEL": "m.onnx", "AGRIGUARD_DET_LABELS": "l.txt"})
        self.assertIsInstance(s, SubprocessDetector); self.assertEqual(s.config["output_bbox"], "boxes")
    def test_jetson_without_library_reports_clean_error(self):
        with self.assertRaises(DetectorError): JetsonDetector(network="ssd-mobilenet-v2").detect_file("x.jpg")


class JetsonArgvTests(unittest.TestCase):
    """The custom-model branch must call detectNet(argv=...): keyword args fail to parse."""

    def setUp(self):
        self.calls = []
        calls = self.calls

        class FakeDetectNet(object):
            def __init__(self, *args, **kwargs):
                calls.append({"args": args, "kwargs": kwargs})

        fake = types.ModuleType("jetson_inference")
        fake.detectNet = FakeDetectNet
        fake_utils = types.ModuleType("jetson_utils")
        self.saved = dict((k, sys.modules.get(k)) for k in ("jetson_inference", "jetson_utils"))
        sys.modules["jetson_inference"] = fake
        sys.modules["jetson_utils"] = fake_utils

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def test_custom_model_uses_argv(self):
        d = JetsonDetector(model="/models/fruit.onnx", labels="/models/labels.txt")
        d.load()
        self.assertEqual(len(self.calls), 1)
        kwargs = self.calls[0]["kwargs"]
        self.assertEqual(self.calls[0]["args"], ())
        self.assertNotIn("model", kwargs)
        self.assertNotIn("labels", kwargs)
        self.assertEqual(kwargs["argv"], [
            "--model=/models/fruit.onnx",
            "--labels=/models/labels.txt",
            "--input-blob=input_0",
            "--output-cvg=scores",
            "--output-bbox=boxes",
            "--threshold=0.3",
        ])

    def test_custom_model_argv_reflects_overrides(self):
        argv = _custom_model_argv({"model": "m.onnx", "labels": "l.txt", "input_blob": "data",
                                   "output_cvg": "coverage", "output_bbox": "bbox", "threshold": 0.55})
        self.assertEqual(argv, ["--model=m.onnx", "--labels=l.txt", "--input-blob=data",
                                "--output-cvg=coverage", "--output-bbox=bbox", "--threshold=0.55"])

    def test_builtin_network_branch_unchanged(self):
        d = JetsonDetector(network="ssd-mobilenet-v2", threshold=0.4)
        d.load()
        self.assertEqual(self.calls[0]["args"], ("ssd-mobilenet-v2",))
        self.assertEqual(self.calls[0]["kwargs"], {"threshold": 0.4})


class FakeStore(object):
    def photo_path(self, pid):
        if pid != "photo_aaaaaaaaaaaa": raise KeyError("bad")
        return "/tmp/p.jpg"


class FakeDet(object):
    available, name = True, "fake"
    def __init__(self): self.frames = []
    def detect_file(self, path):
        dets = self.frames.pop(0)
        return {"width": 200, "height": 100, "detections": dets}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.det = FakeDet()
        self.svc = DetectionService(FakeStore(), self.det, DetectConfigStore(os.path.join(self.d, "c.json")))
    def tearDown(self): shutil.rmtree(self.d)
    def raw(self, *boxes): return [{"cls": "strawberry", "conf": c, "box": b} for c, b in boxes]
    def test_detect_cleans_and_explains(self):
        self.det.frames.append(self.raw((.9, [20, 10, 60, 50]), (.8, [22, 11, 61, 50]), (.2, [100, 10, 130, 40])))
        r = self.svc.detect("photo_aaaaaaaaaaaa")
        self.assertEqual((r["raw_count"], len(r["kept"]), len(r["removed"])), (3, 1, 2))
        pub = self.svc.public(r); self.assertEqual(pub["kept"][0]["x"], 0.1); json.dumps(pub)
    def test_observe_tracks_across_frames(self):
        for _ in range(2): self.det.frames.append(self.raw((.9, [20, 10, 60, 50])))
        self.assertIsNone(self.svc.observe("photo_aaaaaaaaaaaa")["tracker"]["target"])
        self.assertIsNotNone(self.svc.observe("photo_aaaaaaaaaaaa")["tracker"]["target"])
        self.svc.reset(); self.det.frames.append(self.raw((.9, [20, 10, 60, 50])))
        self.assertIsNone(self.svc.observe("photo_aaaaaaaaaaaa")["tracker"]["target"])
    def test_bad_photo_and_malformed_output(self):
        with self.assertRaises(KeyError): self.svc.detect("photo_bad")
        self.det.frames.append([{"cls": "x", "conf": "?", "box": [1]}])
        r = self.svc.detect("photo_aaaaaaaaaaaa"); self.assertEqual((len(r["kept"]), r["malformed"]), (0, 1))
    def test_config_store(self):
        s = self.svc.cfgs; s.save({"conf_min": 0.7, "classes": ["strawberry"]})
        self.assertEqual(DetectConfigStore(s.path).load()["conf_min"], 0.7)
        with self.assertRaises(pp.ConfigError): s.save({"conf_min": 9})
        self.assertEqual(s.load()["conf_min"], 0.7)
        self.det.frames.append(self.raw((.6, [20, 10, 60, 50])))
        self.assertEqual(len(self.svc.detect("photo_aaaaaaaaaaaa")["kept"]), 0)


if __name__ == "__main__":
    unittest.main()
