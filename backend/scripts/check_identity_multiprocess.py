#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for several processes sharing the identity database. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_identity_multiprocess.py

Under the launcher the control plane (launcher and proxy, one process) and every environment instance are separate processes that all open one SQLite file in WAL mode
(`control/identity.sqlite`, `LAKEHOUSE_IDENTITY_DB`), each instance next to its own `settings.sqlite`. This check starts real processes with that layout, a throwaway
LAKEHOUSE_HOME and nothing external, and drives the app's own stores (`app/stores/settings.py`, `oauth_u2m.py`, `renames.py`, `python -m app.auth.recover`). The process that runs this
file plays the control plane; its workers play instances (and a second control plane). It checks that:

  one-shot child     a child process writes (a person and a token) and exits, the parent sees both at once; the parent revokes, a new child refuses the token at once
  recovery CLI       `python -m app.auth.recover` between two requests of the parent leaves the parent's next read working
  renames            `renames.propagate` (what setup and an email change run) in a process that has a connection open does not disturb its neighbours: the other process closes its
                     last connection afterwards, writes, and both sides keep reading each other's commits; a file that is not a database is skipped, a missing one is not created
  visibility         a token minted in one process is accepted at once in the other and refused at once after it is revoked there or here, in both directions, for personal tokens
                     and for the access tokens of the browser sign-in (`oauth_u2m`), with no checkpoint in between; repeated after a rename in either process
  upgrade            three processes open an identity database that lacks columns a newer version added at the same moment (every process runs its schema check on its first open
                     of the shared file): all succeed and each column exists once
  concurrent writers three processes and two threads of the parent create people and tokens, authenticate, revoke and write audit rows at the same time, two of the processes
                     sharing one new environment's settings database: no error, every row present, `pragma integrity_check` ok, the audit hash chain intact
  closing            the identity store closes every connection it opens (an unclosed sqlite3 connection is only freed by the cyclic collector and keeps its lock on the file)
  plain file reads   no code of these flows opens a SQLite database with open(): POSIX advisory locks belong to the process, closing ANY descriptor of a file releases the locks
                     every SQLite connection of the process holds on it, and the next process to close its last connection then deletes the write-ahead log and the wal-index
                     under them
  control            on a scratch database with plain sqlite3 only: does an open() and close() of a live file really break the neighbour on this platform (printed, never a failure)
