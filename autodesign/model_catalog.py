"""Curated offline defaults shared by the web settings and the Python runtime."""
from __future__ import annotations

import json
from pathlib import Path

CATALOG = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
DEFAULTS: dict[str, str] = CATALOG["defaults"]


def model_efforts(provider: str, model: str) -> tuple[str, ...]:
    """Return only levels supported by this transport and exact model ID."""
    if provider == "deepseek":
        provider = "custom_openai"
    group = CATALOG["providers"].get(provider, CATALOG["harnesses"].get(provider, []))
    return next((tuple(item["efforts"]) for item in group if item["id"] == model), ())


def coding_effort(harness: str, model: str, requested: str | None) -> str | None:
    """Don't guess the capability of an unknown CLI or private model alias."""
    supported = model_efforts(harness, model)
    if not requested or requested == "auto":
        if supported:
            return "high" if "high" in supported else None
        if harness == "claude" and model in {"", "opus", "sonnet"}:
            return "high"
        return None
    if not model and harness in {"codex", "claude"} and requested in {"low", "medium", "high", "xhigh"}:
        return requested
    if requested not in supported:
        raise ValueError(f"Unsupported reasoning effort {requested!r} for {harness}/{model or 'default'}")
    return requested


def codex_model_args(model: str | None, requested: str | None) -> list[str]:
    args = ["--model", model] if model else []
    effort = coding_effort("codex", model or "", requested)
    if effort:
        args.extend(["-c", f'model_reasoning_effort="{effort}"'])
    return args


def claude_effort_args(model: str | None, requested: str | None) -> list[str]:
    effort = coding_effort("claude", model or "", requested)
    return ["--effort", effort] if effort else []
