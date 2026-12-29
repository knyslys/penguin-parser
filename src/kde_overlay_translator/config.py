"""Persistent configuration, per-game profiles, glossary, and Auto-Watch settings."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


_XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
CONFIG_DIR = _XDG_CONFIG_HOME / "penguin-parser"
CONFIG_PATH = CONFIG_DIR / "config.json"
LEGACY_CONFIG_PATH = _XDG_CONFIG_HOME / "kde-overlay-translator" / "config.json"


@dataclass
class CaptureZone:
    """Logical rectangle selected by the player on a specific screen."""

    x: int
    y: int
    width: int
    height: int
    screen_name: str = ""
    screen_x: int = 0
    screen_y: int = 0
    screen_width: int = 1920
    screen_height: int = 1080
    device_pixel_ratio: float = 1.0

    def is_valid(self) -> bool:
        return self.width >= 8 and self.height >= 8

    def normalized_in_screen(self) -> tuple[float, float, float, float]:
        """Return (rx, ry, rw, rh) in [0, 1] relative to the selected screen."""
        sw = max(1, self.screen_width)
        sh = max(1, self.screen_height)
        rx = max(0.0, min(1.0, (self.x - self.screen_x) / sw))
        ry = max(0.0, min(1.0, (self.y - self.screen_y) / sh))
        rw = max(0.001, min(1.0 - rx, self.width / sw))
        rh = max(0.001, min(1.0 - ry, self.height / sh))
        return (rx, ry, rw, rh)

    @classmethod
    def from_dict(cls, data: Any) -> CaptureZone | None:
        if not isinstance(data, dict):
            return None
        z_fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in z_fields})


@dataclass
class GameProfile:
    """Per-game settings: languages, OCR tuning, reading zone, context hint, and glossary."""

    name: str = "Default"
    source_language: str = "Auto-detect"
    target_language: str = "English"
    ocr_lang: str = "eng"
    ocr_psm: int = 6
    ocr_preprocess: str = "auto"
    ocr_scale: float = 2.5
    game_context_hint: str = ""
    glossary: str = ""  # One entry per line, e.g. "ルフィ = Luffy"
    zone: CaptureZone | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], fallback_name: str = "Default") -> GameProfile:
        p_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in p_fields}
        filtered.setdefault("name", fallback_name)
        filtered["zone"] = CaptureZone.from_dict(filtered.get("zone"))
        return cls(**filtered)


@dataclass
class AppConfig:
    """User configuration persisted as JSON."""

    config_version: int = 3

    # Active per-game profile
    active_profile: str = "Default"
    profiles: dict[str, GameProfile] = field(default_factory=dict)

    # Screen capture
    capture_backend: str = "pipewire"  # "pipewire" | "spectacle"
    screencast_restore_token: str = ""
    zone: CaptureZone | None = None

    # Auto-Watch (continuous hands-free translation)
    auto_watch_interval_ms: int = 700
    auto_watch_sensitivity: float = 2.5  # Mean grayscale delta (0-255 scale) to count as a visual change

    # OCR (Tesseract)
    tesseract_binary: str = "tesseract"
    ocr_lang: str = "eng"
    ocr_psm: int = 6
    ocr_preprocess: str = "auto"  # "auto" | "light_on_dark" | "dark_on_light" | "high_contrast" | "raw"
    ocr_scale: float = 2.5

    # Translation settings
    source_language: str = "Auto-detect"
    target_language: str = "English"
    game_context_hint: str = ""
    glossary: str = ""
    context_history_size: int = 5

    # Active LLM provider:
    # - "antigravity_subscription"
    # - "chatgpt_subscription"
    # - "chatgpt_api"
    provider: str = "antigravity_subscription"

    # Antigravity (Subscription via `agy` CLI)
    agy_binary: str = ""
    agy_model: str = ""  # empty = CLI default; e.g. "Gemini Helium"
    agy_effort: str = "low"  # "none" | "low" | "medium" | "high"
    agy_timeout_sec: int = 60

    # ChatGPT (Subscription via OpenAI Codex CLI)
    codex_binary: str = ""
    codex_model: str = ""  # empty = Codex CLI default
    codex_timeout_sec: int = 60

    # ChatGPT (OpenAI API)
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_timeout_sec: int = 30

    # Overlay presentation
    overlay_position: str = "below_zone"  # "below_zone" | "above_zone" | "bottom_center" | "top_center"
    overlay_font_size: int = 16
    overlay_opacity: float = 0.88
    overlay_max_width: int = 760
    overlay_max_height: int = 420
    overlay_auto_fit_font: bool = True
    overlay_click_through: bool = False
    overlay_auto_hide_sec: int = 0  # 0 = stay visible until toggled or replaced
    overlay_show_ocr_text: bool = True

    # Global shortcuts (preferred triggers for XDG GlobalShortcuts portal)
    shortcut_read_zone: str = "CTRL+ALT+t"
    shortcut_select_zone: str = "CTRL+ALT+s"
    shortcut_toggle_overlay: str = "CTRL+ALT+h"
    shortcut_toggle_watch: str = "CTRL+ALT+w"
    shortcut_toggle_ocr_text: str = "CTRL+ALT+o"

    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.active_profile.strip():
            self.active_profile = "Default"
        if not self.profiles:
            self.profiles[self.active_profile] = self.export_current_as_profile(self.active_profile)
        elif self.active_profile not in self.profiles:
            self.active_profile = next(iter(self.profiles))

    def export_current_as_profile(self, name: str) -> GameProfile:
        return GameProfile(
            name=name,
            source_language=self.source_language,
            target_language=self.target_language,
            ocr_lang=self.ocr_lang,
            ocr_psm=self.ocr_psm,
            ocr_preprocess=self.ocr_preprocess,
            ocr_scale=self.ocr_scale,
            game_context_hint=self.game_context_hint,
            glossary=self.glossary,
            zone=CaptureZone.from_dict(asdict(self.zone)) if self.zone is not None else None,
        )

    def sync_active_profile(self) -> None:
        """Persist current top-level game settings into the active GameProfile."""
        name = self.active_profile.strip() or "Default"
        self.active_profile = name
        self.profiles[name] = self.export_current_as_profile(name)

    def apply_profile(self, name: str) -> bool:
        """Switch active_profile and copy its settings into top-level fields."""
        profile = self.profiles.get(name)
        if profile is None:
            return False
        self.active_profile = name
        self.source_language = profile.source_language
        self.target_language = profile.target_language
        self.ocr_lang = profile.ocr_lang
        self.ocr_psm = profile.ocr_psm
        self.ocr_preprocess = profile.ocr_preprocess
        self.ocr_scale = profile.ocr_scale
        self.game_context_hint = profile.game_context_hint
        self.glossary = profile.glossary
        self.zone = CaptureZone.from_dict(asdict(profile.zone)) if profile.zone is not None else None
        return True

    def to_dict(self) -> dict[str, Any]:
        self.sync_active_profile()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        valid_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        filtered["zone"] = CaptureZone.from_dict(filtered.get("zone"))

        raw_profiles = filtered.get("profiles")
        parsed_profiles: dict[str, GameProfile] = {}
        if isinstance(raw_profiles, dict):
            for pname, pval in raw_profiles.items():
                if isinstance(pval, dict):
                    parsed_profiles[str(pname)] = GameProfile.from_dict(pval, fallback_name=str(pname))
        filtered["profiles"] = parsed_profiles

        cfg = cls(**filtered)
        # Repair v1 configs whose spinbox defaults were accidentally clobbered during UI init
        if int(data.get("config_version", 1)) < 2:
            if cfg.agy_timeout_sec <= 5:
                cfg.agy_timeout_sec = 60
            if cfg.codex_timeout_sec <= 5:
                cfg.codex_timeout_sec = 60
            if cfg.openai_timeout_sec <= 5:
                cfg.openai_timeout_sec = 30
            if cfg.overlay_font_size == 10 and cfg.overlay_max_width == 300 and cfg.ocr_scale <= 1.01:
                cfg.ocr_scale = 2.5
                cfg.overlay_font_size = 16
                cfg.overlay_opacity = 0.88
                cfg.overlay_max_width = 760
                cfg.overlay_show_ocr_text = True
        cfg.config_version = 3
        # Ensure active profile exists and matches current settings
        if cfg.active_profile not in cfg.profiles:
            cfg.profiles[cfg.active_profile] = cfg.export_current_as_profile(cfg.active_profile)
        return cfg


def load_config(path: Path | None = None) -> AppConfig:
    target = path or CONFIG_PATH
    # Seamlessly migrate settings from earlier "kde-overlay-translator" config path if present
    if path is None and not target.exists() and LEGACY_CONFIG_PATH.exists():
        target = LEGACY_CONFIG_PATH
    if not target.exists():
        return AppConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return AppConfig.from_dict(raw)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return AppConfig()


def save_config(cfg: AppConfig, path: Path | None = None) -> Path:
    target = path or CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)  # Protects optional API keys & restore tokens
    tmp.replace(target)
    return target
