"""Detector selection and the subprocess client."""
import json
import os
import queue
import subprocess
import sys
import threading

from .jetson_backend import DetectorError, JetsonDetector

HERE = os.path.dirname(os.path.abspath(__file__))


class NullDetector(object):
    available = False
    name = "none"

    def detect_file(self, path):
        raise DetectorError("No detector configured (set AGRIGUARD_DETECTOR)")


class SubprocessDetector(object):
    """Runs the model in a separate interpreter and keeps it loaded."""
    available = True
    name = "subprocess"

    def __init__(self, config, python="/usr/bin/python3", cmd=None, ready_timeout=300, call_timeout=30):
        self.config = config
        self.cmd = cmd or [python, os.path.join(HERE, "detect_worker.py")]
        self.ready_timeout, self.call_timeout = ready_timeout, call_timeout
        self.proc = None
        self.q = queue.Queue()
        self.lock = threading.Lock()

    def _reader(self, proc, q):
        try:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("{"):
                    try:
                        q.put(json.loads(line))
                    except ValueError:
                        pass
        except (ValueError, OSError):
            pass
        q.put({"eof": True})

    def _kill(self):
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.kill()
                p.wait(5)
            except Exception:
                pass
            for stream in (p.stdin, p.stdout):
                try:
                    stream.close()
                except Exception:
                    pass

    def _start(self):
        self.q = queue.Queue()
        try:
            self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         universal_newlines=True, bufsize=1)
        except OSError as e:
            self.proc = None
            raise DetectorError("Cannot start detector worker: %s" % e)
        threading.Thread(target=self._reader, args=(self.proc, self.q), daemon=True).start()
        self._send({"config": self.config})
        msg = self._recv(self.ready_timeout)
        if not msg.get("ready"):
            self._kill()
            raise DetectorError("Detector worker failed to start: %s" % msg.get("error", "unknown error"))

    def _send(self, obj):
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError, AttributeError) as e:
            self._kill()
            raise DetectorError("Detector worker is not accepting input: %s" % e)

    def _recv(self, timeout):
        try:
            msg = self.q.get(timeout=timeout)
        except queue.Empty:
            self._kill()
            raise DetectorError("Detector timed out after %ss" % timeout)
        if msg.get("eof"):
            self._kill()
            raise DetectorError("Detector worker exited unexpectedly")
        return msg

    def detect_file(self, path):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._kill()
                self._start()
            self._send({"path": os.path.abspath(path)})
            msg = self._recv(self.call_timeout)
            if "error" in msg:
                raise DetectorError(msg["error"])
            return msg

    def close(self):
        with self.lock:
            if self.proc is not None:
                try:
                    self._send({"op": "quit"})
                except DetectorError:
                    pass
            self._kill()


def make_detector(env=None):
    env = os.environ if env is None else env
    kind = env.get("AGRIGUARD_DETECTOR", "subprocess").lower()
    if kind == "none":
        return NullDetector()
    default_model = "/home/nvidia/jetson-inference/python/training/detection/ssd/models/plant/ssd-mobilenet-v4-merged.onnx"
    default_labels = "/home/nvidia/jetson-inference/python/training/detection/ssd/models/plant/labels.txt"
    cfg = {"network": env.get("AGRIGUARD_DET_NETWORK") or None,
           "model": env.get("AGRIGUARD_DET_MODEL") or (default_model if kind == "subprocess" else None),
           "labels": env.get("AGRIGUARD_DET_LABELS") or (default_labels if kind == "subprocess" else None),
           "input_blob": env.get("AGRIGUARD_DET_INPUT_BLOB", "input_0"),
           "output_cvg": env.get("AGRIGUARD_DET_OUTPUT_CVG", "scores"),
           "output_bbox": env.get("AGRIGUARD_DET_OUTPUT_BBOX", "boxes"),
           "threshold": float(env.get("AGRIGUARD_DET_THRESHOLD", "0.3"))}
    if not cfg["network"] and not (cfg["model"] and cfg["labels"]):
        raise ValueError("AGRIGUARD_DETECTOR=%s needs AGRIGUARD_DET_NETWORK, or both "
                         "AGRIGUARD_DET_MODEL and AGRIGUARD_DET_LABELS" % kind)
    if kind == "jetson":
        return JetsonDetector(**cfg)
    if kind == "subprocess":
        return SubprocessDetector(cfg, python=env.get("AGRIGUARD_DETECT_PYTHON", "/usr/bin/python3"))
    raise ValueError("AGRIGUARD_DETECTOR must be none, jetson or subprocess")
