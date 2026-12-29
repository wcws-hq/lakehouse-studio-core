# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The public side of request access: the timed form token, validation and what one submission does.

A submission that passes the checks always ends in the same answer, whatever it was: a new request, the same email again within 24 hours (or while its request is still
open), an address that already has an account, a throwaway or not-allowed domain, or a honeypot hit. `submit` does the same reads and the same counter write for each of
them (`store.submit`) and the route pads the response to a fixed minimum time (`app.routers.access_requests`), so neither the body, the status nor the timing says whether an
address is already a user. Only a new request has a visible effect, and only on the administrators' side: an audit row and a notification.
"""
import hashlib
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.access_requests import blocklist, store
from app.account import policies
from app.auth import common, config
from app.notify import service as notify
from app.stores import account as account_store
from app.stores import settings as settings_store

MIN_SECONDS = 3
TOKEN_MAX_AGE = 2 * 3600
MAX_BODY_BYTES = 8 * 1024
TEAM_SIZES = ("1-10", "11-50", "51-200", "201-1000", "1000+")
LIMITS = {"name": 100, "company": 120, "role": 80, "intent": 1000}
CLOSED_MESSAGE = "Requests are closed. Contact your administrator."
THANKS = "Thanks. If your request fits, an administrator will email you."
_LINK = re.compile(r"(https?://|www\.)", re.I)
_SALT = "lakehouse-access-request-form"


class Invalid(ValueError):
    """The body is not acceptable; `fields` names what is wrong per field (shown next to the inputs)."""

    def __init__(self, detail: str, fields: dict[str, str] | None = None) -> None:
        super().__init__(detail)
        self.fields = fields or {}


class BadToken(ValueError):
    """The form token is missing, forged, expired, too fresh or used up."""


# ---------------------------------------------------------------- the form token

def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt=_SALT)


def issue_token() -> str:
    """A signed token that carries its own issue time (to the fraction of a second: `itsdangerous` timestamps only whole seconds, which would let a bot through a second early)."""
    return _serializer().dumps({"n": secrets.token_urlsafe(9), "t": time.time()})


def check_token(token: Any) -> str:
    """The token's nonce when it is genuine, older than MIN_SECONDS and younger than 2 hours; raises BadToken otherwise."""
    if not isinstance(token, str) or not token or len(token) > 400:
        raise BadToken("Reload the form and try again.")
    try:
        payload = _serializer().loads(token, max_age=TOKEN_MAX_AGE)
        issued, nonce = float(payload["t"]), str(payload["n"])
    except (BadSignature, KeyError, TypeError, ValueError):
        raise BadToken("Reload the form and try again.") from None
    if time.time() - issued < MIN_SECONDS:
        raise BadToken("That was quick. Please check your details and send again.")
    return nonce


def form() -> dict[str, Any]:
    if not policies.access_requests()["enabled"]:
        return {"open": False, "token": None, "min_seconds": MIN_SECONDS, "message": CLOSED_MESSAGE}
    return {"open": True, "token": issue_token(), "min_seconds": MIN_SECONDS, "message": None}


# ---------------------------------------------------------------- validation

def clean_text(value: Any, limit: int, *, multiline: bool = False) -> str:
    """Trimmed text without control or format characters (newlines kept in a note, as single newlines) and without invisible direction tricks."""
    if not isinstance(value, str):
        return ""
    out = []
    for ch in unicodedata.normalize("NFC", value):
        cat = unicodedata.category(ch)
        if ch in "\r\n\t":
            out.append("\n" if multiline and ch != "\t" else " ")
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            continue
        else:
            out.append(ch)
    text = re.sub(r"[ ]{2,}", " ", "".join(out))
    if multiline:
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[: limit + 1]  # one over the cap, so a too long value is noticed


@dataclass(frozen=True)
class Candidate:
    name: str
    email: str
    company: str
    role: str
    team_size: str
    intent: str


def validate(body: dict[str, Any]) -> Candidate:
    """The cleaned fields, or Invalid with a message per field. The email is normalized by `settings_store.normalize_email`, the rule that governs every sign-in address."""
    errors: dict[str, str] = {}
    name = clean_text(body.get("name"), LIMITS["name"])
    company = clean_text(body.get("company"), LIMITS["company"])
    role = clean_text(body.get("role"), LIMITS["role"])
    intent = clean_text(body.get("intent"), LIMITS["intent"], multiline=True)
    team_size = body.get("team_size") or ""
    for field, value, required in (("name", name, True), ("company", company, True), ("role", role, False), ("intent", intent, False)):
        if required and not value:
            errors[field] = {"name": "Enter your name.", "company": "Enter your company."}[field]
        elif len(value) > LIMITS[field]:
            errors[field] = f"Use at most {LIMITS[field]} characters."
        elif "<" in value or ">" in value:
            errors[field] = "Remove angle brackets."
        elif field != "intent" and _LINK.search(value):
            errors[field] = "Remove the link."
        elif field == "intent" and len(_LINK.findall(value)) > 2:
            errors[field] = "Use at most two links."
    if len(name) == 1:
        errors.setdefault("name", "Enter your full name.")
    if not isinstance(team_size, str) or (team_size and team_size not in TEAM_SIZES):
        errors["team_size"] = "Choose one of the sizes listed."
    email = ""
    raw_email = body.get("email")
    if not isinstance(raw_email, str) or len(raw_email) > 320:
        errors["email"] = "Enter a valid work email."
    else:
        try:
            email = settings_store.normalize_email(clean_text(raw_email, 320))
        except settings_store.Invalid:
            errors["email"] = "Enter a valid work email."
    if body.get("consent") is not True:
        errors["consent"] = "Please agree so we can contact you about your request."
    if errors:
        raise Invalid("Check the highlighted fields.", errors)
    return Candidate(name, email, company, role, team_size, intent)


def email_key(email: str) -> str:
    """What the per-email limiter counts under: a digest, so the address itself never sits in the limiter's memory."""
    return hashlib.sha256(email.encode()).hexdigest()


# ---------------------------------------------------------------- one submission

def domain_refused(email: str, allowed: list[str]) -> bool:
    domain = email.rpartition("@")[2]
    if blocklist.is_blocked(domain):
        return True
    return bool(allowed) and not any(domain == d or domain.endswith("." + d) for d in allowed)


def submit(candidate: Candidate | None, *, honeypot: bool) -> str:
    """Record the submission and return its outcome (internal: the caller answers the same for all of them). Raises store.DailyCapReached.
    A honeypot hit passes `candidate=None`; it still does the same lookups, with a placeholder address."""
    settings = policies.access_requests()
    email = candidate.email if candidate else f"{secrets.token_hex(6)}@honeypot.invalid"
    exists = settings_store.username_in_use(email)  # every branch asks
    refused = domain_refused(email, settings["allowed_domains"]) if candidate else False
    c = candidate or Candidate("", email, "", "", "", "")
    outcome, rid = store.submit(email=c.email, name=c.name, company=c.company, role=c.role, team_size=c.team_size, intent=c.intent, honeypot=honeypot, blocked=refused,
                                user_exists=exists, daily_cap=settings["daily_cap"])
    if rid is not None:
        account_store.audit("public form", "access_request.created", "access_request", rid, {"email": common.mask_email(c.email), "company": c.company})
        notify.emit("access_request.created", {"title": "Access request received", "body": f"{c.name} from {c.company} asked for access.", "url": "/account/access-requests",
                                               "request_id": rid, "name": c.name, "company": c.company})
    return outcome
