# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Password hashing with hashlib.scrypt (argon2 and bcrypt are not installed). Format: scrypt$n$r$p$salt$hash (base64)."""
import base64
import hashlib
import hmac
import os
import re
from typing import Any

from app.auth import hashgate, store, strength

N, R, P = 2**15, 8, 3  # OWASP password storage cheat sheet: scrypt N=2^15, r=8, p=3 (32 MiB per hash)
MAX_LENGTH = 200  # bounds the work an attacker can force per request


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # surrogatepass: a lone surrogate in a JSON string must make the check fail like any wrong password, not raise
    with hashgate.slot():  # at most a few derivations at once, whoever asks: each holds 32 MiB (app/auth/hashgate.py)
        return hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return "$".join(["scrypt", str(N), str(R), str(P), base64.b64encode(salt).decode(), base64.b64encode(_derive(password, salt, N, R, P)).decode()])


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check. A missing hash still costs a full derivation so unknown users cannot be told apart by timing."""
    if len(password) > MAX_LENGTH:
        return False
    if not stored:
        _derive(password, b"\0" * 16, N, R, P)
        return False
    try:
        _, n, r, p, salt, digest = stored.split("$")
        expected = base64.b64decode(digest)
        actual = _derive(password, base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str | None) -> bool:
    """True when a stored hash was made with weaker parameters than the current ones (it is upgraded at the next successful sign-in)."""
    try:
        _, n, r, p, _salt, _digest = (stored or "").split("$")
        return (int(n), int(r), int(p)) != (N, R, P)
    except ValueError:
        return False


def _classes(password: str) -> int:
    return sum(bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))


def check_policy(password: str, username: str, *, display_name: str = "", principal_id: str | None = None) -> str | None:
    """The first reason `password` breaks the account's password rules, or None. Applies to every way a password is set: first-run setup,
    change, reset, invitation and an administrator setting one. Rules: the account's minimum length (default 12) and complexity switch, not on
    the offline common-password list or trivially guessable, not made of the person's own name or email, not one of the last passwords of
    `principal_id` (account history rule) and, when the account turned it on, not found in known breaches (k-anonymity lookup)."""
    return next(iter(all_problems(password, username, display_name=display_name, principal_id=principal_id)["problems"]), None)


def all_problems(password: str, username: str, *, display_name: str = "", principal_id: str | None = None, check_breach: bool = True) -> dict[str, Any]:
    """`strength.evaluate` plus the account rules: {score, label, problems, suggestions, min_length, breached}."""
    from app.account import policies  # local: the account policies read the account store, which this module must not need to import

    policy = policies.password_policy()
    report = strength.evaluate(password, username, display_name)
    problems: list[str] = []
    if len(password) > MAX_LENGTH:
        problems.append(f"Password must be at most {MAX_LENGTH} characters")
    if len(password) < policy["min_length"]:
        problems.append(f"Password must be at least {policy['min_length']} characters")
    problems += report["problems"]
    if policy["require_complexity"] and _classes(password) < 3:
        problems.append("Use at least three of: lowercase letters, uppercase letters, numbers and symbols")
    breached: bool | None = None
    if not problems and check_breach and policy["breach_check"]:
        count = strength.breach_count(password)
        breached = None if count is None else count > 0
        if breached:
            problems.append("This password appears in known data breaches. Choose another one")
    if not problems and principal_id and policy["history"] > 0 and any(
            verify_password(password, h) for h in store.recent_hashes(principal_id, policy["history"])):
        problems.append("You cannot reuse a recent password. Choose a new one")
    return {**report, "problems": problems, "min_length": policy["min_length"], "breached": breached}
