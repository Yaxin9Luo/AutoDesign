from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from scripts import web_server


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 0),
        }
    )


class WebServerAuditRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_harness_matrix_relative_paper_path_is_a_400_not_a_name_error(self) -> None:
        req = web_server.HarnessMatrixRequest(
            paper_path="definitely/not/a/real/paper.pdf",
            prompt="make a poster",
        )
        with (
            patch.object(web_server, "_DEMO_MODE", False),
            patch.object(web_server, "_settings_for_request", return_value=object()),
            patch.object(web_server, "_request_env_overrides", return_value=({}, False)),
        ):
            with self.assertRaises(HTTPException) as rejected:
                await web_server.start_harness_matrix(req, _request())

        self.assertEqual(rejected.exception.status_code, 400)
        self.assertIn("paper not found", str(rejected.exception.detail))
        self.assertIn(str(web_server._REPO_ROOT), str(rejected.exception.detail))

    async def test_download_event_writes_accepted_event_under_the_out_dir(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            out_dir = Path(raw)
            with (
                patch.object(web_server, "SETTINGS", None),
                patch.object(web_server, "_BOOT_OUT_DIR", out_dir),
                patch.object(
                    web_server,
                    "load_settings",
                    side_effect=AssertionError("design events must not need credentials"),
                ),
            ):
                result = await web_server.design_events(
                    web_server.DesignEventRequest(
                        conversation_id="conv-audit",
                        event="artifact.downloaded",
                        artifact_id="artifact-1",
                    ),
                    _request(),
                )

            events_path = Path(result["path"])
            self.assertTrue(events_path.is_relative_to(out_dir))
            events = events_path.read_text(encoding="utf-8")
            self.assertIn('"artifact.downloaded"', events)
            self.assertIn('"artifact.accepted"', events)

    def test_export_canvas_size_falls_back_when_canvas_is_not_positive(self) -> None:
        self.assertIsNone(web_server._positive_int(0))
        self.assertIsNone(web_server._positive_int(-4))
        self.assertEqual(web_server._positive_int("42"), 42)
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "index.html"
            source.write_text("<html><body data-w='1280' data-h='720'></body></html>", encoding="utf-8")
            self.assertEqual(
                web_server._html_export_canvas_size(source, {}, {"w": 0, "h": 0}),
                (1280, 720),
            )

    def test_attachment_ref_names_are_matched_literally(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            uploads = Path(raw)
            (uploads / "someone-else").mkdir()
            other = uploads / "someone-else" / "private_paper.pdf"
            other.write_bytes(b"%PDF-other")
            with patch.object(web_server, "UPLOADS_DIR", uploads):
                self.assertEqual(
                    web_server._find_uploads_by_attachment_refs('[{"name": "*.pdf"}]'),
                    [],
                )
                self.assertEqual(
                    web_server._find_uploads_by_attachment_refs(
                        '[{"name": "private_paper.pdf", "size": 10}]'
                    ),
                    [other],
                )

    async def test_demo_mode_blocks_agent_pptx_export_on_the_legacy_route(self) -> None:
        req = web_server.ArtifactExportRequest(artifact={}, format="pptx")
        with (
            patch.object(web_server, "_DEMO_MODE", True),
            patch.object(
                web_server,
                "_export_artifact_sync",
                side_effect=AssertionError("the coding agent must not run in demo mode"),
            ),
        ):
            with self.assertRaises(HTTPException) as rejected:
                await web_server.export_artifact(req, _request())

        self.assertEqual(rejected.exception.status_code, 403)
        self.assertEqual(rejected.exception.detail["code"], "demo_export_disabled")

    async def test_unknown_api_path_is_a_404_even_when_the_spa_is_built(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            dist = Path(raw)
            (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
            with (
                patch.object(web_server, "WEB_DIST_DIR", dist),
                patch.object(web_server, "WEB_DIST_INDEX", dist / "index.html"),
            ):
                for path in ("api", "api/definitely-not-a-route", "api/runs/x/nope"):
                    with self.subTest(path=path), self.assertRaises(HTTPException) as missing:
                        await web_server.local_web_app(path)
                    self.assertEqual(missing.exception.status_code, 404)

                shell = await web_server.local_web_app("history/some-conversation")
                self.assertEqual(Path(shell.path), dist / "index.html")

    def test_clamping_helpers_keep_their_own_names(self) -> None:
        self.assertEqual(web_server._clamped_int(0, minimum=80), 80)
        self.assertEqual(
            web_server._clamped_float("5.0", 1.0, min_value=0.5, max_value=2.0),
            2.0,
        )
        self.assertIsNone(web_server._positive_float(0))


if __name__ == "__main__":
    unittest.main()
