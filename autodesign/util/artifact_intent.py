"""Shared with the web client. Prefer declared outputs to topics and source formats."""

import json
import re
from pathlib import Path

_RULES = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
_DIRECTIVE = re.compile(_RULES["directive"], re.MULTILINE)


def _matcher(formats: dict[str, str], prefix: str = "") -> re.Pattern[str]:
    choices = "|".join(f"(?P<{name}>{pattern})" for name, pattern in formats.items())
    return re.compile(f"(?:{prefix})(?:{choices})")


_MATCHERS = [
    *(_matcher(_RULES["formats"], prefix) for prefix in _RULES["outputs"]),
    _matcher(_RULES["formats"]),
    _matcher(_RULES["fallbacks"]),
]


def current_request_text(text: str) -> str:
    return text.rsplit(_RULES["currentRequest"], 1)[-1]


def infer_artifact_type(brief: str) -> str | None:
    text = current_request_text((brief or "").lower())
    directive = _DIRECTIVE.search(text)
    if directive:
        return directive.group(1)
    compact = " ".join(text.split())
    for matcher in _MATCHERS:
        match = matcher.search(compact)
        if match:
            return match.lastgroup
    return None
