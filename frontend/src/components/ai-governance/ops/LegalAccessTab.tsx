// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Ban, FolderOpen, KeyRound } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import type { Principal } from "@/components/admin/types";
import { Check, ErrorBanner, Pager, useFetch } from "@/components/admin/ui";
import { PersonPick } from "@/components/directory/PersonSelect";
import type { DirectoryEntry } from "@/components/directory/directory";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, EmptyState, Field, Select, Table, TextArea, toast, type BadgeTone, type Column } from "@/components/shell";
import { useAiAccess } from "../access";
import GrantItems from "./GrantItems";
import {
  PAGE_SIZE, REASON_MAX_CHARS, REASON_MIN_CHARS, TTL_CHOICES_MINUTES, TTL_DEFAULT_MINUTES,
  type AccessLog, type AccessLogRow, type Grant, type GrantCreated, type GrantState,
} from "./types";
import { LoadMore, Notice, fmtDateTime, useCursorList } from "./ui";

const STATE_TONE: Record<GrantState, BadgeTone> = { active: "warn", expired: "neutral", revoked: "neutral" };
const STATE_LABEL: Record<GrantState, string> = { active: "Active", expired: "Expired", revoked: "Revoked" };
const ACTION_LABEL: Record<string, string> = { grant: "Granted", read: "Read", revoke: "Revoked" };
const ACTION_PREFIX = "ai.legal_access.";

const ttlLabel = (m: number) => (m === 60 ? "1 hour" : `${m} minutes`);

/** Grant form. A retried or double-submitted request returns the grant already open for that person instead of making another. */
function GrantForm({ onGranted }: { onGranted: () => void }) {
  const me = useFetch<Principal>("/api/settings/whoami");
  const [person, setPerson] = useState<DirectoryEntry | null>(null);
  const ownerId = person && person.id !== me.data?.id ? person.id : "";
  const [reason, setReason] = useState("");
  const [ttl, setTtl] = useState(String(TTL_DEFAULT_MINUTES));
  const [notify, setNotify] = useState(true);
  const [saving, setSaving] = useState(false);
  const inflight = useRef(false);
  const length = reason.trim().length;
  const reasonOk = length >= REASON_MIN_CHARS && length <= REASON_MAX_CHARS;

  async function submit() {
    if (inflight.current || !ownerId || !reasonOk) return;
    inflight.current = true;
    setSaving(true);
    try {
      const g = await api<GrantCreated>("/api/ai-protection/legal-access", { method: "POST", body: JSON.stringify({ owner_id: ownerId, reason: reason.trim(), ttl_minutes: Number(ttl), notify_owner: notify }) });
      toast.success(g.reused ? `You already have an active grant for ${g.owner_name}. It was not extended` : `Access to ${g.owner_name} opened until ${new Date(g.expires_at).toLocaleTimeString()}`);
      setReason("");
      setPerson(null);
      onGranted();
    } catch {
      // the api helper already toasted the reason
    } finally {
      inflight.current = false;
      setSaving(false);
    }
  }

  return (
    <Card title="Open a person's AI history" icon={<KeyRound />} hue="rose" note="Break-glass access for investigations and legal requests. Short, justified and audited.">
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Notice tone="warn" title="Every read is audited">
          The grant, every list you open, every item you read and the revoke are recorded with your name and the reason, and the owner may be notified. Content is shown only inside this page, is never cached, and the grant ends by itself.
        </Notice>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Person" required error={person && !ownerId ? "Choose someone other than yourself" : undefined}>
            <PersonPick value={person} onChange={setPerson} label="Person" disabled={saving} />
          </Field>
          <Field label="Duration" required>
            <Select aria-label="Duration" value={ttl} onChange={setTtl} disabled={saving} options={TTL_CHOICES_MINUTES.map((m) => ({ value: String(m), label: ttlLabel(m) }))} />
          </Field>
        </div>
        <Field label="Reason" required hint={`${length} of ${REASON_MAX_CHARS}. At least ${REASON_MIN_CHARS} characters. Say what request or case this is for.`}
          error={length > 0 && !reasonOk ? `Use ${REASON_MIN_CHARS} to ${REASON_MAX_CHARS} characters` : undefined}>
          <TextArea rows={3} value={reason} maxLength={REASON_MAX_CHARS} onChange={(e) => setReason(e.target.value)} invalid={length > 0 && !reasonOk} disabled={saving} aria-label="Reason" />
        </Field>
        <Check checked={notify} onChange={setNotify} disabled={saving}>Tell the person in their inbox that their AI history was opened (never what was read)</Check>
        <div><Button type="submit" variant="primary" loading={saving} disabled={!ownerId || !reasonOk || saving}>Open access</Button></div>
      </form>
    </Card>
  );
}

type LogState = { data: AccessLog | null; error: string | null };

