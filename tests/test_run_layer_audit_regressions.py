from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

from autodesign.editable_video_job import _rgba_from_hex
from autodesign.paper_bundle_jobs import PaperBundleJobStore
from autodesign.run_control import RunControlError, RunControlStore
from autodesign.run_supervisor import RunSupervisor
from autodesign.run_worker_protocol import VideoExportRetryWorkerRequest


class RetryWorkerExitTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_worker_dying_without_result_fails_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            runs_dir = Path(raw)
            supervisor = RunSupervisor(
                runs_dir,
                worker_command=[
                    sys.executable,
                    "-c",
                    "import sys; sys.stdin.buffer.read(); sys.exit(3)",
                ],
            )
            supervisor.control_store.reserve("child-run", "video", initial_state="queued")
            request = VideoExportRetryWorkerRequest(
                job_kind="video_export_retry",
                run_id="child-run",
                parent_run_id="parent-run",
                source_project="/nonexistent/project",
                conversation_id="conversation",
                baseline_artifact_json="",
                runs_dir=str(runs_dir),
            )

            await supervisor.start(request)
            outcome = await asyncio.wait_for(supervisor.wait("child-run"), timeout=30)

            self.assertFalse(outcome.ok)
            self.assertNotEqual(supervisor.control_store.read("child-run").state, "running")


class RunControlCorruptRecordTests(unittest.TestCase):
    def test_unreadable_control_record_raises_run_control_error(self) -> None:
        for payload in ("{trunc", "[]", '"text"'):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as raw:
                store = RunControlStore(Path(raw) / "runs")
                store.reserve("run-a", "poster")
                (Path(raw) / "runs" / "run-a" / "run_control.json").write_text(
                    payload, encoding="utf-8"
                )

                with self.assertRaises(RunControlError):
                    store.read("run-a")


class PaperBundleClaimRecoveryTests(unittest.TestCase):
    def test_corrupt_creation_claim_does_not_stop_restart_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "bundles"
            store = PaperBundleJobStore(root)
            claims = root / ".creation-claims"
            self.assertTrue(claims.is_dir())
            (claims / f"{'a' * 64}-{'b' * 64}.json").write_text("{not json", encoding="utf-8")

            self.assertEqual(store.recover_cancellation_barriers_after_restart(), ())


class EditableVideoColourTests(unittest.TestCase):
    def test_three_digit_hex_shadow_colour_is_expanded(self) -> None:
        self.assertEqual(_rgba_from_hex("#fff", 0.5), "rgba(255,255,255,0.5)")
        self.assertEqual(_rgba_from_hex("#0a1b2c", 1), "rgba(10,27,44,1)")


if __name__ == "__main__":
    unittest.main()
