// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { KeyRound, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { CopyField, Panel, Rows } from "@/components/compute/ui";
import { useAction } from "../connect/useAction";
import { NEEDS_MANAGE, useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import TypedConfirm from "../TypedConfirm";
import type { Connection, ReplicationStatus, RoleIssued } from "./types";

/** The password is shown once. It is stored nowhere, so closing this dialog is final. */
function PasswordDialog({ issued, onClose }: { issued: RoleIssued; onClose: () => void }) {
  return (
    <Dialog title={issued.created ? "Replication login created" : "New password"} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>I saved it</Button>}>
      <div className="flex flex-col gap-3">
        <p>Copy the password now. It is not shown again and not stored here, so a lost one means asking for a new one, which ends the sessions of the old one.</p>
        <CopyField label={`Password of ${issued.role}`} noun="password" value={issued.password} />
        <Notice tone="info">Put it in a password file on the subscribing server, never in the connection string: PostgreSQL keeps a connection string in plain text in its catalog and in its backups.</Notice>
      </div>
    </Dialog>
  );
}

/** The login a subscriber uses, and the statement to start from. Only a subscriber on this machine, or behind a tunnel, can reach the server with it. */
export default function LoginPanel({ database, status, onChanged }: { database: string; status: ReplicationStatus | null; onChanged: () => void }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const conn = useFetch<Connection>(status?.available ? `/api/lakebase/${lb.ref}/replication/connection?database=${encodeURIComponent(database)}` : null);
  const [issued, setIssued] = useState<RoleIssued | null>(null);
  const [drop, setDrop] = useState(false);
  const role = status?.role;

  const issue = () => void run("issue", async () => {
    setIssued(await api<RoleIssued>(`/api/lakebase/${lb.ref}/replication/role`, { method: "POST" }));
    onChanged();
  });

  return (
    <Panel title="Subscriber login" description="The database login a subscribing server uses. It can replicate and read, and it cannot change anything."
      actions={<div className="flex gap-2">
        <Button icon={<KeyRound />} loading={busy === "issue"} disabled={!lb.canManage || !status?.available || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={issue}>{role?.exists ? "New password" : "Create login"}</Button>
        {role?.exists && <Button variant="danger" icon={<Trash2 />} disabled={!lb.canManage || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDrop(true)}>Drop login</Button>}
      </div>}>
      <FetchNotice error={conn.error} stale={conn.data != null} what="the connection details" onRetry={conn.reload} />
      {status?.available && (
        <div className="flex flex-col gap-3">
          <Rows rows={[["Login", <span key="l" className="mono">{role?.name ?? "lakebase_replication"}</span>],
            ["State", role?.exists ? <Badge tone="ok" dot>Exists</Badge> : <Badge tone="neutral">Not created yet</Badge>],
            ["Address for a subscriber on this machine", <span key="a" className="mono">{status.reach.host}:{status.reach.port}</span>]]} />
          {conn.data && <CopyField label="A statement to run on the subscribing server" noun="statement" value={conn.data.sql} multiline />}
        </div>
      )}
      {issued && <PasswordDialog issued={issued} onClose={() => setIssued(null)} />}
      {drop && (
        <TypedConfirm title="Drop the replication login" expected="lakebase_replication" confirmLabel="Drop login" onClose={() => setDrop(false)}
          onConfirm={async () => {
            const out = await api<{ dropped: boolean }>(`/api/lakebase/${lb.ref}/replication/role?confirm=lakebase_replication`, { method: "DELETE" });
            toast.success(out.dropped ? "Replication login dropped" : "The login was already gone");
            onChanged();
          }}>
          Subscribers that use this login stop at once and cannot reconnect. Their data stays where it is.
        </TypedConfirm>
      )}
    </Panel>
  );
}
