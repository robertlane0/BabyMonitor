from __future__ import annotations

from pathlib import Path

import pytest

from baby_monitor import capture


def test_build_spectacle_commands(tmp_path):
    output = tmp_path / "shot.png"
    assert capture.build_spectacle_command("FULLSCREEN", output) == [
        "spectacle",
        "-b",
        "-n",
        "-f",
        "-o",
        str(output),
    ]
    assert capture.build_spectacle_command("CURRENT_SCREEN", output)[3] == "-m"
    assert capture.build_spectacle_command("ACTIVE_WINDOW", output)[3] == "-a"
    with pytest.raises(ValueError):
        capture.build_spectacle_command("WINDOW", output)


def test_sweep_removes_only_temporary_capture_files(tmp_path, monkeypatch):
    monkeypatch.setattr(capture.tempfile, "gettempdir", lambda: str(tmp_path))
    directory = capture.capture_temp_directory()
    (directory / "capture_leftover.png").write_bytes(b"old")
    unrelated = directory / "notes.txt"
    unrelated.write_text("keep")

    removed = capture.sweep_orphaned_temp_files()

    assert removed == 1
    assert not (directory / "capture_leftover.png").exists()
    assert unrelated.exists()


def test_capture_missing_binary(monkeypatch):
    monkeypatch.setattr(capture.shutil, "which", lambda name: None)
    result = capture.capture_screenshot("FULLSCREEN")
    assert result.success is False
    assert "spectacle" in (result.error_message or "").lower()


def test_capture_timeout_cleans_up(monkeypatch, tmp_path):
    output = tmp_path / "out.png"
    output.write_bytes(b"partial")

    def fake_run(*args, **kwargs):
        raise capture.subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout", 10))

    monkeypatch.setattr(capture.shutil, "which", lambda name: "/usr/bin/spectacle")
    monkeypatch.setattr(capture.subprocess, "run", fake_run)

    result = capture.capture_screenshot("FULLSCREEN", output_path=output, timeout=1)
    assert result.success is False
    assert "timed out" in (result.error_message or "")
    assert not output.exists()
