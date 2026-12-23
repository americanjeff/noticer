"""Command-line entry point for noticer."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import uvicorn

from .app import create_app
from .capture import CaptureService, FrameStore, StatusStore
from .catalog import ClipCatalog
from .config import CONFIG_ENV, DEFAULT_CONFIG_PATH, ConfigError, load_config
from .events import EventBus

log = logging.getLogger("noticer")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="noticer")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"path to config.toml (default: ${CONFIG_ENV} or {DEFAULT_CONFIG_PATH})",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    config_path = args.config
    if config_path is None:
        config_path = Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG_PATH))
    try:
        config = load_config(config_path)
    except (ConfigError, OSError) as exc:
        print(f"noticer: {exc}", file=sys.stderr)
        return 2

    try:
        config.clips_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"noticer: cannot create clips directory {config.clips_dir}: {exc}", file=sys.stderr)
        return 2

    bus = EventBus()
    frames = FrameStore()
    status = StatusStore(bus)
    catalog = ClipCatalog(config.clips_dir, config.history_max_size)
    catalog.load()
    capture = CaptureService(config, catalog, frames, status, bus)
    app = create_app(
        config,
        catalog,
        frames,
        status,
        bus,
        capture,
        config_path=config_path,
    )
    log.info(
        "starting noticer on %s:%s with clips in %s (limit %s bytes)",
        config.server.host,
        config.server.port,
        config.clips_dir,
        config.history_max_size,
    )
    uvicorn.run(
        app,
        host=config.server.host,
        port=config.server.port,
        log_level="info",
        access_log=False,
        # SSE and MJPEG streams never finish on their own; do not let them
        # block shutdown indefinitely.
        timeout_graceful_shutdown=5,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
