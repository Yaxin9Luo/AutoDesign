"""Request routing and reasoning controls shared by agent turns and document ingest."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit

from .model_catalog import CATALOG, model_efforts

_OPENROUTER_URL = "https://openrouter.ai/api/v1"
_OPENAI_URL = "https://api.openai.com/v1"
_GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
_HOST_PROVIDERS = {
    "api.openai.com": "openai",
    "openrouter.ai": "openrouter",
    "generativelanguage.googleapis.com": "gemini",
    "api.deepseek.com": "deepseek",
}
_ROUTER_NAMESPACES = {
    entry["id"].split("/", 1)[0] for entry in CATALOG["providers"]["openrouter"]
}


def _group(role: str) -> str | None:
    if role in {"designer", "planner"}:
        return None  # The designer is configured separately from helper models.
    return "vision" if role in {"critic", "ingest"} else "text"


def provider_for_role(settings: Any, model: str, role: str) -> str:
    """Preserve per-role CLI pins. Shared text/vision selectors apply to automatic roles."""
    anthropic_url = getattr(settings, "anthropic_base_url", "") or ""
    anthropic_on_router = endpoint_provider(anthropic_url) == "openrouter"
    group = _group(role)
    selected = getattr(settings, f"{role}_provider", None)
    if not selected or selected == "auto":
        selected = group and getattr(settings, f"{group}_model_provider", None)
    if selected and selected != "auto":
        if selected == "anthropic" and (
            anthropic_on_router
            or not (getattr(settings, "anthropic_api_key", None)
                    or getattr(settings, "anthropic_auth_token", None))
        ):
            raise RuntimeError("Direct Anthropic requires an Anthropic credential")
        return selected
    namespace, separator, _ = model.partition("/")
    if separator and namespace in _ROUTER_NAMESPACES and getattr(settings, "openrouter_api_key", None):
        if namespace == "anthropic" and anthropic_on_router:
            return "anthropic"  # Legacy OpenRouter Messages endpoint.
        return "openrouter"
    if model.startswith(("claude-", "anthropic/", "aws.claude", "vertex.claude")):
        return "anthropic"
    if model.startswith("gemini-") and getattr(settings, "gemini_api_key", None):
        return "gemini"
    if model.startswith(("gpt-", "o1", "o3", "o4")) and getattr(settings, "openai_api_key", None):
        return "openai"
    return "openai_compat"


def endpoint_provider(base_url: str) -> str:
    return _HOST_PROVIDERS.get(urlsplit(base_url).hostname, "custom_openai")


def openai_endpoint(
    settings: Any, model: str, role: str, *,
    base_url: str | None = None, api_key: str | None = None,
    provider: str | None = None,
) -> tuple[str, str, str]:
    """Keep each explicit endpoint paired with its own credential."""
    selected = provider or provider_for_role(settings, model, role)
    compat_url = getattr(settings, "openai_compat_base_url", None) or _OPENROUTER_URL
    compat_key = getattr(settings, "openai_compat_api_key", None)
    compat_provider = endpoint_provider(compat_url)
    if base_url or api_key:
        url, key = base_url or compat_url, api_key or compat_key
    elif selected == "gemini":
        url, key = _GEMINI_URL, getattr(settings, "gemini_api_key", None)
    elif selected == "openai":
        url, key = _OPENAI_URL, getattr(settings, "openai_api_key", None)
        if not key and compat_provider == "openai":
            key = compat_key
    elif selected == "openrouter":
        url, key = _OPENROUTER_URL, getattr(settings, "openrouter_api_key", None)
        if not key and compat_provider == "openrouter":
            key = compat_key
    elif selected == "custom_openai":
        # Legacy settings also stored the OpenAI or OpenRouter credential in
        # openai_compat_api_key when no custom service had been configured.
        url, key = compat_url, getattr(settings, "custom_openai_api_key", compat_key)
        if not key and compat_provider not in {"openai", "openrouter"}:
            key = compat_key
        if not key:
            raise RuntimeError("No credential configured for custom_openai")
    else:
        url, key = compat_url, compat_key
        if compat_provider == "openrouter" and not key:
            key = getattr(settings, "openrouter_api_key", None)
    provider = endpoint_provider(url)
    if not key and provider == "openrouter":
        if endpoint_provider(getattr(settings, "anthropic_base_url", "") or "") == "openrouter":
            key = getattr(settings, "anthropic_api_key", None)
    if not key:
        raise RuntimeError(f"No credential configured for {provider} ({role} model {model!r})")
    if provider == "openai":
        model = model.removeprefix("openai/")
    elif provider == "gemini":
        model = model.removeprefix("google/")
    elif provider == "deepseek":
        model = model.removeprefix("deepseek/")
    return model, url, key


def reasoning_effort(settings: Any, role: str, provider: str, model: str) -> str | None:
    group = _group(role)
    requested = group and getattr(settings, f"{group}_reasoning_effort", None)
    supported = model_efforts(provider, model)
    if not requested or requested == "auto":
        return "high" if "high" in supported else None
    if requested not in supported:
        choices = ", ".join(supported) or "no verified effort settings"
        raise ValueError(
            f"Unsupported reasoning effort {requested!r} for {provider}/{model} "
            f"({role}). Supported: {choices}."
        )
    return requested


def anthropic_reasoning(effort: str | None, thinking_budget: int = 0) -> dict[str, Any]:
    if effort:
        # Current Claude models reject manual budgets and the interleaved beta.
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
    if thinking_budget > 0:
        return {"thinking": {"type": "enabled", "budget_tokens": thinking_budget}}
    return {}


def chat_reasoning(provider: str, effort: str | None, thinking_budget: int) -> dict[str, Any]:
    """Return SDK kwargs. Only OpenRouter understands its routing and reasoning objects."""
    if provider == "openrouter":
        extra: dict[str, Any] = {}
        ignored = [name.strip() for name in os.getenv("OPENROUTER_PROVIDER_IGNORE", "").split(",")
                   if name.strip()]
        if ignored:
            extra["provider"] = {"ignore": ignored}
        if effort:
            extra["reasoning"] = {"effort": effort}
            extra.setdefault("provider", {})["require_parameters"] = True
        elif thinking_budget > 0:
            extra["reasoning"] = {"max_tokens": thinking_budget}
        return {"extra_body": extra} if extra else {}
    if provider == "deepseek" and effort:
        if effort == "none":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"reasoning_effort": effort, "extra_body": {"thinking": {"type": "enabled"}}}
    return {"reasoning_effort": effort} if effort else {}
