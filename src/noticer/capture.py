"""Camera capture, motion detection, and clip recording."""

from __future__ import annotations

import collections
import io
import logging
import math
import os
import queue
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .camera import V4L2Camera, resolve_v4l2_device
from .catalog import ClipCatalog, thumbnail_path_for
from .config import (
    CAMERA_BACKENDS,
    BACKEND_V4L2,
    MODE_AUTO,
    CameraConfig,
    Config,
    format_mode_id,
)
from .events import Event, EventBus
from .media import generate_thumbnail
from .motion import create_motion_detector

log = logging.getLogger(__name__)


class FrameStore:
    """The latest JPEG frame, shared between the capture thread and HTTP clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sequence = 0
        self._jpeg: bytes | None = None
        self._timestamp: float | None = None

    def set(self, jpeg: bytes, timestamp: float | None = None) -> None:
        with self._lock:
            self._sequence += 1
            self._jpeg = jpeg
            self._timestamp = time.time() if timestamp is None else timestamp

    def clear(self) -> None:
        with self._lock:
            self._sequence += 1
            self._jpeg = None
            self._timestamp = None

    def get(self) -> tuple[int, bytes | None]:
        with self._lock:
            return self._sequence, self._jpeg

    def latest(self) -> tuple[int, float | None]:
        with self._lock:
            return self._sequence, self._timestamp


class ModeStore:
    """Available camera sensor modes and the selected/active mode."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._modes: list[dict[str, Any]] = []
        self._current: str | None = None
        self._requested = MODE_AUTO

    def set_modes(self, modes: list[dict[str, Any]]) -> None:
        with self._lock:
            self._modes = [dict(mode) for mode in modes]

    def set_current(self, mode_id: str | None) -> None:
        with self._lock:
            self._current = mode_id

    def set_requested(self, mode_id: str) -> None:
        with self._lock:
            self._requested = mode_id

    def has_modes(self) -> bool:
        with self._lock:
            return bool(self._modes)

    def has_mode(self, mode_id: str) -> bool:
        with self._lock:
            return any(mode["id"] == mode_id for mode in self._modes)

    def find(self, mode_id: str) -> dict[str, Any] | None:
        with self._lock:
            for mode in self._modes:
                if mode["id"] == mode_id:
                    return dict(mode)
        return None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "modes": [dict(mode) for mode in self._modes],
                "current": self._current,
                "requested": self._requested,
        }


class CameraStore:
    """The selected camera backend and device."""

    def __init__(self, config: CameraConfig) -> None:
        self._lock = threading.Lock()
        self._backend = config.backend
        self._device = config.device

    def set(self, backend: str, device: str) -> None:
        with self._lock:
            self._backend = backend
            self._device = device

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return {"backend": self._backend, "device": self._device}


GAIN_CONTROL_SPECS = (
    ("analogue", "AnalogueGain", "Analogue gain"),
    ("digital", "DigitalGain", "Digital gain"),
    ("red", "ColourGains", "Red gain"),
    ("blue", "ColourGains", "Blue gain"),
)


