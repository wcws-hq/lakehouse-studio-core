// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { CopyField } from "@/components/compute/ui";
import { useFetch } from "@/components/admin/ui";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { ConnectState, Credential, CredentialKind, Issued, Profile } from "./types";
import { connectionStrings } from "./strings";
import { useAction } from "./useAction";

const NAME_PATTERN = /^[a-z][a-z0-9_]{1,39}$/;
const MINUTES_PER_DAY = 24 * 60;
const TOKEN_LIFETIMES = [
  { value: "15", label: "15 minutes" }, { value: "60", label: "1 hour" }, { value: "480", label: "8 hours" },
  { value: String(MINUTES_PER_DAY), label: "1 day" }, { value: String(7 * MINUTES_PER_DAY), label: "7 days" }, { value: String(30 * MINUTES_PER_DAY), label: "30 days" },
];
const PASSWORD_LIFETIMES = [
  { value: "0", label: "No expiry" }, { value: String(30 * MINUTES_PER_DAY), label: "30 days" }, { value: String(90 * MINUTES_PER_DAY), label: "90 days" },
  { value: String(365 * MINUTES_PER_DAY), label: "1 year" },
];
const PROFILES: { value: Profile; label: string; description: string }[] = [
  { value: "read_only", label: "Read only", description: "Select rows in the chosen schemas." },
  { value: "read_write", label: "Read and write", description: "Select, insert, update and delete in the chosen schemas. No schema changes." },
];

/** One address or network per line, or separated by commas. */
function parseAddresses(text: string): string[] {
  return text.split(/[\s,]+/).map((a) => a.trim()).filter(Boolean);
}

function AddressField({ value, onChange, myAddress, max }: { value: string; onChange: (v: string) => void; myAddress: string | null; max: number }) {
  const has = myAddress ? parseAddresses(value).includes(myAddress) : true;
  return (
    <Field label="Allowed addresses" hint={`One address or network (for example 203.0.113.0/24) per line, at most ${max}. Leave it empty to accept any address that can reach the endpoint.`}>
      <div className="flex flex-col gap-2">
        <TextArea value={value} onChange={(e) => onChange(e.target.value)} rows={3} spellCheck={false} aria-label="Allowed addresses" placeholder="203.0.113.0/24" />
        {myAddress && <Button size="sm" className="self-start" disabled={has} onClick={() => onChange(value.trim() ? `${value.trim()}\n${myAddress}` : myAddress)}>Use my address ({myAddress})</Button>}
      </div>
    </Field>
  );
}

