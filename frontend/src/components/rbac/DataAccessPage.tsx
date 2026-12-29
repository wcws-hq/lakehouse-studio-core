// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, DatabaseZap, Info, Lock, LockOpen } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "@/app/lib";
import { Badge, EmptyState, Skeleton } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page } from "@/components/admin/SettingsShell";
import { Btn, Check, ConfirmDialog, ErrorBanner, cx } from "@/components/admin/ui";
import type { DataAccess, DataAccessGrant, DataAccessPreview, DataAccessResult, TableAccessMode } from "./types";
import { rbacApi, useAsync } from "./useRbac";

const MODES: { id: TableAccessMode; title: string; icon: ReactNode }[] = [
  { id: "open", title: "Open", icon: <LockOpen size={16} aria-hidden /> },
  { id: "grants", title: "Grants", icon: <Lock size={16} aria-hidden /> },
];

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

function ModeCard({ title, icon, description, current, selected, disabled, onPick }: {
  title: string; icon: ReactNode; description: string; current: boolean; selected: boolean; disabled: boolean; onPick: () => void;
}) {
  return (
    <button type="button" role="radio" aria-checked={selected} disabled={disabled} onClick={onPick}
      className={cx("flex min-w-0 flex-1 cursor-pointer flex-col items-start gap-1.5 rounded-lg border p-4 text-left transition-colors disabled:cursor-default",
        selected ? "border-[var(--accent)] bg-[var(--info-bg)]" : "border-[var(--line)] bg-[var(--panel)] hover:border-[var(--line-strong)] enabled:hover:bg-[var(--surface-3)]")}>
      <span className="flex items-center gap-2 text-[14px] font-semibold">
        {icon}{title}
        {current && <Badge tone="ok" dot>Current</Badge>}
      </span>
      <span className="text-[13px] leading-5 text-[var(--muted)]">{description}</span>
    </button>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-lg border border-[var(--divider)] px-3 py-2">
      <div className="text-[18px] font-semibold leading-7">{value.toLocaleString()}</div>
      <div className="text-[12px] text-[var(--muted)]">{label}</div>
    </div>
  );
}

