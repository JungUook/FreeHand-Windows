"""Codex Sound CLI dispatch and cancellation, with no sign-in or network."""
from __future__ import annotations

import io
import sys
from unittest.mock import Mock, call

import pytest

from freehand import cli, sound


@pytest.fixture
def service(monkeypatch):
    fake = Mock(spec=sound.Sound)
    monkeypatch.setattr(sound, "Sound", lambda: fake)
    return fake


def test_sound_lookup_never_generates(service, capsys):
    service.request.side_effect = [{"available": True, "speech": False},
                                   {"voices": [{"id": "one", "description": "Korean\n\x1b[1m"},
                                               {"id": "two", "description": "French"}]}]
    assert cli.main(["sound", "--check"]) == 0
    assert "without speech" in capsys.readouterr().out
    assert cli.main(["sound", "--voices", "kOREAn"]) == 0
    out = capsys.readouterr().out
    assert "one" in out and "two" not in out and "\x1b" not in out and len(out.splitlines()) == 1
    assert service.request.call_args_list == [call({"action": "check"}), call({"action": "voices"})]
    assert service.close.call_count == 2


@pytest.mark.parametrize("options", [[], ["  "], ["--check", "a click"], ["--voices", "--kind", "speech"],
                                     ["--kind", "speech", "hi"], ["--voice", "one", "a click"]])
def test_sound_rejects_incomplete_or_mixed_commands(service, options):
    assert cli.main(["sound", *options]) == 2
    service.request.assert_not_called()


def test_sound_rejects_provider_overrides(service):
    assert cli.main(["--api-base", "https://example.invalid", "sound", "a click"]) == 2
    service.request.assert_not_called()


def test_sound_unavailable(monkeypatch, capsys):
    monkeypatch.setattr(sound, "SUPPORTED", False)
    assert cli.main(["sound", "--check"]) == 1
    out, err = capsys.readouterr()
    assert not out and "Windows" in err


def test_sound_prints_only_the_requested_clip(service, tmp_path, capsys):
    service.request.side_effect = [{"state": "running"}, {"state": "done", "id": "new", "clips": [{"id": "old"}]}]
    service.path.return_value = tmp_path / "new.wav"
    assert cli.main(["sound", "--seconds", "1.2", "a click"]) == 0
    assert service.request.call_args_list == [
        call({"action": "start", "kind": "effect", "seconds": 1.2, "prompt": "a click"}), call({"action": "status"})]
    service.path.assert_called_once_with("new")
    assert capsys.readouterr() == (f"{service.path.return_value}\n", "")
    service.close.assert_called_once_with()


def test_sound_stdin_speech(service, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("안녕하세요\n"))
    service.request.return_value = {"state": "done", "id": "spoken"}
    service.path.return_value = "spoken.wav"
    assert cli.main(["sound", "--kind", "speech", "--voice", "one", "-"]) == 0
    service.request.assert_called_once_with({"action": "start", "kind": "speech", "seconds": 5,
                                             "voice": "one", "prompt": "안녕하세요"})
    assert capsys.readouterr() == ("spoken.wav\n", "")


def test_sound_ctrl_c_stops_the_job_before_closing(service, capsys):
    service.request.side_effect = [{"state": "running"}, KeyboardInterrupt, {"state": "stopped"}]
    assert cli.main(["sound", "some prompt"]) == 130
    assert service.method_calls[-2:] == [call.request({"action": "stop"}), call.close()]
    assert capsys.readouterr().out == ""


def test_sound_failure_never_returns_an_old_clip(service, capsys):
    service.request.return_value = {"state": "error", "message": "Sign in first.", "clips": [{"id": "old"}]}
    assert cli.main(["sound", "some prompt"]) == 1
    assert capsys.readouterr() == ("", "Sign in first.\n")
    service.path.assert_not_called()
    service.close.assert_called_once_with()