"""
import atexit
import base64
import faulthandler
import gc
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

BACKEND = Path(__file__).resolve().parents[1]
WORKER = "--worker" in sys.argv

if WORKER:
    HOME = os.environ["LAKEHOUSE_HOME"]
else:
    HOME = tempfile.mkdtemp(prefix="lh-idmp-")
    atexit.register(shutil.rmtree, HOME, True)  # registered before the app is imported, so it runs after the app's own exit hooks
    for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_ORIGINS",
                 "LAKEHOUSE_PUBLIC_URL", "LAKEHOUSE_COOKIE_SECURE", "LAKEHOUSE_IDENTITY_DB", "LAKEHOUSE_API_PUBLIC_URL"):
        os.environ.pop(name, None)
    os.environ.update({"LAKEHOUSE_HOME": HOME, "LAKEHOUSE_AUTH": "enabled", "LAKEHOUSE_CONTROL_DIR": f"{HOME}/control", "LAKEHOUSE_AUTH_DIR": f"{HOME}/control",
                       "LAKEHOUSE_IDENTITY_DB": f"{HOME}/control/identity.sqlite", "LAKEHOUSE_DATA_ROOT": f"{HOME}/control"})  # the launcher keeps its own state beside the control files
sys.path.insert(0, str(BACKEND))

# Every open() of a database file under HOME by this process. SQLite's own opens do not pass through Python and are fine; a plain open and close is what drops its locks.
PLAIN_OPENS: list[str] = []


def _audit_hook(event: str, args: tuple) -> None:
    if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        path = os.fsdecode(args[0])
        if path.endswith((".sqlite", ".sqlite3", ".db")) and HOME in path:
            PLAIN_OPENS.append(path)


sys.addaudithook(_audit_hook)

from app.ops import auditchain  # noqa: E402
from app.stores import oauth_u2m, renames  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

failures: list[str] = []
ROUNDS = 3  # every kind of token is minted, used and ended this many times per direction and per way of ending it


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"\n      {detail[:400]}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


@contextmanager
def attempt(label: str) -> Iterator[None]:
    """A scenario that raises is a failed check, not the end of the run."""
    try:
        yield
    except Exception as e:  # noqa: BLE001
        check(f"{label}: finished without an exception", False, f"{type(e).__name__}: {e}")


# ================================================================================================================================ what a process can be asked to do

_held: list[sqlite3.Connection] = []  # connections left open on purpose: what a request thread that is still running holds while another thread does a rename


def _owner() -> dict[str, Any]:
    return settings_store.owner()


def op_ping() -> dict[str, Any]:
    return {"users": sorted(u["username"] for u in settings_store.list_principals("user"))}


def op_make_user(name: str) -> dict[str, Any]:
    p = settings_store.create_principal("user", name, name.split("@")[0], [], [])
    return {"id": p["id"]}


def op_make_token(principal: str) -> dict[str, Any]:
    view, plain = settings_store.create_token(principal, creator=_owner(), comment="multiprocess check", lifetime_days=1, preset="readonly")
    return {"id": view["id"], "token": plain}


def op_make_user_token(name: str) -> dict[str, Any]:
    pid = op_make_user(name)["id"]
    return {"principal": pid, **op_make_token(pid)}


def op_auth(token: str) -> dict[str, Any]:
    p = settings_store.authenticate_token(token)
    return {"user": p["username"] if p else None}


def op_has_user(name: str) -> dict[str, Any]:
    return {"present": any(u["username"] == name for u in settings_store.list_principals("user"))}


def op_revoke(id: str) -> dict[str, Any]:  # noqa: A002
    settings_store.revoke_token(id)
    return {}


def op_u2m_issue(principal: str) -> dict[str, Any]:
    """The browser sign-in of the CLI, store level: request, the person's answer, the code exchange. Returns the access token of the new grant."""
    redirect = "http://localhost:8020/"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    rid = oauth_u2m.create_request(redirect_uri=redirect, scopes=["all-apis", "offline_access"], state="check", code_challenge=challenge)
    decision = oauth_u2m.decide(rid, oauth_u2m.get_request(rid)["csrf"], principal, True)
    issued = oauth_u2m.redeem_code(decision.code or "", client_id=oauth_u2m.CLIENT_ID, redirect_uri=redirect, verifier=verifier, person_check=lambda _pid: None, ip=None, user_agent="check")
    return {"token": issued.body["access_token"], "grant": issued.grant_id}


def op_u2m_revoke(principal: str, grant: str) -> dict[str, Any]:
    oauth_u2m.revoke_grant(principal, grant)
    return {}


def op_hold() -> dict[str, Any]:
    conn = settings_store._idb()
    conn.execute("select count(*) from principals").fetchone()  # a read: in WAL mode the connection now holds its shared lock on the file
    _held.append(conn)
    return {}


def op_release() -> dict[str, Any]:
    while _held:
        _held.pop().close()
    return {}


def op_propagate(old: str, new: str) -> dict[str, Any]:
    _done, failed = renames.propagate(old, new)
    return {"failed": failed}


def op_stress(tag: str, n: int) -> dict[str, Any]:
    """People, tokens, authentication, revocation and audit rows in a loop; every step must see its own and the other processes' commits."""
    errors: list[str] = []
    owner = _owner()
    for i in range(n):
        name = f"{tag}-{i}@example.com"
        try:
            p = settings_store.create_principal("user", name, tag, [], [])
            view, plain = settings_store.create_token(p["id"], creator=owner, comment="stress", lifetime_days=1, preset="readonly")
            got = settings_store.authenticate_token(plain)
            if not got or got["username"] != name:
                errors.append(f"{name}: the token was not accepted right after it was made")
            settings_store.revoke_token(view["id"])
            if settings_store.authenticate_token(plain) is not None:
                errors.append(f"{name}: the token was accepted after it was revoked")
            settings_store.record_audit(tag, "mp.stress", "user", p["id"], name, {}, actor_id=None)
        except Exception as e:  # noqa: BLE001 - every kind of failure is a finding
            errors.append(f"{name}: {type(e).__name__}: {e}")
    return {"errors": errors[:8], "failed": len(errors)}


