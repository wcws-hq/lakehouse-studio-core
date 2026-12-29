// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { KeyRound, Lock, Plus, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Input, Skeleton, toast } from "@/components/shell";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { SecretReferencePicker } from "@/components/secrets/SecretReferencePicker";
import { resourceEnvName } from "./ResourceEditor";
import { MASK, isActive, type AppInfo, type EnvVar } from "./types";
import { BUILD_APPS_REASON, useCanBuildApps } from "./hooks";
import { BuildNotice } from "./parts";

const BUILT_IN = ["LAKEHOUSE_API_URL", "LAKEHOUSE_APP_ID", "LAKEHOUSE_APP_NAME", "LAKEHOUSE_APP_PORT", "LAKEHOUSE_BASE_PATH"];
const MAX_VARS = 100;
const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

type Row = { id: number; key: string; value: string; stored: boolean };

/** Why a variable name cannot be saved (the server rule), or null. */
function nameProblem(key: string, rows: Row[], self: number): string | null {
  const k = key.trim();
  if (!k) return null;
  if (!NAME.test(k)) return "Use letters, digits and underscores, not starting with a digit.";
  if (k.toUpperCase().startsWith("LAKEHOUSE_")) return "Names starting with LAKEHOUSE_ are set by Lakehouse Studio.";
  if (rows.some((r) => r.id !== self && r.key.trim() === k)) return "This name is used twice.";
  return null;
}

export function EnvTab({ app, onRestart }: { app: AppInfo; onRestart?: () => void }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [initial, setInitial] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const canBuild = useCanBuildApps();

  useEffect(() => {
    let cancelled = false;
    api<{ vars: EnvVar[] }>(`/api/apps/${app.id}/env`)
      .then((r) => {
        if (cancelled) return;
        const loaded = r.vars.map((v, i) => ({ id: i, key: v.key, value: v.value, stored: true }));
        setRows(loaded);
        setInitial(JSON.stringify(loaded.map((x) => [x.key, x.value])));
      })
      .catch((e) => { if (!cancelled) setError(errorMessage(e)); });
    return () => { cancelled = true; };
  }, [app.id]);

  const dirty = rows != null && JSON.stringify(rows.map((x) => [x.key, x.value])) !== initial;
  const invalid = rows != null && rows.some((r) => nameProblem(r.key, rows, r.id) !== null || (!r.stored && r.key.trim() === "" && r.value !== ""));
  const patch = (id: number, p: Partial<Row>) => setRows((rs) => rs && rs.map((r) => (r.id === id ? { ...r, ...p } : r)));

  async function save() {
    if (!rows || saving) return;
    setSaving(true);
    try {
      const body = { vars: rows.filter((r) => r.key.trim() || r.value).map((r) => ({ key: r.key.trim(), value: r.stored && r.value === MASK ? null : r.value })) };
      const res = await api<{ vars: EnvVar[] }>(`/api/apps/${app.id}/env`, { method: "PUT", body: JSON.stringify(body) });
      const next = res.vars.map((v, i) => ({ id: i, key: v.key, value: v.value, stored: true }));
      setRows(next);
      setInitial(JSON.stringify(next.map((x) => [x.key, x.value])));
      toast.success("Environment variables saved", {
        description: isActive(app) ? "Restart the app to apply the changes." : "They apply the next time the app starts.",
        action: isActive(app) && onRestart ? { label: "Restart app", onClick: onRestart } : undefined,
      });
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  }

  if (!rows) return error ? <ErrorBanner message={error} /> : <div role="status" aria-label="Loading variables" className="max-w-3xl space-y-2"><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /></div>;

  const provided = [...BUILT_IN, ...app.resources.flatMap((r) => [resourceEnvName(r.key), `${resourceEnvName(r.key)}_PERMISSION`])];

  return (
    <div className="max-w-3xl space-y-6">
      <section className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-5 shadow-[var(--shadow-card)]">
        <h3 className="flex items-center gap-2 text-[16px] font-semibold leading-6"><KeyRound size={16} className="text-[var(--accent-5)]" />Environment variables</h3>
        <p className="mb-4 mt-1 text-[var(--muted)]">
          Variables and secrets for this app. They are passed to the process as environment variables when it starts. Saved values are never shown again,
          type a new value into a masked field to replace it. A value can refer to a secret with {"{{secrets/env/name}}"} (use the key button to insert one); it is resolved each time the app starts.
        </p>
        {!canBuild && <BuildNotice className="mb-4" />}
        {rows.length > 0 && (
          <div className="space-y-2">
            <div className="grid grid-cols-[1fr_1fr_32px] gap-2 text-[12px] font-semibold text-[var(--muted)]"><span>Name</span><span>Value</span><span /></div>
            {rows.map((r) => {
              const problem = nameProblem(r.key, rows, r.id);
              return (
                <div key={r.id}>
                  <div className="grid grid-cols-[1fr_1fr_32px] gap-2">
                    <Input value={r.key} onChange={(e) => patch(r.id, { key: e.target.value })} disabled={r.stored || !canBuild} invalid={!!problem} maxLength={128} placeholder="API_KEY" aria-label="Variable name" className="mono" wrapperClassName="w-full" />
                    <Input type="password" value={r.value} autoComplete="new-password" disabled={!canBuild} onChange={(e) => patch(r.id, { value: e.target.value })} maxLength={16384}
                      onFocus={(e) => { if (r.stored && r.value === MASK) e.target.select(); }} placeholder="Value" aria-label={`Value for ${r.key || "new variable"}`}
                      leading={r.stored ? <Lock /> : undefined}
                      trailing={<SecretReferencePicker onPick={(ref) => patch(r.id, { value: (r.value === MASK ? "" : r.value) + ref })} />}
                      className="mono" wrapperClassName="w-full" />
                    <IconButton label={canBuild ? `Remove ${r.key || "variable"}` : BUILD_APPS_REASON} icon={<X />} disabled={!canBuild} onClick={() => setRows((rs) => rs && rs.filter((x) => x.id !== r.id))} />
                  </div>
                  {problem && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{problem}</p>}
                </div>
              );
            })}
          </div>
        )}
        {rows.length === 0 && (
          <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)]">
            <EmptyState compact art="list" title="No variables yet" description="Add a variable and the app receives it the next time it starts." />
          </div>
        )}
        <div className="mt-4 flex items-center gap-2">
          <Button icon={<Plus />} disabled={rows.length >= MAX_VARS || !canBuild} title={canBuild ? undefined : BUILD_APPS_REASON} onClick={() => setRows((rs) => rs && [...rs, { id: Math.max(-1, ...rs.map((x) => x.id)) + 1, key: "", value: "", stored: false }])}>Add variable</Button>
          <Button variant="primary" onClick={save} loading={saving} disabled={!dirty || invalid || !canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Save</Button>
          {rows.length >= MAX_VARS && <span className="text-[12px] text-[var(--muted)]">An app can have at most {MAX_VARS} variables.</span>}
        </div>
      </section>

      <section>
        <h3 className="mb-1 text-[16px] font-semibold leading-6">Set by Lakehouse Studio</h3>
        <p className="mb-3 text-[var(--muted)]">These are always available to the app and cannot be overridden. Resources add their own variables.</p>
        <div className="flex flex-wrap gap-2">
          {provided.map((k) => <Badge key={k} className="mono">{k}</Badge>)}
        </div>
      </section>
    </div>
  );
}
