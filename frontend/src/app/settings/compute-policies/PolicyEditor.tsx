// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowLeft, Info, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Page } from "@/components/admin/SettingsShell";
import { Button, Field, Input, Spinner, Tabs, toast } from "@/components/shell";
import CedarEditor from "./CedarEditor";
import RuleBuilder, { buildCedar, fromForm, rulesProblem, toForm, type UiRule } from "./RuleForm";
import TestPanel from "./TestPanel";
import type { FormRule, Meta, Policy } from "./types";

type Mode = "form" | "text";

/** Create or edit a policy, either through the form builder or as Cedar text. */
export default function PolicyEditor({ meta, policy, onClose, onSaved }: { meta: Meta; policy: Policy | null; onClose: () => void; onSaved: () => void }) {
  const textOrigin = policy !== null && !policy.form;
  const [name, setName] = useState(policy?.name ?? "");
  const [description, setDescription] = useState(policy?.description ?? "");
  const [enabled, setEnabled] = useState(policy?.enabled ?? true);
  const [mode, setMode] = useState<Mode>(textOrigin ? "text" : "form");
  const [rules, setRules] = useState<UiRule[]>(() => (policy?.form ? policy.form.rules.map((r) => fromForm(r, meta)) : []));
  const [text, setText] = useState(policy?.cedar ?? "");
  /** The Cedar the text tab started from when it was opened out of the form; null when the form was never converted. */
  const [baseText, setBaseText] = useState<string | null>(null);
  const [switching, setSwitching] = useState(false);
  const [saving, setSaving] = useState(false);

  const textOnly = textOrigin || (baseText !== null && text !== baseText);
  const useForm = !textOnly && (mode === "form" || baseText !== null);

  async function changeMode(next: Mode) {
    if (next === mode) return;
    if (next === "form") { setMode("form"); return; }
    if (rules.length === 0) { setText(""); setBaseText(""); setMode("text"); return; }
    const problem = rulesProblem(rules);
    if (problem) { toast.error(`The form needs fixing before it can become Cedar. ${problem}`); return; }
    setSwitching(true);
    try {
      const { cedar } = await buildCedar(rules, meta);
      setText(cedar);
      setBaseText(cedar);
      setMode("text");
    } catch (e) {
      toast.error(e);
    } finally {
      setSwitching(false);
    }
  }

  async function currentCedar(): Promise<string> {
    if (mode === "text") return text;
    const problem = rulesProblem(rules);
    if (problem) throw new Error(problem);
    return (await buildCedar(rules, meta)).cedar;
  }

  async function save() {
    if (!name.trim()) { toast.error("Give the policy a name."); return; }
    let content: { rules: FormRule[] } | { cedar: string };
    if (useForm) {
      const problem = rulesProblem(rules);
      if (problem) { toast.error(problem); return; }
      content = { rules: rules.map((r) => toForm(r, meta)) };
    } else {
      content = { cedar: text };
    }
    setSaving(true);
    try {
      const body = JSON.stringify({ name: name.trim(), description: description.trim(), enabled, ...content });
      if (policy) await api(`/api/policies/compute/${policy.id}`, { method: "PUT", body });
      else await api("/api/policies/compute", { method: "POST", body });
      toast.success(policy ? `Policy ${name.trim()} saved` : `Policy ${name.trim()} created`);
      onSaved();
    } catch (e) {
      toast.error(e);
      setSaving(false);
    }
  }

  return (
    <Page title={policy ? `Edit ${policy.name}` : "Create compute policy"} icon={<ShieldCheck />} iconHue="cyan"
      description="A policy lists what may not be done with compute. A request is allowed when the baseline permits it and no enabled forbid rule that applies to the requester matches."
      right={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} disabled={switching} onClick={() => void save()}>{policy ? "Save changes" : "Create policy"}</Button>
      </>}>
      <Button variant="ghost" className="-ml-3 mb-4" icon={<ArrowLeft />} onClick={onClose}>All compute policies</Button>
      <div className="grid max-w-[900px] grid-cols-[1fr_auto] items-end gap-4">
        <Field label="Name" required>
          <Input value={name} wrapperClassName="w-full" onChange={(e) => setName(e.target.value)} placeholder="For example Cap warehouse size" />
        </Field>
        <div className="pb-1"><Toggle checked={enabled} onChange={setEnabled} label="Policy enabled" /></div>
        <Field label="Description" className="col-span-2">
          <Input value={description} wrapperClassName="w-full" onChange={(e) => setDescription(e.target.value)} placeholder="What this policy is for" />
        </Field>
      </div>

      <section className="mt-8 max-w-[900px]" aria-label="Policy rules">
        <Tabs<Mode> value={mode} onChange={(m) => void changeMode(m)}
          tabs={[{ value: "form", label: "Form builder", disabled: textOnly }, { value: "text", label: "Cedar text" }]}
          trailing={switching ? <Spinner size={14} /> : undefined} />
        {textOrigin && (
          <p className="mt-3 flex items-start gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2.5 text-[var(--accent-text)]">
            <Info size={16} className="mt-0.5 shrink-0" aria-hidden />
            This policy is written as Cedar text, so the form builder is not available for it.
          </p>
        )}
        {!textOrigin && textOnly && (
          <p className="mt-3 flex items-start gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[var(--warn)]">
            <Info size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>You edited the Cedar text, so this policy is now text only. Saving replaces its form rules and the form builder will no longer open for it.
            Put the text back as it was generated to return to the form.</span>
          </p>
        )}
        <div className="mt-4">
          {mode === "form" ? <RuleBuilder meta={meta} rules={rules} onChange={setRules} /> : <CedarEditor meta={meta} value={text} onChange={setText} />}
        </div>
      </section>

      <section className="mt-10 max-w-[900px]" aria-label="Test policy">
        <h2 className="mb-1 text-[16px] font-semibold">Test policy</h2>
        <TestPanel meta={meta} policyId={policy?.id} getDraft={currentCedar} />
      </section>
    </Page>
  );
}
