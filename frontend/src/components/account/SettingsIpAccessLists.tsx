// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, Toggle, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import SettingsIpListDialog from "./SettingsIpListDialog";
import type { IpAccessList, IpAccessOverview } from "./SettingsTypes";

const LISTS = "/api/2.0/ip-access-lists";

/** A change the server refused because it would block the caller's own address; `run(true)` repeats it with `force`. */
type Forced = { title: string; message: string; run: () => Promise<void> };

/**
 * IP access lists of the account: the master switch, your own address, and a table of allow and block lists with an enabled switch, edit and delete.
 * A change that would block your own address is refused by the server; the page then asks before repeating it with `force`.
 */
export default function SettingsIpAccessLists() {
  const view = useFetch<IpAccessOverview>("/api/account/ip-access");
  const [editing, setEditing] = useState<IpAccessList | "new" | null>(null);
  const [deleting, setDeleting] = useState<IpAccessList | null>(null);
  const [forced, setForced] = useState<Forced | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const d = view.data;

  /** Runs a change; a 409 (it would lock you out) opens the confirmation instead of failing. One change at a time. */
  async function attempt(key: string, title: string, success: string, run: (force: boolean) => Promise<unknown>) {
    if (busy) return;
    setBusy(key);
    const done = () => { toast.success(success); view.reload(); };
    try {
      await run(false);
      done();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setForced({ title, message: e.message, run: async () => { await run(true); done(); } });
      else toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  const send = (path: string, method: string, body: unknown, force: boolean) =>
    api(`${path}${force ? "?force=true" : ""}`, { method, quiet: true, body: body === undefined ? undefined : JSON.stringify(body) });

  const columns: Column<IpAccessList>[] = [
    { key: "label", header: "Label", width: "220px", cell: (l) => <span className="font-medium" title={`${l.label}\nUpdated ${new Date(l.updated_at).toLocaleString()} by ${l.updated_by_name}`}>{l.label}</span> },
    { key: "type", header: "Type", width: "90px", cell: (l) => <Badge tone={l.list_type === "ALLOW" ? "ok" : "err"}>{l.list_type === "ALLOW" ? "Allow" : "Block"}</Badge> },
    { key: "count", header: "Addresses", width: "100px", align: "right", cell: (l) => <span className="tabular-nums" title={l.ip_addresses.slice(0, 20).join("\n")}>{l.address_count}</span> },
    { key: "enabled", header: "Status", width: "120px", cell: (l) => (
      <Toggle label={`${l.label} enabled`} checked={l.enabled} disabled={busy !== null}
        onChange={() => void attempt(l.list_id, l.enabled ? "Disable this list" : "Enable this list", l.enabled ? "List disabled" : "List enabled", (force) => send(`${LISTS}/${encodeURIComponent(l.list_id)}`, "PATCH", { enabled: !l.enabled }, force))} />
    ) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "88px", align: "right", cell: (l) => (
      <span className="inline-flex gap-1">
        <IconButton label={`Edit ${l.label}`} icon={<Pencil />} size="sm" disabled={busy !== null} onClick={() => setEditing(l)} />
        <IconButton label={`Delete ${l.label}`} icon={<Trash2 />} size="sm" disabled={busy !== null} onClick={() => setDeleting(l)} />
      </span>
    ) },
  ];

  if (view.error && !d) return <div className="py-4"><ErrorBanner onRetry={view.reload}>{view.error}</ErrorBanner></div>;
  if (!d) return <SectionSkeleton inside rows={3} />;
  const full = d.lists.length >= d.limits.max_lists;
  return (
    <div>
      {view.error && <div className="pt-4"><ErrorBanner onRetry={view.reload}>{view.error}</ErrorBanner></div>}
      <SettingRow title="Enforce IP access lists"
        description="While this is on, enabled block lists refuse their addresses, and when an enabled allow list exists only its addresses can reach the account. While it is off every address can connect and the lists are only saved."
        hint={<div className="mt-1 flex flex-wrap items-center gap-2 text-[13px]">
          <span>Your IP: <span className="mono font-semibold">{d.your_ip || "unknown"}</span></span>
          {d.active ? <Badge tone={d.your_ip_allowed ? "ok" : "err"} dot>{d.your_ip_allowed ? "Allowed" : "Blocked"}</Badge> : <Badge dot>Not enforced</Badge>}
        </div>}>
        <Toggle label="Enforce IP access lists" checked={d.enabled} disabled={busy !== null}
          onChange={(on) => void attempt("switch", on ? "Turn IP access lists on" : "Turn IP access lists off", on ? "IP access lists are on" : "IP access lists are off", (force) => send("/api/account/ip-access/enabled", "PUT", { enabled: on }, force))} />
      </SettingRow>
      <div className="py-4">
        <div className="mb-3 flex flex-wrap items-center gap-3 px-1">
          <Badge>{d.lists.length} {d.lists.length === 1 ? "list" : "lists"}</Badge>
          <span className="text-[12px] text-[var(--muted)]">{d.values} of {d.limits.max_values} addresses used</span>
          <Button className="ml-auto" icon={<Plus />} disabled={full || busy !== null} title={full ? `An account holds at most ${d.limits.max_lists} lists` : undefined} onClick={() => setEditing("new")}>Add list</Button>
        </div>
        <Table<IpAccessList> columns={columns} rows={d.lists} rowKey={(l) => l.list_id}
          empty={<EmptyState compact art="list" title="No IP access lists" description="Every address can reach the account. Add an allow list to limit it to your office or VPN, or a block list to shut out an address." />} />
        <p className="mt-3 text-[12px] leading-4 text-[var(--muted)]">
          Applies to the whole account: sign-in, the console, every workspace, API tokens and the token endpoint. A block list wins over an allow list. The health check and Delta Sharing
          recipients (who have their own address lists) are exempt. Notebooks, jobs and apps on this server call back from 127.0.0.1, so add it to an allow list if they should keep working.
          Behind a reverse proxy the address is the visitor&apos;s only when the proxy is trusted (LAKEHOUSE_TRUSTED_PROXIES).
        </p>
      </div>
      {editing && (
        <SettingsIpListDialog list={editing === "new" ? null : editing} yourIp={d.your_ip} canAdd={!full} onClose={() => setEditing(null)}
          onSaved={(message) => { toast.success(message); view.reload(); }} />
      )}
      {deleting && (
        <ConfirmDialog title="Delete this list" confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          body={<>Delete <b>{deleting.label}</b> ({deleting.address_count} {deleting.address_count === 1 ? "address" : "addresses"})? Addresses it allowed or blocked are treated by the remaining lists from then on.</>}
          onConfirm={async () => {
            const target = deleting;
            await attempt(target.list_id, "Delete this list", "List deleted", (force) => send(`${LISTS}/${encodeURIComponent(target.list_id)}`, "DELETE", undefined, force));
          }} />
      )}
      {forced && (
        <ConfirmDialog title={forced.title} confirmLabel="Do it anyway" danger onClose={() => setForced(null)}
          body={<>{forced.message}</>}
          onConfirm={async () => { await forced.run(); }} />
      )}
    </div>
  );
}
