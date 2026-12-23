"""Configuration loading, validation, and default file generation."""

from __future__ import annotations

import math
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("/etc/noticer/config.toml")
CONFIG_ENV = "NOTICER_CONFIG"
DEFAULT_HISTORY_SIZE = "20GiB"
MODE_AUTO = "auto"
BACKEND_PICAMERA = "picamera"
BACKEND_V4L2 = "v4l2"
CAMERA_BACKENDS = (BACKEND_PICAMERA, BACKEND_V4L2)
DEVICE_AUTO = "auto"

DEFAULT_CONFIG_TEXT = """\
# noticer configuration. Changes take effect when the service restarts.

[server]
host = "0.0.0.0"
port = 8000

[camera]
# Camera backend: "picamera" for the Raspberry Pi camera stack, or "v4l2"
# for USB/UVC cameras.
backend = "picamera"
# V4L2 device node, or "auto" to use the first USB UVC capture device.
device = "auto"
width = 1280
height = 720
fps = 15
jpeg_quality = 80
# Camera sensor mode (picamera only): "auto" or a mode id such as "1920x1080@10".
mode = "auto"
# Auto gain uses automatic exposure, analogue gain, and white balance.
# When false, the manual gain values below are applied.
auto_gain = true
analogue_gain = 1.0
digital_gain = 1.0
red_gain = 1.0
blue_gain = 1.0

[recording]
detect_threshold = 0.5
detect_min_frames = 3
# Motion detection tuning.
# Luminance change (0..255) required in a motion cell.
motion_threshold = 30
# Minimum connected motion area in cells; filters snow, rain and small leaves.
motion_min_area = 12
# Background adaptation per frame (0..1); lower is slower.
motion_background_alpha = 0.02
# Fraction of the frame changed at once treated as a lighting/scene change.
motion_scene_change = 0.7
preroll_seconds = 2
postroll_seconds = 4
max_clip_seconds = 120

[history]
# Maximum total size of clips and thumbnails. Oldest clips are deleted first.
# Accepts byte counts or sizes such as "500MB", "2GB", "512MiB", "20GiB".
max_size = "20GiB"

[paths]
clips_dir = "/var/lib/noticer/clips"
"""


class ConfigError(ValueError):
    """Raised when the configuration file is invalid."""


@dataclass(frozen=True)
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8000


@dataclass(frozen=True)
class CameraConfig:
    backend: str = BACKEND_PICAMERA
    device: str = DEVICE_AUTO
    width: int = 1280
    height: int = 720
    fps: int = 15
    jpeg_quality: int = 80
    mode: str = MODE_AUTO
    auto_gain: bool = True
    analogue_gain: float = 1.0
    digital_gain: float = 1.0
    red_gain: float = 1.0
    blue_gain: float = 1.0


@dataclass(frozen=True)
class RecordingConfig:
    detect_threshold: float = 0.5
    detect_min_frames: int = 3
    motion_threshold: int = 30
    motion_min_area: int = 12
    motion_background_alpha: float = 0.02
    motion_scene_change: float = 0.7
    preroll_seconds: float = 2.0
    postroll_seconds: float = 4.0
    max_clip_seconds: float = 120.0


@dataclass(frozen=True)
class Config:
    server: ServerConfig
    camera: CameraConfig
    recording: RecordingConfig
    history_max_size: int
    clips_dir: Path


_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")
_MODE_RE = re.compile(r"^\s*(\d+)x(\d+)@(\d+)\s*$")
_CAMERA_HEADER_RE = re.compile(r"^\s*\[\s*camera\s*\]\s*(?:#.*)?$")
_TABLE_HEADER_RE = re.compile(r"^\s*\[")
_SIZE_UNITS = {
    "": 1,
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}


def format_mode_id(width: int, height: int, bit_depth: int) -> str:
    """Return the id used to name a camera sensor mode."""
    return f"{width}x{height}@{bit_depth}"


def parse_mode(value: Any) -> str:
    """Validate and normalize a camera mode setting."""
    if not isinstance(value, str):
        raise ConfigError("[camera] mode must be a string")
    if value.strip() == MODE_AUTO:
        return MODE_AUTO
    match = _MODE_RE.fullmatch(value)
    if not match:
        raise ConfigError(
            "[camera] mode must be \"auto\" or WIDTHxHEIGHT@BITS"
        )
    width, height, bit_depth = (int(part) for part in match.groups())
    if width < 2 or height < 2:
        raise ConfigError("[camera] mode dimensions must be at least 2x2")
    if not 1 <= bit_depth <= 64:
        raise ConfigError("[camera] mode bit depth must be 1..64")
    return format_mode_id(width, height, bit_depth)


