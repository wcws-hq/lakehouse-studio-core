# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unity Catalog OSS (unitycatalog/unitycatalog, Apache-2.0) as a managed sidecar on 127.0.0.1 (8085 plus the environment's port offset).

The project publishes no server tarball; its server jar is on Maven Central. Installing means:
  1. download the Coursier launcher (a JVM jar) from its GitHub release and verify its pinned SHA-256,
  2. let Coursier resolve `io.unitycatalog:unitycatalog-server:<VERSION>` and its dependencies from Maven Central
     (Coursier verifies each artifact against Maven Central's published checksums),
  3. keep the resulting classpath next to the jars, all under data_dir("lake", "uc").
The server then runs from that classpath with a Temurin 17 (or newer) JDK, from a working directory that holds
`etc/conf/server.properties` and the H2 metadata database. It is started detached so API reloads do not stop it.

Network exposure: UC 0.7 publishes its REST API through a Vert.x "URL transcoder" that binds every interface and has no bind-address
option. The server is therefore started with `-javaagent:` (`app/lake/uc_agent/LoopbackAgent.java`, compiled once with the JDK's javac against
the server's own classpath) which rewrites that wildcard listener to 127.0.0.1, and `start` refuses to leave a server running that answers on
a non-loopback address of this machine. Authorization stays disabled (enabling it needs an external identity provider), so any local
process can call the server directly; platform permissions apply only to calls through this API.

A workspace attached to a shared metastore (Account console > Metastores) talks to that metastore's own server instead: every
function here resolves the server through `target()`, which is the metastore's server and directories when attached and the
workspace's own sidecar otherwise. The metastore servers are run by the control plane (`app/account/metastore_server.py`) with the
same code, from `control/metastores/<id>/`.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

from app import diagnostics, workers
from app.engines.base import EngineError
from app.paths import BACKEND_ROOT, DEFAULT_DATA_ROOT, control_dir, data_dir, env_slug, port
from app.stores import metastores as metastores_store
from app.subprocess_env import scrubbed

VERSION = "0.7.0"
AGENT_SOURCE = Path(__file__).with_name("uc_agent") / "LoopbackAgent.java"
AGENT_PREFIX = "uc-loopback-agent"
_EXPOSED_NOTE = ("This server was started by an older build and listens on every network interface (port {port}) with authorization off. "
                 "Stop and Start it to bind it to 127.0.0.1 only.")
HOST = "127.0.0.1"
MAIN_CLASS = "io.unitycatalog.server.UnityCatalogServer"
COURSIER_VERSION = "v2.1.26"
COURSIER_URL = f"https://github.com/coursier/coursier/releases/download/{COURSIER_VERSION}/coursier.jar"
COURSIER_SHA256 = "d3135830850eddfb9998be66ab4c79478ee6cff56012bb5a177532b1df47c7cc"
MIN_JAVA = 17
START_TIMEOUT = 120

_JDK_ROOTS = ["/Library/Java/JavaVirtualMachines", "/usr/lib/jvm", "/opt/homebrew/opt", "/usr/local/opt"]
_lock = threading.RLock()
_install: dict[str, Any] = {"state": "idle", "stage": "", "error": None}


@dataclass(frozen=True)
class Target:
    """The Unity Catalog server one workspace talks to: its own sidecar, or the shared metastore it is attached to."""
    key: str  # "local" for the workspace's own sidecar, else the metastore id
    root: Path  # holds server.pid, server.log, `server/` (working directory and H2 database), `tables/` and `managed/`
    port: int
    metastore: dict[str, str] | None = None  # {"id", "name"} when this is a shared metastore

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def api(self) -> str:
        return f"{self.url}/api/2.1/unity-catalog"

    @property
    def work_dir(self) -> Path:
        return _sub(self.root, "server")

    @property
    def tables_dir(self) -> Path:
        return _sub(self.root, "tables")

    @property
    def managed_dir(self) -> Path:
        return _sub(self.root, "managed")

    @property
    def log_path(self) -> Path:
        return self.root / "server.log"

    @property
    def pid_path(self) -> Path:
        return self.root / "server.pid"


def _sub(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def own_target() -> Target:
    return Target("local", data_dir("lake", "uc"), port("unity-catalog", 8085))


def metastore_dir(metastore_id: str) -> Path:
    return control_dir() / "metastores" / metastore_id


def metastore_target(row: dict[str, Any]) -> Target:
    """The server of a registered metastore (a row of `app.stores.metastores`), whoever asks."""
    return Target(row["id"], metastore_dir(row["id"]), row["port"], {"id": row["id"], "name": row["name"]})


def target() -> Target:
    """The server this workspace uses right now: its attached metastore's (looked up in the control store, cached about 2 s) or its own sidecar."""
    slug = env_slug()
    row = metastores_store.attached_cached(slug) if slug else None
    return metastore_target(row) if row else own_target()


def attached() -> dict[str, str] | None:
    """{"id", "name"} of the shared metastore this workspace is attached to, else None."""
    return target().metastore


def file_url(path: Path | str) -> str:
    return "file://" + str(Path(path).resolve())


def is_managed_location(location: str) -> bool:
    """Is `location` (a file: URL or a path) inside the `tables/` or `managed/` storage of the server this workspace uses? A bucket URL or any other path (another table's
    files, the server's own database) is not: a table, volume or catalog pointed there reads or writes that storage with this machine's access."""
    parsed = urlparse(location)
    if parsed.scheme not in ("", "file"):
        return False
    path = Path(unquote(parsed.netloc + parsed.path) if parsed.scheme else location).resolve()
    t = target()
    return any(root.resolve() in (path, *path.parents) for root in (t.tables_dir, t.managed_dir))


# ---------- JDK ----------

_java_majors: dict[Path, int | None] = {}


def _java_major(java_home: Path) -> int | None:
    if java_home not in _java_majors:
        _java_majors[java_home] = _probe_java(java_home)
    return _java_majors[java_home]


def _probe_java(java_home: Path) -> int | None:
    exe = java_home / "bin" / "java"
    if not exe.exists():
        return None
    try:
        out = subprocess.run([str(exe), "-version"], capture_output=True, text=True, timeout=20).stderr
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "(\d+)', out)
    return int(m.group(1)) if m else None


def find_java() -> tuple[Path, int] | None:
    """A Java 17+ home. Temurin 17 is preferred (the build the server is run with), then JAVA_HOME, then any other JDK."""
    candidates: list[Path] = []
    for base in _JDK_ROOTS:
        b = Path(base)
        if not b.is_dir():
            continue
        for jdk in sorted(b.iterdir(), reverse=True):
            for home in (jdk / "Contents" / "Home", jdk):
                if (home / "bin" / "java").exists():
                    candidates.append(home)
                    break
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]))
    candidates.sort(key=lambda h: 0 if "temurin-17" in str(h).lower() else 1)
    seen: set[Path] = set()
    for home in candidates:
        if home in seen:
            continue
        seen.add(home)
        major = _java_major(home)
        if major is not None and major >= MIN_JAVA:
            return home, major
    return None


