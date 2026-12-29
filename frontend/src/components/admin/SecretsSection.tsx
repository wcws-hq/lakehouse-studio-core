// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, KeyRound, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { API, api } from "@/app/lib";
import { Badge, Chip, copyText, IconButton, Spinner, toast } from "@/components/shell";
import { Btn, ConfirmDialog, DialogError, Empty, ErrorBanner, Field, inputCls, Modal, useFetch } from "./ui";
import { Section } from "./SettingsShell";
import { expiryState, relativeTime } from "./tokens/scopes";

export type OAuthSecret = {
  id: string;
  suffix: string;
  client_id: string;
  created_at: string;
  created_by: string;
  expires_at: string;
  last_used_at: string | null;
  last_used_ip: string | null;
  status: "ACTIVE" | "EXPIRED";
};
type SecretList = { client_id: string; max_secrets: number; default_lifetime_days: number; items: OAuthSecret[] };
type NewSecret = OAuthSecret & { secret: string };

const MAX_DAYS = 730;
const LIFETIME_CHOICES = [30, 90, 365, MAX_DAYS];
const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

function lifetimeProblem(text: string): string | null {
  const days = text.trim() === "" ? NaN : Number(text);
  if (!Number.isInteger(days) || days < 1) return "Enter a whole number of days, at least 1.";
  if (days > MAX_DAYS) return `The longest lifetime is ${MAX_DAYS} days.`;
  return null;
}

function CopyField({ label, value, autoFocus }: { label: string; value: string; autoFocus?: boolean }) {
  return (
    <div className="flex items-center gap-2">
      <input readOnly aria-label={label} value={value} className="mono h-8 min-w-0 flex-1 rounded-[4px] border border-[var(--border)] bg-[var(--panel)] px-3 text-[13px] outline-none focus:border-[var(--accent)]"
        onFocus={(e) => e.currentTarget.select()} />
      <Btn variant="primary" autoFocus={autoFocus} aria-label={`Copy ${label.toLowerCase()}`} onClick={() => void copyText(value, label)}><Copy size={14} />Copy</Btn>
    </div>
  );
}

/** Shows a new secret once. It closes only on Done, Escape or the close button, never by a stray click outside. */
function SecretDialog({ secret, onClose }: { secret: NewSecret; onClose: () => void }) {
  return (
    <Modal title="Secret created" width={600} dismissOnBackdrop={false} onClose={onClose} footer={<Btn variant="primary" onClick={onClose}>Done</Btn>}>
      <div role="alert" className="rounded-[4px] border border-[var(--warn)] px-3 py-2 text-[13px] text-[var(--warn)]">
        Copy the secret now, it will not be shown again. Only a hash is stored, so a lost secret cannot be recovered. Create a new one instead.
      </div>
      <Field label="Client ID"><CopyField label="Client ID" value={secret.client_id} /></Field>
      <Field label="Secret"><CopyField label="Secret" value={secret.secret} autoFocus /></Field>
      <div className="text-[13px] text-[var(--muted)]">
        Exchange them for a one-hour access token with <span className="mono">POST {API}/oidc/v1/token</span> (grant_type=client_credentials, HTTP Basic). Expires {day(secret.expires_at)}.
      </div>
    </Modal>
  );
}

