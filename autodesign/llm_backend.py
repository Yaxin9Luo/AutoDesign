"""LLMBackend — provider-agnostic abstraction over Claude / Kimi / Doubao / etc.

Why this exists:
- We want to mix-and-match closed (Anthropic) and open-source (Moonshot Kimi,
  DeepSeek, Qwen, GLM, ...) reasoning models depending on cost / capability /
  data-collection priority.
- Different providers expose reasoning in different shapes: Anthropic uses
  `thinking` content blocks with cryptographic `signature`s for replay;
  OpenAI-compatible providers (Kimi, DeepSeek-R1, Doubao, OpenRouter unified)
  expose `reasoning` / `reasoning_content` as a string field with no signature.
- Tool calling protocol differs too: Anthropic `tool_use` blocks vs OpenAI
  `tool_calls` list of `{id, function: {name, arguments}}`.

Design:
- `LLMBackend` is a small Protocol with three operations: `create_turn`,
  `append_assistant`, `append_tool_results`. The conversation `messages`
  list lives in the backend's NATIVE shape (Anthropic content blocks vs
  OpenAI message objects) — only the backend understands its own layout.
- `TurnResponse` is the unified result the planner / critic see: thinking
  blocks, text, tool calls, stop reason, usage. Mapped from native to our
  schema's `ThinkingBlockRecord` so runtime handling is provider-agnostic.

Adding a new provider = subclass `LLMBackend` and register it in `make_backend`.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .llm_requests import (
    anthropic_reasoning,
    chat_reasoning,
    endpoint_provider,
    openai_endpoint,
    provider_for_role,
    reasoning_effort,
)
from .run_control import CancellationToken
from .schema import ThinkingBlockRecord
from .util.logging import log


@dataclass
class ToolCall:
    """Backend-agnostic tool call (the planner doesn't care which protocol
    produced it)."""
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class TurnResponse:
    """One LLM turn's worth of model output, normalized across providers.

    `raw_assistant_content` is the backend's native message representation,
    held opaquely so `append_assistant` can round-trip it back into the
    conversation in whatever shape the provider expects (critical for
    Anthropic — thinking blocks carry signatures that must survive verbatim).
    """
    thinking_blocks: list[ThinkingBlockRecord] = field(default_factory=list)
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str | None = None  # normalized: end_turn / tool_use / max_tokens / refusal / other
    usage: dict[str, int] = field(default_factory=dict)
    # Native-format payload for round-tripping. Anthropic = list of content
    # blocks (with signatures); OpenAI-compat = a message dict.
    raw_assistant_content: Any = None
    resolved_model: str | None = None


def _resolved_model(response: Any) -> str | None:
    for field_name in ("modelVersion", "model_version", "model"):
        value = getattr(response, field_name, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


# Normalised stop reason vocab — small + provider-agnostic.
StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]
_LLM_RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
_LLM_MAX_ATTEMPTS = 3
_OPENAI_MAX_COMPLETION_TOKEN_MODEL_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def openai_compat_token_limit_param(model: str, base_url: str | None) -> str:
    """Return the Chat Completions token-limit parameter for a model.

    Newer first-party OpenAI reasoning models reject `max_tokens` and require
    `max_completion_tokens`. Keep OpenRouter on `max_tokens` because its
    compatibility layer has historically normalized that name.
    """
    if endpoint_provider(base_url or "") == "openrouter":
        return "max_tokens"
    normalized = str(model or "").strip().lower()
    if normalized.startswith("openai/"):
        normalized = normalized.split("/", 1)[1]
    if normalized.startswith(_OPENAI_MAX_COMPLETION_TOKEN_MODEL_PREFIXES):
        return "max_completion_tokens"
    return "max_tokens"


class LLMBackend(Protocol):
    """All planner/critic LLM access goes through this. Implementations live
    below in the same file."""

    name: str         # short id: "anthropic" | "openai_compat"
    model: str        # provider-specific model id

    def create_turn(
        self,
        *,
        system: str,
        messages: list[Any],
        tools: list[dict[str, Any]],
        thinking_budget: int = 0,
        max_tokens: int = 16384,
        extra_headers: dict[str, str] | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> TurnResponse:
        ...

    def append_assistant(
        self, messages: list[Any], response: TurnResponse,
    ) -> None:
        """Append assistant turn (with thinking + tool_calls) to the messages
        list in this backend's native format. Mutates in place."""

    def append_tool_results(
        self,
        messages: list[Any],
        results: list[tuple[str, str, bool]],
    ) -> None:
        """Append tool results to the messages list. `results` is a list of
        `(tool_use_id, json_serialized_payload, is_error)` tuples. Mutates."""

    def vision_user_message(
        self, *, image_b64: str, media_type: str, text: str,
    ) -> Any:
        """Build a user message with an inline image + text. Anthropic and
        OpenAI-compat have different content-block shapes for vision; the
        backend handles its own. Returns a single message dict suitable for
        appending to a `messages` list."""


