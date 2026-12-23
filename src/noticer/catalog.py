"""Clip discovery, size accounting, and oldest-first retention."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .media import format_duration, generate_thumbnail, probe_duration

log = logging.getLogger(__name__)

STEM_FORMAT = "%Y%m%d-%H%M%S"
STEM_PATTERN = re.compile(r"^\d{8}-\d{6}$")
CLIP_FILE_PATTERN = re.compile(r"^\d{8}-\d{6}\.mp4$")


@dataclass(frozen=True)
class ClipInfo:
    stem: str
    path: Path
    thumbnail_path: Path
    size_bytes: int
    thumbnail_size_bytes: int
    timestamp: datetime
    duration_seconds: float | None = None

    @property
    def total_bytes(self) -> int:
        return self.size_bytes + self.thumbnail_size_bytes

    @property
    def filename(self) -> str:
        return self.stem + ".mp4"

    @property
    def duration_text(self) -> str | None:
        if self.duration_seconds is None:
            return None
        return format_duration(self.duration_seconds)


def thumbnail_path_for(clips_dir: Path, stem: str) -> Path:
    return clips_dir / "thumbs" / f"{stem}.jpg"


class ClipCatalog:
    """Thread-safe in-memory index of the clips under one directory."""

    def __init__(
        self,
        clips_dir: Path,
        max_size: int,
        *,
        thumbnailer: Callable[[Path, Path], bool] = generate_thumbnail,
        duration_probe: Callable[[Path], float | None] = probe_duration,
    ) -> None:
        self.clips_dir = Path(clips_dir)
        self.thumbs_dir = self.clips_dir / "thumbs"
        self.max_size = max_size
        self._thumbnailer = thumbnailer
        self._duration_probe = duration_probe
        self._lock = threading.RLock()
        self._clips: dict[str, ClipInfo] = {}
        self._total_bytes = 0
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> None:
        """Scan the clips directory, backfill thumbnails, and enforce the quota."""
        with self._lock:
            for stale in self.clips_dir.glob(".tmp-*.mp4"):
                stale.unlink(missing_ok=True)
            self._clips.clear()
            self._total_bytes = 0
            for path in sorted(self.clips_dir.iterdir()):
                if not path.is_file() or not CLIP_FILE_PATTERN.match(path.name):
                    continue
                stem = path.name[:-4]
                thumbnail = thumbnail_path_for(self.clips_dir, stem)
                if not thumbnail.exists():
                    self._thumbnailer(path, thumbnail)
                info = self._read_info(stem, path, thumbnail)
                if info is None:
                    continue
                self._clips[stem] = info
                self._total_bytes += info.total_bytes
            removed = self._prune_locked()
            for clip in removed:
                log.info("retention removed %s", clip.filename)
            log.info(
                "loaded %d clips (%d bytes) with limit %d bytes",
                len(self._clips),
                self._total_bytes,
                self.max_size,
            )

    def add_clip(self, stem: str) -> tuple[ClipInfo | None, list[ClipInfo]]:
        """Index a finalized clip and prune as needed.

        Returns the clip if it survived retention, plus every clip removed.
        """
        with self._lock:
            path = self.clips_dir / f"{stem}.mp4"
            thumbnail = thumbnail_path_for(self.clips_dir, stem)
            info = self._read_info(stem, path, thumbnail)
            if info is None:
                return None, []
            if stem not in self._clips:
                self._clips[stem] = info
                self._total_bytes += info.total_bytes
            removed = self._prune_locked()
            added = self._clips.get(stem)
            return added, removed

    def get(self, stem: str) -> ClipInfo | None:
        with self._lock:
            return self._clips.get(stem)

    def list_clips(self) -> list[ClipInfo]:
        """All clips, newest first."""
        with self._lock:
            return [self._clips[stem] for stem in sorted(self._clips, reverse=True)]

    def count(self) -> int:
        with self._lock:
            return len(self._clips)

    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def _read_info(self, stem: str, path: Path, thumbnail: Path) -> ClipInfo | None:
        try:
            stat = path.stat()
            thumbnail_stat = thumbnail.stat() if thumbnail.exists() else None
            timestamp = datetime.strptime(stem, STEM_FORMAT)
        except (OSError, ValueError):
            return None
        try:
            duration = self._duration_probe(path)
        except Exception:
            log.exception("could not probe duration of %s", path)
            duration = None
        return ClipInfo(
            stem=stem,
            path=path,
            thumbnail_path=thumbnail,
            size_bytes=stat.st_size,
            thumbnail_size_bytes=thumbnail_stat.st_size if thumbnail_stat else 0,
            timestamp=timestamp,
            duration_seconds=duration,
        )

    def _prune_locked(self) -> list[ClipInfo]:
        removed: list[ClipInfo] = []
        while self._total_bytes > self.max_size and self._clips:
            oldest_stem = min(self._clips)
            clip = self._clips[oldest_stem]
            try:
                clip.path.unlink(missing_ok=True)
                clip.thumbnail_path.unlink(missing_ok=True)
            except OSError:
                log.exception("could not delete old clip %s; stopping retention", clip.filename)
                break
            del self._clips[oldest_stem]
            self._total_bytes -= clip.total_bytes
            removed.append(clip)
        return removed
