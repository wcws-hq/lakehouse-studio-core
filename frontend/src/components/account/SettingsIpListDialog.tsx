// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Check, DialogError, Field, Modal, Select } from "@/components/admin/ui";
import { Button, Input, TextArea } from "@/components/shell";
import type { IpAccessList, IpAccessPreview, IpListType } from "./SettingsTypes";

const TYPE_OPTIONS = [{ value: "ALLOW", label: "Allow list: only these addresses may connect" }, { value: "BLOCK", label: "Block list: these addresses may never connect" }];

/** The entries typed in the box, one per line (commas work too), with the line each came from so an error can name it. */
function entriesOf(text: string): { value: string; line: number }[] {
  const out: { value: string; line: number }[] = [];
  text.split("\n").forEach((row, i) => {
    for (const part of row.split(",")) if (part.trim()) out.push({ value: part.trim(), line: i + 1 });
  });
  return out;
}

/**
 * Create or edit one IP access list. The server checks every entry as you type (`/api/account/ip-access/preview`), names each bad line,
 * and says whether saving would block your own address; if it would, saving needs a ticked confirmation and is sent with `force`.
 */
export default function SettingsIpListDialog({ list, yourIp, canAdd, onClose, onSaved }: {
  list: IpAccessList | null; yourIp: string; canAdd: boolean; onClose: () => void; onSaved: (message: string) => void;
}) {
  const [label, setLabel] = useState(list?.label ?? "");
  const [type, setType] = useState<IpListType>(list?.list_type ?? "ALLOW");
  const [text, setText] = useState(list ? list.ip_addresses.join("\n") : "");
  const [enabled, setEnabled] = useState(list?.enabled ?? true);
  const [answer, setAnswer] = useState<{ key: string; preview: IpAccessPreview | null; error: string | null } | null>(null);
  const [acked, setAcked] = useState<IpAccessPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const entries = useMemo(() => entriesOf(text), [text]);
  const key = JSON.stringify([entries.map((e) => e.value), type, enabled, list?.list_id]);

  useEffect(() => {
    if (entries.length === 0) return;
    let current = true; // a reply for an older text is dropped
    const timer = setTimeout(() => {
      api<IpAccessPreview>("/api/account/ip-access/preview", { method: "POST", quiet: true, body: JSON.stringify({ ip_addresses: entries.map((e) => e.value), list_type: type, enabled, list_id: list?.list_id }) })
        .then((p) => { if (current) setAnswer({ key, preview: p, error: null }); })
        .catch((e: Error) => { if (current) setAnswer({ key, preview: null, error: e.message }); });
    }, 300);
    return () => { current = false; clearTimeout(timer); };
  }, [key, entries, type, enabled, list?.list_id]);

  const fresh = entries.length > 0 && answer?.key === key ? answer : null;
  const preview = fresh?.preview ?? null;
  const previewError = fresh?.error ?? null;
  const checking = entries.length > 0 && fresh === null;
  const lockout = !!preview?.lockout;
  const ack = lockout && acked === preview;
  const changed = !list || label.trim() !== list.label || type !== list.list_type || enabled !== list.enabled || preview?.entries.join("\n") !== list.ip_addresses.join("\n");
  const ready = label.trim() !== "" && entries.length > 0 && !checking && !previewError && !!preview && preview.errors.length === 0 && !preview.over_quota && (!lockout || ack) && changed;
  const hasMine = !!yourIp && entries.some((e) => e.value === yourIp);

  async function save() {
    if (busy || !ready || !preview) return;
    setBusy(true);
    setError(null);
    const body = JSON.stringify({ label: label.trim(), list_type: type, enabled, ip_addresses: preview.entries });
    const force = lockout ? "?force=true" : "";
    try {
      if (list) await api(`/api/2.0/ip-access-lists/${encodeURIComponent(list.list_id)}${force}`, { method: "PUT", quiet: true, body });
      else await api(`/api/2.0/ip-access-lists${force}`, { method: "POST", quiet: true, body });
      onSaved(list ? "IP access list saved" : "IP access list added");
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  const lineErrors = preview?.errors.map((e) => `Line ${entries[e.index]?.line ?? "?"}: ${e.message}`) ?? [];
  return (
    <Modal title={list ? "Edit IP access list" : "Add an IP access list"} onClose={busy ? () => undefined : onClose} width={560} dismissOnBackdrop={false}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant={lockout ? "danger" : "primary"} loading={busy} disabled={!ready || (!list && !canAdd)} onClick={() => void save()}>{busy ? "Saving..." : lockout ? "Save anyway" : "Save"}</Button></>}>
      <Field label="Label" hint="A name people will recognise, for example Office VPN.">
        <Input aria-label="Label" maxLength={100} value={label} onChange={(e) => setLabel(e.target.value)} wrapperClassName="w-full" autoFocus />
      </Field>
      <div>
        <div className="mb-1 font-medium">List type</div>
        <Select label="List type" className="w-full" value={type} onChange={(v) => setType(v as IpListType)} options={TYPE_OPTIONS} />
      </div>
      <Field label="Addresses" hint="One IP address or CIDR range per line, for example 203.0.113.7 or 10.0.0.0/8. IPv4 and IPv6 both work.">
        <TextArea aria-label="Addresses" rows={7} spellCheck={false} className="mono" invalid={lineErrors.length > 0} value={text} placeholder={"203.0.113.7\n10.0.0.0/8\n2001:db8::/32"}
          onChange={(e) => setText(e.target.value)} />
      </Field>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
        <Button size="sm" disabled={!yourIp || hasMine} onClick={() => setText((t) => (t.trim() ? `${t.replace(/\s+$/, "")}\n${yourIp}` : yourIp))}>Add my IP</Button>
        <span>Your IP: <span className="mono font-semibold text-[var(--text)]">{yourIp || "unknown"}</span></span>
        <span className="ml-auto" aria-live="polite">
          {checking ? "Checking..." : preview ? `${preview.entries.length} ${preview.entries.length === 1 ? "address" : "addresses"}, ${preview.values} of ${preview.max_values} used in all lists` : ""}
        </span>
      </div>
      {lineErrors.length > 0 && (
        <ul role="alert" className="list-disc space-y-0.5 pl-5 text-[12px] text-[var(--err)]">{lineErrors.slice(0, 8).map((m) => <li key={m}>{m}</li>)}{lineErrors.length > 8 && <li>and {lineErrors.length - 8} more</li>}</ul>
      )}
      {preview?.over_quota && <p role="alert" className="text-[12px] text-[var(--err)]">That is more than the {preview.max_values} addresses all lists may hold together. Remove some here or in another list.</p>}
      {previewError && <p role="alert" className="text-[12px] text-[var(--err)]">Could not check these addresses: {previewError}</p>}
      <Check checked={enabled} onChange={setEnabled}>Enabled</Check>
      {lockout && (
        <div role="alert" className="rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2.5 text-[13px] leading-5 text-[var(--err)]">
          <div className="font-medium">This would block your own address ({preview?.your_ip || yourIp}).</div>
          <div>You would be signed out of the account and could not sign back in from here. Add your address to an allow list, or take it out of this block list.</div>
          <div className="mt-2 text-[var(--text)]"><Check checked={ack} onChange={(v) => setAcked(v ? preview : null)}>I understand and want to save anyway</Check></div>
        </div>
      )}
      {error && <DialogError>{error}</DialogError>}
    </Modal>
  );
}
