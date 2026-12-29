// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Gauge, Trash2 } from "lucide-react";
import { Button, Dialog, Field, Input } from "@/components/shell";
import type { Overview } from "../api";
import { post } from "./api";
import { ResultBox, Section, useRun } from "./parts";

type Optimized = { metrics: Record<string, unknown> };
type Vacuumed = { dry_run: boolean; files: string[]; count: number; retention_hours: number };

export default function Maintenance({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const [zorder, setZorder] = useState("");
  const [hours, setHours] = useState("168");
  const [enforce, setEnforce] = useState(true);
  const [previewed, setPreviewed] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const opt = useRun<Optimized>();
  const vac = useRun<Vacuumed>();
  const key = `${hours}:${enforce}`;
  const vacuumBody = (dry_run: boolean) => ({ retention_hours: Number(hours), dry_run, enforce_retention: enforce });

  async function vacuumForReal() {
    setConfirming(false);
    await vac.run(() => post<Vacuumed>(ov, "/vacuum", vacuumBody(false)));
    setPreviewed(null);
    onChanged();
  }

  return (
    <Section title="Maintenance" description="OPTIMIZE rewrites many small files into fewer large ones. VACUUM deletes data files that no version inside the retention window needs.">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Z-order columns (optional)" hint="Comma separated. Leave empty to compact files only." className="w-[320px] max-w-full">
          <Input value={zorder} onChange={(e) => setZorder(e.target.value)} placeholder="customer_id, order_date" wrapperClassName="w-full" />
        </Field>
        <Button icon={<Gauge />} loading={opt.busy}
          onClick={async () => { const r = await opt.run(() => post<Optimized>(ov, "/optimize", { z_order: zorder.split(",").map((c) => c.trim()).filter(Boolean) })); if (r) onChanged(); }}>Optimize</Button>
      </div>
      {opt.result && <ResultBox title="Optimize finished" metrics={opt.result.metrics} />}

      <div className="flex flex-wrap items-end gap-3 border-t border-[var(--divider)] pt-3">
        <Field label="Retention (hours)" hint="Files younger than this are kept. The default is 7 days." className="w-[180px]">
          <Input type="number" min={0} value={hours} onChange={(e) => { setHours(e.target.value); setPreviewed(null); }} wrapperClassName="w-full" />
        </Field>
        <label className="mb-[26px] flex items-center gap-2">
          <input type="checkbox" checked={!enforce} onChange={(e) => { setEnforce(!e.target.checked); setPreviewed(null); }} className="size-4 accent-[var(--accent)]" />
          Skip the retention safety check
        </label>
        <Button className="mb-[22px]" loading={vac.busy}
          onClick={async () => { const r = await vac.run(() => post<Vacuumed>(ov, "/vacuum", vacuumBody(true))); if (r) setPreviewed(key); }}>Dry run</Button>
        <Button variant="danger" icon={<Trash2 />} className="mb-[22px]" disabled={previewed !== key || (vac.result?.count ?? 0) === 0}
          title={previewed === key ? undefined : "Run a dry run with these settings first"} onClick={() => setConfirming(true)}>Vacuum</Button>
      </div>
      {vac.result && (
        <div className="rounded-lg border border-[var(--divider)] p-3">
          <div className="mb-1 font-semibold">
            {vac.result.dry_run ? `Dry run: ${vac.result.count} file(s) would be deleted` : `Deleted ${vac.result.count} file(s)`} (retention {vac.result.retention_hours} hours)
          </div>
          {vac.result.files.length > 0 && <pre className="mono max-h-[160px] overflow-auto text-[12px]">{vac.result.files.join("\n")}</pre>}
        </div>
      )}
      {confirming && (
        <Dialog title={`Vacuum ${ov.name}`} onClose={() => setConfirming(false)} footer={<>
          <Button onClick={() => setConfirming(false)}>Cancel</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={() => void vacuumForReal()}>Delete files</Button>
        </>}>
          <p>Permanently delete {vac.result?.count ?? 0} file(s)? Older versions that need them can no longer be read.</p>
        </Dialog>
      )}
    </Section>
  );
}
