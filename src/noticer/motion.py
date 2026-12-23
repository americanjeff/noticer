"""Motion detection algorithms."""

from __future__ import annotations

from typing import Any

from .config import RecordingConfig


def _connected_component_areas(mask: Any) -> list[int]:
    """Return the pixel area of each 4-connected component in a mask."""
    height, width = mask.shape
    seen = [[False] * width for _ in range(height)]
    areas: list[int] = []
    rows, columns = mask.nonzero()
    for row, column in zip(rows.tolist(), columns.tolist()):
        if seen[row][column]:
            continue
        seen[row][column] = True
        queue = [(row, column)]
        area = 0
        for current_row, current_column in queue:
            area += 1
            neighbors = (
                (current_row - 1, current_column),
                (current_row + 1, current_column),
                (current_row, current_column - 1),
                (current_row, current_column + 1),
            )
            for neighbor_row, neighbor_column in neighbors:
                if (
                    0 <= neighbor_row < height
                    and 0 <= neighbor_column < width
                    and mask[neighbor_row, neighbor_column]
                    and not seen[neighbor_row][neighbor_column]
                ):
                    seen[neighbor_row][neighbor_column] = True
                    queue.append((neighbor_row, neighbor_column))
        areas.append(area)
    return areas


class AdaptiveMotionDetector:
    """Running-average background detector with spatial and lighting filters.

    The frame is averaged into small cells, lightly blurred, and compared with
    an exponentially updated background image. A uniform brightness shift is
    removed before thresholding so cloud/light changes do not look like motion.
    Connected components below ``min_area`` cells are ignored, which removes
    most snowflakes, rain and small leaf movement.
    """

    def __init__(
        self,
        *,
        threshold: int,
        min_area: int,
        background_alpha: float,
        scene_change: float,
        target_height: int = 90,
    ) -> None:
        self.threshold = threshold
        self.min_area = min_area
        self.background_alpha = background_alpha
        self.scene_change = scene_change
        self.target_height = target_height
        self._background: Any = None

    def _prepare(self, frame: Any, np: Any) -> Any:
        height, width = frame.shape[:2]
        block = max(1, int(round(height / self.target_height)))
        usable_height = height - height % block
        usable_width = width - width % block
        if usable_height <= 0 or usable_width <= 0:
            block = 1
            usable_height = height
            usable_width = width
        data = frame[:usable_height, :usable_width].astype(np.float32)
        cells = data.reshape(
            usable_height // block,
            block,
            usable_width // block,
            block,
            3,
        ).mean(axis=(1, 3))
        gray = (
            cells[..., 0] * 0.114
            + cells[..., 1] * 0.587
            + cells[..., 2] * 0.299
        )
        padded = np.pad(gray, 1, mode="edge")
        return (
            padded[:-2, :-2]
            + padded[:-2, 1:-1]
            + padded[:-2, 2:]
            + padded[1:-1, :-2]
            + padded[1:-1, 1:-1]
            + padded[1:-1, 2:]
            + padded[2:, :-2]
            + padded[2:, 1:-1]
            + padded[2:, 2:]
        ) / 9.0

    def detect(self, frame: Any) -> float | None:
        import numpy as np

        gray = self._prepare(frame, np)
        if self._background is None or self._background.shape != gray.shape:
            self._background = gray.copy()
            return None
        delta = gray - self._background
        brightness_shift = float(np.median(delta))
        changed = np.abs(delta - brightness_shift) > self.threshold
        if self.scene_change < 1.0 and changed.mean() > self.scene_change:
            self._background = gray.copy()
            return 0.0
        if not changed.any():
            self._background += self.background_alpha * delta
            return 0.0
        qualified_area = sum(
            area
            for area in _connected_component_areas(changed)
            if area >= self.min_area
        )
        score = 100.0 * qualified_area / changed.size
        learning_rate = self.background_alpha
        if qualified_area:
            learning_rate *= 0.1
        self._background += learning_rate * delta
        return score


def create_motion_detector(config: RecordingConfig) -> AdaptiveMotionDetector:
    return AdaptiveMotionDetector(
        threshold=config.motion_threshold,
        min_area=config.motion_min_area,
        background_alpha=config.motion_background_alpha,
        scene_change=config.motion_scene_change,
    )
