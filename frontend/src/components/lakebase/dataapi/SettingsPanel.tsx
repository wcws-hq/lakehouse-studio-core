// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Check, Toggle, useFetch } from "@/components/admin/ui";
import Notice from "@/components/compute/Notice";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { Button, Field, Input, Select, Skeleton, toast } from "@/components/shell";
import type { DataApiStatus, RoleMapping } from "./types";

const SYSTEM_SCHEMA = /^(pg_|information_schema$|lakebase_api)/;
const MAX_ROWS_LIMIT = 100_000;
const MAPPING_OPTIONS = [
  { value: "role", label: "By workspace role", description: "Everyone with the same workspace role runs as the same database role. Simple, and the right start." },
  { value: "user", label: "By person", description: "Each person runs as their own database role, which also holds all their workspace roles." },
];

/** Which schemas the API serves, how people map to database roles, the row limit and anonymous access. Saving restarts PostgREST when it has to. */
export default function SettingsPanel({ lbRef, status, onSaved }: { lbRef: string; status: DataApiStatus; onSaved: () => void }) {
  const current = status.settings;
  const schemas = useFetch<{ schemas: { name: string; tables: number }[] }>(`/api/lakebase/${lbRef}/databases/${encodeURIComponent(status.database)}/schemas`);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [mapping, setMapping] = useState<RoleMapping | null>(null);
  const [maxRows, setMaxRows] = useState<string | null>(null);
  const [anon, setAnon] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const exposed = picked ?? current.exposed_schemas;
  const rows = maxRows ?? String(current.max_rows);
  const rowsNumber = Number(rows);
  const rowsValid = Number.isInteger(rowsNumber) && rowsNumber >= 1 && rowsNumber <= MAX_ROWS_LIMIT;
  const patch = useMemo(() => {
    const p: Record<string, unknown> = {};
    if (picked && [...picked].sort().join() !== [...current.exposed_schemas].sort().join()) p.exposed_schemas = picked;
    if (mapping && mapping !== current.role_mapping) p.role_mapping = mapping;
    if (maxRows !== null && rowsValid && rowsNumber !== current.max_rows) p.max_rows = rowsNumber;
    if (anon !== null && anon !== current.allow_anon) p.allow_anon = anon;
    return p;
  }, [picked, mapping, maxRows, anon, current, rowsValid, rowsNumber]);
  const dirty = Object.keys(patch).length > 0;
  const restarts = "exposed_schemas" in patch || "max_rows" in patch || "allow_anon" in patch;

  const save = async () => {
    if (inflight.current || !dirty || !rowsValid) return;
    inflight.current = true;
    setBusy(true);
    try {
      await api(`/api/lakebase/${lbRef}/data-api/settings`, { method: "PUT", body: JSON.stringify(patch) });
      toast.success("Data API settings saved");
      setPicked(null); setMapping(null); setMaxRows(null); setAnon(null);
      onSaved();
    } catch {
      // api() already showed the reason
    } finally {
      inflight.current = false;
      setBusy(false);
    }
  };

  const names = (schemas.data?.schemas ?? []).filter((s) => !SYSTEM_SCHEMA.test(s.name));
  return (
    <Panel title="Settings" description="What the API serves and how people map to database roles."
      actions={<Button variant="primary" loading={busy} disabled={!dirty || !rowsValid} onClick={save}>Save settings</Button>}>
      <div className="flex flex-col gap-5">
        <div>
          <div className="mb-1.5 font-medium">Exposed schemas</div>
          <p className="mb-2 text-[12px] text-[var(--muted)]">PostgREST serves only these schemas of {status.database}. None is the default. Choosing a schema does not open its tables: you still enable each one below.</p>
          {schemas.error ? <FetchNotice error={schemas.error} stale={false} what="the schemas" onRetry={schemas.reload} /> : !schemas.data ? <Skeleton className="h-8 w-64" /> : names.length === 0 ? <p className="text-[var(--muted)]">This database has no schema you can expose.</p> : (
            <div className="flex flex-wrap gap-x-6 gap-y-2">
              {names.map((s) => (
                <Check key={s.name} checked={exposed.includes(s.name)} onChange={(on) => setPicked(on ? [...exposed, s.name] : exposed.filter((x) => x !== s.name))}>
                  <span className="mono">{s.name}</span> <span className="text-[12px] text-[var(--muted)]">{s.tables} {s.tables === 1 ? "table" : "tables"}</span>
                </Check>
              ))}
            </div>
          )}
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Database roles" hint={MAPPING_OPTIONS.find((o) => o.value === (mapping ?? current.role_mapping))?.description}>
            <Select aria-label="Role mapping" value={mapping ?? current.role_mapping} onChange={(v) => setMapping(v as RoleMapping)} options={MAPPING_OPTIONS} />
          </Field>
          <Field label="Most rows in one answer" hint={`1 to ${MAX_ROWS_LIMIT.toLocaleString()}. Callers page through the rest.`} error={rowsValid ? undefined : "Enter a whole number in that range."}>
            <Input type="number" min={1} max={MAX_ROWS_LIMIT} value={rows} onChange={(e) => setMaxRows(e.target.value)} invalid={!rowsValid} wrapperClassName="w-40" />
          </Field>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Toggle checked={anon ?? current.allow_anon} onChange={setAnon} label="Allow requests without a token on the local port" />
          <p className="min-w-0 flex-1 text-[12px] text-[var(--muted)]">
            Off by default. This only matters for programs on this machine that call PostgREST directly; through the workspace everyone is signed in. When on, they run as a role that can reach nothing until you grant it.
          </p>
        </div>
        {dirty && <Notice tone="info">{restarts ? "Saving restarts PostgREST for a moment. " : ""}{"role_mapping" in patch ? "A different role mapping applies from the next request." : ""}</Notice>}
      </div>
    </Panel>
  );
}