# ---------- install ----------

def _cp_path() -> Path:
    return _dist() / "classpath.txt"


def _dist_ok(dist: Path) -> bool:
    meta, cp = dist / "installed.json", dist / "classpath.txt"
    if not (meta.exists() and cp.exists()):
        return False
    try:
        info = json.loads(meta.read_text())
    except ValueError:
        return False
    return info.get("version") == VERSION and all(Path(p).exists() for p in cp.read_text().strip().split(os.pathsep) if p)


def _own_dist() -> Path:
    return data_dir("lake", "uc", "dist")


def _dist() -> Path:
    """The resolved server distribution to run: this workspace's own, else one already installed by the original workspace or another
    environment (so one download serves every workspace and every metastore), else this workspace's own (not installed yet)."""
    candidates = [_own_dist()]
    for home in dict.fromkeys((DEFAULT_DATA_ROOT, BACKEND_ROOT / "data")):
        candidates.append(home / "lake" / "uc" / "dist")
        candidates.extend(sorted(home.glob("envs/*/lake/uc/dist")))
    return next((d for d in candidates if _dist_ok(d)), candidates[0])


def installed() -> bool:
    return _dist_ok(_dist())


def _set_install(**kw: Any) -> None:
    _install.update(kw)
    _forget_status()


def _download_coursier(dest: Path) -> None:
    tmp = dest.with_suffix(".part")
    digest = hashlib.sha256()
    with urllib.request.urlopen(COURSIER_URL, timeout=60) as resp, open(tmp, "wb") as out:  # noqa: S310 - fixed https URL
        while chunk := resp.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != COURSIER_SHA256:
        tmp.unlink(missing_ok=True)
        raise EngineError(f"the downloaded Coursier launcher failed its SHA-256 check (got {digest.hexdigest()}); not using it")
    tmp.replace(dest)


