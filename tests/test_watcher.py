"""Tests for Auto-Watch visual change detection and OCR deduplication."""

from __future__ import annotations

from PIL import Image, ImageDraw

from kde_overlay_translator.watcher import ZoneChangeDetector, is_similar_ocr_text


def _make_box_image(fill_width: int) -> Image.Image:
    img = Image.new("RGB", (200, 60), color=(15, 20, 30))
    if fill_width > 0:
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 15, 10 + fill_width, 45], fill=(240, 240, 240))
    return img


def test_zone_change_detector_debounces_typewriter_animation() -> None:
    det = ZoneChangeDetector(sensitivity=2.0)

    frame_a = _make_box_image(40)
    # Initial state already seen
    det.mark_ocr_seen(frame_a, "Hello world")
    assert det.should_run_ocr(frame_a) is False

    # Typewriter animation in progress (width changes every poll)
    frame_b1 = _make_box_image(90)
    frame_b2 = _make_box_image(150)
    assert det.should_run_ocr(frame_b1) is False  # changed from A, not yet settled
    assert det.should_run_ocr(frame_b2) is False  # still changing from b1

    # Animation finishes -> identical frame on next poll -> triggers OCR!
    assert det.should_run_ocr(frame_b2) is True
    # Subsequent identical frame does NOT re-trigger
    assert det.should_run_ocr(frame_b2) is False


def test_ocr_text_deduplication() -> None:
    assert is_similar_ocr_text("Welcome to the guild, traveler!", "Welcome to the guild, traveler!.") is True
    assert is_similar_ocr_text("Yes", "No") is False
    assert is_similar_ocr_text("Attack", "Defend") is False

    det = ZoneChangeDetector()
    assert det.is_new_ocr_text("Welcome to the guild, traveler!") is True
    assert det.is_new_ocr_text("Welcome to the guild, traveler! ") is False
    assert det.is_new_ocr_text("Your next quest awaits in the northern forest.") is True