# ─────────────────────────── Anthropic ────────────────────────────────────


class AnthropicBackend:
    """Native Anthropic Messages API. Used for Claude models.

    Reasoning: `thinking` + `redacted_thinking` content blocks with
    cryptographic `signature` / `data` fields. Both must round-trip
    verbatim or the next turn 400s.

    Tool calling: native `tool_use` content blocks; results return as
    `tool_result` blocks inside a user-role message.
    """

    name = "anthropic"
    _effort: str | None = None

    def __init__(self, settings, model: str, *, role: str = "planner"):
        from anthropic import Anthropic

        on_router = endpoint_provider(settings.anthropic_base_url or "") == "openrouter"
        self.model = model if on_router else model.removeprefix("anthropic/")
        self._effort = reasoning_effort(
            settings, role, "openrouter" if on_router else "anthropic", self.model,
        )
        self._enable_interleaved = getattr(settings, "enable_interleaved_thinking", False)
        client_kwargs: dict[str, Any] = {}
        if settings.anthropic_api_key:
            client_kwargs["api_key"] = settings.anthropic_api_key
        elif getattr(settings, "anthropic_auth_token", None):
            client_kwargs["auth_token"] = settings.anthropic_auth_token
        custom_headers = dict(
            getattr(settings, "anthropic_custom_headers", {}) or {},
        )
        if custom_headers:
            client_kwargs["default_headers"] = custom_headers
        if settings.anthropic_base_url:
            client_kwargs["base_url"] = settings.anthropic_base_url
        client_kwargs["max_retries"] = 0
        self.client = Anthropic(**client_kwargs)
        self._timeout_s = max(1.0, float(getattr(settings, "llm_http_timeout", 180.0)))

    def create_turn(
        self,
        *,
        system: str,
        messages: list[Any],
        tools: list[dict[str, Any]],
        thinking_budget: int = 0,
        max_tokens: int = 16384,
        extra_headers: dict[str, str] | None = None,
        cancellation_token: CancellationToken | None = None,
        max_attempts: int = _LLM_MAX_ATTEMPTS,
        timeout_s: float | None = None,
    ) -> TurnResponse:
        _raise_if_cancelled(cancellation_token, "llm.anthropic.before_request")
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            **anthropic_reasoning(self._effort, thinking_budget),
        }
        if tools:
            kwargs["tools"] = tools
        merged_headers: dict[str, str] = {}
        if not self._effort and thinking_budget > 0 and self._enable_interleaved:
            merged_headers["anthropic-beta"] = "interleaved-thinking-2025-05-14"
        if extra_headers:
            merged_headers.update(extra_headers)
        if merged_headers:
            kwargs["extra_headers"] = merged_headers
        kwargs["timeout"] = timeout_s or self._timeout_s

        started = time.monotonic()
        log(
            "llm.request",
            backend=self.name,
            model=self.model,
            timeout_s=kwargs["timeout"],
            reasoning_effort=self._effort,
            n_messages=len(messages),
            n_tools=len(tools),
        )
        _raise_if_cancelled(cancellation_token, "llm.anthropic.before_request")
        resp = _create_openai_turn_with_retries(
            self.client.messages.create,
            kwargs,
            model=self.model,
            backend=self.name,
            cancellation_token=cancellation_token,
            max_attempts=max_attempts,
        )
        _raise_if_cancelled(cancellation_token, "llm.anthropic.after_request")
        log(
            "llm.response",
            backend=self.name,
            model=self.model,
            wall_s=round(time.monotonic() - started, 2),
            stop_reason=getattr(resp, "stop_reason", None),
        )

        thinking: list[ThinkingBlockRecord] = []
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for b in resp.content:
            t = getattr(b, "type", None)
            if t == "thinking":
                thinking.append(ThinkingBlockRecord(
                    thinking=getattr(b, "thinking", "") or "",
                    signature=getattr(b, "signature", "") or "",
                    is_redacted=False,
                ))
            elif t == "redacted_thinking":
                thinking.append(ThinkingBlockRecord(
                    thinking="",
                    signature=getattr(b, "data", "") or "",
                    is_redacted=True,
                ))
            elif t == "text":
                text_parts.append(b.text)
            elif t == "tool_use":
                tool_calls.append(ToolCall(
                    id=b.id, name=b.name, input=dict(b.input),
                ))

        return TurnResponse(
            thinking_blocks=thinking,
            text="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=_normalize_stop(getattr(resp, "stop_reason", None), "anthropic"),
            usage={
                "input": getattr(resp.usage, "input_tokens", 0) or 0,
                "output": getattr(resp.usage, "output_tokens", 0) or 0,
                "cache_read": getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
                "cache_create": getattr(resp.usage, "cache_creation_input_tokens", 0) or 0,
            },
            raw_assistant_content=resp.content,
            resolved_model=_resolved_model(resp),
        )

    def append_assistant(self, messages: list[Any], response: TurnResponse) -> None:
        # Pass raw SDK content list back verbatim — signatures must survive.
        messages.append({"role": "assistant", "content": response.raw_assistant_content})

    def append_tool_results(
        self,
        messages: list[Any],
        results: list[tuple[str, str, bool]],
    ) -> None:
        blocks = [
            {
                "type": "tool_result",
                "tool_use_id": tu_id,
                "content": payload,
                "is_error": is_err,
            }
            for tu_id, payload, is_err in results
        ]
        messages.append({"role": "user", "content": blocks})

    def vision_user_message(
        self, *, image_b64: str, media_type: str, text: str,
    ) -> dict[str, Any]:
        return {
            "role": "user",
            "content": [
                {"type": "image",
                 "source": {"type": "base64", "media_type": media_type, "data": image_b64}},
                {"type": "text", "text": text},
            ],
        }


