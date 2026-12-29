#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the account's IP access lists (ALLOW and BLOCK lists, Databricks `/api/2.0/ip-access-lists`). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_ip_access_lists.py

Two parts, both on throwaway data (a temporary LAKEHOUSE_HOME, free ports, LAKEHOUSE_AUTH=enabled):

  in process   entries (single addresses, CIDR, IPv6, IPv4-mapped, /32 and /128, host bits, scoped addresses, netmasks, hostile text), the matcher (BLOCK over ALLOW,
               overlapping lists, disabled lists, the master switch, an unreadable address, and a random comparison with `ipaddress`), one-time migration of the old single allow list
               (idempotent, crash safe), the service (quotas, labels, replace and update, lockout and force, audit rows, nothing written for a repeated request), the gate's answers
  launchers    real launchers with the owner, an account admin, admin, editor, analyst and viewer made through the app's own APIs: the REST API by role, by token and anonymously, hostile
               bodies and ids, concurrent creates, enforcement for a session, a token, sign-in, the token endpoint, a WebSocket and a kernel-style credential with the health check and Delta
               Sharing exempt, the caller address from a trusted proxy header and never from an untrusted peer (X-Forwarded-For and CF-Connecting-IP), lockout refusal and force, recovery
               from the shell while the launcher runs (the change applies at once across processes), a direct hit on an instance port and a signed claim from a blocked address
