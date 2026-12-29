# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The keyring: one SQLite file per environment under `<control dir>/aiprotect/<slug or 'default'>.sqlite` (directory 700, file 600, secure_delete on).

The control directory is shared by every environment and is never part of an environment's state directory, so neither a backup nor a clone of the state
directory contains key material (`env/clone.py` and `ops/backups.py` copy `data_root()` only).

    data_keys     version, wrapped blob + provider + key_ref (who wrapped it), state active|retired. The highest ACTIVE version seals new content; every version
                  keeps decrypting until it is deleted with its environment. A data key is 32 random bytes wrapped by the key provider with the context
                  {workspace, purpose: data-key, version}.
    search_keys   the blind-index HMAC key, wrapped the same way (purpose search-key).
    subjects      per-subject salt (HKDF salt). Crypto-erasing a subject deletes the salt and leaves a tombstone (empty salt, erased_at set): content of that
                  subject can never be derived again and nothing new is sealed under it.
    erase_log     who erased whom and when (no content, no key material).
    meta          small key/value facts (the last rotations).

Hot path: `cipher()` returns the cached AES-GCM object of (data key version, subject); cache entries expire after SUBJECT_TTL_SECONDS so an erasure made by another
process is honoured within that time. Everything cached is dropped on rotation, erasure of that subject, import and provider switch.
"""
import base64
import json
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.aiprotect import provider_config
from app.aiprotect.errors import Erased, KeyringError
from app.aiprotect.provider import KeyProvider, Wrapped
from app.aiprotect.providers_local import FILE_MODE, protect_dir
from app.paths import env_slug

DATA_KEY_BYTES = 32
SEARCH_KEY_BYTES = 32
SUBJECT_TTL_SECONDS = 2.0  # how long an erased or rotated state may go unnoticed when another process changed the keyring file
VERSION_TTL_SECONDS = SUBJECT_TTL_SECONDS
SUBJECT_CACHE_MAX = 4096
DEFAULT_WORKSPACE = "default"
BUSY_TIMEOUT_SECONDS = 30
STATE_ACTIVE, STATE_RETIRED = "active", "retired"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_ACTIVE_CACHE_LOCK = threading.Lock()
_active_cache: dict[tuple[str | None, str | None, str | None], "Keyring"] = {}

_SCHEMA = """
create table if not exists meta (key text primary key, value text not null);
create table if not exists data_keys (
    version integer primary key, wrapped blob not null, provider text not null, key_ref text not null,
    state text not null check (state in ('active', 'retired')), created_at text not null, retired_at text);
create table if not exists search_keys (
    version integer primary key, wrapped blob not null, provider text not null, key_ref text not null, created_at text not null);
