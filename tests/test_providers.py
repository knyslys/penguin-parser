"""Tests for Antigravity (subscription), ChatGPT (subscription), and ChatGPT (API) providers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from kde_overlay_translator.config import AppConfig
from kde_overlay_translator.providers import (
    PROVIDER_ANTIGRAVITY_SUB,
    PROVIDER_CHATGPT_API,
    PROVIDER_CHATGPT_SUB,
    build_translation_messages,
    create_provider,
)


def test_prompt_includes_context_hint_and_glossary() -> None:
    sys_p, usr_p = build_translation_messages(
        "勇者よ、進め！",
        source_language="Japanese",
        target_language="English",
        history=[("王様: よく来た。", "King: Welcome.")],
        game_context_hint="Classic JRPG",
        glossary="# comment ignored\n勇者 = Chosen Hero\n\n王様 = The King",
    )
    assert "Classic JRPG" in sys_p
    assert "Japanese" in sys_p
    assert "- 勇者 = Chosen Hero" in sys_p
    assert "- 王様 = The King" in sys_p
    assert "# comment" not in sys_p
    assert "King: Welcome." in usr_p
    assert "勇者よ、進め！" in usr_p


def test_antigravity_subscription_provider_invokes_agy() -> None:
    cfg = AppConfig(
        provider=PROVIDER_ANTIGRAVITY_SUB,
        agy_model="Gemini Helium",
        agy_effort="low",
    )
    prov = create_provider(cfg)
    fake_proc = subprocess.CompletedProcess(args=["agy"], returncode=0, stdout="```text\nGo forth, hero!\n```\n", stderr="")

    with patch.object(prov, "_binary", return_value="/home/user/.local/bin/agy"):
        with patch("kde_overlay_translator.providers.subprocess.run", return_value=fake_proc) as mock_run:
            res = prov.translate("勇者よ、進め！", source_language="Japanese", target_language="English")

    assert res.translated_text == "Go forth, hero!"
    assert res.provider_id == PROVIDER_ANTIGRAVITY_SUB
    cmd = mock_run.call_args.args[0]
    assert cmd[:3] == ["/home/user/.local/bin/agy", "--output-format", "text"]
    assert "--model" in cmd and "Gemini Helium" in cmd
    assert "--effort" in cmd and "low" in cmd
    assert cmd[-1].startswith("-p=") and "勇者よ、進め！" in cmd[-1]


def test_chatgpt_subscription_provider_strips_api_key_and_reads_output_file() -> None:
    cfg = AppConfig(provider=PROVIDER_CHATGPT_SUB, codex_model="gpt-5.4-mini")
    prov = create_provider(cfg)

    def fake_codex_run(cmd, **kwargs):
        # Verify OPENAI_API_KEY was stripped so Codex uses ChatGPT subscription credentials
        assert "OPENAI_API_KEY" not in kwargs["env"]
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text("Press any key to continue.\n", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-should-not-be-used"}):
        with patch.object(prov, "_binary", return_value="/usr/local/bin/codex"):
            with patch("kde_overlay_translator.providers.subprocess.run", side_effect=fake_codex_run):
                res = prov.translate("続行するには任意のキーを押してください。", source_language="Japanese", target_language="English")

    assert res.translated_text == "Press any key to continue."
    assert res.provider_id == PROVIDER_CHATGPT_SUB


def test_chatgpt_api_provider_calls_chat_completions() -> None:
    cfg = AppConfig(
        provider=PROVIDER_CHATGPT_API,
        openai_api_key="sk-test-1234567890",
        openai_model="gpt-4o-mini",
    )
    prov = create_provider(cfg)

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "choices": [{"message": {"content": "A wild slime appears!"}}]
    }
    fake_client = MagicMock()
    fake_client.__enter__.return_value.post.return_value = fake_resp

    with patch("kde_overlay_translator.providers.httpx.Client", return_value=fake_client):
        res = prov.translate("スライムがあらわれた！", source_language="Japanese", target_language="English")

    assert res.translated_text == "A wild slime appears!"
    assert res.model == "gpt-4o-mini"
    post_call = fake_client.__enter__.return_value.post.call_args
    assert post_call.args[0] == "https://api.openai.com/v1/chat/completions"
    assert post_call.kwargs["headers"]["Authorization"] == "Bearer sk-test-1234567890"


def test_chatgpt_api_provider_streams_sse_chunks() -> None:
    cfg = AppConfig(
        provider=PROVIDER_CHATGPT_API,
        openai_api_key="sk-test-1234567890",
        openai_model="gpt-4o-mini",
    )
    prov = create_provider(cfg)

    sse_lines = [
        'data: {"choices":[{"delta":{"content":"A wild "}}]}',
        'data: {"choices":[{"delta":{"content":"slime "}}]}',
        'data: {"choices":[{"delta":{"content":"appears!"}}]}',
        "data: [DONE]",
    ]
    fake_stream_resp = MagicMock()
    fake_stream_resp.status_code = 200
    fake_stream_resp.iter_lines.return_value = iter(sse_lines)
    fake_stream_cm = MagicMock()
    fake_stream_cm.__enter__.return_value = fake_stream_resp

    fake_client = MagicMock()
    fake_client.__enter__.return_value.stream.return_value = fake_stream_cm

    chunks: list[str] = []
    with patch("kde_overlay_translator.providers.httpx.Client", return_value=fake_client):
        res = prov.translate(
            "スライムがあらわれた！",
            source_language="Japanese",
            target_language="English",
            on_chunk=chunks.append,
        )

    assert res.translated_text == "A wild slime appears!"
    assert chunks and chunks[-1] == "A wild slime appears!"


def test_antigravity_provider_streams_stdout_chunks() -> None:
    import sys

    cfg = AppConfig(provider=PROVIDER_ANTIGRAVITY_SUB)
    prov = create_provider(cfg)
    chunks: list[str] = []
    script = "import sys, time; sys.stdout.write('Hello '); sys.stdout.flush(); time.sleep(0.07); sys.stdout.write('world!'); sys.stdout.flush()"
    rc, out, err = prov._run_streaming([sys.executable, "-c", script], cwd=".", on_chunk=chunks.append)
    assert rc == 0
    assert out == "Hello world!"
    assert err == ""
    assert any("Hello" in c for c in chunks)
    assert chunks[-1] == "Hello world!"
