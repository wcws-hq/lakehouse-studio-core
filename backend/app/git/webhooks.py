# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Inbound push webhooks: POST /api/webhooks/git/<provider>/<repo-id> starts the jobs linked to the pushed branch.

Authenticity comes from the per-repository secret and nothing else (the endpoint is public so hosting services can reach it):
  github   X-Hub-Signature-256: sha256=<hex HMAC-SHA256 of the raw body>
  gitlab   X-Gitlab-Token: <secret>
  generic  X-Hub-Signature-256 as for GitHub, body {"ref": "refs/heads/main", "after": "<sha>"}
Every comparison is constant time. Only requests that pass the signature check are recorded in the replay table, keyed by the
provider's delivery id (X-GitHub-Delivery, X-Gitlab-Event-UUID or Idempotency-Key, else the SHA-256 of the body), so a captured
request cannot be sent again. Rejected requests are logged without any payload.
"""
import fnmatch
import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any

from app.git import service
from app.stores import git as store
from app.stores.settings import record_audit

log = logging.getLogger("uvicorn.error")

PROVIDERS = ("github", "gitlab", "generic")
MAX_BODY = 2_000_000
# Unauthenticated callers can only produce rejected deliveries; bound what they cost. A client that fails this often in the window is refused
# before the signature is even computed, and past the per-repository threshold rejections stop writing delivery and audit rows.
FAIL_WINDOW_SECONDS = 60.0
MAX_FAILURES_PER_CLIENT = 10
MAX_LOGGED_FAILURES_PER_REPO = 20
_MAX_TRACKED = 4096
_fail_lock = threading.Lock()
_failures: dict[tuple[str, str], list[float]] = {}


def _recent(key: tuple[str, str], now: float) -> list[float]:
    stamps = [t for t in _failures.get(key, ()) if now - t < FAIL_WINDOW_SECONDS]
    if stamps:
        _failures[key] = stamps
    else:
        _failures.pop(key, None)
    return stamps


def _client_blocked(client: str) -> bool:
    with _fail_lock:
        return len(_recent(("client", client), time.monotonic())) >= MAX_FAILURES_PER_CLIENT


def _note_failure(client: str, repo_id: str) -> bool:
    """Count a rejected delivery; True while this repository's rejections may still be written to the delivery log and audit trail."""
    now = time.monotonic()
    with _fail_lock:
        if len(_failures) > _MAX_TRACKED:
            for key in list(_failures):
                _recent(key, now)
            if len(_failures) > _MAX_TRACKED:
                _failures.clear()
        for key in (("client", client), ("repo", repo_id)):
            _failures[key] = [*_recent(key, now), now]
        return len(_failures[("repo", repo_id)]) <= MAX_LOGGED_FAILURES_PER_REPO


