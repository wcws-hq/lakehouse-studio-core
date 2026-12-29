# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse service install|uninstall|status`: run Lakehouse Studio in the background as your own user.

macOS gets a launchd agent (~/Library/LaunchAgents), Linux a systemd user unit (~/.config/systemd/user). Both are rendered from the
templates in <repo>/deploy, which are the only copy: this module fills in their @NAME@ placeholders and does not embed any text.
The service runs <repo>/scripts/start-prod.sh.
"""
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from xml.sax.saxutils import escape

import typer

from lakehouse_sdk import Client, LakehouseError, config

from . import output
from .common import EXIT_ERROR, UrlOpt

app = typer.Typer(help="Run Lakehouse Studio in the background (launchd on macOS, systemd on Linux).", no_args_is_help=True)

LABEL = "com.lakehouse.studio"
UNIT = "lakehouse-studio.service"
TEMPLATES = {"macos": "com.lakehouse.studio.plist.template", "linux": UNIT}
_PLACEHOLDER = re.compile(r"@([A-Z_]+)@")

RootOpt = Annotated[Path | None, typer.Option("--root", help="The Lakehouse Studio checkout (the folder that holds backend/, deploy/ and scripts/). "
                                                            "Default: LAKEHOUSE_ROOT, or found next to this program or in the current folder.")]
PlatformOpt = Annotated[str | None, typer.Option("--platform", help="macos or linux. Default: this machine. Use it with --print to see the other platform's file.")]


@dataclass
class Target:
    platform: str
    root: Path
    home: Path
    data_home: Path
    log_dir: Path

    @property
    def unit_path(self) -> Path:
        return unit_path(self.platform, self.home)


def unit_path(platform: str, home: Path) -> Path:
    if platform == "macos":
        return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    base = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else home / ".config"
    return base / "systemd" / "user" / UNIT


def platform_name(requested: str | None) -> str:
    name = (requested or {"darwin": "macos", "linux": "linux"}.get(sys.platform, "")).lower()
    if name not in TEMPLATES:
        raise typer.BadParameter("use --platform macos or --platform linux" if requested else f"no service support for {sys.platform}: use --platform", param_hint="--platform")
    return name


def _is_root(path: Path) -> bool:
    return (path / "backend" / "run.sh").is_file()


def find_root(explicit: Path | None) -> Path:
    if explicit is not None:
        root = explicit.expanduser().resolve()
        if not _is_root(root):
            raise LakehouseError(f"{root} is not a Lakehouse Studio checkout (backend/run.sh not found)")
        return root
    candidates: list[Path] = []
    if os.environ.get("LAKEHOUSE_ROOT"):
        candidates.append(Path(os.environ["LAKEHOUSE_ROOT"]).expanduser().resolve())
    here = Path(__file__).resolve()
    candidates += [*here.parents, Path.cwd().resolve(), *Path.cwd().resolve().parents]
    for c in candidates:
        if _is_root(c):
            return c
    raise LakehouseError("cannot find the Lakehouse Studio checkout (the folder with backend/run.sh). Pass --root PATH or set LAKEHOUSE_ROOT. "
                         "A copy installed with `uv tool install` cannot locate it on its own.")


def target(platform: str | None, root: Path | None, data_home: Path | None, log_dir: Path | None) -> Target:
    name = platform_name(platform)
    repo = find_root(root)
    home = Path.home()
    data = (data_home or (Path(os.environ["LAKEHOUSE_HOME"]) if os.environ.get("LAKEHOUSE_HOME") else repo / "backend" / "data")).expanduser().resolve()
    logs = (log_dir or (home / "Library" / "Logs" / "lakehouse" if name == "macos" else data / "logs")).expanduser().resolve()
    return Target(name, repo, home, data, logs)


def render(t: Target) -> str:
    """The unit file for `t`, from the repository's template."""
    template = t.root / "deploy" / TEMPLATES[t.platform]
    if not template.is_file():
        raise LakehouseError(f"missing {template}: this checkout has no service template for {t.platform}")
    start = t.root / "scripts" / "start-prod.sh"
    if not (start.is_file() and os.access(start, os.X_OK)):
        raise LakehouseError(f"{start} is missing or not executable: the service runs it")
    values = {"REPO_DIR": str(t.root), "HOME_DIR": str(t.home), "DATA_HOME": str(t.data_home), "LOG_DIR": str(t.log_dir), "LABEL": LABEL}
    for name, value in values.items():
        if any(ord(ch) < 32 for ch in value):
            raise LakehouseError(f"{name} contains a control character")
        if t.platform == "linux" and re.search(r"[\s\"'%$]", value):
            raise LakehouseError(f"{name} ({value}) has spaces or special characters, which the systemd unit cannot hold: move the folder or pass --data-home/--log-dir")
    text = template.read_text(encoding="utf-8")
    unknown = sorted({m for m in _PLACEHOLDER.findall(text) if m not in values})
    if unknown:
        raise LakehouseError(f"{template.name} uses unknown placeholders: {', '.join('@' + u + '@' for u in unknown)}")
    quote = escape if t.platform == "macos" else str
    return _PLACEHOLDER.sub(lambda m: quote(values[m.group(1)]), text)


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except FileNotFoundError as e:
        raise LakehouseError(f"{cmd[0]} was not found: {e}") from e
    if check and r.returncode != 0:
        raise LakehouseError(f"`{' '.join(cmd)}` failed: {(r.stderr or r.stdout).strip() or r.returncode}")
    return r


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _write_unit(t: Target, text: str) -> Path:
    path = t.unit_path
    path.parent.mkdir(parents=True, exist_ok=True)
    if str(t.log_dir) in text:  # the systemd unit logs to the journal and does not name a log directory
        t.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o644)  # launchd and systemd refuse unit files that others can write
    return path


