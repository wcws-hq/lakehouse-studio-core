// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Input, toast } from "@/components/shell";
import type { Asset } from "./types";

type Row = { key: string; value: string };

const split = (t: string): Row => { const i = t.indexOf(": "); return i < 0 ? { key: t, value: "" } : { key: t.slice(0, i), value: t.slice(i + 2) }; };
const join = (r: Row) => (r.value.trim() ? `${r.key.trim()}: ${r.value.trim()}` : r.key.trim());

/** Edit the tags added in Discover. Tags that come from the catalog are listed but managed there. */
export default function TagsDialog({ asset, knownKeys, onClose, onSaved }: { asset: Asset; knownKeys: string[]; onClose: () => void; onSaved: () => void }) {
  const [rows, setRows] = useState<Row[]>(asset.extra_tags.length ? asset.extra_tags.map(split) : [{ key: "", value: "" }]);
  const [busy, setBusy] = useState(false);
  const set = (i: number, p: Partial<Row>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...p } : x)));

  async function save() {
    setBusy(true);
    try {
      await api("/api/discover/tags", { method: "PUT", body: JSON.stringify({ asset_id: asset.asset_id, tags: rows.filter((r) => r.key.trim()).map(join) }) });
      toast.success("Tags saved");
      onSaved();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={`Assign tags for ${asset.name}`} onClose={onClose} width={860}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={() => void save()}>Save</Button></>}>
      <div className="flex flex-col gap-3">
        <p>Tags help people find this asset. Use a key alone or a key with a value.</p>
        {asset.base_tags.length > 0 && <p className="text-[var(--muted)]">Catalog tags (edit them in the Catalog): {asset.base_tags.join(", ")}</p>}
        <datalist id="tag-keys">{knownKeys.map((k) => <option key={k} value={k} />)}</datalist>
        <div className="grid grid-cols-[1fr_1fr_32px] gap-x-3 gap-y-2">
          <span className="font-semibold"><span className="mr-1 text-[var(--err)]">*</span>Key</span><span className="font-semibold">Value</span><span />
          {rows.map((r, i) => (
            <div key={i} className="contents">
              <Input list="tag-keys" value={r.key} onChange={(e) => set(i, { key: e.target.value })} placeholder="Key" aria-label="Tag key" wrapperClassName="w-full" maxLength={40} />
              <Input value={r.value} onChange={(e) => set(i, { value: e.target.value })} placeholder="Value" aria-label="Tag value" wrapperClassName="w-full" maxLength={40} />
              <IconButton label="Remove tag" icon={<Trash2 />} onClick={() => setRows((x) => (x.length === 1 ? [{ key: "", value: "" }] : x.filter((_, j) => j !== i)))} />
            </div>
          ))}
        </div>
        <div><Button variant="link" icon={<Plus />} onClick={() => setRows((r) => [...r, { key: "", value: "" }])}>Add tag</Button></div>
      </div>
    </Dialog>
  );
}
