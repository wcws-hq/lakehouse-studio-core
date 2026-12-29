// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { Badge, IconButton, Spinner, Tooltip } from "@/components/shell";
import { Empty, rowCls, td, th } from "../ui";
import { ScopeSummary } from "./ScopeSummary";
import { expiryState, relativeTime, type ScopeCatalog, type ScopeDef, type Token } from "./scopes";

type Props = {
  /** Null while loading. */
  tokens: Token[] | null;
  catalog: ScopeCatalog | null;
  byId: Map<string, ScopeDef>;
  showOwner: boolean;
  onEdit: (t: Token) => void;
  onRotate: (t: Token) => void;
  onRevoke: (t: Token) => void;
};

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

function Expiry({ token }: { token: Token }) {
  const state = expiryState(token);
  if (!token.expires_at) return <Badge tone="warn">No expiry</Badge>;
  return (
    <div>
      {state === "expired" && <Badge tone="err">Expired</Badge>}
      {state === "soon" && <Badge tone="warn">Expires soon</Badge>}
      <div>{state === "expired" ? relativeTime(token.expires_at) : `Expires ${relativeTime(token.expires_at)}`}</div>
      <div className="text-xs text-[var(--muted)]">{day(token.expires_at)}</div>
    </div>
  );
}

function Restrictions({ token }: { token: Token }) {
  const ips = token.ip_allowlist;
  const envs = token.environments;
  if (ips.length === 0 && envs.length === 0 && token.rate_class === "standard") return <span className="text-[var(--muted)]">None</span>;
  return (
    <ul className="space-y-0.5 text-xs">
      <li>{envs.length === 0 ? <span className="text-[var(--muted)]">All environments</span> : <>Environments: <span className="mono">{envs.join(", ")}</span></>}</li>
      <li>
        {ips.length === 0 ? <span className="text-[var(--muted)]">Any address</span> : (
          <Tooltip label={ips.join(", ")} side="top"><span tabIndex={0} className="cursor-default underline decoration-dotted">{ips.length} IP {ips.length === 1 ? "range" : "ranges"}</span></Tooltip>
        )}
      </li>
      {token.rate_class !== "standard" && <li>Rate limit: {token.rate_class}</li>}
    </ul>
  );
}

/** Tokens with what each may do, when it expires, when it was last used, where it works and the edit, rotate and revoke actions. */
export function TokenList({ tokens, catalog, byId, showOwner, onEdit, onRotate, onRevoke }: Props) {
  if (tokens === null) return <div className="flex justify-center py-12"><Spinner size={20} /></div>;
  if (tokens.length === 0) return <Empty icon={<KeyRound size={32} />}>No tokens yet. Generate one to call the API from a script or a pipeline.</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full">
        <thead><tr>
          <th className={th}>Token</th><th className={th}>Permissions</th><th className={th}>Expiry</th><th className={th}>Last used</th><th className={th}>Restrictions</th>
          <th className={th}><span className="sr-only">Actions</span></th>
        </tr></thead>
        <tbody>
          {tokens.map((t) => (
            <tr key={t.id} className={`${rowCls} align-top`}>
              <td className={td}>
                <div className="mono">{t.prefix}...</div>
                <div className="[overflow-wrap:anywhere]">{t.comment || <span className="text-[var(--muted)]">No name</span>}</div>
                {showOwner && <div className="text-xs text-[var(--muted)]">{t.owner}</div>}
              </td>
              <td className={td}><ScopeSummary token={t} catalog={catalog} byId={byId} onRotate={() => onRotate(t)} /></td>
              <td className={td}><Expiry token={t} /></td>
              <td className={td}>
                {t.last_used_at ? (
                  <><div title={new Date(t.last_used_at).toLocaleString()}>{relativeTime(t.last_used_at)}</div>{t.last_used_ip && <div className="mono text-xs text-[var(--muted)]">{t.last_used_ip}</div>}</>
                ) : <span className="text-[var(--muted)]">Never used</span>}
              </td>
              <td className={td}><Restrictions token={t} /></td>
              <td className={`${td} whitespace-nowrap text-right`}>
                <IconButton label={`Edit scopes of ${t.prefix}`} icon={<Pencil />} onClick={() => onEdit(t)} />
                <IconButton label={`Rotate ${t.prefix}`} icon={<RefreshCw />} onClick={() => onRotate(t)} />
                <IconButton label={`Revoke ${t.prefix}`} icon={<Trash2 />} className="hover:text-[var(--err)]" onClick={() => onRevoke(t)} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