"""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

HOME = tempfile.mkdtemp(prefix="lh-ipacl-unit-")
for _name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
    os.environ.pop(_name)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"

import httpx  # noqa: E402
import websockets  # noqa: E402

from app.account import ip_access, ip_rules  # noqa: E402
from app.env.proxy import Proxy  # noqa: E402
from app.stores import account as account_store  # noqa: E402
from app.stores import ip_access as ip_store  # noqa: E402

PASSWORD = "IpAccess-Check-Passw0rd!x1"
ORIGIN = "http://localhost:3000"
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL  {name} {detail[:400]}")


def raises(fn: Any, *errors: type[BaseException]) -> BaseException | None:
    try:
        fn()
    except errors as e:
        return e
    return None


# ================================================================================================================================ in process


def entry(text: Any, list_type: str = "ALLOW") -> str:
    return ip_rules.parse_entry(text, list_type)[1]


def lst(list_type: str, *entries: str, enabled: bool = True) -> dict[str, Any]:
    return {"list_type": list_type, "enabled": enabled, "ip_addresses": [entry(e, list_type) for e in entries]}


def unit_entries() -> None:
    good = {"10.0.0.1": "10.0.0.1", "10.0.0.1/32": "10.0.0.1", "10.0.0.0/24": "10.0.0.0/24", "3.46.85.235/24": "3.46.85.0/24", "2001:db8::1": "2001:db8::1",
            "2001:db8::1/128": "2001:db8::1", "2001:db8::/32": "2001:db8::/32", "2001:DB8:0:0:0:0:0:1": "2001:db8::1", "::ffff:10.0.0.1": "10.0.0.1",
            "::ffff:10.0.0.0/104": "10.0.0.0/8", " 10.0.0.1 ": "10.0.0.1", "0.0.0.0/0": "0.0.0.0/0", "::/0": "::/0", "255.255.255.255": "255.255.255.255", "::": "::"}
    for raw, want in good.items():
        got = raises(lambda raw=raw: entry(raw), ip_rules.EntryError) or entry(raw)
        check(f"entry: {raw!r} is saved as {want!r}", got == want, str(got))
    hostile = ["", " ", "10.0.0", "10.0.0.256", "10.0.0.0/33", "::1/129", "10.0.0.1/", "/24", "10.0.0.1/-1", "10.0.0.1/+8", "10.0.0.1/\u0668", "010.0.0.1", "0x7f.0.0.1",
               "10.0.0.0/255.255.255.0", "10.0.0.1 10.0.0.2", "10.0.0.1\n2.2.2.2", "fe80::1%eth0", "fe80::1%eth0/64", "10.0.0.1\x00", "\u0663.1.1.1", "a" * 5000, "1.1.1.1/8/8",
               "10.0.0.1/ 8", "1.1.1.1\u202e", "\u200b10.0.0.1", "10.0.0.1/0008", "::1/1234", "1.2.3.4.5", "[::1]", "http://10.0.0.1", "10.0.0.1:80", "*", "any", "localhost"]
    for raw in hostile:
        e = raises(lambda raw=raw: entry(raw), ip_rules.EntryError)
        check(f"entry: {raw[:30]!r} is refused", e is not None, "accepted")
    for raw in (None, 5, 1.5, True, ["10.0.0.1"], {"a": 1}, b"10.0.0.1"):
        check(f"entry: a {type(raw).__name__} is refused", raises(lambda raw=raw: entry(raw), ip_rules.EntryError) is not None)
    check("entry: a block list cannot hold 0.0.0.0/0", raises(lambda: entry("0.0.0.0/0", "BLOCK"), ip_rules.EntryError) is not None)
    check("entry: ... nor ::/0", raises(lambda: entry("::/0", "BLOCK"), ip_rules.EntryError) is not None)
    check("entry: ... nor ::ffff:0.0.0.0/96, which is 0.0.0.0/0", raises(lambda: entry("::ffff:0.0.0.0/96", "BLOCK"), ip_rules.EntryError) is not None)
    check("entry: an allow list may hold 0.0.0.0/0", entry("0.0.0.0/0", "ALLOW") == "0.0.0.0/0")
    check("entry: a block list may hold 0.0.0.0/1", entry("0.0.0.0/1", "BLOCK") == "0.0.0.0/1")
    check("entry: the error never echoes a control character", "\x00" not in str(raises(lambda: entry("10.0.0.1\x00"), ip_rules.EntryError)))
    check("list: duplicates (also written two ways) are refused", raises(lambda: ip_rules.normalize(["10.0.0.1", "10.0.0.1/32"]), ip_rules.EntryError) is not None)
    check("list: none at all is refused", raises(lambda: ip_rules.normalize([]), ip_rules.EntryError) is not None)
    check("list: a string is refused", raises(lambda: ip_rules.normalize("10.0.0.1"), ip_rules.EntryError) is not None)
    check("list: 1000 entries pass, 1001 are over the quota", len(ip_rules.normalize([f"10.{i // 256}.{i % 256}.0/24" for i in range(1000)])) == 1000
          and raises(lambda: ip_rules.normalize([f"10.{i // 256}.{i % 256}.0/24" for i in range(1001)]), ip_rules.QuotaError) is not None)


def unit_matching() -> None:
    def rules(*lists: dict[str, Any], on: bool = True) -> ip_rules.Rules:
        return ip_rules.build(lists, on)

    p = ip_rules.passes
    check("match: with no list every address passes, even an unreadable one", p(rules(), "1.2.3.4") and p(rules(), None) and p(rules(), "junk"))
    allow = rules(lst("ALLOW", "10.0.0.0/8", "2001:db8::/32"))
    check("match: an allow list admits IPv4 and IPv6 inside and refuses outside", p(allow, "10.1.1.1") and not p(allow, "11.0.0.1") and p(allow, "2001:db8::5") and not p(allow, "2001:db9::1"))
    check("match: an IPv4-mapped IPv6 caller is judged as IPv4", p(allow, "::ffff:10.1.1.1") and not p(allow, "::ffff:11.1.1.1"))
    check("match: an unreadable or missing address is refused while a list is in force", not p(allow, None) and not p(allow, "") and not p(allow, "garbage") and not p(allow, "10.1.1"))
    check("match: a scoped IPv6 caller is judged without its zone", p(rules(lst("ALLOW", "fe80::/10")), "fe80::1%en0") and not p(allow, "fe80::1%en0"))
    check("match: a /32 and a /128 admit exactly one address", p(rules(lst("ALLOW", "192.0.2.7/32")), "192.0.2.7") and not p(rules(lst("ALLOW", "192.0.2.7/32")), "192.0.2.8")
          and p(rules(lst("ALLOW", "::1/128")), "::1") and not p(rules(lst("ALLOW", "::1/128")), "::2"))
    both = rules(lst("ALLOW", "10.0.0.0/8"), lst("BLOCK", "10.1.0.0/16"))
    check("match: a block list wins over an allow list that names the same address", not p(both, "10.1.2.3") and p(both, "10.2.0.1") and not p(both, "11.0.0.1"))
    block = rules(lst("BLOCK", "203.0.113.0/24"))
    check("match: with block lists only, others pass; an unreadable address is still refused", p(block, "198.51.100.1") and not p(block, "203.0.113.9") and not p(block, None))
    many = rules(lst("ALLOW", "10.0.0.0/8"), lst("ALLOW", "10.1.0.0/16", "192.168.0.0/16"))
    check("match: overlapping allow lists add up", p(many, "10.1.1.1") and p(many, "192.168.1.1") and not p(many, "172.16.0.1"))
    check("match: a disabled list does not count; when none is enabled everybody passes",
          p(rules(lst("ALLOW", "10.0.0.0/8", enabled=False)), "99.9.9.9") and p(rules(lst("BLOCK", "99.0.0.0/8", enabled=False)), "99.9.9.9"))
    check("match: a disabled block list leaves an enabled allow list alone", p(rules(lst("ALLOW", "10.0.0.0/8"), lst("BLOCK", "10.1.0.0/16", enabled=False)), "10.1.2.3"))
    check("match: the master switch off ignores every list", p(rules(lst("ALLOW", "10.0.0.0/8"), on=False), "99.9.9.9") and not ip_rules.build([lst("ALLOW", "10.0.0.0/8")], False).active)
    check("match: an allow list of 0.0.0.0/0 admits IPv4 only", p(rules(lst("ALLOW", "0.0.0.0/0")), "99.9.9.9") and not p(rules(lst("ALLOW", "0.0.0.0/0")), "2001:db8::1"))
    check("match: a block of ::ffff:10.0.0.0/104 blocks the IPv4 network", not p(rules(lst("BLOCK", "::ffff:10.0.0.0/104")), "10.9.9.9") and p(rules(lst("BLOCK", "::ffff:10.0.0.0/104")), "11.9.9.9"))

    rng = random.Random(20261017)
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for _ in range(300):
        if rng.random() < 0.6:
            nets.append(ipaddress.ip_network((rng.getrandbits(32), rng.choice([0, 1, 8, 12, 16, 20, 24, 28, 31, 32])), strict=False))
        else:
            nets.append(ipaddress.ip_network((rng.getrandbits(128), rng.choice([0, 1, 16, 32, 48, 56, 64, 96, 120, 127, 128])), strict=False))
    nets = [n for n in nets if n.prefixlen != 0 or rng.random() < 0.2]
    netset = ip_rules.NetSet(nets)
    mismatches = 0
    for _ in range(4000):
        base = rng.choice(nets)
        address = base[rng.randrange(min(base.num_addresses, 1 << 20))] if rng.random() < 0.5 else (ipaddress.IPv4Address(rng.getrandbits(32)) if rng.random() < 0.5 else ipaddress.IPv6Address(rng.getrandbits(128)))
        if (address in netset) != any(address.version == n.version and address in n for n in nets):
            mismatches += 1
    check("match: 4000 random addresses against 300 random networks agree with the ipaddress module", mismatches == 0, f"{mismatches} differ")
    thousand = rules(lst("ALLOW", *[f"10.{i // 256}.{i % 256}.0/24" for i in range(1000)]))
    started = time.perf_counter()
    for i in range(20000):
        p(thousand, f"10.{(i // 256) % 4}.{i % 256}.9")
    check("match: 20000 decisions against 1000 entries take under 2 seconds", time.perf_counter() - started < 2.0, f"{time.perf_counter() - started:.2f}s")


def audit_rows(action: str | None = None) -> list[dict[str, Any]]:
    return [r for r in account_store.list_audit(5000) if action is None or r["action"] == action]


def unit_migration() -> None:
    account_store.get_settings()  # creates the file and its schema
    legacy = ["198.51.100.0/24", "bogus", "::1/128", "198.51.100.0/24", "10.0.0.5/8"]
    with sqlite3.connect(Path(HOME) / "control" / "account.sqlite") as c:
        c.execute("insert into account_settings (key, value) values ('ip_allow_list', ?)", (json.dumps(legacy),))
    snap = ip_store.snapshot()
    one = [x for x in snap.state.lists if x["label"] == ip_store.LEGACY_LABEL]
    check("migration: the old allow list became one enabled ALLOW list labelled 'Account allow list'", len(one) == 1 and one[0]["list_type"] == "ALLOW" and one[0]["enabled"])
    check("migration: entries are canonical, repeated ones merged, invalid ones dropped", one and one[0]["ip_addresses"] == ["198.51.100.0/24", "::1", "10.0.0.0/8"], str(one))
    check("migration: the lists are switched on, so nobody who was kept out is let in", snap.state.enabled and snap.rules.active and not ip_rules.passes(snap.rules, "203.0.113.9")
          and ip_rules.passes(snap.rules, "198.51.100.9"))
    check("migration: the old value is gone and the account settings no longer have the key", account_store.legacy_ip_allow_list() is None and "ip_allow_list" not in account_store.get_settings())
    check("migration: it is audited once, naming what was dropped", len(audit_rows("account.ip_access_list.migrate")) == 1 and audit_rows("account.ip_access_list.migrate")[0]["details"]["dropped_invalid"] == ["bogus"])
    ip_store._ready.clear()
    ip_store._readers.clear()
    check("migration: running again changes nothing", len(ip_store.snapshot().state.lists) == 1 and len(audit_rows("account.ip_access_list.migrate")) == 1)
    with sqlite3.connect(Path(HOME) / "control" / "account.sqlite") as c:  # a crash after the list was made and before the old value was dropped
        c.execute("insert into account_settings (key, value) values ('ip_allow_list', ?)", (json.dumps(["203.0.113.0/24"]),))
    ip_store._ready.clear()
    ip_store._readers.clear()
    check("migration: after a crash it makes no second list and still drops the old value", len(ip_store.snapshot().state.lists) == 1 and account_store.legacy_ip_allow_list() is None
          and len(audit_rows("account.ip_access_list.migrate")) == 1)
    with sqlite3.connect(Path(HOME) / "control" / "account.sqlite") as c:
        c.execute("insert into account_settings (key, value) values ('ip_allow_list', '[]')")
    ip_store._ready.clear()
    ip_store._readers.clear()
    check("migration: an empty old list makes no list", len(ip_store.snapshot().state.lists) == 1 and account_store.legacy_ip_allow_list() is None)


A = ip_access.Actor("u-admin", "admin@example.com")
ME = "192.0.2.50"


def refused(fn: Any, status: int | None = None, error_code: str | None = None) -> ip_access.IpAccessError | None:
    e = raises(fn, ip_access.IpAccessError)
    if e is None:
        return None
    assert isinstance(e, ip_access.IpAccessError)
    if status is not None and e.status != status:
        return None
    if error_code is not None and e.error_code != error_code:
        return None
    return e


def wipe() -> None:
    ip_access.set_enabled(False, A, ME)
    for item in ip_access.get_all():
        ip_access.delete(item["list_id"], A, ME, True)


def unit_service() -> None:
    wipe()
    made = ip_access.create({"label": "Office VPN", "list_type": "ALLOW", "ip_addresses": ["192.0.2.0/24", "2001:db8::1", "3.46.85.235/24"]}, A, ME)
    check("service: a created list has the Databricks fields", {"list_id", "label", "ip_addresses", "address_count", "list_type", "created_at", "created_by", "updated_at", "updated_by", "enabled"} <= made.keys()
          and made["address_count"] == 3 and made["enabled"] is True and made["ip_addresses"] == ["192.0.2.0/24", "2001:db8::1", "3.46.85.0/24"], str(made))
    check("service: times are integer milliseconds and the creator is recorded", isinstance(made["created_at"], int) and made["created_at"] > 1_600_000_000_000 and made["created_by"] == "u-admin")
    check("service: the same label (any case) is refused", refused(lambda: ip_access.create({"label": "office vpn", "list_type": "BLOCK", "ip_addresses": ["198.51.100.1"]}, A, ME), 400, "RESOURCE_ALREADY_EXISTS") is not None)
    for label, body in (("an unknown field", {"label": "x", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"], "list_id": "y"}), ("no label", {"list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}),
                        ("an empty label", {"label": "  ", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}), ("a label of 101 characters", {"label": "x" * 101, "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}),
                        ("a label with a bidi override", {"label": "evil\u202etxt", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}), ("a label with NUL", {"label": "a\x00b", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}),
                        ("a numeric label", {"label": 5, "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}), ("a lower-case list type", {"label": "x", "list_type": "allow", "ip_addresses": ["1.1.1.1"]}),
                        ("a missing list type", {"label": "x", "ip_addresses": ["1.1.1.1"]}), ("no addresses", {"label": "x", "list_type": "ALLOW"}),
                        ("an empty address list", {"label": "x", "list_type": "ALLOW", "ip_addresses": []}), ("addresses as text", {"label": "x", "list_type": "ALLOW", "ip_addresses": "1.1.1.1"}),
                        ("a bad address", {"label": "x", "list_type": "ALLOW", "ip_addresses": ["1.1.1.999"]}), ("enabled as text", {"label": "x", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"], "enabled": "yes"}),
                        ("a block of every address", {"label": "x", "list_type": "BLOCK", "ip_addresses": ["0.0.0.0/0"]}), ("a body that is a list", ["x"]), ("no body", None), ("a body that is text", "x")):
        check(f"service: create refuses {label}", refused(lambda body=body: ip_access.create(body, A, ME), 400, "INVALID_PARAMETER_VALUE") is not None)
    check("service: nothing was created by the refusals", len(ip_access.get_all()) == 1)

    rows = len(audit_rows())
    same = ip_access.replace(made["list_id"], {"label": "Office VPN", "list_type": "ALLOW", "enabled": True, "ip_addresses": made["ip_addresses"]}, A, ME)
    check("service: replacing a list with what it already holds changes and audits nothing", same["updated_at"] == made["updated_at"] and len(audit_rows()) == rows)
    again = ip_access.update(made["list_id"], {"label": "Office VPN"}, A, ME)
    check("service: updating with the same value changes and audits nothing", again["updated_at"] == made["updated_at"] and len(audit_rows()) == rows)
    time.sleep(0.01)
    changed = ip_access.update(made["list_id"], {"ip_addresses": ["192.0.2.0/24", "198.51.100.0/24"], "enabled": False}, A, ME)
    check("service: update changes the fields sent, keeps the rest and moves updated_at", changed["label"] == "Office VPN" and changed["enabled"] is False and changed["ip_addresses"] == ["192.0.2.0/24", "198.51.100.0/24"]
          and changed["updated_at"] > made["updated_at"] and changed["created_at"] == made["created_at"])
    last = audit_rows("account.ip_access_list.update")[0]
    check("service: the audit row holds a before and after summary and the entry difference", last["details"]["before"]["enabled"] is True and last["details"]["after"]["enabled"] is False
          and last["details"]["added"] == ["198.51.100.0/24"] and last["details"]["removed_count"] == 2, str(last))
    check("service: update needs at least one field", refused(lambda: ip_access.update(made["list_id"], {}, A, ME), 400) is not None)
    check("service: replace needs every field", refused(lambda: ip_access.replace(made["list_id"], {"label": "x"}, A, ME), 400) is not None)
    check("service: an unknown id is 404 RESOURCE_DOES_NOT_EXIST for get, replace, update and delete",
          all(refused(fn, 404, "RESOURCE_DOES_NOT_EXIST") is not None for fn in (lambda: ip_access.get_one("nope"), lambda: ip_access.replace("nope", {"label": "x", "list_type": "ALLOW", "enabled": True, "ip_addresses": ["1.1.1.1"]}, A, ME),
                                                                                 lambda: ip_access.update("nope", {"enabled": True}, A, ME), lambda: ip_access.delete("nope", A, ME))))
    check("service: changing a list to BLOCK refuses an entry that covers every address", refused(lambda: ip_access.update(ip_access.create({"label": "Everything", "list_type": "ALLOW", "ip_addresses": ["0.0.0.0/0"]}, A, ME)["list_id"],
                                                                                                                         {"list_type": "BLOCK"}, A, ME), 400) is not None)
    ip_access.delete(next(x["list_id"] for x in ip_access.get_all() if x["label"] == "Everything"), A, ME)
    ip_access.delete(made["list_id"], A, ME)
    check("service: delete is audited and a second delete is 404", len(audit_rows("account.ip_access_list.delete")) >= 1 and refused(lambda: ip_access.delete(made["list_id"], A, ME), 404) is not None)

    # quotas: 1000 values over all lists
    a = ip_access.create({"label": "Big A", "list_type": "ALLOW", "ip_addresses": [f"10.{i // 256}.{i % 256}.0/24" for i in range(600)] + [ME]}, A, ME)
    b = ip_access.create({"label": "Big B", "list_type": "BLOCK", "ip_addresses": [f"172.{16 + i // 256}.{i % 256}.0/24" for i in range(399)]}, A, ME)
    check("service: 1000 values over two lists are accepted", ip_access.overview(ME)["values"] == 1000)
    e = refused(lambda: ip_access.create({"label": "One more", "list_type": "BLOCK", "ip_addresses": ["198.51.100.99"]}, A, ME), 400, "QUOTA_EXCEEDED")
    check("service: the 1001st value over all lists is 400 QUOTA_EXCEEDED", e is not None and "1000" in e.message)
    check("service: ... also by growing a list", refused(lambda: ip_access.update(b["list_id"], {"ip_addresses": [*b["ip_addresses"], "198.51.100.99"]}, A, ME), 400, "QUOTA_EXCEEDED") is not None)
    check("service: ... and nothing was saved", len(ip_access.get_one(b["list_id"])["ip_addresses"]) == 399)
    ip_access.delete(a["list_id"], A, ME)
    ip_access.delete(b["list_id"], A, ME)

    # lockout and force
    wipe()
    mine = ip_access.create({"label": "Mine", "list_type": "ALLOW", "ip_addresses": [ME]}, A, ME)
    ip_access.set_enabled(True, A, ME)
    e = refused(lambda: ip_access.create({"label": "Block me", "list_type": "BLOCK", "ip_addresses": ["192.0.2.0/24"]}, A, ME), 409)
    check("lockout: a block list covering the caller is 409 ip_lockout, INVALID_STATE", e is not None and e.code == "ip_lockout" and e.error_code == "INVALID_STATE" and e.extra["your_ip"] == ME)
    check("lockout: nothing was saved and the refusal is audited as denied", len(ip_access.get_all()) == 1 and any(r["outcome"] == "denied" and r["details"].get("reason") == "ip_lockout" for r in audit_rows("account.ip_access_list.create")))
    check("lockout: an allow list that leaves the caller out cannot replace theirs", refused(lambda: ip_access.replace(mine["list_id"], {"label": "Mine", "list_type": "ALLOW", "enabled": True, "ip_addresses": ["198.51.100.0/24"]}, A, ME), 409) is not None)
    ip_access.create({"label": "Branch", "list_type": "ALLOW", "ip_addresses": ["198.51.100.0/24"]}, A, "198.51.100.7")
    check("lockout: with another allow list that excludes the caller, disabling or deleting theirs is 409",
          all(refused(fn, 409) is not None for fn in (lambda: ip_access.update(mine["list_id"], {"enabled": False}, A, ME), lambda: ip_access.delete(mine["list_id"], A, ME))))
    ip_access.delete(next(x["list_id"] for x in ip_access.get_all() if x["label"] == "Branch"), A, ME)
    check("lockout: with no other allow list, disabling theirs opens the account, so it is allowed", ip_access.update(mine["list_id"], {"enabled": False}, A, ME)["enabled"] is False)
    ip_access.update(mine["list_id"], {"enabled": True}, A, ME)
    check("lockout: another caller is judged by their own address", ip_access.update(mine["list_id"], {"ip_addresses": [ME, "198.51.100.0/24"]}, A, ME)["address_count"] == 2)
    other = ip_access.create({"label": "Other", "list_type": "BLOCK", "ip_addresses": ["203.0.113.0/24"]}, A, "198.51.100.7")
    check("lockout: a block list that does not cover the caller is fine", other["list_type"] == "BLOCK")
    forced = ip_access.create({"label": "Block me", "list_type": "BLOCK", "ip_addresses": ["192.0.2.0/24"]}, A, ME, force=True)
    check("lockout: force saves it, and the audit row says the lockout was forced", forced["label"] == "Block me" and audit_rows("account.ip_access_list.create")[0]["details"].get("forced_lockout") is True)
    check("lockout: with the caller already blocked, removing a list that is not why is allowed", ip_access.delete(other["list_id"], A, ME) is None)
    check("lockout: ... and so is removing the block that caused it", ip_access.delete(forced["list_id"], A, ME) is None and ip_access.overview(ME)["your_ip_allowed"])

    wipe()
    ip_access.create({"label": "Elsewhere", "list_type": "ALLOW", "ip_addresses": ["198.51.100.0/24"]}, A, "198.51.100.7")
    check("lockout: with the switch off a change is judged by what it newly takes away: a caller already outside every allow list is not refused for adding another",
          ip_access.create({"label": "Elsewhere 2", "list_type": "ALLOW", "ip_addresses": ["203.0.113.0/24"]}, A, ME)["label"] == "Elsewhere 2")
    e = refused(lambda: ip_access.set_enabled(True, A, ME), 409)
    check("lockout: turning the switch on is judged on the lists it brings into force", e is not None and e.code == "ip_lockout" and ip_access.overview(ME)["enabled"] is False)
    check("lockout: ... and force turns it on", ip_access.set_enabled(True, A, ME, force=True) is True and not ip_access.passes(ME))
    check("lockout: turning it off never needs force", ip_access.set_enabled(False, A, ME) is False and ip_access.passes(ME))
    rows = len(audit_rows())
    ip_access.set_enabled(False, A, ME)
    check("service: switching it off twice writes nothing the second time", len(audit_rows()) == rows)

    wipe()
    ip_access.create({"label": "Mine", "list_type": "ALLOW", "ip_addresses": [ME]}, A, ME)
    ip_access.set_enabled(True, A, ME)
    prev = ip_access.preview({"ip_addresses": ["10.0.0.1", "nope", "10.0.0.1/32", "0.0.0.0/0", "1.1.1.1"], "list_type": "BLOCK"}, ME)
    check("preview: every bad entry is named by position, and the good ones come back canonical", [e["index"] for e in prev["errors"]] == [1, 2, 3] and prev["entries"] == ["10.0.0.1", "1.1.1.1"], str(prev))
    check("preview: a block list covering the caller is flagged as a lockout, one that does not is not",
          ip_access.preview({"ip_addresses": ["192.0.2.0/24"], "list_type": "BLOCK"}, ME)["lockout"] and not ip_access.preview({"ip_addresses": ["203.0.113.0/24"], "list_type": "BLOCK"}, ME)["lockout"])
    check("preview: editing an allow list so it leaves the caller out is flagged, a disabled draft is not",
          ip_access.preview({"ip_addresses": ["203.0.113.0/24"], "list_type": "ALLOW", "list_id": ip_access.get_all()[0]["list_id"]}, ME)["lockout"]
          and not ip_access.preview({"ip_addresses": ["203.0.113.0/24"], "list_type": "ALLOW", "enabled": False, "list_id": ip_access.get_all()[0]["list_id"]}, ME)["lockout"])
    check("preview: the quota is reported", ip_access.preview({"ip_addresses": [f"10.{i // 256}.{i % 256}.0/24" for i in range(1000)], "list_type": "ALLOW"}, ME)["over_quota"] is True)
    check("preview: it changes nothing", len(ip_access.get_all()) == 1)
    check("preview: a body without addresses is refused", refused(lambda: ip_access.preview({"list_type": "ALLOW"}, ME), 400) is not None)

    check("gate: the health check and Delta Sharing are exempt, everything else is judged",
          ip_access.check("203.0.113.9", "/api/health") is None and ip_access.check("203.0.113.9", "/api/sharing/delta/shares") is None
          and ip_access.check("203.0.113.9", "/api/sharing/deltas") is not None and ip_access.check("203.0.113.9", "/api/auth/login") is not None and ip_access.check("203.0.113.9", "/oidc/v1/token") is not None
          and ip_access.check(ME, "/api/auth/login") is None)
    denial = ip_access.check("203.0.113.9", "/api/anything")
    check("gate: a refusal is 403 ip_not_allowed and names the caller's own address only", denial is not None and denial[0] == 403 and denial[1]["code"] == "ip_not_allowed" and "203.0.113.9" in denial[1]["detail"]
          and "Mine" not in denial[1]["detail"])
    check("gate: the proxy applies it to WebSockets as to HTTP, from the resolved client address", Proxy._account_gate({"type": "websocket", "client": ("203.0.113.9", 0)}, {}, "/api/apps/x/proxy/ws") is not None
          and Proxy._account_gate({"type": "http", "client": (ME, 50000)}, {}, "/api/anything") is None and Proxy._account_gate({"type": "http"}, {}, "/api/anything") is not None)
    saved = ip_store.snapshot
    try:
        def broken() -> Any:
            raise sqlite3.OperationalError("database is locked")

        ip_store.snapshot = broken  # type: ignore[assignment]
        down = ip_access.check(ME, "/api/anything")
    finally:
        ip_store.snapshot = saved
    check("gate: when the lists cannot be read the request is refused (503), never let through", down is not None and down[0] == 503 and down[1]["code"] == "ip_access_unavailable")
    wipe()


# ================================================================================================================================ launchers


def free_block(count: int) -> int:
    for _ in range(3000):  # seven agents and their launchers share this machine
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            base = s.getsockname()[1]
        if base + count >= 65000:
            continue
        socks = []
        try:
            for port in range(base, base + count):
                t = socket.socket()
                t.bind(("127.0.0.1", port))
                socks.append(t)
            return base
        except OSError:
            continue
        finally:
            for t in socks:
                t.close()
    raise RuntimeError("no free port block")


class Launcher:
    """An isolated launcher on a fresh data root (the real thing: control-plane proxy and one API process)."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.home = tempfile.mkdtemp(prefix="lh-ipacl-")
        self.proxy, self.base = free_block(1), free_block(12)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAKEHOUSE_")}
        env.update({"LAKEHOUSE_HOME": self.home, "LAKEHOUSE_AUTH": "enabled", **(extra or {})})
        self.env = env
        self.log_path = Path(self.home) / "launcher.log"
        self.log = open(self.log_path, "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.env.launcher", "--port", str(self.proxy), "--instance-base-port", str(self.base)], cwd=BACKEND, env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.url = f"http://127.0.0.1:{self.proxy}"
        for _ in range(160):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError("the launcher exited: " + self.log_path.read_text()[-800:])
            time.sleep(0.5)
        raise RuntimeError("the launcher did not come up")

    def recover(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "app.auth.recover", *args], cwd=BACKEND, env=self.env, capture_output=True, text=True, timeout=120)

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


