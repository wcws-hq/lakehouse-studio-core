# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SSH key helpers: generate launch keypairs and derive public keys from pasted private keys."""
import io

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class InvalidKey(ValueError):
    """The supplied private key cannot be parsed."""


def generate_keypair(comment: str = "lakehouse") -> tuple[str, str]:
    """(private key in OpenSSH PEM format, public key line) for a fresh ed25519 key."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    return private, f"{public} {comment}"


def load_private_key(pem: str, passphrase: str | None = None) -> paramiko.PKey:
    last: Exception | None = None
    for cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
        try:
            return cls.from_private_key(io.StringIO(pem), password=passphrase or None)
        except paramiko.PasswordRequiredException as e:
            raise InvalidKey("the private key is encrypted; enter its passphrase") from e
        except (paramiko.SSHException, ValueError) as e:
            last = e
    raise InvalidKey(f"not a supported private key (ed25519, RSA or ECDSA in OpenSSH or PEM format): {last}")


def public_line(pem: str, passphrase: str | None = None, comment: str = "lakehouse") -> str:
    key = load_private_key(pem, passphrase)
    return f"{key.get_name()} {key.get_base64()} {comment}"
