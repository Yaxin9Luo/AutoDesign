"""Verify annotation coordinates and column preservation in actual exports."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from autodesign.design_spec_persistence import commit_design_spec_revision
from autodesign.schema import DesignSpec, LayerNode
from autodesign.tools import ToolContext
from autodesign.tools.apply_design_ops import apply_design_ops
from autodesign.tools.composite import _detect_orphan_callouts, composite
from autodesign.tools.deck_html_renderer import write_html_first_deck
from autodesign.tools.frame_renderer import write_deck_html
from autodesign.tools.pptx_renderer import PX_TO_EMU, write_pptx, write_pptx_hybrid
from autodesign.util.html_artifact import canonicalize_design_spec


def _context(root: Path) -> ToolContext:
    return ToolContext(
        settings=SimpleNamespace(
            fonts={"Inter": "unavailable.ttf"}, fonts_dir=root, default_text_font="Inter",
        ),
        run_dir=root, layers_dir=root, run_id="test-deck",
    )


def _deck(cols: int = 3, mode: str = "editable") -> DesignSpec:
    return DesignSpec.model_validate({
        "brief": "Benchmark results", "artifact_type": "deck", "deck_export_mode": mode,
        "canvas": {"w_px": 1920, "h_px": 1080},
        "layer_graph": [{
            "kind": "slide", "layer_id": "results", "name": "Results", "z_index": 1,
            "children": [{
                "kind": "table", "layer_id": "scores", "name": "Scores", "z_index": 4,
                "bbox": {"x": 320, "y": 240, "w": 1200, "h": 620},
                "headers": ["Model"] + [f"Metric {i}" for i in range(1, cols)],
                "rows": [["A"] + [str(i) for i in range(1, cols)],
                         ["B"] + [str(i * 2) for i in range(1, cols)]],
                "col_highlight_rule": [""] * (cols - 1) + ["max"],
                "caption": "Results by model",
            }],
        }],
    })


def _callout(style: str, **kwargs) -> LayerNode:
    return LayerNode(
        kind="callout", z_index=1, name=style, layer_id=style, callout_style=style,
        anchor_layer_id="scores", **kwargs,
    )


@pytest.mark.parametrize("mode", ["editable", "hybrid"])
def test_editable_callouts_match_html_geometry_and_validation(tmp_path: Path, mode: str) -> None:
    ctx = _context(tmp_path)
    spec = _deck(mode=mode)
    spec.layer_graph[0].children[:0] = [
        _callout("circle", callout_region={"x": 20, "y": 35, "w": 120, "h": 60}),
        _callout("highlight"),
        _callout("label", callout_region={"x": 40, "y": 70, "w": 80, "h": 50},
                 callout_text="A & B", arrow=True),
        _callout("circle", callout_region={"x": 1400, "y": 0, "w": 30, "h": 30})
        .model_copy(update={"layer_id": "outside"}),
    ]
    canonicalize_design_spec(spec)
    ids, warnings = _detect_orphan_callouts(spec.layer_graph, slide_w=1920, slide_h=1080)
    assert ids == {"outside"}
    assert warnings[0]["reason"] == "region_outside_anchor_bbox"
    result = write_html_first_deck(spec, tmp_path / "main.html", ctx)
    assert result.orphan_callout_warnings == warnings
    write_deck_html(spec, tmp_path / "legacy.html", ctx)
    for page in ["main.html", "legacy.html"]:
        source = (tmp_path / page).read_text()
        assert 'left:340px;top:275px;width:120px;height:60px;' in source
        assert 'data-layer-id="outside"' not in source
        assert 'A &amp; B' in source
    path = tmp_path / "deck.pptx"
    if mode == "hybrid":
        write_pptx_hybrid(spec, path, ctx, slide_pngs=[])
    else:
        write_pptx(spec, path, ctx)
    shapes = Presentation(path).slides[0].shapes
    by_name = {s.name: s for s in shapes}
    assert "outside" not in by_name
    assert by_name["label"].text == "A & B"
    assert sum(s.shape_type == MSO_SHAPE_TYPE.LINE for s in shapes) == 1
    assert shapes[0].has_table
    for p in result.placements:
        if p.kind == "callout":
            shape = by_name[p.block_id]
            assert (shape.left, shape.top, shape.width, shape.height) == tuple(
                p.bbox[k] * PX_TO_EMU for k in ("x", "y", "w", "h")
            )
    assert by_name["highlight"].left == 320 * PX_TO_EMU
    assert by_name["highlight"].width == 1200 * PX_TO_EMU


def test_restored_untagged_regions_preserve_position_and_new_ops_follow_anchor(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    spec = _deck()
    spec.layer_graph[0].children.append(
        _callout("highlight", callout_region={"x": 360, "y": 264, "w": 120, "h": 60}),
    )
    data = canonicalize_design_spec(spec).model_dump(mode="json")
    data["layer_graph"][0]["children"][1]["callout_region"].pop("space")
    data["html_artifact"]["frames"][0]["blocks"][1]["style"]["legacy_layer"]["callout_region"].pop("space")
    commit_design_spec_revision(
        canonical_path=tmp_path / "design_spec.json", artifact_type="deck", design_spec=data,
        is_revision=False, expected_base_revision=0, expected_base_sha256=None,
    )
    ctx.rehydrate_design_spec_state()
    restored = ctx.state["design_spec"]
    assert restored.layer_graph[0].children[1].callout_region.space == "slide"
    result = write_html_first_deck(restored, tmp_path / "old.html", ctx)
    assert result.placements[-1].bbox == {"x": 360, "y": 264, "w": 120, "h": 60}
    update = apply_design_ops({"ops": [
        {"op": "anchor_callout", "finding_id": "move", "layer_id": "highlight", "anchor_layer_id": "scores",
             "callout_region": {"x": 10, "y": 20, "w": 50, "h": 30}},
        {"op": "set_bbox", "finding_id": "move", "layer_id": "scores", "bbox": {"x": 400, "y": 320, "w": 1200, "h": 620}},
    ]}, ctx=ctx)
    assert update.status == "ok", update.error_message
    ctx.rehydrate_design_spec_state()
    revised = ctx.state["design_spec"]
    assert revised.layer_graph[0].children[1].callout_region.space == "anchor"
    result = write_html_first_deck(revised, tmp_path / "new.html", ctx)
    assert result.placements[-1].bbox == {"x": 410, "y": 340, "w": 50, "h": 30}
    rejected = apply_design_ops({"ops": [
        {"op": "anchor_callout", "finding_id": "bad-anchor", "layer_id": "highlight", "anchor_layer_id": "results"},
    ]}, ctx=ctx)
    assert rejected.status == "error" and "same slide" in rejected.error_message
    assert ctx.state["design_spec"].layer_graph[0].children[1].anchor_layer_id == "scores"


def _tables(deck):
    return [s.table for slide in deck.slides for s in slide.shapes if s.has_table]


@pytest.mark.parametrize("mode", ["editable", "hybrid"])
def test_wide_tables_preserve_values_headers_rules_and_following_slides(tmp_path: Path, mode: str) -> None:
    ctx = _context(tmp_path)
    spec = _deck(16, mode=mode)
    spec.layer_graph.append(LayerNode(kind="slide", name="End", layer_id="end", z_index=2))
    table = spec.layer_graph[0].children[0]
    # Headerless ingestion, including a short body row.
    table.rows.insert(0, table.headers)
    table.headers = None
    table.rows[1].pop()
    original = spec.model_dump()
    path = tmp_path / "deck.pptx"
    if mode == "hybrid":
        bg = tmp_path / "end.png"
        Image.new("RGB", (10, 10), "red").save(bg)
        count = write_pptx_hybrid(spec, path, ctx, slide_pngs=[tmp_path / "missing.png", bg])
    else:
        count = write_pptx(spec, path, ctx)
    assert original == spec.model_dump()
    deck = Presentation(path)
    assert count == len(deck.slides) == 4
    tables = _tables(deck)
    assert len(tables) == 3
    for row in range(3):
        assert [t.cell(row, 0).text for t in tables] == [table.rows[row][0]] * len(tables)
        values = [t.cell(row, col).text for t in tables for col in range(1, len(t.columns))]
        assert values == table.rows[row][1:] + ([""] if row == 1 else [])
    for i, t in enumerate(tables):
        assert len(t.columns) <= 8
        if i > 0:
            assert any(f"continued {i+1}/3" in s.text for s in deck.slides[i].shapes if s.has_text_frame)
    if mode == "hybrid":
        assert len(deck.slides[3].shapes) == 1
        assert deck.slides[3].shapes[0].shape_type == MSO_SHAPE_TYPE.PICTURE


@pytest.mark.parametrize("reason", ["fixed_slide_count", "anchored_table", None])
def test_legacy_composite_keeps_previews_and_export_in_sync(tmp_path: Path, reason: str | None) -> None:
    ctx = _context(tmp_path)
    spec = _deck(12)
    if reason == "fixed_slide_count":
        ctx.state["deck_plan"] = {"lock_level": "hard", "slide_count": 1}
    if reason == "anchored_table":
        spec.layer_graph[0].children.append(_callout("highlight"))
    ctx.state["design_spec"] = spec
    with patch("autodesign.util.browser_render._launch_chromium", side_effect=RuntimeError("offline")):
        result = composite({}, ctx=ctx)
    assert result.status == "ok", result.error_message
    artifacts = ctx.state["composition"]
    html = Path(artifacts.deck_html_path).read_text()
    tables = _tables(Presentation(artifacts.pptx_path))
    count = 1 if reason else 2
    assert result.payload["n_slides"] == len(tables) == len(artifacts.layer_manifest) == count
    assert html.count('<table class="od-table">') == count
    assert html.count("<th>Metric 11</th>") == 1
    previews = list((Path(artifacts.deck_html_path).parent / "slides").glob("*.png"))
    assert len(previews) == count
    for preview in previews:
        with Image.open(preview) as image:
            colors = image.convert("RGB").getcolors(image.width * image.height)
            assert any(rgb == (31, 42, 68) for _, rgb in colors)
    assert sum(len(t.columns) - 1 for t in tables) == 11
    last = tables[-1].cell(2, len(tables[-1].columns) - 1)
    assert last.text == "22" and last.text_frame.paragraphs[0].runs[-1].font.bold
    warnings = result.payload["wide_table_warnings"]
    if reason:
        assert warnings[0]["reason"] == reason
    else:
        assert warnings == []
    assert spec.layer_graph[0].children[0].headers[-1] == "Metric 11"


def test_html_only_anchors_use_layout_positions_and_keep_overlays_off_the_flow(tmp_path: Path) -> None:
    ctx = _context(tmp_path)
    spec = _deck(mode="html")
    spec.layer_graph[0].children[0].bbox = None
    spec.layer_graph[0].children.insert(0, _callout("circle", callout_region={"x": 30, "y": 10, "w": 100, "h": 40}))
    canonicalize_design_spec(spec)
    spec.layer_graph = []
    blocks = spec.html_artifact.frames[0].blocks
    blocks[1].block_id = "source-slot"
    result = write_html_first_deck(spec, tmp_path / "deck.html", ctx)
    assert not result.orphan_callout_warnings
    anchor = next(p for p in result.placements if p.kind == "table")
    target = next(p for p in result.placements if p.kind == "callout")
    assert target.bbox == {"x": anchor.bbox["x"] + 30, "y": anchor.bbox["y"] + 10, "w": 100, "h": 40}
    blocks[0].style["legacy_layer"]["callout_region"]["w"] = 0
    result = write_html_first_deck(spec, tmp_path / "invalid.html", ctx)
    assert result.orphan_callout_warnings[0]["reason"] == "invalid_callout"
    assert not any(p.kind == "callout" for p in result.placements)


@pytest.mark.parametrize(("brief", "count"), [
    ("Exactly 1 slide", 1), ("Make 1-2 slides", 1), ("Make 1-3 slides", 3),
])
def test_standalone_export_respects_requested_counts_and_ranges(tmp_path: Path, brief: str, count: int) -> None:
    spec = _deck(16)
    spec.brief = brief
    path = tmp_path / "deck.pptx"
    assert write_pptx(spec, path, _context(tmp_path)) == count
    assert sum(len(t.columns) - 1 for t in _tables(Presentation(path))) == 15
