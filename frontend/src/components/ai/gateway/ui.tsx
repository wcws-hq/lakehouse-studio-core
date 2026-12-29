// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Copy } from "lucide-react";
import { IconButton, IconTile, SearchInput, Skeleton, Table, copyText, cx, type Hue } from "@/components/shell";

export const gatewayHref = (alias: string, tab?: string) => `/ai-gateway/${encodeURIComponent(alias)}${tab ? `?tab=${tab}` : ""}`;

/** Why every change to the gateway is off for a person without admin.manage: the server refuses it (403). */
export const GATEWAY_DENIED = "Only workspace admins can change the AI Gateway.";

export function fmtMs(ms: number | null | undefined): string {
  if (ms == null) return "-";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
}

/** "Aug 9, 2026, 08:00 PM", the format every date in the reference list uses. */
export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function fmtAgo(iso: string | null | undefined): string {
  if (!iso) return "-";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const units: [number, string][] = [[31536000, "year"], [2592000, "month"], [86400, "day"], [3600, "hour"], [60, "minute"]];
  for (const [secs, name] of units) if (s >= secs) { const n = Math.floor(s / secs); return `${n} ${name}${n === 1 ? "" : "s"} ago`; }
  return "just now";
}

export const compact = (n: number) => new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(n);
export const usd = (n: number) => `$${n > 0 && n < 0.01 ? n.toFixed(4) : n.toFixed(2)}`;

export function CopyButton({ text, label, what }: { text: string; label: string; what: string }) {
  return <IconButton label={label} size="sm" icon={<Copy />} onClick={() => { void copyText(text, what); }} />;
}

/** A mono value in a bordered box with a copy button, for URLs and keys. */
export function CopyField({ text, label, what }: { text: string; label: string; what: string }) {
  return (
    <div className="flex h-8 items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-1)] pl-3 pr-1">
      <span className="mono min-w-0 flex-1 truncate text-[12px]">{text}</span>
      <CopyButton text={text} label={label} what={what} />
    </div>
  );
}

/** Code panel: 12px mono on the recessed surface with a copy button in the corner. */
export function CodeSnippet({ text, label = "Copy code", what = "Code", maxHeight }: { text: string; label?: string; what?: string; maxHeight?: number }) {
  return (
    <div className="relative rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <pre style={{ maxHeight }} className="mono overflow-auto p-4 pr-12 text-[12px] leading-5">{text}</pre>
      <div className="absolute right-2 top-2"><CopyButton text={text} label={label} what={what} /></div>
    </div>
  );
}

export function Check({ checked, onChange, children, disabled }: { checked: boolean; onChange: (v: boolean) => void; children?: ReactNode; disabled?: boolean }) {
  return (
    <label className={cx("inline-flex cursor-pointer items-center gap-2", disabled && "cursor-not-allowed opacity-50")}>
      <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      {children}
    </label>
  );
}

export function PickList({ items, selected, onChange, placeholder }: { items: { id: string; label: string; sub?: string }[]; selected: string[]; onChange: (ids: string[]) => void; placeholder: string }) {
  const [q, setQ] = useState("");
  const shown = items.filter((i) => `${i.label} ${i.sub ?? ""}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="border-b border-[var(--divider)] p-2"><SearchInput value={q} onValueChange={setQ} placeholder={placeholder} wrapperClassName="w-full" /></div>
      <div className="max-h-44 space-y-1 overflow-auto p-2">
        {shown.length === 0 && <div className="py-3 text-center text-[var(--muted)]">Nothing to show</div>}
        {shown.map((i) => (
          <div key={i.id} className="min-w-0 rounded px-1 py-0.5 hover:bg-[var(--hover)]">
            <Check checked={selected.includes(i.id)} onChange={(v) => onChange(v ? [...selected, i.id] : selected.filter((s) => s !== i.id))}>
              <span className="truncate">{i.label}</span>{i.sub && <span className="ml-1 truncate text-[12px] text-[var(--muted)]">{i.sub}</span>}
            </Check>
          </div>
        ))}
      </div>
    </div>
  );
}

/** Titled panel: an optional tinted icon, a title with a one line hint, actions on the right and a body. `flush` drops the body padding for tables. */
export function Card({ title, hint, icon, hue = "blue", actions, children, className, flush }:
  { title?: ReactNode; hint?: ReactNode; icon?: ReactNode; hue?: Hue; actions?: ReactNode; children: ReactNode; className?: string; flush?: boolean }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center gap-3 px-4 pt-3.5">
          {icon && <IconTile icon={icon} hue={hue} size="sm" />}
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-[14px] font-semibold leading-5">{title}</h2>
            {hint && <p className="text-[12px] leading-4 text-[var(--muted)]">{hint}</p>}
          </div>
          {actions && <div className="flex max-w-full flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={flush ? "pt-2" : cx("px-4 pb-4", title || actions ? "pt-3" : "pt-4")}>{children}</div>
    </section>
  );
}

/** Headline number with a tinted icon, for the summary rows at the top of a page. */
export function Stat({ label, value, sub, icon, hue = "blue", tone }: { label: string; value: ReactNode; sub?: ReactNode; icon?: ReactNode; hue?: Hue; tone?: "ok" | "warn" | "err" }) {
  const color = tone === "ok" ? "text-[var(--ok)]" : tone === "warn" ? "text-[var(--warn)]" : tone === "err" ? "text-[var(--err)]" : "text-[var(--text)]";
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 shadow-[var(--shadow-card)]">
      {icon && <IconTile icon={icon} hue={hue} size="md" />}
      <div className="min-w-0">
        <div className={cx("truncate text-[22px] font-semibold leading-7 tabular-nums tracking-[-0.02em]", color)}>{value}</div>
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]">{label}</div>
        {sub && <div className="truncate text-[12px] leading-4 text-[var(--faint)]">{sub}</div>}
      </div>
    </div>
  );
}

/** Table frame shown while a list loads: the real column headers over shimmering rows. */
export function ListSkeleton({ headers }: { headers: string[] }) {
  return <Table<null> rows={[]} rowKey={(_, i) => String(i)} loading columns={headers.map((h, i) => ({ key: String(i), header: h, cell: () => null }))} />;
}

/** Body placeholder for detail pages while their record loads. */
export function PageSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="space-y-4">
      <Skeleton className="h-[120px] rounded-xl" />
      <Skeleton className="h-[260px] rounded-xl" />
    </div>
  );
}
