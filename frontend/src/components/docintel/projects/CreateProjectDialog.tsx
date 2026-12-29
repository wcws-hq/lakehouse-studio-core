// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, TextArea, toast } from "@/components/shell";
import { send } from "../api";
import type { ProjectRecord } from "../types";

/** Creates an empty project. Defaults (schema, taxonomy, policy, queue, limits) are set afterwards in the project's Settings tab. */
export function CreateProjectDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (project: ProjectRecord) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  async function create() {
    if (!name.trim() || busy) return;
    setBusy(true);
    try {
      const project = await send<ProjectRecord>("POST", "/api/docintel/projects", { name: name.trim(), description: description.trim() });
      toast.success(`Created ${project.name}`);
      onCreated(project);
    } catch { setBusy(false); }
  }

  return (
    <Dialog title="New project" width={480} onClose={() => { if (!busy) onClose(); }}
      description="A project groups the documents of one workflow with the schemas, taxonomies, policies and review queues that process them."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={create}>Create project</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); void create(); }}>
        <Field label="Name" required hint="For example Supplier invoices or Loan applications."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} autoFocus /></Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={1000} /></Field>
      </form>
    </Dialog>
  );
}