def op_open_stores(go: str | None = None) -> dict[str, Any]:
    """Open the identity database and the settings database of this process; with `go`, wait until that file exists first (the parent starts several processes together)."""
    while go and not os.path.exists(go):
        time.sleep(0.0005)
    settings_store.owner()
    settings_store.get_settings()
    return {}


def op_verify_chain() -> dict[str, Any]:
    r = auditchain.verify()
    return {"ok": bool(r["ok"]), "rows": r["rows"], "bad": r["bad"][:3]}


def op_plain_opens() -> dict[str, Any]:
    return {"opens": list(PLAIN_OPENS)}


COMMANDS = {k[3:]: v for k, v in dict(globals()).items() if k.startswith("op_")}


def worker_main() -> None:
    """A process of its own that does what its parent asks over stdin, one JSON line each, and answers with one line starting `@@`."""
    answers = os.fdopen(os.dup(1), "w")
    sys.stdout = sys.stderr
    for line in sys.stdin:
        cmd = json.loads(line)
        try:
            reply: dict[str, Any] = {"ok": True, **COMMANDS[cmd.pop("op")](**cmd)}
        except Exception as e:  # noqa: BLE001
            reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        answers.write("@@" + json.dumps(reply) + "\n")
        answers.flush()


# ================================================================================================================================ the processes of the check

class Local:
    """The process that runs this file, asked the same way as a worker."""

    name = "control plane (this process)"

    def call(self, op: str, **kw: Any) -> dict[str, Any]:
        try:
            return {"ok": True, **COMMANDS[op](**kw)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class Worker:
    def __init__(self, name: str, *, data_root: str | None = None, env_slug: str | None = None, identity_db: str | None = None) -> None:
        env = dict(os.environ)
        if data_root:
            env["LAKEHOUSE_DATA_ROOT"] = data_root
        if env_slug:
            env["LAKEHOUSE_ENV"] = env_slug
        if identity_db:
            env["LAKEHOUSE_IDENTITY_DB"] = identity_db
        self.name = name
        self.log = open(Path(HOME, f"{name}.log"), "w")  # noqa: SIM115
        self.proc = subprocess.Popen([sys.executable, str(Path(__file__)), "--worker"], cwd=BACKEND, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log, text=True, bufsize=1)

    def send(self, op: str, **kw: Any) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"op": op, **kw}) + "\n")
        self.proc.stdin.flush()

    def recv(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"{self.name} exited: {Path(HOME, self.name + '.log').read_text()[-600:]}")
            if line.startswith("@@"):
                return json.loads(line[2:])

    def call(self, op: str, **kw: Any) -> dict[str, Any]:
        self.send(op, **kw)
        return self.recv()

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=60)
        self.log.close()


def instance(name: str, slug: str = "dev") -> Worker:
    """An environment instance: its own data root, the shared identity database (LAKEHOUSE_IDENTITY_DB) and control directory, as the launcher starts it."""
    return Worker(name, data_root=f"{HOME}/envs/{slug}", env_slug=slug)


