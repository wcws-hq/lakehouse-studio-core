// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import type { Term } from "./types";

const STATUS_OPTIONS = [{ value: "draft", label: "Draft" }, { value: "approved", label: "Approved" }];

/** Create (no `term`) or edit a glossary term. Edit sends only the fields that changed. */
export default function TermDialog({ term, onClose, onSaved }: { term?: Term; onClose: () => void; onSaved: (id: string) => void }) {
  const [name, setName] = useState(term?.name ?? "");
  const [definition, setDefinition] = useState(term?.definition ?? "");
  const [synonyms, setSynonyms] = useState(term?.synonyms.join(", ") ?? "");
  const [owner, setOwner] = useState(term?.owner ?? "");
  const [status, setStatus] = useState<string>(term?.status ?? "draft");
  const [parent, setParent] = useState(term?.parent_id ?? "none");
  const [all, setAll] = useState<Term[]>([]);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);

  useEffect(() => {
    let live = true;
    api<{ items: Term[] }>("/api/graph/glossary").then((r) => { if (live) setAll(r.items); }).catch(() => undefined);
    return () => { live = false; };
  }, []);

  const parentOptions = useMemo(() => {
    const blocked = new Set<string>();
    if (term) {
      blocked.add(term.id);
      let grew = true;
      while (grew) {
        grew = false;
        for (const t of all) if (t.parent_id && blocked.has(t.parent_id) && !blocked.has(t.id)) { blocked.add(t.id); grew = true; }
      }
    }
    return [{ value: "none", label: "No parent" }, ...all.filter((t) => !blocked.has(t.id)).map((t) => ({ value: t.id, label: t.path?.join(" / ") ?? t.name }))];
  }, [all, term]);

  async function save() {
    const body: Record<string, unknown> = {};
    const syn = synonyms.split(",").map((x) => x.trim()).filter(Boolean);
    const parentId = parent === "none" ? null : parent;
    if (term) {
      if (name.trim() !== term.name) body.name = name.trim();
      if (definition !== term.definition) body.definition = definition;
      if (syn.join("|") !== term.synonyms.join("|")) body.synonyms = syn;
      if (owner.trim() !== term.owner) body.owner = owner.trim();
      if (status !== term.status) body.status = status;
      if (parentId !== term.parent_id) body.parent_id = parentId;
      if (!Object.keys(body).length) { onClose(); return; }
    } else {
      Object.assign(body, { name: name.trim(), definition, synonyms: syn, owner: owner.trim(), status, parent_id: parentId });
    }
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      const saved = await api<Term>(term ? `/api/graph/glossary/${term.id}` : "/api/graph/glossary", { method: term ? "PATCH" : "POST", body: JSON.stringify(body) });
      toast.success(term ? "Term updated" : "Term created");
      onSaved(saved.id);
    } catch {
      sending.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog title={term ? "Edit term" : "New term"} onClose={onClose} width={520}
      description="A glossary term gives a business concept one shared definition that can be linked to the assets that use it."
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void save()}>{term ? "Save" : "Create term"}</Button>
      </>}>
      <div className="space-y-3">
        <Field label="Name" required><Input aria-label="Term name" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} placeholder="Customer lifetime value" /></Field>
        <Field label="Definition"><TextArea aria-label="Definition" rows={4} maxLength={4000} value={definition} onChange={(e) => setDefinition(e.target.value)} placeholder="What the term means and how it is calculated" /></Field>
        <Field label="Synonyms" hint="Separate with commas"><Input aria-label="Synonyms" value={synonyms} onChange={(e) => setSynonyms(e.target.value)} placeholder="LTV, CLV" /></Field>
        <Field label="Owner" hint={term ? undefined : "Leave empty to own it yourself"}><Input aria-label="Owner" maxLength={120} value={owner} onChange={(e) => setOwner(e.target.value)} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Status"><Select aria-label="Status" value={status} onChange={setStatus} options={STATUS_OPTIONS} /></Field>
          <Field label="Parent term"><Select aria-label="Parent term" value={parent} onChange={setParent} options={parentOptions} /></Field>
        </div>
      </div>
    </Dialog>
  );
}