create table if not exists subjects (subject text primary key, salt blob not null, created_at text not null, erased_at text);
create table if not exists erase_log (id integer primary key autoincrement, subject text not null, actor text not null, ts text not null, subjects integer not null);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Keyring:
    def __init__(self, slug: str | None) -> None:
        if slug is not None and not _SLUG.match(slug):
            raise KeyringError("Invalid environment name for a keyring", status=400, code="invalid_workspace")
        self.slug = slug
        self.workspace = slug or DEFAULT_WORKSPACE
        self._lock = threading.RLock()
        self._ready = False
        self._data_keys: dict[int, bytes] = {}
        self._search: tuple[int, bytes] | None = None
        self._ciphers: OrderedDict[tuple[int, str], tuple[AESGCM, float]] = OrderedDict()
        self._current: tuple[int, float] | None = None

    # ------------------------------------------------------------------ file

    @property
    def path(self) -> Path:
        return protect_dir() / f"{self.workspace}.sqlite"

    def exists(self) -> bool:
        return self.path.exists()

    def connect(self) -> sqlite3.Connection:
        """A connection to the keyring file (created owner-only on first use), rows as sqlite3.Row, WAL, secure_delete on. The caller closes it."""
        path = self.path
        if not path.exists():
            try:
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE))
            except FileExistsError:
                pass
        path.chmod(FILE_MODE)
        conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
        conn.row_factory = sqlite3.Row
        conn.execute("pragma secure_delete=on")
        conn.execute("pragma journal_mode=wal")
        if not self._ready:
            conn.executescript(_SCHEMA)
            self._ready = True
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction (BEGIN IMMEDIATE): everything inside commits together or not at all."""
        with closing(self.connect()) as conn:
            conn.execute("begin immediate")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()

    def _checkpoint(self) -> None:
        """After deletes: fold the WAL into the main file so zeroed pages, not the old bytes, are what remains."""
        with closing(self.connect()) as conn:
            conn.execute("pragma wal_checkpoint(truncate)")

    # ------------------------------------------------------------------ wrapping

    def _context(self, purpose: str, version: int) -> dict[str, str]:
        return {"workspace": self.workspace, "purpose": purpose, "version": str(version)}

    def _wrap(self, raw: bytes, purpose: str, version: int, provider: KeyProvider | None = None) -> Wrapped:
        return provider_config.wrap(raw, self._context(purpose, version), provider)

    def _unwrap(self, row: sqlite3.Row, purpose: str) -> bytes:
        return provider_config.unwrap(Wrapped(row["provider"], row["key_ref"], bytes(row["wrapped"])), self._context(purpose, row["version"]))

    # ------------------------------------------------------------------ keys

    def ensure_keys(self) -> None:
        """Create data key 1 and search key 1 when this keyring has none (first use of the environment). Safe to race: the check runs inside the write lock."""
        with self._tx() as conn:
            if conn.execute("select 1 from data_keys limit 1").fetchone() is None:
                raw = os.urandom(DATA_KEY_BYTES)
                w = self._wrap(raw, "data-key", 1)
                conn.execute("insert into data_keys (version, wrapped, provider, key_ref, state, created_at) values (1, ?, ?, ?, 'active', ?)",
                             (w.blob, w.provider, w.key_ref, now_iso()))
            if conn.execute("select 1 from search_keys limit 1").fetchone() is None:
                raw = os.urandom(SEARCH_KEY_BYTES)
                w = self._wrap(raw, "search-key", 1)
                conn.execute("insert into search_keys (version, wrapped, provider, key_ref, created_at) values (1, ?, ?, ?, ?)", (w.blob, w.provider, w.key_ref, now_iso()))

    def current_version(self) -> int:
        """The data key version that seals new content: the highest active one (created on first use)."""
        now = time.monotonic()
        cached = self._current
        if cached is not None and now - cached[1] < VERSION_TTL_SECONDS:
            return cached[0]
        with closing(self.connect()) as conn:
            row = conn.execute("select max(version) as v from data_keys where state='active'").fetchone()
        if row["v"] is None:
            self.ensure_keys()
            return self.current_version()
        self._current = (row["v"], now)
        return row["v"]

    def data_key_versions(self) -> list[int]:
        with closing(self.connect()) as conn:
            return [r["version"] for r in conn.execute("select version from data_keys order by version")]

    def data_keys_info(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as conn:
            return [{"version": r["version"], "state": r["state"], "provider": r["provider"], "key_ref": r["key_ref"], "created_at": r["created_at"], "retired_at": r["retired_at"]}
                    for r in conn.execute("select version, state, provider, key_ref, created_at, retired_at from data_keys order by version")]

    def search_key_info(self) -> dict[str, Any] | None:
        with closing(self.connect()) as conn:
            r = conn.execute("select version, provider, key_ref, created_at from search_keys order by version desc limit 1").fetchone()
        return dict(r) if r else None

    def data_key(self, version: int) -> bytes:
        with self._lock:
            hit = self._data_keys.get(version)
        if hit is not None:
            return hit
        with closing(self.connect()) as conn:
            row = conn.execute("select * from data_keys where version=?", (version,)).fetchone()
        if row is None:
            raise KeyringError(f"Data key version {version} is not in this workspace's keyring", status=409, code="key_missing")
        raw = self._unwrap(row, "data-key")
        with self._lock:
            self._data_keys[version] = raw
        return raw

    def search_key(self) -> bytes:
        with self._lock:
            hit = self._search
        if hit is not None:
            return hit[1]
        for _ in range(2):
            with closing(self.connect()) as conn:
                row = conn.execute("select * from search_keys order by version desc limit 1").fetchone()
            if row is not None:
                break
            self.ensure_keys()
        if row is None:
            raise KeyringError("This workspace has no search key", status=503, code="key_missing")
        raw = self._unwrap(row, "search-key")
        with self._lock:
            self._search = (row["version"], raw)
        return raw

    def drop_caches(self, subject: str | None = None) -> None:
        """Forget unwrapped keys: all of them, or only the derived keys of one subject."""
        with self._lock:
            if subject is None:
                self._data_keys.clear()
                self._search = None
                self._ciphers.clear()
                self._current = None
            else:
                for k in [k for k in self._ciphers if k[1] == subject]:
                    del self._ciphers[k]

    # ------------------------------------------------------------------ subjects

    def _salt(self, subject: str, *, create: bool) -> bytes:
        with closing(self.connect()) as conn:
            row = conn.execute("select salt, erased_at from subjects where subject=?", (subject,)).fetchone()
            if row is None:
                if not create:
                    raise KeyringError("No key for this content is in this workspace's keyring", status=409, code="key_missing")
                conn.execute("insert or ignore into subjects (subject, salt, created_at) values (?, ?, ?)", (subject, os.urandom(DATA_KEY_BYTES), now_iso()))
                conn.commit()
                row = conn.execute("select salt, erased_at from subjects where subject=?", (subject,)).fetchone()
        if row["erased_at"]:
            raise Erased()
        return bytes(row["salt"])

    def cipher(self, version: int, subject: str, *, create: bool) -> AESGCM:
        """AES-GCM of HKDF(data key `version`, salt = the subject's salt, info = subject). Raises Erased for an erased subject."""
        key = (version, subject)
        now = time.monotonic()
        with self._lock:
            hit = self._ciphers.get(key)
            if hit is not None and now - hit[1] < SUBJECT_TTL_SECONDS:
                self._ciphers.move_to_end(key)
                return hit[0]
        if hit is not None:  # expired: another process may have erased the subject since
            with closing(self.connect()) as conn:
                row = conn.execute("select erased_at from subjects where subject=?", (subject,)).fetchone()
            if row is None or row["erased_at"]:
                self.drop_caches(subject)
                if row is not None:
                    raise Erased()
            else:
                with self._lock:
                    self._ciphers[key] = (hit[0], now)
                    self._ciphers.move_to_end(key)
                return hit[0]
        salt = self._salt(subject, create=create)
        derived = HKDF(algorithm=hashes.SHA256(), length=DATA_KEY_BYTES, salt=salt, info=subject.encode()).derive(self.data_key(version))
        made = AESGCM(derived)
        with self._lock:
            self._ciphers[key] = (made, now)
            self._ciphers.move_to_end(key)
            while len(self._ciphers) > SUBJECT_CACHE_MAX:
                self._ciphers.popitem(last=False)
        return made

    def erase_subject(self, subject: str, actor: str) -> dict[str, bool]:
        """Crypto-erase: delete the salt, leave a tombstone, log it. Idempotent."""
        with self._tx() as conn:
            row = conn.execute("select erased_at, created_at from subjects where subject=?", (subject,)).fetchone()
            if row is not None and row["erased_at"]:
                return {"erased": True, "already": True}
            ts = now_iso()
            conn.execute("delete from subjects where subject=?", (subject,))
            conn.execute("insert into subjects (subject, salt, created_at, erased_at) values (?, x'', ?, ?)", (subject, row["created_at"] if row else ts, ts))
            conn.execute("insert into erase_log (subject, actor, ts, subjects) values (?, ?, ?, 1)", (subject, actor, ts))
        self._checkpoint()
        self.drop_caches(subject)
        return {"erased": True, "already": False}

    def erased_count(self) -> int:
        with closing(self.connect()) as conn:
            return conn.execute("select count(*) from subjects where erased_at is not null").fetchone()[0]

    def subject_count(self) -> int:
        with closing(self.connect()) as conn:
            return conn.execute("select count(*) from subjects where erased_at is null").fetchone()[0]

    # ------------------------------------------------------------------ data key lifecycle

    def add_data_key(self) -> int:
        """Create data key version max+1 and make it the sealing key. Returns the version."""
        with self._tx() as conn:
            version = (conn.execute("select max(version) from data_keys").fetchone()[0] or 0) + 1
            w = self._wrap(os.urandom(DATA_KEY_BYTES), "data-key", version)
            conn.execute("insert into data_keys (version, wrapped, provider, key_ref, state, created_at) values (?, ?, ?, ?, 'active', ?)",
                         (version, w.blob, w.provider, w.key_ref, now_iso()))
        with self._lock:
            self._current = None
        return version

    def retire_data_key(self, version: int) -> bool:
        """Mark a version retired (kept: backups taken before the rotation still need it). Returns whether the state changed."""
        with self._tx() as conn:
            row = conn.execute("select state from data_keys where version=?", (version,)).fetchone()
            if row is None:
                raise KeyringError(f"Data key version {version} does not exist", status=404, code="key_missing")
            if row["state"] == STATE_RETIRED:
                return False
            newest = conn.execute("select max(version) from data_keys where state='active'").fetchone()[0]
            if version == newest:
                raise KeyringError("The key that seals new content cannot be retired", status=409, code="key_in_use")
            conn.execute("update data_keys set state='retired', retired_at=? where version=?", (now_iso(), version))
        return True

    def get_meta(self, key: str) -> Any:
        with closing(self.connect()) as conn:
            row = conn.execute("select value from meta where key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None

    def set_meta(self, key: str, value: Any) -> None:
        with self._tx() as conn:
            conn.execute("insert into meta (key, value) values (?, ?) on conflict(key) do update set value=excluded.value", (key, json.dumps(value)))

    # ------------------------------------------------------------------ re-wrapping (master rotation, provider switch)

    def stale_count(self, provider: KeyProvider) -> int:
        """How many wrapped keys are not wrapped by `provider`'s current master key."""
        ref = provider.current_ref()
        with closing(self.connect()) as conn:
            n = 0
            for table in ("data_keys", "search_keys"):
                n += conn.execute(f"select count(*) from {table} where provider != ? or key_ref != ?", (provider.id, ref)).fetchone()[0]  # noqa: S608 - fixed names
        return n

    def refs_in_use(self) -> set[tuple[str, str]]:
        with closing(self.connect()) as conn:
            return {(r["provider"], r["key_ref"]) for t in ("data_keys", "search_keys") for r in conn.execute(f"select provider, key_ref from {t}")}  # noqa: S608

    def rewrap(self, provider: KeyProvider, *, force: bool = False) -> int:
        """Wrap every key that `provider`'s current master key does not wrap yet (all of them with `force`, for a provider switch), in ONE transaction.
        Content is not touched. Returns how many keys changed; a second call finds nothing to do and returns 0."""
        ref = provider.current_ref()
        changed = 0
        with self._tx() as conn:
            for table, purpose in (("data_keys", "data-key"), ("search_keys", "search-key")):
                where = "1=1" if force else "provider != ? or key_ref != ?"
                for row in conn.execute(f"select * from {table} where {where}", () if force else (provider.id, ref)).fetchall():  # noqa: S608
                    w = self._wrap(self._unwrap(row, purpose), purpose, row["version"], provider)
                    conn.execute(f"update {table} set wrapped=?, provider=?, key_ref=? where version=?", (w.blob, w.provider, w.key_ref, row["version"]))  # noqa: S608
                    changed += 1
        return changed

    # ------------------------------------------------------------------ whole key set (recovery bundle, environment clone)

    def export_material(self) -> dict[str, Any]:
        """Every key in the clear plus subject salts and tombstones. Holds key material: callers encrypt it at once."""
        with closing(self.connect()) as conn:
            dks = [{"version": r["version"], "key": b64(self._unwrap(r, "data-key")), "state": r["state"], "created_at": r["created_at"], "retired_at": r["retired_at"]}
                   for r in conn.execute("select * from data_keys order by version")]
            sks = [{"version": r["version"], "key": b64(self._unwrap(r, "search-key")), "created_at": r["created_at"]}
                   for r in conn.execute("select * from search_keys order by version")]
            subjects = [{"subject": r["subject"], "salt": b64(bytes(r["salt"])), "created_at": r["created_at"], "erased_at": r["erased_at"]}
                        for r in conn.execute("select * from subjects order by subject")]
        return {"workspace": self.workspace, "data_keys": dks, "search_keys": sks, "subjects": subjects}

    def import_material(self, material: dict[str, Any], *, replace: bool) -> dict[str, int]:
        """Merge exported keys into this keyring in ONE transaction. Rules: a version present on both sides must hold the same key; without `replace` every local
        version must also be in `material` (the incoming set is a superset), otherwise nothing is written and KeyringError 409 is raised. Erasure wins: a subject
        erased on either side ends up erased. Returns what was added."""
        incoming_dk = {k["version"]: k for k in material["data_keys"]}
        incoming_sk = {k["version"]: k for k in material["search_keys"]}
        added = {"data_keys": 0, "search_keys": 0, "subjects": 0, "erased": 0}
        with self._tx() as conn:
            local_dk = {r["version"]: r for r in conn.execute("select * from data_keys")}
            local_sk = {r["version"]: r for r in conn.execute("select * from search_keys")}
            if replace:
                for t in ("data_keys", "search_keys", "subjects"):
                    conn.execute(f"delete from {t}")  # noqa: S608
                local_dk, local_sk = {}, {}
            else:
                for local, inc, purpose in ((local_dk, incoming_dk, "data-key"), (local_sk, incoming_sk, "search-key")):
                    for v, row in local.items():
                        if v not in inc:
                            raise KeyringError("This workspace already has keys that are not in the bundle; import refused", status=409, code="key_set_conflict")
                        if self._unwrap(row, purpose) != base64.b64decode(inc[v]["key"]):
                            raise KeyringError("This workspace already has different keys for the same versions; import refused", status=409, code="key_set_conflict")
            for v, k in incoming_dk.items():
                if v not in local_dk:
                    w = self._wrap(base64.b64decode(k["key"]), "data-key", v)
                    conn.execute("insert into data_keys (version, wrapped, provider, key_ref, state, created_at, retired_at) values (?, ?, ?, ?, ?, ?, ?)",
                                 (v, w.blob, w.provider, w.key_ref, k["state"], k["created_at"], k.get("retired_at")))
                    added["data_keys"] += 1
                elif local_dk[v]["state"] != k["state"] and k["state"] == STATE_RETIRED:
                    conn.execute("update data_keys set state='retired', retired_at=? where version=?", (k.get("retired_at") or now_iso(), v))
            for v, k in incoming_sk.items():
                if v not in local_sk:
                    w = self._wrap(base64.b64decode(k["key"]), "search-key", v)
                    conn.execute("insert into search_keys (version, wrapped, provider, key_ref, created_at) values (?, ?, ?, ?, ?)", (v, w.blob, w.provider, w.key_ref, k["created_at"]))
                    added["search_keys"] += 1
            for s in material["subjects"]:
                row = conn.execute("select erased_at from subjects where subject=?", (s["subject"],)).fetchone()
                if s["erased_at"]:
                    if row is None or not row["erased_at"]:
                        conn.execute("delete from subjects where subject=?", (s["subject"],))
                        conn.execute("insert into subjects (subject, salt, created_at, erased_at) values (?, x'', ?, ?)", (s["subject"], s["created_at"], s["erased_at"]))
                        added["erased"] += 1
                elif row is None:
                    conn.execute("insert into subjects (subject, salt, created_at) values (?, ?, ?)", (s["subject"], base64.b64decode(s["salt"]), s["created_at"]))
                    added["subjects"] += 1
        self.drop_caches()
        self._checkpoint()
        return added

    def copy_from(self, source: "Keyring") -> None:
        """Make this keyring a copy of `source` with every key re-wrapped under THIS workspace's context (environment clone): same data keys and salts, so the
        cloned ciphertext opens, but a wrapped key copied out of either keyring is useless in the other. Replaces whatever this keyring held; atomic."""
        material = source.export_material()
        with closing(source.connect()) as sconn:
            log = [tuple(r) for r in sconn.execute("select subject, actor, ts, subjects from erase_log order by id")]
        self.import_material(material, replace=True)
        with self._tx() as conn:
            conn.execute("delete from erase_log")
            conn.executemany("insert into erase_log (subject, actor, ts, subjects) values (?, ?, ?, ?)", log)

    def delete_files(self) -> None:
        self.drop_caches()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{self.path}{suffix}").unlink(missing_ok=True)
        self._ready = False


# ---------------------------------------------------------------------- module level: the keyring of the active environment

def for_slug(slug: str | None) -> Keyring:
    """The (process wide) Keyring object of an environment; the control plane uses this for environments it does not serve."""
    key = (slug, os.environ.get("LAKEHOUSE_CONTROL_DIR"), os.environ.get("LAKEHOUSE_HOME"))
    with _ACTIVE_CACHE_LOCK:
        kr = _active_cache.get(key)
        if kr is None:
            kr = _active_cache[key] = Keyring(slug)
        return kr


def active() -> Keyring:
    return for_slug(env_slug())


def all_slugs() -> list[str | None]:
    """Every environment that has a keyring file (None is the plain single-workspace run, named `default`)."""
    out: list[str | None] = []
    for p in sorted(protect_dir().glob("*.sqlite")):
        out.append(None if p.stem == DEFAULT_WORKSPACE else p.stem)
    return out


def connect() -> sqlite3.Connection:
    return active().connect()


def current_version() -> int:
    return active().current_version()


def data_key_versions() -> list[int]:
    return active().data_key_versions()


# ---------------------------------------------------------------------- environment lifecycle (called by the control plane, which serves no environment itself)

def clone_keyring(source_slug: str, new_slug: str) -> bool:
    """A new environment cloned from (or restored from a backup of) `source_slug` gets a copy of its keys, re-wrapped under the new workspace context, so the
    copied ciphertext opens there. Call it AFTER the data was copied: keys only ever grow, so the copy then covers every sealed row. False when the source never
    sealed anything (it has no keyring)."""
    source = for_slug(source_slug)
    if not source.exists():
        return False
    for_slug(new_slug).copy_from(source)
    return True


def delete_keyring(slug: str) -> None:
    """Remove an environment's keyring (its content can never be read again). Safe when there is none."""
    for_slug(slug).delete_files()
