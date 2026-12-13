from __future__ import annotations

import asyncio
import gc
from unittest.mock import patch

from scripts import web_server as server


def test_expire_only_finished_jobs_after_full_retention_interval(tmp_path):
    async def exercise():
        done = asyncio.create_task(asyncio.sleep(0))
        await done
        live = asyncio.current_task()
        runs = {
            key: server._RunState("poster") for key in
            ("finished", "active", "queued", "reserved", "expired", "monitoring", "selection", "failed")
        }
        runs["failed"].error = "failed before a monitor started"
        for key in ("finished", "monitoring", "selection"):
            runs[key].task = done
        runs["active"].task = live
        runs["queued"].queued = True
        runs["reserved"].reservation_token = "reserved"
        remote = server._OpenResearchJobState(
            job_id="remote", source_run_id="finished", artifact_id="art_finished",
            conversation_id="chat", request=server.AttemptForkRequest(),
        )
        remote.task = done
        matrix = server._HarnessMatrixJobState(matrix_id="matrix", matrix_dir=tmp_path)
        matrix.task = done
        matrix_result = tmp_path / "matrix.json"
        matrix_result.write_text("{}")
        exports = {("a", "b", "c"): "finished", ("d", "e", "f"): "active"}
        with (
            patch.object(server, "_JOB_RETENTION_HOURS", 1),
            patch.object(server, "_RUNS", runs),
            patch.object(server, "_PPTX_EXPORT_RUNS", exports),
            patch.object(server, "_ATTEMPT_SELECTION_TASKS", {"selection": live}),
            patch.object(server, "_HARNESS_MATRIX_JOBS", {"matrix": matrix}),
            patch.object(server, "_OPENRESEARCH_JOBS", {"remote": remote}),
        ):
            async def sweep():
                await server._expire_settled_jobs({"expired", "finished"}, {"monitoring"})
            await sweep()
            assert len(runs) == 8
            # Advancing the stored clock avoids disturbing the event loop.
            for job in (*runs.values(), matrix, remote):
                if job.settled_since is not None:
                    job.settled_since -= 3601
            await sweep()
            assert set(runs) == {"active", "queued", "reserved", "monitoring", "selection"}
            assert not server._OPENRESEARCH_JOBS and not server._HARNESS_MATRIX_JOBS
            assert list(exports.values()) == ["active"]
            assert matrix_result.exists()
            await sweep()
            assert "monitoring" in runs

    asyncio.run(exercise())


def test_run_locks_remain_shared_with_waiters_then_are_released():
    async def exercise():
        entered = asyncio.Event()
        key = (asyncio.get_running_loop(), "example")

        async def waiter():
            async with server._run_tree_lock("example"):
                entered.set()

        async with server._run_tree_lock("example"):
            task = asyncio.create_task(waiter())
            await asyncio.sleep(0)
            assert not entered.is_set()
            assert server._RUN_TREE_LOCKS[key].locked()
        await task
        assert entered.is_set()
        gc.collect()
        assert key not in server._RUN_TREE_LOCKS

    asyncio.run(exercise())
