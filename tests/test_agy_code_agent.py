"""Offline contract tests for the staged Antigravity CLI adapter."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


_ROOT = Path(__file__).resolve().parents[1]
_ADAPTER = _ROOT / "autodesign" / "agents" / "agy_code_agent.py"
_STUB = r'''
import json
from pathlib import Path
import sys

args = sys.argv[1:]
mode = Path("scenario").read_text()
with Path("calls.jsonl").open("a") as log:
    print(json.dumps(args), file=log)
if args == ["--version"]:
    print("unreadable" if mode == "bad_version" else "agy version 1.5.22")
    sys.exit(0)
assert args[-2] == "--print"
model = args[args.index("--model") + 1]
effort = args[args.index("--effort") + 1]
if args[-1] == "/model":
    if mode == "bad_probe":
        print("invalid JSON")
        sys.exit(0)
    data = {"id": model + "-" + effort, "effort": effort, "label": "private label"}
    if mode == "wrong_model":
        data["id"] = "gemini-4-carbon-high"
    if mode == "wrong_effort":
        data["effort"] = "low"
    if mode == "wrong_suffix":
        data["id"] = model + "-low"
    if mode == "no_effort":
        del data["effort"]
    print(json.dumps({"status": "SUCCESS", "command": {"name": "model", "data": data}}))
    sys.exit(9 if mode == "probe_failure" else 0)
assert not sys.stdin.read()
print(json.dumps({"event": "init", "init": {
    "model": "gemini-4-carbon" if mode == "switched" else model, "cwd": "/private/staged",
}}))
print(json.dumps({"event": "step_update", "step_update": {
    "tool_info": {"output": "private tool output"}, "usage": {"input_tokens": 200},
}}))
if mode != "missing":
    Path("output.py").write_text("print(1)" if mode != "empty" else "")
Path("other").write_text("second target")
Path("done.json").write_text("[]" if mode == "bad_done" else "{}")
if mode == "link":
    Path("output.py").unlink()
    Path("output.py").symlink_to("prompt.md")
result = {"status": "ERROR" if mode == "error" else "SUCCESS", "response": "private response"}
if mode != "no_usage":
    result["usage"] = {"input_tokens": 11, "output_tokens": 5, "thinking_tokens": 2, "total_tokens": 16,
                       "cache_read_tokens": 8, "extra": "private value"}
if mode != "no_result":
    print(json.dumps({"event": "result", "result": result}))
sys.exit(7 if mode == "nonzero" else 0)
'''


class AgyCodeAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / "fake agy"
        self.binary.write_text(f"#!{sys.executable}\n" + _STUB)
        self.binary.chmod(0o700)

    def _run(self, mode="ok", *, module=False, stdin="private prompt", target="output.py", strict=True):
        (self.root / "scenario").write_text(mode)
        (self.root / "calls.jsonl").write_text("")
        entry = ["-m", "autodesign.agents.agy_code_agent"] if module else [str(_ADAPTER)]
        return subprocess.run(
            [sys.executable, *entry, "--agy-bin", str(self.binary), "--model", "gemini-4-neon",
             "--effort", "high", *(["--strict"] if strict else []), "--prompt-file", "prompt.md",
             "--target-file", target, "--target-file", "other", "--done-file", "done.json",
             "--output-format", "stream-json"],
            cwd=self.root, text=True, input=stdin, capture_output=True, timeout=15,
            env={"HOME": str(self.root), "PATH": os.defpath, "PYTHONPATH": str(_ROOT),
                 "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def _calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def _usage(self):
        return json.loads((self.root / "agy_usage.json").read_text())

    def test_strict_probes_and_generation_use_same_selection_and_normal_permissions(self) -> None:
        result = self._run(module=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        version, probe, generation = self._calls()
        self.assertEqual(version, ["--version"])
        flags = ["--model", "gemini-4-neon", "--effort", "high"]
        self.assertEqual(probe, [*flags, "--output-format", "json", "--print", "/model"])
        self.assertEqual(generation[:-1], [*flags, "--disable-slash-commands", "--output-format",
                                          "stream-json", "--print"])
        for filename in ("prompt.md", "output.py", "other", "done.json"):
            self.assertIn(filename, generation[-1])
        self.assertEqual((self.root / "prompt.md").read_text(), "private prompt")
        self.assertNotIn("private", str(self._calls()))
        preflight = json.loads(result.stdout.splitlines()[0])
        self.assertEqual(preflight["event"], "autodesign.preflight")
        self.assertEqual(preflight["resolved_model"], "gemini-4-neon-high")
        self.assertEqual(preflight["resolved_effort"], "high")
        self.assertEqual(preflight["cli_version"], "1.5.22")
        record = self._usage()
        self.assertEqual(record["reported_model"], "gemini-4-neon")
        self.assertFalse(record["usage_missing"])
        self.assertEqual(record["usage"], {
            "input_tokens": 11, "output_tokens": 5, "cache_read_tokens": 8,
            "thinking_tokens": 2, "total_tokens": 16,
        })
        self.assertNotIn("private", json.dumps(record) + result.stdout)

    def test_probe_must_prove_selection_before_generation(self) -> None:
        for mode in ("bad_version", "bad_probe", "probe_failure", "wrong_model", "wrong_effort",
                     "wrong_suffix", "no_effort"):
            with self.subTest(mode=mode):
                result = self._run(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(all(c == ["--version"] or c[-1] == "/model" for c in self._calls()))
                self.assertFalse((self.root / "output.py").exists())
                self.assertIsNone(self._usage()["cli_exit_code"])
        self.binary.unlink()
        self.assertEqual(self._run().returncode, 127)
        self.assertEqual(self._usage()["status"], "cli_unavailable")

    def test_file_prompt_wins_and_missing_usage_is_explicit(self) -> None:
        (self.root / "prompt.md").write_text("existing instructions")
        result = self._run("no_usage", strict=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._calls()), 1)
        self.assertEqual((self.root / "prompt.md").read_text(), "existing instructions")
        self.assertTrue(self._usage()["usage_missing"])
        self.assertIsNone(self._usage()["usage"])

    def test_invalid_or_missing_inputs_never_invoke_the_cli(self) -> None:
        for target in ("../escape", str(self.root / "absolute"), "prompt.md", "agy_usage.json"):
            with self.subTest(target=target):
                self.assertNotEqual(self._run(target=target).returncode, 0)
                self.assertFalse(self._calls())
        self.assertNotEqual(self._run(stdin=" ").returncode, 0)
        self.assertFalse(self._calls())
        (self.root / "prompt.md").symlink_to(self.binary)
        self.assertNotEqual(self._run().returncode, 0)
        self.assertFalse(self._calls())

    def test_bad_status_or_outputs_do_not_count_as_success(self) -> None:
        for mode in ("nonzero", "error", "no_result", "missing", "empty", "bad_done", "switched", "link"):
            with self.subTest(mode=mode):
                result = self._run(mode)
                self.assertEqual(result.returncode, 7 if mode == "nonzero" else 1, result.stderr)
                self.assertEqual(self._usage()["exit_code"], result.returncode)
                self.assertNotEqual(self._usage()["status"], "ok")
