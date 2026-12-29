# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Second sign-in factors: authenticator-app codes (TOTP, pyotp), single-use recovery codes and passkeys (WebAuthn).

A password sign-in for a user who has a factor does not create a session: it returns a short-lived signed `mfa_token`, and the
session is only issued once /api/auth/login/mfa or /api/auth/login/passkey proves the second factor. SSO sign-ins rely on the
identity provider's own second factor and skip this step.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlparse

import pyotp
import qrcode
import qrcode.image.svg
from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadSignature, URLSafeTimedSerializer
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json, verify_authentication_response,
                      verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement

from app.auth import config, store

ISSUER = "Lakehouse Studio"
MFA_TOKEN_SECONDS = 300
CHALLENGE_SECONDS = 300
RECOVERY_CODE_COUNT = 10
TOTP_INTERVAL = 30
MAX_PASSKEYS = 10


class MfaError(Exception):
    """A problem whose message is safe to show the user."""


def _serializer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt=salt)


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"lakehouse-totp|" + config.secret().encode()).digest()))


# ---------------------------------------------------------------- the step between password and session

def issue_mfa_token(principal_id: str) -> str:
    return _serializer("lakehouse-mfa").dumps({"pid": principal_id})


def read_mfa_token(token: str) -> str:
    try:
        return _serializer("lakehouse-mfa").loads(token, max_age=MFA_TOKEN_SECONDS)["pid"]
    except (BadSignature, KeyError, TypeError):
        raise MfaError("This sign-in step expired. Enter your password again.") from None


def methods_for(principal_id: str) -> list[str]:
    totp = store.get_totp(principal_id)
    out = []
    if totp and totp["confirmed"]:
        out.append("totp")
    if store.list_passkeys(principal_id):
        out.append("passkey")
    if out and store.recovery_remaining(principal_id):
        out.append("recovery")
    return out


# ---------------------------------------------------------------- authenticator app (TOTP)

def start_totp(principal_id: str, username: str) -> dict[str, str]:
    existing = store.get_totp(principal_id)
    if existing and existing["confirmed"]:
        raise MfaError("An authenticator app is already set up. Remove it first to set up a new one.")
    secret = pyotp.random_base32()
    store.put_totp(principal_id, _fernet().encrypt(secret.encode()).decode())
    uri = pyotp.TOTP(secret, interval=TOTP_INTERVAL).provisioning_uri(name=username, issuer_name=ISSUER)
    image = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return {"secret": secret, "uri": uri, "qr_svg": image.to_string(encoding="unicode")}


def _secret_of(row: dict[str, Any]) -> str:
    try:
        return _fernet().decrypt(row["secret"].encode()).decode()
    except InvalidToken:
        raise MfaError("The stored authenticator secret cannot be read. Ask an administrator to reset your two-factor settings.") from None


def _matching_step(secret: str, code: str, after: int) -> int | None:
    """The time step (with one step of clock drift either way) `code` is valid for, newer than `after`; None if it matches none."""
    if not (code.isdigit() and len(code) == 6):
        return None
    totp, now_step = pyotp.TOTP(secret, interval=TOTP_INTERVAL), int(time.time()) // TOTP_INTERVAL
    found = None
    for step in (now_step - 1, now_step, now_step + 1):  # check all three so the time taken does not reveal which matched
        if hmac.compare_digest(totp.at(step * TOTP_INTERVAL), code) and step > after:
            found = step
    return found


def confirm_totp(principal_id: str, code: str) -> None:
    row = store.get_totp(principal_id)
    if not row or row["confirmed"]:
        raise MfaError("Start the authenticator setup first.")
    step = _matching_step(_secret_of(row), code.strip().replace(" ", ""), 0)
    if step is None:
        raise MfaError("That code is not right. Check the app and the clock on your device, then try again.")
    store.confirm_totp(principal_id, step)


