"""SDK wire tests. Every request is intercepted before it reaches the network."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from autodesign.llm_backend import ToolCall, make_backend
from autodesign.util import vlm

_TOOLS = [{"name": "inspect", "input_schema": {"type": "object", "properties": {}}}]


def _settings(**overrides):
    return SimpleNamespace(**{
        "anthropic_api_key": "anthropic-fixture",
        "anthropic_base_url": None,
        "enable_interleaved_thinking": True,
        "gemini_api_key": "gemini-fixture",
        "openrouter_api_key": "router-fixture",
        "openai_api_key": "openai-fixture",
        "openai_compat_base_url": "https://custom.example.test/v1",
        "openai_compat_api_key": "custom-fixture",
        **overrides,
    })


@pytest.fixture
def wire(monkeypatch):
    captured, replies = [], []

    def send(_client, request, **_kwargs):
        captured.append((request, json.loads(request.content)))
        status, payload = replies.pop(0)
        return httpx.Response(status, json=payload, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setenv("OPENROUTER_PROVIDER_IGNORE", "First, Second")
    return captured, replies


def _chat(**fields):
    message = {"role": "assistant", "content": "done", **fields}
    finish = "tool_calls" if message.get("tool_calls") else "stop"
    return 200, {
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": {"prompt_tokens": 17, "completion_tokens": 9},
    }


def _response(*items):
    return 200, {
        "id": "resp_1", "object": "response", "status": "completed", "output": list(items),
        "model": "model-snapshot",
        "usage": {"input_tokens": 7, "output_tokens": 8, "input_tokens_details": {"cached_tokens": 2}},
    }


def _text(text):
    return {"type": "message", "role": "assistant", "id": "msg_1", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


@pytest.mark.parametrize(("model", "effort", "expected"), [
    ("gpt-6.3-astra", "max", "max"),
    ("gpt-6.2-sol", "xhigh", "xhigh"),
    ("gpt-6-luna", None, "high"),
    ("gpt-6-luna", "none", "none"),
])
def test_openai_responses_stateless_image_and_tool_round_trip(wire, model, effort, expected):
    captured, replies = wire
    reasoning = {"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque", "summary": []}
    call = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
            "name": "inspect", "arguments": '{"page":2}'}
    replies.extend([_response(reasoning, call), _response(_text("done"))])
    backend = make_backend(_settings(vision_model_provider="openai", vision_reasoning_effort=effort,
                                     text_reasoning_effort="low"), model, role="critic")
    messages = [backend.vision_user_message(image_b64="YWJj", media_type="image/png", text="Figure")]
    turn = backend.create_turn(system="guide", messages=messages, tools=_TOOLS,
                               thinking_budget=512, max_tokens=4096)
    assert turn.tool_calls == [ToolCall(id="call_1", name="inspect", input={"page": 2})]
    assert turn.usage == {"input": 7, "output": 8, "cache_read": 2, "cache_create": 0}
    assert turn.stop_reason == "tool_use"
    assert turn.resolved_model == "model-snapshot"
    backend.append_assistant(messages, turn)
    backend.append_tool_results(messages, [("call_1", "ok", False)])
    final = backend.create_turn(system="guide", messages=messages, tools=_TOOLS)
    assert (final.text, final.stop_reason) == ("done", "end_turn")
    request, body = captured[0]
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == "Bearer openai-fixture"
    assert body["reasoning"] == {"effort": expected}
    assert body["store"] is False and body["instructions"] == "guide"
    assert "reasoning.encrypted_content" in body["include"]
    assert body["max_output_tokens"] == 4096
    assert body["tools"][0]["name"] == "inspect" and body["tools"][0]["strict"] is False
    assert body["input"][0]["content"] == [
        {"type": "input_text", "text": "Figure"},
        {"type": "input_image", "image_url": "data:image/png;base64,YWJj"},
    ]
    assert captured[1][1]["input"][1:] == [
        reasoning, call, {"type": "function_call_output", "call_id": "call_1", "output": "ok"},
    ]


@pytest.mark.parametrize("model", [
    "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2",
])
def test_new_claude_replaces_legacy_budget_and_beta(wire, model):
    captured, replies = wire
    replies.append((200, {
        "type": "message", "model": "claude-snapshot", "role": "assistant",
        "content": [{"type": "text", "text": "done"}], "stop_reason": "end_turn",
        "usage": {"input_tokens": 2, "output_tokens": 1},
    }))
    backend = make_backend(_settings(text_model_provider="anthropic", text_reasoning_effort="max"), model, role="enhancer")
    result = backend.create_turn(system="guide", messages=[{"role": "user", "content": "go"}],
                                 tools=_TOOLS, thinking_budget=2048)
    assert (result.text, result.resolved_model) == ("done", "claude-snapshot")
    request, body = captured[0]
    assert request.url.host == "api.anthropic.com"
    assert request.headers["x-api-key"] == "anthropic-fixture"
    assert "anthropic-beta" not in request.headers
    assert body["output_config"] == {"effort": "max"}
    assert body["thinking"] == {"type": "adaptive"}


def test_gemini_direct_thought_signature_and_server_version_survive(wire):
    captured, replies = wire
    call = {"id": "a", "type": "function", "function": {"name": "inspect", "arguments": "{}"},
            "extra_content": {"google": {"thought_signature": "signed"}}}
    first = _chat(tool_calls=[call], content=None)
    first[1].update(model="alias", modelVersion="snapshot")
    replies.extend([first, _chat()])
    backend = make_backend(_settings(vision_model_provider="gemini", vision_reasoning_effort="xhigh"),
                           "gemini-4-neon", role="critic")
    messages = [{"role": "user", "content": "go"}]
    result = backend.create_turn(system="guide", messages=messages, tools=_TOOLS, thinking_budget=4096)
    assert result.resolved_model == "snapshot"
    backend.append_assistant(messages, result)
    backend.append_tool_results(messages, [("a", "ok", False)])
    final = backend.create_turn(system="guide", messages=messages, tools=_TOOLS)
    assert final.resolved_model is None
    request, body = captured[1]
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert request.headers["authorization"] == "Bearer gemini-fixture"
    assert body["messages"][-2]["tool_calls"] == [call]
    assert body["reasoning_effort"] == "xhigh"
    assert not ({"thinking", "reasoning", "provider"} & body.keys())


def test_openrouter_auto_uses_router_even_with_custom_endpoint_configured(wire):
    captured, replies = wire
    details = [{"type": "reasoning.encrypted", "data": "opaque", "index": 0}]
    replies.extend([_chat(reasoning_details=details), _chat()])
    backend = make_backend(_settings(), "openai/gpt-6.2-sol")
    messages = [{"role": "user", "content": "go"}]
    turn = backend.create_turn(system="guide", messages=messages, tools=[], thinking_budget=400)
    backend.append_assistant(messages, turn)
    backend.create_turn(system="guide", messages=messages, tools=[])
    request, body = captured[1]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer router-fixture"
    assert body["model"] == "openai/gpt-6.2-sol"
    assert body["reasoning"] == {"effort": "high"}
    assert body["provider"] == {"ignore": ["First", "Second"], "require_parameters": True}
    assert "max_tokens" in body and "max_completion_tokens" not in body
    assert body["messages"][-1]["reasoning_details"] == details


@pytest.mark.parametrize("effort", ["max", "none", None])
def test_deepseek_native_thinking_and_tool_replay(wire, effort):
    captured, replies = wire
    call = {"id": "a", "type": "function", "function": {"name": "inspect", "arguments": "{}"}}
    replies.extend([_chat(tool_calls=[call], reasoning_content="required"), _chat()])
    settings = _settings(text_model_provider="custom_openai", text_reasoning_effort=effort,
                         openai_compat_base_url="https://api.deepseek.com")
    backend = make_backend(settings, "deepseek-flash", role="claim_graph")
    messages = [{"role": "user", "content": "go"}]
    turn = backend.create_turn(system="guide", messages=messages, tools=_TOOLS)
    backend.append_assistant(messages, turn)
    backend.append_tool_results(messages, [("a", "ok", False)])
    backend.create_turn(system="guide", messages=messages, tools=_TOOLS)
    request, body = captured[1]
    assert request.url.host == "api.deepseek.com"
    assert body["messages"][-2]["reasoning_content"] == "required"
    assert body["thinking"] == {"type": "disabled" if effort == "none" else "enabled"}
    assert body.get("reasoning_effort") == (None if effort == "none" else effort or "high")
    assert not ({"reasoning", "provider"} & body.keys())


@pytest.mark.parametrize(("provider", "model", "effort"), [
    ("openai", "gpt-6.3-astra", "none"),
    ("gemini", "gemini-4-carbon", "xhigh"),
    ("custom_openai", "vendor/unknown", "high"),
    ("anthropic", "claude-haiku-4-5", "high"),
])
def test_reject_unverified_effort_before_request(wire, provider, model, effort):
    settings = _settings(text_model_provider=provider, text_reasoning_effort=effort)
    with pytest.raises(ValueError, match="Unsupported reasoning effort"):
        make_backend(settings, model, role="enhancer")
    assert not wire[0]


def test_legacy_chat_and_custom_endpoint_keep_their_own_format(wire):
    captured, replies = wire
    replies.extend([_chat(), _chat()])
    for provider, model in (("openai", "gpt-5.5"), ("custom_openai", "vendor/unknown")):
        backend = make_backend(_settings(text_model_provider=provider), model, role="paper_memory")
        backend.create_turn(system="guide", messages=[], tools=[], max_tokens=1920, thinking_budget=1024)
    request, body = captured[0]
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert body["max_completion_tokens"] == 1920 and body["reasoning_effort"] == "high"
    request, body = captured[1]
    assert request.url.host == "custom.example.test"
    assert request.headers["authorization"] == "Bearer custom-fixture"
    assert body["max_tokens"] == 1920
    assert not ({"reasoning_effort", "reasoning", "provider"} & body.keys())


def test_ingest_routes_vision_effort_and_multiple_images_and_owns_retries(wire, monkeypatch):
    captured, replies = wire
    replies.extend([(503, {"error": {"message": "unavailable"}}), _response(_text('{"ok":true}'))])
    monkeypatch.setattr(vlm.time, "sleep", lambda _seconds: None)
    result = vlm.vlm_call_json(
        settings=_settings(vision_model_provider="openai", vision_reasoning_effort="xhigh",
                           text_model_provider="anthropic", text_reasoning_effort="low"),
        model="gpt-6-luna", system="extract", user_text="Read the two pages",
        images=[vlm.VlmImage(data=data, media_type="image/png") for data in (b"a", b"b")],
        max_retries=1, timeout_s=72,
    )
    assert len(captured) == 2 and result == {"ok": True}
    request, body = captured[1]
    assert request.extensions["timeout"]["read"] == 72
    assert body["reasoning"] == {"effort": "xhigh"}
    assert [part["type"] for part in body["input"][0]["content"]] == [
        "input_text", "input_image", "input_image",
    ]


@pytest.mark.parametrize("role", ["designer", "planner"])
def test_designer_has_its_own_provider_and_effort(wire, role):
    captured, replies = wire
    replies.append(_response(_text("ok")))
    settings = _settings(text_model_provider="anthropic", text_reasoning_effort="low")
    backend = make_backend(settings, "gpt-6.2-sol", role=role)
    backend.create_turn(system="guide", messages=[], tools=[])
    request, body = captured[0]
    assert request.url.host == "api.openai.com"
    assert body["reasoning"] == {"effort": "high"}


def test_explicit_provider_does_not_use_another_providers_credentials(wire):
    settings = _settings(openai_api_key=None, text_model_provider="openai")
    with pytest.raises(RuntimeError, match="No credential configured for openai"):
        make_backend(settings, "gpt-6.2-sol", role="composer")
    settings = _settings(anthropic_base_url="https://openrouter.ai/api", text_model_provider="anthropic")
    with pytest.raises(RuntimeError, match="Direct Anthropic"):
        make_backend(settings, "claude-opus-5-5", role="enhancer")
    assert not wire[0]


@pytest.mark.parametrize("base_url", ["https://openrouter.ai/api/v1", "https://api.openai.com/v1"])
def test_role_pin_for_custom_service_never_uses_inherited_default_key(wire, base_url):
    settings = _settings(critic_provider="custom_openai", vision_model_provider="openai",
                         openai_compat_base_url=base_url, custom_openai_api_key=None)
    with pytest.raises(RuntimeError, match="custom_openai"):
        make_backend(settings, "vendor/vision", role="critic")
    assert not wire[0]


@pytest.mark.parametrize("router", [False, True])
def test_direct_anthropic_role_pin_requires_own_credential(wire, router):
    settings = _settings(ingest_provider="anthropic", vision_model_provider="gemini",
                         anthropic_api_key="router-fixture" if router else None,
                         anthropic_base_url="https://openrouter.ai/api" if router else None)
    with pytest.raises(RuntimeError, match="Direct Anthropic"):
        vlm.vlm_call_json(settings=settings, model="claude-opus-5-5", system="guide", user_text="go")
    assert not wire[0]
