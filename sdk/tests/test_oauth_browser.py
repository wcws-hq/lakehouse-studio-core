# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse login --browser` and the SDK's browser sign-in against an isolated server with authentication on. The test plays the person: it signs in with the password in its
own HTTP session (the cookie a browser would hold), opens the authorize address the command printed, answers the consent step and follows the redirect to the command's
loopback listener. Everything else is the real thing: the command as a process, the profile file, the server's endpoints."""
import json
import re
import stat
import subprocess
import sys
import threading
import tomllib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from conftest import OWNER_PASSWORD, clean_env
from lakehouse_sdk import AuthError, Client, config, oauth_browser


def person(server) -> httpx.Client:
    """A browser that is signed in as the owner."""
    http = httpx.Client(base_url=server.url, headers={"Origin": server.url}, timeout=30)
    assert http.post("/api/auth/login", json={"username": server.owner, "password": OWNER_PASSWORD}).status_code == 200
    return http


def answer(server, http: httpx.Client, address: str, decision: str = "allow") -> httpx.Response:
    """Open the authorize address, answer the consent page's request and go to the redirect it names. Returns the loopback listener's answer."""
    r = http.get(address, follow_redirects=False)
    assert r.status_code == 302, r.text
    where = urlsplit(r.headers["location"])
    assert where.path == "/authorize", r.headers["location"]
    request = parse_qs(where.query)["request"][0]
    shown = http.get(f"/api/auth/oauth/requests/{request}")
    assert shown.status_code == 200 and shown.json()["client"]["name"] == "Lakehouse CLI and SDK", shown.text
    done = http.post(f"/api/auth/oauth/requests/{request}/decision", json={"decision": decision, "csrf": shown.json()["csrf"]})
    assert done.status_code == 200, done.text
    return httpx.get(done.json()["redirect_to"], timeout=10, follow_redirects=False)


