"""Shared slide-space geometry for deck annotations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Callout:
    node: Any
    box: Box
    connector: tuple[int, int, int, int] | None = None


def resolve_callout(node: Any, anchor: Box, slide_w: int, slide_h: int) -> Callout | None:
    """Resolve the saved region once and omit targets outside their anchor."""
    ax, ay, aw, ah = anchor
    region = getattr(node, "callout_region", None)
    if region is None:
        x, y, w, h = anchor
    else:
        x, y, w, h = region.x, region.y, region.w, region.h
        if getattr(region, "space", "anchor") == "anchor":
            x += ax
            y += ay
    if (max(x, ax, 0) >= min(x + w, ax + aw, slide_w)
            or max(y, ay, 0) >= min(y + h, ay + ah, slide_h)):
        return None
    w, h = min(w, slide_w - x), min(h, slide_h - y)
    if getattr(node, "callout_style", None) != "label":
        return Callout(node, (x, y, w, h))

    text = (getattr(node, "callout_text", None) or "").strip()
    lw = min(slide_w, max(80, len(text) * 11 + 24))
    lh = min(slide_h, 36)
    # Try the four adjacent positions before falling back inside the slide.
    positions = ((x + w + 8, y), (x, y + h + 8), (x - lw - 8, y), (x, y - lh - 8))
    lx, ly = next(
        ((left, top) for left, top in positions
         if 0 <= left <= slide_w - lw and 0 <= top <= slide_h - lh),
        (min(x, slide_w - lw), min(y, slide_h - lh)),
    )
    connector = None
    if getattr(node, "arrow", False):
        cx, cy = lx + lw // 2, ly + lh // 2
        tx, ty = max(x, min(cx, x + w)), max(y, min(cy, y + h))
        # Stop at the near edge of the label instead of crossing its text.
        sx, sy = max(lx, min(tx, lx + lw)), max(ly, min(ty, ly + lh))
        if (sx, sy) != (tx, ty):
            connector = (sx, sy, tx, ty)
    return Callout(node, (lx, ly, lw, lh), connector)


def layout_callouts(
    nodes: list[Any],
    anchors: dict[str, Box | None],
    slide_id: str,
    slide_w: int,
    slide_h: int,
) -> tuple[list[Callout], list[dict[str, Any]]]:
    """A missing ID, a nonvisual sibling and a bad region require different repairs."""
    placed: list[Callout] = []
    warnings: list[dict[str, Any]] = []
    for node in nodes:
        anchor_id = getattr(node, "anchor_layer_id", None)
        if not anchor_id:
            reason = "no_anchor_layer_id"
        elif anchor_id not in anchors:
            reason = "anchor_not_on_slide"
        elif (anchor := anchors[anchor_id]) is None:
            reason = "anchor_kind_not_placeable"
        else:
            resolved = resolve_callout(node, anchor, slide_w, slide_h)
            if resolved is not None:
                placed.append(resolved)
                continue
            reason = "region_outside_anchor_bbox"
        warnings.append({
            "slide_id": slide_id,
            "callout_layer_id": getattr(node, "layer_id", None) or "?",
            "anchor_layer_id": anchor_id,
            "reason": reason,
        })
    return placed, warnings
