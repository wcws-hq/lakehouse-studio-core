// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { CircleCheck, Plus, Search } from "lucide-react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { useAction } from "../connect/useAction";
import { useInstance } from "../context";
import type { SourceCheck, SourceForm } from "./types";

const NAME = /^[a-z][a-z0-9_]{0,39}$/;
const SSL: { value: SourceForm["sslmode"]; label: string; description: string }[] = [
  { value: "require", label: "Require TLS", description: "Encrypted, the certificate is not checked." },
  { value: "verify-full", label: "Verify the server", description: "Encrypted, and the certificate must be valid for the host name (system certificate store)." },
  { value: "verify-ca", label: "Verify the issuer", description: "Encrypted, and the certificate must come from a trusted authority." },
  { value: "prefer", label: "Use TLS when offered", description: "Falls back to a plain connection." },
  { value: "disable", label: "No TLS", description: "Only for a server on this machine or a private network you trust." },
];

function body(f: SourceForm) {
  return { host: f.host.trim(), port: Number(f.port), database: f.database.trim(), user: f.user.trim(), password: f.password, sslmode: f.sslmode };
}

/** Creates a subscription that copies from an external PostgreSQL and follows it. The password is sent once, sealed in the vault and kept in a password file: it never enters the connection string. */
export default function SubscriptionDialog({ database, onDone, onClose }: { database: string; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [name, setName] = useState("");
  const [form, setForm] = useState<SourceForm>({ host: "", port: "5432", database: "", user: "", password: "", sslmode: "require" });
  const [pubs, setPubs] = useState("");
  const [copy, setCopy] = useState(true);
  const [check, setCheck] = useState<SourceCheck | null>(null);
  const set = (patch: Partial<SourceForm>) => { setForm((f) => ({ ...f, ...patch })); setCheck(null); };

  const pubList = pubs.split(/[\s,]+/).filter(Boolean);
  const portBad = !Number.isInteger(Number(form.port)) || Number(form.port) < 1 || Number(form.port) > 65535;
  const nameBad = name !== "" && !NAME.test(name);
  const sourceReady = form.host.trim() !== "" && form.database.trim() !== "" && form.user.trim() !== "" && form.password !== "" && !portBad;
  const ready = sourceReady && NAME.test(name) && pubList.length > 0;

  const test = () => void run("test", async () => {
    setCheck(await api<SourceCheck>(`/api/lakebase/${lb.ref}/replication/source/test`, { method: "POST", body: JSON.stringify({ database, source: body(form), publications: pubList }) }));
  });
  const create = () => void run("create", async () => {
    await api(`/api/lakebase/${lb.ref}/replication/subscriptions`, { method: "POST", body: JSON.stringify({ name, database, source: body(form), publications: pubList, copy_data: copy }) });
    toast.success(`Subscription ${name} created. It copies the tables first, then follows the source.`);
    onDone();
    onClose();
  });

  return (
    <Dialog title="New subscription" description={`Copy from another PostgreSQL into ${database}`} onClose={busy ? () => undefined : onClose} width={640}
      footer={<><Button onClick={onClose} disabled={busy !== null}>Cancel</Button><Button variant="primary" icon={<Plus />} loading={busy === "create"} disabled={!ready || !lb.canManage || busy !== null} onClick={create}>Create subscription</Button></>}>
      <div className="flex flex-col gap-4">
        <Notice tone="info">
          Before you start: the tables must already exist here with the same columns (replication copies rows, not table definitions), and the source needs wal_level logical, a publication
          (CREATE PUBLICATION name FOR TABLE ...) and a role with the REPLICATION attribute. Nothing is created or changed on the source from here.
        </Notice>
        <Field label="Subscription name" hint="Also the name of its slot on the source." error={nameBad ? "Start with a lower-case letter. Use lower-case letters, digits and underscores, 40 at most." : undefined}>
          <Input value={name} invalid={nameBad} onChange={(e) => setName(e.target.value)} autoComplete="off" spellCheck={false} placeholder="migrate_orders" />
        </Field>
        <div className="grid grid-cols-[minmax(0,1fr)_110px] gap-3">
          <Field label="Source host" hint="A name or an address. Private addresses are refused unless an administrator listed them."><Input value={form.host} onChange={(e) => set({ host: e.target.value })} autoComplete="off" spellCheck={false} placeholder="db.example.com" /></Field>
          <Field label="Port" error={portBad ? "1 to 65535" : undefined}><Input value={form.port} invalid={portBad} inputMode="numeric" onChange={(e) => set({ port: e.target.value })} /></Field>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Source database"><Input value={form.database} onChange={(e) => set({ database: e.target.value })} autoComplete="off" spellCheck={false} /></Field>
          <Field label="Source user"><Input value={form.user} onChange={(e) => set({ user: e.target.value })} autoComplete="off" spellCheck={false} /></Field>
        </div>
        <Field label="Password of that user" hint="Sealed in the vault and kept in a private password file. It is never part of the connection string PostgreSQL stores.">
          <Input type="password" value={form.password} onChange={(e) => set({ password: e.target.value })} autoComplete="new-password" />
        </Field>
        <Field label="Connection security"><Select value={form.sslmode} onChange={(v) => set({ sslmode: v })} options={SSL} /></Field>
        <Field label="Publications on the source" hint="Separate with commas or spaces."><Input value={pubs} onChange={(e) => { setPubs(e.target.value); setCheck(null); }} autoComplete="off" spellCheck={false} placeholder="orders_pub" /></Field>
        <Check checked={copy} onChange={setCopy}>Copy the existing rows first (turn off only when the tables already hold the same data)</Check>
        <div className="flex flex-col gap-2">
          <div><Button icon={<Search />} loading={busy === "test"} disabled={!sourceReady || !lb.canManage || busy !== null} onClick={test}>Check the source</Button></div>
          {check && check.problems.map((p) => <Notice key={p} tone="err">{p}</Notice>)}
          {check && check.warnings.map((w) => <Notice key={w} tone="warn">{w}</Notice>)}
          {check?.ok && (
            <Notice tone="ok"><span className="inline-flex items-center gap-1.5"><CircleCheck size={14} aria-hidden />The source answers (PostgreSQL {check.server_version}, wal_level {check.wal_level}) and {check.table_count} published {check.table_count === 1 ? "table is" : "tables are"} ready here.</span></Notice>
          )}
        </div>
      </div>
    </Dialog>
  );
}
