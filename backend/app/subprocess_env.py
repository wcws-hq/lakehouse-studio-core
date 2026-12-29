# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The environment handed to processes that run user code (hosted apps, dbt): a short allowlist of the server's variables, never all of them.

The API process holds secrets in its environment (signing key, provider API keys, cloud credentials, tokens for Git hosts). A hosted
app or a dbt project is author-written code, so it gets the allowlist below, the environment's own variables and secrets
(Settings > Environments > Variables, via `env_runtime.injected_variables()`), and whatever the caller adds. Notebook kernels use
their own, stricter list (app/kernel/manager.py).
"""
import os

_ALLOWED = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "VIRTUAL_ENV",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")
_ALLOWED_PREFIXES = ("DBT_",)  # dbt's own configuration; the project author owns those names


def scrubbed(*layers: dict[str, str]) -> dict[str, str]:
    """The allowlisted part of this process's environment, then each of `layers` on top (later layers win)."""
    env = {k: v for k, v in os.environ.items() if k in _ALLOWED or k.startswith(_ALLOWED_PREFIXES)}
    for layer in layers:
        env.update(layer)
    return env
