# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Package installs for notebooks (`%pip`), job task libraries and hosted apps (`requirements.txt`), all on top of `app.sandbox.launch(Spec(kind="pip", ...))`.

    policy        the administrator's package policy (`<data dir>/sandbox/packages.json`): index, allow and block lists, offline mode, limits
    requirements  parsing and checking what a person asked for into a canonical `ReqSet` (the `%pip` command line, a requirements file, a job's libraries)
    sources       workspace files (requirements files, wheels) read as the person asking
    wheels        the wheel cache an administrator uploads to, which offline mode installs from
    envs          the cache of `pip --target` environments, with build locks, in-use holds and least-recently-used eviction
    install       runs pip in the sandbox (`ensure_env`, `query`) and explains failures in plain sentences
    pkgproxy      the unix-socket CONNECT proxy that is the only network path pip has
    pip_runner    the script that runs inside the sandbox (standard library only)

A person's code never puts an environment on the platform's own `sys.path`: a kernel gets `env.site` on its PYTHONPATH, read-only (see app/kernel/manager.py).
"""
from app.sandbox.packages.envs import Env
from app.sandbox.packages.install import Cancelled, PackageError, audit_refusal, ensure_env, query
from app.sandbox.packages.requirements import Command, Context, ReqSet, RequirementError

__all__ = ["Cancelled", "Command", "Context", "Env", "PackageError", "ReqSet", "RequirementError", "audit_refusal", "ensure_env", "query"]
