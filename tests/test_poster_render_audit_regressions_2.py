from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import playwright.sync_api

from autodesign.tools import paper_poster_renderer
from autodesign.util import browser_render

_FALLBACK_ENVS = (
    "AUTODESIGN_ALLOW_CHROME_CHANNEL_FALLBACK",
    "DESIGN_ANYTHING_ALLOW_CHROME_CHANNEL_FALLBACK",
)


class _FakeChromium:
    """Bundled Chromium is missing; the system Chrome channel would start."""

    def __init__(self) -> None:
        self.launches: list[dict] = []

    def launch(self, *args, **kwargs):
        self.launches.append(dict(kwargs))
        if kwargs.get("channel") == "chrome":
            raise AssertionError("system Chrome must not be launched without opt-in")
        raise RuntimeError("Executable doesn't exist")


class _FakePlaywright:
    def __init__(self) -> None:
        self.chromium = _FakeChromium()
        self.running = False

    def start(self):
        self.running = True
        return self

    def stop(self) -> None:
        self.running = False

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def _poster_spec(w: int = 320, h: int = 200) -> SimpleNamespace:
    return SimpleNamespace(canvas={"w_px": w, "h_px": h})


def _env_without_chrome_fallback() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _FALLBACK_ENVS}


class PosterAuditBrowserPolicyTests(unittest.TestCase):
    def test_dom_fit_pass_uses_shared_launch_policy_and_install_hint(self) -> None:
        fake = _FakePlaywright()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, _env_without_chrome_fallback(), clear=True
        ), mock.patch.object(playwright.sync_api, "sync_playwright", lambda: fake):
            html_path = Path(tmp) / "poster.html"
            html_path.write_text("<div class='paper-poster'></div>", encoding="utf-8")
            result = paper_poster_renderer._apply_authored_paper_poster_dom_fit_pass(
                html_path,
                spec=_poster_spec(),
                frame=SimpleNamespace(),
            )

        self.assertEqual(fake.chromium.launches, [{"args": ["--no-sandbox"]}])
        self.assertEqual(result["backend"], "static")
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("scripts/install_playwright_browsers.py", result["warnings"][0])

    def test_dom_audit_uses_shared_launch_policy_and_install_hint(self) -> None:
        fake = _FakePlaywright()
        sanitized = paper_poster_renderer._SanitizedHtml(body_html="", css="")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, _env_without_chrome_fallback(), clear=True
        ), mock.patch.object(playwright.sync_api, "sync_playwright", lambda: fake):
            html_path = Path(tmp) / "poster.html"
            html_path.write_text("<div class='paper-poster'></div>", encoding="utf-8")
            audit = paper_poster_renderer.audit_authored_paper_poster_dom(
                html_path,
                spec=_poster_spec(),
                frame=SimpleNamespace(),
                sanitized=sanitized,
            )

        self.assertEqual(fake.chromium.launches, [{"args": ["--no-sandbox"]}])
        warnings = [
            w for w in audit.get("paper_poster_dom_warnings") or []
            if "playwright_dom_audit_failed" in w
        ]
        self.assertEqual(len(warnings), 1)
        self.assertIn("scripts/install_playwright_browsers.py", warnings[0])


class SharedChromiumTests(unittest.TestCase):
    def test_failed_shared_launch_stops_playwright_before_helpers_run(self) -> None:
        fake = _FakePlaywright()
        with mock.patch.dict(
            os.environ, _env_without_chrome_fallback(), clear=True
        ), mock.patch.object(playwright.sync_api, "sync_playwright", lambda: fake):
            with browser_render.shared_chromium() as browser:
                # A helper falls back to its own sync_playwright here; that
                # only works when the shared Playwright is no longer running.
                self.assertIsNone(browser)
                self.assertFalse(fake.running)


def _chromium_launches() -> bool:
    try:
        with playwright.sync_api.sync_playwright() as p:
            browser_render._launch_chromium(p).close()
        return True
    except Exception:
        return False


@unittest.skipUnless(_chromium_launches(), "Playwright Chromium is not installed")
class PosterRenderLaunchCountTests(unittest.TestCase):
    def test_render_shares_one_browser_for_fit_preview_pdf_and_dom_audit(self) -> None:
        frame = SimpleNamespace(
            kind="canvas",
            render_mode="authored_html",
            frame_id="poster_canvas",
            title="Launch count",
            authored_body_html=(
                '<header data-block-id="title"><h1>Launch count</h1></header>'
                '<article data-block-id="method">One browser serves the render.</article>'
            ),
            authored_css=".paper-poster{padding:24px;background:#fff}",
            style={"designer_owned_css": True},
            poster_size={"preset": "a1_landscape", "source": "test"},
            blocks=[
                {"block_id": "title", "kind": "text", "role": "title"},
                {"block_id": "method", "kind": "text", "role": "method"},
            ],
        )
        spec = SimpleNamespace(
            canvas={"w_px": 600, "h_px": 425, "dpi": 150},
            artifact_type="poster",
            html_artifact=SimpleNamespace(frames=[frame], title="Launch count"),
        )
        original_launch = playwright.sync_api.BrowserType.launch
        launches: list[dict] = []

        def counting_launch(self, *args, **kwargs):
            launches.append(dict(kwargs))
            return original_launch(self, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            playwright.sync_api.BrowserType, "launch", counting_launch
        ):
            iter_dir = Path(tmp)
            ctx = SimpleNamespace(
                state={"artifact_type": "poster"},
                settings=SimpleNamespace(
                    poster_preview_max_edge=None,
                    repo_root=Path(__file__).resolve().parents[1],
                ),
            )
            result = paper_poster_renderer.render_authored_paper_poster(
                spec, ctx, iter_dir=iter_dir, iter_num=1
            )

            self.assertEqual(result.preview.backend, "playwright")
            self.assertEqual(result.pdf.backend, "playwright-pdf")
            self.assertEqual(result.dom_audit["authored_dom_fit"]["backend"], "playwright")
            self.assertFalse(
                [w for w in result.dom_audit.get("paper_poster_dom_warnings") or [] if "playwright" in w]
            )
        # One shared launch for DOM fit, preview, PDF and DOM audit, plus the
        # poster gate audit's own launch (it lives in poster_gate_audit.py).
        self.assertEqual(len(launches), 2)


if __name__ == "__main__":
    unittest.main()
