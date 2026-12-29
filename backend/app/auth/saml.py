# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SAML 2.0 single sign-on (service provider side) next to OIDC.

Several identity provider connections can be configured (Okta, Microsoft Entra ID, Google Workspace, OneLogin, Ping, ADFS, Keycloak, any
other SAML 2.0 IdP). pysaml2 does the protocol work (message building, XML signature verification through the xmlsec1 program); every
response is additionally checked here for the things that must never be left to defaults: one assertion only, unique element ids, signature
present, issuer, destination, audience, validity window, subject confirmation recipient and InResponseTo, one-time use.

Supported: SP-initiated login (HTTP-Redirect or HTTP-POST to the IdP, optionally signed), IdP-initiated login (per-connection opt-in),
HTTP-POST for the response, Single Logout (Redirect and POST, SP- and IdP-initiated, best effort). Not supported: artifact binding, SOAP,
encrypted assertions, SCIM provisioning. See backend/app/auth/README.md.
"""
import atexit
import base64
import binascii
import datetime as dt
import hashlib
import html
import ipaddress
import os
import secrets
import shutil
import socket
import tempfile
import threading
import time
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from saml2 import BINDING_HTTP_POST, BINDING_HTTP_REDIRECT, saml as saml_types, samlp, time_util, xmldsig
from saml2.client import Saml2Client
from saml2.config import Config as Saml2Config
from saml2.s_utils import instant, sid, success_status_factory

from app.auth import saml_store
from app.auth.oidc import SsoError, safe_next

SKEW_SECONDS = 60
MAX_RESPONSE_BYTES = 512 * 1024
MAX_METADATA_BYTES = 1024 * 1024
LOGOUT_REQUEST_SECONDS = 300

NS = {"md": "urn:oasis:names:tc:SAML:2.0:metadata", "ds": "http://www.w3.org/2000/09/xmldsig#", "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
      "samlp": "urn:oasis:names:tc:SAML:2.0:protocol"}
NAMEID_FORMATS = {
    "emailAddress": "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress",
    "persistent": "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent",
    "unspecified": "urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified",
    "transient": "urn:oasis:names:tc:SAML:2.0:nameid-format:transient",
}
PROVIDERS = ("okta", "entra", "google", "onelogin", "ping", "adfs", "keycloak", "generic")
BINDINGS = {"redirect": BINDING_HTTP_REDIRECT, "post": BINDING_HTTP_POST}

EMAIL_ATTRS = ("email", "mail", "emailaddress", "e-mail", "urn:oid:0.9.2342.19200300.100.1.3",
               "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress", "http://schemas.xmlsoap.org/claims/emailaddress")
NAME_ATTRS = ("displayname", "name", "cn", "urn:oid:2.16.840.1.113730.3.1.241", "urn:oid:2.5.4.3",
              "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name", "http://schemas.microsoft.com/identity/claims/displayname")
FIRST_ATTRS = ("firstname", "givenname", "urn:oid:2.5.4.42", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname")
LAST_ATTRS = ("lastname", "surname", "sn", "urn:oid:2.5.4.4", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname")
GROUP_ATTRS = ("groups", "group", "memberof", "member_of", "roles", "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups",
               "http://schemas.xmlsoap.org/claims/Group", "http://schemas.microsoft.com/ws/2008/06/identity/claims/role", "urn:oid:1.3.6.1.4.1.5923.1.5.1.1")

DEFAULTS: dict[str, Any] = {
    "name": "", "provider": "generic", "enabled": False,
    "idp_entity_id": "", "sso_url": "", "sso_binding": "redirect", "slo_url": "", "slo_binding": "redirect", "certs": [], "metadata_url": "",
    "sp_entity_id": "", "name_id_format": "emailAddress", "sign_requests": False, "idp_initiated": False, "allow_unsigned": False,
    "email_attr": "", "name_attr": "", "groups_attr": "",
    "default_role": "Viewer", "role_mapping": {}, "group_mapping": {}, "allowed_domains": [], "auto_create": True, "link_existing": True,
}


# ---------------------------------------------------------------- environment and URLs

def xmlsec_binary() -> str | None:
    """pysaml2 verifies XML signatures with the xmlsec1 program. Also looks where Homebrew and distro packages put it, since a service
    manager often starts with a short PATH."""
    found = shutil.which("xmlsec1")
    if found:
        return found
    return next((p for p in ("/opt/homebrew/bin/xmlsec1", "/usr/local/bin/xmlsec1", "/usr/bin/xmlsec1") if os.access(p, os.X_OK)), None)


def _need_xmlsec() -> str:
    path = xmlsec_binary()
    if not path:
        raise SsoError("SAML sign-in needs the xmlsec1 program on the server (macOS: brew install xmlsec1, Debian or Ubuntu: apt install xmlsec1)")
    return path


def entity_id(conn: dict[str, Any], base: str) -> str:
    return conn["sp_entity_id"] or f"{base}/api/auth/saml/{conn['id']}/metadata"


def acs_url(conn: dict[str, Any], base: str) -> str:
    return f"{base}/api/auth/saml/{conn['id']}/acs"


def slo_url(conn: dict[str, Any], base: str) -> str:
    return f"{base}/api/auth/saml/{conn['id']}/slo"


def metadata_url(conn: dict[str, Any], base: str) -> str:
    return f"{base}/api/auth/saml/{conn['id']}/metadata"


# ---------------------------------------------------------------- XML parsing (no DTDs, no entities, no network)

def parse_xml(data: bytes) -> etree._Element:
    """Parse untrusted XML. Documents with a DOCTYPE are refused outright, which closes entity expansion and external entity attacks
    before the parser is involved; the parser is configured not to resolve entities, load DTDs or touch the network anyway."""
    head = data.lstrip()[:4096].lower()
    if b"<!doctype" in data.lower() or b"<!entity" in data.lower() or b"<?xml-stylesheet" in head:
        raise SsoError("The XML contains a DOCTYPE or entity declaration, which is not allowed")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, dtd_validation=False, huge_tree=False, remove_comments=True,
                             remove_pis=True)
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        raise SsoError("The XML could not be read") from None


def _q(prefix: str, local: str) -> str:
    return f"{{{NS[prefix]}}}{local}"


def _ids_unique(root: etree._Element) -> bool:
    seen: set[str] = set()
    for el in root.iter():
        v = el.get("ID")
        if v is not None:
            if v in seen:
                return False
            seen.add(v)
    return True


# ---------------------------------------------------------------- certificates and metadata

def normalize_cert(text: str) -> str:
    """PEM or bare base64 certificate text in, canonical PEM out."""
    body = "".join(ln.strip() for ln in text.strip().splitlines() if ln.strip() and not ln.startswith("-----"))
    try:
        cert = x509.load_der_x509_certificate(base64.b64decode(body, validate=True))
    except (binascii.Error, ValueError):
        raise SsoError("The certificate is not a valid X.509 certificate (paste the base64 or PEM text)") from None
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def cert_info(pem: str) -> dict[str, Any]:
    cert = x509.load_pem_x509_certificate(pem.encode())
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return {"pem": pem, "subject": cn[0].value if cn else cert.subject.rfc4514_string(), "not_after": cert.not_valid_after_utc.isoformat(timespec="seconds"),
            "expired": cert.not_valid_after_utc < dt.datetime.now(dt.timezone.utc),
            "fingerprint": ":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256()))}


def parse_idp_metadata(data: bytes) -> dict[str, Any]:
    """The connection fields found in an IdP's SAML metadata: entity id, SSO and SLO endpoints, signing certificates."""
    if len(data) > MAX_METADATA_BYTES:
        raise SsoError("The metadata document is too large")
    root = parse_xml(data)
    entities = [root] if root.tag == _q("md", "EntityDescriptor") else root.findall(_q("md", "EntityDescriptor")) if root.tag == _q("md", "EntitiesDescriptor") else []
    entities = [e for e in entities if e.find(_q("md", "IDPSSODescriptor")) is not None]
    if not entities:
        raise SsoError("This is not SAML identity provider metadata (no IDPSSODescriptor found)")
    if len(entities) > 1:
        raise SsoError(f"The metadata describes {len(entities)} identity providers. Paste the metadata of the one you want to use")
    entity = entities[0]
    until = entity.get("validUntil") or root.get("validUntil")
    if until and _parse_time(until) < time.time():
        raise SsoError("The metadata has expired (validUntil is in the past). Download a fresh copy from the provider")
    idp = entity.find(_q("md", "IDPSSODescriptor"))
    assert idp is not None

    def endpoints(tag: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for el in idp.findall(_q("md", tag)):
            for key, binding in BINDINGS.items():
                if el.get("Binding") == binding and el.get("Location") and key not in out:
                    out[key] = el.get("Location", "").strip()
        return out

    sso, slo = endpoints("SingleSignOnService"), endpoints("SingleLogoutService")
    if not sso:
        raise SsoError("The metadata has no HTTP-Redirect or HTTP-POST single sign-on endpoint")
    certs: list[str] = []
    for kd in idp.findall(_q("md", "KeyDescriptor")):
        if kd.get("use") in (None, "signing"):
            for c in kd.iter(_q("ds", "X509Certificate")):
                pem = normalize_cert(c.text or "")
                if pem not in certs:
                    certs.append(pem)
    if not certs:
        raise SsoError("The metadata has no signing certificate")
    sso_binding = "redirect" if "redirect" in sso else "post"
    slo_binding = "redirect" if "redirect" in slo else "post"
    return {"idp_entity_id": entity.get("entityID", "").strip(), "sso_url": sso[sso_binding], "sso_binding": sso_binding,
            "slo_url": slo.get(slo_binding, ""), "slo_binding": slo_binding, "certs": certs}


def _parse_time(value: str) -> float:
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise SsoError("The message contains a timestamp that cannot be read") from None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)).timestamp()


