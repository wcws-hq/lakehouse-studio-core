# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A run of a database pipeline: one design for 10 rows or billions, 1 table or 10,000.

The pipeline's tables are tasks in the task store (`stores/ingest.py`). A pass over the pipeline (a generation) gives each table a plan (`plan.py`: incremental or full, where
reading starts, which key ranges) and each plan one or more chunks. The run takes chunks a few at a time (how many is `adaptive.Controller`'s level), reads them in parallel with
dlt into Parquet staging, and writes each chunk to the target in one all-or-nothing step (`sink.commit`) before the next group is read, so staged-but-uncommitted data never
grows past one group (and a group is capped by `STAGE_BUDGET_BYTES`). A chunk that is committed is done for the pass: a run that failed, was cancelled or was killed is
resumed by the next one, which skips what is done and continues the rest. A table that fails is recorded and named while the others go on.

Why it is safe to repeat: every write carries a commit id that the target records in the same transaction as the rows (`sink.py` says what each engine gives), so a chunk
whose commit succeeded but whose record in the task store was lost is found in the target and not written again; a split table is rebuilt in a hidden table and swapped in at
the end, so readers never see it half-finished; merge is idempotent by key.

dlt extracts and stages (schema, types, Parquet); what a table has already read is kept in the task store, not in dlt's state, which is why dlt runs here are throw-away: each
group has its own working directory that is removed afterwards.
"""
import json
import math
import shutil
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app import retry
from app.ingest import adaptive, paths, results, sink, sources
from app.ingest import plan as planning
from app.ingest.errors import Cancelled, IngestError, PartialLoad, first_line
from app.ingest.models import normalize_name, parse_source
from app.stores import ingest as store

STAGE_BUDGET_BYTES = 4 * 1024**3  # staged Parquet waiting for its commit never exceeds this (one chunk is always allowed, however large)
GROUP_TRIES = 3
SINGLE_TRIES = 2
COMMIT_TRIES = 3
LOGGED_NOTES = 50  # notes about how a table is read (no primary key, no cursor...) are logged for this many tables; the tables view shows every one


@dataclass
class Options:
    """What the person who started a run asked for. A full reload starts a new pass and rebuilds every table; it is spent once the pass has begun, and so is a scheduled run's new pass, so a retry
    of the same run resumes that pass instead of starting another. Retry failed tables works only on the tables that failed. `continue_failed` (a person's run) finishes the tables that
    failed in the last pass instead of starting a new pass; a scheduled run does not, so that a table that keeps failing never keeps the others from being refreshed."""
    full_reload: bool = False
    retry_failed: bool = False
    continue_failed: bool = True


def _specs(src: dict[str, Any], prefix: str):
    for t in src["tables"]:
        yield {"table": prefix + normalize_name(t["name"]), "source": t["name"], "schema": t.get("schema_name"), "sig": planning.signature(t)}


def _legacy_value(raw: Any) -> Any:
    """A cursor value as dlt wrote it in its state file: numbers as they are, dates as text behind one private-use character."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw[1:] if raw and 0xF000 <= ord(raw[0]) <= 0xF0FF else raw
        for parse in (datetime.fromisoformat, date.fromisoformat):
            try:
                return parse(text)
            except ValueError:
                continue
    return None


def _legacy_marks(pdir: Path, pipeline_id: int, src: dict[str, Any], prefix: str) -> dict[str, Any]:
    """High-water marks from the dlt state of a pipeline that ran before tasks existed (its incremental cursors), so the first run with tasks continues from there instead
    of reading the table again (which would add every row a second time in append mode)."""
    for root in (pdir / "backup" / "dlt", pdir / "dlt"):
        state = root / f"ingest_{pipeline_id}" / "state.json"
        if state.is_file():
            break
    else:
        return {}
    try:
        resources = next(iter(json.loads(state.read_text()).get("sources", {}).values()), {}).get("resources", {})
    except (OSError, ValueError, AttributeError):
        return {}
    out: dict[str, Any] = {}
    for t in src["tables"]:
        cursor = t.get("cursor")
        value = _legacy_value(resources.get(t["name"], {}).get("incremental", {}).get(cursor, {}).get("last_value")) if cursor else None
        if value is not None:
            out[prefix + normalize_name(t["name"])] = planning.encode(value)
    return out


class _Run:
    def __init__(self, p: dict[str, Any], run_id: int, log: list[str], cancel: Any, options: Options) -> None:
        self.src = parse_source("database", p["source"])  # a pipeline saved before a setting existed gets its default
        self.p, self.pid, self.run_id, self.log, self.cancel, self.options = p, p["id"], run_id, log, cancel, options
        tgt = p["target"]
        self.engine, self.schema, self.mode, self.prefix = tgt["engine"], tgt["schema_name"], tgt["mode"], tgt["prefix"]
        self.index = {self.prefix + normalize_name(t["name"]): t for t in self.src["tables"]}  # references to the configured tables, not copies
        self.ctl = adaptive.Controller(self.src["max_parallel"])
        self.pdir = paths.pipeline_dir(self.pid)
        self.stage, self.work = self.pdir / "stage", self.pdir / "work"
        self.gen, self.rebuild = 0, False
        self.total = self.processed = self.rows = self.groups = self.step = 0
        self.failed = 0
        self.failed_head: list[tuple[str, str]] = []
        self.failed_tables: set[str] = set()
        self.verified: set[str] = set()
        self.noted = 0
        self.results: dict[str, sink.TableResult] = {}
        self.began = time.monotonic()

    # ---------- log ----------

    def say(self, text: str) -> None:
        self.log.append(f"[{results.stamp()}] {text}")

    def _level(self) -> str:
        return f"concurrency {self.ctl.level} (peak {self.ctl.peak}, ceiling {self.ctl.ceiling})"

    def _processed(self) -> None:
        self.processed += 1
        if self.processed % self.step == 0 or self.processed == self.total:
            rate = self.rows / max(time.monotonic() - self.began, 0.001)
            self.say(f"read {self.processed} of {self.total} tables ({self.rows:,} rows, {rate:,.0f} rows/s), {self._level()}")

    # ---------- the pass ----------

    def begin(self) -> None:
        for d in (self.stage, self.work):  # whatever a run that died left
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)
        info = store.begin_pass(self.pid, self.run_id, _specs(self.src, self.prefix), full_reload=self.options.full_reload, retry_failed=self.options.retry_failed,
                                continue_failed=self.options.continue_failed, seeds=_legacy_marks(self.pdir, self.pid, self.src, self.prefix))
        self.options.full_reload, self.options.continue_failed = False, True  # the pass has begun: a retry of this run resumes it
        self.gen, self.rebuild, self.total = info["generation"], info["rebuild"], info["queued"]
        self.step = max(1, math.ceil(self.total / 100))  # a 10,000 table pipeline does not write 10,000 progress lines
        for old in ("dlt", "backup"):  # dlt's own incremental state: its marks were taken over above, and nothing reads it any more
            shutil.rmtree(self.pdir / old, ignore_errors=True)
        if info["resumed"]:
            self.say(f"pass {self.gen} of this database pipeline resumed: {info['done']} of {len(self.index)} tables are already done, {self.total} to go")
        else:
            self.say(f"pass {self.gen}: {self.total} tables{', full reload (every table is rebuilt from the source)' if self.rebuild else ''}; reads {self.ctl.level} chunks at once "
                     f"to start and may grow to {self.ctl.ceiling}")
        for name in info["reset"][:LOGGED_NOTES]:
            self.say(f"{name}: its source, cursor or key changed, so it starts over from the beginning")
        try:
            for name, plan in info["removed"]:
                if plan and plan.get("build"):
                    sink.drop_table(self.engine, self.schema, plan["build"])
            if not info["resumed"]:
                sink.forget_commits(self.engine, self.schema, self.pid, self.gen)
        except IngestError as e:
            self.say(f"could not clean up what earlier passes left in the target: {first_line(e)}")
        store.set_concurrency(self.pid, self.ctl.level, self.ctl.peak, self.ctl.ceiling)

    def loop(self) -> None:
        while True:
            if self.cancel.is_set():
                raise Cancelled
            engine = sources.database_engine(self.src, self.ctl.level)
            try:
                units = self._take(engine, self.ctl.level)
                if not units:
                    if self.cancel.is_set():
                        raise Cancelled
                    return
                self._process(engine, units)
            finally:
                engine.dispose()
            store.set_concurrency(self.pid, self.ctl.level, self.ctl.peak, self.ctl.ceiling)

    def _take(self, engine: Any, level: int) -> list[dict[str, Any]]:
        """Up to `level` chunks to read now, already marked as running. Planning a table happens here, one at a time, on the pool the group will read with."""
        units: list[dict[str, Any]] = []
        size = 0
        while len(units) < level and not self.cancel.is_set():
            unfinished = store.next_unfinished(self.pid, self.run_id)
            if unfinished is not None:
                self._complete(unfinished["table"], unfinished["plan"])
                continue
            found = store.next_chunks(self.pid, self.run_id, level - len(units))
            if not found:
                task = store.next_unplanned(self.pid, self.run_id)
                if task is None:
                    break
                self._plan(engine, task)
                continue
            lost: set[str] = set()
            full = False
            for u in found:
                if u["table"] in lost:
                    continue
                if u["plan"]["build"] and u["chunks_done"] > 0 and u["table"] not in self.verified:
                    self.verified.add(u["table"])
                    if not self._build_kept(u):
                        lost.add(u["table"])
                        continue
                if units and size + u["plan"]["chunk_bytes"] > STAGE_BUDGET_BYTES:
                    full = True  # backpressure: what is staged must be committed before more is read
                    break
                store.start_chunks(self.pid, [u])  # claimed now: the next look for chunks must not find it again
                units.append(u)
                size += u["plan"]["chunk_bytes"]
            if full:
                break
        return units

    def _build_kept(self, u: dict[str, Any]) -> bool:
        """A split table that resumes with chunks already in its hidden build table must still have that table: without it the swap would publish a table missing those rows."""
        try:
            if sink.table_exists(self.engine, self.schema, u["plan"]["build"]):
                return True
        except IngestError as e:
            self._fail_table(u["table"], e)
            return False
        store.clear_plan(self.pid, u["table"])
        self.say(f"{u['table']}: the hidden table its finished ranges were written to is gone, so the table is read again from the start")
        return False

    def _plan(self, engine: Any, task: dict[str, Any]) -> None:
        table, t = task["table"], self.index[task["table"]]
        try:
            with engine.connect() as conn:
                probe = sources.probe(conn, self.src["dialect"], t, self.src["split_threshold_rows"])
            plan, chunks = planning.decide(t, probe, planning.decode(task["watermark"]), target_mode=self.mode, force_full=self.rebuild, threshold=self.src["split_threshold_rows"],
                                           chunk_rows=self.src["chunk_rows"], chunk_bytes=self.src["chunk_megabytes"] * 1024 * 1024)
            mode, note = plan.pop("mode"), plan.pop("note")
            if len(chunks) > 1 and (plan["reset"] or not sink.table_exists(self.engine, self.schema, table)):
                plan["build"] = sink.build_name(table)
                sink.drop_table(self.engine, self.schema, plan["build"])  # a clean start: an earlier pass may have left one
            store.plan_task(self.pid, table, mode, note, plan, chunks)
        except Exception as e:  # noqa: BLE001 - a table that cannot be planned (dropped, no permission, an odd type) is named; the others go on
            self._fail_table(table, e)
            return
        if note and self.noted < LOGGED_NOTES:
            self.noted += 1
            self.say(f"{table}: {note}")
        if len(chunks) > 1:
            self.say(f"{table}: about {plan['rows']:,} rows, read in {len(chunks)} key ranges on {plan['split']}" + (", rebuilt in a hidden table and swapped in at the end" if plan["build"] else ""))
        if plan["skip"]:
            store.finish_task(self.pid, table, "skipped", None, None)
            self._processed()

    # ---------- reading and committing a group ----------

    def _already(self, units: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Chunks an earlier attempt may have committed without recording it (the process stopped between the two): the target's markers say. Found ones are done."""
        again = {planning.commit_id(self.pid, self.gen, u["plan"], u["table"], u["chunk"]): u for u in units if u["chunk_attempts"] > 0}
        found = sink.committed(self.engine, self.schema, list(again)) if again else {}
        left = []
        for u in units:
            cid = planning.commit_id(self.pid, self.gen, u["plan"], u["table"], u["chunk"])
            if cid not in found:
                left.append(u)
                continue
            self.say(f"{u['table']} range {u['chunk']}: already committed by an earlier attempt, not read again")
            done, total = store.finish_chunk(self.pid, u["table"], u["chunk"], found[cid])
            if done >= total:
                self._complete(u["table"], u["plan"])
        return left

    def _process(self, engine: Any, units: list[dict[str, Any]]) -> None:
        try:
            units = self._already(units)
        except IngestError as e:
            for u in units:
                self._fail_chunk(u, e)
            return
        if units:
            self._read_commit(engine, units, GROUP_TRIES)

    def _read_group(self, engine: Any, units: list[dict[str, Any]]) -> tuple[Path, float]:
        self.groups += 1
        gdir, wdir = self.stage / f"g{self.groups}", self.work / f"g{self.groups}"
        jobs = [(self.index[u["table"]], u["plan"], planning.decode(u["lo"]), planning.decode(u["hi"]), f"u{i}") for i, u in enumerate(units)]
        began = time.monotonic()
        try:
            sources.extract_chunks(engine, jobs, wdir, gdir, paths.DATASET)
        except BaseException:
            shutil.rmtree(gdir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(wdir, ignore_errors=True)
        return gdir, time.monotonic() - began

    def _read_commit(self, engine: Any, units: list[dict[str, Any]], tries: int) -> None:
        """Reads the chunks of one group, then commits them one by one. A temporary failure of the read (a timeout, a lost connection) halves the concurrency and is retried
        with a pause; a failure that is not temporary, or one that keeps happening, reads the chunks one by one so the one that fails is named and the others still load."""
        gdir, seconds, err = None, 0.0, None
        for n in range(1, tries + 1):
            try:
                gdir, seconds = self._read_group(engine, units)
                break
            except Exception as e:  # noqa: BLE001 - classified below; what is not temporary falls back to one chunk at a time
                err = e
                if retry.classify(e) != "transient":
                    break
                self.ctl.failed()
                if n == tries or self.cancel.is_set():
                    break
                pause = min(2 ** n, 20)
                names = ", ".join(sorted({u["table"] for u in units})[:5])
                self.say(f"reading {names} failed ({first_line(e)}); retrying in {pause}s (try {n + 1} of {tries}), {self._level()}")
                time.sleep(pause)
                if len(units) > self.ctl.level:
                    for i in range(0, len(units), self.ctl.level):
                        self._read_commit(engine, units[i:i + self.ctl.level], tries - n)
                    return
        if gdir is None:
            if len(units) == 1:
                self._fail_chunk(units[0], err)  # type: ignore[arg-type]
                return
            self.say(f"a group of {len(units)} chunks failed ({first_line(err)}); reading them one by one")  # type: ignore[arg-type]
            for u in units:
                self._read_commit(engine, [u], SINGLE_TRIES)
            return
        for i, u in enumerate(units):
            self._commit(u, gdir / paths.DATASET / f"u{i}", seconds)
        shutil.rmtree(gdir, ignore_errors=True)

    def _commit(self, u: dict[str, Any], files_dir: Path, seconds: float) -> None:
        table = u["table"]
        if table in self.failed_tables:  # another chunk of it failed: it stays failed for this run, and this chunk is left for the next
            store.reset_chunk(self.pid, table, u["chunk"])
            return
        try:
            rows = self._write(u, files_dir)
        except Exception as e:  # noqa: BLE001 - one table's failed write is named; the others go on
            self._fail_chunk(u, e)
            return
        finally:
            shutil.rmtree(files_dir, ignore_errors=True)
        done, total = store.finish_chunk(self.pid, table, u["chunk"], rows)
        event = self.ctl.healthy(seconds, rows)
        if event == "grew":
            self.say(f"reading is healthy: {self._level()}")
        elif event == "slow":
            self.say(f"{table} range {u['chunk']} took {seconds:.1f}s, more than 3 times the median: {self._level()}")
        if done >= total:
            self._complete(table, u["plan"])

    def _write(self, u: dict[str, Any], files_dir: Path) -> int:
        files = sorted(files_dir.glob("*.parquet"))
        if not files:  # nothing in this range (or nothing new): there is nothing to write
            return 0
        plan, table = u["plan"], u["table"]
        st = sink.StagedTable(table, files, None, self.index[table]["primary_key"])
        how = sink.Commit(planning.commit_id(self.pid, self.gen, plan, table, u["chunk"]), plan["build"])
        for n in range(1, COMMIT_TRIES + 1):
            try:
                res = sink.commit(self.engine, self.schema, st, planning.commit_mode(plan, self.mode), how)
                break
            except IngestError as e:
                if isinstance(e, PartialLoad) or n == COMMIT_TRIES or retry.classify(e) != "transient" or self.cancel.is_set():
                    raise
                time.sleep(min(2 ** n, 10))
        self.rows += res.rows
        cur = self.results.get(table)
        if cur is None:
            self.results[table] = res
        else:
            cur.rows += res.rows
            have = {c["name"] for c in cur.added_columns}
            cur.added_columns += [c for c in res.added_columns if c["name"] not in have]
            cur.columns = res.columns
        return res.rows

    def _complete(self, table: str, plan: dict[str, Any]) -> None:
        """Every chunk of the table is committed: swap a rebuilt table in, record its high-water mark, and mark it done."""
        try:
            rows = store.get_task(self.pid, table)["rows_read"]
            if plan["build"]:
                swap = planning.commit_id(self.pid, self.gen, plan, table, "swap")
                swapped = sink.finish_build(self.engine, self.schema, table, plan["build"], swap, rows)
                if swapped is not None:
                    self.results[table] = swapped
                else:
                    self.results.pop(table, None)
                    if rows > 0 and not sink.committed(self.engine, self.schema, [swap]):
                        store.clear_plan(self.pid, table)
                        raise IngestError(f"The hidden table {table} was rebuilt in is gone before it was swapped in. The table is read again from the start on the next run.")
            mark = plan["high_water"]
            store.finish_task(self.pid, table, "done", mark, planning.show(planning.decode(mark)))
        except Exception as e:  # noqa: BLE001
            self._fail_table(table, e)
            return
        self._processed()

    # ---------- failures ----------

    def _fail_chunk(self, u: dict[str, Any], e: BaseException) -> None:
        store.fail_task(self.pid, u["table"], first_line(e), u["chunk"])
        self._failed(u["table"], e)

    def _fail_table(self, table: str, e: BaseException) -> None:
        store.fail_task(self.pid, table, first_line(e))
        self._failed(table, e)

    def _failed(self, table: str, e: BaseException) -> None:
        if table in self.failed_tables:
            return
        self.failed_tables.add(table)
        self.failed += 1
        if len(self.failed_head) < 10:
            self.failed_head.append((table, first_line(e)))
        if self.failed <= 20:
            self.say(f"{table} failed: {first_line(e)}")
        self._processed()

    # ---------- the run ----------

    def execute(self) -> dict[str, Any]:
        self.begin()
        try:
            self.loop()
        except Cancelled:
            store.release_running(self.pid, self.run_id, "pending", None)
            raise
        except BaseException as e:
            store.release_running(self.pid, self.run_id, "failed", first_line(e))
            raise
        finally:
            for d in (self.stage, self.work):
                shutil.rmtree(d, ignore_errors=True)
            written = [r for r in self.results.values() if r.action != "staged"]
            tables_out, changes = results.record(self.p, self.run_id, written, self.log)
        counts = store.task_counts(self.pid)
        self.say(f"pass {self.gen}: {counts['done']} done, {counts['skipped']} skipped, {counts['failed']} failed, {counts['pending']} not started; {self._level()}")
        if self.failed:
            shown = "; ".join(f"{name}: {why}" for name, why in self.failed_head)
            more = "; and more, see the tables view" if self.failed > len(self.failed_head) else ""
            raise IngestError(f"{self.failed} of {self.total} tables failed ({shown}{more}). The other tables were loaded and are kept; fix these and use Retry failed tables, "
                              "or run again: a run resumes where this one stopped.")
        return {"rows": sum(r["rows"] for r in tables_out), "tables": tables_out, "changes": changes, "files": []}


def run(p: dict[str, Any], run_id: int, log: list[str], cancel: Any, options: Options) -> dict[str, Any]:
    """One run of a database pipeline (the access check on the target has been made). Raises IngestError naming the tables that failed, after every other table was loaded."""
    return _Run(p, run_id, log, cancel, options).execute()


def discard(p: dict[str, Any]) -> None:
    """Before a database pipeline is deleted: drops the hidden build tables and the commit markers it left in the target. Raises IngestError when the target cannot be reached;
    the caller deletes the pipeline anyway, and what is left is small and hidden (the markers table is shared by the schema's pipelines)."""
    tgt = p["target"]
    builds, committed = store.leftovers(p["id"])
    for build in builds:
        sink.drop_table(tgt["engine"], tgt["schema_name"], build)
    if committed:
        sink.forget_commits(tgt["engine"], tgt["schema_name"], p["id"], None)
