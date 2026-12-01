from __future__ import annotations

import importlib
import json
import os
import subprocess
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from autodesign.schema import DesignSpec
from autodesign.tools import ToolContext
from autodesign.tools.propose_design_spec import _persist_design_spec_snapshot
from autodesign.util.design_spec_fingerprint import design_spec_sha256

composite = importlib.import_module("autodesign.tools.composite")


def _poster_spec(brief: str) -> DesignSpec:
    return DesignSpec.model_validate(
        {"brief": brief, "artifact_type": "poster", "canvas": {"w_px": 1200, "h_px": 1600}}
    )


def _commit(ctx: ToolContext, spec: DesignSpec) -> None:
    commit = _persist_design_spec_snapshot(
        spec, ctx=ctx, is_revision=ctx.state.get("design_spec") is not None
    )
    ctx.state["design_spec"] = spec
    ctx.state["spec_revision_count"] = commit.revision
    ctx.state["design_spec_sha256"] = commit.design_spec_sha256


def _authored_payload(iteration: int, blockers: int) -> dict[str, object]:
    return {
        "artifact_type": "poster",
        "render_mode": "authored_html",
        "iteration": iteration,
        "design_feedback": {"counts": {"blocker": blockers}},
    }


class DogfoodBestPosterRollbackTests(unittest.TestCase):
    def test_rollback_keeps_persisted_spec_in_step_with_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "layers").mkdir()
            ctx = ToolContext(
                settings=SimpleNamespace(poster_harness_mode="dogfood"),
                run_dir=root,
                layers_dir=root / "layers",
                run_id="rollback-test",
            )
            best_spec = _poster_spec("Best poster")
            worse_spec = _poster_spec("Worse poster")
            best_dir = root / "composites" / "iter_01"
            worse_dir = root / "composites" / "iter_02"
            best_dir.mkdir(parents=True)
            worse_dir.mkdir(parents=True)

            with mock.patch.object(composite, "effective_poster_harness_mode", return_value="dogfood"):
                _commit(ctx, best_spec)
                composite._maybe_retain_dogfood_best_authored_paper_poster(
                    iter_dir=best_dir, ctx=ctx, payload=_authored_payload(1, 0), final_files=[],
                )
                _commit(ctx, worse_spec)
                restored = composite._maybe_retain_dogfood_best_authored_paper_poster(
                    iter_dir=worse_dir, ctx=ctx, payload=_authored_payload(2, 5), final_files=[],
                )

            self.assertTrue(restored["dogfood_best_candidate_retained"])
            self.assertEqual(ctx.state["design_spec"].brief, "Best poster")
            persisted = json.loads((root / "design_spec.json").read_text())
            self.assertEqual(persisted["design_spec_sha256"], design_spec_sha256(best_spec))
            self.assertEqual(ctx.state["design_spec_sha256"], persisted["design_spec_sha256"])
            self.assertEqual(ctx.state["spec_revision_count"], persisted["revision"])
            self.assertEqual(restored["spec_revision"], persisted["revision"])

            # The next spec revision must commit against the rewound state.
            _commit(ctx, _poster_spec("Repair after rollback"))
            self.assertEqual(ctx.state["spec_revision_count"], persisted["revision"] + 1)


@unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
class VideoProcessTimeoutTests(unittest.TestCase):
    def test_timeout_kills_grandchildren_holding_the_output_pipes(self) -> None:
        export_video = importlib.import_module("autodesign.tools.export_video")
        # The shell's background child inherits stdout/stderr; killing only the
        # shell leaves communicate() waiting for that grandchild to exit.
        command = ["/bin/sh", "-c", "sleep 8 & wait"]
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            export_video._run_video_process(command, role="test", timeout=0.5)
        self.assertLess(time.monotonic() - started, 5.0)


class VideoProbeTests(unittest.TestCase):
    def test_probe_counts_packets_instead_of_decoding_every_frame(self) -> None:
        export_video = importlib.import_module("autodesign.tools.export_video")
        raw_probe = {
            "streams": [
                {
                    "codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
                    "width": 1920, "height": 1080,
                    "avg_frame_rate": "30/1", "r_frame_rate": "30/1",
                    "duration": "600.0", "nb_read_packets": "18000",
                },
                {"codec_type": "audio", "codec_name": "aac", "duration": "600.0"},
            ],
            "format": {"duration": "600.0"},
        }
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps(raw_probe), "")

        with mock.patch.object(export_video, "_run_video_process", side_effect=fake_run):
            probe, error = export_video._probe_video(Path("video.mp4"))

        self.assertIsNone(error)
        self.assertEqual(probe.video_frame_count, 18000)
        self.assertIn("-count_packets", commands[0])
        self.assertNotIn("-count_frames", commands[0])


if __name__ == "__main__":
    unittest.main()
