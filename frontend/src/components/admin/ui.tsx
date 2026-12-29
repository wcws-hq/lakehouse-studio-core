// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { AlertTriangle, Check as CheckIcon, ChevronLeft, ChevronRight, Copy } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { api } from "@/app/lib";
import { diag } from "@/lib/diagnostics";
import { Badge, Button, Dialog, EmptyArt, EmptyState, Field as ShellField, SearchInput, Select as ShellSelect, cx as shellCx, toast, copyText, type BadgeTone } from "@/components/shell";

/**
 * Form and layout helpers shared by the settings, account and environment pages. Everything here is a thin layer over the shell
 * primitives (Button, Dialog, Input, Select, Badge) so these screens look like the rest of the product.
 */
export const cx = shellCx;

export const inputCls =
  "h-8 w-full rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[13px] text-[var(--text)] outline-none transition-[border-color,box-shadow] placeholder:text-[var(--faint)] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)] disabled:opacity-50";

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "danger" | "ghost"; size?: "md" | "sm"; icon?: ReactNode; loading?: boolean };

export function Btn({ variant = "default", ...rest }: BtnProps) {
  return <Button variant={variant} {...rest} />;
}

/**
 * Fetch a JSON endpoint, optionally re-fetching every `intervalMs` (0 disables polling, null path disables fetching).
 * Polling pauses while the browser tab is hidden and reads again as soon as it is shown; a read still on its way is waited for instead of stacked.
 */
export function useFetch<T>(path: string | null, intervalMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    let busy = false;
    const load = () => {
      if (busy) return;
      busy = true;
      api<T>(path).then((d) => { if (alive) { setData(d); setError(null); } }).catch((e: Error) => { if (alive) setError(e.message); }).finally(() => { busy = false; });
    };
    const poll = () => { if (!document.hidden) load(); };
    load();
    const id = intervalMs ? setInterval(poll, intervalMs) : undefined;
    if (intervalMs) document.addEventListener("visibilitychange", poll);
    return () => { alive = false; clearInterval(id); document.removeEventListener("visibilitychange", poll); };
  }, [path, intervalMs, tick]);
  const reload = useCallback(() => { setError(null); setTick((t) => t + 1); }, []);
  return { data, error, reload };
}

/** Whether the signed-in person holds admin.manage: null until the answer arrives, so admin-only controls never flash on or off. */
export function useIsAdmin(): boolean | null {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  return me.data ? !!me.data.permissions?.includes("admin.manage") : null;
}

/** Whether the signed-in person may read the full list of users and groups (identity.read, identity.manage or admin.manage): null until the answer arrives. */
export function useCanReadDirectory(): boolean | null {
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");
  if (!me.data) return null;
  const held = me.data.permissions ?? [];
  return ["identity.read", "identity.manage", "admin.manage"].some((p) => held.includes(p));
}

/** Shown in place of a list of users or groups when the caller lacks identity.read (the server answers 403 to the same request). */
export function NoDirectoryAccess({ what = "users and groups" }: { what?: string }) {
  return (
    <EmptyState art="list" title={`You cannot see the list of ${what}`}
      description="Seeing everyone in the workspace needs the identity.read permission. Ask an administrator for it, or for the Security Admin or Auditor role. You can still share things with people by searching for them by name." />
  );
}

/** A failure shown in place. `onRetry` (a list or page load that failed) adds a Retry button. */
export function ErrorBanner({ children, onRetry }: { children: ReactNode; onRetry?: () => void }) {
  return (
    <div role="alert" className="mb-4 flex items-start gap-2.5 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2.5 text-[13px] text-[var(--err)]">
      <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden />
      <div className="min-w-0 flex-1 break-words">{children}</div>
      {onRetry && <Button size="sm" onClick={onRetry}>Retry</Button>}
    </div>
  );
}

/** A failure inside a long scrolling dialog: brought into view when it appears, because the button just pressed sits in the footer, far from it. */
export function DialogError({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { ref.current?.scrollIntoView({ block: "nearest" }); }, []);
  return <div ref={ref}><ErrorBanner>{children}</ErrorBanner></div>;
}

