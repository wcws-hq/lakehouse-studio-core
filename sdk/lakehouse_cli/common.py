# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Options every command shares, and the one place a command gets its `Client` from."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

import typer

from lakehouse_sdk import Client

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH, EXIT_GATE = 0, 1, 2, 3, 4  # EXIT_GATE: an evaluation missed its quality gate

UrlOpt = Annotated[str | None, typer.Option("--url", help="Server URL. Default: LAKEHOUSE_URL, the profile's URL, then http://localhost:8000.")]
EnvOpt = Annotated[str | None, typer.Option("--env", help="Environment (workspace) to use. Default: LAKEHOUSE_ENV, the profile's, then the server default.")]
ProfileOpt = Annotated[str | None, typer.Option("--profile", help="Saved profile in ~/.config/lakehouse/config.toml. Default: LAKEHOUSE_PROFILE or the default profile.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")]


@dataclass
class Globals:
    """Options given before the command name (`lakehouse --env qa jobs list`); an option on the command itself wins."""
    url: str | None = None
    env: str | None = None
    profile: str | None = None
    json: bool = False


def globals_of(ctx: typer.Context) -> Globals:
    return ctx.find_root().obj or Globals()


def open_client(ctx: typer.Context, url: str | None = None, env: str | None = None, profile: str | None = None) -> Client:
    g = globals_of(ctx)
    return Client.from_config(profile=profile or g.profile, url=url or g.url, env=env or g.env)


def wants_json(ctx: typer.Context, as_json: bool) -> bool:
    return as_json or globals_of(ctx).json
