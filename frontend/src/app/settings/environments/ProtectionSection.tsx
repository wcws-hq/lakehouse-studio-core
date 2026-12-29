// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Lock, ShieldAlert, ShieldCheck, Snowflake, UserCog } from "lucide-react";
import { Toggle } from "@/components/admin/ui";
import { Field, IconTile, TextArea, type Hue } from "@/components/shell";
import type { Env } from "@/components/env/types";
import { Panel } from "./Panel";
import { lines, patchEnv, type EnvPatch } from "./patchEnv";
import { SaveBar } from "./SaveBar";
import { useSave } from "./useSave";

type Draft = { protected: boolean; read_only: boolean; require_confirm: boolean; deploy_freeze: boolean; settings_editors: string; readonly_allow: string };

type BoolKey = "protected" | "read_only" | "require_confirm" | "deploy_freeze";
const RULES: { key: BoolKey; title: string; description: string; icon: ReactNode; hue: Hue }[] = [
  { key: "protected", title: "Protected environment", description: "Shows a prominent banner and marks the environment as production-like.", icon: <ShieldAlert />, hue: "rose" },
  { key: "read_only", title: "Read-only", description: "Blocks every change except the paths listed in the allow-list below.", icon: <Lock />, hue: "amber" },
  { key: "require_confirm", title: "Require confirmation", description: "Changes ask the user to type the environment name first.", icon: <ShieldCheck />, hue: "violet" },
  { key: "deploy_freeze", title: "Deploy freeze", description: "Blocks deployments and promotions into this environment.", icon: <Snowflake />, hue: "cyan" },
];

function toDraft(e: Env): Draft {
  return { protected: e.protected, read_only: e.read_only, require_confirm: e.require_confirm, deploy_freeze: e.deploy_freeze, settings_editors: e.settings_editors.join("\n"), readonly_allow: e.readonly_allow.join("\n") };
}

function toPatch(d: Draft): EnvPatch {
  return { protected: d.protected, read_only: d.read_only, require_confirm: d.require_confirm, deploy_freeze: d.deploy_freeze, settings_editors: lines(d.settings_editors), readonly_allow: lines(d.readonly_allow) };
}

export function ProtectionSection({ env, onSaved }: { env: Env; onSaved: () => Promise<void> }) {
  const [draft, setDraft] = useState<Draft>(() => toDraft(env));
  const save = useSave();
  const base = toDraft(env);
  const dirty = JSON.stringify(draft) !== JSON.stringify(base);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setDraft((d) => ({ ...d, [k]: v }));

  return (
    <div className="max-w-[760px] space-y-4">
      <Panel title="Safeguards" description="Guard rails for environments people rely on, such as production." icon={<ShieldCheck />} hue="rose" bodyClassName="py-1!">
        <div className="divide-y divide-[var(--divider)]">
          {RULES.map((r) => (
            <div key={r.key} className="flex items-center gap-4 py-3.5">
              <IconTile icon={r.icon} hue={r.hue} size="md" />
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-semibold leading-5">{r.title}</div>
                <div className="text-[13px] leading-5 text-[var(--muted)]">{r.description}</div>
              </div>
              <Toggle label={r.title} checked={draft[r.key]} onChange={(v) => set(r.key, v)} />
            </div>
          ))}
        </div>
      </Panel>
      <Panel title="Who can change settings" description="Limits these protection settings to named people." icon={<UserCog />} hue="violet">
        <div className="flex flex-col gap-4">
          <Field label="Who can change these settings" hint="Usernames or group names, one per line. Leave empty to let any admin of the environment change them.">
            <TextArea aria-label="Who can change these settings" rows={3} value={draft.settings_editors} onChange={(e) => set("settings_editors", e.target.value)} />
          </Field>
          <Field label="Read-only allow-list" hint="API path prefixes, one per line, whose changes stay allowed while the environment is read-only.">
            <TextArea aria-label="Read-only allow-list" rows={3} className="mono" value={draft.readonly_allow} onChange={(e) => set("readonly_allow", e.target.value)} />
          </Field>
        </div>
      </Panel>
      <SaveBar dirty={dirty} busy={save.busy} onReset={() => setDraft(base)}
        onSave={() => void save.run(async () => { await patchEnv(env.slug, toPatch(draft)); await onSaved(); }, "Protection settings saved")} />
    </div>
  );
}
