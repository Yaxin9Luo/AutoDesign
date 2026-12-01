from __future__ import annotations

import shlex
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import autodesign.agents.external_author_process as author_process
from autodesign.agents.external_video_author import _SourceVisualParser
from autodesign.agents.paper_memory_agent import _optional_int
from autodesign.config import _claude_prompt_file_command, code_editor_command_for_harness


def _media_visibility(style: str) -> bool:
    parser = _SourceVisualParser()
    parser.feed(f'<img data-source-id="s1" src="figure.png" style="{style}">')
    return parser.media_references["s1"][0]["visible"]


class VideoSourceVisualVisibilityTests(unittest.TestCase):
    def test_partial_opacity_is_visible(self) -> None:
        for style in ("opacity:0.85", "opacity: 0.5; width: 40%", "fill-opacity:0", ""):
            with self.subTest(style=style):
                self.assertTrue(_media_visibility(style))

    def test_zero_opacity_is_hidden(self) -> None:
        for style in ("opacity:0", "opacity: 0;", "width:10px;opacity:0.0", "opacity:.0 !important"):
            with self.subTest(style=style):
                self.assertFalse(_media_visibility(style))


class PaperMemoryToolInputTests(unittest.TestCase):
    def test_non_numeric_top_k_falls_back_to_default(self) -> None:
        self.assertIsNone(_optional_int("five"))
        self.assertIsNone(_optional_int(None))
        self.assertIsNone(_optional_int(""))
        self.assertEqual(_optional_int("7"), 7)


class ClaudeCodeEditorCommandTests(unittest.TestCase):
    def test_claude_editor_is_told_to_write_the_editor_done_file(self) -> None:
        command = code_editor_command_for_harness("claude", "claude-test-model")

        self.assertIn("code_editor_done.json", command)
        self.assertNotIn("designer_author_done.json", command)


class ClaudeAuthorCommandModeTests(unittest.TestCase):
    def test_claude_author_runs_stock_claude_code_not_bare_mode(self) -> None:
        # Bare mode never reads OAuth or the keychain, so a logged-in account
        # ends in "Not logged in". Safe mode keeps auth and the built-in
        # features and only switches off the operator's own customizations.
        command = _claude_prompt_file_command("claude", model="claude-test-model")
        parts = shlex.split(shlex.split(command)[2].split("exec ", 1)[1])

        self.assertIn("--safe-mode", parts)
        self.assertNotIn("--bare", parts)
        self.assertNotIn("--disable-slash-commands", parts)


class ExternalAuthorCleanupTests(unittest.TestCase):
    def test_tracker_thread_stops_when_termination_cannot_be_verified(self) -> None:
        original_report = author_process._termination_report

        def unverified(registered, grace_s=0.75):
            original_report(registered, grace_s=grace_s)
            raise RuntimeError("external author termination unverified")

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            request = author_process.ExternalAuthorProcessRequest(
                run_id="audit-run",
                attempt=1,
                command=["/bin/sh", "-c", "cat >/dev/null; exit 0"],
                cwd=root,
                prompt="hi",
                timeout_s=10,
                stdout_path=root / "stdout.txt",
                stderr_path=root / "stderr.txt",
                run_dir=root,
            )
            with patch.object(author_process, "_termination_report", unverified):
                with self.assertRaises(RuntimeError):
                    author_process.run_external_author_process(request)

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                leftover = [
                    thread.name
                    for thread in threading.enumerate()
                    if thread.name.startswith("external-author-descendants-")
                ]
                if not leftover:
                    break
                time.sleep(0.05)
            self.assertEqual(leftover, [])


if __name__ == "__main__":
    unittest.main()
