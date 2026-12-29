// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Rocket, RotateCcw, Users } from "lucide-react";
import { api } from "@/app/lib";
import { Page, Section, SettingRow, SectionSkeleton, LinkBtn } from "@/components/admin/SettingsShell";
import { ErrorBanner, Toggle } from "@/components/admin/ui";
import { UserPicker, type PickedUser } from "@/components/ops/diagnostics/UserPicker";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { toast } from "@/components/shell/toast";
import { useOnboarding } from "./OnboardingProvider";

/** Admin settings of the setup companion: whether invited people get the tour, and starting someone's tour again. */
export default function CompanionSettings() {
  const { state, error, reload, sendTour } = useOnboarding();
  const [saving, setSaving] = useState(false);
  const [picked, setPicked] = useState<PickedUser | null>(null);
  const [resetting, setResetting] = useState(false);

  if (!state) {
    return (
      <Page narrow title="Setup companion" icon={<Rocket />} iconHue="violet" description="The guided setup and product tour.">
        {error ? <ErrorBanner onRetry={() => { void reload(); }}>{error}</ErrorBanner> : <SectionSkeleton rows={3} />}
      </Page>
    );
  }
  if (!state.can_manage) {
    return (
      <Page narrow title="Setup companion" icon={<Rocket />} iconHue="violet" description="The guided setup and product tour.">
        <EmptyState art="list" title="Only an owner or admin can change this" description="You can still open the setup guide from here."
          action={<Button href="/get-started" variant="primary">Open the setup guide</Button>} />
      </Page>
    );
  }
  const enabled = state.settings?.invited_tour_enabled ?? true;

  const setEnabled = async (on: boolean) => {
    if (saving) return;
    setSaving(true);
    try {
      await api("/api/onboarding/settings", { method: "PUT", body: JSON.stringify({ invited_tour_enabled: on }) });
      await reload();
      toast.success(on ? "Invited people will see the tour on their first sign-in." : "Invited people will not see the tour.");
    } catch { /* api() has shown the reason */ } finally { setSaving(false); }
  };

  const reset = async () => {
    if (!picked || resetting) return;
    setResetting(true);
    try {
      await sendTour({ reset_user: picked.id });
      toast.success(`${picked.name || picked.username} will see the tour again on their next sign-in.`);
      setPicked(null);
    } catch { /* api() has shown the reason */ } finally { setResetting(false); }
  };

  return (
    <Page narrow title="Setup companion" icon={<Rocket />} iconHue="violet" description="The guided setup for owners and admins, and the short product tour for everyone else.">
      <Section title="Tour" icon={<Users />} hue="violet">
        <SettingRow title="Show the product tour to invited people" description="A short tour of what their role can do, shown once on a first sign-in. It covers everyone who does not manage the setup, however their account was made. They can skip it and start it again from the account menu.">
          <Toggle checked={enabled} disabled={saving} onChange={(on) => { void setEnabled(on); }} label="Show the product tour to invited people" />
        </SettingRow>
        <SettingRow title="Start the tour again for a person" description="Search for a person. Their welcome or product tour runs again on their next sign-in.">
          <div className="flex w-full flex-wrap items-center gap-2">
            {picked ? (
              <>
                <span className="min-w-0 flex-1 truncate font-medium">{picked.name || picked.username}</span>
                <Button icon={<RotateCcw />} variant="primary" loading={resetting} onClick={reset}>Reset tour</Button>
                <Button onClick={() => setPicked(null)} disabled={resetting}>Cancel</Button>
              </>
            ) : <UserPicker label="Find a person" onPick={setPicked} className="w-[300px] max-w-full" />}
          </div>
        </SettingRow>
      </Section>
      <Section title="Setup guide" icon={<Rocket />} hue="blue">
        <SettingRow title="Open the setup guide" description="Every phase from workspace basics to go-live, with a live check on each step.">
          <LinkBtn href="/get-started">Open</LinkBtn>
        </SettingRow>
      </Section>
    </Page>
  );
}
