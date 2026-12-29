"""Tesseract OCR runner with Pillow-based game-text preprocessing."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

log = logging.getLogger(__name__)


class OcrError(RuntimeError):
    """Raised when Tesseract fails or is unavailable."""


@dataclass
class OcrStatus:
    available: bool
    binary_path: str
    version: str = ""
    languages: list[str] | None = None
    message: str = ""


def _otsu_threshold(gray_image: Image.Image) -> int:
    """Compute Otsu binarization threshold from a grayscale Pillow histogram."""
    hist = gray_image.histogram()
    total = sum(hist)
    if total == 0:
        return 128

    sum_total = sum(i * h for i, h in enumerate(hist))
    sum_bg = 0.0
    weight_bg = 0
    max_var = -1.0
    threshold = 128

    for t in range(256):
        weight_bg += hist[t]
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break
        sum_bg += t * hist[t]
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_total - sum_bg) / weight_fg
        var_between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if var_between > max_var:
            max_var = var_between
            threshold = t
    return threshold


def _mean_luminance(gray_image: Image.Image) -> float:
    hist = gray_image.histogram()
    total = sum(hist)
    if total == 0:
        return 128.0
    return sum(i * h for i, h in enumerate(hist)) / total


def preprocess_for_ocr(
    image: Image.Image,
    *,
    mode: str = "auto",
    scale: float = 2.5,
) -> Image.Image:
    """Enhance cropped game UI/dialogue images for higher Tesseract accuracy.

    Modes:
    - "auto": Upscale, grayscale, auto-invert if dark background, autocontrast, sharpen, pad.
    - "light_on_dark": Force invert (bright text on dark dialogue boxes).
    - "dark_on_light": Keep polarity (dark text on bright/parchment background).
    - "high_contrast": Auto polarity + Otsu binarization (best for noisy translucent boxes).
    - "raw": Minimal upscale + white border padding only.
    """
    img = image.convert("RGB")
    scale = max(1.0, min(5.0, float(scale)))
    if scale > 1.01:
        new_w = max(1, int(round(img.width * scale)))
        new_h = max(1, int(round(img.height * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    if mode == "raw":
        return ImageOps.expand(img, border=16, fill=(255, 255, 255))

    gray = ImageOps.grayscale(img)

    if mode == "light_on_dark":
        gray = ImageOps.invert(gray)
    elif mode in ("auto", "high_contrast"):
        # Game dialogue boxes usually have bright text on dark backgrounds,
        # while Tesseract performs significantly better on dark text on light backgrounds.
        if _mean_luminance(gray) < 128.0:
            gray = ImageOps.invert(gray)

    gray = ImageOps.autocontrast(gray, cutoff=2)

    if mode == "high_contrast":
        gray = gray.filter(ImageFilter.MedianFilter(size=3))
        thresh = _otsu_threshold(gray)
        gray = gray.point(lambda p: 255 if p > thresh else 0, mode="L")
    else:
        gray = gray.filter(ImageFilter.SHARPEN)

    return ImageOps.expand(gray, border=16, fill=255)


def clean_ocr_text(raw: str) -> str:
    """Normalize Tesseract output without destroying intentional line breaks."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    # Collapse runs of multiple blank lines into a single blank line
    cleaned: list[str] = []
    blank_seen = False
    for line in lines:
        if not line:
            if cleaned and not blank_seen:
                cleaned.append("")
                blank_seen = True
        else:
            cleaned.append(line)
            blank_seen = False
    return "\n".join(cleaned).strip()


def resolve_tesseract_binary(configured: str = "tesseract") -> str | None:
    if configured:
        p = Path(configured).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
    return shutil.which("tesseract")


def check_tesseract(configured: str = "tesseract") -> OcrStatus:
    binary = resolve_tesseract_binary(configured)
    if not binary:
        return OcrStatus(
            available=False,
            binary_path="",
            message=(
                "Tesseract is not installed. On Fedora KDE, install it with:\n"
                "  sudo dnf install tesseract tesseract-langpack-eng\n"
                "(Add extra packs like tesseract-langpack-jpn, tesseract-langpack-rus, etc. as needed.)"
            ),
        )

    version = ""
    langs: list[str] = []
    try:
        v = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=5, check=False)
        first_line = (v.stdout or v.stderr).splitlines()
        version = first_line[0].strip() if first_line else "tesseract"
    except Exception as exc:
        return OcrStatus(available=False, binary_path=binary, message=f"Failed to run tesseract: {exc}")

    try:
        ll = subprocess.run([binary, "--list-langs"], capture_output=True, text=True, timeout=5, check=False)
        if ll.returncode == 0:
            lines = [ln.strip() for ln in ll.stdout.splitlines() if ln.strip()]
            langs = [ln for ln in lines if not ln.lower().startswith("list of available")]
    except Exception:
        pass

    return OcrStatus(
        available=True,
        binary_path=binary,
        version=version,
        languages=langs,
        message=f"Ready ({version})",
    )


def run_ocr(
    image: Image.Image,
    *,
    lang: str = "eng",
    psm: int = 6,
    preprocess_mode: str = "auto",
    scale: float = 2.5,
    binary: str = "tesseract",
    timeout_sec: int = 15,
) -> str:
    """Preprocess an image crop and extract text via Tesseract CLI."""
    exe = resolve_tesseract_binary(binary)
    if not exe:
        raise OcrError(
            "Tesseract binary not found. Install it on Fedora with:\n"
            "sudo dnf install tesseract tesseract-langpack-eng"
        )

    processed = preprocess_for_ocr(image, mode=preprocess_mode, scale=scale)

    with tempfile.NamedTemporaryFile(prefix="kot_ocr_", suffix=".png", delete=True) as tmp:
        processed.save(tmp.name, format="PNG")
        cmd = [
            exe,
            tmp.name,
            "stdout",
            "-l",
            lang.strip() or "eng",
            "--psm",
            str(int(psm)),
        ]
        # Allow users to drop custom .traineddata files into XDG_DATA_HOME/penguin-parser/tessdata
        user_tess = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "penguin-parser" / "tessdata"
        primary_lang = (lang.strip() or "eng").split("+")[0]
        if (user_tess / f"{primary_lang}.traineddata").is_file():
            cmd.extend(["--tessdata-dir", str(user_tess)])
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise OcrError(f"Tesseract timed out after {timeout_sec}s.") from exc
        except OSError as exc:
            raise OcrError(f"Failed to execute Tesseract: {exc}") from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        if "Error opening data file" in err or "Failed loading language" in err:
            raise OcrError(
                f"Tesseract language pack '{lang}' is missing.\n"
                f"Install it on Fedora with: sudo dnf install tesseract-langpack-{lang.split('+')[0]}\n"
                f"Details: {err}"
            )
        raise OcrError(f"Tesseract exited with code {proc.returncode}: {err}")

    return clean_ocr_text(proc.stdout)
