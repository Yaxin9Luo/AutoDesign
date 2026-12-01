from __future__ import annotations

import ast
import contextlib
import io
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from autodesign import smoke


def _check_defs() -> list[ast.FunctionDef]:
    tree = ast.parse(Path(smoke.__file__).read_text(encoding="utf-8"))
    return [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("check_")
    ]


def _header_title(node: ast.FunctionDef) -> str | None:
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    call = body[0].value if body and isinstance(body[0], ast.Expr) else None
    if (
        isinstance(call, ast.Call)
        and getattr(call.func, "id", None) == "_step"
        and len(call.args) == 1
        and isinstance(call.args[0], ast.Constant)
    ):
        return call.args[0].value
    return None


class SmokeNumberingTest(unittest.TestCase):
    def test_every_check_announces_one_distinct_title(self) -> None:
        titles = {node.name: _header_title(node) for node in _check_defs()}
        missing = sorted(name for name, title in titles.items() if title is None)
        self.assertEqual(missing, [])
        self.assertEqual(len(set(titles.values())), len(titles))

    def test_main_runs_every_check_with_derived_numbering(self) -> None:
        defs = _check_defs()
        titles = {node.name: _header_title(node) for node in defs}
        called: list[str] = []

        def fake(name: str):
            def run() -> None:
                called.append(name)
                smoke._step(titles[name])
            return run

        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for node in defs:
                stack.enter_context(patch.object(smoke, node.name, fake(node.name)))
            stack.enter_context(contextlib.redirect_stdout(out))
            self.assertEqual(smoke.main(), 0)

        self.assertEqual(sorted(called), sorted(titles))
        self.assertEqual(len(called), len(set(called)))
        labels = re.findall(r"^\[(\d+)/(\d+)\] ", out.getvalue(), re.M)
        total = len(defs)
        self.assertEqual(labels, [(str(i), str(total)) for i in range(1, total + 1)])
        self.assertIsNone(smoke._STEP)


if __name__ == "__main__":
    unittest.main()
