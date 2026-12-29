# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Certificates for the connection endpoint (PgBouncer) of one instance.

Each instance has its own certificate authority (ECDSA P-256, valid 10 years) whose private key lives only in the vault, and a server certificate signed by it
(valid one year, SAN `127.0.0.1`, `localhost`, `::1` and the public host names the administrator configured). The server key is generated together with the
certificate and written 0600 to the instance's work directory, the one file PgBouncer has to read; it is never stored anywhere else, so a lost file simply
means a new certificate. `ensure` is idempotent: it issues a certificate only when none exists, the host names changed or less than `RENEW_BEFORE_DAYS`
remain, which is also how a certificate is renewed before it expires. Clients verify the endpoint with `sslmode=verify-full` and the CA from `ca_pem`.
"""
import hashlib
import ipaddress
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.lakebase import instances, store
from app.lakebase.errors import LakebaseError

CA_VALID_DAYS = 3650
SERVER_VALID_DAYS = 365
RENEW_BEFORE_DAYS = 30
MAX_HOSTNAMES = 10
BACKDATE_MINUTES = 5  # tolerates a client whose clock is a little behind
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")
CA_KEY_SECRET = "tls.ca_key"
CA_CERT_KEY = "tls.ca_cert"
HOSTNAME = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
CA_FILE = "ca.crt"
CERT_FILE = "server.crt"
KEY_FILE = "server.key"


def write_private(path: Path, data: bytes) -> None:
    """Write `data` to `path` atomically (temp file in the same directory, then rename) with owner-only permissions."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def normalize_hostnames(values: list[str]) -> list[str]:
    """Public names or addresses to put in the certificate: lower-cased, de-duplicated, without the loopback names that are always present."""
    out: list[str] = []
    for raw in values:
        text = raw.strip().lower()
        if not text:
            continue
        try:
            text = str(ipaddress.ip_address(text))
        except ValueError:
            if not HOSTNAME.match(text):
                raise LakebaseError(f"'{raw.strip()}' is not a host name or an IP address.", code="invalid_hostname") from None
        if text not in LOOPBACK_NAMES and text not in out:
            out.append(text)
    if len(out) > MAX_HOSTNAMES:
        raise LakebaseError(f"At most {MAX_HOSTNAMES} host names can be listed.", code="too_many_hostnames")
    return out


def _dir(inst: instances.Instance) -> Path:
    return instances.work_dir(inst, "pgbouncer")


