// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Download, EyeOff, Fingerprint, ScrollText } from "lucide-react";
import { API, api, responseError } from "@/app/lib";
import { Page, Section, SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { ErrorBanner, Toggle } from "@/components/admin/ui";
import { Button } from "@/components/shell/Button";
import { toast } from "@/components/shell/toast";
import { diag } from "@/lib/diagnostics";
import { LoggingNotice } from "./LoggingNotice";
import { useClientConfig } from "./useClientConfig";

/** Saves the person's own diagnostics data (one JSON object per line) through a browser download. */
async function downloadMyData(): Promise<void> {
  const res = await fetch(`${API}/api/diagnostics/me/export`, { credentials: "include" });
  if (!res.ok) throw await responseError(res);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `lakehouse-diagnostics-${new Date().toISOString().slice(0, 10)}.ndjson`;
  a.click();
  URL.revokeObjectURL(url);
  if (res.headers.get("x-export-truncated") === "1") toast.info("The export was cut at 50,000 rows. Ask an administrator for the rest.");
}

/** Settings > Privacy: what is logged, the full-trail notice, the opt-out switch where the workspace allows it, and the download of one's own data. */
export default function PrivacyPage() {
  const { status, config } = useClientConfig();
  const [optedOut, setOptedOut] = useState<boolean | null>(null); // what this page last saved; null follows the server's configuration
  const [saving, setSaving] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const shownOptOut = optedOut ?? config.opted_out;

  const changeOptOut = async (next: boolean) => {
    if (saving) return;
    setSaving(true);
    setOptedOut(next); // optimistic: the switch moves at once and goes back if the server refuses
    try {
      const saved = await api<{ opted_out: boolean }>("/api/diagnostics/me/preferences", { method: "PUT", body: JSON.stringify({ opt_out: next }) });
      setOptedOut(saved.opted_out);
      toast.success(saved.opted_out ? "Logging of your activity and errors is switched off." : "Logging of your activity and errors is switched on.");
      void diag.refreshConfig(); // the capture hooks follow the new choice
    } catch {
      setOptedOut(null); // api() has already told the person why: the switch returns to what the server holds
    } finally {
      setSaving(false);
    }
  };

  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    try {
      await downloadMyData();
    } catch (e) {
      toast.error(e);
    } finally {
      setDownloading(false);
    }
  };

  return (
    <Page narrow title="Privacy" icon={<Fingerprint />} iconHue="cyan" description="What Lakehouse Studio logs about your activity, and your choices">
      {status === "error" && <ErrorBanner onRetry={() => { void diag.refreshConfig(); }}>Could not load your logging settings. The notice below applies; the switches need the server.</ErrorBanner>}
      {status === "idle" || status === "loading" ? <SectionSkeleton rows={3} /> : (
        <>
          <Section title="Logging">
            <SettingRow title="Activity and error logging" icon={<ScrollText />} hue="blue"
              description={<LoggingNotice text={config.notice} />}
              hint={config.ux_trail ? <div className="mt-1 text-[13px] leading-5 text-[var(--text)]">The full activity trail is switched on for your account by an administrator.</div> : undefined} />
            {config.opt_out_allowed ? (
              <SettingRow title="Opt out of logging" icon={<EyeOff />} hue="violet" description="Stop recording your page views, errors and activity.">
                <Toggle label="Opt out of logging" checked={shownOptOut} disabled={saving || status === "error"} onChange={(v) => { void changeOptOut(v); }} />
              </SettingRow>
            ) : (
              <SettingRow title="Opt out of logging" icon={<EyeOff />} hue="violet" description="Your workspace administrator has not allowed opting out." />
            )}
          </Section>
          <Section title="Your data">
            <SettingRow title="Download my diagnostics data" icon={<Download />} hue="emerald" description="Everything diagnostics holds about you, as a file with one JSON record per line.">
              <Button icon={<Download />} loading={downloading} onClick={() => { void download(); }}>Download</Button>
            </SettingRow>
          </Section>
        </>
      )}
    </Page>
  );
}
