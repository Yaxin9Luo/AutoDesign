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


class LegacyLayerRoundTripTests(unittest.TestCase):
    @staticmethod
    def _callout() -> LayerNode:
        return LayerNode(
            layer_id="c1", name="Callout", kind="callout", z_index=4,
            bbox=SafeZone(x=10, y=10, w=50, h=50),
            anchor_layer_id="fig1", callout_style="label", callout_text="Best row",
            callout_region=SafeZone(x=1, y=2, w=3, h=4), arrow=True,
        )

    def test_poster_round_trip_keeps_callouts_and_shapes(self) -> None:
        spec = DesignSpec(
            brief="x", artifact_type="poster", canvas={"w_px": 1200, "h_px": 1600},
            palette=[], typography={}, mood=[],
            layer_graph=[
                LayerNode(layer_id="fig1", name="Fig", kind="image", z_index=2,
                          bbox=SafeZone(x=0, y=0, w=100, h=100), src_path="a.png"),
                self._callout(),
                LayerNode(layer_id="s1", name="Panel", kind="shape", z_index=1,
                          bbox=SafeZone(x=0, y=0, w=100, h=100)),
            ],
        )

        canonicalize_design_spec(spec, prefer_html_artifact=False)
        canonicalize_design_spec(spec, prefer_html_artifact=True)

        by_id = {node.layer_id: node for node in spec.layer_graph}
        self.assertEqual(set(by_id), {"fig1", "c1", "s1"})
        self.assertEqual(by_id["s1"].kind, "shape")
        callout = by_id["c1"]
        self.assertEqual(callout.kind, "callout")
        self.assertEqual(callout.anchor_layer_id, "fig1")
        self.assertEqual(callout.callout_style, "label")
        self.assertEqual(callout.callout_text, "Best row")
        self.assertIsNone(callout.text)
        self.assertEqual((callout.callout_region.x, callout.callout_region.h), (1, 4))
        self.assertTrue(callout.arrow)

    def test_deck_round_trip_keeps_callout_fields(self) -> None:
        spec = DesignSpec(
            brief="x", artifact_type="deck", canvas={"w_px": 1920, "h_px": 1080},
            palette=[], typography={}, mood=[],
            layer_graph=[LayerNode(layer_id="slide_01", name="S", kind="slide", z_index=0,
                                   children=[self._callout()])],
        )

        artifact = layer_graph_to_html_artifact(spec.layer_graph, spec)
        callout = html_artifact_to_layer_graph(artifact, artifact_type="deck")[0].children[0]

        self.assertEqual(callout.kind, "callout")
        self.assertEqual(callout.anchor_layer_id, "fig1")
        self.assertEqual(callout.callout_text, "Best row")
        self.assertTrue(callout.arrow)


class ExportSanitizerTests(unittest.TestCase):
    def test_real_copy_is_not_a_placeholder(self) -> None:
        for text in (
            "human annotation 12,000 samples",
            "Dates use YYYY-MM-DD format",
            "contact@examplecorp.com",
            "bob@example.org.uk",
        ):
            with self.subTest(text=text):
                self.assertFalse(_is_placeholder_text(text))

    def test_scaffold_placeholders_are_still_caught(self) -> None:
        for text in (
            "Annotation 12",
            "YYYY-MM-DD",
            "alice@example.org",
            "example@example.com",
            "contact@example",
            "Paper Title Goes Here",
            "arxiv.org/abs/2026.XXXXX",
        ):
            with self.subTest(text=text):
                self.assertTrue(_is_placeholder_text(text))


class RunTelemetryTests(unittest.TestCase):
    def test_supervised_run_token_totals_come_from_pipeline_finished(self) -> None:
        events = [
            {"event": "run.start", "ts_epoch_ms": 1000},
            {
                "event": "pipeline.finished", "ts_epoch_ms": 2000, "wall_s": 1.0,
                "terminal_status": "pass", "designer_model": "m",
                "total_input_tokens": 100, "total_output_tokens": 20,
                "total_cache_read_tokens": 5, "total_cache_create_tokens": 3,
            },
            # The supervisor's terminal event carries no totals.
            {"event": "run.done", "ts_epoch_ms": 3000},
        ]

        summary = build_run_telemetry_summary(events)

        self.assertEqual(summary["run_token_totals"], {
            "input_tokens": 100, "output_tokens": 20,
            "cache_read_tokens": 5, "cache_create_tokens": 3,
        })
        self.assertEqual(summary["terminal_status"], "pass")
        self.assertEqual(summary["model_usage"]["m"]["input_tokens"], 100)


class QualityAssetsTests(unittest.TestCase):
    def test_newlines_separate_information_segments(self) -> None:
        segments = quality_assets._information_segments(
            "Encoder maps frames to tokens\nDecoder predicts the next frame",
        )
        self.assertEqual(len(segments), 2)

    def test_percent_metric_counts_as_evidence(self) -> None:
        layers = [{"kind": "text", "text": "Our model gains 12% on the hard split"}]
        with mock.patch.object(quality_assets, "_paper_visible_texts", return_value=[layers[0]["text"]]):
            self.assertEqual(quality_assets._evidence_bullet_count(layers), 1)

    def test_token_block_in_a_body_class_is_still_linted(self) -> None:
        html = "<style>.card-body{--gap:4px;color:#4f46e5}</style><div class='card-body'>x</div>"
        ids = [finding["id"] for finding in quality_assets.lint_html_quality(html)]
        self.assertIn("ai-default-indigo", ids)

    def test_global_token_blocks_are_still_exempt(self) -> None:
        for css in (":root{--accent:#4f46e5}", "html, body{--accent:#4f46e5}",
                    '[data-theme="dark"]{--accent:#4f46e5}'):
            with self.subTest(css=css):
                ids = [f["id"] for f in quality_assets.lint_html_quality(f"<style>{css}</style><p>x</p>")]
                self.assertNotIn("ai-default-indigo", ids)

    def test_lint_is_linear_on_long_markup(self) -> None:
        body = "".join(
            f'<div class="paper-poster card"><p>Paragraph {i} about results and methods.</p></div>'
            for i in range(800)
        )
        html = "<html><head><style>.paper-poster{--poster-bg:#FFFFFF}</style></head><body>" + body + "</body></html>"
        start = time.perf_counter()
        quality_assets.lint_html_quality(html)
        # Took about 28 s with the quadratic selector regexes; about 0.02 s now.
        self.assertLess(time.perf_counter() - start, 5.0)


