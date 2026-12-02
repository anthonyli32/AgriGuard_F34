"""Detector worker process. Run with the Python that can import jetson_inference:

    /usr/bin/python3 detect_worker.py

Protocol (one JSON object per line on the dedicated protocol stream):
  host -> worker: {"config": {...}}            -> {"ready": true} | {"error": "..."}
  host -> worker: {"path": "/abs/photo.jpg"}   -> {"width","height","detections":[...]} | {"error": "..."}
  host -> worker: {"op": "quit"}
jetson-inference prints to stdout from C code, so fd 1 is redirected to stderr and the
protocol uses a duplicate of the original stdout.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def serve(detector, fin, fout):
    def reply(obj):
        fout.write(json.dumps(obj) + "\n")
        fout.flush()
    for line in fin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            reply({"error": "bad json"})
            continue
        if req.get("op") == "quit":
            break
        try:
            reply(detector.detect_file(req["path"]))
        except Exception as e:
            reply({"error": str(e)})


def main():
    proto = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    first = sys.stdin.readline()
    try:
        from jetson_backend import JetsonDetector
        cfg = json.loads(first)["config"]
        det = JetsonDetector(**cfg)
        det.load()
    except Exception as e:
        proto.write(json.dumps({"error": str(e)}) + "\n")
        proto.flush()
        return 1
    proto.write(json.dumps({"ready": True}) + "\n")
    proto.flush()
    serve(det, sys.stdin, proto)
    return 0


if __name__ == "__main__":
    sys.exit(main())