def install() -> None:
    """Download and resolve the server. Blocking; safe to call when already installed."""
    with _lock:
        if installed():
            return
        java = find_java()
        if java is None:
            raise EngineError(f"Unity Catalog needs Java {MIN_JAVA} or newer. Install a JDK, for example `brew install --cask temurin@17`.")
        _set_install(state="installing", stage="Downloading the Coursier launcher", error=None)
        try:
            jar = _own_dist() / "coursier.jar"
            if not jar.exists() or hashlib.sha256(jar.read_bytes()).hexdigest() != COURSIER_SHA256:
                _download_coursier(jar)
            _set_install(stage=f"Resolving unitycatalog-server {VERSION} and its dependencies from Maven Central")
            env = scrubbed({"JAVA_HOME": str(java[0]), "COURSIER_CACHE": str(_own_dist() / "cache")})
            proc = subprocess.run([str(java[0] / "bin" / "java"), "-jar", str(jar), "fetch", "-p", f"io.unitycatalog:unitycatalog-server:{VERSION}"],
                                  capture_output=True, text=True, env=env, timeout=900)
            classpath = proc.stdout.strip()
            if proc.returncode != 0 or not classpath:
                raise EngineError(f"could not resolve the server: {(proc.stderr or proc.stdout).strip()[-600:]}")
            (_own_dist() / "classpath.txt").write_text(classpath)
            (_own_dist() / "installed.json").write_text(json.dumps({"version": VERSION, "java": str(java[0]), "installed_at": time.time()}))
            _set_install(state="idle", stage="", error=None)
        except (OSError, subprocess.SubprocessError) as e:
            _set_install(state="error", stage="", error=str(e))
            raise EngineError(f"installing Unity Catalog failed: {e}") from e
        except EngineError as e:
            _set_install(state="error", stage="", error=str(e))
            raise


def install_in_background() -> None:
    def run() -> None:
        try:
            install()
        except EngineError:  # recorded in _install and shown by status()
            diagnostics.capture("background", "Unity Catalog installation failed", source="sidecar:unity-catalog", group="sidecar:unity-catalog", context={"stage": "install"})

    with _lock:
        if _install["state"] == "installing":
            return
        _set_install(state="installing", stage="Starting", error=None)
    threading.Thread(target=run, name="uc-install", daemon=True).start()


# ---------- process ----------

