import json
from pathlib import Path

import pytest

from autodesign.runner import _brief_requests_video, _infer_skill_artifact_hint
from autodesign.util.canvas_planner import plan_canvas
from scripts.web_server import _apply_type_prologue, _coerce_artifact_type


@pytest.mark.parametrize(
    "intent, brief, expected",
    json.loads((Path(__file__).parent / "fixtures/artifact_intent.json").read_text(encoding="utf-8")),
)
def test_client_server_canvas_and_runtime_agree(intent, brief, expected):
    assert _coerce_artifact_type(intent, brief=brief) == expected
    request = _apply_type_prologue(brief, intent) if intent else brief
    assert plan_canvas(request, [])["artifact_type"] == expected
    assert (_infer_skill_artifact_hint(request) or "poster") == expected
    assert _brief_requests_video(request) == (expected == "video")
