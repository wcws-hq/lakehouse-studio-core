// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Share2, Upload } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, IconTile, Input, TextArea, toast } from "@/components/shell";
import { API_BASE } from "./shared";
import type { Provider } from "./types";

const PLACEHOLDER = `{
  "shareCredentialsVersion": 1,
  "endpoint": "https://example.com/delta-sharing/",
  "bearerToken": "..."
}`;
const MAX_PROFILE_CHARS = 64_000;

export default function AddProviderDialog({ onClose, onAdded }: { onClose: () => void; onAdded: (p: Provider) => void }) {
  const [name, setName] = useState("");
  const [profile, setProfile] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false); // state is stale within one event tick, so a double click needs its own guard
  const fileInput = useRef<HTMLInputElement>(null);
  const tooLong = profile.length > MAX_PROFILE_CHARS;

  async function loadFile(file: File) {
    setProfile(await file.text());
    setFileName(file.name);
    if (!name.trim()) setName(file.name.replace(/\.(share|json)$/i, ""));
  }

  async function connect(path: string, body?: object) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    try {
      const provider = await api<Provider>(`${API_BASE}${path}`, { method: "POST", body: body && JSON.stringify(body) });
      toast.success(`Connected ${provider.name}`);
      onAdded(provider);
    } catch (e) {
      toast.error(e);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog title={<span className="flex items-center gap-2.5"><IconTile icon={<Share2 />} hue="violet" size="sm" glow />Connect a provider</span>}
      width={560} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy}
      description="A Delta Sharing provider gives you a profile file, usually ending in .share. Paste its contents or upload it. The connection is tested before it is saved, and the token stays on the server."
      footer={(
        <>
          <Button onClick={() => connect("/providers/demo")} disabled={busy} className="mr-auto" title="Try a shared products table without a profile or internet access">Use local example</Button>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={() => connect("/providers", { name: name.trim() || null, profile })} disabled={!profile.trim() || tooLong} loading={busy}>{busy ? "Connecting" : "Connect provider"}</Button>
        </>
      )}>
      <div className="space-y-4">
        <Field label={<>Name <span className="font-normal text-[var(--muted)]">(optional)</span></>}>
          <Input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} placeholder="Defaults to the server host name" aria-label="Provider name" wrapperClassName="w-full" />
        </Field>
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="font-medium">Profile JSON</span>
            <Button variant="link" icon={<Upload />} onClick={() => fileInput.current?.click()}>{fileName ? `Replace ${fileName}` : "Upload a file"}</Button>
            <input ref={fileInput} type="file" accept=".share,.json,application/json" hidden
              onChange={(e) => { const f = e.target.files?.[0]; if (f) void loadFile(f); e.target.value = ""; }} />
          </div>
          <TextArea value={profile} onChange={(e) => { setProfile(e.target.value); setFileName(null); }} placeholder={PLACEHOLDER} spellCheck={false}
            aria-label="Profile JSON" rows={8} invalid={tooLong} className="font-mono text-[12px]" />
          {tooLong && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">A profile file is a few hundred characters. This one is longer than {MAX_PROFILE_CHARS.toLocaleString()}.</p>}
        </div>
      </div>
    </Dialog>
  );
}
