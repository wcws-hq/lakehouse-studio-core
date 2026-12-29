// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ArrowRight, CircleCheck, Download } from "lucide-react";
import { api } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, Field, Input, SkeletonText, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { ExtensionDetail, InstallResult } from "./types";

const SCHEMA_PATTERN = /^[A-Za-z_][A-Za-z0-9_$]{0,62}$/;

/** Shows what installing an extension will do (the extensions it needs come first, its risk, a library that needs preloading) and installs it. */
export default function InstallDialog({ name, database, onDone, onClose }: { name: string; database: string; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const detail = useFetch<ExtensionDetail>(`/api/lakebase/${lb.ref}/extensions/${encodeURIComponent(name)}?database=${encodeURIComponent(database)}`);
  const [schema, setSchema] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const d = detail.data;
  const blocked = d?.plan?.some((s) => s.preload_missing) ?? false;
  const schemaBad = schema !== "" && !SCHEMA_PATTERN.test(schema);

  const install = async () => {
    if (inflight.current || !d) return;
    inflight.current = true;
    setBusy(true);
    try {
      const out = await api<InstallResult>(`/api/lakebase/${lb.ref}/extensions`, { method: "POST", body: JSON.stringify({ name, database, schema: schema || null }) });
      toast.success(out.already_installed ? `${d.label} was already installed` : `Installed ${out.created.join(", ")}`);
      onDone();
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog title={`Install ${d?.label ?? name}`} description={`Database ${database}`} onClose={onClose} width={560}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" icon={<Download />} loading={busy} disabled={!d || blocked || schemaBad} onClick={install}>Install</Button></>}>
      <FetchNotice error={detail.error} stale={false} what="this extension" onRetry={detail.reload} />
      {!d && !detail.error && <SkeletonText lines={4} />}
      {d && (
        <div className="flex flex-col gap-4">
          <p>{d.description}</p>
          {d.risk && <Notice tone="warn"><span className="font-medium">Before you install. </span>{d.risk}</Notice>}
          {blocked && <Notice tone="warn">This extension needs its library loaded when the server starts. Turn it on in the Server libraries panel and restart the server, then install it.</Notice>}
          <div>
            <div className="mb-1.5 text-[13px] font-medium">What will happen</div>
            <ol className="flex flex-col gap-1.5">
              {(d.plan ?? []).map((s, i) => (
                <li key={s.name} className="flex items-center gap-2 rounded border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2">
                  <span className="tnum w-4 text-[var(--muted)]">{i + 1}</span>
                  <span className="mono">{s.name}</span>
                  <ArrowRight size={14} className="text-[var(--muted)]" aria-hidden />
                  {s.action === "install" ? <Badge tone="info">Will be installed</Badge> : <Badge tone="ok" icon={<CircleCheck />}>Already installed</Badge>}
                  {s.name !== name && <span className="text-[12px] text-[var(--muted)]">needed by {name}</span>}
                </li>
              ))}
            </ol>
          </div>
          <Field label="Schema" hint="Optional. Leave empty to use the extension's own default." error={schemaBad ? "Use letters, digits and underscores, starting with a letter or underscore." : undefined}>
            <Input value={schema} onChange={(e) => setSchema(e.target.value)} placeholder="public" autoComplete="off" spellCheck={false} invalid={schemaBad} />
          </Field>
        </div>
      )}
    </Dialog>
  );
}