def _esc(v: str) -> str:
    return html.escape(v, quote=True)


def _cert_b64(pem: str) -> str:
    return "".join(ln for ln in pem.splitlines() if not ln.startswith("-----"))


def idp_metadata_xml(conn: dict[str, Any]) -> str:
    """Metadata for pysaml2 built from the connection's own fields, so pasted metadata and manual entry trust exactly the same things."""
    keys = "".join(f'<md:KeyDescriptor use="signing"><ds:KeyInfo><ds:X509Data><ds:X509Certificate>{_cert_b64(c)}</ds:X509Certificate></ds:X509Data>'
                   f"</ds:KeyInfo></md:KeyDescriptor>" for c in conn["certs"])
    slo = f'<md:SingleLogoutService Binding="{BINDINGS[conn["slo_binding"]]}" Location="{_esc(conn["slo_url"])}"/>' if conn["slo_url"] else ""
    return (f'<md:EntityDescriptor xmlns:md="{NS["md"]}" xmlns:ds="{NS["ds"]}" entityID="{_esc(conn["idp_entity_id"])}"><md:IDPSSODescriptor '
            f'WantAuthnRequestsSigned="false" protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">{keys}{slo}'
            f'<md:SingleSignOnService Binding="{BINDINGS[conn["sso_binding"]]}" Location="{_esc(conn["sso_url"])}"/></md:IDPSSODescriptor></md:EntityDescriptor>')


