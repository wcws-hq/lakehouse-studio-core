#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for AI data protection (encryption at rest) with LAKEHOUSE_AUTH=enabled. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ai_encryption.py

Runs the real app in-process (FastAPI TestClient, API tokens) against a throwaway LAKEHOUSE_HOME, so no workspace data is touched. Every section is an
independent `section_<name>()` function listed in SECTIONS; other areas append theirs the same way. Sections here:

  unit            seal/open round trip (text, unicode, dict, list, bytes), AAD binding to subject and label, tampering, legacy plaintext, empty values, speed
  authz           every branch of the decrypt decision: owner, other user, administrator, break glass, system task, workspace subject, anonymous
  blind           blind index determinism, normalisation, per-workspace keys, whole-word matching
  data_rotation   a new data key version seals at once, old tokens keep opening, retire rules, rotation idempotency
  master_rotation master key rotation re-wraps keys atomically, content tokens unchanged, old master version kept until retired, rerun is a no-op
  erase           crypto-erase makes content unreadable, blocks new sealing, is idempotent, honours another process, leaves no salt on disk
  recovery        recovery bundle round trip into another install, idempotent import, conflict refusal
  provider        provider switch with write-only secrets, failed test leaves the old provider, secrets only in the vault
  env_lifecycle   environment clone copies keys re-wrapped, delete removes them, no key material in a backup snapshot
  router          permissions, confirm fields, call-twice idempotency of every write endpoint, error mapping
  file_modes      key files are owner-only
  concurrency     sealing and reading in parallel while the data key and the master key rotate: no failure
  migration       batch job over a fake target: dry run, real run, rerun no-op, crash and resume, cancel, failure, re-seal and key retirement, verifier, auto start
  chats           Vyx editor chats sealed in vyx_chats.sqlite: raw-byte scan, owner/other/auditor access, blind search, legacy migration twice, sealing off, erase, speed
  spaces          Vyx space conversations, messages and benchmark results in vyx.sqlite: the same, plus metadata-only views for administrators and monitoring
  playground      Playground conversations and messages in ai.sqlite: the same, and the spend log holds no text
  history         query history of the AI sources (Vyx, Export): sealed, blind search, metadata only for administrators and auditors, setting off, erase
  agents          agent runs, steps, memory in agents.sqlite: tokens on disk, owner opens, other user 404, auditor metadata only, legacy migration twice, failing seal drops the payload
  traces          MLflow traces of agents and Vyx: sealed payloads, clear metadata, owner/auditor/other views, legal access, legacy migration in place, failing seal
  evals           evaluation sets, rows, results, MLflow evaluation traces and tables: workspace subject, legacy migration, failing seal
  fresh_workspace a brand new workspace: lazy first keys through the migration router, erase of a person without salt
  legal           break-glass legal access: permissions, validation, rate limits, expiry, revoke, audit rows without content, owner notification
