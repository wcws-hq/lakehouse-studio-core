// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type FormEvent } from "react";
import { Check, ExternalLink, FlaskConical, Lock, X } from "lucide-react";
import Link from "next/link";
import { api, ApiError } from "@/app/lib";
import { Check as Checkbox, ConfirmDialog, Toggle } from "@/components/admin/ui";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { Field, Input, TextArea } from "@/components/shell/Input";
import { Select } from "@/components/shell/Select";
import { toast } from "@/components/shell/toast";
import { cx } from "@/components/shell/cx";
import { errorMessage } from "@/components/workspace/ui";
import { THEME_OPTIONS, useThemePref } from "@/components/admin/prefs";
import { buildParams, initialValues, parseEmails, validateValues, type FieldValues } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import type { ActionAnswer, ActionResult, ActionSpec, FieldSpec, StepView } from "./types";

function FieldInput({ f, value, error, onChange, disabled }: { f: FieldSpec; value: string | boolean | string[]; error?: string; onChange: (v: string | boolean | string[]) => void; disabled: boolean }) {
  const hint = f.help || undefined;
  const text = typeof value === "string" ? value : "";
  if (f.type === "toggle") {
    return (
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-3"><Toggle checked={value === true} onChange={onChange} label={f.label} disabled={disabled} /><span className="font-medium">{f.label}</span></div>
        {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
      </div>
    );
  }
  if (f.type === "multiselect") {
    const picked = Array.isArray(value) ? value : [];
    return (
      <fieldset className="flex flex-col gap-1.5" aria-invalid={!!error || undefined}>
        <legend className="mb-1 font-medium">{f.label}{f.required && <span className="ml-0.5 text-[var(--err)]">*</span>}</legend>
        {f.options.map(([v, label]) => (
          <Checkbox key={v} disabled={disabled} checked={picked.includes(v)} onChange={(on) => onChange(on ? [...picked, v] : picked.filter((p) => p !== v))}>{label}</Checkbox>
        ))}
        {error ? <span role="alert" className="text-[12px] text-[var(--err)]">{error}</span> : hint ? <span className="text-[12px] text-[var(--muted)]">{hint}</span> : null}
      </fieldset>
    );
  }
  if (f.type === "select") {
    return (
      <Field label={f.label} required={f.required} hint={hint} error={error}>
        <Select aria-label={f.label} value={text} disabled={disabled} invalid={!!error} onChange={onChange} placeholder="Choose"
          options={[...(f.required ? [] : [{ value: "", label: "Not set" }]), ...f.options.map(([v, label]) => ({ value: v, label }))]} className="w-full sm:w-[320px]" />
      </Field>
    );
  }
  if (f.type === "multiline" || f.type === "email-list") {
    const count = f.type === "email-list" ? parseEmails(text).valid.length : 0;
    return (
      <Field label={f.label} required={f.required} error={error}
        hint={f.type === "email-list" ? <>{hint ? `${hint} ` : ""}One address per line, or separated by commas.{count > 0 && ` ${count} ${count === 1 ? "address" : "addresses"} found.`}</> : hint}>
        <TextArea value={text} disabled={disabled} invalid={!!error} rows={f.type === "email-list" ? 4 : 3} onChange={(e) => onChange(e.target.value)}
          placeholder={f.type === "email-list" ? "ana@example.com\nsam@example.com" : undefined} />
      </Field>
    );
  }
  return (
    <Field label={f.label} required={f.required} hint={hint} error={error}>
      <Input type={f.type === "number" ? "number" : "text"} value={text} disabled={disabled} invalid={!!error} onChange={(e) => onChange(e.target.value)} wrapperClassName="w-full sm:w-[320px]" />
    </Field>
  );
}

function FormAction({ action, busy, onCancel, onSubmit }: { action: ActionSpec; busy: boolean; onCancel: () => void; onSubmit: (params: Record<string, unknown>) => void }) {
  const [values, setValues] = useState<FieldValues>(() => initialValues(action.fields));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const found = validateValues(action.fields, values);
    setErrors(found);
    if (Object.keys(found).length === 0) onSubmit(buildParams(action.fields, values));
  };
  return (
    <form onSubmit={submit} noValidate className="mt-3 flex flex-col gap-4 rounded-xl border border-[var(--line-strong)] bg-[var(--surface-2)] p-4">
      {action.description && <p className="text-[var(--muted)]">{action.description}</p>}
      {action.fields.map((f) => (
        <FieldInput key={f.name} f={f} value={values[f.name] ?? ""} error={errors[f.name]} disabled={busy}
          onChange={(v) => { setValues((s) => ({ ...s, [f.name]: v })); setErrors((s) => { const rest = { ...s }; delete rest[f.name]; return rest; }); }} />
      ))}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" loading={busy}>{action.label}</Button>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
      </div>
    </form>
  );
}