def run_login(auth_cli, server, *args, decision: str = "allow", http: httpx.Client | None = None):
    """Start `lakehouse login --browser --no-browser`, read the address it prints, answer it as the person, wait for it to end."""
    e = clean_env(LAKEHOUSE_CONFIG=str(auth_cli.config), LAKEHOUSE_URL=server.url, COLUMNS="200", NO_COLOR="1")
    proc = subprocess.Popen([sys.executable, "-m", "lakehouse_cli", "login", "--browser", "--no-browser", *args], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    lines: list[str] = []
    address = None
    for line in proc.stderr:  # type: ignore[union-attr]
        lines.append(line)
        if line.strip().startswith("http"):
            address = line.strip()
            break
    assert address, "".join(lines) + (proc.stdout.read() if proc.stdout else "")
    landing = answer(server, http or person(server), address, decision)
    out, err = proc.communicate(timeout=60)
    return proc.returncode, "".join(lines) + err, landing


def test_login_browser_saves_a_private_profile_that_refreshes_and_logs_out(auth_cli, auth_server):
    code, err, landing = run_login(auth_cli, auth_server)
    assert code == 0, err
    assert landing.status_code == 200 and "Signed in" in landing.text
    assert "Signed in to" in err and auth_server.owner in err
    assert stat.S_IMODE(auth_cli.config.stat().st_mode) == 0o600
    saved = tomllib.loads(auth_cli.config.read_text())["profiles"]["default"]
    assert saved["refresh_token"].startswith("lkr_") and saved["username"] == auth_server.owner and "session" not in saved and "token" not in saved
    first = saved["refresh_token"]
    assert re.search(r"state=[\w-]{20,}", err) and "code_challenge=" in err and "code_verifier" not in err  # the address is printed, the verifier never is

    who = json.loads(auth_cli("--json", "whoami").out)
    assert who["username"] == auth_server.owner and who["credential"] == "browser sign-in (OAuth)" and "Owner" in who["roles"]
    rotated = tomllib.loads(auth_cli.config.read_text())["profiles"]["default"]["refresh_token"]
    assert rotated != first  # the command refreshed, so the profile now holds the next token
    q = auth_cli("query", "select 7 as seven", "--format", "csv")
    assert q.out.split() == ["seven", "7"], q.err
    assert tomllib.loads(auth_cli.config.read_text())["profiles"]["default"]["refresh_token"] != rotated  # and again for the next command
    doc = auth_cli("doctor")
    assert doc.code == 0 and "PASS  authentication" in doc.out and "browser sign-in" in doc.out

    # it acts as the person but a browser sign-in cannot do what needs a password session
    denied = auth_cli("tokens", "create", "--preset", "analyst", "--expires", "1d")
    assert denied.code == 1 and "browser sign-in" in denied.err and "Run `lakehouse login`" in denied.err

    # the person sees it and can end it
    http = person(auth_server)
    grants = http.get("/api/auth/oauth/grants").json()["items"]
    assert len(grants) == 1 and grants[0]["client_id"] == "lakehouse-cli" and grants[0]["scopes"] == ["all-apis", "offline_access"] and grants[0]["refreshable"]

    # logging out ends it on the server too
    assert auth_cli("logout").code == 0
    assert "refresh_token" not in auth_cli.config.read_text()
    assert http.get("/api/auth/oauth/grants").json()["items"] == []
    assert auth_cli("whoami").code == 3


def test_a_revoked_sign_in_is_an_authentication_error(auth_cli, auth_server):
    code, err, _ = run_login(auth_cli, auth_server, "--profile", "revoked")
    assert code == 0, err
    http = person(auth_server)
    (grant,) = http.get("/api/auth/oauth/grants").json()["items"]
    assert http.delete(f"/api/auth/oauth/grants/{grant['id']}").status_code == 200
    r = auth_cli("--profile", "revoked", "whoami")
    assert r.code == 3 and "Browser sign-in failed" in r.err and "lakehouse login" in r.err
    assert auth_cli("--profile", "revoked", "logout").code == 0  # the server no longer knows the token: the profile is cleared anyway
    assert "refresh_token" not in auth_cli.config.read_text()


def test_deny_saves_nothing(auth_cli, auth_server):
    code, err, landing = run_login(auth_cli, auth_server, "--profile", "denied", decision="deny")
    assert code == 1 and "denied in the browser" in err and landing.status_code == 200 and "Not signed in" in landing.text
    assert not auth_cli.config.exists() or "denied" not in tomllib.loads(auth_cli.config.read_text()).get("profiles", {})


def test_browser_login_options_are_checked(auth_cli, auth_server):
    r = auth_cli("login", "--browser", "--token", "lks_x")
    assert r.code == 2 and "--browser signs in in the browser" in (r.out + r.err)
    r = auth_cli("login", "--no-browser")
    assert r.code == 2 and "--no-browser goes with --browser" in (r.out + r.err)


def test_sdk_login_and_client_use_the_same_sign_in(auth_server, tmp_path, monkeypatch):
    http = person(auth_server)
    result: dict = {}

    def open_it(address: str) -> bool:
        threading.Thread(target=lambda: result.update(landing=answer(auth_server, http, address)), daemon=True).start()
        return True

    tokens = oauth_browser.login(auth_server.url, open_browser=open_it, timeout=60)
    assert result["landing"].status_code == 200 and tokens.refresh_token.startswith("lkr_") and tokens.access_token.startswith("lks_user_") and tokens.expires_in == 3600
    monkeypatch.setenv("LAKEHOUSE_CONFIG", str(tmp_path / "config.toml"))
    config.save(config.ConfigFile("default", {"default": config.Profile("default", url=auth_server.url, refresh_token=tokens.refresh_token)}))
    with Client.from_config() as lh:
        me = lh.whoami()
        assert me["username"] == auth_server.owner and lh.query("select 3 as three").to_dicts() == [{"three": 3}]
    assert config.load().profiles["default"].refresh_token != tokens.refresh_token  # rotated and saved by the client
    with pytest.raises(AuthError):  # the old token was used: a second holder has it, so the server ended the sign-in
        with Client(auth_server.url, refresh_token=tokens.refresh_token) as thief:
            thief.whoami()
    with Client.from_config() as lh, pytest.raises(AuthError):
        lh.whoami()
    assert http.get("/api/auth/oauth/grants").json()["items"] == []  # the stolen-token use ended the whole sign-in


def test_the_authorize_page_refuses_what_a_program_may_not_ask(auth_server):
    base = f"{auth_server.url}/oidc/v1/authorize"
    ok = {"client_id": "lakehouse-cli", "redirect_uri": "http://127.0.0.1:9/", "response_type": "code", "state": "s", "code_challenge": "A" * 43, "code_challenge_method": "S256", "scope": "all-apis"}
    assert httpx.get(base, params=ok, follow_redirects=False).status_code == 302
    for bad in ({"redirect_uri": "https://evil.example/"}, {"redirect_uri": "http://localhost:80@evil.example/"}, {"client_id": "someone-else"}):
        r = httpx.get(base, params={**ok, **bad}, follow_redirects=False)
        assert r.status_code == 400 and "location" not in r.headers
    r = httpx.get(base, params={**ok, "code_challenge_method": "plain"}, follow_redirects=False)
    assert r.status_code == 302 and urlsplit(r.headers["location"]).netloc == "127.0.0.1:9" and "error=invalid_request" in r.headers["location"]
