// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { BadgeCheck, BarChart3, Copy, Database, Eye, History, Lock, MessageCircle, MoreVertical, Settings, SquarePen, Star, Trash2, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, cx, toast } from "@/components/shell";
import { ConfirmDialog, useFetch } from "@/components/admin/ui";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import BenchmarkView from "./BenchmarkView";
import ChatView from "./ChatView";
import ConfigurePanel, { type ConfigTab } from "./ConfigurePanel";
import HistoryPanel from "./HistoryPanel";
import MonitorView from "./MonitorView";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { patchSpace } from "./spaceApi";
import type { Certification, VyxConversation, VyxSpace } from "./types";
import { ago } from "./types";
import { VyxIcon } from "./VyxIcon";

export type SpaceTab = "chat" | "monitor" | "benchmark";
const TAB_PATH: Record<SpaceTab, string> = { chat: "", monitor: "/monitoring", benchmark: "/benchmarks" };
const CONFIG_TABS = new Set(["about", "sources", "instructions", "examples"]);
const TABS: { value: SpaceTab; label: string; icon: typeof MessageCircle }[] = [
  { value: "chat", label: "Chat", icon: MessageCircle }, { value: "monitor", label: "Monitor", icon: Eye }, { value: "benchmark", label: "Benchmark", icon: BarChart3 },
];

const CERT_OPTIONS: { v: Certification; label: string; hint: string }[] = [
  { v: "", label: "None", hint: "No certification status." },
  { v: "certified", label: "Certified", hint: "Marks the space as vetted. It shows a certified badge and appears under the Certified filter." },
  { v: "deprecated", label: "Deprecated", hint: "Marks the space as retired so people look for a replacement." },
];

function CertificationDialog({ space, onClose, onSaved }: { space: VyxSpace; onClose: () => void; onSaved: (s: VyxSpace) => void }) {
  const [value, setValue] = useState<Certification>(space.certification);
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title="Assign certification" width={520} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={value === space.certification} onClick={async () => {
          setBusy(true);
          try { onSaved(await patchSpace(space.id, { certification: value })); toast.success(value ? `Space marked ${value}` : "Certification removed"); onClose(); } catch (e) { toast.error(e); setBusy(false); }
        }}>Save</Button></>}>
      <div role="radiogroup" aria-label="Certification" className="space-y-2">
        {CERT_OPTIONS.map((o) => (
          <label key={o.v} className={cx("flex cursor-pointer items-start gap-3 rounded-lg border p-3 transition-colors", value === o.v ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--divider)] hover:bg-[var(--hover)]")}>
            <input type="radio" name="certification" checked={value === o.v} onChange={() => setValue(o.v)}
              className="mt-0.5 size-4 shrink-0 cursor-pointer appearance-none rounded-full border border-[var(--control-border)] bg-[var(--surface-2)] checked:border-[5px] checked:border-[var(--accent)] focus-visible:shadow-[0_0_0_3px_var(--ring)]" />
            <span><span className="block font-semibold">{o.label}</span><span className="text-[var(--muted)]">{o.hint}</span></span>
          </label>
        ))}
      </div>
    </Dialog>
  );
}