function AccessLogCard({ log, page, onPage }: { log: LogState; page: number; onPage: (p: number) => void }) {
  const columns: Column<AccessLogRow>[] = [
    { key: "ts", header: "When", width: "170px", cell: (r) => <span className="tnum">{fmtDateTime(r.ts)}</span> },
    { key: "action", header: "Action", width: "100px", cell: (r) => ACTION_LABEL[r.action.replace(ACTION_PREFIX, "")] ?? r.action },
    { key: "actor", header: "Administrator", width: "140px", cell: (r) => <span className="truncate">{r.actor}</span> },
    { key: "owner", header: "Person", width: "140px", cell: (r) => <span className="truncate">{r.target_name ?? "n/a"}</span> },
    { key: "what", header: "What", cell: (r) => <span className="truncate">{[r.details?.kind, r.details?.access].filter(Boolean).join(", ") || "n/a"}</span> },
    { key: "reason", header: "Reason", cell: (r) => <span className="truncate" title={String(r.details?.reason ?? "")}>{String(r.details?.reason ?? "n/a")}</span> },
    { key: "outcome", header: "Outcome", width: "100px", cell: (r) => <Badge tone={r.outcome === "success" ? "ok" : "err"}>{r.outcome}</Badge> },
  ];
  return (
    <Card title="Access log" note="Every grant, read and revoke. Contains who, whose, why and which items, never content.">
      {log.error && <ErrorBanner>{log.error}</ErrorBanner>}
      <Table<AccessLogRow> columns={columns} rows={log.data?.items ?? []} rowKey={(r) => String(r.id)} loading={!log.data && !log.error} minWidth={900}
        empty={<EmptyState compact title="No legal access yet" description="Grants and reads appear here as they happen." />} />
      {log.data && log.data.total > PAGE_SIZE && <Pager page={page} pages={Math.ceil(log.data.total / PAGE_SIZE)} onPage={onPage} total={log.data.total} label="entries" />}
    </Card>
  );
}

/** Legal access: open a grant, browse the owner's items while it lasts, revoke it, and read the audit log. */
export default function LegalAccessTab() {
  const { canManage } = useAiAccess();
  const grants = useCursorList<Grant>("/api/ai-protection/legal-access?limit=" + PAGE_SIZE);
  const [logPage, setLogPage] = useState(0);
  const log = useFetch<AccessLog>(`/api/ai-protection/legal-access/log?limit=${PAGE_SIZE}&offset=${logPage * PAGE_SIZE}`);
  const { reload: reloadLog } = log;
  const { reload: reloadGrants } = grants;
  const refresh = () => { reloadGrants(); reloadLog(); };
  const [browsing, setBrowsing] = useState<Grant | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);
  const inflight = useRef(false);

  async function revoke(g: Grant) {
    if (inflight.current) return;
    inflight.current = true;
    setRevoking(g.id);
    try {
      await api<Grant>(`/api/ai-protection/legal-access/${g.id}/revoke`, { method: "POST" });
      toast.success(`Access to ${g.owner_name} ended`);
      refresh();
    } catch {
      // the api helper already toasted the reason
    } finally {
      inflight.current = false;
      setRevoking(null);
    }
  }

  const columns: Column<Grant>[] = [
    { key: "owner", header: "Person", width: "140px", cell: (g) => <span className="truncate font-medium">{g.owner_name}</span> },
    { key: "admin", header: "Opened by", width: "130px", cell: (g) => <span className="truncate">{g.admin_name}</span> },
    { key: "state", header: "State", width: "100px", cell: (g) => <Badge tone={STATE_TONE[g.state]} dot>{STATE_LABEL[g.state]}</Badge> },
    { key: "actions", header: "", width: "230px", align: "right", cell: (g) => g.state === "active" && canManage && (
      <span className="inline-flex gap-2">
        <Button size="sm" icon={<FolderOpen />} disabled={revoking !== null} onClick={() => setBrowsing(g)}>Open items</Button>
        <Button size="sm" variant="danger" icon={<Ban />} loading={revoking === g.id} disabled={revoking !== null} onClick={() => void revoke(g)}>Revoke</Button>
      </span>
    ) },
    { key: "when", header: "Opened", width: "170px", cell: (g) => <span className="tnum">{fmtDateTime(g.created_at)}</span> },
    { key: "until", header: "Ends", width: "170px", cell: (g) => <span className="tnum">{fmtDateTime(g.revoked_at ?? g.expires_at)}</span> },
    { key: "reads", header: "Reads", width: "70px", align: "right", cell: (g) => <span className="tnum">{g.reads}</span> },
    { key: "notified", header: "Owner told", width: "100px", cell: (g) => (g.notify_owner ? (g.notified ? "Yes" : "Not delivered") : "No") },
    { key: "reason", header: "Reason", cell: (g) => <span className="truncate" title={g.reason}>{g.reason}</span> },
  ];

  return (
    <div className="flex flex-col gap-4">
      {canManage && <GrantForm onGranted={refresh} />}
      <Card title="Grants" note="Newest first. Only the administrator who opened a grant can read through it. Revoking ends it at once.">
        {grants.error && <ErrorBanner>{grants.error}</ErrorBanner>}
        <Table<Grant> columns={columns} rows={grants.items} rowKey={(g) => g.id} loading={grants.loading} minWidth={1260}
          empty={<EmptyState compact title="No grants yet" description="Nobody has opened another person's AI history." />} />
        <LoadMore hasMore={grants.hasMore} loading={grants.loadingMore} onMore={() => void grants.more()} />
      </Card>
      <AccessLogCard log={log} page={logPage} onPage={setLogPage} />
      {browsing && <GrantItems grant={browsing} onClose={() => { setBrowsing(null); refresh(); }} />}
    </div>
  );
}