@app.command()
def install(
    root: RootOpt = None,
    data_home: Annotated[Path | None, typer.Option("--data-home", help="Where the workspace data lives (LAKEHOUSE_HOME). Default: the environment variable, or <root>/backend/data.")] = None,
    log_dir: Annotated[Path | None, typer.Option("--log-dir", help="Where the service writes logs. Default: ~/Library/Logs/lakehouse on macOS, <data home>/logs on Linux.")] = None,
    print_only: Annotated[bool, typer.Option("--print", help="Print the unit file and change nothing.")] = False,
    platform: PlatformOpt = None,
) -> None:
    """Install and start the background service for your user."""
    t = target(platform, root, data_home, log_dir)
    text = render(t)
    if print_only:
        sys.stdout.write(text)
        return
    if t.platform != platform_name(None):
        raise LakehouseError(f"this machine cannot install a {t.platform} service: use --print to look at it")
    path = _write_unit(t, text)
    if t.platform == "macos":
        _run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], check=False)  # replaces a loaded older version; fails harmlessly when there is none
        _load_macos(path)
    else:
        _systemctl_available()
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "--now", UNIT])
    output.info(f"Installed {path}. Logs: {t.log_dir}. Check it with `lakehouse service status`.")
    if t.platform == "linux":
        output.info("To keep it running after you log out: sudo loginctl enable-linger $USER")


def _systemctl_available() -> None:
    if shutil.which("systemctl") is None:
        raise LakehouseError("systemctl was not found: this machine does not use systemd")


def _load_macos(path: Path) -> None:
    _run(["launchctl", "enable", f"{_domain()}/{LABEL}"], check=False)
    for attempt in range(5):  # bootout returns before launchd has finished removing the job
        r = _run(["launchctl", "bootstrap", _domain(), str(path)], check=False)
        if r.returncode == 0:
            return
        if attempt == 4:
            raise LakehouseError(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()}")
        time.sleep(1.0)


