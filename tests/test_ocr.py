"""Tests for OCR preprocessing and Tesseract command execution."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

from PIL import Image, ImageDraw

from kde_overlay_translator.ocr import clean_ocr_text, preprocess_for_ocr, run_ocr


def test_preprocess_auto_inverts_dark_dialogue_box() -> None:
    # Dark game dialogue box with bright white text region
    img = Image.new("RGB", (200, 60), color=(15, 18, 25))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 180, 35], fill=(240, 240, 240))

    processed = preprocess_for_ocr(img, mode="auto", scale=2.0)
    # 200*2 + 32 border, 60*2 + 32 border
    assert processed.size == (432, 152)
    # Corner pixel (inside background area after inversion) should now be light (> 180)
    assert processed.getpixel((20, 20)) > 180


def test_preprocess_high_contrast_binary() -> None:
    img = Image.new("RGB", (100, 40), color=(30, 30, 30))
    draw = ImageDraw.Draw(img)
    draw.rectangle([15, 10, 85, 30], fill=(230, 230, 230))
    processed = preprocess_for_ocr(img, mode="high_contrast", scale=1.5)
    vals = set(processed.getdata())
    assert vals.issubset({0, 255})


def test_clean_ocr_text() -> None:
    raw = "  Hero:   Hello   there!\r\n\r\n\r\n\n  Let's   go. \x0c "
    assert clean_ocr_text(raw) == "Hero: Hello there!\n\nLet's go."


def test_run_ocr_invokes_tesseract() -> None:
    img = Image.new("RGB", (100, 40), color=(255, 255, 255))
    fake_proc = subprocess.CompletedProcess(args=["tesseract"], returncode=0, stdout="Quest Updated!\n", stderr="")

    with patch("kde_overlay_translator.ocr.resolve_tesseract_binary", return_value="/usr/bin/tesseract"):
        with patch("kde_overlay_translator.ocr.subprocess.run", return_value=fake_proc) as mock_run:
            text = run_ocr(img, lang="jpn", psm=7, preprocess_mode="raw", scale=2.0)

    assert text == "Quest Updated!"
    called_cmd = mock_run.call_args.args[0]
    assert called_cmd[0] == "/usr/bin/tesseract"
    assert "-l" in called_cmd and called_cmd[called_cmd.index("-l") + 1] == "jpn"
    assert "--psm" in called_cmd and called_cmd[called_cmd.index("--psm") + 1] == "7"