function GrantList({ grants }: { grants: DataAccessGrant[] }) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <div>
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="inline-flex cursor-pointer items-center gap-1 text-[13px] text-[var(--link)] hover:underline">
        <Chevron size={14} aria-hidden />{open ? "Hide" : "Show"} the {plural(grants.length, "grant")} that would be created
      </button>
      {open && (
        <ul aria-label="Grants that would be created" className="mt-2 max-h-56 divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--divider)]">
          {grants.map((g) => (
            <li key={g.object} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5">
              <span className="mono min-w-0 flex-1 truncate" title={g.object}>{g.object}</span>
              <span className="text-[var(--muted)]">{g.kind}</span>
              <span className="flex gap-1">{g.privileges.map((p) => <Badge key={p} tone="info">{p}</Badge>)}</span>
              <span className="text-[var(--muted)]">to account users</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ImpactPreview({ preview, migrate, onMigrate }: { preview: DataAccessPreview; migrate: boolean; onMigrate: (v: boolean) => void }) {
  const toGrants = preview.target === "grants";
  return (
    <section aria-label="Impact preview" className="space-y-4 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <h2 className="text-[14px] font-semibold">Impact preview</h2>
      <p className="text-[14px] font-semibold leading-6">{preview.summary}</p>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Tables in total" value={preview.tables} />
        <Stat label="Without a grant" value={preview.tables_without_restriction} />
        <Stat label="With a grant" value={preview.tables_with_restriction} />
        <Stat label="People with data access" value={preview.people_with_data_access} />
      </div>
      {toGrants && (
        <div className="space-y-2">
          <Check checked={migrate} onChange={onMigrate}>Create grants that keep current access (recommended)</Check>
          {migrate
            ? (preview.grants_to_create.length > 0 ? <GrantList grants={preview.grants_to_create} /> : <p className="text-[var(--muted)]">Nothing needs a grant: every table is already covered.</p>)
            : <p className="text-[var(--muted)]">Without these grants, only owners and workspace admins can read tables that have no grant. Everyone else loses access until you grant it in Catalog, Permissions.</p>}
        </div>
      )}
      <p className="flex items-start gap-2 text-[13px] text-[var(--muted)]"><Info size={14} aria-hidden className="mt-0.5 shrink-0" />This is a dry run. Nothing is changed until you press Apply.</p>
    </section>
  );
}

function useDataAccess() {
  const [state, setState] = useState<{ data: DataAccess | null; denied: boolean; error: string | null }>({ data: null, denied: false, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    api<DataAccess>("/api/rbac/data-access")
      .then((data) => { if (alive) setState({ data, denied: false, error: null }); })
      .catch((e: Error) => { if (alive) setState({ data: null, denied: e instanceof ApiError && e.status === 403, error: e.message }); });
    return () => { alive = false; };
  }, [tick]);
  return { ...state, reload: () => { setState((s) => ({ ...s, error: null })); setTick((t) => t + 1); } };
}

export default function DataAccessPage() {
  const access = useDataAccess();
  const [chosen, setChosen] = useState<TableAccessMode | null>(null);
  const [migrate, setMigrate] = useState(true);
  const [version, setVersion] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<DataAccessResult | null>(null);

  const current = access.data?.mode;
  const target = chosen && chosen !== current ? chosen : null;
  const preview = useAsync(target ? `${target}|${version}` : null, () => rbacApi.previewDataAccess(target!));
  const canChange = !!access.data?.can_change;

  const page = (body: ReactNode) => (
    <Page trail={IDENTITY_TRAIL} title="Data access" icon={<DatabaseZap />} iconHue="emerald" narrow
      description="Decide who can read the tables of this workspace: everyone who can read the catalog, or only people who were given access.">
      {body}
    </Page>
  );

  if (access.denied) {
    return page(<EmptyState art="folder" title="You do not have access to this setting"
      description="Data access is managed by workspace admins and people who can manage identity or the catalog. Ask a workspace admin if you need to see or change it." />);
  }
  if (access.error) return page(<ErrorBanner onRetry={access.reload}>{access.error}</ErrorBanner>);
  if (!access.data || !current) return page(<div role="status" aria-label="Loading" className="space-y-3"><Skeleton className="h-24 w-full" /><Skeleton className="h-40 w-full" /></div>);

  const pick = (mode: TableAccessMode) => { setChosen(mode === current ? null : mode); setResult(null); };
  const ready = !!target && !!preview.data;

  async function apply() {
    const done = await rbacApi.setDataAccess(target!, target === "grants" && migrate);
    setResult(done);
    setChosen(null);
    setMigrate(true);
    setVersion((v) => v + 1);
    access.reload();
  }

  return page(
    <div className="space-y-6">
      <div>
        <div role="radiogroup" aria-label="Table access mode" className="flex flex-col gap-3 md:flex-row">
          {MODES.map((m) => (
            <ModeCard key={m.id} title={m.title} icon={m.icon} description={access.data!.modes[m.id]} current={current === m.id} selected={(chosen ?? current) === m.id}
              disabled={!canChange} onPick={() => pick(m.id)} />
          ))}
        </div>
        <p className="mt-2 text-[13px] text-[var(--muted)]">
          {canChange
            ? "Workspace admins and people with the catalog.admin permission can always read every table, in both modes. New workspaces start with Grants."
            : "You can see this setting but not change it. Ask a workspace admin to change it."}
        </p>
      </div>

      {result && (
        <div role="status" className="rounded-lg border border-[var(--accent-4-line)] bg-[var(--ok-bg)] px-3 py-2.5 text-[13px] leading-5">
          {result.applied
            ? <>Table access is now <b>{result.mode}</b>.{result.grants_created ? ` ${plural(result.grants_created, "grant")} to account users ${result.grants_created === 1 ? "was" : "were"} created so nobody lost access.` : ""}</>
            : result.summary}
        </div>
      )}

      {target && preview.error && <ErrorBanner onRetry={preview.reload}>{preview.error}</ErrorBanner>}
      {target && preview.loading && <div role="status" aria-label="Loading the impact preview"><Skeleton className="h-48 w-full" /></div>}
      {target && preview.data && <ImpactPreview preview={preview.data} migrate={migrate} onMigrate={setMigrate} />}

      {target && (
        <div className="flex items-center gap-2">
          <Btn variant="primary" disabled={!ready} onClick={() => setConfirming(true)}>Apply</Btn>
          <Btn onClick={() => setChosen(null)}>Cancel</Btn>
        </div>
      )}

      {confirming && preview.data && target && (
        <ConfirmDialog title={`Switch table access to ${target}`} confirmLabel="Apply" danger={target === "grants" && !migrate} onClose={() => setConfirming(false)} onConfirm={apply}
          body={(
            <div className="space-y-2">
              <p className="font-semibold">{preview.data.summary}</p>
              <p>{preview.data.tables_without_restriction.toLocaleString()} of {plural(preview.data.tables, "table")} have no grant. {plural(preview.data.people_with_data_access, "person", "people")} hold the catalog.read permission.</p>
              {target === "grants" && <p>{migrate ? `${plural(preview.data.grants_to_create.length, "grant")} to account users will be created first.` : "No grants will be created, so access closes right away for everyone except owners and workspace admins."}</p>}
              <p className="text-[var(--muted)]">You can switch back at any time.</p>
            </div>
          )} />
      )}
    </div>,
  );
}
