// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Btn, DialogError, Modal } from "../ui";
import { defaultExpiry, ExpiryField, expiryBody, expiryError } from "./ExpiryField";
import { ScopeChooser } from "./ScopeChooser";
import { ALL_PRESET, scopeBody, startingChoice, type NewToken, type ScopeCatalog, type ScopeDef, type Token, type TokenPolicy } from "./scopes";

type Props = {
  token: Token;
  catalog: ScopeCatalog;
  policy: TokenPolicy;
  byId: Map<string, ScopeDef>;
  /** Id of the signed-in user, to tell whether the preview is for someone else. */
  meId: string;
  /** Collection endpoint; the token is rotated with a POST to `<basePath>/<id>/rotate`. */
  basePath: string;
  onClose: () => void;
  onRotated: (token: NewToken) => void;
};

/**
 * Replaces a token's secret and starts a new lifetime. Permissions and restrictions carry over, except for a legacy token,
 * which must be given permissions here: that is how it stops having full access.
 */
export function RotateDialog({ token, catalog, policy, byId, meId, basePath, onClose, onRotated }: Props) {
  const [choice, setChoice] = useState(() => startingChoice(catalog, policy, byId));
  const [expiry, setExpiry] = useState(() => defaultExpiry(catalog, policy));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const problem = !token.legacy || choice.presetId === ALL_PRESET || choice.selected.length > 0 ? expiryError(expiry, policy) : "Pick a preset or tick at least one permission.";

  async function rotate() {
    setBusy(true);
    setError(null);
    const body = token.legacy ? { ...expiryBody(expiry), ...scopeBody(choice) } : { ...expiryBody(expiry), ...(token.risk === "admin" ? { allow_admin_scopes: true } : {}) };
    try {
      onRotated(await api<NewToken>(`${basePath}/${token.id}/rotate`, { method: "POST", body: JSON.stringify(body), quiet: true }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <Modal title={token.legacy ? "Rotate to a scoped token" : "Rotate token"} width={token.legacy ? 760 : 560} dismissOnBackdrop={false} onClose={onClose}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" disabled={busy || problem !== null} onClick={() => void rotate()}>{busy ? "Rotating..." : "Rotate"}</Btn></>}>
      <p className="text-[13px]">
        Rotating <span className="mono">{token.prefix}...</span> issues a new secret and <strong>stops the old one working immediately</strong>. Update every client that uses it.
      </p>
      {token.legacy ? (
        <>
          <p className="text-[13px] text-[var(--warn)]">This token has legacy full access. Choose what the new token may do. It will not have full access unless you pick All permissions.</p>
          <ScopeChooser catalog={catalog} policy={policy} byId={byId} choice={choice} onChange={setChoice}
            principalId={token.principal_id === meId ? null : token.principal_id} ownerName={token.principal_id === meId ? "your account" : token.owner} />
        </>
      ) : (
        <p className="text-[13px] text-[var(--muted)]">
          Permissions and restrictions stay as they are.{token.risk === "admin" && " This token has administrator access, and the new one keeps it."}
        </p>
      )}
      <ExpiryField catalog={catalog} policy={policy} value={expiry} onChange={setExpiry} />
      {error && <DialogError>{error}</DialogError>}
      {problem && <p className="text-xs text-[var(--muted)]">{problem}</p>}
    </Modal>
  );
}
