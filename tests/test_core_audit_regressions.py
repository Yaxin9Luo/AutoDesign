from __future__ import annotations

import ast
import dataclasses
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup

from autodesign import apply_edits, llm_backend
from autodesign.config import Settings
from autodesign.image_backend import GeminiImageBackend, ImageGenerationError
from autodesign.schema import ToolResultRecord

REPO_ROOT = Path(__file__).resolve().parents[1]


class _StatusError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class LlmRetryClassificationTests(unittest.TestCase):
    def test_known_client_error_is_not_retried_because_of_digits_in_its_message(self) -> None:
        error = _StatusError(
            "Error code: 400 - prompt is too long: 250000 tokens > 200000 maximum",
            status_code=400,
        )

        self.assertFalse(llm_backend._is_retryable_llm_error(error))

    def test_retryable_statuses_and_statusless_messages_still_retry(self) -> None:
        for status in (408, 409, 429, 500, 502, 503, 504, 529):
            with self.subTest(status=status):
                self.assertTrue(
                    llm_backend._is_retryable_llm_error(_StatusError("x", status_code=status))
                )
        self.assertTrue(llm_backend._is_retryable_llm_error(_StatusError("rate limit hit")))
        self.assertTrue(llm_backend._is_retryable_llm_error(_StatusError("read timeout")))
        self.assertFalse(llm_backend._is_retryable_llm_error(_StatusError("invalid request")))


class BackendRoleContractTests(unittest.TestCase):
    def test_every_make_backend_role_has_a_provider_setting(self) -> None:
        fields = {field.name for field in dataclasses.fields(Settings)}
        roles: dict[str, str] = {}
        for path in sorted((REPO_ROOT / "autodesign").rglob("*.py")):
            if path.name == "smoke.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name != "make_backend":
                    continue
                for keyword in node.keywords:
                    if keyword.arg == "role" and isinstance(keyword.value, ast.Constant):
                        roles[str(keyword.value.value)] = f"{path.name}:{node.lineno}"

        self.assertIn("claim_graph", roles)
        missing = {
            role: where for role, where in roles.items() if f"{role}_provider" not in fields
        }
        self.assertEqual(missing, {})


class ApplyEditsTextFailureTests(unittest.TestCase):
    def test_failed_text_render_is_skipped_instead_of_raising(self) -> None:
        div = BeautifulSoup(
            '<div data-kind="text" data-layer-id="t1" data-bbox-x="0" data-bbox-y="0" '
            'data-bbox-w="100" data-bbox-h="40">Hello</div>',
            "html.parser",
        ).div
        failed = ToolResultRecord(status="error", error_message="bbox out of bounds")

        with patch.object(apply_edits, "render_text_layer", return_value=failed):
            ctx = SimpleNamespace(
                settings=SimpleNamespace(fonts={}, default_text_font="NotoSansSC")
            )
            outcome = apply_edits._restore_text(div, "t1", "t1", 1, ctx=ctx)

        self.assertEqual(outcome, "skipped")


class GeminiEmptyResponseTests(unittest.TestCase):
    def test_response_without_parts_is_reported_as_a_safety_block(self) -> None:
        backend = GeminiImageBackend.__new__(GeminiImageBackend)
        backend.model = "gemini-test"
        backend._client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **_kwargs: SimpleNamespace(parts=None)
            )
        )

        with self.assertRaises(ImageGenerationError) as raised:
            backend.generate(prompt="p", aspect_ratio="1:1", image_size="1K")

        self.assertEqual(raised.exception.category, "safety_filter")


class AnthropicAuthTokenTests(unittest.TestCase):
    def test_auth_token_only_settings_reach_the_client(self) -> None:
        settings = SimpleNamespace(
            enable_interleaved_thinking=False,
            anthropic_api_key=None,
            anthropic_auth_token="token-123",
            anthropic_custom_headers={},
            anthropic_base_url=None,
            llm_http_timeout=30.0,
        )

        backend = llm_backend.AnthropicBackend(settings, "claude-test-model")

        self.assertEqual(backend.client.auth_token, "token-123")


class ChatSummaryTests(unittest.TestCase):
    def test_verdict_without_score_does_not_raise(self) -> None:
        from autodesign import chat
        from autodesign.schema import ArtifactType

        ref = SimpleNamespace(
            verdict="revise",
            score=None,
            artifact_type=ArtifactType.POSTER,
            n_layers=3,
            wall_s=12,
            run_dir="out/runs/x",
            run_id="x",
        )
        summary = chat._assistant_summary(SimpleNamespace(terminal_status="revise"), ref)

        self.assertIn("· revise ·", summary)


if __name__ == "__main__":
    unittest.main()
