"""Auto-Watch visual change detection with typewriter-animation stability debounce."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from PIL import Image, ImageChops, ImageOps


_THUMB_SIZE = (64, 32)
_WS_RE = re.compile(r"\s+")


def make_thumbnail(image: Image.Image) -> Image.Image:
    """Create a tiny grayscale thumbnail for ~1ms frame difference checks."""
    return ImageOps.grayscale(image).resize(_THUMB_SIZE, Image.Resampling.BILINEAR)


def mean_pixel_diff(img_a: Image.Image, img_b: Image.Image) -> float:
    """Compute mean absolute grayscale difference in [0.0, 255.0]."""
    diff = ImageChops.difference(img_a, img_b)
    hist = diff.histogram()
    total = sum(hist)
    if total == 0:
        return 0.0
    return sum(i * h for i, h in enumerate(hist)) / total


def is_similar_ocr_text(prev_text: str, new_text: str, *, threshold: float = 0.94) -> bool:
    """Return True when two OCR strings are practically identical (ignoring minor cursor/sparkle jitter)."""
    a = _WS_RE.sub(" ", (prev_text or "").strip()).lower()
    b = _WS_RE.sub(" ", (new_text or "").strip()).lower()
    if not a or not b:
        return a == b
    if a == b:
        return True
    # Short strings (e.g. "Yes" vs "No") require exact match
    if min(len(a), len(b)) < 12:
        return False
    return SequenceMatcher(None, a, b).ratio() >= threshold


class ZoneChangeDetector:
    """Detects when game dialogue in the reading zone changes AND finishes animating."""

    def __init__(self, *, sensitivity: float = 2.5) -> None:
        self.sensitivity = max(0.3, float(sensitivity))
        self._last_processed: Image.Image | None = None
        self._prev_poll: Image.Image | None = None
        self._last_ocr_text: str = ""

    def reset(self) -> None:
        self._last_processed = None
        self._prev_poll = None
        self._last_ocr_text = ""

    def mark_ocr_seen(self, image: Image.Image | None, ocr_text: str) -> None:
        """Record a manually or automatically translated frame so Auto-Watch won't re-translate it."""
        if image is not None:
            thumb = make_thumbnail(image)
            self._last_processed = thumb
            self._prev_poll = thumb
        self._last_ocr_text = ocr_text or ""

    def should_run_ocr(self, image: Image.Image) -> bool:
        """Return True when the zone visually changed from the last processed frame AND stabilized."""
        thumb = make_thumbnail(image)

        # First frame observed since Auto-Watch started
        if self._last_processed is None:
            if self._prev_poll is None:
                self._prev_poll = thumb
                return True
            self._prev_poll = thumb
            self._last_processed = thumb
            return True

        diff_from_last = mean_pixel_diff(thumb, self._last_processed)
        if diff_from_last < self.sensitivity:
            self._prev_poll = thumb
            return False

        # Frame differs from last translated frame; check if typewriter animation has settled
        if self._prev_poll is None:
            self._prev_poll = thumb
            return False

        diff_from_prev = mean_pixel_diff(thumb, self._prev_poll)
        self._prev_poll = thumb

        if diff_from_prev >= self.sensitivity:
            # Still animating / scrolling — wait for next poll to settle
            return False

        # Stabilized on a new visual state!
        self._last_processed = thumb
        return True

    def is_new_ocr_text(self, ocr_text: str) -> bool:
        """Check whether OCR text genuinely changed from the last translated text."""
        if not ocr_text.strip():
            return False
        if is_similar_ocr_text(self._last_ocr_text, ocr_text):
            return False
        self._last_ocr_text = ocr_text
        return True