class Rejected(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def _verify(provider: str, secret: str, headers: dict[str, str], body: bytes) -> None:
    if provider == "gitlab":
        given = headers.get("x-gitlab-token", "")
        if not given or not hmac.compare_digest(given.encode(), secret.encode()):
            raise Rejected(401, "Invalid token")
        return
    header = headers.get("x-hub-signature-256", "")
    if not header.startswith("sha256="):
        raise Rejected(401, "Missing X-Hub-Signature-256 header")
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(header[len("sha256="):].strip().lower().encode(), expected.encode()):
        raise Rejected(401, "Invalid signature")


def _delivery_key(provider: str, headers: dict[str, str], body: bytes) -> str:
    named = {"github": "x-github-delivery", "gitlab": "x-gitlab-event-uuid"}.get(provider)
    raw = (named and headers.get(named)) or headers.get("idempotency-key") or headers.get("x-delivery-id")
    return f"id:{raw}" if raw else "body:" + hashlib.sha256(body).hexdigest()


def _event(provider: str, headers: dict[str, str]) -> str:
    if provider == "github":
        return headers.get("x-github-event", "")
    if provider == "gitlab":
        return {"Push Hook": "push", "Tag Push Hook": "tag_push"}.get(headers.get("x-gitlab-event", ""), headers.get("x-gitlab-event", ""))
    return "push"


def _push_info(payload: dict[str, Any]) -> dict[str, Any]:
    ref = str(payload.get("ref") or "")
    sha = str(payload.get("after") or payload.get("checkout_sha") or "")
    who = payload.get("pusher") or {}
    pusher = (who.get("name") if isinstance(who, dict) else None) or payload.get("user_username") or payload.get("user_name") or (payload.get("sender") or {}).get("login")
    return {"ref": ref, "branch": ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None, "sha": sha, "pusher": pusher}


def matches(patterns: list[str], branch: str) -> bool:
    return not patterns or any(fnmatch.fnmatchcase(branch, p) for p in patterns)


def handle(provider: str, repo_id: str, headers: dict[str, str], body: bytes, client: str = "") -> tuple[int, dict[str, Any]]:
    """Verify and process one delivery. Returns (HTTP status, JSON body)."""
    if provider not in PROVIDERS:
        return 404, {"detail": "Unknown provider"}
    if _client_blocked(client):
        return 429, {"detail": "Too many rejected deliveries from this address; try again in a minute"}
    try:
        row = store.get_repo(repo_id)
    except store.NotFound:
        return 404, {"detail": "Unknown repository"}
    if len(body) > MAX_BODY:
        return 413, {"detail": "Payload too large"}
    try:
        _verify(provider, service.webhook_secret(row), headers, body)
    except Rejected as e:
        if _note_failure(client, repo_id):
            store.record_delivery(repo_id, provider, None, None, None, None, None, "rejected", e.reason, [])
            record_audit(f"webhook:{provider}", "git.webhook.rejected", "git_repo", repo_id, row["name"], {"reason": e.reason}, "denied")
        return e.status, {"detail": e.reason}
    key = _delivery_key(provider, headers, body)
    event = _event(provider, headers)
    if not store.mark_seen(repo_id, key):
        store.record_delivery(repo_id, provider, key.split(":", 1)[1] if key.startswith("id:") else None, event, None, None, None, "replay",
                              "This delivery was already processed", [])
        record_audit(f"webhook:{provider}", "git.webhook.replay", "git_repo", repo_id, row["name"], None, "denied")
        return 409, {"detail": "Replay: this delivery was already processed"}
    delivery_id = key.split(":", 1)[1] if key.startswith("id:") else None
    if event == "ping":
        store.record_delivery(repo_id, provider, delivery_id, event, None, None, None, "ignored", "Ping received; the webhook is set up correctly", [])
        return 200, {"status": "pong"}
    if event != "push":
        store.record_delivery(repo_id, provider, delivery_id, event, None, None, None, "ignored", f"Event {event or 'unknown'!r} is not a branch push", [])
        return 200, {"status": "ignored", "reason": f"Event {event!r} is not a branch push"}
    try:
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        store.record_delivery(repo_id, provider, delivery_id, event, None, None, None, "ignored", "The payload is not a JSON object", [])
        return 400, {"detail": "The payload is not a JSON object"}
    info = _push_info(payload)
    branch, sha = info["branch"], info["sha"]
    if branch is None or not sha or set(sha) == {"0"}:
        why = "Not a branch update (tag push or branch deletion)"
        store.record_delivery(repo_id, provider, delivery_id, event, branch, sha or None, info["pusher"], "ignored", why, [])
        return 200, {"status": "ignored", "reason": why}
    if not all(c in "0123456789abcdefABCDEF" for c in sha) or len(sha) < 7 or len(sha) > 64:
        store.record_delivery(repo_id, provider, delivery_id, event, branch, None, info["pusher"], "ignored", "Invalid commit id", [])
        return 400, {"detail": "Invalid commit id"}
    from app.routers import jobs as jobs_router
    from app.stores import jobs as jobs_store

    runs: list[int] = []
    skipped: list[str] = []
    push = {"repo_id": repo_id, "branch": branch, "sha": sha, "provider": provider, "pusher": info["pusher"]}
    for trig in store.list_triggers(repo_id=repo_id):
        if not trig["enabled"] or not matches(trig["branches"], branch):
            continue
        job = jobs_store.get_job(trig["job_id"])
        if job is None or not job["tasks"]:
            skipped.append(f"job {trig['job_id']}")
            continue
        try:
            runs.append(jobs_router.launch_run(job, "git_push", None, git={"push": push}))
        except Exception as e:  # noqa: BLE001 - one broken job must not stop the others
            log.exception("push trigger: job %s could not start", job["id"])
            skipped.append(f"{job['name']}: {e}")
    detail = f"{len(runs)} run(s) started" + (f"; skipped {', '.join(skipped)}" if skipped else "")
    store.record_delivery(repo_id, provider, delivery_id, event, branch, sha, info["pusher"], "accepted" if runs else "ignored",
                          detail if runs or skipped else f"No job is linked to branch {branch!r}", runs)
    record_audit(f"webhook:{provider}", "git.webhook.push", "git_repo", repo_id, row["name"], {"branch": branch, "sha": sha, "runs": runs})
    try:
        from app.notify import emit

        emit("git.push", {"title": f"Push to {row['name']}/{branch}", "body": f"{info['pusher'] or 'Someone'} pushed {sha[:8]} to {branch}. {detail}.",
                          "url": f"/workspace/repos?repo={repo_id}&tab=webhooks", "owner": row["owner"]})
    except Exception:  # noqa: BLE001 - a notification problem must not fail the delivery
        log.exception("git.push notification failed")
    return 202, {"status": "accepted", "branch": branch, "sha": sha, "runs": runs, "skipped": skipped}
