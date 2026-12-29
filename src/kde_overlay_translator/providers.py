"""LLM translation providers with streaming output and per-game glossary support.

Providers:
- Antigravity (Subscription via `agy` CLI)
- ChatGPT (Subscription via OpenAI Codex CLI)
- ChatGPT (OpenAI API with SSE token streaming)
"""

from __future__ import annotations

import codecs
import json
import logging
import os
import re
import select
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import httpx

from .auth import (
    PROVIDER_ANTIGRAVITY_SUB,
    PROVIDER_CHATGPT_SUB,
    check_auth_status,
    is_flatpak,
    resolve_agy_binary,
    resolve_codex_binary,
    wrap_host_command,
)
from .config import AppConfig

log = logging.getLogger(__name__)


PROVIDER_CHATGPT_API = "chatgpt_api"

PROVIDER_LABELS: dict[str, str] = {
    PROVIDER_ANTIGRAVITY_SUB: "Antigravity (Subscription — Web Login)",
    PROVIDER_CHATGPT_SUB: "ChatGPT (Subscription — Web Login)",
    PROVIDER_CHATGPT_API: "ChatGPT (OpenAI API Key)",
}


class ProviderError(RuntimeError):
    """Raised when an LLM provider fails or is misconfigured."""


@dataclass
class TranslationResult:
    translated_text: str
    provider_id: str
    provider_label: str
    model: str
    elapsed_ms: int


@dataclass
class ProviderStatus:
    ready: bool
    summary: str
    hint: str = ""


def _strip_code_fences(text: str) -> str:
    stripped = text.strip()
    m = re.match(r"^```[a-zA-Z0-9_-]*\n(.*?)\n```$", stripped, flags=re.DOTALL)
    if m:
        return m.group(1).strip()
    return stripped


