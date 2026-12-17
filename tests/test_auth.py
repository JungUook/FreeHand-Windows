"""Sign in with ChatGPT against a fake OpenAI auth server; the browser is simulated by following the redirect."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from fakes import FakeAuth, signed_in_store
from freehand.runtime import auth


@pytest.fixture()
def fake_auth(monkeypatch):
    srv = FakeAuth()
    monkeypatch.setenv("FREEHAND_AUTH_BASE", srv.url)
    yield srv
    srv.close()


def browser(srv, *, client_id="oaiapp_test", state=None, seen=None):
    """Plays the user's browser: records the authorize URL, then lands on the redirect URI."""
    def open_browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        if seen is not None:
            seen.update(q)
        srv.nonce = q["nonce"]
        params = {"code": "code-1", "state": state or q["state"],
                  "scope": "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke"}
        if client_id:
            params["client_id"] = client_id
        try:
            urllib.request.urlopen(f"{q['redirect_uri']}?{urllib.parse.urlencode(params)}").read()
        except urllib.error.HTTPError:
            pass
    return open_browser


def test_first_sign_in_registers_and_stores_credentials_privately(fake_auth, isolated_home):
    store = auth.Store()
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, seen=seen), notify=lambda s: None)

    assert first and acct["client_id"] == "oaiapp_test" and acct["email"] == "dev@example.com"
    assert acct["plan_usage"] is True and store.has_login()
    assert seen["client_id"] == "dynamic_agent_client" and seen["agent_name_hint"] == "Freehand"
    assert seen["ext_agent_host_id"].startswith("urn:uuid:") and seen["ext_agent_host_id"] == store.host_id()
    assert seen["scope"].split() == ["openid", "profile", "email", "offline_access", "resource.invoke",
                                     "chatgpt.tokens.use.direct"]
    assert seen["resource"] == "https://api.openai.com/v1" and seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:") and seen["redirect_uri"].endswith("/auth/callback")

    form = fake_auth.forms[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "oaiapp_test"
    assert form["redirect_uri"] == seen["redirect_uri"] and form["resource"] == "https://api.openai.com/v1"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == seen["code_challenge"]

    from platform_files import assert_private
    assert_private(store.path)
    saved = json.loads(store.path.read_text())
    assert saved["active"] == "user-1" and saved["accounts"]["user-1"]["refresh_token"] == "refresh-1"


def test_wrong_state_is_ignored_and_the_real_callback_still_completes(fake_auth):
    store = auth.Store()
    real = browser(fake_auth)

    def open_browser(url):
        browser(fake_auth, state="forged")(url)     # rejected with 400, sign-in keeps waiting
        real(url)
    acct, _ = auth.login(store, port=0, open_browser=open_browser, notify=lambda s: None)
    assert acct["client_id"] == "oaiapp_test" and len(fake_auth.forms) == 1


def test_registration_without_issued_client_id_is_incomplete(fake_auth):
    with pytest.raises(auth.AuthError, match="registration incomplete"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth, client_id=None), notify=lambda s: None)
    assert not fake_auth.forms


def test_later_sign_in_reuses_the_issued_client_id(fake_auth):
    store = auth.Store()
    auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    auth.logout(store)
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, client_id=None, seen=seen),
                             notify=lambda s: None)
    assert not first and acct["client_id"] == "oaiapp_test"
    assert seen["client_id"] == "oaiapp_test" and "agent_name_hint" not in seen
    assert seen["login_hint"] == "dev@example.com" and seen["ext_agent_host_id"] == store.host_id()


