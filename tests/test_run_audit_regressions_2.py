from __future__ import annotations

import errno
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from autodesign import video_pointer_transaction as video_pointer_transaction_module
from autodesign.attempt_candidates import (
    capture_attempt_candidate,
    load_selection_journal,
    write_selection_adapter_transaction,
)
from autodesign.attempt_selection import (
    promote_pending_selection,
    request_attempt_selection,
    transition_selection,
)
from autodesign.run_control import RunCancelled, RunControlError, RunControlStore
from autodesign.tools._contract import ToolContext
from autodesign.tools.finalize import finalize
from tests.test_video_runner_finalize import _context, _install_passed_delivery


class VideoPointerForwardFailureTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "uses the POSIX dir-fd rename seam")
    def test_non_conflict_publish_error_restores_prior_pointer(self) -> None:
        prior = b'{"sentinel":"prior"}\n'
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "video-run"
            ctx = _context(run_dir)
            _install_passed_delivery(ctx)
            pointer = run_dir / "final" / "video_delivery.json"
            pointer.parent.mkdir()
            pointer.write_bytes(prior)
            real_move = video_pointer_transaction_module._atomic_no_replace_rename
            failed = False

            def fail_publish(parent, source, destination):
                nonlocal failed
                if (
                    not failed
                    and os.fspath(destination) == pointer.name
                    and os.fspath(source).endswith(".new")
                ):
                    failed = True
                    raise OSError(errno.EIO, "injected publish I/O error")
                return real_move(parent, source, destination)

            with patch.object(
                video_pointer_transaction_module,
                "_atomic_no_replace_rename",
                side_effect=fail_publish,
            ):
                result = finalize({}, ctx=ctx)

            self.assertTrue(failed, "publish rename was not reached")
            self.assertEqual(result.status, "error")
            self.assertTrue(pointer.is_file(), "delivery pointer was left absent")
            self.assertEqual(pointer.read_bytes(), prior)


class InterruptedPromotionTests(unittest.TestCase):
    def _selected_run(self, root: Path):
        run_dir = root / "run-1"
        attempt_dir = run_dir / "landing_author" / "attempt_01"
        attempt_dir.mkdir(parents=True)
        (attempt_dir / "index.html").write_text(
            "<!doctype html><h1>Attempt 1</h1>",
            encoding="utf-8",
        )
        (attempt_dir / "preview.png").write_bytes(b"preview-1")
        (attempt_dir / "validation.json").write_text(
            '{"accepted": true}',
            encoding="utf-8",
        )
        candidate = capture_attempt_candidate(
            run_dir=run_dir,
            attempt_dir=attempt_dir,
            artifact_type="landing",
            attempt=1,
            max_attempts=4,
            source_path="index.html",
            dependency_paths=[],
            preview_paths=["preview.png"],
            validation_summary_path="validation.json",
            safety_state="ready",
            hard_blockers=[],
            warnings=[],
        )
        request_attempt_selection(
            run_dir=run_dir,
            run_id=run_dir.name,
            attempt=1,
            expected_candidate_sha256=candidate.source_sha256,
            idempotency_key="interrupted",
        )
        ctx = ToolContext(
            settings=SimpleNamespace(),
            run_dir=run_dir,
            layers_dir=run_dir / "layers",
            run_id=run_dir.name,
        )
        return run_dir, candidate, ctx

    def test_cancel_before_promoter_start_resumes_on_next_call(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, candidate, ctx = self._selected_run(Path(raw))
            calls: list[str] = []

            def cancel_at(phase: str) -> None:
                if phase == "attempt_selection.before_transaction_start":
                    raise RunCancelled(ctx.run_id, phase)

            with patch.object(ctx, "raise_if_cancelled", side_effect=cancel_at):
                with self.assertRaises(RunCancelled):
                    promote_pending_selection(
                        ctx,
                        promoter=lambda _ctx, chosen: calls.append(
                            chosen.candidate_id
                        ),
                    )
            self.assertEqual(load_selection_journal(run_dir).state, "promoting")

            outcome = promote_pending_selection(
                ctx,
                promoter=lambda _ctx, chosen: calls.append(chosen.candidate_id),
            )

            self.assertEqual(outcome, "complete")
            self.assertEqual(calls, [candidate.candidate_id])
            self.assertEqual(load_selection_journal(run_dir).state, "complete")

    def test_started_promotion_is_not_replayed(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, _candidate, ctx = self._selected_run(Path(raw))
            journal = load_selection_journal(run_dir)
            transition_selection(run_dir, "promoting")
            write_selection_adapter_transaction(
                run_dir,
                {
                    "run_id": journal.run_id,
                    "candidate_id": journal.candidate_id,
                    "candidate_sha256": journal.candidate_sha256,
                    "idempotency_key": journal.idempotency_key,
                    "artifact_id": "art_run-1",
                    "phase": "started",
                    "updated_at": "2026-12-01T00:00:00+00:00",
                },
            )
            calls: list[str] = []

            outcome = promote_pending_selection(
                ctx,
                promoter=lambda _ctx, chosen: calls.append(chosen.candidate_id),
            )

            self.assertEqual(outcome, "in_progress")
            self.assertEqual(calls, [])


class RunControlUnknownRunTests(unittest.TestCase):
    def test_operations_on_unknown_run_do_not_create_its_directory(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            runs_dir = Path(raw)
            store = RunControlStore(runs_dir)

            for operation in (
                lambda: store.read("unknown-run"),
                lambda: store.request_cancel("unknown-run"),
                lambda: store.assert_writable("unknown-run"),
                lambda: store.transition("unknown-run", ("queued", 0), "running"),
            ):
                with self.assertRaisesRegex(RunControlError, "does not exist"):
                    operation()

            self.assertEqual(list(runs_dir.iterdir()), [])
            reserved = store.reserve("unknown-run", "poster")
            self.assertEqual(store.read("unknown-run"), reserved)


if __name__ == "__main__":
    unittest.main()
