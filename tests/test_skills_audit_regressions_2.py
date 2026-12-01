"""Regression tests for the 2026-12-01 audit findings in the portable Agent Skills."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_skills._shared import portable_core as core
from tests.test_autodesign_video_skill import _load_script
from tests import test_autodesign_poster_agent_first_v2 as _poster_v2_tests
from tests import test_portable_skill_run_state as _run_state_tests
from tests.test_portable_source_curation_v2 import _png


class _RunFixture(unittest.TestCase):
    # Borrow the fixture helpers without re-collecting the base class's tests.
    setUp = _run_state_tests.PortableSkillRunStateTests.setUp
    tearDown = _run_state_tests.PortableSkillRunStateTests.tearDown
    _initialize = _run_state_tests.PortableSkillRunStateTests._initialize
    _begin_attempt = _run_state_tests.PortableSkillRunStateTests._begin_attempt
    _deterministic_attempt = (
        _run_state_tests.PortableSkillRunStateTests._deterministic_attempt
    )
    _fake_poppler = _run_state_tests.PortableSkillRunStateTests._fake_poppler
    _prepare_pdf = _run_state_tests.PortableSkillRunStateTests._prepare_pdf


class FinalizeFromVisualReviewTests(_RunFixture):
    def _visual_review_attempt(self) -> str:
        attempt, _ = self._deterministic_attempt()
        context = core.create_review_context(
            self.run,
            attempt,
            rubric={"format_version": 1, "dimensions": ["fidelity", "legibility"]},
        )
        review = {
            "format_version": 1,
            "attempt_id": attempt,
            "review_context_sha256": context["context_sha256"],
            "artifact_hashes": context["artifact_hashes"],
            "preview_hashes": context["preview_hashes"],
            "reviewed_frame_ids": sorted(context["preview_hashes"]),
            "source_manifest_sha256": context["source_manifest_sha256"],
            "source_map_sha256": context["source_map_sha256"],
            "rubric_sha256": context["rubric_sha256"],
            "reviewer_mode": "fresh_host_vlm",
            "dimension_scores": {"fidelity": 4, "legibility": 4},
            "blockers": [],
            "localized_repairs": [],
            "verdict": "needs_visual_review",
            "complete": True,
        }
        core.record_semantic_review(self.run, attempt, review)
        self.assertEqual(
            core._read_json(self.run / "run.json")["state"], "needs_visual_review"
        )
        return attempt

    def test_finalize_from_needs_visual_review_completes(self) -> None:
        attempt = self._visual_review_attempt()
        manifest = core.finalize_attempt(self.run, attempt)
        self.assertEqual(manifest["verification_status"], "needs_visual_review")
        state = core._read_json(self.run / "run.json")
        self.assertEqual(state["state"], "finalized")
        self.assertNotIn("reason", state)
        self.assertTrue((self.run / "final" / "delivery-manifest.json").is_file())


_V2_POPPLER = '''#!/usr/bin/env python3
import shutil
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
MODE = {mode!r}
if name == "pdfinfo":
    print("Pages: 1")
elif name == "pdftotext":
    if MODE == "fail_text":
        raise SystemExit(3)
    Path(sys.argv[-1]).write_text("Sparse routing reaches 85% accuracy.\\n", encoding="utf-8")
elif name == "pdftoppm":
    shutil.copyfile({page!r}, sys.argv[-1] + "-1.png")
elif name == "pdfimages" and "-list" in sys.argv:
    print("page num type width height color comp bpc enc interp object ID x-ppi y-ppi size ratio")
elif name == "pdfimages":
    if MODE == "fail_images":
        raise SystemExit(2)
    if MODE == "mismatch":
        shutil.copyfile({page!r}, sys.argv[-1] + "-000.png")
'''


class V2PdfFailureIsPersistedAsBlockedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.skill = self.root / "installed-skill"
        (self.skill / "scripts").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("# Fixture skill\n", encoding="utf-8")
        (self.skill / "scripts" / "tool.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.page = self.root / "page.png"
        self.page.write_bytes(_png(4, 3, 10))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _tools(self, mode: str) -> dict[str, Path]:
        directory = self.root / f"poppler-{mode}"
        directory.mkdir()
        tools: dict[str, Path] = {}
        for name in ("pdftotext", "pdfinfo", "pdftoppm", "pdfimages"):
            executable = directory / name
            executable.write_text(
                _V2_POPPLER.format(mode=mode, page=str(self.page)), encoding="utf-8"
            )
            executable.chmod(0o755)
            tools[name] = executable
        return tools

    def test_pdf_tool_failures_block_the_v2_run_and_allow_a_retry(self) -> None:
        for mode, failed in (
            ("fail_images", "pdfimages_extract"),
            ("fail_text", "pdftotext"),
            ("mismatch", "pdfimages_mapping"),
        ):
            with self.subTest(mode=mode):
                run = self.root / "runs" / mode
                core.initialize_run(
                    run,
                    self.skill,
                    release_version="0.2.0",
                    archive_sha256="a" * 64,
                    run_format_version=2,
                )
                source = self.root / f"{mode}.pdf"
                source.write_bytes(b"%PDF-1.4\nfixture\n")
                manifest = core.prepare_source(run, source, tool_paths=self._tools(mode))
                self.assertEqual(manifest["status"], "blocked")
                self.assertIn(failed, manifest["failed_commands"])
                state = json.loads((run / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(state["state"], "blocked")
                persisted = json.loads(
                    (run / "evidence" / "source_manifest.json").read_text(encoding="utf-8")
                )
                self.assertEqual(persisted["status"], "blocked")
                retried = core.prepare_source(
                    run, source, tool_paths=self._tools(f"{mode}-retry-ok")
                )
                self.assertEqual(retried["status"], "ready")


class _PosterV2Fixture(unittest.TestCase):
    pass


# Borrow the v2 fixture helpers without re-collecting the base class's tests.
for _name, _value in vars(_poster_v2_tests.PosterAgentFirstV2Tests).items():
    if callable(_value) and not _name.startswith(("test", "__")):
        setattr(_PosterV2Fixture, _name, _value)


class V2SemanticReviewRetryWithRedactedTextTests(_PosterV2Fixture):
    def test_identical_retry_of_a_review_with_secret_shaped_text_is_idempotent(
        self,
    ) -> None:
        run, _assets, attempt, context = self._deterministic_attempt("redacted-retry")
        finding = self._route_finding("layout", "layout_repair")
        finding["message"] = "Header leaks token=abcdef0123456789 in the footer."
        review = self._semantic_review(
            attempt,
            context,
            verdict="fail",
            repair_route="layout_repair",
            route_findings=[finding],
        )
        core.record_semantic_review(run, attempt, review)
        persisted = json.loads(
            (run / "attempts" / attempt / "qa" / "semantic-review.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn("abcdef0123456789", json.dumps(persisted))
        retried = core.record_semantic_review(run, attempt, review)
        self.assertEqual(retried["verdict"], "fail")
        self.assertNotIn("abcdef0123456789", json.dumps(retried))


class GroundingHugeExponentTests(unittest.TestCase):
    def test_huge_and_tiny_exponents_are_checked_without_crashing(self) -> None:
        evidence = [{"id": "ev-1", "text": "The model used 1e5000 samples."}]
        supported = core.validate_grounding(
            [{"id": "c", "text": "It used 10e4999 samples.", "source_ids": ["ev-1"]}],
            evidence,
        )
        self.assertTrue(supported["valid"], supported)
        unsupported = core.validate_grounding(
            [{"id": "c", "text": "It used 2e5000 samples.", "source_ids": ["ev-1"]}],
            evidence,
        )
        self.assertEqual(
            unsupported["errors"], [{"claim_id": "c", "code": "unsupported_numeric"}]
        )
        tiny = core.validate_grounding(
            [{"id": "c", "text": "It used 1e-5000 samples.", "source_ids": ["ev-1"]}],
            evidence,
        )
        self.assertFalse(tiny["valid"])


class V2ReinitializeAfterFailedSourcePreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.skill = self.root / "installed-skill"
        (self.skill / "scripts").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("# Fixture skill\n", encoding="utf-8")
        (self.skill / "scripts" / "tool.py").write_text("VALUE = 1\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_reinit_keeps_a_run_whose_source_preparation_raised(self) -> None:
        run = self.root / "runs" / "reinit"
        arguments = {
            "release_version": "0.2.0",
            "archive_sha256": "a" * 64,
            "run_format_version": 2,
        }
        core.initialize_run(run, self.skill, **arguments)
        tools_root = self.root / "bad-poppler"
        tools_root.mkdir()
        script = (
            "#!/usr/bin/env python3\n"
            "import sys\nfrom pathlib import Path\n"
            "name = Path(sys.argv[0]).name\n"
            "if name == 'pdfinfo':\n    print('Pages: 1')\n"
            "elif name == 'pdftotext':\n"
            "    Path(sys.argv[-1]).write_text('Text.\\n', encoding='utf-8')\n"
            "elif name == 'pdftoppm':\n"
            "    Path(sys.argv[-1] + '-1.png').write_bytes(b'not a png')\n"
        )
        tools: dict[str, Path] = {}
        for name in ("pdftotext", "pdfinfo", "pdftoppm", "pdfimages"):
            executable = tools_root / name
            executable.write_text(script, encoding="utf-8")
            executable.chmod(0o755)
            tools[name] = executable
        source = self.root / "paper.pdf"
        source.write_bytes(b"%PDF-1.4\nfixture\n")
        with self.assertRaises(core.IntegrityError):
            core.prepare_source(run, source, tool_paths=tools)
        self.assertEqual(sorted(p.name for p in (run / "input").iterdir()), ["source.pdf"])
        state = core.initialize_run(run, self.skill, **arguments)
        self.assertEqual(state["state"], "initialized")
        self.assertTrue((run / "run.json").is_file())
        self.assertEqual(list(run.parent.glob(".reinit.v2-init-quarantine*")), [])


_SKILLS_ROOT = Path(__file__).resolve().parents[1] / "agent_skills"


class HarnessRuntimeErrorsAreReportedTests(unittest.TestCase):
    """Expected runtime failures must end as one error line, not a traceback."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _main(self, harness, argv: list[str]) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = harness.main(argv)
        return code, stderr.getvalue()

    def test_ppt_main_reports_runtime_and_deck_contract_errors(self) -> None:
        harness = _load_script(
            "audit_ppt_harness",
            _SKILLS_ROOT / "autodesign-ppt" / "scripts" / "ppt_harness.py",
        )
        for error in (
            harness.exporter.PptContractError("deck.html has no slides"),
            harness.browser_setup.BrowserRuntimeError("browser cache is missing"),
            harness.ppt_setup.PptRuntimeError("ppt runtime is missing"),
        ):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(harness, "_command_resume", side_effect=error):
                    code, stderr = self._main(
                        harness, ["resume", "--run-dir", str(self.root / "run")]
                    )
                self.assertEqual(code, 1)
                self.assertIn(f"ERROR: {error}", stderr)

    def test_webpage_interaction_probe_timeout_is_a_blocker(self) -> None:
        harness = _load_script(
            "audit_webpage_harness",
            _SKILLS_ROOT / "autodesign-webpage" / "scripts" / "webpage_harness.py",
        )
        runtime = SimpleNamespace(
            python_executable=Path(sys.executable), browsers_path=self.root / "browsers"
        )
        timeout = subprocess.TimeoutExpired(cmd=["probe"], timeout=120)
        with mock.patch.object(harness.subprocess, "run", side_effect=timeout):
            with self.assertRaises(harness.WebpageBlockedError) as raised:
                harness._run_interaction_audit(
                    html_path=self.root / "index.html",
                    workspace_root=self.root,
                    output_dir=self.root / "qa",
                    interactions=[],
                    content_contract={
                        "title_claim_id": "title",
                        "thesis_claim_id": "thesis",
                        "sections": [],
                        "visual_allocations": [],
                        "missing_metadata": [],
                    },
                    runtime=runtime,
                )
        self.assertIn("timed out after 120s", str(raised.exception))
        self.assertEqual(list((self.root / "qa").iterdir()), [])

    def test_video_main_reports_undecodable_json_input(self) -> None:
        harness = _load_script(
            "audit_video_harness",
            _SKILLS_ROOT / "autodesign-video" / "scripts" / "video_harness.py",
        )
        plan = self.root / "plan.json"
        plan.write_bytes(b"\xff\xfe not utf-8")
        code, stderr = self._main(harness, ["plan", str(self.root / "run"), str(plan)])
        self.assertEqual(code, 2)
        self.assertIn('"status": "error"', stderr)
        with mock.patch.object(
            harness.setup_video,
            "doctor_video_runtime",
            side_effect=harness.StageError("render", "renderer died", failure_class="runtime"),
        ):
            code, stderr = self._main(harness, ["doctor"])
        self.assertEqual(code, 2)
        self.assertIn("renderer died", stderr)


class VideoClaimParserNestingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _load_script(
            "audit_video_harness_parser",
            _SKILLS_ROOT / "autodesign-video" / "scripts" / "video_harness.py",
        )

    def _claims(self, markup: str) -> dict[str, str]:
        parser = self.harness._ProjectParser()
        parser.feed(markup)
        return {key: "".join(value) for key, value in parser.claim_text.items()}

    def test_same_tag_descendant_does_not_end_the_claim(self) -> None:
        self.assertEqual(
            self._claims(
                '<div data-claim-id="c1">Sparse <div>routing</div> reaches 85%</div>'
                "<p>after</p>"
            ),
            {"c1": "Sparse routing reaches 85%"},
        )

    def test_void_claim_element_does_not_capture_following_text(self) -> None:
        self.assertEqual(
            self._claims('<p data-claim-id="c2">A <img data-claim-id="c3" src="x"> B</p> outside'),
            {"c2": "A  B", "c3": ""},
        )

    def test_nested_claims_keep_their_own_text(self) -> None:
        self.assertEqual(
            self._claims('<div data-claim-id="a">x<div data-claim-id="b">y</div>z</div>w'),
            {"a": "xz", "b": "y"},
        )


class HarnessReleaseVersionFollowsInstallReceiptTests(unittest.TestCase):
    """Every harness records the verified receipt's release, else the core default."""

    SKILLS = ("autodesign-ppt", "autodesign-webpage", "autodesign-video")

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "paper.md"
        self.source.write_text("# Paper\n\nSparse routing reaches 85% accuracy.\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _install(self, skill: str, receipt_version: str | None) -> Path:
        installed = self.root / ("receipt" if receipt_version else "plain") / skill
        shutil.copytree(
            _SKILLS_ROOT / skill,
            installed,
            ignore=shutil.ignore_patterns("__pycache__", "node_modules"),
        )
        if receipt_version is not None:
            receipt = {
                "archive_sha256": "b" * 64,
                "release_version": receipt_version,
                "schema": core.INSTALL_RECEIPT_SCHEMA,
                "skill_name": skill,
                "verification_status": "sha256_verified",
            }
            (installed / core.INSTALL_RECEIPT_PATH).write_bytes(
                core._stored_json_bytes(receipt)
            )
        return installed

    def _init(self, installed: Path, run: Path) -> dict[str, object]:
        scripts = installed / "scripts"
        argv = {
            "autodesign-ppt": [
                str(scripts / "ppt_harness.py"), "init",
                "--run-dir", str(run), "--source", str(self.source),
            ],
            "autodesign-webpage": [
                str(scripts / "webpage_harness.py"), "init",
                "--run-dir", str(run), "--source", str(self.source),
                "--skip-browser-install",
            ],
            "autodesign-video": [str(scripts / "video_harness.py"), "init", str(run)],
        }[installed.name]
        result = subprocess.run(
            [sys.executable, "-B", *argv],
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(
            (run / "skill_snapshot" / "manifest.json").read_text(encoding="utf-8")
        )

    def test_receipt_release_is_recorded_and_default_is_current(self) -> None:
        for skill in self.SKILLS:
            with self.subTest(skill=skill):
                verified = self._init(
                    self._install(skill, "9.8.7"), self.root / "runs" / f"{skill}-receipt"
                )
                self.assertEqual(verified["release_version"], "9.8.7")
                self.assertEqual(verified["archive_sha256"], "b" * 64)
                plain = self._init(
                    self._install(skill, None), self.root / "runs" / f"{skill}-plain"
                )
                self.assertEqual(plain["release_version"], core.DEFAULT_RELEASE_VERSION)
                self.assertIsNone(plain["archive_sha256"])

    def test_default_release_matches_the_documented_latest_release(self) -> None:
        readme = (_SKILLS_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"## Agent Skills v{core.DEFAULT_RELEASE_VERSION} ", readme)


if __name__ == "__main__":
    unittest.main()
