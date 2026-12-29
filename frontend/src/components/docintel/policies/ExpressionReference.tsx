// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { BookText } from "lucide-react";
import { Button, Popover, SearchInput } from "@/components/shell";
import { LoadError, PaneSkeleton } from "../ui";
import { usePolicyEnv } from "./env";

const EXAMPLES: { code: string; text: string }[] = [
  { code: "label == \"invoice\" and confidence >= 0.9", text: "Combine tests with and, or, not." },
  { code: "0.5 < confidence <= 0.9", text: "Comparisons can be chained." },
  { code: "fields.total > 1000", text: "Read an extracted field with fields.name or fields[\"name\"]." },
  { code: "field(\"total\", 0) > 1000", text: "A default for a field that was not found." },
  { code: "len(missing) == 0 and pii_count == 0", text: "Nothing missing and no personal data." },
  { code: "label in [\"invoice\", \"receipt\"]", text: "Membership in a list." },
];

const matches = (q: string, ...parts: string[]) => parts.some((p) => p.toLowerCase().includes(q));

/** A button that opens the reference of the expression language: variables, functions, operators and examples, from the server's catalog. */
export function ExpressionReference() {
  const { catalog } = usePolicyEnv();
  const anchor = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const query = q.trim().toLowerCase();
  const data = catalog.data;
  const variables = useMemo(() => (data?.variables ?? []).filter((v) => !query || matches(query, v.name, v.description)), [data, query]);
  const functions = useMemo(() => (data?.functions ?? []).filter((f) => !query || matches(query, f.name, f.signature, f.description)), [data, query]);

  return (
    <>
      <Button ref={anchor} icon={<BookText />} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen((o) => !o)}>Expression reference</Button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" role="dialog" label="Expression reference" className="flex max-h-[min(560px,80vh)] w-[min(460px,94vw)] flex-col">
        <div className="border-b border-[var(--divider)] p-3">
          <SearchInput value={q} onValueChange={setQ} placeholder="Search variables and functions" aria-label="Search the expression reference" wrapperClassName="w-full" />
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-3">
          {catalog.error ? <LoadError compact title="The reference could not be loaded" message={catalog.error} onRetry={catalog.reload} />
            : !data ? <PaneSkeleton rows={6} />
              : (
                <div className="flex flex-col gap-4">
                  <section>
                    <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Variables</h3>
                    {variables.length === 0 ? <p className="text-[var(--muted)]">No variable matches.</p> : (
                      <dl className="flex flex-col gap-2">
                        {variables.map((v) => (
                          <div key={v.name}>
                            <dt className="flex items-baseline gap-2"><code className="font-mono text-[13px] text-[var(--accent-text)]">{v.name}</code><span className="text-[12px] text-[var(--faint)]">{v.type}</span></dt>
                            <dd className="text-[12px] text-[var(--muted)]">{v.description}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                  </section>
                  <section>
                    <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Functions</h3>
                    {functions.length === 0 ? <p className="text-[var(--muted)]">No function matches.</p> : (
                      <dl className="flex flex-col gap-2">
                        {functions.map((f) => (
                          <div key={f.name}>
                            <dt><code className="font-mono text-[13px] text-[var(--accent-2)]">{f.signature}</code></dt>
                            <dd className="text-[12px] text-[var(--muted)]">{f.description}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                  </section>
                  {!query && (
                    <>
                      <section>
                        <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Operators and values</h3>
                        <dl className="flex flex-col gap-1.5">
                          {data.operators.map((o) => (
                            <div key={o.symbol} className="flex items-baseline gap-2">
                              <dt className="shrink-0"><code className="font-mono text-[13px]">{o.symbol}</code></dt>
                              <dd className="text-[12px] text-[var(--muted)]">{o.description}</dd>
                            </div>
                          ))}
                        </dl>
                        <p className="mt-2 text-[12px] text-[var(--muted)]">Constants: <code className="font-mono">{data.constants.join("  ")}</code></p>
                      </section>
                      <section>
                        <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Examples</h3>
                        <ul className="flex flex-col gap-2">
                          {EXAMPLES.map((x) => (
                            <li key={x.code}>
                              <code className="block rounded bg-[var(--surface-3)] px-2 py-1 font-mono text-[12px]">{x.code}</code>
                              <span className="text-[12px] text-[var(--muted)]">{x.text}</span>
                            </li>
                          ))}
                        </ul>
                      </section>
                      <section>
                        <h3 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Placeholders in actions</h3>
                        <p className="text-[12px] text-[var(--muted)]">{data.placeholders}</p>
                      </section>
                    </>
                  )}
                </div>
              )}
        </div>
      </Popover>
    </>
  );
}