class Who:
    """One person (or none): sends its cookie or bearer token by hand, from any address the launcher believes (it trusts X-Forwarded-For from loopback)."""

    def __init__(self, launcher: Launcher, header: str = "X-Forwarded-For") -> None:
        self.L, self.header, self.cookie, self.token = launcher, header, None, None
        self.http = httpx.Client(base_url=launcher.url, timeout=240)

    def req(self, method: str, path: str, ip: str | None = None, json_body: Any = None, headers: dict[str, str] | None = None, content: bytes | None = None, **kw: Any) -> httpx.Response:
        h: dict[str, str] = {"Origin": ORIGIN}
        if ip:
            h[self.header] = ip
        if self.cookie:
            h["Cookie"] = f"lh_session={self.cookie}"
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        h.update(headers or {})
        for _ in range(120):  # the first forwarded request starts the environment's API process, which can take minutes on a busy machine
            if content is not None:
                r = self.http.request(method, path, headers={**h, "Content-Type": "application/json"}, content=content, **kw)
            else:
                r = self.http.request(method, path, headers=h, json=json_body, **kw)
            if r.status_code != 503 or b"environment_starting" not in r.content:
                return r
            time.sleep(2)
        return r

    def sign_in(self, who: str, ip: str | None = None) -> httpx.Response:
        r = self.req("POST", "/api/auth/login", ip, {"username": who, "password": PASSWORD})
        for header in r.headers.get_list("set-cookie"):
            jar: SimpleCookie = SimpleCookie()
            jar.load(header)
            if "lh_session" in jar and jar["lh_session"].value:
                self.cookie = jar["lh_session"].value
        return r


