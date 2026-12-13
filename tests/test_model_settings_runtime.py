"""Exercise the web → settings → worker → CLI path without a login or network."""
from __future__ import annotations

from dataclasses import replace
import os
import shlex
import subprocess
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from autodesign.config import (
    artifact_author_command_for_harness,
    code_editor_command_for_harness,
    harness_subprocess_env,
    load_settings,
)
from autodesign.llm_requests import openai_endpoint
from autodesign.model_catalog import CATALOG
from autodesign.pptx_export_job import _resolved_command
from autodesign.run_worker_protocol import settings_from_payload, settings_to_payload
from autodesign.runner import _artifact_author_settings
from autodesign.util.pipeline_cache import model_cache_key
from scripts import web_server


def request(**headers):
    return Request({"type": "http", "headers": [
        (key.lower().replace("_", "-").encode(), value.encode()) for key, value in headers.items()
    ]})


def test_provider_and_effort_survive_worker_round_trip():
    legacy = {"CRITIC_PROVIDER": "openai_compat", "ENHANCER_PROVIDER": "anthropic"}
    with patch.dict(os.environ, legacy, clear=True):
        cfg = web_server._settings_for_request(request(
            x_openai_key="native-fixture", x_custom_openai_key="custom-fixture",
            x_custom_openai_base="https://private.example/v1", x_openrouter_key="router-fixture",
            x_text_model_provider="custom_openai", x_model_enhancer="my/models-2026",
            x_vision_model_provider="openai", x_model_critic="gpt-6.3-astra",
            x_model_ingest="google/gemini-4-carbon", x_provider_ingest="openrouter",
            x_vision_reasoning_effort="high", x_provider_designer="openai",
            x_model_designer="gpt-6.2-sol", x_model_composer="gemini-3-pro",
        ))
        assert dict(os.environ) == legacy
    cfg = settings_from_payload(settings_to_payload(cfg))
    assert cfg.vision_reasoning_effort == "high"
    assert cfg.composer_model == "gemini-3-pro"
    higher = replace(cfg, vision_reasoning_effort="xhigh")
    assert model_cache_key(cfg, "ingest") != model_cache_key(higher, "ingest")
    assert model_cache_key(cfg, "enhancer") == model_cache_key(higher, "enhancer")
    other = replace(cfg, text_model_provider="openai")
    assert model_cache_key(cfg, "enhancer") != model_cache_key(other, "enhancer")
    assert openai_endpoint(cfg, cfg.enhancer_model, "enhancer") == (
        "my/models-2026", "https://private.example/v1", "custom-fixture",
    )
    assert openai_endpoint(cfg, cfg.critic_model, "critic")[1:] == ("https://api.openai.com/v1", "native-fixture")
    assert openai_endpoint(cfg, cfg.designer_model, "designer")[2] == "native-fixture"
    assert openai_endpoint(cfg, cfg.ingest_model, "ingest")[2] == "router-fixture"


@pytest.mark.parametrize(("provider", "designer", "helper"), [
    ("GEMINI", "gemini-4-neon", "gemini-4-hydrogen"),
    ("OPENROUTER", "openai/gpt-6.2-sol", "openai/gpt-6-luna"),
    ("ANTHROPIC", "claude-opus-5-5", "claude-sonnet-5-5"),
    ("OPENAI", "gpt-6.2-sol", "gpt-6-luna"),
])
def test_provider_defaults_are_selectable(provider, designer, helper):
    with patch.dict(os.environ, {provider + "_API_KEY": "fixture"}, clear=True):
        cfg = load_settings()
    assert cfg.designer_model == designer
    assert cfg.critic_model == cfg.ingest_model == cfg.paper_memory_model == cfg.composer_model == helper
    models = {m["id"]: m for m in CATALOG["providers"][provider.lower()]}
    assert models[helper]["vision"] and "high" in models[designer]["efforts"]


@pytest.mark.parametrize(("harness", "model"), [("claude", "claude-opus-5-5"), ("codex", "gpt-6.3-astra")])
def test_actual_author_edit_export_smoke_and_submission_argv(monkeypatch, tmp_path, harness, model):
    # Execute only a recording stub, including the nested shell used by Claude Code.
    binary = tmp_path / harness
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > received\n')
    binary.chmod(0o755)
    runtime = dict(available=True, binary=str(binary), source="configured", version="stub",
                   capabilities={}, rejected_candidates=[])
    monkeypatch.setattr(web_server, "resolve_codex_runtime", lambda **kwargs: runtime)
    monkeypatch.setattr(web_server, "resolve_harness_binary", lambda name: str(binary))
    monkeypatch.setattr(web_server, "_code_editor_binary_status", lambda name: runtime)
    monkeypatch.setattr(web_server, "_designer_author_binary_status", lambda name: runtime)
    with patch.dict(os.environ, {
        f"AUTODESIGN_DESIGNER_AUTHOR_{harness.upper()}_BIN": str(binary),
        f"AUTODESIGN_CODE_EDITOR_{harness.upper()}_BIN": str(binary),
    }, clear=True):
        cfg = web_server._settings_for_request(request(
            x_openai_key="fixture", x_designer_author_harness=harness, x_designer_author_model=model,
            x_code_editor_harness=harness, x_code_editor_model=model, x_coding_reasoning_effort="xhigh",
            x_openresearch_model="gpt-6.1-terra",
        ))
        cfg = settings_from_payload(settings_to_payload(cfg))
        commands = [
            _artifact_author_settings(cfg, kind).designer_author_cmd
            for kind in ("poster", "deck", "landing", "video")
        ]
        commands += [
            web_server._paper_poster_author_cmd_resolution(cfg)["cmd"],
            web_server._code_editor_cmd_resolution(cfg)["cmd"],
            web_server._coding_agent_smoke_cmd_resolution(cfg)["cmd"],
            shlex.join(_resolved_command(cfg)),
        ]
        for cmd in commands:
            parts = shlex.split(cmd)
            assert str(binary) in cmd
            subprocess.run(parts, cwd=tmp_path, input=b"task", check=True)
            args = (tmp_path / "received").read_text().splitlines()
            assert args[args.index("--model") + 1] == model
            if harness == "codex":
                assert args[args.index("-c") + 1] == 'model_reasoning_effort="xhigh"'
            else:
                assert args[args.index("--effort") + 1] == "xhigh"
        if harness == "claude":
            assert "export.pptx" in args[-1] and "poster.html" not in args[-1]
        if harness == "codex":
            submit = shlex.split(web_server._openresearch_submitter_cmd_resolution(cfg)["cmd"])
            assert submit[submit.index("--model") + 1] == "gpt-6.1-terra"
            assert submit[submit.index("-c") + 1] == 'model_reasoning_effort="high"'


