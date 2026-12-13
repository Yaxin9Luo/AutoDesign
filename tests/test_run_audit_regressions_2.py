from __future__ import annotations

import asyncio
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
    reconcile_attempt_selection,
    request_attempt_selection,
    transition_selection,
)
from autodesign.run_control import RunCancelled, RunControlError, RunControlStore
from autodesign.run_supervisor import RunSupervisor
from autodesign.tools._contract import ToolContext
from autodesign.tools.finalize import finalize
from autodesign.util.logging import read_jsonl_events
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

            self.assertEqual(outcome, "reconciliation_required")
            self.assertEqual(load_selection_journal(run_dir).state, outcome)
            self.assertEqual(calls, [])

    def test_late_commit_supersedes_manual_absence_without_replay(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, candidate, ctx = self._selected_run(Path(raw))
            journal = load_selection_journal(run_dir)
            transition_selection(run_dir, "promoting")
            (run_dir / "final").mkdir(exist_ok=True)
            (run_dir / "final/index.html").write_text("already published")
            outcome = promote_pending_selection(ctx, promoter=lambda *_: self.fail("replayed"))
            self.assertEqual(outcome, "reconciliation_required")
            identity = {
                "run_id": journal.run_id,
                "candidate_id": candidate.candidate_id,
                "candidate_sha256": candidate.source_sha256,
                "idempotency_key": journal.idempotency_key,
                "artifact_id": "art_existing",
                "phase": "committed",
            }

            def confirm_absence():
                return reconcile_attempt_selection(
                    run_dir=run_dir, attempt=candidate.attempt,
                    expected_candidate_sha256=candidate.source_sha256,
                    idempotency_key=journal.idempotency_key,
                    decision="not_delivered", delivery_present=lambda _: False,
                    writable_guard=lambda: None,
                )

            write_selection_adapter_transaction(run_dir, {**identity, "idempotency_key": "other"})
            with self.assertRaisesRegex(ValueError, "different selection"):
                confirm_absence()
            write_selection_adapter_transaction(run_dir, identity)
            resolved = confirm_absence()
            self.assertEqual(resolved.state, "complete")
            self.assertEqual(resolved.artifact_id, "art_existing")
            self.assertEqual(promote_pending_selection(ctx, promoter=lambda *_: self.fail("replayed")), "complete")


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


class RecoverCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_recover_propagates_its_own_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            runs_dir = Path(raw)
            run_id = "recover-cancelled"
            store = RunControlStore(runs_dir)
            queued = store.reserve(run_id, "poster", initial_state="queued")
            running = store.transition(run_id, queued, "running")
            store.transition(run_id, running, "failed", publishable=False)
            supervisor = RunSupervisor(runs_dir, control_store=store, grace_s=0.2)
            monitor_cancelled_once = asyncio.Event()

            async def stubborn_monitor() -> None:
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    # Absorb recover()'s own cancel so its second wait runs.
                    monitor_cancelled_once.set()
                await asyncio.sleep(30)

            monitor = asyncio.create_task(stubborn_monitor())
            supervisor._active[run_id] = SimpleNamespace(
                process=SimpleNamespace(returncode=0),
                monitor_task=monitor,
            )
            recovery = asyncio.create_task(supervisor.recover(run_id))
            await asyncio.wait_for(monitor_cancelled_once.wait(), timeout=5)
            recovery.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(recovery, timeout=5)
            self.assertTrue(monitor.done())


class TerminalRecoverySweepTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeat_recover_of_clean_terminal_run_skips_process_sweep(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            runs_dir = Path(raw)
            run_id = "finished-run"
            store = RunControlStore(runs_dir)
            queued = store.reserve(run_id, "poster", initial_state="queued")
            running = store.transition(run_id, queued, "running")
            store.transition(run_id, running, "cancelling")
            store.finalize_cancel(run_id, {"termination_verified": True})
            supervisor = RunSupervisor(runs_dir, control_store=store)
            sweeps: list[str] = []
            real_sweep = supervisor._terminate_recovered_worker

            async def counting_sweep(target: str, record) -> bool:
                sweeps.append(target)
                return await real_sweep(target, record)

            supervisor._terminate_recovered_worker = counting_sweep

            await supervisor.recover(run_id)
            await supervisor.recover(run_id)
            await supervisor.recover(run_id)

            self.assertEqual(sweeps, [run_id])
            terminal = [
                event
                for event in read_jsonl_events(runs_dir / run_id / "run_events.jsonl")
                if event.get("event") == "run.cancelled"
            ]
            self.assertEqual(len(terminal), 1)

    async def test_unverified_terminal_recovery_is_retried(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            runs_dir = Path(raw)
            run_id = "unverified-run"
            store = RunControlStore(runs_dir)
            queued = store.reserve(run_id, "poster", initial_state="queued")
            running = store.transition(run_id, queued, "running")
            store.transition(run_id, running, "failed", publishable=False)
            supervisor = RunSupervisor(runs_dir, control_store=store)
            sweeps: list[str] = []

            async def failing_sweep(target: str, _record) -> bool:
                sweeps.append(target)
                return False

            supervisor._terminate_recovered_worker = failing_sweep

            await supervisor.recover(run_id)
            await supervisor.recover(run_id)

            self.assertEqual(sweeps, [run_id, run_id])


class PortableControlWriteTests(unittest.TestCase):
    def test_portable_control_write_closes_temp_file_before_rename(self) -> None:
        # The path-based branch runs on Windows, where an open file cannot
        # be renamed; the temporary descriptor must be closed first.
        from autodesign import attempt_candidates as attempt_candidates_module

        with tempfile.TemporaryDirectory() as raw:
            control = Path(raw)
            context = SimpleNamespace(
                control_reference=control,
                assert_unchanged=lambda: None,
            )
            real_open = os.open
            real_replace = os.replace
            opened: list[int] = []
            still_open_at_rename: list[bool] = []

            def recording_open(*args, **kwargs):
                descriptor = real_open(*args, **kwargs)
                opened.append(descriptor)
                return descriptor

            def checking_replace(source, destination):
                try:
                    os.fstat(opened[-1])
                except OSError:
                    still_open_at_rename.append(False)
                else:
                    still_open_at_rename.append(True)
                return real_replace(source, destination)

            with (
                patch.object(attempt_candidates_module.os, "open", recording_open),
                patch.object(
                    attempt_candidates_module.os,
                    "replace",
                    checking_replace,
                ),
            ):
                attempt_candidates_module._write_opened_control_json(
                    context,
                    "selection.json",
                    {"state": "requested"},
                )

            self.assertEqual(still_open_at_rename, [False])
            self.assertEqual(
                (control / "selection.json").read_text(encoding="utf-8"),
                '{\n  "state": "requested"\n}',
            )
            self.assertEqual(
                sorted(path.name for path in control.iterdir()),
                ["selection.json"],
            )


class PaperBundleOrphanQuarantineTests(unittest.TestCase):
    def test_orphan_directory_handle_is_closed_before_rename(self) -> None:
        # Windows cannot rename a directory while a handle to it is open.
        from autodesign import paper_bundle_jobs as paper_bundle_jobs_module

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "bundles"
            store = paper_bundle_jobs_module.PaperBundleJobStore(root)
            (root / "orphan-job").mkdir()
            real_open_at = paper_bundle_jobs_module._open_directory_at
            real_close = paper_bundle_jobs_module._close_directory
            real_replace = paper_bundle_jobs_module._replace_at
            orphan_handles: list[object] = []
            closed: list[object] = []
            open_at_rename: list[bool] = []

            def recording_open_at(parent, name, **kwargs):
                handle = real_open_at(parent, name, **kwargs)
                if name == "orphan-job":
                    orphan_handles.append(handle)
                return handle

            def recording_close(handle):
                closed.append(handle)
                return real_close(handle)

            def checking_replace(source, source_name, destination, destination_name):
                if source_name == "orphan-job":
                    open_at_rename.append(
                        any(handle not in closed for handle in orphan_handles)
                    )
                return real_replace(source, source_name, destination, destination_name)

            with (
                patch.object(
                    paper_bundle_jobs_module,
                    "_open_directory_at",
                    recording_open_at,
                ),
                patch.object(
                    paper_bundle_jobs_module,
                    "_close_directory",
                    recording_close,
                ),
                patch.object(
                    paper_bundle_jobs_module,
                    "_replace_at",
                    checking_replace,
                ),
                store._root_lock() as root_fd,
            ):
                store._quarantine_safe_orphans_unlocked(root_fd)

            self.assertEqual(open_at_rename, [False])
            self.assertFalse((root / "orphan-job").exists())
            self.assertEqual(
                [path.name.startswith("orphan-job-") for path in (root / ".quarantine").iterdir()],
                [True],
            )


class AppendedWorkerEventReadTests(unittest.TestCase):
    def test_reads_only_complete_appended_events(self) -> None:
        from autodesign.run_supervisor import _read_appended_jsonl_events

        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "worker_events.jsonl"
            events, position = _read_appended_jsonl_events(path, (None, 0))
            self.assertEqual(events, [])

            path.write_bytes(b'{"seq": 1}\n{"seq": 2')
            events, position = _read_appended_jsonl_events(path, position)
            self.assertEqual(events, [{"seq": 1}])

            with path.open("ab") as handle:
                handle.write(b'}\n{"seq": 3}\n')
            events, position = _read_appended_jsonl_events(path, position)
            self.assertEqual(events, [{"seq": 2}, {"seq": 3}])
            events, position = _read_appended_jsonl_events(path, position)
            self.assertEqual(events, [])

            replacement = Path(raw) / "replacement.jsonl"
            replacement.write_bytes(b'{"seq": 9}\n')
            os.replace(replacement, path)
            events, position = _read_appended_jsonl_events(path, position)
            self.assertEqual(events, [{"seq": 9}])


if __name__ == "__main__":
    unittest.main()
