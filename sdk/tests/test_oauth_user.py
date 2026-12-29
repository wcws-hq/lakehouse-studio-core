# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A person's browser sign-in as an SDK token source: the refresh grant and its rotation against a mock server (lazy fetch, caching, a 401 repeated once, the errors), the
refresh token kept in the saved profile under a lock (several clients refreshing at once never use one token twice), the way settings resolve it next to the other
credentials, and the loopback listener of `oauth_browser.login`. No Lakehouse Studio server needed."""
import base64
import hashlib
import json
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from lakehouse_sdk import AuthError, BrowserLoginError, Client, config, oauth, oauth_browser

REFRESH = "lkr_" + "a" * 43


class Server:
    """A mock token endpoint with the rules of the real one: a refresh token works once and returns the next; a used one ends the whole family."""

    def __init__(self, expires_in: int = 3600) -> None:
        self.live: dict[str, int] = {"lkr_start": 0}
        self.used: set[str] = set()
        self.family_ended = False
        self.fetches: list[httpx.Request] = []
        self.api: list[httpx.Request] = []
        self.access = 0
        self.revoked: set[str] = set()
        self.expires_in = expires_in
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oidc/v1/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            with self.lock:
                self.fetches.append(request)
                token = form.get("refresh_token", "")
                if form.get("grant_type") != "refresh_token" or self.family_ended or token in self.used or token not in self.live:
                    if token in self.used:
                        self.family_ended = True
                    return httpx.Response(400, json={"error": "invalid_grant", "error_description": "The refresh token is invalid, expired or already used."})
                self.used.add(token)
                del self.live[token]
                self.access += 1
                fresh = f"lkr_{self.access}"
                self.live[fresh] = self.access
                return httpx.Response(200, json={"access_token": f"lks_user_{self.access}", "refresh_token": fresh, "token_type": "Bearer", "expires_in": self.expires_in, "scope": "all-apis offline_access"})
        with self.lock:
            self.api.append(request)
        got = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not got or got in self.revoked or self.family_ended:
            return httpx.Response(401, json={"detail": "Invalid, expired or revoked API token"})
        return httpx.Response(200, json={"ok": True, "token": got})


class Store:
    def __init__(self, token: str) -> None:
        self.token, self.saved, self.fail = token, [], False
        self.guard = threading.RLock()

    def lock(self):
        return self.guard

    def load(self):
        return self.token

    def save(self, refresh_token: str) -> None:
        if self.fail:
            raise OSError("disk full")
        self.token = refresh_token
        self.saved.append(refresh_token)


def client(server: Server, token: str = "lkr_start", store: Store | None = None, **kwargs) -> Client:
    return Client("http://lakehouse.test", refresh_token=token, token_store=store, transport=httpx.MockTransport(server), **kwargs)


def test_the_access_token_comes_from_a_refresh_with_the_first_request():
    server = Server()
    with client(server, env="qa") as lh:
        assert server.fetches == []
        assert lh.user_oauth is True and lh.call("GET", "/api/auth/me")["token"] == "lks_user_1"
    (fetch,) = server.fetches
    assert fetch.method == "POST" and str(fetch.url) == "http://lakehouse.test/oidc/v1/token"  # the server's own address, not under /__env/qa
    assert "origin" not in fetch.headers and "authorization" not in fetch.headers and fetch.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(fetch.content.decode()) == {"grant_type": ["refresh_token"], "client_id": ["lakehouse-cli"], "refresh_token": ["lkr_start"]}
    assert server.api[0].url.path == "/__env/qa/api/auth/me" and server.api[0].headers["authorization"] == "Bearer lks_user_1"
    assert "lkr_" not in str(server.api[0].headers) and "lkr_" not in server.api[0].url.query.decode()


def test_the_token_is_kept_until_sixty_seconds_before_it_expires_and_the_refresh_token_rotates(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: now[0])
    server, store = Server(), Store("lkr_start")
    with client(server, store=store) as lh:
        assert [lh.call("GET", "/api/x")["token"] for _ in range(3)] == ["lks_user_1"] * 3
        now[0] += 3600 - 59
        assert lh.call("GET", "/api/x")["token"] == "lks_user_2"
        now[0] += 3600
        assert lh.call("GET", "/api/x")["token"] == "lks_user_3"
    assert [parse_qs(f.content.decode())["refresh_token"][0] for f in server.fetches] == ["lkr_start", "lkr_1", "lkr_2"]  # each refresh uses the token the last one returned
    assert store.saved == ["lkr_1", "lkr_2", "lkr_3"] and store.token == "lkr_3" and not server.family_ended


def test_a_first_access_token_is_used_without_a_refresh():
    server = Server()
    auth = oauth.UserCredentials("http://lakehouse.test", "lkr_start", access_token="lks_user_seed", expires_in=3600)
    with httpx.Client(base_url="http://lakehouse.test", transport=httpx.MockTransport(server), auth=auth) as http:
        assert http.get("/api/x").json()["token"] == "lks_user_seed"
    assert server.fetches == []


def test_a_401_refreshes_once_and_repeats_the_request():
    server = Server()
    with client(server) as lh:
        assert lh.call("GET", "/api/x")["token"] == "lks_user_1"
        server.revoked.add("lks_user_1")  # the server stopped accepting it before it expired
        assert lh.call("POST", "/api/x", json={"a": 1})["token"] == "lks_user_2"
        assert server.api[-1].content == b'{"a":1}'
        server.revoked.add("lks_user_2")
        server.revoked.add("lks_user_3")
        with pytest.raises(AuthError):  # a fresh token that is refused too: the caller sees the 401, nothing loops
            lh.call("GET", "/api/x")
    assert len(server.fetches) == 3


def test_an_ended_sign_in_is_an_error_that_says_to_sign_in_again():
    server = Server()
    with client(server, token="lkr_unknown") as lh, pytest.raises(AuthError, match=r"Browser sign-in failed \(invalid_grant\): The refresh token is invalid") as e:
        lh.call("GET", "/api/x")
    assert e.value.status == 400 and e.value.body["error"] == "invalid_grant" and server.api == [] and "lkr_unknown" not in str(e.value)


def test_a_token_used_twice_ends_the_family_for_everyone():
    server = Server()
    with client(server) as one, client(server) as two:  # two holders of one token, without a store to tell them apart
        assert one.call("GET", "/api/x")["token"] == "lks_user_1"
        with pytest.raises(AuthError):
            two.call("GET", "/api/x")
        assert server.family_ended
        with pytest.raises(AuthError):
            one.call("GET", "/api/x")  # one's access token is dead and its refresh token is, too


def test_the_store_has_the_live_token_when_another_process_rotated_it():
    server, store = Server(), Store("lkr_start")
    with client(server, store=store) as lh:
        # another process refreshed: the server rotated lkr_start to lkr_other and the store holds it
        server.live.pop("lkr_start")
        server.used.add("lkr_start")
        server.live["lkr_other"] = 9
        store.token = "lkr_other"
        assert lh.call("GET", "/api/x")["token"] == "lks_user_1"
    assert parse_qs(server.fetches[0].content.decode())["refresh_token"] == ["lkr_other"] and not server.family_ended


def test_a_token_that_could_not_be_saved_is_still_the_live_one_in_this_process(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: now[0])
    server, store = Server(), Store("lkr_start")
    with client(server, store=store) as lh:
        store.fail = True
        with pytest.raises(OSError, match="disk full"):
            lh.call("GET", "/api/x")
        store.fail = False
        now[0] += 4000  # the store still holds the token that was used: it must not be offered again
        assert lh.call("GET", "/api/x")["token"] == "lks_user_2"
    assert [parse_qs(f.content.decode())["refresh_token"][0] for f in server.fetches] == ["lkr_start", "lkr_1"] and not server.family_ended


def test_many_threads_share_one_refresh():
    server, results = Server(), []
    with client(server) as lh:
        barrier = threading.Barrier(12)

        def work() -> None:
            barrier.wait()
            results.append(lh.call("GET", "/api/x")["token"])

        threads = [threading.Thread(target=work) for _ in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert results == ["lks_user_1"] * 12 and len(server.fetches) == 1


def test_the_generated_client_shares_the_credentials():
    server = Server()
    with client(server) as lh:
        lh.api.get_httpx_client().get("/api/x")
    assert server.api[0].headers["authorization"] == "Bearer lks_user_1"


def test_client_rules():
    with pytest.raises(config.ConfigError, match="not both"):
        Client("http://lakehouse.test", token="lks_x", refresh_token=REFRESH)
    with pytest.raises(config.ConfigError, match="not both"):
        Client("http://lakehouse.test", client_id="id", client_secret="secret", refresh_token=REFRESH)
    server = Server()
    with Client("http://lakehouse.test", session="abc", refresh_token="lkr_start", transport=httpx.MockTransport(server)) as lh:
        lh.call("GET", "/api/x")
    assert "cookie" not in server.api[-1].headers  # the browser sign-in wins over a saved session


# ------------------------------------------------------------------------------------------------ the saved profile

@pytest.fixture()
def cfg_file(tmp_path, monkeypatch):
    path = tmp_path / "cfg" / "config.toml"
    monkeypatch.setenv("LAKEHOUSE_CONFIG", str(path))
    for name in ("LAKEHOUSE_URL", "LAKEHOUSE_ENV", "LAKEHOUSE_TOKEN", "LAKEHOUSE_PROFILE", "LAKEHOUSE_CLIENT_ID", "LAKEHOUSE_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    return path


def save_profile(**fields) -> None:
    config.save(config.ConfigFile("default", {"default": config.Profile("default", url="http://lakehouse.test", **fields)}))


def test_the_refresh_token_lives_in_the_private_profile(cfg_file):
    save_profile(refresh_token=REFRESH, username="ada")
    assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600 and config.permissions_ok() is True
    assert config.load().profiles["default"].refresh_token == REFRESH
    back = config.load().profiles["default"]
    back.clear_credentials()
    assert back.refresh_token is None and back.username is None


def test_settings_use_the_saved_sign_in_only_when_nothing_else_gives_a_credential(cfg_file, monkeypatch):
    save_profile(refresh_token=REFRESH)
    assert config.resolve().refresh_token == REFRESH
    monkeypatch.setenv("LAKEHOUSE_TOKEN", "lks_env")
    s = config.resolve()
    assert (s.token, s.refresh_token) == ("lks_env", None)  # a token from the environment wins
    monkeypatch.delenv("LAKEHOUSE_TOKEN")
    monkeypatch.setenv("LAKEHOUSE_CLIENT_ID", "id")
    monkeypatch.setenv("LAKEHOUSE_CLIENT_SECRET", "secret")
    s = config.resolve()
    assert (s.client_id, s.refresh_token) == ("id", None)
    monkeypatch.delenv("LAKEHOUSE_CLIENT_ID")
    monkeypatch.delenv("LAKEHOUSE_CLIENT_SECRET")
    assert config.resolve(token="lks_arg").refresh_token is None
    assert config.resolve(url="http://other.test").refresh_token is None  # saved credentials are not sent to another server


def test_from_config_keeps_the_saved_token_up_to_date_as_it_rotates(cfg_file, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: now[0])
    save_profile(refresh_token="lkr_start", username="ada")
    server = Server()
    with Client.from_config(transport=httpx.MockTransport(server)) as lh:
        assert lh.user_oauth and lh.call("GET", "/api/x")["token"] == "lks_user_1"
        assert config.load().profiles["default"].refresh_token == "lkr_1"
        now[0] += 4000
        lh.call("GET", "/api/x")
    saved = config.load().profiles["default"]
    assert saved.refresh_token == "lkr_2" and saved.username == "ada" and stat.S_IMODE(cfg_file.stat().st_mode) == 0o600
    with Client.from_config(transport=httpx.MockTransport(server)) as next_run:  # a later run starts from the saved token
        assert next_run.call("GET", "/api/x")["token"] == "lks_user_3"
    assert not server.family_ended


def test_a_removed_or_moved_profile_takes_no_token(cfg_file):
    store = config.ProfileStore("default", "http://lakehouse.test")
    assert store.load() is None
    with pytest.raises(config.ConfigError, match="removed or changed"):
        store.save("lkr_x")
    save_profile(refresh_token=REFRESH)
    assert store.load() == REFRESH
    assert config.ProfileStore("default", "http://other.test").load() is None
    with pytest.raises(config.ConfigError, match="removed or changed"):
        config.ProfileStore("default", "http://other.test").save("lkr_x")


class RealServer:
    """The same rules behind a real socket, for clients that must not share an object (threads with their own `Client` and profile handle)."""

    def __init__(self) -> None:
        self.mock = Server()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, content: bytes) -> None:
                got = outer.mock(httpx.Request(self.command, f"http://x{self.path}", headers={"Authorization": self.headers.get("Authorization", "")}, content=content))
                self.send_response(got.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(got.content)))
                self.end_headers()
                self.wfile.write(got.content)

            def do_POST(self) -> None:  # noqa: N802
                self.answer(self.rfile.read(int(self.headers["Content-Length"])))

            def do_GET(self) -> None:  # noqa: N802
                self.answer(b"")

            def log_message(self, *args) -> None:
                return

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def test_clients_sharing_a_profile_never_use_one_refresh_token_twice(cfg_file):
    real = RealServer()
    try:
        config.save(config.ConfigFile("default", {"default": config.Profile("default", url=real.url, refresh_token="lkr_start")}))
        outcomes: list[object] = []
        barrier = threading.Barrier(8)

        def work() -> None:
            try:
                with Client.from_config() as lh:  # each has its own Client, token source and profile handle, like eight processes
                    barrier.wait()
                    outcomes.append(lh.call("GET", "/api/x")["ok"])
            except Exception as e:  # noqa: BLE001
                outcomes.append(e)

        threads = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert outcomes == [True] * 8, outcomes
        assert not real.mock.family_ended and len(real.mock.fetches) == 8  # eight refreshes, each from the token the previous one returned
        assert config.load().profiles["default"].refresh_token == "lkr_8"
    finally:
        real.close()


# ------------------------------------------------------------------------------------------------ the browser sign-in

def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


class TokenEndpoint:
    def __init__(self, status: int = 200, body: dict | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.status, self.body = status, body

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body if self.body is not None else
                              {"access_token": "lks_user_a", "refresh_token": "lkr_r", "token_type": "Bearer", "expires_in": 3600, "scope": "all-apis offline_access"})


def visit(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.get(url, headers=headers, timeout=5, follow_redirects=False)


def browser(answer):
    """An `open_browser` that plays the person: `answer(authorize_query, redirect_uri)` returns what to do after the authorize address was opened."""
    def open_it(address: str) -> bool:
        query = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        threading.Thread(target=lambda: answer(query), daemon=True).start()
        return True
    return open_it


def test_login_opens_the_authorize_address_waits_for_the_loopback_and_exchanges_the_code():
    token = TokenEndpoint()
    seen: dict = {}
    done = threading.Event()

    def person(q: dict) -> None:
        seen["query"] = q
        redirect = q["redirect_uri"]
        seen["wrong_state"] = visit(f"{redirect}?code=stolen&state=nope")  # not the sign-in that is waiting: ignored
        seen["favicon"] = visit(f"{redirect}favicon.ico")
        seen["rebound_host"] = visit(f"{redirect}?code=rebound&state={q['state']}", {"Host": "evil.example"})
        seen["landing"] = visit(f"{redirect}?code=thecode&state={q['state']}")
        done.set()

    announced: list[str] = []
    tokens = oauth_browser.login("http://lakehouse.test/", open_browser=browser(person), announce=announced.append, timeout=10, transport=httpx.MockTransport(token))
    assert done.wait(5)  # the person's last request has been answered
    q = seen["query"]
    assert announced == [f"http://lakehouse.test/oidc/v1/authorize?{urlsplit(announced[0]).query}"] and q["client_id"] == "lakehouse-cli"
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["scope"] == "all-apis offline_access" and len(q["state"]) >= 32
    assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["redirect_uri"].endswith("/")
    assert seen["wrong_state"].status_code == 400 and seen["favicon"].status_code == 404 and seen["rebound_host"].status_code == 404 and seen["landing"].status_code == 200
    assert "Signed in" in seen["landing"].text and "thecode" not in seen["landing"].text and seen["landing"].headers["cache-control"] == "no-store"
    assert tokens == oauth_browser.Tokens("lks_user_a", "lkr_r", 3600.0, "all-apis offline_access")
    (exchange,) = token.requests
    form = {k: v[0] for k, v in parse_qs(exchange.content.decode()).items()}
    assert str(exchange.url) == "http://lakehouse.test/oidc/v1/token" and "origin" not in exchange.headers
    assert form == {"grant_type": "authorization_code", "client_id": "lakehouse-cli", "code": "thecode", "redirect_uri": q["redirect_uri"], "code_verifier": form["code_verifier"], "scope": "all-apis offline_access"}
    assert challenge_of(form["code_verifier"]) == q["code_challenge"] and 43 <= len(form["code_verifier"]) <= 128


def test_each_login_uses_its_own_port_state_and_verifier():
    queries = []

    def person(q: dict) -> None:
        queries.append(q)
        visit(f"{q['redirect_uri']}?code=c&state={q['state']}")

    for _ in range(2):
        oauth_browser.login("http://lakehouse.test", open_browser=browser(person), timeout=10, transport=httpx.MockTransport(TokenEndpoint()))
    a, b = queries
    assert a["state"] != b["state"] and a["code_challenge"] != b["code_challenge"]


def test_deny_and_server_errors_stop_the_login():
    def deny(q: dict) -> None:
        visit(f"{q['redirect_uri']}?error=access_denied&error_description=nope&state={q['state']}")

    with pytest.raises(BrowserLoginError, match="denied in the browser"):
        oauth_browser.login("http://lakehouse.test", open_browser=browser(deny), timeout=10, transport=httpx.MockTransport(TokenEndpoint()))

    def refused(q: dict) -> None:
        visit(f"{q['redirect_uri']}?error=invalid_scope&error_description=bad+scope&state={q['state']}")

    with pytest.raises(BrowserLoginError, match=r"invalid_scope\): bad scope"):
        oauth_browser.login("http://lakehouse.test", open_browser=browser(refused), timeout=10, transport=httpx.MockTransport(TokenEndpoint()))


def test_nothing_arriving_times_out_and_says_how_to_continue_without_a_browser():
    started = time.monotonic()
    with pytest.raises(BrowserLoginError, match=r"No answer in 1 seconds \(no browser could be opened: open the address above\)"):
        oauth_browser.login("http://lakehouse.test", open_browser=lambda address: False, timeout=1, transport=httpx.MockTransport(TokenEndpoint()))
    assert time.monotonic() - started < 5
    with pytest.raises(BrowserLoginError, match="No answer in 1 seconds. Run"):
        oauth_browser.login("http://lakehouse.test", open_browser=lambda address: True, timeout=1, transport=httpx.MockTransport(TokenEndpoint()))


def test_a_failing_browser_launcher_is_the_same_as_no_browser():
    def broken(address: str) -> bool:
        raise RuntimeError("no display")

    with pytest.raises(BrowserLoginError, match="no browser could be opened"):
        oauth_browser.login("http://lakehouse.test", open_browser=broken, timeout=1, transport=httpx.MockTransport(TokenEndpoint()))


def test_a_refused_exchange_is_an_auth_error_and_a_missing_refresh_token_is_explained():
    def person(q: dict) -> None:
        visit(f"{q['redirect_uri']}?code=c&state={q['state']}")

    bad = TokenEndpoint(400, {"error": "invalid_grant", "error_description": "The code or token is invalid, expired or already used."})
    with pytest.raises(AuthError, match=r"did not accept the sign-in \(invalid_grant\): The code or token is invalid"):
        oauth_browser.login("http://lakehouse.test", open_browser=browser(person), timeout=10, transport=httpx.MockTransport(bad))
    no_refresh = TokenEndpoint(200, {"access_token": "lks_user_a", "token_type": "Bearer", "expires_in": 3600, "scope": "all-apis"})
    with pytest.raises(BrowserLoginError, match="no refresh token"):
        oauth_browser.login("http://lakehouse.test", open_browser=browser(person), timeout=10, transport=httpx.MockTransport(no_refresh))


def test_revoke_ends_the_server_side_sign_in():
    seen = []

    def endpoint(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    oauth_browser.revoke("http://lakehouse.test", "lkr_x", transport=httpx.MockTransport(endpoint))
    (req,) = seen
    assert str(req.url) == "http://lakehouse.test/oidc/v1/revoke" and parse_qs(req.content.decode()) == {"client_id": ["lakehouse-cli"], "token": ["lkr_x"]} and "origin" not in req.headers
    with pytest.raises(AuthError):
        oauth_browser.revoke("http://lakehouse.test", "lkr_x", transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"error": "invalid_client"})))


def test_pkce_pairs_are_valid_and_fresh():
    pairs = [oauth_browser.new_pkce() for _ in range(5)]
    assert len({v for v, _ in pairs}) == 5 and all(43 <= len(v) <= 128 and challenge_of(v) == c and len(c) == 43 for v, c in pairs)
    assert json.dumps(oauth_browser.authorize_url("http://h.test/", "http://127.0.0.1:1/", "s", "c")).startswith('"http://h.test/oidc/v1/authorize?client_id=lakehouse-cli')
