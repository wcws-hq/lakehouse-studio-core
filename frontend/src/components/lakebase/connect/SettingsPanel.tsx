// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Globe, Lock, ShieldCheck } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Field, Input, Select, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import { CopyField, Panel, Rows } from "@/components/compute/ui";
import { useInstance } from "../context";
import TypedConfirm from "../TypedConfirm";
import type { ConnectState, PoolerSettings, PoolMode, TlsMode } from "./types";
import { formatWhen } from "./format";
import { useAction } from "./useAction";

type Numeric = "default_pool_size" | "max_client_conn" | "server_idle_timeout" | "client_idle_timeout" | "query_timeout";
const NUMERIC: { key: Numeric; label: string; hint: string; unit: string }[] = [
  { key: "default_pool_size", label: "Server connections per user and database", hint: "How many PostgreSQL connections one user may use through the pooler.", unit: "connections" },
  { key: "max_client_conn", label: "Most clients at once", hint: "More clients than this are refused.", unit: "clients" },
  { key: "server_idle_timeout", label: "Close idle server connections after", hint: "Frees PostgreSQL connections nobody is using.", unit: "seconds" },
  { key: "client_idle_timeout", label: "Disconnect idle clients after", hint: "0 keeps idle clients connected.", unit: "seconds" },
  { key: "query_timeout", label: "Cancel statements that run longer than", hint: "0 lets statements run as long as they need.", unit: "seconds" },
];
const TLS_OPTIONS: { value: TlsMode; label: string; description: string }[] = [
  { value: "require", label: "Required", description: "Refuse clients that do not use TLS." },
  { value: "prefer", label: "Offered", description: "TLS is available; plain connections work too." },
  { value: "allow", label: "Allowed", description: "Plain connections work; TLS only if the client asks." },
];
const MODE_OPTIONS: { value: PoolMode; label: string; description: string }[] = [
  { value: "transaction", label: "Transaction", description: "Share server connections between transactions. Best for many short-lived clients." },
  { value: "session", label: "Session", description: "One server connection per client for its whole visit. Needed for SET, temporary tables and LISTEN." },
];

