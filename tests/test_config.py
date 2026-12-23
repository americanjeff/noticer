from pathlib import Path

import pytest

from noticer.config import (
    DEFAULT_CONFIG_TEXT,
    ConfigError,
    load_config,
    parse_mode,
    parse_size,
    save_camera_source,
    save_camera_gains,
    save_camera_mode,
)
from noticer.media import format_clip_time
from datetime import datetime


def test_default_config_is_generated_and_parsed(tmp_path):
    path = tmp_path / "etc" / "config.toml"
    config = load_config(path)
    assert path.read_text() == DEFAULT_CONFIG_TEXT
    assert config.server.host == "0.0.0.0"
    assert config.server.port == 8000
    assert config.camera.width == 1280
    assert config.camera.height == 720
    assert config.camera.fps == 15
    assert config.camera.jpeg_quality == 80
    assert config.camera.backend == "picamera"
    assert config.camera.device == "auto"
    assert config.camera.mode == "auto"
    assert config.camera.auto_gain is True
    assert config.camera.analogue_gain == 1.0
    assert config.camera.digital_gain == 1.0
    assert config.camera.red_gain == 1.0
    assert config.camera.blue_gain == 1.0
    assert config.recording.detect_threshold == 0.5
    assert config.recording.detect_min_frames == 3
    assert config.recording.motion_threshold == 30
    assert config.recording.motion_min_area == 12
    assert config.recording.motion_background_alpha == 0.02
    assert config.recording.motion_scene_change == 0.7
    assert config.recording.preroll_seconds == 2.0
    assert config.recording.postroll_seconds == 4.0
    assert config.recording.max_clip_seconds == 120.0
    assert config.history_max_size == 20 * 1024**3
    assert config.clips_dir == Path("/var/lib/noticer/clips")


def test_existing_config_is_not_overwritten(tmp_path):
    path = tmp_path / "config.toml"
    write_config = """\
[history]
max_size = "1GiB"
"""
    path.write_text(write_config)
    config = load_config(path)
    assert path.read_text() == write_config
    assert config.history_max_size == 1024**3
    assert config.camera.width == 1280
    assert config.server.port == 8000


def test_unknown_keys_are_rejected(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[camera]\nwidht = 10\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(path)
    path.write_text("[bogus]\nvalue = 1\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(path)


def test_relative_clips_dir_is_relative_to_config_file(tmp_path):
    path = tmp_path / "config" / "config.toml"
    path.parent.mkdir()
    path.write_text('[paths]\nclips_dir = "clips"\n')
    assert load_config(path).clips_dir == (path.parent / "clips").resolve()


def test_server_host_and_port_are_configurable(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """\
[server]
host = "127.0.0.1"
port = 8080
"""
    )
    config = load_config(path)
    assert config.server.host == "127.0.0.1"
    assert config.server.port == 8080


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("20GiB", 20 * 1024**3),
        ("500MB", 500 * 10**6),
        ("1.5KiB", 1536),
        ("2gb", 2 * 10**9),
        (12345, 12345),
    ],
)
def test_parse_size(value, expected):
    assert parse_size(value) == expected


@pytest.mark.parametrize("value", ["-1GiB", "10XB", "lots", -5, True, None])
def test_parse_size_rejects_invalid_values(value):
    with pytest.raises(ConfigError):
        parse_size(value)


@pytest.mark.parametrize(
    "text",
    [
        "[camera]\nwidth = 1281\n",
        "[camera]\nfps = 0\n",
        "[camera]\njpeg_quality = 101\n",
        '[camera]\nbackend = "usb"\n',
        '[camera]\nbackend = 1\n',
        '[camera]\ndevice = ""\n',
        '[camera]\nmode = "1920x1080"\n',
        '[camera]\nmode = "0x1080@10"\n',
        "[camera]\nauto_gain = 1\n",
        "[camera]\nanalogue_gain = -1.0\n",
        "[camera]\nred_gain = true\n",
        "[server]\nport = 70000\n",
        "[recording]\nmax_clip_seconds = 0\n",
        "[recording]\nmotion_threshold = 256\n",
        "[recording]\nmotion_min_area = 0\n",
        "[recording]\nmotion_background_alpha = 2.0\n",
        "[recording]\nmotion_scene_change = 1.5\n",
        "[history]\nmax_size = \"10XB\"\n",
    ],
)
def test_invalid_values_are_rejected(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)


