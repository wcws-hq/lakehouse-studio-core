// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useRef, useState } from "react";
import { api, API, responseError } from "@/app/lib";
import { Pencil, Trash2, Upload } from "lucide-react";
import { Button, IconButton, Input, TextArea, toast } from "@/components/shell";
import { EditableValue, Section, SectionSkeleton, SettingRow } from "../SettingsShell";
import { ConfirmDialog, ErrorBanner, Toggle, fmtBytes, fmtTime, useFetch } from "../ui";
import { RadioList } from "./RadioList";

const PATH = "/api/sandbox/packages";

type PackageMode = "any" | "allow-list" | "block-list";
type NumberField = "max_download_mb" | "max_env_mb" | "timeout_seconds" | "max_envs";
type Policy = {
  enabled: boolean; index_url: string; mode: PackageMode; packages: string[]; allow_sdist: boolean; allow_urls: boolean; allow_custom_index: boolean;
  extra_hosts: string[]; offline: boolean; max_download_mb: number; max_env_mb: number; timeout_seconds: number; max_envs: number;
};
type Wheel = { name: string; size: number; sha256: string; uploaded_at: string };
type PackagesView = {
  policy: Policy; choices: { mode: PackageMode[] }; bounds: Record<NumberField, { min: number; max: number; default: number }>;
  wheels: Wheel[]; envs: { count: number; bytes: number }; problem: string | null;
};

const MODE_TEXT: Record<PackageMode, { label: string; text: string }> = {
  "any": { label: "Any package", text: "People can install any package the index offers." },
  "allow-list": { label: "Only the listed packages", text: "People can install only packages that match the list below." },
  "block-list": { label: "Anything except the listed packages", text: "People can install any package that does not match the list below." },
};

const NUMBERS: { key: NumberField; title: string; text: string; unit: string }[] = [
  { key: "max_download_mb", title: "Largest download", text: "The most one install may download.", unit: "MB" },
  { key: "max_env_mb", title: "Largest environment", text: "The most disk one set of installed packages may use.", unit: "MB" },
  { key: "timeout_seconds", title: "Install time limit", text: "An install that takes longer is stopped.", unit: "seconds" },
  { key: "max_envs", title: "Environments kept", text: "The most installed-package environments the server keeps.", unit: "environments" },
];

const lines = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);

