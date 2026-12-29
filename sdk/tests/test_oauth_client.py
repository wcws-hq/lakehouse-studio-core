# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OAuth client credentials of a service principal: the transport against a mock server (token fetched lazily from /oidc/v1/token, cached until 60 seconds before expiry,
refreshed once on a 401, one fetch for many threads, errors) and the way settings resolve client credentials next to API tokens. No server needed."""
import base64
import threading
from urllib.parse import parse_qs

import httpx
import pytest

from lakehouse_sdk import ApiError, AuthError, Client, config, oauth

CLIENT_ID = "11111111-2222-4333-8444-555555555555"
SECRET = "dose" + "ab" * 24
BASIC = "Basic " + base64.b64encode(f"{CLIENT_ID}:{SECRET}".encode()).decode()


class Server:
    """A mock Lakehouse Studio: a token endpoint that numbers its tokens, and one API route that accepts the newest token only."""

    def __init__(self, expires_in: int = 3600, token_status: int = 200) -> None:
        self.fetches: list[httpx.Request] = []
        self.api: list[httpx.Request] = []
        self.expires_in, self.token_status, self.revoked = expires_in, token_status, set()
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oidc/v1/token":
            with self.lock:
                self.fetches.append(request)
                n = len(self.fetches)
            if self.token_status == 401:
                return httpx.Response(401, json={"error": "invalid_client", "error_description": "Client authentication failed."}, headers={"WWW-Authenticate": "Basic"})
            if self.token_status == 429:
                return httpx.Response(429, json={"error": "temporarily_unavailable", "error_description": "Too many failed attempts."}, headers={"Retry-After": "42"})
            return httpx.Response(200, json={"access_token": f"lks_oauth_{n}", "token_type": "Bearer", "expires_in": self.expires_in, "scope": "all-apis"})
        with self.lock:
            self.api.append(request)
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if token in self.revoked or not token:
            return httpx.Response(401, json={"detail": "Invalid, expired or revoked API token"})
        return httpx.Response(200, json={"ok": True, "token": token})


def client(server: Server, **kwargs) -> Client:
    return Client("http://lakehouse.test", client_id=CLIENT_ID, client_secret=SECRET, transport=httpx.MockTransport(server), **kwargs)


def test_the_token_is_fetched_with_the_first_request_from_the_servers_own_address():
    server = Server()
    with client(server, env="qa") as lh:
        assert server.fetches == []  # nothing happens at construction
        assert lh.call("GET", "/api/catalog/engines")["token"] == "lks_oauth_1"
    (fetch,) = server.fetches
    assert fetch.method == "POST" and str(fetch.url) == "http://lakehouse.test/oidc/v1/token"  # not under /__env/qa
    assert fetch.headers["authorization"] == BASIC and "origin" not in fetch.headers  # the endpoint refuses a request that carries an Origin
    assert fetch.headers["content-type"] == "application/x-www-form-urlencoded" and fetch.headers["user-agent"].startswith("lakehouse-sdk/")
    assert parse_qs(fetch.content.decode()) == {"grant_type": ["client_credentials"], "scope": ["all-apis"]}
    assert server.api[0].url.path == "/__env/qa/api/catalog/engines" and server.api[0].headers["authorization"] == "Bearer lks_oauth_1"
    assert SECRET not in str(server.api[0].headers) and SECRET not in server.api[0].url.query.decode()


def test_the_token_is_kept_until_sixty_seconds_before_it_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(oauth.time, "monotonic", lambda: now[0])
    server = Server(expires_in=3600)
    with client(server) as lh:
        assert [lh.call("GET", "/api/x")["token"] for _ in range(3)] == ["lks_oauth_1"] * 3
        now[0] += 3600 - 61
        assert lh.call("GET", "/api/x")["token"] == "lks_oauth_1"  # 61 seconds left: still used
        now[0] += 2
        assert lh.call("GET", "/api/x")["token"] == "lks_oauth_2"  # 59 seconds left: fetched again
        assert lh.call("GET", "/api/x")["token"] == "lks_oauth_2"
    assert len(server.fetches) == 2


def test_a_token_that_lasts_less_than_the_margin_is_fetched_every_time(monkeypatch):
    monkeypatch.setattr(oauth.time, "monotonic", lambda: 5.0)
    server = Server(expires_in=30)
    with client(server) as lh:
        assert [lh.call("GET", "/api/x")["token"] for _ in range(2)] == ["lks_oauth_1", "lks_oauth_2"]
    assert len(server.fetches) == 2


def test_a_401_fetches_a_new_token_and_repeats_the_request_once():
    server = Server()
    with client(server) as lh:
        assert lh.call("GET", "/api/x")["token"] == "lks_oauth_1"
        server.revoked.add("lks_oauth_1")  # the server stopped accepting the token before it expired
        assert lh.call("POST", "/api/x", json={"a": 1})["token"] == "lks_oauth_2"
        assert server.api[-1].content == b'{"a":1}' and server.api[-1].headers["authorization"] == "Bearer lks_oauth_2"
        server.revoked.add("lks_oauth_2")
        server.revoked.add("lks_oauth_3")
        with pytest.raises(AuthError):  # a fresh token that is refused too: the caller sees the 401, nothing loops
            lh.call("GET", "/api/x")
    assert len(server.fetches) == 3


class Consuming(httpx.BaseTransport):
    """Like a real transport it reads the request stream without caching it (httpx.MockTransport calls `request.read()`, which would make every body repeatable)."""

    def __init__(self, server: Server) -> None:
        self.server = server

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        for _ in request.stream:
            pass
        return self.server(request)


def test_a_body_that_cannot_be_sent_again_is_not_repeated_and_one_that_can_is():
    server = Server()
    with Client("http://lakehouse.test", client_id=CLIENT_ID, client_secret=SECRET, transport=Consuming(server)) as lh:
        lh.call("GET", "/api/x")
        server.revoked.add("lks_oauth_1")
        before = len(server.api)
        r = lh._http.post("/api/upload", content=iter([b"chunk one", b"chunk two"]))
        assert r.status_code == 401 and len(server.api) == before + 1 and len(server.fetches) == 1  # a generator is gone once sent: the 401 reaches the caller
        r = lh._http.post("/api/upload", json={"a": 1})
        assert r.status_code == 200 and r.json()["token"] == "lks_oauth_2" and len(server.fetches) == 2  # a JSON body is repeated with the new token


def test_many_threads_share_one_fetch():
    server = Server()
    results: list[str] = []
    with client(server) as lh:
        barrier = threading.Barrier(12)

        def work() -> None:
            barrier.wait()
            results.append(lh.call("GET", "/api/x")["token"])

        threads = [threading.Thread(target=work) for _ in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert results == ["lks_oauth_1"] * 12 and len(server.fetches) == 1


def test_a_refused_exchange_is_a_clear_error_and_no_request_is_sent_with_a_guess():
    server = Server(token_status=401)
    with client(server) as lh, pytest.raises(AuthError, match=r"OAuth sign-in failed \(invalid_client\): Client authentication failed\.") as e:
        lh.call("GET", "/api/x")
    assert e.value.status == 401 and e.value.body["error"] == "invalid_client" and server.api == []
    assert SECRET not in str(e.value)
    locked = Server(token_status=429)
    with client(locked) as lh, pytest.raises(ApiError) as e2:
        lh.call("GET", "/api/x")
    assert e2.value.status == 429 and e2.value.headers["retry-after"] == "42" and not isinstance(e2.value, AuthError)


def test_the_generated_client_shares_the_credentials():
    server = Server()
    with client(server) as lh:
        lh.api.get_httpx_client().get("/api/x")
    assert server.api[0].headers["authorization"] == "Bearer lks_oauth_1"


def test_client_rules():
    with pytest.raises(config.ConfigError, match="both a client id and a client secret"):
        Client("http://lakehouse.test", client_id=CLIENT_ID)
    with pytest.raises(config.ConfigError, match="both a client id and a client secret"):
        Client("http://lakehouse.test", client_secret=SECRET)
    with pytest.raises(config.ConfigError, match="not both"):
        Client("http://lakehouse.test", token="lks_x", client_id=CLIENT_ID, client_secret=SECRET)
    server = Server()
    with Client("http://lakehouse.test", token="lks_x", transport=httpx.MockTransport(server)) as lh:
        lh.call("GET", "/api/x")
    assert server.fetches == [] and server.api[0].headers["authorization"] == "Bearer lks_x"  # an API token never goes through the token endpoint
    with Client("http://lakehouse.test", session="abc", client_id=CLIENT_ID, client_secret=SECRET, transport=httpx.MockTransport(server)) as lh:
        lh.call("GET", "/api/x")
    assert "cookie" not in server.api[-1].headers  # client credentials win over a saved session


@pytest.fixture()
def cfg_file(tmp_path, monkeypatch):
    path = tmp_path / "cfg" / "config.toml"
    monkeypatch.setenv("LAKEHOUSE_CONFIG", str(path))
    for name in ("LAKEHOUSE_URL", "LAKEHOUSE_ENV", "LAKEHOUSE_TOKEN", "LAKEHOUSE_PROFILE", "LAKEHOUSE_CLIENT_ID", "LAKEHOUSE_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    return path


def test_settings_take_client_credentials_from_the_environment(cfg_file, monkeypatch):
    monkeypatch.setenv("LAKEHOUSE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("LAKEHOUSE_CLIENT_SECRET", SECRET)
    s = config.resolve()
    assert (s.token, s.client_id, s.client_secret) == (None, CLIENT_ID, SECRET)
    c = Client.from_config(transport=httpx.MockTransport(Server()))
    assert c.client_id == CLIENT_ID and c.token is None
    monkeypatch.delenv("LAKEHOUSE_CLIENT_SECRET")
    with pytest.raises(config.ConfigError, match="both a client id and a client secret"):
        config.resolve()


def test_precedence_of_token_and_client_credentials(cfg_file, monkeypatch):
    config.save(config.ConfigFile("default", {"default": config.Profile("default", url="http://a.test:8000", client_id="saved-id", client_secret="saved-secret")}))
    s = config.resolve()
    assert (s.token, s.client_id, s.client_secret) == (None, "saved-id", "saved-secret")  # the profile
    monkeypatch.setenv("LAKEHOUSE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("LAKEHOUSE_CLIENT_SECRET", SECRET)
    assert config.resolve().client_id == CLIENT_ID  # the environment beats the profile
    monkeypatch.setenv("LAKEHOUSE_TOKEN", "lks_env")
    s = config.resolve()
    assert (s.token, s.client_id, s.client_secret) == ("lks_env", None, None)  # in one source the API token wins
    s = config.resolve(client_id="arg-id", client_secret="arg-secret")
    assert (s.token, s.client_id, s.client_secret) == (None, "arg-id", "arg-secret")  # an argument beats the environment
    s = config.resolve(token="lks_arg", client_id="arg-id", client_secret="arg-secret")
    assert (s.token, s.client_id) == ("lks_arg", None)
    with pytest.raises(config.ConfigError, match="both a client id and a client secret"):
        config.resolve(client_id="only-an-id")
    monkeypatch.delenv("LAKEHOUSE_TOKEN")
    monkeypatch.delenv("LAKEHOUSE_CLIENT_ID")
    monkeypatch.delenv("LAKEHOUSE_CLIENT_SECRET")
    other = config.resolve(url="http://b.test:8000")
    assert other.client_id is None and other.client_secret is None  # saved client credentials are not sent to another server


def test_profile_round_trip_keeps_client_credentials_private(cfg_file):
    config.save(config.ConfigFile("ci", {"ci": config.Profile("ci", url="https://lh.example.com", client_id=CLIENT_ID, client_secret=SECRET)}))
    assert config.permissions_ok() is True
    back = config.load().profiles["ci"]
    assert (back.client_id, back.client_secret) == (CLIENT_ID, SECRET)
    back.clear_credentials()
    assert back.client_id is None and back.client_secret is None