function CreateDialog({ path, initialDays, onClose, onCreated }: { path: string; initialDays: number; onClose: () => void; onCreated: (s: NewSecret) => void }) {
  const [days, setDays] = useState(String(initialDays));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const labelId = useId();
  const problem = lifetimeProblem(days);

  async function create() {
    if (busy || problem) return;
    setBusy(true);
    setError(null);
    try {
      onCreated(await api<NewSecret>(path, { method: "POST", body: JSON.stringify({ lifetime_days: Number(days) }), quiet: true }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <Modal title="Generate secret" width={520} dismissOnBackdrop={false} onClose={onClose}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" loading={busy} disabled={problem !== null} onClick={() => void create()}>Generate</Btn></>}>
      <div>
        <div className="mb-1 text-[13px] font-semibold" id={labelId}>Lifetime</div>
        <div role="group" aria-labelledby={labelId} className="flex flex-wrap gap-2">
          {LIFETIME_CHOICES.map((d) => <Chip key={d} selected={days === String(d)} onClick={() => setDays(String(d))}>{d} days</Chip>)}
        </div>
        <label className="mt-2 flex items-center gap-2 text-[13px]">
          <span>Days</span>
          <input className={`${inputCls} w-28`} type="number" inputMode="numeric" min={1} max={MAX_DAYS} value={days} aria-label="Lifetime in days" aria-invalid={problem !== null}
            onChange={(e) => setDays(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void create(); }} />
          <span className="text-[var(--muted)]">1 to {MAX_DAYS}</span>
        </label>
        {problem && <p role="status" className="mt-1 text-xs text-[var(--err)]">{problem}</p>}
      </div>
      <p className="text-[13px] text-[var(--muted)]">The secret acts as this service principal with the access it has now. It is shown once, after you generate it.</p>
      {error && <DialogError>{error}</DialogError>}
    </Modal>
  );
}

function When({ secret }: { secret: OAuthSecret }) {
  const state = expiryState({ expires_at: secret.expires_at, expired: secret.status === "EXPIRED" });
  return (
    <div>
      {state === "expired" ? <Badge tone="err">Expired</Badge> : state === "soon" ? <Badge tone="warn">Expires soon</Badge> : null}
      <div>{state === "expired" ? `Expired ${relativeTime(secret.expires_at)}` : `Expires ${relativeTime(secret.expires_at)}`}</div>
      <div className="text-xs text-[var(--muted)]">{day(secret.expires_at)}</div>
    </div>
  );
}

function Row({ secret, onRevoke }: { secret: OAuthSecret; onRevoke: () => void }) {
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-2 border-b border-[var(--divider)] py-3 text-[13px] last:border-b-0 sm:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-start">
      <div className="min-w-0">
        <div className="mono">dose...{secret.suffix}</div>
        <div className="text-xs text-[var(--muted)] [overflow-wrap:anywhere]">Created {day(secret.created_at)} by {secret.created_by || "unknown"}</div>
      </div>
      <div className="col-start-2 row-start-1 sm:col-start-4"><IconButton label={`Revoke secret ending ${secret.suffix}`} icon={<Trash2 />} className="hover:text-[var(--err)]" onClick={onRevoke} /></div>
      <When secret={secret} />
      <div className="col-start-1 sm:col-start-3">
        {secret.last_used_at
          ? <><div title={new Date(secret.last_used_at).toLocaleString()}>Used {relativeTime(secret.last_used_at)}</div>{secret.last_used_ip && <div className="mono text-xs text-[var(--muted)]">{secret.last_used_ip}</div>}</>
          : <span className="text-[var(--muted)]">Never used</span>}
      </div>
    </li>
  );
}

/** OAuth secrets of a service principal: list, generate (shown once) and revoke. The caller shows it only to people who may manage the service principal. */
export function SecretsSection({ principalId, active }: { principalId: string; active: boolean }) {
  const path = `/api/settings/service-principals/${principalId}/secrets`;
  const secrets = useFetch<SecretList>(path);
  const policy = useFetch<{ enabled: boolean }>("/api/settings/token-policy");
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<OAuthSecret | null>(null);
  const [shown, setShown] = useState<NewSecret | null>(null);

  const data = secrets.data;
  const activeCount = (data?.items ?? []).filter((s) => s.status === "ACTIVE").length;
  const full = data !== null && activeCount >= data.max_secrets;
  const blocked = !active ? "This service principal is inactive."
    : policy.data && !policy.data.enabled ? "Access tokens are turned off in the token policy."
    : full ? `A service principal can have ${data?.max_secrets} active secrets. Revoke one first.`
    : undefined;

  return (
    <Section title="OAuth secrets" icon={<KeyRound />} hue="cyan" bare
      description="A script or pipeline signs in as this service principal with its client ID and a secret, and receives access tokens that last one hour.">
      {secrets.error && <ErrorBanner onRetry={secrets.reload}>{secrets.error}</ErrorBanner>}
      {blocked && <div role="status" className="mb-3 rounded-[4px] border border-[var(--warn)] px-3 py-2 text-[13px] text-[var(--warn)]">{blocked}</div>}
      {data && (
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          <span className="text-[13px] font-semibold">Client ID</span>
          <span className="mono min-w-0 break-all text-[12px]">{data.client_id}</span>
          <Btn size="sm" icon={<Copy />} aria-label="Copy client ID" onClick={() => void copyText(data.client_id, "Client ID")}>Copy</Btn>
          <div className="ml-auto flex items-center gap-3">
            <span className="text-xs text-[var(--muted)]">{activeCount} of {data.max_secrets} active</span>
            <Btn variant="primary" disabled={!!blocked} title={blocked} onClick={() => setCreating(true)}>Generate secret</Btn>
          </div>
        </div>
      )}
      {!data && !secrets.error && <div className="flex justify-center py-10"><Spinner size={20} /></div>}
      {data && data.items.length === 0 && <Empty icon={<KeyRound size={32} />}>No secrets yet. Generate one to let a script or pipeline sign in as this service principal.</Empty>}
      {data && data.items.length > 0 && (
        <ul className="rounded-lg border border-[var(--line)] bg-[var(--panel)] px-4" aria-label="OAuth secrets">
          {data.items.map((s) => <Row key={s.id} secret={s} onRevoke={() => setRevoking(s)} />)}
        </ul>
      )}
      {creating && data && (
        <CreateDialog path={path} initialDays={data.default_lifetime_days} onClose={() => setCreating(false)}
          onCreated={(s) => { setCreating(false); setShown(s); toast.success("Secret created"); secrets.reload(); }} />
      )}
      {shown && <SecretDialog secret={shown} onClose={() => setShown(null)} />}
      {revoking && (
        <ConfirmDialog title="Revoke secret" confirmLabel="Revoke" danger onClose={() => setRevoking(null)}
          body={<>Revoke the secret ending <span className="mono">{revoking.suffix}</span>? Clients using it are rejected from now on, and the access tokens it issued stop working at once. This cannot be undone.</>}
          onConfirm={async () => { await api(`${path}/${revoking.id}`, { method: "DELETE" }); toast.success("Secret revoked"); secrets.reload(); }} />
      )}
    </Section>
  );
}
