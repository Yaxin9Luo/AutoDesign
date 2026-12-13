from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

from autodesign.config import Settings
from autodesign.schema import DesignSpec
from autodesign.tools import ToolContext
from autodesign.tools.paper_poster_renderer import resolve_poster_size
from autodesign.tools.propose_paper_poster_html import _build_design_spec
from autodesign.util.poster_plan_contract import build_poster_plan_contract
from autodesign.util.canvas_planner import (
    CanvasIntentError,
    parse_canvas_intent,
    plan_canvas,
)
from scripts import web_server


class CanvasIntentContentWordsTest(unittest.TestCase):
    """Orientation/template words count only when they describe the canvas."""

    def test_web_artifact_type_does_not_match_words_inside_the_subject(self) -> None:
        for brief, expected in (
            ("Poster about representation learning", "poster"),
            ("A poster for composite materials", "poster"),
            ("type: poster\nA review of video models", "poster"),
            ("artifact_type: landing\nAn introduction to presentations", "landing"),
            ("Make a PowerPoint about genetics", "deck"),
            ("生成12张PPT幻灯片", "deck"),
            ("再给这个paper生成一个page", "landing"),
            ("Export the slides to MP4", "video"),
        ):
            with self.subTest(brief=brief):
                self.assertEqual(web_server._coerce_artifact_type(None, brief=brief), expected)
        self.assertEqual(web_server._coerce_artifact_type("poster", brief="type: video"), "poster")

    def test_content_layout_words_do_not_conflict_with_canvas_orientation(self) -> None:
        cases = (
            ("landscape poster with three vertical columns", "landscape"),
            ("horizontal poster with a vertical timeline", "landscape"),
            ("vertical poster with a horizontal timeline", "portrait"),
            ("landscape poster with portrait photos of the authors", "landscape"),
            ("poster in landscape with three vertical columns", "landscape"),
            ("竖向三栏的横版海报", "landscape"),
            ("竖版海报，横向排列的图表", "portrait"),
        )
        for brief, orientation in cases:
            with self.subTest(brief=brief):
                intent = parse_canvas_intent(brief)

                self.assertIsNotNone(intent)
                self.assertEqual(intent["orientation"], orientation)
                self.assertIsNone(intent["ratio"])

    def test_content_words_alone_are_not_canvas_requests(self) -> None:
        for brief in (
            "Academic poster with three vertical columns",
            "Academic poster with landscape photographs of the field site",
        ):
            with self.subTest(brief=brief):
                self.assertIsNone(parse_canvas_intent(brief))

    def test_vertical_ratio_panels_are_not_a_canvas_ratio(self) -> None:
        intent = parse_canvas_intent("landscape poster with three vertical 1:1 panels")

        self.assertIsNotNone(intent)
        self.assertIsNone(intent["ratio"])
        self.assertEqual(intent["orientation"], "landscape")

    def test_venue_words_do_not_override_requested_orientation(self) -> None:
        for brief in (
            "portrait poster for my CVPR paper",
            "portrait CVPR poster",
        ):
            with self.subTest(brief=brief):
                intent = parse_canvas_intent(brief)

                self.assertIsNotNone(intent)
                self.assertIsNone(intent["template_id"])
                self.assertEqual(intent["orientation"], "portrait")
                plan = plan_canvas(brief, [])
                self.assertGreater(plan["canvas"]["h_px"], plan["canvas"]["w_px"])

    def test_a0_orientation_ignores_content_orientation_words(self) -> None:
        self.assertEqual(
            plan_canvas("A0 poster with landscape figures", [])["preset_id"],
            "a0-portrait",
        )
        self.assertEqual(
            plan_canvas("make this as an A0 landscape poster", [])["preset_id"],
            "a0-landscape",
        )

    def test_cvpr_poster_still_names_the_cvpr_canvas(self) -> None:
        for brief in ("Create a CVPR poster", "Create a CVPR 2025 poster", "CVPR template"):
            with self.subTest(brief=brief):
                intent = parse_canvas_intent(brief)

                self.assertIsNotNone(intent)
                self.assertEqual(intent["template_id"], "cvpr-landscape")

    def test_poster_session_in_a_deck_brief_is_not_a_poster_template(self) -> None:
        for brief in (
            "Create a slide deck for the CVPR poster session",
            "Slides for my talk at the CVPR poster session",
            "Create a deck about our CVPR poster",
        ):
            with self.subTest(brief=brief):
                intent = parse_canvas_intent(brief)
                self.assertTrue(intent is None or intent["template_id"] is None)
                self.assertEqual(plan_canvas(brief, [])["artifact_type"], "deck")
                web_server._validated_canvas_prompt(brief, "deck")

    def test_real_canvas_conflicts_are_still_reported(self) -> None:
        for brief in (
            "landscape poster, portrait orientation",
            "portrait poster at 3000x2000 px",
            "Academic poster, template: cvpr-landscape, portrait",
            "portrait CVPR template",
            "cvpr template portrait",
            "canvas: portrait, aspect ratio 16:9",
            "vertical poster in a 16:9 ratio",
        ):
            with self.subTest(brief=brief):
                with self.assertRaises(CanvasIntentError) as raised:
                    parse_canvas_intent(brief)

                self.assertEqual(raised.exception.code, "conflicting_canvas_directives")

    def test_explicit_poster_template_in_deck_brief_still_returns_422(self) -> None:
        with self.assertRaises(HTTPException) as rejected:
            web_server._validated_canvas_prompt(
                "Create a slide deck. Template: cvpr-landscape",
                "deck",
            )

        self.assertEqual(rejected.exception.status_code, 422)


