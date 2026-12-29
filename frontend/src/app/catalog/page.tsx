// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect } from "react";
import { cat } from "@/components/catalog/api";
import CatalogView from "@/components/catalog/CatalogView";
import FunctionView from "@/components/catalog/FunctionView";
import Landing from "@/components/catalog/Landing";
import SchemaView from "@/components/catalog/SchemaView";
import TableView from "@/components/catalog/TableView";
import { LoadFailed, Loading, useAsync } from "@/components/catalog/ui";
import VolumeView from "@/components/catalog/VolumeView";

/** Three-part names are tables, views, volumes or functions; the backend says which. */
function Leaf({ catalog, schema, name }: { catalog: string; schema: string; name: string }) {
  const fqn = `${catalog}.${schema}.${name}`;
  const kind = useAsync(() => cat<{ kind: string }>(`/kind?fqn=${encodeURIComponent(fqn)}`), fqn);
  if (kind.error) return <LoadFailed message={kind.error} />;
  if (!kind.data) return <Loading />;
  const props = { catalog, schema, name };
  return kind.data.kind === "volume" ? <VolumeView key={fqn} {...props} /> : kind.data.kind === "function" ? <FunctionView key={fqn} {...props} /> : <TableView key={fqn} {...props} />;
}

function CatalogPage() {
  const parts = (useSearchParams().get("obj") ?? "").split("/").filter(Boolean);
  const [catalog, schema, name] = parts;
  const fqn = parts.slice(0, 3).join(".");

  useEffect(() => {
    // Recents are best effort. A missing object is reported by the page itself.
    if (fqn) cat("/recents", { method: "POST", body: JSON.stringify({ fqn }), quiet: true }).catch(() => undefined);
  }, [fqn]);

  if (parts.length > 3) return <LoadFailed message={`${parts.join(".")} is not a catalog object. Objects are named catalog.schema.object.`} />;
  return name ? <Leaf key={fqn} catalog={catalog} schema={schema} name={name} />
    : schema ? <SchemaView key={fqn} catalog={catalog} schema={schema} />
    : catalog ? <CatalogView key={fqn} catalog={catalog} />
    : <Landing />;
}

export default function Page() {
  return <Suspense fallback={<Loading />}><CatalogPage /></Suspense>;
}
