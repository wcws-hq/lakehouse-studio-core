// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fingerprint } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, fmtTime } from "@/components/admin/ui";
import { Badge, Button, toast } from "@/components/shell";
import { hostEndpoint } from "../hostEndpoint";
import type { Host, HostKey, HostKeyScan } from "../types";
import { Card, Notice, Row, Rows, mono, useAction } from "./shared";

type Role = HostKeyScan["role"];
type Confirm = { kind: "replace"; scan: HostKeyScan } | { kind: "unpin"; role: Role };

const MODE: Record<HostKey["mode"], string> = { manual: "Pinned manually", tofu: "Pinned on first use" };

function RoleKey({ title, endpoint, pinned, scan, changedOnLastTest, busy, onPin, onReplace, onUnpin }: {
  title: string; endpoint: string; pinned: HostKey | null; scan: HostKeyScan | undefined; changedOnLastTest: boolean; busy: boolean;
  onPin: (s: HostKeyScan) => void; onReplace: (s: HostKeyScan) => void; onUnpin: () => void;
}) {
  const changed = pinned !== null && scan?.matches === false;
  return (
    <div className="space-y-3 rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3">
      <div className="flex items-center gap-3">
        <h3 className="font-semibold">{title}</h3>
        <span className="mono text-xs text-[var(--muted)]">{endpoint}</span>
        {pinned ? <Badge tone="ok" dot>Pinned</Badge> : <Badge tone="warn" dot>Not pinned</Badge>}
        {pinned && <Button className="ml-auto" size="sm" variant="danger" disabled={busy} onClick={onUnpin}>Unpin</Button>}
      </div>

      {pinned ? (
        <Rows>
          <Row label="Fingerprint"><span className={mono}>{pinned.fingerprint}</span></Row>
          <Row label="Key type">{pinned.key_type}</Row>
          <Row label="Pinned">{fmtTime(pinned.pinned_at)} by {pinned.pinned_by}</Row>
          <Row label="Mode">{MODE[pinned.mode]}</Row>
        </Rows>
      ) : (
        <Notice tone="warn" title="Not pinned">
          Lakehouse refuses to authenticate to a host whose key it has not pinned, so no password or private key is ever sent to an unverified machine. Scan the host key to see what it presents.
        </Notice>
      )}

      {changedOnLastTest && !scan && (
        <Notice tone="err" title="Host key changed">The last connection attempt was refused because the host presented a different key than the pinned one. Scan the host key to compare the two fingerprints.</Notice>
      )}

      {scan && (
        <div className="space-y-3">
          {changed && pinned ? (
            <Notice tone="err" title="Host key changed">
              <p>The host presented a different key than the one pinned. This happens when the machine was rebuilt or its SSH keys were regenerated, but it can also mean the connection is being intercepted. Do not replace the pin unless you expect this change.</p>
              <div className="mt-2">
                <Rows>
                  <Row label="Pinned"><span className={mono}>{pinned.fingerprint}</span></Row>
                  <Row label="Presented"><span className={mono}>{scan.fingerprint}</span> <span className="text-[var(--muted)]">({scan.type})</span></Row>
                </Rows>
              </div>
              <div className="mt-3"><Button variant="danger" disabled={busy} onClick={() => onReplace(scan)}>Replace pinned key</Button></div>
            </Notice>
          ) : pinned ? (
            <Notice tone="ok" title="Scan result">
              The host presents <span className={mono}>{scan.fingerprint}</span> ({scan.type}), which matches the pinned key.
            </Notice>
          ) : (
            <Notice tone="info" title="Presented key">
              <Rows>
                <Row label="Fingerprint"><span className={mono}>{scan.fingerprint}</span></Row>
                <Row label="Key type">{scan.type}</Row>
              </Rows>
              <p className="mt-2 text-[var(--muted)]">
                Compare this fingerprint with the one reported by the host itself before you trust it. On the host run{" "}
                <code className="mono rounded bg-[var(--surface-3)] px-1.5 py-0.5 text-[13px] text-[var(--text)]">ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code>{" "}
                (use the cloud console or serial console if you have no other access). Trust the key only if the fingerprints are identical.
              </p>
              <div className="mt-3"><Button variant="primary" disabled={busy} onClick={() => onPin(scan)}>Trust and pin this key</Button></div>
            </Notice>
          )}
        </div>
      )}
    </div>
  );
}

