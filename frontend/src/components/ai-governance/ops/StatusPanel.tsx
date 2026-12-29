// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Database, KeyRound, ShieldCheck } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, EmptyState, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import type { DataKey, ProtectionStatus, StoreCoverage } from "./types";
import { Progress, fmtDateTime, fmtInt } from "./ui";

const KEY_TONE: Record<string, BadgeTone> = { active: "ok", retiring: "warn", retired: "neutral" };
const percentSealed = (s: StoreCoverage) => (s.sealed + s.plaintext === 0 ? 100 : (100 * s.sealed) / (s.sealed + s.plaintext));

const KEY_COLUMNS: Column<DataKey>[] = [
  { key: "version", header: "Version", width: "90px", cell: (k) => <span className="tnum">v{k.version}</span> },
  { key: "state", header: "State", width: "120px", cell: (k) => <Badge tone={KEY_TONE[k.state] ?? "neutral"} dot>{k.state}</Badge> },
  { key: "ref", header: "Wrapped by", cell: (k) => <span className="mono truncate text-[12px]">{k.provider}: {k.key_ref}</span> },
  { key: "created", header: "Created", width: "170px", cell: (k) => <span className="tnum">{fmtDateTime(k.created_at)}</span> },
  { key: "rows", header: "Sealed rows", width: "120px", align: "right", cell: (k) => <span className="tnum">{k.rows === null ? "n/a" : fmtInt(k.rows)}</span> },
];

const COVERAGE_COLUMNS: Column<StoreCoverage>[] = [
  { key: "label", header: "Store", width: "30%", cell: (s) => <span className="truncate">{s.label}</span> },
  { key: "sealed", header: "Sealed rows", width: "120px", align: "right", cell: (s) => <span className="tnum">{fmtInt(s.sealed)}</span> },
  { key: "plain", header: "Plaintext rows", width: "130px", align: "right", cell: (s) => <span className={s.plaintext ? "tnum text-[var(--warn)]" : "tnum"}>{fmtInt(s.plaintext)}</span> },
  { key: "bar", header: "Coverage", cell: (s) => (
    <div className="flex items-center gap-3"><div className="w-full"><Progress percent={percentSealed(s)} label={`${s.label} sealed share`} tone={s.plaintext ? "warn" : "ok"} /></div>
      <span className="tnum w-12 shrink-0 text-right text-[12px] text-[var(--muted)]">{Math.floor(percentSealed(s))}%</span></div>
  ) },
];

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="flex items-baseline justify-between gap-3"><dt className="text-[var(--muted)]">{label}</dt><dd className="min-w-0 break-words text-right">{children}</dd></div>;
}

type SettingKey = "enabled" | "seal_query_history";

/** Everything the keyring reports: switches, key provider health, data key versions and how much of each store is sealed. */
export default function StatusPanel({ status, canManage, onChanged }: { status: ProtectionStatus; canManage: boolean; onChanged: () => void }) {
  const [saving, setSaving] = useState<SettingKey | null>(null);
  const inflight = useRef(false);

  async function toggle(key: SettingKey, value: boolean) {
    if (inflight.current) return;
    inflight.current = true;
    setSaving(key);
    try {
      await api("/api/ai-protection/settings", { method: "PUT", body: JSON.stringify(key === "enabled" ? { enabled: value } : { seal_ai_query_history: value }) });
      toast.success(value ? "Turned on" : "Turned off. Content that is already sealed stays sealed");
      onChanged();
    } catch {
      // the api helper already toasted the reason
    } finally {
      inflight.current = false;
      setSaving(null);
    }
  }
  const health = status.provider.health;

  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-3 lg:grid-cols-3">
        <Card title="Sealing" icon={<ShieldCheck />} hue="emerald" note="New AI content is encrypted before it is stored.">
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-3"><span className="font-medium">Seal new AI content</span>
              <Toggle checked={status.enabled} label="Seal new AI content" disabled={!canManage || saving !== null} onChange={(v) => void toggle("enabled", v)} /></div>
            <div className="flex items-center justify-between gap-3"><span className="font-medium">Seal AI query history</span>
              <Toggle checked={status.seal_query_history} label="Seal query history written by AI sources" disabled={!canManage || saving !== null} onChange={(v) => void toggle("seal_query_history", v)} /></div>
            <p className="text-[12px] text-[var(--muted)]">Query history is sealed only for statements written by Vyx and export. Turning a switch off does not unseal anything. Use Migration to seal content stored earlier.</p>
          </div>
        </Card>
        <Card title="Key provider" icon={<KeyRound />} hue="violet" note="Where the master key lives.">
          <dl className="flex flex-col gap-1.5 text-[13px]">
            <Fact label="Provider">{status.provider.label}</Fact>
            <Fact label="Health"><Badge tone={health.ok ? "ok" : "err"} dot>{health.ok ? "Healthy" : "Unreachable"}</Badge></Fact>
            <Fact label="Check">{health.detail}, {health.latency_ms} ms</Fact>
            <Fact label="Master key">{status.master_key_ref}</Fact>
            {status.provider.switching && <Fact label="Switch">In progress</Fact>}
          </dl>
        </Card>
        <Card title="Keys and people" icon={<Database />} hue="cyan" note="Workspace keyring summary.">
          <dl className="flex flex-col gap-1.5 text-[13px]">
            <Fact label="Workspace">{status.workspace}</Fact>
            <Fact label="Current data key">{status.current_version === null ? "n/a" : `v${status.current_version}`}</Fact>
            <Fact label="Search key">{status.search_key.present ? <span className="mono text-[12px]">{status.search_key.key_ref}</span> : "Not created yet"}</Fact>
            <Fact label="People with a key salt">{fmtInt(status.subjects)}</Fact>
            <Fact label="Erased people">{fmtInt(status.erased_subjects)}</Fact>
          </dl>
        </Card>
      </div>
      <Card title="Data keys" note="Each version is wrapped by the master key. New content uses the active version; older versions stay until their content is re-sealed.">
        <Table<DataKey> columns={KEY_COLUMNS} rows={status.data_keys} rowKey={(k) => String(k.version)} minWidth={720}
          empty={<EmptyState compact title="No data key yet" description="The first AI content that is sealed creates version 1." />} />
      </Card>
      <Card title="Coverage" note="Sealed and plaintext rows in each store that holds AI content.">
        <Table<StoreCoverage> columns={COVERAGE_COLUMNS} rows={status.stores} rowKey={(s) => s.name} minWidth={640} />
      </Card>
    </div>
  );
}
