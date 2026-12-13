"""Run Antigravity CLI against a staged AutoDesign task using its normal permissions."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


_USAGE_FILE = Path("agy_usage.json")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")


def _staged_file(name: str) -> Path:
    path = Path(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or path == _USAGE_FILE or path.resolve() != Path.cwd() / path
            or (path.exists() and not path.is_file())):
        raise ValueError("expected a relative staged file without symlinks")
    return path


def _stage(args: argparse.Namespace) -> dict[Path, int | None]:
    prompt = _staged_file(args.prompt_file)
    outputs = [_staged_file(name) for name in args.target_file]
    if args.done_file:
        outputs.append(_staged_file(args.done_file))
    if len({prompt, *outputs}) != 1 + len(outputs):
        raise ValueError("prompt and output files must be distinct")
    # The author harness also sends large, pre-staged prompts over a pipe.
    # Drain it before probing so the parent can finish its prompt delivery.
    text = "" if sys.stdin.isatty() else sys.stdin.read()
    if not prompt.exists():
        if not text.strip():
            raise ValueError("missing prompt file and empty stdin")
        prompt.parent.mkdir(parents=True, exist_ok=True)
        with prompt.open("x", encoding="utf-8") as stream:
            stream.write(text)
    elif not prompt.read_text(encoding="utf-8").strip():
        raise ValueError("empty prompt file")
    return {path: path.stat().st_mtime_ns if path.exists() else None for path in outputs}


def _model(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}", value) else None


def _matches(model: str | None, requested: str, effort: str) -> bool:
    # /model reports a variant ID, while stream-json init can report the base ID.
    if not model:
        return False
    for name in (model, requested):
        suffix = name.rsplit("-", 1)[-1]
        if suffix in _EFFORTS and suffix != effort:
            return False
    return model.removesuffix("-" + effort) == requested.removesuffix("-" + effort)


def _probe(command: list[str]) -> str:
    proc = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        encoding="utf-8", errors="replace", check=True,
    )
    return proc.stdout.strip() or proc.stderr.strip()


def _preflight(args: argparse.Namespace, selection: list[str]) -> tuple[dict[str, Any], int]:
    event = {
        "event": "autodesign.preflight", "strict": args.strict,
        "requested_model": args.model, "requested_effort": args.effort,
        "cli_version": None, "resolved_model": None, "resolved_effort": None,
    }
    if not args.strict:
        return {**event, "status": "skipped"}, 0
    try:
        version = _probe([args.agy_bin, "--version"])
        match = re.search(r"(?im)^\s*(?:(?:agy|antigravity(?: cli)?)[: ]+)?(?:version[: ]+)?v?(\d+\.\d+\.\d+)\b", version)
        if not match:
            return {**event, "status": "invalid_version"}, 2
        event["cli_version"] = match.group(1)
        raw = _probe([*selection, "--output-format", "json", "--print", "/model"])
        payload = json.loads(raw)
        if payload["status"] != "SUCCESS" or payload["command"].get("name", "model") != "model":
            return {**event, "status": "model_probe_failed"}, 2
        data = payload["command"]["data"]
        model, effort = _model(data["id"]), data["effort"]
        event["resolved_model"] = model
        event["resolved_effort"] = effort if effort in _EFFORTS else None
        if effort != args.effort or not _matches(model, args.model, args.effort):
            return {**event, "status": "selection_mismatch"}, 2
    except FileNotFoundError:
        return {**event, "status": "cli_unavailable"}, 127
    except (OSError, subprocess.SubprocessError, AttributeError, KeyError, TypeError, ValueError):
        return {**event, "status": "preflight_failed"}, 2
    return {**event, "status": "ok"}, 0


def _generate(command: list[str], record: dict[str, Any]) -> tuple[str, int]:
    """Read the terminal usage once. Steps can repeat and contain private work."""
    success = False
    mismatch = False
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8", errors="replace",
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get("event") if isinstance(event, dict) else None
            if kind not in ("init", "result"):
                continue
            body = event.get(kind)
            if not isinstance(body, dict):
                continue
            if "model" in body:
                model = _model(body["model"])
                record["reported_model"] = model
                mismatch |= not _matches(model, record["requested_model"], record["requested_effort"])
            if "effort" in body:
                mismatch |= body["effort"] != record["requested_effort"]
            if kind == "result":
                success = body.get("status") == "SUCCESS"
                usage = body.get("usage")
                if isinstance(usage, dict):
                    counts = {k: usage[k] for k in _TOKEN_FIELDS if type(usage.get(k)) is int and usage[k] >= 0}
                    if "input_tokens" in counts and "output_tokens" in counts:
                        record["usage"] = counts
        code = proc.wait()
    record["cli_exit_code"] = code
    if code:
        return "cli_failed", code if code > 0 else 128 - code
    if not success:
        return "missing_or_failed_result", 1
    if mismatch:
        return "generation_model_mismatch", 1
    return "ok", 0


def _save(record: dict[str, Any]) -> None:
    # Replace a prior record without following a symlink created during generation.
    with tempfile.NamedTemporaryFile("w", dir=".", delete=False, encoding="utf-8") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    Path(stream.name).replace(_USAGE_FILE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--agy-bin", default="agy")
    parser.add_argument("--model", default="gemini-4-neon")
    parser.add_argument("--effort", choices=_EFFORTS, default="high")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--prompt-file", required=True)
    parser.add_argument("--target-file", action="append", required=True)
    parser.add_argument("--done-file")
    parser.add_argument("--output-format", choices=("stream-json",), default="stream-json")
    args = parser.parse_args(argv)
    if not _model(args.model):
        parser.error("invalid agy model ID")
    try:
        outputs = _stage(args)
    except (OSError, ValueError, RuntimeError):
        parser.error("invalid staged files or missing nonempty prompt")
    # Standalone invocations also use subscription login, never a pipeline key.
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI"):
        os.environ.pop(name, None)
    selection = [args.agy_bin, "--model", args.model, "--effort", args.effort]
    event, code = _preflight(args, selection)
    print(json.dumps(event), flush=True)
    record = {**event, "reported_model": None, "cli_exit_code": None, "usage": None}
    status = record.pop("status")
    record.pop("event")
    record["preflight_status"] = status
    if not code:
        message = (
            f"Read {args.prompt_file} and follow its instructions. Work only in the current directory. "
            f"Write all required files {', '.join(map(str, outputs))} and exit when complete."
        )
        command = [*selection, "--disable-slash-commands", "--output-format", args.output_format, "--print", message]
        try:
            status, code = _generate(command, record)
        except OSError:
            status, code = "cli_unavailable", 127
    if not code:
        try:
            for path, previous in outputs.items():
                stat = _staged_file(str(path)).stat()
                if not stat.st_size or stat.st_mtime_ns == previous:
                    raise ValueError("missing or unchanged output")
            if args.done_file and not isinstance(json.loads(Path(args.done_file).read_text(encoding="utf-8")), dict):
                raise ValueError("invalid done marker")
        except (OSError, ValueError, RuntimeError):
            status, code = "invalid_outputs", 1
    record.update(status=status, exit_code=code, usage_missing=record["usage"] is None)
    _save(record)
    print(json.dumps({"event": "autodesign.usage", **record}), flush=True)
    if code:
        print(f"agy adapter failed ({status})", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
