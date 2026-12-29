// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CheckCircle2, Cloud, Plug, XCircle } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ErrorBanner } from "@/components/admin/ui";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, Field, Input, Select, toast } from "@/components/shell";
import { CONFIRM_PROVIDER, type ProviderField, type ProviderHealth, type ProviderView } from "./types";
import { Notice, messageOf } from "./ui";

const KIND_NEEDS: Record<string, string> = {
  "local": "Nothing to configure. The master key is a file on this server, readable by anyone who can read the server's files. Fine for a single machine, weakest against a stolen disk image of the whole server.",
  "aws-kms": "An AWS KMS key and permission to encrypt and decrypt with it, either from the server's role or from an access key. The master key never leaves KMS.",
  "azure-keyvault": "An Azure Key Vault key and a service principal (or the server's managed identity) allowed to wrap and unwrap with it.",
  "gcp-kms": "A Cloud KMS crypto key and a service account allowed to encrypt and decrypt with it.",
  "vault-transit": "A HashiCorp Vault or OpenBao Transit key and a token or role that may encrypt and decrypt with it.",
};

type Values = Record<string, string>;
/** The stored value of a plain field, shown until the person types over it. */
const stored = (view: ProviderView, f: ProviderField): string => (f.secret ? "" : String(view.provider.config[f.key] ?? ""));

function FieldInput({ field, value, isSet, onChange }: { field: ProviderField; value: string; isSet: boolean; onChange: (v: string) => void }) {
  return (
    <Field label={field.label} required={field.required} hint={field.help}>
      <Input type={field.secret ? "password" : "text"} autoComplete="off" spellCheck={false} value={value} onChange={(e) => onChange(e.target.value)}
        placeholder={field.secret && isSet ? "Set. Leave empty to keep it" : undefined} aria-label={field.label} />
    </Field>
  );
}

/** The active key provider and a form to switch it. The form is built from the kinds and fields the server lists; secrets are write-only. The save button
 * stays off until a connection test passed for exactly the values in the form. */
export default function ProviderPanel({ view, error, canManage, onChanged }: { view: ProviderView | null; error: string | null; canManage: boolean; onChanged: () => void }) {
  const [picked, setPicked] = useState<string | null>(null);
  const [values, setValues] = useState<Values>({});
  const [tested, setTested] = useState<{ key: string; result: ProviderHealth } | null>(null);
  const [testing, setTesting] = useState(false);
  const [testError, setTestError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);

  if (!view) return <Card title="Key provider" icon={<Cloud />} hue="blue" loading={!error}>{error && <ErrorBanner>{error}</ErrorBanner>}</Card>;

  const kindId = picked ?? view.provider.kind;
  const kind = view.kinds.find((k) => k.kind === kindId);
  const fields = kind?.fields ?? [];
  const same = kindId === view.provider.kind;
  const required = fields.filter((f) => f.required && !(f.secret && same && view.provider.secrets[f.key]?.set));
  const val = (f: ProviderField) => values[f.key] ?? (same ? stored(view, f) : "");
  const complete = required.every((f) => val(f).trim() !== "");
  const body = () => {
    const config: Record<string, string> = {};
    const secrets: Record<string, string> = {};
    for (const f of fields) {
      const v = val(f).trim();
      if (!v) continue;
      (f.secret ? secrets : config)[f.key] = f.secret ? val(f) : v;
    }
    return { kind: kindId, config, secrets };
  };
  const fingerprint = JSON.stringify(body());
  const passed = tested?.key === fingerprint && tested.result.ok;
  const currentLabel = view.kinds.find((k) => k.kind === view.provider.kind)?.label ?? view.provider.kind;

  function choose(next: string) {
    setPicked(next);
    setValues({});
    setTested(null);
    setTestError(null);
  }
  const edit = (key: string, v: string) => { setValues((s) => ({ ...s, [key]: v })); setTested(null); };

  async function test() {
    if (testing) return;
    setTesting(true);
    setTestError(null);
    try {
      setTested({ key: fingerprint, result: await api<ProviderHealth>("/api/ai-protection/provider/test", { method: "POST", quiet: true, body: fingerprint }) });
    } catch (e) {
      setTested(null);
      setTestError(messageOf(e));
    } finally {
      setTesting(false);
    }
  }
  const save = async () => {
    await api("/api/ai-protection/provider", { method: "PUT", body: JSON.stringify({ ...body(), confirm: CONFIRM_PROVIDER }) });
    toast.success("Key provider switched. Every key was re-wrapped under it");
    setPicked(null);
    setValues({});
    setTested(null);
    onChanged();
  };

  const health = view.health;
  return (
    <Card title="Key provider" icon={<Cloud />} hue="blue" note="Where the master key lives. Data keys are wrapped by it.">
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          <span className="font-medium">{currentLabel}</span>
          <Badge tone={health.ok ? "ok" : "err"} dot>{health.ok ? "Healthy" : "Unreachable"}</Badge>
          <span className="text-[var(--muted)]">{health.detail}, {health.latency_ms} ms</span>
        </div>
        {error && <ErrorBanner>{error}</ErrorBanner>}
        {canManage && (
          <div className="flex flex-col gap-3 rounded-lg border border-[var(--line)] p-3">
            <h4 className="font-semibold">Switch provider</h4>
            <Field label="Provider" className="max-w-[320px]">
              <Select aria-label="Provider kind" value={kindId} onChange={choose} options={view.kinds.map((k) => ({ value: k.kind, label: k.available ? k.label : `${k.label} (not installed)`, disabled: !k.available }))} />
            </Field>
            {KIND_NEEDS[kindId] && <Notice title={`What ${kind?.label ?? kindId} needs`}>{KIND_NEEDS[kindId]}</Notice>}
            {fields.length > 0 && (
              <div className="grid gap-3 md:grid-cols-2">
                {fields.map((f) => <FieldInput key={f.key} field={f} value={val(f)} isSet={same && !!view.provider.secrets[f.key]?.set} onChange={(v) => edit(f.key, v)} />)}
              </div>
            )}
            {fields.some((f) => f.secret) && <p className="text-[12px] text-[var(--muted)]">Secrets are write-only: they are stored in the vault and never shown again. Leave one empty to keep the stored value when you stay on the same provider.</p>}
            {testError && <Notice tone="warn" title="The connection test could not run">{testError}</Notice>}
            {tested && (
              <div className="flex items-center gap-2 text-[13px]" aria-live="polite">
                {tested.result.ok ? <CheckCircle2 size={16} className="text-[var(--ok)]" aria-hidden /> : <XCircle size={16} className="text-[var(--err)]" aria-hidden />}
                {tested.result.ok ? "Connection works" : "Connection failed"}: {tested.result.detail} ({tested.result.latency_ms} ms)
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button icon={<Plug />} loading={testing} disabled={testing || !complete || !kind?.available} onClick={() => void test()}>Test connection</Button>
              <Button variant="primary" disabled={!passed} onClick={() => setConfirming(true)}>Save and switch</Button>
              {!passed && <span className="text-[12px] text-[var(--muted)]">Test the connection first. Changing any value asks for a new test.</span>}
            </div>
          </div>
        )}
      </div>
      {confirming && (
        <TypedConfirm title="Switch key provider" expected={CONFIRM_PROVIDER} confirmLabel="Switch provider" onClose={() => setConfirming(false)} onConfirm={save}>
          Every data key and the search key are re-wrapped under the new provider in one step. The old provider stays configured until that finished, and content is not rewritten. Keep access to the old provider until you have exported a new recovery bundle.
        </TypedConfirm>
      )}
    </Card>
  );
}
