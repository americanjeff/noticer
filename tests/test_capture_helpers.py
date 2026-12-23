from datetime import datetime, timezone

import pytest

from noticer.capture import (
    GainStore,
    describe_sensor_modes,
    format_mp4_creation_time,
    output_size_for_aspect,
)
from noticer.config import CameraConfig


def test_creation_time_is_utc_iso8601():
    epoch = datetime(2026, 12, 16, 19, 51, 6, tzinfo=timezone.utc).timestamp()
    assert format_mp4_creation_time(epoch) == "2026-12-16T19:51:06Z"
    assert format_mp4_creation_time(0) == "1970-01-01T00:00:00Z"


def test_describe_sensor_modes_labels_modes_and_field_of_view():
    modes = describe_sensor_modes(
        [
            {
                "size": (4056, 3040),
                "bit_depth": 12,
                "fps": 10.0,
                "crop_limits": (0, 0, 4056, 3040),
            },
            {
                "size": (1920, 1080),
                "bit_depth": 10,
                "fps": 30.0,
                "crop_limits": (0, 0, 4056, 2280),
            },
            {
                "size": (1920, 1080),
                "bit_depth": 10,
                "fps": 30.0,
                "crop_limits": (0, 0, 4056, 2280),
            },
        ],
        (4056, 3040),
    )
    assert len(modes) == 2
    assert modes[0]["id"] == "4056x3040@12"
    assert modes[0]["full_fov"] is True
    assert "4056×3040" in modes[0]["label"]
    assert "full FOV" in modes[0]["label"]
    assert modes[1]["id"] == "1920x1080@10"
    assert modes[1]["full_fov"] is False
    assert "cropped FOV" in modes[1]["label"]


def test_output_size_for_aspect_fits_bounds_and_is_even():
    assert output_size_for_aspect(1920, 1080, 1280, 720) == (1280, 720)
    assert output_size_for_aspect(1640, 1232, 1280, 720) == (958, 720)
    assert output_size_for_aspect(1080, 1080, 1280, 720) == (720, 720)
    width, height = output_size_for_aspect(4056, 3040, 1280, 720)
    assert width % 2 == 0
    assert height % 2 == 0


def test_gain_store_describes_available_controls_and_clamps_values():
    store = GainStore(
        CameraConfig(
            analogue_gain=20.0,
            red_gain=1.5,
            blue_gain=2.0,
        )
    )
    store.set_controls(
        {
            "AnalogueGain": (1.0, 16.0, 1.0),
            "DigitalGain": (1.0, 4.0, 1.0),
            "ColourGains": (0.0, 32.0, None),
            "Sharpness": (0.0, 16.0, 1.0),
        }
    )
    snapshot = store.snapshot()
    by_key = {control["key"]: control for control in snapshot["controls"]}
    assert list(by_key) == ["analogue", "digital", "red", "blue"]
    assert by_key["analogue"]["value"] == 16.0
    assert by_key["red"]["value"] == 1.5
    assert by_key["blue"]["value"] == 2.0
    assert by_key["analogue"]["min"] == 1.0
    assert by_key["analogue"]["max"] == 16.0

    store.update(False, {"analogue": 2.5, "red": 1.2})
    updated = store.snapshot()
    assert updated["auto_gain"] is False
    assert updated["values"]["analogue"] == 2.5
    assert updated["values"]["red"] == 1.2
    assert updated["values"]["blue"] == 2.0
    updated_by_key = {control["key"]: control for control in updated["controls"]}
    assert updated_by_key["analogue"]["value"] == 2.5
    assert updated_by_key["red"]["value"] == 1.2

    with pytest.raises(ValueError):
        store.update(False, {"analogue": 99.0})
    with pytest.raises(ValueError):
        store.update(False, {"unknown": 1.0})
    with pytest.raises(ValueError):
        store.update("yes", {})