# ──────────────────────── OpenAI-compatible ───────────────────────────────


class OpenAICompatBackend:
    """OpenAI Responses for GPT-6, Chat Completions for compatible providers."""

    name = "openai_compat"

    def __init__(
        self,
        settings,
        model: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        role: str = "planner",
    ):
        from openai import OpenAI

        self.model, self._base_url, key = openai_endpoint(
            settings, model, role, base_url=base_url, api_key=api_key,
        )
        self._provider = endpoint_provider(self._base_url)
        self._effort = reasoning_effort(settings, role, self._provider, self.model)
        # GPT-6 Luna cannot call tools with reasoning enabled on Chat Completions.
        self._responses = self._provider == "openai" and self.model.startswith("gpt-6")
        self.client = OpenAI(base_url=self._base_url, api_key=key, max_retries=0)
        self._timeout_s = max(1.0, float(getattr(settings, "llm_http_timeout", 180.0)))

    def create_turn(
        self,
        *,
        system: str,
        messages: list[Any],
        tools: list[dict[str, Any]],
        thinking_budget: int = 0,
        max_tokens: int = 16384,
        extra_headers: dict[str, str] | None = None,
        cancellation_token: CancellationToken | None = None,
        max_attempts: int = _LLM_MAX_ATTEMPTS,
        timeout_s: float | None = None,
    ) -> TurnResponse:
        _raise_if_cancelled(cancellation_token, "llm.openai.before_prepare")
        functions = [
            {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t["input_schema"],
            }
            for t in tools
        ]
        kwargs: dict[str, Any] = {"model": self.model, "timeout": timeout_s or self._timeout_s}
        if self._responses:
            create = self.client.responses.create
            # Keep stateless output items (including encrypted reasoning) in this
            # conversation. Unset optional arguments must stay optional in tool JSON.
            kwargs.update(
                instructions=system, input=messages, max_output_tokens=max_tokens,
                store=False, include=["reasoning.encrypted_content"],
            )
            if functions:
                kwargs["tools"] = [{"type": "function", **f, "strict": False} for f in functions]
            if self._effort:
                kwargs["reasoning"] = {"effort": self._effort}
        else:
            create = self.client.chat.completions.create
            kwargs["messages"] = [{"role": "system", "content": system}, *messages]
            if functions:
                kwargs["tools"] = [{"type": "function", "function": f} for f in functions]
            kwargs[openai_compat_token_limit_param(self.model, self._base_url)] = max_tokens
            kwargs.update(chat_reasoning(self._provider, self._effort, thinking_budget))
        if extra_headers:
            kwargs["extra_headers"] = extra_headers

        started = time.monotonic()
        log(
            "llm.request",
            backend=self.name,
            model=self.model,
            timeout_s=kwargs["timeout"],
            reasoning_effort=self._effort,
            n_messages=len(messages),
            n_tools=len(tools),
        )
        resp = _create_openai_turn_with_retries(
            create,
            kwargs,
            model=self.model,
            backend=self.name,
            cancellation_token=cancellation_token,
            max_attempts=max_attempts,
        )
        _raise_if_cancelled(cancellation_token, "llm.openai.after_request")
        result = _responses_turn(resp) if self._responses else self._chat_turn(resp)
        log(
            "llm.response",
            backend=self.name,
            model=self.model,
            wall_s=round(time.monotonic() - started, 2),
            stop_reason=result.stop_reason,
        )
        return result

    def _chat_turn(self, resp: Any) -> TurnResponse:
        # v2.7.2 — defensive guard. OpenRouter occasionally returns 200 OK
        # with `choices: null` when the upstream silently rate-limits or
        # content-filters (observed 2026-04-26 with deepseek/deepseek-v4-pro).
        # Surface a readable error instead of `'NoneType' object is not
        # subscriptable`.
        if not resp.choices:
            err_meta = getattr(resp, "error", None) or {}
            raise RuntimeError(
                f"upstream returned no choices for model={self.model}; "
                f"likely silent rate-limit or content filter from OpenRouter. "
                f"error_meta={err_meta}"
            )
        choice = resp.choices[0]
        msg = choice.message

        # Reasoning extraction — try common field names + raw dict fallback.
        reasoning_text = ""
        for attr in ("reasoning", "reasoning_content", "thought"):
            v = getattr(msg, attr, None)
            if v:
                reasoning_text = v
                break
        if not reasoning_text:
            try:
                msg_dict = msg.model_dump()
                for k in ("reasoning", "reasoning_content", "thought"):
                    if msg_dict.get(k):
                        reasoning_text = msg_dict[k]
                        break
            except Exception:
                pass

        thinking: list[ThinkingBlockRecord] = []
        if reasoning_text:
            thinking.append(ThinkingBlockRecord(
                thinking=reasoning_text,
                signature="",  # OpenAI-compat has no signature mechanism
                is_redacted=False,
            ))

        # Tool calls
        tool_calls: list[ToolCall] = []
        msg_tool_calls = getattr(msg, "tool_calls", None) or []
        for tc in msg_tool_calls:
            tool_calls.append(ToolCall(
                id=tc.id, name=tc.function.name, input=_tool_args(tc.function.arguments),
            ))

        # Cache token telemetry (DeepSeek + others expose under prompt_tokens_details)
        cache_read = 0
        if resp.usage is not None:
            ptd = getattr(resp.usage, "prompt_tokens_details", None)
            if ptd is not None:
                cache_read = getattr(ptd, "cached_tokens", 0) or 0

        # Some third-party providers require a non-null content field even
        # for tool-only messages. Preserve provider signatures for subsequent turns.
        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": getattr(msg, "content", None) or "",
        }
        if msg_tool_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in msg_tool_calls
            ]
            for call, tc in zip(assistant_msg["tool_calls"], msg_tool_calls):
                # Gemini signs function calls under extra_content.google.
                if getattr(tc, "extra_content", None):
                    call["extra_content"] = tc.extra_content
        if self._provider == "openrouter" and getattr(msg, "reasoning_details", None):
            assistant_msg["reasoning_details"] = msg.reasoning_details
        if reasoning_text and self.model.startswith(("deepseek/", "deepseek-")):
            assistant_msg["reasoning_content"] = reasoning_text

        return TurnResponse(
            thinking_blocks=thinking,
            text=getattr(msg, "content", None) or "",
            tool_calls=tool_calls,
            stop_reason=_normalize_stop(choice.finish_reason, "openai"),
            usage={
                "input": getattr(resp.usage, "prompt_tokens", 0) or 0,
                "output": getattr(resp.usage, "completion_tokens", 0) or 0,
                "cache_read": cache_read,
                "cache_create": 0,
            },
            raw_assistant_content=assistant_msg,
            resolved_model=_resolved_model(resp),
        )

    def append_assistant(self, messages: list[Any], response: TurnResponse) -> None:
        if self._responses:
            messages.extend(response.raw_assistant_content)
        else:
            messages.append(response.raw_assistant_content)

    def append_tool_results(
        self,
        messages: list[Any],
        results: list[tuple[str, str, bool]],
    ) -> None:
        for tu_id, payload, _is_err in results:
            if getattr(self, "_responses", False):
                messages.append({"type": "function_call_output", "call_id": tu_id, "output": payload})
                continue
            messages.append({
                "role": "tool",
                "tool_call_id": tu_id,
                "content": payload,
            })

    def vision_user_message(
        self, *, image_b64: str, media_type: str, text: str,
    ) -> dict[str, Any]:
        if getattr(self, "_responses", False):
            return {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": text},
                    {"type": "input_image", "image_url": f"data:{media_type};base64,{image_b64}"},
                ],
            }
        # OpenAI-compat uses an `image_url` block with a data: URI string.
        # v2.7.4 — text block precedes image_url. The OpenAI Chat
        # Completions vision examples use this order; Alibaba's
        # `qwen-vl-max` strict endpoint rejected the reverse order with
        # `InternalError.Algo.InvalidParameter` once accumulated across
        # multiple critic turns.
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url",
                 "image_url": {"url": f"data:{media_type};base64,{image_b64}"}},
            ],
        }


