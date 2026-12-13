from __future__ import annotations

import importlib
import json
import os
import subprocess
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from autodesign.schema import DesignSpec
from autodesign.tools import ToolContext
from autodesign.tools.propose_design_spec import _persist_design_spec_snapshot
from autodesign.util.design_spec_fingerprint import design_spec_sha256

composite = importlib.import_module("autodesign.tools.composite")


def _poster_spec(brief: str) -> DesignSpec:
    return DesignSpec.model_validate(
        {"brief": brief, "artifact_type": "poster", "canvas": {"w_px": 1200, "h_px": 1600}}
    )


def _commit(ctx: ToolContext, spec: DesignSpec) -> None:
    commit = _persist_design_spec_snapshot(
        spec, ctx=ctx, is_revision=ctx.state.get("design_spec") is not None
    )
    ctx.state["design_spec"] = spec
    ctx.state["spec_revision_count"] = commit.revision
    ctx.state["design_spec_sha256"] = commit.design_spec_sha256


def _authored_payload(iteration: int, blockers: int) -> dict[str, object]:
    return {
        "artifact_type": "poster",
        "render_mode": "authored_html",
        "iteration": iteration,
        "design_feedback": {"counts": {"blocker": blockers}},
    }


class DogfoodBestPosterRollbackTests(unittest.TestCase):
    def test_rollback_keeps_persisted_spec_in_step_with_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "layers").mkdir()
            ctx = ToolContext(
                settings=SimpleNamespace(poster_harness_mode="dogfood"),
                run_dir=root,
                layers_dir=root / "layers",
                run_id="rollback-test",
            )
            best_spec = _poster_spec("Best poster")
            worse_spec = _poster_spec("Worse poster")
            best_dir = root / "composites" / "iter_01"
            worse_dir = root / "composites" / "iter_02"
            best_dir.mkdir(parents=True)
            worse_dir.mkdir(parents=True)

            with mock.patch.object(composite, "effective_poster_harness_mode", return_value="dogfood"):
                _commit(ctx, best_spec)
                composite._maybe_retain_dogfood_best_authored_paper_poster(
                    iter_dir=best_dir, ctx=ctx, payload=_authored_payload(1, 0), final_files=[],
                )
                _commit(ctx, worse_spec)
                restored = composite._maybe_retain_dogfood_best_authored_paper_poster(
                    iter_dir=worse_dir, ctx=ctx, payload=_authored_payload(2, 5), final_files=[],
                )

            self.assertTrue(restored["dogfood_best_candidate_retained"])
            self.assertEqual(ctx.state["design_spec"].brief, "Best poster")
            persisted = json.loads((root / "design_spec.json").read_text())
            self.assertEqual(persisted["design_spec_sha256"], design_spec_sha256(best_spec))
            self.assertEqual(ctx.state["design_spec_sha256"], persisted["design_spec_sha256"])
            self.assertEqual(ctx.state["spec_revision_count"], persisted["revision"])
            self.assertEqual(restored["spec_revision"], persisted["revision"])

            # The next spec revision must commit against the rewound state.
            _commit(ctx, _poster_spec("Repair after rollback"))
            self.assertEqual(ctx.state["spec_revision_count"], persisted["revision"] + 1)


@unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
class VideoProcessTimeoutTests(unittest.TestCase):
    def test_timeout_kills_grandchildren_holding_the_output_pipes(self) -> None:
        export_video = importlib.import_module("autodesign.tools.export_video")
        # The shell's background child inherits stdout/stderr; killing only the
        # shell leaves communicate() waiting for that grandchild to exit.
        command = ["/bin/sh", "-c", "sleep 8 & wait"]
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            export_video._run_video_process(command, role="test", timeout=0.5)
        self.assertLess(time.monotonic() - started, 5.0)


class VideoProbeTests(unittest.TestCase):
    def test_probe_counts_packets_instead_of_decoding_every_frame(self) -> None:
        export_video = importlib.import_module("autodesign.tools.export_video")
        raw_probe = {
            "streams": [
                {
                    "codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
                    "width": 1920, "height": 1080,
                    "avg_frame_rate": "30/1", "r_frame_rate": "30/1",
                    "duration": "600.0", "nb_read_packets": "18000",
                },
                {"codec_type": "audio", "codec_name": "aac", "duration": "600.0"},
            ],
            "format": {"duration": "600.0"},
        }
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps(raw_probe), "")

        with mock.patch.object(export_video, "_run_video_process", side_effect=fake_run):
            probe, error = export_video._probe_video(Path("video.mp4"))

        self.assertIsNone(error)
        self.assertEqual(probe.video_frame_count, 18000)
        self.assertIn("-count_packets", commands[0])
        self.assertNotIn("-count_frames", commands[0])