def _pid(t: Target) -> int | None:
    try:
        pid = int(t.pid_path.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    try:
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return pid if MAIN_CLASS in cmd else None


def reachable(t: Target, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{t.api}/catalogs?max_results=1", timeout=timeout) as r:  # noqa: S310 - loopback
            return r.status == 200
    except Exception:  # noqa: BLE001 - any failure means "not reachable"
        return False


def _hardened(t: Target) -> bool:
    """True when the running server was started with the loopback agent (older builds bound every interface)."""
    pid = _pid(t)
    if pid is None:
        return False
    try:
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return AGENT_PREFIX in cmd


def _local_addresses() -> list[str]:
    """Non-loopback IPv4 addresses of this machine (best effort: the hostname's and the default route's)."""
    found: set[str] = set()
    try:
        found.update(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # a UDP connect sends nothing; it only picks the outgoing interface
            found.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127.") and a != "0.0.0.0")


def _exposed_address(t: Target) -> str | None:
    """A non-loopback address of this machine on which the server's port accepts connections, else None."""
    for address in _local_addresses():
        try:
            with socket.create_connection((address, t.port), timeout=1.5):
                return address
        except OSError:
            continue
    return None


def _agent_jar(java_home: Path) -> Path:
    """The compiled loopback agent for the current source and classpath (built with the JDK's javac the first time, then reused)."""
    source = AGENT_SOURCE.read_bytes()
    classpath = (_dist() / "classpath.txt").read_text().strip()
    digest = hashlib.sha256(source + classpath.encode()).hexdigest()[:16]
    out = _sub(_own_dist().parent, "agent")
    jar = out / f"{AGENT_PREFIX}-{digest}.jar"
    if jar.exists():
        return jar
    javac, jar_tool = java_home / "bin" / "javac", java_home / "bin" / "jar"
    if not javac.exists() or not jar_tool.exists():
        raise EngineError(f"Unity Catalog needs a JDK with javac (found only a JRE at {java_home}) to build its loopback-only network agent")
    work = out / f"build-{digest}"
    shutil.rmtree(work, ignore_errors=True)
    (work / "classes").mkdir(parents=True)
    try:
        env = scrubbed({"JAVA_HOME": str(java_home)})
        proc = subprocess.run([str(javac), "--release", str(MIN_JAVA), "-cp", classpath, "-d", str(work / "classes"), str(AGENT_SOURCE)],
                              capture_output=True, text=True, env=env, timeout=120)
        if proc.returncode != 0:
            raise EngineError(f"could not build the loopback agent: {(proc.stderr or proc.stdout).strip()[-600:]}")
        manifest = work / "manifest.txt"
        manifest.write_text("Premain-Class: LoopbackAgent\nCan-Retransform-Classes: true\n")
        part = work / "agent.jar"
        proc = subprocess.run([str(jar_tool), "cfm", str(part), str(manifest), "-C", str(work / "classes"), "."],
                              capture_output=True, text=True, env=env, timeout=60)
        if proc.returncode != 0:
            raise EngineError(f"could not package the loopback agent: {(proc.stderr or proc.stdout).strip()[-600:]}")
        part.replace(jar)
    except subprocess.SubprocessError as e:
        raise EngineError(f"could not build the loopback agent: {e}") from e
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return jar

def _write_properties(t: Target) -> None:
    conf = t.work_dir / "etc" / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (t.work_dir / "etc" / "db").mkdir(parents=True, exist_ok=True)
    props = {
        "server.env": "dev",
        "server.authorization": "disable",
        "storage-root.tables": str(t.managed_dir / "tables"),
        "storage-root.models": str(t.managed_dir / "models"),
    }
    (conf / "server.properties").write_text("".join(f"{k}={v}\n" for k, v in props.items()))
    # Without this file UC falls back to an in-memory H2 database and forgets everything on restart.
    db = t.work_dir / "etc" / "db" / "h2db"
    (conf / "hibernate.properties").write_text(
        "hibernate.connection.driver_class=org.h2.Driver\n"
        f"hibernate.connection.url=jdbc:h2:file:{db};DB_CLOSE_DELAY=-1\n"
        "hibernate.hikari.maximumPoolSize=20\n"
        "hibernate.hikari.minimumIdle=2\n"
        "hibernate.hbm2ddl.auto=update\n"
        "hibernate.show_sql=false\n"
        "hibernate.archive.autodetection=class\n")


def log_tail(t: Target, lines: int = 40) -> list[str]:
    try:
        text = t.log_path.read_text(errors="replace")
    except OSError:
        return []
    return [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")][-lines:]


@contextmanager
def _process_lock(t: Target) -> Iterator[None]:
    """Serialise start and stop of one server across processes: the control plane and several workspace instances may all ask at once."""
    with _lock:
        t.root.mkdir(parents=True, exist_ok=True)
        with open(t.root / "server.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def start(t: Target | None = None) -> None:
    """Install if needed, then start the server detached and wait until it answers. Without `t` it starts the server this workspace uses
    (the shared metastore's when attached)."""
    workers.require_primary("the Unity Catalog server")
    t = t or target()
    with _process_lock(t):
        if _pid(t) and reachable(t):
            if _hardened(t):
                return
            _stop_locked(t)  # started by a build that listened on every interface: replace it with a loopback-only one
        install()
        java = find_java()
        if java is None:
            raise EngineError(f"Unity Catalog needs Java {MIN_JAVA} or newer")
        if _pid(t) is None and reachable(t):
            raise EngineError(f"port {t.port} is already served by something that is not the managed Unity Catalog server")
        _write_properties(t)
        (t.managed_dir / "tables").mkdir(parents=True, exist_ok=True)
        (t.managed_dir / "models").mkdir(parents=True, exist_ok=True)
        env = scrubbed({"JAVA_HOME": str(java[0])})
        agent = _agent_jar(java[0])
        log = open(t.log_path, "ab")
        proc = subprocess.Popen(
            [str(java[0] / "bin" / "java"), "-Xmx768m", f"-javaagent:{agent}", "-cp", (_dist() / "classpath.txt").read_text().strip(), MAIN_CLASS, "--port", str(t.port)],
            cwd=t.work_dir, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        log.close()
        t.pid_path.write_text(str(proc.pid))
        _forget_status()
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                t.pid_path.unlink(missing_ok=True)
                diagnostics.capture("background", "Unity Catalog server exited while starting", source="sidecar:unity-catalog", group="sidecar:unity-catalog",
                                    context={"exit_code": proc.returncode, "stage": "start"})
                tail = "\n".join(log_tail(t, 12))
                raise EngineError(f"the Unity Catalog server exited with code {proc.returncode}.\n{tail}")
            if reachable(t):
                exposed = _exposed_address(t)
                if exposed:
                    _stop_locked(t)
                    raise EngineError(f"the Unity Catalog server answered on {exposed}:{t.port} (not only on 127.0.0.1) and was stopped; "
                                      "the loopback agent did not take effect with this server version")
                _forget_status()
                diagnostics.succeeded("sidecar:unity-catalog", "sidecar:unity-catalog")
                return
            time.sleep(0.5)
        _stop_locked(t)
        diagnostics.capture("background", "Unity Catalog server did not answer in time", source="sidecar:unity-catalog", group="sidecar:unity-catalog", context={"stage": "start"})
        raise EngineError(f"the Unity Catalog server did not answer on port {t.port} within {START_TIMEOUT}s; see {t.log_path}")


def _forget_status() -> None:
    _status_cache.clear()


def _stop_locked(t: Target) -> None:
    pid = _pid(t)
    if pid is None:
        t.pid_path.unlink(missing_ok=True)
        _forget_status()
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass
    for _ in range(60):
        if _pid(t) is None:
            break
        time.sleep(0.25)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    t.pid_path.unlink(missing_ok=True)
    _forget_status()


def stop(t: Target | None = None) -> None:
    t = t or target()
    with _process_lock(t):
        _stop_locked(t)


_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_STATUS_TTL = 1.5


def status(t: Target | None = None) -> dict[str, Any]:
    """Current state of the server this workspace uses (or of `t`). Cached for a moment: engine listings ask for it several times per request."""
    t = t or target()
    key = f"{t.key}:{t.port}"
    hit = _status_cache.get(key)
    if hit is not None and time.monotonic() - hit[0] < _STATUS_TTL:
        return hit[1]
    result = _status(t)
    _status_cache[key] = (time.monotonic(), result)
    return result


def _status(t: Target) -> dict[str, Any]:
    java = find_java()
    pid = _pid(t)
    up = pid is not None and reachable(t)
    is_installed = installed()
    exposed = up and not _hardened(t)
    if _install["state"] == "installing":
        state, detail = "installing", _install["stage"] or "Installing"
    elif up:
        state, detail = "running", (f"Serving on {HOST}:{t.port}" if not exposed else f"Serving on every interface, port {t.port} (restart needed)")
    elif pid is not None:
        state, detail = "starting", "Process is up but not answering yet"
    elif not is_installed:
        state = "not_installed"
        detail = _install["error"] or (f"Java {MIN_JAVA}+ not found" if java is None else "Not installed yet. Start downloads it from Maven Central (about 1 minute).")
    else:
        state, detail = "stopped", "Installed and stopped"
    return {
        "state": state, "detail": detail, "installed": is_installed, "version": VERSION, "running": up, "pid": pid, "port": t.port,
        "url": t.url, "api": t.api, "java_home": str(java[0]) if java else None, "java_major": java[1] if java else None,
        "install_error": _install["error"], "data_dir": str(t.root), "tables_dir": str(t.tables_dir), "log": log_tail(t, 30),
        "metastore": t.metastore,
        "notes": [_EXPOSED_NOTE.format(port=t.port) if exposed else
                  "Unity Catalog OSS is bound to 127.0.0.1 only (a bundled Java agent rewrites its wildcard listener) and its own authorization is off, "
                  "so any process on this machine can call it directly. Permissions are enforced by the platform API in front of it."],
    }
