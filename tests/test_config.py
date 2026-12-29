"""Tests for persistent configuration and CaptureZone coordinate mapping."""

from __future__ import annotations

from pathlib import Path
from PIL import Image

from kde_overlay_translator.capture import DesktopBounds, crop_zone_from_image
from kde_overlay_translator.config import AppConfig, CaptureZone, load_config, save_config


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = AppConfig(
        provider="chatgpt_api",
        openai_model="gpt-4o-mini",
        target_language="Lithuanian",
        ocr_lang="jpn",
        zone=CaptureZone(
            x=200,
            y=700,
            width=800,
            height=200,
            screen_name="DP-1",
            screen_x=0,
            screen_y=0,
            screen_width=1920,
            screen_height=1080,
            device_pixel_ratio=1.25,
        ),
    )
    save_config(cfg, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.provider == "chatgpt_api"
    assert loaded.target_language == "Lithuanian"
    assert loaded.ocr_lang == "jpn"
    assert loaded.zone is not None
    assert loaded.zone.width == 800
    assert loaded.zone.screen_name == "DP-1"


def test_v1_clobbered_config_auto_repairs(tmp_path: Path) -> None:
    import json

    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "provider": "antigravity_subscription",
                "screencast_restore_token": "tok-keep-me",
                "agy_timeout_sec": 5,
                "codex_timeout_sec": 5,
                "openai_timeout_sec": 5,
                "ocr_scale": 1.0,
                "overlay_font_size": 10,
                "overlay_opacity": 0.35,
                "overlay_max_width": 300,
                "overlay_show_ocr_text": False,
            }
        ),
        encoding="utf-8",
    )
    repaired = load_config(cfg_file)
    assert repaired.config_version >= 2
    assert repaired.screencast_restore_token == "tok-keep-me"
    assert repaired.agy_timeout_sec == 60
    assert repaired.ocr_scale == 2.5
    assert repaired.overlay_font_size == 16
    assert repaired.overlay_max_width == 760
    assert repaired.overlay_show_ocr_text is True


def test_per_game_profiles_switch_and_persist(tmp_path: Path) -> None:
    from kde_overlay_translator.config import GameProfile

    cfg_file = tmp_path / "profiles.json"
    cfg = AppConfig()
    cfg.ocr_lang = "eng"
    cfg.glossary = "HP = Health"
    cfg.zone = CaptureZone(x=10, y=10, width=300, height=100)
    cfg.sync_active_profile()

    cfg.profiles["Persona 5"] = GameProfile(
        name="Persona 5",
        source_language="Japanese",
        target_language="English",
        ocr_lang="jpn",
        game_context_hint="Modern Tokyo JRPG",
        glossary="ジョーカー = Joker\nモルガナ = Morgana",
        zone=CaptureZone(x=100, y=800, width=900, height=180),
    )
    assert cfg.apply_profile("Persona 5") is True
    assert cfg.ocr_lang == "jpn"
    assert "Joker" in cfg.glossary
    assert cfg.zone is not None and cfg.zone.y == 800

    save_config(cfg, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.active_profile == "Persona 5"
    assert set(loaded.profiles.keys()) == {"Default", "Persona 5"}
    assert loaded.apply_profile("Default") is True
    assert loaded.ocr_lang == "eng"
    assert loaded.glossary == "HP = Health"
    assert loaded.zone is not None and loaded.zone.y == 10


def test_crop_zone_hidpi_single_monitor() -> None:
    # Logical 1920x1080 screen captured at physical 3840x2160 (2x HiDPI)
    img = Image.new("RGB", (3840, 2160), color=(0, 0, 0))
    zone = CaptureZone(
        x=960,
        y=540,
        width=480,
        height=270,
        screen_x=0,
        screen_y=0,
        screen_width=1920,
        screen_height=1080,
        device_pixel_ratio=2.0,
    )
    cropped = crop_zone_from_image(img, zone)
    assert cropped.size == (960, 540)


def test_crop_zone_multi_monitor_full_desktop() -> None:
    # Two 1920x1080 monitors side by side => 3840x1080 full desktop capture
    img = Image.new("RGB", (3840, 1080), color=(10, 10, 10))
    zone = CaptureZone(
        x=2020,
        y=100,
        width=400,
        height=120,
        screen_x=1920,
        screen_y=0,
        screen_width=1920,
        screen_height=1080,
    )
    bounds = DesktopBounds(x=0, y=0, width=3840, height=1080)
    cropped = crop_zone_from_image(img, zone, full_desktop=bounds)
    assert cropped.size == (400, 120)