def verify_totp(principal_id: str, code: str) -> bool:
    row = store.get_totp(principal_id)
    if not row or not row["confirmed"]:
        return False
    step = _matching_step(_secret_of(row), code.strip().replace(" ", ""), row["last_step"])
    return step is not None and store.advance_totp_step(principal_id, step)


# ---------------------------------------------------------------- recovery codes

def _code_hash(code: str) -> str:
    normal = code.strip().lower().replace("-", "").replace(" ", "")
    return hmac.new(config.secret().encode(), b"recovery|" + normal.encode(), hashlib.sha256).hexdigest()


def new_recovery_codes(principal_id: str) -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes: list[str] = []
    while len(codes) < RECOVERY_CODE_COUNT:
        code = "".join(secrets.choice(alphabet) for _ in range(10))
        if not code.isdigit():  # a code of digits only would be read as an authenticator code at sign-in
            codes.append(code)
    store.replace_recovery_codes(principal_id, [_code_hash(c) for c in codes])
    return [f"{c[:5]}-{c[5:]}" for c in codes]


def verify_recovery_code(principal_id: str, code: str) -> bool:
    return len(code.strip()) <= 20 and store.use_recovery_code(principal_id, _code_hash(code))


def verify_code(principal_id: str, code: str) -> str | None:
    """'totp' or 'recovery' when `code` is a valid authenticator code or an unused recovery code, else None."""
    compact = code.strip().replace(" ", "")
    if compact.isdigit() and verify_totp(principal_id, compact):
        return "totp"
    if not compact.isdigit() and verify_recovery_code(principal_id, compact):
        return "recovery"
    return None


# ---------------------------------------------------------------- passkeys (WebAuthn)

def relying_party(origin: str) -> tuple[str, str]:
    """(rp_id, origin): passkeys belong to the host the browser is on, so both come from the validated Origin header."""
    host = urlparse(origin).hostname
    if not host:
        raise MfaError("Passkeys need to be used from the Lakehouse Studio web page")
    return host, origin.rstrip("/")


def _challenge_token(challenge: bytes, purpose: str, principal_id: str) -> str:
    return _serializer("lakehouse-webauthn").dumps({"c": bytes_to_base64url(challenge), "p": purpose, "pid": principal_id})


def _read_challenge(token: str, purpose: str, principal_id: str) -> bytes:
    try:
        data = _serializer("lakehouse-webauthn").loads(token, max_age=CHALLENGE_SECONDS)
        if data["p"] != purpose or data["pid"] != principal_id:
            raise KeyError
        return base64url_to_bytes(data["c"])
    except (BadSignature, KeyError, TypeError, ValueError):
        raise MfaError("The passkey request expired. Try again.") from None


def passkey_registration_options(principal_id: str, username: str, display_name: str, origin: str) -> dict[str, Any]:
    rp_id, _ = relying_party(origin)
    existing = store.list_passkeys(principal_id)
    if len(existing) >= MAX_PASSKEYS:
        raise MfaError(f"You can register at most {MAX_PASSKEYS} passkeys")
    options = generate_registration_options(
        rp_id=rp_id, rp_name=ISSUER, user_id=principal_id.encode(), user_name=username, user_display_name=display_name or username,
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.PREFERRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["credential_id"])) for p in existing])
    return {"options": json.loads(options_to_json(options)), "token": _challenge_token(options.challenge, "register", principal_id)}


def register_passkey(principal_id: str, token: str, credential: dict[str, Any], name: str, origin: str) -> dict[str, Any]:
    rp_id, expected_origin = relying_party(origin)
    challenge = _read_challenge(token, "register", principal_id)
    try:
        verified = verify_registration_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=expected_origin)
    except (InvalidRegistrationResponse, ValueError, KeyError, TypeError) as e:
        raise MfaError(f"The passkey could not be verified: {e}") from None
    credential_id = bytes_to_base64url(verified.credential_id)
    if any(p["credential_id"] == credential_id for p in store.list_passkeys(principal_id)):
        raise MfaError("This passkey is already registered")
    try:
        return store.add_passkey(principal_id, credential_id, bytes_to_base64url(verified.credential_public_key), verified.sign_count,
                                 (name.strip() or "Passkey")[:60])
    except Exception as e:  # noqa: BLE001 - the unique index on credential_id: the authenticator belongs to another account
        raise MfaError("This passkey is already registered to an account") from e


