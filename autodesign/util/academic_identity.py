"""Academic identity asset state for paper posters.

Helpers for the ``academic_identity_assets`` run-state payload: a small,
provenance-carrying list of logo/badge assets that the planner can place in
the title band. ``fetch_brand_asset`` adds assets to it and resolves them.
"""

from __future__ import annotations

import re
from typing import Any


def find_identity_asset(identity_assets: dict[str, Any] | None, asset_id: str) -> dict[str, Any] | None:
    """Find an identity asset by asset id, rendered layer id, label, or entity."""

    query = _lookup_key(asset_id)
    if not query:
        return None
    state = identity_assets if isinstance(identity_assets, dict) else {}
    for asset in state.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        keys = {
            _lookup_key(asset.get("asset_id")),
            _lookup_key(asset.get("rendered_layer_id")),
            _lookup_key(asset.get("label")),
            _lookup_key(asset.get("entity_name")),
        }
        if query in keys:
            return asset
    return None


def append_identity_asset(
    identity_assets: dict[str, Any] | None,
    asset: dict[str, Any],
) -> dict[str, Any]:
    """Return identity state with ``asset`` added or replaced by asset_id."""

    state = dict(identity_assets or {})
    state.setdefault("kind", "academic_identity_assets")
    state.setdefault("version", 1)
    assets = [item for item in (state.get("assets") or []) if isinstance(item, dict)]
    asset_id = str(asset.get("asset_id") or "")
    assets = [item for item in assets if str(item.get("asset_id") or "") != asset_id]
    entity_key = _entity_key(asset.get("entity_name"))
    if entity_key and asset.get("asset_type") == "image":
        assets = [
            item for item in assets
            if not (
                item.get("asset_type") == "text_badge"
                and _entity_key(item.get("entity_name")) == entity_key
            )
        ]
    assets.append(asset)
    state["assets"] = assets
    policy = state.setdefault("placement_policy", {})
    if isinstance(policy, dict):
        policy.setdefault("slot_id", "title_meta")
        policy.setdefault("allowed_regions", ["top_left", "top_right"])
        policy.setdefault("max_total_area_ratio", 0.03)
        policy.setdefault("max_asset_area_ratio", 0.012)
        policy.setdefault("max_band_height_ratio", 0.16)
        policy.setdefault("min_clearance_px", 24)
        policy.setdefault("fallback", "editable_text_badge")
    return refresh_identity_asset_metrics(state)


def refresh_identity_asset_metrics(identity_assets: dict[str, Any] | None) -> dict[str, Any]:
    """Refresh derived identity asset counts without dropping other metrics."""

    state = dict(identity_assets or {})
    assets = [item for item in (state.get("assets") or []) if isinstance(item, dict)]
    metrics = dict(state.get("metrics") or {})
    metrics.update({
        "identity_asset_count": len(assets),
        "safe_to_place_count": sum(1 for item in assets if item.get("safe_to_place")),
        "image_asset_count": sum(1 for item in assets if item.get("asset_type") == "image"),
        "text_badge_count": sum(1 for item in assets if item.get("asset_type") == "text_badge"),
    })
    state["metrics"] = metrics
    return state


def _entity_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _lookup_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9_:-]+", "", str(value or "").lower())
