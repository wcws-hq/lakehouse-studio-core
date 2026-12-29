// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ownerLabel } from "@/components/workspace/privacy";
import { useRef, useState } from "react";
import { useAuth } from "@/components/auth/session";
import { Code2, Link2, Lock, LockOpen } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconTile, TextArea, copyText, cx, toast, type Hue } from "@/components/shell";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { errorMessage, formatDate } from "@/components/workspace/ui";
import type { DashboardFull, Definition } from "./types";
import NotifyViewers, { saveViewers, type ViewersValue } from "@/components/notify/NotifyViewers";

const dashboardUrl = (id: string, published: boolean) => `${window.location.origin}/dashboards/${id}${published ? "/published" : ""}`;

function CopyLink({ url, label = "Copy link" }: { url: string; label?: string }) {
  return <Button variant="ghost" icon={<Link2 />} className="text-[var(--accent-text)]" onClick={() => copyText(url, "Link")}>{label}</Button>;
}

export function PublishDialog({ dash, busy, onPublish, onClose }: {
  dash: DashboardFull; busy: boolean; onPublish: (credentials: "publisher" | "viewer", notify: boolean) => void | Promise<void>; onClose: () => void;
}) {
  const [mode, setMode] = useState<"publisher" | "viewer">(dash.credentials);
  const publisher = useAuth().status.user?.username ?? dash.owner; // the data permission published queries run with is the publisher's: the person who presses Publish, not the owner
  const [viewers, setViewers] = useState<ViewersValue | null>(null);
  const [saving, setSaving] = useState(false);
  const noRecipients = !!viewers && viewers.notify && viewers.users.length + viewers.groups.length + viewers.emails.length === 0;
  const inFlight = useRef(false);
  const publish = async () => {
    if (!viewers || inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    try {
      await saveViewers(dash.id, viewers);
    } catch (e) {
      toast.error(e);
      setSaving(false);
      inFlight.current = false;
      return;
    }
    setSaving(false);
    await onPublish(mode, viewers.notify);
    inFlight.current = false;
  };
  const card = (value: "publisher" | "viewer", icon: React.ReactNode, hue: Hue, title: string, sub: string | null, body: string) => (
    <button type="button" onClick={() => setMode(value)} aria-pressed={mode === value}
      className={cx("flex flex-1 cursor-pointer gap-3 rounded-lg border p-4 text-left transition-[border-color,box-shadow,background-color]", mode === value ? "border-[var(--accent-line)] bg-[var(--accent-bg)] shadow-[0_0_28px_-12px_var(--accent)]" : "border-[var(--control-border)] hover:border-[var(--muted)] hover:bg-[var(--hover)]")}>
      <IconTile icon={icon} hue={hue} size="md" glow={mode === value} />
      <span className="min-w-0">
        <span className="block font-semibold">{title}</span>
        {sub && <span className="block text-[var(--muted)]">{sub}</span>}
        <span className="mt-2 block text-[var(--muted)]">{body}</span>
      </span>
    </button>
  );
  return (
    <Dialog title={`Publish ${dash.name}`} onClose={onClose} width={880}
      footer={<><span className="mr-auto"><CopyLink url={dashboardUrl(dash.id, true)} /></span><Button variant="primary" loading={busy || saving} disabled={!viewers || noRecipients} onClick={publish}>{dash.published ? "Publish changes" : "Publish"}</Button></>}>
      <div className="flex gap-3">
        {card("publisher", <LockOpen />, "emerald", "Share data permission (default)", `Publisher credential: ${publisher} (you)`, "Viewers run queries using the publisher's credentials, enabling a shared cache for performance.")}
        {card("viewer", <Lock />, "violet", "Individual data permission", null, "Each viewer of a published dashboard uses their own data permission to run queries. This can lead to more frequent refresh operations.")}
      </div>
      <NotifyViewers dashboardId={dash.id} value={viewers} onChange={setViewers} />
    </Dialog>
  );
}

/** The dashboard's access dialog, with its link and an embed snippet for published dashboards. */
export function DashboardAccessDialog({ dash, onClose }: { dash: DashboardFull; onClose: () => void }) {
  const [embed, setEmbed] = useState(false);
  const snippet = `<iframe src="${window.location.origin}/embed/dashboards/${dash.id}" width="100%" height="600" frameborder="0"></iframe>`;
  return (
    <ObjectAccessDialog open kind="dashboard" objectId={dash.id} title={dash.name} onClose={onClose} link={dashboardUrl(dash.id, dash.published)}
      footerExtra={<Button variant="ghost" icon={<Code2 />} disabled={!dash.published} title={dash.published ? undefined : "Publish the dashboard to embed it"} onClick={() => setEmbed((e) => !e)}>Embed dashboard</Button>}
      extra={embed ? (
        <div>
          <div className="mb-1 font-semibold">Embed code</div>
          <TextArea readOnly value={snippet} rows={3} className="mono text-[12px]" onFocus={(e) => e.currentTarget.select()} />
          <p className="mt-1 text-[12px] text-[var(--muted)]">Viewers sign in to Lakehouse Studio and see only what they have access to. The frame shows in light mode; add ?colorScheme=dark, or ?colorScheme=light%20dark to follow the browser. Browsers send the sign-in cookie into a frame only when the page that embeds it is on the same site as Lakehouse Studio; on another site viewers get a prompt to open Lakehouse Studio instead.</p>
        </div>
      ) : undefined} />
  );
}

export function DetailsDialog({ dash, onClose }: { dash: DashboardFull; onClose: () => void }) {
  const rows: [string, string][] = [
    ["Owner", ownerLabel(dash.owner)], ["Created", formatDate(dash.created_at)], ["Last modified", formatDate(dash.updated_at)],
    ["Published", dash.published_at ? formatDate(dash.published_at) : "Not published"], ["Data permission", dash.credentials === "viewer" ? "Individual data permission" : "Share data permission"],
    ["Certification", dash.certification === "certified" ? "Certified" : "None"], ["Schedules", String(dash.schedules)], ["Opened", `${dash.open_count} times`], ["ID", dash.id],
  ];
  return (
    <Dialog title="Dashboard details" onClose={onClose} width={520}>
      <dl className="grid grid-cols-[140px_1fr] gap-y-2">{rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>)}</dl>
    </Dialog>
  );
}

