// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Button, Dialog } from "@/components/shell";
import { ago, fmtStamp } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { sharing, sharingHref, type Issued, type Recipient, type RecipientDetailData } from "./api";
import { ReissueDialog } from "./RecipientDialogs";
import { canReissue, expiryText, Mono, TokenBadge } from "./parts";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="grid grid-cols-[110px_1fr] gap-3 py-1.5 sm:grid-cols-[150px_1fr]"><dt className="text-[var(--muted)]">{label}</dt><dd className="min-w-0 break-words">{children}</dd></div>;
}

/** What the recipient's credential looks like to the owner: downloaded or not, and when its link ends. */
function credentialText(token: Recipient["token"]): string {
  const a = token.activation;
  if (!a) return "";
  if (a.state === "activated") return `Downloaded ${fmtStamp(a.activated_at)} (${ago(a.activated_at ?? "")}). The link is used up.`;
  if (a.state === "pending") return `Not downloaded yet. The activation link can be opened until ${fmtStamp(a.expires_at)}.`;
  if (a.state === "expired") return `Not downloaded. The activation link expired ${fmtStamp(a.expires_at)}.`;
  if (a.state === "cancelled") return "Not downloaded. The token was revoked or replaced before the link was opened.";
  return "Issued before activation links existed, so it was handed out directly.";
}

/** What a recipient can do right now: token and credential state, address rules and the shares it can read. `onIssued` gets the new activation link after a re-issue. */
export default function RecipientDetail({ id, onClose, onIssued }: { id: string; onClose: () => void; onIssued: (issued: Issued) => void }) {
  const q = useAsync(() => sharing<RecipientDetailData>(`/recipients/${id}`), `sharing-recipient:${id}`);
  const [reissuing, setReissuing] = useState(false);
  return (
    <Dialog title={q.data?.recipient.name ?? "Recipient"} width={600} onClose={onClose} footer={
      q.data && <Button href={sharingHref("activity", { recipient: q.data.recipient.name })} onClick={onClose}>View activity</Button>
    }>
      {q.error ? <div className="flex flex-col items-start gap-3"><ErrorBox message={q.error} /><Button onClick={q.reload}>Retry</Button></div> : !q.data ? <Loading /> : (() => {
        const { recipient, shares } = q.data;
        return (
          <>
            <dl>
              {recipient.comment && <Row label="Comment">{recipient.comment}</Row>}
              <Row label="Token"><span className="inline-flex items-center gap-2"><TokenBadge token={recipient.token} />{recipient.token.hint && <span className="text-[var(--muted)]">ends in <Mono>{recipient.token.hint}</Mono></span>}</span></Row>
              {recipient.token.status !== "none" && <Row label="Credential">
                <p>{credentialText(recipient.token)}</p>
                {canReissue(recipient.token)
                  ? <Button className="mt-2" size="sm" onClick={() => setReissuing(true)}>Re-issue activation link</Button>
                  : recipient.token.status === "active" && <p className="mt-1 text-[var(--muted)]">The link cannot be shown again. To send a new one, rotate the token.</p>}
              </Row>}
              {recipient.token.status !== "none" && <Row label="Token expires">{expiryText(recipient.token)}</Row>}
              <Row label="Token lifetime">{recipient.token_days === null ? "No expiry" : `${recipient.token_days} days`}</Row>
              <Row label="Allowed IP addresses">{recipient.ip_allow.length ? recipient.ip_allow.map((ip) => <span key={ip} className="mr-1.5"><Mono>{ip}</Mono></span>) : "Any address"}</Row>
              <Row label="Last request">{recipient.last_active ? `${fmtStamp(recipient.last_active)} (${ago(recipient.last_active)})` : "Never"}</Row>
              <Row label="Created">{ago(recipient.created_at)} by {recipient.created_by}</Row>
              <Row label="Shares">{shares.length ? <ul>{shares.map((s) => <li key={s.id}><Link href={sharingHref(undefined, { share: s.id })} className="text-[var(--link)] hover:underline" onClick={onClose}>{s.name}</Link></li>)}</ul> : "None yet. Grant access from a share."}</Row>
            </dl>
            {reissuing && <ReissueDialog recipient={recipient} onClose={() => setReissuing(false)} onIssued={onIssued} />}
          </>
        );
      })()}
    </Dialog>
  );
}