class PosterPdfPageSizeTest(unittest.TestCase):
    """The physical PDF page must follow the chosen canvas, not a fixed 2:1 sheet."""

    def _resolved_size(self, brief: str) -> tuple[dict, dict]:
        plan = plan_canvas(brief, [])
        canvas = dict(plan["canvas"])
        with tempfile.TemporaryDirectory() as raw_tmp:
            run_dir = Path(raw_tmp)
            ctx = ToolContext(
                settings=Settings(
                    anthropic_api_key="sk-stub",
                    anthropic_base_url=None,
                    gemini_api_key="stub",
                    designer_model="stub",
                    critic_model="stub",
                ),
                run_dir=run_dir,
                layers_dir=run_dir / "layers",
                run_id="poster-size-regression",
            )
            ctx.state["canvas_plan"] = plan
            spec = DesignSpec.model_validate(_build_design_spec(
                {"title": "Poster"},
                ctx,
                canvas=canvas,
                body_html='<h1 data-block-id="title">Poster</h1>',
                css="",
                blocks=[],
            ))
        frame = spec.html_artifact.frames[0]
        return canvas, resolve_poster_size(spec, frame)

    def test_pdf_page_aspect_matches_canvas_for_every_canvas(self) -> None:
        cases = (
            ("Create an academic poster", "cvpr-landscape", (2133.6, 1066.8)),
            ("Create an A0 portrait academic poster", "a0_portrait", (841.0, 1189.0)),
            ("Academic poster. Template: neurips-portrait", "36x48_portrait", (914.4, 1219.2)),
            ("Academic poster, aspect ratio 5:3", "custom", None),
        )
        for brief, preset, page_mm in cases:
            with self.subTest(brief=brief):
                canvas, size = self._resolved_size(brief)

                self.assertEqual(size["preset"], preset)
                canvas_ratio = canvas["w_px"] / canvas["h_px"]
                page_ratio = size["width_mm"] / size["height_mm"]
                self.assertAlmostEqual(page_ratio, canvas_ratio, delta=canvas_ratio * 0.005)
                if page_mm is not None:
                    self.assertEqual((size["width_mm"], size["height_mm"]), page_mm)


class PosterSkeletonCanvasTest(unittest.TestCase):
    """The authored-HTML skeleton root must use the planned canvas size."""

    def test_skeleton_root_matches_planned_canvas(self) -> None:
        for brief, profile in (
            ("Academic poster, aspect ratio 5:3", ""),
            ("Academic poster, aspect ratio 5:3", "conference_editorial_flow"),
            ("Academic poster. Template: academic-landscape-1.414", ""),
            ("Create an academic poster", "conference_editorial_flow"),
        ):
            with self.subTest(brief=brief, profile=profile):
                plan = plan_canvas(brief, [])
                contract = build_poster_plan_contract(
                    {
                        "kind": "paper_poster_content_brief",
                        "title": "Paper",
                        "sections": [],
                        "reference_profile": profile,
                    },
                    canvas_plan=plan,
                )
                skeleton = contract["authored_html_skeleton"]
                if profile:
                    self.assertIn("editorial-poster", skeleton["html"])
                root = re.search(r"\.paper-poster\{[^}]*\}", skeleton["css"])
                self.assertIsNotNone(root)
                self.assertIn(
                    f"width:{plan['canvas']['w_px']}px;height:{plan['canvas']['h_px']}px;",
                    root.group(0),
                )


if __name__ == "__main__":
    unittest.main()
