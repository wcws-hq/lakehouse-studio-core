// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { RiskBadge } from "./RiskBadge";
import { expandScopes, highestLevel, PREVIEW_PATH, type PreviewResult, type ScopeCatalog, type ScopeDef } from "./scopes";

const DEBOUNCE_MS = 400;

type Props = {
  catalog: ScopeCatalog;
  byId: Map<string, ScopeDef>;
  /** The ticked scopes, without the ones they imply. */
  selected: string[];
  allPermissions: boolean;
  allowAdmin: boolean;
  /** Owner of the token when it is not the signed-in user. */
  principalId: string | null;
  /** Who the token acts as, for the sentence "It can never do more than ... can". */
  ownerName: string;
};

/** The answer to one request, keyed by the request body so a stale answer is never shown for newer ticks. */
type Answer = { request: string; data: PreviewResult | null; error: string | null };

/** Plain-language summary of a choice plus the server's view of the permissions it would really grant. */
export function EffectivePreview({ catalog, byId, selected, allPermissions, allowAdmin, principalId, ownerName }: Props) {
  const effective = useMemo(() => expandScopes(selected, byId), [selected, byId]);
  const empty = !allPermissions && selected.length === 0;
  const request = useMemo(
    () => (empty ? null : JSON.stringify({ scopes: allPermissions ? [] : selected, all_permissions: allPermissions, allow_admin_scopes: allowAdmin, principal_id: principalId })),
    [empty, selected, allPermissions, allowAdmin, principalId],
  );
  const [answer, setAnswer] = useState<Answer | null>(null);

  useEffect(() => {
    if (request === null) return;
    let alive = true;
    const timer = setTimeout(() => {
      api<PreviewResult>(PREVIEW_PATH, { method: "POST", body: request, quiet: true })
        .then((data) => { if (alive) setAnswer({ request, data, error: null }); })
        .catch((e: Error) => { if (alive) setAnswer({ request, data: null, error: e.message }); });
    }, DEBOUNCE_MS);
    return () => { alive = false; clearTimeout(timer); };
  }, [request]);
  const current = answer !== null && answer.request === request ? answer : null;

  const byArea = useMemo(() => catalog.areas
    .map((area) => ({ area, scopes: catalog.scopes.filter((s) => s.area === area.id && effective.has(s.id)) }))
    .filter((g) => g.scopes.length > 0), [catalog, effective]);
  const level = allPermissions ? "admin" : highestLevel(effective, byId);

  return (
    <section aria-label="What this token can do" className="rounded-[4px] border border-[var(--border)] bg-[var(--panel)] p-3 text-[13px]">
      <div className="flex items-center gap-2">
        <h3 className="font-semibold">What this token can do</h3>
        {!empty && <RiskBadge level={level} />}
      </div>
      {empty ? (
        <p className="mt-1 text-[var(--muted)]">Pick a preset or tick at least one permission to see what the token could do.</p>
      ) : (
        <>
          {allPermissions ? (
            <p className="mt-1">Everything {ownerName} can do, including administrator actions.</p>
          ) : (
            <ul className="mt-1 space-y-0.5">
              {byArea.map(({ area, scopes }) => (
                <li key={area.id}><span className="font-medium">{area.label}:</span> {scopes.map((s) => s.label).join(", ")}.</li>
              ))}
            </ul>
          )}
          <p className="mt-2 text-xs text-[var(--muted)]">It never does more than {ownerName} can, and it cannot create or change tokens.</p>
          <div className="mt-3 border-t pt-2" style={{ borderColor: "var(--border-soft, var(--border))" }} aria-live="polite">
            <div className="font-semibold">Effective permissions</div>
            {request !== null && current === null && <p className="text-[var(--muted)]">Checking...</p>}
            {current?.error && <p role="alert" className="text-[var(--err)]">The preview is unavailable: {current.error}</p>}
            {current?.data && <PreviewDetails data={current.data} />}
          </div>
        </>
      )}
    </section>
  );
}

function PreviewDetails({ data }: { data: PreviewResult }) {
  return (
    <div className="space-y-2">
      {data.permissions.length === 0 ? (
        <p className="text-[var(--muted)]">None of these permissions apply to this account, so the token could not do anything.</p>
      ) : (
        <ul className="flex max-h-24 flex-wrap gap-1 overflow-auto" aria-label="Effective permissions">
          {data.permissions.map((p) => <li key={p} className="mono rounded-[4px] bg-[var(--nav-active)] px-1.5 py-0.5 text-xs">{p}</li>)}
        </ul>
      )}
      {data.not_grantable.length > 0 && (
        <div>
          <div className="font-medium text-[var(--warn)]">Left out</div>
          <ul className="list-disc pl-5 text-xs">
            {data.not_grantable.map((n) => <li key={n.scope}><span className="mono">{n.scope}</span>: {n.reason}</li>)}
          </ul>
        </div>
      )}
      {data.warnings.length > 0 && (
        <ul className="list-disc pl-5 text-xs text-[var(--warn)]">
          {data.warnings.map((w) => <li key={w}>{w}</li>)}
        </ul>
      )}
    </div>
  );
}