/** Package installs from notebooks (%pip): what may be installed, from where, and the wheel files administrators uploaded. Administrators only. */
export function PackagesSection() {
  const fetched = useFetch<PackagesView>(PATH);
  const [saved, setSaved] = useState<PackagesView | null>(null);
  const [removing, setRemoving] = useState<Wheel | null>(null);
  const current = saved ?? fetched.data;

  /** `inline`: the caller shows a failure next to its field, so no toast. */
  async function save(change: Partial<Policy>, message: string, inline = false) {
    setSaved(await api<PackagesView>(PATH, { method: "PUT", body: JSON.stringify(change), quiet: inline }));
    toast.success(message);
  }

  if (!current) {
    return (
      <Section title="Python packages">
        {fetched.error ? <ErrorBanner onRetry={fetched.reload}>{fetched.error}</ErrorBanner> : <SectionSkeleton inside rows={3} />}
      </Section>
    );
  }
  const { policy } = current;
  const toggle = (key: "enabled" | "offline" | "allow_sdist" | "allow_urls" | "allow_custom_index", title: string, text: string, on: string, off: string) => (
    <SettingRow title={title} description={text}>
      <Toggle label={title} checked={policy[key]} onChange={(v) => void save({ [key]: v }, v ? on : off).catch(() => undefined)} />
    </SettingRow>
  );
  return (
    <>
      <Section title="Python packages" description="What people can install with %pip in a notebook. Installs run in the sandbox.">
        {current.problem && <ErrorBanner>{current.problem}</ErrorBanner>}
        {toggle("enabled", "Allow package installs", "When off, %pip install is refused with a message that says an administrator turned it off.", "Package installs allowed", "Package installs turned off")}
        <IndexRow value={policy.index_url} onSave={(v) => save({ index_url: v }, "Package index saved", true)} />
        {toggle("offline", "Only use uploaded wheels", "Installs never touch the internet. Only the wheel files listed below can be installed.", "Installs limited to uploaded wheels", "Installs may use the package index again")}
        <ModeRow policy={policy} choices={current.choices.mode} onSave={save} />
        <ListRow key={policy.packages.join("\n")} title="Package list" text="One name or pattern per line, such as requests or torch-*. Used by the choice above."
          values={policy.packages} disabled={policy.mode === "any"} onSave={(v) => save({ packages: v }, "Package list saved", true)} />
        {toggle("allow_sdist", "Allow source packages", "Source packages run build scripts while they install, which is less safe than wheels.", "Source packages allowed", "Source packages not allowed")}
        {toggle("allow_urls", "Allow installs from web addresses", "Lets %pip install a package straight from a URL, such as a Git repository.", "Installs from web addresses allowed", "Installs from web addresses not allowed")}
        {toggle("allow_custom_index", "Allow other package indexes", "Lets people name their own index with --index-url in a %pip cell.", "Other package indexes allowed", "Other package indexes not allowed")}
        <ListRow key={policy.extra_hosts.join("\n")} title="Extra hosts" text="Other host names an install may contact besides the package index, one per line."
          values={policy.extra_hosts} onSave={(v) => save({ extra_hosts: v }, "Extra hosts saved", true)} />
        {NUMBERS.map((n) => {
          const bound = current.bounds[n.key];
          async function saveNumber(raw: string) {
            const v = Number(raw);
            if (raw.trim() === "" || !Number.isInteger(v) || v < bound.min || v > bound.max) throw new Error(`Enter a whole number from ${bound.min.toLocaleString()} to ${bound.max.toLocaleString()}.`);
            await save({ [n.key]: v }, `${n.title} saved`);
          }
          return (
            <SettingRow key={n.key} title={n.title} description={`${n.text} From ${bound.min.toLocaleString()} to ${bound.max.toLocaleString()} ${n.unit}.`}>
              <EditableValue label={n.title.toLowerCase()} type="number" empty="Not set" value={String(policy[n.key])} onSave={saveNumber} />
              <span className="text-[var(--muted)]">{n.unit}</span>
            </SettingRow>
          );
        })}
        <SettingRow title="Installed environments" description={current.envs.count === 0 ? "Nothing is installed yet." : `${current.envs.count} environment${current.envs.count === 1 ? "" : "s"} using ${fmtBytes(current.envs.bytes)}.`} />
      </Section>
      <WheelsSection wheels={current.wheels} onChange={setSaved} onRemove={setRemoving} />
      {removing && (
        <ConfirmDialog title={`Delete ${removing.name}?`} confirmLabel="Delete wheel" danger onClose={() => setRemoving(null)}
          body="People can no longer install this file. Environments already built from it keep working."
          onConfirm={async () => { setSaved(await api<PackagesView>(`${PATH}/wheels/${encodeURIComponent(removing.name)}`, { method: "DELETE" })); toast.success("Wheel deleted"); }} />
      )}
    </>
  );
}

/** The package index address. A rejected address is explained next to the field, in the server's own words. */
function IndexRow({ value, onSave }: { value: string; onSave: (v: string) => Promise<void> }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const errorId = useId();
  async function save() {
    setBusy(true);
    try { await onSave((draft ?? "").trim()); setDraft(null); setError(null); } catch (e) { setError(e instanceof Error ? e.message : "The address could not be saved."); } finally { setBusy(false); }
  }
  return (
    <div className="border-b border-[var(--divider)] py-4">
      <label className="block text-[13px] font-medium leading-5" htmlFor={`${errorId}-index`}>Package index</label>
      <p className="text-[13px] leading-5 text-[var(--muted)]">The address pip downloads packages from. It must start with https://.</p>
      {draft === null ? (
        <div className="mt-2 flex items-center gap-2">
          <span id={`${errorId}-index`} className="mono min-w-0 text-[13px] [overflow-wrap:anywhere]">{value}</span>
          <IconButton label="Edit package index address" icon={<Pencil />} onClick={() => setDraft(value)} />
        </div>
      ) : (
        <form className="mt-2 flex flex-wrap items-start gap-2" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <div className="min-w-[14rem] flex-1">
            <Input id={`${errorId}-index`} autoFocus value={draft} aria-invalid={error ? true : undefined} aria-describedby={error ? errorId : undefined}
              onChange={(e) => { setDraft(e.target.value); setError(null); }} onKeyDown={(e) => { if (e.key === "Escape") { setDraft(null); setError(null); } }} />
            {error && <p id={errorId} role="alert" className="mt-1 text-[12px] text-[var(--err)] [overflow-wrap:anywhere]">{error}</p>}
          </div>
          <Button type="submit" variant="primary" loading={busy}>Save</Button>
          <Button disabled={busy} onClick={() => { setDraft(null); setError(null); }}>Cancel</Button>
        </form>
      )}
    </div>
  );
}

