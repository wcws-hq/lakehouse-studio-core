// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { PlugZap } from "lucide-react";
import { api, API } from "@/app/lib";
import { fmtMs, useFetch } from "@/components/admin/ui";
import { Button, toast } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import type { EngineInfo } from "../types";
import { CopyField, Panel } from "../ui";
import type { WhDetail } from "./model";

export default function ConnectionTab({ w }: { w: WhDetail }) {
  const engines = useFetch<{ engines: EngineInfo[] }>("/api/engines");
  const engine = engines.data?.engines.find((e) => e.name === w.engine);
  const [busy, setBusy] = useState(false);
  const { current } = useEnvironment();
  /** Scripts send no environment cookie, so outside the default environment the URL must name the environment. */
  const server = current && !current.is_default ? `${API}/__env/${current.slug}` : API;
  const path = `/api/warehouses/${w.id}/execute`;
  const curl = `curl -X POST ${server}${path} \\\n  -H "Authorization: Bearer $LAKEHOUSE_TOKEN" \\\n  -H "content-type: application/json" \\\n  -d '{"statement": "select 1", "row_limit": 100}'`;
  const python = `import os, requests\n\nres = requests.post(\n    "${server}${path}",\n    headers={"Authorization": f"Bearer {os.environ['LAKEHOUSE_TOKEN']}"},\n    json={"statement": "select 1", "row_limit": 100},\n)\nres.raise_for_status()\nprint(res.json()["rows"])`;

  async function test() {
    if (busy) return;
    setBusy(true);
    try {
      await toast.promise(
        api<{ rows: unknown[][]; duration_ms: number }>(path, { method: "POST", body: JSON.stringify({ statement: "select 1", row_limit: 1 }) }),
        { loading: "Testing connection...", success: (r) => `Connection works. Query returned ${r.rows.length} row in ${fmtMs(r.duration_ms)}` },
      );
    } catch { /* the error toast is already shown */ } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-4 pt-4">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Panel title="Connection details" description="Use these details to connect to this warehouse." bodyClassName="flex flex-col gap-4 p-4">
          <CopyField label="Server URL" noun="URL" value={server} />
          <CopyField label="Warehouse ID" noun="ID" value={w.id} />
          <CopyField label="HTTP path" noun="Path" value={path} />
          <div>
            <div className="mb-1 text-[13px] font-medium">Engine</div>
            <div className="text-[var(--muted)]">{engine ? `${engine.label}${engine.version ? `, ${engine.version}` : ""}. ${engine.detail}` : w.engine}</div>
          </div>
          <div className="text-[var(--muted)]">Create a <Link href="/settings/user/developer/access-tokens" className="text-[var(--link)] hover:underline">personal access token</Link> to authenticate scripts.</div>
        </Panel>
        <Panel title="Test the connection" description="Runs select 1 on this warehouse." bodyClassName="flex flex-col gap-3 p-4">
          <p className="text-[var(--muted)]">A stopped Serverless or Pro warehouse starts first. The test runs as you and is checked against your permissions on this warehouse.</p>
          <Button className="w-fit" icon={<PlugZap />} loading={busy} onClick={test}>Test connection</Button>
        </Panel>
      </div>
      <Panel title="Code samples" bodyClassName="grid grid-cols-1 gap-4 p-4 xl:grid-cols-2">
        <CopyField label="curl" noun="Command" value={curl} multiline />
        <CopyField label="Python" noun="Code" value={python} multiline />
      </Panel>
    </div>
  );
}