class EventLogTests(unittest.TestCase):
    GOLDEN = (
        '{"event": "a", "ts": "t", "path": "/x", "event_id": "e1", "seq": 1}\n'
        '{"event": "b", "msg": "中文", "event_id": "e2", "seq": 2}\n'
        '{"event": "ext", "event_id": "x1", "seq": 7}\n'
        '{"event": "c", "event_id": "e3", "seq": 8}\n'
        '{"event": "d", "event_id": "e4", "seq": 9}\n'
    ).encode("utf-8")

    def test_event_file_bytes_match_the_previous_format(self) -> None:
        # GOLDEN and the return values were produced by the pre-cache code.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run" / "run_events.jsonl"
            append = event_log.append_jsonl_event
            returned = [
                append(path, {"event": "a", "ts": "t", "path": Path("/x")}, event_id="e1"),
                append(path, {"event": "b", "msg": "中文"}, event_id="e2"),
                append(path, {"event": "dup"}, event_id="e1"),
            ]
            with path.open("ab") as handle:  # another process appends
                handle.write(b'{"event": "ext", "event_id": "x1", "seq": 7}\n')
            returned.append(append(path, {"event": "c"}, event_id="e3"))
            returned.append(append(path, {"event": "dup2"}, event_id="x1"))
            with path.open("ab") as handle:  # torn line left by a crash
                handle.write(b'{"event": "torn"')
            returned.append(append(path, {"event": "d"}, event_id="e4"))
            returned.append(append(path, {"event": "dup3"}, event_id="e4"))

            self.assertEqual(path.read_bytes(), self.GOLDEN)
            self.assertEqual(returned[2], {"event": "a", "ts": "t", "path": "/x", "event_id": "e1", "seq": 1})
            self.assertEqual(returned[4], {"event": "ext", "event_id": "x1", "seq": 7})
            self.assertEqual([r["seq"] for r in returned], [1, 2, 1, 8, 7, 9, 9])

            path.write_bytes(b'{"event": "z", "event_id": "z1", "seq": 3}\n')  # rewritten elsewhere
            self.assertEqual(append(path, {"event": "f"}, event_id="e5")["seq"], 4)

    def test_consecutive_appends_do_not_reparse_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run_events.jsonl"
            event_log.append_jsonl_event(path, {"event": "first"})
            with mock.patch.object(
                event_log, "_decode_jsonl_prefix", wraps=event_log._decode_jsonl_prefix,
            ) as decode:
                for index in range(50):
                    event_log.append_jsonl_event(path, {"event": "tick", "i": index})
            self.assertEqual(decode.call_count, 0)
            self.assertEqual(len(event_log.read_jsonl_events(path)), 51)

    def test_evicted_event_file_recovers_sequence_and_duplicate_ids(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(event_log._event_file_cache, clear=True),
            mock.patch.object(event_log, "_EVENT_FILE_CACHE_LIMIT", 2),
        ):
            append = event_log.append_jsonl_event
            first = Path(tmp) / "first.jsonl"
            original = append(first, {"event": "start"}, event_id="id")
            for name in ("second", "third"):
                append(Path(tmp) / f"{name}.jsonl", {"event": "other"})
            self.assertNotIn(str(first.resolve()), event_log._event_file_cache)
            self.assertEqual(append(first, {"event": "repeat"}, event_id="id"), original)
            self.assertEqual(append(first, {"event": "next"})["seq"], 2)
            self.assertEqual(len(event_log.read_jsonl_events(first)), 2)


class EditableHtmlOrderTests(unittest.TestCase):
    def test_text_ids_follow_document_order(self) -> None:
        html = (
            "<html><body><main><section><div><span>Loose A</span></div>"
            "<h2>Title</h2><p>Para</p><svg><text>skip</text></svg>"
            "<ul><li>One</li><li>Two</li></ul></section></main></body></html>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.html"
            path.write_text(html, encoding="utf-8")
            result = ensure_editable_html_contract(path, "landing")
            out = path.read_text(encoding="utf-8")
        self.assertEqual(result.text_layer_count, 5)
        order = [out.index(text) for text in ("Loose A", "Title", "Para", "One", "Two")]
        ids = [out.rfind('data-layer-id="html_text_', 0, pos) for pos in order]
        self.assertEqual(ids, sorted(ids))
        for n, text in enumerate(("Loose A", "Title", "Para", "One", "Two"), start=1):
            tag_start = out.rfind("<", 0, out.index(text))
            self.assertIn(f'data-layer-id="html_text_{n:04d}"', out[tag_start:out.index(text)])


if __name__ == "__main__":
    unittest.main()
