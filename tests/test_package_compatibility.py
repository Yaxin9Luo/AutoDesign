from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageCompatibilityTest(unittest.TestCase):
    def run_python(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *args],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

    def assert_python_ok(self, *args: str) -> subprocess.CompletedProcess[str]:
        result = self.run_python(*args)
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        return result

    def test_canonical_module_help_entrypoints(self) -> None:
        for module in ("autodesign", "autodesign.cli"):
            with self.subTest(module=module):
                result = self.assert_python_ok("-m", module, "--help")
                self.assertIn("usage: autodesign", result.stdout)

    def test_distribution_and_console_script_metadata_are_canonical(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["name"], "autodesign")
        self.assertEqual(project["scripts"]["autodesign"], "autodesign.cli:main")
        self.assertNotIn("design-anything", project["scripts"])

    def test_evaluator_asset_is_available_from_canonical_package(self) -> None:
        script = """
from importlib.resources import files
import json

asset = files("autodesign.evaluator").joinpath("assets/poster_gold_reference_specs.json")
assert asset.is_file(), asset
payload = json.loads(asset.read_text(encoding="utf-8"))
assert payload["version"]
"""
        self.assert_python_ok("-c", script)


if __name__ == "__main__":
    unittest.main()
