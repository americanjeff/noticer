"""HTTP routes and server-rendered templates for noticer."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .camera import list_uvc_devices
from .catalog import STEM_PATTERN, ClipCatalog, ClipInfo
from .capture import CameraStore, GainStore, ModeStore
from .config import (
    BACKEND_PICAMERA,
    BACKEND_V4L2,
    CAMERA_BACKENDS,
    DEVICE_AUTO,
    MODE_AUTO,
    Config,
    ConfigError,
    parse_mode,
    save_camera_source,
    save_camera_gains,
    save_camera_mode,
)
from .events import EventBus
from .media import format_clip_time

PACKAGE_DIR = Path(__file__).parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"

RECENT_LIMIT = 20
STREAM_BOUNDARY = "frameboundary"


def _full_time(value: Any) -> str:
    return f"{value:%Y-%m-%d %H:%M:%S}"


def _iso_time(value: Any) -> str:
    return value.isoformat()


def _epoch(value: Any) -> float:
    return value.timestamp()


def create_app(
    config: Config,
    catalog: ClipCatalog,
    frames: Any,
    status: Any,
    bus: EventBus,
    capture: Any | None = None,
    *,
    config_path: Path | None = None,
    modes: ModeStore | None = None,
    gains: GainStore | None = None,
) -> Starlette:
    mode_store = modes
    if mode_store is None:
        mode_store = getattr(capture, "modes", None)
    if mode_store is None:
        mode_store = ModeStore()
    gain_store = gains
    if gain_store is None:
        gain_store = getattr(capture, "gains", None)
    if gain_store is None:
        gain_store = GainStore(config.camera)
    camera_store = getattr(capture, "cameras", None)
    if camera_store is None:
        camera_store = CameraStore(config.camera)
    config_lock = threading.Lock()
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["clip_time"] = format_clip_time
    templates.env.filters["full_time"] = _full_time
    templates.env.filters["iso_time"] = _iso_time
    templates.env.filters["epoch"] = _epoch

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        bus.attach_loop(asyncio.get_running_loop())
        if capture is not None:
            capture.start()
        try:
            yield
        finally:
            if capture is not None:
                capture.stop()

    def render_clip(view: str, clip: ClipInfo) -> str:
        template_name = (
            "partials/clip_recent.html"
            if view == "recent"
            else "partials/clip_grid.html"
        )
        return templates.env.get_template(template_name).render(clip=clip)

    def sse_message(event_name: str, payload: Any) -> str:
        data = json.dumps(payload, separators=(",", ":"))
        return f"event: {event_name}\ndata: {data}\n\n"

    async def live_page(request: Request) -> Response:
        pane_open = request.query_params.get("clips") == "1"
        context = {
            "request": request,
            "pane_open": pane_open,
            "recent": catalog.list_clips()[:RECENT_LIMIT],
            "status": status.get(),
            "recent_limit": RECENT_LIMIT,
        }
        return templates.TemplateResponse(request, "live.html", context)

    async def clips_page(request: Request) -> Response:
        context = {
            "request": request,
            "clips": catalog.list_clips(),
            "total": catalog.count(),
            "status": status.get(),
        }
        return templates.TemplateResponse(request, "clips.html", context)

    def clip_or_none(stem: str) -> ClipInfo | None:
        if not STEM_PATTERN.fullmatch(stem):
            return None
        return catalog.get(stem)

    async def clip_page(request: Request) -> Response:
        stem = request.path_params["stem"]
        clip = clip_or_none(stem)
        if clip is None:
            return templates.TemplateResponse(
                request,
                "missing.html",
                {"request": request, "stem": stem},
                status_code=404,
            )
        context = {
            "request": request,
            "clip": clip,
            "duration_text": clip.duration_text,
        }
        return templates.TemplateResponse(request, "clip.html", context)

    async def clip_thumbnail(request: Request) -> Response:
        clip = clip_or_none(request.path_params["stem"])
        if clip is None or not clip.thumbnail_path.is_file():
            return Response("not found", status_code=404, media_type="text/plain")
        return FileResponse(
            clip.thumbnail_path,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    async def clip_video(request: Request) -> Response:
        clip = clip_or_none(request.path_params["stem"])
        if clip is None or not clip.path.is_file():
            return Response("not found", status_code=404, media_type="text/plain")
        return FileResponse(clip.path, media_type="video/mp4")

    async def clip_download(request: Request) -> Response:
        clip = clip_or_none(request.path_params["stem"])
        if clip is None or not clip.path.is_file():
            return Response("not found", status_code=404, media_type="text/plain")
        return FileResponse(
            clip.path,
            media_type="video/mp4",
            filename=clip.filename,
            content_disposition_type="attachment",
        )

    async def snapshot(request: Request) -> Response:
        _sequence, jpeg = frames.get()
        if jpeg is None:
            return JSONResponse(
                status.get(),
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        return Response(
            jpeg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    async def status_endpoint(request: Request) -> Response:
        return JSONResponse(status.get(), headers={"Cache-Control": "no-store"})

    async def live_frame(request: Request) -> Response:
        sequence, timestamp = frames.latest()
        return JSONResponse(
            {"sequence": sequence, "timestamp": timestamp},
            headers={"Cache-Control": "no-store"},
        )

    async def record_control(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        recording = payload.get("recording")
        if not isinstance(recording, bool):
            return JSONResponse(
                {"error": "recording must be true or false"},
                status_code=400,
            )
        if capture is None:
            return JSONResponse(
                {"error": "camera is not available"},
                status_code=503,
            )
        if recording:
            capture.start_recording()
        else:
            capture.stop_recording()
        return JSONResponse(status.get(), headers={"Cache-Control": "no-store"})

    async def camera_modes(request: Request) -> Response:
        return JSONResponse(
            mode_store.snapshot(),
            headers={"Cache-Control": "no-store"},
        )

    def cameras_payload() -> dict[str, Any]:
        source = camera_store.snapshot()
        backend = source["backend"]
        device = source["device"]
        options: list[dict[str, str]] = [
            {
                "backend": BACKEND_PICAMERA,
                "device": DEVICE_AUTO,
                "label": "Raspberry Pi camera",
            }
        ]
        for found in list_uvc_devices():
            options.append(
                {
                    "backend": BACKEND_V4L2,
                    "device": found["device"],
                    "label": f"USB camera ({found['name']})",
                }
            )
        matched = any(
            option["backend"] == backend
            and (
                backend == BACKEND_PICAMERA
                or option["device"] == device
                or (backend == BACKEND_V4L2 and device == DEVICE_AUTO)
            )
            for option in options
        )
        if not matched:
            label = (
                "USB camera (auto)"
                if backend == BACKEND_V4L2 and device == DEVICE_AUTO
                else f"USB camera ({device})"
            )
            options.append(
                {"backend": backend, "device": device, "label": label}
            )
        return {
            "cameras": options,
            "backend": backend,
            "device": device,
        }

    async def camera_list(request: Request) -> Response:
        return JSONResponse(
            cameras_payload(),
            headers={"Cache-Control": "no-store"},
        )

    async def set_camera(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        backend = payload.get("backend")
        if not isinstance(backend, str) or backend not in CAMERA_BACKENDS:
            return JSONResponse(
                {"error": "unknown camera backend"},
                status_code=400,
            )
        device = payload.get("device", DEVICE_AUTO)
        if not isinstance(device, str) or not device.strip():
            return JSONResponse(
                {"error": "camera device must be a non-empty string"},
                status_code=400,
            )
        device = DEVICE_AUTO if backend == BACKEND_PICAMERA else device.strip()
        if capture is None:
            return JSONResponse(
                {"error": "camera is not available"},
                status_code=503,
            )
        if config_path is not None:
            def persist_camera() -> None:
                with config_lock:
                    save_camera_source(config_path, backend, device)

            try:
                await asyncio.to_thread(persist_camera)
            except OSError as exc:
                return JSONResponse(
                    {"error": f"could not save settings: {exc}"},
                    status_code=500,
                )
        if not capture.select_camera(backend, device):
            return JSONResponse(
                {"error": "camera is not available"},
                status_code=409,
            )
        return JSONResponse(
            cameras_payload(),
            headers={"Cache-Control": "no-store"},
        )

    async def set_camera_mode(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        try:
            mode = parse_mode(payload.get("mode"))
        except ConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if mode != MODE_AUTO and not mode_store.has_mode(mode):
            return JSONResponse(
                {"error": "unknown camera mode"},
                status_code=404,
            )
        if capture is None:
            return JSONResponse(
                {"error": "camera is not available"},
                status_code=503,
            )
        if config_path is not None:
            def persist_mode() -> None:
                with config_lock:
                    save_camera_mode(config_path, mode)

            try:
                await asyncio.to_thread(persist_mode)
            except OSError as exc:
                return JSONResponse(
                    {"error": f"could not save settings: {exc}"},
                    status_code=500,
                )
        if not capture.select_mode(mode):
            return JSONResponse(
                {"error": "camera mode is not available"},
                status_code=409,
            )
        return JSONResponse(
            mode_store.snapshot(),
            headers={"Cache-Control": "no-store"},
        )

    async def camera_gains(request: Request) -> Response:
        return JSONResponse(
            gain_store.snapshot(),
            headers={"Cache-Control": "no-store"},
        )

    async def set_camera_gain(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        auto_gain = payload.get("auto_gain")
        values = payload.get("values", {})
        if not isinstance(values, dict):
            return JSONResponse(
                {"error": "values must be an object"},
                status_code=400,
            )
        if capture is None:
            return JSONResponse(
                {"error": "camera is not available"},
                status_code=503,
            )
        previous = gain_store.snapshot()
        try:
            gain_store.update(auto_gain, values)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if config_path is not None:
            def persist_gains() -> None:
                with config_lock:
                    save_camera_gains(
                        config_path,
                        auto_gain,
                        gain_store.values(),
                    )

            try:
                await asyncio.to_thread(persist_gains)
            except OSError as exc:
                gain_store.update(
                    previous["auto_gain"],
                    previous["values"],
                )
                return JSONResponse(
                    {"error": f"could not save settings: {exc}"},
                    status_code=500,
                )
        capture.apply_gains()
        return JSONResponse(
            gain_store.snapshot(),
            headers={"Cache-Control": "no-store"},
        )

    async def stream(request: Request) -> Response:
        fps = config.camera.fps

        async def stream_frames() -> AsyncIterator[bytes]:
            last_sequence = -1
            while True:
                sequence, jpeg = frames.get()
                if jpeg is not None and sequence != last_sequence:
                    last_sequence = sequence
                    yield (
                        b"--" + STREAM_BOUNDARY.encode() + b"\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n"
                        + jpeg + b"\r\n"
                    )
                await asyncio.sleep(min(0.05, 0.5 / max(1, fps)))

        return StreamingResponse(
            stream_frames(),
            media_type=f"multipart/x-mixed-replace; boundary={STREAM_BOUNDARY}",
            headers={"Cache-Control": "no-cache"},
        )

    async def events(request: Request) -> Response:
        view = request.query_params.get("view", "recent")
        if view not in ("recent", "grid"):
            view = "recent"
        queue = bus.subscribe()

        async def generate() -> AsyncIterator[str]:
            try:
                clips = catalog.list_clips()
                if view == "recent":
                    clips = clips[:RECENT_LIMIT]
                html = "".join(render_clip(view, clip) for clip in clips)
                yield sse_message(
                    "snapshot",
                    {
                        "html": html,
                        "count": catalog.count(),
                        "status": status.get(),
                        "server_time": time.time(),
                    },
                )
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield sse_message("clock", {"now": time.time()})
                        continue
                    if event.type == "status":
                        yield sse_message("status", event.data)
                    elif event.type == "clip_added":
                        clip: ClipInfo = event.data
                        yield sse_message(
                            "clip_added",
                            {
                                "html": render_clip(view, clip),
                                "stem": clip.stem,
                                "count": catalog.count(),
                            },
                        )
                    elif event.type == "clip_removed":
                        clip = event.data
                        yield sse_message(
                            "clip_removed",
                            {"stem": clip.stem, "count": catalog.count()},
                        )
            finally:
                bus.unsubscribe(queue)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    routes = [
        Route("/", live_page),
        Route("/clips", clips_page),
        Route("/clips/{stem}/thumb", clip_thumbnail),
        Route("/clips/{stem}/video", clip_video),
        Route("/clips/{stem}/download", clip_download),
        Route("/clips/{stem}", clip_page),
        Route("/snapshot", snapshot),
        Route("/status", status_endpoint),
        Route("/api/live-frame", live_frame),
        Route("/api/record", record_control, methods=["POST"]),
        Route("/api/camera-modes", camera_modes),
        Route("/api/cameras", camera_list),
        Route("/api/camera", set_camera, methods=["POST"]),
        Route("/api/camera-mode", set_camera_mode, methods=["POST"]),
        Route("/api/camera-gains", camera_gains),
        Route("/api/camera-gain", set_camera_gain, methods=["POST"]),
        Route("/stream", stream),
        Route("/events", events),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    return app
