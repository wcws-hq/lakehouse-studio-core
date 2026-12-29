// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { SettingRow } from "@/components/admin/SettingsShell";
import { Toggle } from "@/components/admin/ui";
import { FormRow, NumberInput, SaveBar, useCardDraft, type SavePatch } from "./SettingsCardForm";
import type { AccountSettings } from "./SettingsTypes";

const KEYS = ["password_min_length", "password_require_complexity", "password_history", "password_breach_check"] as const;

/** Rules every new password must meet. Existing passwords are checked the next time they change. */
export function PasswordPolicyCard({ settings, save }: { settings: AccountSettings; save: SavePatch }) {
  const f = useCardDraft<(typeof KEYS)[number]>(settings, [...KEYS], save, "Password policy saved");
  const d = f.draft;
  return (
    <>
      <FormRow label="Minimum length" htmlFor="pw-min" hint="Between 8 and 64 characters.">
        <NumberInput id="pw-min" min={8} max={64} value={d.password_min_length} onChange={(n) => f.set("password_min_length", n)} suffix="characters" />
      </FormRow>
      <SettingRow title="Require a mix of characters" description="At least one letter and one digit or symbol. Length matters more than symbols, so a long passphrase is a better choice.">
        <Toggle label="Require a mix of characters" checked={d.password_require_complexity} onChange={(v) => f.set("password_require_complexity", v)} />
      </SettingRow>
      <FormRow label="Password history" htmlFor="pw-hist" hint="Refuse a password the person used recently. 0 turns the check off, the most is 24.">
        <NumberInput id="pw-hist" min={0} max={24} value={d.password_history} onChange={(n) => f.set("password_history", n)} suffix="previous passwords" />
      </FormRow>
      <SettingRow title="Check against known breaches"
        description="Refuses passwords that appear in public breach lists. Only the first 5 characters of a hash of the password are sent to an external service, never the password. The server needs outbound internet access for the check to work, and your passwords are not sent anywhere when this is off.">
        <Toggle label="Check against known breaches" checked={d.password_breach_check} onChange={(v) => f.set("password_breach_check", v)} />
      </SettingRow>
      <SaveBar dirty={f.dirty} busy={f.busy} error={f.error} onSave={() => void f.submit()} onReset={f.reset} />
    </>
  );
}