class GainStore:
    """Available gain controls and the desired automatic/manual values."""

    def __init__(self, config: CameraConfig) -> None:
        self._lock = threading.Lock()
        self._auto_gain = config.auto_gain
        self._values = {
            "analogue": float(config.analogue_gain),
            "digital": float(config.digital_gain),
            "red": float(config.red_gain),
            "blue": float(config.blue_gain),
        }
        self._controls: list[dict[str, Any]] = []

    def set_controls(self, camera_controls: dict[str, Any]) -> None:
        with self._lock:
            controls = []
            for key, control_name, label in GAIN_CONTROL_SPECS:
                bounds = camera_controls.get(control_name)
                if bounds is None:
                    continue
                try:
                    minimum = float(bounds[0])
                    maximum = float(bounds[1])
                except (TypeError, ValueError):
                    continue
                if maximum <= minimum:
                    continue
                value = self._values[key]
                if value < minimum:
                    value = minimum
                elif value > maximum:
                    value = maximum
                self._values[key] = value
                step = 0.1 if maximum - minimum <= 100 else 1.0
                controls.append(
                    {
                        "key": key,
                        "label": label,
                        "min": minimum,
                        "max": maximum,
                        "step": step,
                        "value": value,
                    }
                )
            self._controls = controls

    def update(self, auto_gain: bool, values: dict[str, Any]) -> None:
        if not isinstance(auto_gain, bool):
            raise ValueError("auto_gain must be true or false")
        with self._lock:
            descriptors = {control["key"]: control for control in self._controls}
            new_values = dict(self._values)
            for key, raw in values.items():
                if key not in new_values:
                    raise ValueError(f"unknown gain setting: {key}")
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    raise ValueError(f"{key} gain must be a number")
                value = float(raw)
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"{key} gain must be a non-negative number")
                descriptor = descriptors.get(key)
                if descriptor is not None and not (
                    descriptor["min"] - 1e-9
                    <= value
                    <= descriptor["max"] + 1e-9
                ):
                    raise ValueError(
                        f"{key} gain must be between "
                        f"{descriptor['min']:g} and {descriptor['max']:g}"
                    )
                new_values[key] = value
            self._auto_gain = auto_gain
            self._values = new_values
            for control in self._controls:
                control["value"] = new_values[control["key"]]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "auto_gain": self._auto_gain,
                "controls": [dict(control) for control in self._controls],
                "values": dict(self._values),
            }

    def values(self) -> dict[str, float]:
        with self._lock:
            return dict(self._values)


class StatusStore:
    """Camera state; changes are broadcast to SSE subscribers."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._lock = threading.Lock()
        self._state = {"ok": False, "error": None, "recording": False}

    def get(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def set(self, *, ok: bool, error: str | None, recording: bool) -> None:
        new_state = {"ok": ok, "error": error, "recording": recording}
        with self._lock:
            if new_state == self._state:
                return
            self._state = new_state
        self._bus.publish_threadsafe(Event("status", new_state))


def make_jpeg_encoder(quality: int) -> Callable[[Any], bytes]:
    """Return a function that encodes a BGR frame as JPEG."""
    try:
        import simplejpeg
    except ImportError:
        simplejpeg = None
    if simplejpeg is not None:
        def encode_bgr(frame: Any) -> bytes:
            return simplejpeg.encode_jpeg(frame, quality=quality, colorspace="BGR")
    else:
        import numpy as np
        from PIL import Image

        def encode_bgr(frame: Any) -> bytes:
            image = Image.fromarray(np.ascontiguousarray(frame[..., ::-1]))
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=quality)
            return buffer.getvalue()
    return encode_bgr


def jpeg_to_bgr_bytes(jpeg: bytes) -> bytes:
    import numpy as np
    from PIL import Image

    with Image.open(io.BytesIO(jpeg)) as image:
        rgb = np.asarray(image.convert("RGB"))
    return rgb[..., ::-1].tobytes()


def describe_sensor_modes(
    raw_modes: list[dict[str, Any]],
    sensor_resolution: tuple[int, int],
) -> list[dict[str, Any]]:
    """Turn picamera2 sensor_modes entries into UI-friendly mode records."""
    full_width, full_height = sensor_resolution
    full_area = full_width * full_height
    modes = []
    seen = set()
    for raw in raw_modes:
        size = raw.get("size")
        if not size:
            continue
        width, height = int(size[0]), int(size[1])
        bit_depth = int(raw.get("bit_depth") or 0)
        mode_id = format_mode_id(width, height, bit_depth)
        if mode_id in seen:
            continue
        seen.add(mode_id)
        fps = raw.get("fps")
        fps_value = round(float(fps), 2) if fps else None
        crop = raw.get("crop_limits")
        full_fov = None
        if crop and len(crop) == 4 and full_area > 0:
            full_fov = int(crop[2]) * int(crop[3]) >= full_area * 0.98
        parts = [f"{width}×{height}"]
        if fps_value is not None:
            parts.append(f"{fps_value:g} fps")
        parts.append(f"{bit_depth}-bit")
        if full_fov is True:
            parts.append("full FOV")
        elif full_fov is False:
            parts.append("cropped FOV")
        modes.append(
            {
                "id": mode_id,
                "label": " · ".join(parts),
                "width": width,
                "height": height,
                "bit_depth": bit_depth,
                "fps": fps_value,
                "full_fov": full_fov,
            }
        )
    return modes


def output_size_for_aspect(
    width: int,
    height: int,
    max_width: int,
    max_height: int,
) -> tuple[int, int]:
    """Largest even output size within the limits matching width:height."""
    if width * max_height > height * max_width:
        out_width = max_width
        out_height = max(2, int(round(max_width * height / width)))
    else:
        out_height = max_height
        out_width = max(2, int(round(max_height * width / height)))
    out_width -= out_width % 2
    out_height -= out_height % 2
    return max(2, out_width), max(2, out_height)


def format_mp4_creation_time(epoch_seconds: float) -> str:
    """Format a clip start time as the UTC ISO-8601 string MP4 expects."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_seconds))


