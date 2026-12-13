"""Single-turn JSON document ingest using the same model transports as the agents.

This module owns image preparation, ingest timeouts and retries, and JSON parsing.
The agent backends own provider routing, credentials and wire formats.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from ..llm_backend import AnthropicBackend, OpenAICompatBackend
from ..llm_requests import provider_for_role
from ..run_control import CancellationToken
from .logging import log


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _status_code(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def _is_rate_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        _status_code(exc) == 429
        or "429" in msg
        or "rate limit" in msg
        or "too many requests" in msg
        or "请求次数超过限制" in str(exc)
    )


def _is_retryable_vlm_error(exc: Exception) -> bool:
    if _is_rate_limit_error(exc):
        return True
    code = _status_code(exc)
    if code in {408, 409, 425, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return (
        "timeout" in msg
        or "timed out" in msg
        or "temporarily unavailable" in msg
        or "connection error" in msg
        or "connection reset" in msg
        or "unexpected_eof" in msg
    )


def _retry_after_s(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        val = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:
        return None
    if not val:
        return None
    try:
        return max(0.0, float(val))
    except ValueError:
        return None


def _retry_delay_s(exc: Exception, attempt: int) -> float:
    max_delay = _float_env("INGEST_VLM_RETRY_MAX_SLEEP_S", 300.0)
    retry_after = _retry_after_s(exc)
    if retry_after is not None:
        return min(retry_after, max_delay)
    if _is_rate_limit_error(exc):
        base = _float_env("INGEST_VLM_RATE_LIMIT_SLEEP_S", 65.0)
    else:
        base = _float_env("INGEST_VLM_RETRY_BASE_S", 2.0)
    return min(max_delay, base * (2 ** max(0, attempt - 1)))


# ────────────────────────── data types ────────────────────────────────

@dataclass(frozen=True)
class VlmImage:
    """One image attachment for a VLM call.

    `data` is the raw bytes on disk; `media_type` is the MIME we report
    to the model (it's fine if the bytes are actually JPEG but we say
    "image/png" — both providers sniff).
    """
    data: bytes
    media_type: str = "image/png"

    @classmethod
    def from_path(cls, path: Path) -> "VlmImage":
        mt = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
        return cls(data=path.read_bytes(), media_type=mt)


def _prepare_images_for_transport(images: list[VlmImage]) -> list[VlmImage]:
    """Bound VLM request body size without touching source artifacts.

    Ingest sometimes extracts native PDF rasters that are far larger than a
    single-turn caption/classification request needs. Sending those losslessly
    can trip OpenRouter/OpenAI-compatible 413 limits. We keep the on-disk crop
    unchanged for poster use and only compress the bytes attached to the VLM.
    """
    max_edge = max(256, _int_env("INGEST_VLM_MAX_IMAGE_EDGE", 1600))
    max_bytes = max(128_000, _int_env("INGEST_VLM_MAX_IMAGE_BYTES", 1_500_000))
    quality = min(95, max(35, _int_env("INGEST_VLM_JPEG_QUALITY", 82)))
    prepared: list[VlmImage] = []
    for idx, img in enumerate(images):
        if len(img.data) <= max_bytes:
            try:
                with Image.open(BytesIO(img.data)) as src:
                    w, h = src.size
                if max(w, h) <= max_edge:
                    prepared.append(img)
                    continue
            except (UnidentifiedImageError, OSError, ValueError):
                prepared.append(img)
                continue
        try:
            prepared.append(
                _compress_vlm_image(
                    img,
                    idx=idx,
                    max_edge=max_edge,
                    max_bytes=max_bytes,
                    quality=quality,
                )
            )
        except Exception as exc:
            log(
                "vlm.image.downsample_failed",
                index=idx,
                media_type=img.media_type,
                bytes=len(img.data),
                error=str(exc)[:240],
            )
            prepared.append(img)
    return prepared


def _compress_vlm_image(
    img: VlmImage,
    *,
    idx: int,
    max_edge: int,
    max_bytes: int,
    quality: int,
) -> VlmImage:
    with Image.open(BytesIO(img.data)) as src:
        original_size = src.size
        work = src.convert("RGBA") if src.mode in {"RGBA", "LA", "P"} else src.convert("RGB")
        if work.mode == "RGBA":
            bg = Image.new("RGBA", work.size, (255, 255, 255, 255))
            bg.alpha_composite(work)
            work = bg.convert("RGB")
        if max(work.size) > max_edge:
            work.thumbnail((max_edge, max_edge), Image.LANCZOS)

        out = BytesIO()
        q = quality
        while True:
            out.seek(0)
            out.truncate(0)
            work.save(out, format="JPEG", quality=q, optimize=True, progressive=True)
            if out.tell() <= max_bytes or q <= 45:
                break
            q = max(45, q - 8)

        data = out.getvalue()
        if len(img.data) <= max_bytes and len(data) >= len(img.data):
            log(
                "vlm.image.downsample_skipped",
                index=idx,
                media_type=img.media_type,
                original_size=f"{original_size[0]}x{original_size[1]}",
                original_bytes=len(img.data),
                reason="compressed_payload_not_smaller",
            )
            return img
        log(
            "vlm.image.downsampled",
            index=idx,
            original_media_type=img.media_type,
            original_size=f"{original_size[0]}x{original_size[1]}",
            original_bytes=len(img.data),
            media_type="image/jpeg",
            size=f"{work.size[0]}x{work.size[1]}",
            bytes=len(data),
            quality=q,
        )
        return VlmImage(data=data, media_type="image/jpeg")


# ────────────────────────── public API ────────────────────────────────

def vlm_call_json(
    *,
    settings,  # `config.Settings` — typed loosely to avoid import cycle
    model: str,
    system: str,
    user_text: str,
    images: list[VlmImage] | None = None,
    max_tokens: int = 4096,
    timeout_s: float | None = None,
    max_retries: int | None = None,
    cancellation_token: CancellationToken | None = None,
) -> dict[str, Any]:
    """Single-turn "describe these images as JSON" request.

    Routes to the Anthropic SDK or OpenAI SDK based on `model`. The
    prompt is expected to ask for a fenced ```json ...``` block; we
    parse that out and return the dict. Raises `RuntimeError` on
    non-JSON output.
    """
    _raise_if_cancelled(cancellation_token, "vlm.before_prepare")
    images = _prepare_images_for_transport(images or [])
    provider = _provider_for_model(model, settings=settings)
    timeout_s = timeout_s or getattr(settings, "ingest_http_timeout", 600.0)

    log("vlm.request", model=model, provider=provider,
        n_images=len(images), timeout_s=timeout_s)

    if max_retries is None:
        max_retries = _int_env("INGEST_VLM_MAX_RETRIES", 3)
    max_retries = max(0, int(max_retries))
    max_attempts = max_retries + 1
    text = ""
    for attempt in range(1, max_attempts + 1):
        _raise_if_cancelled(cancellation_token, "vlm.retry.before_request")
        try:
            if provider == "anthropic":
                text = _call_anthropic(
                    settings=settings, model=model, system=system,
                    user_text=user_text, images=images,
                    max_tokens=max_tokens, timeout_s=timeout_s,
                    cancellation_token=cancellation_token,
                )
            else:
                text = _call_openai(
                    settings=settings, model=model, system=system,
                    user_text=user_text, images=images,
                    max_tokens=max_tokens, timeout_s=timeout_s,
                    cancellation_token=cancellation_token,
                )
            _raise_if_cancelled(cancellation_token, "vlm.retry.after_request")
            break
        except Exception as e:
            _raise_if_cancelled(cancellation_token, "vlm.retry.after_error")
            if attempt >= max_attempts or not _is_retryable_vlm_error(e):
                raise
            delay_s = _retry_delay_s(e, attempt)
            log(
                "vlm.retry",
                model=model,
                provider=provider,
                attempt=attempt,
                max_attempts=max_attempts,
                delay_s=round(delay_s, 1),
                error=str(e)[:400],
            )
            if cancellation_token is None:
                time.sleep(delay_s)
            elif cancellation_token.wait(delay_s):
                cancellation_token.raise_if_cancelled("vlm.retry.wait")

    _raise_if_cancelled(cancellation_token, "vlm.before_parse")
    return _parse_json_block(text)


# ────────────────────────── internals ─────────────────────────────────

def _provider_for_model(model: str, *, settings: Any | None = None) -> str:
    provider = provider_for_role(settings, model, "ingest")
    return "anthropic" if provider == "anthropic" else "openai"


def _call_backend(
    backend_class: type[AnthropicBackend] | type[OpenAICompatBackend],
    *,
    settings,
    model: str,
    system: str,
    user_text: str,
    images: list[VlmImage],
    max_tokens: int,
    timeout_s: float,
    cancellation_token: CancellationToken | None = None,
) -> str:
    _raise_if_cancelled(cancellation_token, "vlm.before_request")
    backend = backend_class(settings, model, role="ingest")
    message: dict[str, Any] = {"role": "user", "content": user_text}
    for index, img in enumerate(images):
        image_message = backend.vision_user_message(
            image_b64=base64.standard_b64encode(img.data).decode("ascii"),
            media_type=img.media_type,
            text=user_text if index == 0 else "",
        )
        if index == 0:
            message = image_message
        else:
            message["content"].extend(
                block for block in image_message["content"]
                if block["type"] not in {"text", "input_text"}
            )
    # Only vlm_call_json retries. Nested retries multiply the user's limit.
    return backend.create_turn(
        system=system, messages=[message], tools=[], max_tokens=max_tokens,
        max_attempts=1, timeout_s=timeout_s, cancellation_token=cancellation_token,
    ).text


_call_anthropic = partial(_call_backend, AnthropicBackend)
_call_openai = partial(_call_backend, OpenAICompatBackend)


def _raise_if_cancelled(
    cancellation_token: CancellationToken | None,
    phase: str,
) -> None:
    if cancellation_token is not None:
        cancellation_token.raise_if_cancelled(phase)


def _parse_json_block(text: str) -> dict[str, Any]:
    """Accept a fenced ```json ...``` block OR a raw JSON object."""
    m = _JSON_BLOCK_RE.search(text)
    payload = m.group(1) if m else text.strip()
    try:
        value = json.loads(payload)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"VLM returned non-JSON: {e}; got {text[:300]!r}"
        )
    if not isinstance(value, dict):
        raise RuntimeError(f"VLM returned JSON but not a dict: {type(value).__name__}")
    return value