def parse_glossary_lines(glossary: str) -> list[str]:
    """Extract clean non-empty, non-comment glossary rules (e.g. 'ルフィ = Luffy')."""
    lines: list[str] = []
    for raw in (glossary or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return lines


def build_translation_messages(
    ocr_text: str,
    *,
    source_language: str,
    target_language: str,
    history: Sequence[tuple[str, str]] = (),
    game_context_hint: str = "",
    glossary: str = "",
) -> tuple[str, str]:
    """Return (system_instruction, user_prompt) tuned for OCR-extracted game text."""
    src_desc = (
        "auto-detect the source language"
        if not source_language or source_language.lower().startswith("auto")
        else f"translate from {source_language}"
    )

    system_parts = [
        f"You are an expert video game translator. Your job is to {src_desc} into natural, idiomatic {target_language}.",
        "Rules:",
        "1. The input comes from OCR on a game screen and may contain minor OCR noise (broken line wraps, stray symbols, or confused characters like l/I/1 or 0/O). Silently infer the intended text from context.",
        "2. Preserve speaker names, character tone, game terminology, and formatting where helpful.",
        "3. Output ONLY the final translation. Do not include explanations, notes, quotes, or markdown code fences.",
    ]
    if game_context_hint.strip():
        system_parts.append(f"Game context: {game_context_hint.strip()}")

    glossary_entries = parse_glossary_lines(glossary)
    if glossary_entries:
        system_parts.append("Glossary (ALWAYS use these exact names/terms when they appear):")
        for entry in glossary_entries:
            system_parts.append(f"- {entry}")

    system_prompt = "\n".join(system_parts)

    user_parts: list[str] = []
    if history:
        user_parts.append("Recent dialogue context (for consistent names/pronouns only — do NOT re-translate these):")
        for prev_src, prev_tr in history:
            prev_src_one = prev_src.replace("\n", " ")[:180]
            prev_tr_one = prev_tr.replace("\n", " ")[:180]
            user_parts.append(f"  - Source: {prev_src_one}  =>  Translation: {prev_tr_one}")
        user_parts.append("")

    user_parts.append(f"Translate this OCR game text into {target_language}:")
    user_parts.append(ocr_text.strip())
    return system_prompt, "\n".join(user_parts)


def build_combined_prompt(
    ocr_text: str,
    *,
    source_language: str,
    target_language: str,
    history: Sequence[tuple[str, str]] = (),
    game_context_hint: str = "",
    glossary: str = "",
) -> str:
    sys_p, usr_p = build_translation_messages(
        ocr_text,
        source_language=source_language,
        target_language=target_language,
        history=history,
        game_context_hint=game_context_hint,
        glossary=glossary,
    )
    return f"{sys_p}\n\n{usr_p}"


class TranslationProvider(ABC):
    provider_id: str = ""

    @abstractmethod
    def translate(
        self,
        ocr_text: str,
        *,
        source_language: str,
        target_language: str,
        history: Sequence[tuple[str, str]] = (),
        game_context_hint: str = "",
        glossary: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> TranslationResult:
        """Translate OCR text, optionally streaming partial text to `on_chunk`."""

    @abstractmethod
    def check_status(self) -> ProviderStatus:
        """Check whether the provider is installed/configured."""


class AntigravitySubscriptionProvider(TranslationProvider):
    """Uses the official Antigravity CLI (`agy`) with the user's Antigravity subscription."""

    provider_id = PROVIDER_ANTIGRAVITY_SUB

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self.binary_cfg = cfg.agy_binary
        self.model = cfg.agy_model.strip()
        self.effort = cfg.agy_effort.strip() or "low"
        self.timeout_sec = max(5, int(cfg.agy_timeout_sec))

    def _binary(self) -> str | None:
        return resolve_agy_binary(self._cfg)

    def check_status(self) -> ProviderStatus:
        st = check_auth_status(self.provider_id, self._cfg)
        return ProviderStatus(ready=st.logged_in, summary=st.summary, hint=st.hint)

    def _run_streaming(
        self,
        cmd: list[str],
        cwd: str | None,
        on_chunk: Callable[[str], None],
    ) -> tuple[int, str, str]:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None and proc.stderr is not None
        out_fd = proc.stdout.fileno()
        err_fd = proc.stderr.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        out_parts: list[str] = []
        err_bytes: list[bytes] = []
        open_fds = [out_fd, err_fd]
        deadline = time.monotonic() + self.timeout_sec + 5
        last_emit = 0.0

        try:
            while open_fds:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    proc.wait(timeout=2)
                    raise subprocess.TimeoutExpired(cmd, self.timeout_sec)

                readable, _, _ = select.select(open_fds, [], [], min(0.25, remaining))
                for fd in readable:
                    chunk = os.read(fd, 512)
                    if not chunk:
                        open_fds.remove(fd)
                        continue
                    if fd == out_fd:
                        text = decoder.decode(chunk, final=False)
                        if text:
                            out_parts.append(text)
                            now = time.monotonic()
                            if now - last_emit >= 0.05:
                                partial = "".join(out_parts).strip()
                                if partial:
                                    on_chunk(partial)
                                last_emit = now
                    else:
                        err_bytes.append(chunk)

            tail = decoder.decode(b"", final=True)
            if tail:
                out_parts.append(tail)
            rc = proc.wait(timeout=3)
            full_out = "".join(out_parts)
            if full_out.strip():
                on_chunk(full_out.strip())
            return (rc, full_out, b"".join(err_bytes).decode("utf-8", errors="replace"))
        finally:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

    def translate(
        self,
        ocr_text: str,
        *,
        source_language: str,
        target_language: str,
        history: Sequence[tuple[str, str]] = (),
        game_context_hint: str = "",
        glossary: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> TranslationResult:
        exe = self._binary()
        if not exe:
            raise ProviderError(
                "Antigravity CLI (`agy`) not found. Install it or set its path in Settings, then sign in via Web Browser."
            )

        prompt = build_combined_prompt(
            ocr_text,
            source_language=source_language,
            target_language=target_language,
            history=history,
            game_context_hint=game_context_hint,
            glossary=glossary,
        )

        cmd = [
            exe,
            "--output-format",
            "text",
            "--disable-slash-commands",
            "--print-timeout",
            f"{self.timeout_sec}s",
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        if self.effort:
            cmd.extend(["--effort", self.effort])
        cmd.append(f"-p={prompt}")

        cmd = wrap_host_command(cmd)
        t0 = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="kot_agy_") as tmpdir:
                run_cwd = None if is_flatpak() else tmpdir
                if on_chunk is not None:
                    rc, stdout, stderr = self._run_streaming(cmd, run_cwd, on_chunk)
                else:
                    proc = subprocess.run(
                        cmd,
                        cwd=run_cwd,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout_sec + 5,
                        check=False,
                    )
                    rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"Antigravity (`agy`) timed out after {self.timeout_sec}s.") from exc
        except OSError as exc:
            raise ProviderError(f"Failed to launch `agy`: {exc}") from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        if rc != 0:
            err = (stderr or stdout or "").strip()
            if "login" in err.lower() or "auth" in err.lower() or "sign in" in err.lower():
                raise ProviderError(
                    "Antigravity is not signed in. Open Settings → LLM Providers and click 'Sign in via Web Browser'.\n"
                    f"Details: {err[:400]}"
                )
            raise ProviderError(f"Antigravity (`agy`) exited with code {rc}: {err[:500]}")

        translated = _strip_code_fences(stdout)
        if not translated:
            raise ProviderError("Antigravity returned an empty response.")

        return TranslationResult(
            translated_text=translated,
            provider_id=self.provider_id,
            provider_label=PROVIDER_LABELS[self.provider_id],
            model=self.model or "agy default",
            elapsed_ms=elapsed_ms,
        )


class ChatGPTSubscriptionProvider(TranslationProvider):
    """Uses the official OpenAI Codex CLI (`codex exec`) authenticated with a ChatGPT subscription."""

    provider_id = PROVIDER_CHATGPT_SUB

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self.binary_cfg = cfg.codex_binary
        self.model = cfg.codex_model.strip()
        self.timeout_sec = max(5, int(cfg.codex_timeout_sec))

    def _binary(self) -> str | None:
        return resolve_codex_binary(self._cfg)

    def check_status(self) -> ProviderStatus:
        st = check_auth_status(self.provider_id, self._cfg)
        return ProviderStatus(ready=st.logged_in, summary=st.summary, hint=st.hint)

    def translate(
        self,
        ocr_text: str,
        *,
        source_language: str,
        target_language: str,
        history: Sequence[tuple[str, str]] = (),
        game_context_hint: str = "",
        glossary: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> TranslationResult:
        exe = self._binary()
        if not exe:
            raise ProviderError(
                "ChatGPT web-login helper (`codex`) is not installed yet.\n"
                "Open Settings → LLM Providers and click 'Sign in via Web Browser' to install and sign in."
            )

        prompt = build_combined_prompt(
            ocr_text,
            source_language=source_language,
            target_language=target_language,
            history=history,
            game_context_hint=game_context_hint,
            glossary=glossary,
        )

        # Strip OPENAI_API_KEY so Codex CLI explicitly uses the cached ChatGPT subscription login.
        env = os.environ.copy()
        env.pop("OPENAI_API_KEY", None)

        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="kot_codex_") as tmpdir:
            out_file = Path(tmpdir) / "last_message.txt"
            cmd = [
                exe,
                "exec",
                "--ephemeral",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "-o",
                str(out_file),
            ]
            if self.model:
                cmd.extend(["-m", self.model])
            cmd.append("-")

            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_sec,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ProviderError(f"ChatGPT Subscription (`codex exec`) timed out after {self.timeout_sec}s.") from exc
            except OSError as exc:
                raise ProviderError(f"Failed to launch `codex`: {exc}") from exc

            elapsed_ms = int((time.monotonic() - t0) * 1000)

            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip()
                if "login" in err.lower() or "auth" in err.lower() or "unauthorized" in err.lower():
                    raise ProviderError(
                        "ChatGPT subscription is not signed in. Open Settings → LLM Providers and click 'Sign in via Web Browser'.\n"
                        f"Details: {err[:400]}"
                    )
                raise ProviderError(f"`codex exec` exited with code {proc.returncode}: {err[:500]}")

            raw_output = ""
            if out_file.is_file():
                raw_output = out_file.read_text(encoding="utf-8", errors="replace").strip()
            if not raw_output:
                raw_output = proc.stdout.strip()

        translated = _strip_code_fences(raw_output)
        if not translated:
            raise ProviderError("ChatGPT Subscription (`codex exec`) returned an empty response.")

        if on_chunk is not None:
            on_chunk(translated)

        return TranslationResult(
            translated_text=translated,
            provider_id=self.provider_id,
            provider_label=PROVIDER_LABELS[self.provider_id],
            model=self.model or "codex default",
            elapsed_ms=elapsed_ms,
        )


class ChatGPTApiProvider(TranslationProvider):
    """Calls the official OpenAI Chat Completions API via httpx (with SSE token streaming)."""

    provider_id = PROVIDER_CHATGPT_API

    def __init__(self, cfg: AppConfig) -> None:
        self.api_key = cfg.openai_api_key.strip() or os.environ.get("OPENAI_API_KEY", "").strip()
        self.base_url = (cfg.openai_base_url.strip() or "https://api.openai.com/v1").rstrip("/")
        self.model = cfg.openai_model.strip() or "gpt-4o-mini"
        self.timeout_sec = max(5, int(cfg.openai_timeout_sec))

    def check_status(self) -> ProviderStatus:
        if not self.api_key:
            return ProviderStatus(
                ready=False,
                summary="OpenAI API key missing",
                hint="Enter your OpenAI API key in Settings or set the OPENAI_API_KEY environment variable.",
            )
        masked = f"{self.api_key[:6]}...{self.api_key[-4:]}" if len(self.api_key) > 12 else "configured"
        return ProviderStatus(
            ready=True,
            summary=f"Ready ({self.model}, key {masked})",
            hint=f"Endpoint: {self.base_url}/chat/completions (streaming enabled)",
        )

    def _raise_for_api_error(self, status_code: int, raw_text: str) -> None:
        detail = raw_text[:400]
        try:
            err_obj = json.loads(raw_text).get("error", {})
            if isinstance(err_obj, dict) and err_obj.get("message"):
                detail = str(err_obj["message"])
        except Exception:
            pass
        raise ProviderError(f"OpenAI API error ({status_code}): {detail}")

    def translate(
        self,
        ocr_text: str,
        *,
        source_language: str,
        target_language: str,
        history: Sequence[tuple[str, str]] = (),
        game_context_hint: str = "",
        glossary: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> TranslationResult:
        if not self.api_key:
            raise ProviderError(
                "OpenAI API key is not set. Add it in Settings or export OPENAI_API_KEY."
            )

        sys_prompt, user_prompt = build_translation_messages(
            ocr_text,
            source_language=source_language,
            target_language=target_language,
            history=history,
            game_context_hint=game_context_hint,
            glossary=glossary,
        )

        payload: dict[str, object] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        lower_model = self.model.lower()
        if not (lower_model.startswith(("o1", "o3", "o4", "gpt-5"))):
            payload["temperature"] = 0.2

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        t0 = time.monotonic()
        try:
            if on_chunk is not None:
                payload["stream"] = True
                parts: list[str] = []
                last_emit = 0.0
                with httpx.Client(timeout=self.timeout_sec) as client:
                    with client.stream("POST", url, headers=headers, json=payload) as resp:
                        if resp.status_code >= 400:
                            raw_err = resp.read().decode("utf-8", errors="replace")
                            self._raise_for_api_error(resp.status_code, raw_err)
                        for line in resp.iter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                evt = json.loads(data_str)
                                delta = evt["choices"][0].get("delta", {}).get("content")
                            except (ValueError, KeyError, IndexError, TypeError):
                                continue
                            if delta:
                                parts.append(str(delta))
                                now = time.monotonic()
                                if now - last_emit >= 0.04:
                                    on_chunk("".join(parts).strip())
                                    last_emit = now
                content = "".join(parts)
                if content.strip():
                    on_chunk(content.strip())
            else:
                with httpx.Client(timeout=self.timeout_sec) as client:
                    resp = client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    self._raise_for_api_error(resp.status_code, resp.text)
                try:
                    data = resp.json()
                    content = str(data["choices"][0]["message"]["content"] or "")
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    raise ProviderError(f"Unexpected OpenAI API response format: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise ProviderError(f"OpenAI API timed out after {self.timeout_sec}s.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"OpenAI API network error: {exc}") from exc

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        translated = _strip_code_fences(content)
        if not translated:
            raise ProviderError("OpenAI API returned an empty translation.")

        return TranslationResult(
            translated_text=translated,
            provider_id=self.provider_id,
            provider_label=PROVIDER_LABELS[self.provider_id],
            model=self.model,
            elapsed_ms=elapsed_ms,
        )


def create_provider(cfg: AppConfig) -> TranslationProvider:
    if cfg.provider == PROVIDER_ANTIGRAVITY_SUB:
        return AntigravitySubscriptionProvider(cfg)
    if cfg.provider == PROVIDER_CHATGPT_SUB:
        return ChatGPTSubscriptionProvider(cfg)
    if cfg.provider == PROVIDER_CHATGPT_API:
        return ChatGPTApiProvider(cfg)
    raise ProviderError(f"Unknown provider: {cfg.provider}")
