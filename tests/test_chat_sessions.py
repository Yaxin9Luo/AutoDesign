from datetime import datetime
from pathlib import Path

from autodesign.chat import _cmd_export, _cmd_load
from autodesign.session import ArtifactRef, ChatSession, list_sessions, save_session


def test_custom_session_names_and_legacy_dates_are_listed_alongside_corrupt_files(tmp_path: Path):
    for name, date in (("session_old", "2021-01-01"), ("named", "2025-03-01T08:00:00Z")):
        save_session(ChatSession(session_id=name, updated_at=datetime.fromisoformat(date)), tmp_path)
    (tmp_path / "session_bad.json").write_text("[]")
    (tmp_path / "session_bad_date.json").write_text('{"session_id":"session_bad_date","updated_at":null}')
    assert [item[0] for item in list_sessions(tmp_path)] == ["named", "session_old"]


def test_bad_session_keeps_current_chat_open(tmp_path: Path):
    current = ChatSession(session_id="current")
    state = {"session": current, "sessions_dir": tmp_path, "dirty": False}
    for raw in ("[", "null", '{"message_history":true}', '{"session_id":null}'):
        (tmp_path / "broken.json").write_text(raw)
        assert _cmd_load("broken", state)
        assert state["session"] is current


def test_chat_export_preserves_existing_files_and_rejects_overlapping_runs(tmp_path: Path):
    run_dir = tmp_path / "runs" / "run123"
    run_dir.mkdir(parents=True)
    original = run_dir / "text.txt"
    original.write_text("original")
    ref = ArtifactRef(
        run_id=run_dir.name, run_dir=str(run_dir), artifact_type="poster",
        created_at=datetime.now(), n_layers=1,
    )
    state = {"session": ChatSession(session_id="chat", artifacts=[ref])}
    destination = tmp_path / "archive"
    user_file = destination / ref.run_id / "notes.txt"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("keep")
    assert _cmd_export(str(destination), state)
    assert (user_file.parent / "text.txt").read_text() == "original"
    assert user_file.read_text() == "keep"
    assert _cmd_export(str(run_dir.parent), state)
    assert original.read_text() == "original"
    assert _cmd_export(str(run_dir / "child"), state)
    assert not (run_dir / "child").exists()
