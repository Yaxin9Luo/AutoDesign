"""Exercise the filesystem boundaries shared by CLI resume and web history."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from autodesign.config import Settings
from autodesign.runner import PipelineRunner, _load_resume_state
from autodesign.schema import RunResult, ToolResultRecord
from scripts import web_server


def _run_metadata(root: Path) -> None:
    (root / "designer_author/attempt_01").mkdir(parents=True)
    (root / "run_brief.json").write_text('{"version": 1}')
    (root / "resume_state.json").write_text("{}")
    (root / "canvas_plan.json").write_text('{"artifact_type": "poster"}')


def test_resume_by_path_writes_only_to_original_directory(tmp_path: Path):
    original = tmp_path / "archive" / "prior"
    _run_metadata(original)
    settings = Settings(
        anthropic_api_key="", anthropic_base_url=None, gemini_api_key="",
        designer_model="test", critic_model="test", out_dir=tmp_path / "out",
    )
    with patch(
        "autodesign.tools.ingest_document._load_ingest_state_from_dir",
        return_value=ToolResultRecord(status="error", error_message="missing artifacts"),
    ) as reload_ingest:
        result = PipelineRunner(settings).run("", resume_run=str(original))
    assert reload_ingest.call_args.args[1] == original
    assert Path(result.run_dir) == original
    assert (original / "run_events.jsonl").is_file()
    assert not (settings.out_dir / "runs" / original.name).exists()


@pytest.mark.parametrize(("name", "raw"), [
    ("run_brief.json", b'{"version":"bad"}'),
    ("resume_state.json", b"[]"),
    ("resume_state.json", b'{"attachments": [null]}'),
    ("resume_state.json", b'{"reference_page_index":"unknown"}'),
    ("canvas_plan.json", b"{"),
    ("deck_plan.json", b"null"),
    ("runtime_skills/snapshot.json", b'{"version": "oops"}'),
    ("canvas_plan.json", b"\xff"),
])
def test_bad_resume_metadata_returns_a_refusal(tmp_path: Path, name: str, raw: bytes):
    _run_metadata(tmp_path)
    if name.startswith("runtime_skills/"):
        (tmp_path / "run_brief.json").write_text('{"version": 2}')
        (tmp_path / "runtime_skills").mkdir()
    (tmp_path / name).write_bytes(raw)
    result = _load_resume_state(tmp_path)
    assert isinstance(result, RunResult)
    assert result.terminal_status == "fail"
    assert "resume refused" in result.finalize_notes


def test_disk_events_wait_for_complete_utf8_and_skip_damaged_records(tmp_path: Path):
    path = tmp_path / "run_events.jsonl"
    first = b'{"event":"run.start"}\n'
    last = json.dumps({"event": "run.done", "message": "完成"}, ensure_ascii=False).encode() + b"\n"
    cut = last.index("成".encode()) + 1
    path.write_bytes(first + last[:cut])
    offset, events = web_server._read_disk_run_events(path, 0)
    assert offset == len(first)
    assert events == [{"event": "run.start"}]
    with path.open("ab") as stream:
        stream.write(last[cut:] + b'{"event":"\xff"}\n')
    offset, events = web_server._read_disk_run_events(path, offset)
    assert offset == path.stat().st_size
    assert events == [{"event": "run.done", "message": "完成"}]


def test_reconnecting_after_terminal_event_stops_without_repolling(tmp_path: Path):
    import asyncio
    from unittest.mock import AsyncMock

    from starlette.requests import Request

    path = tmp_path / "finished" / "run_events.jsonl"
    path.parent.mkdir()
    path.write_text('{"event":"run.done","event_id":"end"}\n')

    async def consume():
        req = Request({"type": "http", "headers": [(b"last-event-id", b"end")]})
        req.is_disconnected = AsyncMock(side_effect=[False, True])
        response = await web_server.run_events("finished", req)
        frames = [frame async for frame in response.body_iterator]
        assert not any("data:" in frame for frame in frames)
        req.is_disconnected.assert_awaited_once()

    with patch.object(web_server, "RUNS_DIR", tmp_path):
        asyncio.run(consume())


def test_unreadable_history_index_can_be_rebuilt_even_on_read_only_storage(tmp_path: Path):
    path = tmp_path / "history.json"
    path.write_text('{"conversations": {}, "deleted_conversation_ids": ["deleted"]}')
    with patch.object(web_server, "WEB_HISTORY_PATH", path):
        web_server._web_history_summary_index_path().write_bytes(b"\xff")
        with patch.object(web_server, "_write_web_history_summary_index", side_effect=OSError):
            assert web_server._load_web_history_index() == ({}, {"deleted"})


def test_history_reads_through_damaged_event_and_uses_pipeline_status(tmp_path: Path):
    root = tmp_path / "design_sessions"
    root.mkdir()
    raw = (b'{"event":"run.start"}\n\xff\n'
           b'{"event":"pipeline.finished","terminal_status":"fail"}\n'
           b'{"event":"run.done"}\n')
    (root / "chat.jsonl").write_bytes(raw)
    (tmp_path / "run_events.jsonl").write_bytes(raw)
    with patch.object(web_server, "_BOOT_OUT_DIR", tmp_path):
        assert len(web_server._read_design_session_events()) == 3
    assert web_server._history_run_completion_from_disk(tmp_path)["terminal_status"] == "fail"
