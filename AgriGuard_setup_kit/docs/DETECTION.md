# Detection post-processing

Pipeline per photo: raw detector output (pixels) -> normalise/clamp -> filter -> de-duplicate -> candidates.
Every removed box is returned with a reason: CLASS, LOW_CONF, TOO_SMALL, TOO_LARGE, BAD_ASPECT,
DUPLICATE_IOU, DUPLICATE_NESTED, OVERFLOW. Use these to tune `/api/detect/config` instead of guessing.

Defaults (data/detect_config.json): conf_min 0.5, iou_max 0.45, contain_max 0.85, area 0.0005-0.6 of the image,
aspect 0.3-3.0, max 10 candidates, classes = all. Set `classes` once you know your label names (e.g. ["strawberry"]).

## Tracker (used by the pick sequence)
- A detection must be matched in 2 consecutive frames before it can be the target (flicker and one-frame false positives are ignored).
- The tracker locks on one target and only switches if another track scores 1.5x higher (confidence x sqrt(area)).
- Matching uses centre distance (0.25 of the image) because the robot moves between observations.
- A frame where the target is missed returns target=null, which the sequence counts as a lost frame.
- `POST /api/pick/step` with `photo_id` feeds the tracker once per frame; `/api/pick/start` resets it.

## Choosing the detector (environment variables, set before `python app.py`)
| Variable | Meaning |
|---|---|
| AGRIGUARD_DETECTOR | none (default) / jetson (in-process) / subprocess (separate Python, recommended) |
| AGRIGUARD_DETECT_PYTHON | interpreter that can import jetson_inference, default /usr/bin/python3 |
| AGRIGUARD_DET_NETWORK | built-in name, e.g. ssd-mobilenet-v2 (COCO) |
| AGRIGUARD_DET_MODEL, AGRIGUARD_DET_LABELS | your trained .onnx and labels.txt (use these OR a network name) |
| AGRIGUARD_DET_INPUT_BLOB / OUTPUT_CVG / OUTPUT_BBOX | default input_0 / scores / boxes (jetson-inference trained SSD-Mobilenet) |
| AGRIGUARD_DET_THRESHOLD | raw model threshold, default 0.3 (kept low on purpose; conf_min does the real filtering) |

Use `subprocess` if the backend runs in a venv or a Python that cannot import jetson_inference. The worker keeps the
model loaded (first start can take minutes while TensorRT builds the engine; ready timeout is 300 s), is restarted
automatically after a crash or timeout, and its native stdout noise is redirected so it cannot corrupt the protocol.

## Dashboard
Capture from the camera; detection runs automatically and draws numbered candidate boxes. Every kept
box carries a server-issued `candidate_id`; clicking a box is the only way to choose a plant, and
`POST /api/plants/select` rejects anything that is not a server-issued candidate for that photo (400).
Without a detector the UI shows "detector unavailable" and nothing can be saved; with no boxes it asks
for a retake. Drawing, dragging and typed coordinates were removed.

## Not verified
The jetson-inference calls follow NVIDIA's documented Python API but have not run against your model.
The model's labels, input/output blob names and accuracy are unknown to this kit.
