// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type ButtonHTMLAttributes, type ComponentProps, type ReactNode } from "react";
import { Check, ChevronDown, ChevronLeft, ChevronRight, CircleAlert, Columns3, Info, Search, Tag, TriangleAlert, X } from "lucide-react";
import { api } from "@/app/lib";
import {
  Button, Dialog, EmptyState, Field as ShellField, IconTile, Input, Page as ShellPage, PageHeader as ShellPageHeader, Popover as ShellPopover, Select,
  StatusDot as ShellStatusDot, Tabs as ShellTabs, cx, toast, type BadgeTone, type Hue,
} from "@/components/shell";
import { FEATURE_STORE_REASON, READ_ONLY_REASON, RUN_MODELS_REASON, TRAIN_MODELS_REASON, useCanChange, useHeldPermission } from "@/components/auth/session";

type Crumbs = ComponentProps<typeof ShellPageHeader>["breadcrumb"];

export { fmtAgo, fmtDuration, fmtTime, useFetch } from "@/components/jobs/ui";
export { cx, EmptyState };

export { RUN_MODELS_REASON };

/** Whether the signed-in person holds code.execute; the serving and model pages disable every control that would start or re-point an endpoint by it. */
export function useCanRunModels(): boolean {
  return useHeldPermission("code.execute");
}

/** Why the person cannot start a training run, or undefined when they can (the server answers 403 for the same reasons): a read-only role gets the read-only reason, a role without code.execute the permission one. */
export function useTrainBlock(): string | undefined {
  const canChange = useCanChange();
  const canRun = useHeldPermission("code.execute");
  return !canChange ? READ_ONLY_REASON : !canRun ? TRAIN_MODELS_REASON : undefined;
}

/** Why the person cannot change the feature store (entities, views, services, materialize, re-apply, start the server), or undefined when they can: it needs code.execute and catalog.write. */
export function useFeatureStoreBlock(): string | undefined {
  const canChange = useCanChange();
  const canRun = useHeldPermission("code.execute");
  const canWrite = useHeldPermission("catalog.write");
  return !canChange ? READ_ONLY_REASON : !canRun || !canWrite ? FEATURE_STORE_REASON : undefined;
}

/** Control styling for raw <input>/<select> elements (32px, 6px radius, same borders and glow as the shell Input). */
export const inputCls =
  "h-8 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[13px] text-[var(--text)] outline-none transition-[border-color,box-shadow] placeholder:text-[var(--faint)] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]";

export const th = "border-b border-[var(--line)] px-3 py-2 text-left text-[12px] font-semibold tracking-wide whitespace-nowrap text-[var(--muted)]";
export const td = "px-3 py-[7px] align-middle";
export const rowCls = "border-b border-[var(--divider)] transition-colors hover:bg-[var(--hover)]";

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "danger" | "ghost"; loading?: boolean };

/** Text button (shell Button). `ghost` is borderless. */
export function Btn({ variant = "default", ...rest }: BtnProps) {
  return <Button variant={variant} {...rest} />;
}

/** Modal dialog (shell Dialog). */
export function Modal({ title, onClose, children, footer, width = 440 }: { title: string; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number }) {
  return <Dialog title={title} onClose={onClose} width={width} footer={footer}>{children}</Dialog>;
}

/** Modal that runs an async action and keeps the dialog open if it fails. */
export function ConfirmDialog({ title, message, confirmLabel, onConfirm, onCancel }: {
  title: string; message: ReactNode; confirmLabel: string; onConfirm: () => Promise<void>; onCancel: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false); // a fast double click must not run the action twice
  async function go() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try { await onConfirm(); } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }
  return (
    <Dialog title={title} onClose={() => { if (!busy) onCancel(); }} width={440}
      footer={<><Button onClick={onCancel} disabled={busy}>Cancel</Button><Button variant="danger" onClick={go} loading={busy}>{confirmLabel}</Button></>}>
      <div className="text-[var(--muted)]">{message}</div>
    </Dialog>
  );
}

export function ErrorBox({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2.5 text-[var(--err)]">
      <CircleAlert size={16} className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1 break-words">{children}</div>
    </div>
  );
}

