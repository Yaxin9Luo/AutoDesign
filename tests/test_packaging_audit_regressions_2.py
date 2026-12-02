from __future__ import annotations

import os
import re
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class LauncherRelativePathTest(unittest.TestCase):
    """`autodesign run --from-file paper.pdf` must read paper.pdf from the
    directory the user ran the command in, not from the install directory."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name).resolve()
        self.install = self.root / "install"
        launcher = self.install / "scripts" / "autodesign"
        launcher.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "scripts" / "autodesign", launcher)
        launcher.chmod(0o755)
        self.launcher = launcher
        self.user_dir = self.root / "user"
        self.user_dir.mkdir()
        (self.user_dir / "paper.pdf").write_text("%PDF-1.4\n", encoding="utf-8")
        self.log = self.root / "uv.log"
        fake_bin = self.root / "fake-bin"
        # Records where uv was started and whether the relative attachment is
        # reachable from there, which is where Python resolves it.
        _write_executable(
            fake_bin / "uv",
            "#!/bin/sh\n"
            f"log='{self.log}'\n"
            "pwd -P >\"$log\"\n"
            "for arg in \"$@\"; do printf '%s\\n' \"$arg\" >>\"$log\"; done\n"
            "if [ -f paper.pdf ]; then echo attachment-found >>\"$log\"; fi\n",
        )
        self.env = os.environ.copy()
        self.env.update(
            {
                "HOME": str(self.root / "home"),
                "PATH": f"{fake_bin}{os.pathsep}{self.env['PATH']}",
                "AUTODESIGN_STATE_DIR": str(self.root / "state"),
            }
        )

    def test_cli_runs_in_the_callers_directory_against_the_install(self) -> None:
        completed = subprocess.run(
            [str(self.launcher), "run", "brief", "--from-file", "paper.pdf"],
            cwd=self.user_dir,
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], str(self.user_dir))
        self.assertIn("attachment-found", lines)
        args = lines[1:]
        self.assertIn("--project", args)
        self.assertEqual(args[args.index("--project") + 1], str(self.install))
        # The caller's directory must not shadow the installed package.
        self.assertIn("-P", args)
        self.assertEqual(
            args[args.index("-m") + 1 : args.index("-m") + 5],
            ["autodesign", "run", "brief", "--from-file"],
        )


class ReleaseBundleContentsTest(unittest.TestCase):
    @unittest.skipUnless(
        (ROOT / "web" / "dist" / "index.html").is_file(),
        "packaging needs a built web/dist",
    )
    def test_release_bundle_omits_readme_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["AUTODESIGN_RELEASE_DIR"] = str(Path(tmp) / "release")
            env["GIT_INDEX_FILE"] = str(Path(tmp) / "git-index")
            indexed = subprocess.run(
                ["git", "read-tree", "HEAD"],
                cwd=ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(indexed.returncode, 0, indexed.stderr)
            completed = subprocess.run(
                [str(ROOT / "scripts" / "package_local_release.sh")],
                cwd=ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            archive = Path(tmp) / "release" / "designanything-local.tar.gz"
            with tarfile.open(archive, "r:gz") as bundle:
                files = {m.name for m in bundle.getmembers() if m.isfile()}

        readme_files = sorted(
            name for name in files if name.startswith("AutoDesign/assets/readme/")
        )
        self.assertEqual(
            readme_files, ["AutoDesign/assets/readme/demo/artifacts/NOTICE.md"]
        )
        # pyproject.toml names README.md, so `uv sync` needs it in the bundle.
        self.assertIn("AutoDesign/README.md", files)
        self.assertIn("AutoDesign/assets/vendor/katex/katex.min.js", files)


class ReadmeNavigationTest(unittest.TestCase):
    def test_every_nav_link_has_an_anchor_in_every_language(self) -> None:
        english_links = None
        for name in ("README.md", "README.zh-CN.md", "README.ko.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            links = re.findall(r'href="#user-content-([\w-]+)"', text)
            anchors = set(re.findall(r'<a id="([\w-]+)"></a>', text))
            with self.subTest(readme=name):
                self.assertEqual(sorted(set(links) - anchors), [])
                if english_links is None:
                    english_links = links
                self.assertEqual(links, english_links)


if __name__ == "__main__":
    unittest.main()
