// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { SettingRow } from "@/components/admin/SettingsShell";
import { Toggle } from "@/components/admin/ui";
import { Button, Input, Select, copyText } from "@/components/shell";
import { PUBLIC_FORM_PATH } from "./AccessRequestsApi";
import { useAccountRoles } from "./AccountRbac";
import { FormRow, NumberInput, SaveBar, useCardDraft, type SavePatch } from "./SettingsCardForm";
import type { AccountSettings } from "./SettingsTypes";

const KEYS = ["access_requests_enabled", "access_requests_default_role", "access_requests_allowed_domains", "access_requests_daily_cap", "access_requests_retention_days"] as const;
const MAX_DOMAINS = 50;
const DOMAIN = /^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;

/** Domain as typed (an address or a domain, any case) to the lowercase domain it means. */
const normalizeDomain = (raw: string) => raw.trim().toLowerCase().replace(/^@/, "");

function DomainsEditor({ domains, onChange }: { domains: string[]; onChange: (d: string[]) => void }) {
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  function add() {
    const parts = text.split(/[\s,;]+/).map(normalizeDomain).filter(Boolean);
    if (parts.length === 0) return;
    const bad = parts.find((p) => !DOMAIN.test(p));
    if (bad) { setProblem(`${bad} is not a valid domain. Use a name like acme.com.`); return; }
    const next = [...domains];
    for (const p of parts) if (!next.includes(p)) next.push(p);
    if (next.length > MAX_DOMAINS) { setProblem(`At most ${MAX_DOMAINS} domains.`); return; }
    onChange(next);
    setText("");
    setProblem(null);
  }

  return (
    <div className="flex flex-col gap-2">
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
        <Input value={text} onChange={(e) => { setText(e.target.value); setProblem(null); }} aria-label="Add allowed email domain" placeholder="acme.com" invalid={!!problem}
          wrapperClassName="w-[260px] max-w-full" autoComplete="off" autoCapitalize="none" spellCheck={false} />
        <Button type="submit" disabled={!text.trim()}>Add</Button>
      </form>
      {problem && <div role="alert" className="text-[12px] text-[var(--err)]">{problem}</div>}
      {domains.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Allowed email domains">
          {domains.map((d) => (
            <li key={d} className="inline-flex h-6 items-center gap-1 rounded-md bg-[var(--tag-bg)] pl-2 pr-1 text-[12px] shadow-[inset_0_0_0_1px_var(--line)]">
              <span className="mono">{d}</span>
              <button type="button" aria-label={`Remove ${d}`} onClick={() => onChange(domains.filter((x) => x !== d))} className="flex size-4 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={12} /></button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Whether the public request form is open, who may use it and how long requests are kept. Collecting requests never opens self-signup. */
export function AccessRequestsCard({ settings, save }: { settings: AccountSettings; save: SavePatch }) {
  const f = useCardDraft<(typeof KEYS)[number]>(settings, [...KEYS], save, "Access request settings saved");
  const roles = useAccountRoles();
  const d = f.draft;
  const options = (roles.data ?? [])
    .filter((r) => !r.permissions.includes("admin.manage") || r.id === settings.access_requests_default_role)
    .map((r) => ({ value: r.id, label: r.name, description: r.description || undefined }));
  const capBad = !(d.access_requests_daily_cap >= 1 && d.access_requests_daily_cap <= 10000);
  const retBad = !(d.access_requests_retention_days >= 7 && d.access_requests_retention_days <= 3650);
  const invalid = capBad || retBad || !d.access_requests_default_role;
  const formUrl = () => `${window.location.origin}${PUBLIC_FORM_PATH}`;

  return (
    <>
      <SettingRow title="Accept access requests"
        description="Opens the request form on the public Forewarden page. This only collects requests. It does not open self-signup: nobody gets an account until you approve their request and they accept the invitation.">
        <Toggle label="Accept access requests" checked={d.access_requests_enabled} onChange={(v) => f.set("access_requests_enabled", v)} />
      </SettingRow>
      <FormRow label="Public form link" hint="Share this link. It shows the form when requests are on and a short notice when they are off.">
        <span className="inline-flex max-w-full items-center gap-2">
          <Input readOnly value={PUBLIC_FORM_PATH} aria-label="Public form link" className="mono" wrapperClassName="w-[280px] max-w-full" onFocus={(e) => e.currentTarget.select()} />
          <Button icon={<Copy />} onClick={() => void copyText(formUrl(), "Form link")}>Copy</Button>
        </span>
      </FormRow>
      <FormRow label="Default role" hint={<>The role an approved person gets in the invitation. Administrative roles are not offered. Change it later on the <Link href="/account/users" className="text-[var(--link)] hover:underline">user page</Link>.</>}>
        <Select value={d.access_requests_default_role} onChange={(v) => f.set("access_requests_default_role", v)} options={options} aria-label="Default role" className="w-[260px]"
          placeholder={roles.data ? "Choose a role" : "Loading roles"} disabled={!roles.data} invalid={!d.access_requests_default_role} />
      </FormRow>
      <FormRow label="Allowed email domains" hint="Only people with an address on one of these domains can request access. Leave it empty to allow any domain that is not blocked. Lowercase, for example acme.com.">
        <DomainsEditor domains={d.access_requests_allowed_domains} onChange={(list) => f.set("access_requests_allowed_domains", list)} />
      </FormRow>
      <FormRow label="Daily limit" htmlFor="ar-cap" hint={capBad ? <span className="text-[var(--err)]">Enter a number from 1 to 10000.</span> : "New requests accepted per day (UTC). Past it the form asks people to try again later."}>
        <NumberInput id="ar-cap" min={1} max={10000} value={d.access_requests_daily_cap} onChange={(n) => f.set("access_requests_daily_cap", n)} suffix="requests" />
      </FormRow>
      <FormRow label="Keep requests for" htmlFor="ar-ret" hint={retBad ? <span className="text-[var(--err)]">Enter a number from 7 to 3650.</span> : "Decided requests are deleted this long after the decision, and pending ones this long after they came in."}>
        <NumberInput id="ar-ret" min={7} max={3650} value={d.access_requests_retention_days} onChange={(n) => f.set("access_requests_retention_days", n)} suffix="days" />
      </FormRow>
      <SaveBar dirty={f.dirty} canSave={!invalid} busy={f.busy} error={f.error} onSave={() => void f.submit()} onReset={f.reset} />
    </>
  );
}
