// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Check } from "@/components/admin/ui";
import { useInstance } from "../context";
import { WEEKDAYS } from "./format";
import type { BackupSettings, RepoType, Retention } from "./types";

const REPO_LABELS: Record<RepoType, string> = { posix: "Local disk", s3: "Amazon S3 or compatible", azure: "Azure Blob Storage", gcs: "Google Cloud Storage", sftp: "SFTP server" };
const FIELD_LABELS: Record<string, string> = {
  path: "Path", bucket: "Bucket", container: "Container", account: "Storage account", endpoint: "Endpoint", region: "Region", host: "Host", user: "User", port: "Port",
  uri_style: "URI style", verify_tls: "Verify TLS certificates", host_fingerprint: "Host key fingerprint (hex)",
};
const SECRET_LABELS: Record<string, string> = {
  cipher: "Passphrase", s3_key: "Access key ID", s3_key_secret: "Secret access key", s3_token: "Session token (optional)", azure_key: "Account key",
  gcs_key: "Service account key (JSON)", sftp_private_key: "Private key", sftp_passphrase: "Private key passphrase (optional)",
};
const MULTILINE: Record<string, true> = { gcs_key: true, sftp_private_key: true };
const RETENTION_LABELS: Record<keyof Retention, string> = { full: "Full backups to keep", diff: "Differential backups to keep", archive: "Full backups the WAL is kept for" };
const HOURS = Array.from({ length: 25 }, (_, h) => ({ value: String(h), label: h === 0 ? "Off" : `Every ${h} hour${h === 1 ? "" : "s"}` }));

type FormState = {
  type: RepoType;
  fields: Record<string, string>;
  verifyTls: boolean;
  uriStyle: "host" | "path";
  encrypted: boolean;
  secrets: Record<string, string>;
  retention: Record<keyof Retention, string>;
  timeout: string;
  schedule: { enabled: boolean; time: string; weekday: string; diff: boolean; incr: string };
};

function initial(s: BackupSettings): FormState {
  const text = (k: string) => (s.repo[k] == null ? "" : String(s.repo[k]));
  return {
    type: s.repo.type, fields: Object.fromEntries(["path", "bucket", "container", "account", "endpoint", "region", "host", "user", "port", "host_fingerprint"].map((k) => [k, text(k)])),
    verifyTls: s.repo.verify_tls !== false, uriStyle: s.repo.uri_style === "path" ? "path" : "host", encrypted: s.encrypted, secrets: {},
    retention: { full: String(s.retention.full), diff: String(s.retention.diff), archive: String(s.retention.archive) }, timeout: String(s.archive_timeout_seconds),
    schedule: { enabled: s.schedule.enabled, time: s.schedule.time_utc, weekday: String(s.schedule.full_weekday), diff: s.schedule.diff_daily, incr: String(s.schedule.incr_every_hours) },
  };
}

