"""Browser-based OAuth authentication helpers for Antigravity and ChatGPT subscriptions.

Uses the official Antigravity CLI (`agy login` / `agy logout` / `agy login --status`)
and official OpenAI Codex CLI (`codex login` / `codex logout` / `codex login status`)
so users can sign in directly through their web browser from the GUI without touching a terminal.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .config import AppConfig

PROVIDER_ANTIGRAVITY_SUB = "antigravity_subscription"
PROVIDER_CHATGPT_SUB = "chatgpt_subscription"

_XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
DATA_DIR = _XDG_DATA_HOME / "penguin-parser"
LOCAL_CODEX_PREFIX = DATA_DIR / "codex"
LOCAL_CODEX_BIN = LOCAL_CODEX_PREFIX / "node_modules" / ".bin" / "codex"
LEGACY_LOCAL_CODEX_BIN = _XDG_DATA_HOME / "kde-overlay-translator" / "codex" / "node_modules" / ".bin" / "codex"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_URL_RE = re.compile(r"https://[^\s<>'\"`)\]]+")


@dataclass
class AuthStatus:
    logged_in: bool
    binary_available: bool
    binary_path: str
    summary: str
    hint: str = ""


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from subprocess output."""
    return _ANSI_RE.sub("", text)


def extract_auth_url(text: str) -> str | None:
    """Extract the first https:// sign-in URL from CLI output, if present."""
    clean = strip_ansi(text)
    match = _URL_RE.search(clean)
    if not match:
        return None
    return match.group(0).rstrip(".,;:")


def _resolve_binary(configured: str, default_name: str, extra_candidates: Sequence[Path] = ()) -> str | None:
    if configured:
        p = Path(configured).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
    found = shutil.which(default_name)
    if found:
        return found
    for candidate in extra_candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def is_flatpak() -> bool:
    """Return True when running inside a Flatpak sandbox."""
    return Path("/.flatpak-info").is_file()


def wrap_host_command(cmd: list[str]) -> list[str]:
    """Inside Flatpak, transparently run host-installed CLIs (e.g. `agy`) via flatpak-spawn --host."""
    if is_flatpak() and shutil.which("flatpak-spawn"):
        return ["flatpak-spawn", "--host", *cmd]
    return list(cmd)


def resolve_agy_binary(cfg: AppConfig) -> str | None:
    if is_flatpak() and shutil.which("flatpak-spawn"):
        if cfg.agy_binary:
            return cfg.agy_binary.strip()
        # Probe host PATH and common user bin locations via flatpak-spawn --host
        for candidate in ("agy", "$HOME/.local/bin/agy", "$HOME/.gemini/antigravity-cli/bin/agy"):
            try:
                proc = subprocess.run(
                    ["flatpak-spawn", "--host", "sh", "-c", f'command -v {candidate} 2>/dev/null || [ -x "{candidate}" ] && echo "{candidate}"'],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    check=False,
                )
                found = proc.stdout.strip().splitlines()
                if proc.returncode == 0 and found:
                    return found[0].strip()
            except Exception:
                pass
        return None

    return _resolve_binary(
        cfg.agy_binary,
        "agy",
        extra_candidates=[
            Path.home() / ".local" / "bin" / "agy",
            Path.home() / ".gemini" / "antigravity-cli" / "bin" / "agy",
        ],
    )


def resolve_codex_binary(cfg: AppConfig) -> str | None:
    return _resolve_binary(
        cfg.codex_binary,
        "codex",
        extra_candidates=[
            LOCAL_CODEX_BIN,
            LEGACY_LOCAL_CODEX_BIN,
            Path.home() / ".local" / "bin" / "codex",
            Path.home() / ".npm-global" / "bin" / "codex",
            Path("/usr/local/bin/codex"),
        ],
    )


def _clean_codex_env() -> dict[str, str]:
    """Return process environment with OPENAI_API_KEY stripped so ChatGPT subscription auth is used."""
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    return env