def passkey_login_options(principal_id: str, origin: str) -> dict[str, Any]:
    rp_id, _ = relying_party(origin)
    keys = store.list_passkeys(principal_id)
    if not keys:
        raise MfaError("No passkey is registered for this account")
    options = generate_authentication_options(rp_id=rp_id, allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k["credential_id"])) for k in keys])
    return {"options": json.loads(options_to_json(options)), "token": _challenge_token(options.challenge, "login", principal_id)}


def verify_passkey_login(principal_id: str, token: str, credential: dict[str, Any], origin: str) -> None:
    rp_id, expected_origin = relying_party(origin)
    challenge = _read_challenge(token, "login", principal_id)
    key = next((k for k in store.list_passkeys(principal_id) if k["credential_id"] == credential.get("id")), None)
    if key is None:
        raise MfaError("This passkey is not registered for your account")
    try:
        verified = verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=expected_origin,
                                                  credential_public_key=base64url_to_bytes(key["public_key"]), credential_current_sign_count=key["sign_count"])
    except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError) as e:
        raise MfaError(f"The passkey could not be verified: {e}") from None
    if not _spend_challenge(token):  # the signed challenge is stateless: a captured (challenge, assertion) pair must not sign in twice, whatever the authenticator's counter says
        raise MfaError("The passkey request expired. Try again.")
    store.touch_passkey(key["id"], verified.new_sign_count)


# ---------------------------------------------------------------- passkey as the only step (no typed username, conditional UI)

_used_challenges: dict[str, float] = {}


def _spend_challenge(token: str) -> bool:
    """A sign-in challenge works once: the signed token is stateless, so a captured (token, assertion) pair is remembered here until it would expire anyway."""
    now = time.monotonic()
    for k in [k for k, t in _used_challenges.items() if now - t > CHALLENGE_SECONDS]:
        del _used_challenges[k]
    key = hashlib.sha256(token.encode()).hexdigest()
    if key in _used_challenges:
        return False
    _used_challenges[key] = now
    return True


def passkey_signin_options(origin: str) -> dict[str, Any]:
    """Options for a discoverable-credential assertion: the browser lists the passkeys it holds for this site (autofill) or shows its own chooser. User verification is required: a passkey that replaces the password has to prove the person, not just the device."""
    rp_id, _ = relying_party(origin)
    options = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    return {"options": json.loads(options_to_json(options)), "token": _challenge_token(options.challenge, "signin", "-")}


def verify_passkey_signin(token: str, credential: dict[str, Any], origin: str) -> str:
    """The id of the person whose passkey signed the challenge. Raises MfaError for anything wrong, with one message that names no account."""
    rp_id, expected_origin = relying_party(origin)
    challenge = _read_challenge(token, "signin", "-")
    key = store.find_passkey(str(credential.get("id", "")))
    handle = ((credential.get("response") or {}).get("userHandle")) if isinstance(credential.get("response"), dict) else None
    if key is None or not _spend_challenge(token) or (handle and handle != bytes_to_base64url(key["principal_id"].encode())):
        raise MfaError("This passkey is not recognised")
    try:
        verified = verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=expected_origin,
                                                  credential_public_key=base64url_to_bytes(key["public_key"]), credential_current_sign_count=key["sign_count"],
                                                  require_user_verification=True)
    except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError):
        raise MfaError("This passkey is not recognised") from None
    store.touch_passkey(key["id"], verified.new_sign_count)
    return key["principal_id"]