export function SettingsDialog({ def, onChange, onClose }: { def: Definition; onChange: (s: Definition["settings"]) => void; onClose: () => void }) {
  return (
    <Dialog title="Settings" onClose={onClose} width={440} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <div className="flex flex-col gap-2">
        <div className="font-semibold">Canvas width</div>
        {(["fluid", "fixed"] as const).map((w) => (
          <label key={w} className="flex cursor-pointer items-center gap-2">
            <input type="radio" name="canvas-width" checked={def.settings.canvas_width === w} onChange={() => onChange({ ...def.settings, canvas_width: w })} className="size-4 accent-[var(--accent)]" />
            {w === "fluid" ? "Fluid: fill the window" : "Fixed: centered, up to 1200 px wide"}
          </label>
        ))}
      </div>
    </Dialog>
  );
}

export function CertifyDialog({ dash, onDone, onClose }: { dash: DashboardFull; onDone: (certified: boolean) => void; onClose: () => void }) {
  const [certified, setCertified] = useState(dash.certification === "certified");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    setBusy(true); setError(null);
    try {
      const was = dash.certification === "certified";
      if (certified !== was) {
        await api(`/api/discover/${certified ? "certify" : "uncertify"}`, { method: "POST", body: JSON.stringify({ asset_id: `dashboard:${dash.id}`, note }), quiet: true });
        toast.success(certified ? "Dashboard certified" : "Certification removed");
      }
      onDone(certified);
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  return (
    <Dialog title="Assign certification" onClose={onClose} width={460}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Save</Button></>}>
      <div className="flex flex-col gap-2">
        {([[true, "Certified", "Marks this dashboard as a trusted source in lists and Discover."], [false, "None", "No certification."]] as const).map(([v, label, hint]) => (
          <label key={label} className="flex cursor-pointer items-start gap-2">
            <input type="radio" name="cert" checked={certified === v} onChange={() => setCertified(v)} className="mt-0.5 size-4 accent-[var(--accent)]" />
            <span><span className="font-semibold">{label}</span><span className="block text-[var(--muted)]">{hint}</span></span>
          </label>
        ))}
        <label className="mt-2 flex flex-col gap-1"><span className="font-semibold">Note (optional)</span><TextArea value={note} onChange={(e) => setNote(e.target.value)} rows={2} /></label>
        {error && <div className="text-[var(--err)]" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}
