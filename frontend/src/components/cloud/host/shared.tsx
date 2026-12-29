// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleCheck, Info, TriangleAlert } from "lucide-react";
import { useCallback, useState, type ReactNode } from "react";
import { Badge, Breadcrumb, Button, EmptyState, IconTile, Skeleton, toast, type BadgeTone, type Hue } from "@/components/shell";
import type { Connection, HostState } from "../types";

/** A titled panel of a detail page. `icon` and `hue` tint the small tile next to the title. */
export function Card({ title, icon, hue = "blue", actions, children }: { title: string; icon?: ReactNode; hue?: Hue; actions?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--divider)] px-4 py-3">
        {icon && <IconTile icon={icon} hue={hue} size="sm" />}
        <h2 className="text-[15px] font-semibold leading-6 tracking-tight">{title}</h2>
        {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      <div className="space-y-3 px-4 py-4 leading-5">{children}</div>
    </section>
  );
}

export function Rows({ children }: { children: ReactNode }) {
  return <dl className="grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-2">{children}</dl>;
}

export function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

const NOTICE = {
  err: { icon: <CircleAlert />, text: "text-[var(--err)]", box: "border-[var(--accent-6-line)] bg-[var(--err-bg)]" },
  warn: { icon: <TriangleAlert />, text: "text-[var(--warn)]", box: "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" },
  info: { icon: <Info />, text: "text-[var(--accent-text)]", box: "border-[var(--accent-line)] bg-[var(--info-bg)]" },
  ok: { icon: <CircleCheck />, text: "text-[var(--ok)]", box: "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" },
} as const;

/** Inline message box in a semantic tone: icon, optional bold title, then the body. */
export function Notice({ tone, title, children }: { tone: keyof typeof NOTICE; title?: string; children: ReactNode }) {
  const n = NOTICE[tone];
  return (
    <div role={tone === "err" ? "alert" : "status"} className={`flex gap-3 rounded-lg border px-3 py-2.5 ${n.box}`}>
      <span className={`mt-0.5 shrink-0 [&_svg]:size-4 ${n.text}`}>{n.icon}</span>
      <div className="min-w-0 flex-1">
        {title && <div className={`font-semibold ${n.text}`}>{title}</div>}
        <div>{children}</div>
      </div>
    </div>
  );
}

const HOST_STATE: Record<HostState, { label: string; tone: BadgeTone }> = {
  online: { label: "Online", tone: "ok" },
  offline: { label: "Offline", tone: "err" },
  key_unpinned: { label: "Host key not pinned", tone: "warn" },
  key_changed: { label: "Host key changed", tone: "err" },
  auth_failed: { label: "Authentication failed", tone: "err" },
  unknown: { label: "Not checked", tone: "neutral" },
};

export function HostStateBadge({ state }: { state: HostState }) {
  const s = HOST_STATE[state];
  return <Badge tone={s.tone} dot>{s.label}</Badge>;
}

export const CONNECTION_STATUS: Record<Connection["status"], { label: string; tone: BadgeTone }> = {
  valid: { label: "Valid", tone: "ok" },
  invalid: { label: "Invalid", tone: "err" },
  unverified: { label: "Unverified", tone: "warn" },
};

export function ConnectionStatusBadge({ status }: { status: Connection["status"] }) {
  const s = CONNECTION_STATUS[status];
  return <Badge tone={s.tone} dot>{s.label}</Badge>;
}

/** Runs one async action at a time and exposes its busy flag. A failure is shown as a toast. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const run = useCallback(async (fn: () => Promise<void>) => {
    setBusy(true);
    try { await fn(); } catch (e) { toast.error(e); } finally { setBusy(false); }
  }, []);
  return { busy, run };
}

export const mono = "mono break-all text-[13px]";

export const CONNECTIONS_CRUMB = { label: "Cloud connections", href: "/compute/clouds" };

/** What a connection page shows while it loads, or when the connection cannot be read (usually: it does not exist). */
export function DetailPlaceholder({ error }: { error: string | null }) {
  return (
    <div className="max-w-5xl">
      <Breadcrumb className="mb-2" items={[{ label: "Compute", href: "/compute" }, CONNECTIONS_CRUMB]} />
      {error ? (
        <EmptyState art="search" title="This connection could not be opened" description={error}
          action={<Button href="/compute/clouds">Back to cloud connections</Button>} />
      ) : (
        <div role="status" aria-label="Loading" className="space-y-4">
          <div className="flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><div className="space-y-2"><Skeleton className="h-5 w-56" /><Skeleton className="h-3 w-40" /></div></div>
          <Skeleton className="h-40 w-full rounded-xl" />
          <Skeleton className="h-28 w-full rounded-xl" />
        </div>
      )}
    </div>
  );
}
