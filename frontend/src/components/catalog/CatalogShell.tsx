// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { api } from "@/app/lib";
import { cat, pathFor, setEngine, useEngine, useHydrated, type Tree } from "./api";
import CatalogTree from "./CatalogTree";
import { CatalogContext, type CreateKind } from "./context";
import { CreateCatalogDialog, CreateDeltaDialog, CreateSchemaDialog, CreateTableDialog, CreateVolumeDialog, UploadToVolumeDialog } from "./CreateDialogs";
import { useAsync } from "./ui";

type EngineRow = { name: string; label?: string; status: string; version: string | null };

/** The tree needs the selected object from the URL, so it sits in its own Suspense boundary. */
function SelectedTree(props: Omit<React.ComponentProps<typeof CatalogTree>, "selected" | "onCreate"> & { onCreate: (kind: CreateKind, catalog?: string, schema?: string) => void }) {
  const selected = (useSearchParams().get("obj") ?? "").split("/").filter(Boolean);
  return <CatalogTree {...props} selected={selected} onCreate={(kind) => props.onCreate(kind, selected[0], selected[1])} />;
}

export default function CatalogShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const engine = useEngine();
  const ready = useHydrated();
  const [dialog, setDialog] = useState<{ kind: CreateKind; catalog?: string; schema?: string } | null>(null);
  const [showSystem, setShowSystem] = useState(false);

  const engines = useAsync(() => api<{ default: string; engines: EngineRow[] }>("/api/engines"), "engines");
  const tree = useAsync(() => (ready ? cat<Tree>(`/tree?system=${showSystem}`) : Promise.resolve(undefined)), `tree:${ready}:${engine}:${showSystem}`);

  const created = (fqn: string) => {
    setDialog(null);
    tree.reload();
    router.push(pathFor(fqn));
  };
  const open = (kind: CreateKind, catalog?: string, schema?: string) => setDialog({ kind, catalog, schema });

  return (
    <CatalogContext.Provider value={{ tree: tree.data, loading: tree.loading, error: tree.error, refresh: tree.reload, openCreate: open, showSystem }}>
      <div className="flex h-full min-h-0 max-md:flex-col">
        <aside className="flex w-[272px] shrink-0 flex-col border-r border-[var(--line)] min-[1500px]:w-[320px] max-md:max-h-[38%] max-md:w-full max-md:border-b max-md:border-r-0">
          <Suspense fallback={null}>
            <SelectedTree tree={tree.data} loading={tree.loading} error={tree.error} onRefresh={tree.reload} onCreate={open}
              engines={engines.data?.engines ?? []} engine={engine ?? engines.data?.default ?? "duckdb"}
              onEngine={(name) => { setEngine(name); router.push("/catalog"); }}
              showSystem={showSystem} onShowSystem={setShowSystem} />
          </Suspense>
        </aside>
        <section key={engine ?? "default"} className="@container min-w-0 flex-1 overflow-auto px-4 pb-10 max-md:min-h-0">{children}</section>
      </div>
      {dialog && tree.data && (
        dialog.kind === "catalog" ? <CreateCatalogDialog onClose={() => setDialog(null)} onCreated={created} />
        : dialog.kind === "delta" ? <CreateDeltaDialog tree={tree.data} catalog={dialog.catalog} schema={dialog.schema} onClose={() => setDialog(null)} onCreated={created} />
        : dialog.kind === "schema" ? <CreateSchemaDialog tree={tree.data} catalog={dialog.catalog} onClose={() => setDialog(null)} onCreated={created} />
        : dialog.kind === "table" ? <CreateTableDialog tree={tree.data} catalog={dialog.catalog} schema={dialog.schema} onClose={() => setDialog(null)} onCreated={created} />
        : dialog.kind === "volume" ? <CreateVolumeDialog tree={tree.data} catalog={dialog.catalog} schema={dialog.schema} onClose={() => setDialog(null)} onCreated={created} />
        : <UploadToVolumeDialog tree={tree.data} onClose={() => setDialog(null)} onUploaded={(fqn) => { setDialog(null); router.push(pathFor(fqn)); }} />
      )}
    </CatalogContext.Provider>
  );
}
