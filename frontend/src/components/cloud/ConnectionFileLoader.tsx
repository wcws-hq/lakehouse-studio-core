// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "@/components/shell";

/** Reads a local file into a form field in the browser. Nothing leaves the page until the form is saved. */
export default function ConnectionFileLoader({ label, onText }: { label: string; onText: (text: string) => void }) {
  const ref = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  function load(file: File) {
    const reader = new FileReader();
    reader.onload = () => { setError(null); onText(String(reader.result ?? "")); };
    reader.onerror = () => setError(`Could not read ${file.name}`);
    reader.readAsText(file);
  }
  return (
    <span className="inline-flex items-center gap-2">
      <Button size="sm" icon={<Upload />} onClick={() => ref.current?.click()}>Load from file</Button>
      <input ref={ref} type="file" className="hidden" aria-label={`${label}: choose a file`} tabIndex={-1}
        onChange={(e) => { const f = e.target.files?.[0]; if (f) load(f); e.target.value = ""; }} />
      {error && <span className="text-xs text-[var(--err)]">{error}</span>}
    </span>
  );
}
