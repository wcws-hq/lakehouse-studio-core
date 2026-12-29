// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Lock, RotateCcw, Save } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ApiError } from "@/app/lib";
import { ErrorBanner } from "@/components/admin/ui";
import { Button, Skeleton, toast } from "@/components/shell";
import { MANAGE_HINT, dx, parseFieldErrors, useBusy, useDx, type DiagAccess } from "./api";
import { ActivitySection } from "./settings/ActivitySection";
import { AlertsSection } from "./settings/AlertsSection";
import { CaptureSection, PrivacySection } from "./settings/CaptureSection";
import type { SectionProps } from "./settings/fields";
import { ForwarderSection } from "./settings/ForwarderSection";
import { toBody, toEditable, validate, type Editable } from "./settings/model";
import { DataSection, RetentionSection } from "./settings/RetentionSection";
import { UxTrailSection } from "./settings/UxTrailSection";
import type { Settings } from "./types";
import { GatedButton, LoadError } from "./ui";

/** Capture, privacy, retention, forwarder and alert settings. Edits stay in a draft until Save; the server's 422 messages are shown next to their fields. */
export function SettingsTab({ access }: { access: DiagAccess }) {
  const settings = useDx<Settings>("/settings");
  const { data, error } = settings;
  const [draft, setDraft] = useState<Editable | null>(null);
  const [server, setServer] = useState<{ fields: Record<string, string>; general: string[] } | null>(null);
  const { busy, run } = useBusy();
  const ro = !access.manage;

  const saved = useMemo(() => (data ? toEditable(data) : null), [data]);
  const current = draft ?? saved;
  const dirty = draft !== null && saved !== null && JSON.stringify(draft) !== JSON.stringify(saved);
  const clientErrors = useMemo(() => (current ? validate(current) : {}), [current]);
  const errors = useMemo(() => ({ ...(server?.fields ?? {}), ...clientErrors }), [server, clientErrors]);
  const invalid = Object.keys(clientErrors).length > 0;

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  if (error && !data) return <LoadError error={error} onRetry={settings.refresh} what="the settings" />;
  if (!data || !current || !saved) return <div role="status" aria-label="Loading settings" className="space-y-4"><Skeleton className="h-48 rounded-lg" /><Skeleton className="h-48 rounded-lg" /></div>;

  const set: SectionProps["set"] = (change) => {
    const next = structuredClone(current);
    change(next);
    setDraft(next);
    setServer(null);
  };
  const props: SectionProps = { d: current, set, errors, ro };
  const discard = () => { setDraft(null); setServer(null); };
  const save = () => run(async () => {
    try {
      const next = await dx.putSettings(toBody(current));
      settings.mutate(next);
      setDraft(null);
      setServer(null);
      toast.success("Settings saved");
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 422) throw e;
      setServer(parseFieldErrors(e.message));
    }
  });
  const rejected = Object.entries(server?.fields ?? {});

  return (
    <div className="space-y-4 pb-20">
      {ro && (
        <p role="note" className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[13px] text-[var(--muted)]">
          <Lock size={14} className="shrink-0" aria-hidden />You can view these settings. {MANAGE_HINT}
        </p>
      )}
      {server && (server.general.length > 0 || rejected.length > 0) && (
        <ErrorBanner>
          <div className="font-medium">The server did not accept these settings.</div>
          <ul className="mt-1 list-disc pl-4">
            {server.general.map((m) => <li key={m}>{m}</li>)}
            {rejected.map(([k, m]) => <li key={k}><span className="mono text-[12px]">{k}</span>: {m}</li>)}
          </ul>
        </ErrorBanner>
      )}
      <CaptureSection {...props} />
      <ActivitySection {...props} />
      <UxTrailSection users={data.ux_trail.users} ro={ro} canOpen={access.users} onChanged={settings.refresh} />
      <PrivacySection {...props} />
      <RetentionSection {...props} dirty={dirty} onPurged={settings.refresh} />
      <ForwarderSection {...props} saved={data.forwarder} dirty={dirty} />
      <AlertsSection {...props} />
      <DataSection stats={data.stats} />

      {!ro && (
        <div role="region" aria-label="Save settings" className="sticky bottom-0 z-10 -mx-4 flex flex-wrap items-center gap-3 border-t border-[var(--line)] bg-[var(--bg)] px-4 py-3">
          <span role="status" className="mr-auto text-[13px] text-[var(--muted)]">
            {dirty ? (invalid ? "Fix the highlighted fields to save." : "You have unsaved changes.") : "All changes saved."}
          </span>
          <Button icon={<RotateCcw />} disabled={!dirty || busy} onClick={discard}>Discard</Button>
          <GatedButton allowed={!ro} hint={MANAGE_HINT}>
            <Button variant="primary" icon={<Save />} loading={busy} disabled={!dirty || invalid} onClick={() => void save()}>Save settings</Button>
          </GatedButton>
        </div>
      )}
    </div>
  );
}

