from __future__ import annotations

import importlib
import json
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


if __name__ == "__main__":
    unittest.main()