function ModeRow({ policy, choices, onSave }: { policy: Policy; choices: PackageMode[]; onSave: (c: Partial<Policy>, m: string) => Promise<void> }) {
  return (
    <div className="border-b border-[var(--divider)] pt-4">
      <div className="text-[13px] font-medium leading-5">Which packages</div>
      <RadioList name="package_mode" label="Which packages" value={policy.mode} onPick={(m) => void onSave({ mode: m }, `Package choice: ${MODE_TEXT[m].label}`).catch(() => undefined)}
        options={choices.map((m) => ({ value: m, label: MODE_TEXT[m].label, text: MODE_TEXT[m].text }))} />
    </div>
  );
}

function ListRow({ title, text, values, disabled, onSave }: { title: string; text: string; values: string[]; disabled?: boolean; onSave: (v: string[]) => Promise<void> }) {
  const [draft, setDraft] = useState(values.join("\n"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fieldId = useId();
  const dirty = JSON.stringify(lines(draft)) !== JSON.stringify(values);
  async function save() {
    setBusy(true);
    try { await onSave(lines(draft)); setError(null); } catch (e) { setError(e instanceof Error ? e.message : "The list could not be saved."); } finally { setBusy(false); }
  }
  return (
    <div className="border-b border-[var(--divider)] py-4">
      <label className="block text-[13px] font-medium leading-5" htmlFor={fieldId}>{title}</label>
      <p className="text-[13px] leading-5 text-[var(--muted)]">{text}</p>
      <TextArea id={fieldId} className="mono mt-2 w-full" rows={4} spellCheck={false} disabled={disabled} value={draft} invalid={!!error} onChange={(e) => { setDraft(e.target.value); setError(null); }} />
      {error && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{error}</p>}
      <div className="mt-2 flex gap-2">
        <Button variant="primary" loading={busy} disabled={disabled || !dirty} onClick={() => void save()}>Save list</Button>
        <Button disabled={busy || !dirty} onClick={() => { setDraft(values.join("\n")); setError(null); }}>Discard changes</Button>
      </div>
    </div>
  );
}

function WheelsSection({ wheels, onChange, onRemove }: { wheels: Wheel[]; onChange: (v: PackagesView) => void; onRemove: (w: Wheel) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  async function upload(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch(`${API}${PATH}/wheels`, { method: "POST", body: form });
      if (!res.ok) throw await responseError(res, "POST");
      onChange(await res.json() as PackagesView);
      toast.success(`Uploaded ${file.name}`);
    } catch (e) { toast.error(e); } finally { setBusy(false); if (input.current) input.current.value = ""; }
  }
  return (
    <Section title="Uploaded wheels" description="Wheel files (.whl) people can install even with no network. Uploading a file with the same name replaces it."
      actions={(
        <>
          <input ref={input} type="file" accept=".whl" className="sr-only" tabIndex={-1} aria-label="Wheel file" onChange={(e) => void upload(e.target.files?.[0])} />
          <Button icon={<Upload />} loading={busy} onClick={() => input.current?.click()}>Upload wheel</Button>
        </>
      )}>
      {wheels.length === 0 ? (
        <p className="py-4 text-[13px] text-[var(--muted)]">No wheels uploaded. Upload a .whl file to make it installable.</p>
      ) : (
        <ul aria-label="Uploaded wheels">
          {wheels.map((w) => (
            <li key={w.name} className="flex items-center gap-3 border-b border-[var(--divider)] py-3 last:border-b-0">
              <div className="min-w-0 flex-1">
                <div className="mono text-[13px] [overflow-wrap:anywhere]">{w.name}</div>
                <div className="text-[12px] text-[var(--muted)]">{fmtBytes(w.size)}, uploaded {fmtTime(w.uploaded_at)}, SHA-256 <span className="mono" title={w.sha256}>{w.sha256.slice(0, 12)}</span></div>
              </div>
              <IconButton label={`Delete ${w.name}`} icon={<Trash2 />} onClick={() => onRemove(w)} />
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}