def _tool_args(raw: str) -> dict[str, Any]:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"_raw_tool_args": raw}


def _responses_turn(resp: Any) -> TurnResponse:
    """Normalize Responses output, retaining every item needed for stateless replay."""
    if resp.status in {"failed", "cancelled"}:
        raise RuntimeError(f"OpenAI response {resp.status}: {resp.error}")
    text, calls = [], []
    reason = getattr(resp.incomplete_details, "reason", None)
    refused = reason == "content_filter"
    for item in resp.output:
        if item.type == "function_call":
            calls.append(ToolCall(id=item.call_id, name=item.name, input=_tool_args(item.arguments)))
        elif item.type == "message":
            for part in item.content:
                if part.type == "output_text":
                    text.append(part.text)
                elif part.type == "refusal":
                    refused = True
                    text.append(part.refusal)
    if reason == "max_output_tokens":
        stop = "max_tokens"
    elif refused:
        stop = "refusal"
    elif calls:
        stop = "tool_use"
    else:
        stop = "end_turn" if resp.status == "completed" else "other"
    usage = resp.usage
    details = getattr(usage, "input_tokens_details", None)
    return TurnResponse(
        text="".join(text),
        tool_calls=calls,
        stop_reason=stop,
        usage={
            "input": getattr(usage, "input_tokens", 0) or 0,
            "output": getattr(usage, "output_tokens", 0) or 0,
            "cache_read": getattr(details, "cached_tokens", 0) or 0,
            "cache_create": 0,
        },
        raw_assistant_content=[item.to_dict() for item in resp.output],
        resolved_model=_resolved_model(resp),
    )


