"""Regression tests for the second audit fix wave (web server and runner)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi import UploadFile
from fastapi.testclient import TestClient
from starlette.requests import Request

from autodesign.config import Settings
from autodesign.runner import (
    PipelineRunner,
    _archive_superseded_resume_attempts,
    _load_resume_state,
)
from autodesign.schema import RunResult
from autodesign.llm_backend import make_backend
from autodesign.run_control import RunControlStore
from autodesign.util.io import sha256_file
from scripts import web_server


def _settings(out_dir: Path) -> Settings:
    return Settings(
        anthropic_api_key="",
        anthropic_base_url=None,
        gemini_api_key="",
        designer_model="test-designer",
        critic_model="test-critic",
        out_dir=out_dir,
    )


def _write_resumable_poster_run(run_dir: Path) -> None:
    """A failed poster run with a usable attempt_01 and an incomplete attempt_02."""
    author_dir = run_dir / "designer_author"
    attempt_one = author_dir / "attempt_01"
    attempt_two = author_dir / "attempt_02"
    attempt_one.mkdir(parents=True)
    attempt_two.mkdir(parents=True)
    (run_dir / "run_brief.json").write_text(
        json.dumps({"version": 1, "raw_user_brief": "hello", "designer_input_brief": "hello"}),
        encoding="utf-8",
    )
    (run_dir / "resume_state.json").write_text(
        json.dumps({"version": 1, "attachments": []}),
        encoding="utf-8",
    )
    (run_dir / "canvas_plan.json").write_text(
        json.dumps({"artifact_type": "poster"}),
        encoding="utf-8",
    )
    (run_dir / "run_events.jsonl").write_text(
        json.dumps({"event": "run.done", "terminal_status": "fail"}) + "\n",
        encoding="utf-8",
    )
    (run_dir / "run_control.json").write_text('{"state": "failed"}', encoding="utf-8")
    (run_dir / "worker_result.json").write_text('{"run_id": "parent"}', encoding="utf-8")
    (run_dir / "final").mkdir()
    (run_dir / "final" / "poster.html").write_text("<html>fallback</html>", encoding="utf-8")
    poster = attempt_one / "poster.html"
    poster.write_text("<html>attempt one</html>", encoding="utf-8")
    poster_sha = sha256_file(poster)
    (attempt_one / "validation_feedback.json").write_text(
        json.dumps({
            "attempt": 1,
            "validated_attempt": 1,
            "validated_attempt_dir": str(attempt_one.resolve()),
            "validated_poster_sha256": poster_sha,
            "invocation_poster_sha256": poster_sha,
            "issue_id": "some_issue",
        }),
        encoding="utf-8",
    )
    (attempt_one / "designer_author_log.json").write_text(
        json.dumps({
            "returncode": 0,
            "reason": "done_marker",
            "timeout": False,
            "poster_sha256": poster_sha,
        }),
        encoding="utf-8",
    )
    (attempt_two / "partial.txt").write_text("interrupted", encoding="utf-8")


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class WebRetryResumeForkTests(unittest.TestCase):
    """Finding: the web retry asked for a resume into a fresh run id, but the
    runner replaced that id with the parent's and mutated the parent run."""

    def test_resume_into_new_run_id_works_in_the_new_directory(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            out_dir = Path(raw).resolve() / "out"
            parent = out_dir / "runs" / "parent"
            child = out_dir / "runs" / "child"
            _write_resumable_poster_run(parent)
            child.mkdir(parents=True)
            (child / "run_control.json").write_text('{"state": "running"}', encoding="utf-8")
            parent_before = _tree(parent)
            observed: dict[str, Any] = {}

            def fake_run_inner(runner_self: PipelineRunner, *args: Any, **kwargs: Any) -> RunResult:
                run_id = args[5]
                resume_ctx = args[7]
                observed["run_id"] = run_id
                observed["resume_ctx"] = resume_ctx
                # The real _run_inner archives superseded attempts first; that
                # move must happen inside the new run, never in the parent.
                _archive_superseded_resume_attempts(resume_ctx)
                run_dir = runner_self.settings.out_dir / "runs" / run_id
                return RunResult(
                    run_id=run_id,
                    run_dir=str(run_dir),
                    artifact_type="poster",
                    terminal_status="fail",
                )

            with patch.object(PipelineRunner, "_run_inner", fake_run_inner):
                result = PipelineRunner(_settings(out_dir)).run(
                    "", run_id="child", resume_run="parent",
                )

            self.assertEqual(result.run_id, "child")
            self.assertEqual(observed["run_id"], "child")
            ctx = observed["resume_ctx"]
            self.assertEqual(ctx["prior_attempts"], 1)
            self.assertEqual(
                Path(ctx["previous_attempt_dir"]),
                child / "designer_author" / "attempt_01",
            )
            self.assertTrue((child / "designer_author" / "attempt_01" / "poster.html").is_file())
            self.assertTrue((child / "run_brief.json").is_file())
            self.assertTrue((child / "canvas_plan.json").is_file())
            # Superseded attempt was archived in the child copy.
            self.assertFalse((child / "designer_author" / "attempt_02").exists())
            # Control-plane files and the parent's delivery are not copied over.
            self.assertEqual(
                (child / "run_control.json").read_text(encoding="utf-8"),
                '{"state": "running"}',
            )
            self.assertFalse((child / "worker_result.json").exists())
            child_events = child / "run_events.jsonl"
            self.assertNotIn(
                "run.done",
                child_events.read_text(encoding="utf-8") if child_events.exists() else "",
            )
            self.assertFalse((child / "final").exists())
            # The parent run is byte-for-byte untouched.
            self.assertEqual(_tree(parent), parent_before)

    def test_refused_resume_into_new_run_id_reports_the_new_run(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            out_dir = Path(raw).resolve() / "out"
            parent = out_dir / "runs" / "parent"
            parent.mkdir(parents=True)  # no resume metadata: refused
            (out_dir / "runs" / "child").mkdir(parents=True)

            result = PipelineRunner(_settings(out_dir)).run(
                "", run_id="child", resume_run="parent",
            )

            self.assertEqual(result.terminal_status, "fail")
            self.assertEqual(result.run_id, "child")
            self.assertEqual(Path(result.run_dir), out_dir / "runs" / "child")
            self.assertIn("missing_resume_metadata", result.finalize_notes or "")

    def test_in_place_resume_still_uses_the_resumed_run_id(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            out_dir = Path(raw).resolve() / "out"
            parent = out_dir / "runs" / "parent"
            _write_resumable_poster_run(parent)
            observed: dict[str, Any] = {}

            def fake_run_inner(runner_self: PipelineRunner, *args: Any, **kwargs: Any) -> RunResult:
                del runner_self, kwargs
                observed["run_id"] = args[5]
                observed["resume_ctx"] = args[7]
                return RunResult(
                    run_id=args[5],
                    run_dir=str(parent),
                    artifact_type="poster",
                    terminal_status="fail",
                )

            with patch.object(PipelineRunner, "_run_inner", fake_run_inner):
                PipelineRunner(_settings(out_dir)).run("", resume_run="parent")

            self.assertEqual(observed["run_id"], "parent")
            self.assertEqual(
                Path(observed["resume_ctx"]["previous_attempt_dir"]),
                parent / "designer_author" / "attempt_01",
            )


class PassedSupervisedRunResumeTests(unittest.TestCase):
    """Finding: a passed web run logs `pipeline.finished`, not `run.done`, so
    resume treated it as unfinished and offered it as resumable."""

    def _passed_supervised_run(self, run_dir: Path, terminal_status: str) -> None:
        _write_resumable_poster_run(run_dir)
        (run_dir / "run_events.jsonl").write_text(
            json.dumps({
                "event": "pipeline.finished",
                "run_id": run_dir.name,
                "terminal_status": terminal_status,
            }) + "\n",
            encoding="utf-8",
        )

    def test_passed_supervised_poster_run_is_not_resumable(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir = Path(raw) / "passed"
            self._passed_supervised_run(run_dir, "pass")
            result = _load_resume_state(run_dir)
            self.assertNotIsInstance(result, dict)
            self.assertIn("already_finalized", result.finalize_notes or "")

    def test_failed_supervised_poster_run_stays_resumable(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir = Path(raw) / "failed"
            self._passed_supervised_run(run_dir, "fail")
            self.assertIsInstance(_load_resume_state(run_dir), dict)


def _header_request(headers: dict[str, str]) -> Request:
    return Request({
        "type": "http",
        "method": "POST",
        "path": "/api/generate",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
        ],
        "query_string": b"",
        "client": ("127.0.0.1", 0),
    })


class _StopAfterSettings(Exception):
    pass


class KimiAutoSwitchTests(unittest.IsolatedAsyncioTestCase):
    """Finding: the paper-poster Kimi -> Opus auto-switch in /api/generate
    rebuilt settings from the process environment and dropped every
    request override (keys, base URLs, per-agent models)."""

    _KIMI = "moonshotai/kimi-k2.6"
    _REQUEST_HEADERS = {
        "x-openrouter-key": "sk-or-v1-request-key",
        "x-model-critic": "request/critic-model",
        "x-custom-openai-key": "custom-fixture",
        "x-custom-openai-base": "https://compat.example.test/v1",
    }

    async def test_auto_switch_keeps_request_overrides(self) -> None:
        request = _header_request(self._REQUEST_HEADERS)
        with patch.dict(os.environ, {
            "DESIGNER_MODEL": self._KIMI,
            "OPENROUTER_API_KEY": "sk-or-v1-process-env-key",
        }):
            request_settings = web_server._settings_for_request(request)
        self.assertEqual(request_settings.designer_model, self._KIMI)
        captured: dict[str, Any] = {}

        def stop(settings: Any, *_args: Any, **_kwargs: Any) -> None:
            captured["settings"] = settings
            raise _StopAfterSettings

        with tempfile.TemporaryDirectory() as raw:
            with (
                patch.dict(os.environ, {
                    "DESIGNER_MODEL": self._KIMI,
                    "OPENROUTER_API_KEY": "sk-or-v1-process-env-key",
                }),
                patch.object(web_server, "UPLOADS_DIR", Path(raw)),
                patch.object(web_server, "_DEMO_MODE", False),
                patch.object(web_server, "_settings_for_request", return_value=request_settings),
                patch.object(web_server, "_require_artifact_runtime"),
                patch.object(web_server, "_web_paper_poster_settings", side_effect=lambda value: value),
                patch.object(
                    web_server,
                    "_paper_poster_author_cmd_resolution",
                    return_value={"available": True, "message": "", "source": "test"},
                ),
                patch("autodesign.util.paper_source_sanity.assert_valid_paper_source_pdf"),
                patch.object(web_server, "_append_event", side_effect=stop),
            ):
                with self.assertRaises(_StopAfterSettings):
                    await web_server.generate(
                        request,
                        brief="Make a poster for this paper",
                        artifact_type="poster",
                        palette_id="plum_sage",
                        baseline_artifact=None,
                        conversation_history=None,
                        prior_artifacts=None,
                        attachment_refs=None,
                        reference_poster_ref=None,
                        conversation_id=None,
                        template=None,
                        canvas_preset_id=None,
                        authoring_max_attempts=None,
                        files=[UploadFile(filename="paper.pdf", file=io.BytesIO(b"%PDF-1.4"))],
                        reference_poster=None,
                    )

        switched = captured["settings"]
        self.assertEqual(switched.designer_model, web_server._OPUS_FALLBACK)
        self.assertEqual(switched.anthropic_api_key, "sk-or-v1-request-key")
        self.assertEqual(switched.critic_model, "request/critic-model")
        self.assertEqual(switched.openai_compat_base_url, "https://compat.example.test/v1")

    def test_switched_settings_route_like_a_fresh_resolution(self) -> None:
        """`replace(designer_model=...)` must equal resolving the request again
        with the switched model, so provider routing cannot drift."""
        request = _header_request(self._REQUEST_HEADERS)
        with patch.dict(os.environ, {"DESIGNER_MODEL": self._KIMI}):
            kimi_settings = web_server._settings_for_request(request)
        with patch.dict(os.environ, {"DESIGNER_MODEL": web_server._OPUS_FALLBACK}):
            fresh = web_server._settings_for_request(request)
        switched = replace(kimi_settings, designer_model=web_server._OPUS_FALLBACK)
        self.assertEqual(switched, fresh)
        switched_backend = make_backend(switched, switched.designer_model, role="designer")
        fresh_backend = make_backend(fresh, fresh.designer_model, role="designer")
        self.assertIs(type(switched_backend), type(fresh_backend))
        self.assertEqual(type(switched_backend).__name__, "AnthropicBackend")


class HealthEnvironmentProfileCacheTests(unittest.TestCase):
    """Finding: every /api/health call re-ran the node / hyperframes / codex
    probes (0.4-0.85 s) while the launcher's readiness probe allows 1 s."""

    def setUp(self) -> None:
        patcher = patch.object(web_server, "_HEALTH_ENVIRONMENT_PROFILE_CACHE", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.builds = 0

        def build(**_kwargs: Any) -> dict[str, Any]:
            self.builds += 1
            return {"video": {"ready": True, "build": self.builds}}

        patcher = patch.object(web_server, "_environment_profile", side_effect=build)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _health(self) -> dict[str, Any]:
        return web_server.health(_header_request({}))

    def test_repeated_health_calls_reuse_the_environment_profile(self) -> None:
        first = self._health()
        second = self._health()
        self.assertEqual(self.builds, 1)
        self.assertEqual(
            first["backend_profile"]["environment"],
            second["backend_profile"]["environment"],
        )

    def test_environment_profile_is_rebuilt_after_ttl_or_path_change(self) -> None:
        self._health()
        far_future = time.monotonic() + web_server._HEALTH_ENVIRONMENT_PROFILE_TTL_S + 1
        with patch.object(web_server.time, "monotonic", return_value=far_future):
            self._health()
        self.assertEqual(self.builds, 2)
        with patch.dict(os.environ, {"PATH": os.environ.get("PATH", "") + os.pathsep + "/x"}):
            self._health()
        self.assertEqual(self.builds, 3)


class ApplyEditsOffEventLoopTests(unittest.TestCase):
    """Finding: /api/edits/apply parsed and patched the HTML inline on the
    event loop (28 s for 620 text nodes), stalling every other request."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = Path(self._tmp.name) / "out"
        self.runs_dir = self.out_dir / "runs"
        self.runs_dir.mkdir(parents=True)
        settings = replace(_settings(self.out_dir), anthropic_api_key="test-key")
        for current in (
            patch.object(web_server, "RUNS_DIR", self.runs_dir),
            patch.object(web_server, "_BOOT_OUT_DIR", self.out_dir),
            patch.object(web_server, "SETTINGS", settings),
            patch.object(web_server, "_RUN_ACCESS_CONTROL", False),
        ):
            current.start()
            self.addCleanup(current.stop)
        web_server._reset_web_run_runtime_for_tests()
        self.addCleanup(web_server._reset_web_run_runtime_for_tests)
        client_context = TestClient(web_server.app)
        self.client = client_context.__enter__()
        self.addCleanup(client_context.__exit__, None, None, None)

    def test_html_patch_runs_off_the_event_loop(self) -> None:
        source_run_id = "apply-edits-loop-source"
        store = RunControlStore(self.runs_dir)
        source = store.reserve(source_run_id, "landing")
        source = store.transition(source_run_id, source, "queued")
        source = store.transition(source_run_id, source, "running")
        source = store.transition(source_run_id, source, "completing")
        store.transition(source_run_id, source, "completed", publishable=True)
        source_html = self.runs_dir / source_run_id / "final" / "index.html"
        source_html.parent.mkdir(parents=True)
        source_html.write_text(
            """<!doctype html><main data-autodesign-artifact-root="landing">
            <div class="layer" data-layer-id="title" data-kind="text">Title</div>
            </main>""",
            encoding="utf-8",
        )
        observed: dict[str, bool] = {}

        def patch_probe(*_args: Any, **_kwargs: Any) -> None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                observed["on_event_loop"] = False
            else:
                observed["on_event_loop"] = True
            raise ValueError("stop after the patch step")

        with patch.object(web_server, "_patch_html_for_apply_edits", side_effect=patch_probe):
            response = self.client.post(
                "/api/edits/apply",
                data={
                    "run_id": source_run_id,
                    "artifact_type": "landing",
                    "edits_json": "{}",
                },
            )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("failed to patch HTML", response.text)
        self.assertEqual(observed, {"on_event_loop": False})


if __name__ == "__main__":
    unittest.main()
