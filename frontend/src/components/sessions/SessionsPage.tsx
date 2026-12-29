// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { History, Laptop, LogOut, MonitorSmartphone, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { ApiError, api } from "@/app/lib";
import { Page, Section } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, EmptyState, Skeleton, Table, toast, type Column } from "@/components/shell";
import { ago, exact, methodLabel, type RecentSignIn, type SessionRow, type SessionsView, type TrustedDevice } from "./types";

type Pending =
  | { kind: "session"; row: SessionRow }
  | { kind: "others" }
  | { kind: "all" }
  | { kind: "device"; row: TrustedDevice }
  | { kind: "devices" };

function SessionCard({ row, onSignOut }: { row: SessionRow; onSignOut: () => void }) {
  return (
    <li className={row.current ? "flex flex-wrap items-center gap-3 border-b border-[var(--divider)] shadow-[inset_3px_0_0_var(--accent)] px-4 py-3.5 last:border-b-0" : "flex flex-wrap items-center gap-3 border-b border-[var(--divider)] px-4 py-3.5 last:border-b-0"}>
      <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--muted)]"><Laptop size={18} /></span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{row.device.label || `${row.device.browser} on ${row.device.os}`}</span>
          {row.current && <Badge tone="ok" dot>This session</Badge>}
          <Badge>{methodLabel(row.method)}</Badge>
        </div>
        <div className="mt-0.5 text-[12px] text-[var(--muted)]">
          <span className="mono">{row.ip || "Unknown IP"}</span>
          <span aria-hidden> · </span>
          <span title={exact(row.last_active_at)}>Active {ago(row.last_active_at)}</span>
          <span aria-hidden> · </span>
          <span title={exact(row.created_at)}>Signed in {ago(row.created_at)}</span>
        </div>
      </div>
      {!row.current && <Button size="sm" icon={<LogOut />} onClick={onSignOut} aria-label={`Sign out ${row.device.label}`}>Sign out</Button>}
    </li>
  );
}

