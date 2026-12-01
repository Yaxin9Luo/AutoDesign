from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from autodesign.tools.export_video import _build_design_md
from autodesign.tools.html_renderer import _text_html
from autodesign.util import io as io_util
from autodesign.util.html_artifact import _is_paper_project_page


class VideoDesignBriefTests(unittest.TestCase):
    def test_design_md_uses_the_spec_typography(self) -> None:
        spec = SimpleNamespace(
            palette=["#111111"],
            mood=[],
            typography={"title_font": "PlayfairDisplay", "subtitle_font": "Lora"},
            brief="",
        )

        design_md = _build_design_md(spec, None, "calm", 60, 4)

        self.assertIn("`PlayfairDisplay`", design_md)
        self.assertIn("`Lora`", design_md)


class TextLayerAlignmentTests(unittest.TestCase):
    def test_unknown_alignment_renders_left_aligned_instead_of_raising(self) -> None:
        layer = {
            "layer_id": "t1",
            "text": "Hello",
            "bbox": {"x": 0, "y": 0, "w": 200, "h": 80},
            "font_size_px": 32,
            "font_family": "Inter",
            "align": "justify",
        }
        ctx = SimpleNamespace(settings=SimpleNamespace(default_text_font="Inter", fonts={}))

        html = _text_html(layer, ctx)

        self.assertIn("flex-start", html)


class PaperProjectPageMarkerTests(unittest.TestCase):
    def _is_paper_page(self, brief: str) -> bool:
        return _is_paper_project_page({}, [], spec=SimpleNamespace(brief=brief))

    def test_generic_chinese_web_page_brief_is_not_a_paper_page(self) -> None:
        self.assertFalse(self._is_paper_page("为我们的SaaS产品Acme做一个落地网页"))

    def test_paper_briefs_are_still_recognised(self) -> None:
        self.assertTrue(self._is_paper_page("为这篇论文做一个网页"))
        self.assertTrue(self._is_paper_page("做一个论文项目页"))
        self.assertTrue(self._is_paper_page("Build a paper project page"))


class AtomicWriteCleanupTests(unittest.TestCase):
    def test_temp_file_is_removed_when_serialisation_is_interrupted(self) -> None:
        class Interrupted(BaseException):
            pass

        def explode(_value: object) -> object:
            raise Interrupted()

        with tempfile.TemporaryDirectory() as raw:
            target = Path(raw) / "state.json"
            original_default = io_util._json_default
            io_util._json_default = explode
            try:
                with self.assertRaises(Interrupted):
                    io_util.atomic_write_json(target, {"value": object()})
            finally:
                io_util._json_default = original_default

            self.assertEqual(list(Path(raw).iterdir()), [])


class PptSlideBackgroundTests(unittest.TestCase):
    def test_background_without_hash_is_normalised_for_pil(self) -> None:
        path = (
            Path(__file__).resolve().parents[1]
            / "agent_skills" / "autodesign-ppt" / "scripts" / "export_pptx.py"
        )
        spec = importlib.util.spec_from_file_location("audit_export_pptx", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous
            sys.modules.pop(spec.name, None)

        def background(value: str) -> str:
            return module._slide_background(
                module.SlideModel(slide_id="slide-01", attrs={"data-background": value})
            )

        self.assertEqual(background("ffffff"), "#ffffff")
        self.assertEqual(background("#0A1B2C"), "#0A1B2C")
        self.assertEqual(background("not-a-colour"), "#FFFFFF")


if __name__ == "__main__":
    unittest.main()
