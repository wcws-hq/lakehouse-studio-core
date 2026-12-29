// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Select, type SelectOption } from "@/components/shell";
import type { HostCapabilities, JobTarget } from "@/components/cloud/types";
import { FormRow } from "./FormRow";
import { isServerless } from "./computeTarget";
import type { HostRunOn, Meta, RunOn, Task } from "./types";

type RemoteTask = Extract<Task, { type: "dbt" | "sql" | "shell" | "python" }>;

/** What the task needs that the host lacks, or null when the host can run it. */
function shortfall(task: RemoteTask, caps: HostCapabilities): string | null {
  if (task.type === "dbt") return caps.dbt ? null : "dbt is not installed";
  if (task.type === "sql") return caps.duckdb || caps.postgres ? null : "neither DuckDB nor PostgreSQL is installed";
  return caps.shell && caps.ready ? null : (caps.reason ?? "host is not ready");
}

/** Engine to use on a host: keep the current one when the host offers it, else the first the host offers. */
function hostEngine(current: string | null, caps: HostCapabilities): string | null {
  if ((current === "duckdb" && caps.duckdb) || (current === "postgres" && caps.postgres)) return current;
  return caps.duckdb ? "duckdb" : caps.postgres ? "postgres" : null;
}

function engineOptions(caps: HostCapabilities | undefined): SelectOption[] {
  return [
    { value: "duckdb", label: "DuckDB", disabled: caps ? !caps.duckdb : false, description: caps && !caps.duckdb ? "Not installed on this host" : undefined },
    { value: "postgres", label: "PostgreSQL", disabled: caps ? !caps.postgres : false, description: caps && !caps.postgres ? "Not installed on this host" : undefined },
  ];
}

const POOL_PREFIX = "pool:";

/** The Compute field (this server, a registered host or a serverless pool) and the dbt target or SQL engine that depends on it. */
export function RunOnFields({ task, hosts, pools, localEngines, onChange }: {
  task: RemoteTask; hosts: JobTarget[]; pools: Meta["serverless_pools"]; localEngines: string[]; onChange: (t: Task) => void;
}) {
  const runOn: RunOn | null = task.config.run_on ?? null;
  const serverless = isServerless(runOn);
  const hostRunOn: HostRunOn | null = runOn && !isServerless(runOn) ? runOn : null;
  const host = hostRunOn ? hosts.find((h) => h.id === hostRunOn.host) : undefined;
  const pool = serverless ? pools.find((p) => p.id === runOn.serverless) : undefined;
  const shell = task.type === "shell";
  const missing = host ? shortfall(task, host.capabilities) : null;
  const gone = (hostRunOn && !host) || (serverless && !pool);
  const current = serverless ? POOL_PREFIX + runOn.serverless : hostRunOn?.host ?? "";

  function withRunOn(run_on: RunOn | null): Task {
    return { ...task, config: { ...task.config, run_on } } as Task;
  }
  function choose(value: string) {
    if (value.startsWith(POOL_PREFIX)) {
      const next = withRunOn({ serverless: value.slice(POOL_PREFIX.length), dbt_target: null });
      onChange(next.type === "sql" ? { ...next, config: { ...next.config, engine: "duckdb" } } : next);
      return;
    }
    const target = hosts.find((h) => h.id === value);
    const next = withRunOn(target ? { host: value, dbt_target: null } : null);
    if (next.type !== "sql") { onChange(next); return; }
    const engine = target ? hostEngine(next.config.engine, target.capabilities) : next.config.engine && localEngines.includes(next.config.engine) ? next.config.engine : null;
    onChange({ ...next, config: { ...next.config, engine } });
  }

  const options: SelectOption[] = [
    ...(shell ? [] : [{ value: "", label: "This server", description: "Runs inside the Lakehouse Studio backend" }]),
    ...(gone ? [{ value: current, label: `Unknown ${serverless ? "serverless pool" : "host"} (${serverless ? runOn.serverless : hostRunOn?.host})` }] : []),
    ...hosts.map((h) => {
      const lacks = shortfall(task, h.capabilities);
      return { value: h.id, label: h.name, description: lacks ? `Unavailable: ${lacks}` : "SSH host", disabled: !!lacks && hostRunOn?.host !== h.id };
    }),
    ...pools.map((p) => ({ value: POOL_PREFIX + p.id, label: `Serverless: ${p.name}`, description: `Starts a ${p.kind === "local" ? "local " : ""}worker when the task runs and scales to zero when idle` })),
  ];

  return (
    <>
      <FormRow label="Compute" required hint={missing ? `${host?.name}: ${missing}.` : shell ? "Shell commands run on a host over SSH or on a serverless pool." : undefined}>
        <Select<string> className="w-full" value={current} onChange={choose} options={options} placeholder="Select a host or pool" invalid={!!missing || !!gone} />
        {shell && hosts.length === 0 && pools.length === 0 && (
          <div className="mt-1 text-[12px] text-[var(--muted)]">No hosts or pools are available. Register a host under <Link href="/compute/clouds" className="text-[var(--link)] hover:underline">Cloud connections</Link> or create a pool under <Link href="/compute/serverless" className="text-[var(--link)] hover:underline">Serverless</Link>.</div>
        )}
        {gone && <div className="mt-1 text-[12px] text-[var(--err)]">This {serverless ? "pool" : "host"} is no longer available. Pick another one{shell ? "" : " or run on this server"}.</div>}
      </FormRow>

      {hostRunOn && task.type === "dbt" && (
        <FormRow label="dbt target" hint="Which dbt target the command builds into on the host.">
          <Select<string> className="w-full" value={hostRunOn.dbt_target ?? ""} placeholder="Default"
            onChange={(v) => onChange(withRunOn({ host: hostRunOn.host, dbt_target: v === "duckdb" || v === "postgres" ? v : null }))}
            options={[{ value: "", label: "Default" }, ...engineOptions(host?.capabilities)]} />
        </FormRow>
      )}

      {serverless && (task.type === "dbt" || task.type === "sql") && (
        <FormRow label={task.type === "dbt" ? "dbt target" : "Engine"} hint="Serverless workers build into their own DuckDB database, which stays with the cluster until it is deleted.">
          <Select<string> className="w-full" value="duckdb" onChange={() => undefined} disabled options={[{ value: "duckdb", label: "DuckDB on the worker" }]} />
        </FormRow>
      )}

      {task.type === "sql" && !serverless && (
        <FormRow label="Engine" required={!!runOn} hint={runOn ? "Engines installed on the selected host." : undefined}>
          <Select<string> className="w-full" value={task.config.engine ?? ""} placeholder="Select an engine"
            onChange={(v) => onChange({ ...task, config: { ...task.config, engine: v || null } })}
            options={runOn ? engineOptions(host?.capabilities) : [{ value: "", label: "Default engine" }, ...localEngines.map((e) => ({ value: e, label: e }))]} />
        </FormRow>
      )}
    </>
  );
}
