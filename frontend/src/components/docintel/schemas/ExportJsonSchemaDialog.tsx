// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { Copy, Download } from "lucide-react";
import { Button, Dialog, Skeleton, copyText, toast } from "@/components/shell";
import { saveBlob } from "@/components/export";
import { useFetch } from "../api";
import { LoadError, Notice } from "../ui";

/** The standard JSON Schema rendering of one saved version of a schema, as the server produces it: copy it or download it as a file. */
export function ExportJsonSchemaDialog({ schemaId, version, name, unsaved, onClose }: {
  schemaId: string;
  version: string;
  name: string;
  /** The editor holds changes that are not saved: the export is of the saved version only. */
  unsaved: boolean;
  onClose: () => void;
}) {
  const doc = useFetch<Record<string, unknown>>(`/api/docintel/schemas/${encodeURIComponent(schemaId)}/json-schema?version=${encodeURIComponent(version)}`);
  const text = useMemo(() => (doc.data ? JSON.stringify(doc.data, null, 2) : ""), [doc.data]);
  const file = `${name.replace(/[^A-Za-z0-9_-]+/g, "_") || "schema"}-${version}.schema.json`;

  return (
    <Dialog title="Export as JSON Schema" width={640} onClose={onClose} description={`Version ${version} of ${name}, as standard JSON Schema of the normalized output.`}
      footer={<>
        <Button onClick={onClose}>Close</Button>
        <Button icon={<Copy />} disabled={!text} onClick={() => void copyText(text, "JSON Schema")}>Copy</Button>
        <Button variant="primary" icon={<Download />} disabled={!text} onClick={() => { saveBlob(file, new Blob([text], { type: "application/schema+json" })); toast.success(`Downloaded ${file}`); }}>Download</Button>
      </>}>
      <div className="flex flex-col gap-3">
        {unsaved && <Notice tone="info">You have unsaved changes. This export is of the saved version {version} and does not include them.</Notice>}
        {doc.error ? <LoadError compact title="The JSON Schema could not be produced" message={doc.error} onRetry={doc.reload} />
          : !doc.data ? <Skeleton className="h-64 rounded-lg" />
          : <pre tabIndex={0} aria-label="JSON Schema" className="max-h-[50vh] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 font-mono text-[12px] leading-5">{text}</pre>}
      </div>
    </Dialog>
  );
}
