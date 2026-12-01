from __future__ import annotations

import importlib
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz

from autodesign.run_control import CancellationToken
from autodesign.tools._contract import ToolContext
from autodesign.util.paper_memory import merge_paper_memories
from autodesign.util.pdf import PdfFigureCandidate, PdfTableCandidate


ingest_document = importlib.import_module("autodesign.tools.ingest_document")


class _IngestTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.layers_dir = self.root / "layers"
        self.layers_dir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _context(self) -> ToolContext:
        return ToolContext(
            settings=SimpleNamespace(
                ingest_model="test-model",
                ingest_http_timeout=1.0,
                poster_harness_mode="production",
            ),
            run_dir=self.root,
            layers_dir=self.layers_dir,
            run_id="ingest-audit-test",
            cancellation_token=CancellationToken(
                store=None,
                run_id="ingest-audit-test",
                signal_event=threading.Event(),
            ),
        )


class SecondPdfLayerIdTests(_IngestTestBase):
    def _register_pdf(self, ctx: ToolContext, name: str) -> tuple[list[str], list[str]]:
        pdf_path = self.root / f"{name}.pdf"
        pdf_path.write_bytes(name.encode())
        fig_png = self.layers_dir / f"{name}_figure.png"
        fig_png.write_bytes(f"{name}-figure".encode())
        table_png = self.layers_dir / f"{name}_table.png"
        table_png.write_bytes(f"{name}-table".encode())
        figure_ids = ingest_document._register_candidates(
            candidates=[PdfFigureCandidate(
                page=1, bbox_pt=None, path=fig_png, width_px=320, height_px=200,
                strategy="raster", xref=1,
            )],
            matches={0: {"is_real_figure": True, "caption_text": f"Figure 1 of {name}"}},
            ctx=ctx,
            pdf_path=pdf_path,
        )
        table_ids = ingest_document._register_tables(
            candidates=[PdfTableCandidate(
                page=1, bbox_pt=(10.0, 20.0, 300.0, 180.0), image_path=table_png,
                width_px=580, height_px=320, raw_cells=[["metric", "value"]], nrows=1, ncols=2,
            )],
            parsed={0: {
                "is_table": True,
                "headers": ["metric", "value"],
                "rows": [["accuracy", "90"]],
                "caption_text": f"Table 1 of {name}",
            }},
            ctx=ctx,
            pdf_path=pdf_path,
            manifest={"tables": []},
        )
        return figure_ids, table_ids

    def test_second_pdf_does_not_overwrite_first_pdf_figures_or_tables(self) -> None:
        ctx = self._context()
        first_figs, first_tables = self._register_pdf(ctx, "first")
        second_figs, second_tables = self._register_pdf(ctx, "second")

        self.assertEqual(len(set(first_figs + second_figs)), 2)
        self.assertEqual(len(set(first_tables + second_tables)), 2)
        rendered = ctx.state["rendered_layers"]
        for layer_id, name, kind in (
            (first_figs[0], "first", "figure"),
            (second_figs[0], "second", "figure"),
            (first_tables[0], "first", "table"),
            (second_tables[0], "second", "table"),
        ):
            rec = rendered[layer_id]
            self.assertEqual(rec["source_pdf"], f"{name}.pdf")
            self.assertEqual(Path(rec["src_path"]).read_bytes(), f"{name}-{kind}".encode())


class MergedPaperMemoryChunkIdTests(unittest.TestCase):
    def test_merged_chunk_ids_are_unique_and_follow_the_prefixed_id(self) -> None:
        def memory(text: str) -> dict:
            return {
                "kind": "paper_memory",
                "cache_key": text,
                "chunks": [{"id": "pm_0001", "chunk_id": "paper:pm_0001", "category": "method", "text": text}],
            }

        merged = merge_paper_memories([memory("first"), memory("second")])

        chunk_ids = [chunk["chunk_id"] for chunk in merged["chunks"]]
        self.assertEqual(len(set(chunk_ids)), 2)
        for chunk in merged["chunks"]:
            self.assertEqual(chunk["chunk_id"], f"paper:{chunk['id']}")


class DenseSynthesisBriefTests(unittest.TestCase):
    def test_synthesis_section_has_no_paper_specific_title(self) -> None:
        sections = ingest_document._dense_synthesis_sections(
            {}, recommended_figures={}, selected_visuals=[],
        )

        self.assertNotIn("generation unification", repr(sections).lower())


class VectorRunningHeaderTrimTests(unittest.TestCase):
    def test_page_top_running_header_below_the_edge_band_is_trimmed(self) -> None:
        # A page-wide running title at y≈62-74pt on a Letter page sits inside
        # the vector-trim window (top 82pt) but below the 59.4pt edge band of
        # the crop-quality rule that used to shadow the trim rule.
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(
            fitz.Rect(72, 60, 540, 76),
            "Scalable Methods for Something Important Under Review at a Venue",
            fontsize=9,
        )
        candidate = fitz.Rect(72, 62, 540, 400)

        trim_y = ingest_document._vector_upper_page_noise_trim_y(page, candidate)

        self.assertIsNotNone(trim_y)
        self.assertGreater(trim_y, candidate.y0)
        doc.close()


