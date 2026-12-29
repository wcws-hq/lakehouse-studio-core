// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { Check, useFetch } from "@/components/admin/ui";
import Notice from "@/components/compute/Notice";
import FetchNotice from "../FetchNotice";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Select, Skeleton, Table, TextArea, toast, type Column } from "@/components/shell";
import TypedConfirm from "../TypedConfirm";
import type { Policy, RlsInfo } from "./types";

const NAME_PATTERN = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;
const PREVIEW_DELAY_MS = 300;
const USING_COMMANDS = ["ALL", "SELECT", "UPDATE", "DELETE"];
const CHECK_COMMANDS = ["ALL", "INSERT", "UPDATE"];
const ANONYMOUS_ROLE = "anonymous";

type Form = {
  name: string;
  command: string;
  template: "owner" | "tenant" | "role" | "custom";
  column: string;
  roleValues: string[];
  using: string;
  check: string;
  to: string[];
  restrictive: boolean;
  replace: boolean;
};
const EMPTY: Form = { name: "", command: "ALL", template: "owner", column: "", roleValues: [], using: "", check: "", to: [], restrictive: false, replace: false };

/** The request body for preview and create; null while the form cannot be sent yet. */
function bodyOf(f: Form, schema: string, table: string): Record<string, unknown> | null {
  if (!NAME_PATTERN.test(f.name)) return null;
  if ((f.template === "owner" || f.template === "tenant") && !f.column) return null;
  if (f.template === "role" && f.roleValues.length === 0) return null;
  const using = f.template === "custom" && USING_COMMANDS.includes(f.command) ? f.using.trim() : "";
  const check = f.template === "custom" && CHECK_COMMANDS.includes(f.command) ? f.check.trim() : "";
  if (f.template === "custom") {
    const ok = f.command === "SELECT" || f.command === "DELETE" ? !!using : f.command === "INSERT" ? !!check : !!using || !!check;
    if (!ok) return null;
  }
  return {
    schema, table, name: f.name, command: f.command, permissive: !f.restrictive, roles: f.to, template: f.template, replace: f.replace,
    column: f.template === "owner" || f.template === "tenant" ? f.column : null,
    role_values: f.template === "role" ? f.roleValues : null,
    using: using || null,
    check: check || null,
  };
}

function toggled(list: string[], value: string, on: boolean): string[] {
  return on ? [...list, value] : list.filter((v) => v !== value);
}