def test_nonce_mismatch_is_rejected(fake_auth, monkeypatch):
    real_post = auth.post_form

    def post_form(url, fields, timeout=60):
        fake_auth.nonce = "another-sign-in"             # the ID token now answers a different sign-in
        return real_post(url, fields, timeout)
    monkeypatch.setattr(auth, "post_form", post_form)
    with pytest.raises(auth.AuthError, match="nonce"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    assert not auth.Store().active()


def test_grant_without_plan_scope_disables_plan_usage(monkeypatch):
    srv = FakeAuth(scope="openid profile email offline_access")
    monkeypatch.setenv("FREEHAND_AUTH_BASE", srv.url)
    try:
        acct, _ = auth.login(auth.Store(), port=0, open_browser=browser(srv), notify=lambda s: None)
    finally:
        srv.close()
    assert acct["plan_usage"] is False and not auth.Store().has_login()


def test_refresh_rotates_tokens_without_sending_scope(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)       # inside the refresh margin
    store = auth.Store()
    assert store.access_token() == "access-1"
    form = fake_auth.forms[0]
    assert form == {"grant_type": "refresh_token", "client_id": "oaiapp_test", "refresh_token": "refresh-0",
                    "resource": "https://api.openai.com/v1"}
    assert store.active()["refresh_token"] == "refresh-1"
    assert store.access_token() == "access-1" and len(fake_auth.forms) == 1      # still valid: no second refresh


def test_terminal_refresh_error_clears_tokens_but_keeps_the_registration(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)
    fake_auth.refresh_error = "refresh_token_reused"
    store = auth.Store()
    with pytest.raises(auth.NeedLogin):
        store.access_token()
    acct = store.active()
    assert "refresh_token" not in acct and "access_token" not in acct and acct["client_id"] == "oaiapp_test"


def test_logout_revokes_the_refresh_token(fake_auth, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    host = store.host_id()
    assert auth.logout(store) is True
    assert fake_auth.revoked == [{"token": "refresh-0", "token_type_hint": "refresh_token", "client_id": "oaiapp_test"}]
    acct = store.active()
    assert "refresh_token" not in acct and acct["client_id"] == "oaiapp_test" and store.host_id() == host


def test_list_models_shows_only_listed_plan_models_and_reads_api_key_lists(fake_auth, monkeypatch):
    assert auth.list_models("t", fake_auth.url + "/v1") == [{"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}]
    monkeypatch.setattr(auth, "get_json",
                        lambda url, token=None, timeout=5: {"data": [{"id": "gpt-x"}, {"object": "model"}]})
    assert auth.list_models("sk-test") == [{"slug": "gpt-x", "name": "gpt-x"}]


def test_a_chatgpt_sign_in_is_never_sent_to_another_address_or_over_a_named_key(monkeypatch):
    from freehand.runtime import agent as agent_mod
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setenv("FAKEKEY", "k")
    resp = {"provider": "openai-responses", "auth": "auto"}
    assert agent_mod.plan_signs(resp)                                               # OpenAI's own address
    assert agent_mod.plan_signs({**resp, "api_base": "https://api.openai.com/v1/"})
    assert not agent_mod.plan_signs({**resp, "api_base": "http://127.0.0.1:18990/v1"})   # a gateway, a local server
    assert not agent_mod.plan_signs({**resp, "api_key_env": "FAKEKEY"})                # a key of its own, named
    assert not agent_mod.plan_signs({**resp, "auth": "api_key"})
    assert agent_mod.plan_signs({**resp, "auth": "chatgpt", "api_base": "http://127.0.0.1:1/v1"})   # asked for
    assert not agent_mod.plan_signs({"provider": "anthropic", "auth": "auto"})


def test_the_home_is_private_to_its_owner_even_if_an_older_version_left_it_open(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("FREEHAND_HOME", str(fresh))
    assert auth.home() == fresh
    if os.name == "nt":
        from platform_files import grant_users, assert_private
        assert_private(fresh)
        old = tmp_path / "existing"
        old.mkdir()
        grant_users(old)
        monkeypatch.setenv("FREEHAND_HOME", str(old))
        assert auth.home() == old
        assert auth.fcntl.private_access(old) is False  # Never rewrite a pre-existing folder's ACL.
        auth.Store().save({})
        assert_private(old / "auth.json")
        return
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o700
    old = tmp_path / "old"
    old.mkdir(mode=0o755)
    old.chmod(0o755)
    monkeypatch.setenv("FREEHAND_HOME", str(old))
    auth.home()
    assert stat.S_IMODE(old.stat().st_mode) == 0o700


# ---- a token endpoint that is slow or unreachable must not hold up the rest ------------------------------------------
def rotated(access="access-1", refresh="refresh-1"):
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "token_type": "Bearer",
            "scope": "openid chatgpt.tokens.use.direct"}


@pytest.mark.parametrize("answer", ["unreachable", "rotated"])
def test_a_key_save_does_not_wait_for_a_refresh_and_survives_it(isolated_home, monkeypatch, answer):
    """The refresh holds only its own lock across the network: a key saved meanwhile is neither delayed nor lost."""
    signed_in_store(isolated_home, expires_in=10)
    monkeypatch.setattr(auth, "_refresh_failures", {}, raising=False)
    asked, release = threading.Event(), threading.Event()

    def token_endpoint(url, fields, timeout=60):
        asked.set()
        assert release.wait(30)
        if answer == "unreachable":
            raise urllib.error.URLError("timed out")
        return rotated()
    monkeypatch.setattr(auth, "post_form", token_endpoint)
    outcome = []

    def refresh():
        try:
            outcome.append(auth.Store().access_token())
        except auth.AuthError as exc:
            outcome.append(exc)
    refresher = threading.Thread(target=refresh)
    refresher.start()
    unblock = threading.Timer(8, release.set)      # a save stuck behind the refresh would otherwise wait for good
    unblock.start()
    try:
        assert asked.wait(10)
        started = time.monotonic()
        assert auth.Store().set_api_key("OPENAI_API_KEY", "fixture-key") is True
        assert time.monotonic() - started < 5
    finally:
        unblock.cancel()
        release.set()
        refresher.join(30)
    store = auth.Store()
    assert store.api_keys() == {"OPENAI_API_KEY": "fixture-key"}
    if answer == "unreachable":
        assert isinstance(outcome[0], auth.AuthError) and store.active()["refresh_token"] == "refresh-0"
    else:
        assert outcome == ["access-1"] and store.active()["refresh_token"] == "refresh-1"


def test_after_a_refresh_cannot_reach_the_server_the_ones_behind_it_fail_at_once(isolated_home, monkeypatch):
    signed_in_store(isolated_home, expires_in=10)
    monkeypatch.setattr(auth, "_refresh_failures", {}, raising=False)
    calls = []

    def unreachable(url, fields, timeout=60):
        calls.append(url)
        raise urllib.error.URLError("unreachable")
    monkeypatch.setattr(auth, "post_form", unreachable)
    for _ in range(3):
        with pytest.raises(auth.AuthError, match="URLError"):
            auth.Store().access_token()
    assert len(calls) == 1                  # each would otherwise wait out the network timeout again, one by one
    monkeypatch.setattr(auth, "REFRESH_RETRY_S", 0)
    with pytest.raises(auth.AuthError):
        auth.Store().access_token()
    assert len(calls) == 2                  # tried again once the pause is over


def test_a_refresh_answered_after_a_sign_out_does_not_sign_back_in(isolated_home, monkeypatch):
    signed_in_store(isolated_home, expires_in=10)
    store = auth.Store()

    def answered_late(url, fields, timeout=60):
        data = store.load()                 # the person signs out while the request is out
        auth._clear_tokens(data["accounts"]["user-1"])
        store.save(data)
        return rotated()
    monkeypatch.setattr(auth, "post_form", answered_late)
    with pytest.raises(auth.NeedLogin):
        store.access_token()
    assert "refresh_token" not in store.active()


def test_a_reused_refresh_token_takes_the_tokens_another_process_just_saved(isolated_home, monkeypatch):
    signed_in_store(isolated_home, expires_in=10)
    store = auth.Store()

    def raced(url, fields, timeout=60):
        data = store.load()                 # another Freehand refreshed first
        auth._apply_token_response(data["accounts"]["user-1"], rotated("access-other", "refresh-other"))
        store.save(data)
        raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"error": "refresh_token_reused"}'))
    monkeypatch.setattr(auth, "post_form", raced)
    assert store.access_token() == "access-other"
    assert store.active()["refresh_token"] == "refresh-other"
