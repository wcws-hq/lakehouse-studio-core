// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronRight, FlaskConical } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { SecretReferencePicker } from "@/components/secrets/SecretReferencePicker";
import { Badge, Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import ConnectionFileLoader from "./ConnectionFileLoader";
import { Notice } from "./host/shared";
import { NAME_HINT, nameProblem } from "./naming";
import { ProviderTile } from "./providers";
import type { Connection, FieldSpec, ProviderId, ProviderInfo, ValidationResult } from "./types";

type Draft = Record<string, string | boolean>;
type Values = Record<string, string | number | boolean>;
type Props = {
  providers: ProviderInfo[];
  connection?: Connection;
  provider?: ProviderId;
  initial?: { name?: string; values?: Values };
  onClose: () => void;
  onSaved: (c: Connection) => void;
};

const KIND_LABEL: Record<ProviderInfo["kind"], string> = { cloud: "Cloud", vps: "VPS", ssh: "SSH" };
const KIND_TONE = { cloud: "info", vps: "violet", ssh: "cyan" } as const;

function initialDraft(info: ProviderInfo, connection: Connection | undefined, initial: Props["initial"]): Draft {
  const draft: Draft = {};
  for (const f of info.fields) {
    if (f.secret) { draft[f.key] = ""; continue; }
    const v = connection?.config[f.key] ?? initial?.values?.[f.key] ?? f.default;
    draft[f.key] = f.type === "bool" ? v === true : v == null ? "" : String(v);
  }
  return draft;
}

function isVisible(f: FieldSpec, draft: Draft): boolean {
  if (!f.when) return true;
  const v = draft[f.when.key];
  return typeof f.when.equals === "boolean" ? v === f.when.equals : String(v) === String(f.when.equals);
}

function Disclosure({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="group rounded-lg border border-[var(--line)] bg-[var(--surface-1)] open:bg-transparent">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded-lg px-3 py-2 font-medium hover:bg-[var(--hover)] [&::-webkit-details-marker]:hidden">
        <ChevronRight size={14} className="text-[var(--muted)] transition-transform group-open:rotate-90" aria-hidden />
        {title}
      </summary>
      <div className="space-y-4 border-t border-[var(--divider)] p-3">{children}</div>
    </details>
  );
}

function FieldInput({ spec, draft, connection, onChange }: { spec: FieldSpec; draft: Draft; connection: Connection | undefined; onChange: (key: string, v: string | boolean) => void }) {
  const stored = spec.secret ? connection?.secrets[spec.key] : undefined;
  const hint = (
    <>
      {spec.help}
      {stored?.set && <span className="block">Stored ({stored.hint}). Leave blank to keep.</span>}
    </>
  );
  const value = draft[spec.key];
  if (spec.type === "bool") {
    return (
      <div>
        <Check checked={value === true} onChange={(v) => onChange(spec.key, v)}>{spec.label}</Check>
        {spec.help && <div className="mt-1 text-xs text-[var(--muted)]">{spec.help}</div>}
      </div>
    );
  }
  const required = spec.required && !stored?.set;
  const text = String(value);
  if (spec.type === "textarea") {
    return (
      <div className="space-y-1.5">
        <Field label={spec.label} required={required} hint={hint}>
          <TextArea aria-label={spec.label} aria-required={required} rows={8} spellCheck={false} autoComplete="off" value={text} className="mono"
            placeholder={stored?.set ? "" : spec.placeholder} onChange={(e) => onChange(spec.key, e.target.value)} />
        </Field>
        {spec.secret && <ConnectionFileLoader label={spec.label} onText={(t) => onChange(spec.key, t)} />}
      </div>
    );
  }
  if (spec.type === "select") {
    const options = [...(spec.required ? [] : [{ value: "", label: "Not set" }]), ...(spec.options ?? [])];
    return (
      <Field label={spec.label} required={required} hint={hint}>
        <Select aria-label={spec.label} className="w-full" value={text} onChange={(v) => onChange(spec.key, v)} options={options} />
      </Field>
    );
  }
  return (
    <Field label={spec.label} required={required} hint={hint}>
      <Input aria-label={spec.label} aria-required={required} wrapperClassName="w-full" value={text} spellCheck={false}
        type={spec.type === "password" ? "password" : spec.type === "int" ? "number" : "text"}
        autoComplete={spec.type === "password" ? "new-password" : "off"} placeholder={stored?.set ? "" : spec.placeholder}
        trailing={spec.secret ? <SecretReferencePicker onPick={(ref) => onChange(spec.key, text + ref)} /> : undefined}
        onChange={(e) => onChange(spec.key, e.target.value)} />
    </Field>
  );
}

const FAILURE_TITLE: Record<string, string> = {
  auth: "Credentials rejected", permission: "Credentials lack permission", network: "Could not reach the endpoint", invalid: "Invalid settings",
};

function TestResult({ result }: { result: ValidationResult }) {
  const tone = !result.ok ? "err" : result.verified ? "ok" : "info";
  const title = !result.ok ? FAILURE_TITLE[result.code ?? ""] ?? "Credentials could not be verified" : result.verified ? "Credentials are valid" : "Reachable, credentials not checked yet";
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { box.current?.scrollIntoView({ block: "nearest" }); }, []);
  return (
    <div ref={box}>
      <Notice tone={tone} title={title}>
        {result.identity && <div className="mt-1">Identity: <span className="mono text-[13px]">{result.identity}</span></div>}
        <div className="mt-1 whitespace-pre-wrap break-words">{result.detail}</div>
        {result.warnings.length > 0 && (
          <ul className="mt-2 list-disc pl-5 text-[var(--muted)]">{result.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
        )}
      </Notice>
    </div>
  );
}

function ConnectionForm({ info, connection, initial, onBack, onClose, onSaved }: {
  info: ProviderInfo; connection?: Connection; initial?: Props["initial"]; onBack?: () => void; onClose: () => void; onSaved: (c: Connection) => void;
}) {
  const editing = connection !== undefined;
  const [name, setName] = useState(connection?.name ?? initial?.name ?? "");
  const [draft, setDraft] = useState<Draft>(() => initialDraft(info, connection, initial));
  const [skipCheck, setSkipCheck] = useState(false);
  const [busy, setBusy] = useState<"test" | "save" | null>(null);
  const [result, setResult] = useState<ValidationResult | null>(null);

  const visible = info.fields.filter((f) => isVisible(f, draft));
  const basic = visible.filter((f) => !f.advanced);
  const advanced = visible.filter((f) => f.advanced);
  const problem = nameProblem(name);

  function change(key: string, v: string | boolean) {
    setDraft((d) => ({ ...d, [key]: v }));
    setResult(null);
  }

  /** Values to submit: hidden fields are left out, blank secrets mean "keep", blank plain fields clear the stored value when saving an edit. */
  function collect(clearBlank: boolean): Values {
    const out: Values = {};
    for (const f of visible) {
      const raw = draft[f.key];
      if (f.type === "bool") { out[f.key] = raw === true; continue; }
      const s = f.type === "textarea" || f.type === "password" ? String(raw) : String(raw).trim();
      if (s.trim() === "") {
        if (clearBlank && !f.secret) out[f.key] = "";
        continue;
      }
      out[f.key] = f.type === "int" ? Number(s) : s;
    }
    return out;
  }

  async function test() {
    setBusy("test");
    setResult(null);
    try {
      const tested = await api<ValidationResult>("/api/clouds/validate", {
        method: "POST", body: JSON.stringify({ provider: info.id, values: collect(false), connection_id: connection?.id ?? null }),
      });
      setResult(tested);
      if (tested.ok) toast.success("Connection tested");
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    setBusy("save");
    const values = collect(editing);
    try {
      const saved = editing
        ? await api<Connection>(`/api/clouds/${connection.id}`, { method: "PUT", body: JSON.stringify({ name: name.trim(), values, verify: !skipCheck }) })
        : await api<Connection>("/api/clouds", { method: "POST", body: JSON.stringify({ name: name.trim(), provider: info.id, values, verify: !skipCheck }) });
      toast.success(editing ? `Saved ${saved.name}` : `Added ${saved.name}`);
      onSaved(saved);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(null);
    }
  }

  const title = editing ? `Edit ${connection.name}` : info.kind === "ssh" ? "Add SSH host" : `Add ${info.label} connection`;
  return (
    <Dialog title={title} onClose={onClose} width={640} dismissOnBackdrop={false}
      description={<span className="inline-flex items-center gap-2"><Badge tone={KIND_TONE[info.kind]}>{KIND_LABEL[info.kind]}</Badge>{info.label} · {info.service}</span>}
      footer={
        <>
          <Button className="mr-auto" icon={<FlaskConical />} loading={busy === "test"} disabled={busy !== null} onClick={test}>{busy === "test" ? "Testing" : "Test credentials"}</Button>
          {onBack && <Button disabled={busy !== null} onClick={onBack}>Back</Button>}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy === "save"} disabled={busy !== null || name.trim() === "" || problem !== undefined} onClick={save}>{busy === "save" ? "Saving" : "Save"}</Button>
        </>
      }>
      <div className="space-y-4">
        <Field label="Connection name" required hint={NAME_HINT} error={problem}>
          <Input aria-label="Connection name" aria-required invalid={problem !== undefined} wrapperClassName="w-full" value={name} autoComplete="off" spellCheck={false}
            maxLength={63} onChange={(e) => { setName(e.target.value); setResult(null); }} />
        </Field>
        {basic.map((f) => <FieldInput key={f.key} spec={f} draft={draft} connection={connection} onChange={change} />)}
        {advanced.length > 0 && (
          <Disclosure title="Advanced">
            {advanced.map((f) => <FieldInput key={f.key} spec={f} draft={draft} connection={connection} onChange={change} />)}
          </Disclosure>
        )}
        {info.permissions.length > 0 && (
          <Disclosure title="Permissions needed">
            <ul className="mono list-disc space-y-0.5 pl-5 text-[13px]">{info.permissions.map((p) => <li key={p}>{p}</li>)}</ul>
            {info.docs && <a href={info.docs} target="_blank" rel="noopener noreferrer" className="inline-block text-[var(--link)] hover:underline">{info.label} documentation</a>}
          </Disclosure>
        )}
        {result && <TestResult result={result} />}
        <Check checked={skipCheck} onChange={setSkipCheck}>Save without checking credentials</Check>
      </div>
    </Dialog>
  );
}

export default function ConnectionDialog({ providers, connection, provider, initial, onClose, onSaved }: Props) {
  const [picked, setPicked] = useState<ProviderId | null>(null);
  const fixed = connection?.provider ?? provider;
  const chosen = fixed ?? picked;
  const info = providers.find((p) => p.id === chosen);

  if (chosen === null || chosen === undefined) {
    return (
      <Dialog title="Add connection" onClose={onClose} width={760} description="Choose where your compute runs. Credentials are encrypted on this server and never shown again."
        footer={<Button onClick={onClose}>Cancel</Button>}>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {providers.map((p) => (
            <button key={p.id} type="button" onClick={() => setPicked(p.id)} aria-label={`${p.label} ${p.service}`}
              className="group flex cursor-pointer items-start gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 text-left transition-[border-color,box-shadow,background-color] hover:border-[var(--accent-line)] hover:bg-[var(--surface-2)] hover:shadow-[var(--glow-soft)] focus-visible:border-[var(--accent)] focus-visible:outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]">
              <ProviderTile id={p.id} size="lg" />
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2">
                  <span className="font-semibold">{p.label}</span>
                  <span className="truncate text-[var(--muted)]">{p.service}</span>
                  <span className="ml-auto"><Badge tone={KIND_TONE[p.kind]}>{KIND_LABEL[p.kind]}</Badge></span>
                </span>
                <span className="mt-1 block text-xs text-[var(--muted)]">{p.description}</span>
              </span>
            </button>
          ))}
        </div>
      </Dialog>
    );
  }
  if (!info) {
    return <Dialog title="Add connection" onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}><Notice tone="err">Unknown provider: {chosen}</Notice></Dialog>;
  }
  return (
    <ConnectionForm key={info.id} info={info} connection={connection} initial={initial} onClose={onClose} onSaved={onSaved}
      onBack={fixed ? undefined : () => setPicked(null)} />
  );
}