def test_clip_time_format_includes_seconds():
    now = datetime(2026, 12, 16, 15, 0, 0)
    assert format_clip_time(datetime(2026, 12, 16, 14, 2, 11), now) == "Today 14:02:11"
    assert format_clip_time(datetime(2026, 12, 15, 14, 2, 11), now) == "Yesterday 14:02:11"
    assert format_clip_time(datetime(2026, 12, 14, 14, 2, 11), now) == "Dec 14, 14:02:11"
    assert format_clip_time(datetime(2025, 12, 14, 14, 2, 11), now) == "Dec 14, 2025, 14:02:11"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("auto", "auto"),
        ("1920x1080@10", "1920x1080@10"),
        (" 1640x1232@12 ", "1640x1232@12"),
    ],
)
def test_parse_mode_accepts_valid_values(value, expected):
    assert parse_mode(value) == expected


def test_v4l2_backend_config_is_parsed(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """\
[camera]
backend = "v4l2"
device = "/dev/video8"
"""
    )
    config = load_config(path)
    assert config.camera.backend == "v4l2"
    assert config.camera.device == "/dev/video8"
    assert config.camera.mode == "auto"


def test_save_camera_mode_updates_only_the_mode_key(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """\
# keep this comment
[server]
port = 8001

[camera]
# keep this one too
width = 1280
mode = "auto"
height = 720

[paths]
clips_dir = "/tmp/clips"
"""
    )
    save_camera_mode(path, "1920x1080@10")
    text = path.read_text()
    assert "# keep this comment" in text
    assert "# keep this one too" in text
    assert 'port = 8001' in text
    assert 'clips_dir = "/tmp/clips"' in text
    assert 'mode = "1920x1080@10"' in text
    config = load_config(path)
    assert config.camera.mode == "1920x1080@10"
    assert config.camera.width == 1280
    assert config.camera.height == 720


def test_save_camera_mode_adds_section_when_missing(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[server]\nport = 8000\n')
    save_camera_mode(path, "auto")
    config = load_config(path)
    assert config.camera.mode == "auto"
    assert config.server.port == 8000


def test_save_camera_gains_updates_existing_keys_and_inserts_missing(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """\
# keep this comment
[camera]
width = 1280
mode = "auto"
analogue_gain = 1.0

[paths]
clips_dir = "/tmp/clips"
"""
    )
    save_camera_gains(
        path,
        False,
        {"analogue": 2.5, "digital": 1.25, "red": 1.5, "blue": 0.75},
    )
    text = path.read_text()
    assert "# keep this comment" in text
    assert 'mode = "auto"' in text
    assert 'clips_dir = "/tmp/clips"' in text
    config = load_config(path)
    assert config.camera.auto_gain is False
    assert config.camera.analogue_gain == 2.5
    assert config.camera.digital_gain == 1.25
    assert config.camera.red_gain == 1.5
    assert config.camera.blue_gain == 0.75


def test_save_camera_source_updates_backend_and_device(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """\
[camera]
mode = "1920x1080@10"

[paths]
clips_dir = "/tmp/clips"
"""
    )
    save_camera_source(path, "v4l2", "/dev/video8")
    text = path.read_text()
    assert 'backend = "v4l2"' in text
    assert 'device = "/dev/video8"' in text
    assert 'mode = "1920x1080@10"' in text
    assert 'clips_dir = "/tmp/clips"' in text
    config = load_config(path)
    assert config.camera.backend == "v4l2"
    assert config.camera.device == "/dev/video8"
    assert config.camera.mode == "1920x1080@10"

    save_camera_source(path, "picamera", "/dev/video8")
    config = load_config(path)
    assert config.camera.backend == "picamera"
    assert config.camera.device == "auto"
