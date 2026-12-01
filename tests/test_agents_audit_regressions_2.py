from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from autodesign.agents.critic_agent import CriticAgent
from autodesign.agents.external_designer_author import (
    _best_available_artifact_fallback_acceptance,
)
from autodesign.agents.external_landing_author import (
    _stage_runtime_skills as landing_stage_runtime_skills,
)
from autodesign.agents.external_slides_author import (
    _stage_runtime_skills as slides_stage_runtime_skills,
)
from autodesign.agents.hyperframes_composer import validate_authored_video_html
from autodesign.agents.openresearch_gui_submitter import submit_openresearch_gui
from autodesign.llm_backend import TurnResponse
from autodesign.schema import VideoDeliveryContract, VideoSceneContract


class _TextOnlyBackend:
    name = "fake"
    model = "fake-model"

    def __init__(self, stop_reason: str | None) -> None:
        self.stop_reason = stop_reason
        self.calls = 0

    def create_turn(self, **_kwargs):
        self.calls += 1
        return TurnResponse(text="I think the poster is fine.", stop_reason=self.stop_reason)

    def append_assistant(self, messages, resp) -> None:
        messages.append({"role": "assistant", "content": resp.text})

    def append_tool_results(self, messages, results) -> None:  # pragma: no cover
        raise AssertionError("no tool calls were made")


def _critic(backend: _TextOnlyBackend) -> CriticAgent:
    critic = CriticAgent.__new__(CriticAgent)
    critic.backend = backend
    critic.settings = SimpleNamespace(
        critic_max_turns=10,
        max_critique_iters=1,
        critic_max_images_per_turn=1,
        critic_thinking_budget=0,
    )
    critic.artifact_type = SimpleNamespace(value="poster")
    critic._system = lambda: "system"
    return critic


class CriticTextOnlyStopTests(unittest.TestCase):
    def test_turn_without_tool_calls_stops_and_reports_the_stop_reason(self) -> None:
        for stop_reason in ("max_tokens", "refusal", "other", "end_turn"):
            with self.subTest(stop_reason=stop_reason):
                backend = _TextOnlyBackend(stop_reason)
                with patch("autodesign.agents.critic_agent._index_renders", return_value={}), patch(
                    "autodesign.agents.critic_agent._build_user_text", return_value="review"
                ):
                    report = _critic(backend).critique(SimpleNamespace(), [], [], None)

                self.assertEqual(backend.calls, 1)
                self.assertEqual(report.verdict, "fail")
                self.assertEqual(report.score, 0.0)
                self.assertIn(f"stop_reason={stop_reason}", report.summary)


_NARRATION = (
    "This scene explains the paper question, method, evidence, measured results, "
    "and limitations for a conference audience. It connects the original figures "
    "to specific claims, compares the strongest baseline, and states what the "
    "authors actually conclude without adding unsupported interpretation or filler "
    "for clear technical communication."
)


def _video_scenes(first_extra: str = "") -> list[VideoSceneContract]:
    return [
        VideoSceneContract(
            scene_id=f"scene_{index:02d}",
            title=f"Scene {index}",
            start_s=(index - 1) * 30.0,
            duration_s=30.0,
            narration_text=f"Scene {index}. {_NARRATION}" + (first_extra if index == 1 else ""),
        )
        for index in range(1, 13)
    ]