def _deck_blocks() -> list[dict[str, object]]:
    return [
        {"block_id": "title", "kind": "text", "role": "title", "text": "Title"},
        {"block_id": "sub", "kind": "text", "role": "subtitle", "text": "Subtitle"},
        *({"block_id": f"t{i}", "kind": "text", "role": "body", "text": "Body"} for i in range(3)),
        *({"block_id": f"m{i}", "kind": "metric", "role": "metric", "text": "42%"} for i in range(2)),
        *({"block_id": f"v{i}", "kind": "image", "role": "figure"} for i in range(2)),
    ]


class TableHighlightTests(unittest.TestCase):
    def test_non_finite_values_never_win_or_count_as_competitors(self) -> None:
        from autodesign.util.table_png import _compute_winner_rows

        rows = [["NaN", "-inf", "95"], ["42", "3", "NaN"], ["52", "1", "—"]]
        self.assertEqual(_compute_winner_rows(rows, ["max", "min", "max"]), {0: 2, 1: 2})


class DeckDefaultLayoutTests(unittest.TestCase):
    theme = {"display_font": "Inter", "body_font": "Inter"}

    def _layout(self, layout: str, w: int, h: int) -> list[object]:
        from autodesign.tools.deck_html_renderer import _layout_implicit_blocks

        return _layout_implicit_blocks(
            "s1", layout, _deck_blocks(), slide_w=w, slide_h=h, theme=self.theme,
        )

    def test_every_default_layout_places_every_block(self) -> None:
        from autodesign.tools.deck_html_renderer import _LAYOUTS

        expected = sorted(str(b["block_id"]) for b in _deck_blocks())
        for layout in sorted(_LAYOUTS):
            with self.subTest(layout=layout):
                placed = sorted(p.block_id for p in self._layout(layout, 1920, 1080))
                self.assertEqual(placed, expected)

    def test_default_layouts_scale_to_the_slide_size(self) -> None:
        from autodesign.tools.deck_html_renderer import _LAYOUTS

        for layout in sorted(_LAYOUTS):
            with self.subTest(layout=layout):
                base = {p.block_id: p for p in self._layout(layout, 1920, 1080)}
                small = {p.block_id: p for p in self._layout(layout, 1280, 720)}
                for block_id, p in small.items():
                    for key in ("x", "y", "w", "h"):
                        self.assertAlmostEqual(
                            p.bbox[key], base[block_id].bbox[key] * 2 / 3, delta=1,
                        )
                    self.assertAlmostEqual(
                        p.font_size_px, base[block_id].font_size_px * 2 / 3, delta=1,
                    )

    def test_default_layouts_fit_content_without_overlapping_adjacent_blocks(self) -> None:
        from itertools import combinations

        from autodesign.tools.deck_html_renderer import _LAYOUTS

        for layout in sorted(_LAYOUTS):
            with self.subTest(layout=layout):
                placements = self._layout(layout, 1920, 1080)
                for placement in placements:
                    box = placement.bbox
                    self.assertLessEqual(box["x"] + box["w"], 1920, placement.block_id)
                    self.assertLessEqual(box["y"] + box["h"], 1080, placement.block_id)
                # A cover's first visual intentionally fills the entire slide.
                foreground = placements[1:] if layout == "full_bleed_cover" else placements
                for left, right in combinations(foreground, 2):
                    a, b = left.bbox, right.bbox
                    self.assertTrue(
                        a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                        or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"],
                        (left.block_id, right.block_id),
                    )

    def test_empty_quote_is_a_placeholder(self) -> None:
        from autodesign.tools.deck_html_renderer import _layout_implicit_blocks

        quote, = _layout_implicit_blocks(
            "s1", "editorial_split", [{"block_id": "q", "kind": "quote", "text": ""}],
            slide_w=1920, slide_h=1080, theme=self.theme,
        )
        self.assertTrue(quote.content_placeholder)


class PptxArchetypeTextTests(unittest.TestCase):
    CASES = {
        "cover_editorial": [
            ("title", "Cover title"), ("subtitle", "Sub"), ("authors", "A. Author"),
            ("body", "Extra paragraph"),
        ],
        "takeaway_list": [("title", "Takeaways"), *((f"bullet_{i}", f"Point {i}") for i in range(5))],
        "thanks_qa": [
            ("title", "Thanks"), ("contact", "me@x.org"), ("link", "github.com/x"),
            ("extra", "Extra note"),
        ],
        "evidence_snapshot": [("big_number", "93%"), ("footnote", "accuracy"), ("body", "Context line")],
    }

    def test_archetypes_keep_text_children_they_do_not_pick(self) -> None:
        from pptx import Presentation
        from pptx.util import Emu

        from autodesign.schema import LayerNode
        from autodesign.tools.pptx_renderer import PX_TO_EMU, _render_slide

        for archetype, texts in self.CASES.items():
            with self.subTest(archetype=archetype):
                node = LayerNode(
                    layer_id="s1", name="slide", kind="slide", z_index=0, archetype=archetype,
                    children=[
                        LayerNode(
                            layer_id=f"c{k}", name=name, kind="text", text=body, z_index=1,
                            bbox={"x": 100, "y": 80 + 100 * k, "w": 1500, "h": 90},
                        )
                        for k, (name, body) in enumerate(texts)
                    ],
                )
                prs = Presentation()
                prs.slide_width = Emu(1920 * PX_TO_EMU)
                prs.slide_height = Emu(1080 * PX_TO_EMU)
                slide = prs.slides.add_slide(prs.slide_layouts[6])
                _render_slide(slide, node, 1920, 1080, None)
                shown = [s.text_frame.text for s in slide.shapes if s.has_text_frame]
                for _, body in texts:
                    self.assertEqual(
                        sum(body in text for text in shown), 1, f"{body!r} in {shown}",
                    )