class ClipRecorder:
    """Writes raw BGR frames to an H.264 mp4 through ffmpeg."""

    def __init__(
        self,
        path: Path,
        width: int,
        height: int,
        fps: int,
        preroll_jpegs: list[bytes],
        *,
        started_wall: float,
    ) -> None:
        self.path = path
        self.fps = fps
        self.started = time.monotonic()
        self._preroll = list(preroll_jpegs)
        self.frames: queue.Queue[bytes | None] = queue.Queue(maxsize=max(1, fps * 2))
        self._frames_written = 0
        self.proc = subprocess.Popen(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
                "-c:v", "libx264", "-preset", "veryfast",
                "-tune", "zerolatency", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                "-metadata", f"creation_time={format_mp4_creation_time(started_wall)}",
                str(path),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
        )
        self._worker = threading.Thread(
            target=self._drain,
            name="clip-recorder",
            daemon=True,
        )
        self._worker.start()

    def _write(self, raw: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw)
        self.proc.stdin.flush()
        self._frames_written += 1

    def _drain(self) -> None:
        try:
            for jpeg in self._preroll:
                self._write(jpeg_to_bgr_bytes(jpeg))
            self._preroll.clear()
            while True:
                chunk = self.frames.get()
                if chunk is None:
                    break
                self._write(chunk)
        except (BrokenPipeError, OSError, ValueError):
            pass
        except Exception:
            log.exception("clip recorder worker failed")
        finally:
            try:
                if self.proc.stdin is not None:
                    self.proc.stdin.close()
            except OSError:
                pass

    def feed(self, raw: bytes) -> None:
        try:
            self.frames.put_nowait(raw)
        except queue.Full:
            pass

    def finish(self) -> tuple[int, int]:
        """Stop feeding, flush ffmpeg, and return (returncode, frames written)."""
        deadline = time.monotonic() + 15.0
        while self._worker.is_alive() and time.monotonic() < deadline:
            try:
                self.frames.put_nowait(None)
                break
            except queue.Full:
                time.sleep(0.02)
        self._worker.join(timeout=15.0)
        if self._worker.is_alive():
            self.proc.kill()
            self._worker.join(timeout=2.0)
        try:
            returncode = self.proc.wait(timeout=15.0)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            returncode = self.proc.wait()
        return returncode, self._frames_written


