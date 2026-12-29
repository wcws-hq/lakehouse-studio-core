// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId } from "react";
import { Check } from "../ui";
import { EffectivePreview } from "./EffectivePreview";
import { ScopePicker } from "./ScopePicker";
import {
  ALL_PRESET, applyPreset, dropImplied, grantRules, settleChoice,
  type ScopeCatalog, type ScopeChoice, type ScopeDef, type TokenPolicy,
} from "./scopes";

type Props = {
  catalog: ScopeCatalog;
  policy: TokenPolicy;
  byId: Map<string, ScopeDef>;
  choice: ScopeChoice;
  onChange: (choice: ScopeChoice) => void;
  principalId: string | null;
  ownerName: string;
};

/** Preset cards, the administrator tick, the permission checklist and the live summary: everything that decides what a token may do. */
export function ScopeChooser({ catalog, policy, byId, choice, onChange, principalId, ownerName }: Props) {
  const uid = useId();
  const rules = grantRules(catalog, policy, byId, choice.includeAdmin);
  const all = choice.presetId === ALL_PRESET;
  const current = catalog.presets.find((p) => p.id === choice.presetId);
  const leftOut = current && !current.all_permissions ? current.scopes.filter((id) => byId.has(id) && !rules.allowed(id)) : [];

  function setAdmin(on: boolean) {
    if (on) return onChange({ ...choice, includeAdmin: true });
    const next = grantRules(catalog, policy, byId, false);
    const keep = choice.selected.filter((id) => byId.get(id)?.level !== "admin");
    onChange(settleChoice({ ...choice, includeAdmin: false, selected: dropImplied(keep, byId) }, catalog, next, byId));
  }

  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="mb-1 text-[13px] font-semibold">Permissions</legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {catalog.presets.map((p) => {
            const blocked = p.all_permissions && !rules.adminOk ? (rules.adminReason ?? "Tick Include administrator access to use this.") : null;
            return (
              <label key={p.id} className={`flex cursor-pointer items-start gap-2 rounded-[4px] border p-2 text-[13px] has-[:checked]:border-[var(--accent)] has-[:checked]:bg-[var(--nav-active)] has-[:focus-visible]:shadow-[0_0_0_1px_var(--accent)] has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60 ${p.all_permissions ? "border-[var(--err)]" : "border-[var(--border)]"}`}>
                <input type="radio" name={`${uid}-preset`} className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]" checked={choice.presetId === p.id} disabled={blocked !== null}
                  onChange={() => onChange(applyPreset(choice, p, rules, byId))} />
                <span className="min-w-0">
                  <span className="block font-medium">{p.label}</span>
                  <span className="block text-xs text-[var(--muted)]">{p.description}</span>
                  {blocked && <span className="block text-xs">{blocked}</span>}
                </span>
              </label>
            );
          })}
        </div>
        {leftOut.length > 0 && (
          <p className="mt-2 text-xs text-[var(--warn)]">Left out of this preset because your account cannot grant them: {leftOut.map((id) => byId.get(id)?.label ?? id).join(", ")}.</p>
        )}
      </fieldset>

      <div>
        <Check checked={choice.includeAdmin} disabled={rules.adminReason !== null} onChange={setAdmin}>
          <span className="font-semibold">Include administrator access</span>
        </Check>
        <p className="ml-6 text-xs text-[var(--muted)]">{rules.adminReason ?? "Lets this token use administrator permissions, such as managing users, settings and tokens. Leave it off unless the token needs them."}</p>
      </div>

      {all ? (
        <div role="alert" className="rounded-[4px] border border-[var(--err)] px-3 py-2 text-[13px] text-[var(--err)]">
          {current?.warning ?? "This token can do everything your account can do, including administrator actions. If it leaks, the whole account is exposed."}
        </div>
      ) : (
        <ScopePicker catalog={catalog} byId={byId} selected={choice.selected} blockedReason={rules.reason}
          onChange={(selected) => onChange(settleChoice({ ...choice, selected }, catalog, rules, byId))} />
      )}

      <EffectivePreview catalog={catalog} byId={byId} selected={choice.selected} allPermissions={all} allowAdmin={choice.includeAdmin}
        principalId={principalId} ownerName={ownerName} />
    </div>
  );
}
