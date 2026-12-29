// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Table, toast, type Column } from "@/components/shell";
import LimitInput, { type LimitValue } from "./LimitInput";
import type { KindInfo, Limits, QuotaConfig } from "./types";

type Draft = Record<string, LimitValue>;

const same = (a: Limits, b: Draft, kinds: KindInfo[]) => kinds.every((k) => (a[k.id] ?? null) === (b[k.id] ?? null));

/** Workspace limits and the default limit for each person. A kind without a number has no limit. */
export default function LimitsTab({ config, onSaved }: { config: QuotaConfig; onSaved: () => void }) {
  const [workspace, setWorkspace] = useState<Draft>(config.workspace);
  const [perUser, setPerUser] = useState<Draft>(config.user_default);
  const [rev, setRev] = useState(0);
  const [busy, setBusy] = useState(false);
  const invalid = Object.values(workspace).concat(Object.values(perUser)).some((v) => v === undefined);
  const dirty = !same(config.workspace, workspace, config.kinds) || !same(config.user_default, perUser, config.kinds);

  async function save() {
    setBusy(true);
    const clean = (d: Draft, scope: "workspace" | "user") => Object.fromEntries(config.kinds.filter((k) => k.scopes.includes(scope)).map((k) => [k.id, d[k.id] ?? null]));
    try {
      await api("/api/quotas", { method: "PUT", body: JSON.stringify({ workspace: clean(workspace, "workspace"), user_default: clean(perUser, "user") }) });
      toast.success("Limits saved");
      onSaved();
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  function reset() {
    setWorkspace(config.workspace);
    setPerUser(config.user_default);
    setRev((r) => r + 1);
  }

  const columns: Column<KindInfo>[] = [
    { key: "quota", header: "Quota", width: "34%", cell: (k) => (
      <div className="min-w-0 py-1">
        <div className="font-semibold">{k.label}</div>
        <div className="whitespace-normal pr-4 text-[12px] leading-4 text-[var(--muted)]">{k.description}</div>
      </div>
    ) },
    { key: "workspace", header: "Whole workspace", cell: (k) => (
      <LimitInput unit={k.unit} label={`${k.label}, whole workspace`} value={config.workspace[k.id] ?? null} onChange={(v) => setWorkspace((d) => ({ ...d, [k.id]: v }))} />
    ) },
    { key: "user", header: "Each person", cell: (k) => (
      k.scopes.includes("user")
        ? <LimitInput unit={k.unit} label={`${k.label}, each person`} value={config.user_default[k.id] ?? null} onChange={(v) => setPerUser((d) => ({ ...d, [k.id]: v }))} />
        : <span className="text-[var(--muted)]">Workspace only</span>
    ) },
  ];

  return (
    <div>
      <p className="mb-4 max-w-[760px] leading-5 text-[var(--muted)]">
        Leave a field empty for no limit. A workspace limit counts everyone together, administrators included. A per-person limit is each person&apos;s own share and can be
        replaced for one person on the Per-user overrides tab. Days are UTC and reset at 00:00 UTC.
      </p>
      {/* Rows hold unit pickers, so the cells must not clip the menus. */}
      <Table className="[&_table]:min-w-[760px] [&_td]:overflow-visible [&_td]:whitespace-normal [&_td]:py-2" columns={columns} rows={config.kinds} rowKey={(k) => `${k.id}:${rev}`} />
      <div className="mt-5 flex flex-wrap items-center gap-2">
        <Button variant="primary" loading={busy} disabled={!dirty || invalid} onClick={() => void save()}>Save limits</Button>
        <Button disabled={busy || !dirty} onClick={reset}>Discard changes</Button>
        {invalid && <span className="text-[var(--err)]">Enter a number greater than zero, or clear the field.</span>}
      </div>
    </div>
  );
}
