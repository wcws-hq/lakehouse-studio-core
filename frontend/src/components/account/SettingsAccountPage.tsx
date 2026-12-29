// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Inbox, KeyRound, LogIn, Mail, Network, Palette, Settings, ShieldCheck, Timer, UserCog, UserRoundCheck } from "lucide-react";
import { api } from "@/app/lib";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, Toggle, useFetch } from "@/components/admin/ui";
import { useAuth } from "@/components/auth/session";
import { toast } from "@/components/shell";
import { BrandingCard } from "./SettingsBrandingCard";
import { MailServerCard } from "./SettingsMailCard";
import { PasswordPolicyCard } from "./SettingsPolicyCard";
import { SignInMethodsCard } from "./SettingsSignInCard";
import SettingsAdmins from "./SettingsAdmins";
import { AccessRequestsCard } from "./SettingsAccessRequestsCard";
import SettingsIpAccessLists from "./SettingsIpAccessLists";
import SettingsSsoCard from "./SettingsSsoCard";
import type { AccountSettings, AccountSettingsView } from "./SettingsTypes";

const brandKey = (s: AccountSettings) => [s.account_name, s.brand_product_name, s.brand_accent, s.brand_welcome, s.brand_support_contact, s.brand_terms_url, s.brand_privacy_url];
const policyKey = (s: AccountSettings) => [s.password_min_length, s.password_require_complexity, s.password_history, s.password_breach_check];
const signInKey = (s: AccountSettings) => [s.password_login, s.passkey_login, s.trusted_device_days, s.invite_expiry_days];
const accessKey = (s: AccountSettings) => [s.access_requests_enabled, s.access_requests_default_role, s.access_requests_allowed_domains, s.access_requests_daily_cap, s.access_requests_retention_days];

/** Account name, session length, second factor requirement, IP access lists, single sign-on summary and account admins. */
export default function SettingsAccountPage() {
  const view = useFetch<AccountSettingsView>("/api/account/settings");
  const { status, refresh } = useAuth();
  const [confirmMfa, setConfirmMfa] = useState(false);
  const d = view.data;

  async function save(patch: Partial<AccountSettings>, message: string) {
    await api<AccountSettingsView>("/api/account/settings", { method: "PUT", body: JSON.stringify(patch) });
    toast.success(message);
    view.reload();
  }

  /** Like `save`, but the server's refusal (422) is thrown to the card instead of shown as a toast, so it appears next to the Save button. */
  async function saveInline(patch: Partial<AccountSettings>, message: string) {
    await api<AccountSettingsView>("/api/account/settings", { method: "PUT", quiet: true, body: JSON.stringify(patch) });
    toast.success(message);
    view.reload();
  }

  async function setMfaRequired(on: boolean) {
    await save({ mfa_required: on }, on ? "A second factor is now required" : "A second factor is no longer required");
    await refresh(); // you may be asked to set one up straight away
  }

  return (
    <Page narrow title="Settings" icon={<Settings />} iconHue="cyan" description="Policies that apply to every workspace of the account.">
      {view.error && <ErrorBanner onRetry={view.reload}>{view.error}</ErrorBanner>}
      {!d && !view.error && <SectionSkeleton rows={4} />}
      {d && (
        <>
          <Section title="Branding" icon={<Palette />} hue="violet" description="How the sign-in pages and emails look to your people." bare>
            <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] px-4">
              <BrandingCard key={JSON.stringify(brandKey(d.settings))} settings={d.settings} logo={d.logo} save={saveInline} onLogoChanged={view.reload} />
            </div>
          </Section>

          <Section title="Sessions" icon={<Timer />} hue="violet">
            <SettingRow title="Idle session length" description="A session ends after this many hours without activity. Applies to sessions that are already open.">
              <EditableValue label="idle session hours" type="number" value={String(d.settings.session_idle_hours)} empty="12" onSave={(v) => save({ session_idle_hours: v.trim() === "" ? undefined : Number(v) }, "Idle session length saved")} />
              <span className="text-[var(--muted)]">hours</span>
            </SettingRow>
            <SettingRow title="Maximum session length" description="A session ends this many days after sign-in, however active it is.">
              <EditableValue label="maximum session days" type="number" value={String(d.settings.session_absolute_days)} empty="7" onSave={(v) => save({ session_absolute_days: v.trim() === "" ? undefined : Number(v) }, "Maximum session length saved")} />
              <span className="text-[var(--muted)]">days</span>
            </SettingRow>
          </Section>

          <Section title="Security" icon={<ShieldCheck />} hue="rose">
            <SettingRow title="Require a second factor"
              description="Everyone who signs in with a password must have an authenticator app or a passkey. People without one are asked to set it up before they can open a workspace. API tokens and single sign-on users are not affected.">
              <Toggle label="Require a second factor" checked={d.settings.mfa_required}
                onChange={(on) => { if (on && status.user && !status.user.mfa_enabled) setConfirmMfa(true); else setMfaRequired(on).catch((e) => toast.error(e)); }} />
            </SettingRow>
          </Section>

          <Section title="Password policy" icon={<KeyRound />} hue="amber" description="Rules for every new password, set by a person or an admin.">
            <PasswordPolicyCard key={JSON.stringify(policyKey(d.settings))} settings={d.settings} save={saveInline} />
          </Section>

          <Section title="Sign-in methods" icon={<UserRoundCheck />} hue="blue" description="The ways people can sign in, trusted devices and invitation lifetime.">
            <SignInMethodsCard key={JSON.stringify(signInKey(d.settings))} settings={d.settings} save={saveInline} ssoEnabled={d.sso.oidc.enabled || d.sso.saml.some((c) => c.enabled)} />
          </Section>

          <div id="email" className="scroll-mt-6">
            <Section title="Email" icon={<Mail />} hue="cyan" description="The mail server for invitations, password reset links and sign-in notices.">
              <MailServerCard />
            </Section>
          </div>

          <div id="access-requests" className="scroll-mt-6">
            <Section title="Access requests" icon={<Inbox />} hue="violet" description="Let people ask for access from the public Forewarden page. You review each request under Access requests in the account console.">
              <AccessRequestsCard key={JSON.stringify(accessKey(d.settings))} settings={d.settings} save={saveInline} />
            </Section>
          </div>

          <div id="ip-access-lists" className="scroll-mt-6">
            <Section title="IP access lists" icon={<Network />} hue="emerald" description="Allow lists and block lists for the addresses that can reach the account.">
              <SettingsIpAccessLists />
            </Section>
          </div>

          <Section title="Single sign-on" icon={<LogIn />} hue="cyan">
            <SettingsSsoCard sso={d.sso} />
          </Section>

          <Section title="Account admins" icon={<UserCog />} hue="amber" bare>
            <SettingsAdmins admins={d.admins} onChanged={view.reload} />
          </Section>

          {confirmMfa && (
            <ConfirmDialog title="Require a second factor" confirmLabel="Require it" onClose={() => setConfirmMfa(false)}
              body={<>You have no second factor yet. Once this is on you will be asked to set one up before you can continue. Set it up with an authenticator app or a passkey, then continue.</>}
              onConfirm={() => setMfaRequired(true)} />
          )}
        </>
      )}
    </Page>
  );
}