class CaptureService:
    """Owns the camera thread and hands finalized clips to the catalog."""

    def __init__(
        self,
        config: Config,
        catalog: ClipCatalog,
        frames: FrameStore,
        status: StatusStore,
        bus: EventBus,
        *,
        thumbnailer: Callable[[Path, Path], bool] = generate_thumbnail,
        modes: ModeStore | None = None,
        gains: GainStore | None = None,
        cameras: CameraStore | None = None,
    ) -> None:
        self.config = config
        self.catalog = catalog
        self.frames = frames
        self.status = status
        self.bus = bus
        self._thumbnailer = thumbnailer
        self.modes = modes if modes is not None else ModeStore()
        self.gains = gains if gains is not None else GainStore(config.camera)
        self.cameras = (
            cameras if cameras is not None else CameraStore(config.camera)
        )
        self._mode_lock = threading.Lock()
        self._requested_mode = config.camera.mode
        self._requested_backend = config.camera.backend
        self._requested_device = config.camera.device
        self._generation = 0
        self.modes.set_requested(self._requested_mode)
        self._gain_lock = threading.Lock()
        self._gain_generation = 0
        self._record_lock = threading.Lock()
        self._manual_recording = False
        self._record_stop_requested = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._finalizers = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="clip-finalize",
        )
        self._event_lock = threading.Lock()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="camera-capture",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15.0)
        self._finalizers.shutdown(wait=True)
        self.frames.clear()

    def select_mode(self, mode_id: str) -> bool:
        """Select the sensor mode, restarting capture with it."""
        if mode_id != MODE_AUTO and not self.modes.has_mode(mode_id):
            return False
        with self._mode_lock:
            if self._requested_mode == mode_id:
                self.modes.set_requested(mode_id)
                return True
            self._requested_mode = mode_id
            self._generation += 1
        self.modes.set_requested(mode_id)
        return True

    def select_camera(self, backend: str, device: str) -> bool:
        """Select the camera source, restarting capture when it changes."""
        if backend not in CAMERA_BACKENDS:
            return False
        if not isinstance(device, str) or not device.strip():
            return False
        device = device.strip()
        with self._mode_lock:
            if (
                self._requested_backend == backend
                and self._requested_device == device
            ):
                return True
            self._requested_backend = backend
            self._requested_device = device
            self._generation += 1
        self.cameras.set(backend, device)
        return True

    def apply_gains(self) -> None:
        """Apply the current gain settings to the running camera."""
        with self._gain_lock:
            self._gain_generation += 1

    def start_recording(self) -> None:
        """Start a manual recording that continues until stopped."""
        with self._record_lock:
            self._manual_recording = True
            self._record_stop_requested = False

    def stop_recording(self) -> None:
        """Stop the current recording and wait for motion to clear."""
        with self._record_lock:
            self._manual_recording = False
            self._record_stop_requested = True

    def _current_gain_generation(self) -> int:
        with self._gain_lock:
            return self._gain_generation

    def _next_session(self) -> tuple[int, str, str, str]:
        with self._mode_lock:
            return (
                self._generation,
                self._requested_mode,
                self._requested_backend,
                self._requested_device,
            )

    def _session_stale(self, generation: int) -> bool:
        with self._mode_lock:
            return generation != self._generation

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._capture_session()
            except Exception as exc:  # camera unplugged / driver hiccup
                log.exception("camera error")
                with self._record_lock:
                    self._manual_recording = False
                    self._record_stop_requested = False
                self.frames.clear()
                self.status.set(ok=False, error=str(exc), recording=False)
                self._stop.wait(5.0)

    def _capture_session(self) -> None:
        cfg = self.config.camera
        generation, requested, backend, device = self._next_session()
        if backend == BACKEND_V4L2:
            self._capture_session_v4l2(generation, device)
            return

        from picamera2 import Picamera2

        camera = Picamera2()
        try:
            if not self.modes.has_modes():
                raw_modes = camera.sensor_modes
                self.modes.set_modes(
                    describe_sensor_modes(raw_modes, camera.sensor_resolution)
                )
            selected_mode = None
            if requested != MODE_AUTO:
                selected_mode = self.modes.find(requested)
                if selected_mode is None:
                    log.warning(
                        "configured camera mode %s is not available",
                        requested,
                    )
                    self.modes.set_requested(MODE_AUTO)
                    with self._mode_lock:
                        if self._requested_mode == requested:
                            self._requested_mode = MODE_AUTO
            if selected_mode is not None:
                main_size = output_size_for_aspect(
                    selected_mode["width"],
                    selected_mode["height"],
                    cfg.width,
                    cfg.height,
                )
                sensor_config = {
                    "output_size": (
                        selected_mode["width"],
                        selected_mode["height"],
                    ),
                    "bit_depth": selected_mode["bit_depth"],
                }
            else:
                main_size = (cfg.width, cfg.height)
                sensor_config = {}
            configuration = camera.create_video_configuration(
                main={"size": main_size, "format": "RGB888"},
                sensor=sensor_config,
            )
            camera.configure(configuration)
            self.gains.set_controls(camera.camera_controls)
            camera.start()
            self._update_current_mode(camera)
            self._apply_gain_controls(camera)
            gain_generation = self._current_gain_generation()
            if self._stop.wait(0.5):
                return
            self.status.set(ok=True, error=None, recording=False)
            self._capture_loop(
                camera,
                main_size,
                generation,
                gain_generation,
            )
        finally:
            try:
                camera.stop()
            except Exception:
                log.exception("could not stop camera")
            try:
                camera.close()
            except Exception:
                log.exception("could not close camera")

    def _capture_session_v4l2(self, generation: int, device: str) -> None:
        cfg = self.config.camera
        device = resolve_v4l2_device(device)
        gain_generation = self._current_gain_generation()
        camera = V4L2Camera(device, cfg.width, cfg.height, cfg.fps)
        try:
            camera.start()
            if self._stop.wait(0.5):
                return
            self.status.set(ok=True, error=None, recording=False)
            self._capture_loop(
                camera,
                (cfg.width, cfg.height),
                generation,
                gain_generation,
            )
        finally:
            camera.close()

    def _update_current_mode(self, camera: Any) -> None:
        sensor = camera.camera_config.get("sensor") or {}
        size = sensor.get("output_size")
        bit_depth = sensor.get("bit_depth")
        if size and bit_depth is not None:
            self.modes.set_current(
                format_mode_id(int(size[0]), int(size[1]), int(bit_depth))
            )
        else:
            self.modes.set_current(None)

    def _apply_gain_controls(self, camera: Any) -> None:
        available = camera.camera_controls
        snapshot = self.gains.snapshot()
        updates: dict[str, Any] = {}
        if snapshot["auto_gain"]:
            if "AnalogueGainMode" in available:
                updates["AnalogueGainMode"] = 0
            elif "AeEnable" in available:
                updates["AeEnable"] = True
            if "AwbEnable" in available:
                updates["AwbEnable"] = True
        else:
            if "AnalogueGainMode" in available:
                updates["AnalogueGainMode"] = 1
            elif "AeEnable" in available:
                updates["AeEnable"] = False
            if "AwbEnable" in available:
                updates["AwbEnable"] = False
            values = snapshot["values"]
            if "AnalogueGain" in available:
                updates["AnalogueGain"] = values["analogue"]
            if "DigitalGain" in available:
                updates["DigitalGain"] = values["digital"]
            if "ColourGains" in available:
                updates["ColourGains"] = (values["red"], values["blue"])
        if updates:
            camera.set_controls(updates)

    def _capture_loop(
        self,
        camera: Any,
        output_size: tuple[int, int],
        generation: int,
        gain_generation: int,
    ) -> None:
        cfg = self.config
        cam_cfg = cfg.camera
        rec_cfg = cfg.recording
        width, height = output_size
        interval = 1.0 / cam_cfg.fps
        encode = make_jpeg_encoder(cam_cfg.jpeg_quality)
        detector = create_motion_detector(rec_cfg)
        ring: collections.deque[tuple[bytes, float]] = collections.deque(
            maxlen=max(1, int(rec_cfg.preroll_seconds * cam_cfg.fps)),
        )
        motion_run = 0
        last_motion = 0.0
        wait_for_clear = False
        recorder: ClipRecorder | None = None
        recorder_stem = ""

        try:
            while not self._stop.is_set():
                if self._session_stale(generation):
                    break
                current_gain_generation = self._current_gain_generation()
                if current_gain_generation != gain_generation:
                    gain_generation = current_gain_generation
                    try:
                        self._apply_gain_controls(camera)
                    except Exception:
                        log.exception("could not apply gain controls")
                t0 = time.monotonic()
                frame = camera.capture_array()
                jpeg = encode(frame)
                self.frames.set(jpeg, time.time())
                ring.append((jpeg, t0))

                with self._record_lock:
                    manual_recording = self._manual_recording
                    stop_requested = self._record_stop_requested
                    if stop_requested:
                        self._record_stop_requested = False

                score = detector.detect(frame)
                motion_detected = (
                    score is not None
                    and score >= rec_cfg.detect_threshold
                )
                if motion_detected and not wait_for_clear:
                    motion_run += 1
                    last_motion = t0
                else:
                    if not motion_detected:
                        wait_for_clear = False
                    motion_run = 0

                if recorder is not None:
                    recorder.feed(frame.tobytes())

                if stop_requested:
                    if recorder is not None:
                        finished = recorder
                        stem = recorder_stem
                        recorder = None
                        self.status.set(ok=True, error=None, recording=False)
                        self._submit_finalize(finished, stem)
                    motion_run = 0
                    wait_for_clear = motion_detected
                elif recorder is None:
                    if manual_recording or (
                        motion_run >= rec_cfg.detect_min_frames
                        and not wait_for_clear
                    ):
                        # Name the clip for its first frame (including preroll),
                        # so playback can derive wall-clock time from the name.
                        first_frame_monotonic = ring[0][1]
                        start_wall = time.time() - (t0 - first_frame_monotonic)
                        stem = time.strftime(
                            "%Y%m%d-%H%M%S",
                            time.localtime(start_wall),
                        )
                        temp_path = cfg.clips_dir / f".tmp-{stem}.mp4"
                        try:
                            recorder = ClipRecorder(
                                temp_path,
                                width,
                                height,
                                cam_cfg.fps,
                                [jpeg for jpeg, _frame_time in ring],
                                started_wall=start_wall,
                            )
                        except Exception:
                            log.exception("could not start ffmpeg recorder")
                            recorder = None
                            motion_run = 0
                        else:
                            recorder_stem = stem
                            self.status.set(ok=True, error=None, recording=True)
                else:
                    if not manual_recording and (
                        t0 - last_motion > rec_cfg.postroll_seconds
                        or t0 - recorder.started > rec_cfg.max_clip_seconds
                    ):
                        finished = recorder
                        stem = recorder_stem
                        recorder = None
                        motion_run = 0
                        self.status.set(ok=True, error=None, recording=False)
                        self._submit_finalize(finished, stem)

                if not getattr(camera, "paced", False):
                    elapsed = time.monotonic() - t0
                    if elapsed < interval:
                        self._stop.wait(interval - elapsed)
        finally:
            if recorder is not None:
                self._submit_finalize(recorder, recorder_stem)

    def _submit_finalize(self, recorder: ClipRecorder, stem: str) -> None:
        try:
            self._finalizers.submit(self._finalize_clip, recorder, stem)
        except RuntimeError:
            self._finalize_clip(recorder, stem)

    def _finalize_clip(self, recorder: ClipRecorder, stem: str) -> None:
        temp_path = recorder.path
        try:
            returncode, frames_written = recorder.finish()
            if returncode != 0 or frames_written == 0 or not temp_path.exists():
                log.error(
                    "clip %s failed (ffmpeg rc=%s, frames=%s)",
                    stem,
                    returncode,
                    frames_written,
                )
                temp_path.unlink(missing_ok=True)
                return
            final_path = self.config.clips_dir / f"{stem}.mp4"
            os.replace(temp_path, final_path)
            thumbnail = thumbnail_path_for(self.config.clips_dir, stem)
            if not self._thumbnailer(final_path, thumbnail):
                log.warning("could not generate thumbnail for %s", stem)
            with self._event_lock:
                added, removed = self.catalog.add_clip(stem)
                if added is not None:
                    self.bus.publish_threadsafe(Event("clip_added", added))
                for clip in removed:
                    self.bus.publish_threadsafe(Event("clip_removed", clip))
        except Exception:
            log.exception("failed to finalize clip %s", stem)
            temp_path.unlink(missing_ok=True)