def _video_html(scenes: list[VideoSceneContract], extra: str = "") -> str:
    sections = "\n".join(
        f'<section id="{scene.scene_id}" class="clip" data-start="{scene.start_s:g}" '
        f'data-duration="{scene.duration_s:g}" data-track-index="{index}" '
        f'data-narration="{scene.narration_text}"><p>{scene.narration_text}</p></section>'
        for index, scene in enumerate(scenes, start=1)
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Video</title></head><body>
<div id="root" data-composition-id="main" data-start="0" data-no-timeline
     data-duration="360" data-width="1920" data-height="1080">
  {sections}
  <audio id="narration-audio" class="clip" src="assets/narration.wav" data-start="0"
         data-duration="360" data-track-index="100" data-media-start="0"></audio>
</div>{extra}</body></html>"""


class VideoNarrationNetworkCheckTests(unittest.TestCase):
    def test_narration_may_mention_urls_and_data_colon(self) -> None:
        for extra in (
            " Training data: fifty thousand images.",
            " The code is at https://example.org/repo.",
            " Agents fetch (and rank) documents.",
            " Some metadata: here.",
        ):
            with self.subTest(extra=extra):
                scenes = _video_scenes(extra)
                errors = validate_authored_video_html(
                    _video_html(scenes), VideoDeliveryContract(scenes=scenes)
                )
                self.assertEqual(errors, [])

    def test_chart_data_object_in_script_is_not_a_data_url(self) -> None:
        scenes = _video_scenes()
        html = _video_html(scenes, "<script>const chart = {data: [1, 2, 3]};</script>")
        self.assertEqual(validate_authored_video_html(html, VideoDeliveryContract(scenes=scenes)), [])

    def test_network_and_data_urls_in_code_are_still_rejected(self) -> None:
        scenes = _video_scenes()
        for extra in (
            '<script type="module">import x from "https://cdn.example/x.js";</script>',
            '<style>@import "https://fonts.example/a.css";</style>',
            '<style>.a { background: url("data:image/png;base64,AAAA"); }</style>',
            "<script>const u = 'data:image/png;base64,AAAA';</script>",
            "<script>const u = 'data:' + type;</script>",
            '<a href="https://example.org">x</a>',
            '<img src="data:image/png;base64,AAAA">',
            "<div onclick=\"fetch('/x')\"></div>",
            "<script>fetch('/x')</script>",
        ):
            with self.subTest(extra=extra):
                errors = validate_authored_video_html(
                    _video_html(scenes, extra), VideoDeliveryContract(scenes=scenes)
                )
                self.assertTrue(errors)


def _fake_active_skill_staging(_ctx, attempt_dir: Path, *, stage: str) -> dict:
    del stage
    pack = attempt_dir / "runtime_skills" / "packs" / "deck"
    pack.mkdir(parents=True)
    (attempt_dir / "runtime_skills" / "index.md").write_text("index", encoding="utf-8")
    (pack / "SKILL.md").write_text("skill", encoding="utf-8")
    return {
        "files": ["runtime_skills/index.md", "runtime_skills/packs/deck/SKILL.md"],
        "catalog": {"skills": [{"id": "deck"}]},
    }


class StagedRuntimeSkillsCleanupTests(unittest.TestCase):
    def test_staged_skills_are_read_only_but_the_run_dir_stays_deletable(self) -> None:
        for stage_runtime_skills in (slides_stage_runtime_skills, landing_stage_runtime_skills):
            with self.subTest(owner=stage_runtime_skills.__module__), tempfile.TemporaryDirectory() as tmp:
                run_dir = Path(tmp) / "run"
                attempt_dir = run_dir / "attempts" / "attempt_01"
                attempt_dir.mkdir(parents=True)
                ctx = SimpleNamespace(state={})
                with patch(
                    "autodesign.agents.external_designer_author._stage_runtime_skills",
                    _fake_active_skill_staging,
                ):
                    stage_runtime_skills(ctx, attempt_dir, stage="plan")
                skill = attempt_dir / "runtime_skills" / "packs" / "deck" / "SKILL.md"
                self.assertFalse(os.access(skill, os.W_OK))

                # The demo TTL cleanup removes run directories this way.
                shutil.rmtree(run_dir, ignore_errors=True)
                self.assertFalse(run_dir.exists())


def _reference_fallback_candidate(root: Path) -> dict:
    html = "<!doctype html><html><body><main class='paper-poster'>Poster</main></body></html>"
    paths = {
        "measure_html": root / "measure.html",
        "body_html": root / "body.html",
        "style_css": root / "style.css",
        "preview_png": root / "preview.png",
        "measurement_json": root / "measurement.json",
    }
    paths["measure_html"].write_text(html, encoding="utf-8")
    paths["body_html"].write_text(html, encoding="utf-8")
    paths["style_css"].write_text(".paper-poster{width:3072px}", encoding="utf-8")
    paths["preview_png"].write_bytes(b"png")
    paths["measurement_json"].write_text("{}", encoding="utf-8")
    return {
        "status": "accepted",
        "candidate_score": 1200,
        **{f"_{key}_abs": str(path) for key, path in paths.items()},
    }


class BestAvailableReferenceStyleGateTests(unittest.TestCase):
    def _ctx(self, root: Path) -> SimpleNamespace:
        return SimpleNamespace(
            run_dir=root,
            settings=SimpleNamespace(repo_root=root),
            state={
                "reference_poster": {"path": "reference.png"},
                "reference_style_contract": {
                    "version": 4,
                    "transfer_mode": "reference_first_reconstruction",
                    "style_reference_id": "reference_test",
                    "style_tokens": {},
                },
            },
        )

    def test_reference_style_hard_issue_blocks_best_available_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feedback = {
                "payload": {
                    "issue_id": "paper_poster_html_reference_style_contract_failed",
                    "primary_blocking_issue_id": "paper_poster_html_reference_style_contract_failed",
                    "severity": "hard",
                    "blocks_soft_accept": True,
                }
            }
            acceptance = _best_available_artifact_fallback_acceptance(
                self._ctx(root), _reference_fallback_candidate(root), feedback,
            )
        self.assertFalse(acceptance["accepted"])
        self.assertEqual(acceptance["reason"], "current_reference_style_hard_issue")

    def test_quality_only_issue_is_still_accepted_without_hard_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feedback = {
                "payload": {
                    "issue_id": "paper_poster_html_typography_contract_failed",
                    "primary_blocking_issue_id": "paper_poster_html_typography_contract_failed",
                }
            }
            acceptance = _best_available_artifact_fallback_acceptance(
                self._ctx(root), _reference_fallback_candidate(root), feedback,
            )
        self.assertTrue(acceptance["accepted"])
        self.assertEqual(acceptance["remaining_hard_issue_ids"], [])


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers signal 0; ps shows it as state Z.
    state = subprocess.run(
        ["ps", "-p", str(pid), "-o", "state="], capture_output=True, text=True, check=False,
    ).stdout.strip()
    return bool(state) and not state.upper().startswith("Z")


@unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
class OpenResearchSubmitterTimeoutTests(unittest.TestCase):
    def test_timeout_terminates_the_submitter_and_its_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "grandchild.pid"
            fake = root / "fake_submitter.py"
            fake.write_text(
                "import pathlib, subprocess, sys, time\n"
                "sys.stdin.read()\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )
            settings = SimpleNamespace(
                openresearch_submitter_mode="custom",
                openresearch_submitter_cmd=f"{sys.executable} {fake}",
                openresearch_submitter_timeout_s=1,
            )
            grandchild_pid = None
            try:
                started = time.monotonic()
                result = submit_openresearch_gui(
                    settings=settings,
                    job_dir=root / "job",
                    project_url="https://openresearch.example/orgs/o/projects",
                    agent_prompt="Reproduce the paper.",
                    project_id=None,
                    org_id=None,
                    paper_id=None,
                    repo_full_name=None,
                    source_run_id="run_fake",
                    artifact_id="art_fake",
                )
                elapsed = time.monotonic() - started
                grandchild_pid = int(pid_file.read_text(encoding="utf-8"))
                self.assertEqual(result.status, "error")
                self.assertIn("timed out", result.error or "")
                self.assertLess(elapsed, 30)
                deadline = time.monotonic() + 5
                while _pid_alive(grandchild_pid) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(grandchild_pid))
            finally:
                if grandchild_pid is not None and _pid_alive(grandchild_pid):
                    os.kill(grandchild_pid, 9)


if __name__ == "__main__":
    unittest.main()