/** Repository, encryption, retention, schedule and archive timeout. Secrets are write-only: an empty box keeps what is stored. */
export default function SettingsDialog({ settings, onDone, onClose }: { settings: BackupSettings; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const [f, setF] = useState<FormState>(() => initial(settings));
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const info = settings.repo_types.find((t) => t.type === f.type);
  const secretNames = [...(info?.secrets ?? []), ...(f.encrypted ? ["cipher"] : [])];
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setF((prev) => ({ ...prev, [k]: v }));
  const [minPass, retentionLimits] = [settings.limits.min_passphrase, settings.limits.retention];

  const save = async () => {
    if (inflight.current) return;
    const retention = Object.fromEntries((Object.keys(RETENTION_LABELS) as (keyof Retention)[]).map((k) => [k, Number(f.retention[k])])) as unknown as Retention;
    const repo: Record<string, unknown> = { type: f.type };
    for (const field of info?.fields ?? []) {
      if (field === "verify_tls") repo[field] = f.verifyTls;
      else if (field === "uri_style") repo[field] = f.uriStyle;
      else if (f.fields[field].trim() !== "") repo[field] = field === "port" ? Number(f.fields[field]) : f.fields[field].trim();
    }
    const secrets = Object.fromEntries(secretNames.map((n) => [n, f.secrets[n] ?? ""]).filter(([, v]) => v !== ""));
    inflight.current = true;
    setBusy(true);
    try {
      await api(`/api/lakebase/${lb.ref}/backups/settings`, {
        method: "PUT",
        body: JSON.stringify({
          repo, encrypted: f.encrypted, retention, archive_timeout_seconds: Number(f.timeout), secrets,
          schedule: { enabled: f.schedule.enabled, time_utc: f.schedule.time, full_weekday: Number(f.schedule.weekday), diff_daily: f.schedule.diff, incr_every_hours: Number(f.schedule.incr) },
        }),
      });
      toast.success("Backup settings saved");
      onDone();
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  const textField = (name: string) => (
    <Field key={name} label={FIELD_LABELS[name]} required={info?.required_fields.includes(name)}>
      <Input value={f.fields[name]} onChange={(e) => set("fields", { ...f.fields, [name]: e.target.value })} type={name === "port" ? "number" : "text"} autoComplete="off" spellCheck={false}
        placeholder={name === "path" && f.type === "posix" ? "Default: inside this instance's data folder" : undefined} />
    </Field>
  );

  return (
    <Dialog title="Backup settings" description={`Repository, retention and schedule for ${lb.instance?.label ?? lb.id}`} width={640} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Save settings</Button></>}>
      <div className="flex flex-col gap-5">
        <section className="flex flex-col gap-3">
          <h3 className="font-semibold">Repository</h3>
          <Field label="Where backups are kept">
            <Select aria-label="Repository type" value={f.type} onChange={(v) => set("type", v)} options={settings.repo_types.map((t) => ({ value: t.type, label: REPO_LABELS[t.type] }))} />
          </Field>
          {!info?.verified && <Notice tone="warn">{settings.repo.verification ?? "This repository type has not been tested by Lakehouse Studio. Run Check after you turn on archiving."}</Notice>}
          <div className="grid grid-cols-2 gap-3">
            {(info?.fields ?? []).filter((x) => x !== "verify_tls" && x !== "uri_style").map(textField)}
          </div>
          {info?.fields.includes("uri_style") && (
            <Field label="URI style"><Select aria-label="URI style" value={f.uriStyle} onChange={(v) => set("uriStyle", v)} options={[{ value: "host", label: "Host (bucket in the host name)" }, { value: "path", label: "Path (bucket in the path)" }]} /></Field>
          )}
          {info?.fields.includes("verify_tls") && <Check checked={f.verifyTls} onChange={(v) => set("verifyTls", v)}>Verify the TLS certificate of the storage server</Check>}
          {(info?.secrets ?? []).map((name) => (
            <Field key={name} label={SECRET_LABELS[name]} required={info?.required_secrets.includes(name)} hint={settings.secrets[name] ? "A value is stored. Leave empty to keep it." : "Stored encrypted. It is never shown again."}>
              {MULTILINE[name]
                ? <TextArea value={f.secrets[name] ?? ""} onChange={(e) => set("secrets", { ...f.secrets, [name]: e.target.value })} spellCheck={false} autoComplete="off" rows={4} />
                : <Input type="password" value={f.secrets[name] ?? ""} onChange={(e) => set("secrets", { ...f.secrets, [name]: e.target.value })} autoComplete="new-password" />}
            </Field>
          ))}
        </section>

        <section className="flex flex-col gap-3">
          <h3 className="font-semibold">Encryption</h3>
          <Check checked={f.encrypted} onChange={(v) => set("encrypted", v)}>Encrypt the repository (AES-256)</Check>
          {f.encrypted && (
            <>
              <Field label="Passphrase" required hint={settings.secrets.cipher ? `A passphrase is stored. Leave empty to keep it. Otherwise use at least ${minPass} characters.` : `At least ${minPass} characters. Keep your own copy: without it the backups cannot be read.`}>
                <Input type="password" value={f.secrets.cipher ?? ""} onChange={(e) => set("secrets", { ...f.secrets, cipher: e.target.value })} autoComplete="new-password" />
              </Field>
              <Notice tone="info">Encryption can be turned on or off only before the first backup. A different passphrase makes the existing backups unreadable.</Notice>
            </>
          )}
        </section>

        <section className="flex flex-col gap-3">
          <h3 className="font-semibold">Retention</h3>
          <div className="grid grid-cols-3 gap-3">
            {(Object.keys(RETENTION_LABELS) as (keyof Retention)[]).map((k) => (
              <Field key={k} label={RETENTION_LABELS[k]} hint={`${retentionLimits[k][0]} to ${retentionLimits[k][1]}`}>
                <Input type="number" min={retentionLimits[k][0]} max={retentionLimits[k][1]} value={f.retention[k]} onChange={(e) => set("retention", { ...f.retention, [k]: e.target.value })} />
              </Field>
            ))}
          </div>
        </section>

        <section className="flex flex-col gap-3">
          <h3 className="font-semibold">Schedule (UTC)</h3>
          <Check checked={f.schedule.enabled} onChange={(v) => set("schedule", { ...f.schedule, enabled: v })}>Run backups on a schedule</Check>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Time of day"><Input type="time" value={f.schedule.time} onChange={(e) => set("schedule", { ...f.schedule, time: e.target.value })} /></Field>
            <Field label="Full backup on"><Select aria-label="Full backup weekday" value={f.schedule.weekday} onChange={(v) => set("schedule", { ...f.schedule, weekday: v })} options={WEEKDAYS.map((d, i) => ({ value: String(i), label: d }))} /></Field>
            <Field label="Incremental backups"><Select aria-label="Incremental backups" value={f.schedule.incr} onChange={(v) => set("schedule", { ...f.schedule, incr: v })} options={HOURS} /></Field>
            <div className="flex items-end pb-1.5"><Check checked={f.schedule.diff} onChange={(v) => set("schedule", { ...f.schedule, diff: v })}>Differential backup every day</Check></div>
          </div>
        </section>

        <section className="flex flex-col gap-3">
          <h3 className="font-semibold">WAL archiving</h3>
          <Field label="Archive timeout (seconds)" hint={`The server hands over its WAL at least this often, so a restore can reach a time close to now. ${settings.limits.archive_timeout_seconds[0]} to ${settings.limits.archive_timeout_seconds[1]}.`}>
            <Input type="number" min={settings.limits.archive_timeout_seconds[0]} max={settings.limits.archive_timeout_seconds[1]} value={f.timeout} onChange={(e) => set("timeout", e.target.value)} wrapperClassName="w-[140px]" />
          </Field>
        </section>
      </div>
    </Dialog>
  );
}
