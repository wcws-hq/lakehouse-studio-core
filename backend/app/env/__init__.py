# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Environments: isolated workspaces (dev, prod, custom), each its own API process, behind one control-plane proxy.

See README.md in this directory. Modules:
    signing      proxy -> instance trust (HMAC claim)           overrides   per-environment role overrides
    runtime      what an instance knows about its environment   protection  read-only, destructive-confirm and deploy-freeze guards
    sqlguard     read-only classification of SQL                 gate        instance-side ASGI gate (signature, Host, root path)
    dbt_profile  per-environment dbt profiles.yml                manager     starts, watches and stops the instances
    proxy        the control-plane ASGI app on :8000             control_api /api/environments*
    promotion    dev -> prod asset promotion                     assets      per-kind export/import (instance side)
    clone        data snapshot and connection copy               launcher    `python -m app.env.launcher`
"""
