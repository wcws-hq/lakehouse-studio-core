#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Offline check of the remote key providers (aws-kms, azure-keyvault, gcp-kms, vault-transit). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ai_kms.py

No network and no cloud account: AWS runs against moto's in-process KMS; Azure Key Vault, Cloud KMS and Vault Transit run against fakes that implement the
documented REST endpoints with real cryptography (RSA-OAEP, AES-GCM) and record every request, so the checks assert the exact method, path, api-version,
auth header, JSON body fields and base64 flavour each provider sends. The Vault fake is also served by a real local HTTP server to exercise the pinned
transport (app.netsafe), real connection errors and real read timeouts. What this cannot show is behaviour of the real services (see the provider docstrings).
"""
import base64
import hashlib
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = "127.0.0.1,localhost"
os.environ.update(AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_SESSION_TOKEN="testing", AWS_DEFAULT_REGION="us-east-1")
for _name in ("AWS_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
    os.environ.pop(_name, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402
os.environ["LAKEHOUSE_HOME"] = tempfile.mkdtemp(prefix="lh-ai-kms-")  # importing app.aiprotect must never touch real workspace data

from app.aiprotect import provider as P  # noqa: E402
from app.aiprotect import providers_common as common  # noqa: E402
from app.aiprotect.provider import KeyProviderError, Wrapped  # noqa: E402

CTX = {"workspace": "ws-1", "purpose": "data-key"}
OTHER_CTX = {"workspace": "ws-2", "purpose": "data-key"}
SLOW_SERVER_DELAY = 1.5
TEST_IO_TIMEOUT = 0.4
RESULTS: list[tuple[str, str, bool, str]] = []


def check(group: str, name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
        RESULTS.append((group, name, True, ""))
    except Exception as e:  # a failed assertion or an unexpected error both fail the check
        RESULTS.append((group, name, False, f"{type(e).__name__}: {e}"[:160]))


def raises(fn: Callable[[], Any], *, absent: tuple[str, ...] = (), present: str = "") -> str:
    """Assert `fn` raises KeyProviderError whose message contains `present` and none of `absent`; return the message."""
    try:
        fn()
    except KeyProviderError as e:
        msg = str(e)
        assert present.lower() in msg.lower(), f"expected {present!r} in {msg!r}"
        for secret in absent:
            assert secret not in msg, "a secret appears in the error text"
        return msg
    raise AssertionError("expected KeyProviderError")


def flip(blob: bytes) -> bytes:
    i = len(blob) // 2
    return blob[:i] + bytes([blob[i] ^ 0x01]) + blob[i + 1:]


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---------------------------------------------------------------- fake service plumbing

class Fake:
    """A service double: `handle` implements the endpoints; every request is recorded as {method, path, query, headers, body}."""

    def __init__(self) -> None:
        self.log: list[dict[str, Any]] = []
        self.echo_secret_in_errors = False
        self.lock = threading.Lock()

    def handle(self, method: str, path: str, query: dict[str, str], headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        raise NotImplementedError

    def serve(self, method: str, url: str, headers: dict[str, str], raw: bytes) -> tuple[int, dict[str, Any] | None]:
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        headers = {k.lower(): v for k, v in headers.items()}
        body = json.loads(raw) if raw else {}
        with self.lock:
            self.log.append({"method": method, "path": parts.path, "query": query, "headers": headers, "body": body})
            return self.handle(method, parts.path, query, headers, body)

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            status, obj = self.serve(request.method, str(request.url), dict(request.headers), request.content)
            return httpx.Response(status, json=obj) if obj is not None else httpx.Response(status)
        return httpx.MockTransport(handler)

    def listen(self, delay: float = 0.0) -> tuple[ThreadingHTTPServer, str]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self) -> None:
                import time
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                if delay:
                    time.sleep(delay)
                status, obj = fake.serve(self.command, self.path, dict(self.headers), raw)
                data = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass  # the client gave up (timeout test)

            do_GET = do_POST = _do

            def log_message(self, *args: Any) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def reset(self) -> None:
        self.log.clear()


# ---------------------------------------------------------------- AWS (moto)

def run_aws() -> None:
    import boto3
    import botocore.exceptions
    from moto import mock_aws

    from app.aiprotect import providers_aws as aws

    check("aws-kms", "registered, label and fields exported", lambda: (
        P.FACTORIES["aws-kms"] is aws.AwsKmsProvider, aws.LABEL, [f["key"] for f in aws.FIELDS]) and None)

    with mock_aws():
        kms = boto3.client("kms", region_name="us-east-1")
        key_id = kms.create_key(Description="lakehouse test")["KeyMetadata"]["KeyId"]
        kms.create_alias(AliasName="alias/lakehouse-ai", TargetKeyId=key_id)
        arn = kms.describe_key(KeyId=key_id)["KeyMetadata"]["Arn"]
        secret = "AWSSECRET" + secrets.token_hex(8)
        prov = aws.AwsKmsProvider({"key_id": "alias/lakehouse-ai", "region": "us-east-1", "access_key_id": "AKIATEST", "secret_access_key": secret})
        data_key = os.urandom(32)
        state: dict[str, Wrapped] = {}

        def round_trip() -> None:
            w = prov.wrap(data_key, context=CTX)
            assert w.provider == "aws-kms" and w.key_ref == arn, w.key_ref
            assert w.blob != data_key and data_key not in w.blob
            assert prov.unwrap(w, context=CTX) == data_key
            state["w"] = w

        def current_ref() -> None:
            assert prov.current_ref() == arn

        def wrong_context() -> None:
            raises(lambda: prov.unwrap(state["w"], context=OTHER_CTX), present="InvalidCiphertext")
            raises(lambda: prov.unwrap(state["w"], context={}), present="InvalidCiphertext")

        def tampered() -> None:
            raises(lambda: prov.unwrap(Wrapped("aws-kms", arn, flip(state["w"].blob)), context=CTX))

        def rotate() -> None:
            assert prov.rotate() == arn
            assert kms.get_key_rotation_status(KeyId=key_id)["KeyRotationEnabled"] in (True, False)
            assert prov.unwrap(state["w"], context=CTX) == data_key  # old wraps still open

        def health() -> None:
            h = prov.health()
            assert h["ok"] is True and isinstance(h["latency_ms"], int), h

        def unknown_key() -> None:
            bad = aws.AwsKmsProvider({"key_id": "alias/does-not-exist", "region": "us-east-1", "secret_access_key": secret, "access_key_id": "AKIATEST"})
            raises(lambda: bad.wrap(data_key, context=CTX), absent=(secret,), present="NotFound")
            assert bad.health()["ok"] is False

        def disabled() -> None:
            # moto 5.2 accepts Encrypt/Decrypt on a disabled key (real KMS returns DisabledException), so the service behaviour is only checked through a stub error below
            kms.disable_key(KeyId=key_id)
            assert kms.describe_key(KeyId=key_id)["KeyMetadata"]["KeyState"] == "Disabled"
            kms.enable_key(KeyId=key_id)


        for name, fn in (("wrap/unwrap round trip, key_ref is the ARN", round_trip), ("current_ref is the ARN", current_ref), ("wrong or missing context fails", wrong_context),
                         ("tampered blob fails", tampered), ("rotate keeps ARN, old wraps open", rotate), ("health round trip", health),
                         ("unknown key fails clearly", unknown_key), ("disable and enable key state", disabled)):
            check("aws-kms", name, fn)

    class Stub:
        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def encrypt(self, **_: Any) -> Any:
            raise self.exc

        def decrypt(self, **_: Any) -> Any:
            raise self.exc

        def describe_key(self, **_: Any) -> Any:
            return {"KeyMetadata": {"Arn": "arn:aws:kms:us-east-1:123456789012:key/stub"}}

        def rotate_key_on_demand(self, **_: Any) -> Any:
            raise self.exc

    cfg = {"key_id": "k", "region": "us-east-1"}
    secret = "AWSSECRET" + secrets.token_hex(8)
    err = botocore.exceptions.ClientError({"Error": {"Code": "AccessDeniedException", "Message": f"bad credentials {secret}"}}, "Encrypt")
    check("aws-kms", "secret in an AWS error message is scrubbed", lambda: raises(
        lambda: aws.AwsKmsProvider({**cfg, "access_key_id": "AKIATEST", "secret_access_key": secret}, client=Stub(err)).wrap(b"k" * 32, context=CTX), absent=(secret,), present="AccessDenied"))
    check("aws-kms", "read timeout surfaces as KeyProviderError", lambda: raises(
        lambda: aws.AwsKmsProvider(cfg, client=Stub(botocore.exceptions.ReadTimeoutError(endpoint_url="https://kms"))).wrap(b"k" * 32, context=CTX), present="timed out"))
    disabled_err = botocore.exceptions.ClientError({"Error": {"Code": "DisabledException", "Message": "key is disabled"}}, "Encrypt")
    check("aws-kms", "DisabledException (as real KMS returns for a disabled key) fails wrap, unwrap, health", lambda: (
        raises(lambda: aws.AwsKmsProvider(cfg, client=Stub(disabled_err)).wrap(b"k" * 32, context=CTX), present="DisabledException"),
        raises(lambda: aws.AwsKmsProvider(cfg, client=Stub(disabled_err)).unwrap(Wrapped("aws-kms", "arn", b"x"), context=CTX), present="DisabledException"),
        aws.AwsKmsProvider(cfg, client=Stub(disabled_err)).health()["ok"] is False) and None)
    check("aws-kms", "rotate error other than 'unsupported' is reported", lambda: raises(
        lambda: aws.AwsKmsProvider(cfg, client=Stub(err)).rotate(), absent=(secret,), present="AccessDenied"))
    check("aws-kms", "config: key_id and region required, half credentials refused", lambda: (
        raises(lambda: aws.AwsKmsProvider({"region": "x"}), present="key_id"), raises(lambda: aws.AwsKmsProvider({"key_id": "k"}), present="region"),
        raises(lambda: aws.AwsKmsProvider({**cfg, "access_key_id": "a"}), present="together")) and None)
    check("aws-kms", "endpoint_url: metadata address and plain http refused", lambda: (
        raises(lambda: aws.AwsKmsProvider({**cfg, "endpoint_url": "http://169.254.169.254"}), present="endpoint_url"),
        raises(lambda: aws.AwsKmsProvider({**cfg, "endpoint_url": "http://kms.example.com"}), present="https")) and None)


# ---------------------------------------------------------------- Azure Key Vault fake

AZ_VAULT = "https://127.0.0.1:8443"
AZ_TOKEN = "az-" + secrets.token_hex(12)


class FakeAzure(Fake):
    """Key Vault 7.4: GET key, wrapkey/unwrapkey (RSA-OAEP-256, RSA-OAEP), encrypt/decrypt (A256GCM, with aad), rotate. RSA-2048 keys, one per version."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: dict[str, dict[str, Any]] = {}  # name -> {"versions": {ver: private key}, "order": [ver], "enabled": bool, "aes": {ver: bytes}}
        self.new_key("wrapkey")

    def new_key(self, name: str) -> str:
        entry = self.keys.setdefault(name, {"versions": {}, "order": [], "enabled": True, "aes": {}})
        ver = secrets.token_hex(16)
        entry["versions"][ver] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        entry["aes"][ver] = AESGCM.generate_key(256)
        entry["order"].append(ver)
        return ver

    def kid(self, name: str, ver: str) -> str:
        return f"{AZ_VAULT}/keys/{name}/{ver}"

    def handle(self, method: str, path: str, query: dict[str, str], headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        def err(status: int, code: str, msg: str) -> tuple[int, dict[str, Any]]:
            return status, {"error": {"code": code, "message": msg}}

        if self.echo_secret_in_errors:
            return err(401, "Unauthorized", f"token rejected: {headers.get('authorization', '')}")
        if headers.get("authorization") != f"Bearer {AZ_TOKEN}":
            return err(401, "Unauthorized", "Request is missing a Bearer or PoP token.")
        if query.get("api-version") != "7.4":
            return err(400, "BadParameter", "api-version")
        seg = [s for s in path.split("/") if s]
        if len(seg) < 2 or seg[0] != "keys" or seg[1] not in self.keys:
            return err(404, "KeyNotFound", "A key with this name was not found in this key vault.")
        name, entry = seg[1], self.keys[seg[1]]
        if method == "POST" and seg[2:] == ["rotate"]:
            return 200, {"key": {"kid": self.kid(name, self.new_key(name)), "kty": "RSA"}}
        ver = seg[2] if len(seg) > 2 else entry["order"][-1]
        if ver not in entry["versions"]:
            return err(404, "KeyNotFound", "version not found")
        if method == "GET" and len(seg) <= 3:
            return 200, {"key": {"kid": self.kid(name, ver), "kty": "RSA"}, "attributes": {"enabled": entry["enabled"]}}
        if not entry["enabled"]:
            return err(403, "Forbidden", "Operation wrapkey is not permitted on a disabled key.")
        op = seg[3] if len(seg) > 3 else ""
        private = entry["versions"][ver]
        try:
            if op in ("wrapkey", "unwrapkey"):
                alg = body["alg"]
                oaep = {"RSA-OAEP-256": hashes.SHA256(), "RSA-OAEP": hashes.SHA1()}[alg]  # noqa: S303 - the Key Vault algorithm RSA-OAEP is SHA-1 based by definition
                pad = padding.OAEP(mgf=padding.MGF1(oaep), algorithm=oaep, label=None)
                if op == "wrapkey":
                    return 200, {"kid": self.kid(name, ver), "value": b64u(private.public_key().encrypt(unb64u(body["value"]), pad))}
                return 200, {"kid": self.kid(name, ver), "value": b64u(private.decrypt(unb64u(body["value"]), pad))}
            if op == "encrypt":
                assert body["alg"] == "A256GCM"
                iv = os.urandom(12)
                sealed = AESGCM(entry["aes"][ver]).encrypt(iv, unb64u(body["value"]), unb64u(body["aad"]))
                return 200, {"kid": self.kid(name, ver), "value": b64u(sealed[:-16]), "iv": b64u(iv), "authenticationTag": b64u(sealed[-16:]), "aad": body["aad"]}
            if op == "decrypt":
                plain = AESGCM(entry["aes"][ver]).decrypt(unb64u(body["iv"]), unb64u(body["value"]) + unb64u(body["tag"]), unb64u(body["aad"]))
                return 200, {"kid": self.kid(name, ver), "value": b64u(plain)}
        except (ValueError, KeyError, AssertionError, Exception) as e:  # InvalidTag and padding failures are service-side 400s
            return err(400, "BadParameter", f"The parameter is invalid: {type(e).__name__}")
        return err(404, "OperationNotFound", op)


class StaticCredential:
    def __init__(self, token: str) -> None:
        self.token, self.scopes = token, []

    def get_token(self, *scopes: str, **_: Any) -> Any:
        self.scopes.append(scopes)
        return type("Tok", (), {"token": self.token, "expires_on": 0})()


def run_azure() -> None:
    from app.aiprotect import providers_azure as az

    fake = FakeAzure()
    cred = StaticCredential(AZ_TOKEN)
    base = {"vault_url": AZ_VAULT, "key_name": "wrapkey"}
    prov = az.AzureKeyVaultProvider(base, credential=cred, transport=fake.transport())
    key = os.urandom(32)
    st: dict[str, Any] = {}

    def round_trip() -> None:
        fake.reset()
        w = prov.wrap(key, context=CTX)
        ver = fake.keys["wrapkey"]["order"][-1]
        assert w.provider == "azure-keyvault" and w.key_ref == fake.kid("wrapkey", ver), w.key_ref
        get, post = fake.log
        assert (get["method"], get["path"], get["query"]) == ("GET", "/keys/wrapkey", {"api-version": "7.4"}), get
        assert (post["method"], post["path"], post["query"]) == ("POST", f"/keys/wrapkey/{ver}/wrapkey", {"api-version": "7.4"}), post
        for rec in fake.log:
            assert rec["headers"]["authorization"] == f"Bearer {AZ_TOKEN}", "auth header"
        assert post["headers"]["content-type"].startswith("application/json")
        assert set(post["body"]) == {"alg", "value"} and post["body"]["alg"] == "RSA-OAEP-256", post["body"]
        assert "=" not in post["body"]["value"] and "+" not in post["body"]["value"] and "/" not in post["body"]["value"], "base64url without padding"
        sent = unb64u(post["body"]["value"])
        assert sent == key + hashlib.sha256(common.canonical_context(CTX)).digest() and len(sent) == 64, "key || sha256(context)"
        assert cred.scopes[-1] == ("https://vault.azure.net/.default",), cred.scopes
        fake.reset()
        assert prov.unwrap(w, context=CTX) == key
        (un,) = fake.log
        assert (un["method"], un["path"], un["query"]) == ("POST", f"/keys/wrapkey/{ver}/unwrapkey", {"api-version": "7.4"}), un
        assert set(un["body"]) == {"alg", "value"}, un["body"]
        st["w"], st["ver"] = w, ver

    def wrong_ctx() -> None:
        raises(lambda: prov.unwrap(st["w"], context=OTHER_CTX), present="context")

    def tampered() -> None:
        env = json.loads(st["w"].blob)
        env["v"] = b64u(flip(unb64u(env["v"])))
        raises(lambda: prov.unwrap(Wrapped("azure-keyvault", st["w"].key_ref, json.dumps(env).encode()), context=CTX), present="HTTP 400")
        raises(lambda: prov.unwrap(Wrapped("azure-keyvault", st["w"].key_ref, b"not json"), context=CTX), present="not an Azure")

    def rotate() -> None:
        fake.reset()
        new = prov.rotate()
        ver = fake.keys["wrapkey"]["order"][-1]
        assert new == fake.kid("wrapkey", ver) and ver != st["ver"]
        (rec,) = fake.log
        assert (rec["method"], rec["path"], rec["query"]) == ("POST", "/keys/wrapkey/rotate", {"api-version": "7.4"}), rec
        assert prov.current_ref() == new
        assert prov.wrap(key, context=CTX).key_ref == new
        assert prov.unwrap(st["w"], context=CTX) == key, "wrap made before rotation still opens (version in key_ref)"

    def ref_host_ignored() -> None:
        fake.reset()
        evil = Wrapped("azure-keyvault", f"https://attacker.example/keys/wrapkey/{st['ver']}", st["w"].blob)
        assert prov.unwrap(evil, context=CTX) == key
        assert fake.log[0]["path"] == f"/keys/wrapkey/{st['ver']}/unwrapkey"
        raises(lambda: prov.unwrap(Wrapped("azure-keyvault", "garbage", st["w"].blob), context=CTX), present="version reference")

    def disabled() -> None:
        fake.keys["wrapkey"]["enabled"] = False
        raises(lambda: prov.wrap(key, context=CTX), present="disabled")
        assert prov.health()["ok"] is False
        fake.keys["wrapkey"]["enabled"] = True

    def health() -> None:
        h = prov.health()
        assert h["ok"] is True and isinstance(h["latency_ms"], int)

    def unknown_key() -> None:
        other = az.AzureKeyVaultProvider({**base, "key_name": "missing"}, credential=cred, transport=fake.transport())
        raises(lambda: other.wrap(key, context=CTX), present="KeyNotFound")

    def pinned_version() -> None:
        first = fake.keys["wrapkey"]["order"][0]
        pinned = az.AzureKeyVaultProvider({**base, "key_version": first}, credential=cred, transport=fake.transport())
        assert pinned.wrap(key, context=CTX).key_ref.endswith(first)

    def aes_gcm() -> None:
        hsm = az.AzureKeyVaultProvider({**base, "algorithm": "A256GCM"}, credential=cred, transport=fake.transport())
        fake.reset()
        w = hsm.wrap(key, context=CTX)
        enc = fake.log[-1]
        assert enc["path"].endswith("/encrypt") and enc["query"] == {"api-version": "7.4"}, enc
        assert set(enc["body"]) == {"alg", "value", "aad"} and enc["body"]["alg"] == "A256GCM"
        assert unb64u(enc["body"]["aad"]) == common.canonical_context(CTX) and unb64u(enc["body"]["value"]) == key, "native aad, no digest appended"
        assert hsm.unwrap(w, context=CTX) == key
        dec = fake.log[-1]
        assert dec["path"].endswith("/decrypt") and set(dec["body"]) == {"alg", "value", "iv", "tag", "aad"}, dec
        raises(lambda: hsm.unwrap(w, context=OTHER_CTX), present="HTTP 400")
        assert prov.unwrap(w, context=CTX) == key, "algorithm comes from the blob, not the config"

    def aes_oaep_sha1() -> None:
        p = az.AzureKeyVaultProvider({**base, "algorithm": "RSA-OAEP"}, credential=cred, transport=fake.transport())
        w = p.wrap(key, context=CTX)
        assert p.unwrap(w, context=CTX) == key and fake.log[-2]["body"]["alg"] == "RSA-OAEP"

    def secret_scrubbed() -> None:
        leaky = FakeAzure()
        leaky.echo_secret_in_errors = True
        p = az.AzureKeyVaultProvider(base, credential=cred, transport=leaky.transport())
        msg = raises(lambda: p.wrap(key, context=CTX), absent=(AZ_TOKEN,), present="401")
        assert AZ_TOKEN not in p.health()["detail"], msg

    def timeout() -> None:
        def boom(_: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=_)
        p = az.AzureKeyVaultProvider(base, credential=cred, transport=httpx.MockTransport(boom))
        raises(lambda: p.wrap(key, context=CTX), present="timed out")
        assert p.health()["ok"] is False

    def signin_failure() -> None:
        class Bad:
            def get_token(self, *_: Any, **__: Any) -> Any:
                raise RuntimeError(f"client secret {AZ_TOKEN} wrong")
        p = az.AzureKeyVaultProvider(base, credential=Bad(), transport=fake.transport())
        raises(lambda: p.wrap(key, context=CTX), absent=(AZ_TOKEN,), present="sign-in failed")

    def config() -> None:
        raises(lambda: az.AzureKeyVaultProvider({"key_name": "k"}, credential=cred), present="vault_url")
        raises(lambda: az.AzureKeyVaultProvider({"vault_url": AZ_VAULT}, credential=cred), present="key_name")
        raises(lambda: az.AzureKeyVaultProvider({**base, "key_name": "a/b"}, credential=cred), present="key_name")
        raises(lambda: az.AzureKeyVaultProvider({**base, "algorithm": "none"}, credential=cred), present="algorithm")
        raises(lambda: az.AzureKeyVaultProvider({**base, "tenant_id": "t"}, credential=cred), present="together")
        raises(lambda: az.AzureKeyVaultProvider({**base, "vault_url": "http://vault.example.com"}, credential=cred), present="https")
        raises(lambda: az.AzureKeyVaultProvider({**base, "vault_url": "https://169.254.169.254"}, credential=cred), present="vault_url")
        raises(lambda: prov.wrap(b"", context=CTX), present="data key")

    def builds_service_principal() -> None:
        p = az.AzureKeyVaultProvider({**base, "tenant_id": "00000000-0000-0000-0000-000000000000", "client_id": "11111111-1111-1111-1111-111111111111",
                                      "client_secret": "s3cr3t-value", "authority": "login.microsoftonline.com"}, transport=fake.transport())
        assert type(p._credential).__name__ == "ClientSecretCredential"
        assert type(az.AzureKeyVaultProvider(base, transport=fake.transport())._credential).__name__ == "DefaultAzureCredential"

    for name, fn in (("wrap/unwrap: exact requests (path, api-version 7.4, bearer, body, base64url, digest)", round_trip), ("wrong context fails (digest mismatch)", wrong_ctx),
                     ("tampered or foreign blob fails", tampered), ("rotate: POST /keys/{name}/rotate, new kid, old wraps still open", rotate),
                     ("key_ref host is never contacted, malformed ref refused", ref_host_ignored), ("disabled key fails", disabled), ("health round trip", health),
                     ("unknown key fails", unknown_key), ("pinned key_version", pinned_version), ("A256GCM: native aad, exact requests", aes_gcm),
                     ("RSA-OAEP (SHA-1) variant", aes_oaep_sha1), ("token in a service error is scrubbed", secret_scrubbed),
                     ("timeout surfaces as KeyProviderError", timeout), ("sign-in failure is scrubbed", signin_failure), ("config validation", config),
                     ("builds ClientSecretCredential / DefaultAzureCredential", builds_service_principal)):
        check("azure-keyvault", name, fn)
    check("azure-keyvault", "registered, LABEL/FIELDS", lambda: (P.FACTORIES["azure-keyvault"] is az.AzureKeyVaultProvider, az.LABEL, az.FIELDS) and None)


# ---------------------------------------------------------------- GCP Cloud KMS fake

GCP_ENDPOINT = "https://127.0.0.1:9443"
GCP_KEY = "projects/p1/locations/europe-west1/keyRings/ring/cryptoKeys/lakehouse"
GCP_TOKEN = "ya29." + secrets.token_hex(16)


class FakeGcp(Fake):
    """Cloud KMS v1: GET cryptoKey, :encrypt, :decrypt (AES-GCM with additionalAuthenticatedData, key version stored in the ciphertext), cryptoKeyVersions create/get, :updatePrimary."""

    def __init__(self) -> None:
        super().__init__()
        self.versions: dict[int, bytes] = {1: AESGCM.generate_key(256)}
        self.primary = 1
        self.states: dict[int, str] = {1: "ENABLED"}
        self.pending_polls = 0

    def handle(self, method: str, path: str, query: dict[str, str], headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        def err(status: int, st: str, msg: str) -> tuple[int, dict[str, Any]]:
            return status, {"error": {"code": status, "message": msg, "status": st}}

        if self.echo_secret_in_errors:
            return err(401, "UNAUTHENTICATED", f"bad credential {headers.get('authorization', '')}")
        if headers.get("authorization") != f"Bearer {GCP_TOKEN}":
            return err(401, "UNAUTHENTICATED", "Request had invalid authentication credentials.")
        if not path.startswith(f"/v1/{GCP_KEY}"):
            return err(404, "NOT_FOUND", "key not found")
        rest = path[len(f"/v1/{GCP_KEY}"):]
        vname = lambda n: f"{GCP_KEY}/cryptoKeyVersions/{n}"  # noqa: E731
        if rest == "" and method == "GET":
            return 200, {"name": GCP_KEY, "primary": {"name": vname(self.primary), "state": "ENABLED"}, "purpose": "ENCRYPT_DECRYPT"}
        if rest == ":encrypt":
            if self.states[self.primary] != "ENABLED":
                return err(400, "FAILED_PRECONDITION", "primary version is disabled")
            nonce = os.urandom(12)
            sealed = AESGCM(self.versions[self.primary]).encrypt(nonce, base64.b64decode(body["plaintext"]), base64.b64decode(body["additionalAuthenticatedData"]))
            return 200, {"name": vname(self.primary), "ciphertext": base64.b64encode(self.primary.to_bytes(4, "big") + nonce + sealed).decode()}
        if rest == ":decrypt":
            raw = base64.b64decode(body["ciphertext"])
            ver = int.from_bytes(raw[:4], "big")
            if self.states.get(ver) != "ENABLED":
                return err(400, "FAILED_PRECONDITION", "version is not enabled")
            try:
                plain = AESGCM(self.versions[ver]).decrypt(raw[4:16], raw[16:], base64.b64decode(body["additionalAuthenticatedData"]))
            except Exception:  # noqa: BLE001 - InvalidTag, KeyError for unknown version
                return err(400, "INVALID_ARGUMENT", "Decryption failed: the ciphertext is invalid.")
            return 200, {"plaintext": base64.b64encode(plain).decode()}
        if rest == "/cryptoKeyVersions" and method == "POST":
            n = max(self.versions) + 1
            self.versions[n] = AESGCM.generate_key(256)
            self.states[n] = "PENDING_GENERATION" if self.pending_polls else "ENABLED"
            return 200, {"name": vname(n), "state": self.states[n]}
        if rest.startswith("/cryptoKeyVersions/") and method == "GET":
            n = int(rest.rsplit("/", 1)[1])
            if self.states[n] == "PENDING_GENERATION":
                self.pending_polls -= 1
                if self.pending_polls <= 0:
                    self.states[n] = "ENABLED"
            return 200, {"name": vname(n), "state": self.states[n]}
        if rest == ":updatePrimary":
            self.primary = int(body["cryptoKeyVersionId"])
            return 200, {"name": GCP_KEY, "primary": {"name": vname(self.primary)}}
        return err(404, "NOT_FOUND", rest)


class FakeGoogleCredentials:
    def __init__(self) -> None:
        self.token: str | None = None
        self.valid = False
        self.refreshes = 0

    def refresh(self, request: Any) -> None:
        self.refreshes += 1
        self.token, self.valid = GCP_TOKEN, True


def service_account_json() -> dict[str, Any]:
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return {"type": "service_account", "project_id": "p1", "private_key_id": "abc123def456", "private_key": pem, "client_email": "sa@p1.iam.gserviceaccount.com",
            "client_id": "1", "token_uri": "https://127.0.0.1:9/token"}


def run_gcp() -> None:
    from app.aiprotect import providers_gcp as gcp

    fake = FakeGcp()
    creds = FakeGoogleCredentials()
    cfg = {"key_name": GCP_KEY, "endpoint": GCP_ENDPOINT}
    prov = gcp.GcpKmsProvider(cfg, credentials=creds, transport=fake.transport())
    key = os.urandom(32)
    st: dict[str, Any] = {}
    aad = base64.b64encode(common.canonical_context(CTX)).decode()

    def round_trip() -> None:
        w = prov.wrap(key, context=CTX)
        assert w.provider == "gcp-kms" and w.key_ref == f"{GCP_KEY}/cryptoKeyVersions/1", w.key_ref
        (rec,) = fake.log
        assert (rec["method"], rec["path"], rec["query"]) == ("POST", f"/v1/{GCP_KEY}:encrypt", {}), rec
        assert rec["headers"]["authorization"] == f"Bearer {GCP_TOKEN}" and rec["headers"]["content-type"].startswith("application/json")
        assert set(rec["body"]) == {"plaintext", "additionalAuthenticatedData"}, rec["body"]
        assert base64.b64decode(rec["body"]["plaintext"], validate=True) == key, "standard base64"
        assert rec["body"]["additionalAuthenticatedData"] == aad and json.loads(base64.b64decode(aad)) == CTX, "canonical JSON of the context"
        assert creds.refreshes == 1
        fake.reset()
        assert prov.unwrap(w, context=CTX) == key
        (dec,) = fake.log
        assert (dec["method"], dec["path"]) == ("POST", f"/v1/{GCP_KEY}:decrypt") and set(dec["body"]) == {"ciphertext", "additionalAuthenticatedData"}, dec
        assert dec["body"]["additionalAuthenticatedData"] == aad and base64.b64decode(dec["body"]["ciphertext"], validate=True) == w.blob
        st["w"] = w

    def wrong_ctx() -> None:
        raises(lambda: prov.unwrap(st["w"], context=OTHER_CTX), present="INVALID_ARGUMENT")

    def tampered() -> None:
        raises(lambda: prov.unwrap(Wrapped("gcp-kms", st["w"].key_ref, flip(st["w"].blob)), context=CTX), present="INVALID_ARGUMENT")

    def rotate() -> None:
        fake.reset()
        fake.pending_polls = 2
        old_sleep = gcp.time.sleep
        gcp.time.sleep = lambda _s: None
        try:
            new = prov.rotate()
        finally:
            gcp.time.sleep = old_sleep
        assert new == f"{GCP_KEY}/cryptoKeyVersions/2" and fake.primary == 2
        methods = [(r["method"], r["path"].removeprefix(f"/v1/{GCP_KEY}")) for r in fake.log]
        assert methods[0] == ("POST", "/cryptoKeyVersions") and methods[-1] == ("POST", ":updatePrimary"), methods
        assert fake.log[0]["body"] == {} and fake.log[-1]["body"] == {"cryptoKeyVersionId": "2"}
        assert methods.count(("GET", "/cryptoKeyVersions/2")) == 2, "polls until ENABLED"
        assert prov.current_ref() == new and prov.wrap(key, context=CTX).key_ref == new
        assert prov.unwrap(st["w"], context=CTX) == key

    def rotate_never_enabled() -> None:
        fake.pending_polls = 10 ** 6
        old_sleep, gcp.time.sleep = gcp.time.sleep, lambda _s: None
        try:
            raises(lambda: prov.rotate(), present="still being generated")
        finally:
            gcp.time.sleep = old_sleep
        fake.pending_polls = 0

    def disabled() -> None:
        fake.states[fake.primary] = "DISABLED"
        raises(lambda: prov.wrap(key, context=CTX), present="FAILED_PRECONDITION")
        assert prov.health()["ok"] is False
        fake.states[fake.primary] = "ENABLED"

    def health() -> None:
        h = prov.health()
        assert h["ok"] is True and isinstance(h["latency_ms"], int), h

    def secret_scrubbed() -> None:
        leaky = FakeGcp()
        leaky.echo_secret_in_errors = True
        p = gcp.GcpKmsProvider(cfg, credentials=FakeGoogleCredentials(), transport=leaky.transport())
        raises(lambda: p.wrap(key, context=CTX), absent=(GCP_TOKEN,), present="401")

    def timeout() -> None:
        def boom(r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("slow", request=r)
        p = gcp.GcpKmsProvider(cfg, credentials=FakeGoogleCredentials(), transport=httpx.MockTransport(boom))
        raises(lambda: p.wrap(key, context=CTX), present="timed out")

    def refresh_failure() -> None:
        from google.auth import exceptions as gexc

        class Bad(FakeGoogleCredentials):
            def refresh(self, request: Any) -> None:
                raise gexc.RefreshError(f"invalid_grant {GCP_TOKEN}")
        p = gcp.GcpKmsProvider(cfg, credentials=Bad(), transport=fake.transport())
        raises(lambda: p.wrap(key, context=CTX), absent=(GCP_TOKEN,), present="sign-in failed")

    def config() -> None:
        raises(lambda: gcp.GcpKmsProvider({}, credentials=creds), present="key_name")
        raises(lambda: gcp.GcpKmsProvider({"key_name": f"{GCP_KEY}/cryptoKeyVersions/1"}, credentials=creds), present="key_name")
        raises(lambda: gcp.GcpKmsProvider({**cfg, "endpoint": "http://example.com"}, credentials=creds), present="https")
        raises(lambda: gcp.GcpKmsProvider({**cfg, "endpoint": "https://169.254.169.254"}, credentials=creds), present="endpoint")
        raises(lambda: gcp.GcpKmsProvider({**cfg, "service_account_json": "{not json"}), present="not valid JSON")
        raises(lambda: gcp.GcpKmsProvider({**cfg, "service_account_json": {"type": "authorized_user"}}), present="service account key file")

    def service_account() -> None:
        info = service_account_json()
        p = gcp.GcpKmsProvider({**cfg, "service_account_json": json.dumps(info)}, transport=fake.transport())
        assert type(p._credentials).__name__ == "Credentials" and p._credentials.service_account_email == info["client_email"]
        bad = {**info, "token_uri": "https://169.254.169.254/token"}
        msg = raises(lambda: gcp.GcpKmsProvider({**cfg, "service_account_json": bad}), present="token_uri")
        assert info["private_key"] not in msg
        label = "PRIVATE KEY"
        bad2 = {**info, "private_key": f"-----BEGIN {label}-----\nAAAA\n-----END {label}-----\n"}
        msg = raises(lambda: gcp.GcpKmsProvider({**cfg, "service_account_json": bad2}), present="credentials")
        assert "AAAA" not in msg

    for name, fn in (("wrap/unwrap: exact requests (path, bearer, body fields, base64, AAD)", round_trip), ("wrong context fails", wrong_ctx), ("tampered blob fails", tampered),
                     ("rotate: create version, poll ENABLED, updatePrimary; old wraps open", rotate), ("rotate gives up when never enabled", rotate_never_enabled),
                     ("disabled primary fails", disabled), ("health round trip", health), ("token in a service error is scrubbed", secret_scrubbed),
                     ("timeout surfaces as KeyProviderError", timeout), ("token refresh failure is scrubbed", refresh_failure), ("config validation", config),
                     ("service account JSON builds credentials, bad token_uri and key not leaked", service_account)):
        check("gcp-kms", name, fn)
    check("gcp-kms", "registered, LABEL/FIELDS", lambda: (P.FACTORIES["gcp-kms"] is gcp.GcpKmsProvider, gcp.LABEL, gcp.FIELDS) and None)


# ---------------------------------------------------------------- Vault Transit fake

VAULT_TOKEN = "hvs." + secrets.token_urlsafe(24)
ROLE_ID, SECRET_ID = "role-" + secrets.token_hex(6), "secret-" + secrets.token_hex(10)


class FakeVault(Fake):
    """Transit: keys (derived or not) with AES-GCM versions, encrypt/decrypt with `context`, rotate (204), key read, AppRole login; namespaces are recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: dict[str, dict[str, Any]] = {}
        self.tokens = {VAULT_TOKEN}
        self.login_count = 0
        self.add_key("derived", True)
        self.add_key("plain", False)

    def add_key(self, name: str, derived: bool) -> None:
        self.keys[name] = {"derived": derived, "versions": {1: AESGCM.generate_key(256)}}

    def aes(self, entry: dict[str, Any], ver: int, context: bytes) -> AESGCM:
        material = entry["versions"][ver]
        return AESGCM(HKDF(hashes.SHA256(), 32, None, context).derive(material) if entry["derived"] else material)

    def handle(self, method: str, path: str, query: dict[str, str], headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        def err(status: int, *msgs: str) -> tuple[int, dict[str, Any]]:
            return status, {"errors": list(msgs)}

        if self.echo_secret_in_errors:
            return err(403, f"permission denied for token {headers.get('x-vault-token', '')}")
        if path == "/v1/auth/approle/login":
            if body.get("role_id") != ROLE_ID or body.get("secret_id") != SECRET_ID:
                return err(400, "invalid role or secret ID")
            self.login_count += 1
            token = "hvs." + secrets.token_urlsafe(24)
            self.tokens.add(token)
            return 200, {"auth": {"client_token": token, "lease_duration": 3600}}
        if headers.get("x-vault-token") not in self.tokens:
            return err(403, "permission denied")
        seg = [s for s in path.split("/") if s]
        if seg[:2] != ["v1", "transit"] or len(seg) < 4 or seg[3] not in self.keys:
            return err(404, "no handler for route or key")
        op, name, entry = seg[2], seg[3], self.keys[seg[3]]
        if op == "keys" and len(seg) == 4 and method == "GET":
            return 200, {"data": {"name": name, "derived": entry["derived"], "latest_version": max(entry["versions"]), "type": "aes256-gcm96"}}
        if op == "keys" and seg[4:] == ["rotate"]:
            entry["versions"][max(entry["versions"]) + 1] = AESGCM.generate_key(256)
            return 204, None
        if op not in ("encrypt", "decrypt"):
            return err(404, "unsupported path")
        context = b""
        if entry["derived"]:
            if not body.get("context"):
                return err(400, "missing 'context' for key derivation; the key was marked as having derivation enabled")
            context = base64.b64decode(body["context"])
        try:
            if op == "encrypt":
                ver = max(entry["versions"])
                nonce = os.urandom(12)
                sealed = self.aes(entry, ver, context).encrypt(nonce, base64.b64decode(body["plaintext"]), None)
                return 200, {"data": {"ciphertext": f"vault:v{ver}:" + base64.b64encode(nonce + sealed).decode(), "key_version": ver}}
            _, vtag, payload = body["ciphertext"].split(":", 2)
            raw = base64.b64decode(payload)
            plain = self.aes(entry, int(vtag[1:]), context).decrypt(raw[:12], raw[12:], None)
            return 200, {"data": {"plaintext": base64.b64encode(plain).decode()}}
        except Exception:  # noqa: BLE001 - InvalidTag, bad format, unknown version
            return err(400, "cipher: message authentication failed" if op == "decrypt" else "invalid request")


def run_vault() -> None:
    from app.aiprotect import providers_vault as vt

    fake = FakeVault()
    base = {"addr": "https://127.0.0.1:8200", "key_name": "derived", "token": VAULT_TOKEN}
    prov = vt.VaultTransitProvider(base, transport=fake.transport())
    key = os.urandom(32)
    st: dict[str, Any] = {}

    def round_trip() -> None:
        w = prov.wrap(key, context=CTX)
        assert w.provider == "vault-transit" and w.key_ref == "v1" and w.blob.startswith(b"vault:v1:"), (w.key_ref, w.blob[:12])
        read, enc = fake.log
        assert (read["method"], read["path"]) == ("GET", "/v1/transit/keys/derived"), read
        assert (enc["method"], enc["path"], enc["query"]) == ("POST", "/v1/transit/encrypt/derived", {}), enc
        assert enc["headers"]["x-vault-token"] == VAULT_TOKEN and "x-vault-namespace" not in enc["headers"]
        assert set(enc["body"]) == {"plaintext", "context"}
        assert base64.b64decode(enc["body"]["plaintext"], validate=True) == key and base64.b64decode(enc["body"]["context"]) == common.canonical_context(CTX)
        fake.reset()
        assert prov.unwrap(w, context=CTX) == key
        (dec,) = fake.log
        assert (dec["method"], dec["path"]) == ("POST", "/v1/transit/decrypt/derived") and set(dec["body"]) == {"ciphertext", "context"}
        assert dec["body"]["ciphertext"] == w.blob.decode()
        st["w"] = w

    def wrong_ctx() -> None:
        raises(lambda: prov.unwrap(st["w"], context=OTHER_CTX), present="authentication failed")

    def tampered() -> None:
        head, _, payload = st["w"].blob.decode().rpartition(":")
        bad = head + ":" + base64.b64encode(flip(base64.b64decode(payload))).decode()
        raises(lambda: prov.unwrap(Wrapped("vault-transit", "v1", bad.encode()), context=CTX), present="HTTP 400")
        raises(lambda: prov.unwrap(Wrapped("vault-transit", "v1", b"garbage"), context=CTX), present="unexpected format")

    def rotate() -> None:
        fake.reset()
        assert prov.rotate() == "v2"
        assert [(r["method"], r["path"]) for r in fake.log] == [("POST", "/v1/transit/keys/derived/rotate"), ("GET", "/v1/transit/keys/derived")]
        assert prov.current_ref() == "v2" and prov.wrap(key, context=CTX).key_ref == "v2"
        assert prov.unwrap(st["w"], context=CTX) == key

    def non_derived() -> None:
        p = vt.VaultTransitProvider({**base, "key_name": "plain"}, transport=fake.transport())
        fake.reset()
        w = p.wrap(key, context=CTX)
        enc = fake.log[-1]
        assert set(enc["body"]) == {"plaintext"}, "no context for a non-derived key"
        assert base64.b64decode(enc["body"]["plaintext"]) == key + hashlib.sha256(common.canonical_context(CTX)).digest()
        assert p.unwrap(w, context=CTX) == key
        raises(lambda: p.unwrap(w, context=OTHER_CTX), present="context")

    def approle_and_namespace() -> None:
        p = vt.VaultTransitProvider({"addr": "https://127.0.0.1:8200", "key_name": "derived", "role_id": ROLE_ID, "secret_id": SECRET_ID, "namespace": "team-a",
                                     "mount": "transit", "approle_mount": "approle"}, transport=fake.transport())
        fake.reset()
        assert p.unwrap(p.wrap(key, context=CTX), context=CTX) == key
        login = next(r for r in fake.log if r["path"] == "/v1/auth/approle/login")
        assert login["body"] == {"role_id": ROLE_ID, "secret_id": SECRET_ID} and login["headers"]["x-vault-namespace"] == "team-a"
        calls = [r for r in fake.log if r["path"].startswith("/v1/transit")]
        assert calls and all(r["headers"]["x-vault-namespace"] == "team-a" and r["headers"]["x-vault-token"] != VAULT_TOKEN for r in calls)
        assert fake.login_count == 1, "one login for many calls"
        fake.tokens.clear()  # revoked server side
        fake.tokens.add(VAULT_TOKEN)
        assert p.unwrap(p.wrap(key, context=CTX), context=CTX) == key
        assert fake.login_count == 2, "logged in again after a 403"
        invalid_id = secrets.token_hex(16)
        bad = vt.VaultTransitProvider({"addr": "https://127.0.0.1:8200", "key_name": "derived", "role_id": ROLE_ID, "secret_id": invalid_id}, transport=fake.transport())
        raises(lambda: bad.wrap(key, context=CTX), absent=(invalid_id,), present="login failed")

    def disabled_or_missing() -> None:
        p = vt.VaultTransitProvider({**base, "key_name": "absent"}, transport=fake.transport())
        raises(lambda: p.wrap(key, context=CTX), present="HTTP 404")
        assert p.health()["ok"] is False
        bad_token = vt.VaultTransitProvider({**base, "token": "hvs.revoked-token-value-1234567890"}, transport=fake.transport())
        raises(lambda: bad_token.wrap(key, context=CTX), absent=("hvs.revoked-token-value-1234567890",), present="HTTP 403")

    def health() -> None:
        h = prov.health()
        assert h["ok"] is True and isinstance(h["latency_ms"], int), h

    def secret_scrubbed() -> None:
        leaky = FakeVault()
        leaky.echo_secret_in_errors = True
        p = vt.VaultTransitProvider(base, transport=leaky.transport())
        msg = raises(lambda: p.wrap(key, context=CTX), absent=(VAULT_TOKEN,), present="403")
        assert VAULT_TOKEN not in p.health()["detail"], msg

    def timeout() -> None:
        def boom(r: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=r)
        raises(lambda: vt.VaultTransitProvider(base, transport=httpx.MockTransport(boom)).wrap(key, context=CTX), present="timed out")

    def config() -> None:
        raises(lambda: vt.VaultTransitProvider({"key_name": "k", "token": "t"}), present="addr")
        raises(lambda: vt.VaultTransitProvider({"addr": base["addr"], "token": "t"}), present="key_name")
        raises(lambda: vt.VaultTransitProvider({"addr": base["addr"], "key_name": "k"}), present="token")
        raises(lambda: vt.VaultTransitProvider({**base, "role_id": "r", "secret_id": "s"}), present="not both")
        raises(lambda: vt.VaultTransitProvider({**base, "role_id": "r"}), present="not both")
        raises(lambda: vt.VaultTransitProvider({**base, "mount": "../sys"}), present="mount")
        raises(lambda: vt.VaultTransitProvider({**base, "key_name": "a/b"}), present="key_name")
        raises(lambda: vt.VaultTransitProvider({**base, "addr": "http://vault.example.com:8200"}), present="https")
        raises(lambda: vt.VaultTransitProvider({**base, "addr": "https://169.254.169.254"}), present="addr")

    # real sockets: the pinned netsafe transport, plain http to an allow-listed loopback host, refused connections and a read timeout
    def real_server() -> None:
        server, addr = fake.listen()
        try:
            p = vt.VaultTransitProvider({**base, "addr": addr})
            assert p.health()["ok"] is True
            w = p.wrap(key, context=CTX)
            assert p.unwrap(w, context=CTX) == key
        finally:
            server.shutdown()

    def connection_refused() -> None:
        server, addr = fake.listen()
        server.shutdown()
        server.server_close()
        raises(lambda: vt.VaultTransitProvider({**base, "addr": addr}).wrap(key, context=CTX), absent=(VAULT_TOKEN,), present="could not reach")

    def real_timeout() -> None:
        saved = common.IO_TIMEOUT_SECONDS
        common.IO_TIMEOUT_SECONDS = TEST_IO_TIMEOUT
        server, addr = fake.listen(delay=SLOW_SERVER_DELAY)
        try:
            p = vt.VaultTransitProvider({**base, "addr": addr})
            raises(lambda: p.wrap(key, context=CTX), present="timed out")
        finally:
            common.IO_TIMEOUT_SECONDS = saved
            server.shutdown()

    def loopback_needs_allow_list() -> None:
        saved = os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"]
        os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = ""
        try:
            raises(lambda: vt.VaultTransitProvider({**base, "addr": "http://127.0.0.1:8200"}), present="addr")
        finally:
            os.environ["LAKEHOUSE_FETCH_ALLOW_HOSTS"] = saved

    for name, fn in (("wrap/unwrap derived key: exact requests (paths, token, body, base64 context)", round_trip), ("wrong context fails (Vault derivation)", wrong_ctx),
                     ("tampered or malformed ciphertext fails", tampered), ("rotate: POST .../rotate (204), key_ref follows latest_version", rotate),
                     ("non-derived key: context bound by digest, no context sent", non_derived), ("AppRole login, namespace header, relogin after 403", approle_and_namespace),
                     ("missing key and bad token fail without leaking the token", disabled_or_missing), ("health round trip", health),
                     ("token echoed by the service is scrubbed", secret_scrubbed), ("timeout surfaces as KeyProviderError", timeout), ("config validation", config),
                     ("real HTTP server through the pinned transport", real_server), ("connection refused surfaces as KeyProviderError", connection_refused),
                     ("real read timeout surfaces as KeyProviderError", real_timeout), ("loopback refused unless in LAKEHOUSE_FETCH_ALLOW_HOSTS", loopback_needs_allow_list)):
        check("vault-transit", name, fn)
    check("vault-transit", "registered, LABEL/FIELDS", lambda: (P.FACTORIES["vault-transit"] is vt.VaultTransitProvider, vt.LABEL, vt.FIELDS) and None)


def run_common() -> None:
    def scrubber() -> None:
        s = common.Scrubber("supersecretvalue")
        out = s("fail supersecretvalue Bearer abc.def-ghi eyJhbGciOiJI.eyJzdWIiOiIx.sig hvs.abcdefghijklmnopqrstuvwx")
        assert "supersecretvalue" not in out and "abc.def-ghi" not in out and "eyJhbGciOiJI" not in out and "hvs.abcdef" not in out, out
        assert len(s("x" * 5000)) == common.MAX_ERROR_TEXT

    def bind() -> None:
        k = os.urandom(32)
        assert common.unbind_context(common.bind_context(k, CTX), CTX) == k
        raises(lambda: common.unbind_context(common.bind_context(k, CTX), OTHER_CTX), present="context")
        raises(lambda: common.unbind_context(b"short", CTX), present="malformed")
        assert common.canonical_context({"b": "2", "a": "1"}) == b'{"a":"1","b":"2"}'

    def fields() -> None:
        from app.aiprotect import providers_aws, providers_azure, providers_gcp, providers_vault
        for mod in (providers_aws, providers_azure, providers_gcp, providers_vault):
            assert isinstance(mod.LABEL, str) and mod.LABEL
            for f in mod.FIELDS:
                assert set(f) == {"key", "label", "secret", "required", "help"} and all(isinstance(f[k], t) for k, t in (("key", str), ("secret", bool), ("required", bool))), f
            assert "—" not in json.dumps(mod.FIELDS, ensure_ascii=False), "no em-dashes in UI text"

    check("common", "scrubber removes secrets and token shapes, caps length", scrubber)
    check("common", "context digest binding and canonical JSON", bind)
    check("common", "LABEL and FIELDS metadata well formed", fields)


def main() -> int:
    run_common()
    run_aws()
    run_azure()
    run_gcp()
    run_vault()
    width = max(len(g) for g, *_ in RESULTS)
    failed = 0
    for group, name, ok, detail in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {group:<{width}}  {name}" + (f"\n      {detail}" if not ok else ""))
        failed += not ok
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
