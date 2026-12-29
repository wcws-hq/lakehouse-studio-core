// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Play } from "lucide-react";
import { useState } from "react";
import { Badge, Button, EmptyState, Field, Select, TextArea, toast } from "@/components/shell";
import { PanelCard } from "../kit";
import { ErrorBox } from "../ui";
import { polSend, withEngine, type TablePolicies } from "./api";

type Preview = {
  principal: { username: string; groups: string[]; roles: string[]; admin: boolean };
  original_sql: string;
  rewritten_sql: string | null;
  applied: { fqn: string; filters: { policy: string; predicate: string }[]; masks: { column: string; policy: string; kind: string }[] }[];
  denied: string | null;
  error: string | null;
  columns: string[];
  rows: unknown[][];
  truncated: boolean;
  total_rows: number | null;
};

function cell(v: unknown) {
  if (v === null) return <span className="italic text-[var(--muted)]">null</span>;
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function Code({ children, label }: { children: string; label: string }) {
  return (
    <div>
      <div className="mb-1 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{label}</div>
      <pre className="max-h-[220px] overflow-auto whitespace-pre-wrap break-words rounded border border-[var(--divider)] bg-[var(--tag-bg)] p-3 font-mono text-[12px] leading-5">{children}</pre>
    </div>
  );
}

/** Preview as user or group: the SQL the engine would really run for them, the policies that fired, and the rows they would get. */
export default function PreviewPanel({ fqn, data }: { fqn: string; data: TablePolicies }) {
  const options = [
    ...data.principals.users.map((u) => ({ value: `user:${u.id}`, label: u.name, description: `User, ${u.detail}` })),
    ...data.principals.groups.map((g) => ({ value: `group:${g.id}`, label: g.name, description: `Group, ${g.detail}` })),
  ];
  const [who, setWho] = useState<string | null>(options[0]?.value ?? null);
  const [sql, setSql] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Preview | null>(null);

  async function run() {
    if (!who) return;
    const [kind, id] = [who.slice(0, who.indexOf(":")), who.slice(who.indexOf(":") + 1)];
    setBusy(true);
    try {
      setResult(await polSend<Preview>("POST", "/data/preview", withEngine({ fqn, principal: { kind, id }, sql: sql.trim() || null, limit: 25 })));
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <PanelCard title="Preview as user or group" description="See the rewritten SQL and the rows a principal would get. Nothing is saved.">
      <div className="flex flex-col gap-3 p-3">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Preview as" className="w-[320px]">
            <Select<string> aria-label="Preview as" value={who} onChange={setWho} placeholder="Choose a user or group" options={options} />
          </Field>
          <Button variant="primary" icon={<Play />} loading={busy} disabled={!who} onClick={run}>Run preview</Button>
        </div>
        <Field label="SQL (optional)" hint={`Leave empty to preview SELECT * FROM ${fqn}. A query that joins or filters shows how the policies combine.`}>
          <TextArea className="font-mono" rows={2} value={sql} onChange={(e) => setSql(e.target.value)} placeholder={`SELECT * FROM "${fqn.split(".").join('"."')}"`} />
        </Field>
        {result && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">{result.principal.username}</span>
              {result.principal.admin && <Badge tone="info">Admin</Badge>}
              {result.principal.groups.map((g) => <Badge key={g}>group {g}</Badge>)}
              {result.principal.roles.map((r) => <Badge key={r}>role {r}</Badge>)}
            </div>
            {result.denied ? <ErrorBox message={result.denied} /> : (
              <>
                {result.applied.length === 0 ? (
                  <div className="text-[var(--muted)]">No policy applies to this principal, so the statement runs unchanged.</div>
                ) : (
                  <ul className="flex flex-col gap-1">
                    {result.applied.map((a) => (
                      <li key={a.fqn}>
                        <code className="text-[12px]">{a.fqn}</code>:{" "}
                        {a.filters.map((f) => <Badge key={f.policy} tone="warn" className="mr-1">filter {f.policy}</Badge>)}
                        {a.masks.map((m) => <Badge key={`${m.policy}-${m.column}`} tone="info" className="mr-1">mask {m.column} ({m.kind})</Badge>)}
                      </li>
                    ))}
                  </ul>
                )}
                <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
                  <Code label="Statement as written">{result.original_sql}</Code>
                  <Code label="What the engine runs">{result.rewritten_sql ?? ""}</Code>
                </div>
                {result.error ? <ErrorBox message={result.error} /> : result.rows.length === 0 ? (
                  <EmptyState compact title="No rows visible" description="The filters leave nothing for this principal." />
                ) : (
                  <div>
                    <div className="mb-1 text-[var(--muted)]">
                      {result.total_rows !== null ? `${result.rows.length}${result.truncated ? "+" : ""} of ${result.total_rows} rows visible` : `${result.rows.length}${result.truncated ? "+" : ""} rows`}
                    </div>
                    <div className="max-h-[320px] overflow-auto rounded-lg border border-[var(--divider)]">
                      <table className="w-full border-collapse text-[13px]">
                        <thead className="sticky top-0 bg-[var(--bg)]">
                          <tr>{result.columns.map((c) => <th key={c} className="h-[37px] whitespace-nowrap border-b border-[var(--divider)] px-2 text-left font-bold">{c}</th>)}</tr>
                        </thead>
                        <tbody>
                          {result.rows.map((r, i) => (
                            <tr key={i} className="hover:bg-[var(--hover)]">{r.map((v, j) => <td key={j} className="max-w-[320px] truncate whitespace-nowrap border-b border-[var(--divider)] px-2 py-1.5">{cell(v)}</td>)}</tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </PanelCard>
  );
}