/** Neutral label with the tag fill (truncates at 180px). */
export function Chip({ children }: { children: ReactNode }) {
  return <span className="inline-block max-w-[180px] truncate rounded-md bg-[var(--tag-bg)] px-2 py-0.5 align-middle text-[12px] leading-4 shadow-[inset_0_0_0_1px_var(--line)]">{children}</span>;
}

/** Label above a control with an optional hint underneath. */
export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <ShellField label={label} hint={hint}>{children}</ShellField>;
}


/** Underlined tabs: `tabs` ids are the values, `right` renders on the trailing edge. */
function Tabs<T extends string>({ tabs, active, onChange, right, className }: { tabs: { id: T; label: ReactNode }[]; active: T; onChange: (id: T) => void; right?: ReactNode; className?: string }) {
  return <ShellTabs tabs={tabs.map((t) => ({ value: t.id, label: t.label }))} value={active} onChange={onChange} trailing={right} className={className} />;
}
export { Tabs as PageTabs };

/** Segmented control where exactly one option is active (Recent / Owned by me / All). */
export function ButtonGroup<T extends string>({ options, value, onChange }: { options: { value: T; label: ReactNode }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div role="group" className="inline-flex h-8 items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-0.5">
      {options.map((o) => {
        const on = o.value === value;
        return (
          <button key={o.value} type="button" aria-pressed={on} onClick={() => onChange(o.value)}
            className={cx("h-6 cursor-pointer whitespace-nowrap rounded-md px-3 text-[13px] font-medium transition-colors",
              on ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
export { ButtonGroup as Segmented };

/** Standard page body (16px padding); `narrow` centers a reading-width column. */
export function Page({ children, className, narrow }: { children: ReactNode; className?: string; narrow?: boolean }) {
  return <ShellPage maxWidth={narrow ? 1136 : undefined} className={className}>{children}</ShellPage>;
}

/**
 * Title row (shell PageHeader): optional breadcrumb, a hue icon tile, the 22px title with an optional inline link/feedback node,
 * a subtitle and right-aligned actions.
 */
export function PageHeader({ title, subtitle, actions, inline, icon, iconHue, breadcrumb }:
  { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; inline?: ReactNode; icon?: ReactNode; iconHue?: Hue; breadcrumb?: Crumbs }) {
  return (
    <ShellPageHeader icon={icon} iconHue={iconHue} breadcrumb={breadcrumb} description={subtitle} actions={actions}
      title={inline ? <span className="inline-flex items-baseline gap-3">{title}<span className="text-[13px] font-normal">{inline}</span></span> : title} />
  );
}

/** Anchor-looking text in the link colour. */
export const linkCls = "text-[var(--link)] hover:underline";

/** 32px search input with a leading magnifier (width comes from `className`, default fills its container). */
export function SearchBox({ value, onChange, placeholder, className }: { value: string; onChange: (v: string) => void; placeholder: string; className?: string }) {
  return (
    <Input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} aria-label={placeholder} leading={<Search />}
      wrapperClassName={cx("flex", className)}
      trailing={value ? <button type="button" aria-label="Clear search" onClick={() => onChange("")} className="flex text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button> : null} />
  );
}

const BOX = "flex size-4 shrink-0 items-center justify-center rounded-[4px] border transition-colors";
const BOX_ON = "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]";
const BOX_OFF = "border-[var(--control-border)]";

/** Outlined 32px toggle button with a check box ("Owned by me"). */
export function CheckToggle({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <button type="button" role="checkbox" aria-checked={checked} onClick={() => onChange(!checked)}
      className={cx("inline-flex h-8 cursor-pointer items-center gap-2 rounded border px-3 text-[13px] transition-colors hover:bg-[var(--hover)]",
        checked ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] bg-[var(--surface-2)]")}>
      <span className={cx(BOX, checked ? BOX_ON : BOX_OFF)}>{checked && <Check size={12} strokeWidth={3} />}</span>
      {children}
    </button>
  );
}

/** Tinted notice (info or warning) with an optional dismiss button. */
export function Banner({ children, onDismiss, tone = "info" }: { children: ReactNode; onDismiss?: () => void; tone?: "info" | "warn" }) {
  const warn = tone === "warn";
  return (
    <div role="status" className={cx("mb-4 flex items-start gap-3 rounded-lg border px-4 py-3 text-[13px] leading-5", warn ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--accent-line)] bg-[var(--info-bg)]")}>
      <IconTile size="sm" hue={warn ? "amber" : "blue"} icon={warn ? <TriangleAlert /> : <Info />} className="mt-px" />
      <div className="min-w-0 flex-1 self-center">{children}</div>
      {onDismiss && <button type="button" aria-label="Dismiss" onClick={onDismiss} className="text-[var(--muted)] hover:text-[var(--text)]"><X size={16} /></button>}
    </div>
  );
}

/** key: value pill used for tags. */
export function TagPill({ k, v, onRemove }: { k: string; v?: string; onRemove?: () => void }) {
  return (
    <span className="inline-flex max-w-[220px] items-center gap-1 rounded-md bg-[var(--tag-bg)] px-2 py-0.5 text-[12px] leading-[18px] shadow-[inset_0_0_0_1px_var(--line)]" title={v ? `${k}: ${v}` : k}>
      <Tag size={12} className="shrink-0 text-[var(--accent-2)]" />
      <span className="truncate">{k}{v ? `: ${v}` : ""}</span>
      {onRemove && <button type="button" aria-label={`Remove tag ${k}`} onClick={onRemove} className="text-[var(--muted)] hover:text-[var(--text)]"><X size={12} /></button>}
    </span>
  );
}

/** Rectangular dropdown trigger ("Domain", column chooser...) with free-form content. Closes on outside click and Escape. */
export function Popover({ label, icon, ariaLabel, children, align = "left", width = 280, className }: { label?: ReactNode; icon?: ReactNode; /** Accessible name of an icon-only trigger. */ ariaLabel?: string; children: (close: () => void) => ReactNode; align?: "left" | "right"; width?: number; className?: string }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);
  return (
    <div className={cx("relative inline-block", className)}>
      <button ref={anchor} type="button" aria-expanded={open} aria-haspopup="dialog" aria-label={ariaLabel} title={label == null ? ariaLabel : undefined} onClick={() => setOpen((o) => !o)}
        className={cx("inline-flex h-8 cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 text-[13px] transition-[border-color,box-shadow] [&_svg]:size-4",
          open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
        {icon}{label}{label != null && <ChevronDown className="text-[var(--muted)]" />}
      </button>
      <ShellPopover anchorRef={anchor} open={open} onClose={close} align={align === "right" ? "end" : "start"} className="py-1 text-[13px]" style={{ width }}>
        {children(close)}
      </ShellPopover>
    </div>
  );
}

/** Column chooser: grid icon button opening a checklist; `columns` are all candidates, `visible` the shown ids. */
export function ColumnChooser({ columns, visible, onChange }: { columns: { id: string; label: string }[]; visible: string[]; onChange: (v: string[]) => void }) {
  const [q, setQ] = useState("");
  const shown = columns.filter((c) => c.label.toLowerCase().includes(q.toLowerCase()));
  return (
    <Popover icon={<Columns3 />} ariaLabel="Choose columns" align="right" width={260} className="[&>button]:w-8 [&>button]:justify-center [&>button]:px-0">
      {() => (
        <div>
          <div className="px-2 pb-1"><SearchBox value={q} onChange={setQ} placeholder="Search columns" /></div>
          <div className="max-h-[320px] overflow-auto">
            {shown.map((c) => {
              const on = visible.includes(c.id);
              return (
                <button key={c.id} type="button" onClick={() => onChange(on ? visible.filter((v) => v !== c.id) : [...visible, c.id])}
                  className="flex w-full cursor-pointer items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]">
                  <span className={cx(BOX, on ? BOX_ON : BOX_OFF)}>{on && <Check size={12} strokeWidth={3} />}</span>
                  <span className="truncate">{c.label}</span>
                </button>
              );
            })}
            {shown.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matching columns</div>}
          </div>
        </div>
      )}
    </Popover>
  );
}

/** Previous / Next footer used by registry-style tables. */
export function Pager({ page, hasNext, onPage }: { page: number; hasNext: boolean; onPage: (p: number) => void }) {
  return (
    <div className="flex items-center justify-end gap-2 py-3 text-[13px]">
      <span className="tnum mr-1 text-[var(--muted)]">Page {page + 1}</span>
      <Button size="sm" icon={<ChevronLeft />} disabled={page <= 0} onClick={() => onPage(page - 1)}>Previous</Button>
      <Button size="sm" iconRight={<ChevronRight />} disabled={!hasNext} onClick={() => onPage(page + 1)}>Next</Button>
    </div>
  );
}

const STATUS_TONE: Record<string, BadgeTone> = {
  FINISHED: "ok", ready: "ok", READY: "ok", succeeded: "ok",
  RUNNING: "info", starting: "info", running: "info", PENDING_REGISTRATION: "info",
  FAILED: "err", failed: "err", FAILED_REGISTRATION: "err", KILLED: "err",
  SCHEDULED: "neutral", stopped: "neutral", deleted: "neutral",
};

/** Status as a glowing dot plus its label. */
export function StatusDot({ status, label }: { status: string; label?: string }) {
  const pulse = status === "RUNNING" || status === "starting" || status === "running";
  return (
    <span className="inline-flex items-center gap-2">
      <ShellStatusDot tone={STATUS_TONE[status] ?? "neutral"} className={cx(pulse && "animate-pulse")} />
      <span>{label ?? status.charAt(0).toUpperCase() + status.slice(1).toLowerCase()}</span>
    </span>
  );
}

/** Recessed monospace well for code, logs and payloads. */
export function CodeBlock({ children, maxHeight = 360, className }: { children: ReactNode; maxHeight?: number; className?: string }) {
  return (
    <pre style={{ maxHeight }} className={cx("mono overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-xs leading-relaxed", className)}>
      {children}
    </pre>
  );
}

export function KeyValues({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[180px_1fr] gap-x-6 gap-y-2.5">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-[var(--muted)]">{k}</dt>
          <dd className="min-w-0 break-words">{v ?? "-"}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Bordered panel with a shaded header row (optional hue icon, trailing actions). `flush` removes the body padding for tables. */
export function Card({ title, icon, hue = "blue", right, children, flush, className }: { title?: ReactNode; icon?: ReactNode; hue?: Hue; right?: ReactNode; children: ReactNode; flush?: boolean; className?: string }) {
  return (
    <section className={cx("overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]", className)}>
      {(title || right) && (
        <div className="flex min-h-11 items-center justify-between gap-3 border-b border-[var(--divider)] bg-[var(--raised)] px-4 py-2">
          <h2 className="flex min-w-0 items-center gap-2.5 text-[13px] font-semibold leading-5">
            {icon && <IconTile size="sm" hue={hue} icon={icon} />}
            <span className="truncate">{title}</span>
          </h2>
          {right}
        </div>
      )}
      <div className={flush ? undefined : "p-4"}>{children}</div>
    </section>
  );
}

/** Single figure on a hue icon tile: a label, a large value and an optional tooltip. */
export function StatCard({ label, value, hint, icon, hue = "blue" }: { label: ReactNode; value: ReactNode; hint?: string; icon: ReactNode; hue?: Hue }) {
  return (
    <div title={hint} className="flex min-w-0 items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3">
      <IconTile icon={icon} hue={hue} />
      <div className="min-w-0">
        <div className="truncate text-[12px] text-[var(--muted)]">{label}</div>
        <div className="tnum mt-0.5 truncate text-[20px] font-semibold leading-6">{value}</div>
      </div>
    </div>
  );
}

/** Format a metric or parameter number compactly without losing small values. */
export function fmtNum(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "-";
  if (Number.isInteger(v)) return String(v);
  const a = Math.abs(v);
  if (a !== 0 && (a < 0.001 || a >= 1e7)) return v.toExponential(3);
  return Number(v.toPrecision(5)).toString();
}

export type Job = { id: string; kind: string; label: string; status: "running" | "succeeded" | "failed"; error: string | null; result: Record<string, unknown> | null; log: string; started_at: number; finished_at: number | null };

/** Poll a background job (`/api/.../<id>`) every second until it finishes. */
export function useJob(path: string | null, onDone?: (job: Job) => void) {
  const [state, setState] = useState<{ path: string; job: Job | null; error: string | null } | null>(null);
  const done = useRef(onDone);
  useEffect(() => { done.current = onDone; });
  useEffect(() => {
    if (!path) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const j = await api<Job>(path);
        if (!alive) return;
        setState({ path, job: j, error: null });
        if (j.status === "running") timer = setTimeout(tick, 1000); else done.current?.(j);
      } catch (e) {
        if (alive) setState({ path, job: null, error: (e as Error).message });
      }
    };
    tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [path]);
  const current = state && state.path === path ? state : null;
  return { job: current?.job ?? null, error: current?.error ?? null };
}

type SourceColumn = { name: string; type: string; kind: string };
export type SourceTable = { name: string; type: string; columns: SourceColumn[] };
export type SourceCatalog = { engine: string; engines: string[]; schemas: { schema: string; tables: SourceTable[] }[] };

export type TableChoice = { engine: string; schema: string; table: string };

/** Engine, schema and table dropdowns backed by /api/features/sources. Reports the selected table with its typed columns. */
export function TablePicker({ value, onChange, onTable }: { value: TableChoice; onChange: (v: TableChoice) => void; onTable?: (t: SourceTable | null) => void }) {
  const [loaded, setLoaded] = useState<{ engine: string; catalog: SourceCatalog | null; error: string | null } | null>(null);
  const report = useRef(onTable);
  useEffect(() => { report.current = onTable; });

  useEffect(() => {
    let alive = true;
    const engine = value.engine;
    api<SourceCatalog>(`/api/features/sources?engine=${encodeURIComponent(engine)}`)
      .then((c) => { if (alive) setLoaded({ engine, catalog: c, error: null }); })
      .catch((e: Error) => { if (alive) setLoaded({ engine, catalog: null, error: e.message }); });
    return () => { alive = false; };
  }, [value.engine]);

  const current = loaded && loaded.engine === value.engine ? loaded : null;
  const catalog = current?.catalog ?? null;
  const error = current?.error ?? null;
  const loading = current === null;

  const tables = catalog?.schemas.find((s) => s.schema === value.schema)?.tables ?? [];
  const selected = tables.find((t) => t.name === value.table) ?? null;
  useEffect(() => { report.current?.(selected); }, [selected]);

  // Pick the first schema and table when the current choice does not exist in the loaded catalog.
  useEffect(() => {
    if (!catalog) return;
    const s = catalog.schemas.find((x) => x.schema === value.schema) ?? catalog.schemas[0];
    const t = s?.tables.find((x) => x.name === value.table) ?? s?.tables[0];
    if (s && (s.schema !== value.schema || t?.name !== value.table)) onChange({ ...value, schema: s.schema, table: t?.name ?? "" });
  }, [catalog]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="space-y-3">
      {error && <ErrorBox>{error}</ErrorBox>}
      <div className="grid grid-cols-3 gap-3">
        <Field label="Engine">
          <Select className="w-full" value={value.engine} onChange={(engine) => onChange({ engine, schema: "", table: "" })}
            options={(catalog?.engines ?? [value.engine]).map((e) => ({ value: e, label: e }))} />
        </Field>
        <Field label="Schema">
          <Select className="w-full" value={value.schema} onChange={(schema) => onChange({ ...value, schema, table: catalog?.schemas.find((s) => s.schema === schema)?.tables[0]?.name ?? "" })}
            options={(catalog?.schemas ?? []).map((s) => ({ value: s.schema, label: s.schema }))} />
        </Field>
        <Field label="Table">
          <Select className="w-full" value={value.table} onChange={(table) => onChange({ ...value, table })}
            options={tables.map((t) => ({ value: t.name, label: t.name }))} />
        </Field>
      </div>
      {loading && <div className="text-[var(--muted)]">Loading tables...</div>}
      {!loading && catalog && catalog.schemas.length === 0 && <div className="text-[var(--muted)]">This engine has no tables yet.</div>}
    </div>
  );
}
