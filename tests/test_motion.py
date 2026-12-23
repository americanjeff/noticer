import numpy as np

from noticer.motion import AdaptiveMotionDetector


def make_frame(seed=0, height=180, width=320):
    rng = np.random.default_rng(seed)
    frame = np.full((height, width, 3), 70, dtype=np.float32)
    for _ in range(40):
        y = int(rng.integers(0, height - 20))
        x = int(rng.integers(0, width - 30))
        frame[y : y + 20, x : x + 30] = rng.uniform(30, 200, 3)
    return frame


def make_detector(**overrides):
    settings = {
        "threshold": 30,
        "min_area": 12,
        "background_alpha": 0.02,
        "scene_change": 0.7,
    }
    settings.update(overrides)
    return AdaptiveMotionDetector(**settings)


def add_snow(frame, seed, count=120):
    rng = np.random.default_rng(seed)
    result = frame.copy()
    height, width = result.shape[:2]
    for _ in range(count):
        y = int(rng.integers(0, height - 2))
        x = int(rng.integers(0, width - 2))
        size = int(rng.integers(1, 3))
        result[y : y + size, x : x + size] = 255
    return result


def add_object(frame, x, y, width=20, height=55):
    result = frame.copy()
    result[y : y + height, x : x + width] = 220
    return result


def test_first_frame_initializes_background():
    detector = make_detector()
    assert detector.detect(make_frame()) is None


def test_static_frame_has_no_motion():
    detector = make_detector()
    frame = make_frame()
    detector.detect(frame)
    assert detector.detect(frame.copy()) == 0.0


def test_uniform_brightness_change_is_not_motion():
    detector = make_detector()
    frame = make_frame()
    detector.detect(frame)
    brighter = np.clip(frame + 40, 0, 255)
    assert detector.detect(brighter) == 0.0


def test_small_snow_like_specks_are_filtered_out():
    detector = make_detector()
    background = make_frame()
    detector.detect(background)
    scores = []
    for seed in range(20):
        snow = add_snow(background, seed)
        score = detector.detect(snow)
        assert score is not None
        scores.append(score)
    assert max(scores) < 0.5


def test_large_moving_object_is_detected():
    detector = make_detector()
    background = make_frame()
    detector.detect(background)
    score = detector.detect(add_object(background, 100, 60))
    assert score is not None
    assert score >= 0.5


def test_scene_change_resets_background_without_reporting_motion():
    detector = make_detector(scene_change=0.01)
    background = make_frame()
    detector.detect(background)
    rng = np.random.default_rng(7)
    changed_scene = rng.integers(0, 256, background.shape).astype(np.float32)
    assert detector.detect(changed_scene) == 0.0
    assert detector.detect(changed_scene.copy()) == 0.0