def test_agy_subscription_uses_strict_staging_for_each_artifact(monkeypatch):
    monkeypatch.setattr(web_server, "SETTINGS", None)
    monkeypatch.setattr(web_server, "_code_editor_binary_status", lambda _: {"available": True, "source": "path"})
    with patch.dict(os.environ, {}, clear=True):
        cfg = web_server._settings_for_code_editor_request(request(
            x_designer_author_harness="agy", x_designer_author_model="gemini-4-neon",
            x_code_editor_harness="agy", x_code_editor_model="gemini-4-neon", x_coding_reasoning_effort="high",
        ))
    assert cfg.openrouter_api_key is None
    assert harness_subprocess_env({"GEMINI_API_KEY": "fixture"}, harness="agy") == {}
    for artifact, output in [("poster", "poster.html"), ("deck", "slides.html"), ("landing", "index.html"),
                             ("video", "project/index.html")]:
        parts = shlex.split(_artifact_author_settings(cfg, artifact).designer_author_cmd)
        assert "--strict" in parts and "--dangerously-skip-permissions" not in parts
        assert parts[parts.index("--model") + 1] == "gemini-4-neon"
        assert parts[parts.index("--effort") + 1] == "high"
        assert output in parts
    assert "edit_prompt.md" in cfg.code_editor_cmd
    assert "export.pptx" in _resolved_command(cfg)
    assert "coding_agent_smoke_output.json" in web_server._coding_agent_smoke_cmd_resolution(cfg)["cmd"]


def test_unsupported_effort_is_not_silently_dropped():
    with pytest.raises(ValueError, match="Unsupported reasoning"):
        artifact_author_command_for_harness("codex", model="gpt-5.5", artifact_type="deck", reasoning_effort="max")
    with pytest.raises(ValueError, match="verified reasoning"):
        code_editor_command_for_harness("pi", reasoning_effort="high")
    assert "--effort" not in code_editor_command_for_harness("claude", "claude-haiku-4-5")


@pytest.mark.parametrize(("provider", "headers", "host", "auth"), [
    ("gemini", {"X-Gemini-Key": "google"}, "generativelanguage.googleapis.com", "x-goog-api-key"),
    ("anthropic", {"X-Anthropic-Key": "claude"}, "api.anthropic.com", "x-api-key"),
    ("openai", {"X-OpenAI-Key": "native"}, "api.openai.com", "authorization"),
    ("custom_openai", {"X-Custom-OpenAI-Key": "alt", "X-Custom-OpenAI-Base": "https://alt.example/v1"},
     "alt.example", "authorization"),
    ("openrouter", {}, "openrouter.ai", None),
])
def test_on_demand_discovery(monkeypatch, provider, headers, host, auth):
    seen = []
    def get(self, url, **kwargs):
        req = httpx.Request("GET", url, **kwargs)
        assert not self.follow_redirects
        assert req.url.host == host and req.url.path.endswith("/models")
        assert set(req.headers) & {"authorization", "x-api-key", "x-goog-api-key"} == ({auth} if auth else set())
        seen.append(req)
        if provider == "gemini":
            payload = ({"models": [{"name": "models/new"}], "nextPageToken": "more"}
                       if "pageToken" not in req.url.params else {"models": [{"name": "models/alt"}]})
        else:
            payload = {"data": [{"id": "new"}, {"id": "new"}, {"id": "alt"}]}
            if provider == "anthropic" and "after_id" not in req.url.params:
                payload.update(has_more=True, last_id="alt")
        return httpx.Response(200, json=payload, request=req)
    client = TestClient(web_server.app)
    # TestClient.get delegates to httpx.Client.get, so use its request method directly.
    monkeypatch.setattr(httpx.Client, "get", get)
    response = client.request("GET", "/api/models", params={"provider": provider}, headers=headers)
    assert response.json() == {"provider": provider, "models": ["alt", "new"]}
    assert len(seen) == (2 if provider in {"gemini", "anthropic"} else 1)


def test_discovery_has_no_ambient_auth_and_sanitizes_errors(monkeypatch):
    client = TestClient(web_server.app)
    monkeypatch.setenv("OPENAI_API_KEY", "ambient")
    assert client.get("/api/models?provider=openai").status_code == 400
    with patch("httpx.Client.get", side_effect=httpx.ReadTimeout("private provider details")):
        result = client.request("GET", "/api/models?provider=openrouter")
    assert result.status_code == 502 and "private provider" not in result.text
    monkeypatch.setattr(web_server, "_RUN_ACCESS_CONTROL", True)
    assert client.get("/api/models?provider=custom_openai").status_code == 403
