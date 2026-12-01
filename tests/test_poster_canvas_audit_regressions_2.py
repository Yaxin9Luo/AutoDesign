from __future__ import annotations

import unittest

from fastapi import HTTPException

from autodesign.util.canvas_planner import (
    CanvasIntentError,
    parse_canvas_intent,
    plan_canvas,
)
from scripts import web_server


class CanvasIntentContentWordsTest(unittest.TestCase):
    """Orientation/template words count only when they describe the canvas."""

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


if __name__ == "__main__":
    unittest.main()
