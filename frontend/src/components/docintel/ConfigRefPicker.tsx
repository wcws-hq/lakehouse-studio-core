// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Select, Skeleton, type SelectOption } from "@/components/shell";
import { KIND_LABEL, KIND_SEGMENT, useFetch } from "./api";
import type { ConfigKind, ConfigRecord, ConfigRef, ConfigVersion, Page } from "./types";

/**
 * Chooses a schema, taxonomy or policy of the project and one of its versions (the latest by default). `null` means none: the caller says what that
 * implies in `noneLabel` ("Use the set's schema", "Project default").
 */
export function ConfigRefPicker({ kind, projectId, value, onChange, noneLabel, label, disabled, hint, clearable = true, hideLabel }: {
  kind: ConfigKind; projectId: string; value: ConfigRef | null; onChange: (next: ConfigRef | null) => void; noneLabel: string; label?: string; disabled?: boolean; hint?: string;
  /** False hides the "none" choice once something is chosen (a reference the server cannot clear). */
  clearable?: boolean;
  /** Leaves the visible name out for a form row that already carries it; screen readers still hear it. */
  hideLabel?: boolean;
}) {
  const seg = KIND_SEGMENT[kind];
  const name = label ?? KIND_LABEL[kind];
  const list = useFetch<Page<ConfigRecord>>(`/api/docintel/${seg}?project_id=${encodeURIComponent(projectId)}`);
  const versions = useFetch<Page<ConfigVersion> | ConfigVersion[]>(value ? `/api/docintel/${seg}/${encodeURIComponent(value.id)}/versions` : null);
  const options: SelectOption[] = [...(clearable || !value ? [{ value: "", label: noneLabel }] : []), ...(list.data?.items ?? []).map((c) => ({ value: c.id, label: c.name, description: c.latest ? `Latest ${c.latest.version}` : undefined }))];
  const versionList = versions.data ? (Array.isArray(versions.data) ? versions.data : versions.data.items).slice().sort((a, b) => b.seq - a.seq) : [];
  const versionOptions: SelectOption[] = [{ value: "", label: "Latest version" }, ...versionList.map((v) => ({ value: v.version, label: v.version }))];
  return (
    <div className="flex flex-col gap-1">
      {!hideLabel && <span className="font-medium">{name}</span>}
      {list.error ? <span role="alert" className="text-[12px] text-[var(--err)]">{list.error}</span> : !list.data ? <Skeleton className="h-8 w-full" /> : (
        <div className="flex flex-wrap gap-2">
          <Select aria-label={name} value={value?.id ?? ""} options={options} disabled={disabled} className="min-w-[200px] flex-1"
            onChange={(id) => onChange(id === "" ? null : { id, version: null })} />
          {value && <Select aria-label={`${name} version`} value={value.version ?? ""} options={versionOptions} disabled={disabled} className="w-[150px]"
            onChange={(v) => onChange({ id: value.id, version: v === "" ? null : v })} />}
        </div>
      )}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}

/** A reference as the API wants it: `version` is dropped when empty so the latest version is used. */
export function cleanRef(ref: ConfigRef | null): ConfigRef | null {
  return ref ? { id: ref.id, ...(ref.version ? { version: ref.version } : {}) } : null;
}