export const Field = ShellField;

export function Modal({ title, onClose, children, footer, width = 640, dismissOnBackdrop = true }: { title: string; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number; dismissOnBackdrop?: boolean }) {
  return (
    <Dialog title={title} onClose={onClose} width={width} footer={footer} dismissOnBackdrop={dismissOnBackdrop}>
      <div className="space-y-4">{children}</div>
    </Dialog>
  );
}

/** Confirmation modal. A failure keeps it open and is shown as a toast (the `api()` helper already did that for API errors). `danger` paints the confirm button red. */
export function ConfirmDialog({ title, body, confirmLabel, onConfirm, onClose, danger }: { title: string; body: ReactNode; confirmLabel: string; onConfirm: () => Promise<void>; onClose: () => void; danger?: boolean }) {
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await onConfirm(); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  }
  return (
    <Modal title={title} onClose={onClose} width={480}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant={danger ? "danger" : "primary"} loading={busy} onClick={go}>{confirmLabel}</Btn></>}>
      <div className="leading-5">{body}</div>
    </Modal>
  );
}

export function Search({ value, onChange, placeholder, className }: { value: string; onChange: (v: string) => void; placeholder: string; className?: string }) {
  return <SearchInput value={value} onValueChange={onChange} placeholder={placeholder} aria-label={placeholder} wrapperClassName={className ?? "w-[260px]"} />;
}

export function Select({ value, onChange, options, className, label, disabled }: { value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; className?: string; label: string; disabled?: boolean }) {
  return <ShellSelect aria-label={label} disabled={disabled} value={value} onChange={onChange} options={options} className={className} />;
}

export const th = "h-[var(--row-h)] whitespace-nowrap border-b border-[var(--line)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
export const td = "h-[var(--row-h)] px-3 py-1.5 align-middle text-[13px]";
export const rowCls = "border-b border-[var(--divider)] hover:bg-[var(--zebra)]";

export function Pager({ page, pages, onPage, total, label, pageSize, onPageSize }: {
  page: number; pages: number; onPage: (p: number) => void; total: number; label: string;
  pageSize?: number; onPageSize?: (n: number) => void;
}) {
  return (
    <div className="flex items-center justify-end gap-2 py-3 text-[13px] text-[var(--muted)]">
      {!onPageSize && <span className="mr-1 tnum">{total} {label}</span>}
      <Button variant="ghost" size="sm" icon={<ChevronLeft />} disabled={page <= 0} onClick={() => onPage(page - 1)}>Previous</Button>
      {!onPageSize && <span className="tnum text-[var(--text)]">{page + 1} / {Math.max(1, pages)}</span>}
      <Button variant="ghost" size="sm" iconRight={<ChevronRight />} disabled={page + 1 >= pages} onClick={() => onPage(page + 1)}>Next</Button>
      {pageSize && onPageSize && (
        <Select label="Rows per page" className="ml-1 w-[120px]" value={String(pageSize)} onChange={(v) => onPageSize(Number(v))}
          options={[10, 20, 50, 100].map((n) => ({ value: String(n), label: `${n} / page` }))} />
      )}
    </div>
  );
}

/** Centered "nothing here" note with the shell illustration. A custom `icon` replaces the drawing. */
export function Empty({ children, icon }: { children: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 py-10 text-center text-[13px] text-[var(--muted)]">
      {icon ?? <EmptyArt kind="list" size={56} />}
      <div className="max-w-[460px]">{children}</div>
    </div>
  );
}

const STATUS_TONE: Record<string, BadgeTone> = {
  ready: "ok", Running: "ok", success: "ok", active: "ok",
  Starting: "info", Stopping: "info",
  unreachable: "err", unavailable: "err", failed: "err", failure: "err", error: "err", denied: "err", Failed: "err",
};
const LABELS: Record<string, string> = { ready: "Ready", stopped: "Stopped", unreachable: "Unreachable", unavailable: "Unavailable", success: "Success", failed: "Failed", failure: "Failed", denied: "Denied", active: "Active", inactive: "Inactive" };