def _installed_here(platform: str | None) -> tuple[str, Path]:
    """The platform name and unit file path for service commands that act on this machine's installed service."""
    name = platform_name(platform)
    if name != platform_name(None):
        raise LakehouseError(f"this machine has no {name} service")
    return name, unit_path(name, Path.home())


@app.command()
def start(platform: PlatformOpt = None) -> None:
    """Start the installed service (it is already started by install and at login)."""
    name, path = _installed_here(platform)
    if not path.exists():
        raise LakehouseError(f"the service is not installed ({path} does not exist): run `lakehouse service install`")
    if name == "macos":
        if _state(name)["loaded"] == "yes":
            _run(["launchctl", "kickstart", f"{_domain()}/{LABEL}"])
        else:
            _load_macos(path)
    else:
        _systemctl_available()
        _run(["systemctl", "--user", "start", UNIT])
    output.info("Started. Check it with `lakehouse service status`.")


@app.command()
def stop(platform: PlatformOpt = None) -> None:
    """Stop the service but leave it installed (it starts again at the next login). Stop it before copying the data directory."""
    name, path = _installed_here(platform)
    if not path.exists():
        raise LakehouseError(f"the service is not installed ({path} does not exist)")
    if name == "macos":
        _run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], check=False)
    else:
        _systemctl_available()
        _run(["systemctl", "--user", "stop", UNIT])
    output.info("Stopped.")


@app.command()
def uninstall(platform: PlatformOpt = None) -> None:
    """Stop the service and remove its unit file. Your data is not touched."""
    name, path = _installed_here(platform)
    if not path.exists():
        output.info(f"No service is installed ({path} does not exist).")
        return
    if name == "macos":
        _run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], check=False)
    elif shutil.which("systemctl") is not None:
        _run(["systemctl", "--user", "disable", "--now", UNIT], check=False)
    path.unlink()
    if name == "linux" and shutil.which("systemctl") is not None:
        _run(["systemctl", "--user", "daemon-reload"], check=False)
    output.info(f"Removed {path}.")


def _state(name: str) -> dict[str, str | None]:
    if name == "macos":
        r = _run(["launchctl", "print", f"{_domain()}/{LABEL}"], check=False)
        if r.returncode != 0:
            return {"loaded": "no", "running": "no", "pid": None}
        text = r.stdout
        state = re.search(r"^\s*state = (\S+)", text, re.M)
        pid = re.search(r"^\s*pid = (\d+)", text, re.M)
        return {"loaded": "yes", "running": "yes" if state and state.group(1) == "running" else "no", "pid": pid.group(1) if pid else None}
    if shutil.which("systemctl") is None:
        return {"loaded": "unknown (systemctl not found)", "running": "no", "pid": None}
    enabled = _run(["systemctl", "--user", "is-enabled", UNIT], check=False).stdout.strip() or "no"
    active = _run(["systemctl", "--user", "is-active", UNIT], check=False).stdout.strip()
    pid = _run(["systemctl", "--user", "show", UNIT, "--property=MainPID", "--value"], check=False).stdout.strip()
    return {"loaded": enabled, "running": "yes" if active == "active" else "no", "pid": pid if pid and pid != "0" else None}


@app.command()
def status(url: UrlOpt = None, platform: PlatformOpt = None) -> None:
    """Show whether the service is installed and running. Exits 1 when it is not running."""
    name, path = _installed_here(platform)
    state = _state(name) if path.exists() else {"loaded": "no", "running": "no", "pid": None}
    answering = None
    if state["running"] == "yes":
        try:
            with Client(config.resolve(url=url).url, timeout=3.0) as lh:
                answering = "yes" if lh.health().get("status") == "ok" else "no"
        except LakehouseError:
            answering = "no (it may still be starting)"
    output.print_fields([("platform", name), ("unit file", f"{path}" + ("" if path.exists() else " (not installed)")), ("loaded", state["loaded"]),
                         ("running", state["running"]), ("pid", state["pid"]), ("answering /api/health", answering)])
    if state["running"] != "yes":
        raise typer.Exit(EXIT_ERROR)