export function CreateCredentialDialog({ state, onClose, onIssued }: { state: ConnectState; onClose: () => void; onIssued: (issued: Issued) => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const policy = state.policy;
  const [name, setName] = useState("");
  const [kind, setKind] = useState<CredentialKind>("password");
  const [lifetime, setLifetime] = useState("0");
  const [profile, setProfile] = useState<Profile>("read_only");
  const [database, setDatabase] = useState(state.connection.database ?? "");
  const [schemas, setSchemas] = useState<string[]>([]);
  const [addresses, setAddresses] = useState("");
  const [limit, setLimit] = useState(String(policy.default_connection_limit));
  const [own, setOwn] = useState(false);
  const [password, setPassword] = useState("");
  const dbs = useFetch<{ databases: { name: string }[] }>(`/api/lakebase/${lb.ref}/databases`);
  const found = useFetch<{ database: string; schemas: { name: string }[] }>(database ? `/api/lakebase/${lb.ref}/databases/${encodeURIComponent(database)}/schemas` : null);
  const foundSchemas = found.data?.database === database ? found.data.schemas : null; // the answer on screen may belong to the database picked before
  const nameBad = name !== "" && !NAME_PATTERN.test(name);
  const list = parseAddresses(addresses);
  const limitNumber = Number(limit);
  const limitBad = !Number.isInteger(limitNumber) || limitNumber < 1 || limitNumber > policy.max_connection_limit;
  const lifetimes = kind === "token" ? TOKEN_LIFETIMES : PASSWORD_LIFETIMES;
  const ready = NAME_PATTERN.test(name) && database !== "" && schemas.length > 0 && !limitBad && list.length <= policy.max_addresses && (!own || password.length >= policy.min_password_length);

  const pickKind = (k: CredentialKind) => { setKind(k); setLifetime(k === "token" ? "60" : "0"); };
  const toggleSchema = (s: string) => setSchemas((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]));
  const submit = () => void run("create", async () => {
    const minutes = Number(lifetime);
    const issued = await api<Issued>(`/api/lakebase/${lb.ref}/connect/credentials`, {
      method: "POST",
      body: JSON.stringify({ name, kind, profile, database, schemas, allowed_addresses: list, connection_limit: limitNumber, lifetime_minutes: minutes > 0 ? minutes : null, password: own ? password : null }),
    });
    if (issued.created === false) toast.info(`A credential named ${name} already exists. Nothing was changed.`);
    else onIssued(issued);
    onClose();
  });

  return (
    <Dialog title="New database credential" width={600} onClose={onClose} description="A login for one database. The password is shown once, right after you create it."
      footer={<><Button onClick={onClose} disabled={busy !== null}>Cancel</Button><Button variant="primary" disabled={!ready} loading={busy === "create"} onClick={submit}>Create credential</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Name" required error={nameBad ? "Use 2 to 40 lower-case letters, digits and underscores, starting with a letter." : undefined}
          hint={name && !nameBad ? <>The database user will be <span className="mono">lbu_{name}</span>.</> : "For example analytics_app."}>
          <Input value={name} onChange={(e) => setName(e.target.value.toLowerCase())} invalid={nameBad} maxLength={40} autoComplete="off" spellCheck={false} aria-label="Name" />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Kind" hint={kind === "token" ? "A short-lived password for a script or a session. It stops working when the time is up." : "A password for an application. It may have an expiry."}>
            <Select aria-label="Kind" value={kind} onChange={pickKind} options={[{ value: "password", label: "Password" }, { value: "token", label: "Token (short-lived)" }]} />
          </Field>
          <Field label={kind === "token" ? "Valid for" : "Expires"}>
            <Select aria-label="Lifetime" value={lifetime} onChange={setLifetime} options={lifetimes} />
          </Field>
        </div>
        <Field label="Access">
          <Select aria-label="Access" value={profile} onChange={setProfile} options={PROFILES} />
        </Field>
        <Field label="Database" required error={dbs.error ?? undefined}>
          <Select aria-label="Database" value={database} onChange={(d) => { setDatabase(d); setSchemas([]); }} placeholder={dbs.data ? "Choose a database" : "Loading databases"}
            options={(dbs.data?.databases ?? []).map((d) => ({ value: d.name, label: d.name }))} />
        </Field>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1 font-medium">Schemas</legend>
          <FetchNotice error={found.error} stale={false} what="the schemas" onRetry={found.reload} />
          {!foundSchemas && !found.error && <span className="text-[var(--muted)]">Loading schemas</span>}
          {foundSchemas?.length === 0 && <span className="text-[var(--muted)]">This database has no schemas.</span>}
          <div className="flex flex-wrap gap-x-4 gap-y-1.5">
            {foundSchemas?.map((s) => (
              <label key={s.name} className="flex cursor-pointer items-center gap-2">
                <input type="checkbox" checked={schemas.includes(s.name)} onChange={() => toggleSchema(s.name)} className="size-4 accent-[var(--accent)]" />
                <span className="mono">{s.name}</span>
              </label>
            ))}
          </div>
          <span className="text-[12px] text-[var(--muted)]">The credential sees only these schemas of this database and nothing in any other database.</span>
        </fieldset>
        <AddressField value={addresses} onChange={setAddresses} myAddress={state.your_address} max={policy.max_addresses} />
        <Field label="Connection limit" error={limitBad ? `A whole number from 1 to ${policy.max_connection_limit}.` : undefined} hint="The most database connections this credential may hold at once.">
          <Input value={limit} onChange={(e) => setLimit(e.target.value)} invalid={limitBad} inputMode="numeric" wrapperClassName="w-[120px]" aria-label="Connection limit" />
        </Field>
        <div className="flex flex-col gap-2">
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={own} onChange={(e) => setOwn(e.target.checked)} className="size-4 accent-[var(--accent)]" />
            <span>Choose the password myself instead of generating one</span>
          </label>
          {own && (
            <Field hint={`At least ${policy.min_password_length} characters, printable ASCII without spaces, and not easy to guess. A generated password is stronger.`}>
              <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" aria-label="Password" />
            </Field>
          )}
        </div>
      </div>
    </Dialog>
  );
}

/** The one time a password is shown. Closing the dialog is the only way to leave it. */
export function RevealDialog({ issued, state, title, onClose }: { issued: Issued; state: ConnectState; title: string; onClose: () => void }) {
  const c = issued.credential;
  const secret = issued.secret ?? "";
  const strings = useMemo(() => connectionStrings({ host: state.connection.host, port: state.connection.port, database: c.database, user: c.role, sslmode: state.connection.sslmode, password: secret }), [state, c, secret]);
  return (
    <Dialog title={title} width={620} onClose={onClose} dismissOnBackdrop={false} footer={<Button variant="primary" onClick={onClose}>I have saved the password</Button>}>
      <div className="flex flex-col gap-4">
        <Notice tone="warn">This is the only time the password is shown. Copy it now and keep it somewhere safe. If you lose it, rotate the credential to get a new one.</Notice>
        <CopyField label="User" noun="user name" value={c.role} />
        <CopyField label="Password" noun="password" value={secret} />
        {c.expires_at && <div className="text-[13px] text-[var(--muted)]">It stops working at {new Date(c.expires_at).toLocaleString()}.</div>}
        {!issued.pooler_synced && <Notice tone="warn">The endpoint has not picked this credential up yet. It will within a few seconds; try again if the first connection is refused.</Notice>}
        <CopyField label="Connection string (psql, psycopg)" noun="connection string" value={strings.find((s) => s.key === "psycopg")?.value ?? ""} multiline />
        <CopyField label="SQLAlchemy" noun="SQLAlchemy URL" value={strings.find((s) => s.key === "sqlalchemy")?.value ?? ""} />
      </div>
    </Dialog>
  );
}

export function AllowListDialog({ credential, state, onClose, onSaved }: { credential: Credential; state: ConnectState; onClose: () => void; onSaved: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [text, setText] = useState(credential.allowed_addresses.join("\n"));
  const list = parseAddresses(text);
  const tooMany = list.length > state.policy.max_addresses;
  const save = () => void run("allow", async () => {
    await api(`/api/lakebase/${lb.ref}/connect/credentials/${encodeURIComponent(credential.name)}`, { method: "PATCH", body: JSON.stringify({ allowed_addresses: list }) });
    toast.success("Allowed addresses saved.");
    onSaved();
    onClose();
  });
  return (
    <Dialog title={`Allowed addresses for ${credential.name}`} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy !== null}>Cancel</Button><Button variant="primary" disabled={tooMany} loading={busy === "allow"} onClick={save}>Save</Button></>}>
      <div className="flex flex-col gap-3">
        <AddressField value={text} onChange={setText} myAddress={state.your_address} max={state.policy.max_addresses} />
        <span className="text-[12px] text-[var(--muted)]">Connections from an address that is no longer allowed are closed straight away.</span>
      </div>
    </Dialog>
  );
}
