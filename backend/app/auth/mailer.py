# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account emails: invitations, password reset links, sign-in notices. They go out through the account mail server (Apprise `mailto(s)` URL, kept
sealed in the control directory by `app.notify.service`), the same mechanism the notification settings use. Without a mail server nothing is sent and
the caller shows the link to the administrator instead."""
import logging
import threading
from typing import Any

from app.auth import branding, config
from app.notify import service
from app.stores import settings as settings_store

log = logging.getLogger("uvicorn.error")


def configured() -> bool:
    return bool(service.mail_server_status()["configured"])


def send(address: str, subject: str, body: str) -> tuple[bool, str | None]:
    """Send one plain-text message. (ok, error text safe to show to an administrator)."""
    if not configured():
        return False, "No email server is set up"
    try:
        return service.send_email(address, subject, body, "info")
    except Exception as e:  # noqa: BLE001 - the mail library raises many kinds; a failed email must never fail the request that caused it
        log.warning("account email to %s failed: %s", address, e)
        return False, str(e)[:200] or "The email could not be sent"


def send_later(address: str, subject: str, body: str) -> None:
    """Fire and forget on a thread, so the response time of the request does not depend on whether the account exists or how slow the mail server is."""
    threading.Thread(target=send, args=(address, subject, body), name="account-mail", daemon=True).start()


def link(path: str) -> str:
    return f"{config.frontend_url()}{path}"


def invite_message(inviter: str, url: str, expires: str, note: str) -> tuple[str, str]:
    name = branding.product_name()
    lines = [f"{inviter} invited you to {name}.", "", f"Accept the invitation: {url}", "", f"The link works once and expires on {expires}."]
    if note:
        lines += ["", f"Message from {inviter}:", note]
    return f"You are invited to {name}", "\n".join(lines)


def access_declined_message(message: str) -> tuple[str, str]:
    name = branding.product_name()
    return f"Your request for access to {name}", "\n".join([f"Thank you for asking for access to {name}. We are not able to give you access right now.", "", message.strip()])


def reset_message(url: str, minutes: int) -> tuple[str, str]:
    name = branding.product_name()
    return f"Reset your {name} password", "\n".join([f"Someone asked to reset the password of your {name} account.", "", f"Choose a new password: {url}", "",
                                                       f"The link works once and expires in {minutes} minutes. If you did not ask for it, ignore this email; your password has not changed."])


def new_signin_message(label: str, when: str) -> tuple[str, str]:
    name = branding.product_name()
    return f"New sign-in to {name}", "\n".join([f"Your {name} account was signed in to from {label} at {when}.", "",
                                                 "If this was you, nothing else is needed. If it was not, change your password and sign out other sessions under your profile."])


def password_changed_message(when: str) -> tuple[str, str]:
    name = branding.product_name()
    return f"Your {name} password changed", f"The password of your {name} account was changed at {when}. If this was not you, contact your administrator at once."


def audience(p: dict[str, Any]) -> str | None:
    """The address to write to for a person: their username when it is an email address (the `name@localhost` placeholder of a new install is not one)."""
    return p["username"] if "@" in p["username"] and not settings_store.is_placeholder(p["username"]) else None


def email_change_message(url: str, minutes: int) -> tuple[str, str]:
    name = branding.product_name()
    return f"Confirm your new {name} email", "\n".join([f"Someone asked to use this address to sign in to a {name} account.", "", f"Confirm the change: {url}", "",
                                                         f"Open the link while you are signed in to that account. It works once and expires in {minutes} minutes. If you did not ask for it, ignore this email; nothing has changed."])


def email_changed_notice(new_address: str, when: str) -> tuple[str, str]:
    name = branding.product_name()
    return f"Your {name} sign-in email changed", f"The sign-in email of your {name} account was changed to {new_address} at {when}. If this was not you, contact your administrator at once."