# ---------------------------------------------------------------- fetching metadata (SSRF guard)

def allow_private_hosts() -> bool:
    return os.environ.get("LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS") == "1"


def _resolve_public(host: str, port: int) -> str:
    """The IP to connect to for `host`: the first answer that is acceptable. Never acceptable: link-local (cloud metadata services),
    unspecified, multicast, reserved. Loopback, private and shared ranges only with LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS=1. The caller connects to
    exactly this address, so a name that also resolves to something forbidden cannot redirect the request there."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise SsoError(f"The host {host} could not be resolved") from None
    refusal = "The metadata URL points at an address that is not allowed"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            refusal = "The metadata URL points at an address that is not allowed (link-local, multicast or reserved)"
        elif not ip.is_global and not allow_private_hosts():
            refusal = ("The metadata URL points at a private or loopback address. Paste the metadata XML instead, or set "
                       "LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS=1 on the server to allow fetching from the internal network")
        else:
            return str(ip)
    raise SsoError(refusal)


def fetch_metadata(url: str) -> bytes:
    """Download IdP metadata. https only (plain http only together with LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS=1), the address is resolved and
    checked once and the connection goes to that address (no DNS rebinding), redirects are followed manually and re-checked, size and time bounded."""
    current = url.strip()
    for _ in range(4):
        parts = urlsplit(current)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise SsoError("The metadata URL must be an http(s) address without credentials")
        if parts.scheme == "http" and not allow_private_hosts():
            raise SsoError("The metadata URL must use https")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = _resolve_public(parts.hostname, port)
        target = parts._replace(netloc=f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}").geturl()
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client, client.stream(
                    "GET", target, headers={"Host": parts.netloc.rpartition("@")[2], "Accept": "application/samlmetadata+xml, application/xml, text/xml"},
                    extensions={"sni_hostname": parts.hostname}) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    current = str(httpx.URL(current).join(r.headers["location"]))
                    continue
                if r.status_code != 200:
                    raise SsoError(f"The metadata URL answered HTTP {r.status_code}")
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_METADATA_BYTES:
                        raise SsoError("The metadata document is too large")
                return body
        except httpx.HTTPError as e:
            raise SsoError(f"Could not download the metadata: {e.__class__.__name__}") from None
    raise SsoError("The metadata URL redirected too many times")


# ---------------------------------------------------------------- the service provider key pair

_creds_lock = threading.Lock()
_files: dict[str, Any] = {"dir": None, "fingerprint": None, "key": None, "cert": None}


def sp_credentials() -> dict[str, str]:
    """Signing key pair of this Lakehouse Studio (shared by every connection). Created on first use, sealed at rest."""
    with _creds_lock:
        creds = saml_store.get_sp_credentials()
        if creds is None:
            creds = _generate_sp_credentials()
            saml_store.put_sp_credentials(creds)
        return creds


def _generate_sp_credentials() -> dict[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Lakehouse Studio SAML"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Lakehouse Studio")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=3650)).sign(key, hashes.SHA256()))
    return {"key": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
            "cert": cert.public_bytes(serialization.Encoding.PEM).decode()}


def rotate_sp_credentials() -> dict[str, str]:
    with _creds_lock:
        creds = _generate_sp_credentials()
        saml_store.put_sp_credentials(creds)
        return creds


def _cleanup_files() -> None:
    if _files["dir"]:
        shutil.rmtree(_files["dir"], ignore_errors=True)


atexit.register(_cleanup_files)


def _sp_files() -> tuple[str, str]:
    """pysaml2 and xmlsec1 read the key from disk. The decrypted key lives in a private temporary directory (0700, file 0600) for the life of
    the process and is removed at exit."""
    creds = sp_credentials()
    fingerprint = hashlib.sha256((creds["key"] + creds["cert"]).encode()).hexdigest()
    with _creds_lock:
        if _files["fingerprint"] != fingerprint:
            if _files["dir"] is None:
                _files["dir"] = tempfile.mkdtemp(prefix="lakehouse-saml-")
            d = Path(_files["dir"])
            for name, content in (("sp.key", creds["key"]), ("sp.crt", creds["cert"])):
                fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(content)
            _files.update(fingerprint=fingerprint, key=str(d / "sp.key"), cert=str(d / "sp.crt"))
        return _files["key"], _files["cert"]


def sp_metadata_xml(conn: dict[str, Any], base: str) -> str:
    cert = _cert_b64(sp_credentials()["cert"])
    fmt = NAMEID_FORMATS[conn["name_id_format"]]
    slo = slo_url(conn, base)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<md:EntityDescriptor xmlns:md="{NS["md"]}" xmlns:ds="{NS["ds"]}" entityID="{_esc(entity_id(conn, base))}">'
            f'<md:SPSSODescriptor AuthnRequestsSigned="{str(bool(conn["sign_requests"])).lower()}" WantAssertionsSigned="{str(not conn["allow_unsigned"]).lower()}" '
            f'protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
            f'<md:KeyDescriptor use="signing"><ds:KeyInfo><ds:X509Data><ds:X509Certificate>{cert}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>'
            f'<md:SingleLogoutService Binding="{BINDING_HTTP_REDIRECT}" Location="{_esc(slo)}"/>'
            f'<md:SingleLogoutService Binding="{BINDING_HTTP_POST}" Location="{_esc(slo)}"/>'
            f"<md:NameIDFormat>{fmt}</md:NameIDFormat>"
            f'<md:AssertionConsumerService Binding="{BINDING_HTTP_POST}" Location="{_esc(acs_url(conn, base))}" index="0" isDefault="true"/>'
            f"</md:SPSSODescriptor></md:EntityDescriptor>")


# ---------------------------------------------------------------- pysaml2 client per connection

def _client(conn: dict[str, Any], base: str) -> Saml2Client:
    key, cert = _sp_files()
    signed = bool(conn["sign_requests"])
    cfg = Saml2Config()
    cfg.load({
        "entityid": entity_id(conn, base), "xmlsec_binary": _need_xmlsec(), "key_file": key, "cert_file": cert,
        "metadata": {"inline": [idp_metadata_xml(conn)]}, "accepted_time_diff": SKEW_SECONDS, "allow_unknown_attributes": True,
        "only_use_keys_in_metadata": True,
        "service": {"sp": {
            "endpoints": {"assertion_consumer_service": [(acs_url(conn, base), BINDING_HTTP_POST)],
                          "single_logout_service": [(slo_url(conn, base), BINDING_HTTP_REDIRECT), (slo_url(conn, base), BINDING_HTTP_POST)]},
            "authn_requests_signed": signed, "logout_requests_signed": signed, "logout_responses_signed": signed,
            "want_assertions_signed": False, "want_response_signed": False, "want_assertions_or_response_signed": not conn["allow_unsigned"],
            "allow_unsolicited": bool(conn["idp_initiated"]), "name_id_format": [NAMEID_FORMATS[conn["name_id_format"]]],
        }},
    })
    return Saml2Client(config=cfg)


def post_form(url: str, fields: dict[str, str]) -> str:
    """An auto-submitting HTML form for the HTTP-POST binding (values escaped; the noscript button is the fallback)."""
    inputs = "".join(f'<input type="hidden" name="{_esc(k)}" value="{_esc(v)}"/>' for k, v in fields.items())
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>Redirecting to your identity provider</title></head>'
            '<body onload="document.forms[0].submit()"><noscript><p>JavaScript is off. Press the button to continue to your identity provider.</p></noscript>'
            f'<form method="post" action="{_esc(url)}">{inputs}<noscript><button type="submit">Continue</button></noscript></form></body></html>')


# ---------------------------------------------------------------- SP-initiated login

def start_login(conn: dict[str, Any], base: str, next_path: str, secure: bool) -> tuple[dict[str, Any], str | None]:
    """Build the AuthnRequest. Returns ({'location': url} for a redirect or {'html': form} for a POST, binding cookie value or None).
    Over https the request is bound to the browser with a cookie so a response produced for someone else cannot be replayed into this browser."""
    client = _client(conn, base)
    binding = BINDINGS[conn["sso_binding"]]
    nonce = saml_store.new_nonce() if secure else None
    sign = bool(conn["sign_requests"])
    request_id, request = client.create_authn_request(destination=conn["sso_url"], binding=BINDING_HTTP_POST, nameid_format=NAMEID_FORMATS[conn["name_id_format"]],
                                                      sign=sign and binding == BINDING_HTTP_POST, sign_alg=xmldsig.SIG_RSA_SHA256, digest_alg=xmldsig.DIGEST_SHA256)
    saml_store.add_request(request_id, conn["id"], next_path, nonce)
    if binding == BINDING_HTTP_POST:
        return {"html": post_form(conn["sso_url"], {"SAMLRequest": base64.b64encode(str(request).encode()).decode()})}, nonce
    info = client.apply_binding(BINDING_HTTP_REDIRECT, str(request), conn["sso_url"], "", sign=sign, sigalg=xmldsig.SIG_RSA_SHA256)
    return {"location": dict(info["headers"])["Location"]}, nonce


# ---------------------------------------------------------------- the assertion consumer service

class Identity:
    """What a verified assertion says about the person."""

    def __init__(self, subject: str, name_id: str, name_id_format: str | None, session_index: str | None, email: str, name: str, groups: set[str],
                 next_path: str, assertion_id: str) -> None:
        self.subject, self.name_id, self.name_id_format, self.session_index = subject, name_id, name_id_format, session_index
        self.email, self.name, self.groups, self.next_path, self.assertion_id = email, name, groups, next_path, assertion_id


def _decode_post(value: str) -> bytes:
    if not value or len(value) > MAX_RESPONSE_BYTES * 4 // 3 + 16:
        raise SsoError("The sign-in response is missing or too large")
    try:
        return base64.b64decode(value, validate=False)
    except (binascii.Error, ValueError):
        raise SsoError("The sign-in response is not valid base64") from None


def _attr_values(assertion: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for statement in assertion.attribute_statement or []:
        for attr in statement.attribute or []:
            values = [v.text.strip() for v in attr.attribute_value or [] if v.text and v.text.strip()]
            for label in (attr.name, attr.friendly_name):
                if label:
                    out.setdefault(label.lower(), []).extend(values)
    return out


def _pick(attrs: dict[str, list[str]], configured: str, defaults: tuple[str, ...]) -> list[str]:
    for name in ([configured] if configured else list(defaults)):
        if attrs.get(name.lower()):
            return attrs[name.lower()]
    return []


def process_response(conn: dict[str, Any], base: str, saml_response: str, relay_state: str | None, cookie_nonce: str | None) -> Identity:
    """Verify a SAMLResponse posted to the ACS and return who signed in. Raises SsoError (message safe to show) for anything wrong."""
    raw = _decode_post(saml_response)
    root = parse_xml(raw)
    if root.tag != _q("samlp", "Response"):
        raise SsoError("The message is not a SAML response")
    if root.find(f".//{_q('saml', 'EncryptedAssertion')}") is not None:
        raise SsoError("Encrypted assertions are not supported. Turn assertion encryption off at the identity provider; the assertion is signed and sent over TLS")
    assertions = root.findall(f".//{_q('saml', 'Assertion')}")
    if len(assertions) != 1 or assertions[0].getparent() is not root:
        raise SsoError("The response must contain exactly one assertion")
    if not _ids_unique(root):
        raise SsoError("The response contains duplicate element ids")
    acs = acs_url(conn, base)
    if root.get("Destination") != acs:
        raise SsoError("The response was addressed to a different URL than this app's assertion consumer service")
    in_response_to = root.get("InResponseTo")
    outstanding: dict[str, str] = {}
    if in_response_to:
        pending = saml_store.take_request(in_response_to, conn["id"])
        if pending is None:
            raise SsoError("The sign-in request is unknown, already used or expired. Start again from the login page")
        if pending["nonce"] and not secrets.compare_digest(pending["nonce"], cookie_nonce or ""):
            raise SsoError("This sign-in was started in a different browser. Start again from the login page")
        next_path = pending["next"]
        outstanding = {in_response_to: next_path}
    elif conn["idp_initiated"]:
        next_path = safe_next(relay_state)
    else:
        raise SsoError("Identity-provider-initiated sign-in is not enabled for this connection. Start from the login page")
    for data in root.iter(_q("saml", "SubjectConfirmationData")):
        if data.get("InResponseTo") != in_response_to:
            raise SsoError("The assertion answers a different request than the response")
    if not conn["allow_unsigned"] and root.find(_q("ds", "Signature")) is None and assertions[0].find(_q("ds", "Signature")) is None:
        raise SsoError("The response is not signed. This connection only accepts a signed response or assertion")
    try:
        resp = _client(conn, base).parse_authn_request_response(saml_response, BINDING_HTTP_POST, outstanding=outstanding)
    except SsoError:
        raise
    except Exception as e:  # noqa: BLE001 - pysaml2 raises many specific errors, mapped to messages the admin can act on
        raise SsoError(_explain(e)) from None
    if resp is None or resp.assertion is None or resp.response is None:
        raise SsoError("The sign-in response failed verification")
    return _identity(conn, base, resp, next_path, assertion_signed=assertions[0].find(_q("ds", "Signature")) is not None,
                     response_signed=root.find(_q("ds", "Signature")) is not None)


_EXPLANATIONS = {
    "ResponseLifetimeExceed": "The assertion has expired",
    "ToEarly": "The assertion is not valid yet. Check that the server clock is correct",
    "MissingKey": "No signing certificate is configured for the issuer of this response",
    "SignatureError": "The signature on the response is not valid",
    "SigverError": "The signature on the response is missing or not valid",
    "UnsolicitedResponse": "The response does not answer a sign-in request from this app",
    "StatusError": "The identity provider reported that sign-in failed",
}


def _explain(e: Exception) -> str:
    """A message for a pysaml2 verification failure that does not leak internals."""
    if "AudienceRestrictions" in str(e):
        return "The assertion was issued for a different audience than this app"
    name = e.__class__.__name__
    return _EXPLANATIONS.get(name) or ("The identity provider reported that sign-in failed" if name.startswith("Status") else f"The sign-in response failed verification ({name})")


def _identity(conn: dict[str, Any], base: str, resp: Any, next_path: str, assertion_signed: bool, response_signed: bool) -> Identity:
    """Checks pysaml2 leaves optional, then maps the assertion to an Identity and records its id so it cannot be used twice."""
    if not conn["allow_unsigned"] and not (assertion_signed or response_signed):
        raise SsoError("The response is not signed")
    a, now = resp.assertion, time.time()
    response_issuer = (resp.response.issuer.text or "").strip() if resp.response.issuer is not None else ""
    if a.issuer is None or (a.issuer.text or "").strip() != conn["idp_entity_id"] or response_issuer not in ("", conn["idp_entity_id"]):
        raise SsoError("The response was issued by a different identity provider than the one configured")
    cond = a.conditions
    if cond is None or not cond.not_on_or_after:
        raise SsoError("The assertion has no validity window (Conditions NotOnOrAfter)")
    if now >= _parse_time(cond.not_on_or_after) + SKEW_SECONDS:
        raise SsoError("The assertion has expired")
    if cond.not_before and now < _parse_time(cond.not_before) - SKEW_SECONDS:
        raise SsoError("The assertion is not valid yet. Check that the server clock is correct")
    audiences = [x.text.strip() for r in cond.audience_restriction or [] for x in r.audience or [] if x.text]
    if entity_id(conn, base) not in audiences:
        raise SsoError("The assertion was issued for a different audience than this app")
    confirmations = [c for c in (a.subject.subject_confirmation if a.subject else []) or [] if c.method == "urn:oasis:names:tc:SAML:2.0:cm:bearer"]
    expiries: list[float] = []
    for c in confirmations:
        d = c.subject_confirmation_data
        if d is not None and d.recipient == acs_url(conn, base) and d.not_on_or_after and now < _parse_time(d.not_on_or_after) + SKEW_SECONDS:
            expiries.append(_parse_time(d.not_on_or_after))
    if not expiries:
        raise SsoError("The assertion has no valid bearer confirmation for this app")
    name_id = a.subject.name_id if a.subject else None
    if name_id is None or not (name_id.text or "").strip():
        raise SsoError("The assertion has no NameID")
    if not a.id:
        raise SsoError("The assertion has no id")
    expires = int(min([_parse_time(cond.not_on_or_after), *expiries])) + SKEW_SECONDS
    if not saml_store.remember_assertion(conn["id"], a.id, expires):
        raise SsoError("This assertion was already used (replay refused)")
    attrs = _attr_values(a)
    nid = name_id.text.strip()
    email = (_pick(attrs, conn["email_attr"], EMAIL_ATTRS) or ([nid] if "@" in nid else [""]))[0].strip().lower()
    name = (_pick(attrs, conn["name_attr"], NAME_ATTRS) or [" ".join([*_pick(attrs, "", FIRST_ATTRS)[:1], *_pick(attrs, "", LAST_ATTRS)[:1]])])[0].strip()
    groups = {g.lower() for g in _pick(attrs, conn["groups_attr"], GROUP_ATTRS)}
    transient = name_id.format == NAMEID_FORMATS["transient"]
    subject = email if transient else nid.lower() if name_id.format == NAMEID_FORMATS["emailAddress"] else nid
    if not subject:
        raise SsoError("The assertion does not identify the user (transient NameID without an email attribute)")
    index = a.authn_statement[0].session_index if a.authn_statement else None
    return Identity(subject, nid, name_id.format, index, email, name, groups, next_path, a.id)


# ---------------------------------------------------------------- Single Logout

def start_logout(conn: dict[str, Any], base: str, session: dict[str, Any]) -> dict[str, Any] | None:
    """The logout message to send to the IdP for a SAML session, as {'method': 'GET', 'url'} or {'method': 'POST', 'url', 'fields'}.
    None when the connection has no logout endpoint. Best effort: the local session is already gone when this is used."""
    if not conn["slo_url"] or not xmlsec_binary():
        return None
    client = _client(conn, base)
    sign = bool(conn["sign_requests"])
    binding = BINDINGS[conn["slo_binding"]]
    name_id = saml_types.NameID(text=session["name_id"], format=session["name_id_format"] or NAMEID_FORMATS["unspecified"])
    _, request = client.create_logout_request(conn["slo_url"], conn["idp_entity_id"], name_id=name_id, reason="urn:oasis:names:tc:SAML:2.0:logout:user",
                                              expire=time_util.in_a_while(seconds=LOGOUT_REQUEST_SECONDS), sign=sign and binding == BINDING_HTTP_POST,
                                              session_indexes=[session["session_index"]] if session["session_index"] else None,
                                              sign_alg=xmldsig.SIG_RSA_SHA256, digest_alg=xmldsig.DIGEST_SHA256)
    return _outbound(client, binding, "SAMLRequest", request, conn["slo_url"], "", sign)


def _outbound(client: Saml2Client, binding: str, field: str, message: Any, url: str, relay_state: str, sign: bool) -> dict[str, Any]:
    if binding == BINDING_HTTP_POST:
        return {"method": "POST", "url": url, "fields": {field: base64.b64encode(str(message).encode()).decode(), **({"RelayState": relay_state} if relay_state else {})}}
    info = client.apply_binding(BINDING_HTTP_REDIRECT, str(message), url, relay_state, response=field == "SAMLResponse", sign=sign, sigalg=xmldsig.SIG_RSA_SHA256)
    return {"method": "GET", "url": dict(info["headers"])["Location"]}


_SIG_ALGS: dict[str, Any] = {
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256": ("rsa", hashes.SHA256), "http://www.w3.org/2001/04/xmldsig-more#rsa-sha384": ("rsa", hashes.SHA384),
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha512": ("rsa", hashes.SHA512), "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha256": ("ec", hashes.SHA256),
    "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha384": ("ec", hashes.SHA384), "http://www.w3.org/2001/04/xmldsig-more#ecdsa-sha512": ("ec", hashes.SHA512),
}


def _verify_redirect_signature(conn: dict[str, Any], raw_query: str) -> None:
    """The HTTP-Redirect binding signs the raw query string (SAMLRequest, RelayState, SigAlg in that order), not the XML."""
    parts = dict(p.partition("=")[::2] for p in raw_query.split("&") if p)
    if not all(k in parts for k in ("SAMLRequest", "SigAlg", "Signature")):
        raise SsoError("The logout request is not signed")
    signed = "&".join(f"{k}={parts[k]}" for k in ("SAMLRequest", "RelayState", "SigAlg") if k in parts).encode()
    alg = _SIG_ALGS.get(unquote(parts["SigAlg"]))
    if alg is None:
        raise SsoError("The logout request uses a signature algorithm that is not accepted")
    try:
        signature = base64.b64decode(unquote(parts["Signature"]))
    except (binascii.Error, ValueError):
        raise SsoError("The logout request signature is malformed") from None
    for pem in conn["certs"]:
        pub = x509.load_pem_x509_certificate(pem.encode()).public_key()
        try:
            if alg[0] == "rsa" and isinstance(pub, rsa.RSAPublicKey):
                pub.verify(signature, signed, padding.PKCS1v15(), alg[1]())
                return
            if alg[0] == "ec" and isinstance(pub, ec.EllipticCurvePublicKey):
                pub.verify(signature, signed, ec.ECDSA(alg[1]()))
                return
        except Exception:  # noqa: BLE001 - InvalidSignature or a key of the wrong type: try the next certificate
            continue
    raise SsoError("The logout request signature is not valid")


def _inflate(value: str) -> bytes:
    try:
        raw = base64.b64decode(value)
        return zlib.decompress(raw, -15, MAX_RESPONSE_BYTES)
    except (binascii.Error, zlib.error, ValueError):
        raise SsoError("The logout request could not be decoded") from None


def handle_idp_logout(conn: dict[str, Any], base: str, binding: str, message: str, relay_state: str, raw_query: str) -> tuple[list[str], dict[str, Any] | None]:
    """An identity provider asks to end a user's sessions. The request must be signed by the IdP. Returns (local session ids to revoke,
    the LogoutResponse to send back as an outbound message or None when the IdP has no logout endpoint)."""
    if binding == BINDING_HTTP_REDIRECT:
        _verify_redirect_signature(conn, raw_query)
        xml = _inflate(message)
        root = parse_xml(xml)
    else:
        xml = _decode_post(message)
        root = parse_xml(xml)
        sig = root.find(_q("ds", "Signature"))
        ref = sig.find(f".//{_q('ds', 'Reference')}") if sig is not None else None
        if sig is None or ref is None or ref.get("URI") != f"#{root.get('ID')}" or not _ids_unique(root):
            raise SsoError("The logout request is not signed")
        try:
            _client(conn, base).parse_logout_request(message, BINDING_HTTP_POST)
        except Exception as e:  # noqa: BLE001
            raise SsoError(f"The logout request failed verification ({e.__class__.__name__})") from None
    if root.tag != _q("samlp", "LogoutRequest") or not _ids_unique(root):
        raise SsoError("The message is not a SAML logout request")
    issuer = root.find(_q("saml", "Issuer"))
    if issuer is None or (issuer.text or "").strip() != conn["idp_entity_id"]:
        raise SsoError("The logout request was issued by a different identity provider")
    if root.get("Destination") != slo_url(conn, base):
        raise SsoError("The logout request was addressed to a different URL")
    if root.get("NotOnOrAfter") and time.time() >= _parse_time(root.get("NotOnOrAfter", "")) + SKEW_SECONDS:
        raise SsoError("The logout request has expired")
    name_id = root.find(_q("saml", "NameID"))
    if name_id is None or not (name_id.text or "").strip():
        raise SsoError("The logout request names no user")
    indexes = [(e.text or "").strip() for e in root.findall(_q("samlp", "SessionIndex"))]
    nid = (name_id.text or "").strip()
    sessions = saml_store.sessions_for(conn["id"], nid, indexes)
    reply = None
    if conn["slo_url"]:
        client = _client(conn, base)
        sign = bool(conn["sign_requests"])
        out_binding = BINDINGS[conn["slo_binding"]]
        response = samlp.LogoutResponse(issuer=saml_types.Issuer(text=entity_id(conn, base)), id=sid(), version="2.0", issue_instant=instant(),
                                        destination=conn["slo_url"], in_response_to=root.get("ID"), status=success_status_factory())
        if sign and out_binding == BINDING_HTTP_POST:
            response = client.sign(response, sign_alg=xmldsig.SIG_RSA_SHA256, digest_alg=xmldsig.DIGEST_SHA256)
        reply = _outbound(client, out_binding, "SAMLResponse", response, conn["slo_url"], relay_state, sign)
    return sessions, reply


# ---------------------------------------------------------------- connection fields

def public_name(conn: dict[str, Any]) -> str:
    return conn["name"] or "Single sign-on"


def domain_of(email: str) -> str:
    return email.strip().lower().rpartition("@")[2]


def connection_for_email(email: str) -> dict[str, Any] | None:
    """Home realm discovery: the enabled connection whose allowed email domains include this address's domain."""
    domain = domain_of(email)
    if not domain or "@" not in email:
        return None
    return next((c for c in saml_store.list_connections() if c["enabled"] and domain in [d.lower() for d in c["allowed_domains"]]), None)

