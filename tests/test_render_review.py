"""Delivery checks for HTML decks when print CSS or Chromium is unavailable."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz
from PIL import Image

from autodesign.schema import DesignSpec
from autodesign.tools import ToolContext
from autodesign.tools.composite import composite
from autodesign.util.browser_render import export_deck_pdf


def test_offline_deck_retains_text_images_and_page_size(tmp_path: Path) -> None:
    source = tmp_path / "plot.png"
    Image.new("RGB", (80, 40), "blue").save(source)
    ctx = ToolContext(
        settings=SimpleNamespace(
            fonts={"Inter": "unavailable.ttf"}, fonts_dir=tmp_path, default_text_font="Inter",
        ),
        run_dir=tmp_path, layers_dir=tmp_path, run_id="offline-deck",
    )
    ctx.state["design_spec"] = DesignSpec.model_validate({
        "brief": "Offline presentation",
        "artifact_type": "deck",
        "canvas": {"w_px": 1920, "h_px": 1080},
        "deck_html": {"slides": [
            {"slide_id": "intro", "title": "Results"},
            {"slide_id": "plot", "blocks": [
                {"block_id": "chart", "kind": "image", "src_path": str(source)},
            ]},
            {"slide_id": "data", "blocks": [
                {"block_id": "values", "kind": "table", "headers": ["Model"], "rows": [["A"]]},
            ]},
        ]},
    })
    with patch("autodesign.util.browser_render._launch_chromium", side_effect=RuntimeError("offline")):
        result = composite({}, ctx=ctx)

    assert result.status == "ok", result.error_message
    assert result.payload["frame_render_warnings"]
    with fitz.open(ctx.state["composition"].pdf_path) as document:
        assert document.page_count == 3
        for page in document:
            assert (page.rect.width, page.rect.height) == (1440, 810)
            pixmap = page.get_pixmap()
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            assert image.getextrema()[0][0] < 100
            if page.number == 1:
                assert image.getpixel((1050, 400))[2] > 230
                assert image.getpixel((1050, 400))[0] < 25


def test_deck_printing_only_active_slide_falls_back_to_complete_images(tmp_path: Path) -> None:
    html = tmp_path / "deck.html"
    html.write_text("<style>body{margin:0}</style>First<div hidden>Second</div>")
    images = [tmp_path / "first.png", tmp_path / "second.png"]
    for path, color in zip(images, ("red", "blue")):
        Image.new("RGB", (320, 180), color).save(path)

    pdf = tmp_path / "deck.pdf"
    result = export_deck_pdf(html, pdf, slide_w=640, slide_h=360, slide_pngs=images)

    assert result.paths == [pdf]
    with fitz.open(pdf) as document:
        assert document.page_count == 2
        assert document[0].get_pixmap().pixel(10, 10) == (255, 0, 0)
        assert document[1].get_pixmap().pixel(10, 10) == (0, 0, 255)


def test_incomplete_screenshots_do_not_produce_partial_deck(tmp_path: Path) -> None:
    first = tmp_path / "first.png"
    Image.new("RGB", (320, 180), "red").save(first)
    pdf = tmp_path / "deck.pdf"
    with patch("autodesign.util.browser_render._launch_chromium", side_effect=RuntimeError("offline")):
        result = export_deck_pdf(
            tmp_path / "deck.html", pdf, slide_w=640, slide_h=360,
            slide_pngs=[first, tmp_path / "missing.png"],
        )
    assert not result.paths
    assert not pdf.exists()
