// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useState } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { EditableValue, Section, SettingRow } from "../SettingsShell";
import { ErrorBanner, Toggle, useFetch } from "../ui";
import { POLICY_PATH, type TokenPolicy } from "./scopes";

const MAX_DAYS = 3650;

type Flag = "enabled" | "allow_no_expiry" | "allow_admin_scopes" | "disable_legacy";

const FLAGS: { key: Flag; title: string; description: string; on: string; off: string }[] = [
  {
    key: "enabled", title: "Access tokens",
    description: "Lets people generate and use access tokens. When off, nobody can generate a token and every existing token is rejected.",
    on: "Access tokens enabled", off: "Access tokens disabled",
  },
  {
    key: "allow_no_expiry", title: "Allow tokens without an expiry",
    description: "A token without an expiry stays valid until someone revokes it, so a leaked one keeps working. When off, every token needs a lifetime.",
    on: "Tokens without an expiry allowed", off: "Tokens without an expiry not allowed",
  },
  {
    key: "allow_admin_scopes", title: "Allow administrator access on tokens",
    description: "Lets administrators put administrator permissions, or all permissions, on a token. A leaked administrator token can change users, settings and other tokens.",
    on: "Administrator access on tokens allowed", off: "Administrator access on tokens not allowed",
  },
  {
    key: "disable_legacy", title: "Turn off legacy tokens",
    description: "Tokens made before scopes existed can do everything their owner can. Turning this on rejects them until they are rotated to scoped tokens.",
    on: "Legacy tokens turned off", off: "Legacy tokens allowed again",
  },
];

/** Account rules for access tokens: who may have them, how long they live and which kinds are allowed. Account admins edit, everyone else reads. */
export function TokenPolicySection() {
  const policy = useFetch<TokenPolicy>(POLICY_PATH);
  const me = useFetch<{ is_account_admin?: boolean }>("/api/auth/me");
  const [saved, setSaved] = useState<TokenPolicy | null>(null);
  const current = saved ?? policy.data;
  const canEdit = me.data?.is_account_admin === true; // one policy for every workspace: the server accepts account admins only

  async function save(change: Partial<TokenPolicy>, message: string) {
    setSaved(await api<TokenPolicy>(POLICY_PATH, { method: "PUT", body: JSON.stringify(change) }));
    toast.success(message);
  }

  async function saveLifetime(text: string) {
    const days = Number(text);
    if (text.trim() === "" || !Number.isInteger(days) || days < 1 || days > MAX_DAYS) throw new Error(`Enter a whole number of days from 1 to ${MAX_DAYS}.`);
    await save({ max_lifetime_days: days }, "Maximum token lifetime saved");
  }

  return (
    <Section title="Token policy">
      {policy.error && <ErrorBanner>{policy.error}</ErrorBanner>}
      {!canEdit && me.data && <p className="mt-2 text-[13px] text-[var(--muted)]">Only account admins can change the token policy.</p>}
      {current ? (
        <>
          {FLAGS.map((f) => (
            <Fragment key={f.key}>
              <FlagRow flag={f} policy={current} canEdit={canEdit} onSave={save} />
              {f.key === "enabled" && (
                <SettingRow title="Maximum token lifetime"
                  description={`The longest a token can live, in days. New tokens default to ${current.default_lifetime_days} days. Longer requests are refused.`}>
                  {canEdit
                    ? <EditableValue label="maximum token lifetime" type="number" value={String(current.max_lifetime_days)} empty="Not set" onSave={saveLifetime} />
                    : <span className="text-[13px]">{current.max_lifetime_days}</span>}
                  <span className="text-[var(--muted)]">days</span>
                </SettingRow>
              )}
            </Fragment>
          ))}
        </>
      ) : !policy.error && <div className="py-6 text-[13px] text-[var(--muted)]">Loading...</div>}
    </Section>
  );
}

function FlagRow({ flag, policy, canEdit, onSave }: { flag: (typeof FLAGS)[number]; policy: TokenPolicy; canEdit: boolean; onSave: (change: Partial<TokenPolicy>, message: string) => Promise<void> }) {
  return (
    <SettingRow title={flag.title} description={flag.description}>
      <Toggle label={flag.title} disabled={!canEdit} checked={policy[flag.key]}
        onChange={(v) => void onSave({ [flag.key]: v }, v ? flag.on : flag.off).catch(() => undefined)} />
    </SettingRow>
  );
}
