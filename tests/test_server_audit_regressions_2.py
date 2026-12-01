"""Regression tests for the second audit fix wave (web server and runner)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from autodesign.config import Settings
from autodesign.runner import (
    PipelineRunner,
    _archive_superseded_resume_attempts,
    _load_resume_state,
)
from autodesign.schema import RunResult
from autodesign.util.io import sha256_file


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


if __name__ == "__main__":
    unittest.main()
