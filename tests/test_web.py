import json
from pathlib import Path

from starlette.testclient import TestClient

from noticer.app import create_app
from noticer.capture import CameraStore, FrameStore, GainStore, ModeStore, StatusStore
from noticer.catalog import ClipCatalog, thumbnail_path_for
from noticer.config import CameraConfig, Config, RecordingConfig, ServerConfig
from noticer.events import EventBus


def fake_thumbnailer(video: Path, thumbnail: Path) -> bool:
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    thumbnail.write_bytes(b"\xff\xd8\xff\xd9")
    return True


def fake_duration(path: Path) -> float:
    return 42.0


def build_app(
    tmp_path,
    clip_specs,
    *,
    capture=None,
    config_path=None,
    modes=None,
    camera=None,
):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    for stem, content in clip_specs:
        (clips_dir / f"{stem}.mp4").write_bytes(content)
    catalog = ClipCatalog(
        clips_dir,
        10**9,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    config = Config(
        server=ServerConfig(),
        camera=camera or CameraConfig(),
        recording=RecordingConfig(),
        history_max_size=10**9,
        clips_dir=clips_dir,
    )
    bus = EventBus()
    frames = FrameStore()
    status = StatusStore(bus)
    app = create_app(
        config,
        catalog,
        frames,
        status,
        bus,
        capture,
        config_path=config_path,
        modes=modes,
    )
    return app, catalog, frames, status


CLIPS = [
    ("20260101-120000", b"older clip bytes"),
    ("20260102-120000", b"newer clip bytes"),
]


def test_live_page_shows_video_and_recent_clips(tmp_path):
    app, _catalog, _frames, _status = build_app(tmp_path, CLIPS)
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'id="live-video"' in response.text
        assert 'src="/stream"' in response.text
        assert 'id="live-timestamp"' in response.text
        assert 'id="settings-toggle"' in response.text
        assert 'id="settings-dialog"' in response.text
        assert 'id="camera-source"' in response.text
        assert 'id="camera-mode"' in response.text
        assert 'id="camera-auto-gain"' in response.text
        assert 'id="gain-controls"' in response.text
        assert 'id="record-toggle"' in response.text
        assert 'id="snapshot-button"' in response.text
        assert 'href="/clips"' in response.text
        assert "0:42" in response.text
        assert response.text.index("20260102-120000") < response.text.index("20260101-120000")
        assert "pane-open" not in response.text
        opened = client.get("/?clips=1")
        assert "pane-open" in opened.text


def test_live_page_shows_camera_selection_for_v4l2_camera(tmp_path):
    app, _catalog, _frames, _status = build_app(
        tmp_path,
        CLIPS,
        camera=CameraConfig(backend="v4l2"),
    )
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'id="live-video"' in response.text
        assert 'id="settings-toggle"' in response.text
        assert 'id="settings-dialog"' in response.text
        assert 'id="camera-source"' in response.text


def test_clips_page_and_clip_page(tmp_path):
    app, _catalog, _frames, status = build_app(tmp_path, CLIPS)
    status.set(ok=True, error=None, recording=False)
    with TestClient(app) as client:
        page = client.get("/clips")
        assert page.status_code == 200
        assert page.text.index("20260102-120000") < page.text.index("20260101-120000")
        assert 'id="clip-count">2<' in page.text
        assert "0:42" in page.text

        clip = client.get("/clips/20260102-120000")
        assert clip.status_code == 200
        assert "<video controls" in clip.text
        assert 'poster="/clips/20260102-120000/thumb"' in clip.text
        assert 'src="/clips/20260102-120000/video"' in clip.text
        assert "data-clip-start=" in clip.text
        assert 'id="clip-timestamp"' in clip.text
        assert '/clips/20260102-120000/download' in clip.text
        assert "Download" in clip.text

        missing = client.get("/clips/20200101-000000")
        assert missing.status_code == 404
        assert "Clip unavailable" in missing.text
        assert client.get("/clips/not-a-clip").status_code == 404


def test_media_routes_and_range(tmp_path):
    app, _catalog, _frames, _status = build_app(tmp_path, CLIPS)
    with TestClient(app) as client:
        thumb = client.get("/clips/20260102-120000/thumb")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"] == "image/jpeg"

        video = client.get("/clips/20260102-120000/video")
        assert video.status_code == 200
        assert video.content == b"newer clip bytes"

        partial = client.get(
            "/clips/20260102-120000/video",
            headers={"Range": "bytes=0-4"},
        )
        assert partial.status_code == 206
        assert partial.content == b"newer"
        assert partial.headers["content-range"] == "bytes 0-4/16"

        download = client.get("/clips/20260102-120000/download")
        assert download.status_code == 200
        disposition = download.headers["content-disposition"]
        assert disposition.startswith("attachment")
        assert "20260102-120000.mp4" in disposition

        assert client.get("/clips/nope/thumb").status_code == 404
        assert client.get("/clips/20200101-000000/video").status_code == 404


def test_snapshot_and_status(tmp_path):
    app, _catalog, frames, status = build_app(tmp_path, CLIPS)
    with TestClient(app) as client:
        assert client.get("/snapshot").status_code == 503
        status.set(ok=True, error=None, recording=True)
        frames.set(b"\xff\xd8fakejpeg")
        snapshot = client.get("/snapshot")
        assert snapshot.status_code == 200
        assert snapshot.content == b"\xff\xd8fakejpeg"
        assert snapshot.headers["content-type"] == "image/jpeg"
        payload = client.get("/status").json()
        assert payload == {"ok": True, "error": None, "recording": True}


def test_live_frame_endpoint_reports_latest_frame_timestamp(tmp_path):
    app, _catalog, frames, _status = build_app(tmp_path, CLIPS)
    with TestClient(app) as client:
        initial = client.get("/api/live-frame").json()
        assert initial == {"sequence": 0, "timestamp": None}

        frames.set(b"\xff\xd8fakejpeg", 1234.5)
        latest = client.get("/api/live-frame").json()
        assert latest == {"sequence": 1, "timestamp": 1234.5}

        frames.clear()
        cleared = client.get("/api/live-frame").json()
        assert cleared == {"sequence": 2, "timestamp": None}


def test_events_snapshot(tmp_path):
    app, _catalog, _frames, status = build_app(tmp_path, CLIPS)
    status.set(ok=True, error=None, recording=False)
    with TestClient(app) as client:
        with client.stream("GET", "/events?view=recent") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            for line in response.iter_lines():
                if line.startswith("data: "):
                    payload = json.loads(line[len("data: "):])
                    assert payload["count"] == 2
                    assert "20260102-120000" in payload["html"]
                    assert payload["status"]["ok"] is True
                    assert isinstance(payload["server_time"], float)
                    break
            else:
                raise AssertionError("no SSE snapshot received")


class FakeCapture:
    def __init__(self, modes, gains=None):
        self.modes = modes
        self.gains = gains or GainStore(CameraConfig())
        self.cameras = CameraStore(CameraConfig())
        self.selected = []
        self.selected_cameras = []
        self.gain_applications = 0
        self.recording_requests = []

    def start(self):
        pass

    def stop(self):
        pass

    def select_mode(self, mode_id):
        self.selected.append(mode_id)
        if mode_id != "auto" and not self.modes.has_mode(mode_id):
            return False
        self.modes.set_requested(mode_id)
        return True

    def select_camera(self, backend, device):
        if backend not in ("picamera", "v4l2"):
            return False
        self.selected_cameras.append((backend, device))
        self.cameras.set(backend, device)
        return True

    def apply_gains(self):
        self.gain_applications += 1

    def start_recording(self):
        self.recording_requests.append(True)

    def stop_recording(self):
        self.recording_requests.append(False)


def test_camera_modes_api_lists_and_selects_modes(tmp_path):
    modes = ModeStore()
    modes.set_modes(
        [
            {
                "id": "1920x1080@10",
                "label": "1920×1080 · 30 fps · 10-bit · full FOV",
                "width": 1920,
                "height": 1080,
                "bit_depth": 10,
                "fps": 30.0,
                "full_fov": True,
            },
            {
                "id": "1640x1232@12",
                "label": "1640×1232 · 20 fps · 12-bit · cropped FOV",
                "width": 1640,
                "height": 1232,
                "bit_depth": 12,
                "fps": 20.0,
                "full_fov": False,
            },
        ]
    )
    modes.set_current("1920x1080@10")
    capture = FakeCapture(modes)
    config_path = tmp_path / "config.toml"
    config_path.write_text('[camera]\nwidth = 1280\nmode = "auto"\n')
    app, _catalog, _frames, _status = build_app(
        tmp_path,
        CLIPS,
        capture=capture,
        config_path=config_path,
    )
    with TestClient(app) as client:
        listing = client.get("/api/camera-modes")
        assert listing.status_code == 200
        payload = listing.json()
        assert payload["current"] == "1920x1080@10"
        assert payload["requested"] == "auto"
        assert [mode["id"] for mode in payload["modes"]] == [
            "1920x1080@10",
            "1640x1232@12",
        ]

        bad = client.post("/api/camera-mode", json={"mode": "1920x1080"})
        assert bad.status_code == 400
        unknown = client.post("/api/camera-mode", json={"mode": "640x480@8"})
        assert unknown.status_code == 404

        applied = client.post(
            "/api/camera-mode",
            json={"mode": "1640x1232@12"},
        )
        assert applied.status_code == 200
        assert applied.json()["requested"] == "1640x1232@12"
        assert capture.selected == ["1640x1232@12"]
        assert 'mode = "1640x1232@12"' in config_path.read_text()


def test_cameras_api_lists_and_selects_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "noticer.app.list_uvc_devices",
        lambda: [{"device": "/dev/video8", "name": "UVC Camera (046d:0823)"}],
    )
    capture = FakeCapture(ModeStore())
    config_path = tmp_path / "config.toml"
    config_path.write_text('[camera]\nwidth = 1280\n')
    app, _catalog, _frames, _status = build_app(
        tmp_path,
        CLIPS,
        capture=capture,
        config_path=config_path,
    )
    with TestClient(app) as client:
        listing = client.get("/api/cameras")
        assert listing.status_code == 200
        payload = listing.json()
        assert payload["backend"] == "picamera"
        assert payload["device"] == "auto"
        assert [(camera["backend"], camera["device"]) for camera in payload["cameras"]] == [
            ("picamera", "auto"),
            ("v4l2", "/dev/video8"),
        ]
        assert "UVC Camera (046d:0823)" in payload["cameras"][1]["label"]

        bad = client.post(
            "/api/camera",
            json={"backend": "usb", "device": "/dev/video8"},
        )
        assert bad.status_code == 400
        bad_device = client.post(
            "/api/camera",
            json={"backend": "v4l2", "device": ""},
        )
        assert bad_device.status_code == 400

        applied = client.post(
            "/api/camera",
            json={"backend": "v4l2", "device": "/dev/video8"},
        )
        assert applied.status_code == 200
        body = applied.json()
        assert body["backend"] == "v4l2"
        assert body["device"] == "/dev/video8"
        assert capture.selected_cameras == [("v4l2", "/dev/video8")]
        text = config_path.read_text()
        assert 'backend = "v4l2"' in text
        assert 'device = "/dev/video8"' in text