/** Frame shared by the chat, monitoring and benchmark routes of one Vyx space: header, tabs, side panels and dialogs. */
export default function SpacePage({ id, tab }: { id: string; tab: SpaceTab }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const spaceReq = useFetch<VyxSpace>(`/api/vyx/spaces/${id}`);
  const convs = useFetch<{ items: VyxConversation[] }>(`/api/vyx/spaces/${id}/conversations`);
  const [space, setSpace] = useState<VyxSpace | null>(null);
  const [resetKey, setResetKey] = useState(0);
  const [dialog, setDialog] = useState<"share" | "certify" | "delete" | null>(null);

  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { if (spaceReq.data) setSpace(spaceReq.data); }, [spaceReq.data]);
  useEffect(() => { void api(`/api/vyx/spaces/${id}/view`, { method: "POST", quiet: true }).catch(() => undefined); }, [id]);

  const panel = params.get("sp");
  const configTab = (CONFIG_TABS.has(params.get("ct") ?? "") ? params.get("ct") : "about") as ConfigTab;
  const conversationId = params.get("c");
  const reloadConvs = convs.reload;

  const go = useCallback((patch: Record<string, string | null>) => {
    const q = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(patch)) { if (v === null) q.delete(k); else q.set(k, v); }
    const s = q.toString();
    router.replace(`${pathname}${s ? `?${s}` : ""}`);
  }, [params, pathname, router]);

  const base = `/vyx/${id}`;
  const newChat = () => {
    setResetKey((k) => k + 1);
    if (tab !== "chat") router.push(base); else go({ c: null });
  };

  if (spaceReq.error && !space) {
    return (
      <Page>
        <EmptyState art="search" title="This space could not be opened" description={spaceReq.error}
          action={<Button variant="primary" href="/vyx">Back to Vyx</Button>} />
      </Page>
    );
  }
  if (!space) {
    return (
      <Page>
        <div className="flex items-start gap-3"><Skeleton className="size-10 rounded-[10px]" /><div className="flex-1 space-y-2"><Skeleton className="h-6 w-64" /><Skeleton className="h-3 w-96 max-w-full" /></div></div>
        <Skeleton className="mt-6 h-[320px] w-full rounded-xl" />
      </Page>
    );
  }

  const canManage = space.access === "CAN_MANAGE";
  const toggleFavorite = async () => {
    const next = !space.favorite;
    setSpace({ ...space, favorite: next });
    try { await patchSpace(space.id, { favorite: next }); } catch (e) { setSpace(space); toast.error(e); }
  };
  const panelBtn = "aria-pressed:border-[var(--accent-line)] aria-pressed:bg-[var(--accent-bg)] aria-pressed:text-[var(--accent-text)]";

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 px-4 pt-4">
        <PageHeader
          breadcrumb={[{ label: "Vyx", href: "/vyx" }, { label: space.name }]}
          title={space.name} icon={<VyxIcon />} iconHue="violet"
          description={
            <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <Badge tone="cyan" icon={<Database />}>{space.engine}, {space.tables.length} table{space.tables.length === 1 ? "" : "s"}</Badge>
              {space.certification === "certified" && <Badge tone="info" icon={<BadgeCheck />}>Certified</Badge>}
              {space.certification === "deprecated" && <Badge tone="warn" icon={<TriangleAlert />}>Deprecated</Badge>}
              <span className="max-w-[260px] truncate">Owner {space.owner}</span>
              <span>Updated {ago(space.updated_at)}</span>
              <FeedbackLink area="Vyx" />
            </span>
          }
          actions={<>
            <IconButton label="New chat" icon={<SquarePen />} onClick={newChat} />
            <IconButton label="Past chats" icon={<History />} active={panel === "history"} onClick={() => go({ sp: panel === "history" ? null : "history" })} />
            <IconButton label={space.favorite ? "Remove from favorites" : "Add to favorites"} active={space.favorite} onClick={() => { void toggleFavorite(); }}
              icon={<Star className={space.favorite ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} />
            <Button icon={<Settings />} aria-pressed={panel === "context"} className={panelBtn} onClick={() => go({ sp: panel === "context" ? null : "context" })}>Configure</Button>
            <Button variant="primary" icon={<Lock />} onClick={() => setDialog("share")}>Share</Button>
            <Menu align="end" trigger={<IconButton label="Space actions" icon={<MoreVertical />} />}
              items={[
                { label: "Clone", icon: <Copy />, onSelect: async () => { try { const c = await api<VyxSpace>(`/api/vyx/spaces/${id}/clone`, { method: "POST" }); toast.success("Space cloned"); router.push(`/vyx/${c.id}`); } catch (e) { toast.error(e); } } },
                { label: space.certification === "certified" ? "Certified" : space.certification === "deprecated" ? "Deprecated" : "Assign certification", icon: <BadgeCheck />, disabled: !canManage, onSelect: () => setDialog("certify") },
                { type: "separator" },
                { label: "Delete", icon: <Trash2 />, danger: true, disabled: !canManage, onSelect: () => setDialog("delete") },
              ]} />
          </>}
          tabs={<Tabs value={tab} tabs={TABS.map((t) => ({ value: t.value, href: `${base}${TAB_PATH[t.value]}`, label: <span className="inline-flex items-center gap-1.5"><t.icon size={14} />{t.label}</span> }))} />}
        />
      </div>

      <div className="flex min-h-0 flex-1 gap-3 px-4 pb-4">
        <main className="min-w-0 flex-1">
          {tab === "chat" && (
            <ChatView space={space} conversationId={conversationId} resetKey={resetKey} onConversation={(c) => go({ c })} onConversationsChanged={reloadConvs}
              onSpaceChange={setSpace} prefill={params.get("q")} />
          )}
          {tab === "monitor" && <MonitorView space={space} />}
          {tab === "benchmark" && <BenchmarkView space={space} />}
        </main>
        {panel === "context" && <ConfigurePanel space={space} tab={configTab} onTab={(t) => go({ ct: t })} onClose={() => go({ sp: null, ct: null })} onSpace={setSpace} />}
        {panel === "history" && (
          <HistoryPanel conversations={convs.data?.items ?? null} activeId={conversationId} onChanged={reloadConvs}
            onSelect={(c) => { if (tab !== "chat") router.push(`${base}?c=${c}&sp=history`); else go({ c }); }}
            onDeleted={(c) => { reloadConvs(); if (c === conversationId) go({ c: null }); }} onClose={() => go({ sp: null })} />
        )}
      </div>

      {dialog === "share" && <ObjectAccessDialog open kind="vyx-space" objectId={space.id} title={space.name} canEdit={space.access === "CAN_MANAGE"} link={`${window.location.origin}/vyx/${space.id}`} onClose={() => setDialog(null)} />}
      {dialog === "certify" && <CertificationDialog space={space} onClose={() => setDialog(null)} onSaved={setSpace} />}
      {dialog === "delete" && (
        <ConfirmDialog danger title="Delete Vyx space" confirmLabel="Delete" onClose={() => setDialog(null)}
          body={<>Delete <strong>{space.name}</strong> with its conversations, feedback and benchmarks? This cannot be undone.</>}
          onConfirm={async () => { await api(`/api/vyx/spaces/${space.id}`, { method: "DELETE" }); toast.success("Space deleted"); router.push("/vyx"); }} />
      )}
    </div>
  );
}
