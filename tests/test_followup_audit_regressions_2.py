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


if __name__ == "__main__":
    unittest.main()
