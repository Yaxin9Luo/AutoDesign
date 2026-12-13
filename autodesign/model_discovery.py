"""User-initiated provider discovery. Do not cache account-specific model lists."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx


class ModelDiscoveryError(RuntimeError):
    pass


def discover_models(provider: str, config: dict[str, str]) -> list[str]:
    """Read only request-supplied configuration, never server credentials."""
    headers = {"Accept": "application/json"}
    params: dict[str, str] = {}
    if provider == "openrouter":
        base = "https://openrouter.ai/api/v1"
        key = config.get("OPENROUTER_API_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
    elif provider in {"openai", "custom_openai"}:
        custom = provider == "custom_openai"
        base = config.get("OPENAI_COMPAT_BASE_URL", "") if custom else "https://api.openai.com/v1"
        key = config.get("OPENAI_COMPAT_API_KEY" if custom else "OPENAI_API_KEY")
        headers["Authorization"] = f"Bearer {key}"
    elif provider == "anthropic":
        base = config.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        key = config.get("ANTHROPIC_API_KEY")
        headers.update({"x-api-key": key or "", "anthropic-version": "2023-06-01"})
        params["limit"] = "100"
    elif provider == "gemini":
        base = "https://generativelanguage.googleapis.com/v1beta"
        key = config.get("GEMINI_API_KEY")
        headers["x-goog-api-key"] = key or ""
        params["pageSize"] = "100"
    else:
        raise ValueError("Unknown model provider.")
    if not key and provider != "openrouter":
        raise ValueError("Enter the selected provider's credential to refresh its models.")
    url = urlsplit(base)
    if (url.scheme not in {"https", "http"} or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("Invalid model provider base URL.")

    ids: set[str] = set()
    try:
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            for _ in range(20):
                response = client.get(f"{base.rstrip('/')}/models", headers=headers, params=params)
                response.raise_for_status()
                payload = response.json()
                rows = payload.get("models" if provider == "gemini" else "data") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    raise ModelDiscoveryError("The provider returned an invalid model list.")
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    name = row.get("name" if provider == "gemini" else "id")
                    if isinstance(name, str) and name.strip():
                        ids.add(name.removeprefix("models/") if provider == "gemini" else name)
                if provider == "gemini" and payload.get("nextPageToken"):
                    params["pageToken"] = payload["nextPageToken"]
                elif provider == "anthropic" and payload.get("has_more") and payload.get("last_id"):
                    params["after_id"] = payload["last_id"]
                else:
                    return sorted(ids)
    except (httpx.HTTPError, ValueError, UnicodeError) as exc:
        # Do not echo upstream payloads, headers or user-supplied URLs.
        raise ModelDiscoveryError("Could not retrieve models from the selected provider.") from exc
    raise ModelDiscoveryError("The provider returned too many pages of models.")