def check_auth_status(provider_id: str, cfg: AppConfig, *, timeout_sec: int = 5) -> AuthStatus:
    """Check whether the subscription provider is installed and signed in."""
    if provider_id == PROVIDER_ANTIGRAVITY_SUB:
        exe = resolve_agy_binary(cfg)
        if not exe:
            return AuthStatus(
                logged_in=False,
                binary_available=False,
                binary_path="",
                summary="Antigravity CLI (`agy`) not found",
                hint="Install Google Antigravity CLI, then click 'Sign in via Web Browser'.",
            )
        try:
            proc = subprocess.run(
                wrap_host_command([exe, "login", "--status"]),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            detail = strip_ansi((proc.stdout or proc.stderr or "").strip())
            if proc.returncode == 0:
                return AuthStatus(
                    logged_in=True,
                    binary_available=True,
                    binary_path=exe,
                    summary="Signed in (Antigravity subscription)",
                    hint=detail.splitlines()[0] if detail else "Ready to translate via Antigravity.",
                )
            return AuthStatus(
                logged_in=False,
                binary_available=True,
                binary_path=exe,
                summary="Not signed in",
                hint="Click 'Sign in via Web Browser' to connect your Antigravity subscription.",
            )
        except Exception as exc:
            return AuthStatus(
                logged_in=False,
                binary_available=True,
                binary_path=exe,
                summary="Status check unavailable",
                hint=f"Click 'Sign in via Web Browser' if needed ({exc}).",
            )

    if provider_id == PROVIDER_CHATGPT_SUB:
        exe = resolve_codex_binary(cfg)
        if not exe:
            return AuthStatus(
                logged_in=False,
                binary_available=False,
                binary_path="",
                summary="ChatGPT web-login helper not installed yet",
                hint="Click 'Sign in via Web Browser' to install the official OpenAI Codex helper locally and open ChatGPT sign-in.",
            )
        env = _clean_codex_env()
        try:
            proc = subprocess.run(
                [exe, "login", "status"],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            detail = strip_ansi((proc.stdout or proc.stderr or "").strip())
            if proc.returncode == 0:
                return AuthStatus(
                    logged_in=True,
                    binary_available=True,
                    binary_path=exe,
                    summary="Signed in (ChatGPT subscription)",
                    hint=detail.splitlines()[0] if detail else "Ready to translate via your ChatGPT subscription.",
                )
            return AuthStatus(
                logged_in=False,
                binary_available=True,
                binary_path=exe,
                summary="Not signed in",
                hint="Click 'Sign in via Web Browser' to sign in with your ChatGPT account.",
            )
        except Exception:
            auth_file = Path.home() / ".codex" / "auth.json"
            if auth_file.is_file():
                return AuthStatus(
                    logged_in=True,
                    binary_available=True,
                    binary_path=exe,
                    summary="Signed in (cached ChatGPT session)",
                    hint="Using saved ChatGPT subscription credentials.",
                )
            return AuthStatus(
                logged_in=False,
                binary_available=True,
                binary_path=exe,
                summary="Not signed in",
                hint="Click 'Sign in via Web Browser' to sign in with your ChatGPT account.",
            )

    return AuthStatus(logged_in=False, binary_available=False, binary_path="", summary="Unknown provider")


def build_web_login_command(provider_id: str, cfg: AppConfig) -> tuple[list[str], dict[str, str]]:
    """Return (argv, env) that initiates the official browser OAuth login flow."""
    if provider_id == PROVIDER_ANTIGRAVITY_SUB:
        exe = resolve_agy_binary(cfg)
        if not exe:
            raise FileNotFoundError("Antigravity CLI (`agy`) was not found on this system.")
        return (wrap_host_command([exe, "login"]), os.environ.copy())

    if provider_id == PROVIDER_CHATGPT_SUB:
        exe = resolve_codex_binary(cfg)
        if not exe:
            raise FileNotFoundError("OpenAI Codex helper (`codex`) is not installed yet.")
        return ([exe, "login"], _clean_codex_env())

    raise ValueError(f"Provider '{provider_id}' does not use web subscription login.")


def logout_subscription(provider_id: str, cfg: AppConfig, *, timeout_sec: int = 10) -> tuple[bool, str]:
    """Sign out of a subscription provider and clear cached credentials."""
    if provider_id == PROVIDER_ANTIGRAVITY_SUB:
        exe = resolve_agy_binary(cfg)
        if not exe:
            return (False, "Antigravity CLI (`agy`) not found.")
        cmd = wrap_host_command([exe, "logout"])
        env = os.environ.copy()
    elif provider_id == PROVIDER_CHATGPT_SUB:
        exe = resolve_codex_binary(cfg)
        if not exe:
            return (False, "OpenAI Codex helper (`codex`) not found.")
        cmd = [exe, "logout"]
        env = _clean_codex_env()
    else:
        return (False, f"Provider '{provider_id}' does not support logout.")

    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_sec, check=False)
    except Exception as exc:
        return (False, f"Sign out failed: {exc}")

    output = strip_ansi((proc.stdout or proc.stderr or "").strip())
    if proc.returncode == 0:
        return (True, output or "Signed out successfully.")
    return (False, output or f"Logout exited with code {proc.returncode}.")


def build_codex_local_install_command() -> tuple[list[str], Path] | None:
    """Return an npm command to install @openai/codex locally without sudo, or None if npm is missing."""
    npm = shutil.which("npm")
    if not npm:
        return None
    LOCAL_CODEX_PREFIX.mkdir(parents=True, exist_ok=True)
    return (
        [
            npm,
            "install",
            "--no-audit",
            "--no-fund",
            "--prefix",
            str(LOCAL_CODEX_PREFIX),
            "@openai/codex",
        ],
        LOCAL_CODEX_PREFIX,
    )
