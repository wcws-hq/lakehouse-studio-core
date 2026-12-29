// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, Select, TextArea, copyText, toast } from "@/components/shell";
import { fmtStamp } from "@/components/catalog/api";
import { send, type Issued, type Recipient } from "./api";
import { canReissue } from "./parts";

const LIFETIMES = [7, 30, 90, 365];
const DEFAULT_LINK_DAYS = 7;
const LINK_DAYS = [1, 3, 7, 14, 30].map((d) => ({ value: String(d), label: `${d} day${d === 1 ? "" : "s"}` }));

function lifetimeOptions(current: number) {
  const days = LIFETIMES.includes(current) ? LIFETIMES : [...LIFETIMES, current].sort((a, b) => a - b);
  return days.map((d) => ({ value: String(d), label: `${d} days` }));
}

/** How long the activation link can be opened. */
function LinkLifetime({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <Field label="Activation link valid for" hint="The recipient opens the link once to download the credential file. A link that is not opened in time can be re-issued.">
      <Select aria-label="Activation link valid for" value={value} onChange={onChange} options={LINK_DAYS} className="w-[200px]" />
    </Field>
  );
}

/** Create a recipient (`recipient` undefined, which also issues its first token behind an activation link) or edit one. */
export function RecipientDialog({ recipient, onClose, onCreated, onSaved }: { recipient?: Recipient; onClose: () => void; onCreated?: (issued: Issued) => void; onSaved?: () => void }) {
  const [name, setName] = useState(recipient?.name ?? "");
  const [comment, setComment] = useState(recipient?.comment ?? "");
  const [lifetime, setLifetime] = useState(String(recipient?.token_days != null && recipient.token_days <= 365 ? recipient.token_days : recipient ? 365 : 90));
  const [linkDays, setLinkDays] = useState(String(DEFAULT_LINK_DAYS));
  const [ips, setIps] = useState((recipient?.ip_allow ?? []).join("\n"));
  const [busy, setBusy] = useState(false);

  async function save() {
    if (busy) return; // a second click while the request is out must not create twice
    setBusy(true);
    const body = { name: name.trim(), comment, expiry_days: Number(lifetime), ip_allow: ips.split(/[\s,]+/).filter(Boolean) };
    try {
      if (recipient) {
        await send("PATCH", `/recipients/${recipient.id}`, body);
        toast.success(`Saved ${body.name}`);
        onSaved?.();
      } else {
        onCreated?.(await send<Issued>("POST", "/recipients", { ...body, activation_days: Number(linkDays) }));
      }
    } catch {
      setBusy(false);
    }
  }
  return (
    <Dialog title={recipient ? "Edit recipient" : "Create a recipient"} width={560}
      description={recipient ? "Token lifetime applies to the next token you issue. Address rules apply to requests at once." : "A recipient is a person or system that reads shares with a bearer token. Creating one issues its first token behind an activation link that you send to the recipient."}
      onClose={onClose} footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={save}>{recipient ? "Save" : "Create and get link"}</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <Field label="Name" required hint="Letters, digits, underscores and hyphens."><Input autoFocus value={name} maxLength={128} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Comment"><Input value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Token lifetime" hint="A token is valid for at most one year, like Databricks."><Select aria-label="Token lifetime" value={lifetime} onChange={setLifetime} options={lifetimeOptions(Number(lifetime))} className="w-[200px]" /></Field>
        {!recipient && <LinkLifetime value={linkDays} onChange={setLinkDays} />}
        <Field label="Allowed IP addresses" hint="One per line or comma separated: single addresses or CIDR ranges such as 203.0.113.7 or 10.0.0.0/8. Leave empty to allow any address.">
          <TextArea value={ips} onChange={(e) => setIps(e.target.value)} rows={3} placeholder="203.0.113.7" />
        </Field>
      </div>
    </Dialog>
  );
}

const GRACE = [{ value: "0", label: "Immediately" }, { value: "3600", label: "In 1 hour" }, { value: "86400", label: "In 1 day" }, { value: "604800", label: "In 7 days" }];

