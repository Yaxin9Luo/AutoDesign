"""Offline checks for direct and routed image generation including edit requests."""
from __future__ import annotations

import base64
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from autodesign.config import load_settings
from autodesign.image_backend import ReferenceImage, make_image_backend

_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_REFERENCE = ReferenceImage(data=base64.b64decode(_PNG))
_OPTIONS = {"prompt": "a mountain", "image_size": "2K", "aspect_ratio": "16:9"}


def _settings(model, **overrides):
    return SimpleNamespace(**{
        "image_model": model, "image_provider": "auto", "image_fallback_model": "",
        "openai_compat_base_url": "https://custom.example.test/v1",
        "openai_compat_api_key": "custom-fixture", "openai_api_key": "openai-fixture",
        "openrouter_api_key": "router-fixture", "gemini_api_key": "gemini-fixture",
        **overrides,
    })


@pytest.fixture
def wire(monkeypatch):
    captured, replies = [], []

    def send(_client, request, **_kwargs):
        request.read()  # Consume multipart uploads before the SDK closes the streams.
        captured.append(request)
        status, payload = replies.pop(0)
        return httpx.Response(status, json=payload, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    return captured, replies


@pytest.mark.parametrize(("variable", "model", "fallback"), [
    ("OPENAI_API_KEY", "gpt-image-2.6-sunburst", ""),
    ("GEMINI_API_KEY", "gemini-nano-banana-3", ""),
    ("OPENROUTER_API_KEY", "google/gemini-nano-banana-3", "openai/gpt-5.4-image-2"),
])
def test_image_defaults_match_configured_provider(variable, model, fallback):
    with patch.dict(os.environ, {variable: "fixture", "PATH": "/usr/bin", "HOME": "/tmp"}, clear=True):
        settings = load_settings()
    assert settings.image_model == model
    assert settings.image_fallback_model == fallback


@pytest.mark.parametrize("model", ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "gpt-image-2.5-sunburst"])
def test_openai_generations_and_edits_send_image_options_and_reference(wire, model):
    captured, replies = wire
    replies.extend([(200, {"data": [{"b64_json": _PNG}]})] * 2)
    backend = make_image_backend(_settings(model))
    actual = backend.generate(**_OPTIONS)
    assert (actual.width, actual.height, actual.model) == (1, 1, model)
    backend.generate(**_OPTIONS, reference_images=[_REFERENCE])
    create, edit = captured
    assert str(create.url) == "https://api.openai.com/v1/images/generations"
    assert create.headers["authorization"] == "Bearer openai-fixture"
    assert json.loads(create.content) == {
        "model": model, "prompt": "a mountain", "quality": "high",
        "complexity": "high", "size": "2048x1152",
    }
    assert str(edit.url) == "https://api.openai.com/v1/images/edits"
    assert _REFERENCE.data in edit.content
    assert b'name="complexity"\r\n\r\nhigh' in edit.content
    assert b'name="quality"\r\n\r\nhigh' in edit.content


@pytest.mark.parametrize("model", ["gemini-nano-banana-3", "gemini-nano-banana-2.1"])
def test_direct_gemini_images_send_high_thinking_and_reference(wire, model):
    captured, replies = wire
    replies.append((200, {"candidates": [{"content": {"role": "model", "parts": [
        {"thought": True, "inlineData": {"mimeType": "image/png", "data": "eA=="}},
        {"inlineData": {"mimeType": "image/png", "data": _PNG}},
    ]}}]}))
    result = make_image_backend(_settings(model)).generate(**_OPTIONS, reference_images=[_REFERENCE])
    assert (result.width, result.height, result.model) == (1, 1, model)
    request = captured[0]
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.url.path.endswith(f"/models/{model}:generateContent")
    assert request.headers["x-goog-api-key"] == "gemini-fixture"
    body = json.loads(request.content)
    reference = body["contents"][0]["parts"][1]["inlineData"]["data"]
    assert base64.urlsafe_b64decode(reference) == _REFERENCE.data
    config = body["generationConfig"]
    assert config["responseModalities"] == ["IMAGE"]
    # google-genai 1.73 uses the proto field name for this nested option.
    thinking = config["thinkingConfig"]
    assert thinking.get("thinkingLevel", thinking.get("thinking_level")) == "HIGH"
    assert config["imageConfig"] == {"aspectRatio": "16:9", "imageSize": "2K"}


def _router_image():
    message = {"role": "assistant", "images": [{"image_url": {"url": f"data:image/png;base64,{_PNG}"}}]}
    return 200, {"choices": [{"index": 0, "finish_reason": "stop", "message": message}]}


def test_router_default_and_fallback_keep_multimodal_transport(wire):
    captured, replies = wire
    replies.extend([(404, {"error": {"message": "No endpoints found"}}), _router_image()])
    first, second = "google/gemini-nano-banana-3", "openai/gpt-5.4-image-2"
    backend = make_image_backend(_settings(first, image_fallback_model=second))
    result = backend.generate(**_OPTIONS, reference_images=[_REFERENCE])
    assert result.model == second
    assert len(captured) == 2
    for request, model in zip(captured, [first, second]):
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer router-fixture"
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["modalities"] == ["image", "text"]
        assert body["reasoning"] == {"effort": "high"}
        assert body["messages"][0]["content"][1]["image_url"]["url"].endswith(_PNG)


def test_fallback_resolves_independently_of_pinned_primary_provider(wire):
    captured, replies = wire
    replies.extend([(404, {"error": {"message": "No endpoints found"}}),
                    (200, {"data": [{"b64_json": _PNG}]})])
    settings = _settings("google/gemini-nano-banana-3", image_provider="openrouter",
                         image_fallback_model="gpt-image-2.6-flare")
    result = make_image_backend(settings).generate(**_OPTIONS)
    assert result.model == "gpt-image-2.6-flare"
    assert captured[1].url.host == "api.openai.com"
    assert captured[1].headers["authorization"] == "Bearer openai-fixture"


def test_legacy_compatible_endpoint_keeps_its_own_service(wire):
    captured, replies = wire
    replies.append((200, {"data": [{"b64_json": _PNG}]}))
    settings = _settings("gpt-image-2", image_provider="openai_compat")
    make_image_backend(settings).generate(**_OPTIONS)
    assert str(captured[0].url) == "https://custom.example.test/v1/images/generations"
    assert captured[0].headers["authorization"] == "Bearer custom-fixture"
    assert "complexity" not in json.loads(captured[0].content)
