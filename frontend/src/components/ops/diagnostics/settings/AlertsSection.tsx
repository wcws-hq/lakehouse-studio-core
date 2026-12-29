// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BellRing } from "lucide-react";
import { Button, toast } from "@/components/shell";
import { MANAGE_HINT, dx, useBusy } from "../api";
import { GatedButton, Section } from "../ui";
import { UserPicker } from "../UserPicker";
import { ChipEditor, NumberField, Row, Sub, Switch, type SectionProps } from "./fields";

const USERNAME = /^[A-Za-z0-9._@+-]{1,128}$/;

/** Who is told, and when. Everyone holding diagnostics.manage is always told; recipients are extra people. */
export function AlertsSection({ d, set, errors, ro }: SectionProps) {
  const a = d.alerts;
  const { busy, run } = useBusy();
  const addRecipient = (username: string) => { if (!a.recipients.includes(username)) set((x) => { x.alerts.recipients.push(username); }); };
  const sendTest = () => run(async () => {
    await dx.testAlert();
    toast.success("Test alert sent to you. Check your notifications.");
  });
  return (
    <Section title="Alerts" note="Notifications for what needs attention. They arrive through the usual notification channels.">
      <Switch label="New issue" hint="A first occurrence of an error nobody has seen." checked={a.new_issue} onChange={(v) => set((x) => { x.alerts.new_issue = v; })} disabled={ro} error={errors["alerts.new_issue"]} />
      <Switch label="Regression" hint="A resolved issue happens again." checked={a.regression} onChange={(v) => set((x) => { x.alerts.regression = v; })} disabled={ro} error={errors["alerts.regression"]} />
      <Switch label="Sidecar crash" hint="A managed service such as MLflow stopped unexpectedly." checked={a.sidecar_crash} onChange={(v) => set((x) => { x.alerts.sidecar_crash = v; })} disabled={ro} error={errors["alerts.sidecar_crash"]} />

      <Sub>Error spike</Sub>
      <Switch label="Alert on error spikes" checked={a.error_spike.enabled} onChange={(v) => set((x) => { x.alerts.error_spike.enabled = v; })} disabled={ro} error={errors["alerts.error_spike.enabled"]} />
      <NumberField path="alerts.error_spike.per_minute" label="Errors per minute" value={a.error_spike.per_minute} onChange={(v) => set((x) => { x.alerts.error_spike.per_minute = v; })} disabled={ro || !a.error_spike.enabled} error={errors["alerts.error_spike.per_minute"]} />
      <NumberField path="alerts.error_spike.window_minutes" label="Averaged over" value={a.error_spike.window_minutes} onChange={(v) => set((x) => { x.alerts.error_spike.window_minutes = v; })} disabled={ro || !a.error_spike.enabled} error={errors["alerts.error_spike.window_minutes"]} />

      <Sub>Background failures</Sub>
      <Switch label="Alert on repeated failures" hint="A job, ingestion or scheduler that keeps failing." checked={a.background_streak.enabled} onChange={(v) => set((x) => { x.alerts.background_streak.enabled = v; })} disabled={ro} error={errors["alerts.background_streak.enabled"]} />
      <NumberField path="alerts.background_streak.count" label="Failures in a row" value={a.background_streak.count} onChange={(v) => set((x) => { x.alerts.background_streak.count = v; })} disabled={ro || !a.background_streak.enabled} error={errors["alerts.background_streak.count"]} />

      <Sub>Delivery</Sub>
      <NumberField path="alerts.cooldown_minutes" label="Cooldown" hint="The same issue does not alert again within this time." value={a.cooldown_minutes} onChange={(v) => set((x) => { x.alerts.cooldown_minutes = v; })} disabled={ro} error={errors["alerts.cooldown_minutes"]} />
      <NumberField path="alerts.digest_minutes" label="Digest" hint="Bundle alerts into one message per period instead of one each. 0 sends them as they happen." value={a.digest_minutes} onChange={(v) => set((x) => { x.alerts.digest_minutes = v; })} disabled={ro} error={errors["alerts.digest_minutes"]} />
      <Row label="Extra recipients" hint="Usernames told in addition to everyone who holds diagnostics.manage." error={errors["alerts.recipients"]}>
        <ChipEditor label="recipients" items={a.recipients} disabled={ro} placeholder="Username" check={(v) => (USERNAME.test(v) ? null : "That is not a valid username.")}
          onChange={(next) => set((x) => { x.alerts.recipients = next; })}
          extra={<UserPicker label="Find a recipient" placeholder="Search people" disabled={ro} className="w-44" onPick={(u) => addRecipient(u.username)} />} />
      </Row>
      <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-[var(--divider)] pt-4">
        <GatedButton allowed={!ro} hint={MANAGE_HINT}>
          <Button icon={<BellRing />} loading={busy} disabled={ro} onClick={() => void sendTest()}>Send test alert</Button>
        </GatedButton>
        <span className="text-[12px] text-[var(--muted)]">Sent to you only.</span>
      </div>
    </Section>
  );
}