export default function HostKeyCard({ host, onChanged }: { host: Host; onChanged: () => void }) {
  const [scans, setScans] = useState<HostKeyScan[] | null>(null);
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const scanning = useAction();
  const pinning = useAction();
  const base = `/api/remote/hosts/${host.id}`;

  async function scan() {
    await scanning.run(async () => {
      const r = await api<{ keys: HostKeyScan[] }>(`${base}/hostkey/scan`, { method: "POST" });
      setScans(r.keys);
    });
  }

  async function pin(s: HostKeyScan, replace: boolean) {
    await api<Host>(`${base}/hostkey/pin`, { method: "POST", body: JSON.stringify({ role: s.role, fingerprint: s.fingerprint, replace }) });
    setScans((cur) => cur && cur.filter((k) => k.role !== s.role));
    onChanged();
    toast.success(replace ? "Host key replaced" : "Host key pinned");
  }

  async function unpin(role: Role) {
    await api<Host>(`${base}/hostkey?role=${role}`, { method: "DELETE" });
    setScans((cur) => cur && cur.filter((k) => k.role !== role));
    onChanged();
    toast.success("Host key unpinned");
  }

  const bastion = host.bastion;
  const busy = scanning.busy || pinning.busy;
  return (
    <Card title="Host key" icon={<Fingerprint />} hue="amber" actions={<Button loading={scanning.busy} disabled={busy} onClick={scan}>{scanning.busy ? "Scanning" : "Scan host key"}</Button>}>
      <p className="text-[var(--muted)]">Pinned keys prove that you are talking to the machine you registered. A pinned key that later changes blocks every connection until you decide what to do.</p>
      <RoleKey title="Host" endpoint={hostEndpoint(host)} pinned={host.host_key} scan={scans?.find((s) => s.role === "target")}
        changedOnLastTest={host.state === "key_changed"} busy={busy}
        onPin={(s) => void pinning.run(() => pin(s, false))} onReplace={(s) => setConfirm({ kind: "replace", scan: s })} onUnpin={() => setConfirm({ kind: "unpin", role: "target" })} />
      {bastion && (
        <RoleKey title="Bastion" endpoint={`${bastion.host}:${bastion.port}`} pinned={host.bastion_host_key} scan={scans?.find((s) => s.role === "bastion")}
          changedOnLastTest={false} busy={busy}
          onPin={(s) => void pinning.run(() => pin(s, false))} onReplace={(s) => setConfirm({ kind: "replace", scan: s })} onUnpin={() => setConfirm({ kind: "unpin", role: "bastion" })} />
      )}
      {confirm?.kind === "replace" && (
        <ConfirmDialog title="Replace pinned host key?" confirmLabel="Replace pinned key" onClose={() => setConfirm(null)} onConfirm={() => pin(confirm.scan, true)}
          body={<>The host presented <span className={mono}>{confirm.scan.fingerprint}</span> instead of the pinned key. Replace the pin only if you changed or rebuilt this machine and verified the new fingerprint on the host itself.</>} />
      )}
      {confirm?.kind === "unpin" && (
        <ConfirmDialog title="Unpin host key?" confirmLabel="Unpin" onClose={() => setConfirm(null)} onConfirm={() => unpin(confirm.role)}
          body={<>Connections to {confirm.role === "bastion" ? "the bastion" : "this host"} are refused until a key is pinned again.</>} />
      )}
    </Card>
  );
}
