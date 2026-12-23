from pathlib import Path

import pytest

from noticer import camera
from noticer.camera import (
    V4L2Camera,
    find_uvc_device,
    list_uvc_devices,
    resolve_v4l2_device,
    v4l2_ffmpeg_command,
)


def _video_node(root: Path, name: str, index: str, driver: str) -> None:
    node = root / name
    (node / "device").mkdir(parents=True)
    (node / "index").write_text(index + "\n")
    (node / "name").write_text(f"{name} camera\n")
    (node / "device" / "uevent").write_text(
        f"DEVTYPE=usb_interface\nDRIVER={driver}\n"
    )


def test_find_uvc_device_picks_capture_node(tmp_path):
    _video_node(tmp_path, "video0", "0", "rp1-cfe")
    _video_node(tmp_path, "video10", "0", "uvcvideo")
    _video_node(tmp_path, "video8", "0", "uvcvideo")
    _video_node(tmp_path, "video9", "1", "uvcvideo")
    assert find_uvc_device(tmp_path) == "/dev/video8"
    assert list_uvc_devices(tmp_path) == [
        {"device": "/dev/video8", "name": "video8 camera"},
        {"device": "/dev/video10", "name": "video10 camera"},
    ]


def test_find_uvc_device_returns_none_without_camera(tmp_path):
    _video_node(tmp_path, "video0", "0", "rp1-cfe")
    assert find_uvc_device(tmp_path) is None


def test_resolve_v4l2_device_uses_explicit_path_or_autodetect(monkeypatch):
    assert resolve_v4l2_device("/dev/video4") == "/dev/video4"
    monkeypatch.setattr(camera, "find_uvc_device", lambda: "/dev/video8")
    assert resolve_v4l2_device("auto") == "/dev/video8"
    monkeypatch.setattr(camera, "find_uvc_device", lambda: None)
    with pytest.raises(RuntimeError, match="no USB UVC camera"):
        resolve_v4l2_device("auto")


def test_v4l2_ffmpeg_command_requests_bgr_frames():
    command = v4l2_ffmpeg_command("/dev/video8", 1280, 720, 15)
    assert command[0] == "ffmpeg"
    assert command[command.index("-f") : command.index("-f") + 2] == [
        "-f",
        "v4l2",
    ]
    assert "-input_format" in command
    assert command[command.index("-input_format") + 1] == "mjpeg"
    assert command[command.index("-video_size") + 1] == "1280x720"
    assert command[command.index("-framerate") + 1] == "15"
    assert command[command.index("-i") + 1] == "/dev/video8"
    assert command[command.index("-pix_fmt") + 1] == "bgr24"
    assert command[-1] == "pipe:1"


def test_v4l2_camera_reports_missing_device(tmp_path):
    camera_stream = V4L2Camera(str(tmp_path / "missing"), 640, 480, 10)
    with pytest.raises(RuntimeError, match="does not exist"):
        camera_stream.start()
