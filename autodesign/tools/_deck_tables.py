"""Prepare editable table panels before rendering slide previews and PowerPoint."""

from __future__ import annotations

from copy import copy
from math import ceil
from typing import Any

from ..schema import LayerNode, SafeZone
from ..util.deck_planner import parse_explicit_slide_count, parse_slide_count_range
from ..util.logging import log

MAX_TABLE_COLUMNS = 8


def table_data(node: Any) -> tuple[list[str], list[list[str]], list[str]]:
    """Promote an implicit header and preserve even cells beyond a short header."""
    rows = list(getattr(node, "rows", None) or [])
    headers = getattr(node, "headers", None) or (rows.pop(0) if rows else [])
    rules = getattr(node, "col_highlight_rule", None) or []
    width = max(len(headers), max((len(row) for row in rows), default=0))

    def pad(row: list[str]) -> list[str]:
        return [str(v) for v in row] + [""] * (width - len(row))

    return pad(headers), [pad(row) for row in rows], pad(rules[:width]) if rules else []


def _slide_limit(spec: Any, ctx: Any, count: int) -> int | None:
    plan = (getattr(ctx, "state", None) or {}).get("deck_plan") or {}
    if hasattr(plan, "model_dump"):
        plan = plan.model_dump()
    if plan.get("lock_level") in {"hard", "soft"} and plan.get("slide_count"):
        return count
    brief = getattr(spec, "brief", "") or ""
    if parse_explicit_slide_count(brief) is not None:
        return count
    bounds = parse_slide_count_range(brief)
    if not bounds and plan.get("source") == "explicit_user_range":
        bounds = plan.get("count_range")
    return int(bounds[-1]) if bounds else None


def paginate_wide_tables(spec: Any, ctx: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Split columns only when we can preserve the slide count and annotations.

    Work on copies so revising the source deck never loses a column or acquires
    a second set of continuation slides. The first column identifies each row.
    """
    graph = list(spec.layer_graph or [])
    slides = [n for n in graph if getattr(n, "kind", None) == "slide"]
    count = len(slides)
    limit = _slide_limit(spec, ctx, count)
    used = {getattr(n, "layer_id", None) for n in graph}
    used.update(getattr(c, "layer_id", None) for s in slides for c in (getattr(s, "children", None) or []))

    def unique(name: str) -> str:
        candidate = name
        i = 1
        while candidate in used:
            i += 1
            candidate = f"{name}_{i}"
        used.add(candidate)
        return candidate

    sw = int(spec.canvas.get("w_px") or 1920)
    sh = int(spec.canvas.get("h_px") or 1080)
    warnings = []
    output = []
    for slide in graph:
        if getattr(slide, "kind", None) != "slide":
            output.append(slide)
            continue
        children = list(getattr(slide, "children", None) or [])
        annotated = {getattr(c, "anchor_layer_id", None) for c in children if c.kind == "callout"}
        continuations = []
        for idx, table in enumerate(children):
            if table.kind != "table":
                continue
            if len(getattr(table, "headers", None) or []) <= MAX_TABLE_COLUMNS and all(
                len(row) <= MAX_TABLE_COLUMNS for row in (getattr(table, "rows", None) or [])
            ):
                continue
            headers, rows, rules = table_data(table)
            parts = ceil((len(headers) - 1) / (MAX_TABLE_COLUMNS - 1))
            if table.layer_id in annotated or (limit is not None and count + parts - 1 > limit):
                warning = {
                    "slide_id": slide.layer_id, "layer_id": table.layer_id,
                    "column_count": len(headers), "action": "kept_all_columns",
                    "reason": "anchored_table" if table.layer_id in annotated else "fixed_slide_count",
                }
                warnings.append(warning)
                log("pptx.table.wide", **warning)
                continue
            # Balance panels so a ninth column does not get a slide to itself.
            for part in range(parts):
                start = 1 + (len(headers) - 1) * part // parts
                stop = 1 + (len(headers) - 1) * (part + 1) // parts
                panel = copy(table)
                panel.headers = headers[:1] + headers[start:stop]
                panel.rows = [row[:1] + row[start:stop] for row in rows]
                panel.col_highlight_rule = rules[:1] + rules[start:stop]
                panel.src_path = None  # A cached image shows the unsplit table.
                if part == 0:
                    children[idx] = panel
                    continue
                panel.layer_id = unique(f"{table.layer_id}_part{part + 1}")
                panel.bbox = SafeZone(x=sw // 20, y=sh // 5, w=sw * 9 // 10, h=sh * 7 // 10)
                title = f"{table.name} (continued {part + 1}/{parts})"
                continuations.append(LayerNode(
                    layer_id=unique(f"{slide.layer_id}_{panel.layer_id}"), name=title,
                    kind="slide", role="content_with_table", z_index=slide.z_index,
                    children=[LayerNode(
                        layer_id=unique(f"{panel.layer_id}_title"), name="Title", kind="text",
                        text=title, z_index=2, font_size_px=max(16, sh // 20), font_weight=700,
                        bbox=SafeZone(x=sw // 20, y=sh // 20, w=sw * 9 // 10, h=sh // 10),
                    ), panel],
                ))
            count += parts - 1
        if continuations:
            slide = copy(slide)
            slide.children = children
        output.extend([slide, *continuations])
    if len(output) == len(graph):
        return spec, warnings
    expanded = copy(spec)
    expanded.layer_graph = output
    return expanded, warnings