def parse_size(value: Any) -> int:
    """Parse a byte count or human-readable size string into bytes."""
    if isinstance(value, bool):
        raise ConfigError("size must be a number or a string such as \"20GiB\"")
    if isinstance(value, int):
        if value < 0:
            raise ConfigError("size must not be negative")
        return value
    if not isinstance(value, str):
        raise ConfigError("size must be a number or a string such as \"20GiB\"")
    match = _SIZE_RE.fullmatch(value)
    if not match:
        raise ConfigError(f"invalid size: {value!r}")
    number = float(match.group(1))
    multiplier = _SIZE_UNITS.get(match.group(2).lower())
    if multiplier is None:
        raise ConfigError(f"invalid size unit in {value!r}")
    result = number * multiplier
    if not math.isfinite(result) or result < 0:
        raise ConfigError(f"invalid size: {value!r}")
    return int(result)


def ensure_config_exists(path: Path) -> None:
    """Create a default config file if it does not exist yet."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(DEFAULT_CONFIG_TEXT)


def _update_camera_settings(path: Path, updates: dict[str, str]) -> None:
    """Update keys in the [camera] table while keeping the rest of the file."""
    ensure_config_exists(path)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    header_index = next(
        (
            index
            for index, line in enumerate(lines)
            if _CAMERA_HEADER_RE.match(line.rstrip("\r\n"))
        ),
        None,
    )
    if header_index is None:
        if text and not text.endswith("\n"):
            text += "\n"
        if text and not text.endswith("\n\n"):
            text += "\n"
        text += "[camera]\n"
        text += "".join(f"{key} = {literal}\n" for key, literal in updates.items())
    else:
        end_index = len(lines)
        for index in range(header_index + 1, len(lines)):
            if _TABLE_HEADER_RE.match(lines[index]):
                end_index = index
                break
        for key, literal in updates.items():
            key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
            key_index = next(
                (
                    index
                    for index in range(header_index + 1, end_index)
                    if key_pattern.match(lines[index])
                ),
                None,
            )
            if key_index is not None:
                ending = (
                    "\r\n"
                    if lines[key_index].endswith("\r\n")
                    else "\n"
                )
                lines[key_index] = f"{key} = {literal}{ending}"
            else:
                if end_index > 0 and not lines[end_index - 1].endswith(("\n", "\r")):
                    lines[end_index - 1] += "\n"
                lines.insert(end_index, f"{key} = {literal}\n")
                end_index += 1
        text = "".join(lines)
    path.write_text(text, encoding="utf-8")


def save_camera_mode(path: Path, mode: str) -> None:
    """Update [camera] mode in a config file, keeping the rest of the file."""
    mode = parse_mode(mode)
    _update_camera_settings(path, {"mode": f'"{mode}"'})


def save_camera_source(path: Path, backend: str, device: str) -> None:
    """Update [camera] backend and device while keeping the rest of the file."""
    if backend not in CAMERA_BACKENDS:
        raise ConfigError(f"unknown camera backend: {backend!r}")
    if not isinstance(device, str) or not device.strip():
        raise ConfigError("camera device must be a non-empty string")
    device = device.strip()
    if backend == BACKEND_PICAMERA:
        device = DEVICE_AUTO
    _update_camera_settings(
        path,
        {
            "backend": f'"{backend}"',
            "device": f'"{device}"',
        },
    )


def save_camera_gains(
    path: Path,
    auto_gain: bool,
    values: dict[str, float],
) -> None:
    """Persist [camera] gain settings while keeping the rest of the file."""
    updates = {
        "auto_gain": "true" if auto_gain else "false",
        "analogue_gain": repr(float(values["analogue"])),
        "digital_gain": repr(float(values["digital"])),
        "red_gain": repr(float(values["red"])),
        "blue_gain": repr(float(values["blue"])),
    }
    _update_camera_settings(path, updates)


def _table(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _reject_unknown(table: dict[str, Any], section: str, allowed: set[str]) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        names = ", ".join(unknown)
        raise ConfigError(f"unknown key(s) in [{section}]: {names}")


def _int(table: dict[str, Any], section: str, key: str, default: int, *, minimum: int, maximum: int | None = None) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"[{section}] {key} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ConfigError(f"[{section}] {key} must be {bounds}")
    return value


def _float(table: dict[str, Any], section: str, key: str, default: float, *, minimum: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{section}] {key} must be a number")
    value = float(value)
    if not math.isfinite(value) or value < minimum:
        raise ConfigError(f"[{section}] {key} must be >= {minimum}")
    return value


def _bool(table: dict[str, Any], section: str, key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"[{section}] {key} must be true or false")
    return value


def load_config(path: Path | None = None) -> Config:
    """Load and validate config, generating the default file if absent."""
    if path is None:
        path = Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG_PATH))
    ensure_config_exists(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config root must be a table")
    _reject_unknown(
        data,
        "root",
        {"server", "camera", "recording", "history", "paths"},
    )

    server_table = _table(data, "server")
    _reject_unknown(server_table, "server", {"host", "port"})
    host = server_table.get("host", "0.0.0.0")
    if not isinstance(host, str) or not host:
        raise ConfigError("[server] host must be a non-empty string")
    server = ServerConfig(
        host=host,
        port=_int(server_table, "server", "port", 8000, minimum=1, maximum=65535),
    )

    camera_table = _table(data, "camera")
    _reject_unknown(
        camera_table,
        "camera",
        {
            "backend",
            "device",
            "width",
            "height",
            "fps",
            "jpeg_quality",
            "mode",
            "auto_gain",
            "analogue_gain",
            "digital_gain",
            "red_gain",
            "blue_gain",
        },
    )
    backend = camera_table.get("backend", BACKEND_PICAMERA)
    if not isinstance(backend, str) or backend not in CAMERA_BACKENDS:
        choices = ", ".join(f'"{choice}"' for choice in CAMERA_BACKENDS)
        raise ConfigError(f"[camera] backend must be one of {choices}")
    device = camera_table.get("device", DEVICE_AUTO)
    if not isinstance(device, str) or not device.strip():
        raise ConfigError("[camera] device must be a non-empty string")
    device = device.strip()
    width = _int(camera_table, "camera", "width", 1280, minimum=2)
    height = _int(camera_table, "camera", "height", 720, minimum=2)
    if width % 2 or height % 2:
        raise ConfigError("[camera] width and height must be even")
    mode = parse_mode(camera_table.get("mode", MODE_AUTO))
    camera = CameraConfig(
        backend=backend,
        device=device,
        width=width,
        height=height,
        fps=_int(camera_table, "camera", "fps", 15, minimum=1, maximum=120),
        jpeg_quality=_int(camera_table, "camera", "jpeg_quality", 80, minimum=1, maximum=100),
        mode=mode,
        auto_gain=_bool(camera_table, "camera", "auto_gain", True),
        analogue_gain=_float(camera_table, "camera", "analogue_gain", 1.0, minimum=0.0),
        digital_gain=_float(camera_table, "camera", "digital_gain", 1.0, minimum=0.0),
        red_gain=_float(camera_table, "camera", "red_gain", 1.0, minimum=0.0),
        blue_gain=_float(camera_table, "camera", "blue_gain", 1.0, minimum=0.0),
    )

    recording_table = _table(data, "recording")
    _reject_unknown(
        recording_table,
        "recording",
        {
            "detect_threshold",
            "detect_min_frames",
            "motion_threshold",
            "motion_min_area",
            "motion_background_alpha",
            "motion_scene_change",
            "preroll_seconds",
            "postroll_seconds",
            "max_clip_seconds",
        },
    )
    recording = RecordingConfig(
        detect_threshold=_float(recording_table, "recording", "detect_threshold", 0.5, minimum=0.0),
        detect_min_frames=_int(recording_table, "recording", "detect_min_frames", 3, minimum=1),
        motion_threshold=_int(recording_table, "recording", "motion_threshold", 30, minimum=1, maximum=255),
        motion_min_area=_int(recording_table, "recording", "motion_min_area", 12, minimum=1),
        motion_background_alpha=_float(
            recording_table,
            "recording",
            "motion_background_alpha",
            0.02,
            minimum=0.0001,
        ),
        motion_scene_change=_float(
            recording_table,
            "recording",
            "motion_scene_change",
            0.7,
            minimum=0.0,
        ),
        preroll_seconds=_float(recording_table, "recording", "preroll_seconds", 2.0, minimum=0.0),
        postroll_seconds=_float(recording_table, "recording", "postroll_seconds", 4.0, minimum=0.0),
        max_clip_seconds=_float(recording_table, "recording", "max_clip_seconds", 120.0, minimum=0.1),
    )
    if recording.motion_background_alpha > 1.0:
        raise ConfigError("[recording] motion_background_alpha must be 0..1")
    if recording.motion_scene_change > 1.0:
        raise ConfigError("[recording] motion_scene_change must be 0..1")

    history_table = _table(data, "history")
    _reject_unknown(history_table, "history", {"max_size"})
    try:
        history_max_size = parse_size(history_table.get("max_size", DEFAULT_HISTORY_SIZE))
    except ConfigError as exc:
        raise ConfigError(f"[history] max_size: {exc}") from exc

    paths_table = _table(data, "paths")
    _reject_unknown(paths_table, "paths", {"clips_dir"})
    clips_dir_value = paths_table.get("clips_dir", "/var/lib/noticer/clips")
    if not isinstance(clips_dir_value, str) or not clips_dir_value:
        raise ConfigError("[paths] clips_dir must be a non-empty string")
    clips_dir = Path(clips_dir_value).expanduser()
    if not clips_dir.is_absolute():
        clips_dir = (path.parent / clips_dir).resolve()

    return Config(
        server=server,
        camera=camera,
        recording=recording,
        history_max_size=history_max_size,
        clips_dir=clips_dir,
    )
