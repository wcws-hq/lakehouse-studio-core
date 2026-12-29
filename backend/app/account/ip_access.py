# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""IP access lists of the account: the checks every request goes through, and the changes an account admin makes.

Rules (see `ip_rules.py`): ALLOW and BLOCK lists, each with a label and an enabled flag, under one master switch (Databricks `enableIpAccessLists`). The proxy
asks `check` for every request except the health check and Delta Sharing (recipients have their own address lists); each environment's API process asks it again
with the address in the proxy's signed claim.

Changes (`create`, `replace`, `update`, `delete`, `set_enabled`) run in one write transaction against the lists they replace, and each is refused with 409
`ip_lockout` when it would stop the caller's own address from passing, unless the caller sends `force`. A change that alters nothing writes and audits nothing, so
repeating a request is safe. Every change is audited (`account_audit`) with a before and after summary; a refused lockout is audited as denied.
"""
import logging
import sqlite3
from typing import Any, NamedTuple

from app.account import ip_rules
from app.stores import account
from app.stores import ip_access as store
from app.stores.settings import unseen

log = logging.getLogger("uvicorn.error")

SHARING_PREFIX = "/api/sharing/delta/"
LOCKOUT = "ip_lockout"
_FIELDS = {"label", "list_type", "ip_addresses", "enabled"}
_AUDIT_ENTRIES = 50  # entries named in an audit row; the counts are always exact


class IpAccessError(Exception):
    """A refusal in the Databricks error shape: `error_code` and `message`, our own `code` for the web app."""

    def __init__(self, status: int, error_code: str, message: str, code: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.error_code, self.message, self.code, self.extra = status, error_code, message, code, extra

    def body(self) -> dict[str, Any]:
        return {"error_code": self.error_code, "message": self.message, "detail": self.message, **({"code": self.code} if self.code else {}), **self.extra}


def invalid(message: str) -> IpAccessError:
    return IpAccessError(400, "INVALID_PARAMETER_VALUE", message)


class Actor(NamedTuple):
    id: str
    name: str


def actor_of(principal: dict[str, Any]) -> Actor:
    return Actor(principal["id"], principal["username"])


# ------------------------------------------------------------------------------------------------------------------------------------------------ the gate

def exempt(path: str) -> bool:
    """The paths no list applies to: the health check, and Delta Sharing (its recipients have their own address lists, `app/sharing/access.py`)."""
    return path == "/api/health" or path.startswith(SHARING_PREFIX)


def passes(client: str | None) -> bool:
    return ip_rules.passes(store.snapshot().rules, client)


def check(client: str | None, path: str) -> tuple[int, dict[str, Any]] | None:
    """`(status, body)` to refuse a request from `client` with, or None. Fails closed when the lists cannot be read."""
    if exempt(path):
        return None
    try:
        allowed = passes(client)
    except (sqlite3.Error, OSError) as e:
        log.warning("the IP access lists cannot be read, so the request was refused: %s (%s)", e, getattr(e, "sqlite_errorname", "unreadable"))
        return 503, {"detail": "The IP access lists cannot be read right now, so this request was refused. Try again in a moment.", "code": "ip_access_unavailable"}
    if allowed:
        return None
    parsed = ip_rules.parse_client(client)
    return 403, {"detail": f"Your IP address{f' ({parsed})' if parsed else ''} is not allowed by this account's IP access lists.", "code": "ip_not_allowed"}


# ------------------------------------------------------------------------------------------------------------------------------------------------ views

def view(item: dict[str, Any]) -> dict[str, Any]:
    """One list in the Databricks shape (times in milliseconds), plus the names of the people behind `created_by` and `updated_by` (ours are user ids, not numbers)."""
    return {"list_id": item["list_id"], "label": item["label"], "ip_addresses": list(item["ip_addresses"]), "address_count": len(item["ip_addresses"]),
            "list_type": item["list_type"], "created_at": item["created_at"], "created_by": item["created_by"], "created_by_name": item["created_by_name"],
            "updated_at": item["updated_at"], "updated_by": item["updated_by"], "updated_by_name": item["updated_by_name"], "enabled": item["enabled"]}


def values_in(state: store.State) -> int:
    return sum(len(x["ip_addresses"]) for x in state.lists)


def overview(caller_ip: str | None) -> dict[str, Any]:
    snap = store.snapshot()
    return {"enabled": snap.state.enabled, "active": snap.rules.active, "your_ip": str(parsed) if (parsed := ip_rules.parse_client(caller_ip)) else (caller_ip or ""),
            "your_ip_allowed": ip_rules.passes(snap.rules, caller_ip), "lists": [view(x) for x in snap.state.lists], "values": values_in(snap.state),
            "limits": {"max_values": ip_rules.MAX_VALUES, "max_lists": ip_rules.MAX_LISTS}}


def get_all() -> list[dict[str, Any]]:
    return [view(x) for x in store.snapshot().state.lists]


def get_one(list_id: str) -> dict[str, Any]:
    return view(_find(store.snapshot().state, list_id))


def _find(state: store.State, list_id: str) -> dict[str, Any]:
    item = next((x for x in state.lists if x["list_id"] == list_id), None)
    if item is None:
        raise IpAccessError(404, "RESOURCE_DOES_NOT_EXIST", f"IP access list {_clip(list_id)} does not exist.")
    return item


def _clip(text: str) -> str:
    return "".join(ch if ch.isprintable() else "?" for ch in text[:60])


# ------------------------------------------------------------------------------------------------------------------------------------------------ input

def _label(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise invalid("label cannot be empty")
    if len(value.strip()) > ip_rules.MAX_LABEL:
        raise invalid(f"label must be at most {ip_rules.MAX_LABEL} characters")
    if any(unseen(ch) for ch in value):
        raise invalid("label cannot contain control or invisible characters")
    return value.strip()


def _list_type(value: Any) -> str:
    if value not in ip_rules.LIST_TYPES:
        raise invalid("list_type must be ALLOW or BLOCK")
    return value


def flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise invalid("enabled must be true or false")
    return value


def _fields(body: Any, required: set[str], any_of: bool = False) -> dict[str, Any]:
    """The checked fields of a request body (label and list_type are checked here; the addresses once the list type is known)."""
    if not isinstance(body, dict):
        raise invalid("The request body must be a JSON object.")
    unknown = sorted(str(k)[:40] for k in body if k not in _FIELDS)
    if unknown:
        raise invalid(f"Unknown field{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}.")
    missing = sorted(required - body.keys())
    if missing:
        raise invalid(f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required.")
    if any_of and not body:
        raise invalid("Send at least one of label, list_type, ip_addresses and enabled.")
    out: dict[str, Any] = {}
    if "label" in body:
        out["label"] = _label(body["label"])
    if "list_type" in body:
        out["list_type"] = _list_type(body["list_type"])
    if "enabled" in body:
        out["enabled"] = flag(body["enabled"])
    if "ip_addresses" in body:
        out["ip_addresses"] = body["ip_addresses"]
    return out


def _addresses(entries: Any, list_type: str) -> list[str]:
    try:
        return ip_rules.normalize(entries, list_type)
    except ip_rules.QuotaError as e:
        raise IpAccessError(400, "QUOTA_EXCEEDED", str(e)) from None
    except ip_rules.EntryError as e:
        raise invalid(str(e)) from None


def _check_label_free(state: store.State, label: str, own_id: str | None) -> None:
    if any(x["label"].lower() == label.lower() and x["list_id"] != own_id for x in state.lists):
        raise IpAccessError(400, "RESOURCE_ALREADY_EXISTS", f"An IP access list labelled '{label}' already exists. Labels are not case sensitive.")


def _check_quota(state: store.State) -> None:
    if len(state.lists) > ip_rules.MAX_LISTS:
        raise IpAccessError(400, "QUOTA_EXCEEDED", f"An account holds at most {ip_rules.MAX_LISTS} IP access lists.")
    if values_in(state) > ip_rules.MAX_VALUES:
        raise IpAccessError(400, "QUOTA_EXCEEDED", f"All allow lists and block lists together hold at most {ip_rules.MAX_VALUES} IP addresses and ranges ({values_in(state)} would be saved).")


# ------------------------------------------------------------------------------------------------------------------------------------------------ lockout

def locks_out(before: store.State, after: store.State, caller_ip: str | None) -> bool:
    """Would `after` stop the caller at `caller_ip` from passing, where `before` did not? Lists are judged as in force even while the master switch is off, so a list
    saved now cannot lock somebody out when the switch is turned on later; turning the switch on is judged on the lists it brings into force."""
    now_in_force = ip_rules.passes(ip_rules.build(after.lists, True), caller_ip)
    if after.enabled and not before.enabled:
        return not now_in_force
    return ip_rules.passes(ip_rules.build(before.lists, True), caller_ip) and not now_in_force


def _lockout_error(caller_ip: str | None) -> IpAccessError:
    shown = str(ip_rules.parse_client(caller_ip) or "unknown")
    return IpAccessError(409, "INVALID_STATE", f"This change would block your own address ({shown}), so you could not sign in again. Add it to an ALLOW list (or remove it from the BLOCK list), "
                         "or repeat the request with force=true if you are sure.", LOCKOUT, your_ip=shown)


# ------------------------------------------------------------------------------------------------------------------------------------------------ changes

def _summary(item: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if item is None else {"label": item["label"], "list_type": item["list_type"], "enabled": item["enabled"], "entries": len(item["ip_addresses"])}


def _entry_diff(old: list[str], new: list[str]) -> dict[str, Any]:
    added, removed = [x for x in new if x not in old], [x for x in old if x not in new]
    return {"added": added[:_AUDIT_ENTRIES], "added_count": len(added), "removed": removed[:_AUDIT_ENTRIES], "removed_count": len(removed)}


class _Change(NamedTuple):
    after: store.State
    result: Any
    action: str
    target: str | None
    details: dict[str, Any]


def _run(actor: Actor, caller_ip: str | None, force: bool, change: Any) -> Any:
    """Apply `change(state) -> _Change | None` (None: nothing to change) under the write lock, refuse a lockout unless forced, then audit."""
    audit: list[tuple[str, str | None, dict[str, Any], str]] = []

    def inner(before: store.State) -> tuple[store.State, Any]:
        done: _Change | None = change(before)
        if done is None:
            return before, None
        _check_quota(done.after)
        lock = locks_out(before, done.after, caller_ip)
        if lock and not force:
            audit.append((done.action, done.target, {**done.details, "reason": LOCKOUT, "your_ip": str(ip_rules.parse_client(caller_ip) or caller_ip)}, "denied"))
            raise _lockout_error(caller_ip)
        audit.append((done.action, done.target, {**done.details, **({"forced_lockout": True} if lock else {})}, "success"))
        return done.after, done.result

    try:
        result = store.mutate(inner)
    except IpAccessError:
        for action, target, details, outcome in audit:
            if outcome == "denied":
                account.audit(actor.name, action, "ip_access_list", target, details, outcome)
        raise
    except sqlite3.IntegrityError:
        raise IpAccessError(400, "RESOURCE_ALREADY_EXISTS", "An IP access list with this label already exists.") from None
    for action, target, details, outcome in audit:
        account.audit(actor.name, action, "ip_access_list", target, details, outcome)
    return result


def _item(list_id: str, label: str, list_type: str, enabled: bool, entries: list[str], old: dict[str, Any] | None, actor: Actor) -> dict[str, Any]:
    stamp = store.now_ms()
    return {"list_id": list_id, "label": label, "list_type": list_type, "enabled": enabled, "ip_addresses": entries,
            "created_at": old["created_at"] if old else stamp, "created_by": old["created_by"] if old else actor.id, "created_by_name": old["created_by_name"] if old else actor.name,
            "updated_at": stamp, "updated_by": actor.id, "updated_by_name": actor.name}


def _same(old: dict[str, Any], label: str, list_type: str, enabled: bool, entries: list[str]) -> bool:
    return (old["label"], old["list_type"], old["enabled"], old["ip_addresses"]) == (label, list_type, enabled, entries)


def _save(before: store.State, old: dict[str, Any] | None, new: dict[str, Any], action: str) -> _Change:
    lists = tuple(new if x["list_id"] == new["list_id"] else x for x in before.lists) if old else (*before.lists, new)
    details = {"before": _summary(old), "after": _summary(new), **_entry_diff(old["ip_addresses"] if old else [], new["ip_addresses"])}
    return _Change(store.State(before.enabled, lists), new, action, new["list_id"], details)


def create(body: Any, actor: Actor, caller_ip: str | None, force: bool = False) -> dict[str, Any]:
    fields = _fields(body, {"label", "list_type", "ip_addresses"})
    entries = _addresses(fields["ip_addresses"], fields["list_type"])

    def change(before: store.State) -> _Change:
        _check_label_free(before, fields["label"], None)
        new = _item(store.new_id(), fields["label"], fields["list_type"], fields.get("enabled", True), entries, None, actor)
        return _save(before, None, new, "account.ip_access_list.create")

    return view(_run(actor, caller_ip, force, change))


def replace(list_id: str, body: Any, actor: Actor, caller_ip: str | None, force: bool = False) -> dict[str, Any]:
    fields = _fields(body, {"label", "list_type", "ip_addresses", "enabled"})
    entries = _addresses(fields["ip_addresses"], fields["list_type"])

    def change(before: store.State) -> _Change | None:
        old = _find(before, list_id)
        if _same(old, fields["label"], fields["list_type"], fields["enabled"], entries):
            return None
        _check_label_free(before, fields["label"], list_id)
        return _save(before, old, _item(list_id, fields["label"], fields["list_type"], fields["enabled"], entries, old, actor), "account.ip_access_list.update")

    return _result(_run(actor, caller_ip, force, change), list_id)


def update(list_id: str, body: Any, actor: Actor, caller_ip: str | None, force: bool = False) -> dict[str, Any]:
    fields = _fields(body, set(), any_of=True)

    def change(before: store.State) -> _Change | None:
        old = _find(before, list_id)
        label, list_type, enabled = fields.get("label", old["label"]), fields.get("list_type", old["list_type"]), fields.get("enabled", old["enabled"])
        entries = _addresses(fields["ip_addresses"] if "ip_addresses" in fields else old["ip_addresses"], list_type)
        if _same(old, label, list_type, enabled, entries):
            return None
        _check_label_free(before, label, list_id)
        return _save(before, old, _item(list_id, label, list_type, enabled, entries, old, actor), "account.ip_access_list.update")

    return _result(_run(actor, caller_ip, force, change), list_id)


def _result(done: Any, list_id: str) -> dict[str, Any]:
    """The saved list; when the request changed nothing, the list as it is."""
    return view(done) if done is not None else get_one(list_id)


def delete(list_id: str, actor: Actor, caller_ip: str | None, force: bool = False) -> None:
    def change(before: store.State) -> _Change:
        old = _find(before, list_id)
        after = store.State(before.enabled, tuple(x for x in before.lists if x["list_id"] != list_id))
        return _Change(after, None, "account.ip_access_list.delete", list_id, {"before": _summary(old), "after": None, **_entry_diff(old["ip_addresses"], [])})

    _run(actor, caller_ip, force, change)


def set_enabled(enabled: bool, actor: Actor, caller_ip: str | None, force: bool = False) -> bool:
    """The master switch (Databricks `enableIpAccessLists`). Returns the switch as it is now."""
    def change(before: store.State) -> _Change | None:
        if before.enabled == enabled:
            return None
        return _Change(store.State(enabled, before.lists), enabled, "account.ip_access.enable" if enabled else "account.ip_access.disable", None,
                       {"before": {"enabled": before.enabled}, "after": {"enabled": enabled}, "lists": len(before.lists), "enabled_lists": sum(1 for x in before.lists if x["enabled"])})

    _run(actor, caller_ip, force, change)
    return store.state().enabled


def disable_all(actor: Actor) -> tuple[bool, int]:
    """Recovery from the shell: the switch off and every list disabled, nothing deleted. Returns (switch was on, lists that were enabled)."""
    def change(before: store.State) -> _Change | None:
        was_on = [x for x in before.lists if x["enabled"]]
        if not before.enabled and not was_on:
            return None
        lists = tuple({**x, "enabled": False} for x in before.lists)
        return _Change(store.State(False, lists), (before.enabled, len(was_on)), "account.ip_access.recover", None,
                       {"before": {"enabled": before.enabled, "enabled_lists": len(was_on)}, "after": {"enabled": False, "enabled_lists": 0}})

    return _run(actor, None, True, change) or (False, 0)


# ------------------------------------------------------------------------------------------------------------------------------------------------ preview

def preview(body: Any, caller_ip: str | None) -> dict[str, Any]:
    """What saving a list would do, for the editor: every bad entry at once (by position), the canonical entries, the values the account would hold, and whether the
    caller would be locked out. Changes nothing. `list_id` names the list being edited (absent for a new one)."""
    if not isinstance(body, dict) or not isinstance(body.get("ip_addresses"), list):
        raise invalid("Send ip_addresses as a list.")
    list_type = _list_type(body.get("list_type", "ALLOW"))
    enabled = flag(body.get("enabled", True))
    list_id = body.get("list_id")
    if list_id is not None and not isinstance(list_id, str):
        raise invalid("list_id must be text.")
    raw = body["ip_addresses"]
    if len(raw) > ip_rules.MAX_VALUES + 1:
        raise IpAccessError(400, "QUOTA_EXCEEDED", f"A list holds at most {ip_rules.MAX_VALUES} addresses or ranges.")
    errors: list[dict[str, Any]] = []
    entries: list[str] = []
    for index, entry in enumerate(raw):
        try:
            canonical = ip_rules.parse_entry(entry, list_type)[1]
        except ip_rules.EntryError as e:
            errors.append({"index": index, "message": str(e)})
            continue
        if canonical in entries:
            errors.append({"index": index, "message": f"'{canonical}' is listed twice"})
            continue
        entries.append(canonical)
    before = store.state()
    others = tuple(x for x in before.lists if x["list_id"] != list_id)
    held = sum(len(x["ip_addresses"]) for x in others) + len(entries)
    out: dict[str, Any] = {"entries": entries, "errors": errors, "values": held, "max_values": ip_rules.MAX_VALUES, "over_quota": held > ip_rules.MAX_VALUES,
                           "lockout": False, "your_ip": str(ip_rules.parse_client(caller_ip) or caller_ip or "")}
    if not errors and entries:
        stamp = store.now_ms()
        candidate = {"list_id": list_id or "preview", "label": "preview", "list_type": list_type, "enabled": enabled, "ip_addresses": entries, "created_at": stamp,
                     "created_by": "", "created_by_name": "", "updated_at": stamp, "updated_by": "", "updated_by_name": ""}
        after = store.State(before.enabled, (*others, candidate))
        out["lockout"] = locks_out(before, after, caller_ip)
    return out
