// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { TextArea } from "@/components/shell";
import type { Library } from "./types";

/** One library per line: `requests==2.32.3`, `-r /Workspace/Users/me/requirements.txt` or `/Workspace/Users/me/pkg-1.0-py3-none-any.whl`. */
export function librariesToText(libraries: Library[] | undefined): string {
  return (libraries ?? []).map((l) => ("pypi" in l ? l.pypi.package : "requirements" in l ? `-r ${l.requirements}` : l.whl)).join("\n");
}

/** The libraries a text describes, or the first line that cannot be one (the server checks the packages themselves against the administrator's policy when the job is saved).
 * `libraries` always holds every line, with the bad one passed on as a package, so the server refuses to save it instead of storing the list without that line. */
export function textToLibraries(text: string): { libraries: Library[]; problem: string | null } {
  const libraries: Library[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    if (line.startsWith("-r ") || line.startsWith("--requirement ")) {
      const path = line.replace(/^(-r|--requirement)\s+/, "").trim();
      if (!path) return { libraries: [...libraries, { pypi: { package: line } }], problem: "-r needs the workspace path of a requirements file." };
      libraries.push({ requirements: path });
    } else if (line.startsWith("-")) {
      return { libraries: [...libraries, { pypi: { package: line } }], problem: `"${line.slice(0, 40)}" is not supported here. Write a package, -r <requirements file> or the path of a wheel.` };
    } else if (line.toLowerCase().endsWith(".whl") && line.includes("/")) {
      libraries.push({ whl: line });
    } else {
      libraries.push({ pypi: { package: line } });
    }
  }
  return { libraries, problem: null };
}

/** The Libraries section of a Python or notebook task: installed before the task starts, on this server only. */
export function LibrariesField({ value, onChange }: { value: Library[] | undefined; onChange: (libraries: Library[]) => void }) {
  const [text, setText] = useState(() => librariesToText(value));
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <>
      <TextArea className="mono min-h-[96px]" spellCheck={false} value={text} invalid={problem !== null} aria-label="Libraries"
        placeholder={"requests==2.32.3\n-r /Workspace/Shared/requirements.txt"}
        onChange={(e) => {
          setText(e.target.value);
          const parsed = textToLibraries(e.target.value);
          setProblem(parsed.problem);
          onChange(parsed.libraries);
        }} />
      {problem && <div className="mt-1 text-[12px] text-[var(--err)]">{problem}</div>}
    </>
  );
}
