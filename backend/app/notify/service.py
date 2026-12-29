# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Notification service. Other code calls `emit(event, payload)`; delivery happens on a worker thread.

payload: {"title", "body", "url" (app-relative link), "owner" (username of who the event is about), optional "kind" overriding the
event's severity (success, info, warning, failure)} plus event specific ids.
Audience: dashboard events go to the viewers chosen on that dashboard (users, groups, emails); every other event goes to the
user named in `owner` (falling back to the workspace owner). Each recipient receives it on the channels they picked for that
event on their notification settings page: in-app, email (Apprise through the workspace mail server), their own Apprise
destinations, and browser push. Every attempt is written to the delivery log.
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlparse

import apprise

from app import notifier
from app.auth import config as auth_config
from app.notify import push, stream
from app.notify.events import CHANNELS, EVENTS, default_prefs
from app.stores import notify as store
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notify")
_APPRISE_KIND = {"failure": "ERROR", "warning": "TRIGGERED", "info": "INFO", "success": "INFO", "test": "TEST"}
KINDS = ("success", "info", "warning", "failure")


def emit(event: str, payload: dict[str, Any]) -> None:
    """Fire and forget. Never raises: a notification problem must not break the job, alert or request that raised the event."""
    if event not in EVENTS:
        log.error("emit: unknown notification event %r", event)
        return
    try:
        _pool.submit(_safe_dispatch, event, payload)
    except RuntimeError:
        log.exception("emit: notification pool unavailable")


def _safe_dispatch(event: str, payload: dict[str, Any]) -> None:
    try:
        from app.ops import webhooks  # local: the ops package imports the notify event catalogue
        webhooks.enqueue_event(event, payload)  # never raises; outbound webhooks see every event, whoever the in-app audience is
    except Exception:  # noqa: BLE001
        log.exception("webhook queue for %s failed", event)
    try:
        dispatch(event, payload)
    except Exception:  # noqa: BLE001
        log.exception("notification for %s failed", event)


# ---------------------------------------------------------------- recipients

def resolve_user(name: str | None) -> dict[str, Any] | None:
    """The active user an `owner` string refers to: username, the part before @, or display name."""
    if not name:
        return None
    users = [u for u in settings_store.list_principals("user") if u["active"]]
    low = name.strip().lower()
    for pick in (lambda u: u["username"].lower() == low, lambda u: u["username"].split("@")[0].lower() == low, lambda u: u["display_name"].lower() == low):
        for u in users:
            if pick(u):
                return u
    return None


def _owner_principal() -> dict[str, Any] | None:
    try:
        return settings_store.owner()
    except settings_store.StoreError:
        return None


def audience(event: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(principals, extra email addresses) for an event."""
    if event.startswith("dashboard."):
        v = store.get_viewers(str(payload.get("dashboard_id", "")))
        if not (v["users"] or v["groups"] or v["emails"]) or (event == "dashboard.refreshed" and not v["on_refresh"]):
            return [], []
        ids: dict[str, dict[str, Any]] = {}
        for uid in v["users"]:
            try:
                p = settings_store.get_principal(uid, "user")
            except settings_store.StoreError:
                continue
            if p["active"]:
                ids[p["id"]] = p
        for gid in v["groups"]:
            try:
                g = settings_store.get_group(gid)
            except settings_store.StoreError:
                continue
            for m in g["members"]:
                if m["kind"] == "user":
                    try:
                        p = settings_store.get_principal(m["id"], "user")
                    except settings_store.StoreError:
                        continue
                    if p["active"]:
                        ids[p["id"]] = p
        return list(ids.values()), list(v["emails"])
    if event.startswith("access_request."):  # account-level: everyone who may read the queue, not the owner of an object
        from app.auth import rbac  # local: the identity layer imports this package's stores

        people = []
        for pid in rbac.account_holders("access_requests.read"):
            try:
                people.append(settings_store.get_principal(pid, "user"))
            except settings_store.StoreError:
                continue
        return people, []
    if event.startswith("onboarding."):  # everyone who manages the setup companion in this workspace, except the person who asked (`except_id`)
        from app.auth import rbac  # local: the identity layer imports this package's stores

        people = []
        for pid in rbac.holders("onboarding.manage", kinds=("user",)):
            if pid == payload.get("except_id"):
                continue
            try:
                people.append(settings_store.get_principal(pid, "user"))
            except settings_store.StoreError:
                continue
        return people, []
    if event.startswith("diagnostics."):  # everyone who manages diagnostics, plus the recipients named in its settings
        from app.diagnostics import alerts  # local: diagnostics reads the identity and notification stores

        return alerts.recipients(), []
    who = resolve_user(payload.get("owner")) or _owner_principal()
    return ([who] if who else []), []


# ---------------------------------------------------------------- channels

def _mail_server_url() -> str | None:
    enc = store.get_config("mail_server")
    return push.vault.decrypt(enc)["url"] if enc else None


def send_email(address: str, title: str, body: str, kind: str, *, html: bool = False) -> tuple[bool, str | None]:
    base = _mail_server_url()
    if not base:
        return False, "No workspace mail server is configured. An admin can set one up on the notification settings page."
    url = f"{base}{'&' if '?' in base else '?'}to={quote(address)}"
    return notifier.send(url, title, body, _APPRISE_KIND.get(kind, "INFO"), html=html)


def _log(pid: str | None, event: str, title: str, channel: str, target: str, ok: bool, error: str | None) -> dict[str, Any]:
    store.record_delivery(pid, event, title, channel, target, ok, error)
    if not ok:
        log.warning("notification %s via %s to %s failed: %s", event, channel, target, error)
    return {"channel": channel, "target": target, "ok": ok, "error": error}


def deliver(principal: dict[str, Any], event: str, title: str, body: str, url: str | None, kind: str,
            channels: list[str] | None = None) -> list[dict[str, Any]]:
    """Send one message to one user on their chosen channels (or `channels`). Returns one result per attempt."""
    pid = principal["id"]
    settings = store.get_user_settings(pid)
    chosen = channels if channels is not None else settings["prefs"].get(event, default_prefs().get(event, ["in_app"]))
    full_url = f"{auth_config.frontend_url()}{url}" if url and url.startswith("/") else url
    text = f"{body}\n{full_url}" if full_url else body
    results: list[dict[str, Any]] = []
    for ch in chosen:
        if ch not in CHANNELS:
            continue
        try:
            if ch == "in_app":
                store.add_notification(pid, event, title, body, url, kind)
                stream.wake(pid)
                results.append(_log(pid, event, title, ch, principal["username"], True, None))
            elif ch == "email":
                if not settings["email"]:
                    results.append(_log(pid, event, title, ch, "(no address)", False, "You have not set an email address"))
                    continue
                ok, err = send_email(settings["email"], title, text, kind)
                results.append(_log(pid, event, title, ch, settings["email"], ok, err))
            elif ch == "webhook":
                for d in store.list_destinations(pid, with_url=True):
                    ok, err = notifier.send(push.vault.decrypt(d["url"])["url"], title, text, _APPRISE_KIND.get(kind, "INFO"))
                    store.record_destination_result(d["id"], ok, err)
                    results.append(_log(pid, event, title, ch, d["masked"], ok, err))
            elif ch == "push":
                for s in store.list_subscriptions(pid):
                    ok, err, gone = push.send(s["endpoint"], push.vault.decrypt(s["keys"]), {"title": title, "body": body, "url": full_url, "event": event})
                    if gone:
                        store.delete_subscription(s["id"], None)
                    else:
                        store.record_subscription_result(s["id"], ok, err)
                    results.append(_log(pid, event, title, ch, s["endpoint"].split("/")[2] if "//" in s["endpoint"] else s["endpoint"], ok, err))
        except Exception as e:  # noqa: BLE001 - one broken channel must not block the others
            results.append(_log(pid, event, title, ch, principal["username"], False, str(e)[:300]))
    return results


def deliver_account(principals: list[dict[str, Any]], event: str, title: str, body: str, url: str | None, kind: str) -> list[dict[str, Any]]:
    """Account-level events are raised by the control plane, which has no bell of its own: each environment keeps its people's notification center and channel choices in
    its own state directory. So the event goes into the center of every environment that has one (a person sees it wherever they are working), on the channels the person
    chose there (in-app by default, email when they enabled it and have an address; one email per address). Browser push and personal destinations are per environment
    session and not used for these."""
    from pathlib import Path

    from app.stores import environments as control  # local: the environment store imports the notification stores too

    results: list[dict[str, Any]] = []
    mailed: set[str] = set()
    full = f"{auth_config.frontend_url()}{url}" if url and url.startswith("/") else url
    for env in control.list_envs():
        root = Path(env["data_root"])
        if not (root / "notify").is_dir():
            continue
        for p in principals:
            try:
                mine = store.get_user_settings_at(root, p["id"])
                chosen = mine["prefs"].get(event, default_prefs().get(event, ["in_app"]))
                if "in_app" in chosen:
                    store.add_notification_at(root, p["id"], event, title, body, url, kind)
                    results.append(_log(p["id"], event, title, "in_app", p["username"], True, None))
                if "email" in chosen and mine["email"] and mine["email"] not in mailed:
                    mailed.add(mine["email"])
                    ok, err = send_email(mine["email"], title, f"{body}\n{full}" if full else body, kind)
                    results.append(_log(p["id"], event, title, "email", mine["email"], ok, err))
            except Exception as e:  # noqa: BLE001 - one broken environment must not stop the others
                results.append(_log(p["id"], event, title, "in_app", env["slug"], False, str(e)[:300]))
    return results


def dispatch(event: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Synchronous delivery (what the worker thread runs). Returns every attempt made."""
    meta = EVENTS[event]
    kind = payload.get("kind") if payload.get("kind") in KINDS else meta["kind"]
    title = str(payload.get("title") or meta["label"])
    body = str(payload.get("body") or "")
    url = payload.get("url")
    principals, emails = audience(event, payload)
    if event.startswith("access_request."):
        return deliver_account(principals, event, title, body, url, kind)
    results: list[dict[str, Any]] = []
    for p in principals:
        results += deliver(p, event, title, body, url, kind)
    for address in emails:
        full = f"{auth_config.frontend_url()}{url}" if url and url.startswith("/") else url
        ok, err = send_email(address, title, f"{body}\n{full}" if full else body, kind)
        results.append(_log(None, event, title, "email", address, ok, err))
    return results


def validate_apprise(url: str) -> dict[str, str]:
    return notifier.validate(url)


def validate_mail_server(url: str) -> dict[str, str]:
    info = notifier.validate(url)
    obj = apprise.Apprise.instantiate(url.strip())
    if obj is None or str(obj.service_name).lower().replace("-", "") != "email":
        raise ValueError("The mail server must be an email URL such as mailtos://user:app-password@smtp.example.com:587")
    try:
        port = urlparse(url.strip()).port
    except ValueError:
        port = -1
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("The mail server port must be a number from 1 to 65535")
    return info


def set_mail_server(url: str | None) -> dict[str, Any]:
    if url:
        info = validate_mail_server(url)
        store.set_config("mail_server", push.vault.encrypt({"url": url.strip()}))
        return {"configured": True, "masked": info["masked"]}
    store.set_config("mail_server", None)
    return {"configured": False, "masked": None}


def mail_server_status() -> dict[str, Any]:
    url = _mail_server_url()
    return {"configured": bool(url), "masked": notifier.describe(url)["masked"] if url else None}
