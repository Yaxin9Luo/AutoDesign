from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from autodesign import quality_assets
from autodesign.schema import DesignSpec, LayerNode, SafeZone
from autodesign.util import logging as event_log
from autodesign.util.deck_planner import parse_explicit_slide_count, plan_deck
from autodesign.util.editable_html import ensure_editable_html_contract
from autodesign.util.export_sanitizer import _is_placeholder_text
from autodesign.util.html_artifact import (
    canonicalize_design_spec,
    html_artifact_to_layer_graph,
    layer_graph_to_html_artifact,
)
from autodesign.util.run_telemetry import build_run_telemetry_summary


class DeckPlannerTests(unittest.TestCase):
    def test_page_reference_does_not_lock_slide_count(self) -> None:
        plan = plan_deck("Make a deck from this paper; the result table is on page 7", [])

        self.assertNotEqual(plan.get("lock_level"), "hard")
        self.assertIsNone(parse_explicit_slide_count("slide 3 should show the chart"))
        self.assertIsNone(parse_explicit_slide_count("第7页有结果表，做幻灯片"))

    def test_explicit_counts_still_lock(self) -> None:
        for brief, count in (
            ("Make slides. slides: 12", 12),
            ("slide count 10", 10),
            ("做幻灯片 页数：12", 12),
            ("Create a 12-page deck", 12),
            ("make 8 slides", 8),
            ("做10张幻灯片", 10),
        ):
            with self.subTest(brief=brief):
                self.assertEqual(parse_explicit_slide_count(brief), count)

    def test_representation_is_not_deck_intent(self) -> None:
        self.assertEqual(plan_deck("Create a poster about representation learning", []), {})
        self.assertTrue(plan_deck("Turn this into a presentation", []))

if __name__ == "__main__":
    unittest.main()