/** Rotate the token of a recipient: a new token is issued behind a new activation link and the current one stops at once or after a grace period, so the recipient has time to switch. */
export function RotateDialog({ recipient, onClose, onIssued }: { recipient: Recipient; onClose: () => void; onIssued: (issued: Issued) => void }) {
  const [grace, setGrace] = useState("0");
  const [linkDays, setLinkDays] = useState(String(DEFAULT_LINK_DAYS));
  const [busy, setBusy] = useState(false);
  const unopened = canReissue(recipient.token) && !recipient.token.rotated; // a token nobody downloaded, and no earlier one still working: nothing to keep alive
  async function rotate() {
    if (busy) return; // a second click while the request is out must not rotate again
    setBusy(true);
    try {
      onIssued(await send<Issued>("POST", `/recipients/${recipient.id}/token`, { existing_token_expire_in_seconds: Number(grace), activation_days: Number(linkDays) }));
    } catch {
      setBusy(false);
    }
  }
  return (
    <Dialog title={`Rotate the token of ${recipient.name}`} width={520} onClose={onClose}
      description="A new token is issued behind a new activation link. Choose when the current token stops working: right away if it may be compromised, or after a short while so the recipient can switch to the new credential file."
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={rotate}>Rotate</Button>
      </>}>
      <div className="flex flex-col gap-3">
        {unopened ? (
          <p className="text-[var(--muted)]">The current token was never downloaded, so nobody holds it. It and its activation link end now.</p>
        ) : (
          <Field label="Current token stops working"><Select aria-label="Current token stops working" value={grace} onChange={setGrace} options={GRACE} className="w-[200px]" /></Field>
        )}
        <LinkLifetime value={linkDays} onChange={setLinkDays} />
        {recipient.token.rotated && (
          <p className="text-[var(--muted)]">
            An earlier token still works {recipient.token.rotated.expires_at ? `until ${fmtStamp(recipient.token.rotated.expires_at)}` : "until you revoke it"}. A recipient can hold two tokens at a time,
            so keeping the current token for a while is refused until then. Choose Immediately to end every earlier token now.
          </p>
        )}
      </div>
    </Dialog>
  );
}

/** Shows a freshly issued activation link once. The server keeps only a hash of the link's secret and the token stays sealed until the link is opened, so neither can be shown again. */
export function ActivationDialog({ issued, onClose }: { issued: Issued; onClose: () => void }) {
  const { rotated } = issued.recipient.token;
  return (
    <Dialog title={`Activation link for ${issued.recipient.name}`} width={600} dismissOnBackdrop={false} onClose={onClose}
      description="Send this link to the recipient over a secure channel. Opening it downloads the credential file, once. The link cannot be shown again, so copy it now."
      footer={<>
        <Button onClick={() => void copyText(issued.activation_url, "Activation link")}>Copy link</Button>
        <Button variant="primary" onClick={onClose}>Done</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <Field label="Activation link">
          <Input readOnly aria-label="Activation link" value={issued.activation_url} wrapperClassName="w-full" className="font-mono text-[12px]"
            trailing={<Button size="sm" variant="ghost" onClick={() => void copyText(issued.activation_url, "Activation link")}>Copy</Button>} />
        </Field>
        <p className="text-[var(--muted)]">
          The link can be opened once and expires {fmtStamp(issued.activation_expires_at)}. {issued.expires_at ? `The token behind it expires ${fmtStamp(issued.expires_at)}.` : "The token behind it does not expire."}{" "}
          {rotated ? `The earlier token keeps working ${rotated.expires_at ? `until ${fmtStamp(rotated.expires_at)}` : "until you revoke it"}.` : "Any earlier token of this recipient no longer works."}
        </p>
        <p className="text-[var(--muted)]">If the link is lost or reaches the wrong person, re-issue it from the recipient, or rotate the token after it was opened.</p>
      </div>
    </Dialog>
  );
}

/** Replace an activation link nobody opened yet with a new one. The recipient's other tokens are not touched. */
export function ReissueDialog({ recipient, onClose, onIssued }: { recipient: Recipient; onClose: () => void; onIssued: (issued: Issued) => void }) {
  const [linkDays, setLinkDays] = useState(String(DEFAULT_LINK_DAYS));
  const [busy, setBusy] = useState(false);
  async function reissue() {
    if (busy) return; // a second click while the request is out must not replace the link twice
    setBusy(true);
    try {
      onIssued(await send<Issued>("POST", `/recipients/${recipient.id}/activation`, { activation_days: Number(linkDays) }));
    } catch {
      setBusy(false);
    }
  }
  return (
    <Dialog title={`Re-issue the activation link of ${recipient.name}`} width={520} onClose={onClose}
      description="The recipient has not downloaded the credential yet. The current link stops working at once and a new one is made."
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={reissue}>Re-issue link</Button>
      </>}>
      <LinkLifetime value={linkDays} onChange={setLinkDays} />
    </Dialog>
  );
}