def paths(inst: instances.Instance) -> dict[str, Path]:
    """The three files PgBouncer reads (`ca`, `cert`, `key`)."""
    d = _dir(inst)
    return {"ca": d / CA_FILE, "cert": d / CERT_FILE, "key": d / KEY_FILE}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pem_cert(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _new_ca(inst: instances.Instance) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Lakehouse Studio"), x509.NameAttribute(NameOID.COMMON_NAME, f"Managed PostgreSQL CA ({inst.id})")])
    start = _now() - timedelta(minutes=BACKDATE_MINUTES)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(start + timedelta(days=CA_VALID_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return cert, key


def _load_ca(inst: instances.Instance) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None:
    pem = store.kv_get(inst.id, CA_CERT_KEY)
    sealed = store.secret_get(inst.id, CA_KEY_SECRET)
    if not pem or not sealed:
        return None
    key = serialization.load_pem_private_key(sealed.encode(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    return x509.load_pem_x509_certificate(pem.encode()), key


def _ca(inst: instances.Instance, *, renew: bool = False) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    loaded = None if renew else _load_ca(inst)
    if loaded and loaded[0].not_valid_after_utc - _now() > timedelta(days=RENEW_BEFORE_DAYS):
        return loaded
    cert, key = _new_ca(inst)
    store.secret_set(inst.id, CA_KEY_SECRET, _pem_key(key).decode())
    store.kv_set(inst.id, CA_CERT_KEY, _pem_cert(cert).decode())
    return cert, key


def _sans(hostnames: list[str]) -> list[x509.GeneralName]:
    names: list[x509.GeneralName] = []
    for host in (*LOOPBACK_NAMES, *hostnames):
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    return names


def _issue(inst: instances.Instance, ca: tuple[x509.Certificate, ec.EllipticCurvePrivateKey], hostnames: list[str]) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    start = _now() - timedelta(minutes=BACKDATE_MINUTES)
    ca_cert, ca_key = ca
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"lakebase-{inst.id}")])).issuer_name(ca_cert.subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(min(start + timedelta(days=SERVER_VALID_DAYS), ca_cert.not_valid_after_utc))
            .add_extension(x509.SubjectAlternativeName(_sans(hostnames)), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, crl_sign=False, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    p = paths(inst)
    write_private(p["ca"], _pem_cert(ca_cert))
    write_private(p["key"], _pem_key(key))  # key first: a crash between the two leaves a pair PgBouncer refuses, never a certificate without its key
    write_private(p["cert"], _pem_cert(cert))


def _server_cert(inst: instances.Instance) -> x509.Certificate | None:
    try:
        return x509.load_pem_x509_certificate(paths(inst)["cert"].read_bytes())
    except (OSError, ValueError):
        return None


def _current_hostnames(cert: x509.Certificate) -> list[str]:
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return [str(g) for g in san.get_values_for_type(x509.DNSName)] + [str(g) for g in san.get_values_for_type(x509.IPAddress)]


def _matches(inst: instances.Instance, cert: x509.Certificate, hostnames: list[str]) -> bool:
    p = paths(inst)
    ca_pem = store.kv_get(inst.id, CA_CERT_KEY)
    wanted = {str(ipaddress.ip_address(h)) if _is_ip(h) else h for h in (*LOOPBACK_NAMES, *hostnames)}
    return (p["key"].exists() and ca_pem is not None and cert.issuer == x509.load_pem_x509_certificate(ca_pem.encode()).subject
            and set(_current_hostnames(cert)) == wanted and cert.not_valid_after_utc - _now() > timedelta(days=RENEW_BEFORE_DAYS))


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def ensure(inst: instances.Instance, hostnames: list[str]) -> bool:
    """Make sure a CA and a current server certificate for `hostnames` exist and the files are in place. Returns True when something was issued. Idempotent."""
    hostnames = normalize_hostnames(hostnames)
    ca = _ca(inst)
    cert = _server_cert(inst)
    if cert is not None and _matches(inst, cert, hostnames):
        write_private(paths(inst)["ca"], _pem_cert(ca[0]))
        return False
    _issue(inst, ca, hostnames)
    return True


def rotate(inst: instances.Instance, hostnames: list[str], *, new_ca: bool = False) -> None:
    """Issue a new server certificate and key now. With `new_ca` the authority is replaced first: every client must then fetch the new CA."""
    hostnames = normalize_hostnames(hostnames)
    _issue(inst, _ca(inst, renew=new_ca), hostnames)


def ca_pem(inst: instances.Instance) -> str | None:
    """The public CA certificate in PEM form (never the key), None before the endpoint was first enabled."""
    return store.kv_get(inst.id, CA_CERT_KEY)


def describe(inst: instances.Instance) -> dict[str, object] | None:
    """What the person needs to see: CA fingerprint and expiry, the server certificate's names and expiry. None before a certificate exists."""
    pem = ca_pem(inst)
    cert = _server_cert(inst)
    if not pem or cert is None:
        return None
    ca = x509.load_pem_x509_certificate(pem.encode())
    left = (cert.not_valid_after_utc - _now()).days
    return {"ca_fingerprint_sha256": hashlib.sha256(ca.public_bytes(serialization.Encoding.DER)).hexdigest(), "ca_expires_at": ca.not_valid_after_utc.isoformat(timespec="seconds"),
            "server_expires_at": cert.not_valid_after_utc.isoformat(timespec="seconds"), "server_days_left": left, "hostnames": _current_hostnames(cert),
            "renews_in_days": max(0, left - RENEW_BEFORE_DAYS)}


def forget(inst: instances.Instance) -> None:
    """Remove the CA of an instance that is being deleted (the files go with its work directory)."""
    store.secret_delete(inst.id, CA_KEY_SECRET)
    store.kv_delete(inst.id, CA_CERT_KEY)
