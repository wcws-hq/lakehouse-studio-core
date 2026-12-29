// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Workflow } from "lucide-react";
import Link from "next/link";
import { Badge } from "@/components/shell";
import type { Host } from "../types";
import { Card } from "./shared";

const CAPABILITIES = ["shell", "dbt", "duckdb", "postgres", "spark"] as const;

export default function JobsCard({ host }: { host: Host }) {
  const caps = host.capabilities;
  return (
    <Card title="Jobs" icon={<Workflow />} hue="rose">
      <div className="flex flex-wrap gap-2" aria-label="Capabilities">
        {CAPABILITIES.map((c) => <Badge key={c} tone={caps[c] ? "ok" : "neutral"} dot>{caps[c] ? c : `${c} unavailable`}</Badge>)}
      </div>
      {caps.reason && <p className="text-[var(--muted)]">{caps.reason}</p>}
      <p>
        Select this host under <span className="font-medium">Run on</span> when editing a job task. Manage jobs on the{" "}
        <Link href="/jobs" className="text-[var(--link)] hover:underline">Jobs</Link> page.
      </p>
    </Card>
  );
}
