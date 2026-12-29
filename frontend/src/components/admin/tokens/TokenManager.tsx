// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { Btn, ConfirmDialog, ErrorBanner, useFetch } from "../ui";
import { EditTokenDialog } from "./EditTokenDialog";
import { RotateDialog } from "./RotateDialog";
import { indexScopes, SCOPES_PATH, type NewToken, type ScopeCatalog, type ScopeDef, type Token } from "./scopes";
import { TokenCreateDialog, type TokenOwner } from "./TokenCreateDialog";
import { TokenList } from "./TokenList";
import { TokenSecretDialog } from "./TokenSecretDialog";

type Props = {
  /** Endpoint that lists the tokens to show. */
  listPath: string;
  /** Collection endpoint for creating, editing, rotating (`/<id>/rotate`) and revoking (`/<id>`). */
  basePath: string;
  /** The signed-in user; null while it loads. */
  me: TokenOwner | null;
  /** Who a new token can be made for. */
  owners: TokenOwner[];
  showOwner?: boolean;
  /** Turns Generate off, with the reason as its tooltip. */
  createBlocked?: string;
  /** Text at the left of the toolbar. */
  intro?: ReactNode;
  /** Extra controls next to the Generate button. */
  toolbar?: ReactNode;
};

function Notice({ children }: { children: ReactNode }) {
  return <div role="status" className="mb-3 rounded-[4px] border border-[var(--warn)] px-3 py-2 text-[13px] text-[var(--warn)]">{children}</div>;
}

/** The token UI shared by personal tokens and service principal tokens: list, generate, edit, rotate and revoke. */
export function TokenManager({ listPath, basePath, me, owners, showOwner = false, createBlocked, intro, toolbar }: Props) {
  const tokens = useFetch<Token[]>(listPath);
  const catalogQ = useFetch<ScopeCatalog>(SCOPES_PATH);
  const catalog = catalogQ.data;
  const policy = catalog?.policy ?? null;
  const byId = useMemo(() => (catalog ? indexScopes(catalog) : new Map<string, ScopeDef>()), [catalog]);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Token | null>(null);
  const [rotating, setRotating] = useState<Token | null>(null);
  const [revoking, setRevoking] = useState<Token | null>(null);
  const [secret, setSecret] = useState<{ token: NewToken; rotated: boolean } | null>(null);

  const legacy = (tokens.data ?? []).filter((t) => t.legacy).length;
  const ready = catalog !== null && policy !== null && me !== null;
  const blocked = createBlocked ?? (policy && !policy.enabled ? "Access tokens are turned off in the token policy." : undefined);

  function issued(token: NewToken, rotated: boolean) {
    setCreating(false);
    setRotating(null);
    setSecret({ token, rotated });
    toast.success(rotated ? "Token rotated" : "Token created");
    tokens.reload();
  }

  return (
    <div>
      {(tokens.error ?? catalogQ.error) && <ErrorBanner onRetry={() => { if (tokens.error) tokens.reload(); if (catalogQ.error) catalogQ.reload(); }}>{tokens.error ?? catalogQ.error}</ErrorBanner>}
      {catalog && !policy && <ErrorBanner>Sign in again to manage tokens.</ErrorBanner>}
      {policy && !policy.enabled && <Notice>Access tokens are turned off in the token policy. Existing tokens are rejected and new ones cannot be generated.</Notice>}
      {legacy > 0 && (
        <Notice>
          {legacy === 1 ? "1 token has" : `${legacy} tokens have`} legacy full access, which cannot be limited.{" "}
          {policy?.disable_legacy ? "The token policy turns legacy tokens off, so they are rejected. " : ""}
          Rotate {legacy === 1 ? "it" : "each one"} to a scoped token that can do only what its client needs.
        </Notice>
      )}
      <div className="flex items-center gap-3 pb-3 pt-2">
        {intro}
        <div className="ml-auto flex items-center gap-4">
          {toolbar}
          <Btn variant="primary" disabled={!ready || !!blocked} title={blocked} onClick={() => setCreating(true)}>Generate new token</Btn>
        </div>
      </div>
      {(tokens.data || !tokens.error) && <TokenList tokens={tokens.data} catalog={catalog} byId={byId} showOwner={showOwner} onEdit={setEditing} onRotate={setRotating} onRevoke={setRevoking} />}

      {ready && creating && (
        <TokenCreateDialog catalog={catalog} policy={policy} byId={byId} me={me} owners={owners} basePath={basePath} onClose={() => setCreating(false)} onCreated={(t) => issued(t, false)} />
      )}
      {ready && editing && (
        <EditTokenDialog token={editing} catalog={catalog} policy={policy} byId={byId} basePath={basePath} onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); toast.success("Token updated"); tokens.reload(); }} />
      )}
      {ready && rotating && (
        <RotateDialog token={rotating} catalog={catalog} policy={policy} byId={byId} meId={me.id} basePath={basePath} onClose={() => setRotating(null)} onRotated={(t) => issued(t, true)} />
      )}
      {secret && <TokenSecretDialog token={secret.token} rotated={secret.rotated} onClose={() => setSecret(null)} />}
      {revoking && (
        <ConfirmDialog title="Revoke token" confirmLabel="Revoke" onClose={() => setRevoking(null)}
          body={<>Revoke <span className="mono">{revoking.prefix}...</span>{showOwner && <> owned by {revoking.owner}</>}? Clients using it are rejected immediately. This cannot be undone.</>}
          onConfirm={async () => { await api(`${basePath}/${revoking.id}`, { method: "DELETE" }); toast.success("Token revoked"); tokens.reload(); }} />
      )}
    </div>
  );
}
