from __future__ import annotations

import os
import shlex
import unittest
from unittest.mock import patch

from autodesign import harness_matrix
from autodesign.config import artifact_author_command_for_harness


class HarnessCapabilityConfiguredBinaryTests(unittest.TestCase):
    def test_configured_bin_env_marks_harness_available_without_path_binary(self) -> None:
        cases = {
            "claude": "AUTODESIGN_DESIGNER_AUTHOR_CLAUDE_BIN",
            "opencode": "AUTODESIGN_CODE_EDITOR_OPENCODE_BIN",
            "kimi": "DESIGN_ANYTHING_DESIGNER_AUTHOR_KIMI_BIN",
            "mimo": "DESIGN_ANYTHING_PLANNER_AUTHOR_MIMO_BIN",
            "zcode": "DESIGN_ANYTHING_CODE_EDITOR_ZCODE_BIN",
            "pi": "AUTODESIGN_CODE_EDITOR_PI_BIN",
        }
        env = {key: f"/opt/custom/{harness}" for harness, key in cases.items()}
        with (
            patch.dict(os.environ, env, clear=False),
            patch.object(harness_matrix.shutil, "which", return_value=None),
        ):
            capabilities = harness_matrix.build_coding_harness_capabilities()
        for harness in cases:
            with self.subTest(harness=harness):
                row = capabilities[harness]
                self.assertTrue(row["available"])
                self.assertEqual(row["binary_source"], "configured")
                self.assertEqual(row["binary"], f"/opt/custom/{harness}")


class OpencodeArtifactSkipPermissionsTests(unittest.TestCase):
    def _command(self, artifact_type: str) -> list[str]:
        return shlex.split(
            artifact_author_command_for_harness("opencode", artifact_type=artifact_type)
        )

    def test_artifact_types_honour_skip_permissions_opt_out_like_poster(self) -> None:
        for artifact_type in ("poster", "landing", "deck", "video"):
            with self.subTest(artifact_type=artifact_type):
                with patch.dict(
                    os.environ,
                    {"AUTODESIGN_DESIGNER_AUTHOR_OPENCODE_SKIP_PERMISSIONS": "0"},
                ):
                    self.assertNotIn("--dangerously-skip-permissions", self._command(artifact_type))
                with patch.dict(
                    os.environ,
                    {"AUTODESIGN_DESIGNER_AUTHOR_OPENCODE_SKIP_PERMISSIONS": ""},
                ):
                    self.assertIn("--dangerously-skip-permissions", self._command(artifact_type))


if __name__ == "__main__":
    unittest.main()
