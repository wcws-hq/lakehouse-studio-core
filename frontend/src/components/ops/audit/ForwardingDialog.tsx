// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, RotateCw } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, Select, copyText, toast, type SelectOption } from "@/components/shell";
import ForwardStatus from "./ForwardStatus";
import type { Forward, ForwardFormat, ForwardKind } from "./types";

const KINDS: SelectOption<ForwardKind>[] = [{ value: "file", label: "File on this server" }, { value: "webhook", label: "Webhook (HTTPS)" }];
const FORMATS: SelectOption<ForwardFormat>[] = [{ value: "ndjson", label: "NDJSON, one object per line" }, { value: "syslog", label: "Syslog (RFC 5424)" }];

/** The signing secret, shown exactly once. */
function SecretReveal({ secret, onDone }: { secret: string; onDone: () => void }) {
  return (
    <div className="flex flex-col gap-3">
      <p>Copy the signing secret now. It is not shown again, and rotating it later replaces it.</p>
      <code className="mono break-all rounded border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[13px]">{secret}</code>
      <div className="flex justify-end gap-2">
        <Button icon={<Copy />} onClick={() => void copyText(secret, "Signing secret")}>Copy secret</Button>
        <Button variant="primary" onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}

/** Send every new audit entry to a file or a webhook, so a copy exists outside the audit table. */
export default function ForwardingDialog({ forward, onChanged, onClose }: { forward: Forward; onChanged: () => void; onClose: () => void }) {
  const [enabled, setEnabled] = useState(forward.enabled);
  const [kind, setKind] = useState<ForwardKind>(forward.kind);
  const [format, setFormat] = useState<ForwardFormat>(forward.format);
  const [fileName, setFileName] = useState(forward.file_name);
  const [url, setUrl] = useState(forward.url);
  const [history, setHistory] = useState(false);
  const [busy, setBusy] = useState<"save" | "rotate" | null>(null);
  const [secret, setSecret] = useState<string | null>(null);

  const nameOk = /^[A-Za-z0-9_-]{1,60}$/.test(fileName);
  const urlOk = kind === "file" || url.trim() !== "";
  const turningOn = enabled && !forward.enabled;

  async function send(body: Record<string, unknown>, mode: "save" | "rotate") {
    setBusy(mode);
    try {
      const saved = await api<Forward>("/api/ops/audit/forward", { method: "PUT", body: JSON.stringify(body) });
      onChanged();
      if (saved.new_secret) setSecret(saved.new_secret);
      else if (mode === "save") { toast.success("Forwarding saved"); onClose(); }
    } catch {
      // the api helper already toasted the reason
    } finally {
      setBusy(null);
    }
  }

  const save = () => send({ enabled, kind, format, file_name: fileName.trim(), url: kind === "webhook" ? url.trim() : "", from_now: !history }, "save");

  if (secret) {
    return <Dialog title="Signing secret" onClose={() => { setSecret(null); onClose(); }} width={520}><SecretReveal secret={secret} onDone={() => { setSecret(null); onClose(); }} /></Dialog>;
  }

  return (
    <Dialog title="Forward audit entries" onClose={onClose} width={560}
      description="Send each new entry to a file or a webhook as it happens. A copy kept outside the audit table is what makes tampering provable."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy === "save"} disabled={!nameOk || !urlOk || busy === "rotate"} onClick={save}>Save</Button></>}>
      <div className="flex flex-col gap-4">
        <div className="flex items-center gap-3">
          <Toggle checked={enabled} onChange={setEnabled} label="Forward audit entries" />
          <span className="font-medium">Forward audit entries</span>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <Field label="Send to"><Select value={kind} onChange={setKind} options={KINDS} aria-label="Send to" className="w-full" /></Field>
          <Field label="Format"><Select value={format} onChange={setFormat} options={FORMATS} aria-label="Format" className="w-full" /></Field>
        </div>

        {kind === "file" ? (
          <Field label="File name prefix" hint="One file a day: <prefix>-<date>. Letters, digits, dashes and underscores." error={nameOk ? undefined : "Use 1 to 60 letters, digits, dashes or underscores"}>
            <Input value={fileName} onChange={(e) => setFileName(e.target.value)} invalid={!nameOk} aria-label="File name prefix" />
          </Field>
        ) : (
          <>
            <Field label="Webhook URL" hint="Batches are sent as POST requests. Private and internal addresses are refused.">
              <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://logs.example.com/audit" autoComplete="off" aria-label="Webhook URL" />
            </Field>
            <div className="rounded-lg border border-[var(--line)] p-3">
              <div className="flex items-center gap-3">
                <div className="min-w-0 flex-1">
                  <div className="font-medium">Signing secret</div>
                  <div className="text-[12px] text-[var(--muted)]">{forward.secret_set ? "A secret is set. It is generated when you save a webhook the first time." : "A secret is generated when you save."}</div>
                </div>
                <Button icon={<RotateCw />} loading={busy === "rotate"} disabled={!forward.secret_set || busy === "save"} onClick={() => send({ rotate_secret: true }, "rotate")}>Rotate secret</Button>
              </div>
              <p className="mt-2 text-[12px] leading-5 text-[var(--muted)]">
                Receivers check each request: the <code className="mono">X-Lakehouse-Signature</code> header is <code className="mono">v1=&lt;hex HMAC-SHA256&gt;</code> of <code className="mono">&lt;X-Lakehouse-Timestamp&gt;.&lt;body&gt;</code>, keyed with the secret.
              </p>
            </div>
          </>
        )}

        {turningOn && (
          <label className="flex items-center gap-2">
            <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={history} onChange={(e) => setHistory(e.target.checked)} />
            <span>Also send the {forward.head_id.toLocaleString()} entries already in the log. Otherwise forwarding starts with the next entry.</span>
          </label>
        )}

        <ForwardStatus forward={forward} />
      </div>
    </Dialog>
  );
}
