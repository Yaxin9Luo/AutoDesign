"""Regression tests for the evaluator / scoring-script audit findings (report 5.3, 5.6, 5.7).

No test here calls a model: every judge call is replaced by a fake.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from autodesign.evaluator import adapter, metrics
from autodesign.evaluator.poster_rubric import DIMENSIONS
from autodesign.evaluator.quality_rubric import aggregate_final
from autodesign.evaluator.schema import ArtifactSnapshot
from autodesign.evaluator.tools import DEFAULT_BENCHMARK_JUDGE_MODEL
from scripts import ab_judge_prompt, poster_autopilot, poster_quality_eval, poster_quality_loop, score_quality_distribution
from scripts import run_professional_aesthetics_eval as aesthetics_eval
from scripts import run_visual_evidence_ab, run_visual_evidence_report


def _deterministic(score: float = 9.0) -> dict:
    return {
        "dimension_components": {
            dim.id: {"score_0_10": score, "status": "ok", "metrics": {}} for dim in DIMENSIONS
        },
        "gate": {"triggered": False, "ceiling": 40.0, "p0_finding_ids": []},
        "findings": [],
    }


def _judge(score: float, *, skip: set[str] = frozenset()) -> dict:
    return {
        "dimension_scores": {
            dim.id: {"score_0_10": score} for dim in DIMENSIONS if dim.subjective and dim.id not in skip
        }
    }


def _aggregate(judge: dict) -> object:
    return aggregate_final(
        _deterministic(),
        judge,
        mode="benchmark",
        candidate_name="poster",
        artifact="poster.png",
        paper="paper.pdf",
    )


class MissingJudgeNeverRaisesScoreTests(unittest.TestCase):
    def test_no_judge_results_give_incomplete_without_overall(self) -> None:
        report = _aggregate({"dimension_scores": {}})
        self.assertIsNone(report.overall_score_0_100)
        self.assertEqual("incomplete", report.verdict)

    def test_one_failed_judge_dimension_gives_incomplete(self) -> None:
        report = _aggregate(_judge(2.0, skip={"professional_aesthetics"}))
        self.assertIsNone(report.overall_score_0_100)
        self.assertEqual("incomplete", report.verdict)

    def test_invalid_judge_outputs_are_not_clamped_to_passing_scores(self) -> None:
        for value in (True, 11, float("nan"), float("inf")):
            with self.subTest(value=value):
                judge = _judge(8.0)
                judge["dimension_scores"]["paper_coverage"]["score_0_10"] = value
                self.assertIsNone(_aggregate(judge).overall_score_0_100)
        judge = _judge(8.0)
        judge["dimension_scores"]["paper_coverage"]["status"] = "error"
        self.assertIsNone(_aggregate(judge).overall_score_0_100)

    def test_mixed_dimension_without_judge_is_marked_needs_judge(self) -> None:
        report = _aggregate(_judge(8.0, skip={"layout_readability"}))
        by_id = {dim.id: dim for dim in report.dimensions}
        self.assertEqual("needs_judge", by_id["layout_readability"].status)
        self.assertEqual("incomplete", report.verdict)

    def test_complete_judges_still_score(self) -> None:
        report = _aggregate(_judge(2.0))
        self.assertIsNotNone(report.overall_score_0_100)
        self.assertNotEqual("incomplete", report.verdict)
        self.assertLess(report.overall_score_0_100, 70.0)


class NumericGroundingTests(unittest.TestCase):
    def test_percentage_never_near_matches_a_plain_number(self) -> None:
        token = {"raw": "87%", "value": 87.0, "kind": "pct"}
        self.assertEqual("ungrounded", metrics._match_number(token, [{"raw": "88", "value": 88.0, "kind": "plain"}]))

    def test_plain_one_digit_ocr_slip_is_still_a_near_miss(self) -> None:
        token = {"raw": "1834", "value": 1834.0, "kind": "plain"}
        self.assertEqual("near_miss", metrics._match_number(token, [{"raw": "1884", "value": 1884.0, "kind": "plain"}]))

    def test_paper_without_text_layer_fabricates_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paper = Path(tmp) / "scanned_paper.txt"
            paper.write_text("  \n\f\n", encoding="utf-8")
            snapshot = ArtifactSnapshot(artifact_path="poster.png", artifact_kind="image", text="Accuracy 93.4% and 1.7x faster")
            bundle, findings = metrics.numeric_token_metrics(snapshot, paper)
        self.assertFalse(bundle.metrics["available"])
        self.assertNotIn("salient_fabricated", bundle.metrics)
        self.assertEqual(["paper-text-unreadable"], [finding.id for finding in findings])


class AdjacentPreviewTests(unittest.TestCase):
    def test_unnamed_sibling_image_is_not_scored_as_the_poster(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html = root / "index.html"
            html.write_text("<html><body><p>Poster</p></body></html>", encoding="utf-8")
            Image.new("RGB", (40, 40), "red").save(root / "a_figure.png")
            out_dir = root / "snap"
            out_dir.mkdir()
            rendered = out_dir / "artifact_preview.png"

            def fake_render(path, raw, out):  # noqa: ANN001
                Image.new("RGB", (300, 400), "white").save(rendered)
                return str(rendered), {"backend": "fake"}

            with patch.object(adapter, "_render_html_preview", side_effect=fake_render) as render:
                snap = adapter.snapshot_artifact(html, out_dir, artifact_type="poster")
        render.assert_called_once()
        self.assertNotIn("preview", snap.resolved_files)
        self.assertEqual((300, 400), (snap.width, snap.height))


class _FakeProc:
    def __init__(self, output: str, returncode: int) -> None:
        self._output = output
        self.returncode = returncode
        self.pid = 0

    def communicate(self, timeout=None):  # noqa: ANN001
        return self._output, None


class GenerationExitCodeTests(unittest.TestCase):
    def _generate(self, output: str, returncode: int) -> dict:
        case = poster_quality_eval.PosterCase(
            slug="case", group="g", case_dir="", paper_path="paper.pdf",
            reference_poster_path=None, reference_html_path=None, reference_metadata_path=None,
            slides_path=None, title="t", page_count=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "logs").mkdir()
            with patch.object(poster_quality_eval.subprocess, "Popen", return_value=_FakeProc(output, returncode)), \
                    redirect_stderr(io.StringIO()):
                return poster_quality_eval._generate_case(
                    case, out_dir=out_dir, template="t", brief="b",
                    skip_enhancer=False, no_claim_graph=False, harness_mode="standard",
                )

    def test_completed_revise_run_is_not_rewritten_as_error(self) -> None:
        status = self._generate("  Run dir:         /tmp/run_x\n  Terminal:        revise  |  Critic: none\n", 1)
        self.assertEqual("revise", status["terminal_status"])
        self.assertNotIn("error", status)

    def test_crash_without_terminal_summary_is_still_an_error(self) -> None:
        status = self._generate("  Run dir:         /tmp/run_x\nTraceback (most recent call last):\nBoom\n", 1)
        self.assertEqual("error", status["terminal_status"])
        self.assertIn("error", status)


class SourceBackedRatioTests(unittest.TestCase):
    def test_selected_but_unplaced_assets_do_not_count_as_source_backed(self) -> None:
        def profile(placed: int) -> dict:
            return poster_quality_eval._candidate_content_value_profile({
                "paper_poster": {
                    "selected_source_asset_count": 4,
                    "selected_source_asset_dom_placed_count": placed,
                    "source_backed_dom_image_count": placed,
                },
            })["manual_work_proxy"]

        none_placed, all_placed = profile(0), profile(4)
        self.assertLess(none_placed["source_visual_use"], all_placed["source_visual_use"])
        self.assertLess(none_placed["paper_faithfulness_proxy"], all_placed["paper_faithfulness_proxy"])


class LoopBeforeAfterSymmetryTests(unittest.TestCase):
    def test_eval_failure_stops_repeat_and_is_not_used_as_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--data-dir", tmp, "--set", "s", "--out-dir", tmp, "--no-generate",
                    "--limit", "1", "--repeat-without-patch", "--max-system-iterations", "2"]
            with patch.object(poster_quality_loop, "_run_eval", return_value=2) as run, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(2, poster_quality_loop.main(args))
            run.assert_called_once()
            progress = json.loads((Path(tmp) / "progress.json").read_text())
            self.assertIsNone(poster_quality_loop._previous_progress_metrics(progress))
            brief = (Path(tmp) / "iteration_01" / "system_patch_brief.md").read_text()
            self.assertIn("--limit 1", brief)
            self.assertIn("--no-generate", brief)

    def test_autopilot_does_not_publish_decision_after_failed_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(poster_autopilot, "_run_quality_loop", return_value=(Path(tmp), 2)), \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(2, poster_autopilot.main(["--out-dir", tmp]))
            self.assertFalse((Path(tmp) / "autopilot_decision.json").exists())

    def test_identical_metrics_do_not_look_like_a_regression(self) -> None:
        metrics_payload = {
            "eval_set": {"id": "s"},
            "harness_mode": "standard",
            "results": [{
                "case": {"slug": "case"},
                "comparison": {"proxy_score": 0.6, "issues": []},
                "candidate": {"generation": {"run_dir": "/nonexistent/autodesign/run", "terminal_status": "pass"}},
            }],
        }

        def fake_eval(args, *, iter_dir, harness_mode):  # noqa: ANN001
            (iter_dir / "metrics.json").write_text(json.dumps(metrics_payload), encoding="utf-8")
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "loop"
            argv = ["--data-dir", tmp, "--set", "s", "--out-dir", str(out_dir), "--no-generate"]
            with patch.object(poster_quality_loop, "_run_eval", side_effect=fake_eval), redirect_stdout(io.StringIO()):
                self.assertEqual(0, poster_quality_loop.main(argv))
                self.assertEqual(0, poster_quality_loop.main(argv))
            before_after = json.loads((out_dir / "iteration_02" / "before_after.json").read_text(encoding="utf-8"))
        self.assertTrue(before_after["has_before"])
        self.assertEqual(before_after["before"]["blocker_count"], before_after["after"]["blocker_count"])
        self.assertEqual(0, before_after["deltas"]["blocker_count"])


class ProfessionalAestheticsCacheTests(unittest.TestCase):
    def _run(self, root: Path, out_dir: Path, *extra: str, result: dict | None = None) -> tuple[int, list[str]]:
        models: list[str] = []

        def fake_judge(**kwargs):  # noqa: ANN003
            models.append(kwargs["model"])
            return dict(result or {
                "status": "ok", "score_0_10": 7.0, "model": kwargs["model"],
                "judge_revision": aesthetics_eval.JUDGE_REVISION, "judge_resolved_model": kwargs["model"],
            })

        argv = ["prog", "--poster-root", str(root), "--paper-root", str(root), "--out-dir", str(out_dir), *extra]
        with patch.object(aesthetics_eval, "tool_vlm_judge", side_effect=fake_judge), \
                patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = aesthetics_eval.main()
        return rc, models

    def _poster_root(self, tmp: Path) -> Path:
        root = tmp / "posters"
        (root / "case1").mkdir(parents=True)
        Image.new("RGB", (20, 20), "white").save(root / "case1" / "poster.png")
        return root

    def test_different_model_does_not_reuse_cached_judgment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._poster_root(Path(tmp))
            out_dir = Path(tmp) / "out"
            self.assertEqual((0, [DEFAULT_BENCHMARK_JUDGE_MODEL]), self._run(root, out_dir))
            self.assertEqual((0, []), self._run(root, out_dir))
            self.assertEqual((0, ["other-judge"]), self._run(root, out_dir, "--model", "other-judge"))
            report = json.loads(next(out_dir.glob("candidates/*/poster_quality_report.json")).read_text(encoding="utf-8"))
        self.assertEqual("other-judge", report["judge_model"])
        self.assertTrue(report["vlm_prompt_fingerprint"])

    def test_failed_judgment_is_not_written_or_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._poster_root(Path(tmp))
            out_dir = Path(tmp) / "out"
            rc, _ = self._run(root, out_dir, result={"status": "parse_error", "error": "bad json"})
            self.assertEqual(1, rc)
            self.assertEqual([], list(out_dir.glob("candidates/*/poster_quality_report.json")))
            batch = json.loads((out_dir / "professional_aesthetics_batch.json").read_text(encoding="utf-8"))
        self.assertEqual(1, len(batch["failures"]))

    def test_replacing_image_at_same_path_requires_new_judgment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._poster_root(Path(tmp))
            out_dir = Path(tmp) / "out"
            self._run(root, out_dir)
            Image.new("RGB", (20, 20), "blue").save(root / "case1" / "poster.png")
            self.assertEqual((0, [DEFAULT_BENCHMARK_JUDGE_MODEL]), self._run(root, out_dir))
            self.assertEqual((0, []), self._run(root, out_dir))

    def test_limit_bounds_calls_when_judgments_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._poster_root(Path(tmp))
            (root / "case2").mkdir()
            Image.new("RGB", (20, 20), "blue").save(root / "case2" / "poster.png")
            result = {"status": "ok", "score_0_10": float("nan")}
            rc, calls = self._run(root, Path(tmp) / "out", "--limit", "1", result=result)
            self.assertEqual((1, [DEFAULT_BENCHMARK_JUDGE_MODEL]), (rc, calls))


class JudgeScriptTests(unittest.TestCase):
    def test_ab_prompt_help_exits_before_discovery_or_scoring(self) -> None:
        with patch.object(ab_judge_prompt, "_discover_poster_dirs") as discover, \
                redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            ab_judge_prompt.main(["--help"])
        self.assertEqual(0, exit_info.exception.code)
        discover.assert_not_called()

    def test_ab_prompt_restores_prompts_and_handles_incomplete_pairs(self) -> None:
        prompts = ab_judge_prompt.T._VLM_JUDGE_SYSTEM, ab_judge_prompt.T._VLM_JUDGE_USER
        sample = [("ai_ml_existing_20/vit", Path("poster.png"), "paper")]
        with patch.object(ab_judge_prompt, "_discover_poster_dirs", return_value=sample), \
                patch.object(ab_judge_prompt, "score_one", side_effect=[{"overall": 85}, {"overall": None}]), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(1, ab_judge_prompt.main([]))
        self.assertIn("Complete pairs: 0/1", output.getvalue())
        self.assertEqual(prompts, (ab_judge_prompt.T._VLM_JUDGE_SYSTEM, ab_judge_prompt.T._VLM_JUDGE_USER))

    def test_quality_distribution_identifies_judge_and_excludes_failed_scores(self) -> None:
        script = score_quality_distribution
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.html"
            result = {"overall": None, "verdict": "incomplete", "dims": {}}
            with patch.object(sys, "argv", ["prog"]), \
                    patch.object(script, "OUT", out), \
                    patch.object(script.tempfile, "mkdtemp", return_value=tmp), \
                    patch.object(script, "_discover_poster_dirs", return_value=[]), \
                    patch.object(script, "score_one", return_value=result), redirect_stdout(io.StringIO()):
                self.assertEqual(1, script.main())
            self.assertIn(DEFAULT_BENCHMARK_JUDGE_MODEL, out.read_text(encoding="utf-8"))
            records = json.loads((Path(tmp) / "results.json").read_text(encoding="utf-8"))
            self.assertEqual(DEFAULT_BENCHMARK_JUDGE_MODEL, records[0]["judge_model"])
            self.assertEqual(script.VLM_PROMPT_FINGERPRINT, records[0]["vlm_prompt_fingerprint"])


class VisualEvidenceHelpMakesNoCallsTests(unittest.TestCase):
    def _assert_help_exits_before_work(self, module, *patched: str) -> None:  # noqa: ANN001
        with tempfile.TemporaryDirectory() as tmp:
            preview = Path(tmp) / "DesignAnything_Poster" / "2017-mask-r-cnn" / "preview.png"
            preview.parent.mkdir(parents=True)
            Image.new("RGB", (20, 20), "white").save(preview)
            fail = AssertionError("work started for --help")
            patches = [patch.object(module, name, side_effect=fail) for name in patched]
            patches.append(patch.object(module, "_REPO", Path(tmp)))
            patches.append(patch.object(sys, "argv", ["prog", "--help"]))
            for item in patches:
                item.start()
            try:
                with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
                    module.main()
            finally:
                for item in reversed(patches):
                    item.stop()
        self.assertEqual(0, exit_info.exception.code)

    def test_ab_help(self) -> None:
        self._assert_help_exits_before_work(run_visual_evidence_ab, "tool_vlm_judge", "compute_deterministic_report")

    def test_report_help(self) -> None:
        self._assert_help_exits_before_work(
            run_visual_evidence_report, "tool_vlm_judge", "compute_deterministic_report", "analyze",
        )


if __name__ == "__main__":
    unittest.main()
