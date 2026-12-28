"""The desktop app's background server: reused while it runs, replaced when idle and out of date, ended when idle."""
from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
from unittest.mock import Mock

import pytest

from freehand import daemon


def stop(state):
    try:
        if os.name == "nt":
            daemon._call(state, "/api/shutdown", {})
        else:
            os.kill(state["pid"], 15)
    except (ProcessLookupError, TypeError, KeyError, http.client.IncompleteRead):
        pass


@pytest.mark.parametrize("truncated_shutdown", [False, True])
def test_a_background_server_is_started_reused_and_replaced_by_a_newer_build(
    tmp_path, monkeypatch, truncated_shutdown
):
    original_call = daemon._call

    def call(state, path, *args, **kwargs):
        result = original_call(state, path, *args, **kwargs)
        if path == "/api/shutdown" and truncated_shutdown:
            raise http.client.IncompleteRead(b"", 12)
        return result

    monkeypatch.setattr(daemon, "_call", call)
    monkeypatch.setenv("FREEHAND_WEB_BUILD", "build-a")
    first = daemon.ensure(tmp_path)
    state = daemon.read_state()
    try:
        assert first["reused"] is False and state["build"] == "build-a"
        from platform_files import assert_private
        assert_private(daemon.state_path())
        assert daemon.ensure(tmp_path) == {**first, "reused": True}             # the app opened again: same server
        assert daemon.ping(state)["busy"] is False
        monkeypatch.setenv("FREEHAND_WEB_BUILD", "build-b")                     # an update, while it is idle
        second = daemon.ensure(tmp_path)
        assert second["reused"] is False and second["url"] != first["url"]
        assert daemon.ping(state) is None and daemon.read_state()["build"] == "build-b"
    finally:
        stop(daemon.read_state() or {})


def test_an_out_of_date_server_that_is_working_is_kept(monkeypatch):
    state = {"url": "http://127.0.0.1:1/?token=t", "token": "t"}
    monkeypatch.setattr(daemon, "read_state", lambda: state)
    monkeypatch.setattr(daemon, "ping", lambda s: {"build": "old", "busy": True, "version": "0.1"})
    monkeypatch.setattr(daemon, "_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked to stop")))
    assert daemon.ensure(__import__("pathlib").Path(".")) == {"url": state["url"], "version": "0.1", "reused": True,
                                                              "stale": True}


def test_an_idle_background_server_ends_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_WEB_IDLE_S", "1")
    daemon.ensure(tmp_path)
    state = daemon.read_state()
    end = time.time() + 10
    # Opening the file repeatedly while waiting for its removal can itself prevent a Windows rename.
    while time.time() < end and daemon.state_path().exists():
        time.sleep(0.2)
    assert daemon.read_state() is None and daemon.ping(state) is None
    assert json.loads(json.dumps(state))["pid"]


def test_ping_treats_an_incomplete_response_as_unavailable(monkeypatch):
    def incomplete(*args, **kwargs):
        raise http.client.IncompleteRead(b"", 12)

    monkeypatch.setattr(daemon, "_call", incomplete)
    assert daemon.ping({}) is None


@pytest.mark.parametrize("address", ["http://example.invalid:8123/", "http://user@127.0.0.1:8123/",
                                     "https://127.0.0.1:8123/", "http://127.0.0.1/"])
def test_service_registration_is_loopback_only(monkeypatch, address):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid local address reached the network")

    monkeypatch.setattr(daemon.urllib.request, "build_opener", unexpected)
    assert daemon.ping({"url": address, "token": "test"}) is None


def test_local_service_does_not_use_a_proxy_or_forward_redirects(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302 if self.path == "/api/ping" else 200)
            self.send_header("Location", "/unrelated")
            self.end_headers()

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    with HTTPServer(("127.0.0.1", 0), Service) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            state = {"url": f"http://127.0.0.1:{httpd.server_port}/", "token": "test"}
            assert daemon.ping(state) is None
            assert seen == ["/api/ping"]
        finally:
            httpd.shutdown()
            thread.join()