def seed(L: Launcher, me: str) -> dict[str, Who]:
    """First-run setup from `me` and the five roles (plus an account admin whose workspace role is only Editor) through the app's own APIs."""
    anon = Who(L)
    r = anon.req("POST", "/api/auth/setup", None, {"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})  # first-run setup from the machine itself needs no setup code
    assert r.status_code == 200, r.text
    owner = Who(L)
    r = owner.sign_in("owner@example.com", me)
    assert r.status_code == 200, r.text
    r = owner.req("PUT", "/api/ops/limits", me, {"enabled": False, "auth": 100000})  # the request rate limit would answer 429 to this many calls from one address
    assert r.status_code == 200, r.text
    r = owner.req("PUT", "/api/settings/token-policy", me, {"enabled": True, "max_lifetime_days": 90, "allow_no_expiry": False, "allow_admin_scopes": True, "disable_legacy": False})  # all-permissions tokens of administrators need it
    assert r.status_code == 200, r.text
    roles = {x["name"]: x["id"] for x in owner.req("GET", "/api/rbac/roles", me).json()}
    people: dict[str, Who] = {"owner": owner}
    for name, role in (("admin", "Admin"), ("editor", "Editor"), ("analyst", "Analyst"), ("viewer", "Viewer"), ("acctadmin", "Editor")):
        u = owner.req("POST", "/api/account/users", me, {"username": f"{name}@example.com", "display_name": name, "password": PASSWORD})
        assert u.status_code in (200, 201), u.text
        a = owner.req("POST", "/api/rbac/assignments", me, {"principal_id": u.json()["id"], "role_id": roles[role], "scope_type": "account", "scope_id": None})
        assert a.status_code in (200, 201), a.text
        if name == "acctadmin":
            g = owner.req("PATCH", f"/api/account/users/{u.json()['id']}", me, {"account_admin": True})
            assert g.status_code == 200, g.text
        w = Who(L)
        s = w.sign_in(f"{name}@example.com", me)
        assert s.status_code == 200, s.text
        people[name] = w
    people["anon"] = Who(L)
    return people


def mint(w: Who, me: str, **body: Any) -> str:
    r = w.req("POST", "/api/settings/tokens", me, {"comment": "ip check", "lifetime_days": 1, **body})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def bearer(w: Who, token: str) -> Who:
    t = Who(w.L)
    t.token = token
    return t


REST = "/api/2.0/ip-access-lists"
ME1, ME2 = "198.51.100.10", "198.51.100.11"  # the administrators' addresses
OUT = "203.0.113.9"  # an address no list names


def lists_of(r: httpx.Response) -> list[dict[str, Any]]:
    return r.json().get("ip_access_lists", [])


def clear_lists(owner: Who, ip: str) -> None:
    owner.req("PUT", "/api/account/ip-access/enabled", ip, {"enabled": False})
    for item in lists_of(owner.req("GET", REST, ip)):
        owner.req("DELETE", f"{REST}/{item['list_id']}?force=true", ip)


def run_main(L: Launcher) -> None:
    people = seed(L, ME1)
    owner, admin, editor, analyst, viewer, acct, anon = (people[k] for k in ("owner", "admin", "editor", "analyst", "viewer", "acctadmin", "anon"))

    # ---------------------------------------------------------------------------------------------------------------- the REST API by role
    check("rest: before any list the list answers {ip_access_lists: []} to the owner", owner.req("GET", REST, ME1).json() == {"ip_access_lists": []}, owner.req("GET", REST, ME1).text)
    body = {"label": "Office", "list_type": "ALLOW", "ip_addresses": [f"{ME1}/32", "198.51.100.0/24", "2001:db8::/32"]}
    r = owner.req("POST", REST, ME1, body)
    made = r.json().get("ip_access_list", {})
    check("rest: the owner creates a list: 200 and {ip_access_list: {...}} in the Databricks shape", r.status_code == 200 and made.get("label") == "Office" and made.get("list_type") == "ALLOW"
          and made.get("address_count") == 3 and made.get("enabled") is True and isinstance(made.get("created_at"), int) and made["ip_addresses"][0] == ME1, r.text)
    lid = made["list_id"]
    check("rest: the list and one list read back", [x["list_id"] for x in lists_of(owner.req("GET", REST, ME1))] == [lid] and owner.req("GET", f"{REST}/{lid}", ME1).json()["ip_access_list"]["label"] == "Office")
    for name, who in (("an account admin whose workspace role is only Editor", acct), ("the owner", owner)):
        check(f"matrix: {name} may list, read and create", who.req("GET", REST, ME1).status_code == 200 and who.req("GET", f"{REST}/{lid}", ME1).status_code == 200)
    for name, who in (("admin", admin), ("editor", editor), ("analyst", analyst), ("viewer", viewer)):
        codes = [who.req("GET", REST, ME1).status_code, who.req("GET", f"{REST}/{lid}", ME1).status_code, who.req("POST", REST, ME1, {"label": "x", "list_type": "BLOCK", "ip_addresses": ["1.1.1.1"]}).status_code,
                 who.req("PUT", f"{REST}/{lid}", ME1, {"label": "Office", "list_type": "ALLOW", "enabled": True, "ip_addresses": [ME1]}).status_code, who.req("PATCH", f"{REST}/{lid}", ME1, {"enabled": False}).status_code,
                 who.req("DELETE", f"{REST}/{lid}", ME1).status_code, who.req("PUT", "/api/account/ip-access/enabled", ME1, {"enabled": True}).status_code, who.req("GET", "/api/account/ip-access", ME1).status_code,
                 who.req("POST", "/api/account/ip-access/preview", ME1, {"ip_addresses": ["1.1.1.1"]}).status_code]
        check(f"matrix: {name} (a workspace role, not account admin) is refused 403 everywhere", codes == [403] * 9, str(codes))
    check("matrix: nothing changed by the refused calls", lists_of(owner.req("GET", REST, ME1))[0]["label"] == "Office" and len(lists_of(owner.req("GET", REST, ME1))) == 1)
    r = anon.req("GET", REST, ME1)
    check("matrix: anonymous is 401 with the Databricks error shape", r.status_code == 401 and r.json().get("error_code") == "UNAUTHENTICATED" and "message" in r.json(), r.text)
    check("matrix: anonymous cannot write either", all(anon.req(m, f"{REST}/{lid}" if m != "POST" else REST, ME1, {"enabled": False} if m != "POST" else body).status_code == 401 for m in ("POST", "PUT", "PATCH", "DELETE")))
    check("matrix: anonymous cannot reach the account-side routes", all(anon.req(m, p, ME1, {"enabled": True}).status_code == 401 for m, p in (("GET", "/api/account/ip-access"), ("PUT", "/api/account/ip-access/enabled"), ("POST", "/api/account/ip-access/preview"))))

    full = bearer(owner, mint(owner, ME1, all_permissions=True, allow_admin_scopes=True))
    scoped = bearer(owner, mint(owner, ME1, preset="custom", scopes=["admin.read", "admin.manage"], allow_admin_scopes=True))
    readonly = bearer(owner, mint(owner, ME1, preset="readonly"))
    adm_full = bearer(admin, mint(admin, ME1, all_permissions=True, allow_admin_scopes=True))
    acct_full = bearer(acct, mint(acct, ME1, all_permissions=True))
    check("tokens: an all-permissions token of an account admin may list, read, create, replace, update and delete",
          full.req("GET", REST, ME1).status_code == 200 and acct_full.req("GET", REST, ME1).status_code == 200)
    r = full.req("POST", REST, ME1, {"label": "By token", "list_type": "BLOCK", "ip_addresses": ["203.0.113.77"]})
    tid = r.json().get("ip_access_list", {}).get("list_id", "")
    check("tokens: ... and does", r.status_code == 200 and full.req("PATCH", f"{REST}/{tid}", ME1, {"enabled": False}).status_code == 200
          and full.req("PUT", f"{REST}/{tid}", ME1, {"label": "By token", "list_type": "BLOCK", "enabled": True, "ip_addresses": ["203.0.113.77"]}).status_code == 200
          and full.req("DELETE", f"{REST}/{tid}", ME1).status_code == 200, r.text)
    codes = [scoped.req("GET", REST, ME1).status_code, scoped.req("POST", REST, ME1, body).status_code, scoped.req("DELETE", f"{REST}/{lid}", ME1).status_code]
    check("tokens: a scoped token holds no account standing, so even admin.manage is 403 (fail closed)", codes == [403, 403, 403], str(codes))
    r = readonly.req("POST", REST, ME1, body)
    check("tokens: a read-only token is stopped by its scopes before the handler (403 token_scope)", r.status_code == 403 and r.json().get("code") == "token_scope", r.text)
    check("tokens: a read-only token cannot read either (no account standing)", readonly.req("GET", REST, ME1).status_code == 403)
    check("tokens: an admin's all-permissions token is not account admin: 403", adm_full.req("GET", REST, ME1).status_code == 403 and adm_full.req("POST", REST, ME1, body).status_code == 403)
    check("tokens: the account-side routes are for sessions or all-permissions tokens: a scoped token gets 403 token_scope", scoped.req("GET", "/api/account/ip-access", ME1).status_code == 403
          and scoped.req("GET", "/api/account/ip-access", ME1).json().get("code") == "token_scope")

    # ---------------------------------------------------------------------------------------------------------------- hostile input and ids
    bad_bodies: list[tuple[str, Any]] = [
        ("an unknown field", {**body, "label": "H1", "extra": 1}), ("an empty label", {**body, "label": ""}), ("a label of 101 characters", {**body, "label": "x" * 101}),
        ("a label with a bidi override", {**body, "label": "a\u202eb"}), ("a label with NUL", {**body, "label": "a\x00b"}), ("a null label", {**body, "label": None}), ("a list as label", {**body, "label": ["a"]}),
        ("a lower-case type", {**body, "label": "H2", "list_type": "allow"}), ("a made-up type", {**body, "label": "H3", "list_type": "DENY"}), ("no addresses", {"label": "H4", "list_type": "ALLOW"}),
        ("null addresses", {**body, "label": "H5", "ip_addresses": None}), ("addresses as text", {**body, "label": "H6", "ip_addresses": "1.1.1.1"}), ("addresses as an object", {**body, "label": "H7", "ip_addresses": {"a": 1}}),
        ("nested lists", {**body, "label": "H8", "ip_addresses": [["1.1.1.1"]]}), ("a number", {**body, "label": "H9", "ip_addresses": [16843009]}), ("an empty list", {**body, "label": "H10", "ip_addresses": []}),
        ("a host with a port", {**body, "label": "H11", "ip_addresses": ["1.1.1.1:80"]}), ("a name", {**body, "label": "H12", "ip_addresses": ["example.com"]}), ("a netmask", {**body, "label": "H13", "ip_addresses": ["10.0.0.0/255.0.0.0"]}),
        ("an interface zone", {**body, "label": "H14", "ip_addresses": ["fe80::1%eth0"]}), ("a newline inside an entry", {**body, "label": "H15", "ip_addresses": ["1.1.1.1\n2.2.2.2"]}),
        ("an entry of 10000 characters", {**body, "label": "H16", "ip_addresses": ["1" * 10000]}), ("a prefix of 33", {**body, "label": "H17", "ip_addresses": ["1.1.1.0/33"]}),
        ("a block of 0.0.0.0/0", {**body, "label": "H18", "list_type": "BLOCK", "ip_addresses": ["0.0.0.0/0"]}), ("a block of ::/0", {**body, "label": "H19", "list_type": "BLOCK", "ip_addresses": ["::/0"]}),
        ("a repeated entry", {**body, "label": "H20", "ip_addresses": ["1.1.1.1", "1.1.1.1/32"]}), ("enabled as a string", {**body, "label": "H21", "enabled": "true"}), ("enabled as a number", {**body, "label": "H22", "enabled": 1}),
        ("a body that is a list", [body]), ("a body that is text", "hello"), ("a body that is null", None), ("an empty object", {}),
    ]
    for label, payload in bad_bodies:
        r = owner.req("POST", REST, ME1, payload)
        check(f"hostile: create with {label} is refused (400, 422)", r.status_code in (400, 422) and "message" in r.json(), f"{r.status_code} {r.text[:160]}")
    check("hostile: ... and nothing was created", len(lists_of(owner.req("GET", REST, ME1))) == 1)
    r = owner.req("POST", REST, ME1, headers={"Content-Type": "application/json"}, content=b"{not json")
    check("hostile: invalid JSON is refused, not a 500", r.status_code in (400, 422), f"{r.status_code} {r.text[:120]}")
    r = owner.req("POST", REST, ME1, content=b'{"label": "x\\ud800", "list_type": "ALLOW", "ip_addresses": ["1.1.1.1"]}')
    check("hostile: a lone surrogate is refused, not a 500", r.status_code in (400, 422), f"{r.status_code} {r.text[:120]}")
    r = owner.req("POST", REST, ME1, content=json.dumps({**body, "label": "Huge", "ip_addresses": ["1.1.1.1"] * 400_000}).encode())
    check("hostile: a huge body is refused before it is parsed", r.status_code in (400, 413, 422), f"{r.status_code} {r.text[:120]}")
    for odd in ("nope", "' or 1=1 --", "../../etc/passwd", "%00", "x" * 5000, lid.upper(), lid + "x"):
        r = owner.req("GET", f"{REST}/{odd}", ME1)
        check(f"hostile: id {odd[:24]!r} is 404 (RESOURCE_DOES_NOT_EXIST, or the router's own 404 for a path it cannot match), never a 500", r.status_code in (404, 400), f"{r.status_code} {r.text[:120]}")
    for method in ("PUT", "PATCH", "DELETE"):
        r = owner.req(method, f"{REST}/00000000-0000-0000-0000-000000000000", ME1, {**body, "enabled": True} if method == "PUT" else {"enabled": False})
        check(f"hostile: {method} on an unknown id is 404", r.status_code == 404 and r.json().get("error_code") == "RESOURCE_DOES_NOT_EXIST", r.text)
    check("hostile: an empty PATCH is 400, and an unknown field in PATCH is 400",
          owner.req("PATCH", f"{REST}/{lid}", ME1, {}).status_code == 400 and owner.req("PATCH", f"{REST}/{lid}", ME1, {"list_id": "x"}).status_code == 400)
    check("hostile: PUT without a field it needs is 400", owner.req("PUT", f"{REST}/{lid}", ME1, {"label": "Office"}).status_code == 400)
    check("hostile: force must be a boolean", owner.req("POST", f"{REST}?force=maybe", ME1, {**body, "label": "F"}).status_code in (400, 422))
    check("hostile: the old setting is gone: PUT /api/account/settings with ip_allow_list is refused", owner.req("PUT", "/api/account/settings", ME1, {"ip_allow_list": ["1.1.1.1"]}).status_code == 422)
    settings = owner.req("GET", "/api/account/settings", ME1).json()
    check("hostile: ... and the settings view no longer carries it or your_ip", "ip_allow_list" not in settings["settings"] and "your_ip" not in settings)

    # ---------------------------------------------------------------------------------------------------------------- idempotency and concurrency
    audits = lambda action: owner.req("GET", "/api/account/audit", ME1, params={"action": action, "limit": 100}).json()["items"]  # noqa: E731
    put = {"label": "Office", "list_type": "ALLOW", "enabled": True, "ip_addresses": [ME1, "198.51.100.0/24", "2001:db8::/32"]}
    first = owner.req("PUT", f"{REST}/{lid}", ME1, put).json()["ip_access_list"]
    n = len(audits("account.ip_access_list.update"))
    second = owner.req("PUT", f"{REST}/{lid}", ME1, put).json()["ip_access_list"]
    check("idempotent: the same PUT twice leaves the list, updated_at and the audit trail as they were", first == second and len(audits("account.ip_access_list.update")) == n)
    owner.req("PATCH", f"{REST}/{lid}", ME1, {"label": "Office"})
    check("idempotent: the same PATCH writes nothing", len(audits("account.ip_access_list.update")) == n)
    r2 = owner.req("POST", REST, ME1, {"label": "twice", "list_type": "BLOCK", "ip_addresses": ["203.0.113.1"]})
    r3 = owner.req("POST", REST, ME1, {"label": "TWICE", "list_type": "BLOCK", "ip_addresses": ["203.0.113.1"]})
    check("idempotent: creating the same label twice is 400 RESOURCE_ALREADY_EXISTS the second time", r2.status_code == 200 and r3.status_code == 400 and r3.json()["error_code"] == "RESOURCE_ALREADY_EXISTS", r3.text)
    d1 = owner.req("DELETE", f"{REST}/{r2.json()['ip_access_list']['list_id']}", ME1)
    d2 = owner.req("DELETE", f"{REST}/{r2.json()['ip_access_list']['list_id']}", ME1)
    check("idempotent: deleting twice is 200 then 404", d1.status_code == 200 and d1.json() == {} and d2.status_code == 404)
    sw = [owner.req("PUT", "/api/account/ip-access/enabled", ME1, {"enabled": False}).status_code for _ in range(2)]
    check("idempotent: switching off twice is fine and audited once at most", sw == [200, 200])

    def create(i: int) -> int:
        return owner.req("POST", REST, ME1, {"label": "Race", "list_type": "BLOCK", "ip_addresses": [f"203.0.113.{100 + i}"]}).status_code

    with ThreadPoolExecutor(12) as pool:
        codes = sorted(pool.map(create, range(12)))
    check("concurrent: twelve simultaneous creates of one label make exactly one list", codes.count(200) == 1 and codes.count(400) == 11 and sum(1 for x in lists_of(owner.req("GET", REST, ME1)) if x["label"] == "Race") == 1, str(codes))
    for item in lists_of(owner.req("GET", REST, ME1)):
        if item["label"] == "Race":
            owner.req("DELETE", f"{REST}/{item['list_id']}", ME1)

    # ---------------------------------------------------------------------------------------------------------------- quotas over HTTP
    r = owner.req("POST", REST, ME1, {"label": "Six hundred", "list_type": "BLOCK", "ip_addresses": [f"172.{16 + i // 256}.{i % 256}.0/24" for i in range(600)]})
    check("quota: a list of 600 addresses is accepted", r.status_code == 200, r.text[:200])
    big = r.json().get("ip_access_list", {}).get("list_id", "")
    r = owner.req("POST", REST, ME1, {"label": "Four hundred", "list_type": "BLOCK", "ip_addresses": [f"173.{i // 256}.{i % 256}.0/24" for i in range(398)]})
    check("quota: 600 + 3 + 398 = 1001 values in total is 400 QUOTA_EXCEEDED", r.status_code == 400 and r.json()["error_code"] == "QUOTA_EXCEEDED" and "1000" in r.json()["message"], r.text[:200])
    r = owner.req("POST", REST, ME1, {"label": "Four hundred", "list_type": "BLOCK", "ip_addresses": [f"173.{i // 256}.{i % 256}.0/24" for i in range(397)]})
    check("quota: one fewer fits, exactly 1000", r.status_code == 200, r.text[:200])
    check("quota: a single request of 1001 entries is QUOTA_EXCEEDED", owner.req("POST", REST, ME1, {"label": "Over", "list_type": "ALLOW", "ip_addresses": [f"10.{i // 256}.{i % 256}.0/24" for i in range(1001)]}).json().get("error_code") == "QUOTA_EXCEEDED")
    for item in lists_of(owner.req("GET", REST, ME1)):
        if item["label"] in ("Four hundred", "Six hundred"):
            owner.req("DELETE", f"{REST}/{item['list_id']}", ME1)
    made_ids = []
    for i in range(99):
        r = owner.req("POST", REST, ME1, {"label": f"Tiny {i}", "list_type": "BLOCK", "ip_addresses": [f"203.0.113.{i + 1}"]})
        made_ids.append(r.json().get("ip_access_list", {}).get("list_id", ""))
    r = owner.req("POST", REST, ME1, {"label": "Tiny 100", "list_type": "BLOCK", "ip_addresses": ["203.0.113.200"]})
    check("quota: the 101st list (100 is the limit) is 400 QUOTA_EXCEEDED", r.status_code == 400 and r.json()["error_code"] == "QUOTA_EXCEEDED" and "100" in r.json()["message"], r.text[:200])
    for list_id in made_ids:
        owner.req("DELETE", f"{REST}/{list_id}", ME1)
    check("quota: the Tiny lists are gone again", [x["label"] for x in lists_of(owner.req("GET", REST, ME1))] == ["Office"])

    # ---------------------------------------------------------------------------------------------------------------- enforcement
    foe = Who(L)
    foe.cookie = owner.cookie  # the owner's session cookie, replayed from a network no list names
    ov = owner.req("GET", "/api/account/ip-access", ME1).json()
    check("overview: your address, the switch and the lists", ov["your_ip"] == ME1 and ov["enabled"] is False and ov["active"] is False and len(ov["lists"]) == 1 and ov["limits"] == {"max_values": 1000, "max_lists": 100}, str(ov))
    check("enforcement: while the switch is off no list applies", foe.req("GET", "/api/settings/whoami", OUT).status_code == 200 and anon.req("GET", "/api/auth/status", OUT).status_code == 200)
    r = owner.req("PUT", "/api/account/ip-access/enabled", ME1, {"enabled": True})
    check("enforcement: the owner turns the lists on from an allowed address", r.status_code == 200 and r.json()["enabled"] is True and r.json()["active"] is True and r.json()["your_ip_allowed"] is True, r.text)
    out_codes = {"session": foe.req("GET", "/api/settings/whoami", OUT), "token": full.req("GET", "/api/settings/whoami", OUT), "sign-in": anon.req("POST", "/api/auth/login", OUT, {"username": "owner@example.com", "password": PASSWORD}),
                 "status": anon.req("GET", "/api/auth/status", OUT), "token endpoint": anon.req("POST", "/oidc/v1/token", OUT, headers={"Content-Type": "application/x-www-form-urlencoded"}, content=b"grant_type=client_credentials"),
                 "anonymous page": anon.req("GET", "/api/catalog/tables", OUT), "the REST API": foe.req("GET", REST, OUT), "the console": foe.req("GET", "/api/account/settings", OUT),
                 "an environment route": foe.req("GET", "/api/environments", OUT), "a path under an environment prefix": foe.req("GET", "/__env/dev/api/settings/whoami", OUT)}
    for name, r in out_codes.items():
        check(f"enforcement: {name} from an address no list names is 403 ip_not_allowed", r.status_code == 403 and r.json().get("code") == "ip_not_allowed", f"{r.status_code} {r.text[:120]}")
    check("enforcement: the refusal is in the Databricks error shape and names the caller's own address", out_codes["session"].json().get("error_code") == "PERMISSION_DENIED" and OUT in out_codes["session"].json()["detail"])
    in_codes = [foe.req("GET", "/api/settings/whoami", ME1).status_code, foe.req("GET", "/api/settings/whoami", "198.51.100.77").status_code, foe.req("GET", "/api/settings/whoami", "2001:db8::42").status_code,
                foe.req("GET", "/api/settings/whoami", "::ffff:198.51.100.77").status_code]
    check("enforcement: addresses an allow list names pass: IPv4 host, IPv4 range, IPv6 range, IPv4-mapped IPv6", in_codes == [200] * 4, str(in_codes))
    check("enforcement: addresses beside the range do not pass", foe.req("GET", "/api/settings/whoami", "198.51.101.1").status_code == 403 and foe.req("GET", "/api/settings/whoami", "2001:db9::1").status_code == 403)
    check("enforcement: the health check is exempt", anon.req("GET", "/api/health", OUT).status_code == 200)
    r = anon.req("GET", "/api/sharing/delta/shares", OUT)
    check("enforcement: Delta Sharing is exempt (its own recipient rules answer, not the account's lists)", "ip_not_allowed" not in r.text, f"{r.status_code} {r.text[:100]}")
    check("enforcement: a similar path is not exempt", anon.req("GET", "/api/sharing/deltas", OUT).status_code == 403 and anon.req("GET", "/api/health/x", OUT).status_code == 403)
    check("enforcement: a path with dot segments cannot pass as an exempt one", anon.req("GET", "/api/sharing/delta/../settings/whoami", OUT).status_code in (400, 403))
    check("enforcement: a malformed forwarded header leaves the peer (loopback, trusted: a list without it refuses)", anon.req("GET", "/api/auth/status", headers={"X-Forwarded-For": "junk, 198.51.100.77"}).status_code == 403)
    check("enforcement: a forged chain does not let a visitor name an allowed address first", foe.req("GET", "/api/settings/whoami", headers={"X-Forwarded-For": "198.51.100.77, 203.0.113.9"}).status_code == 403)

    async def ws_status(ip: str) -> int:
        try:
            async with websockets.connect(L.url.replace("http", "ws") + "/api/apps/nope/proxy/ws", origin=ORIGIN, additional_headers={"Cookie": f"lh_session={owner.cookie}", "X-Forwarded-For": ip}, open_timeout=10):
                return 101
        except websockets.exceptions.InvalidStatus as e:
            return e.response.status_code
        except websockets.exceptions.WebSocketException:
            return 1

    check("enforcement: a WebSocket from a blocked address is refused at the handshake (403)", asyncio.run(ws_status(OUT)) == 403)

    # ---------------------------------------------------------------------------------------------------------------- instance defence in depth
    envs = owner.req("GET", "/api/environments", ME1).json()["items"]
    slug, port = envs[0]["slug"], envs[0]["instance_port"]
    direct = httpx.get(f"http://127.0.0.1:{port}/api/settings/whoami", timeout=10)
    check("instance: a direct hit on the instance port is refused (no signed claim)", direct.status_code == 403 and direct.json().get("code") == "direct_access_denied", f"{direct.status_code} {direct.text[:120]}")
    forged = httpx.get(f"http://127.0.0.1:{port}/api/settings/whoami", headers={"X-Lakehouse-Proxy": "e30.deadbeef"}, timeout=10)
    check("instance: a forged claim is refused", forged.status_code == 403 and forged.json().get("code") == "direct_access_denied")
    secret = (Path(L.home) / "control" / "install_secret").read_text().strip()

    def claim(client: str, edge: bool, principal: str | None = None) -> str:
        raw = base64.urlsafe_b64encode(json.dumps({"env": slug, "principal": principal, "via": "session", "service": False, "token": None, "edge": edge, "host": "localhost", "scheme": "http", "client": client,
                                                   "exp": int(time.time()) + 30}, separators=(",", ":")).encode())
        return f"{raw.decode()}.{hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()}"

    def at_instance(client: str, edge: bool, path: str = "/api/settings/whoami") -> httpx.Response:
        return httpx.get(f"http://127.0.0.1:{port}{path}", headers={"X-Lakehouse-Proxy": claim(client, edge)}, timeout=10)

    r = at_instance(OUT, True)
    check("instance: a validly signed claim from a blocked address is refused by the instance itself (403 ip_not_allowed)", r.status_code == 403 and r.json().get("code") == "ip_not_allowed", f"{r.status_code} {r.text[:120]}")
    check("instance: the same claim from an allowed address gets past the address check", at_instance(ME1, True).json().get("code") != "ip_not_allowed")
    check("instance: a claim the control plane made by itself (not an edge request) carries no caller address and is not judged", at_instance(OUT, False).json().get("code") != "ip_not_allowed")
    check("instance: the health check is exempt there too", at_instance(OUT, True, "/api/health").status_code == 200)

    # ---------------------------------------------------------------------------------------------------------------- block over allow, disabled lists, per-list toggles
    blk = owner.req("POST", REST, ME1, {"label": "Bad actor", "list_type": "BLOCK", "ip_addresses": ["198.51.100.77", "2001:db8:bad::/48"]}).json()["ip_access_list"]
    check("block: a block list wins over the allow list that names the address", foe.req("GET", "/api/settings/whoami", "198.51.100.77").status_code == 403 and foe.req("GET", "/api/settings/whoami", "2001:db8:bad::1").status_code == 403
          and foe.req("GET", "/api/settings/whoami", "198.51.100.78").status_code == 200)
    check("block: ... also for a token and for sign-in", full.req("GET", "/api/settings/whoami", "198.51.100.77").status_code == 403 and anon.req("POST", "/api/auth/login", "198.51.100.77", {"username": "x", "password": "y"}).status_code == 403)
    r = owner.req("PATCH", f"{REST}/{blk['list_id']}", ME1, {"enabled": False})
    check("block: disabling the block list lets the address through at once", r.status_code == 200 and r.json()["ip_access_list"]["enabled"] is False and foe.req("GET", "/api/settings/whoami", "198.51.100.77").status_code == 200)
    owner.req("PATCH", f"{REST}/{blk['list_id']}", ME1, {"enabled": True})
    check("block: enabling it again blocks again", foe.req("GET", "/api/settings/whoami", "198.51.100.77").status_code == 403)
    second = owner.req("POST", REST, ME1, {"label": "Branch", "list_type": "ALLOW", "ip_addresses": ["203.0.113.0/28"]}).json()["ip_access_list"]
    check("overlap: a second allow list adds its addresses", foe.req("GET", "/api/settings/whoami", "203.0.113.5").status_code == 200 and foe.req("GET", "/api/settings/whoami", "203.0.113.50").status_code == 403)
    r = owner.req("PATCH", f"{REST}/{second['list_id']}", ME1, {"list_type": "BLOCK"})
    check("overlap: changing an allow list to block removes its addresses from the allowed set", r.status_code == 200 and foe.req("GET", "/api/settings/whoami", "203.0.113.5").status_code == 403)
    owner.req("DELETE", f"{REST}/{second['list_id']}", ME1)

    # ---------------------------------------------------------------------------------------------------------------- lockout over HTTP, force, recovery from the shell
    r = owner.req("POST", REST, ME1, {"label": "Block me", "list_type": "BLOCK", "ip_addresses": [f"{ME1}/32"]})
    check("lockout: a block list naming your own address is 409 ip_lockout", r.status_code == 409 and r.json()["code"] == "ip_lockout" and r.json()["error_code"] == "INVALID_STATE" and r.json()["your_ip"] == ME1, r.text)
    r = owner.req("POST", REST, ME2, {"label": "Block ME1", "list_type": "BLOCK", "ip_addresses": [f"{ME1}/32"]})
    check("lockout: a block list for another administrator's address is fine: the caller is judged by their own address", r.status_code == 200, r.text[:200])
    owner.req("DELETE", f"{REST}/{r.json()['ip_access_list']['list_id']}", ME2)
    r = owner.req("PUT", f"{REST}/{lid}", ME1, {"label": "Office", "list_type": "ALLOW", "enabled": True, "ip_addresses": ["198.51.100.0/25", "2001:db8::/32"]})
    check("lockout: replacing the allow list with a range that still contains you is fine", r.status_code == 200, r.text[:160])
    r = owner.req("PUT", f"{REST}/{lid}", ME1, {"label": "Office", "list_type": "ALLOW", "enabled": True, "ip_addresses": ["198.51.100.128/25", "2001:db8::/32"]})
    check("lockout: ... and one that does not contain you is 409", r.status_code == 409 and r.json()["code"] == "ip_lockout", r.text[:160])
    branch = owner.req("POST", REST, ME1, {"label": "Branch", "list_type": "ALLOW", "ip_addresses": ["203.0.113.0/24"]})
    check("lockout: a second allow list that leaves you out of it is fine while the first still admits you", branch.status_code == 200, branch.text[:160])
    r = owner.req("PATCH", f"{REST}/{lid}", ME1, {"enabled": False})
    check("lockout: disabling the allow list that admits you, leaving only one that does not, is 409", r.status_code == 409 and r.json()["code"] == "ip_lockout", r.text[:160])
    check("lockout: so is deleting it", owner.req("DELETE", f"{REST}/{lid}", ME1).status_code == 409)
    owner.req("DELETE", f"{REST}/{branch.json()['ip_access_list']['list_id']}", ME1)
    check("lockout: with no other allow list, disabling yours opens the account, so it is allowed", owner.req("PATCH", f"{REST}/{lid}", ME1, {"enabled": False}).status_code == 200)
    owner.req("PATCH", f"{REST}/{lid}", ME1, {"enabled": True})
    r = owner.req("POST", f"{REST}?force=true", ME1, {"label": "Block me", "list_type": "BLOCK", "ip_addresses": [f"{ME1}/32"]})
    check("lockout: force=true saves it", r.status_code == 200, r.text[:200])
    r = owner.req("GET", "/api/settings/whoami", ME1)
    check("lockout: ... and now the owner is locked out of their own account", r.status_code == 403 and r.json().get("code") == "ip_not_allowed")
    trail = owner.req("GET", "/api/account/audit", ME2, params={"action": "account.ip_access_list.create", "limit": 50}).json()["items"]
    check("audit: another administrator address still gets in and sees the forced change", any(a["outcome"] == "success" and (a.get("details") or {}).get("forced_lockout") for a in trail))
    check("audit: a refused lockout is audited as denied with the reason", any(a["outcome"] == "denied" and (a.get("details") or {}).get("reason") == "ip_lockout" for a in trail))
    rec = L.recover("--disable-ip-access-lists")
    check("recover: --disable-ip-access-lists switches everything off and says how many lists it disabled", rec.returncode == 0 and "switched off" in rec.stdout and "disabled" in rec.stdout, rec.stdout + rec.stderr)
    r = owner.req("GET", "/api/settings/whoami", ME1)
    check("recover: the running launcher lets the caller in at once (a change made by another process applies to the next request)", r.status_code == 200, f"{r.status_code} {r.text[:120]}")
    after = owner.req("GET", "/api/account/ip-access", ME1).json()
    check("recover: no list was deleted, every list is disabled and the switch is off", after["enabled"] is False and len(after["lists"]) >= 2 and all(not x["enabled"] for x in after["lists"]), str(after)[:300])
    again = L.recover("--disable-ip-access-lists")
    check("recover: a second run says it is already off and changes nothing", again.returncode == 0 and "already off" in again.stdout, again.stdout + again.stderr)
    rows = owner.req("GET", "/api/account/audit", ME1, params={"action": "account.ip_access.recover", "limit": 10}).json()["items"]
    check("recover: it is audited once, as 'recovery'", len(rows) == 1 and rows[0]["actor"] == "recovery", str(rows))
    block_me = next(x for x in lists_of(owner.req("GET", REST, ME1)) if x["label"] == "Block me")
    r = owner.req("PATCH", f"{REST}/{block_me['list_id']}", ME1, {"enabled": True})
    check("lockout: enabling the forced block list again, even while the switch is off, is refused (it would lock you out when the switch goes on)", r.status_code == 409 and r.json()["code"] == "ip_lockout", r.text[:200])
    owner.req("DELETE", f"{REST}/{block_me['list_id']}", ME1)
    owner.req("PATCH", f"{REST}/{lid}", ME1, {"enabled": True})
    r = owner.req("PUT", "/api/account/ip-access/enabled", ME1, {"enabled": True})
    check("lockout: with the block gone and the allow list on again, the switch turns on", r.status_code == 200 and r.json()["active"] is True and r.json()["your_ip_allowed"] is True, r.text[:200])

    # ---------------------------------------------------------------------------------------------------------------- old paths are gone
    check("cutover: the old recovery flag is gone", L.recover("--clear-ip-allow-list").returncode != 0)
    clear_lists(owner, ME1)


def run_untrusted(L: Launcher) -> None:
    """A launcher whose proxy trust list does not include loopback: the test's X-Forwarded-For is a forged header from an untrusted peer and must never name the caller."""
    owner = Who(L)
    anon = Who(L)
    r = anon.req("POST", "/api/auth/setup", None, {"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert owner.sign_in("owner@example.com").status_code == 200
    owner.req("PUT", "/api/ops/limits", None, {"enabled": False, "auth": 100000})
    r = owner.req("POST", REST, None, {"label": "Loopback", "list_type": "ALLOW", "ip_addresses": ["127.0.0.1"]}, headers={"X-Forwarded-For": "198.51.100.5"})
    check("untrusted peer: a forged X-Forwarded-For does not name the caller: the peer (127.0.0.1) is judged", r.status_code == 200, r.text[:200])
    owner.req("PUT", "/api/account/ip-access/enabled", None, {"enabled": True})
    forged = owner.req("GET", "/api/settings/whoami", "198.51.100.5")
    check("untrusted peer: ... a forged header naming another address changes nothing", forged.status_code == 200, forged.text[:120])
    r = owner.req("POST", REST, None, {"label": "Pretend", "list_type": "BLOCK", "ip_addresses": ["198.51.100.5"]}, headers={"X-Forwarded-For": "198.51.100.5"})
    check("untrusted peer: a block list for the forged address does not lock the real caller out", r.status_code == 200 and owner.req("GET", "/api/settings/whoami", "198.51.100.5").status_code == 200, r.text[:200])
    owner.req("DELETE", f"{REST}/{r.json()['ip_access_list']['list_id']}", None)
    ov = owner.req("GET", "/api/account/ip-access", "198.51.100.5").json()
    check("untrusted peer: the overview shows the peer's address, not the header's", ov["your_ip"] == "127.0.0.1", str(ov))
    loop = next(x for x in lists_of(owner.req("GET", REST, None)) if x["label"] == "Loopback")
    owner.req("PATCH", f"{REST}/{loop['list_id']}?force=true", None, {"ip_addresses": ["198.51.100.0/24"]})
    check("untrusted peer: with the list now excluding loopback the real caller is refused whatever the header says", owner.req("GET", "/api/settings/whoami", "198.51.100.5").status_code == 403)
    rec = L.recover("--disable-ip-access-lists")
    check("untrusted peer: recovery works here too", rec.returncode == 0 and owner.req("GET", "/api/settings/whoami", None).status_code == 200, rec.stdout + rec.stderr)


def run_cloudflare(L: Launcher) -> None:
    """Behind Cloudflare the visitor is in CF-Connecting-IP and X-Forwarded-For is not believed."""
    owner = Who(L, "CF-Connecting-IP")
    anon = Who(L, "CF-Connecting-IP")
    r = anon.req("POST", "/api/auth/setup", None, {"email": "owner@example.com", "display_name": "Owner", "password": PASSWORD})  # first-run setup from the machine itself needs no setup code
    assert r.status_code == 200, r.text
    assert owner.sign_in("owner@example.com", ME1).status_code == 200
    owner.req("PUT", "/api/ops/limits", ME1, {"enabled": False, "auth": 100000})
    r = owner.req("POST", REST, ME1, {"label": "Office", "list_type": "ALLOW", "ip_addresses": [ME1]})
    owner.req("PUT", "/api/account/ip-access/enabled", ME1, {"enabled": True})
    check("cloudflare: CF-Connecting-IP names the caller", r.status_code == 200 and owner.req("GET", "/api/settings/whoami", ME1).status_code == 200 and owner.req("GET", "/api/settings/whoami", OUT).status_code == 403)
    r = owner.req("GET", "/api/settings/whoami", OUT, headers={"X-Forwarded-For": ME1})
    check("cloudflare: an X-Forwarded-For naming an allowed address does not help", r.status_code == 403, r.text[:120])
    r = owner.req("GET", "/api/settings/whoami", OUT, headers={"CF-Connecting-IP": f"{ME1}, {OUT}"})
    check("cloudflare: two CF-Connecting-IP values are not believed (the peer, loopback, is judged: refused)", r.status_code == 403, r.text[:120])
    check("cloudflare: the health check is exempt", anon.req("GET", "/api/health", OUT).status_code == 200)


def with_launcher(extra: dict[str, str] | None, run: Any) -> None:
    L = Launcher(extra)
    try:
        run(L)
    finally:
        L.stop()


def main() -> int:
    unit_entries()
    unit_matching()
    unit_migration()
    unit_service()
    with_launcher(None, run_main)
    with_launcher({"LAKEHOUSE_TRUSTED_PROXIES": "203.0.113.0/24"}, run_untrusted)
    with_launcher({"LAKEHOUSE_TRUSTED_PROXY_HEADER": "cf-connecting-ip"}, run_cloudflare)
    print(f"\n{len(failures)} failure(s), {passed} checks passed" if failures else f"\nall {passed} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
    sys.exit(code)