/** Status label with a glowing dot, tinted by meaning. */
export function StatusDot({ status, label }: { status: string; label?: string }) {
  const text = label ?? LABELS[status] ?? status;
  return <Badge tone={STATUS_TONE[status] ?? "neutral"} dot>{text}</Badge>;
}

export function Check({ checked, onChange, children, disabled }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode; disabled?: boolean }) {
  return (
    <label className={cx("flex items-center gap-2.5 text-[13px]", disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer")}>
      <span className="relative inline-flex size-4 shrink-0">
        <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)}
          className="peer size-4 cursor-pointer appearance-none rounded-[4px] border border-[var(--control-border)] bg-[var(--surface-2)] transition-colors checked:border-transparent checked:bg-[image:var(--grad-primary)] hover:border-[var(--muted)] checked:hover:border-transparent focus-visible:shadow-[0_0_0_3px_var(--ring)] disabled:cursor-not-allowed" />
        <CheckIcon size={12} strokeWidth={3} aria-hidden className="pointer-events-none absolute inset-0 m-auto text-[var(--on-grad)] opacity-0 transition-opacity peer-checked:opacity-100" />
      </span>
      <span className="min-w-0">{children}</span>
    </label>
  );
}

/** On/Off switch with the state spelled out next to it. */
export function Toggle({ checked, onChange, label, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <span className={cx("inline-flex items-center gap-2.5", disabled && "opacity-50")}>
      <span className={cx("w-6 text-right text-[13px] font-semibold", checked ? "text-[var(--text)]" : "text-[var(--muted)]")}>{checked ? "On" : "Off"}</span>
      <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} onClick={() => { diag.breadcrumb("flag", `${label}: ${checked ? "off" : "on"}`); onChange(!checked); }}
        className={cx("relative h-5 w-9 shrink-0 cursor-pointer rounded-full border transition-colors disabled:cursor-not-allowed",
          checked ? "border-transparent bg-[image:var(--grad-primary)] shadow-[0_0_14px_-4px_var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-3)] hover:border-[var(--muted)]")}>
        <span className={cx("absolute top-1/2 size-3.5 -translate-y-1/2 rounded-full transition-all", checked ? "left-[19px] bg-white shadow-sm" : "left-[2px] bg-[var(--muted)]")} />
      </button>
    </span>
  );
}

/** Multi-select list with a filter box, used to pick roles, groups and members. */
export function PickList({ items, selected, onChange, placeholder }: { items: { id: string; label: string; sub?: string }[]; selected: string[]; onChange: (ids: string[]) => void; placeholder: string }) {
  const [q, setQ] = useState("");
  const shown = items.filter((i) => `${i.label} ${i.sub ?? ""}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="border-b border-[var(--divider)] p-2"><Search value={q} onChange={setQ} placeholder={placeholder} className="w-full" /></div>
      <div className="max-h-48 space-y-0.5 overflow-auto p-1.5">
        {shown.length === 0 && <div className="py-4 text-center text-[var(--muted)]">Nothing to show</div>}
        {shown.map((i) => (
          <div key={i.id} className="rounded-md px-2 py-1.5 hover:bg-[var(--hover)]">
            <Check checked={selected.includes(i.id)} onChange={(v) => onChange(v ? [...selected, i.id] : selected.filter((s) => s !== i.id))}>
              {i.label}{i.sub && <span className="ml-2 text-[12px] text-[var(--muted)]">{i.sub}</span>}
            </Check>
          </div>
        ))}
      </div>
    </div>
  );
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
}

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
}

export function fmtMs(ms: number | null | undefined): string {
  if (ms == null) return "-";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export function CopyBlock({ text, label }: { text: string; label: string }) {
  return (
    <div className="relative rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <pre className="mono overflow-auto whitespace-pre-wrap break-all p-3 pr-24 text-[12px] leading-relaxed">{text}</pre>
      <Button size="sm" className="absolute right-2 top-2" aria-label={label} icon={<Copy />} onClick={() => void copyText(text, label.replace(/^Copy /, "").replace(/^./, (c) => c.toUpperCase()))}>Copy</Button>
    </div>
  );
}
