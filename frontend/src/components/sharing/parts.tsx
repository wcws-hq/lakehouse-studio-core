// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge } from "@/components/shell";
import { ago, fmtStamp } from "@/components/catalog/api";
import type { TokenState } from "./api";

/** Token state of a recipient at a glance: a credential nobody downloaded yet is "Pending activation" (or "Link expired"); the expiry or revocation time is in the tooltip. */
export function TokenBadge({ token }: { token: TokenState }) {
  if (token.status === "none") return <Badge>No token</Badge>;
  const act = token.activation;
  if (token.status === "active" && act?.state === "pending") return <span title={`The recipient has not opened the activation link yet. It works until ${fmtStamp(act.expires_at)}.`}><Badge tone="warn" dot>Pending activation</Badge></span>;
  if (token.status === "active" && act?.state === "expired") return <span title={`The activation link expired ${fmtStamp(act.expires_at)} before it was opened. Re-issue it.`}><Badge tone="err" dot>Link expired</Badge></span>;
  const base = token.status === "active"
    ? token.expires_at ? `Expires ${fmtStamp(token.expires_at)}` : "Never expires"
    : token.status === "expired" ? `Expired ${fmtStamp(token.expires_at)}` : "Revoked";
  const how = act?.state === "activated" ? ` Credential downloaded ${fmtStamp(act.activated_at)}.` : act?.state === "legacy" ? " Issued before activation links existed." : "";
  const title = `${base}.${how}${token.rotated ? ` An earlier token still works ${token.rotated.expires_at ? `until ${fmtStamp(token.rotated.expires_at)}` : "until it is revoked"}.` : ""}`;
  return <span title={title}><Badge tone={token.status === "active" ? "ok" : "err"} dot>{token.status === "active" ? "Activated" : token.status === "expired" ? "Expired" : "Revoked"}</Badge></span>;
}

export function expiryText(token: TokenState): string {
  if (token.status === "none") return "";
  const act = token.activation;
  if (token.status === "active" && act?.state === "pending") return `Link expires ${fmtStamp(act.expires_at)}`;
  if (token.status === "active" && act?.state === "expired") return `Link expired ${ago(act.expires_at ?? "")}`;
  const own = !token.expires_at ? "Never" : token.status === "expired" ? `Expired ${ago(token.expires_at)}` : fmtStamp(token.expires_at);
  return token.rotated ? `${own}. Earlier token ${token.rotated.expires_at ? `until ${fmtStamp(token.rotated.expires_at)}` : "until revoked"}` : own;
}

/** Whether the recipient's activation link can be re-issued: it was never opened. */
export function canReissue(token: TokenState): boolean {
  return token.status === "active" && (token.activation?.state === "pending" || token.activation?.state === "expired");
}

export function Mono({ children }: { children: string }) {
  return <code className="max-w-full break-all rounded bg-[var(--tag-bg)] px-1.5 py-0.5 font-mono text-[12px]">{children}</code>;
}
