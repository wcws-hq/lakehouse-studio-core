# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sign-in, API tokens and permissions against an isolated server with authentication on and a bootstrapped owner."""
import json
import stat
import tomllib

import pytest

from conftest import OWNER_PASSWORD
from lakehouse_sdk import AuthError, Client, ConnectionFailed, PermissionDenied


def test_doctor_without_credentials_fails_with_the_auth_exit_code(auth_cli):
    r = auth_cli("doctor")
    assert r.code == 3, r.out + r.err
    assert "FAIL  authentication" in r.out and "lakehouse login" in r.out
    assert "PASS  server" in r.out and "SKIP  environment" in r.out
    assert auth_cli("query", "select 1").code == 3
    assert "lakehouse login" in auth_cli("whoami").err


def test_login_with_password_saves_a_private_profile(auth_cli, auth_server):
    wrong = auth_cli("login", "--username", auth_server.owner, "--password-stdin", stdin="not the password\n")
    assert wrong.code == 3 and "Incorrect username or password" in wrong.err and not auth_cli.config.exists()
    r = auth_cli("login", "--username", auth_server.owner, "--password-stdin", stdin=OWNER_PASSWORD + "\n")
    assert r.code == 0, r.err
    assert stat.S_IMODE(auth_cli.config.stat().st_mode) == 0o600
    saved = tomllib.loads(auth_cli.config.read_text())
    profile = saved["profiles"]["default"]
    assert saved["default_profile"] == "default" and profile["username"] == auth_server.owner and profile["session_cookie"] == "lh_session"
    assert OWNER_PASSWORD not in auth_cli.config.read_text()
    who = json.loads(auth_cli("--json", "whoami").out)
    assert who["username"] == auth_server.owner and who["credential"] == "session" and "Owner" in who["roles"]
    assert auth_cli("query", "select 5 as five", "--format", "csv").out.split() == ["five", "5"]
    doc = auth_cli("doctor")
    assert doc.code == 0 and "PASS  authentication" in doc.out and f"signed in as {auth_server.owner}" in doc.out
    assert "PASS  config file" in doc.out
    auth_cli.config.chmod(0o644)
    assert "WARN  config file" in auth_cli("doctor").out


def test_token_flow_create_use_and_revoke(auth_cli, auth_server):
    assert auth_cli("login", "--username", auth_server.owner, "--password-stdin", stdin=OWNER_PASSWORD + "\n").code == 0
    created = json.loads(auth_cli("--json", "tokens", "create", "--comment", "sdk test", "--preset", "analyst", "--expires", "1d").out)
    token = created["token"]
    assert token.startswith("lks_") and created["prefix"] == token[:8]
    assert created["id"] in [t["id"] for t in json.loads(auth_cli("--json", "tokens", "list").out)]

    # a token alone (no saved profile): environment variable and `login --token`
    env = {"LAKEHOUSE_TOKEN": token}
    bare = type(auth_cli)(auth_cli.url, auth_cli.config.with_name("other.toml"))
    who = json.loads(bare("--json", "whoami", env=env).out)
    assert who["username"] == auth_server.owner and who["credential"] == "API token"
    assert bare("query", "select 1 as one", "--format", "json", env=env).code == 0
    assert bare("login", "--token", token, "--profile", "ci").code == 0
    assert tomllib.loads(bare.config.read_text())["profiles"]["ci"]["token"] == token
    assert bare.config.read_text().count("session") == 0
    assert json.loads(bare("--profile", "ci", "--json", "whoami").out)["credential"] == "API token"
    assert "PASS  authentication" in bare("--profile", "ci", "doctor").out

    # saved credentials are not sent to another address
    other_url = bare("--profile", "ci", "--url", "http://127.0.0.1:9", "whoami")
    assert other_url.code == 1 and "cannot reach" in other_url.err

    # an API token cannot mint tokens (the server insists on a browser-style session)
    denied = bare("tokens", "create", "--preset", "analyst", "--expires", "1d", env=env)
    assert denied.code == 1 and "Run `lakehouse login`" in denied.err

    assert auth_cli("tokens", "revoke", created["id"]).code == 0
    revoked = bare("whoami", env=env)
    assert revoked.code == 3 and "lakehouse login" in revoked.err
    assert bare("login", "--token", token, "--profile", "late").code == 3
    assert auth_cli("logout").code == 0 and "session" not in auth_cli.config.read_text()
    assert auth_cli("whoami").code == 3


def test_sdk_errors_and_login(auth_server):
    with Client(auth_server.url) as anonymous:
        assert anonymous.health()["status"] == "ok"
        assert anonymous.auth_status()["mode"] == "enabled"
        with pytest.raises(AuthError) as e:
            anonymous.query("select 1")
        assert e.value.status == 401
        with pytest.raises(AuthError, match="Incorrect username or password"):
            anonymous.login(auth_server.owner, "wrong")
    with Client(auth_server.url) as lh:
        lh.login(auth_server.owner, OWNER_PASSWORD)
        assert lh.session() is not None and lh.whoami()["username"] == auth_server.owner
        token = lh.token_create("sdk", lifetime_days=1, preset="analyst")
        with Client(auth_server.url, token=token["token"]) as by_token:
            assert by_token.query("select 2 as two").to_dicts() == [{"two": 2}]
            with pytest.raises(PermissionDenied, match="cannot create other tokens|scopes do not allow"):  # a scoped token may not mint tokens: the scope rule answers before the endpoint's own message
                by_token.token_create("child", lifetime_days=1, preset="analyst")
        lh.token_revoke(token["id"])
        with Client(auth_server.url, token=token["token"]) as revoked, pytest.raises(AuthError):
            revoked.whoami()
        lh.logout()
        with pytest.raises(AuthError):
            lh.whoami()
    with pytest.raises(ConnectionFailed):
        Client("http://127.0.0.1:9").health()


def test_login_without_credentials_or_terminal_is_a_usage_error(auth_cli, auth_server):
    r = auth_cli("login")
    assert r.code == 2 and "--username" in (r.out + r.err)
    r = auth_cli("login", "--username", auth_server.owner)
    assert r.code == 2 and "--password-stdin" in (r.out + r.err)