function Tuning({ settings, state, onChange }: { settings: PoolerSettings; state: ConnectState; onChange: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const [mode, setMode] = useState(settings.pool_mode);
  const [tlsMode, setTlsMode] = useState(settings.tls_mode);
  const [nums, setNums] = useState<Record<Numeric, string>>(() => Object.fromEntries(NUMERIC.map((n) => [n.key, String(settings[n.key])])) as Record<Numeric, string>);
  const [hosts, setHosts] = useState(settings.hostnames.join(", "));
  const limits = state.policy.limits;
  const bad = (k: Numeric) => { const v = Number(nums[k]); return !Number.isInteger(v) || v < limits[k][0] || v > limits[k][1]; };
  const hostList = hosts.split(/[\s,]+/).filter(Boolean);
  const dirty = mode !== settings.pool_mode || tlsMode !== settings.tls_mode || NUMERIC.some((n) => nums[n.key] !== String(settings[n.key])) || hostList.join(",") !== settings.hostnames.join(",");
  const invalid = NUMERIC.some((n) => bad(n.key));
  const exposed = settings.expose;

  const save = () => void run("save", async () => {
    await api(`/api/lakebase/${lb.ref}/connect/settings`, {
      method: "PUT",
      body: JSON.stringify({ pool_mode: mode, tls_mode: tlsMode, hostnames: hostList, ...Object.fromEntries(NUMERIC.map((n) => [n.key, Number(nums[n.key])])) }),
    });
    toast.success("Settings saved. A running endpoint picked them up without dropping clients.");
    onChange();
  });

  return (
    <Panel title="Pooling and limits" description="Applied to a running endpoint by a reload; open connections are kept."
      actions={<Button variant="primary" disabled={!dirty || invalid} loading={busy === "save"} onClick={save}>Save changes</Button>}>
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="Pooling mode"><Select aria-label="Pooling mode" value={mode} onChange={setMode} options={MODE_OPTIONS} /></Field>
        <Field label="TLS" hint={exposed ? "The endpoint is open to the network, so TLS stays required." : undefined}>
          <Select aria-label="TLS" value={tlsMode} onChange={setTlsMode} options={TLS_OPTIONS} disabled={exposed} />
        </Field>
        {NUMERIC.map((n) => (
          <Field key={n.key} label={n.label} hint={`${n.hint} ${limits[n.key][0]} to ${limits[n.key][1]} ${n.unit}.`} error={bad(n.key) ? `Enter a whole number from ${limits[n.key][0]} to ${limits[n.key][1]}.` : undefined}>
            <Input value={nums[n.key]} inputMode="numeric" invalid={bad(n.key)} onChange={(e) => setNums((cur) => ({ ...cur, [n.key]: e.target.value }))} aria-label={n.label} wrapperClassName="w-[140px]" />
          </Field>
        ))}
        <Field label="Public host names" hint="Names or addresses clients use from outside, added to the certificate. Separate them with commas. The local names are always included.">
          <Input value={hosts} onChange={(e) => setHosts(e.target.value)} placeholder="db.example.com" spellCheck={false} aria-label="Public host names" />
        </Field>
      </div>
    </Panel>
  );
}

function Certificates({ state, onChange }: { state: ConnectState; onChange: () => void }) {
  const lb = useInstance();
  const [dialog, setDialog] = useState<"server" | "ca" | null>(null);
  const tls = state.tls;
  const rotate = (newCa: boolean, confirm: string) => api(`/api/lakebase/${lb.ref}/connect/tls/rotate`, { method: "POST", body: JSON.stringify({ new_ca: newCa, confirm }) }).then(() => {
    toast.success(newCa ? "New CA and certificate issued. Every client needs the new CA file." : "A new server certificate is in use.");
    onChange();
  });
  return (
    <Panel title="Certificates" description="Each instance has its own certificate authority. Clients that verify the server need its CA file."
      actions={tls && <div className="flex flex-wrap gap-2"><Button icon={<ShieldCheck />} onClick={() => setDialog("server")}>Issue new certificate</Button><Button onClick={() => setDialog("ca")}>Replace the CA</Button></div>}>
      {tls ? (
        <Rows rows={[
          ["Server certificate", `Valid until ${formatWhen(tls.server_expires_at)} (${tls.server_days_left} days left). It is renewed on its own before it ends.`],
          ["Names in it", <span key="n" className="mono">127.0.0.1, localhost, ::1{tls.hostnames.filter((h) => !["127.0.0.1", "localhost", "::1"].includes(h)).map((h) => `, ${h}`).join("")}</span>],
          ["CA valid until", formatWhen(tls.ca_expires_at)],
          ["CA fingerprint (SHA-256)", <span key="f" className="mono break-all text-[12px]">{tls.ca_fingerprint_sha256}</span>],
        ]} />
      ) : <span className="text-[var(--muted)]">The certificates are created when the endpoint is first turned on.</span>}
      {dialog === "server" && (
        <ConfirmDialog title="Issue a new server certificate" confirmLabel="Issue certificate" onClose={() => setDialog(null)} onConfirm={() => rotate(false, "")}>
          A new certificate and key replace the current ones and the endpoint reloads them. Clients that trust the CA keep working.
        </ConfirmDialog>
      )}
      {dialog === "ca" && (
        <TypedConfirm title="Replace the certificate authority" expected={lb.id} confirmLabel="Replace the CA" onClose={() => setDialog(null)} onConfirm={() => rotate(true, lb.id)}>
          A new CA and certificate are created. Every client that verifies the server must download the new CA file; until it does, it cannot connect.
        </TypedConfirm>
      )}
    </Panel>
  );
}

function Exposure({ state, settings, onChange }: { state: ConnectState; settings: PoolerSettings; onChange: () => void }) {
  const lb = useInstance();
  const [dialog, setDialog] = useState<"on" | "off" | null>(null);
  const ex = state.exposure;
  if (!ex) return null;
  const set = (expose: boolean, confirm: string) => api(`/api/lakebase/${lb.ref}/connect/exposure`, { method: "POST", body: JSON.stringify({ expose, confirm }) }).then(() => {
    toast.success(expose ? "The endpoint is open to the network." : "The endpoint is back on this machine only.");
    onChange();
  });
  return (
    <Panel title="Network access" description="By default only programs on this machine can connect."
      actions={settings.expose
        ? <Button icon={<Lock />} onClick={() => setDialog("off")}>Close to the network</Button>
        : <Button icon={<Globe />} disabled={ex.blockers.length > 0} onClick={() => setDialog("on")}>Open to the network</Button>}>
      <div className="flex flex-col gap-3">
        <Notice tone="warn">
          Opening this port puts a database login on the network. It is only allowed with TLS required and at least one credential that lists the addresses it may connect from, and you still need a firewall rule that
          lets only those addresses reach the port.
        </Notice>
        <Rows rows={[
          ["Listening on", `${state.connection.exposed ? ex.public_bind : "127.0.0.1"}:${state.connection.port}`],
          ["Server setting", ex.public_bind ? <span key="s"><span className="mono">{ex.public_bind_variable}</span> is set to <span className="mono">{ex.public_bind}</span>.</span>
            : <span key="s"><span className="mono">{ex.public_bind_variable}</span> is not set on the server. Set it to an interface address (for example 0.0.0.0) and restart the application to allow this.</span>],
        ]} />
        {ex.problem && <Notice>{ex.problem}</Notice>}
        {!settings.expose && ex.blockers.length > 0 && (
          <div className="text-[13px]"><div className="font-medium">Not possible yet</div>
            <ul className="mt-1 list-disc pl-5 text-[var(--muted)]">{ex.blockers.map((b) => <li key={b}>{b}</li>)}</ul></div>
        )}
        {(settings.expose || ex.public_bind) && (
          <div className="flex flex-col gap-2">
            <div className="text-[13px] font-medium">Firewall rule (Ubuntu with ufw)</div>
            {ex.firewall.map((line) => <CopyField key={line} noun="firewall rule" value={line} />)}
            <span className="text-[12px] text-[var(--muted)]">One rule per network listed in the allowed addresses of a credential.</span>
          </div>
        )}
      </div>
      {dialog === "on" && (
        <TypedConfirm title="Open the endpoint to the network" expected={lb.id} confirmLabel="Open to the network" onClose={() => setDialog(null)} onConfirm={(typed) => set(true, typed)}>
          The database port will accept connections from other machines. Credentials without allowed addresses still connect from this machine only.
        </TypedConfirm>
      )}
      {dialog === "off" && (
        <ConfirmDialog title="Close the endpoint to the network" confirmLabel="Close it" onClose={() => setDialog(null)} onConfirm={() => set(false, "")}>
          The endpoint moves back to 127.0.0.1 and clients on other machines are disconnected.
        </ConfirmDialog>
      )}
    </Panel>
  );
}

export default function SettingsPanel({ state, onChange }: { state: ConnectState; onChange: () => void }) {
  if (!state.settings) return null;
  return (
    <div className="flex flex-col gap-4">
      <Tuning key={JSON.stringify(state.settings)} settings={state.settings} state={state} onChange={onChange} />
      <Certificates state={state} onChange={onChange} />
      <Exposure state={state} settings={state.settings} onChange={onChange} />
    </div>
  );
}