class FeedbackOverlapRepairTests(unittest.TestCase):
    def test_overlap_repair_moves_the_block_it_reports(self) -> None:
        apply_design_ops = importlib.import_module("autodesign.tools.apply_design_ops")
        spec_data = {
            "canvas": {"w_px": 2000, "h_px": 1400},
            "html_artifact": {
                "frames": [{
                    "frame_id": "poster",
                    "blocks": [
                        {"block_id": "a", "kind": "text", "text": "Alpha",
                         "bbox": {"x": 100, "y": 100, "w": 600, "h": 300}},
                        {"block_id": "b", "kind": "text", "text": "Beta",
                         "bbox": {"x": 150, "y": 150, "w": 600, "h": 300}},
                    ],
                }],
            },
        }
        finding = {
            "id": "authored-html-text-bbox-overlap",
            "source": "authored_html_sanitizer",
            "severity": "blocker",
            "artifact_type": "poster",
            "message": "text blocks overlap",
            "evidence": {"left_block_id": "a", "right_block_id": "b"},
        }
        feedback = {"artifact_type": "poster", "findings": [finding]}
        ctx = SimpleNamespace(state={"last_design_feedback": feedback})

        with mock.patch.dict("os.environ", {"POSTER_DETERMINISTIC_DESIGN_FEEDBACK_REPAIR": "1"}):
            applied = apply_design_ops._apply_design_feedback_auto_repair_pass(spec_data, ctx)

        self.assertEqual(len(applied), 1)
        blocks = {b["block_id"]: b for b in spec_data["html_artifact"]["frames"][0]["blocks"]}
        moved = blocks[applied[0]["block_id"]]
        self.assertEqual(moved["bbox"], applied[0]["bbox"])
        self.assertEqual(
            apply_design_ops._bbox_overlap_area(blocks["a"]["bbox"], blocks["b"]["bbox"]), 0,
        )


    def test_feedback_repair_marker_that_changes_nothing_is_not_a_new_revision(self) -> None:
        from autodesign.tools.apply_design_ops import apply_design_ops

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "layers").mkdir()
            ctx = ToolContext(
                settings=SimpleNamespace(poster_harness_mode="cheap"),
                run_dir=root,
                layers_dir=root / "layers",
                run_id="feedback-noop-test",
            )
            _commit(ctx, _poster_spec("Poster"))
            ctx.state["composition"] = {"identity": "current"}

            with mock.patch.dict("os.environ", {"POSTER_DETERMINISTIC_DESIGN_FEEDBACK_REPAIR": ""}):
                result = apply_design_ops(
                    {"ops": [{"op": "html_auto_repair_feedback", "finding_id": "terminal"}]},
                    ctx=ctx,
                )

            self.assertEqual(result.status, "error")
            self.assertTrue(result.payload.get("no_op"))
            self.assertEqual(ctx.state["composition"], {"identity": "current"})


class PosterTextRepairMeasureTests(unittest.TestCase):
    def test_overlap_repair_measures_each_text_layer_once(self) -> None:
        layers = [
            {
                "layer_id": f"t{i:02d}", "kind": "text", "text": f"Paragraph {i} " * 20,
                "font_family": "Inter", "font_size_px": 28, "z_index": i,
                "bbox": {"x": 100 + (i % 3) * 40, "y": 100 + i * 20, "w": 900, "h": 60},
            }
            for i in range(12)
        ]
        calls: list[str] = []

        def fake_measure(text: str, *_args: object, **_kwargs: object) -> int:
            calls.append(text)
            return 120

        ctx = SimpleNamespace()
        with mock.patch.object(composite, "measure_text_height", side_effect=fake_measure), \
                mock.patch.object(composite, "_rerender_poster_text_layer"):
            repairs = composite._repair_poster_text_layout(layers, 3000, 40000, ctx)

        self.assertTrue(repairs)
        self.assertEqual(len(calls), len(layers))
        ordered = sorted(layers, key=lambda layer: layer["bbox"]["y"])
        for upper, lower in zip(ordered, ordered[1:]):
            self.assertGreaterEqual(lower["bbox"]["y"], upper["bbox"]["y"] + 120)


if __name__ == "__main__":
    unittest.main()
