"""jetson-inference backend. Standard library only at import time (Python 3.6 safe);
jetson modules are imported lazily so this file can be loaded anywhere."""
import threading


class DetectorError(Exception):
    status = 503


def _custom_model_argv(cfg):
    """argv for detectNet() with a custom model. This binding only parses argv."""
    return ["--model=%s" % cfg["model"],
            "--labels=%s" % cfg["labels"],
            "--input-blob=%s" % cfg["input_blob"],
            "--output-cvg=%s" % cfg["output_cvg"],
            "--output-bbox=%s" % cfg["output_bbox"],
            "--threshold=%s" % cfg["threshold"]]


class JetsonDetector(object):
    available = True
    name = "jetson"

    def __init__(self, network=None, model=None, labels=None, input_blob="input_0",
                 output_cvg="scores", output_bbox="boxes", threshold=0.3):
        if not network and not (model and labels):
            raise ValueError("Set a built-in network name, or both model and labels")
        self.cfg = dict(network=network, model=model, labels=labels, input_blob=input_blob,
                        output_cvg=output_cvg, output_bbox=output_bbox, threshold=float(threshold))
        self.net = None
        self.lock = threading.Lock()

    def load(self):
        if self.net is not None:
            return
        try:
            import jetson_inference as ji
            import jetson_utils as ju
        except ImportError:
            try:
                import jetson.inference as ji
                import jetson.utils as ju
            except ImportError as e:
                raise DetectorError("jetson-inference is not importable by this Python: %s" % e)
        c = self.cfg
        try:
            if c["network"]:
                self.net = ji.detectNet(c["network"], threshold=c["threshold"])
            else:
                # This binding rejects keyword args for custom models ("failed to parse
                # args tuple"); the verified working form is argv.
                self.net = ji.detectNet(argv=_custom_model_argv(c))
        except Exception as e:
            raise DetectorError("Could not load detection model: %s" % e)
        self.ju = ju

    def detect_file(self, path):
        with self.lock:
            self.load()
            try:
                img = self.ju.loadImage(path)
                dets = self.net.Detect(img, overlay="none")
                return {"width": img.width, "height": img.height, "detections": [
                    {"cls": self.net.GetClassDesc(d.ClassID), "conf": float(d.Confidence),
                     "box": [float(d.Left), float(d.Top), float(d.Right), float(d.Bottom)]} for d in dets]}
            except DetectorError:
                raise
            except Exception as e:
                raise DetectorError("Detection failed: %s" % e)