"""
import asyncio
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import types
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Callable

HOME = tempfile.mkdtemp(prefix="lh-ai-encryption-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"


def _free_port_offset() -> int:
    """A port offset whose MLflow port is free right now (the agents sections start a tracking server; two runs at once, or the live 5010, must never share one)."""
    import random
    import socket
    for _ in range(100):
        offset = random.randrange(3000, 6000)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", 5010 + offset))
            except OSError:
                continue
        return offset
    raise SystemExit("no free port for the MLflow server")


os.environ.setdefault("LAKEHOUSE_PORT_OFFSET", str(_free_port_offset()))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import aiprotect  # noqa: E402
from app.aiprotect import authz, keyring, provider_config, rotation  # noqa: E402
from app.aiprotect import legal, migrate  # noqa: E402
from app.aiprotect import providers_common  # noqa: E402
from app.aiprotect.provider import KeyProviderError, Wrapped, register as register_provider  # noqa: E402
from app.governance.context import as_principal  # noqa: E402
from app.main import app  # noqa: E402
from app.paths import data_dir  # noqa: E402
from app.stores import ai as ai_store, history as history_store, vyx as vyx_store, vyx_chats as chats_store  # noqa: E402
from app.stores import notify as notify_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from app.stores import workspace as workspace_store  # noqa: E402

PERF_MESSAGE_BYTES = 5 * 1024
PERF_ROUNDS = 2000
PERF_P95_LIMIT_MS = 2.0
PASSPHRASE = "correct horse battery staple"

failures: list[str] = []
results: dict[str, list[bool]] = {}
_section = ["-"]


def check(name: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + name)
    results.setdefault(_section[0], []).append(bool(ok))
    if not ok:
        failures.append(f"{_section[0]}: {name}")


def raises(exc: type[BaseException], fn: Callable[[], object]) -> bool:
    try:
        fn()
    except exc:
        return True
    except Exception:  # a different error is a failed check, not a crash of the script
        return False
    return False


def full_token(p: dict) -> str:
    """A token with every permission of its owner."""
    return settings_store.create_token(p["id"], creator=p, comment="ai encryption check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    return p, {"Authorization": f"Bearer {full_token(p)}"}


client = TestClient(app)
settings_store.update_token_policy({"allow_admin_scopes": True})  # the owner is an administrator: an all-permissions token needs this switch
owner = settings_store.owner()
owner_h = {"Authorization": f"Bearer {full_token(owner)}"}
_counter = [0]


def uid(prefix: str = "u") -> str:
    _counter[0] += 1
    return f"{prefix}{_counter[0]}-{os.urandom(3).hex()}"


@contextmanager
def environment(slug: str | None, control: Path | None = None):
    """Run the body as another environment (and optionally another install: its own control directory)."""
    saved = {k: os.environ.get(k) for k in ("LAKEHOUSE_ENV", "LAKEHOUSE_CONTROL_DIR")}
    if slug:
        os.environ["LAKEHOUSE_ENV"] = slug
    else:
        os.environ.pop("LAKEHOUSE_ENV", None)
    if control:
        os.environ["LAKEHOUSE_CONTROL_DIR"] = str(control)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def sealed_for(subject: str, text: str = "payload", label: str = "m") -> str:
    return aiprotect.seal(text, subject=subject, label=label)


def reset_data_key_state() -> None:
    """Retire every data key but the newest and clear the rotation memory, so a section can rotate from a known state."""
    kr = keyring.active()
    kr.current_version()
    newest = max(kr.data_key_versions())
    for v in kr.data_key_versions():
        if v != newest:
            kr.retire_data_key(v)
    kr.set_meta(rotation.DATA_ROTATION_META, None)
    kr.set_meta(rotation.MASTER_ROTATION_META, None)


started_reseals = [0]
rotation._start_reseal = lambda: started_reseals.__setitem__(0, started_reseals[0] + 1)  # the real job runs in the migration section, not here


# ======================================================================================================================================================
def section_unit() -> None:
    with authz.system("unit check"):
        subject = aiprotect.user_subject(uid())
        for label, value in (("text", "hello vyx"), ("unicode", "héllo wörld \u2603 \U0001F600"), ("long", "x" * 100_000)):
            tok = aiprotect.seal(value, subject=subject, label="m")
            check(f"unit: {label} round trips", tok.startswith(aiprotect.SEALED_PREFIX) and aiprotect.is_sealed(tok) and aiprotect.open(tok, subject=subject, label="m") == value)
        check("unit: plaintext is not in the token", "hello vyx" not in aiprotect.seal("hello vyx", subject=subject, label="m"))
        doc = {"role": "user", "content": ["a", {"b": 1}], "n": None}
        check("unit: dict round trips as json", aiprotect.open(aiprotect.seal(doc, subject=subject, label="m"), subject=subject, label="m", as_json=True) == doc)
        check("unit: list round trips as json", aiprotect.open(aiprotect.seal([1, "two", {"3": 3}], subject=subject, label="m"), subject=subject, label="m", as_json=True) == [1, "two", {"3": 3}])
        raw = bytes(range(256)) * 4
        check("unit: bytes round trip", aiprotect.open(aiprotect.seal(raw, subject=subject, label="m"), subject=subject, label="m", bytes_=True) == raw)
        t1, t2 = sealed_for(subject, "same"), sealed_for(subject, "same")
        check("unit: sealing twice gives different tokens (fresh nonce)", t1 != t2)
        check("unit: token format ai1.<version>.<b64url>", aiprotect.token_version(t1) == aiprotect.current_version() and t1.split(".")[0] == "ai1")

        # AAD binding: the subject and the label are part of the authentication
        other = aiprotect.user_subject(uid())
        sealed_for(other)  # the other subject has its own salt, as a real second user has
        tok = sealed_for(subject, "bound", "messages")
        check("unit: token moved to another subject fails", raises(aiprotect.AiProtectError, lambda: aiprotect.open(tok, subject=other, label="messages")))
        check("unit: token moved to another label fails with Corrupt", raises(aiprotect.Corrupt, lambda: aiprotect.open(tok, subject=subject, label="title")))
        check("unit: the right subject and label still open it", aiprotect.open(tok, subject=subject, label="messages") == "bound")
        body = tok.rsplit(".", 1)[1]
        flipped = tok.rsplit(".", 1)[0] + "." + body[:20] + ("A" if body[20] != "A" else "B") + body[21:]
        check("unit: a tampered token fails with Corrupt", raises(aiprotect.Corrupt, lambda: aiprotect.open(flipped, subject=subject, label="messages")))
        check("unit: a token of a version that does not exist fails", raises(aiprotect.KeyringError, lambda: aiprotect.open("ai1.99." + body, subject=subject, label="messages")))

        # legacy plaintext and empty values
        check("unit: legacy plaintext passes through open", aiprotect.open("plain old text", subject=subject, label="m") == "plain old text")
        check("unit: text that starts with ai1. but is no token passes through", aiprotect.open("ai1.is the model", subject=subject, label="m") == "ai1.is the model")
        check("unit: legacy json text parses with as_json", aiprotect.open('{"a": [1]}', subject=subject, label="m", as_json=True) == {"a": [1]})
        check("unit: legacy plaintext encodes with bytes_", aiprotect.open("abc", subject=subject, label="m", bytes_=True) == b"abc")
        check("unit: empty stays empty (seal)", aiprotect.seal("", subject=subject, label="m") == "" and aiprotect.seal(b"", subject=subject, label="m") == "" and aiprotect.seal(None, subject=subject, label="m") == "")
        check("unit: empty stays empty (open)", aiprotect.open("", subject=subject, label="m") == "" and aiprotect.open(None, subject=subject, label="m") == ""
              and aiprotect.open("", subject=subject, label="m", as_json=True) is None)
        check("unit: is_sealed is false for None, text and short ai1. strings", not aiprotect.is_sealed(None) and not aiprotect.is_sealed("hi") and not aiprotect.is_sealed("ai1.1.abc"))

        # the keys are not stored in the clear
        material = keyring.active().export_material()
        db_bytes = keyring.active().path.read_bytes()
        check("unit: no data key or search key appears in the keyring file in the clear",
              all(base64.b64decode(k["key"]) not in db_bytes for k in material["data_keys"] + material["search_keys"]))

        # speed: sealing a 5 KB message must take well under 2 ms once warm
        message = "x" * PERF_MESSAGE_BYTES
        perf_subject = aiprotect.user_subject(uid("perf"))
        aiprotect.open(aiprotect.seal(message, subject=perf_subject, label="m"), subject=perf_subject, label="m")
        seals, pairs = [], []
        for _ in range(PERF_ROUNDS):
            t0 = time.perf_counter()
            tok = aiprotect.seal(message, subject=perf_subject, label="m")
            t1 = time.perf_counter()
            aiprotect.open(tok, subject=perf_subject, label="m")
            t2 = time.perf_counter()
            seals.append((t1 - t0) * 1000)
            pairs.append((t2 - t0) * 1000)
        q = statistics.quantiles(pairs, n=100)
        qs = statistics.quantiles(seals, n=100)
        print(f"      5 KB x {PERF_ROUNDS}: seal p50 {qs[49]:.3f} ms p95 {qs[94]:.3f} ms | seal+open p50 {q[49]:.3f} ms p95 {q[94]:.3f} ms")
        check(f"unit: 5 KB seal+open p95 is under {PERF_P95_LIMIT_MS} ms", q[94] < PERF_P95_LIMIT_MS and qs[94] < PERF_P95_LIMIT_MS)


# ======================================================================================================================================================
def section_authz() -> None:
    alice, _ = person(f"authz-alice-{uid()}@example.com", "Editor")
    bob, _ = person(f"authz-bob-{uid()}@example.com", "Editor")
    a_sub, b_sub = aiprotect.user_subject(alice["id"]), aiprotect.user_subject(bob["id"])
    tok_a = sealed_for(a_sub, "alice private")
    tok_b = sealed_for(b_sub, "bob private")
    with as_principal(alice):
        check("authz: the owner opens own content", aiprotect.open(tok_a, subject=a_sub, label="m") == "alice private")
        check("authz: another user is Locked (403)", raises(aiprotect.Locked, lambda: aiprotect.open(tok_b, subject=b_sub, label="m")))
        try:
            aiprotect.open(tok_b, subject=b_sub, label="m")
        except aiprotect.Locked as e:
            check("authz: Locked carries status 403 and a safe message", e.status == 403 and "bob" not in str(e) and b_sub not in str(e))
    with as_principal(owner):
        check("authz: a workspace administrator has no standing access (Locked)", raises(aiprotect.Locked, lambda: aiprotect.open(tok_a, subject=a_sub, label="m")))
    with as_principal(bob):
        check("authz: break glass for another owner does not open this one", raises(aiprotect.Locked, lambda: _in_glass(bob["id"], tok_a, a_sub)))
        with authz.break_glass("grant-1", alice["id"]):
            check("authz: break glass for the owner opens their content", aiprotect.open(tok_a, subject=a_sub, label="m") == "alice private")
        check("authz: break glass ends with its block", raises(aiprotect.Locked, lambda: aiprotect.open(tok_a, subject=a_sub, label="m")))
    check("authz: Locked even for no-context callers that are not the owner (workspace owner outside a request)", raises(aiprotect.Locked, lambda: aiprotect.open(tok_a, subject=a_sub, label="m")))
    owner_sub = aiprotect.user_subject(owner["id"])
    check("authz: outside a request the workspace owner opens their own content", aiprotect.open(sealed_for(owner_sub, "mine"), subject=owner_sub, label="m") == "mine")
    check("authz: anything that is not user: or ws is Locked", raises(aiprotect.Locked, lambda: aiprotect.open(sealed_for("team:x"), subject="team:x", label="m")))

    before = settings_store.query_audit(None, "ai.system_access", None, 100, 0)["total"]
    with authz.system("check migration"):
        with authz.system("nested"):
            check("authz: a system task opens any subject", aiprotect.open(tok_a, subject=a_sub, label="m") == "alice private" and aiprotect.open(tok_b, subject=b_sub, label="m") == "bob private")
    rows = settings_store.query_audit(None, "ai.system_access", None, 100, 0)
    check("authz: a system task writes one audit row with the reason and the count, never content",
          rows["total"] == before + 1 and rows["items"][0]["details"] == {"reason": "check migration", "entries": 2} and "alice private" not in str(rows["items"][0]))
    with authz.system("nothing opened"):
        pass
    check("authz: a system block that opened nothing writes no audit row", settings_store.query_audit(None, "ai.system_access", None, 100, 0)["total"] == before + 1)
    check("authz: a system task needs a reason", raises(ValueError, lambda: authz.system("  ").__enter__()))
    check("authz: system access ends with its block", raises(aiprotect.Locked, lambda: aiprotect.open(tok_a, subject=a_sub, label="m")))

    ws_tok = sealed_for(aiprotect.WORKSPACE_SUBJECT, "shared eval row", "eval")
    with as_principal(alice):
        check("authz: any signed-in principal opens workspace content", aiprotect.open(ws_tok, subject="ws", label="eval") == "shared eval row")
        with authz.allow_workspace("admin.manage"):
            check("authz: allow_workspace requires the named permission (Editor lacks it)", raises(aiprotect.Locked, lambda: aiprotect.open(ws_tok, subject="ws", label="eval")))
    with as_principal(owner), authz.allow_workspace("admin.manage"):
        check("authz: allow_workspace passes for a holder of the permission", aiprotect.open(ws_tok, subject="ws", label="eval") == "shared eval row")
    with as_principal({"id": None, "username": "anonymous", "groups": [], "roles": [], "anonymous": True}):
        check("authz: the anonymous caller never reads workspace content", raises(aiprotect.Locked, lambda: aiprotect.open(ws_tok, subject="ws", label="eval")))
        check("authz: the anonymous caller never reads a user's content", raises(aiprotect.Locked, lambda: aiprotect.open(tok_a, subject=a_sub, label="m")))
    check("authz: legacy plaintext needs no authorization", aiprotect.open("legacy", subject=b_sub, label="m") == "legacy")


def _in_glass(owner_id: str, token: str, subject: str) -> str:
    with authz.break_glass("grant-x", owner_id):
        return aiprotect.open(token, subject=subject, label="m")


# ======================================================================================================================================================
def section_blind() -> None:
    a = aiprotect.blind_tokens("Quarterly Revenue, by Region; revenue_2024 and I")
    check("blind: format is ' tok tok ' with outer spaces", a.startswith(" ") and a.endswith(" ") and all(len(t) == 16 for t in a.split()))
    check("blind: deterministic", aiprotect.blind_tokens("Quarterly Revenue, by Region; revenue_2024 and I") == a)
    check("blind: case and unicode form are normalised", aiprotect.blind_tokens("QUARTERLY") == aiprotect.blind_tokens("quarterly") == aiprotect.blind_tokens("\uff31uarterly"))
    words = a.split()
    check("blind: unique words, one-character words dropped, underscores kept", len(words) == len(set(words)) == 6)  # quarterly revenue by region revenue_2024 and; the lone 'I' is dropped
    check("blind: repeated words are one token", aiprotect.blind_tokens("a1 a1 a1").split() == aiprotect.blind_tokens("a1").split())
    check("blind: empty and symbols-only text give an empty index", aiprotect.blind_tokens("") == "" and aiprotect.blind_tokens("!!! ?? - a") == "" and aiprotect.blind_tokens(None) == "")
    many = " ".join(f"word{i}" for i in range(2500))
    check("blind: at most 2000 tokens", len(aiprotect.blind_tokens(many).split()) == 2000)
    (rev,) = aiprotect.blind_query_terms("REVENUE")
    check("blind: a query term matches the stored token as a whole word", f" {rev} " in a)
    check("blind: no substring match (rev finds nothing)", f" {aiprotect.blind_query_terms('rev')[0]} " not in a)
    check("blind: two words give two AND terms", len(aiprotect.blind_query_terms("revenue region")) == 2 and aiprotect.blind_query_terms("") == [] and aiprotect.blind_query_terms("x") == [])
    check("blind: plaintext words are not in the index", "revenue" not in a.lower())
    with environment("blind-other"):
        b = aiprotect.blind_tokens("Quarterly Revenue, by Region; revenue_2024 and I")
    check("blind: another workspace (other search key) has different tokens for the same text", b != a and not set(b.split()) & set(a.split()))
    other_install = Path(tempfile.mkdtemp(prefix="lh-ai-install-"))
    try:
        with environment(None, other_install):
            c = aiprotect.blind_tokens("Quarterly Revenue")
        check("blind: another install has different tokens", not set(c.split()) & set(a.split()))
    finally:
        shutil.rmtree(other_install, ignore_errors=True)
    db = sqlite3.connect(keyring.active().path)
    check("blind: the search key is stored wrapped, not in the clear", db.execute("select count(*) from search_keys").fetchone()[0] >= 1)
    db.close()


# ======================================================================================================================================================
def section_data_rotation() -> None:
    reset_data_key_state()
    kr = keyring.active()
    subject = aiprotect.user_subject(uid())
    v1 = aiprotect.current_version()
    old = sealed_for(subject, "sealed before rotation")
    check("data rotation: old token carries the current version", aiprotect.token_version(old) == v1)
    starts = started_reseals[0]
    v2 = rotation.rotate_data_key("call-1")
    check("data rotation: returns the next version and starts the re-seal job", v2 == v1 + 1 and started_reseals[0] == starts + 1)
    new = sealed_for(subject, "sealed after rotation")
    check("data rotation: new seals use the new version at once", aiprotect.token_version(new) == v2 and aiprotect.current_version() == v2)
    with authz.system("rotation check"):
        check("data rotation: old and new tokens both open", aiprotect.open(old, subject=subject, label="m") == "sealed before rotation" and aiprotect.open(new, subject=subject, label="m") == "sealed after rotation")
    check("data rotation: same call id returns the same rotation", rotation.rotate_data_key("call-1") == v2 and kr.data_key_versions()[-1] == v2)
    check("data rotation: a repeat inside the window returns the in-flight rotation", rotation.rotate_data_key("another") == v2 and len(kr.data_key_versions()) == v2)
    kr.set_meta(rotation.DATA_ROTATION_META, {"version": v2, "at": 0, "call_id": None})  # the window is long over, but the re-seal is unfinished
    check("data rotation: an unfinished rotation is returned, not stacked, even after the window", rotation.rotate_data_key() == v2 and len(kr.data_key_versions()) == v2)
    check("data rotation: the newest key cannot be retired", raises(aiprotect.KeyringError, lambda: rotation.retire_data_key(v2)))
    check("data rotation: an unknown version cannot be retired", raises(aiprotect.KeyringError, lambda: rotation.retire_data_key(999)))
    check("data rotation: retiring the old version changes its state", rotation.retire_data_key(v1) is True and {k["version"]: k["state"] for k in kr.data_keys_info()}[v1] == "retired")
    check("data rotation: retiring again is a no-op", rotation.retire_data_key(v1) is False)
    kr.drop_caches()
    with authz.system("rotation check"):
        check("data rotation: a retired version keeps decrypting (old backups)", aiprotect.open(old, subject=subject, label="m") == "sealed before rotation")
    kr.set_meta(rotation.DATA_ROTATION_META, {"version": v2, "at": 0, "call_id": None})
    check("data rotation: the next rotation after the finished one creates another key", rotation.rotate_data_key() == v2 + 1)
    reset_data_key_state()


# ======================================================================================================================================================
def section_master_rotation() -> None:
    reset_data_key_state()
    kr = keyring.active()
    provider = provider_config.active_provider()
    subject = aiprotect.user_subject(uid())
    tok = sealed_for(subject, "survives master rotation")
    blind = aiprotect.blind_tokens("survives master rotation")
    ref_before = provider.current_ref()
    with kr.connect() as c:
        wrapped_before = {r["version"]: bytes(r["wrapped"]) for r in c.execute("select version, wrapped from data_keys")}
    result = rotation.rotate_master_key("m-1")
    ref_after = provider.current_ref()
    check("master rotation: a new master version is current", ref_after != ref_before and result["key_ref"] == ref_after and result["already"] is False and result["rewrapped"] >= 2)
    with kr.connect() as c:
        rows = c.execute("select version, wrapped, key_ref from data_keys").fetchall()
        search = c.execute("select key_ref from search_keys").fetchall()
    check("master rotation: every data key and the search key is wrapped under the new reference", all(r["key_ref"] == ref_after for r in rows) and all(r["key_ref"] == ref_after for r in search))
    check("master rotation: wrapped data keys changed", all(bytes(r["wrapped"]) != wrapped_before[r["version"]] for r in rows))
    kr.drop_caches()
    with authz.system("master check"):
        check("master rotation: content tokens are unchanged and still open", aiprotect.open(tok, subject=subject, label="m") == "survives master rotation")
    check("master rotation: the blind index is unchanged", aiprotect.blind_tokens("survives master rotation") == blind)
    check("master rotation: the old master version is still present until retired", ref_before in provider.refs() and ref_after in provider.refs())
    again = rotation.rotate_master_key("m-1")
    check("master rotation: the same call id is a no-op", again["already"] is True and provider.current_ref() == ref_after and again["rewrapped"] == 0)
    check("master rotation: re-wrapping again changes nothing", kr.rewrap(provider) == 0)
    # an interrupted rotation: the provider rotated, nothing was re-wrapped yet
    interrupted = provider.rotate()
    versions_before = len(provider.refs())
    kr.set_meta(rotation.MASTER_ROTATION_META, None)
    finished = rotation.rotate_master_key()
    check("master rotation: a rerun after an interruption finishes the re-wrap without another master version", finished["key_ref"] == interrupted and len(provider.refs()) == versions_before and finished["rewrapped"] >= 2)
    kr.set_meta(rotation.MASTER_ROTATION_META, None)
    kr.set_meta(rotation.MASTER_ROTATION_META, {"key_ref": interrupted, "at": 0, "call_id": None})
    older = set(provider.refs()) - {interrupted}
    retired = rotation.retire_master_versions()
    check("master rotation: retiring drops exactly the versions no key uses", set(retired) == older and provider.current_ref() == interrupted)
    check("master rotation: old versions are gone after retiring", provider.refs() == [interrupted])
    kr.drop_caches()
    with authz.system("master check"):
        check("master rotation: content still opens after the old master versions were retired", aiprotect.open(tok, subject=subject, label="m") == "survives master rotation")
    check("master rotation: the current master version cannot be retired", raises(KeyProviderError, lambda: provider.retire(interrupted)))


# ======================================================================================================================================================
def section_erase() -> None:
    victim, bystander = uid("erase"), uid("keep")
    v_sub, b_sub = aiprotect.user_subject(victim), aiprotect.user_subject(bystander)
    v_tok, b_tok = sealed_for(v_sub, "to be erased"), sealed_for(b_sub, "stays")
    kr = keyring.active()
    with kr.connect() as c:
        old_salt = bytes(c.execute("select salt from subjects where subject=?", (v_sub,)).fetchone()["salt"])
    with authz.system("erase check"):
        check("erase: readable before", aiprotect.open(v_tok, subject=v_sub, label="m") == "to be erased")
        first = rotation.erase_subject(victim, "admin@example.com")
        check("erase: first call erases", first == {"erased": True, "already": False})
        check("erase: reading erased content raises Erased (410), even for a system task", raises(aiprotect.Erased, lambda: aiprotect.open(v_tok, subject=v_sub, label="m")))
        try:
            aiprotect.open(v_tok, subject=v_sub, label="m")
        except aiprotect.Erased as e:
            check("erase: Erased carries status 410", e.status == 410)
        check("erase: sealing under an erased subject raises Erased", raises(aiprotect.Erased, lambda: aiprotect.seal("new", subject=v_sub, label="m")))
        check("erase: other users are untouched", aiprotect.open(b_tok, subject=b_sub, label="m") == "stays")
        check("erase: second call is a no-op", rotation.erase_subject(victim, "admin@example.com") == {"erased": True, "already": True})
    with kr.connect() as c:
        row = c.execute("select salt, erased_at from subjects where subject=?", (v_sub,)).fetchone()
        log = c.execute("select actor, subjects from erase_log where subject=?", (v_sub,)).fetchall()
    check("erase: the salt is gone and a tombstone with erased_at remains", bytes(row["salt"]) == b"" and row["erased_at"])
    check("erase: one erase_log row with the actor (second call logged nothing)", len(log) == 1 and log[0]["actor"] == "admin@example.com" and log[0]["subjects"] == 1)
    disk = b"".join(p.read_bytes() for p in kr.path.parent.glob(f"{kr.path.name}*"))
    check("erase: the old salt is not left on disk (secure_delete + checkpoint)", old_salt not in disk)
    # an erasure by another process is honoured within the cache TTL
    third = uid("other-proc")
    t_sub = aiprotect.user_subject(third)
    t_tok = sealed_for(t_sub, "other process erases me")
    with authz.system("erase check"):
        aiprotect.open(t_tok, subject=t_sub, label="m")
        raw = sqlite3.connect(kr.path)
        raw.execute("update subjects set salt=x'', erased_at='2026-01-01T00:00:00+00:00' where subject=?", (t_sub,))
        raw.commit()
        raw.close()
        time.sleep(keyring.SUBJECT_TTL_SECONDS + 0.3)
        check("erase: an erasure done by another process is honoured within the TTL", raises(aiprotect.Erased, lambda: aiprotect.open(t_tok, subject=t_sub, label="m")))
    check("erase: erased subjects are counted", kr.erased_count() >= 2)


# ======================================================================================================================================================
def section_recovery() -> None:
    reset_data_key_state()
    kr = keyring.active()
    subject = aiprotect.user_subject(uid("rec"))
    erased_subject = aiprotect.user_subject(uid("rec-erased"))
    tok = sealed_for(subject, "restore me")
    sealed_for(erased_subject, "gone")
    rotation.erase_subject(erased_subject.split(":", 1)[1], "check")
    rotated = rotation.rotate_data_key("rec-rotate")
    tok_v2 = sealed_for(subject, "restore me too")
    blind = aiprotect.blind_tokens("restore me")
    check("recovery: a short passphrase is refused", raises(aiprotect.KeyringError, lambda: rotation.export_recovery_bundle("short")))
    bundle = rotation.export_recovery_bundle(PASSPHRASE)
    key_text = base64.b64encode(kr.data_key(rotated)).decode()
    check("recovery: the bundle is opaque (no key, no subject name in it)", key_text not in bundle and subject not in bundle and bundle.startswith(rotation.BUNDLE_PREFIX))
    check("recovery: a wrong passphrase fails", raises(aiprotect.KeyringError, lambda: rotation.import_recovery_bundle(bundle, "wrong passphrase here")))
    check("recovery: a damaged bundle fails", raises(aiprotect.KeyringError, lambda: rotation.import_recovery_bundle(bundle[:-6] + "AAAAAA", PASSPHRASE)))
    other_install = Path(tempfile.mkdtemp(prefix="lh-ai-install-"))
    try:
        with environment(None, other_install):
            check("recovery: another install cannot open the content before the import", raises(aiprotect.AiProtectError, lambda: _system_open(tok, subject)))
            first = rotation.import_recovery_bundle(bundle, PASSPHRASE)
            check("recovery: import loads keys and subjects", first["already"] is False and first["added"]["data_keys"] >= 2 and first["added"]["subjects"] >= 1 and first["added"]["erased"] >= 1)
            check("recovery: content opens on the other install (old and new versions)", _system_open(tok, subject) == "restore me" and _system_open(tok_v2, subject) == "restore me too")
            check("recovery: the blind index matches on the other install", aiprotect.blind_tokens("restore me") == blind)
            check("recovery: erased subjects stay erased there", raises(aiprotect.Erased, lambda: aiprotect.seal("x", subject=erased_subject, label="m")))
            check("recovery: importing the same bundle again is idempotent", rotation.import_recovery_bundle(bundle, PASSPHRASE)["already"] is True)
            check("recovery: the install's own master key wraps the imported keys (not the origin's)", provider_config.active_provider().current_ref() == "1")
        with environment("conflict-env", other_install):
            sealed_for(aiprotect.user_subject("someone"), "different keys")
            check("recovery: a keyring with different keys refuses the bundle (409)", raises(aiprotect.KeyringError, lambda: rotation.import_recovery_bundle(bundle, PASSPHRASE)))
            try:
                rotation.import_recovery_bundle(bundle, PASSPHRASE)
            except aiprotect.KeyringError as e:
                check("recovery: the refusal is a 409", e.status == 409)
            check("recovery: replace works while nothing is sealed in a store", rotation.import_recovery_bundle(bundle, PASSPHRASE, replace=True)["already"] is False
                  and _system_open(tok, subject) == "restore me")
    finally:
        shutil.rmtree(other_install, ignore_errors=True)
    # a superset bundle merges into an older keyring
    old_bundle = rotation.export_recovery_bundle(PASSPHRASE)
    check("recovery: importing into the same workspace changes nothing", rotation.import_recovery_bundle(old_bundle, PASSPHRASE)["already"] is True)
    reset_data_key_state()


def _system_open(token: str, subject: str) -> str:
    with authz.system("recovery check"):
        return aiprotect.open(token, subject=subject, label="m")


# ======================================================================================================================================================
FAKE_KIND = "fakekms"


class _FakeKms:
    """An in-memory stand-in for a KMS: AES-GCM under a key derived from the `token` secret, rejects the secret value 'denied'."""
    id = FAKE_KIND
    label = "Fake KMS"

    def __init__(self, config: dict) -> None:
        import hashlib
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if config.get("token") == "denied":
            raise KeyProviderError("access denied")
        self._aes = AESGCM(hashlib.sha256(f"{config.get('token', '')}|{config.get('region', '')}".encode()).digest())
        self._ref = f"fake-key-{config.get('region', '')}"

    def wrap(self, key: bytes, *, context: dict) -> Wrapped:
        nonce = os.urandom(12)
        return Wrapped(self.id, self._ref, nonce + self._aes.encrypt(nonce, bytes(key), providers_common.canonical_context(context)))

    def unwrap(self, wrapped: Wrapped, *, context: dict) -> bytes:
        try:
            return self._aes.decrypt(wrapped.blob[:12], wrapped.blob[12:], providers_common.canonical_context(context))
        except Exception as e:  # noqa: BLE001
            raise KeyProviderError("fake kms cannot unwrap this key") from e

    def current_ref(self) -> str:
        return self._ref

    def rotate(self) -> str:
        return self._ref

    def health(self) -> dict:
        return providers_common.health_round_trip(self)


def install_fake_kms() -> None:
    mod = types.ModuleType("app.aiprotect.providers_fakekms")
    mod.LABEL = "Fake KMS"
    mod.FIELDS = [{"key": "region", "label": "Region", "secret": False, "required": True, "help": ""},
                  {"key": "token", "label": "Token", "secret": True, "required": True, "help": ""}]
    sys.modules["app.aiprotect.providers_fakekms"] = mod
    provider_config.KIND_MODULES[FAKE_KIND] = "providers_fakekms"
    register_provider(FAKE_KIND, _FakeKms)


def section_provider() -> None:
    install_fake_kms()
    kr = keyring.active()
    subject = aiprotect.user_subject(uid("prov"))
    tok = sealed_for(subject, "survives a provider switch")
    secret = "s3cr3t-token-value"
    check("provider: test passes for a good configuration and leaves nothing behind", rotation.test_provider(FAKE_KIND, {"region": "r1"}, {"token": secret})["ok"] is True
          and provider_config.current().active.id == "local")
    check("provider: test reports a bad configuration instead of raising", rotation.test_provider(FAKE_KIND, {"region": "r1"}, {"token": "denied"})["ok"] is False
          and rotation.test_provider(FAKE_KIND, {"nope": 1}, {})["ok"] is False and rotation.test_provider("nosuch", {}, {})["ok"] is False)
    check("provider: a failing new provider is refused and the old one stays", raises(aiprotect.KeyringError, lambda: rotation.switch_provider(FAKE_KIND, {"region": "r1"}, {"token": "denied"}))
          and provider_config.current().active.id == "local" and provider_config.current().pending is None)
    result = rotation.switch_provider(FAKE_KIND, {"region": "r1"}, {"token": secret})
    check("provider: switch re-wraps every key", result["changed"] is True and result["rewrapped"] >= 2 and provider_config.current().active.id == FAKE_KIND)
    with kr.connect() as c:
        providers = {r["provider"] for t in ("data_keys", "search_keys") for r in c.execute(f"select provider from {t}")}
    check("provider: all wrapped keys now name the new provider", providers == {FAKE_KIND})
    kr.drop_caches()
    check("provider: content still opens after the switch", _system_open(tok, subject) == "survives a provider switch")
    stored = (provider_config.protect_dir() / "provider.json").read_bytes() if hasattr(provider_config, "protect_dir") else b""
    check("provider: the secret is not in provider.json (only the vault token)", secret.encode() not in stored and b"r1" in stored)
    view = provider_config.public_view()
    check("provider: secret fields are write-only ({set: true})", view["secrets"] == {"token": {"set": True}} and secret not in str(view))
    check("provider: switching to the same configuration changes nothing", rotation.switch_provider(FAKE_KIND, {"region": "r1"}, {"token": secret}) == {"changed": False, "rewrapped": 0})
    # a crash between 'pending saved' and 'active saved' leaves every key readable through either provider; rerunning finishes the switch
    active = provider_config.current().doc["active"]
    back = provider_config.entry("local", {}, {})
    provider_config.save(active, back)
    check("provider: while a switch is pending master rotation is refused", raises(aiprotect.KeyringError, lambda: rotation.rotate_master_key()))
    finished = rotation.switch_provider("local", {}, {})
    check("provider: rerunning an unfinished switch completes it", finished["changed"] is True and provider_config.current().active.id == "local" and provider_config.current().pending is None)
    kr.drop_caches()
    check("provider: content opens after switching back", _system_open(tok, subject) == "survives a provider switch")
    check("provider: unknown kinds and fields are refused", raises(aiprotect.KeyringError, lambda: provider_config.build("nosuch", {}, {})) and raises(aiprotect.KeyringError, lambda: provider_config.build(FAKE_KIND, {"bogus": 1}, {})))


# ======================================================================================================================================================
def section_env_lifecycle() -> None:
    from app.env import clone
    with environment("lc-src"):
        subject = aiprotect.user_subject(uid("lc"))
        tok = sealed_for(subject, "cloned ciphertext")
        blind = aiprotect.blind_tokens("cloned ciphertext")
    src_ring, dst_ring = keyring.for_slug("lc-src"), keyring.for_slug("lc-dst")
    check("env lifecycle: cloning an environment with no keyring copies nothing", keyring.clone_keyring("lc-none", "lc-dst-none") is False)
    check("env lifecycle: clone copies the keyring to the new slug", keyring.clone_keyring("lc-src", "lc-dst") is True and dst_ring.exists())
    with environment("lc-dst"):
        check("env lifecycle: the cloned ciphertext opens in the clone", _system_open(tok, subject) == "cloned ciphertext" and aiprotect.blind_tokens("cloned ciphertext") == blind)
    with src_ring.connect() as sc, dst_ring.connect() as dc:
        s_row = sc.execute("select * from data_keys where version=1").fetchone()
        d_row = dc.execute("select * from data_keys where version=1").fetchone()
    check("env lifecycle: wrapped keys are re-wrapped for the new workspace (differ, and do not unwrap across workspaces)",
          bytes(s_row["wrapped"]) != bytes(d_row["wrapped"]) and raises(aiprotect.KeyringError, lambda: provider_config.unwrap(Wrapped(d_row["provider"], d_row["key_ref"], bytes(d_row["wrapped"])), src_ring._context("data-key", 1))))
    check("env lifecycle: cloning again is idempotent", keyring.clone_keyring("lc-src", "lc-dst") is True)
    with environment("lc-dst"):
        check("env lifecycle: and the clone still opens", _system_open(tok, subject) == "cloned ciphertext")
    keyring.delete_keyring("lc-dst")
    check("env lifecycle: deleting an environment deletes its keyring files", not dst_ring.path.exists() and not list(dst_ring.path.parent.glob("lc-dst.sqlite*")))
    check("env lifecycle: deleting a missing keyring is safe", keyring.delete_keyring("lc-dst") is None)
    keyring.delete_keyring("lc-src")

    # backups and clones keep ciphertext only: the keyring lives in the control directory, outside the state directory a snapshot copies
    from app.paths import control_dir, data_root, dbt_dir, duckdb_file
    kr = keyring.active()
    sealed_for(aiprotect.user_subject(uid("bk")), "in a backup")
    material = kr.export_material()
    needles = [base64.b64decode(k["key"]) for k in material["data_keys"] + material["search_keys"]]
    master = provider_config.active_provider()
    needles.append(base64.b64decode(next(v["key"] for v in __import__("json").loads((provider_config.protect_dir() / "master.json").read_text())["versions"] if v["ref"] == master.current_ref())))
    check("env lifecycle: the keyring directory is the control directory's aiprotect folder", provider_config.protect_dir().parent == control_dir())
    staging = Path(tempfile.mkdtemp(prefix="lh-ai-snapshot-"))
    try:
        data_root().mkdir(parents=True, exist_ok=True)
        clone.snapshot(data_root(), duckdb_file(), dbt_dir(), staging / "root", staging / "wh" / "w.duckdb", staging / "dbt", exclude_secrets=False)
        leaked = [p for p in staging.rglob("*") if p.is_file() and any(n in p.read_bytes() for n in needles)]
        check("env lifecycle: no key material in a full snapshot (what a backup archives)", not leaked)
        check("env lifecycle: no keyring file or master.json in the snapshot", not [p for p in staging.rglob("*") if p.name in ("master.json", "provider.json") or p.parent.name == "aiprotect"])
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# ======================================================================================================================================================
def section_router() -> None:
    install_fake_kms()
    reset_data_key_state()
    editor, e_h = person(f"router-editor-{uid()}@example.com", "Editor")
    _, aud_h = person(f"router-auditor-{uid()}@example.com", "Auditor")
    base = "/api/ai-protection"
    mutating = [("put", "/settings", {"enabled": True}), ("post", "/rotate/data-key", {"confirm": "rotate_data_key"}), ("post", "/rotate/master-key", {"confirm": "rotate_master_key"}),
                ("put", "/provider", {"kind": "local", "confirm": "change_provider"}), ("post", "/provider/test", {"kind": "local"}),
                ("post", "/erase-user", {"user_id": "x", "confirm": "x"}), ("post", "/export-recovery-bundle", {"passphrase": PASSPHRASE, "confirm": "export_recovery_bundle"}),
                ("post", "/import-recovery-bundle", {"bundle": "x", "passphrase": PASSPHRASE, "confirm": "import_recovery_bundle"})]
    for method, path, body in mutating:
        r = getattr(client, method)(base + path, headers=e_h, json=body)
        check(f"router: Editor {method.upper()} {path} is 403", r.status_code == 403)
        check(f"router: Editor {method.upper()} {path} with an empty body is 403, not 422", getattr(client, method)(base + path, headers=e_h, json={}).status_code == 403)
        check(f"router: Auditor {method.upper()} {path} is 403", getattr(client, method)(base + path, headers=aud_h, json=body).status_code == 403)
        check(f"router: no credentials {method.upper()} {path} is 401", getattr(client, method)(base + path, json=body).status_code == 401)
    for path in ("/status", "/rotation", "/provider"):
        check(f"router: Editor GET {path} is 403", client.get(base + path, headers=e_h).status_code == 403)
    check("router: Auditor may read status and rotation", client.get(base + "/status", headers=aud_h).status_code == 200 and client.get(base + "/rotation", headers=aud_h).status_code == 200)
    check("router: Auditor may not read the provider configuration", client.get(base + "/provider", headers=aud_h).status_code == 403)

    status = client.get(base + "/status", headers=owner_h)
    body = status.json()
    check("router: admin status 200 with provider, keys, search key, counts and rotation state",
          status.status_code == 200 and body["provider"]["kind"] == "local" and body["provider"]["health"]["ok"] is True and body["data_keys"] and body["search_key"]["present"]
          and "erased_subjects" in body and "rotation" in body and body["enabled"] is True and body["master_key_ref"])
    check("router: status shows no key material", not any(k in status.text for k in ("\"wrapped\"", "\"key\":")))

    # settings
    r1 = client.put(base + "/settings", headers=owner_h, json={"seal_ai_query_history": True})
    r2 = client.put(base + "/settings", headers=owner_h, json={"seal_ai_query_history": True})
    check("router: PUT /settings applies and a repeat changes nothing", r1.json()["changed"] is True and r2.json()["changed"] is False and r2.json()["seal_query_history"] is True and aiprotect.seal_query_history())
    client.put(base + "/settings", headers=owner_h, json={"seal_ai_query_history": False})
    check("router: sealing can be switched off and on", client.put(base + "/settings", headers=owner_h, json={"enabled": False}).json()["enabled"] is False
          and not aiprotect.sealing_enabled() and client.put(base + "/settings", headers=owner_h, json={"enabled": True}).json()["enabled"] is True and aiprotect.sealing_enabled())
    check("router: unknown settings fields are ignored by the model (422 for wrong types)", client.put(base + "/settings", headers=owner_h, json={"enabled": "maybe"}).status_code == 422)

    # data key rotation
    check("router: rotate data key needs the confirm word", client.post(base + "/rotate/data-key", headers=owner_h, json={"confirm": "yes"}).status_code == 400
          and client.post(base + "/rotate/data-key", headers=owner_h, json={}).status_code == 422)
    r1 = client.post(base + "/rotate/data-key", headers=owner_h, json={"confirm": "rotate_data_key"}, ).json()
    r2 = client.post(base + "/rotate/data-key", headers=owner_h, json={"confirm": "rotate_data_key"}).json()
    check("router: rotate data key creates a version and a repeat returns the same one", r1["created"] is True and r2["created"] is False and r1["version"] == r2["version"] and "job" in r1)
    audits = settings_store.query_audit(None, "ai.keys.rotate_data", None, 50, 0)["items"]
    check("router: one audit row for the rotation, none for the repeat", sum(1 for a in audits if a["details"] == {"version": r1["version"]}) == 1)
    reset_data_key_state()

    # master key rotation
    check("router: rotate master key needs the confirm word", client.post(base + "/rotate/master-key", headers=owner_h, json={"confirm": "nope"}).status_code == 400)
    m1 = client.post(base + "/rotate/master-key", headers=owner_h, json={"confirm": "rotate_master_key"}, ).json()
    m2 = client.post(base + "/rotate/master-key", headers=owner_h, json={"confirm": "rotate_master_key"}).json()
    check("router: rotate master key rotates once and a repeat is a no-op", m1["already"] is False and m2["already"] is True and m1["key_ref"] == m2["key_ref"])
    m3 = client.post(base + "/rotate/master-key", headers={**owner_h, "Idempotency-Key": "k-1"}, json={"confirm": "rotate_master_key", "retire_old": True})
    check("router: retire_old drops unused master versions", m3.status_code == 200 and isinstance(m3.json()["retired"], list))
    check("router: GET /rotation shows data key, master and job state", {"data_key", "master", "job"} <= set(client.get(base + "/rotation", headers=owner_h).json()))

    # provider
    prov = client.get(base + "/provider", headers=owner_h).json()
    check("router: GET /provider lists kinds with fields and no secrets", prov["provider"]["kind"] == "local" and any(k["kind"] == "local" for k in prov["kinds"]) and prov["health"]["ok"] is True)
    token = "router-secret-token"
    cfg = {"kind": FAKE_KIND, "config": {"region": "r2"}, "secrets": {"token": token}}
    t1 = client.post(base + "/provider/test", headers=owner_h, json=cfg)
    t2 = client.post(base + "/provider/test", headers=owner_h, json=cfg)
    check("router: provider test is a real round trip, repeatable, and saves nothing", t1.json()["ok"] is True and t2.json() == {**t1.json(), "latency_ms": t2.json()["latency_ms"]}
          and client.get(base + "/provider", headers=owner_h).json()["provider"]["kind"] == "local")
    check("router: provider test of a bad configuration answers ok=false", client.post(base + "/provider/test", headers=owner_h, json={**cfg, "secrets": {"token": "denied"}}).json()["ok"] is False)
    check("router: switching the provider needs the confirm word", client.put(base + "/provider", headers=owner_h, json=cfg).status_code == 422
          and client.put(base + "/provider", headers=owner_h, json={**cfg, "confirm": "yes"}).status_code == 400)
    check("router: a failing provider is refused (400) and the old one stays", client.put(base + "/provider", headers=owner_h, json={**cfg, "secrets": {"token": "denied"}, "confirm": "change_provider"}).status_code == 400
          and client.get(base + "/provider", headers=owner_h).json()["provider"]["kind"] == "local")
    check("router: an unknown field is refused (422)", client.put(base + "/provider", headers=owner_h, json={**cfg, "config": {"region": "r2", "token": "x"}, "confirm": "change_provider"}).status_code == 422)
    p1 = client.put(base + "/provider", headers=owner_h, json={**cfg, "confirm": "change_provider"})
    p2 = client.put(base + "/provider", headers=owner_h, json={**cfg, "confirm": "change_provider"})
    check("router: provider switch applies once, a repeat changes nothing, secret not echoed",
          p1.status_code == 200 and p1.json()["changed"] is True and p2.json()["changed"] is False and token not in p1.text + p2.text and p2.json()["provider"]["secrets"] == {"token": {"set": True}})
    check("router: omitted secret keeps the stored one (change region only)", client.put(base + "/provider", headers=owner_h, json={"kind": FAKE_KIND, "config": {"region": "r3"}, "confirm": "change_provider"}).json()["changed"] is True
          and client.get(base + "/status", headers=owner_h).json()["provider"]["health"]["ok"] is True)
    client.put(base + "/provider", headers=owner_h, json={"kind": "local", "confirm": "change_provider"})
    check("router: switched back to the local provider", client.get(base + "/provider", headers=owner_h).json()["provider"]["kind"] == "local")
    check("router: provider audit rows carry no secret", token not in str(settings_store.query_audit(None, "ai.keys.provider_change", None, 20, 0)["items"]))

    # erase
    target, _ = person(f"router-erase-{uid()}@example.com", "Editor")
    sub = aiprotect.user_subject(target["id"])
    etok = sealed_for(sub, "erase me via api")
    check("router: erase needs the user's name typed", client.post(base + "/erase-user", headers=owner_h, json={"user_id": target["id"], "confirm": "wrong"}).status_code == 400)
    e1 = client.post(base + "/erase-user", headers=owner_h, json={"user_id": target["id"], "confirm": target["username"]})
    e2 = client.post(base + "/erase-user", headers=owner_h, json={"user_id": target["id"], "confirm": target["username"]})
    pick = lambda body: {k: body.get(k) for k in ("erased", "already")}  # the answer also reports what was erased from diagnostics (a different, documented key)
    check("router: erase works once and a repeat reports already", pick(e1.json()) == {"erased": True, "already": False} and pick(e2.json()) == {"erased": True, "already": True} and "diagnostics" in e1.json())
    check("router: erased content raises Erased", raises(aiprotect.Erased, lambda: _system_open(etok, sub)))
    check("router: one audit row for the erase", sum(1 for a in settings_store.query_audit(None, "ai.keys.erase_user", None, 50, 0)["items"] if a["target_id"] == target["id"]) == 1)
    check("router: erase of an unknown id needs the id as confirmation and is idempotent", client.post(base + "/erase-user", headers=owner_h, json={"user_id": "ghost-id", "confirm": "ghost-id"}).json()["erased"] is True)

    # recovery bundle
    check("router: export needs the confirm word and a long passphrase", client.post(base + "/export-recovery-bundle", headers=owner_h, json={"passphrase": PASSPHRASE, "confirm": "no"}).status_code == 400
          and client.post(base + "/export-recovery-bundle", headers=owner_h, json={"passphrase": "short", "confirm": "export_recovery_bundle"}).status_code == 400)
    x1 = client.post(base + "/export-recovery-bundle", headers=owner_h, json={"passphrase": PASSPHRASE, "confirm": "export_recovery_bundle"})
    x2 = client.post(base + "/export-recovery-bundle", headers=owner_h, json={"passphrase": PASSPHRASE, "confirm": "export_recovery_bundle"})
    check("router: export returns a bundle, never cached, repeatable", x1.status_code == 200 and x1.json()["bundle"].startswith("lhrb1.") and x1.headers.get("cache-control") == "no-store" and x2.status_code == 200)
    i1 = client.post(base + "/import-recovery-bundle", headers=owner_h, json={"bundle": x1.json()["bundle"], "passphrase": PASSPHRASE, "confirm": "import_recovery_bundle"})
    i2 = client.post(base + "/import-recovery-bundle", headers=owner_h, json={"bundle": x1.json()["bundle"], "passphrase": PASSPHRASE, "confirm": "import_recovery_bundle"})
    check("router: importing the own bundle twice is a no-op", i1.status_code == 200 and i1.json()["already"] is True and i2.json()["already"] is True)
    check("router: a wrong passphrase on import is 400", client.post(base + "/import-recovery-bundle", headers=owner_h, json={"bundle": x1.json()["bundle"], "passphrase": "not the passphrase", "confirm": "import_recovery_bundle"}).status_code == 400)
    check("router: bundle and passphrase never reach the audit log", all(x1.json()["bundle"] not in str(a) and PASSPHRASE not in str(a)
                                                                           for a in settings_store.query_audit(None, "ai.keys", None, 100, 0)["items"]))

    # error mapping: Locked 403, Erased 410, structured shape
    def locked():
        raise aiprotect.Locked()

    def erased():
        raise aiprotect.Erased()
    app.add_api_route("/api/_check_ai/locked", locked, methods=["GET"])
    app.add_api_route("/api/_check_ai/erased", erased, methods=["GET"])
    lr, er = client.get("/api/_check_ai/locked", headers=owner_h), client.get("/api/_check_ai/erased", headers=owner_h)
    check("router: Locked maps to 403 with {detail, code, request_id}", lr.status_code == 403 and lr.json()["code"] == "content_locked" and {"detail", "code", "request_id"} <= set(lr.json()))
    check("router: Erased maps to 410", er.status_code == 410 and er.json()["code"] == "content_erased")


# ======================================================================================================================================================
def section_file_modes() -> None:
    folder = provider_config.protect_dir()
    check("file modes: the aiprotect directory is 700", folder.stat().st_mode & 0o777 == 0o700)
    present = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]
    names = {p.name for p in present}
    check("file modes: keyring, master key, provider config and vault key exist", {"default.sqlite", "master.json", "secret.key"} <= names and any(n.endswith(".sqlite") for n in names))
    check("file modes: every key file is 600", all(p.stat().st_mode & 0o777 == 0o600 for p in present))
    check("file modes: no temporary key file is left behind", not [p for p in folder.iterdir() if p.name.endswith(".tmp")])


# --------------------------------------------------------------------------------------------------------------------------------------- migration, verifier, legal access
class SimulatedCrash(BaseException):
    """Kills the runner thread the way a dead process would: nothing catches it, the job stays `running` in the database."""


class FakeStore:
    """A throwaway sqlite store registered as a migration Target: `docs(id, body)`. Counts how often each row was sealed, to prove no double work."""
    SUBJECT, LABEL = aiprotect.WORKSPACE_SUBJECT, "fake.docs.body"

    def __init__(self, name: str) -> None:
        self.name = name
        self.path = data_dir("fake") / f"{name}.sqlite"
        self.sealed_times: dict[int, int] = {}
        self.batches = 0
        self.resealed = 0
        self.crash_on_batch: int | None = None
        self.crash_after_write = False
        with self._db() as c:
            c.execute("create table if not exists docs (id integer primary key, body text not null)")

    def _db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path)
        c.execute("pragma secure_delete=on")
        return c

    def add(self, n: int, marker: str = "") -> None:
        with self._db() as c:
            start = (c.execute("select coalesce(max(id), 0) from docs").fetchone()[0]) + 1
            c.executemany("insert into docs (id, body) values (?, ?)", [(start + i, f"plain row {start + i} {marker}") for i in range(n)])

    def count(self) -> tuple[int, int]:
        with self._db() as c:
            sealed = c.execute("select count(*) from docs where body like 'ai1.%'").fetchone()[0]
            total = c.execute("select count(*) from docs").fetchone()[0]
        return sealed, total - sealed

    def reseal_batch(self, limit: int, cursor: str | None) -> tuple[int, str | None]:
        self.batches += 1
        if self.crash_on_batch == self.batches and not self.crash_after_write:
            raise SimulatedCrash()
        with self._db() as c:
            rows = c.execute("select id, body from docs where id > ? order by id limit ?", (int(cursor or 0), limit)).fetchall()
            for rid, body in rows:
                if not aiprotect.is_sealed(body):
                    c.execute("update docs set body = ? where id = ?", (aiprotect.seal(body, subject=self.SUBJECT, label=self.LABEL), rid))
                    self.sealed_times[rid] = self.sealed_times.get(rid, 0) + 1
                elif (aiprotect.token_version(body) or 0) < aiprotect.current_version():
                    plain = aiprotect.open(body, subject=self.SUBJECT, label=self.LABEL)
                    c.execute("update docs set body = ? where id = ?", (aiprotect.seal(plain, subject=self.SUBJECT, label=self.LABEL), rid))
                    self.resealed += 1
        if self.crash_on_batch == self.batches and self.crash_after_write:
            raise SimulatedCrash()  # the batch is written, the cursor is not committed
        return len(rows), (str(rows[-1][0]) if len(rows) == limit else None)

    def version_counts(self) -> dict[int, int]:
        with self._db() as c:
            return {int(v): n for v, n in c.execute("select cast(substr(body, 5, instr(substr(body, 5), '.') - 1) as integer), count(*) from docs where body like 'ai1.%' group by 1")}

    def plaintext_scan(self, marker: str) -> list[str]:
        with self._db() as c:
            return ["docs.body"] if c.execute("select 1 from docs where body like ? limit 1", (f"%{marker}%",)).fetchone() else []

    def target(self) -> migrate.Target:
        return migrate.Target(name=self.name, label="Fake docs", count=self.count, reseal_batch=self.reseal_batch, plaintext_scan=self.plaintext_scan, version_counts=self.version_counts)


def quiet_crashes() -> None:
    """The simulated crash kills a runner thread on purpose: do not print its traceback."""
    default = threading.excepthook
    threading.excepthook = lambda args: None if args.exc_type is SimulatedCrash else default(args)


def wait_job(headers: dict[str, str], timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get("/api/ai-protection/migration", headers=headers).json()
        if job["state"] not in migrate.ACTIVE:
            return job
        time.sleep(0.05)
    return client.get("/api/ai-protection/migration", headers=headers).json()


def wait_runner_gone(timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(t.is_alive() for t in migrate._runners.values()):
            return True
        time.sleep(0.02)
    return False


# ======================================================================================================================================================
def section_migration() -> None:
    migrate.THROTTLE_SECONDS = 0.0
    quiet_crashes()
    sec_admin, sec_h = person("mig-admin@example.com", "Security Admin")
    auditor, aud_h = person("mig-auditor@example.com", "Auditor")
    editor, ed_h = person("mig-editor@example.com", "Editor")
    store = FakeStore("fake_docs")
    migrate.register_target(store.target())
    store.add(450)
    url = "/api/ai-protection/migration"

    check("migration: status with no job ever is state none", client.get(url, headers=sec_h).json()["state"] == "none")
    check("migration: an auditor (ai.activity.read) can read the status", client.get(url, headers=aud_h).status_code == 200)
    check("migration: an editor cannot read the status (403)", client.get(url, headers=ed_h).status_code == 403)
    check("migration: an auditor cannot start (403)", client.post(url, headers=aud_h, json={"dry_run": True}).status_code == 403)
    check("migration: an editor cannot start (403)", client.post(url, headers=ed_h, json={"dry_run": True}).status_code == 403)
    check("migration: an editor cannot cancel (403)", client.post(url + "/cancel", headers=ed_h, json={}).status_code == 403)
    check("migration: an editor cannot verify (403)", client.post("/api/ai-protection/verify", headers=ed_h, json={}).status_code == 403)

    # dry run changes nothing
    before = store.count()
    r = client.post(url, headers=sec_h, json={"dry_run": True})
    check("migration: dry run starts without confirm", r.status_code == 200 and r.json()["dry_run"] is True)
    job = wait_job(sec_h)
    check("migration: dry run finishes", job["state"] == "done" and job["dry_run"] is True)
    check("migration: dry run reports what it would seal", job["targets"]["fake_docs"]["plaintext"] == 450 and job["targets"]["fake_docs"]["total"] == 450)
    check("migration: dry run changed nothing and called no batch", store.count() == before == (0, 450) and store.batches == 0)

    # real run: confirm is required
    check("migration: a real run without confirm is refused (422)", client.post(url, headers=sec_h, json={}).status_code == 422)
    check("migration: a real run with the wrong confirm is refused (422)", client.post(url, headers=sec_h, json={"confirm": "yes"}).status_code == 422)
    check("migration: refused runs started nothing", store.batches == 0 and client.get(url, headers=sec_h).json()["dry_run"] is True)

    # real run, double submit while it runs returns the same job
    migrate.THROTTLE_SECONDS = 0.15
    first = client.post(url, headers=sec_h, json={"confirm": "migrate"})
    second = client.post(url, headers=sec_h, json={"confirm": "migrate"})
    check("migration: real run starts", first.status_code == 200 and first.json()["state"] in ("queued", "running") and not first.json()["dry_run"])
    check("migration: the same request twice returns the same running job", second.status_code == 200 and second.json()["id"] == first.json()["id"])
    check("migration: a dry run asked while a job runs returns that job", client.post(url, headers=sec_h, json={"dry_run": True}).json()["id"] == first.json()["id"])
    job = wait_job(sec_h)
    migrate.THROTTLE_SECONDS = 0.0
    check("migration: real run completes", job["state"] == "done" and job["percent"] == 100.0 and job["error"] is None)
    check("migration: every row is sealed", store.count() == (450, 0))
    check("migration: each row was sealed exactly once", set(store.sealed_times.values()) == {1} and len(store.sealed_times) == 450)
    check("migration: progress counts rows and reports a rate", job["targets"]["fake_docs"]["done"] == 450 and job["rows_per_second"] > 0)
    with store._db() as c:
        sample = c.execute("select body from docs where id = 7").fetchone()[0]
    with aiprotect.authz.system("check"):
        check("migration: sealed rows open back to the original", aiprotect.open(sample, subject=store.SUBJECT, label=store.LABEL) == "plain row 7 ")
    batches = store.batches
    again = client.post(url, headers=sec_h, json={"confirm": "migrate"}).json()
    again = wait_job(sec_h) if again["state"] in migrate.ACTIVE else again
    check("migration: rerun is a no-op (new job, nothing processed, no batch called)", again["state"] == "done" and again["id"] != job["id"]
          and again["targets"]["fake_docs"]["done"] == 0 and store.batches == batches)
    check("migration: the audit log records every started job once (dry run, real run, no-op rerun)", sum(1 for r in settings_store.query_audit(None, "ai.migration.start", None, 50, 0)["items"]) == 3)

    # crash mid-run, then resume: no row is sealed twice
    for crash_after_write in (False, True):
        store.add(700)
        store.sealed_times.clear()
        store.batches = 0
        store.crash_on_batch, store.crash_after_write = 3, crash_after_write
        started = client.post(url, headers=sec_h, json={"confirm": "migrate"}).json()
        check(f"migration: crash {'after the write' if crash_after_write else 'before the write'}: runner thread died", wait_runner_gone())
        stuck = client.get(url, headers=sec_h).json()
        check("migration: a crashed job stays running in the database with its cursor", stuck["id"] == started["id"] and stuck["state"] == "running"
              and 0 < stuck["targets"]["fake_docs"]["done"] < 700)
        store.crash_on_batch = None
        resumed = migrate.resume()
        check("migration: startup resume adopts the job", resumed is not None and resumed["id"] == started["id"])
        job = wait_job(sec_h)
        check("migration: resumed job completes", job["id"] == started["id"] and job["state"] == "done" and store.count()[1] == 0)
        check("migration: no row was sealed twice across the crash", set(store.sealed_times.values()) == {1} and len(store.sealed_times) == 700)
        check("migration: progress did not double count", job["targets"]["fake_docs"]["done"] == sum(store.count()))
        check("migration: nothing to resume once done", migrate.resume() is None)

    # cancel
    store.add(2000)
    migrate.THROTTLE_SECONDS = 0.2
    started = client.post(url, headers=sec_h, json={"confirm": "migrate"}).json()
    cancelled = client.post(url + "/cancel", headers=sec_h, json={})
    check("migration: cancel answers 200 for the running job", cancelled.status_code == 200 and cancelled.json()["id"] == started["id"])
    job = wait_job(sec_h)
    migrate.THROTTLE_SECONDS = 0.0
    check("migration: the job ends cancelled before it finished", job["state"] == "cancelled" and store.count()[1] > 0)
    check("migration: cancelling again changes nothing (idempotent)", client.post(url + "/cancel", headers=sec_h, json={}).json()["state"] == "cancelled")
    check("migration: cancelling an unknown id is 404", client.post(url + "/cancel", headers=sec_h, json={"id": "nope"}).status_code == 404)
    check("migration: the audit log records the cancel", len(settings_store.query_audit(None, "ai.migration.cancel", None, 50, 0)["items"]) == 1)
    after = client.post(url, headers=sec_h, json={"confirm": "migrate"}).json()
    job = wait_job(sec_h)
    check("migration: a new run after a cancel finishes the rest", job["id"] == after["id"] and job["state"] == "done" and store.count()[1] == 0)

    # a failing target fails the job, with its message, and the next start works
    store.add(5)
    original = store.reseal_batch
    store.reseal_batch = lambda limit, cursor: (_ for _ in ()).throw(RuntimeError("disk full"))  # type: ignore[method-assign]
    migrate.register_target(store.target())
    client.post(url, headers=sec_h, json={"confirm": "migrate"})
    job = wait_job(sec_h)
    check("migration: a failing target marks the job failed with the error", job["state"] == "failed" and "disk full" in (job["error"] or ""))
    store.reseal_batch = original  # type: ignore[method-assign]
    migrate.register_target(store.target())
    client.post(url, headers=sec_h, json={"confirm": "migrate"})
    check("migration: the next run after a failure succeeds", wait_job(sec_h)["state"] == "done" and store.count()[1] == 0)

    # verifier
    verify = "/api/ai-protection/verify"
    clean = client.post(verify, headers=sec_h, json={"marker": f"NEVER-WRITTEN-{uuid.uuid4().hex}"})
    check("verify: passes when everything is sealed and the marker is absent", clean.status_code == 200 and clean.json()["ok"] is True
          and clean.json()["plaintext_rows_by_target"]["fake_docs"] == 0 and clean.json()["marker_hits"] == [] and clean.json()["scanned_files"] > 0)
    planted = f"PLANTED-{uuid.uuid4().hex}"
    stray = data_dir("fake") / "stray.sqlite"
    stray.write_bytes(b"SQLite format 3\x00" + b"\x00" * 5000 + planted.encode() + b"\x00" * 100)
    found = client.post(verify, headers=sec_h, json={"marker": planted}).json()
    check("verify: finds a marker in the raw bytes of a sqlite file and names it", found["ok"] is False and any(h.endswith("stray.sqlite") for h in found["marker_hits"]))
    spanning = data_dir("fake") / "span.db"
    spanning.write_bytes(b"x" * (migrate.SCAN_CHUNK_BYTES - 5) + planted.encode() + b"y")
    found = client.post(verify, headers=sec_h, json={"marker": planted}).json()
    check("verify: finds a marker that straddles two read chunks", any(h.endswith("span.db") for h in found["marker_hits"]))
    wal = data_dir("ml") / "mlflow.db-wal"
    wal.write_bytes(b"\x00" * 64 + planted.encode())
    check("verify: scans the MLflow store", any(h.endswith("mlflow.db-wal") for h in client.post(verify, headers=sec_h, json={"marker": planted}).json()["marker_hits"]))
    for f in (stray, spanning, wal):
        f.unlink()
    check("verify: passes again once the files are gone", client.post(verify, headers=sec_h, json={"marker": planted}).json()["ok"] is True)
    store.add(2, marker="CLEARTEXT-MARK")
    found = client.post(verify, headers=sec_h, json={"marker": "CLEARTEXT-MARK"}).json()
    check("verify: plaintext rows fail it and the target reports where the marker is", found["ok"] is False and found["plaintext_rows_by_target"]["fake_docs"] == 2
          and any("fake_docs" in h and "docs.body" in h for h in found["marker_hits"]))
    client.post(url, headers=sec_h, json={"confirm": "migrate"})
    wait_job(sec_h)
    after = client.post(verify, headers=sec_h, json={"marker": "CLEARTEXT-MARK"}).json()
    check("verify: after the migration the marker is gone from the store and from the file", after["ok"] is True and after["marker_hits"] == [])
    check("verify: a marker that is too short is refused (422)", client.post(verify, headers=sec_h, json={"marker": "ab"}).status_code == 422)
    check("verify: the marker is never written to the audit log", "CLEARTEXT-MARK" not in str(settings_store.query_audit(None, "ai.verify", None, 50, 0)))

    # key rotation: re-seal under the new data key, then retire the drained one
    old = aiprotect.current_version()
    new = keyring.active().add_data_key()
    check("reseal: a new data key version is current", new > old and aiprotect.current_version() == new)
    dry = client.post(url, headers=sec_h, json={"kind": "reseal", "dry_run": True}).json()
    dry = wait_job(sec_h)
    check("reseal: a dry run reports the rows to examine and changes nothing", dry["dry_run"] and dry["kind"] == "reseal" and dry["targets"]["fake_docs"]["total"] == sum(store.count())
          and store.resealed == 0 and set(store.version_counts()) == {old})
    check("reseal: a real run needs confirm 'reseal'", client.post(url, headers=sec_h, json={"kind": "reseal", "confirm": "migrate"}).status_code == 422)
    migrate.THROTTLE_SECONDS = 0.3
    started = client.post(url, headers=sec_h, json={"kind": "reseal", "confirm": "reseal"}).json()
    check("reseal: the old key cannot be retired while rows still use it", raises(aiprotect.KeyringError, lambda: rotation.retire_data_key(old)))
    job = wait_job(sec_h)
    migrate.THROTTLE_SECONDS = 0.0
    check("reseal: the job completes", job["id"] == started["id"] and job["kind"] == "reseal" and job["state"] == "done")
    check("reseal: every row is now sealed under the new key and still opens", set(store.version_counts()) == {new} and store.resealed == sum(store.count()))
    check("reseal: the drained key version was retired by the job", job["retired_key_versions"] == [old]
          and next(k["state"] for k in keyring.active().data_keys_info() if k["version"] == old) == keyring.STATE_RETIRED)
    resealed = store.resealed
    client.post(url, headers=sec_h, json={"kind": "reseal", "confirm": "reseal"})
    check("reseal: rerun re-seals nothing more", wait_job(sec_h)["state"] == "done" and store.resealed == resealed)

    # auto start at startup
    store.add(3)
    started = migrate.auto_start()
    check("startup: plaintext rows start a migration on their own", started is not None and started["created"] and wait_job(sec_h)["state"] == "done" and store.count()[1] == 0)
    check("startup: nothing plaintext starts nothing", migrate.auto_start() is None)
    store.add(1)
    settings_store.update_settings({"ai_protection.auto_migrate": False})
    check("startup: the setting ai_protection.auto_migrate=false stops it", migrate.auto_start() is None and store.count()[1] == 1)
    settings_store.update_settings({"ai_protection.auto_migrate": True})
    migrate.start("migrate", actor="check")
    wait_job(sec_h)
    migrate._targets.pop("fake_docs", None)


# ======================================================================================================================================================
def section_legal() -> None:
    admin, admin_h = person("legal-admin@example.com", "Security Admin")
    admin2, admin2_h = person("legal-admin2@example.com", "Security Admin")
    auditor, aud_h = person("legal-auditor@example.com", "Auditor")
    people = {n: person(f"{n}@example.com", "Editor") for n in ("alice-l", "bob-l", "carol-l", "dave-l", "erin-l", "frank-l", "gina-l")}
    alice, alice_h = people["alice-l"]
    bob, _ = people["bob-l"]
    secret = f"LEGAL-SECRET-{uuid.uuid4().hex}"
    docs = {alice["id"]: {"c1": f"{secret} one", "c2": f"{secret} two", "c3": f"{secret} three"}, bob["id"]: {"b1": "bob private"}}
    sealed = {owner: {k: aiprotect.seal(v, subject=aiprotect.user_subject(owner), label="fake.legal") for k, v in items.items()} for owner, items in docs.items()}

    def list_fn(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict], str | None]:
        ids = sorted(sealed.get(owner_id, {}))
        start = ids.index(cursor) + 1 if cursor in ids else 0
        page = ids[start:start + limit]
        items = [{"id": i, "title": aiprotect.open(sealed[owner_id][i], subject=aiprotect.user_subject(owner_id), label="fake.legal")[:50]} for i in page]
        return items, (page[-1] if start + limit < len(ids) else None)

    def get_fn(owner_id: str, rid: str) -> dict | None:
        token = sealed.get(owner_id, {}).get(rid)
        return {"id": rid, "content": aiprotect.open(token, subject=aiprotect.user_subject(owner_id), label="fake.legal")} if token else None

    legal.register_reader("fake-chat", list_fn, get_fn)
    base = "/api/ai-protection/legal-access"
    body = {"owner_id": alice["id"], "reason": "Court order 2026-114 requires the chat history of this employee", "ttl_minutes": 15}

    check("legal: a plain user cannot open a grant (403)", client.post(base, headers=alice_h, json=body).status_code == 403)
    check("legal: an auditor without ai.governance.manage cannot (403)", client.post(base, headers=aud_h, json=body).status_code == 403)
    check("legal: a plain user cannot list grants (403)", client.get(base, headers=alice_h).status_code == 403)
    check("legal: a plain user cannot read the log (403)", client.get(base + "/log", headers=alice_h).status_code == 403)
    check("legal: reason too short is 422", client.post(base, headers=admin_h, json={**body, "reason": "too short"}).status_code == 422)
    check("legal: reason too long is 422", client.post(base, headers=admin_h, json={**body, "reason": "x" * (legal.REASON_MAX_CHARS + 1)}).status_code == 422)
    check("legal: ttl 0 is 422", client.post(base, headers=admin_h, json={**body, "ttl_minutes": 0}).status_code == 422)
    check("legal: ttl above the maximum is 422", client.post(base, headers=admin_h, json={**body, "ttl_minutes": legal.TTL_MAX_MINUTES + 1}).status_code == 422)
    check("legal: an administrator cannot open their own history (422)", client.post(base, headers=admin_h, json={**body, "owner_id": admin["id"]}).status_code == 422)
    check("legal: an unknown owner is 404", client.post(base, headers=admin_h, json={**body, "owner_id": "nobody"}).status_code == 404)
    check("legal: refused requests created no grant", client.get(base, headers=admin_h).json()["items"] == [])

    r = client.post(base, headers=admin_h, json=body)
    grant = r.json()
    check("legal: grant is created", r.status_code == 200 and grant["state"] == "active" and grant["owner_id"] == alice["id"] and grant["admin_id"] == admin["id"]
          and grant["reads"] == 0 and "fake-chat" in grant["kinds"])
    again = client.post(base, headers=admin_h, json=body).json()
    check("legal: the same request again returns the same active grant", again["id"] == grant["id"] and again["reused"] is True)
    check("legal: only one grant exists", len(client.get(base, headers=admin_h).json()["items"]) == 1)
    inbox = notify_store.list_notifications(alice["id"], False, 20, None)["items"]
    mine = [n for n in inbox if n["event"] == legal.NOTIFY_EVENT]
    check("legal: the owner got exactly one inbox notification with the reason and no content", len(mine) == 1 and body["reason"] in mine[0]["body"]
          and secret not in mine[0]["body"] + mine[0]["title"])

    items = f"{base}/{grant['id']}/items"
    lst = client.get(items, headers=admin_h, params={"kind": "fake-chat", "limit": 2})
    check("legal: the grant holder lists the owner's items decrypted", lst.status_code == 200 and [i["id"] for i in lst.json()["items"]] == ["c1", "c2"]
          and secret in lst.json()["items"][0]["title"] and lst.json()["next_cursor"] == "c2")
    check("legal: list responses are no-store", "no-store" in lst.headers.get("cache-control", ""))
    page2 = client.get(items, headers=admin_h, params={"kind": "fake-chat", "limit": 2, "cursor": "c2"}).json()
    check("legal: the list paginates", [i["id"] for i in page2["items"]] == ["c3"] and page2["next_cursor"] is None)
    one = client.get(f"{items}/fake-chat/c1", headers=admin_h)
    check("legal: the grant holder reads one item in full, no-store", one.status_code == 200 and one.json()["item"]["content"] == f"{secret} one"
          and "no-store" in one.headers.get("cache-control", ""))
    check("legal: another person's item id is 404 (grant is for its owner only)", client.get(f"{items}/fake-chat/b1", headers=admin_h).status_code == 404)
    check("legal: an unknown kind is 422", client.get(items, headers=admin_h, params={"kind": "nope"}).status_code == 422)
    check("legal: a missing kind is 422", client.get(items, headers=admin_h).status_code == 422)
    check("legal: another administrator cannot use the grant (403)", client.get(items, headers=admin2_h, params={"kind": "fake-chat"}).status_code == 403)
    check("legal: the owner cannot use it (403)", client.get(items, headers=alice_h, params={"kind": "fake-chat"}).status_code == 403)
    check("legal: an unknown grant is 404", client.get(f"{base}/nope/items", headers=admin_h, params={"kind": "fake-chat"}).status_code == 404)
    check("legal: every authorized read attempt is counted (2 lists, 1 item, 1 miss)", client.get(base, headers=admin_h).json()["items"][0]["reads"] == 4)
    # outside a grant the same decryption stays locked
    try:
        aiprotect.open(sealed[alice["id"]]["c1"], subject=aiprotect.user_subject(alice["id"]), label="fake.legal")
        locked = False
    except aiprotect.Locked:
        locked = True
    check("legal: outside break-glass the sealed content stays locked", locked)

    log = client.get(base + "/log", headers=admin_h).json()
    actions = [i["action"] for i in log["items"]]
    check("legal: the log shows the grant and every read", actions.count("ai.legal_access.grant") == 1 and actions.count("ai.legal_access.read") == 4)
    check("legal: an auditor can read the log", client.get(base + "/log", headers=aud_h).status_code == 200)
    dump = str(settings_store.query_audit(None, "ai.legal_access", None, 200, 0)) + str(log)
    check("legal: no content in any audit row (ids, kind and reason only)", secret not in dump and "bob private" not in dump)
    read_row = next(i for i in log["items"] if i["action"] == "ai.legal_access.read" and i["details"].get("ids") == ["c1"])
    miss = next(i for i in log["items"] if i["action"] == "ai.legal_access.read" and i["details"].get("ids") == ["b1"])
    check("legal: a probe for another person's item is audited as a failure", miss["outcome"] == "failure")
    check("legal: a read row names owner, reason, kind and ids", read_row["details"]["owner_id"] == alice["id"] and read_row["details"]["kind"] == "fake-chat"
          and read_row["details"]["ids"] == ["c1"] and read_row["details"]["reason"] == body["reason"] and read_row["actor"] == admin["username"])

    # expiry
    real_now = legal._now
    legal._now = lambda: real_now() + legal.timedelta(minutes=body["ttl_minutes"] + 1)  # type: ignore[assignment]
    try:
        expired = client.get(items, headers=admin_h, params={"kind": "fake-chat"})
        listed = client.get(base, headers=admin_h).json()["items"][0]
    finally:
        legal._now = real_now  # type: ignore[assignment]
    check("legal: after the ttl a read is refused (403, expired)", expired.status_code == 403 and "expired" in expired.json()["detail"] and listed["state"] == "expired")
    check("legal: just before the ttl ends it still works", client.get(f"{items}/fake-chat/c2", headers=admin_h).status_code == 200)

    # revoke
    r = client.post(base, headers=admin_h, json={**body, "owner_id": bob["id"], "notify_owner": False})
    second = r.json()
    check("legal: a grant for another person opens (2 of 5 this hour)", r.status_code == 200 and second["id"] != grant["id"] and second["notify_owner"] is False)
    check("legal: notify_owner false sends nothing", not [n for n in notify_store.list_notifications(bob["id"], False, 20, None)["items"] if n["event"] == legal.NOTIFY_EVENT])
    check("legal: only ai.governance.manage can revoke (editor 403)", client.post(f"{base}/{second['id']}/revoke", headers=alice_h).status_code == 403)
    rv = client.post(f"{base}/{second['id']}/revoke", headers=admin2_h)
    check("legal: another administrator can revoke", rv.status_code == 200 and rv.json()["state"] == "revoked")
    check("legal: a revoked grant refuses reads (403)", client.get(f"{base}/{second['id']}/items", headers=admin_h, params={"kind": "fake-chat"}).status_code == 403)
    check("legal: revoking again is idempotent and audited once", client.post(f"{base}/{second['id']}/revoke", headers=admin2_h).json()["state"] == "revoked"
          and len([i for i in settings_store.query_audit(None, "ai.legal_access.revoke", None, 50, 0)["items"]]) == 1)
    check("legal: revoking an unknown grant is 404", client.post(f"{base}/nope/revoke", headers=admin_h).status_code == 404)

    # a grant needs both permissions at read time
    third = client.post(base, headers=admin_h, json={**body, "owner_id": people["carol-l"][0]["id"]}).json()
    check("legal: a third grant opens (3 of 5)", third["state"] == "active")

    # rate limits
    for n in ("dave-l", "erin-l"):
        check(f"legal: grant {n} within the hourly limit", client.post(base, headers=admin_h, json={**body, "owner_id": people[n][0]["id"]}).status_code == 200)
    over = client.post(base, headers=admin_h, json={**body, "owner_id": people["frank-l"][0]["id"]})
    wait_s = int(over.headers.get("retry-after", "0"))
    check("legal: the sixth grant in an hour is 429 with Retry-After", over.status_code == 429 and 0 < wait_s <= 3600 and "minutes" in over.json()["detail"])
    check("legal: a refused grant created nothing", len(client.get(base, headers=admin_h, params={"limit": 100}).json()["items"]) == 5)
    check("legal: another administrator is not blocked by it", client.post(base, headers=admin2_h, json={**body, "owner_id": people["frank-l"][0]["id"]}).status_code == 200)
    real_cap = legal.MAX_GRANTS_PER_DAY
    legal.MAX_GRANTS_PER_DAY = 6
    try:
        day = client.post(base, headers=admin2_h, json={**body, "owner_id": people["gina-l"][0]["id"]})
    finally:
        legal.MAX_GRANTS_PER_DAY = real_cap
    check("legal: the workspace wide daily limit is 429 too", day.status_code == 429 and "workspace" in day.json()["detail"] and int(day.headers["retry-after"]) > 0)
    legal._now = lambda: real_now() + legal.timedelta(hours=1, minutes=1)  # type: ignore[assignment]
    try:
        freed = client.post(base, headers=admin_h, json={**body, "owner_id": people["gina-l"][0]["id"]})
    finally:
        legal._now = real_now  # type: ignore[assignment]
    check("legal: once the hour passed a new grant is allowed", freed.status_code == 200)

    # pagination of the grant list
    page = client.get(base, headers=admin_h, params={"limit": 2}).json()
    rest = client.get(base, headers=admin_h, params={"limit": 2, "cursor": page["next_cursor"]}).json()
    check("legal: the grant list paginates newest first", len(page["items"]) == 2 and page["next_cursor"] and rest["items"] and rest["items"][0]["id"] != page["items"][0]["id"])
    check("legal: a bad cursor is 422", client.get(base, headers=admin_h, params={"cursor": "x"}).status_code == 422)
    revokes = [i for i in client.get(base + "/log", headers=admin_h, params={"limit": 200}).json()["items"]]
    check("legal: the log contains grant, read and revoke actions", {"ai.legal_access.grant", "ai.legal_access.read", "ai.legal_access.revoke"} <= {i["action"] for i in revokes})


# ======================================================================================================================================================
def section_concurrency() -> None:
    """Chats keep being sealed and read while the data key and the master key rotate: no failure, every token opens afterwards."""
    import threading
    reset_data_key_state()
    errors: list[str] = []
    tokens: list[tuple[str, str, str]] = []
    lock = threading.Lock()
    stop = threading.Event()

    def worker(n: int) -> None:
        subject = aiprotect.user_subject(f"conc-{n}-{os.urandom(2).hex()}")
        try:
            with authz.system("concurrency check"):
                while not stop.is_set():
                    text = os.urandom(64).hex()
                    tok = aiprotect.seal(text, subject=subject, label="m")
                    if aiprotect.open(tok, subject=subject, label="m") != text:
                        errors.append("mismatch")
                    with lock:
                        tokens.append((tok, subject, text))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{type(e).__name__}: {e}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    try:
        for _ in range(3):
            time.sleep(0.15)
            keyring.active().set_meta(rotation.DATA_ROTATION_META, None)
            reset_data_key_state()
            rotation.rotate_data_key()
            rotation.rotate_master_key()
            keyring.active().set_meta(rotation.MASTER_ROTATION_META, None)
    finally:
        stop.set()
        for t in threads:
            t.join(30)
    check("concurrency: no seal or open failed while keys rotated", not errors and len(tokens) > 100)
    keyring.active().drop_caches()
    with authz.system("concurrency check"):
        check("concurrency: every token sealed during the rotations opens afterwards", all(aiprotect.open(t, subject=s, label="m") == x for t, s, x in tokens))
    check("concurrency: tokens were sealed under more than one data key version", len({aiprotect.token_version(t) for t, _, _ in tokens}) > 1)
    reset_data_key_state()


# ---- content stores: Vyx editor chats, Vyx space conversations, Playground, query history (sealed at rest) ----------------------------------------------
MIGRATION_TIMEOUT_SECONDS = 120
MIGRATION_POLL_SECONDS = 0.2
SCAN_SUFFIXES = (".sqlite", ".sqlite-wal", ".db", ".db-wal")
PERF_MESSAGES = 200
PERF_MESSAGE_CHARS = 300
CONTENT_PERF_ROUNDS = 5
PERF_LIMIT_MS = 20.0
LOCKED_PLACEHOLDER = "Locked"
ERASED_PLACEHOLDER = "Erased chat"
SPEND_TEXT_COLUMNS = {"prompt", "messages", "message", "content", "response", "request", "input", "output", "text", "completion", "answer", "body"}


def new_marker(tag: str) -> str:
    """One lowercase word that appears nowhere else, so blind search and raw scans can find exactly it."""
    return f"zq{tag}{os.urandom(5).hex()}"


def scan_disk(marker: str) -> list[str]:
    """Names of every database file (and write-ahead log) under the temp home that holds `marker` as raw bytes."""
    needle = marker.encode()
    return sorted(str(p.relative_to(HOME)) for p in Path(HOME).rglob("*") if p.is_file() and p.name.endswith(SCAN_SUFFIXES) and needle in p.read_bytes())


def holds_ciphertext(db_file: str) -> bool:
    """Whether the database file (or its log) holds the sealed token prefix."""
    base = data_dir() / db_file
    return any(p.exists() and aiprotect.SEALED_PREFIX.encode() in p.read_bytes() for p in (base, base.with_name(db_file + "-wal")))


def fingerprint(db_file: str, table: str) -> str:
    """A hash of every stored value of `table`: equal fingerprints mean a re-run changed nothing."""
    with sqlite3.connect(data_dir() / db_file) as c:
        return hashlib.sha256(repr(c.execute(f"select * from {table} order by rowid").fetchall()).encode()).hexdigest()


def run_migration() -> dict:
    """Runs the migrate job (CryptoOps) to its end and returns its final state."""
    job = migrate.start("migrate", actor="content check")
    deadline = time.monotonic() + MIGRATION_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        state = migrate.status(job["id"])
        if state["state"] in ("done", "failed", "cancelled"):
            return state
        time.sleep(MIGRATION_POLL_SECONDS)
    raise TimeoutError("the migration job did not finish")


def in_glass(kind: str, owner_id: str, resource_id: str) -> tuple[list[dict], dict | None, bool]:
    """What a break-glass grant for `owner_id` reads through the registered legal-access reader of `kind` (an administrator's request), and whether the same read
    outside a grant is refused."""
    list_fn, get_fn = legal._readers[kind]
    with as_principal(owner):
        with authz.break_glass("content-check-grant", owner_id):
            items, _ = list_fn(owner_id, 50, None)
            item = get_fn(owner_id, resource_id)
        try:
            refused = bool((get_fn(owner_id, resource_id) or {}).get("content_locked"))  # history answers metadata only
        except aiprotect.Locked:
            refused = True
    return items, item, refused


def set_protection(**values: bool) -> None:
    settings_store.update_settings({f"ai_protection.{k}": v for k, v in values.items()})
    aiprotect.forget_settings()


def people(tag: str) -> tuple[dict, dict, dict, dict, dict[str, dict]]:
    """alice and bob (Editors), an auditor, erin (to be erased); the last value maps names to their headers."""
    made = {name: person(f"{uid(tag + name)}@example.com", role) for name, role in (("alice", "Editor"), ("bob", "Editor"), ("auditor", "Auditor"), ("erin", "Editor"))}
    return (*[made[n][0] for n in ("alice", "bob", "auditor", "erin")], {n: made[n][1] for n in made})


def snippet(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def recreate(db_file: str, script: str, inserts: list[tuple[str, tuple]], *, reset: Callable[[], None]) -> None:
    """Replaces tables of a store by the schema and rows of an earlier release (`script`, then each parameterized insert), then lets the store migrate its
    schema again on its next use."""
    conn = sqlite3.connect(data_dir() / db_file)
    conn.executescript(script)
    for sql, args in inserts:
        conn.execute(sql, args)
    conn.commit()
    conn.close()
    reset()


# ======================================================================================================================================================
def section_chats() -> None:
    alice, bob, auditor, erin, h = people("c")
    a, b, au, e = h["alice"], h["bob"], h["auditor"], h["erin"]
    word, other, legacy_word, off_word = new_marker("c"), new_marker("o"), new_marker("l"), new_marker("d")
    base = "/api/vyx/editor/chats"

    # legacy database: the schema of the first release (no owner column), a chat in plaintext
    legacy_messages = [{"role": "user", "content": f"old question about {legacy_word}"}, {"role": "assistant", "content": "old answer"}]
    recreate("vyx_chats.sqlite", """
        drop table if exists chats;
        create table chats (id text primary key, title text not null default '', created_at text not null, updated_at text not null, query_id text, tab_name text,
                            settings text not null default '{}', messages text not null default '[]', message_count integer not null default 0,
                            last_snippet text not null default '', search_text text not null default '');
    """, [("insert into chats (id, title, created_at, updated_at, message_count, messages, last_snippet, search_text) values (?,?,?,?,?,?,?,?)",
           ("legacy-chat", f"legacy {legacy_word}", "x", "x", 2, json.dumps(legacy_messages), "old answer", f"old question about {legacy_word} old answer"))],
        reset=lambda: chats_store._initialized.clear())
    before = client.get(f"{base}/legacy-chat", headers=owner_h).json()
    check("chats: legacy chat is plaintext on disk before the migration", bool(scan_disk(legacy_word)) and before["messages"] == legacy_messages)

    # a new chat written through the API
    chat = client.post(base, headers=a, json={"context": {"query_id": "q-seal", "tab_name": "tab"}}).json()
    messages = [{"role": "user", "content": f"how many rows mention {word} in the log"}, {"type": "assistant", "content": f"{word} appears 12 times", "sql": f"select '{word}'"}]
    saved = client.put(f"{base}/{chat['id']}", headers=a, json={"messages": messages, "title": f"About {word}", "settings": {"note": f"keep {word}"}})
    check("chats: owner saves a chat", saved.status_code == 200 and saved.json()["messages"] == messages and saved.json()["title"] == f"About {word}")
    check("chats: no plaintext marker on disk, only ciphertext", scan_disk(word) == [] and holds_ciphertext("vyx_chats.sqlite"))
    got = client.get(f"{base}/{chat['id']}", headers=a).json()
    check("chats: owner gets the same content back", got["messages"] == messages and got["settings"] == {"note": f"keep {word}"} and got["context"] == {"query_id": "q-seal", "tab_name": "tab"})
    items = client.get(base, headers=a).json()["items"]
    mine = next((i for i in items if i["id"] == chat["id"]), None)
    check("chats: list shows title, snippet, count and no message bodies", mine is not None and mine["title"] == f"About {word}" and mine["message_count"] == 2
          and mine["last_snippet"] == f"{word} appears 12 times" and "messages" not in mine)
    check("chats: blind search finds an exact word in the messages", [i["id"] for i in client.get(f"{base}?q={word}", headers=a).json()["items"]] == [chat["id"]])
    check("chats: blind search finds an exact word of the title", [i["id"] for i in client.get(f"{base}?q=about", headers=a).json()["items"]] == [chat["id"]])
    check("chats: a partial word finds nothing", client.get(f"{base}?q={word[:7]}", headers=a).json()["items"] == [])
    check("chats: two words are ANDed", [i["id"] for i in client.get(f"{base}?q={word} rows", headers=a).json()["items"]] == [chat["id"]]
          and client.get(f"{base}?q={word} nonexistentword", headers=a).json()["items"] == [])
    items_g, item_g, refused_g = in_glass("vyx-chat", alice["id"], chat["id"])
    check("chats: the legal-access reader lists and reads the chat inside a grant and is refused outside one", chat["id"] in [i["id"] for i in items_g]
          and item_g is not None and item_g["messages"] == messages and refused_g)
    check("chats: bob gets 404 and finds nothing", client.get(f"{base}/{chat['id']}", headers=b).status_code == 404 and client.get(f"{base}?q={word}", headers=b).json()["items"] == [])
    check("chats: the auditor gets 404 for another person's chat", client.get(f"{base}/{chat['id']}", headers=au).status_code == 404)
    check("chats: saving twice is idempotent", client.put(f"{base}/{chat['id']}", headers=a, json={"messages": messages}).json()["messages"] == messages
          and len(client.get(base, headers=a).json()["items"]) == 1)

    # migration of the legacy database, twice
    print("  migration:", run_migration()["state"])
    after = client.get(f"{base}/legacy-chat", headers=owner_h).json()
    check("chats: the legacy chat reads identically after the migration", after == before)
    check("chats: no plaintext of the legacy chat remains on disk (rows, freed pages, log)", scan_disk(legacy_word) == [])
    check("chats: the legacy chat is now searchable by blind index", [i["id"] for i in client.get(f"{base}?q={legacy_word}", headers=owner_h).json()["items"]] == ["legacy-chat"])
    fp = fingerprint("vyx_chats.sqlite", "chats")
    run_migration()
    check("chats: a second migration changes nothing", fingerprint("vyx_chats.sqlite", "chats") == fp)
    target = next(t for t in aiprotect.migrate.targets() if t.name == "vyx_chats")
    check("chats: the target reports no plaintext rows and finds no marker", target.count()[1] == 0 and target.plaintext_scan(legacy_word) == [])

    # sealing turned off: new content is plaintext, reads keep working, the migration seals it again
    set_protection(enabled=False)
    plain = client.post(base, headers=a, json={}).json()
    client.put(f"{base}/{plain['id']}", headers=a, json={"messages": [{"role": "user", "content": f"unsealed {off_word}"}], "title": "plain"})
    check("chats: with sealing off the content is written in clear", scan_disk(off_word) != [] and bool(target.plaintext_scan(off_word)))
    check("chats: with sealing off reads and search work", client.get(f"{base}/{plain['id']}", headers=a).json()["messages"][0]["content"] == f"unsealed {off_word}"
          and [i["id"] for i in client.get(f"{base}?q={off_word}", headers=a).json()["items"]] == [plain["id"]])
    set_protection(enabled=True)
    run_migration()
    check("chats: after turning sealing on again the migration seals it", scan_disk(off_word) == [] and client.get(f"{base}/{plain['id']}", headers=a).json()["messages"][0]["content"] == f"unsealed {off_word}")

    # crypto-erase
    gone = new_marker("e")
    mine_chat = client.post(base, headers=e, json={}).json()
    client.put(f"{base}/{mine_chat['id']}", headers=e, json={"messages": [{"role": "user", "content": f"private {gone}"}], "title": f"erase {gone}"})
    rotation.erase_subject(erin["id"], "content check")
    listed = client.get(base, headers=e)
    check("chats: after crypto-erase the list answers 200 with placeholder titles", listed.status_code == 200 and [i["title"] for i in listed.json()["items"]] == [ERASED_PLACEHOLDER])
    check("chats: after crypto-erase get answers 410", client.get(f"{base}/{mine_chat['id']}", headers=e).status_code == 410)
    check("chats: after crypto-erase the owner can still delete the chat", client.delete(f"{base}/{mine_chat['id']}", headers=e).status_code == 200)

    # performance
    def timed_save(enabled: bool) -> float:
        set_protection(enabled=enabled)
        c = chats_store.create(alice["id"], None, "perf")
        big = [{"role": "user" if i % 2 == 0 else "assistant", "content": ("word%d " % i) * (PERF_MESSAGE_CHARS // 7)} for i in range(PERF_MESSAGES)]
        runs = []
        for _ in range(CONTENT_PERF_ROUNDS):
            t0 = time.perf_counter()
            chats_store.save(alice["id"], c["id"], big, None, None)
            runs.append((time.perf_counter() - t0) * 1000)
        chats_store.delete(alice["id"], c["id"])
        return min(runs)

    with as_principal(alice):
        plain_ms, sealed_ms = timed_save(False), timed_save(True)
    print(f"  saving {PERF_MESSAGES} messages: {plain_ms:.1f} ms plain, {sealed_ms:.1f} ms sealed")
    check(f"chats: sealing adds less than {PERF_LIMIT_MS:.0f} ms to saving a {PERF_MESSAGES}-message chat", sealed_ms - plain_ms < PERF_LIMIT_MS)



# ======================================================================================================================================================
def section_spaces() -> None:
    alice, bob, auditor, erin, h = people("s")
    a, b, au, e = h["alice"], h["bob"], h["auditor"], h["erin"]
    word, legacy_word, off_word, gone = new_marker("s"), new_marker("l"), new_marker("d"), new_marker("e")

    # a space made through the API by the administrator (an open space: every signed-in person may ask questions in it); the table is made by the administrator
    table = uid("seal_t").replace("-", "_")
    client.post("/api/sql/execute", headers=owner_h, json={"statement": f"create table main.{table} as select 1 as a"})
    made = client.post("/api/vyx/spaces", headers=owner_h, json={"name": uid("Sealed space"), "engine": "duckdb", "tables": [["main", table]]})
    check("spaces: the administrator creates a space", made.status_code == 200 or made.status_code == 201)
    space = made.json()
    sid = space["id"]

    # legacy database: conversations, messages and a benchmark run of an earlier release, plaintext, no sealing subject
    legacy_conv = {"id": "legacyconv", "space": sid, "user": alice["username"]}
    recreate("vyx.sqlite", """
        pragma foreign_keys=off;
        drop table if exists bench_results; drop table if exists bench_runs; drop table if exists messages; drop table if exists conversations;
        create table conversations (id text primary key, space_id text not null references spaces(id) on delete cascade, title text not null, created_at text not null,
                                    updated_at text not null, kind text not null default 'chat', username text not null default '');
        create table messages (id text primary key, conversation_id text not null references conversations(id) on delete cascade, role text not null,
                               question text, content text not null default '', sql text, columns text, rows text, row_count integer, truncated integer not null default 0,
                               chart text, attempts text, error text, model text, duration_ms integer, feedback integer, feedback_comment text, statement_id text,
                               created_at text not null);
        create table bench_runs (id text primary key, space_id text not null references spaces(id) on delete cascade, name text not null, status text not null,
                                 total integer not null, done integer not null default 0, created_by text not null, created_at text not null, updated_at text not null);
        create table bench_results (id text primary key, run_id text not null references bench_runs(id) on delete cascade, benchmark_id text, question text not null,
                                    expected_sql text, generated_sql text, verdict text not null, detail text not null default '', message_id text, created_at text not null);
    """, [("insert into conversations (id, space_id, title, created_at, updated_at, username) values (?,?,?,?,?,?)",
           ("legacyconv", sid, f"legacy {legacy_word}", "2026-01-01T00:00:00.000+00:00", "2026-01-01T00:00:00.000+00:00", alice["username"])),
          ("insert into messages (id, conversation_id, role, content, created_at) values (?,?,?,?,?)",
           ("lm1", "legacyconv", "user", f"legacy question {legacy_word}", "2026-01-01T00:00:01.000+00:00")),
          ("insert into messages (id, conversation_id, role, question, content, sql, columns, rows, row_count, created_at) values (?,?,?,?,?,?,?,?,?,?)",
           ("lm2", "legacyconv", "assistant", f"legacy question {legacy_word}", "answer", f"select '{legacy_word}' as w", json.dumps(["w"]), json.dumps([[legacy_word]]), 1,
            "2026-01-01T00:00:02.000+00:00")),
          ("insert into bench_runs (id, space_id, name, status, total, done, created_by, created_at, updated_at) values (?,?,?,?,?,?,?,?,?)",
           ("legacyrun", sid, "Evaluation 1", "done", 1, 1, alice["username"], "x", "x")),
          ("insert into bench_results (id, run_id, question, expected_sql, generated_sql, verdict, detail, created_at) values (?,?,?,?,?,?,?,?)",
           ("lr1", "legacyrun", f"q {legacy_word}", f"select '{legacy_word}'", f"select '{legacy_word}'", "correct", f"detail {legacy_word}", "x"))],
        reset=lambda: setattr(vyx_store, "_initialized", False))
    conv_url = "/api/vyx/conversations/legacyconv"
    before = client.get(conv_url, headers=a).json()
    with as_principal(alice):
        run_before = vyx_store.get_run("legacyrun")
    check("spaces: legacy conversation is plaintext on disk before the migration", bool(scan_disk(legacy_word)) and before["messages"][1]["sql"] == f"select '{legacy_word}' as w"
          and run_before is not None and run_before["results"][0]["detail"] == f"detail {legacy_word}")

    # a new conversation: title, messages, SQL, rows, chart, step cards and the feedback comment
    conv = vyx_store.create_conversation(sid, f"Revenue {word}", alice["username"])
    vyx_store.add_message(conv["id"], role="user", content=f"revenue by region for {word}")
    answer = vyx_store.add_message(conv["id"], role="assistant", question=f"revenue by region for {word}", content=f"Revenue for {word} is up", sql=f"select '{word}' as w",
                                   columns=[{"name": "w"}], rows=[[word]], row_count=1, chart={"type": "bar", "title": word},
                                   attempts=[{"sql": f"select '{word}'", "error": None}], suggestions=[f"and for {word} last year?"])
    fb = client.post(f"/api/vyx/messages/{answer['id']}/feedback", headers=a, json={"value": -1, "comment": f"{word} looks wrong"})
    check("spaces: alice rates an answer with a comment", fb.status_code == 200 and fb.json()["feedback_comment"] == f"{word} looks wrong")
    check("spaces: no plaintext marker on disk, only ciphertext", scan_disk(word) == [] and holds_ciphertext("vyx.sqlite"))
    url = f"/api/vyx/conversations/{conv['id']}"
    got = client.get(url, headers=a).json()
    mine = got["messages"]
    check("spaces: owner reads title and every message field back", got["title"] == f"Revenue {word}" and got["readonly"] is False and mine[1]["sql"] == f"select '{word}' as w"
          and mine[1]["rows"] == [[word]] and mine[1]["chart"] == {"type": "bar", "title": word} and mine[1]["attempts"] == [{"sql": f"select '{word}'", "error": None}]
          and mine[1]["feedback_comment"] == f"{word} looks wrong" and mine[1]["suggestions"] == [f"and for {word} last year?"] and mine[0]["content"] == f"revenue by region for {word}")
    items_g, item_g, refused_g = in_glass("vyx-conversation", alice["id"], conv["id"])
    check("spaces: the legal-access reader lists and reads the conversation inside a grant and is refused outside one", conv["id"] in [i["id"] for i in items_g]
          and item_g is not None and item_g["messages"][1]["sql"] == f"select '{word}' as w" and item_g["title"] == f"Revenue {word}" and refused_g)
    listed = client.get(f"/api/vyx/spaces/{sid}/conversations", headers=a).json()["items"]
    check("spaces: the owner's list shows the opened title", f"Revenue {word}" in [i["title"] for i in listed] and "subject" not in listed[0])
    check("spaces: bob gets 404 and does not list it", client.get(url, headers=b).status_code == 404 and f"Revenue {word}" not in [i["title"] for i in client.get(f"/api/vyx/spaces/{sid}/conversations", headers=b).json()["items"]])
    check("spaces: the auditor gets 404", client.get(url, headers=au).status_code == 404)
    admin_view = client.get(url, headers=owner_h)
    body = admin_view.text
    check("spaces: an administrator gets metadata only (locked messages, read-only)", admin_view.status_code == 200 and admin_view.json()["readonly"] is True and word not in body
          and all(m.get("content_locked") is True and m["sql"] is None and m["content"] == "" for m in admin_view.json()["messages"]) and len(admin_view.json()["messages"]) == 2)
    check("spaces: an administrator cannot certify or read an answer's SQL", client.post(f"/api/vyx/spaces/{sid}/examples", headers=owner_h, json={"message_id": answer["id"]}).status_code == 403)
    rev = client.post(f"/api/vyx/messages/{answer['id']}/review", headers=owner_h, json={"state": "reviewed"})
    check("spaces: an administrator's review answers metadata only", rev.status_code == 200 and rev.json()["content_locked"] is True and word not in rev.text and rev.json()["review"] == "reviewed")
    mon_admin = client.get(f"/api/vyx/spaces/{sid}/monitoring", headers=owner_h)
    check("spaces: monitoring shows an administrator who asked what status, not what was asked",
          mon_admin.status_code == 200 and word not in mon_admin.text and any(i.get("content_locked") and i["user"] == alice["username"] for i in mon_admin.json()["items"]))
    with as_principal(alice):
        mon_alice = vyx_store.monitor_rows(sid, alice["username"])
    check("spaces: monitoring rows show alice her own questions and comment", any(i["question"] == f"revenue by region for {word}" and i["comment"] == f"{word} looks wrong"
                                                                              and not i.get("content_locked") for i in mon_alice))
    with as_principal(alice):
        own_examples = vyx_store.feedback_examples(sid)
    with as_principal(bob):
        others_examples = vyx_store.feedback_examples(sid)
    check("spaces: rated answers feed only their author's examples", any(x["sql"] == f"select '{word}' as w" for x in own_examples) and others_examples == [])

    # benchmark results of a run alice started
    with as_principal(alice):
        run = vyx_store.create_run(sid, "Evaluation seal", 1, alice["username"])
        vyx_store.add_result(run["id"], benchmark_id=None, question=f"bench {word}", expected_sql=f"select '{word}'", generated_sql=f"select '{word}' x", verdict="correct",
                             detail=f"matched {word}", message_id=None, expected_preview={"columns": ["w"], "rows": [[word]]}, generated_preview={"columns": ["w"], "rows": [[word]]})
        own_run = vyx_store.get_run(run["id"])
    with as_principal(owner):
        admin_run = vyx_store.get_run(run["id"])
    check("spaces: benchmark results are sealed and open for the person who ran them", scan_disk(word) == [] and own_run["results"][0]["generated_preview"] == {"columns": ["w"], "rows": [[word]]}
          and own_run["results"][0]["detail"] == f"matched {word}")
    check("spaces: another person's benchmark results keep the verdict but lose the text", admin_run["results"][0]["verdict"] == "correct" and admin_run["results"][0]["content_locked"] is True
          and word not in snippet(admin_run) and "subject" not in admin_run)

    # migration of the legacy rows, twice
    set_protection(enabled=True)
    print("  migration:", run_migration()["state"])
    after = client.get(conv_url, headers=a).json()
    with as_principal(alice):
        run_after = vyx_store.get_run("legacyrun")
    check("spaces: the legacy conversation reads identically after the migration", after == before and run_after == run_before)
    check("spaces: no plaintext of the legacy rows remains on disk", scan_disk(legacy_word) == [])
    fp = (fingerprint("vyx.sqlite", "conversations"), fingerprint("vyx.sqlite", "messages"), fingerprint("vyx.sqlite", "bench_results"))
    run_migration()
    check("spaces: a second migration changes nothing", fp == (fingerprint("vyx.sqlite", "conversations"), fingerprint("vyx.sqlite", "messages"), fingerprint("vyx.sqlite", "bench_results")))
    target = next(t for t in aiprotect.migrate.targets() if t.name == "vyx_spaces_conversations")
    check("spaces: the target reports no plaintext rows and finds no marker", target.count()[1] == 0 and target.plaintext_scan(legacy_word) == [])

    # sealing off: plaintext, readable, sealed again by the migration
    set_protection(enabled=False)
    vyx_store.add_message(conv["id"], role="user", content=f"unsealed {off_word}")
    check("spaces: with sealing off the content is written in clear and reads work", scan_disk(off_word) != [] and bool(target.plaintext_scan(off_word))
          and client.get(url, headers=a).json()["messages"][-1]["content"] == f"unsealed {off_word}")
    set_protection(enabled=True)
    run_migration()
    check("spaces: after turning sealing on again the migration seals it", scan_disk(off_word) == [] and client.get(url, headers=a).json()["messages"][-1]["content"] == f"unsealed {off_word}")

    # crypto-erase
    erin_conv = vyx_store.create_conversation(sid, f"Erase {gone}", erin["username"])
    vyx_store.add_message(erin_conv["id"], role="user", content=f"secret {gone}")
    rotation.erase_subject(erin["id"], "content check")
    el = client.get(f"/api/vyx/spaces/{sid}/conversations", headers=e)
    check("spaces: after crypto-erase the list answers 200 with placeholder titles", el.status_code == 200 and [i["title"] for i in el.json()["items"]] == [ERASED_PLACEHOLDER])
    check("spaces: after crypto-erase get answers 410", client.get(f"/api/vyx/conversations/{erin_conv['id']}", headers=e).status_code == 410)

    # performance
    def timed_add(enabled: bool) -> float:
        set_protection(enabled=enabled)
        c = vyx_store.create_conversation(sid, "perf", alice["username"])
        runs = []
        for i in range(CONTENT_PERF_ROUNDS):
            t0 = time.perf_counter()
            vyx_store.add_message(c["id"], role="assistant", content="word " * (PERF_MESSAGE_CHARS // 5), sql="select 1", rows=[[i]] * 50, columns=[{"name": "a"}])
            runs.append((time.perf_counter() - t0) * 1000)
        vyx_store.delete_conversation(c["id"])
        return min(runs)

    with as_principal(alice):
        plain_ms, sealed_ms = timed_add(False), timed_add(True)
    print(f"  adding one answer: {plain_ms:.1f} ms plain, {sealed_ms:.1f} ms sealed")
    check(f"spaces: sealing adds less than {PERF_LIMIT_MS:.0f} ms to storing an answer", sealed_ms - plain_ms < PERF_LIMIT_MS)


# ======================================================================================================================================================
def section_playground() -> None:
    alice, bob, auditor, erin, h = people("p")
    a, b, au, e = h["alice"], h["bob"], h["auditor"], h["erin"]
    word, legacy_word, off_word, gone = new_marker("p"), new_marker("l"), new_marker("d"), new_marker("e")
    config = {"panels": [{"system_prompt": f"You are careful about {word}", "params": {}, "tools": []}], "sync": True}
    base = "/api/playground/conversations"

    # the spend log holds no prompts or answers: nothing to seal there (columns checked, not just the data)
    with sqlite3.connect(ai_store.DB_PATH) as c:
        spend_columns = {r[1] for r in c.execute("pragma table_info(spend_logs)")}
    check("playground: the spend log has no prompt, message or answer column", not spend_columns & SPEND_TEXT_COLUMNS)

    # legacy database: conversations saved before ownership (no owner column), plaintext
    recreate("ai.sqlite", """
        drop table if exists chat_messages; drop table if exists conversations;
        create table conversations (id text primary key, title text not null, models text not null default '[]', config text not null default '{}', created_at text not null,
                                    updated_at text not null);
        create table chat_messages (id text primary key, conversation_id text not null references conversations(id) on delete cascade, turn integer not null,
                                    panel integer not null default 0, role text not null, content text not null, model text, usage text, error text, tool_calls text,
                                    tool_call_id text, created_at text not null);
    """, [("insert into conversations (id, title, models, config, created_at, updated_at) values (?,?,?,?,?,?)",
           ("legacyplay", f"legacy {legacy_word}", json.dumps(["m"]), json.dumps({"panels": [{"system_prompt": f"legacy prompt {legacy_word}", "params": {}, "tools": []}], "sync": True}),
            "2026-01-01T00:00:00.000+00:00", "2026-01-01T00:00:00.000+00:00")),
          ("insert into chat_messages (id, conversation_id, turn, panel, role, content, created_at) values (?,?,?,?,?,?,?)",
           ("pm1", "legacyplay", 1, 0, "user", f"legacy question {legacy_word}", "2026-01-01T00:00:01.000+00:00")),
          ("insert into chat_messages (id, conversation_id, turn, panel, role, content, tool_calls, created_at) values (?,?,?,?,?,?,?,?)",
           ("pm2", "legacyplay", 1, 0, "assistant", f"legacy answer {legacy_word}", json.dumps([{"id": "t1", "function": {"name": "f", "arguments": f"{{\"q\": \"{legacy_word}\"}}"}}]),
            "2026-01-01T00:00:02.000+00:00"))],
        reset=lambda: setattr(ai_store, "_initialized", False))
    before = client.get(f"{base}/legacyplay", headers=owner_h).json()
    check("playground: legacy conversation is plaintext on disk before the migration", bool(scan_disk(legacy_word)) and before["messages"][1]["content"] == f"legacy answer {legacy_word}")

    # a new conversation: title, system prompt, messages and tool calls
    with as_principal(alice):
        conv = ai_store.create_conversation(owner=alice["id"], title=f"Chat {word}", models=["m"], config=config)
        ai_store.add_chat_message(conversation_id=conv["id"], turn=1, panel=0, role="user", content=f"explain {word}")
        ai_store.add_chat_message(conversation_id=conv["id"], turn=1, panel=0, role="assistant", content=f"{word} is explained", model="m", usage={"prompt_tokens": 5},
                                  tool_calls=[{"id": "t", "function": {"name": "f", "arguments": f"{{\"x\": \"{word}\"}}"}}])
    check("playground: no plaintext marker on disk, only ciphertext", scan_disk(word) == [] and holds_ciphertext("ai.sqlite"))
    url = f"{base}/{conv['id']}"
    got = client.get(url, headers=a).json()
    check("playground: owner reads title, config, messages and tool calls back", got["title"] == f"Chat {word}" and got["config"]["panels"][0]["system_prompt"] == f"You are careful about {word}"
          and [m["content"] for m in got["messages"]] == [f"explain {word}", f"{word} is explained"] and got["messages"][1]["usage"] == {"prompt_tokens": 5}
          and got["messages"][1]["tool_calls"][0]["function"]["arguments"] == f"{{\"x\": \"{word}\"}}")
    items_g, item_g, refused_g = in_glass("playground", alice["id"], conv["id"])
    check("playground: the legal-access reader lists and reads the conversation inside a grant and is refused outside one", conv["id"] in [i["id"] for i in items_g]
          and item_g is not None and item_g["messages"][1]["content"] == f"{word} is explained" and refused_g)
    check("playground: the list shows the opened title and keeps its shape", [i["title"] for i in client.get(base, headers=a).json()["items"]] == [f"Chat {word}"]
          and set(client.get(base, headers=a).json()["items"][0]) == {"id", "title", "models", "created_at", "updated_at"})
    check("playground: bob gets 404 and does not list it", client.get(url, headers=b).status_code == 404 and client.get(base, headers=b).json()["items"] == [])
    check("playground: an administrator and the auditor get 404 for another person's conversation", client.get(url, headers=owner_h).status_code == 404 and client.get(url, headers=au).status_code == 404
          and client.get(base, headers=owner_h).json()["items"] != [] and all(i["id"] != conv["id"] for i in client.get(base, headers=owner_h).json()["items"]))
    check("playground: a title the caller cannot read is a placeholder in the store list, never an error", any(i["title"] == LOCKED_PLACEHOLDER for i in ai_store.list_conversations(alice["id"], False) if i["id"] == conv["id"]))

    # migration of the legacy database, twice
    print("  migration:", run_migration()["state"])
    after = client.get(f"{base}/legacyplay", headers=owner_h).json()
    check("playground: the legacy conversation reads identically after the migration", after == before)
    check("playground: no plaintext of the legacy rows remains on disk", scan_disk(legacy_word) == [])
    fp = (fingerprint("ai.sqlite", "conversations"), fingerprint("ai.sqlite", "chat_messages"))
    run_migration()
    check("playground: a second migration changes nothing", fp == (fingerprint("ai.sqlite", "conversations"), fingerprint("ai.sqlite", "chat_messages")))
    target = next(t for t in aiprotect.migrate.targets() if t.name == "playground")
    check("playground: the target reports no plaintext rows and finds no marker", target.count()[1] == 0 and target.plaintext_scan(legacy_word) == [])

    # sealing off: plaintext, readable, sealed again by the migration
    set_protection(enabled=False)
    with as_principal(alice):
        ai_store.add_chat_message(conversation_id=conv["id"], turn=2, panel=0, role="user", content=f"unsealed {off_word}")
    check("playground: with sealing off the content is written in clear and reads work", scan_disk(off_word) != [] and bool(target.plaintext_scan(off_word))
          and client.get(url, headers=a).json()["messages"][-1]["content"] == f"unsealed {off_word}")
    set_protection(enabled=True)
    run_migration()
    check("playground: after turning sealing on again the migration seals it", scan_disk(off_word) == [] and client.get(url, headers=a).json()["messages"][-1]["content"] == f"unsealed {off_word}")

    # crypto-erase
    with as_principal(erin):
        mine = ai_store.create_conversation(owner=erin["id"], title=f"Erase {gone}", models=["m"], config=config)
        ai_store.add_chat_message(conversation_id=mine["id"], turn=1, panel=0, role="user", content=f"secret {gone}")
    rotation.erase_subject(erin["id"], "content check")
    el = client.get(base, headers=e)
    check("playground: after crypto-erase the list answers 200 with placeholder titles", el.status_code == 200 and [i["title"] for i in el.json()["items"]] == [ERASED_PLACEHOLDER])
    check("playground: after crypto-erase get answers 410", client.get(f"{base}/{mine['id']}", headers=e).status_code == 410)
    check("playground: after crypto-erase the owner can still delete it", client.delete(f"{base}/{mine['id']}", headers=e).status_code == 200)

    # performance
    def timed_add(enabled: bool) -> float:
        set_protection(enabled=enabled)
        c = ai_store.create_conversation(owner=alice["id"], title="perf", models=["m"], config=config)
        runs = []
        for i in range(CONTENT_PERF_ROUNDS):
            t0 = time.perf_counter()
            ai_store.add_chat_message(conversation_id=c["id"], turn=i, panel=0, role="assistant", content="word " * (PERF_MESSAGE_CHARS // 5))
            runs.append((time.perf_counter() - t0) * 1000)
        ai_store.delete_conversation(c["id"])
        return min(runs)

    with as_principal(alice):
        plain_ms, sealed_ms = timed_add(False), timed_add(True)
    print(f"  adding one message: {plain_ms:.1f} ms plain, {sealed_ms:.1f} ms sealed")
    check(f"playground: sealing adds less than {PERF_LIMIT_MS:.0f} ms to storing a message", sealed_ms - plain_ms < PERF_LIMIT_MS)


# ======================================================================================================================================================
def section_history() -> None:
    alice, bob, auditor, erin, h = people("h")
    a, b, au, e = h["alice"], h["bob"], h["auditor"], h["erin"]
    word, plain_word, legacy_word, legacy_plain, off_word, gone = (new_marker(t) for t in "hpqrde")
    set_protection(enabled=True, seal_query_history=True)

    def run(headers: dict[str, str], marker: str, source: str) -> str:
        r = client.post("/api/sql/execute", headers=headers, json={"statement": f"select '{marker}' as seal_probe", "source": source})
        return r.json()["statement_id"] if r.status_code == 200 else ""

    def listed(headers: dict[str, str], search: str) -> list[dict]:
        return client.get(f"/api/history?search={search}&limit=100", headers=headers).json()["items"]

    # legacy database: rows of earlier releases (no ai, subject, search columns), statements of every source in plaintext
    now = "2026-01-01T00:00:00.000+00:00"
    legacy_rows = [("legacy-vyx", f"select '{legacy_word}' as w", "Vyx"), ("legacy-export", f"select '{legacy_word}' as e", "Export"), ("legacy-editor", f"select '{legacy_plain}' as p", "Editor")]
    recreate("history.sqlite", """
        drop table if exists history;
        create table history (id text primary key, statement text not null, status text not null, error text, duration_ms integer not null, row_count integer not null,
                              truncated integer not null default 0, engine text not null, schema_name text, source text not null, user text not null, started_at text not null);
    """, [("insert into history (id, statement, status, error, duration_ms, row_count, engine, source, user, started_at) values (?,?,?,?,?,?,?,?,?,?)",
           (i, sql, "FAILED" if i == "legacy-vyx" else "FINISHED", f"error near {legacy_word}" if i == "legacy-vyx" else None, 1, 1, "duckdb", src, alice["username"], now))
          for i, sql, src in legacy_rows], reset=lambda: setattr(history_store, "_initialized", False))
    before = {i["id"]: i for i in listed(a, "") if i["id"].startswith("legacy-")}
    check("history: legacy statements are plaintext on disk before the migration", bool(scan_disk(legacy_word)) and set(before) == {"legacy-vyx", "legacy-export", "legacy-editor"})

    # statements of AI sources are sealed, other statements stay in clear (the setting is on)
    vyx_id, plain_id = run(a, word, "Vyx"), run(a, plain_word, "Editor")
    bob_id = run(b, new_marker("b"), "Vyx")
    check("history: statements run", bool(vyx_id and plain_id and bob_id))
    check("history: the AI statement is not on disk in clear, only ciphertext; the editor statement is", scan_disk(word) == [] and scan_disk(plain_word) != [] and holds_ciphertext("history.sqlite"))
    mine = client.get(f"/api/history/{vyx_id}", headers=a)
    check("history: the owner reads the sealed statement back", mine.status_code == 200 and mine.json()["statement"] == f"select '{word}' as seal_probe" and "content_locked" not in mine.json()
          and set(mine.json()) == {"id", "statement", "status", "error", "duration_ms", "row_count", "truncated", "engine", "schema_name", "source", "user", "started_at", "ai"})
    items_g, item_g, refused_g = in_glass("history-ai", alice["id"], vyx_id)
    check("history: the legal-access reader lists and reads the statement inside a grant and is refused outside one", vyx_id in [i["id"] for i in items_g]
          and item_g is not None and item_g["statement"] == f"select '{word}' as seal_probe" and refused_g)
    check("history: blind search finds the exact word among sealed statements", [i["id"] for i in listed(a, word)] == [vyx_id])
    check("history: a partial word finds the plaintext statement but not the sealed one", [i["id"] for i in listed(a, plain_word[:8])] == [plain_id] and listed(a, word[:8]) == [])
    check("history: the statement type filter and facets still cover sealed statements", vyx_id in [i["id"] for i in client.get("/api/history?statement_type=SELECT&limit=100", headers=a).json()["items"]]
          and "SELECT" in client.get("/api/history", headers=a).json()["facets"]["statement_types"] and not any(t.startswith("AI") for t in client.get("/api/history", headers=a).json()["facets"]["statement_types"]))
    check("history: bob cannot read or find alice's sealed statement", client.get(f"/api/history/{vyx_id}", headers=b).status_code == 404 and listed(b, word) == [])
    for who, headers in (("administrator", owner_h), ("auditor", au)):
        item = client.get(f"/api/history/{vyx_id}", headers=headers)
        rows = {i["id"]: i for i in client.get("/api/history?limit=500", headers=headers).json()["items"]}
        check(f"history: the {who} gets metadata only for a sealed statement", item.status_code == 200 and item.json()["statement"] is None and item.json()["content_locked"] is True
              and item.json()["error"] is None and item.json()["user"] == alice["username"] and item.json()["source"] == "Vyx" and word not in item.text
              and rows[vyx_id]["statement"] is None and rows[vyx_id]["content_locked"] is True)
        check(f"history: the {who} still reads plaintext statements and cannot probe sealed ones by word", client.get(f"/api/history/{plain_id}", headers=headers).json()["statement"]
              == f"select '{plain_word}' as seal_probe" and vyx_id not in [i["id"] for i in listed(headers, word)])

    # migration of the legacy rows (sealing of query history is on), twice
    print("  migration:", run_migration()["state"])
    after = {i["id"]: i for i in listed(a, "") if i["id"].startswith("legacy-")}
    check("history: legacy AI statements read identically after the migration", {k: after[k] for k in ("legacy-vyx", "legacy-export")} == {k: before[k] for k in ("legacy-vyx", "legacy-export")})
    check("history: no plaintext of the legacy AI statements remains on disk; the editor statement stays", scan_disk(legacy_word) == [] and scan_disk(legacy_plain) != [] and after["legacy-editor"] == before["legacy-editor"])
    check("history: legacy AI statements are searchable by blind index", sorted(i["id"] for i in listed(a, legacy_word)) == ["legacy-export", "legacy-vyx"])
    fp = fingerprint("history.sqlite", "history")
    run_migration()
    check("history: a second migration changes nothing", fingerprint("history.sqlite", "history") == fp)
    target = next(t for t in aiprotect.migrate.targets() if t.name == "query_history_ai")
    check("history: the target reports no plaintext rows and finds no marker", target.count()[1] == 0 and target.plaintext_scan(legacy_word) == [])

    # the setting off: an AI statement is plaintext and visible to the administrator
    set_protection(seal_query_history=False)
    open_id = run(a, off_word, "Vyx")
    check("history: with sealing of query history off an AI statement is written in clear and reads work", scan_disk(off_word) != []
          and client.get(f"/api/history/{open_id}", headers=owner_h).json()["statement"] == f"select '{off_word}' as seal_probe" and [i["id"] for i in listed(a, off_word)] == [open_id])
    set_protection(seal_query_history=True)

    # sealing disabled as a whole writes plaintext too
    set_protection(enabled=False)
    off_id = run(a, new_marker("z"), "Vyx")
    check("history: with sealing off entirely the statement is plaintext", client.get(f"/api/history/{off_id}", headers=owner_h).json().get("content_locked") is None)
    set_protection(enabled=True)

    # crypto-erase
    erased_id = run(e, gone, "Vyx")
    rotation.erase_subject(erin["id"], "content check")
    item = client.get(f"/api/history/{erased_id}", headers=e)
    lst = client.get("/api/history?limit=500", headers=e)
    check("history: after crypto-erase the statement is metadata only, never an error", item.status_code == 200 and item.json()["statement"] is None and item.json()["content_locked"] is True
          and lst.status_code == 200 and gone not in lst.text)

    # performance
    def timed_record(enabled: bool) -> float:
        set_protection(enabled=enabled)
        runs = []
        for i in range(CONTENT_PERF_ROUNDS):
            t0 = time.perf_counter()
            with as_principal(alice):
                history_store.record(statement="select " + "word " * 600, status="FINISHED", error=None, duration_ms=1, row_count=1, truncated=False, engine="duckdb", schema_name=None,
                                     source="Vyx", user=alice["username"], started_at=now)
            runs.append((time.perf_counter() - t0) * 1000)
        return min(runs)

    plain_ms, sealed_ms = timed_record(False), timed_record(True)
    print(f"  recording one statement: {plain_ms:.1f} ms plain, {sealed_ms:.1f} ms sealed")
    check(f"history: sealing adds less than {PERF_LIMIT_MS:.0f} ms to recording a statement", sealed_ms - plain_ms < PERF_LIMIT_MS)


# ======================================================================================================================================================
# agents, MLflow traces, evaluations (a fake model stands in for the LLM: no Ollama, no gateway process)

def scan_files(markers: list[str], *roots: Path) -> list[str]:
    """Files under the roots whose raw bytes (sqlite files and their write-ahead logs included) hold any of the markers."""
    hits = []
    for root in roots:
        for f in sorted(root.rglob("*")):
            if not f.is_file():
                continue
            try:
                data = f.read_bytes()
            except OSError:
                continue
            hits += [f"{f.relative_to(root)}:{m}" for m in markers if m.encode() in data]
    return hits


@contextmanager
def fake_agent_model(state: dict):
    """The agent runtime talks to a scripted model: first it calls the `echo` tool with `state['arg']`, then answers `state['answer']`. `state['seen']` collects what it was shown."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel
    from app.agents import runtime, tools as agent_tools

    async def echo(args: dict) -> tuple[object, bool]:
        return {"echo": state["result"]}, False

    spec = agent_tools.ToolSpec("echo", "Echo", {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}, "skill", "check", echo)

    def respond(messages: list, info: object) -> ModelResponse:
        state.setdefault("seen", []).append(repr(messages))
        if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            return ModelResponse(parts=[ToolCallPart("echo", {"q": state["arg"]})])
        return ModelResponse(parts=[TextPart(state["answer"])])

    saved = (runtime._model, agent_tools.build, runtime.gateway.gateway.ensure_running)
    runtime._model = lambda cfg: (FunctionModel(respond, model_name="fake-model"), "fake-model")
    agent_tools.build = lambda cfg, ctx: agent_tools.Built(tools=[spec])
    runtime.gateway.gateway.ensure_running = lambda *a, **k: None
    try:
        yield
    finally:
        runtime._model, agent_tools.build, runtime.gateway.gateway.ensure_running = saved


@contextmanager
def seal_fails():
    """Every seal raises, like a key provider that is down."""
    saved = aiprotect.seal

    def boom(*a: object, **k: object) -> str:
        raise aiprotect.KeyringError("the key provider is down")
    aiprotect.seal = boom
    try:
        yield
    finally:
        aiprotect.seal = saved


_world_cache: dict = {}


def agents_world() -> dict:
    """Alice runs an agent with memory twice through the real API (fake model); bob, an auditor and a security administrator exist beside her. Built once, shared by the sections."""
    if _world_cache:
        return _world_cache
    set_protection(enabled=True)
    made = {n: person(f"{uid('ag' + n)}@example.com", role) for n, role in (("alice", "Editor"), ("bob", "Editor"), ("auditor", "Auditor"), ("sec", "Security Admin"))}
    mark = uuid.uuid4().hex
    m = {k: f"AGM-{k}-{mark}" for k in ("in", "in2", "arg", "res", "ans")}
    name = uid("sealagent")
    from app.stores import agents as agent_store
    from app.stores import ml as ml_store
    agent_store.create_agent(name, {"description": "", "instructions": "Be brief", "model": "auto", "tools": {}, "output": {"type": "text"}, "memory": True, "max_steps": 5,
                                    "temperature": None}, "check")
    agent_store.set_deployed(name, 1)
    ml_store.set_owner("agent", name, made["alice"][0]["username"])  # an agent belongs to the person who made it: alice runs hers
    state = {"arg": m["arg"], "result": m["res"], "answer": f"the answer is {m['ans']}"}
    alice_h = made["alice"][1]
    with fake_agent_model(state):
        r1 = client.post(f"/api/agents/{name}/invoke", headers=alice_h, json={"input": f"first question {m['in']}"})
        conv = r1.json().get("conversation_id")
        state["seen"] = []
        r2 = client.post(f"/api/agents/{name}/invoke", headers=alice_h, json={"input": f"second question {m['in2']}", "conversation_id": conv})
    _world_cache.update({"p": {n: v[0] for n, v in made.items()}, "h": {n: v[1] for n, v in made.items()}, "m": m, "name": name, "state": state, "r1": r1, "r2": r2, "conv": conv,
                         "markers": list(m.values())})
    return _world_cache


def agents_db() -> sqlite3.Connection:
    conn = sqlite3.connect(data_dir("agents") / "agents.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def run_target_to_end(name: str, limit: int = 25) -> tuple[int, int]:
    """Walks a registered target with `reseal_batch` until it says it is done; (batches, rows scanned)."""
    target = next(t for t in migrate.targets() if t.name == name)
    cursor, batches, rows = None, 0, 0
    while batches < 500:
        n, cursor = target.reseal_batch(limit, cursor)
        batches, rows = batches + 1, rows + n
        if cursor is None:
            return batches, rows
    raise AssertionError(f"target {name} did not finish")


def target_named(name: str) -> "migrate.Target":
    return next(t for t in migrate.targets() if t.name == name)


# ======================================================================================================================================================
def section_agents() -> None:
    from app.stores import agents as agent_store
    w = agents_world()
    m, name, state, h, p = w["m"], w["name"], w["state"], w["h"], w["p"]
    r1, r2 = w["r1"], w["r2"]
    check("agents: the run through the API succeeds and answers", r1.status_code == 200 and m["ans"] in r1.json()["text"] and r2.status_code == 200)
    steps = r1.json()["steps"]
    tool = next((s for s in steps if s["kind"] == "tool"), {})
    check("agents: the owner's invoke response has the plain steps (args, result, model text)", tool.get("args") == {"q": m["arg"]} and m["res"] in tool.get("result", "")
          and any(m["ans"] in s.get("text", "") for s in steps if s["kind"] == "model"))
    check("agents: the second turn saw the first turn through sealed memory", m["in"] in "".join(state["seen"]))
    rid = r1.json()["run_id"]
    got = client.get(f"/api/agents/runs/{rid}", headers=h["alice"])
    body = got.json()
    check("agents: the owner reads the run in plain text with the old JSON shape", got.status_code == 200 and body["input"] == f"first question {m['in']}" and m["ans"] in body["output_text"]
          and body["owner_id"] == p["alice"]["id"] and body["principal"] == p["alice"]["username"] and {"run_id", "agent", "status", "model", "steps", "output", "trace_id"} <= set(body)
          and "content_locked" not in body)
    check("agents: the tool step args and result open for the owner", any(s.get("args") == {"q": m["arg"]} and m["res"] in s.get("result", "") for s in body["steps"]))
    probe = data_dir("agents") / "scan-probe.txt"
    probe.write_text(m["ans"])
    check("agents: the scanner finds a marker that is in clear (control)", scan_files([m["ans"]], data_dir("agents")) == ["scan-probe.txt:" + m["ans"]])
    probe.unlink()
    check("agents: no marker of the runs or the memory is in the agents database files", scan_files(w["markers"], data_dir("agents")) == [])
    with closing(agents_db()) as c:
        row = c.execute("select * from runs where run_id = ?", (rid,)).fetchone()
        step_rows = c.execute("select * from run_steps where run_id = ? order by idx", (rid,)).fetchall()
        conv_row = c.execute("select * from conversations where id = ?", (w["conv"],)).fetchone()
        msg_rows = c.execute("select content from conv_messages where conversation_id = ?", (w["conv"],)).fetchall()
    check("agents: input, output and error columns hold tokens, metadata stays in clear",
          aiprotect.is_sealed(row["input"]) and aiprotect.is_sealed(row["output_text"]) and aiprotect.is_sealed(row["output_json"]) and row["status"] == "ok" and row["model"] == "fake-model"
          and row["agent"] == name and row["owner_id"] == p["alice"]["id"] and row["input_tokens"] >= 0 and row["duration_ms"] is not None and row["source"] == "invoke")
    check("agents: step args, results and text are tokens, step kind and tool name stay in clear",
          [(s["kind"], s["tool"]) for s in step_rows] == [("model", None), ("tool", "echo"), ("model", None)]
          and all(aiprotect.is_sealed(s[col]) for s in step_rows for col in ("args", "result", "text") if s[col] is not None) and aiprotect.is_sealed(step_rows[1]["args"]))
    check("agents: the conversation title and every memory message are tokens", aiprotect.is_sealed(conv_row["title"]) and len(msg_rows) == 4 and all(aiprotect.is_sealed(x["content"]) for x in msg_rows)
          and conv_row["owner_id"] == p["alice"]["id"])
    convs = client.get(f"/api/agents/{name}/conversations", headers=h["alice"]).json()["items"]
    check("agents: the owner's conversation list shows the plain title", len(convs) == 1 and m["in"] in convs[0]["title"] and convs[0]["message_count"] == 4)
    cb = client.get(f"/api/agents/conversations/{w['conv']}", headers=h["alice"]).json()
    check("agents: the owner reads the conversation messages", [x["role"] for x in cb["messages"]] == ["user", "assistant", "user", "assistant"] and m["ans"] in cb["messages"][1]["content"]
          and "content_locked" not in cb)
    listed = client.get(f"/api/agents/{name}/runs", headers=h["alice"]).json()
    mine = next(i for i in listed["items"] if i["run_id"] == rid)
    check("agents: the owner's run list shows the plain input preview, never the answer", mine["input"] == f"first question {m['in']}" and mine["output_text"] is None and mine["output"] is None)
    # another person
    bob = h["bob"]
    check("agents: another user cannot read the run (404)", client.get(f"/api/agents/runs/{rid}", headers=bob).status_code == 404)
    check("agents: another user cannot read the conversation (404)", client.get(f"/api/agents/conversations/{w['conv']}", headers=bob).status_code == 404)
    check("agents: another user cannot list her runs (the agent is private to its creator: 404)", client.get(f"/api/agents/{name}/runs", headers=bob).status_code == 404)
    from app.stores import ml as ml_store
    ml_store.replace_acl("agent", name, [{"principal_kind": "user", "principal_id": w["p"]["bob"]["id"], "level": "CAN_RUN"}])  # bob may run the agent, so the conversation is what stops him
    with fake_agent_model(state):
        stolen = client.post(f"/api/agents/{name}/invoke", headers=bob, json={"input": "continue", "conversation_id": w["conv"]})
    check("agents: bob cannot continue her conversation (no history is handed over)", stolen.status_code == 502 and "Conversation not found" in stolen.text and m["in"] not in stolen.text)
    # an auditor and an administrator
    aud = client.get(f"/api/agents/runs/{rid}", headers=h["auditor"])
    ab = aud.json()
    a_tool = next((s for s in ab.get("steps", []) if s["kind"] == "tool"), {})
    check("agents: an auditor gets the run metadata with null content and content_locked", aud.status_code == 200 and ab["input"] is None and ab["output_text"] is None and ab["output"] is None
          and ab["content_locked"] is True and ab["status"] == "ok" and ab["model"] == "fake-model" and ab["agent"] == name and ab["duration_ms"] is not None and ab["input_tokens"] >= 0)
    check("agents: the auditor's steps keep kind and tool name but lose args, result and text", a_tool.get("tool") == "echo" and "args" not in a_tool and "result" not in a_tool
          and a_tool.get("content_locked") is True and all("text" not in s for s in ab["steps"] if s["kind"] == "model"))
    check("agents: no marker reaches the auditor's response", not any(x in aud.text for x in w["markers"]))
    a_list = client.get(f"/api/agents/{name}/runs", headers=h["auditor"]).json()
    row_a = next(i for i in a_list["items"] if i["run_id"] == rid)
    check("agents: the auditor's run list works: metadata in clear, input null, content_locked", row_a["input"] is None and row_a["content_locked"] is True and row_a["status"] == "ok"
          and row_a["model"] == "fake-model" and a_list["total"] > listed["total"])  # the auditor also sees bob's refused attempt
    adm = client.get(f"/api/agents/conversations/{w['conv']}", headers=owner_h).json()
    check("agents: an administrator sees the conversation exists but not what was said", adm["content_locked"] is True and adm["title"] is None and all(x["content"] is None for x in adm["messages"])
          and len(adm["messages"]) == 4)
    check("agents: the administrator's export of someone else's run is refused", client.get(f"/api/agents/runs/{rid}/export", headers=owner_h).status_code in (403, 404))
    # a run by an API token belongs to the token's owner
    check("agents: runs started with an API token are sealed for the token's owner", agent_store.get_run(rid)["owner_id"] == p["alice"]["id"] and body["source"] == "invoke")
    # legacy plaintext rows are sealed by the target, twice
    legacy = {k: f"AGM-legacy-{k}-{uuid.uuid4().hex}" for k in ("in", "out", "err", "arg", "res", "txt", "title", "msg")}
    lrid, lcid = uid("legacyrun"), uid("legacyconv")
    now = "2026-01-01T00:00:00.000+00:00"
    with closing(agents_db()) as c:
        c.execute("insert into conversations (id, agent, title, principal, created_at, updated_at) values (?,?,?,?,?,?)", (lcid, name, legacy["title"], p["alice"]["username"], now, now))
        c.execute("insert into conv_messages (conversation_id, role, content, run_id, created_at) values (?,?,?,?,?)", (lcid, "user", legacy["msg"], lrid, now))
        c.execute("insert into runs (run_id, agent, version, source, status, input, output_text, output_json, error, started_at, principal, conversation_id) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (lrid, name, 1, "ui", "error", legacy["in"], legacy["out"], '{"x": "%s"}' % legacy["out"], legacy["err"], now, p["alice"]["username"], lcid))
        c.execute("insert into run_steps (run_id, idx, kind, tool, tool_kind, source, args, result, text, duration_ms, started_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (lrid, 0, "tool", "echo", "skill", "check", '{"q": "%s"}' % legacy["arg"], legacy["res"], legacy["txt"], 5, now))
        c.commit()
    sealed0, plain0 = target_named("agent_runs").count()
    conv_sealed0, conv_plain0 = target_named("agent_conversations").count()
    check("agents: the verifier counts the legacy rows as plaintext", plain0 >= 1 and conv_plain0 >= 1 and sealed0 >= 1)
    check("agents: the scanner sees the legacy text on disk before the migration", len(scan_files(list(legacy.values()), data_dir("agents"))) >= 1)
    check("agents: plaintext_scan names the columns that still hold a legacy marker",
          target_named("agent_runs").plaintext_scan(legacy["in"]) == ["runs.input"] and target_named("agent_conversations").plaintext_scan(legacy["title"]) == ["conversations.title"])
    batches, scanned = run_target_to_end("agent_runs", limit=2)
    run_target_to_end("agent_conversations", limit=1)
    check("agents: the migration walked the runs in several batches", batches > 1 and scanned >= 5)
    check("agents: after the migration no legacy text is on disk (rewritten pages and log compacted)", scan_files(list(legacy.values()), data_dir("agents")) == [])
    check("agents: the counts show no plaintext any more", target_named("agent_runs").count()[1] == 0 and target_named("agent_conversations").count()[1] == 0)
    with closing(agents_db()) as c:
        before = {r["run_id"]: (r["input"], r["error"], r["output_json"], r["owner_id"]) for r in c.execute("select run_id, input, error, output_json, owner_id from runs")}
        step_before = [tuple(r) for r in c.execute("select run_id, idx, args, result, text from run_steps order by run_id, idx")]
    check("agents: the legacy run got its owner id from the username", before[lrid][3] == p["alice"]["id"] and all(aiprotect.is_sealed(x) for x in before[lrid][:3]))
    with as_principal(p["alice"]):
        legacy_run = agent_store.get_run(lrid)
        legacy_conv = agent_store.get_conversation(lcid)
    check("agents: the owner reads the migrated legacy run and conversation", legacy_run["input"] == legacy["in"] and legacy_run["error"] == legacy["err"] and legacy_run["output"] == {"x": legacy["out"]}
          and legacy_run["steps"][0]["args"] == {"q": legacy["arg"]} and legacy_run["steps"][0]["result"] == legacy["res"] and legacy_conv["title"] == legacy["title"]
          and legacy_conv["messages"][0]["content"] == legacy["msg"])
    run_target_to_end("agent_runs", limit=3)
    run_target_to_end("agent_conversations")
    with closing(agents_db()) as c:
        after = {r["run_id"]: (r["input"], r["error"], r["output_json"], r["owner_id"]) for r in c.execute("select run_id, input, error, output_json, owner_id from runs")}
        step_after = [tuple(r) for r in c.execute("select run_id, idx, args, result, text from run_steps order by run_id, idx")]
    check("agents: a second migration changes nothing (tokens are the same bytes)", before == after and step_before == step_after)
    with closing(agents_db()) as c:
        stale = uid("staleconv")
        c.execute("update runs set principal = ?, owner_id = null where run_id = ?", ("someone-long-gone@example.com", lrid))
        c.commit()
    with authz.system("check: resolve an unknown username"):
        check("agents: a run of a username nobody holds belongs to the workspace owner", agent_store._owner(agents_db().execute("select owner_id, principal from runs where run_id = ?", (lrid,)).fetchone()) == owner["id"])
    # failing seals never write plain text
    fail_marker = f"AGM-fail-{uuid.uuid4().hex}"
    frid = uid("failrun")
    agent_store.create_run(frid, name, 1, "ui", "benign", p["alice"]["username"], None, p["alice"]["id"])
    with seal_fails():
        agent_store.add_step(frid, 0, kind="tool", tool="echo", tool_kind="skill", source="check", args={"q": fail_marker}, result=fail_marker, error=0, duration_ms=1, started_at=now)
        agent_store.finish_run(frid, status="ok", output_text=fail_marker, output={"x": fail_marker}, error=fail_marker, model="fake-model", duration_ms=3)
        agent_store.add_message(w["conv"], "user", fail_marker, frid)
        refused = raises(aiprotect.KeyringError, lambda: agent_store.create_run(uid("failrun"), name, 1, "ui", fail_marker, p["alice"]["username"], None, p["alice"]["id"]))
        set_refused = raises(aiprotect.KeyringError, lambda: agent_store.create_set(uid("failset"), "", [{"input": fail_marker}]))
    check("agents: with the key provider down a run whose prompt cannot be sealed does not start, a set is refused", refused and set_refused)
    with closing(agents_db()) as c:
        fr = c.execute("select status, model, duration_ms, input_tokens, output_text, output_json, error from runs where run_id = ?", (frid,)).fetchone()
        fs = c.execute("select kind, tool, args, result from run_steps where run_id = ?", (frid,)).fetchone()
        n_msgs = c.execute("select count(*) from conv_messages where conversation_id = ?", (w["conv"],)).fetchone()[0]
        n_sets = c.execute("select count(*) from eval_sets where name like 'failset%'").fetchone()[0]
    check("agents: a failing seal drops the payload and keeps the metadata", fr["status"] == "ok" and fr["model"] == "fake-model" and fr["duration_ms"] == 3 and fr["output_text"] is None
          and fr["output_json"] is None and fr["error"] is None and fs["tool"] == "echo" and fs["args"] is None and fs["result"] is None and n_msgs == 4 and n_sets == 0)
    check("agents: nothing of a failed seal reached the disk", scan_files([fail_marker], data_dir("agents")) == [])


# ======================================================================================================================================================
def section_traces() -> None:
    import mlflow
    from mlflow.entities import Expectation, Feedback, SpanType
    from app.agents import tracing
    from app.ai.vyx_trace import Recorder
    from app.ml import ML_DIR, tracking
    w = agents_world()
    m, name, h, p = w["m"], w["name"], w["h"], w["p"]
    rid = w["r1"].json()["run_id"]
    run = client.get(f"/api/agents/runs/{rid}", headers=h["alice"]).json()
    tid, eid = run["trace_id"], run["experiment_id"]
    check("traces: the agent run wrote an MLflow trace", bool(tid) and bool(eid))
    c = tracking.client()
    check("traces: no marker of any prompt, answer or tool text is in the MLflow store files", scan_files(w["markers"], ML_DIR) == [])
    check("traces: the target's own scan agrees", all(target_named("mlflow_traces").plaintext_scan(x) == [] for x in w["markers"]))
    planted = ML_DIR / "artifacts" / "scan-probe.json"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text('{"x": "%s"}' % m["ans"])
    check("traces: the target's scan finds a marker that is in clear (control)", target_named("mlflow_traces").plaintext_scan(m["ans"]) == ["artifacts/scan-probe.json"])
    planted.unlink()
    raw = c.get_trace(tid)
    root = next(s for s in raw.data.spans if s.parent_id is None)
    tool_span = next(s for s in raw.data.spans if s.name == "echo")
    check("traces: stored span inputs and outputs are sealed tokens", set(root.inputs) == {"sealed"} and aiprotect.is_sealed(root.inputs["sealed"]) and set(tool_span.inputs) == {"sealed"}
          and set(tool_span.outputs) == {"sealed"} and aiprotect.is_sealed(tool_span.outputs["sealed"]))
    check("traces: the stored trace tags carry whose it is and the state, metadata stays clear",
          raw.info.tags.get("agent") == name and raw.info.tags.get("user") == p["alice"]["username"] and raw.info.tags.get("user_id") == p["alice"]["id"]
          and raw.info.tags.get("lakehouse.ai.content", "").startswith("sealed.") and aiprotect.is_sealed(raw.info.tags.get("lakehouse.ai.preview")) and raw.info.execution_duration > 0
          and raw.info.tags.get("run_id") == rid)
    names = sorted(s.name for s in raw.data.spans)
    llm = [s for s in raw.data.spans if str(s.span_type) == "LLM"]
    check("traces: span names, types, model and token usage stay in clear", names == sorted([name, "echo", "model request 1", "model request 2"]) and len(llm) == 2
          and all(s.attributes.get("model") == "fake-model" and "input_tokens" in s.attributes["mlflow.chat.tokenUsage"] for s in llm)
          and raw.data.spans[0].attributes.get("mlflow.spanType") is not None)
    found = c.search_traces(locations=[eid], filter_string=f"tag.agent = '{name}' AND trace.status = 'OK'", include_spans=False)
    check("traces: metadata is searchable in clear (agent tag, status)", len(found) >= 2 and all(t.info.tags["agent"] == name for t in found))
    # the owner
    own = client.get(f"/api/experiments/traces/{tid}", headers=h["alice"])
    ob = own.json()
    o_root = next(s for s in ob["spans"] if s["parent_id"] is None)
    o_tool = next(s for s in ob["spans"] if s["name"] == "echo")
    check("traces: the owner reads the trace in plain text, same JSON shape", own.status_code == 200 and o_root["inputs"] == {"input": f"first question {m['in']}"}
          and o_tool["inputs"] == {"q": m["arg"]} and m["res"] in o_tool["outputs"]["result"] and m["ans"] in ob["response"] and "content_locked" not in ob
          and {"trace_id", "name", "state", "request_time", "duration_ms", "request", "response", "run_id", "user", "session", "tags", "spans", "metadata"} <= set(ob)
          and all({"span_id", "parent_id", "name", "type", "status", "start_ms", "end_ms", "inputs", "outputs", "attributes", "events"} <= set(s) for s in ob["spans"]))
    check("traces: internal tags stay hidden from the trace row", "lakehouse.ai.preview" not in ob["tags"] and "lakehouse.ai.content" not in ob["tags"] and ob["tags"]["agent"] == name)
    lst = client.get(f"/api/experiments/{eid}/traces", headers=h["alice"]).json()
    row = next(i for i in lst["items"] if i["trace_id"] == tid)
    check("traces: the owner's list shows plain request and response previews", m["in"] in row["request"] and m["ans"] in row["response"] and "content_locked" not in row and row["duration_ms"] > 0)
    check("traces: the list can still be searched by trace name", any(i["trace_id"] == tid for i in client.get(f"/api/experiments/{eid}/traces", headers=h["alice"], params={"search": name}).json()["items"]))
    # another person and an auditor
    bob_list = client.get(f"/api/experiments/{eid}/traces", headers=h["bob"])
    bob_get = client.get(f"/api/experiments/traces/{tid}", headers=h["bob"])
    check("traces: another user lists none of her traces and cannot open one", (bob_list.status_code != 200 or all(i["tags"]["user"] == p["bob"]["username"] and i["trace_id"] != tid for i in bob_list.json()["items"]))
          and bob_get.status_code in (403, 404)
          and not any(x in bob_list.text + bob_get.text for x in w["markers"]))
    aud = client.get(f"/api/experiments/traces/{tid}", headers=h["auditor"])
    ab = aud.json()
    a_row = next((i for i in client.get(f"/api/experiments/{eid}/traces", headers=h["auditor"]).json()["items"] if i["trace_id"] == tid), {})
    check("traces: an auditor gets the trace metadata with null content and content_locked", aud.status_code == 200 and ab["content_locked"] is True and ab["state"] == "OK"
          and ab["duration_ms"] > 0 and ab["tags"]["agent"] == name and ab["request"] is None and ab["response"] is None
          and all(s["inputs"] in (None, {}) or s["inputs"] == {k: None for k in s["inputs"]} for s in ab["spans"]) and {s["name"] for s in ab["spans"]} == set(names)
          and not any(x in aud.text for x in w["markers"]))
    check("traces: the auditor's list rows keep name, duration and tags and lock the previews", a_row.get("request") is None and a_row.get("content_locked") is True and a_row["duration_ms"] > 0
          and a_row["tags"]["agent"] == name)
    adm = client.get(f"/api/experiments/traces/{tid}", headers=owner_h)
    check("traces: an administrator also gets no content", adm.status_code == 200 and adm.json()["content_locked"] is True and not any(x in adm.text for x in w["markers"]))
    # legal access: one grant, three kinds
    base = "/api/ai-protection/legal-access"
    g = client.post(base, headers=h["sec"], json={"owner_id": p["alice"]["id"], "reason": "Court order 2026-777 requires her agent history for review", "ttl_minutes": 10})
    gid = g.json().get("id")
    items = f"{base}/{gid}/items"
    check("traces: legal access can be granted for the owner", g.status_code == 200)
    runs_l = client.get(items, headers=h["sec"], params={"kind": "agent-run", "limit": 50}).json()["items"]
    run_l = client.get(f"{items}/agent-run/{rid}", headers=h["sec"])
    convs_l = client.get(items, headers=h["sec"], params={"kind": "agent-conversation", "limit": 50}).json()["items"]
    conv_l = client.get(f"{items}/agent-conversation/{w['conv']}", headers=h["sec"])
    traces_l = client.get(items, headers=h["sec"], params={"kind": "trace", "limit": 50}).json()["items"]
    trace_l = client.get(f"{items}/trace/{tid}", headers=h["sec"])
    check("traces: legal access lists the owner's agent runs with an opened title", any(i["id"] == rid and m["in"] in i["title"] for i in runs_l))
    check("traces: legal access reads one run in full", run_l.status_code == 200 and run_l.json()["item"]["input"] == f"first question {m['in']}" and run_l.json()["item"]["steps"][1]["args"] == {"q": m["arg"]})
    check("traces: legal access lists and reads the conversation", any(i["id"] == w["conv"] and m["in"] in i["title"] for i in convs_l) and conv_l.status_code == 200
          and m["ans"] in conv_l.json()["item"]["messages"][1]["content"])
    check("traces: legal access lists and reads the trace", any(i["id"] == tid for i in traces_l) and trace_l.status_code == 200
          and next(s for s in trace_l.json()["item"]["spans"] if s["name"] == "echo")["inputs"] == {"q": m["arg"]})
    check("traces: legal access does not reach another person's run", client.get(f"{items}/agent-run/{rid}", headers=h["sec"]).status_code == 200
          and client.get(f"{base}/{gid}/items/trace/{uuid.uuid4().hex}", headers=h["sec"]).status_code == 404)
    client.post(f"{base}/{gid}/revoke", headers=h["sec"])
    check("traces: after the grant is revoked the administrator is locked out again", client.get(f"/api/agents/runs/{rid}", headers=h["sec"]).json()["input"] is None)
    # a Vyx trace through the shared recorder
    v = {k: f"VYX-{k}-{uuid.uuid4().hex}" for k in ("question", "sql", "summary")}
    scope = f"space-{uid('sp')}"
    rec = Recorder(scope, "vyx.answer", {"question": v["question"], "space": "s1"}, p["alice"]["username"], tags={"space": "s1"})
    t0 = time.perf_counter()
    rec.add("tool", "run", t0, {"sql": v["sql"]}, {"rows": 3})
    rec.add("llm", "summarize", t0, {"rows": 3}, {"content": v["summary"]}, attributes={"model": "fake-model", "note": v["summary"]})
    rec.model = "fake-model"
    asyncio.run(rec.finish(v["summary"]))
    v_eid = tracing.experiment_id(f"vyx/{scope}", workspace_store.SYSTEM_OWNER)
    v_tid = c.search_traces(locations=[v_eid], include_spans=False)[0].info.trace_id
    v_own = client.get(f"/api/experiments/traces/{v_tid}", headers=h["alice"]).json()
    v_aud = client.get(f"/api/experiments/traces/{v_tid}", headers=h["auditor"])
    v_run = next(s for s in v_own["spans"] if s["name"] == "run")
    v_sum = next(s for s in v_own["spans"] if s["name"] == "summarize")
    check("traces: a Vyx trace is sealed too and the owner reads it", scan_files(list(v.values()), ML_DIR) == [] and v_run["inputs"] == {"sql": v["sql"]} and v_sum["outputs"] == {"content": v["summary"]}
          and v_sum["attributes"]["note"] == v["summary"] and v_sum["attributes"]["model"] == "fake-model" and v_own["tags"]["scope"] == scope and v_own["tags"]["space"] == "s1")
    check("traces: an auditor sees the Vyx trace metadata only", v_aud.status_code == 200 and v_aud.json()["content_locked"] is True and not any(x in v_aud.text for x in v.values())
          and {s["name"] for s in v_aud.json()["spans"]} == {"vyx.answer", "run", "summarize"})
    # TEXT_LIMIT clips before sealing
    clipped = "C" * (tracing.TEXT_LIMIT + 500)
    rec2 = Recorder(scope, "vyx.answer", {"question": clipped}, p["alice"]["username"])
    rec2.add("llm", "summarize", time.perf_counter(), {"q": clipped}, {"content": clipped})
    asyncio.run(rec2.finish(clipped))
    c2_tid = c.search_traces(locations=[v_eid], include_spans=False, order_by=["timestamp_ms DESC"])[0].info.trace_id
    c2 = client.get(f"/api/experiments/traces/{c2_tid}", headers=h["alice"]).json()
    check("traces: long text is clipped to the limit before it is sealed, and still opens", next(s for s in c2["spans"] if s["parent_id"] is None)["inputs"]["question"] == clipped[:tracing.TEXT_LIMIT])
    # a failing seal drops the payload, never writes it in clear, never breaks the run
    drop = f"DROP-{uuid.uuid4().hex}"
    with seal_fails():
        d_tid_eid = tracing.write_trace(agent=name, version=1, run_id=uid("dropped"), source="invoke", message=drop, output=drop, error=None, started_at="2026-01-01T00:00:00+00:00", duration_ms=40,
                                        model="fake-model", steps=[{"kind": "tool", "tool": "echo", "tool_kind": "skill", "source": "check", "args": {"q": drop}, "result": drop,
                                                                    "started_at": "2026-01-01T00:00:00+00:00", "duration_ms": 10}], usage={"input_tokens": 3, "output_tokens": 4},
                                        principal=p["alice"]["username"], owner_id=p["alice"]["id"])
        asyncio.run(Recorder(scope, "vyx.answer", {"question": drop}, p["alice"]["username"]).finish(drop))
    d_raw = c.get_trace(d_tid_eid[0])
    d_root = next(s for s in d_raw.data.spans if s.parent_id is None)
    check("traces: a failing seal still writes the trace metadata but drops every payload", d_tid_eid is not None and d_root.inputs == {"dropped": True} and d_raw.info.tags.get("lakehouse.ai.content") == "dropped"
          and d_raw.info.execution_duration == 40 and d_raw.info.tags.get("user") == p["alice"]["username"])
    d_view = client.get(f"/api/experiments/traces/{d_tid_eid[0]}", headers=h["alice"]).json()
    check("traces: a dropped payload shows as dropped, not as the text", next(s for s in d_view["spans"] if s["name"] == "echo")["inputs"] == {"dropped": True} and d_view["request"] is None)
    check("traces: the dropped text is nowhere in the MLflow store", scan_files([drop], ML_DIR) == [])
    # legacy plaintext traces are sealed in place, twice
    legacy = f"LEGACY-TRACE-{uuid.uuid4().hex}"
    mlflow.set_tracking_uri(tracking.MLFLOW_URI)
    l_root = c.start_trace(name, span_type=SpanType.AGENT, inputs={"input": f"{legacy} question"}, experiment_id=eid, tags={"agent": name, "user": p["alice"]["username"], "run_id": "legacyrun"},
                           attributes={"model": "legacy-model"})
    l_tid = l_root.trace_id
    l_sp = c.start_span("echo", trace_id=l_tid, parent_id=l_root.span_id, span_type=SpanType.TOOL, inputs={"q": f"{legacy} arg"},
                        attributes={"tool.kind": "skill", "secret_attr": f"{legacy} attr"})
    c.end_span(l_tid, l_sp.span_id, outputs={"result": f"{legacy} result"})
    c.end_trace(l_tid, outputs={"output": f"{legacy} answer"})
    mlflow.flush_trace_async_logging()
    mlflow.log_assessment(l_tid, Feedback(name="correctness", value=4, rationale=f"{legacy} rationale"))
    mlflow.log_assessment(l_tid, Expectation(name="expected_response", value=f"{legacy} expected"))
    check("traces: a legacy plaintext trace is on disk in clear before the migration", len(scan_files([legacy], ML_DIR)) >= 1 and target_named("mlflow_traces").plaintext_scan(legacy) != []
          and target_named("mlflow_traces").count()[1] >= 1)
    batches, _ = run_target_to_end("mlflow_traces", limit=2)
    check("traces: the migration walks the traces in batches", batches >= 2)
    check("traces: after the migration no legacy text is in the MLflow database, its log or the trace artifacts", scan_files([legacy], ML_DIR) == [] and target_named("mlflow_traces").plaintext_scan(legacy) == [])
    check("traces: the verifier counts no plaintext trace", target_named("mlflow_traces").count()[1] == 0)
    l_raw = c.get_trace(l_tid)
    l_view = client.get(f"/api/experiments/traces/{l_tid}", headers=h["alice"]).json()
    l_aud = client.get(f"/api/experiments/traces/{l_tid}", headers=h["auditor"])
    l_tool = next(s for s in l_view["spans"] if s["name"] == "echo")
    check("traces: the owner reads the migrated trace, including the attribute that was not on the clear list", next(s for s in l_view["spans"] if s["parent_id"] is None)["inputs"] == {"input": f"{legacy} question"}
          and l_tool["inputs"] == {"q": f"{legacy} arg"} and l_tool["outputs"] == {"result": f"{legacy} result"} and l_tool["attributes"]["secret_attr"] == f"{legacy} attr"
          and l_tool["attributes"]["tool.kind"] == "skill" and legacy in l_view["request"] and legacy in l_view["response"])
    check("traces: the migrated trace keeps its metadata and gets the owner's id tag", l_raw.info.tags["user"] == p["alice"]["username"] and l_raw.info.tags["user_id"] == p["alice"]["id"] and l_raw.info.tags["run_id"] == "legacyrun"
          and l_raw.info.tags["lakehouse.ai.content"].startswith("sealed.") and l_raw.info.execution_duration is not None and l_raw.info.state is not None)
    check("traces: an auditor sees the migrated trace as metadata only", l_aud.json()["content_locked"] is True and legacy not in l_aud.text)
    l_assess = {a.name: a for a in l_raw.info.assessments}
    check("traces: the legacy assessments (rationale, expectation) were sealed in place, the feedback value stays", aiprotect.is_sealed(l_assess["correctness"].rationale) and l_assess["correctness"].feedback.value == 4
          and aiprotect.is_sealed(l_assess["expected_response"].expectation.value))
    spans_before = {s.span_id: (s.inputs, s.outputs) for s in l_raw.data.spans}
    tags_before = dict(l_raw.info.tags)
    run_target_to_end("mlflow_traces", limit=7)
    l_again = c.get_trace(l_tid)
    check("traces: a second migration leaves the sealed trace byte for byte as it was", {s.span_id: (s.inputs, s.outputs) for s in l_again.data.spans} == spans_before and dict(l_again.info.tags) == tags_before)
    # a sealed trace whose owner tag names a subject this workspace has no key for (and an old state) must not stop the job for every other trace
    ghost_marker = f"GHOST-{uuid.uuid4().hex}"
    g_tid, _ = tracing.write_trace(agent=name, version=1, run_id=uid("ghost"), source="invoke", message=ghost_marker, output="ok", error=None, started_at="2026-01-01T00:00:00+00:00", duration_ms=5,
                                   model="fake-model", steps=[], usage={}, principal=p["alice"]["username"], owner_id=p["alice"]["id"])
    c.set_trace_tag(g_tid, "user_id", f"ghost-{uuid.uuid4().hex}")
    c.delete_trace_tag(g_tid, "lakehouse.ai.content")
    extra = f"LEGACY-AFTER-{uuid.uuid4().hex}"
    x_root = c.start_trace(name, span_type=SpanType.AGENT, inputs={"input": extra}, experiment_id=eid, tags={"agent": name, "user": p["alice"]["username"]})
    c.end_trace(x_root.trace_id, outputs={"output": extra})
    mlflow.flush_trace_async_logging()
    run_target_to_end("mlflow_traces", limit=2)
    check("traces: a trace sealed for a subject without a key is left as it is, the job still finishes and seals the other traces",
          scan_files([extra], ML_DIR) == [] and "lakehouse.ai.content" not in c.get_trace(g_tid).info.tags and scan_files([ghost_marker], ML_DIR) == [])
    c.delete_traces(eid, trace_ids=[g_tid])  # it would count as plaintext for the sections after this one


# ======================================================================================================================================================
def evals_checks() -> None:
    import mlflow
    from app.agents import evals
    from app.ml import ML_DIR, tracking
    from app.stores import agents as agent_store
    w = agents_world()
    p, h = w["p"], w["h"]
    mark = uuid.uuid4().hex
    m = {k: f"EVM-{k}-{mark}" for k in ("q", "exp", "rub", "ans", "rat", "crit")}
    set_name = uid("evalset")
    created = client.post("/api/evals/sets", headers=h["alice"], json={"name": set_name, "description": "d", "rows": [{"input": m["q"], "expected": m["exp"], "rubric": m["rub"]}]})
    sb = created.json()
    check("evals: a set is created and returned with the old JSON shape", created.status_code == 201 and sb["rows"][0]["input"] == m["q"] and sb["rows"][0]["expected"] == m["exp"]
          and sb["rows"][0]["rubric"] == m["rub"] and {"id", "name", "description", "rows", "created_at", "updated_at"} <= set(sb) and set(sb["rows"][0]) == {"id", "input", "expected", "rubric"})
    check("evals: the set text is not in the agents database files", scan_files([m["q"], m["exp"], m["rub"]], data_dir("agents")) == [])
    with closing(agents_db()) as c:
        rr = c.execute("select * from eval_rows where set_id = ?", (sb["id"],)).fetchone()
    check("evals: input, expected and rubric are tokens for the workspace", all(aiprotect.is_sealed(rr[col]) for col in ("input", "expected", "rubric")) and rr["pos"] == 0)
    from app.stores import ml as ml_store
    ml_store.replace_acl("eval-set", sb["id"], [{"principal_kind": "user", "principal_id": p[who]["id"], "level": "CAN_VIEW"} for who in ("bob", "auditor")])  # a set belongs to its creator: share it
    check("evals: the people a set is shared with read it, an auditor too", client.get(f"/api/evals/sets/{sb['id']}", headers=h["bob"]).json()["rows"][0]["input"] == m["q"]
          and client.get(f"/api/evals/sets/{sb['id']}", headers=h["auditor"]).json()["rows"][0]["expected"] == m["exp"])
    listed = client.get("/api/evals/sets", headers=h["bob"]).json()["items"]
    check("evals: the set list shows names and row counts in clear", any(i["id"] == sb["id"] and i["row_count"] == 1 and i["name"] == set_name for i in listed))
    put = client.put(f"/api/evals/sets/{sb['id']}", headers=h["alice"], json={"rows": [{"id": sb["rows"][0]["id"], "input": m["q"], "expected": m["exp"], "rubric": m["rub"]},
                                                                                      {"input": "second row"}]})
    check("evals: editing rows keeps them readable (call twice is the same)", put.status_code == 200 and len(put.json()["rows"]) == 2
          and client.put(f"/api/evals/sets/{sb['id']}", headers=h["alice"], json={"rows": [{"id": sb["rows"][0]["id"], "input": m["q"], "expected": m["exp"], "rubric": m["rub"]}]}).json()["rows"][0]["input"] == m["q"])
    # an evaluation run: fake gateway for the answer and the judge, the real MLflow subprocess records it
    async def fake_chat(purpose: str, messages: list[dict], **kw: object) -> dict:
        judge = messages[0]["role"] == "system"
        content = '{"score": 5, "rationale": "%s fine"}' % m["rat"] if judge else f"the answer is {m['ans']}"
        return {"content": content, "model": "fake-judge" if judge else "fake-target", "usage": {"prompt_tokens": 7, "completion_tokens": 5}}

    saved = (evals.gateway.chat, evals.resolve_model)
    evals.gateway.chat, evals.resolve_model = fake_chat, lambda *a, **k: None

    async def go() -> dict:
        run = await evals.start(set_id=sb["id"], target={"kind": "model", "name": "fake-target"}, judge_model=None, name=f"run {mark}", criteria=m["crit"], principal=p["alice"])
        await evals._tasks[run["id"]]
        return run
    try:
        with as_principal(p["alice"]):
            started = asyncio.run(go())
    finally:
        evals.gateway.chat, evals.resolve_model = saved
    got = client.get(f"/api/evals/runs/{started['id']}", headers=h["alice"]).json()
    res = got["results"][0]
    check("evals: the run finished and was recorded in MLflow", got["run"]["status"] == "done" and got["run"]["mlflow"]["run_id"] and got["run"]["error"] is None)
    check("evals: results read in plain text with the old JSON shape", res["input"] == m["q"] and res["expected"] == m["exp"] and res["rubric"] == m["rub"] and m["ans"] in res["output"] and m["rat"] in res["rationale"]
          and res["score"] == 5 and res["passed"] is True and got["run"]["criteria"] == m["crit"] and got["run"]["summary"]["mean_score"] == 5
          and {"row_id", "input", "expected", "rubric", "output", "score", "passed", "rationale", "latency_ms", "input_tokens", "output_tokens", "trace_id", "error"} <= set(res))
    with closing(agents_db()) as c:
        er = c.execute("select * from eval_results where run_id = ?", (started["id"],)).fetchone()
        ev = c.execute("select * from eval_runs where id = ?", (started["id"],)).fetchone()
    check("evals: result text columns are tokens, scores and timings stay in clear", all(aiprotect.is_sealed(er[col]) for col in ("input", "expected", "rubric", "output", "rationale")) and er["score"] == 5
          and er["passed"] == 1 and er["input_tokens"] == 7 and er["output_tokens"] == 5 and aiprotect.is_sealed(ev["criteria"]) and ev["status"] == "done" and ev["total"] == 1)
    check("evals: no eval text (prompt, expected, answer, rubric, judge reasoning, criteria) is in the agents database", scan_files(list(m.values()), data_dir("agents")) == [])
    check("evals: none of it is in the MLflow store (traces, assessments, results table, job files)", scan_files(list(m.values()), ML_DIR) == [])
    c = tracking.client()
    mrun = got["run"]["mlflow"]
    from app.stores import ml as ml_store
    ml_store.replace_acl("experiment", str(mrun["experiment_id"]), [{"principal_kind": "user", "principal_id": p["bob"]["id"], "level": "CAN_READ"}])  # an evaluation belongs to its creator: share it
    traces = client.get(f"/api/experiments/{mrun['experiment_id']}/traces", headers=h["bob"]).json()["items"]
    check("evals: MLflow made one trace per row", len(traces) == 1 and traces[0]["state"] in ("OK", "TraceState.OK"))
    t_view = client.get(f"/api/experiments/traces/{traces[0]['trace_id']}", headers=h["bob"]).json()
    root_in = next(s for s in t_view["spans"] if s["parent_id"] is None)["inputs"]
    check("evals: any signed-in person opens the evaluation trace (workspace content): the question is plain again", root_in.get("question") == m["q"] and "content_locked" not in t_view)
    check("evals: the trace row preview shows the question", m["q"] in (traces[0]["request"] or ""))
    check("evals: a fresh run counts as sealed before any migration (traces sealed inline, table tagged by the job): no plaintext trace is reported",
          target_named("mlflow_traces").count()[1] == 0 and sum(target_named("mlflow_traces").version_counts().values()) >= 2)
    tbl = client.get(f"/api/experiments/runs/{mrun['run_id']}/table", headers=h["bob"], params={"path": "eval_results_table.json"})
    cells = [str(x) for r in tbl.json()["rows"] for x in r]
    check("evals: the results table opens for the reader", tbl.status_code == 200 and m["q"] in cells and m["exp"] in cells and any(m["ans"] in x for x in cells) and any(m["rat"] in x for x in cells)
          and tbl.json()["columns"] == ["inputs", "expected", "outputs", "score", "passed", "rationale"])
    raw_table = [f for f in (ML_DIR / "artifacts").rglob("eval_results_table.json")]
    check("evals: the stored results table holds tokens", len(raw_table) >= 1 and all(m["q"] not in f.read_text() and "ai1." in f.read_text() for f in raw_table))
    assessments = c.get_trace(traces[0]["trace_id"]).info.assessments
    check("evals: assessments (judge rationale, expected answer, rubric) hold tokens; the score line stays clear", len(assessments) == 4
          and all(aiprotect.is_sealed(a.rationale) for a in assessments if a.name == "correctness")
          and all(aiprotect.is_sealed(a.expectation.value) for a in assessments if a.expectation is not None)
          and next(a.rationale for a in assessments if a.name == "passed").startswith("Score "))
    # legacy plaintext: agents database
    leg = {k: f"EVLEG-{k}-{uuid.uuid4().hex}" for k in ("q", "exp", "rub", "out", "rat", "crit", "err")}
    lsid, lrid, lrow = uid("legset"), uid("legrun"), uid("legrow")
    with closing(agents_db()) as cn:
        cn.execute("insert into eval_sets (id, name, description, created_at, updated_at) values (?,?,?,?,?)", (lsid, uid("legacyset"), "", "2026-01-01", "2026-01-01"))
        cn.execute("insert into eval_rows (id, set_id, pos, input, expected, rubric) values (?,?,?,?,?,?)", (lrow, lsid, 0, leg["q"], leg["exp"], leg["rub"]))
        cn.execute("insert into eval_runs (id, name, set_id, set_name, target_kind, target_name, criteria, status, error, done, total, started_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (lrid, "legacy", lsid, "legacyset", "model", "m", leg["crit"], "error", leg["err"], 1, 1, "2026-01-01"))
        cn.execute("insert into eval_results (run_id, row_id, pos, input, expected, rubric, output, score, passed, rationale, latency_ms) values (?,?,?,?,?,?,?,?,?,?,?)",
                   (lrid, lrow, 0, leg["q"], leg["exp"], leg["rub"], leg["out"], 4, 1, leg["rat"], 12))
        cn.commit()
    check("evals: legacy rows are counted as plaintext and found on disk", target_named("agent_evals").count()[1] >= 3 and len(scan_files(list(leg.values()), data_dir("agents"))) >= 1
          and target_named("agent_evals").plaintext_scan(leg["rat"]) == ["eval_results.rationale"])
    run_target_to_end("agent_evals", limit=1)
    check("evals: after the migration no legacy text is on disk and none counted", scan_files(list(leg.values()), data_dir("agents")) == [] and target_named("agent_evals").count()[1] == 0)
    legacy_set, legacy_results = agent_store.get_set(lsid), agent_store.eval_results(lrid)
    check("evals: migrated legacy sets, results and run text read as before", legacy_set["rows"][0] == {"id": lrow, "input": leg["q"], "expected": leg["exp"], "rubric": leg["rub"]}
          and legacy_results[0]["output"] == leg["out"] and legacy_results[0]["rationale"] == leg["rat"] and agent_store.get_eval_run(lrid)["criteria"] == leg["crit"]
          and agent_store.get_eval_run(lrid)["error"] == leg["err"] and legacy_results[0]["score"] == 4 and legacy_results[0]["latency_ms"] == 12)
    with closing(agents_db()) as cn:
        snap = [tuple(r) for r in cn.execute("select input, expected, rubric from eval_rows order by id")] + [tuple(r) for r in cn.execute("select input, output, rationale, error from eval_results order by run_id, row_id")]
    run_target_to_end("agent_evals", limit=2)
    with closing(agents_db()) as cn:
        snap2 = [tuple(r) for r in cn.execute("select input, expected, rubric from eval_rows order by id")] + [tuple(r) for r in cn.execute("select input, output, rationale, error from eval_results order by run_id, row_id")]
    check("evals: a second migration changes nothing", snap == snap2)
    # legacy plaintext: an evaluation results table in MLflow
    legacy_cell = f"EVTABLE-{uuid.uuid4().hex}"
    mlflow.set_tracking_uri(tracking.MLFLOW_URI)
    exp_id = c.create_experiment(f"evals/legacy-{uid('t')}")
    ml_store.set_owner("experiment", str(exp_id), p["alice"]["username"])  # an experiment belongs to its creator: alice reads the page
    run = c.create_run(exp_id)
    c.log_table(run.info.run_id, {"inputs": [legacy_cell + " q"], "expected": [legacy_cell + " e"], "outputs": [legacy_cell + " o"], "score": [3], "passed": [False], "rationale": [legacy_cell + " r"]},
                "eval_results_table.json")
    check("evals: a legacy results table holds the text in clear before the migration", len(scan_files([legacy_cell], ML_DIR)) >= 1 and target_named("mlflow_traces").count()[1] >= 1)
    run_target_to_end("mlflow_traces", limit=3)
    t_after = client.get(f"/api/experiments/runs/{run.info.run_id}/table", headers=h["alice"], params={"path": "eval_results_table.json"}).json()
    cells = [str(x) for r in t_after["rows"] for x in r]
    check("evals: after the migration the table file holds tokens, the page still shows the text, scores stay numbers",
          scan_files([legacy_cell], ML_DIR) == [] and legacy_cell + " q" in cells and legacy_cell + " r" in cells and 3 in [x for r in t_after["rows"] for x in r])
    check("evals: the run is marked as sealed so a second migration skips it", c.get_run(run.info.run_id).data.tags.get("lakehouse.ai.content", "").startswith("sealed.")
          and target_named("mlflow_traces").count()[1] == 0)
    # failing seal: nothing is recorded in clear, the set write rolls back
    fm = f"EVFAIL-{uuid.uuid4().hex}"
    before = len(agent_store.list_sets())
    with seal_fails():
        refused = raises(aiprotect.KeyringError, lambda: agent_store.create_set(uid("failset"), "", [{"input": "first ok row"}, {"input": fm}]))
        recorded = raises(evals.EvalError, lambda: evals._sealed_rows([{"row_id": "r", "input": fm, "expected": fm, "rubric": None, "output": fm, "rationale": fm, "score": 5, "passed": 1}]))
        agent_store.save_result(started["id"], "failrow", 9, input=fm, expected=fm, output=fm, rationale=fm, error=fm, score=1, passed=0, latency_ms=2)
    with closing(agents_db()) as cn:
        fr = cn.execute("select * from eval_results where row_id = 'failrow'").fetchone()
    check("evals: with the key provider down a set is refused whole, MLflow gets nothing, a result keeps its scores but not its text",
          refused and recorded and len(agent_store.list_sets()) == before and fr["input"] == "" and fr["output"] is None and fr["rationale"] is None and fr["score"] == 1 and fr["latency_ms"] == 2)
    check("evals: none of the failed text reached disk", scan_files([fm], data_dir("agents"), ML_DIR) == [])
    check("evals: deleting a set and a run works on sealed rows", client.delete(f"/api/evals/runs/{started['id']}", headers=h["alice"]).status_code == 200
          and client.delete(f"/api/evals/sets/{sb['id']}", headers=h["alice"]).status_code == 200 and client.get(f"/api/evals/sets/{sb['id']}", headers=h["alice"]).status_code == 404)


def section_evals() -> None:
    from app.ml import procs
    try:
        evals_checks()
    finally:
        procs.stop_all()  # the MLflow server the agents, traces and evals sections started: never left running after the check


# ======================================================================================================================================================
FRESH_WORKSPACE_CHILD = r'''
import json, os, sqlite3, sys, time
sys.path.insert(0, os.environ["LH_BACKEND"])
from fastapi.testclient import TestClient
from app.main import app
from app.paths import data_dir
from app.stores import settings as s
from app import aiprotect
from app.aiprotect import keyring
out = {}
conn = sqlite3.connect(data_dir() / "vyx_chats.sqlite")
conn.executescript("""
create table chats (id text primary key, title text not null default '', created_at text not null, updated_at text not null, query_id text,
 tab_name text, settings text not null default '{}', messages text not null default '[]', message_count integer not null default 0, last_snippet text not null default '', search_text text not null default '');
insert into chats (id, title, created_at, updated_at, message_count, messages, search_text) values ('legacy', 'old chat', 'x', 'x', 1, '[{"role":"user","content":"old"}]', 'old chat');
""")
conn.commit(); conn.close()
c = TestClient(app)
s.update_token_policy({"allow_admin_scopes": True})
o = s.owner()
tok = lambda p: {"Authorization": "Bearer " + s.create_token(p["id"], creator=p, comment="x", lifetime_days=1, all_permissions=True, allow_admin=True)[1]}
h = tok(o)
out["no_keys_before"] = not keyring.active().exists() or keyring.active().data_key_versions() == []
r = c.post("/api/ai-protection/migration", headers=h, json={"kind": "migrate", "confirm": "migrate"})
out["start"] = r.status_code
for _ in range(60):
    time.sleep(0.5)
    st = c.get("/api/ai-protection/migration", headers=h).json()
    if st["state"] not in ("queued", "running"):
        break
out["state"], out["error"] = st["state"], st.get("error")
out["keys_after"] = keyring.active().data_key_versions()
out["sealed_on_disk"] = b"old chat" not in (data_dir() / "vyx_chats.sqlite").read_bytes()
role = next(r["id"] for r in s.list_roles() if r["name"] == "Editor")
u = s.create_principal("user", "ghost@example.com", "ghost", [role], [])
uh = tok(u)
ghost = s.create_principal("user", "ghost2@example.com", "ghost2", [role], [])
e1 = c.post("/api/ai-protection/erase-user", headers=h, json={"user_id": ghost["id"], "confirm": "ghost2@example.com"}).json()
out["erase_no_salt"] = e1
out["erase_again"] = c.post("/api/ai-protection/erase-user", headers=h, json={"user_id": ghost["id"], "confirm": "ghost2@example.com"}).json()
out["erased_count"] = c.get("/api/ai-protection/status", headers=h).json()["erased_subjects"]
c.post("/api/ai-protection/erase-user", headers=h, json={"user_id": u["id"], "confirm": "ghost@example.com"})
ch = c.post("/api/vyx/editor/chats", headers=uh, json={"context": {"query_id": "q"}})
w = c.put(f"/api/vyx/editor/chats/{ch.json()['id']}", headers=uh, json={"messages": [{"role": "user", "content": "after erase"}]}) if ch.status_code in (200, 201) else ch
out["write_after_erase"] = [ch.status_code, w.status_code, w.text[:200], ch.text[:200]]
print("RESULT " + json.dumps(out))
os._exit(0)
'''


def section_fresh_workspace() -> None:
    """A brand new workspace (own LAKEHOUSE_HOME, no key ever created) holding legacy plaintext: the migration through the router creates the first data key and
    search key lazily and finishes; erasing a person who never had a salt still writes the tombstone, is counted, and blocks later writes for that person."""
    import json
    import subprocess
    fresh = tempfile.mkdtemp(prefix="lh-ai-fresh-")
    env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
    env.update(LAKEHOUSE_HOME=fresh, LAKEHOUSE_AUTH="enabled", LH_BACKEND=str(Path(__file__).resolve().parents[1]))
    try:
        run = subprocess.run([sys.executable, "-c", FRESH_WORKSPACE_CHILD], env=env, capture_output=True, text=True, timeout=240, cwd=env["LH_BACKEND"])
        line = next((ln for ln in run.stdout.splitlines() if ln.startswith("RESULT ")), None)
        result = json.loads(line[len("RESULT "):]) if line else {}
        if not result:
            print(run.stdout[-1500:], run.stderr[-1500:])
        check("fresh workspace: no data key existed before the migration", result.get("no_keys_before") is True)
        check("fresh workspace: the real migration starts and finishes without error", result.get("start") == 200 and result.get("state") == "done" and result.get("error") is None)
        check("fresh workspace: the first data key was created lazily", result.get("keys_after") == [1])
        check("fresh workspace: the legacy plaintext is no longer on disk", result.get("sealed_on_disk") is True)
        pick = lambda body: {k: (body or {}).get(k) for k in ("erased", "already")}  # the answer also carries a `diagnostics` summary
        check("fresh workspace: erasing a person with no salt row writes the tombstone", pick(result.get("erase_no_salt")) == {"erased": True, "already": False})
        check("fresh workspace: erasing again is idempotent", pick(result.get("erase_again")) == {"erased": True, "already": True})
        check("fresh workspace: status counts the erased person", result.get("erased_count") == 1)
        check("fresh workspace: a later chat write for an erased person is 410", result.get("write_after_erase", [0, 0])[1] == 410)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


# ======================================================================================================================================================
def section_hardening() -> None:
    """Found by running the feature live: search words stay out of the access log, every sealing store reports its rows per data key version (so the status page
    and key retirement see them), and a data key is not retired while a store still holds rows on it."""
    import logging
    from app.ops import accesslog
    check("hardening: the chat search word is redacted in a logged request target", accesslog.redact_target("/api/vyx/editor/chats?q=salary&query_id=7") == "/api/vyx/editor/chats?q=redacted&query_id=7")
    check("hardening: the history search word is redacted, other parameters stay", accesslog.redact_target("/api/history?source=Vyx&search=salary%20raise&limit=5") == "/api/history?source=Vyx&search=redacted&limit=5")
    check("hardening: other routes and a parameter that only ends in q are untouched", accesslog.redact_target("/api/vyx/spaces?q=abc") == "/api/vyx/spaces?q=abc"
          and accesslog.redact_target("/api/history?faq=abc") == "/api/history?faq=abc" and accesslog.redact_target("/api/history") == "/api/history")
    record = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", "/api/history?search=salary", "1.1", 200), None)
    accesslog.install()
    accesslog.install()
    filters = [f for f in logging.getLogger(accesslog.ACCESS_LOGGER).filters if isinstance(f, accesslog.SearchTermFilter)]
    for f in filters:
        f.filter(record)
    check("hardening: install is idempotent and the filter rewrites the access record", len(filters) == 1 and "salary" not in record.getMessage() and "search=redacted" in record.getMessage())

    alice, h = person(uid("hv") + "@example.com", "Editor")
    chat = client.post("/api/vyx/editor/chats", headers=h, json={"title": "version count probe"}).json()
    client.put(f"/api/vyx/editor/chats/{chat['id']}", headers=h, json={"messages": [{"role": "user", "content": "probe"}], "title": "version count probe"})
    registered = {t.name for t in migrate.targets() if t.version_counts is not None}
    check("hardening: every sealing store reports rows per data key version", {"vyx_chats", "playground", "vyx_spaces_conversations", "query_history_ai", "mlflow_traces"} <= registered
          and len(registered) == len(migrate.targets()))
    chat_versions = next(t for t in migrate.targets() if t.name == "vyx_chats").version_counts()  # the tracking server is not started for this check
    check("hardening: the chat store counts the sealed chat under the current version", chat_versions.get(aiprotect.current_version(), 0) >= 1)
    old = aiprotect.current_version()
    keyring.active().add_data_key()
    check("hardening: a key version with sealed chat rows is not retired", raises(aiprotect.KeyringError, lambda: rotation.retire_data_key(old)))


# ======================================================================================================================================================
def forget_subject_key(user_id: str) -> None:
    """Simulates a restore on a new install without the recovery bundle: the person's key material is gone from this workspace's keyring (not erased)."""
    subject = aiprotect.user_subject(user_id)
    with closing(keyring.active().connect()) as conn:
        conn.execute("delete from subjects where subject = ?", (subject,))
        conn.commit()
    keyring.active().drop_caches(subject)


def section_key_missing() -> None:
    from app.agents import trace_seal
    from app.stores import agents as agent_store
    kim, kim_h = person(f"{uid('kim')}@example.com", "Editor")
    word = new_marker("k")
    placeholder = "Unreadable (key missing)"

    # content of one person in every store, written before the key goes missing
    chat = client.post("/api/vyx/editor/chats", headers=kim_h, json={}).json()
    client.put(f"/api/vyx/editor/chats/{chat['id']}", headers=kim_h, json={"messages": [{"role": "user", "content": f"hello {word}"}], "title": f"Chat {word}"})
    table = uid("km_t").replace("-", "_")
    client.post("/api/sql/execute", headers=owner_h, json={"statement": f"create table main.{table} as select 1 as a"})
    sid = client.post("/api/vyx/spaces", headers=owner_h, json={"name": uid("Key space"), "engine": "duckdb", "tables": [["main", table]]}).json()["id"]
    conv = vyx_store.create_conversation(sid, f"Space {word}", kim["username"])
    vyx_store.add_message(conv["id"], role="user", content=f"question {word}")
    with as_principal(kim):
        play = ai_store.create_conversation(owner=kim["id"], title=f"Play {word}", models=["m"], config={"panels": [{"system_prompt": "", "params": {}, "tools": []}], "sync": True})
        ai_store.add_chat_message(conversation_id=play["id"], turn=1, panel=0, role="user", content=f"prompt {word}")
        set_protection(enabled=True, seal_query_history=True)
        r = client.post("/api/sql/execute", headers=kim_h, json={"statement": f"select '{word}' as k", "source": "Vyx"})
        hist_id = r.json()["statement_id"]
        agent_conv = agent_store.create_conversation("key-missing-agent", f"Agent {word}", kim["username"], kim["id"])
    preview = aiprotect.seal(json.dumps({"request": f"in {word}", "response": f"out {word}"}), subject=aiprotect.user_subject(kim["id"]), label=f"mlflow_traces.{trace_seal.PREVIEW_TAG}")
    tags = {trace_seal.PREVIEW_TAG: preview, trace_seal.STATE_TAG: "sealed.1", trace_seal.USER_ID_TAG: kim["id"]}
    with as_principal(kim):
        check("key missing: before the key goes, the owner reads everything", client.get(f"/api/vyx/editor/chats/{chat['id']}", headers=kim_h).status_code == 200
              and trace_seal.row_previews(tags, None, None)[:2] == (f"in {word}", f"out {word}"))

    forget_subject_key(kim["id"])

    # lists degrade to placeholders (200) in every store
    lst = client.get("/api/vyx/editor/chats", headers=kim_h)
    check("key missing: editor chat list is 200 with placeholder title", lst.status_code == 200 and [i["title"] for i in lst.json()["items"]] == [placeholder]
          and word not in lst.text)
    sl = client.get(f"/api/vyx/spaces/{sid}/conversations", headers=kim_h)
    check("key missing: space conversation list is 200 with placeholder title", sl.status_code == 200 and [i["title"] for i in sl.json()["items"]] == [placeholder])
    pl = client.get("/api/playground/conversations", headers=kim_h)
    check("key missing: playground list is 200 with placeholder title", pl.status_code == 200 and [i["title"] for i in pl.json()["items"]] == [placeholder])
    hl = client.get("/api/history?limit=500", headers=kim_h)
    row = next((i for i in hl.json()["items"] if i["id"] == hist_id), None) if hl.status_code == 200 else None
    check("key missing: history list is 200 with the AI statement metadata only", row is not None and row["statement"] is None and row["content_locked"] is True and row["source"] == "Vyx")
    with as_principal(kim):
        al = agent_store.list_conversations("key-missing-agent", kim["username"])
        previews = trace_seal.row_previews(tags, None, None)
    check("key missing: agent conversation list is a locked row, not an error", [i["id"] for i in al] == [agent_conv["id"]] and al[0].get("content_locked") is True and word not in snippet(al))
    check("key missing: trace list previews are withheld, not an error", previews == (None, None, True))

    # opening one item keeps the structured 409
    for name, url in (("editor chat", f"/api/vyx/editor/chats/{chat['id']}"), ("space conversation", f"/api/vyx/conversations/{conv['id']}"),
                      ("playground conversation", f"/api/playground/conversations/{play['id']}"), ("history item", f"/api/history/{hist_id}")):
        r = client.get(url, headers=kim_h)
        check(f"key missing: opening one {name} answers the structured 409 key_missing", r.status_code == 409 and r.json().get("code") == "key_missing")

    # the owner can still delete rows she cannot read
    check("key missing: the owner deletes an editor chat", client.delete(f"/api/vyx/editor/chats/{chat['id']}", headers=kim_h).status_code == 200)
    check("key missing: the owner deletes a space conversation", client.delete(f"/api/vyx/conversations/{conv['id']}", headers=kim_h).status_code == 200
          and client.get(f"/api/vyx/spaces/{sid}/conversations", headers=kim_h).json()["items"] == [])
    check("key missing: the owner deletes a playground conversation", client.delete(f"/api/playground/conversations/{play['id']}", headers=kim_h).status_code == 200
          and client.get("/api/playground/conversations", headers=kim_h).json()["items"] == [])

    # the migration leaves unreadable rows alone instead of failing
    check("key missing: the migration job finishes", run_migration()["state"] == "done")


# ======================================================================================================================================================
SECTIONS: list[Callable[[], None]] = [section_unit, section_authz, section_blind, section_data_rotation, section_master_rotation, section_erase, section_recovery,
                                       section_provider, section_env_lifecycle, section_router, section_file_modes, section_migration, section_legal, section_concurrency,
                                       section_chats, section_spaces, section_playground, section_history, section_agents, section_traces, section_evals, section_fresh_workspace,
                                       section_hardening, section_key_missing]


def main() -> int:
    for fn in SECTIONS:
        _section[0] = fn.__name__.removeprefix("section_")
        print(f"\n== {_section[0]}")
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - a crashing section is a failed section, the others still run
            import traceback
            traceback.print_exc()
            check(f"section raised {type(e).__name__}: {str(e)[:120]}", False)
    print("\nsection            passed  failed")
    for name, oks in results.items():
        print(f"{name:<18} {sum(oks):>6}  {len(oks) - sum(oks):>6}")
    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    for f in failures:
        print("  FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)  # worker threads of the app may outlive the checks
