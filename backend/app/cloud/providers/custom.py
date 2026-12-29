# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Custom host: any machine reachable over SSH (a VPS, a bare-metal box, an on-prem server, a cloud instance by IP)."""
from typing import Any, NoReturn

from app.cloud import keys as keymod
from app.cloud import ssh
from app.cloud.providers.base import FieldSpec, Provider, ProviderError, ProviderInfo, Validation

_KEY = {"key": "auth_method", "equals": "key"}
_PASSWORD = {"key": "auth_method", "equals": "password"}


class CustomProvider(Provider):
    info = ProviderInfo(
        id="custom",
        label="Custom host / any VPS",
        service="SSH",
        kind="ssh",
        description="Any machine you can reach over SSH. Pin its host key, then turn it into a Lakehouse worker "
                    "(PostgreSQL, DuckDB with dbt, Spark) and run engines, queries and jobs on it.",
        docs="https://www.openssh.com/manual.html",
        fields=[
            FieldSpec("host", "Host", help="DNS name or IP address.", placeholder="203.0.113.10 or worker.example.com"),
            FieldSpec("port", "SSH port", type="int", required=False, default=22),
            FieldSpec("username", "Username", placeholder="ubuntu"),
            FieldSpec("auth_method", "Authentication", type="select", default="key",
                      options=[{"value": "key", "label": "Private key"}, {"value": "password", "label": "Password"}]),
            FieldSpec("private_key", "Private key", type="textarea", secret=True, when=_KEY,
                      help="OpenSSH or PEM private key (ed25519, RSA or ECDSA). Stored encrypted and never shown again.",
                      placeholder="Paste an OpenSSH private key"),
            FieldSpec("passphrase", "Key passphrase", type="password", required=False, secret=True, when=_KEY,
                      help="Only if the private key is encrypted."),
            FieldSpec("password", "Password", type="password", secret=True, when=_PASSWORD,
                      help="Sent only after the host key is pinned. Keys are safer than passwords."),
            FieldSpec("trust_on_first_use", "Trust the host key on first connect", type="bool", required=False, default=False, advanced=True,
                      help="Pin whatever key the host presents the first time, without asking. Convenient for freshly launched instances, "
                           "but a man-in-the-middle on that first connection would be trusted. A key that later changes is always refused."),
            FieldSpec("bastion_host", "Bastion host", required=False, advanced=True, help="Reach the host through this jump host (SSH direct-tcpip)."),
            FieldSpec("bastion_port", "Bastion port", type="int", required=False, default=22, advanced=True),
            FieldSpec("bastion_username", "Bastion username", required=False, advanced=True),
            FieldSpec("bastion_private_key", "Bastion private key", type="textarea", required=False, secret=True, advanced=True),
            FieldSpec("bastion_passphrase", "Bastion key passphrase", type="password", required=False, secret=True, advanced=True),
            FieldSpec("bastion_password", "Bastion password", type="password", required=False, secret=True, advanced=True),
        ],
        permissions=[
            "SSH reachable from this server on the configured port (directly or through the bastion)",
            "A login user that can write to its own home directory (everything is installed under ~/.lakehouse)",
            "sudo -n for that user, only if operating-system packages must be installed (apt or dnf; never needed on macOS)",
            "Outbound HTTPS from the host during bootstrap (package indexes, PyPI, PostgreSQL and Spark downloads)",
            "Bastion only: AllowTcpForwarding enabled in its sshd_config",
        ],
        location_label="Host",
        supports_instances=False,
    )

    def validate(self) -> Validation:
        """Static checks, TCP reachability and a host key scan. No credential is sent while the host key is unpinned, so this
        never authenticates: the result is ok but unverified until Test connection runs against a pinned key."""
        values = self.values
        try:
            target, bastion, _ = ssh.endpoints_from_values(values)
        except ValueError as e:
            return Validation(False, None, str(e), code="invalid")
        for label, ep in (("private key", target), ("bastion private key", bastion)):
            if ep is not None and ep.private_key:
                try:
                    keymod.load_private_key(ep.private_key, ep.passphrase)
                except keymod.InvalidKey as e:
                    return Validation(False, None, f"The {label} cannot be used: {e}", code="invalid")
        identity = f"{target.user}@{target.host}"
        try:
            if bastion is not None:
                seen = ssh.scan_host_key(bastion)
                return Validation(True, identity,
                                  f"Reached the bastion {bastion.host}:{bastion.port}. Its host key {seen.fingerprint} is not pinned yet. Pin it, "
                                  "then run Test connection to reach the host through it.", verified=False)
            seen = ssh.scan_host_key(target)
        except ssh.SSHError as e:
            return Validation(False, None, str(e), code="network" if e.code in ("unreachable", "timeout", "bastion") else "auth" if e.code in ("auth_failed", "key_invalid") else None)
        return Validation(True, identity, f"Reachable. Host key {seen.fingerprint} is not pinned yet. Pin it, then run Test connection.", verified=False)

    def _unsupported(self) -> NoReturn:
        raise ProviderError("Custom hosts are not provisioned by Lakehouse; they have no regions, machine types or instances", "unsupported")

    def regions(self):
        self._unsupported()

    def machine_types(self, region: str):
        self._unsupported()

    def images(self, region: str):
        self._unsupported()

    def list_instances(self, region: str | None = None, managed_only: bool = False):
        self._unsupported()

    def get_instance(self, region: str, instance_id: str):
        self._unsupported()

    def launch(self, spec: Any):
        self._unsupported()

    def start(self, region: str, instance_id: str) -> None:
        self._unsupported()

    def stop(self, region: str, instance_id: str) -> None:
        self._unsupported()

    def reboot(self, region: str, instance_id: str) -> None:
        self._unsupported()

    def terminate(self, region: str, instance_id: str) -> None:
        self._unsupported()


PROVIDER = CustomProvider
