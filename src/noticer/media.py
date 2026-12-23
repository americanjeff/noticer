"""Clip metadata helpers backed by ffmpeg/ffprobe."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path


def generate_thumbnail(video: Path, thumbnail: Path, width: int = 320) -> bool:
    """Extract a JPEG thumbnail from a clip. Returns True on success."""
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    temp = thumbnail.with_name(f".{thumbnail.stem}.tmp.jpg")
    for seek in ("0.5", "0"):
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            seek,
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:-2",
            str(temp),
        ]
        try:
            subprocess.run(
                command,
                check=True,
                timeout=30,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        try:
            if temp.stat().st_size > 0:
                os.replace(temp, thumbnail)
                return True
        except OSError:
            pass
    temp.unlink(missing_ok=True)
    return False


def probe_duration(video: Path) -> float | None:
    """Return the clip duration in seconds, or None if it cannot be read."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video),
    ]
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        duration = float(result.stdout.strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if duration < 0:
        return None
    return duration


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_clip_time(value: datetime, now: datetime | None = None) -> str:
    """Format a clip timestamp for display in the viewer's local time."""
    now = now or datetime.now()
    today = now.date()
    day = value.date()
    clock = f"{value:%H:%M:%S}"
    if day == today:
        return f"Today {clock}"
    if day == today - timedelta(days=1):
        return f"Yesterday {clock}"
    if day.year == today.year:
        return f"{value:%b} {value.day}, {clock}"
    return f"{value:%b} {value.day}, {value.year}, {clock}"
