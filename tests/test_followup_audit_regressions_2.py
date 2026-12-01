"""Regression tests for the follow-up audit fixes."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from autodesign import run_worker
from autodesign.agents import (
    external_author_process,
    external_landing_author,
    external_slides_author,
    external_video_author,
    reference_style_agent,
)


SECRET_NAMES = (
    "API_KEY",
    "APIKEY",
    "ACCESS_TOKEN",
    "AUTH_TOKEN",
    "HF_TOKEN",
    "GITHUB_TOKEN",
    "TOKEN",
    "X_SECRET",
    "PASSWORD",
    "AUTHORIZATION",
    "CREDENTIALS",
)
NON_SECRET_NAMES = (
    "TOKENIZERS_PARALLELISM",
    "MAX_TOKENS",
    "MAX_OUTPUT_TOKENS",
    "TOKEN_LIMIT",
)


def _value(name: str) -> str:
    return f"value-of-{name.lower()}"


def _copies():
    def process(cmd, env):
        return set(external_author_process.derive_external_author_sensitive_values(cmd, env))

    def landing(cmd, env):
        return set(external_landing_author._process_sensitive_values(cmd, None, env))

    def slides(cmd, env):
        return set(external_slides_author._process_sensitive_values(cmd, None, env))

    def video(cmd, env):
        return set(
            external_video_author._process_sensitive_values(
                cmd, env, SimpleNamespace(harness_api_key="")
            )
        )

    def reference_style(cmd, env):
        return set(reference_style_agent._reference_style_sensitive_values(cmd, None, env))

    return {
        "external_author_process": process,
        "external_landing_author": landing,
        "external_slides_author": slides,
        "external_video_author": video,
        "reference_style_agent": reference_style,
    }


class SecretNamePatternTests(unittest.TestCase):
    def test_every_redaction_copy_matches_secret_names_only(self) -> None:
        env = {name: _value(name) for name in SECRET_NAMES + NON_SECRET_NAMES}
        for copy_name, derive in _copies().items():
            values = derive(["author"], env)
            for name in SECRET_NAMES:
                with self.subTest(copy=copy_name, name=name):
                    self.assertIn(_value(name), values)
            for name in NON_SECRET_NAMES:
                with self.subTest(copy=copy_name, name=name):
                    self.assertNotIn(_value(name), values)

    def test_every_redaction_copy_handles_command_line_flags(self) -> None:
        command = [
            "author",
            "--api-key", "sk-flag-secret",
            "--token", "tok-flag-secret",
            "--max-tokens", "64000",
        ]
        for copy_name, derive in _copies().items():
            values = derive(command, {})
            with self.subTest(copy=copy_name):
                self.assertIn("sk-flag-secret", values)
                self.assertIn("tok-flag-secret", values)
                self.assertNotIn("64000", values)

    def test_worker_environment_scrub_matches_secret_names_only(self) -> None:
        for name in SECRET_NAMES:
            with self.subTest(name=name):
                self.assertTrue(run_worker._environment_value_is_sensitive(name, "x"))
        for name in NON_SECRET_NAMES + ("CLAUDE_CODE_MAX_OUTPUT_TOKENS",):
            with self.subTest(name=name):
                self.assertFalse(run_worker._environment_value_is_sensitive(name, "x"))


class CanvasIntentKnownArtifactTypeTests(unittest.TestCase):
    BRIEF = "Summarise our CVPR poster for a 10 minute talk"

    def test_known_artifact_type_replaces_text_inference(self) -> None:
        from autodesign.util.canvas_planner import parse_canvas_intent

        self.assertIsNone(parse_canvas_intent(self.BRIEF, artifact_type="deck"))
        self.assertEqual(
            parse_canvas_intent(self.BRIEF, artifact_type="poster")["template_id"],
            "cvpr-landscape",
        )
        # Without a known type the text inference still applies.
        self.assertEqual(parse_canvas_intent(self.BRIEF)["template_id"], "cvpr-landscape")

    def test_web_deck_brief_naming_cvpr_poster_is_not_rejected(self) -> None:
        from scripts import web_server

        web_server._validated_canvas_prompt(self.BRIEF, "deck")
        with self.assertRaises(web_server.HTTPException) as raised:
            web_server._validated_canvas_prompt("Use template: cvpr-landscape", "deck")
        self.assertEqual(raised.exception.status_code, 422)


class _FailingChromium:
    def __init__(self) -> None:
        self.launches: list[dict] = []

    def launch(self, **kwargs):
        self.launches.append(kwargs)
        raise RuntimeError("bundled chromium missing")


class _FakePlaywright:
    def __init__(self) -> None:
        self.chromium = _FailingChromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SharedChromiumLaunchPolicyTests(unittest.TestCase):
    def test_layout_grounder_uses_the_shared_launch_policy(self) -> None:
        from autodesign.util import browser_render, layout_grounder

        self.assertIs(layout_grounder._launch_chromium, browser_render._launch_chromium)

    def test_poster_measurement_does_not_fall_back_to_chrome_without_opt_in(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest import mock

        import importlib

        propose_paper_poster_html = importlib.import_module(
            "autodesign.tools.propose_paper_poster_html"
        )

        fake = _FakePlaywright()
        env = {
            key: value
            for key, value in __import__("os").environ.items()
            if not key.endswith("ALLOW_CHROME_CHANNEL_FALLBACK")
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            "os.environ", env, clear=True
        ), mock.patch("playwright.sync_api.sync_playwright", return_value=fake):
            ctx = SimpleNamespace(
                state={},
                run_dir=Path(tmp),
                settings=SimpleNamespace(repo_root=Path(tmp)),
            )
            result = propose_paper_poster_html._measure_dom_bboxes(
                "<p>x</p>", "", canvas={"w_px": 200, "h_px": 100}, ctx=ctx
            )
        self.assertEqual(result, {})
        self.assertEqual(fake.chromium.launches, [{"args": ["--no-sandbox"]}])


class DeletedConversationServerHistoryTests(unittest.TestCase):
    def _write_run(self, runs_dir, run_id: str) -> None:
        final_dir = runs_dir / run_id / "final"
        final_dir.mkdir(parents=True)
        (final_dir / "poster.html").write_text(
            "<html><body>poster</body></html>", encoding="utf-8"
        )

    def test_deleted_run_backed_conversation_stays_deleted(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from scripts import web_server

        with tempfile.TemporaryDirectory() as raw_tmp:
            root = Path(raw_tmp)
            runs_dir = root / "runs"
            self._write_run(runs_dir, "run_keep")
            self._write_run(runs_dir, "run_drop")
            history_path = root / "web_history.json"
            history_path.write_text(json.dumps({
                "v": 1,
                "conversations": {
                    "conv_saved": {
                        "id": "conv_saved",
                        "title": "Saved",
                        "created_at": 1,
                        "updated_at": 2,
                        "messages": [],
                        "artifacts": {},
                        "active_artifact_id": None,
                    },
                },
            }), encoding="utf-8")
            with (
                mock.patch.object(web_server, "RUNS_DIR", runs_dir),
                mock.patch.object(web_server, "WEB_HISTORY_PATH", history_path),
                mock.patch.object(web_server, "_RUN_ACCESS_CONTROL", False),
                # Design-session logs are read from the boot output directory.
                mock.patch.object(web_server, "_BOOT_OUT_DIR", root),
            ):
                before = web_server.history(
                    SimpleNamespace(), limit=25, include_design_sessions=False
                )
                self.assertIn("server_run_run_drop", before["conversations"])

                web_server.delete_history_conversation("server_run_run_drop")
                web_server.delete_history_conversation("conv_saved")
                after = web_server.history(
                    SimpleNamespace(), limit=25, include_design_sessions=False
                )
                with self.assertRaises(web_server.HTTPException) as raised:
                    web_server.history_conversation_detail(
                        "server_run_run_drop", SimpleNamespace()
                    )
                stored = json.loads(history_path.read_text(encoding="utf-8"))

        self.assertEqual(set(after["conversations"]), {"server_run_run_keep"})
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(
            stored["deleted_conversation_ids"],
            ["server_run_run_drop", "conv_saved"],
        )

    def test_delete_is_a_no_op_under_per_user_isolation(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest import mock

        from scripts import web_server

        with tempfile.TemporaryDirectory() as raw_tmp:
            history_path = Path(raw_tmp) / "web_history.json"
            with (
                mock.patch.object(web_server, "WEB_HISTORY_PATH", history_path),
                mock.patch.object(web_server, "_RUN_ACCESS_CONTROL", True),
            ):
                result = web_server.delete_history_conversation("server_run_x")
            self.assertFalse(history_path.exists())
        self.assertEqual(result, {"ok": True, "conversation_id": "server_run_x"})


if __name__ == "__main__":
    unittest.main()
