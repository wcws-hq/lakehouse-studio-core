// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { cat, enc, fmtStamp, send, type FunctionInfo } from "./api";
import { useCatalog } from "./context";
import { ActionsMenu, AsideRow, AsideSection, CopyName, Description, DetailCard, InlineValue, ObjectHeader, ShareMenu, TabBar, Tags, TextMissing, TwoColumn, useTabParam } from "./kit";
import PermissionsPanel from "./PermissionsPanel";
import { LoadFailed, Loading, useAsync } from "./ui";

const TABS = ["Overview", "Details", "Permissions"] as const;

/** Page for a user-defined function (a DuckDB macro or a PostgreSQL routine): signatures, definition, details, permissions. */
export default function FunctionView({ catalog, schema, name }: { catalog: string; schema: string; name: string }) {
  const params = useSearchParams();
  const { refresh, tree } = useCatalog();
  const fqn = `${catalog}.${schema}.${name}`;
  const [tab, setTab] = useTabParam(fqn, TABS, params.get("tab"));
  const q = useAsync(() => cat<FunctionInfo>(`/functions/${enc(catalog)}/${enc(schema)}/${enc(name)}`), fqn);

  if (q.error) return <LoadFailed message={q.error} />;
  if (!q.data) return <Loading />;
  const info = q.data;
  const reload = () => { q.reload(); refresh(); };
  const none = <TextMissing>Not tracked yet</TextMissing>;
  const paramCols: Column<FunctionInfo["signatures"][number]["parameters"][number]>[] = [
    { key: "name", header: "Parameter", width: "40%", cell: (p) => <span className="mono">{p.name}</span> },
    { key: "type", header: "Type", cell: (p) => p.type?.toLowerCase() ?? <TextMissing>untyped</TextMissing> },
  ];

  return (
    <div>
      <ObjectHeader kind="FUNCTION" name={name} fqn={fqn} parents={[catalog, schema]} favorite={info.favorite}
        tabs={<TabBar tabs={TABS} value={tab} onChange={setTab} />}
        actions={<>
          <ActionsMenu items={[{ label: "Refresh", onSelect: reload }]} />
          <ShareMenu onPermissions={() => setTab("Permissions")} />
        </>} />

      {tab === "Overview" && (
        <TwoColumn
          main={<>
            <Description label="function description" value={info.comment} onSave={async (text) => { await send("PUT", "/comment", { fqn, text }); reload(); }} />
            {info.signatures.map((sig, i) => (
              <section key={i} className="mb-4 overflow-hidden rounded-lg border border-[var(--divider)]">
                <h3 className="flex items-center bg-[var(--raised)] px-3 py-[9px] text-[13px] font-bold leading-5">
                  <span className="mono flex-1 truncate">{name}({sig.parameters.map((p) => p.name).join(", ")}){sig.return_type ? ` → ${sig.return_type.toLowerCase()}` : ""}</span>
                  {sig.definition && <CopyName text={sig.definition} label="Copy definition" noun="Definition" />}
                </h3>
                <Table columns={paramCols} rows={sig.parameters} rowKey={(p) => p.name} empty={<EmptyState compact title="This function takes no parameters" />} />
                {sig.definition && <pre className="mono overflow-auto border-t border-[var(--divider)] p-3 text-[12px] leading-5">{sig.definition}</pre>}
              </section>
            ))}
          </>}
          aside={<>
            <AsideSection title="About this function">
              <AsideRow label="Owner"><InlineValue label="owner" value={info.owner} onSave={async (owner) => { await send("PUT", "/owner", { fqn, owner }); reload(); }} /></AsideRow>
              <AsideRow label="Type"><Badge tone="info">{info.type.replace("_", " ")}</Badge></AsideRow>
              <AsideRow label="Engine">{info.engine}</AsideRow>
            </AsideSection>
            <AsideSection title="Tags" last><Tags fqn={fqn} tags={info.tags} keys={tree?.tag_keys ?? []} onChange={reload} /></AsideSection>
          </>} />
      )}

      {tab === "Details" && (
        <DetailCard title="About this function" rows={[
          ["Function ID", info.id],
          ["Owner", info.owner],
          ["Type", info.type],
          ["Overloads", String(info.signatures.length)],
          ["Created at", info.created ? fmtStamp(info.created) : none],
          ["Updated at", info.modified ? fmtStamp(info.modified) : none],
          ["Engine", info.engine ?? ""],
        ]} />
      )}

      {tab === "Permissions" && <PermissionsPanel fqn={fqn} />}
    </div>
  );
}