def _create_openai_turn_with_retries(
    create_fn: Any,
    kwargs: dict[str, Any],
    *,
    model: str,
    backend: str,
    cancellation_token: CancellationToken | None = None,
    max_attempts: int = _LLM_MAX_ATTEMPTS,
) -> Any:
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        _raise_if_cancelled(cancellation_token, "llm.retry.before_request")
        try:
            response = create_fn(**kwargs)
            _raise_if_cancelled(cancellation_token, "llm.retry.after_request")
            return response
        except Exception as exc:  # noqa: BLE001 - provider SDKs vary here
            last_exc = exc
            _raise_if_cancelled(cancellation_token, "llm.retry.after_error")
            if attempt >= max_attempts or not _is_retryable_llm_error(exc):
                raise
            delay_s = _llm_retry_delay_s(exc, attempt)
            log(
                "llm.retry",
                backend=backend,
                model=model,
                attempt=attempt,
                max_attempts=max_attempts,
                delay_s=round(delay_s, 2),
                error=f"{type(exc).__name__}: {exc}",
            )
            if cancellation_token is None:
                time.sleep(delay_s)
            elif cancellation_token.wait(delay_s):
                cancellation_token.raise_if_cancelled("llm.retry.wait")
    assert last_exc is not None
    raise last_exc


