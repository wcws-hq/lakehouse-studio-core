// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Btn, DialogError, Field, inputCls, Modal } from "../ui";
import { LimitsFields, type Limits } from "./LimitsFields";
import { ScopePicker } from "./ScopePicker";
import { badAddresses, daysLeft, dropImplied, expandScopes, parseList, sameSet, TOKEN_NAME_MAX, type ScopeCatalog, type ScopeDef, type Token, type TokenPolicy } from "./scopes";

type Props = {
  token: Token;
  catalog: ScopeCatalog;
  policy: TokenPolicy;
  byId: Map<string, ScopeDef>;
  /** Collection endpoint; the token is changed with a PATCH to `<basePath>/<id>`. */
  basePath: string;
  onClose: () => void;
  onSaved: (token: Token) => void;
};

/** Narrows a token: fewer permissions, fewer addresses or environments, a lower rate limit, a shorter life. Widening is refused by the server. */
export function EditTokenDialog({ token, catalog, policy, byId, basePath, onClose, onSaved }: Props) {
  const broad = token.legacy || token.all_permissions;
  const original = useMemo(() => (broad ? [] : dropImplied(token.scopes.filter((id) => byId.has(id)), byId)), [broad, token.scopes, byId]);
  const have = useMemo(() => new Set(token.effective_scopes), [token.effective_scopes]);
  const current = catalog.rate_classes.find((r) => r.id === token.rate_class);
  const rateClasses = catalog.rate_classes.filter((r) => !current || r.multiplier <= current.multiplier);

  const [comment, setComment] = useState(token.comment);
  const [selected, setSelected] = useState(original);
  const [limits, setLimits] = useState<Limits>({ ips: token.ip_allowlist.join("\n"), environments: token.environments, rateClass: token.rate_class });
  const [days, setDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const left = daysLeft(token);
  const ips = parseList(limits.ips);
  const lifetime = days.trim() === "" ? null : Number(days);
  const changes = {
    ...(comment.trim() !== token.comment ? { comment: comment.trim() } : {}),
    ...(selected.length > 0 && (broad || !sameSet(expandScopes(selected, byId), expandScopes(original, byId))) ? { scopes: selected } : {}),
    ...(!sameSet(ips, token.ip_allowlist) ? { ip_allowlist: ips } : {}),
    ...(!sameSet(limits.environments, token.environments) ? { environments: limits.environments } : {}),
    ...(limits.rateClass !== token.rate_class ? { rate_class: limits.rateClass } : {}),
    ...(lifetime !== null ? { lifetime_days: lifetime } : {}),
  };

  let problem: string | null = null;
  if (!broad && selected.length === 0) problem = "A token needs at least one permission. Revoke it if it is no longer needed.";
  else if (badAddresses(limits.ips).length > 0) problem = "Fix the IP addresses first.";
  else if (token.ip_allowlist.length > 0 && ips.length === 0) problem = "Keep at least one address: removing them all would allow any address.";
  else if (token.environments.length > 0 && limits.environments.length === 0) problem = "Keep at least one environment: unticking all would allow every environment.";
  else if (lifetime !== null && (!Number.isInteger(lifetime) || lifetime < 1)) problem = "Enter a whole number of days, at least 1.";
  else if (lifetime !== null && left !== null && lifetime >= left) problem = `The new lifetime must be shorter than the ${left} ${left === 1 ? "day" : "days"} left.`;
  else if (lifetime !== null && lifetime > policy.max_lifetime_days) problem = `The token policy allows at most ${policy.max_lifetime_days} days.`;

  async function save() {
    setBusy(true);
    setError(null);
    try {
      onSaved(await api<Token>(`${basePath}/${token.id}`, { method: "PATCH", body: JSON.stringify(changes), quiet: true }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <Modal title="Edit token" width={720} dismissOnBackdrop={false} onClose={onClose}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" disabled={busy || problem !== null || Object.keys(changes).length === 0} onClick={() => void save()}>{busy ? "Saving..." : "Save"}</Btn></>}>
      <p className="text-[13px] text-[var(--muted)]">Token <span className="mono">{token.prefix}...</span>. You can only make it more limited. To give it more access, rotate it or generate a new token.</p>
      <Field label="Name"><input className={inputCls} maxLength={TOKEN_NAME_MAX} value={comment} onChange={(e) => setComment(e.target.value)} autoFocus /></Field>

      <div>
        <div className="mb-1 text-[13px] font-semibold">Permissions</div>
        {broad && (
          <p className="mb-2 text-[13px] text-[var(--warn)]">
            {token.legacy ? "This token has legacy full access." : "This token has all permissions of its owner."} Tick the permissions it should keep to narrow it. Leave everything unticked to keep it as it is.
          </p>
        )}
        <ScopePicker catalog={catalog} byId={byId} selected={selected} onChange={setSelected}
          blockedReason={(scope) => (broad || have.has(scope.id) ? null : "This token does not have this permission. Rotate it or generate a new token to widen it.")} />
      </div>

      <Field label={left === null ? "Give it an expiry (days)" : "Shorten its life (days from now)"}
        hint={left === null ? "This token never expires. Leave empty to keep it that way." : `Expires in ${left} ${left === 1 ? "day" : "days"}. Leave empty to keep the current expiry.`}>
        <input className={`${inputCls} w-40`} type="number" min={1} value={days} onChange={(e) => setDays(e.target.value)} />
      </Field>

      <LimitsFields value={limits} onChange={setLimits} rateClasses={rateClasses} environmentChoices={token.environments.length > 0 ? token.environments : null}
        ipHint={token.ip_allowlist.length > 0 ? "One address or CIDR range per line. Remove addresses or use narrower ranges. You cannot allow more addresses than before." : "One address or CIDR range per line. Leave empty to allow any address."}
        environmentHint={token.environments.length > 0 ? "Untick environments to remove them. You cannot add environments." : "Tick the environments this token is limited to. Leave all unticked to allow every environment."} />
      {error && <DialogError>{error}</DialogError>}
      {problem && <p role="alert" className="text-xs text-[var(--err)]">{problem}</p>}
    </Modal>
  );
}
