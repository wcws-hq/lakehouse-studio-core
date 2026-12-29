// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Activity } from "lucide-react";
import { fmtMs, fmtTime } from "@/components/admin/ui";
import { Spinner } from "@/components/shell";
import type { Host, HostTest } from "../types";
import { Card, HostStateBadge, Notice, Row, Rows, mono } from "./shared";

const HINTS: Record<string, string> = {
  key_unpinned: "The host key is not pinned yet. Scan the host key above, compare the fingerprint with the host, pin it, then test again.",
  key_changed: "The host presented a different key than the pinned one. Scan the host key above and compare both fingerprints before replacing the pin.",
  auth_failed: "The host rejected the credentials. Check the user name and the private key or password, then choose Edit to update them.",
  unreachable: "No network connection could be opened. Check the address and port, that the machine is running, and that its firewall or security group allows SSH from this server.",
  timeout: "The host did not answer in time. Check that it is running and that nothing drops SSH traffic.",
  bastion: "The bastion host could not be used. Check its address, credentials and pinned key.",
  key_invalid: "The stored private key could not be read. Choose Edit and paste the key again.",
  channel: "The SSH connection opened but the session could not be used. Check the host's SSH server limits and logs.",
};

export default function ConnectionTestCard({ host, result, testing, error }: { host: Host; result: HostTest | null; testing: boolean; error: string | null }) {
  return (
    <Card title="Connection test" icon={<Activity />} hue="emerald">
      {testing && <p className="flex items-center gap-2 text-[var(--muted)]" role="status"><Spinner size={14} />Testing the connection...</p>}
      {error && <Notice tone="err" title="Test could not run">{error}</Notice>}
      {result?.ok && (
        <Notice tone="ok" title="Connected">
          <Rows>
            <Row label="Latency">{fmtMs(result.latency_ms)}</Row>
            <Row label="User">{result.user ?? "-"}</Row>
            <Row label="System"><span className={mono}>{result.uname ?? "-"}</span></Row>
          </Rows>
        </Notice>
      )}
      {result && !result.ok && (
        <Notice tone="err" title={`Connection failed${result.code ? ` (${result.code})` : ""}`}>
          <p className={mono}>{result.detail}</p>
          {result.code && HINTS[result.code] && <p className="mt-2 text-[var(--muted)]">{HINTS[result.code]}</p>}
        </Notice>
      )}
      {!result && !testing && !error && <p className="text-[var(--muted)]">Choose Test connection to open an SSH session and run a quick probe.</p>}
      <Rows>
        <Row label="Last known state"><HostStateBadge state={host.state} /></Row>
        {host.state_detail && <Row label="Detail"><span className={mono}>{host.state_detail}</span></Row>}
        <Row label="Checked">{fmtTime(host.checked_at)}</Row>
        <Row label="Latency">{fmtMs(host.latency_ms)}</Row>
      </Rows>
    </Card>
  );
}
