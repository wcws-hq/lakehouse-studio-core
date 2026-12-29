# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preset items for security: the settings an industry bundle recommends for passwords, second factors, sessions, tokens and the audit log.

Account policies go through `steps.security.account_patch`, which applies what `PUT /api/account/settings` applies (account admin, validation, idle session no
longer than the maximum session, account audit entry). The token policy and the audit retention use the settings store, as their routes do. The caller audits each
applied item in the workspace audit log, so nothing here writes that log.

A token is a dict of the values that were replaced (`{setting key: previous value}`), empty when the apply changed nothing, so undo of an unchanged item does nothing.
"""
from __future__ import annotations

from typing import Any, Callable

from app.onboarding.model import Ctx, PresetItem, StepError, plural
from app.onboarding.steps.security import account_patch
from app.stores import account as account_store
from app.stores import settings as settings_store


def _whole(low: int, high: int) -> Callable[[Any], int | None]:
    """Parse a bundle number: a whole number clamped into the range the feature accepts, or None when the bundle has no usable number."""

    def parse(value: Any) -> int | None:
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return max(low, min(high, int(value)))

    return parse


def _truth(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _on_off(v: Any) -> str:
    return "On" if v else "Off"


# ------------------------------------------------------------------------------------------------------------------------------------------- account policies


def _account_item(id: str, label: str, why: str, key: str, bundle_key: str, parse: Callable[[Any], Any], show: Callable[[Any], str], external: bool = False) -> PresetItem:
    def current() -> Any:
        return account_store.get_settings()[key]

    def recommend(bundle: dict[str, Any]) -> Any:
        return parse(bundle.get(bundle_key))

    def apply(ctx: Ctx, value: Any) -> dict[str, Any]:
        ctx.require("account.admin")
        clean = parse(value)
        if clean is None:
            raise StepError(422, f"{label} has no valid value to apply")
        return {k: c["from"] for k, c in account_patch(ctx, {key: clean}, None).items()}

    def undo(ctx: Ctx, token: dict[str, Any]) -> None:
        ctx.require("account.admin")
        if token:
            account_patch(ctx, token, None)

    return PresetItem(id, "security", label, why, ("account.admin",), current, recommend, apply, undo, show, external=external)


def _idle_item() -> PresetItem:
    """Idle hours may not exceed the maximum session (days times 24), so a bundle value above the current maximum is clamped to it."""
    parse = _whole(1, 720)

    def current() -> int:
        return account_store.get_settings()["session_idle_hours"]

    def recommend(bundle: dict[str, Any]) -> int | None:
        return parse(bundle.get("session_idle_hours"))

    def apply(ctx: Ctx, value: Any) -> dict[str, Any]:
        ctx.require("account.admin")
        clean = parse(value)
        if clean is None:
            raise StepError(422, "Idle session length has no valid value to apply")
        clean = min(clean, account_store.get_settings()["session_absolute_days"] * 24)
        return {k: c["from"] for k, c in account_patch(ctx, {"session_idle_hours": clean}, None).items()}

    def undo(ctx: Ctx, token: dict[str, Any]) -> None:
        ctx.require("account.admin")
        if token:
            account_patch(ctx, token, None)

    return PresetItem("security.session_idle_hours", "security", "Idle session length", "A forgotten browser should not stay signed in for long.", ("account.admin",),
                      current, recommend, apply, undo, lambda v: plural(v, "hour"))


def _absolute_item() -> PresetItem:
    """The maximum session (1 to 90 days). When it becomes shorter than the idle length, the idle length is lowered to match (the account refuses the other order)."""
    parse = _whole(1, 90)

    def current() -> int:
        return account_store.get_settings()["session_absolute_days"]

    def recommend(bundle: dict[str, Any]) -> int | None:
        return parse(bundle.get("session_absolute_days"))

    def apply(ctx: Ctx, value: Any) -> dict[str, Any]:
        ctx.require("account.admin")
        clean = parse(value)
        if clean is None:
            raise StepError(422, "Maximum session length has no valid value to apply")
        patch: dict[str, Any] = {"session_absolute_days": clean}
        if account_store.get_settings()["session_idle_hours"] > clean * 24:
            patch["session_idle_hours"] = clean * 24
        return {k: c["from"] for k, c in account_patch(ctx, patch, None).items()}

    def undo(ctx: Ctx, token: dict[str, Any]) -> None:
        ctx.require("account.admin")
        if token:
            account_patch(ctx, token, None)

    return PresetItem("security.session_absolute_days", "security", "Longest session", "Whatever a person is doing, a session ends after this many days.",
                      ("account.admin",), current, recommend, apply, undo, lambda v: plural(v, "day"))


# ------------------------------------------------------------------------------------------------------------------------------------------- token policy and audit retention


def _token_item() -> PresetItem:
    parse = _whole(1, 3650)

    def current() -> int:
        return settings_store.token_policy()["max_lifetime_days"]

    def recommend(bundle: dict[str, Any]) -> int | None:
        return parse(bundle.get("token_max_lifetime_days"))

    def apply(ctx: Ctx, value: Any) -> dict[str, Any]:
        ctx.require("account.admin")  # the token policy is account-wide: the route needs the owner or an account admin
        clean = parse(value)
        if clean is None:
            raise StepError(422, "Longest token lifetime has no valid value to apply")
        try:
            _, changes = settings_store.update_token_policy({"max_lifetime_days": clean})
        except settings_store.StoreError as e:
            raise StepError(e.status, str(e)) from e
        return {k: c["from"] for k, c in changes.items()}

    def undo(ctx: Ctx, token: dict[str, Any]) -> None:
        ctx.require("account.admin")
        if token:
            try:
                settings_store.update_token_policy(token)
            except settings_store.StoreError as e:
                raise StepError(e.status, str(e)) from e

    return PresetItem("security.token_max_lifetime", "security", "Longest token lifetime", "Short-lived tokens limit what a leaked token can do.", ("account.admin",),
                      current, recommend, apply, undo, lambda v: plural(v, "day"))


def _audit_item() -> PresetItem:
    parse = _whole(1, 3650)

    def current() -> int:
        return settings_store.get_setting("audit_retention_days")

    def recommend(bundle: dict[str, Any]) -> int | None:
        return parse(bundle.get("audit_retention_days"))

    def apply(ctx: Ctx, value: Any) -> dict[str, Any]:
        ctx.require("admin.manage")
        clean = parse(value)
        if clean is None:
            raise StepError(422, "Audit retention has no valid value to apply")
        try:
            _, changes = settings_store.update_settings({"audit_retention_days": clean})
        except settings_store.StoreError as e:
            raise StepError(e.status, str(e)) from e
        return {k: c["from"] for k, c in changes.items()}

    def undo(ctx: Ctx, token: dict[str, Any]) -> None:
        ctx.require("admin.manage")
        if token:
            try:
                settings_store.update_settings(token)
            except settings_store.StoreError as e:
                raise StepError(e.status, str(e)) from e

    return PresetItem("security.audit_retention", "security", "Audit log retention", "Keep audit rows as long as your rules for records require.", ("admin.manage",),
                      current, recommend, apply, undo, lambda v: plural(v, "day"))


ITEMS: tuple[PresetItem, ...] = (
    _audit_item(),
    _account_item("security.password_min_length", "Shortest password", "Longer passwords are much harder to guess.", "password_min_length", "password_min_length",
                  _whole(8, 64), lambda v: plural(v, "character")),
    _account_item("security.password_complexity", "Require mixed characters in passwords", "Mixed characters make guessing harder.", "password_require_complexity",
                  "password_require_complexity", _truth, lambda v: "Required" if v else "Not required"),
    _account_item("security.password_history", "Passwords remembered", "People cannot reuse their last passwords.", "password_history", "password_history",
                  _whole(0, 24), lambda v: f"Last {plural(v, 'password')}" if v else "Off"),
    _account_item("security.password_breach_check", "Check new passwords against known breaches",
                  "Refuses passwords that appear in public breaches. Sends the first 5 characters of a hash to the Have I Been Pwned service.",
                  "password_breach_check", "password_breach_check", _truth, _on_off, external=True),
    _account_item("security.mfa_required", "Require a second factor", "A stolen password alone no longer opens the platform. Anyone who signs in with a password and has no second factor is asked to set one up first. "
                  "It is applied only when you have one yourself.", "mfa_required", "mfa_required",
                  _truth, lambda v: "Required for everyone with a password" if v else "Not required"),
    _idle_item(),
    _absolute_item(),
    _account_item("security.trusted_device_days", "Trusted device period", "How long a trusted browser may skip the second factor. 0 turns trusting off.",
                  "trusted_device_days", "trusted_device_days", _whole(0, 90), lambda v: plural(v, "day") if v else "Off"),
    _token_item(),
)