def _raise_if_cancelled(
    cancellation_token: CancellationToken | None,
    phase: str,
) -> None:
    if cancellation_token is not None:
        cancellation_token.raise_if_cancelled(phase)


def _is_retryable_llm_error(exc: Exception) -> bool:
    retryable = getattr(exc, "retryable", None)
    if retryable is not None:
        return bool(retryable)
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in {408, 409} or status in _LLM_RETRY_STATUS_CODES:
        return True
    if isinstance(status, int):
        # A known status settles it; message text is only a fallback for
        # errors that carry no status (a 400 quoting "250000 tokens" must
        # not match the "500" token below).
        return status >= 500
    text = str(exc).lower()
    return any(
        token in text
        for token in (
            "rate limit",
            "ratelimit",
            "429",
            "500",
            "502",
            "503",
            "504",
            "too many requests",
            "bad gateway",
            "gateway timeout",
            "service unavailable",
            "internal server error",
            "temporarily unavailable",
            "timeout",
            "timed out",
            "read timeout",
            "connection error",
            "server disconnected",
        )
    )


def _llm_retry_delay_s(exc: Exception, attempt: int) -> float:
    retry_after = _retry_after_s(exc)
    if retry_after is not None:
        return min(max(1.0, retry_after), 90.0)
    status = getattr(exc, "status_code", None)
    if status == 429 or "429" in str(exc):
        return 65.0
    return min(8.0 * (2 ** (attempt - 1)), 45.0)


def _retry_after_s(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        value = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:
        return None
    if not value:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_stop(raw: str | None, provider: str) -> str:
    """Map provider-specific finish/stop reason strings to a small shared vocab."""
    if raw is None:
        return "other"
    if provider == "anthropic":
        # Anthropic returns: end_turn, tool_use, max_tokens, stop_sequence, refusal, pause_turn
        if raw in ("end_turn", "tool_use", "max_tokens", "refusal"):
            return raw
        return "other"
    if provider == "openai":
        # OpenAI: stop, tool_calls, length, content_filter, function_call
        m = {"stop": "end_turn", "tool_calls": "tool_use",
             "length": "max_tokens", "content_filter": "refusal",
             "function_call": "tool_use"}
        return m.get(raw, "other")
    return "other"


def make_backend(settings, model: str, *, role: str = "planner") -> LLMBackend:
    """Construct a backend using the same role and transport rules as document ingest."""
    provider = provider_for_role(settings, model, role)
    if provider == "anthropic":
        return AnthropicBackend(settings, model, role=role)
    if provider in {"openai_compat", "openai", "openrouter", "custom_openai", "gemini"}:
        return OpenAICompatBackend(settings, model, role=role)
    raise ValueError(f"unknown LLM provider: {provider!r}")
