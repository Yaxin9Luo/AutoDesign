"""Academic identity allowlist lookups.

The tracked allowlist maps academic entities (venues, institutions, labs,
companies) to their official domains. ``fetch_brand_asset`` uses it to decide
which hosts an explicit logo URL may come from. This module does not perform
web search.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..config import REPO_ROOT


ALLOWLIST_PATH = REPO_ROOT / "assets" / "academic_identity" / "allowlist.json"


def load_academic_identity_allowlist(path: Path | None = None) -> dict[str, Any]:
    """Load the tracked academic identity allowlist."""

    allowlist_path = path or ALLOWLIST_PATH
    try:
        with Path(allowlist_path).open("r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": 1, "rules": []}
    except Exception:
        return {"version": 1, "rules": []}
    if not isinstance(data, dict):
        return {"version": 1, "rules": []}
    rules = [rule for rule in (data.get("rules") or []) if isinstance(rule, dict)]
    data["rules"] = rules
    return data


def find_allowlist_rule(
    entity_name: Any,
    *,
    role: Any = None,
    allowlist: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return the best allowlist rule for an entity label."""

    entity_key = _entity_key(entity_name)
    if not entity_key:
        return None
    role_text = _normalize_identity_role(role)
    data = allowlist or load_academic_identity_allowlist()
    best: tuple[int, dict[str, Any]] | None = None
    for rule in data.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        if role_text and not _roles_compatible(role_text, str(rule.get("role") or "").lower()):
            continue
        aliases = [
            rule.get("entity_name"),
            *(rule.get("aliases") or []),
        ]
        alias_scores = [
            _alias_match_score(entity_name, alias)
            for alias in aliases
        ]
        alias_scores = [score for score in alias_scores if score > 0]
        if not alias_scores:
            continue
        score = max(alias_scores)
        if role_text and _normalize_identity_role(rule.get("role")) == role_text:
            score += 50
        if best is None or score > best[0]:
            best = (score, rule)
    return best[1] if best else None


def _roles_compatible(entity_role: str, rule_role: str) -> bool:
    entity_role = _normalize_identity_role(entity_role)
    rule_role = _normalize_identity_role(rule_role)
    if not entity_role or not rule_role:
        return True
    if entity_role == rule_role:
        return True
    compatible = {
        "venue": {"venue", "publisher", "society", "source"},
        "source": {"venue", "publisher", "society", "source"},
        "publisher": {"venue", "publisher", "society", "source"},
        "institution": {"institution", "lab", "company"},
        "lab": {"institution", "lab", "company"},
        "company": {"institution", "lab", "company"},
        "project": {"project"},
    }
    return rule_role in compatible.get(entity_role, {entity_role})


def _normalize_identity_role(role: Any) -> str:
    text = str(role or "").strip().lower().replace("-", "_")
    aliases = {
        "affiliation": "institution",
        "university": "institution",
        "college": "institution",
        "school": "institution",
        "institute": "institution",
        "laboratory": "lab",
        "research_lab": "lab",
        "conference": "venue",
        "workshop": "venue",
        "journal": "publisher",
        "publisher_journal": "publisher",
        "archive": "source",
        "preprint": "source",
        "repository": "source",
        "org": "society",
        "organization": "society",
        "association": "society",
    }
    return aliases.get(text, text)


def _alias_match_score(entity_name: Any, alias: Any) -> int:
    entity_raw = str(entity_name or "")
    alias_raw = str(alias or "")
    entity_key = _entity_key(entity_raw)
    alias_key = _entity_key(alias_raw)
    if not entity_key or not alias_key:
        return 0
    if entity_key == alias_key:
        return 100 + len(alias_key)
    entity_tokens = [
        _entity_key(token)
        for token in re.split(r"[^A-Za-z0-9]+", entity_raw)
        if _entity_key(token)
    ]
    if len(alias_key) <= 3:
        return 80 + len(alias_key) if alias_key in entity_tokens else 0
    if alias_key in entity_tokens:
        return 90 + len(alias_key)
    if len(alias_key) >= 6 and (entity_key.startswith(alias_key) or alias_key in entity_key):
        return 40 + len(alias_key)
    return 0


def host_allowed_for_identity_url(
    hostname: str,
    *,
    entity_name: Any = "",
    role: Any = None,
    allowlist: dict[str, Any] | None = None,
) -> bool:
    """Return whether ``hostname`` is covered by the identity allowlist."""

    host = str(hostname or "").lower().strip(".")
    if not host:
        return False
    data = allowlist or load_academic_identity_allowlist()
    rule = find_allowlist_rule(entity_name, role=role, allowlist=data) if entity_name else None
    rules = [rule] if rule else [item for item in data.get("rules") or [] if isinstance(item, dict)]
    for item in rules:
        domains = _rule_domains(item, include_asset_domains=True)
        if any(_host_matches(host, domain) for domain in domains):
            return True
    return False


def _rule_domains(rule: dict[str, Any], *, include_asset_domains: bool = False) -> list[str]:
    domains = [str(item).lower().strip(".") for item in (rule.get("official_domains") or []) if str(item).strip()]
    if include_asset_domains:
        domains.extend(
            str(item).lower().strip(".")
            for item in (rule.get("allowed_asset_domains") or [])
            if str(item).strip()
        )
    return domains


def _host_matches(hostname: str, domain: str) -> bool:
    host = hostname.lower().strip(".")
    dom = domain.lower().strip(".")
    return bool(dom) and (host == dom or host.endswith("." + dom))


def _entity_key(value: Any) -> str:
    text = re.sub(r"\b20\d{2}\b", "", str(value or "").lower())
    return re.sub(r"[^a-z0-9]+", "", text)
