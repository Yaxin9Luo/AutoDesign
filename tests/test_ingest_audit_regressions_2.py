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


if __name__ == "__main__":
    unittest.main()
