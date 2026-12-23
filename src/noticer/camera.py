"""USB/V4L2 camera capture through ffmpeg."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from .config import DEVICE_AUTO

SYSFS_VIDEO4LINUX = Path("/sys/class/video4linux")


def list_uvc_devices(root: Path = SYSFS_VIDEO4LINUX) -> list[dict[str, Any]]:
    """Return the USB UVC capture devices found under ``root``."""
    devices: list[tuple[int, dict[str, Any]]] = []
    for entry in sorted(root.glob("video*")):
        try:
            index = (entry / "index").read_text(encoding="utf-8").strip()
            name = (entry / "name").read_text(encoding="utf-8").strip()
            uevent = (entry / "device" / "uevent").read_text(encoding="utf-8")
        except OSError:
            continue
        if index != "0" or "DRIVER=uvcvideo" not in uevent:
            continue
        suffix = entry.name.removeprefix("video")
        if not suffix.isdigit():
            continue
        number = int(suffix)
        devices.append(
            (
                number,
                {
                    "device": f"/dev/video{number}",
                    "name": name or f"/dev/video{number}",
                },
            )
        )
    return [device for _number, device in sorted(devices, key=lambda item: item[0])]


def find_uvc_device(root: Path = SYSFS_VIDEO4LINUX) -> str | None:
    """Return the first USB UVC capture device node under ``root``."""
    devices = list_uvc_devices(root)
    if not devices:
        return None
    return devices[0]["device"]


def resolve_v4l2_device(configured: str) -> str:
    """Resolve an explicit device node or auto-detect a UVC camera."""
    if configured != DEVICE_AUTO:
        return configured
    device = find_uvc_device()
    if device is None:
        raise RuntimeError(
            "no USB UVC camera found; set [camera] device to its device node"
        )
    return device


def v4l2_ffmpeg_command(
    device: str,
    width: int,
    height: int,
    fps: int,
) -> list[str]:
    """Build the ffmpeg command that emits raw BGR frames on stdout."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-input_format",
        "mjpeg",
        "-video_size",
        f"{width}x{height}",
        "-framerate",
        str(fps),
        "-i",
        device,
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]


class V4L2Camera:
    """A V4L2 camera read through an ffmpeg subprocess.

    Frames arrive at the camera's pace, so the capture loop does not add its
    own frame-interval delay. Gain controls are not exposed for this backend;
    the empty control table makes the existing gain update path a no-op.
    """

    paced = True
    camera_controls: dict[str, Any] = {}

    def __init__(self, device: str, width: int, height: int, fps: int) -> None:
        self.device = device
        self.width = width
        self.height = height
        self.fps = fps
        self._frame_bytes = width * height * 3
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if not Path(self.device).exists():
            raise RuntimeError(f"V4L2 device {self.device} does not exist")
        self._proc = subprocess.Popen(
            v4l2_ffmpeg_command(
                self.device,
                self.width,
                self.height,
                self.fps,
            ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def capture_array(self) -> Any:
        import numpy as np

        data = self._read_frame()
        if data is None:
            raise RuntimeError("camera stream from ffmpeg stopped")
        return np.frombuffer(data, dtype=np.uint8).reshape(
            self.height,
            self.width,
            3,
        )

    def _read_frame(self) -> bytes | None:
        if self._proc is None or self._proc.stdout is None:
            raise RuntimeError("camera is not started")
        chunks: list[bytes] = []
        remaining = self._frame_bytes
        while remaining:
            chunk = self._proc.stdout.read(remaining)
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        if len(chunks) == 1:
            return chunks[0]
        return b"".join(chunks)

    def set_controls(self, _controls: dict[str, Any]) -> None:
        pass

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        if proc.stdout is not None:
            proc.stdout.close()