def shot(*commands: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """A fresh instance process that runs the commands and exits, so it closes its last connection to every file it opened."""
    w = instance("oneshot")
    try:
        return [w.call(op, **kw) for op, kw in commands]
    finally:
        w.close()


def run_recover(*args: str) -> subprocess.CompletedProcess:
    """`python -m app.auth.recover` as an operator runs it: a separate process on the same files."""
    return subprocess.run([sys.executable, "-m", "app.auth.recover", *args], cwd=BACKEND, env=os.environ.copy(), capture_output=True, text=True, timeout=120)


def open_connections() -> int:
    """sqlite3 connections of this process that are still open (found by the cyclic collector's bookkeeping, not by waiting for it to run)."""
    n = 0
    for o in gc.get_objects():
        if isinstance(o, sqlite3.Connection):
            try:
                o.execute("select 1")
                n += 1
            except sqlite3.ProgrammingError as e:
                if "closed" not in str(e):
                    n += 1  # opened by another thread: still open
    return n


# ================================================================================================================================ scenarios

def token_rounds(label: str, here: Any, there: Any, user: dict[str, str]) -> None:
    """Mint in `here`, use in `there`, end it in `here` (and, the next round, in `there`): both directions, personal tokens and browser sign-in tokens, every time at once."""
    bad: list[str] = []
    for kind in ("personal", "sign-in"):
        for ender in ("minter", "other"):
            for _ in range(ROUNDS):
                a, b = (here, there)
                minted = a.call("make_token", principal=user["id"]) if kind == "personal" else a.call("u2m_issue", principal=user["id"])
                if not minted["ok"]:
                    bad.append(f"{kind}: {a.name} could not mint: {minted['error']}")
                    continue
                seen = b.call("auth", token=minted["token"])
                if seen.get("user") != user["name"]:
                    bad.append(f"{kind}: {b.name} did not accept a token {a.name} had just minted ({seen})")
                end = a if ender == "minter" else b
                ended = end.call("revoke", id=minted["id"]) if kind == "personal" else end.call("u2m_revoke", principal=user["id"], grant=minted["grant"])
                if not ended["ok"]:
                    bad.append(f"{kind}: {end.name} could not end it: {ended['error']}")
                for who in (a, b):
                    after = who.call("auth", token=minted["token"])
                    if after.get("user") is not None:
                        bad.append(f"{kind}: {who.name} still accepts a token that {end.name} ended ({after})")
    check(f"visibility {label}: {here.name} -> {there.name}, personal and sign-in tokens are accepted and refused at once", not bad, "; ".join(bad[:4]))


def lock_drop_control() -> tuple[bool, bool] | None:
    """(breaks without the plain open?, breaks with it?) on a scratch WAL database with the sqlite3 module only. A process holds a connection, optionally opens and closes the
    file the way the old header check did, and then this process and a child process take turns writing and reading it."""
    child_code = ("import sqlite3, sys\n"
                  "c = sqlite3.connect(sys.argv[1])\n"
                  "if sys.argv[2] == 'write':\n"
                  "    c.execute('insert into t values (1)'); c.commit()\n"
                  "else:\n"
                  "    print(c.execute('select count(*) from t').fetchone()[0])\n"
                  "c.close()\n")

    def child(path: str, what: str) -> str:
        return subprocess.run([sys.executable, "-c", child_code, path, what], check=True, capture_output=True, text=True).stdout.strip()

    def attempt(plain_open: bool) -> bool:
        folder = Path(HOME, "control-probe", "plain" if plain_open else "sqlite")
        folder.mkdir(parents=True)
        path = str(folder / "probe.db3")  # not *.sqlite: the plain open below is the point of this control
        first = sqlite3.connect(path)
        first.execute("pragma journal_mode=wal")
        first.execute("create table t (x integer)")
        first.commit()
        first.close()
        held = sqlite3.connect(path)
        held.execute("select count(*) from t").fetchone()
        if plain_open:
            with open(path, "rb") as fh:
                fh.read(16)
        rows = 0
        try:
            for _ in range(3):
                child(path, "write")
                rows += 1
                with closing(sqlite3.connect(path)) as mine:
                    if mine.execute("select count(*) from t").fetchone()[0] != rows:
                        return True
                    mine.execute("insert into t values (2)")
                    mine.commit()
                rows += 1
                if child(path, "read") != str(rows):
                    return True
            return False
        except (sqlite3.Error, subprocess.CalledProcessError):
            return True
        finally:
            held.close()

    try:
        return attempt(False), attempt(True)
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    faulthandler.dump_traceback_later(420, exit=True)  # a hung worker must fail the check, not wait for ever
    me = Local()
    owner = settings_store.owner()  # the first open creates control/identity.sqlite and seeds the owner

    inst = instance("instance-dev")
    with attempt("setup"):
        check("setup: the instance process sees the control plane's identity database", inst.call("ping").get("users") == me.call("ping")["users"] and owner["username"] in me.call("ping")["users"])

    # ---- a child process writes and exits, the parent reads (and the other way round), in a loop
    with attempt("one-shot child"):
        bad: list[str] = []
        for i in range(12):
            name = f"child{i}@example.com"
            made = shot(("make_user_token", {"name": name}))[0]
            if not made["ok"]:
                bad.append(f"{name}: {made['error']}")
                continue
            if me.call("auth", token=made["token"]).get("user") != name:
                bad.append(f"{name}: the parent did not accept the child's token")
            if name not in me.call("ping").get("users", []):
                bad.append(f"{name}: the parent does not list the child's person")
            me.call("revoke", id=made["id"])
            if shot(("auth", {"token": made["token"]}))[0].get("user") is not None:
                bad.append(f"{name}: a new child still accepted the token the parent revoked")
            mine = f"parent{i}@example.com"
            if not me.call("make_user", name=mine)["ok"] or not shot(("has_user", {"name": mine}))[0].get("present"):
                bad.append(f"{mine}: the child did not list the parent's person")
        check("one-shot child: its writes are visible to the parent at once, the parent's to the next child, a revoked token is refused", not bad, "; ".join(bad[:4]))

    # ---- the recovery CLI between two requests
    with attempt("recovery CLI"):
        bad = []
        for i in range(5):
            r = run_recover("--user", owner["username"], "--reset-mfa", "--keep-password")
            if r.returncode != 0:
                bad.append(f"run {i}: exit {r.returncode}: {r.stderr[-200:]}")
            if owner["username"] not in me.call("ping").get("users", []) or not me.call("make_user", name=f"after-recover{i}@example.com")["ok"]:
                bad.append(f"run {i}: the parent could not read or write after the recovery CLI: {me.call('ping')}")
        check("recovery CLI: the parent reads and writes after every run (no disk I/O error)", not bad, "; ".join(bad[:4]))

    # ---- a rename while a connection is open
    with attempt("renames in the control plane"):
        held = settings_store._idb()  # what a request thread that is still running holds while another thread does the rename
        held.execute("select count(*) from principals").fetchone()
        try:
            renames.propagate("nobody@example.com", "somebody@example.com")
            bad = []
            for i in range(6):
                name = f"rename-child{i}@example.com"
                made = shot(("make_user_token", {"name": name}))[0]
                if not made["ok"] or me.call("auth", token=made["token"]).get("user") != name:
                    bad.append(f"{name}: the parent did not accept the child's token after its own rename ({made})")
                mine = f"rename-parent{i}@example.com"
                if not me.call("make_user", name=mine)["ok"] or not shot(("has_user", {"name": mine}))[0].get("present"):
                    bad.append(f"{mine}: the child did not list the parent's person after the parent's rename")
        finally:
            held.close()
        check("renames: a rename in the control plane with a connection open leaves the instances and later reads working", not bad, "; ".join(bad[:4]))

    with attempt("renames in an instance"):
        inst.call("hold")
        renamed = inst.call("propagate", old="nobody@example.com", new="somebody@example.com")
        bad = [] if renamed.get("ok") and not renamed["failed"] else [f"propagate in the instance: {renamed}"]
        for i in range(4):
            name = f"inst-rename{i}@example.com"
            made = shot(("make_user_token", {"name": name}))[0]
            if not made["ok"] or me.call("auth", token=made["token"]).get("user") != name:
                bad.append(f"{name}: the control plane did not accept a child's token after the instance's rename ({made})")
            mine = f"inst-rename-parent{i}@example.com"
            if not me.call("make_user", name=mine)["ok"] or not inst.call("has_user", name=mine).get("present"):
                bad.append(f"{mine}: the instance did not list the control plane's person after its own rename")
        inst.call("release")
        check("renames: a rename in an instance with a connection open leaves the control plane and later reads working", not bad, "; ".join(bad[:4]))

    with attempt("rename results"):
        mark = len(PLAIN_OPENS)
        probe = Path(HOME, "control", "probe.sqlite")
        with closing(sqlite3.connect(probe)) as c:
            c.execute("create table items (id integer primary key, owner text, note text)")
            c.execute("insert into items (owner, note) values ('old@example.com', 'old@example.com')")
            c.commit()
        text_file, absent = Path(HOME, "control", "notes.sqlite"), Path(HOME, "control", "absent.sqlite")
        text_file.write_text("this is not a database\n")
        del PLAIN_OPENS[mark:]  # the line above is this check's own setup
        _done, failed = renames.propagate("old@example.com", "new@example.com")
        after = len(PLAIN_OPENS)
        with closing(sqlite3.connect(probe)) as c:
            row = c.execute("select owner, note from items").fetchone()
        untouched = text_file.read_text() == "this is not a database\n"
        del PLAIN_OPENS[after:]  # the read above is this check's own
        check("renames: a column that holds a person follows, free text stays, a file that is not a database is skipped and left as it was",
              tuple(row) == ("new@example.com", "old@example.com") and not failed and untouched, f"{tuple(row)} {failed}")
        real_listing = renames._sqlite_files
        renames._sqlite_files = lambda root: [absent]  # a file that was there when the directory was listed and is gone when it is opened
        try:
            _done, failed = renames.propagate("old@example.com", "new@example.com")
        finally:
            renames._sqlite_files = real_listing
        check("renames: a file that has gone since the listing is skipped and not created again", not failed and not absent.exists(), str(failed))

    # ---- a token minted in one process is visible in the other at once, and so is its revocation
    with attempt("visibility"):
        person = {"id": op_make_user("visible@example.com")["id"], "name": "visible@example.com"}
        token_rounds("at rest", me, inst, person)
        token_rounds("at rest", inst, me, person)
        renames.propagate("somebody@example.com", "nobody@example.com")
        token_rounds("after a rename in the control plane", me, inst, person)
        inst.call("propagate", old="nobody@example.com", new="somebody@example.com")
        token_rounds("after a rename in the instance", inst, me, person)
        second = instance("instance-dev-2")  # a second instance of the same environment, started after all this
        token_rounds("with a late instance", me, second, person)
        second.close()
        inst.call("hold")
        token_rounds("while the instance holds a connection", me, inst, person)
        inst.call("release")

    # ---- an upgrade: three processes open an identity database that lacks columns a newer version added, at the same moment
    with attempt("upgrade"):
        bad = []
        dropped = ("oauth_grant_id", "renewed_at", "created_by", "last_used_ip")
        for round_no in range(3):
            old = f"{HOME}/upgrade{round_no}/identity.sqlite"
            fresh = Worker(f"upgrade-prepare{round_no}", identity_db=old)
            fresh.call("open_stores")
            fresh.close()
            with closing(sqlite3.connect(old)) as c:
                c.execute("drop index if exists tokens_oauth_grant")
                for col in dropped:
                    c.execute(f"alter table tokens drop column {col}")
                c.commit()
            go = f"{HOME}/upgrade{round_no}.go"
            racers = [Worker(f"upgrade{round_no}-{i}", identity_db=old) for i in range(3)]
            for w in racers:
                w.send("open_stores", go=go)
            Path(go).touch()
            answers_up = [w.recv() for w in racers]
            for w in racers:
                w.close()
            bad += [f"round {round_no}: {a['error']}" for a in answers_up if not a["ok"]]
            with closing(sqlite3.connect(old)) as c:
                have = [r[1] for r in c.execute("pragma table_info(tokens)")]
            bad += [f"round {round_no}: column {col} missing or doubled after the upgrade" for col in dropped if have.count(col) != 1]
        check("upgrade: three processes that add the same missing columns together all succeed and each column exists once", not bad, "; ".join(bad[:4]))

    # ---- concurrent writers
    with attempt("concurrent writers"):
        workers = [instance("stress-a", "stress"), instance("stress-b", "stress"), Worker("stress-control")]  # a and b share a new environment's data root; the last is a second control plane
        base_users = len(me.call("ping")["users"])
        n = 25
        workers[0].call("open_stores")  # the first process to open a new file creates it alone: two processes creating one database at the same moment can fail once with `database is locked`
        for w in workers[1:]:
            w.send("open_stores")
        opened = [w.recv() for w in workers[1:]]
        for i, w in enumerate(workers):
            w.send("stress", tag=f"w{i}", n=n)
        stop = threading.Event()
        reads: list[str] = []

        def reader() -> None:
            while not stop.is_set():
                try:
                    settings_store.list_principals("user")
                    settings_store.owner()
                except Exception as e:  # noqa: BLE001
                    reads.append(f"{type(e).__name__}: {e}")
                    return

        watcher = threading.Thread(target=reader)
        watcher.start()
        with ThreadPoolExecutor(2) as pool:
            mine_done = list(pool.map(lambda t: op_stress(t, n), ("t0", "t1")))
        answers = [w.recv() for w in workers]
        stop.set()
        watcher.join()
        errors = [e for r in [*mine_done, *answers] for e in r.get("errors", [])] + reads + [str(a) for a in [*opened, *answers] if not a["ok"]]
        check("concurrent writers: three processes and two threads, no error, every token visible when made and refused when revoked, readers undisturbed", not errors, "; ".join(errors[:4]))
        wanted = base_users + 5 * n
        users = me.call("ping").get("users", [])
        check(f"concurrent writers: every person is there ({len(users)} of {wanted})", len(users) == wanted)
        with closing(sqlite3.connect(f"{HOME}/control/identity.sqlite")) as c:
            verdict = c.execute("pragma integrity_check").fetchall()
        check("concurrent writers: pragma integrity_check of the identity database is ok", verdict == [("ok",)], str(verdict))
        with closing(sqlite3.connect(f"{HOME}/envs/stress/settings.sqlite")) as c, closing(sqlite3.connect(f"{HOME}/control/settings.sqlite")) as d:
            in_stress = c.execute("select count(*) from audit where action='mp.stress'").fetchone()[0]
            in_control = d.execute("select count(*) from audit where action='mp.stress'").fetchone()[0]
            ok_stress, ok_control = c.execute("pragma integrity_check").fetchall(), d.execute("pragma integrity_check").fetchall()
        check(f"concurrent writers: every audit row is there (environment {in_stress} of {2 * n}, control plane {in_control} of {3 * n}) and the databases are intact",
              in_stress == 2 * n and in_control == 3 * n and ok_stress == [("ok",)] and ok_control == [("ok",)])
        chain_stress, chain_control = workers[0].call("verify_chain"), me.call("verify_chain")
        check("concurrent writers: the audit hash chain is intact in both settings databases", bool(chain_stress.get("ok") and chain_control.get("ok")), f"{chain_stress} {chain_control}")
        if "person" in locals():
            token_rounds("after the concurrent writers", workers[2], me, person)
        for w in workers:
            w.close()
        check("concurrent writers: the control plane still reads and writes after every worker has exited",
              len(me.call("ping").get("users", [])) == wanted and me.call("make_user", name="last@example.com")["ok"])

    # ---- the store closes what it opens
    with attempt("closing"):
        gc.collect()
        gc.disable()
        try:
            before = open_connections()
            for _ in range(20):
                settings_store.list_principals("user")
                settings_store.authenticate_token("lks_unknown")
                settings_store.get_settings()
                settings_store.record_audit("check", "mp.closing", None, None, None, {}, actor_id=None)
            leaked = open_connections() - before
        finally:
            gc.enable()
        check("closing: 80 store calls leave no connection open", leaked == 0, f"{leaked} connections still open")

    # ---- no plain file reads of a database
    with attempt("plain file reads"):
        opens = [*PLAIN_OPENS, *(f"{inst.name}: {p}" for p in inst.call("plain_opens").get("opens", []))]
        check("plain file reads: no flow above opened a SQLite database with open()", not opens, "; ".join(opens[:4]))
    inst.close()

    # ---- the control: is the hazard real here?
    outcome = lock_drop_control()
    if outcome is None:
        print("info  control: could not be run on this platform")
    else:
        without_open, with_open = outcome
        print(f"info  control (plain sqlite3 on a scratch database): a neighbour's write breaks the reader {'even WITHOUT' if without_open else 'only WITH'} an open() and close() of the live file: "
              f"{'it does' if with_open else 'it does not'} on this platform ({sys.platform})")
        check("control: a plain sqlite3 reader without any open() is never broken by a neighbour", not without_open)

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for f in failures:
            print("  -", f)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    if WORKER:
        worker_main()
    else:
        sys.exit(main())
