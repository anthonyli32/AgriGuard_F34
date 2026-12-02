import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import namedtuple


CameraFrame = namedtuple(
    "CameraFrame", "sequence timestamp data width height"
)
# timestamp is host monotonic time when the encoded frame was read from the
# GStreamer file buffer; it is not a sensor exposure timestamp.


class CameraError(RuntimeError):
    pass


class NoCamera:
    name = "none"

    def capture(self):
        raise CameraError(
            "Camera adapter disabled (AGRIGUARD_CAMERA=none): capture unavailable"
        )

    def open_preview(self):
        raise CameraError("Camera is disabled")

    def open_full_frames(self):
        raise CameraError("Camera is disabled")

    def next_full_frame(self, token, after_sequence, timeout, cancel_event=None):
        raise CameraError("Camera is disabled")

    def close_full_frames(self, token):
        return None

    def preview_frames(self, token):
        return iter(())

    def close_preview(self, token):
        return None

    def status(self):
        return {
            "running": False,
            "latest_frame_age_s": None,
            "width": None,
            "height": None,
            "viewer_count": 0,
            "last_error": None,
            "frame_sequence": None,
        }

    def close(self):
        return None


class GStreamerCsiCamera:
    """One lazy GStreamer owner shared by preview viewers and still capture."""

    name = "gstreamer-csi"
    STARTUP_TIMEOUT_S = 15.0
    CAPTURE_TIMEOUT_S = 25.0
    STOP_TIMEOUT_S = 3.0
    POLL_INTERVAL_S = 0.01

    def __init__(
        self,
        width=3264,
        height=2464,
        fps=21,
        frames=30,
        sensor_id=0,
        preview_width=1280,
        preview_height=960,
        preview_fps=5,
    ):
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.frames = int(frames)
        self.sensor_id = int(sensor_id)
        self.preview_max_width = int(preview_width)
        self.preview_max_height = int(preview_height)
        self.preview_fps = int(preview_fps)
        self._validate()
        self.preview_width, self.preview_height = self._fit_preview(
            self.width,
            self.height,
            self.preview_max_width,
            self.preview_max_height,
        )

        self._condition = threading.Condition()
        self._consumers = {}
        self._preview_after = {}
        self._process = None
        self._root = None
        self._stop_event = None
        self._monitor_thread = None
        self._output_thread = None
        self._generation = 0
        self._stopping = False
        self._stop_failed = False
        self._last_error = None
        self._output_tail = bytearray()
        self._full_sequence = 0
        self._preview_sequence = 0
        self._latest_full = None
        self._latest_preview = None
        self._warm_after = None
        self._seen_files = {"full": -1, "preview": -1}
        self._next_token = 1

    @staticmethod
    def _fit_preview(width, height, max_width, max_height):
        divisor = math.gcd(width, height)
        unit_width, unit_height = width // divisor, height // divisor
        units = min(max_width // unit_width, max_height // unit_height, divisor)
        if units < 1:
            raise CameraError("Preview bounds cannot fit the source aspect ratio")
        return unit_width * units, unit_height * units

    def _validate(self):
        if self.width <= 0 or self.height <= 0 or self.fps <= 0:
            raise CameraError("Camera source dimensions and FPS must be positive")
        if self.frames <= 0:
            raise CameraError("Camera warmup frame count must be positive")
        if not 160 <= self.preview_max_width <= 1280:
            raise CameraError("AGRIGUARD_PREVIEW_WIDTH must be between 160 and 1280")
        if not 90 <= self.preview_max_height <= 960:
            raise CameraError("AGRIGUARD_PREVIEW_HEIGHT must be between 90 and 960")
        if not 1 <= self.preview_fps <= 5:
            raise CameraError("AGRIGUARD_PREVIEW_FPS must be between 1 and 5")

    def _pipeline_command(self, root):
        full_pattern = os.path.join(root, "full_%06d.jpg")
        preview_pattern = os.path.join(root, "preview_%06d.jpg")
        source_caps = (
            "video/x-raw(memory:NVMM),width=%d,height=%d,framerate=%d/1"
            % (self.width, self.height, self.fps)
        )
        preview_caps = (
            "video/x-raw(memory:NVMM),width=%d,height=%d"
            % (self.preview_width, self.preview_height)
        )
        rate_caps = (
            "video/x-raw(memory:NVMM),framerate=%d/1" % self.preview_fps
        )
        return [
            "gst-launch-1.0",
            "-e",
            "nvarguscamerasrc",
            "sensor-id=%d" % self.sensor_id,
            "!",
            source_caps,
            "!",
            "tee",
            "name=source",
            "source.",
            "!",
            "queue",
            "leaky=downstream",
            "max-size-buffers=1",
            "!",
            "videorate",
            "drop-only=true",
            "!",
            rate_caps,
            "!",
            "nvjpegenc",
            "!",
            "multifilesink",
            "location=" + full_pattern,
            "max-files=2",
            "source.",
            "!",
            "queue",
            "leaky=downstream",
            "max-size-buffers=1",
            "!",
            "videorate",
            "drop-only=true",
            "!",
            rate_caps,
            "!",
            "nvvidconv",
            "!",
            preview_caps,
            "!",
            "nvjpegenc",
            "!",
            "multifilesink",
            "location=" + preview_pattern,
            "max-files=2",
        ]

    def _start_locked(self):
        if not shutil.which("gst-launch-1.0"):
            message = (
                "gst-launch-1.0 is unavailable; enable the existing Jetson "
                "GStreamer CLI and CSI/JPEG plugins"
            )
            self._last_error = message
            raise CameraError(message)

        root = tempfile.mkdtemp(prefix="agriguard-camera-")
        try:
            process = subprocess.Popen(
                self._pipeline_command(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )
        except OSError as exc:
            shutil.rmtree(root, ignore_errors=True)
            message = "Could not start GStreamer camera pipeline: %s" % exc
            self._last_error = message
            raise CameraError(message)

        self._root = root
        self._process = process
        self._generation += 1
        generation = self._generation
        self._stop_event = threading.Event()
        self._latest_full = None
        self._latest_preview = None
        # Preserve the source's 30-frame settling interval despite branch sampling.
        self._warm_after = time.monotonic() + self.frames / float(self.fps)
        self._seen_files = {"full": -1, "preview": -1}
        self._last_error = None
        self._output_tail = bytearray()
        self._output_thread = threading.Thread(
            target=self._drain_output,
            args=(process, generation),
            name="agriguard-camera-output",
        )
        self._monitor_thread = threading.Thread(
            target=self._monitor_frames,
            args=(process, root, generation, self._stop_event),
            name="agriguard-camera-frames",
        )
        self._output_thread.daemon = True
        self._monitor_thread.daemon = True
        self._output_thread.start()
        self._monitor_thread.start()

    def _drain_output(self, process, generation):
        output = process.stdout
        if output is None:
            return
        try:
            while True:
                chunk = output.read(1024)
                if not chunk:
                    return
                with self._condition:
                    if generation != self._generation:
                        return
                    self._output_tail.extend(chunk)
                    if len(self._output_tail) > 4096:
                        del self._output_tail[:-4096]
        except (OSError, ValueError):
            return

    def _process_error(self, process):
        with self._condition:
            output = bytes(self._output_tail).decode("utf-8", "replace").strip()
        if output:
            return "GStreamer camera pipeline stopped: %s" % output[-1000:]
        return (
            "GStreamer camera pipeline stopped before a fresh frame; check "
            "nvarguscamerasrc, nvjpegenc, nvvidconv, and CSI camera availability"
        )

    def _monitor_frames(self, process, root, generation, stop_event):
        while not stop_event.is_set():
            if process.poll() is not None:
                with self._condition:
                    if generation == self._generation and not stop_event.is_set():
                        self._last_error = self._process_error(process)
                        self._condition.notify_all()
                return
            self._read_latest_file("full", root, generation, stop_event)
            self._read_latest_file("preview", root, generation, stop_event)
            stop_event.wait(self.POLL_INTERVAL_S)

    def _read_latest_file(self, kind, root, generation, stop_event):
        prefix = kind + "_"
        try:
            names = os.listdir(root)
        except OSError:
            return
        candidates = []
        for name in names:
            if not name.startswith(prefix) or not name.endswith(".jpg"):
                continue
            try:
                number = int(name[len(prefix):-4])
            except ValueError:
                continue
            if number > self._seen_files[kind]:
                candidates.append((number, name))
        if not candidates:
            return
        number, name = max(candidates)
        try:
            with open(os.path.join(root, name), "rb") as image_file:
                data = image_file.read()
        except OSError:
            return
        if len(data) < 4 or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            return

        timestamp = time.monotonic()
        with self._condition:
            if generation != self._generation or stop_event.is_set():
                return
            if number <= self._seen_files[kind]:
                return
            self._seen_files[kind] = number
            if kind == "full":
                self._full_sequence += 1
                self._latest_full = CameraFrame(
                    self._full_sequence,
                    timestamp,
                    data,
                    self.width,
                    self.height,
                )
            else:
                self._preview_sequence += 1
                self._latest_preview = CameraFrame(
                    self._preview_sequence,
                    timestamp,
                    data,
                    self.preview_width,
                    self.preview_height,
                )
            self._condition.notify_all()

    def _acquire(self, kind):
        with self._condition:
            while self._stopping:
                self._condition.wait()
            if self._stop_failed:
                raise CameraError(
                    self._last_error or "Previous GStreamer camera process did not stop"
                )
            if self._process is None:
                self._start_locked()
            elif self._process.poll() is not None:
                message = self._last_error or self._process_error(self._process)
                self._last_error = message
                raise CameraError(message)

            token = self._next_token
            self._next_token += 1
            self._consumers[token] = kind
            baseline = (
                self._full_sequence
                if kind in ("capture", "full")
                else self._preview_sequence
            )
            if kind == "preview":
                self._preview_after[token] = baseline
            self._condition.notify_all()
            return token, baseline

    def _wait_for_frame(self, token, kind, after, timeout, cancel_event=None):
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise CameraError("Camera request was cancelled")
                if token not in self._consumers:
                    raise CameraError("Camera request was stopped")
                if self._last_error:
                    raise CameraError(self._last_error)
                frame = self._latest_full if kind == "full" else self._latest_preview
                warm = kind != "full" or (
                    frame is not None
                    and self._warm_after is not None
                    and frame.timestamp >= self._warm_after
                )
                if frame is not None and frame.sequence > after and warm:
                    return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CameraError(
                        "Timed out waiting for a fresh %s camera frame"
                        % ("full-resolution" if kind == "full" else "preview")
                    )
                self._condition.wait(min(remaining, 0.25))

    def capture(self):
        token, after = self._acquire("capture")
        try:
            frame = self._wait_for_frame(
                token, "full", after, self.CAPTURE_TIMEOUT_S
            )
            return bytes(frame.data)
        finally:
            self._release(token)

    def open_preview(self):
        token, after = self._acquire("preview")
        try:
            self._wait_for_frame(
                token, "preview", after, self.STARTUP_TIMEOUT_S
            )
            return token
        except CameraError:
            self._release(token)
            raise

    def open_full_frames(self):
        """Lease the shared source's latest full-resolution frame slot."""
        return self._acquire("full")

    def next_full_frame(self, token, after_sequence, timeout, cancel_event=None):
        """Wait for a newer full-resolution frame; no queue is accumulated."""
        if timeout <= 0:
            raise CameraError("Frame wait timeout must be positive")
        return self._wait_for_frame(
            token,
            "full",
            after_sequence,
            timeout,
            cancel_event=cancel_event,
        )

    def close_full_frames(self, token):
        self._release(token)

    def preview_frames(self, token):
        with self._condition:
            last_sequence = self._preview_after.get(token, 0)
        while True:
            with self._condition:
                while (
                    token in self._consumers
                    and (
                        self._latest_preview is None
                        or self._latest_preview.sequence <= last_sequence
                    )
                    and not self._last_error
                ):
                    self._condition.wait(1.0)
                if token not in self._consumers:
                    return
                if self._last_error:
                    raise CameraError(self._last_error)
                frame = self._latest_preview
                if frame is None or frame.sequence <= last_sequence:
                    continue
                last_sequence = frame.sequence
            yield frame

    def close_preview(self, token):
        self._release(token)

    def _prepare_stop_locked(self):
        if self._process is None:
            return None
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()
        self._condition.notify_all()
        return (
            self._process,
            self._root,
            self._monitor_thread,
            self._output_thread,
        )

    def _finish_stop(self, snapshot):
        process, root, monitor, output = snapshot
        stop_error = None
        if process.poll() is None:
            try:
                process.terminate()
            except OSError as exc:
                if process.poll() is None:
                    stop_error = "Could not terminate GStreamer camera pipeline: %s" % exc
            if process.poll() is None:
                try:
                    process.wait(timeout=self.STOP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError as exc:
                        if process.poll() is None:
                            stop_error = "Could not kill GStreamer camera pipeline: %s" % exc
                    if process.poll() is None:
                        try:
                            process.wait(timeout=self.STOP_TIMEOUT_S)
                        except subprocess.TimeoutExpired:
                            stop_error = "GStreamer camera pipeline did not stop after kill"
        if process.poll() is None:
            with self._condition:
                self._last_error = stop_error or "GStreamer camera pipeline is still running"
                self._stop_failed = True
                self._stopping = False
                self._condition.notify_all()
            raise CameraError(self._last_error)
        current = threading.current_thread()
        if monitor is not None and monitor is not current:
            monitor.join(timeout=self.STOP_TIMEOUT_S)
        if output is not None and output is not current:
            output.join(timeout=self.STOP_TIMEOUT_S)
        if root:
            shutil.rmtree(root, ignore_errors=True)
        with self._condition:
            if self._process is process:
                self._process = None
                self._root = None
                self._stop_event = None
                self._monitor_thread = None
                self._output_thread = None
                self._latest_full = None
                self._latest_preview = None
                self._warm_after = None
                self._stop_failed = False
            self._stopping = False
            self._condition.notify_all()

    def _release(self, token):
        with self._condition:
            self._consumers.pop(token, None)
            self._preview_after.pop(token, None)
            self._condition.notify_all()
            if self._consumers:
                return
            while self._stopping:
                self._condition.wait()
            snapshot = self._prepare_stop_locked()
        if snapshot is not None:
            self._finish_stop(snapshot)

    def status(self):
        with self._condition:
            process = self._process
            running = (
                process is not None
                and process.poll() is None
                and not self._stopping
            )
            frame = self._latest_preview
            age = None
            if frame is not None:
                age = round(max(0.0, time.monotonic() - frame.timestamp), 3)
            return {
                "running": running,
                "latest_frame_age_s": age,
                "width": self.preview_width,
                "height": self.preview_height,
                "viewer_count": sum(
                    1 for kind in self._consumers.values() if kind == "preview"
                ),
                "last_error": self._last_error,
                "frame_sequence": frame.sequence if frame is not None else None,
            }

    def close(self):
        with self._condition:
            while self._stopping:
                self._condition.wait()
            self._consumers.clear()
            self._preview_after.clear()
            snapshot = self._prepare_stop_locked()
        if snapshot is not None:
            self._finish_stop(snapshot)


class NullDetector(object):
    """Hook for the SSD model. Detection is not wired in this kit."""

    available = False

    def detect(self, jpeg_bytes):
        return []


def _environment_int(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise CameraError("%s must be an integer" % name)


def make_camera(kind=None):
    kind = (kind or os.getenv("AGRIGUARD_CAMERA", "gstreamer")).lower()
    if kind == "none":
        return NoCamera()
    if kind == "gstreamer":
        return GStreamerCsiCamera(
            width=_environment_int("AGRIGUARD_CAMERA_WIDTH", 3264),
            height=_environment_int("AGRIGUARD_CAMERA_HEIGHT", 2464),
            fps=_environment_int("AGRIGUARD_CAMERA_FPS", 21),
            preview_width=_environment_int("AGRIGUARD_PREVIEW_WIDTH", 1280),
            preview_height=_environment_int("AGRIGUARD_PREVIEW_HEIGHT", 960),
            preview_fps=_environment_int("AGRIGUARD_PREVIEW_FPS", 5),
        )
    raise CameraError("Unknown camera kind: %s" % kind)
