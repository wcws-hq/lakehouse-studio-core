// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { SettingRow } from "@/components/admin/SettingsShell";
import { Toggle } from "@/components/admin/ui";
import { FormRow, NumberInput, SaveBar, useCardDraft, type SavePatch } from "./SettingsCardForm";
import type { AccountSettings } from "./SettingsTypes";

const KEYS = ["password_login", "passkey_login", "trusted_device_days", "invite_expiry_days"] as const;

/** Which ways of signing in are offered, how long a trusted device skips the second factor and how long invitations live. */
export function SignInMethodsCard({ settings, save, ssoEnabled }: { settings: AccountSettings; save: SavePatch; ssoEnabled: boolean }) {
  const f = useCardDraft<(typeof KEYS)[number]>(settings, [...KEYS], save, "Sign-in methods saved");
  const d = f.draft;
  return (
    <>
      <SettingRow title="Password sign-in"
        description={ssoEnabled ? "Let people sign in with an email address and password. Turn it off to require single sign-on. The account owner can always use a password as a break-glass." : "Password sign-in cannot be turned off until a single sign-on provider is enabled. The account owner can always use a password as a break-glass."}>
        <Toggle label="Password sign-in" checked={d.password_login} disabled={!ssoEnabled && d.password_login} onChange={(v) => f.set("password_login", v)} />
      </SettingRow>
      <SettingRow title="Passkey sign-in" description="Show the Use a passkey button on the sign-in page. Passkeys that people registered as a second factor keep working either way.">
        <Toggle label="Passkey sign-in" checked={d.passkey_login} onChange={(v) => f.set("passkey_login", v)} />
      </SettingRow>
      <FormRow label="Trusted devices" htmlFor="si-trust" hint="After a second factor, a device can skip it for this many days when the person ticks Trust this device. 0 turns it off. At most 90.">
        <NumberInput id="si-trust" min={0} max={90} value={d.trusted_device_days} onChange={(n) => f.set("trusted_device_days", n)} suffix="days" />
      </FormRow>
      <FormRow label="Invitation expiry" htmlFor="si-invite" hint="How long an invitation link works unless the sender chooses another time. Between 1 and 30 days.">
        <NumberInput id="si-invite" min={1} max={30} value={d.invite_expiry_days} onChange={(n) => f.set("invite_expiry_days", n)} suffix="days" />
      </FormRow>
      <SaveBar dirty={f.dirty} busy={f.busy} error={f.error} onSave={() => void f.submit()} onReset={f.reset} />
    </>
  );
}