/**
 * The actions of a step, drawn from the registry: a button for each one-click change, an inline form where the action needs input, and a Test button
 * that shows the real verdict. Every action goes through `POST /steps/{id}/action`, which checks the caller's own permission again, so a button the server
 * would refuse is shown disabled. Buttons lock while a call is in flight, and a repeat call is harmless on the server.
 */
export function StepActions({ step, onStep }: { step: StepView; onStep?: (s: StepView) => void }) {
  const { mergeStep, state } = useOnboarding();
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<ActionSpec | null>(null);
  const [results, setResults] = useState<Record<string, ActionResult | { error: string; lockout?: boolean }>>({});
  const readOnly = state?.read_only ?? false;
  const [, setTheme] = useThemePref();

  const run = async (a: ActionSpec, params: Record<string, unknown>) => {
    if (busy) return;
    setBusy(a.id);
    try {
      const answer = await api<ActionAnswer>(`/api/onboarding/steps/${encodeURIComponent(step.id)}/action`, { method: "POST", body: JSON.stringify({ action: a.id, params }), quiet: true });
      setResults((r) => ({ ...r, [a.id]: answer.result }));
      if (a.kind === "form") setOpen(null);
      mergeStep(answer.step, answer.readiness);
      onStep?.(answer.step);
      const chosen = THEME_OPTIONS.find((o) => o.value === answer.result.data.theme); // the theme action: apply it in this browser too
      if (chosen) setTheme(chosen.value);
      if (a.kind !== "test" && answer.result.ok && answer.result.changed) toast.success(answer.result.message || `${a.label}: done`);
    } catch (e) {
      setResults((r) => ({ ...r, [a.id]: { error: errorMessage(e), lockout: e instanceof ApiError && e.status === 409 && step.id === "security.mfa" } })); // the server refuses to require a second factor from someone who has none
    } finally { setBusy(null); }
  };

  const press = (a: ActionSpec) => {
    if (a.kind === "form") { setOpen(open === a.id ? null : a.id); return; }
    if (a.confirm) { setConfirm(a); return; }
    void run(a, {});
  };

  if (step.actions.length === 0) return null;
  return (
    <div className="flex flex-col gap-3">
      {step.actions.map((a) => {
        const res = results[a.id];
        const blocked = !a.allowed || (readOnly && a.kind !== "test" && a.kind !== "link");
        const why = !a.allowed ? "You do not have permission for this. Ask an admin." : "This environment is read-only.";
        return (
          <div key={a.id}>
            <div className="flex flex-wrap items-center gap-2.5">
              {a.kind === "link" && a.href ? (
                <Button href={a.href} icon={<ExternalLink />} aria-disabled={!a.allowed || undefined}>{a.label}</Button>
              ) : (
                <Button variant={a.kind === "test" ? "default" : "primary"} icon={a.kind === "test" ? <FlaskConical /> : blocked ? <Lock /> : undefined}
                  loading={busy === a.id} disabled={blocked || (busy !== null && busy !== a.id)} aria-expanded={a.kind === "form" ? open === a.id : undefined} title={blocked ? why : undefined}
                  onClick={() => press(a)}>{a.label}</Button>
              )}
              {a.external && <Badge tone="cyan">Reaches outside this machine</Badge>}
              {blocked && <span className="text-[12px] text-[var(--muted)]">{why}</span>}
              {!blocked && a.kind !== "form" && a.description && <span className="text-[12px] text-[var(--muted)]">{a.description}</span>}
            </div>
            {open === a.id && a.kind === "form" && <FormAction action={a} busy={busy === a.id} onCancel={() => setOpen(null)} onSubmit={(p) => { void run(a, p); }} />}
            <div aria-live="polite">
              {res && "error" in res && (
                <p role="alert" className="mt-2 flex items-start gap-1.5 text-[13px] text-[var(--err)]"><X size={14} className="mt-0.5 shrink-0" aria-hidden />
                  <span>{res.error}{res.lockout && <> <Link href="/settings/user/profile#security" className="underline">Add your own second factor</Link></>}</span>
                </p>
              )}
              {res && !("error" in res) && (
                <p className={cx("mt-2 flex items-start gap-1.5 text-[13px]", res.ok ? "text-[var(--ok)]" : "text-[var(--err)]")}>
                  {res.ok ? <Check size={14} className="mt-0.5 shrink-0" aria-hidden /> : <X size={14} className="mt-0.5 shrink-0" aria-hidden />}
                  <span>{res.message || (res.ok ? (res.changed ? "Done." : "Nothing needed changing.") : "That did not work.")}{res.ok && !res.changed && a.kind !== "test" && res.message ? " (nothing needed changing)" : ""}</span>
                </p>
              )}
            </div>
          </div>
        );
      })}
      {confirm && (
        <ConfirmDialog title={confirm.label} body={confirm.confirm} confirmLabel={confirm.label} onClose={() => setConfirm(null)}
          onConfirm={async () => { await run(confirm, {}); }} />
      )}
    </div>
  );
}
