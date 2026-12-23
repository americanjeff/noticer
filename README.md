# noticer

`noticer` is a small camera web application for a Raspberry Pi. It shows a
live MJPEG view, records motion-triggered H.264 clips, and keeps clip history
under a configurable size limit.

## Features

- Live view with an optional recent-clips pane.
- Settings dialog from the live view with a camera selector for the Raspberry
  Pi camera and detected USB/V4L2 cameras. For the Pi camera it also offers a
  sensor mode selector and auto-gain or manual gain sliders.
- Adaptive motion detection using a running-average background, spatial
  smoothing, connected-area filtering, brightness-shift compensation, and
  scene-change reset to reduce false triggers from snow, rain, wind, and
  changing light.
- Live and playback timestamp overlays computed client-side, so no text is
  burned into the video stream or recording.
- New clips store their start time in the MP4 `creation_time` metadata
  (UTC, matching the first frame's timestamp in the filename).
- Full clip browser with thumbnails, newest first.
- Clip thumbnails show both the start timestamp and clip duration.
- Live page controls for manual recording/stopping and for downloading a
  timestamped snapshot of the current frame.
- Clip playback with the browser's native video controls and a download button.
- A new clip appears in open pages without a browser refresh (SSE).
- Oldest clips and thumbnails are deleted when the history exceeds its size
  limit.
- Configuration is generated on first start and read at startup. The camera
  and camera mode selected in the settings dialog take effect immediately and are saved
  back to `[camera] mode`.

## Project layout

```text
src/noticer/
  __main__.py      entry point and uvicorn launch
  app.py           Starlette routes, SSE, templates
  config.py        config schema, validation, default file generation
  catalog.py       clip index and retention
  capture.py       picamera2 capture, ffmpeg recording
  camera.py        V4L2 USB camera capture through ffmpeg
  motion.py        adaptive motion detection and tunables
  events.py        in-process event bus
  media.py         thumbnail and duration helpers
  templates/       Jinja2 pages and clip fragments
  static/          CSS and small vanilla JS (pane toggle, EventSource)
deploy/noticer.service
packaging/         Debian package build and maintainer scripts
install.sh         release install/update script
tests/
```

## Development

```bash
uv sync
uv run pytest
```

The test suite does not need a camera. Running the service itself requires the
Raspberry Pi camera stack or a V4L2 USB camera.

## Runtime dependencies

On Raspberry Pi OS:

- `python3-picamera2`, `python3-numpy`, `python3-pil`, `python3-simplejpeg`
  (the last one is used when present, with a Pillow fallback)
- `ffmpeg` (including `ffprobe`)
- For USB cameras, ffmpeg's V4L2 input support and permission to read the
  camera's `/dev/video*` node (the service user is in the `video` group)
- Python packages from `pyproject.toml` (`starlette`, `uvicorn`, `jinja2`)

## Configuration

The default config path is `/etc/noticer/config.toml`, overridable with
`--config PATH` or `NOTICER_CONFIG`. If the file does not exist, the service
writes a complete default file on startup. Existing files are never
overwritten; unknown keys are rejected, while missing keys use defaults.
Changes take effect on restart, except the camera, camera mode, and gain
settings selected in the settings dialog, which take effect immediately and
are saved to the file.

The `[server]` table controls the listening address and port:

```toml
[server]
host = "0.0.0.0"
port = 8000
```

`host = "0.0.0.0"` accepts connections from any network interface. Set
`host = "127.0.0.1"` to accept connections only from the Pi itself, or use a
specific interface address if desired. Changing `[server]` requires a service
restart:

```bash
sudo systemctl restart noticer
```

The generated file documents every setting. The history limit defaults to
`20GiB`:

```toml
[history]
max_size = "20GiB"
```

The limit covers finalized clip mp4 files plus their thumbnails. In-progress
recordings are not counted. After each clip is finalized, and at startup, the
oldest clips are deleted until the total fits. Sizes accept byte counts or
strings such as `500MB`, `2GB`, `512MiB`, or `20GiB`.

The camera mode defaults to `auto`, meaning picamera2 picks a sensor mode for
the configured output size. The settings button in the live view lists the
camera's available sensor modes (size, framerate, bit depth, and field of
view) and changes the active mode without a service restart. The mode selector
is shown only when the Pi camera is selected. Selecting a mode also saves its
id (for example `1640x1232@12`) to `[camera] mode`:

```toml
[camera]
mode = "auto"
```

Set `[camera] backend = "v4l2"` to use a USB/UVC camera such as a Logitech
webcam instead of the Raspberry Pi camera stack:

```toml
[camera]
backend = "v4l2"
device = "auto"
```

The V4L2 backend captures MJPEG through ffmpeg at the configured `width`,
`height`, and `fps`. `device = "auto"` selects the first UVC capture node
found under `/sys/class/video4linux`; set an explicit node such as
`"/dev/video8"` when multiple cameras are attached. Live view, snapshots,
motion detection, and clip recording work with either backend.

The camera selector in the settings dialog lists the Raspberry Pi camera and
every detected UVC capture device. Changing the selection saves `[camera]
backend` and `[camera] device` and restarts capture immediately without a
service restart. Sensor mode selection and gain controls remain picamera2-only
and are hidden while a V4L2 camera is selected; `[camera] mode` is ignored by
the V4L2 backend and is kept for when the Pi camera is selected again.

Gain is automatic by default. On the Pi camera, unchecking **Auto gain** in the settings dialog
reveals sliders for the camera's available gain controls (analogue gain,
digital gain when available, and red/blue gains). Manual mode disables
automatic gain and white balance while leaving automatic exposure time in
charge. The selected values are saved to `[camera]`:

```toml
[camera]
auto_gain = true
analogue_gain = 1.0
digital_gain = 1.0
red_gain = 1.0
blue_gain = 1.0
```

Motion detection compares each frame with a slowly updated background image
after reducing the frame to a small grid and lightly blurring it. Uniform
brightness shifts such as clouds passing are removed before thresholding,
small connected regions (snowflakes, rain, small leaves) are discarded, and a
large scene change resets the background instead of triggering a recording.
The main tuning knobs live under `[recording]`:

```toml
[recording]
detect_threshold = 0.5
detect_min_frames = 3
motion_threshold = 30
motion_min_area = 12
motion_background_alpha = 0.02
motion_scene_change = 0.7
```

`motion_threshold` is the luminance change (0–255) needed in a cell,
`motion_min_area` is the minimum connected region size in cells,
`motion_background_alpha` controls how quickly the background adapts, and
`motion_scene_change` is the fraction of the frame that, when changed at once,
is treated as a lighting/scene change rather than motion.

## Installation and updates

On Raspberry Pi OS (Trixie or newer), install or update to the latest release
with:

```bash
curl -fsSL https://raw.githubusercontent.com/americanjeff/noticer/main/install.sh | sudo sh
```

The script downloads the latest `noticer_*_all.deb` from
[GitHub Releases](https://github.com/americanjeff/noticer/releases/latest)
and installs it with apt. Run the same command again to update. To install a
specific version:

```bash
curl -fsSL https://raw.githubusercontent.com/americanjeff/noticer/main/install.sh | sudo sh -s -- 0.1.0
```

The package installs the service, creates the unprivileged `noticer` user,
enables and starts `noticer.service`, and grants access to the `video` and
`render` groups.

Files and runtime account:

- Service user: `noticer` (system account, no login shell, home
  `/var/lib/noticer`).
- Configuration: `/etc/noticer/config.toml`, owned by `noticer` because the
  settings dialog saves changes there. It is generated on first start and
  preserved across updates.
- Clip storage: `/var/lib/noticer/clips`, including thumbnails under
  `/var/lib/noticer/clips/thumbs`.
- Logs: stdout/stderr go to the systemd journal; view them with
  `journalctl -u noticer -f`. No application log file or rotating log
  directory is needed.

## Using noticer

After installation the service starts automatically and serves the web UI on
port `8000`. Open:

- `http://<pi-hostname>.local:8000/` if mDNS is available, or
- `http://<pi-ip-address>:8000/`

The live page shows the camera view, manual record and snapshot controls,
recent clips, and the settings dialog for choosing the camera and adjusting
Pi camera mode/gain settings. Recorded clips are also available at `/clips`.

**Network exposure:** the default configuration uses
`[server] host = "0.0.0.0"` and `port = 8000`, so the app is reachable from
any device that can reach the Pi on the network. There is no authentication:
anyone on the local LAN can view the live feed and clips, download
recordings, and change camera settings. Do not expose port `8000` to the
internet. To restrict access to the Pi itself, set:

```toml
[server]
host = "127.0.0.1"
```

then use an SSH tunnel or a reverse proxy placed in front of noticer, or
restrict access to port `8000` with a firewall.

To build the Debian package locally:

```bash
packaging/build-deb.sh
```

The package is written to `dist/noticer_<version>_all.deb`. Pushing a `vX.Y.Z`
tag runs `.github/workflows/release.yml`, which checks that the tag matches
`pyproject.toml`, runs the tests, builds the package, and attaches it to the
GitHub release.
