// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Btn, DialogError, ErrorBanner, Field, inputCls, Modal, Select } from "../ui";
import { defaultExpiry, ExpiryField, expiryBody, expiryError } from "./ExpiryField";
import { LimitsFields, type Limits } from "./LimitsFields";
import { ScopeChooser } from "./ScopeChooser";
import { ALL_PRESET, badAddresses, parseList, scopeBody, startingChoice, TOKEN_NAME_MAX, type NewToken, type ScopeCatalog, type ScopeDef, type TokenPolicy } from "./scopes";

export type TokenOwner = { id: string; username: string };

type Props = {
  catalog: ScopeCatalog;
  policy: TokenPolicy;
  byId: Map<string, ScopeDef>;
  me: TokenOwner;
  /** Who a token can be made for. With more than one, a selector is shown. */
  owners: TokenOwner[];
  /** Collection endpoint: the token is created with a POST here. */
  basePath: string;
  onClose: () => void;
  onCreated: (token: NewToken) => void;
};

/** Generates a token: what it may do, how long it lives and where it may be used. The secret is handed to `onCreated`. */
export function TokenCreateDialog({ catalog, policy, byId, me, owners, basePath, onClose, onCreated }: Props) {
  const [owner, setOwner] = useState(owners.some((o) => o.id === me.id) ? me.id : owners[0].id);
  const [comment, setComment] = useState("");
  const [choice, setChoice] = useState(() => startingChoice(catalog, policy, byId));
  const [expiry, setExpiry] = useState(() => defaultExpiry(catalog, policy));
  const [limits, setLimits] = useState<Limits>({ ips: "", environments: [], rateClass: catalog.rate_classes.find((r) => r.id === "standard")?.id ?? catalog.rate_classes[0]?.id ?? "standard" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const forSelf = owner === me.id;
  const ownerName = forSelf ? "your account" : owners.find((o) => o.id === owner)?.username ?? "the owner";
  const problem = !policy.enabled ? "Access tokens are turned off in the token policy."
    : choice.presetId !== ALL_PRESET && choice.selected.length === 0 ? "Pick a preset or tick at least one permission."
    : expiryError(expiry, policy) ?? (badAddresses(limits.ips).length > 0 ? "Fix the IP addresses first." : null);

  async function create() {
    setBusy(true);
    setError(null);
    const body = {
      comment: comment.trim(),
      principal_id: forSelf ? null : owner,
      ...expiryBody(expiry),
      ...scopeBody(choice),
      ip_allowlist: parseList(limits.ips),
      environments: limits.environments,
      rate_class: limits.rateClass,
    };
    try {
      onCreated(await api<NewToken>(basePath, { method: "POST", body: JSON.stringify(body), quiet: true }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <Modal title="Generate new token" width={760} dismissOnBackdrop={false} onClose={onClose}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" disabled={busy || problem !== null} onClick={() => void create()}>{busy ? "Generating..." : "Generate"}</Btn></>}>
      {!policy.enabled && <ErrorBanner>Access tokens are turned off in the token policy. Ask an administrator to turn them on.</ErrorBanner>}
      <Field label="Name"><input className={inputCls} placeholder="What is this token for?" maxLength={TOKEN_NAME_MAX} value={comment} onChange={(e) => setComment(e.target.value)} autoFocus /></Field>
      {owners.length > 1 && (
        <Field label="Create for">
          <Select label="Create for" value={owner} onChange={setOwner} className="w-full"
            options={owners.map((o) => ({ value: o.id, label: o.id === me.id ? `${o.username} (you)` : o.username }))} />
        </Field>
      )}
      <ScopeChooser catalog={catalog} policy={policy} byId={byId} choice={choice} onChange={setChoice} principalId={forSelf ? null : owner} ownerName={ownerName} />
      <ExpiryField catalog={catalog} policy={policy} value={expiry} onChange={setExpiry} />
      <details className="rounded-[4px] border border-[var(--border)] px-3 py-2">
        <summary className="cursor-pointer text-[13px] font-semibold">Restrictions (optional)</summary>
        <div className="mt-3"><LimitsFields value={limits} onChange={setLimits} rateClasses={catalog.rate_classes} /></div>
      </details>
      {error && <DialogError>{error}</DialogError>}
      {problem && policy.enabled && <p className="text-xs text-[var(--muted)]">{problem}</p>}
    </Modal>
  );
}