def test_camera_gains_api_updates_manual_controls(tmp_path):
    gains = GainStore(CameraConfig())
    gains.set_controls(
        {
            "AnalogueGain": (1.0, 16.0, 1.0),
            "ColourGains": (0.0, 32.0, None),
        }
    )
    capture = FakeCapture(ModeStore(), gains=gains)
    config_path = tmp_path / "config.toml"
    config_path.write_text('[camera]\nwidth = 1280\nmode = "auto"\n')
    app, _catalog, _frames, _status = build_app(
        tmp_path,
        CLIPS,
        capture=capture,
        config_path=config_path,
    )
    with TestClient(app) as client:
        listing = client.get("/api/camera-gains")
        assert listing.status_code == 200
        payload = listing.json()
        assert payload["auto_gain"] is True
        assert [control["key"] for control in payload["controls"]] == [
            "analogue",
            "red",
            "blue",
        ]

        bad = client.post(
            "/api/camera-gain",
            json={"auto_gain": False, "values": {"analogue": 99}},
        )
        assert bad.status_code == 400
        bad_type = client.post(
            "/api/camera-gain",
            json={"auto_gain": "no", "values": {}},
        )
        assert bad_type.status_code == 400

        applied = client.post(
            "/api/camera-gain",
            json={
                "auto_gain": False,
                "values": {"analogue": 2.5, "red": 1.2, "blue": 0.8},
            },
        )
        assert applied.status_code == 200
        body = applied.json()
        assert body["auto_gain"] is False
        assert body["values"]["analogue"] == 2.5
        assert body["values"]["red"] == 1.2
        assert body["values"]["blue"] == 0.8
        assert capture.gain_applications == 1
        text = config_path.read_text()
        assert "auto_gain = false" in text
        assert "analogue_gain = 2.5" in text
        assert "red_gain = 1.2" in text


def test_record_control_api(tmp_path):
    capture = FakeCapture(ModeStore())
    app, _catalog, _frames, status = build_app(tmp_path, CLIPS, capture=capture)
    with TestClient(app) as client:
        bad = client.post("/api/record", json={"recording": "yes"})
        assert bad.status_code == 400

        started = client.post("/api/record", json={"recording": True})
        assert started.status_code == 200
        assert capture.recording_requests[-1] is True

        stopped = client.post("/api/record", json={"recording": False})
        assert stopped.status_code == 200
        assert capture.recording_requests[-1] is False