/** Row-level security of one table: switches, the policies it has, and a form that builds new ones from templates with the exact SQL shown first. */
export default function RlsEditor({ lbRef, schema, table, onClose, onChanged }: { lbRef: string; schema: string; table: string; onClose: () => void; onChanged: () => void }) {
  const info = useFetch<RlsInfo>(`/api/lakebase/${lbRef}/data-api/rls?schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(table)}`);
  const [form, setForm] = useState<Form>(EMPTY);
  const [sql, setSql] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "off" } | { kind: "drop"; policy: Policy } | null>(null);
  const inflight = useRef(false);
  const body = bodyOf(form, schema, table);
  const bodyKey = JSON.stringify({ ...body, replace: undefined });

  useEffect(() => {
    if (!body) return;
    let alive = true;
    const t = setTimeout(() => {
      api<{ sql: string }>(`/api/lakebase/${lbRef}/data-api/rls/preview`, { method: "POST", body: JSON.stringify(body), quiet: true })
        .then((r) => { if (alive) { setSql(r.sql); setPreviewError(null); } })
        .catch((e: Error) => { if (alive) { setSql(null); setPreviewError(e.message); } });
    }, PREVIEW_DELAY_MS);
    return () => { alive = false; clearTimeout(t); };
    // `body` is rebuilt every render; its content is `bodyKey`
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bodyKey, lbRef]);

  const run = async (key: string, fn: () => Promise<void>) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(key);
    try {
      await fn();
      info.reload();
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      inflight.current = false;
      setBusy(null);
    }
  };

  const setRls = (enabled: boolean, force: boolean, typed = "") =>
    api(`/api/lakebase/${lbRef}/data-api/rls/table`, { method: "PUT", body: JSON.stringify({ schema, table, enabled, force, confirm: typed }) });

  const create = () => run("create", async () => {
    const r = await api<{ result: string }>(`/api/lakebase/${lbRef}/data-api/rls/policies`, { method: "POST", body: JSON.stringify(body), quiet: true }).catch((e: unknown) => {
      if (e instanceof ApiError && e.status === 409) setForm((f) => ({ ...f, replace: true }));
      throw e;
    });
    toast.success(r.result === "unchanged" ? "That policy already exists with this definition" : r.result === "replaced" ? "Policy replaced" : "Policy created");
    if (r.result !== "unchanged") setForm(EMPTY);
  });

  const cols: Column<Policy>[] = [
    { key: "name", header: "Policy", width: "150px", cell: (p) => <span className="mono">{p.name}</span> },
    { key: "cmd", header: "Applies to", width: "90px", cell: (p) => <Badge tone="neutral">{p.command}</Badge> },
    { key: "roles", header: "Roles", width: "140px", cell: (p) => <span className="mono text-[12px]">{p.roles.join(", ")}</span> },
    { key: "using", header: "Visible when (USING)", cell: (p) => <span className="mono break-all text-[12px]">{p.using ?? "-"}</span> },
    { key: "check", header: "Writable when (WITH CHECK)", cell: (p) => <span className="mono break-all text-[12px]">{p.check ?? "-"}</span> },
    { key: "act", header: "", width: "44px", align: "right", cell: (p) => <IconButton label={`Drop ${p.name}`} icon={<Trash2 />} size="sm" onClick={() => setConfirm({ kind: "drop", policy: p })} /> },
  ];

  const roleNames = info.data?.roles.filter((r) => r.name !== ANONYMOUS_ROLE) ?? [];
  const showUsing = form.template === "custom" && USING_COMMANDS.includes(form.command);
  const showCheck = form.template === "custom" && CHECK_COMMANDS.includes(form.command);
  return (
    <Dialog title={`Row-level security: ${schema}.${table}`} width={920} onClose={onClose} dismissOnBackdrop={false}
      footer={<Button onClick={onClose}>Close</Button>}>
      {info.error ? <FetchNotice error={info.error} stale={false} what="the row-level security settings" onRetry={info.reload} /> : !info.data ? <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-8 w-64" /><Skeleton className="h-32 w-full" /></div> : (
        <div className="flex flex-col gap-5">
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone={info.data.rls ? "ok" : "warn"} dot>{info.data.rls ? "Row-level security is on" : "Row-level security is off"}</Badge>
            {info.data.rls && <Badge tone={info.data.force ? "info" : "neutral"}>{info.data.force ? "Also applies to the table owner" : "Table owner is not restricted"}</Badge>}
            <span className="flex-1" />
            {!info.data.rls
              ? <Button variant="primary" loading={busy === "on"} onClick={() => run("on", async () => { await setRls(true, false); toast.success("Row-level security is on"); })}>Turn on</Button>
              : <>
                <Button loading={busy === "force"} onClick={() => run("force", async () => { await setRls(true, !info.data!.force); })}>{info.data.force ? "Stop applying to the owner" : "Apply to the owner too"}</Button>
                <Button variant="danger" onClick={() => setConfirm({ kind: "off" })}>Turn off</Button>
              </>}
          </div>
          {!info.data.rls && <Notice tone="warn">With row-level security off, every role that has access to this table sees every row and can change them. Policies below do nothing until you turn it on.</Notice>}
          {info.data.rls && info.data.policies.length === 0 && <Notice tone="warn">Row-level security is on but there are no policies, so no role can see or change any row through the Data API.</Notice>}

          <div>
            <h4 className="mb-2 text-[13px] font-semibold">Policies</h4>
            <div className="rounded-lg border border-[var(--line)]">
              <Table columns={cols} rows={info.data.policies} rowKey={(p) => p.name} minWidth={760} empty={<EmptyState compact art="data" title="No policies" description="Create one below." />} />
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <h4 className="text-[13px] font-semibold">New policy</h4>
            <div className="grid gap-3 sm:grid-cols-3">
              <Field label="Name" error={form.name && !NAME_PATTERN.test(form.name) ? "Letters, digits and underscores, starting with a letter or underscore." : undefined}>
                <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value, replace: false })} autoComplete="off" spellCheck={false} />
              </Field>
              <Field label="Applies to">
                <Select aria-label="Command" value={form.command} onChange={(v) => setForm({ ...form, command: v })} options={info.data.commands.map((c) => ({ value: c, label: c === "ALL" ? "ALL (read and write)" : c }))} />
              </Field>
              <Field label="Template">
                <Select aria-label="Template" value={form.template} onChange={(v) => setForm({ ...form, template: v as Form["template"] })}
                  options={info.data.templates.map((t) => ({ value: t.id, label: t.label }))} />
              </Field>
            </div>
            <p className="text-[12px] text-[var(--muted)]">{info.data.templates.find((t) => t.id === form.template)?.description}</p>

            {(form.template === "owner" || form.template === "tenant") && (
              <Field label="Column" hint={form.template === "owner" ? "Holds the workspace id of the person who owns the row." : "Holds the tenant (group name) the row belongs to."}>
                <Select aria-label="Column" value={form.column || null} onChange={(v) => setForm({ ...form, column: v })} placeholder="Choose a column"
                  options={info.data.columns.map((c) => ({ value: c.name, label: c.name, description: c.type }))} />
              </Field>
            )}
            {form.template === "role" && (
              <div>
                <div className="mb-1.5 font-medium">Workspace roles that may use the rows</div>
                <div className="flex flex-wrap gap-x-5 gap-y-2">
                  {roleNames.map((r) => <Check key={r.name} checked={form.roleValues.includes(r.name)} onChange={(on) => setForm({ ...form, roleValues: toggled(form.roleValues, r.name, on) })}>{r.name}</Check>)}
                </div>
              </div>
            )}
            {form.template === "custom" && (
              <div className="flex flex-col gap-3">
                <Notice tone="warn">Your expressions are run by PostgreSQL as written. Only an administrator can create them, a semicolon is refused, and the full statement is shown below before you save.</Notice>
                {showUsing && <Field label="USING (which rows are visible)"><TextArea className="mono" value={form.using} onChange={(e) => setForm({ ...form, using: e.target.value })} spellCheck={false} placeholder="owner_id = lakebase_api.uid()" /></Field>}
                {showCheck && <Field label="WITH CHECK (which rows may be written)"><TextArea className="mono" value={form.check} onChange={(e) => setForm({ ...form, check: e.target.value })} spellCheck={false} placeholder="owner_id = lakebase_api.uid()" /></Field>}
              </div>
            )}

            <div>
              <div className="mb-1.5 font-medium">Roles the policy is for</div>
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                {info.data.roles.map((r) => <Check key={r.pg_role} checked={form.to.includes(r.pg_role)} onChange={(on) => setForm({ ...form, to: toggled(form.to, r.pg_role, on) })}>{r.name}</Check>)}
              </div>
              <p className="mt-1 text-[12px] text-[var(--muted)]">Leave all unticked to apply it to every role.</p>
            </div>
            <Check checked={form.restrictive} onChange={(on) => setForm({ ...form, restrictive: on })}>Restrictive: a row must pass this policy and every permissive one</Check>

            <div>
              <div className="mb-1.5 font-medium">SQL that will run</div>
              {previewError ? <Notice>{previewError}</Notice> : (
                <pre className="mono min-h-[44px] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px]">
                  {body && sql ? sql : "Fill in the form to see the statement."}
                </pre>
              )}
            </div>
            {form.replace && <Notice tone="warn">A different policy with this name exists. Saving again replaces it.</Notice>}
            <div className="flex justify-end">
              <Button variant="primary" icon={<Plus />} loading={busy === "create"} disabled={!body || !!previewError} onClick={create}>{form.replace ? "Replace policy" : "Create policy"}</Button>
            </div>
          </div>

          <details className="rounded-lg border border-[var(--line)] px-3 py-2">
            <summary className="cursor-pointer text-[13px] font-medium">What a policy can read about the person</summary>
            <p className="mt-2 text-[12px] text-[var(--muted)]">
              Inside a Data API request the functions <span className="mono">lakebase_api.uid()</span>, <span className="mono">tenant()</span>, <span className="mono">workspace_role()</span>, <span className="mono">workspace_roles()</span> and
              <span className="mono"> claim(name)</span> return these values. Outside the Data API they return nothing, so a policy built on them matches no rows.
            </p>
            <dl className="mt-2 divide-y divide-[var(--divider)]">
              {info.data.claims.map((c) => <div key={c.name} className="flex gap-3 py-1.5"><dt className="mono w-32 shrink-0 text-[12px]">{c.name}</dt><dd className="text-[12px] text-[var(--muted)]">{c.description}</dd></div>)}
            </dl>
          </details>
        </div>
      )}
      {confirm?.kind === "off" && (
        <TypedConfirm title="Turn off row-level security" expected={table} confirmLabel="Turn off" onClose={() => setConfirm(null)}
          onConfirm={async (typed) => { await setRls(false, false, typed); toast.success("Row-level security is off"); info.reload(); onChanged(); }}>
          Every role that has access to this table will see every row and can change them. Policies stay and apply again when you turn it back on.
        </TypedConfirm>
      )}
      {confirm?.kind === "drop" && (
        <TypedConfirm title="Drop policy" expected={confirm.policy.name} confirmLabel="Drop policy" onClose={() => setConfirm(null)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lbRef}/data-api/rls/policies?schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(table)}&name=${encodeURIComponent(confirm.policy.name)}&confirm=${encodeURIComponent(confirm.policy.name)}`, { method: "DELETE" });
            if (out.dropped) toast.success("Policy dropped"); else toast.info(`${confirm.policy.name} does not exist any more. Nothing was changed.`);
            info.reload();
            onChanged();
          }}>
          Rows this policy hid or protected become visible or writable to the roles it named, unless another policy covers them.
        </TypedConfirm>
      )}
    </Dialog>
  );
}
