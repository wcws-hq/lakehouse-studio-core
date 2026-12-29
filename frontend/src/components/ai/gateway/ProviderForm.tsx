// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { CircleAlert, CircleCheck, ChevronDown, ChevronRight } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, cx, toast } from "@/components/shell";
import type { ModelKind, Provider, RegistryField, RegistryProvider, TestResult } from "../types";
import { fmtMs } from "./ui";

function initialValues(spec: RegistryProvider, provider: Provider | null): Record<string, string> {
  const out: Record<string, string> = {};
  for (const f of spec.fields) {
    if (f.secret) out[f.name] = "";
    else out[f.name] = provider ? (provider.config[f.name] ?? (f.type === "select" ? (f.default ?? "") : "")) : (f.default ?? "");
  }
  return out;
}

export default function ProviderForm({ spec, provider, onClose, onSaved }: { spec: RegistryProvider; provider: Provider | null; onClose: () => void; onSaved: (p: Provider, created: boolean) => void }) {
  const [name, setName] = useState(provider?.name ?? "");
  const [values, setValues] = useState(() => initialValues(spec, provider));
  const [showAdvanced, setShowAdvanced] = useState(() => !!provider && spec.fields.some((f) => f.advanced && !f.secret && provider.config[f.name] && provider.config[f.name] !== f.default));
  const [testModel, setTestModel] = useState("");
  const [testKind, setTestKind] = useState<ModelKind>("chat");
  const [result, setResult] = useState<TestResult | null>(null);
  const [testing, setTesting] = useState(false);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false); // two clicks in one frame must not save the connection twice

  const shown = spec.fields.filter((f) => !f.show_if || f.show_if.values.includes(values[f.show_if.field] ?? ""));
  const missing = shown.filter((f) => f.required && !values[f.name].trim() && !(f.secret && provider?.secrets[f.name]?.set));
  const needsModelToTest = spec.discovery === "manual" || spec.discovery === "curated";
  const set = (k: string, v: string) => { setValues((s) => ({ ...s, [k]: v })); setResult(null); };

  // Only fields visible for the chosen auth mode are sent, so switching modes never leaves a stale secret behind.
  const payload = Object.fromEntries(shown.map((f) => [f.name, values[f.name]]));

  async function test() {
    setTesting(true);
    setResult(null);
    try {
      setResult(await api<TestResult>("/api/gateway/providers/test", {
        method: "POST",
        body: JSON.stringify({ provider_id: provider?.id ?? null, kind: spec.id, values: payload, model: testModel.trim() || null, model_kind: testKind }),
      }));
    } catch (e) { toast.error(e); } finally { setTesting(false); }
  }

  async function save() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const saved = provider
        ? await api<Provider>(`/api/gateway/providers/${provider.id}`, { method: "PATCH", body: JSON.stringify({ name: name.trim() || provider.name, values: payload }) })
        : await api<Provider>("/api/gateway/providers", { method: "POST", body: JSON.stringify({ kind: spec.id, name: name.trim() || null, values: payload }) });
      toast.success(provider ? `Saved ${saved.name}` : `Added ${saved.name}`);
      onSaved(saved, !provider);
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  const advanced = shown.filter((f) => f.advanced);
  const render = (f: RegistryField) => {
    const stored = provider?.secrets[f.name];
    const hint = [f.help, f.secret && stored?.set ? "Leave blank to keep the stored value." : f.secret ? "Stored on the server, never sent back to the browser." : ""].filter(Boolean).join(" ");
    return (
      <Field key={f.name} label={f.label} hint={hint || undefined}>
        {f.type === "select" ? (
          <Select aria-label={f.label} className="w-full" value={values[f.name]} onChange={(v) => set(f.name, v)} options={f.choices} />
        ) : f.type === "textarea" ? (
          <TextArea rows={5} spellCheck={false} autoComplete="off" className="mono text-[12px]" value={values[f.name]} onChange={(e) => set(f.name, e.target.value)}
            placeholder={stored?.set ? `Stored (${stored.hint ? `ending ${stored.hint}` : "hidden"})` : f.placeholder} />
        ) : (
          <Input type={f.type === "password" ? "password" : "text"} autoComplete="off" spellCheck={false} wrapperClassName="w-full" value={values[f.name]} onChange={(e) => set(f.name, e.target.value)}
            placeholder={f.secret && stored?.set ? `Stored${stored.hint ? ` (ending ${stored.hint})` : ""}` : f.placeholder || f.default || ""} />
        )}
      </Field>
    );
  };

  return (
    <Dialog title={provider ? `Edit ${provider.name}` : `Add ${spec.label}`} onClose={() => { if (!busy) onClose(); }} width={620} description={spec.description}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={missing.length > 0} onClick={save}>Save connection</Button></>}>
      <div className="space-y-4">
        <Field label="Connection name" hint="Shown in the UI. Use different names for several connections of one provider, for example two Azure resources.">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={spec.label} wrapperClassName="w-full" maxLength={40} />
        </Field>
        {shown.filter((f) => !f.advanced).map(render)}
        {advanced.length > 0 && (
          <div>
            <button type="button" aria-expanded={showAdvanced} className="inline-flex cursor-pointer items-center gap-1 text-[var(--accent-text)] hover:underline" onClick={() => setShowAdvanced((v) => !v)}>
              {showAdvanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{showAdvanced ? "Hide advanced options" : "Advanced options"}
            </button>
            {showAdvanced && <div className="mt-3 space-y-4">{advanced.map(render)}</div>}
          </div>
        )}

        <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3">
          <div className="mb-1 font-semibold">Test connection</div>
          <p className="mb-3 text-[12px] text-[var(--muted)]">
            {needsModelToTest ? spec.test_hint : spec.test_hint || "Without a model, the test asks the provider for its model list, which proves the credentials. Add a model to send one real message."}
          </p>
          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-[220px] flex-1">
              <Field label={spec.manual_models ? "Deployment name" : needsModelToTest ? "Model to test" : "Model to test (optional)"}>
                <Input value={testModel} onChange={(e) => { setTestModel(e.target.value); setResult(null); }} wrapperClassName="w-full"
                  placeholder={spec.manual_models ? "the name you gave the deployment in Azure" : "model id"} />
              </Field>
            </div>
            <Select aria-label="Model type" value={testKind} onChange={(v) => { setTestKind(v as ModelKind); setResult(null); }} options={[{ value: "chat", label: "Chat" }, { value: "embedding", label: "Embedding" }]} />
            <Button loading={testing} disabled={missing.length > 0 || (needsModelToTest && !testModel.trim())} onClick={test}>Test connection</Button>
          </div>
          {missing.length > 0 && <div className="mt-2 text-[12px] text-[var(--muted)]">Fill in: {missing.map((f) => f.label).join(", ")}</div>}
          {result && (
            <div role="status" className={cx("mt-3 flex items-start gap-2 rounded-lg border px-3 py-2", result.ok ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" : "border-[var(--accent-6-line)] bg-[var(--err-bg)]")}>
              <span className={cx("mt-0.5 shrink-0", result.ok ? "text-[var(--ok)]" : "text-[var(--err)]")}>{result.ok ? <CircleCheck size={16} /> : <CircleAlert size={16} />}</span>
              <div className="min-w-0">
                <div className={cx("font-medium", result.ok ? "text-[var(--ok)]" : "text-[var(--err)]")}>{result.ok ? "Connected" : result.code === "needs_model" ? "A model is needed to test" : "Connection failed"}{result.latency_ms ? ` in ${fmtMs(result.latency_ms)}` : ""}</div>
                <div className="mt-0.5 break-words">{result.message}</div>
              </div>
            </div>
          )}
        </div>
      </div>
    </Dialog>
  );
}