@pytest.mark.parametrize("status", [409, 403, 500])
def test_a_refused_shutdown_never_starts_a_second_server(tmp_path, monkeypatch, status):
    state = {"url": "http://127.0.0.1:1/?token=t", "token": "t"}
    monkeypatch.setattr(daemon, "read_state", lambda: state)
    monkeypatch.setattr(daemon, "ping", lambda s: {"build": "old", "busy": False, "version": "0.1"})

    def refuse(state, path, body):
        assert path == "/api/shutdown"
        raise urllib.error.HTTPError(state["url"], status, "Refused", {}, None)

    def no_start(*args, **kwargs):
        pytest.fail("must not start a second server when the old one refused to stop")

    monkeypatch.setattr(daemon, "_call", refuse)
    monkeypatch.setattr(daemon.subprocess, "Popen", no_start)
    if status == 409:
        assert daemon.ensure(tmp_path) == {"url": state["url"], "version": "0.1", "reused": True, "stale": True}
    else:
        with pytest.raises(urllib.error.HTTPError) as error:
            daemon.ensure(tmp_path)
        assert error.value.code == status


def test_concurrent_launchers_share_a_single_service(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = list(pool.map(daemon.ensure, [tmp_path] * 3))
    try:
        assert len({reply["url"] for reply in replies}) == 1
        assert sum(reply["reused"] for reply in replies) == 2
    finally:
        daemon.stop()


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing violations")
@pytest.mark.parametrize("replaced", [False, True])
def test_state_retirement_rechecks_ownership_after_sharing_error(monkeypatch, replaced):
    from pathlib import Path
    path = daemon.state_path()
    tmp = path.with_name("retired")
    state = {"url": "http://127.0.0.1/", "token": "test", "pid": os.getpid()}
    path.write_text(json.dumps(state))
    replace, attempts = Path.replace, []

    def retry(self, target):
        attempts.append(self)
        if len(attempts) == 1:
            if replaced:
                path.write_text(json.dumps({**state, "pid": 1}))
            raise PermissionError("reader still open")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", retry)
    daemon._remove_own_state(path, tmp)
    assert not tmp.exists()
    assert path.exists() == replaced
    assert len(attempts) == (1 if replaced else 2)
    if replaced:
        assert daemon.read_state()["pid"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows process groups")
def test_service_falls_back_when_parent_job_prevents_breakaway(tmp_path, monkeypatch):
    import subprocess
    calls = []

    def launch(argv, **options):
        calls.append(options["creationflags"])
        if len(calls) == 1:
            raise PermissionError(13, "access denied", None, 5)
        assert argv[-2:] == ["--cwd", str(tmp_path.resolve())]

    monkeypatch.setattr(daemon.subprocess, "Popen", launch)
    daemon._launch(["freehand"], tmp_path, None)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    assert calls == [flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, flags]


def test_windows_startup_waits_for_readable_state_without_launching_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon, 'WINDOWS', True)
    monkeypatch.setenv('FREEHAND_WEB_BUILD', 'new')
    state = {'url': 'http://127.0.0.1/', 'build': 'new'}
    read = Mock(side_effect=[None, PermissionError(13, 'in use'), state])
    launch = Mock()
    monkeypatch.setattr(daemon, 'read_state', read)
    monkeypatch.setattr(daemon, '_launch', launch)
    monkeypatch.setattr(daemon, 'ping', lambda state: {'build': 'new'})
    assert daemon.ensure(tmp_path)['url'] == state['url']
    launch.assert_called_once()


def test_access_denied_on_initial_state_check_never_launches_a_second_server(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon, 'WINDOWS', True)
    monkeypatch.setattr(daemon, 'read_state', Mock(side_effect=PermissionError(13, 'in use')))
    launch = Mock()
    monkeypatch.setattr(daemon, '_launch', launch)
    with pytest.raises(PermissionError):
        daemon.ensure(tmp_path)
    launch.assert_not_called()


@pytest.mark.parametrize('windows', [False, True])
def test_persistent_startup_denial_is_reported_not_treated_as_missing(tmp_path, monkeypatch, windows):
    monkeypatch.setattr(daemon, 'WINDOWS', windows)
    monkeypatch.setenv('FREEHAND_WEB_BUILD', 'new')
    monkeypatch.setattr(daemon, 'START_TIMEOUT_S', 0.25)
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0, 0.2, 0.2]
    monkeypatch.setattr(daemon, 'time', clock)
    read = Mock(side_effect=[None, PermissionError(13, 'in use'), PermissionError(13, 'in use')])
    monkeypatch.setattr(daemon, 'read_state', read)
    launch = Mock()
    monkeypatch.setattr(daemon, '_launch', launch)
    with pytest.raises(PermissionError):
        daemon.ensure(tmp_path)
    assert read.call_count == (3 if windows else 2)
    launch.assert_called_once()