class ReferencesAfterPageTextCapTests(_IngestTestBase):
    def _paper_with_late_references_heading(self) -> Path:
        body_line = "Our method improves accuracy on the benchmark while reducing compute cost overall."
        entry = "[{n}] A. Author, B. Writer, and C. Person. A paper title. In Proc. CVPR, 2020."
        doc = fitz.open()
        for page_num in range(1, 7):
            page = doc.new_page(width=612, height=792)
            y = 40.0
            if page_num < 6:
                for _ in range(64 if page_num == 5 else 20):
                    page.insert_text((40, y), body_line, fontsize=5)
                    y += 6
            if page_num == 5:
                y += 10
                page.insert_text((40, y), "References", fontsize=9)
                y += 12
            if page_num >= 5:
                for n in range(1, 30):
                    page.insert_text((40, y), entry.format(n=n), fontsize=5)
                    y += 6
        path = self.root / "late_refs.pdf"
        doc.save(path)
        doc.close()
        return path

    def test_references_heading_past_the_prompt_cap_still_ends_the_body(self) -> None:
        pdf_path = self._paper_with_late_references_heading()
        with fitz.open(pdf_path) as doc:
            self.assertGreater(doc[4].get_text("text").index("References"), 4000)

        windows: list[dict] = []

        class _Stop(Exception):
            pass

        def record_window(page_texts):
            windows.append(real_window(page_texts))
            raise _Stop

        real_window = ingest_document._paper_body_page_window
        with patch.object(ingest_document, "_paper_body_page_window", side_effect=record_window):
            with self.assertRaises(_Stop):
                ingest_document._ingest_pdf(pdf_path, self._context())

        self.assertEqual(windows[0]["references_start_page"], 5)
        self.assertEqual(windows[0]["body_page_count"], 4)

    def test_claim_graph_text_stops_before_late_references(self) -> None:
        from autodesign.runner import _extract_pdf_text_for_claim_graph

        text = _extract_pdf_text_for_claim_graph(self._paper_with_late_references_heading())

        self.assertIn("Our method improves accuracy", text)
        self.assertNotIn("A paper title. In Proc. CVPR", text)


class CaptionRecoveryPageTextReuseTests(_IngestTestBase):
    def _paper(self) -> Path:
        doc = fitz.open()
        for page_num in range(1, 4):
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 40), "Scalable Methods for Something Important Under Review", fontsize=8)
            if page_num == 2:
                page.insert_textbox(fitz.Rect(72, 70, 540, 90), "Table 1: Results on benchmarks.", fontsize=9)
                for row in range(6):
                    for col, value in enumerate(("Model", "71.1", "42.3", "33.4")):
                        page.insert_text((80 + col * 115, 110 + row * 16), value, fontsize=8)
                page.draw_line((72, 96), (540, 96))
                page.draw_line((72, 200), (540, 200))
            else:
                for i in range(10):
                    page.draw_rect(
                        fitz.Rect(90 + i * 40, 280 - 15 * (i + 1), 115 + i * 40, 280),
                        color=(0, 0, 1), fill=(0.3, 0.5, 0.9),
                    )
                page.insert_textbox(
                    fitz.Rect(72, 290, 540, 320), f"Figure {page_num}: Vector bar chart comparing methods.", fontsize=9,
                )
            page.insert_textbox(fitz.Rect(72, 340, 540, 700), "We report results on standard benchmarks. " * 30, fontsize=9)
        path = self.root / "paper.pdf"
        doc.save(path)
        doc.close()
        return path

    def test_caption_recovery_extracts_each_page_text_view_once(self) -> None:
        from autodesign.util import pdf as pdf_util

        calls: dict[tuple[int, str], int] = {}
        real_get_text = fitz.Page.get_text

        def counting_get_text(page, option="text", *args, **kwargs):
            key = (page.number, option)
            calls[key] = calls.get(key, 0) + 1
            return real_get_text(page, option, *args, **kwargs)

        with fitz.open(self._paper()) as doc, patch.object(fitz.Page, "get_text", counting_get_text):
            figures, tables = pdf_util.recover_caption_anchored_visuals(
                doc, self.layers_dir, manifest={}, figures=[], tables=[], max_page=len(doc),
            )

        self.assertTrue(figures or tables)
        repeated = {key: n for key, n in calls.items() if key[1] in {"blocks", "dict"} and n > 1}
        self.assertEqual(repeated, {})


if __name__ == "__main__":
    unittest.main()
