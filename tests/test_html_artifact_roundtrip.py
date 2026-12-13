"""Keep local assets and saved DOM edits intact through publication and export."""

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz
import pytest
from bs4 import BeautifulSoup
from PIL import Image

from autodesign.agents import external_landing_author as landing
from autodesign.agents import external_slides_author as slides
from autodesign.artifact_edit_job import (
    ArtifactEditJobError,
    _apply_authored_paper_poster_edits,
)
from autodesign.util.browser_render import BrowserRenderResult
from autodesign.util.css_declaration_transform import parse_inline_style
from scripts import web_server


def test_landing_publishes_dependencies_of_styles_in_preloaded_assets(tmp_path: Path):
    source = tmp_path / "index.html"
    source.write_text('<link rel="stylesheet" href="assets/site.css">')
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/site.css").write_text("main { background: url(../art/bg.png) }")
    (tmp_path / "art").mkdir()
    (tmp_path / "art/bg.png").write_bytes(b"picture")
    target = tmp_path / "final"
    landing._copy_landing_dependency_closure(tmp_path, target, source)
    assert (target / "art/bg.png").read_bytes() == b"picture"


def test_encoded_filename_survives_validation_and_publication(tmp_path: Path):
    image = tmp_path / "figure#1.png"
    image.write_bytes(b"picture")
    ref = "figure%231.png?v=2#crop"
    html = f'<img src="{ref}">'
    source = tmp_path / "slides.html"
    source.write_text(html)
    assert not slides._local_closure_issues(BeautifulSoup(html, "html.parser"), html, tmp_path)
    assert image in slides._slides_dependency_closure_files(tmp_path, source)
    assert landing._local_dependency_path(tmp_path, ref) == image
    assert image in landing._landing_dependency_closure_files(tmp_path, source)


def test_run_url_roundtrips_literal_delimiters(tmp_path: Path):
    relative = "final/figure #1?.png"
    with patch.object(web_server, "RUNS_DIR", tmp_path):
        url = web_server._run_file_url("abc", relative)
        assert "figure%20%231%3F.png" in url
        assert web_server._path_from_run_file_url(url + "#crop") == (tmp_path / "abc" / relative).resolve()


def test_layer_edits_preserve_embedded_images_and_quoted_values():
    layer = BeautifulSoup("<div></div>", "html.parser").div
    layer["style"] = (
        'background:url("data:image/png;base64,YQ==");--Label:"x;y";'
        'COLOR:var(--Brand);left:1px;top:2px'
    )
    web_server._patch_layer_bbox(layer, {"x": 20, "y": "1e999"})
    web_server._patch_text_layer(layer, {"font_size_px": 22, "line_height": "NaN"})
    assert parse_inline_style(layer["style"]) == {
        "background": 'url("data:image/png;base64,YQ==")',
        "--Label": '"x;y"', "color": "var(--Brand)",
        "left": "20px", "top": "2px", "font-size": "22px",
    }


def test_dom_delete_recognizes_bare_root_but_never_deletes_it(tmp_path: Path):
    source = tmp_path / "index.html"
    source.write_text('<main data-autodesign-artifact-root><h1>Title</h1><p>Remove</p></main>')
    saved = tmp_path / "edited.html"
    web_server._patch_html_for_apply_edits(source, saved, {"layout": [
        {"kind": "dom_delete", "selector": "p"},
        {"kind": "dom_delete", "selector": "main"},
    ]})
    doc = BeautifulSoup(saved.read_text(), "html.parser")
    assert doc.main.h1.text == "Title"
    assert doc.p is None


def test_standalone_html_embeds_local_files_and_keeps_data_srcset(tmp_path: Path):
    source = tmp_path / "index.html"
    (tmp_path / "styles").mkdir()
    (tmp_path / "styles/site.css").write_text("main { background: url('../fig%231.png') }")
    (tmp_path / "fig#1.png").write_bytes(b"picture")
    data_url = "data:image/png;base64,cGljdHVyZQ=="
    source.write_text(
        '<link rel="stylesheet" media="screen" href="./styles/site.css">'
        '<video poster="./fig%231.png"></video>'
        f'<img src="./fig%231.png" srcset="{data_url} 1x, ./fig%231.png 2x">'
    )
    output = tmp_path / "export.html"
    web_server._write_standalone_html(source, output)
    doc = BeautifulSoup(output.read_text(), "html.parser")
    assert doc.img["src"] == doc.video["poster"] == data_url
    assert doc.img["srcset"] == f"{data_url} 1x, {data_url} 2x"
    assert doc.link["media"] == "screen"
    assert doc.link["href"].startswith("data:text/css;base64,")
    assert data_url in base64.b64decode(doc.link["href"].split(",", 1)[1]).decode()


def test_failed_poster_render_cannot_publish_the_previous_preview(tmp_path: Path):
    original = tmp_path / "source/poster.html"
    original.parent.mkdir()
    original.write_text('<main class="paper-poster">Old</main>')
    original.with_name("preview.png").write_bytes(b"old preview")
    edited = tmp_path / "draft.html"
    edited.write_text('<main class="paper-poster">Edited</main>')
    settings = SimpleNamespace(repo_root=tmp_path, poster_preview_max_edge=1024)
    failure = BrowserRenderResult(backend="pillow-fallback", warnings=["capture failed"])
    with (
        patch("autodesign.artifact_edit_job.screenshot_html", return_value=failure),
        pytest.raises(ArtifactEditJobError, match="artifact_edit_render_failed"),
    ):
        _apply_authored_paper_poster_edits(
            original, edited, settings, "child", "source", {},
            work_dir=tmp_path / "child", required_color_system={},
        )
    assert not (tmp_path / "child/final/preview.png").exists()


def test_web_pdf_download_includes_inactive_slides(tmp_path: Path):
    final = tmp_path / "slides-run/final"
    (final / "slides").mkdir(parents=True)
    (final / "deck.html").write_text(
        '<section class="deck-slide">First</section>'
        '<section class="deck-slide" style="display:none">Second</section>'
    )
    for idx, color in enumerate(("red", "green")):
        Image.new("RGB", (160, 90), color).save(final / "slides" / f"slide_{idx:02d}.png")
    request = web_server.ArtifactExportRequest(
        artifact={
            "artifact_id": "art_slides-run", "name": "demo", "artifact_type": "deck",
            "canvas": {"w": 1920, "h": 1080},
        },
        format="pdf",
    )
    with patch.object(web_server, "RUNS_DIR", tmp_path):
        result = web_server._export_artifact_sync(request)
    with fitz.open(final / "exports" / result.filename) as pdf:
        assert pdf.page_count == 2
        assert pdf[0].rect == pdf[1].rect


def test_failed_export_cannot_serve_an_old_pdf(tmp_path: Path):
    final = tmp_path / "demo/final"
    (final / "exports").mkdir(parents=True)
    (final / "poster.html").write_text("<main>New poster</main>")
    request = web_server.ArtifactExportRequest(
        artifact={"artifact_id": "art_demo", "name": "demo", "artifact_type": "poster"},
        format="pdf",
    )
    old = final / "exports/demo.pdf"
    old.write_bytes(b"previous")
    with (
        patch.object(web_server, "RUNS_DIR", tmp_path),
        patch.object(web_server, "export_html_pdf", return_value=BrowserRenderResult(backend="chromium")),
        pytest.raises(web_server.HTTPException) as error,
    ):
        web_server._export_artifact_sync(request)
    assert error.value.status_code == 500
    assert "PDF export failed" in error.value.detail
    assert old.read_bytes() == b"previous"
