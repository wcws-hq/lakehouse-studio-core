// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Database } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { Button, IconTile, toast } from "@/components/shell";
import { useLearn } from "./useLearn";

type SampleData = { needed: boolean; loaded: boolean; missing: string[]; can_load: boolean };

/** The practice queries of a course read tables a new workspace does not have: says so and offers to make them (idempotent, as the person, only the missing ones). */
export default function SampleDataNotice({ course }: { course: string }) {
  const { data, reload } = useLearn<SampleData>(`/api/learn/sample-data?course=${encodeURIComponent(course)}`);
  const canChange = useCanChange();
  const [busy, setBusy] = useState(false);
  if (!data || !data.needed || data.loaded) return null;
  const allowed = data.can_load && canChange;

  const load = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await api("/api/learn/sample-data", { method: "POST" });
      toast.success("Sample data loaded");
      reload();
    } catch (e) { toast.error(e); }
    finally { setBusy(false); }
  };

  return (
    <div role="status" className="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-4">
      <IconTile icon={<Database />} hue="amber" size="lg" />
      <div className="min-w-[200px] flex-1">
        <div className="font-semibold leading-5">The sample data is not loaded yet</div>
        <div className="leading-5 text-[var(--muted)]">
          The practice queries in this course read {data.missing.length} sample {data.missing.length === 1 ? "table" : "tables"} in warehouse.main.
          {allowed ? " Load them to run the examples." : " Ask an admin or editor to load them."}
        </div>
      </div>
      <Button variant="primary" loading={busy} disabled={!allowed} title={allowed ? undefined : canChange ? "You need permission to create tables in warehouse.main" : READ_ONLY_REASON}
        onClick={() => void load()}>Load the sample data</Button>
    </div>
  );
}
