// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Power, PowerOff } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, toast, type BadgeTone } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { CopyField, Panel, Rows } from "@/components/compute/ui";
import { useInstance } from "../context";
import type { ConnectState, EndpointState, PoolMode } from "./types";
import { formatWhen } from "./format";
import { useAction } from "./useAction";

const STATE: Record<EndpointState, { tone: BadgeTone; label: string }> = {
  running: { tone: "ok", label: "Running" },
  stopped: { tone: "neutral", label: "Off" },
  starting: { tone: "info", label: "Starting" },
  failed: { tone: "err", label: "Stopped after errors" },
  unavailable: { tone: "warn", label: "PgBouncer not installed" },
};

const POOLING: Record<PoolMode, string> = {
  transaction: "Transaction pooling: a server connection is lent to a client only while a transaction runs, so many clients share few connections. Settings made with SET, temporary tables, advisory locks and LISTEN do not last from one transaction to the next.",
  session: "Session pooling: a client keeps one server connection until it disconnects, so every session feature works, but each client holds a connection for its whole visit.",
};

const TLS_TEXT = { require: "Required: clients that do not use TLS are refused.", prefer: "Offered: clients may use TLS or not.", allow: "Allowed: TLS works but plain connections are accepted too." } as const;

export default function EndpointPanel({ state, onChange }: { state: ConnectState; onChange: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const s = STATE[state.state];
  const on = state.state === "running" || state.state === "starting";

  const toggle = () => void run("toggle", async () => {
    await api(`/api/lakebase/${lb.ref}/connect/${on ? "disable" : "enable"}`, { method: "POST" });
    toast.success(on ? "The connection endpoint is off." : "The connection endpoint is on.");
    onChange();
    lb.reload();
  });

  return (
    <Panel title="Connection endpoint" description="PgBouncer in front of PostgreSQL: pooling, TLS and per-credential address limits."
      actions={<div className="flex items-center gap-3">
        <Badge tone={s.tone} dot>{s.label}</Badge>
        {state.manager && state.tool.found && (
          <Button variant={on ? "default" : "primary"} icon={on ? <PowerOff /> : <Power />} loading={busy === "toggle"} onClick={toggle}>
            {on ? "Turn off" : "Turn on"}
          </Button>
        )}
      </div>}>
      <div className="flex flex-col gap-4">
        {!state.tool.found && (
          <Notice tone="warn">
            <div>{state.detail}</div>
            {state.tool.install.note && <div className="mt-1 text-[var(--muted)]">{state.tool.install.note}</div>}
          </Notice>
        )}
        {state.state === "failed" && <Notice>{state.detail}{state.last_error ? ` Last error: ${state.last_error}` : ""}</Notice>}
        {state.notes.map((note) => <Notice key={note} tone="info">{note}</Notice>)}
        {state.tool.found && state.state === "stopped" && <Notice tone="info">The endpoint is off, so nobody can connect through it and the credentials below do not work yet. {state.manager ? "Turn it on to start PgBouncer." : "Ask an administrator to turn it on."}</Notice>}
        <div className="grid gap-4 md:grid-cols-2">
          <CopyField label="Address" noun="address" value={`${state.connection.host}:${state.connection.port}`} />
          <CopyField label="Default database" noun="database name" value={state.connection.database ?? "-"} />
        </div>
        <Rows rows={[
          ["Reachable from", state.connection.exposed ? "The network (exposed by an administrator)" : "This machine only (127.0.0.1)"],
          ["Pooling", POOLING[state.connection.pooling_mode]],
          ["TLS", TLS_TEXT[state.connection.tls_mode]],
          ["Certificate", state.tls ? `Valid until ${formatWhen(state.tls.server_expires_at)} (${state.tls.server_days_left} days left). It is renewed automatically before it ends.` : "Created when the endpoint is first turned on."],
          ...(state.tool.version ? [["PgBouncer", state.tool.version] as [string, string]] : []),
        ]} />
      </div>
    </Panel>
  );
}