/** Where the signed-in person is signed in, the devices that skip the second factor, and recent sign-in attempts. */
export default function SessionsPage() {
  const view = useFetch<SessionsView>("/api/auth/sessions");
  const { signOut } = useAuth();
  const [pending, setPending] = useState<Pending | null>(null);
  const d = view.data;
  const others = d ? d.items.filter((s) => !s.current).length : 0;

  /** Ending something that is already over is what the person asked for: the list is reloaded instead of showing a "not found" error. */
  async function endOne(path: string, done: string) {
    try {
      await api(path, { method: "DELETE", quiet: true });
      toast.success(done);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 404)) throw e;
      toast.info("That one was already over");
    }
  }

  async function confirm(p: Pending) {
    if (p.kind === "session") {
      await endOne(`/api/auth/sessions/${encodeURIComponent(p.row.id)}`, "Session signed out");
    } else if (p.kind === "others") {
      await api("/api/auth/sessions/revoke-others", { method: "POST" });
      toast.success("Your other sessions were signed out");
    } else if (p.kind === "all") {
      await signOut({ everywhere: true });
      toast.success("Signed out everywhere");
      return;
    } else if (p.kind === "device") {
      await endOne(`/api/auth/trusted-devices/${encodeURIComponent(p.row.id)}`, "Device no longer trusted");
    } else {
      await api("/api/auth/trusted-devices/revoke-all", { method: "POST" });
      toast.success("All devices are no longer trusted");
    }
    view.reload();
  }

  const copy: Record<Pending["kind"], { title: string; label: string; body: string; danger?: boolean }> = {
    session: { title: "Sign out this session", label: "Sign out", body: "The device is signed out right away and has to sign in again." },
    others: { title: "Sign out all other sessions", label: "Sign out others", body: "Every session except this one is signed out. This one stays open." },
    all: { title: "Sign out everywhere", label: "Sign out everywhere", danger: true, body: "Every session, including this one, is signed out. You will need to sign in again." },
    device: { title: "Stop trusting this device", label: "Revoke", body: "The next sign-in from this device asks for a second factor again." },
    devices: { title: "Revoke all trusted devices", label: "Revoke all", danger: true, body: "Every device asks for a second factor again at its next sign-in." },
  };

  const deviceColumns: Column<TrustedDevice>[] = [
    { key: "label", header: "Device", cell: (t) => <span className="flex items-center gap-2"><span className="truncate font-medium">{t.label}</span>{t.current && <Badge tone="ok" dot>This device</Badge>}</span> },
    { key: "last", header: "Last used", width: "130px", cell: (t) => <span title={exact(t.last_used_at)}>{ago(t.last_used_at)}</span> },
    { key: "added", header: "Trusted since", width: "130px", cell: (t) => <span title={exact(t.created_at)}>{ago(t.created_at)}</span> },
    { key: "exp", header: "Expires", width: "150px", cell: (t) => exact(t.expires_at) || "-" },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "96px", align: "right", cell: (t) => <Button size="sm" variant="danger" onClick={() => setPending({ kind: "device", row: t })}>Revoke</Button> },
  ];
  const recentColumns: Column<RecentSignIn>[] = [
    { key: "at", header: "When", width: "170px", cell: (r) => <span title={exact(r.at)}>{ago(r.at)}</span> },
    { key: "label", header: "Device", cell: (r) => <span className="truncate">{r.label}</span> },
    { key: "ip", header: "IP address", width: "150px", cell: (r) => <span className="mono text-[12px]">{r.ip || "-"}</span> },
    { key: "method", header: "Method", width: "140px", cell: (r) => methodLabel(r.method) },
    { key: "outcome", header: "Result", width: "110px", cell: (r) => <Badge tone={r.outcome === "success" ? "ok" : "err"} dot>{r.outcome === "success" ? "Signed in" : r.outcome === "failed" ? "Failed" : r.outcome}</Badge> },
  ];

  return (
    <Page narrow title="Sessions" icon={<MonitorSmartphone />} iconHue="violet" description="Where you are signed in, which devices skip the second factor, and your recent sign-ins.">
      {view.error && <ErrorBanner>{view.error}</ErrorBanner>}
      <Section title="Your sessions" icon={<MonitorSmartphone />} hue="violet" bare
        description="Sign out any session you do not recognise. If something looks wrong, change your password too."
        actions={d && (
          <>
            <Button disabled={others === 0} onClick={() => setPending({ kind: "others" })}>Sign out all other sessions</Button>
            <Button variant="danger" icon={<LogOut />} onClick={() => setPending({ kind: "all" })}>Sign out everywhere</Button>
          </>
        )}>
        <ul className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]" aria-label="Your sessions">
          {!d && !view.error && [0, 1, 2].map((i) => (
            <li key={i} role="status" aria-label="Loading" className="flex items-center gap-3 border-b border-[var(--divider)] px-4 py-3.5 last:border-b-0">
              <Skeleton className="size-9 rounded-lg" /><div className="flex flex-col gap-2"><Skeleton className="h-4 w-48" /><Skeleton className="h-3 w-72" /></div>
            </li>
          ))}
          {d?.items.map((s) => <SessionCard key={s.id} row={s} onSignOut={() => setPending({ kind: "session", row: s })} />)}
          {d && d.items.length === 0 && <li><EmptyState compact title="No active sessions found" /></li>}
        </ul>
      </Section>

      <Section title="Trusted devices" icon={<ShieldCheck />} hue="emerald" bare
        description="Devices where you chose to skip the second factor for a while. Revoke one to be asked again."
        actions={d && d.trusted_devices.length > 0 && <Button variant="danger" onClick={() => setPending({ kind: "devices" })}>Revoke all</Button>}>
        <Table<TrustedDevice> columns={deviceColumns} rows={d?.trusted_devices ?? []} rowKey={(t) => t.id} loading={!d && !view.error} minWidth={620}
          empty={<EmptyState compact art="list" title="No trusted devices" description="A device appears here when you tick Trust this device while signing in with a second factor." />} />
      </Section>

      <Section title="Recent sign-ins" icon={<History />} hue="cyan" bare description="The latest attempts on your account, successful or not.">
        <Table<RecentSignIn> columns={recentColumns} rows={d?.recent_signins ?? []} rowKey={(r, i) => `${String(r.at)}-${i}`} loading={!d && !view.error} minWidth={620}
          empty={<EmptyState compact art="list" title="No recent sign-ins recorded" />} />
      </Section>

      {pending && (
        <ConfirmDialog title={copy[pending.kind].title} confirmLabel={copy[pending.kind].label} danger={copy[pending.kind].danger ?? pending.kind === "session"}
          body={pending.kind === "session" ? <>{copy.session.body} <b>{pending.row.device.label}</b> ({pending.row.ip}).</> : copy[pending.kind].body}
          onClose={() => setPending(null)} onConfirm={() => confirm(pending)} />
      )}
    </Page>
  );
}
