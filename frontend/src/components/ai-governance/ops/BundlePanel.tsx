// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Download, PackageOpen, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Button, Field, Input, toast } from "@/components/shell";
import { CONFIRM_EXPORT, CONFIRM_IMPORT, MIN_PASSPHRASE_CHARS, type BundleExport, type BundleImport } from "./types";
import { Notice } from "./ui";

/** Hands the bundle to the browser as a download. It is never kept in the page or in storage. */
function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/** Export and import of the encrypted recovery bundle: the data keys, search key and key salts, protected by a passphrase you choose. */
export default function BundlePanel({ canManage, onChanged }: { canManage: boolean; onChanged: () => void }) {
  const [pass, setPass] = useState("");
  const [again, setAgain] = useState("");
  const [exporting, setExporting] = useState(false);
  const [importPass, setImportPass] = useState("");
  const [bundle, setBundle] = useState("");
  const [fileName, setFileName] = useState("");
  const [replace, setReplace] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const inflight = useRef(false);

  const passOk = pass.length >= MIN_PASSPHRASE_CHARS && pass === again;
  const importOk = importPass.length >= MIN_PASSPHRASE_CHARS && bundle !== "";

  async function exportBundle() {
    if (inflight.current) return;
    inflight.current = true;
    setExporting(true);
    try {
      const r = await api<BundleExport>("/api/ai-protection/export-recovery-bundle", { method: "POST", body: JSON.stringify({ passphrase: pass, confirm: CONFIRM_EXPORT }) });
      download(r.filename, r.bundle);
      toast.success(`Saved ${r.filename}. Keep it offline, and keep the passphrase somewhere else`);
      setPass("");
      setAgain("");
    } catch {
      // the api helper already toasted the reason
    } finally {
      inflight.current = false;
      setExporting(false);
    }
  }

  async function pick(file: File | undefined) {
    if (!file) return;
    try {
      setBundle((await file.text()).trim());
      setFileName(file.name);
    } catch {
      toast.error("That file could not be read");
    }
  }

  const importBundle = async () => {
    const r = await api<BundleImport>("/api/ai-protection/import-recovery-bundle", { method: "POST", body: JSON.stringify({ bundle, passphrase: importPass, replace, confirm: CONFIRM_IMPORT }) });
    toast.success(r.already ? "Nothing new in this bundle, the keys were already here" : "Keys imported");
    setBundle("");
    setFileName("");
    setImportPass("");
    setReplace(false);
    onChanged();
  };

  return (
    <Card title="Recovery bundle" icon={<PackageOpen />} hue="amber" note="The only way to read sealed content on another install, or after the key files are lost.">
      <div className="grid gap-6 lg:grid-cols-2">
        <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void exportBundle(); }}>
          <h4 className="font-semibold">Export</h4>
          <p className="text-[13px] text-[var(--muted)]">An encrypted file with this workspace&apos;s data keys, search key and key salts. Without it, a backup of the database cannot be read on a new install.</p>
          <Field label="Passphrase" hint={`At least ${MIN_PASSPHRASE_CHARS} characters. There is no way to recover a lost passphrase.`}>
            <Input type="password" autoComplete="new-password" value={pass} onChange={(e) => setPass(e.target.value)} aria-label="Bundle passphrase" disabled={!canManage || exporting} />
          </Field>
          <Field label="Repeat passphrase" error={again && pass !== again ? "The passphrases differ" : undefined}>
            <Input type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} aria-label="Repeat bundle passphrase" invalid={!!again && pass !== again} disabled={!canManage || exporting} />
          </Field>
          <div><Button type="submit" variant="primary" icon={<Download />} loading={exporting} disabled={!canManage || !passOk || exporting}>Export bundle</Button></div>
        </form>
        <div className="flex flex-col gap-3">
          <h4 className="font-semibold">Import</h4>
          <p className="text-[13px] text-[var(--muted)]">Loads the keys of a bundle into this workspace. Importing the same bundle twice changes nothing. Keys that differ from the ones here are refused unless you replace them, which is possible only while nothing is sealed yet.</p>
          <Field label="Bundle file" hint={fileName || "Choose the .bundle file you exported."}>
            <input type="file" aria-label="Bundle file" disabled={!canManage} onChange={(e) => void pick(e.target.files?.[0])}
              className="text-[13px] file:mr-3 file:cursor-pointer file:rounded file:border file:border-[var(--control-border)] file:bg-[var(--surface-2)] file:px-3 file:py-1 file:text-[13px] file:text-[var(--text)]" />
          </Field>
          <Field label="Passphrase">
            <Input type="password" autoComplete="off" value={importPass} onChange={(e) => setImportPass(e.target.value)} aria-label="Import passphrase" disabled={!canManage} />
          </Field>
          <Check checked={replace} onChange={setReplace} disabled={!canManage}>Replace the keys of this workspace</Check>
          {replace && <Notice tone="warn">Replacing keys is refused once any store holds sealed content.</Notice>}
          <div><Button icon={<Upload />} disabled={!canManage || !importOk} onClick={() => setConfirming(true)}>Import bundle</Button></div>
        </div>
      </div>
      {confirming && (
        <TypedConfirm title="Import recovery bundle" expected={CONFIRM_IMPORT} confirmLabel="Import" onClose={() => setConfirming(false)} onConfirm={importBundle}>
          The keys in {fileName || "this bundle"} are added to this workspace. A wrong passphrase or a damaged file is refused and changes nothing.
        </TypedConfirm>
      )}
    </Card>
  );
}
